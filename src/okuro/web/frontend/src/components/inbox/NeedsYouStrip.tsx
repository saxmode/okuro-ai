import { useMemo, useRef } from "react";
import { Link } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { useInboxImpression } from "@/components/inbox/use-inbox-impression";
import { Inbox } from "lucide-react";
import { EmptyState } from "@/components/ui/empty-state";
import { LoadingSkeleton } from "@/components/ui/loading-skeleton";
import { RowGroups } from "@/components/ui/row-groups";
import { InboxRow } from "@/components/inbox/InboxRow";
import { decisionsOf } from "@/components/inbox/ask-groups";
import { useInboxDispose } from "@/components/inbox/use-inbox-dispose";
import { inboxApi, type InboxItem } from "@/lib/inbox-api";
import { Dock } from "@/components/ui/dock";
import { useInboxDock } from "@/components/inbox/inbox-dock";
import { useCopresenceTarget } from "@/shell/chat/copresence";

/**
 * NOW dashboard — the "Needs you" strip.
 *
 * Surfaces the top surfaced inbox items inline (Phase 4), reading the same
 * GET /api/inbox?state=surfaced overlay the /inbox page uses and disposing
 * through the shared useInboxDispose hook, so both surfaces invalidate the
 * same ["inbox"] query key.
 *
 * TWO MODES (owner, 2026-11-21, Now option A — the Inbox's parts):
 *   asks="decide"  NOW: only what needs a decision (gates first), the top
 *                  five, "+ N more decisions in Inbox". Rulebook
 *                  `rule.collection-groups-by-ask`. Reads the whole partition
 *                  so the count is true and no decision ranked sixth is lost.
 *   asks="all"     the task page's "Related to this work": the top five of
 *                  one project, any kind (unchanged behaviour).
 * Rows are the Inbox's two-line row in both modes.
 *
 * `viewAllTo` DEFAULTS TO THE CANONICAL ADDRESS (S8).
 */
const TOP = 5;
/** The whole surfaced partition (the surfacing gate keeps it at ~40–70). */
const DECIDE_LIMIT = 200;
const NO_ITEMS: InboxItem[] = [];

/** The surfaced decisions — one read shared by the Now lead and its strip. */
export function useDecisions(enabled = true) {
  const q = useQuery({
    queryKey: ["inbox", "needs-you", "decide"],
    queryFn: () => inboxApi.list({ state: "surfaced", limit: DECIDE_LIMIT }),
    enabled,
  });
  const decisions = useMemo(() => decisionsOf(q.data?.inbox ?? NO_ITEMS), [q.data]);
  const gates = decisions.filter((it) => it.kind === "gate").length;
  return { ...q, decisions, gates };
}

export function NeedsYouStrip({
  project,
  title,
  viewAllTo = "/start/inbox",
  asks = "all",
}: {
  project?: string;
  title?: string;
  viewAllTo?: string;
  asks?: "decide" | "all";
} = {}) {
  const deciding = asks === "decide";
  const all = useQuery({
    queryKey: project ? ["inbox", "needs-you", project] : ["inbox", "needs-you"],
    queryFn: () => inboxApi.list({ state: "surfaced", project, limit: TOP }),
    enabled: !deciding,
  });
  const decide = useDecisions(deciding);
  const source = deciding ? decide.decisions : (all.data?.inbox ?? NO_ITEMS);
  const items = source.slice(0, TOP);
  const rest = deciding ? Math.max(0, source.length - TOP) : 0;
  const loaded = deciding ? decide.data : all.data;
  const isLoading = deciding ? decide.isLoading : all.isLoading;
  const dispose = useInboxDispose();
  // THE DOCK (element mode, owner 2026-11-27; Q1 A): a row carries no verbs — a click picks it and
  // the strip's bar comes to it with Defer · Dismiss · (Solve) · Act / Open (inbox-dock.tsx).
  const surfaceRef = useRef<HTMLDivElement | null>(null);
  const dock = useInboxDock({
    surfaceRef,
    items,
    onDispose: (id, action) => dispose.mutate({ id, action }),
    disabled: dispose.isPending,
  });
  const { ref: coRowActions } = useCopresenceTarget("ui:inbox.row-actions", "Item functions");
  // On screen = an impression, once per activation of THIS pane. The reads
  // above are pure; Law 3 keeps NOW mounted in the START bar.
  useInboxImpression(project ? "task" : "now", loaded ? items.map((it) => it.id) : undefined, {
    state: "surfaced",
  });

  const label = title ?? (deciding ? "Needs a decision" : "Needs you");
  const meta = deciding
    ? source.length > TOP
      ? `top ${TOP} of ${source.length}${decide.gates > 0 ? " · gates first" : ""}`
      : `${source.length}`
    : undefined;

  if (isLoading) return <LoadingSkeleton lines={5} />;
  if (items.length === 0) {
    return (
      <EmptyState
        icon={<Inbox className="h-10 w-10" />}
        title={deciding ? "Nothing to decide" : "Inbox clear"}
        description={
          deciding
            ? "No gate, ask or question is waiting for you. Everything else is in the Inbox."
            : project
              ? "Nothing from this project has cleared the surfacing bar. High-value tasks, signals, and continuations land here as the system finds them."
              : "Nothing has cleared the surfacing bar. High-value tasks, signals, and continuations land here as the system finds them."
        }
      />
    );
  }
  return (
    <div ref={surfaceRef} role="list" aria-label="Needs you items" className="relative">
      <RowGroups
        groups={[
          {
            key: "needs-you",
            label,
            meta,
            items: items.filter((it) => !dock.hidden.has(it.id)),
            footer: (
              <Link to={viewAllTo} className="type-small inline-block py-2 text-accent hover:underline">
                {rest > 0 ? `+ ${rest} more decisions in Inbox` : "View all in Inbox"}
              </Link>
            ),
          },
        ]}
        renderItem={(item) => (
          <InboxRow
            key={item.id}
            item={item}
            layout="two-line"
            dropProjectPrefix
            onDispose={(action) => dispose.mutate({ id: item.id, action })}
            disabled={dispose.isPending}
          />
        )}
      />
      {dock.solveNode}
      <Dock id="needs-you" label="Needs-you tools" containerRef={surfaceRef} groups={[]} selection={dock.selection}
        rootRef={dock.selection ? coRowActions : undefined} />
    </div>
  );
}
