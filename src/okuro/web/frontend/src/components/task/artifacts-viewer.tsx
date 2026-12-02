import { memo, useEffect, useMemo, useRef, useState } from "react";
import { ProvenanceBadge } from "@/components/provenance/provenance-badge";
import { useQuery } from "@tanstack/react-query";
import { Code, Download, ExternalLink, MessageSquareQuote, Send, Share2, X, XCircle } from "lucide-react";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { taskApi, previewApi } from "@/lib/api";
import { redlineApi } from "@/lib/redline-api";
import type { ArtifactInfo, DeliveryInfo } from "@/types/api";
import { MarkdownContent } from "@/components/ui/markdown-content";
import { Segmented } from "@/components/ui/segmented";
import { StatusBadge } from "@/components/ui/status-badge";
import { HandoverDialog } from "@/components/handover/handover-dialog";
import type { ContentIR } from "@/lib/handover-api";
import { useVisualAdaptations } from "@/hooks/use-ui-profile";
import { formatAge, parseApiDate } from "@/lib/format";
import { FrameOverlay } from "@/shell/components/PageTitle";
import { Dock, DOCK_LIST, DOCK_OPTION_OFF, dockRow, type DockGroup, type DockItem, type DockSelection } from "@/components/ui/dock";
import { InSurface, useListSelection } from "@/components/ui/dock-surface";
import { useCopresenceTarget } from "@/shell/chat/copresence";

/** Audience tab for the panel. "internal" folds process + agent artifacts;
 *  "deliveries" surfaces the Stream-C deliveries list. */
type AudienceTab = "user" | "internal" | "deliveries";

/** Audience of an artifact, defaulting missing/disk values to "user". */
function audienceOf(a: ArtifactInfo): "user" | "process" | "agent" {
  return a.audience ?? "user";
}

interface ArtifactsViewerProps {
  taskId: string;
  artifacts: ArtifactInfo[];
  /**
   * When set, the viewer narrows to artifacts produced by this subtask
   * (matched on the ``subtask_id`` field the backend derived from the
   * filename prefix). A "Filtered: X (a of b) — clear" banner appears
   * so the user can widen back to all artifacts in one click. When the
   * subtask produced no artifacts, the banner says so and the list is
   * empty rather than silently showing everything.
   */
  selectedSubtaskId?: string;
  onClearSubtaskFilter?: () => void;
  /** Task project slug — stamped onto a handed-over artifact's Content IR so
   *  the destination (prism brand, note project) resolves correctly. */
  project?: string;
}

type SortKey = "date" | "type" | "name";
type ViewMode = "list" | "timeline";

/**
 * An artifact after superseded-round collapse. ``versions`` is how many
 * underlying artifacts share this row's group (1 = no review rounds, N>1 =
 * reviewed N times). The spread fields are the ACTIVE artifact's.
 */
type CollapsedArtifact = ArtifactInfo & { versions: number };

function extOf(name: string): string {
  const idx = name.lastIndexOf(".");
  return idx === -1 ? "" : name.slice(idx + 1).toLowerCase();
}

/**
 * Display extension for an artifact. Brain artifacts have a UUID for
 * ``name`` so ``extOf`` returns ""; we fall back to the kind/media_type
 * the API reports. Disk artifacts behave as before.
 */
function displayExt(a: ArtifactInfo): string {
  if (a.source === "brain") {
    if (a.media_type?.includes("markdown")) return "md";
    if (a.media_type?.includes("pdf")) return "pdf";
    if (a.media_type?.includes("json")) return "json";
    if (a.kind === "plan") return "plan";
    if (a.kind === "evidence") return "evid";
    return "rep"; // report
  }
  return extOf(a.name);
}

// Stable color per extension, keyed to semantic tokens.
// Blue has been retired from this viewer — md/css roll into the brand
// accent so the doc viewer reads as a single-color-family surface.
const EXT_COLOR: Record<string, string> = {
  md: "bg-accent",
  txt: "bg-tertiary",
  json: "bg-warning",
  yaml: "bg-warning",
  yml: "bg-warning",
  py: "bg-success",
  ts: "bg-accent",
  tsx: "bg-accent",
  js: "bg-accent",
  html: "bg-error",
  css: "bg-accent",
  png: "bg-fg-muted",
  jpg: "bg-fg-muted",
  svg: "bg-fg-muted",
};

function extColor(ext: string): string {
  return EXT_COLOR[ext] ?? "bg-tertiary";
}

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function dayKey(iso: string | undefined): string {
  if (!iso) return "unknown";
  const d = parseApiDate(iso);
  return d.toISOString().slice(0, 10);
}

function formatDayLabel(key: string): string {
  if (key === "unknown") return "Unknown date";
  const d = new Date(key + "T00:00:00Z");
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const yday = new Date(today);
  yday.setDate(today.getDate() - 1);
  if (d.getTime() === today.getTime()) return "Today";
  if (d.getTime() === yday.getTime()) return "Yesterday";
  return d.toLocaleDateString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
  });
}

export const ArtifactsViewer = memo(function ArtifactsViewer({
  taskId,
  artifacts,
  selectedSubtaskId,
  onClearSubtaskFilter,
  project,
}: ArtifactsViewerProps) {
  const [sortKey, setSortKey] = useState<SortKey>("date");
  const [viewMode, setViewMode] = useState<ViewMode>("list");
  const [selected, setSelected] = useState<ArtifactInfo | null>(null);
  // Audience tab — default to the user-facing deliverables (hides QA/agent meta).
  const [tab, setTab] = useState<AudienceTab>("user");
  // Per-row hand-over: the Content IR opens the shared dialog once the artifact
  // body is fetched; handingOver marks the row whose body is loading.
  const [handoverContent, setHandoverContent] = useState<ContentIR | null>(null);
  const [handingOver, setHandingOver] = useState<string | null>(null);

  // Stream C — deliveries for this task (ROCK-SOLID v5 P3.3).
  //
  // Was a mount-only useEffect + useState: it ran once per taskId and had no
  // way to hear about anything afterwards, so a delivery that landed while
  // the page was open stayed invisible until a reload. Now a query, keyed so
  // the WS state_change handler can invalidate it — the engine emits
  // `delivery_sent` on every successful send (it emitted nothing before).
  //
  // Endpoint may be absent on older backends; a failure is "no deliveries",
  // not an error state, so the tab renders empty rather than broken.
  const { data: deliveries = [] } = useQuery({
    queryKey: ["deliveries", taskId],
    queryFn: () =>
      taskApi
        .getDeliveries(taskId)
        .then((resp) => resp.deliveries ?? [])
        .catch(() => [] as DeliveryInfo[]),
    enabled: !!taskId,
  });

  const deliveriesByArtifact = useMemo(() => {
    const map = new Map<string, DeliveryInfo[]>();
    for (const d of deliveries) {
      const aid = d.artifact_id;
      if (!aid) continue;
      if (!map.has(aid)) map.set(aid, []);
      map.get(aid)!.push(d);
    }
    return map;
  }, [deliveries]);

  // Audience filter is applied FIRST — before subtask scope and review-round
  // collapse (FIX A) — so the default panel is user deliverables only. The
  // deliveries tab is a distinct view (the Stream-C list), not an artifact set.
  const byAudience = useMemo(() => {
    if (tab === "deliveries") return [] as ArtifactInfo[];
    if (tab === "internal")
      return artifacts.filter((a) => audienceOf(a) !== "user");
    return artifacts.filter((a) => audienceOf(a) === "user");
  }, [artifacts, tab]);

  // Subtask scope is applied next; sort/group operate on the narrowed list.
  // A subtask with no artifacts produces an empty list (not silently widened) —
  // explicit "0 of N" feedback beats hiding the filter behavior.
  const scoped = useMemo(
    () =>
      selectedSubtaskId
        ? byAudience.filter((a) => a.subtask_id === selectedSubtaskId)
        : byAudience,
    [byAudience, selectedSubtaskId],
  );

  // Hand a brain artifact to another tool: fetch its body (same path the
  // overlay uses), build a text Content IR, then open the shared dialog.
  const openHandover = async (a: ArtifactInfo) => {
    const key = a.id ?? a.name;
    const fetchKey = a.source === "brain" && a.id ? a.id : a.name;
    setHandingOver(key);
    try {
      const body = await taskApi.getArtifact(taskId, fetchKey);
      setHandoverContent({
        kind: "text",
        title: a.title || a.name,
        body_md: body,
        project: project || undefined,
        source: { tool: "artifacts", id: a.id ?? undefined, label: a.title || a.name },
      });
    } catch (e) {
      toast.error("Could not load artifact", {
        description: e instanceof Error ? e.message : String(e),
      });
    } finally {
      setHandingOver(null);
    }
  };

  // FIX A — collapse superseded review-round artifacts. A subtask reviewed
  // N times produces N artifacts with the same title; losers come back at
  // confidence≈0.1, the active one keeps ~0.8/0.9 (and carries `supersedes`).
  // Group by (subtask_id | title), keep ONLY the active artifact per group,
  // and stash the round count so the row can show a "N versions" badge.
  // Disk artifacts have confidence == null → never treated as superseded, so
  // legacy/binary outputs are unaffected.
  const collapsed = useMemo<CollapsedArtifact[]>(() => {
    const groups = new Map<string, ArtifactInfo[]>();
    for (const a of scoped) {
      const key = a.subtask_id || a.title || a.name;
      const list = groups.get(key);
      if (list) list.push(a);
      else groups.set(key, [a]);
    }
    const out: CollapsedArtifact[] = [];
    for (const list of groups.values()) {
      if (list.length === 1) {
        out.push({ ...list[0]!, versions: 1 });
        continue;
      }
      // Active = highest confidence (null treated as 0.5 so disk artifacts
      // outrank confidence≈0.1 losers but lose to genuine 0.8/0.9 winners),
      // newest as tiebreak. A row with confidence > 0.1 is the survivor.
      const rank = (a: ArtifactInfo) =>
        a.confidence == null ? 0.5 : a.confidence;
      const active = [...list].sort(
        (a, b) =>
          rank(b) - rank(a) ||
          (b.modified_at ?? "").localeCompare(a.modified_at ?? ""),
      )[0]!;
      out.push({ ...active, versions: list.length });
    }
    return out;
  }, [scoped]);

  const sorted = useMemo(() => {
    const copy = [...collapsed];
    if (sortKey === "date") {
      copy.sort(
        (a, b) => (b.modified_at ?? "").localeCompare(a.modified_at ?? ""),
      );
    } else if (sortKey === "type") {
      copy.sort((a, b) => {
        const ea = extOf(a.name);
        const eb = extOf(b.name);
        if (ea !== eb) return ea.localeCompare(eb);
        return a.name.localeCompare(b.name);
      });
    } else {
      copy.sort((a, b) => a.name.localeCompare(b.name));
    }
    return copy;
  }, [scoped, sortKey]);

  // Group by day for timeline view (newest first).
  const grouped = useMemo(() => {
    const map = new Map<string, CollapsedArtifact[]>();
    for (const a of sorted) {
      const k = dayKey(a.modified_at);
      if (!map.has(k)) map.set(k, []);
      map.get(k)!.push(a);
    }
    return Array.from(map.entries()).sort((a, b) => b[0].localeCompare(a[0]));
  }, [sorted]);

  /* ELEMENT MODE (owner 2026-11-27): a document row and a delivery row carry no buttons. A click on a
     document still opens it (the viewer) and picks it; right-click picks it only; the Dock comes to it
     with Hand over (a brain document) · Deliveries ▸ (where it was sent — one opens). A delivery
     row: Open. Rows with nothing to do are not picked. Before: Hand over and a deliveries toggle in
     the row, an "open" link in each delivery line. */
  const ownRef = useRef<HTMLDivElement | null>(null);
  const { surface, sel } = useListSelection(ownRef);
  const { ref: coDocActions } = useCopresenceTarget("ui:task.document-actions", "Document functions");
  const { ref: coDeliveryActions } = useCopresenceTarget("ui:task.delivery-actions", "Delivery functions");
  const pickedKey = sel.selected?.key ?? "";
  const pickedDoc = pickedKey.startsWith("doc:") ? sorted.find((a) => `doc:${a.id ?? a.name}` === pickedKey) : undefined;
  const pickedDelivery = pickedKey.startsWith("delivery:") ? deliveries.find((d) => `delivery:${d.id}` === pickedKey) : undefined;
  const items: DockItem[] = pickedDoc ? docItems(pickedDoc, deliveriesByArtifact.get(pickedDoc.id ?? pickedDoc.name) ?? [], {
    handingOver: handingOver === (pickedDoc.id ?? pickedDoc.name),
    onHandover: () => void openHandover(pickedDoc),
  }) : pickedDelivery?.success ? [{
    id: "el:open", icon: ExternalLink, primary: true, label: "Open what was delivered", member: "ui:task.delivery-actions",
    onSelect: () => openDelivery(pickedDelivery),
  }] : [];
  const dockSelection: DockSelection | null = sel.selected && items.length
    ? { key: sel.selected.key, element: sel.selected.element, items, onClear: (how) => sel.clear(how) }
    : null;

  if (artifacts.length === 0) {
    return (
      <div ref={ownRef} className="flex h-full items-center justify-center text-xs text-tertiary">
        No artifacts yet
      </div>
    );
  }

  const userCount = artifacts.filter((a) => audienceOf(a) === "user").length;
  const internalCount = artifacts.length - userCount;

  return (
    <div ref={ownRef} className="flex h-full flex-col">
      {/* Audience tabs — user deliverables (default), internal QA/agent meta,
          and the Stream-C deliveries list. */}
      <div className="flex h-row-dense items-center border-b border-border px-3">
        <Segmented<AudienceTab>
          value={tab}
          onChange={setTab}
          ariaLabel="Artifact audience"
          options={[
            { label: "User", value: "user", count: userCount },
            { label: "Internal", value: "internal", count: internalCount },
            { label: "Deliveries", value: "deliveries", count: deliveries.length },
          ]}
        />
      </div>

      {/* Filter banner — only when scoped to a subtask */}
      {tab !== "deliveries" && selectedSubtaskId && (
        <div className="flex h-row-dense items-center gap-2 border-b border-accent/40 bg-accent/10 px-3 text-2xs">
          <span className="case-label tracking-wider text-accent">Filtered</span>
          <span className="text-fg">{selectedSubtaskId}</span>
          <span className="text-tertiary">
            {sorted.length} of {artifacts.length}
          </span>
          {onClearSubtaskFilter && (
            <button
              type="button"
              onClick={onClearSubtaskFilter}
              aria-label="Clear part filter"
              className="ml-auto flex items-center gap-1 rounded px-1.5 py-0.5 text-3xs case-label tracking-wider text-tertiary hover:bg-surface-elevated/40 hover:text-fg-muted"
            >
              <XCircle className="h-3 w-3" />
              Clear
            </button>
          )}
        </div>
      )}

      {/* Toolbar — sort/view apply to the artifact tabs, not the deliveries list */}
      {tab !== "deliveries" && (
      <div className="flex h-row-dense flex-wrap items-center gap-2 border-b border-border px-3">
        <span className="text-2xs case-label tracking-wider text-tertiary">
          Documents ({sorted.length}
          {selectedSubtaskId && sorted.length !== byAudience.length
            ? ` / ${byAudience.length}`
            : ""}
          )
        </span>

        <div className="ml-2 flex items-center gap-1">
          <span className="text-3xs text-tertiary">Sort</span>
          {(["date", "type", "name"] as const).map((k) => (
            <button
              key={k}
              onClick={() => setSortKey(k)}
              className={cn(
                "rounded px-1.5 py-0.5 text-3xs case-label tracking-wider",
                sortKey === k
                  ? "bg-accent text-inverse"
                  : "text-tertiary hover:text-fg-muted",
              )}
            >
              {k}
            </button>
          ))}
        </div>

        <div className="ml-auto flex items-center gap-1">
          {(["list", "timeline"] as const).map((m) => (
            <button
              key={m}
              onClick={() => setViewMode(m)}
              className={cn(
                "rounded px-1.5 py-0.5 text-3xs case-label tracking-wider",
                viewMode === m
                  ? "bg-accent text-inverse"
                  : "text-tertiary hover:text-fg-muted",
              )}
            >
              {m}
            </button>
          ))}
        </div>
      </div>
      )}

      {/* Body */}
      <div className="flex-1 overflow-y-auto">
        {tab === "deliveries" ? (
          deliveries.length === 0 ? (
            <div className="flex h-full items-center justify-center text-xs text-tertiary">
              No deliveries yet
            </div>
          ) : (
            <DeliveriesPanel deliveries={deliveries} />
          )
        ) : sorted.length === 0 ? (
          <div className="flex h-full items-center justify-center text-xs text-tertiary">
            {selectedSubtaskId
              ? `No artifacts produced by ${selectedSubtaskId}`
              : tab === "internal"
                ? "No internal artifacts"
                : "No user-facing artifacts"}
          </div>
        ) : viewMode === "list" ? (
          <ul className="divide-y divide-border/40">
            {sorted.map((a) => {
              const aid = a.id ?? a.name;
              const rowDeliveries = deliveriesByArtifact.get(aid) ?? [];
              return (
                <ArtifactRow
                  key={a.name}
                  artifact={a}
                  versions={a.versions}
                  onOpen={() => setSelected(a)}
                  // a Dock element only when it has a function (Hand over, Deliveries ▸)
                  dockKey={a.source === "brain" || rowDeliveries.length > 0 ? `doc:${aid}` : undefined}
                  deliveries={rowDeliveries}
                />
              );
            })}
          </ul>
        ) : (
          <div className="px-3 py-2">
            {grouped.map(([day, items]) => (
              <div key={day} className="mb-3 last:mb-0">
                <div className="mb-1 text-3xs case-label tracking-wider text-tertiary">
                  {formatDayLabel(day)}
                </div>
                <ol>
                  {items.map((a, i) => (
                    <TimelineArtifactItem
                      key={a.name}
                      artifact={a}
                      versions={a.versions}
                      isLast={i === items.length - 1}
                      onOpen={() => setSelected(a)}
                    />
                  ))}
                </ol>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Viewer overlay */}
      {selected && (
        <ArtifactOverlay
          taskId={taskId}
          artifact={selected}
          onClose={() => setSelected(null)}
        />
      )}

      <InSurface surface={surface}>
          <Dock id="task-documents" label={pickedDoc ? "Document functions" : "Delivery functions"}
            containerRef={surface} groups={[]} selection={dockSelection}
            rootRef={pickedDoc ? coDocActions : coDeliveryActions} />
        </InSurface>

      {/* Hand-over: send a brain artifact's body to another tool. Mounted only
          when invoked so the panel doesn't require a Router until then. */}
      {handoverContent && (
        <HandoverDialog
          open
          onOpenChange={(o) => !o && setHandoverContent(null)}
          content={handoverContent}
        />
      )}
    </div>
  );
});

/** A document row's Dock line (element mode): Hand over (a brain document) · Deliveries ▸. */
function docItems(a: ArtifactInfo, deliveries: DeliveryInfo[], o: { handingOver: boolean; onHandover(): void }): DockItem[] {
  const ok = deliveries.filter((d) => d.success).length;
  return [
    ...(a.source === "brain" ? [{
      id: "el:handover", icon: Share2, busy: o.handingOver, label: "Hand over to another tool", member: "ui:task.document-actions",
      onSelect: o.onHandover,
    }] : []),
    ...(deliveries.length ? [{
      id: "el:deliveries", icon: Send, count: deliveries.length, member: "ui:task.document-actions",
      label: `Deliveries — ${deliveries.length} (${ok} successful); one opens what was sent`,
      open: () => ({ kind: "values" as const, closeOnAnswer: true,
        values: deliveries.map((d) => ({
          id: d.id, label: d.person_id ? `${d.channel} → ${d.person_id.slice(0, 8)}` : d.channel,
          tag: d.success ? formatAge(d.created_at) : "failed", disabled: !d.success,
        })),
        onPick: (id: string) => { const d = deliveries.find((x) => x.id === id); if (d) openDelivery(d); } }),
    }] : []),
  ];
}

/** What a successful delivery sent, in a new tab (the old row's "open" link). */
function openDelivery(d: DeliveryInfo) {
  window.open(`/api/deliveries/${encodeURIComponent(d.id)}`, "_blank", "noopener,noreferrer");
}

function ArtifactRow({
  artifact,
  versions = 1,
  onOpen,
  dockKey,
  deliveries = [],
}: {
  artifact: ArtifactInfo;
  versions?: number;
  onOpen: () => void;
  /** A Dock element (Hand over · Deliveries ▸): a click still opens it AND picks it. */
  dockKey?: string;
  deliveries?: DeliveryInfo[];
}) {
  const ext = displayExt(artifact);
  const successful = deliveries.filter((d) => d.success).length;
  const aud = audienceOf(artifact);
  const Main = dockKey ? "div" : "button";
  return (
    // a Dock element when it has functions: the row's one control opens it (a click, Enter) and picks
    // it — no button inside; without functions it is the plain open button. The element is the inner
    // control (a tile, role=button), never the <li>: this list mixes both kinds, so it stays a list of
    // listitems each holding one button (B16) — and the control spans the whole row, as the li did
    <li>
      <div className="flex w-full items-center transition-colors hover:bg-surface-elevated">
        <Main
          {...(dockKey ? dockRow(dockKey, { onOpen, shape: "tile" }) : { type: "button" as const, onClick: onOpen })}
          className="flex min-w-0 flex-1 items-center gap-2 px-3 py-1.5 text-left"
        >
          <span
            className={cn(
              "shrink-0 rounded px-1 py-0.5 text-3xs font-bold case-label tracking-wider text-inverse",
              extColor(ext),
            )}
          >
            {ext || "?"}
          </span>
          <span className="min-w-0 flex-1 truncate text-xs text-fg">
            {artifact.title || artifact.name}
          </span>
          <PartialMark artifact={artifact} />
          <ProvenanceBadge authority={artifact.authority} ownerQuote={artifact.owner_quote} quoteStatus={artifact.quote_status} />
          {aud !== "user" && (
            <span
              className="shrink-0 rounded border border-border px-1 py-0.5 text-3xs case-label tracking-wider text-tertiary"
              title={`audience: ${aud}`}
            >
              {aud}
            </span>
          )}
          {versions > 1 && (
            <span
              className="shrink-0 rounded border border-border px-1 py-0.5 text-3xs case-label tracking-wider text-tertiary"
              title={`${versions} review rounds — showing the latest`}
            >
              {versions} versions
            </span>
          )}
          <span className="shrink-0 text-3xs text-tertiary">
            {formatBytes(artifact.size_bytes)}
          </span>
          <span className="shrink-0 text-3xs text-tertiary">
            {formatAge(artifact.modified_at)}
          </span>
          {/* how often it was sent, in words — the list of them is the Dock's Deliveries ▸ */}
          {deliveries.length > 0 && (
            <span className="shrink-0 text-3xs text-tertiary" title={`${deliveries.length} deliveries (${successful} successful)`}>
              sent {deliveries.length}×
            </span>
          )}
        </Main>
      </div>
    </li>
  );
}


function DeliveriesPanel({ deliveries }: { deliveries: DeliveryInfo[] }) {
  return (
    <ul {...DOCK_LIST("Deliveries")} className="border-t border-border/40 bg-surface-elevated/40">
      {deliveries.map((d) => (
        <li
          key={d.id}
          // a Dock element when there is something to open (element mode): Open; a failed one is a
          // disabled option of the list
          {...(d.success ? dockRow(`delivery:${d.id}`, { shape: "option" }) : DOCK_OPTION_OFF)}
          className="flex items-center gap-2 px-6 py-1 text-3xs"
        >
          <span
            className={cn(
              "shrink-0 rounded px-1 py-0.5 case-label tracking-wider",
              d.success ? "bg-accent/20 text-accent" : "bg-error/20 text-error",
            )}
          >
            {d.channel}
          </span>
          <span className="min-w-0 flex-1 truncate text-fg-muted">
            {d.title || d.artifact_id.slice(0, 8)}
            {d.person_id && (
              <>
                {" "}
                <span className="text-tertiary">
                  → {d.person_id.slice(0, 8)}
                </span>
              </>
            )}
          </span>
          {d.duration_ms != null && (
            <span className="shrink-0 text-tertiary">{d.duration_ms}ms</span>
          )}
          <span className="shrink-0 text-tertiary">
            {formatAge(d.created_at)}
          </span>
          {!d.success && d.error && (
            <span className="shrink-0 truncate text-error" title={d.error}>
              error
            </span>
          )}
        </li>
      ))}
    </ul>
  );
}

/**
 * A brain artifact its author is still writing (artifacts.status = partial,
 * the save-in-parts protocol) — marked in both lists so an unfinished
 * deliverable never reads as done. A final one carries no mark: final is what
 * every other row already looks like. Todo 7a4196a5.
 *
 * The WORD carries it, in the neutral tone: "partial" is not a word of the
 * status vocabulary (lib/status-vocabulary.ts) — Resonance already uses it for
 * a half-covered requirement, in another role — so no colour is chosen here.
 */
function PartialMark({ artifact }: { artifact: ArtifactInfo }) {
  if (artifact.status !== "partial") return null;
  return (
    <span className="shrink-0" title="Saved in parts — more sections to come">
      <StatusBadge label="partial" showDot />
    </span>
  );
}

function TimelineArtifactItem({
  artifact,
  versions = 1,
  isLast,
  onOpen,
}: {
  artifact: ArtifactInfo;
  versions?: number;
  isLast: boolean;
  onOpen: () => void;
}) {
  const ext = displayExt(artifact);
  return (
    <li className={cn("relative pl-5", !isLast && "pb-2")}>
      {!isLast && (
        <span
          aria-hidden="true"
          className="absolute left-[4px] top-2 bottom-0 w-px bg-border/60"
        />
      )}
      <span
        aria-hidden="true"
        className={cn(
          "absolute left-0 top-1.5 h-2 w-2 rounded-full ring-2 ring-surface",
          extColor(ext),
        )}
      />
      <button
        onClick={onOpen}
        className="flex w-full items-baseline gap-2 text-left"
      >
        <span className="truncate text-xs text-fg hover:text-accent">
          {artifact.title || artifact.name}
        </span>
        <PartialMark artifact={artifact} />
        <ProvenanceBadge authority={artifact.authority} ownerQuote={artifact.owner_quote} quoteStatus={artifact.quote_status} />
        {versions > 1 && (
          <span
            className="shrink-0 rounded border border-border px-1 text-3xs case-label tracking-wider text-tertiary"
            title={`${versions} review rounds — showing the latest`}
          >
            {versions} versions
          </span>
        )}
        <span className="shrink-0 text-3xs case-label tracking-wider text-tertiary">
          {ext}
        </span>
        <span className="ml-auto shrink-0 text-3xs text-tertiary">
          {formatAge(artifact.modified_at)}
        </span>
      </button>
    </li>
  );
}

type ArtifactKind =
  | "markdown"
  | "html"
  | "image"
  | "video"
  | "audio"
  | "pdf"
  | "text"
  | "binary";

function artifactKindForArtifact(a: ArtifactInfo): ArtifactKind {
  // Brain artifacts route on media_type / kind — name is a UUID with no ext.
  if (a.source === "brain") {
    const mt = a.media_type ?? "";
    if (mt.includes("markdown") || a.kind === "report" || a.kind === "plan")
      return "markdown";
    if (mt.includes("html")) return "html";
    if (mt.startsWith("image/")) return "image";
    if (mt.startsWith("video/")) return "video";
    if (mt.startsWith("audio/")) return "audio";
    if (mt === "application/pdf") return "pdf";
    if (mt.startsWith("text/")) return "text";
    return "text"; // safest default for brain rows
  }
  return artifactKind(a.name);
}

function artifactKind(name: string): ArtifactKind {
  const ext = extOf(name);
  if (ext === "md" || ext === "markdown") return "markdown";
  if (ext === "html" || ext === "htm") return "html";
  if (["png", "jpg", "jpeg", "gif", "webp", "avif", "svg", "bmp", "ico"].includes(ext))
    return "image";
  if (["mp4", "webm", "mov", "ogv", "m4v"].includes(ext)) return "video";
  if (["mp3", "wav", "ogg", "m4a", "flac", "aac"].includes(ext)) return "audio";
  if (ext === "pdf") return "pdf";
  if (
    [
      "txt", "log", "json", "jsonl", "yaml", "yml", "toml", "ini", "csv", "tsv",
      "py", "ts", "tsx", "js", "jsx", "css", "scss", "xml", "sh",
      "rs", "go", "java", "rb", "c", "cpp", "h", "hpp", "sql", "env",
    ].includes(ext)
  )
    return "text";
  return "binary";
}

/**
 * "Redline" — open this html artifact for commenting and go to the viewer.
 *
 * The artifact is the DOCUMENT and its supersede chain is the version history,
 * so opening it once gives the switcher every version there has ever been —
 * each one still holding the bytes its own comments were placed on.
 */
/** Opens the artifact in Redline (comments anchored to its elements); false when it could not. */
async function openRedline(artifactId: string): Promise<boolean> {
  try {
    const opened = await redlineApi.open("artifact", artifactId);
    window.location.href = opened.web;
    return true;
  } catch (err) {
    toast.error(err instanceof Error ? err.message : "could not open this artifact");
    return false;
  }
}

function ArtifactOverlay({
  taskId,
  artifact,
  onClose,
}: {
  taskId: string;
  artifact: ArtifactInfo;
  onClose: () => void;
}) {
  const kind = artifactKindForArtifact(artifact);
  // Brain artifacts route on UUID id; disk artifacts route on filename.
  const fetchKey = artifact.source === "brain" && artifact.id
    ? artifact.id
    : artifact.name;
  const artifactUrl = `/api/tasks/${taskId}/artifacts/${encodeURIComponent(fetchKey)}`;
  // Inside the WebKit windows okuro used to open (WKWebView / WebKitGTK) the
  // HTML5 `download` attribute was ignored — a `<a href="blob:" download>`
  // click was a silent no-op. So the desktop shell routes the bearer-gated URL
  // (with ?token=) to the OS browser via openResult, exactly like every other
  // "open this file" affordance. The Qt window has a real download path
  // (web_launcher ALLOW_DOWNLOADS); this route stays until someone removes it.
  // Detect the bridge the same way the window chrome does.
  const isPywebview = Boolean(window.pywebview?.api?.open_external);
  const needsText = kind === "markdown" || kind === "text" || kind === "html";
  // `binary` joins the blob path too: a raw `<a href="/api/...">` download
  // carries no Authorization header and 401s on the bearer-gated route, so in
  // a real browser every non-media binary (xlsx, zip, docx, …) is fetched
  // authed and handed to `<a download>` as a `blob:` object URL — same
  // mechanism the media kinds use. In pywebview we skip the eager blob fetch
  // and hand the tokenized URL to the OS browser on click instead.
  const needsBinaryBlob = kind === "binary" && !isPywebview;
  const needsBlob =
    kind === "image" ||
    kind === "video" ||
    kind === "audio" ||
    kind === "pdf" ||
    needsBinaryBlob;

  const [content, setContent] = useState<string | null>(null);
  const [loading, setLoading] = useState(needsText);
  const [htmlView, setHtmlView] = useState<"rendered" | "source">("rendered");
  const [redlining, setRedlining] = useState(false);
  const [blobUrl, setBlobUrl] = useState<string | null>(null);
  const [blobLoading, setBlobLoading] = useState(needsBlob);
  const [blobError, setBlobError] = useState<string | null>(null);
  const visual = useVisualAdaptations();

  useEffect(() => {
    if (!needsText) return;
    let alive = true;
    setLoading(true);
    taskApi
      .getArtifact(taskId, fetchKey)
      .then((text) => {
        if (alive) setContent(text);
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [taskId, fetchKey, needsText]);

  // Binary artifacts (images/video/audio/pdf) live under bearer-authed
  // /api/* so `<img src>`-style loads 401. Fetch as a blob and expose a
  // `blob:` object URL that native tags can consume without auth. Own
  // the URL lifetime here — revoke on unmount / artifact change.
  useEffect(() => {
    if (!needsBlob) return;
    let alive = true;
    let createdUrl: string | null = null;
    setBlobLoading(true);
    setBlobError(null);
    setBlobUrl(null);
    taskApi
      .getArtifactBlob(taskId, fetchKey)
      .then((blob) => {
        if (!alive) return;
        createdUrl = URL.createObjectURL(blob);
        setBlobUrl(createdUrl);
      })
      .catch((e) => {
        if (alive) setBlobError(e instanceof Error ? e.message : "Failed to load");
      })
      .finally(() => {
        if (alive) setBlobLoading(false);
      });
    return () => {
      alive = false;
      if (createdUrl) URL.revokeObjectURL(createdUrl);
    };
  }, [taskId, fetchKey, needsBlob]);

  // Esc closes. Captured at the window, before anything on the page hears it: the overlay wins even
  // when focus sits on the markdown body, and the row picked by the click that opened it (element
  // mode) never takes this Esc — the viewer closes first, the next Esc lets go of the row.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        // A lightbox opened from the document (one of its pictures) takes
        // Esc first — it closes itself; the document stays open.
        if (document.querySelector('[role="dialog"][data-state="open"]')) return;
        e.preventDefault();
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [onClose]);

  // Whitespace preference → padding pair (outer panel / reading column).
  const paddingClass =
    visual.whitespace === "spacious"
      ? "px-10 py-9 md:px-16 md:py-12"
      : visual.whitespace === "compact"
        ? "px-6 py-5 md:px-8 md:py-6"
        : "px-8 py-7 md:px-12 md:py-9";

  /* THE OPENED DOCUMENT'S ACTIONS ARE THE DOCK'S LINE WHILE IT IS OPEN (owner Q4 A, 2026-11-27): the
     viewer hosts its own Dock instance, home bottom-centre of the frame — Source (an HTML document) ·
     Redline (a brain HTML document) · Download (a file with no preview) · Close, the one primary.
     Before: a header strip of word buttons, a corner X and a Download link in the body. */
  const layerRef = useRef<HTMLDivElement | null>(null);
  const { ref: coViewer } = useCopresenceTarget("ui:task.viewer", "Document viewer");
  const download = () => {
    if (isPywebview) { void previewApi.openResult(artifactUrl); return; }
    if (!blobUrl) return;
    const a = document.createElement("a");
    a.href = blobUrl;
    a.download = artifact.name;
    a.click();
  };
  const viewerGroups: DockGroup[] = [
    { id: "view", items: kind === "html" ? [{
      id: "source", icon: Code, active: htmlView === "source", member: "ui:task.viewer",
      label: htmlView === "source" ? "Source — tap for the rendered page" : "Show the source",
      onSelect: () => setHtmlView(htmlView === "source" ? "rendered" : "source"),
    }] : [] },
    { id: "act", items: [
      // Only a BRAIN artifact can be redlined: the document is the artifact row, and every link of its
      // supersede chain becomes a version. A disk file has no chain and no id to open by.
      ...(kind === "html" && artifact.source === "brain" && artifact.id ? [{
        id: "redline", icon: MessageSquareQuote, busy: redlining, member: "ui:task.viewer",
        label: "Redline — comment on it, anchored to its elements",
        onSelect: () => { setRedlining(true); void openRedline(artifact.id!).then((ok) => { if (!ok) setRedlining(false); }); },
      }] : []),
      ...(kind === "binary" ? [{
        id: "download", icon: Download, disabled: !isPywebview && !blobUrl, member: "ui:task.viewer",
        label: `Download ${artifact.name}`, onSelect: download,
      }] : []),
    ] },
    { id: "go", items: [{ id: "close", icon: X, primary: true, label: "Close (Esc)", member: "ui:task.viewer", onSelect: onClose }] },
  ];

  /* In the frame's overlay layer (FrameOverlay): in the leaf, the scroller's
     transform made this `fixed inset-0` cover only the leaf's column. */
  return (
    <FrameOverlay>
    <div
      ref={layerRef}
      // the room of the Dock at the frame's foot (--dock-room, which the Dock publishes on this layer,
      // its surface): the reader centres above it
      className="fixed inset-0 z-50 flex cursor-pointer items-center justify-center bg-black/70 pb-[var(--dock-room,0px)] backdrop-blur-sm"
      // a press on the dimmed frame closes it — never one on the reader or the bar
      onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}
      role="dialog"
      aria-modal="true"
      aria-label={`Viewing ${artifact.name}`}
    >
      <Dock id="task-viewer" label="Document viewer" containerRef={layerRef} groups={viewerGroups} rootRef={coViewer} />
      <div
        className="flex max-h-[calc(94vh-var(--dock-room,0px))] w-[min(92vw,900px)] flex-col overflow-hidden rounded-lg border border-border bg-surface-elevated shadow-2xl"
        onClick={(e) => e.stopPropagation()}
        style={{ "--md-scale": visual.font_scale } as React.CSSProperties}
      >
        {/* Header — fixed at the top of the reader so scroll keeps the
            close control + filename in view. */}
        <div className="flex shrink-0 items-center justify-between gap-3 border-b border-border bg-surface-elevated/95 px-6 py-3 backdrop-blur">
          <div className="min-w-0 flex-1">
            <div className="truncate text-xs case-label tracking-wider text-tertiary">
              Artifact
            </div>
            <div className="truncate text-base font-semibold text-fg">
              {artifact.title || artifact.name}
            </div>
            <ProvenanceBadge authority={artifact.authority} ownerQuote={artifact.owner_quote} quoteStatus={artifact.quote_status} className="mt-1 inline-block" />
          </div>
          {kind === "html" && (
            <span className="shrink-0 text-3xs case-label tracking-wider text-tertiary">{htmlView}</span>
          )}
        </div>

        {/* Reading body */}
        <div className={cn("flex-1 overflow-y-auto", paddingClass)}>
          {needsBlob && blobLoading && (
            <div className="flex items-center justify-center py-16 text-sm text-tertiary">
              Loading…
            </div>
          )}
          {needsBlob && blobError && (
            <div className="flex items-center justify-center py-16 text-sm text-error">
              Failed to load: {blobError}
            </div>
          )}

          {kind === "image" && blobUrl && (
            <div className="flex items-center justify-center">
              <img
                src={blobUrl}
                alt={artifact.title || artifact.name}
                className="max-h-[78vh] max-w-full rounded-md object-contain"
              />
            </div>
          )}

          {kind === "video" && blobUrl && (
            <div className="flex items-center justify-center">
              <video
                src={blobUrl}
                controls
                playsInline
                className="max-h-[78vh] max-w-full rounded-md bg-black"
              />
            </div>
          )}

          {kind === "audio" && blobUrl && (
            <div className="mx-auto max-w-[60ch] py-8">
              <audio src={blobUrl} controls className="w-full" />
            </div>
          )}

          {kind === "pdf" && blobUrl && (
            <iframe
              src={blobUrl}
              title={artifact.name}
              className="h-[80vh] w-full rounded-md border border-border bg-white"
            />
          )}

          {kind === "binary" && (
            <div className="mx-auto max-w-[60ch] py-10 text-center">
              {/* Download is the Dock's (in WKWebView/WebKitGTK, which ignore `<a download>`, it
                  hands the tokenized URL to the OS browser: previewApi.openResult). */}
              <p className="mb-3 text-sm text-tertiary">
                Preview not available for this file type.
                {isPywebview || blobUrl ? " Download it from the bar below." : " Preparing the download…"}
              </p>
            </div>
          )}

          {needsText && loading && (
            <div className="text-sm text-tertiary">Loading…</div>
          )}
          {needsText && !loading && content !== null && (
            kind === "html" && htmlView === "rendered" ? (
              // Empty `sandbox` = max isolation: no scripts, no forms, no
              // same-origin. Agent-produced HTML is untrusted. Scripts can
              // be re-enabled per-artifact later if the viewer grows a
              // "trust" toggle. srcDoc is used instead of src= because
              // /api/tasks/.../artifacts/ is bearer-auth-gated and iframes
              // don't send Authorization headers — content is fetched via
              // the authed taskApi.getArtifact path above. Trade-off:
              // relative sub-resources (./style.css, ./img.png) can't
              // resolve from an about:srcdoc origin, so rendering is
              // best-suited to self-contained HTML reports.
              <iframe
                srcDoc={content}
                title={artifact.name}
                sandbox=""
                className="h-[80vh] w-full rounded-md border border-border bg-white"
              />
            ) : (
              <div className="mx-auto max-w-[72ch]">
                {kind === "markdown" ? (
                  <MarkdownContent variant="viewer">{content}</MarkdownContent>
                ) : (
                  <pre
                    className="whitespace-pre-wrap break-words font-mono leading-relaxed text-fg"
                    style={{
                      // An engine name, not a bare rem: `0.9375rem` was authored
                      // against a 16px root and renders 7.5px on the app's 50 %
                      // one, and a literal cannot follow the rung. Same class as
                      // the two sites in `detail-modal.tsx`.
                      fontSize: "calc(var(--font-size-sm, 1.75rem) * var(--md-scale, 1))",
                    }}
                  >
                    {content}
                  </pre>
                )}
              </div>
            )
          )}
        </div>
      </div>
    </div>
    </FrameOverlay>
  );
}
