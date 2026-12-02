import { useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { ArrowUpRight, ChevronDown, ChevronRight, LayoutGrid, TriangleAlert } from "lucide-react";
import { Dock, dockRow, type DockItem } from "@/components/ui/dock";
import { useInboxDock } from "@/components/inbox/inbox-dock";
import { EmptyState } from "@/components/ui/empty-state";
import { LoadingSkeleton } from "@/components/ui/loading-skeleton";
import { InboxRow } from "@/components/inbox/InboxRow";
import { useInboxDispose } from "@/components/inbox/use-inbox-dispose";
import { ResumeOrAbsence, STATE_META, StateDot } from "@/components/projects/project-facts";
import {
  boardApi,
  FLOW_LANES,
  LANE_LABEL,
  LANE_MEANING,
  type BoardCard,
  type BoardDoneCard,
  type BoardLane,
  releaseLine,
  releasePending,
  type BoardRelease,
  type BoardRunCard,
  type BoardSwimlane,
} from "@/lib/board-api";
import { formatAgeShort } from "@/lib/format";
import { boardState, projectsApi, type ProjectRow } from "@/lib/projects-api";
import { cn } from "@/lib/utils";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { CoMark } from "@/shell/components/CoMark";

/**
 * THE BOARD — the third section of START · INBOX (okuro-kanban b6; owner
 * ruling 2026-10-29: a section, not a new IA leaf).
 *
 * WAITING ON YOU LEADS (owner ruling 2026-11-01, option B of the
 * okuro-ui-designer redesign). One swimlane per project that HAS an open card
 * (a swimlane is earned, never granted by registration — decision c726381f
 * point 1). Inside each swimlane the items waiting on the owner come first as
 * full-width rows: an ask is the longest text on the board (median 169 chars,
 * max 687) and in a column it showed ~39 of them. The other five lanes stay
 * cards side by side, left to right by progress — Inbox · Next · Doing ·
 * Blocked · Done (owner, 2026-10-29: "cards and side by sides").
 *
 * THE BOARD FITS THE PANE. Five equal tracks, no width floor and no sideways
 * scroller: the content pane is never horizontal (shell grammar), and a
 * 980 px floor in a 758 px pane hid Done at 1366. Nothing on it carries
 * meaning by hue; sentences render as written, never in the kit's label case.
 */

/** Which swimlanes show their cards. `base` is the last plate command — the
 *  server's per-swimlane default until the owner presses Expand / Collapse
 *  all — and `flipped` the swimlanes toggled by hand since then. Kept as a
 *  rule plus exceptions rather than a list of open projects, so a refetch (every
 *  disposition invalidates the board) never re-opens what the owner closed and
 *  a swimlane that appears later follows the rule. */
interface OpenState {
  /** The plate command this state belongs to; a newer one starts afresh. */
  n: number;
  flipped: Set<string>;
}

export function BoardView({
  expandAll = null,
}: {
  /** The plate's Expand all / Collapse all (InboxPage). `n` counts presses,
   *  so pressing the same command twice still resets hand toggles. null =
   *  follow each swimlane's server default. */
  expandAll?: { all: boolean; n: number } | null;
}) {
  const { data, isLoading, isError } = useQuery({
    // Under ["inbox"] on purpose: every disposition invalidates that key, so a
    // card acted on in a swimlane moves without a second invalidation path.
    queryKey: ["inbox", "board"],
    queryFn: () => boardApi.get(),
    staleTime: 30_000,
  });
  const dispose = useInboxDispose();
  // THE PROJECT FACTS (okuro-kanban b7) — the same read the PROJECTS page
  // makes, joined by slug. A second request, not a fatter /api/board: one
  // endpoint owns those facts, and the board never waits on it — a swimlane
  // renders its cards first and gains its header facts when this lands.
  const facts = useQuery({
    queryKey: ["projects", "board-header"],
    queryFn: () => projectsApi.list(),
    staleTime: 60_000,
  });
  const rowOf = useMemo(() => {
    const m = new Map<string, ProjectRow>();
    for (const r of facts.data?.projects ?? []) m.set(r.slug, r);
    return m;
  }, [facts.data]);

  const command = expandAll?.n ?? 0;
  const [openState, setOpenState] = useState<OpenState>({ n: command, flipped: new Set() });
  // A new plate command discards the hand toggles made under the previous one.
  const flipped = openState.n === command ? openState.flipped : new Set<string>();
  const isOpen = (s: BoardSwimlane) =>
    (expandAll ? expandAll.all : !s.collapsed) !== flipped.has(s.project);
  const toggle = (s: BoardSwimlane) => {
    const next = new Set(flipped);
    if (next.has(s.project)) next.delete(s.project);
    else next.add(s.project);
    setOpenState({ n: command, flipped: next });
  };
  const onDispose = (id: string, action: "act" | "defer" | "dismiss") =>
    dispose.mutate({ id, action });

  // ======== THE DOCK (element mode, owner 2026-11-27): the board's one bar ========
  // An inbox row or card carries no verbs: a click picks it (its title still opens it in place) and
  // the bar comes to it with Defer · Dismiss · (Solve) · Act / Open. A run card's one function, Open
  // the run, is its line too. j / k walk every card on the board; Enter runs the line's last.
  const navigate = useNavigate();
  const surfaceRef = useRef<HTMLDivElement | null>(null);
  const cards = useMemo(() => (data?.swimlanes ?? []).flatMap((s) =>
    [s.lanes.you, ...FLOW_LANES.map((l) => s.lanes[l])].flatMap((lane) => lane.cards)), [data]);
  const inboxItems = useMemo(() => cards.flatMap((c) => (c.type === "inbox" ? [c.item] : [])), [cards]);
  const runLine = (key: string): DockItem[] | null => {
    if (!key.startsWith("run:")) return null;
    const run = cards.find((c): c is BoardRunCard => c.type === "run" && `run:${c.id}` === key);
    if (!run?.href) return null;
    const href = run.href;
    return [{ id: "run:open", icon: ArrowUpRight, label: "Open the run", primary: true, member: "ui:inbox.row-actions",
      onSelect: () => navigate(href) }];
  };
  const dock = useInboxDock({ surfaceRef, items: inboxItems, onDispose, disabled: dispose.isPending, other: runLine });
  const { ref: coDock } = useCopresenceTarget("ui:inbox.row-actions", "Item functions");

  if (isLoading) return <LoadingSkeleton lines={8} />;
  if (isError || !data) {
    return (
      <EmptyState
        icon={<LayoutGrid className="h-10 w-10" />}
        title="The board could not be read"
        description="Nothing on it changed — the request failed. The Surfaced and Staging sections still work."
      />
    );
  }
  const swimlanes = data.swimlanes;
  if (swimlanes.length === 0) {
    return (
      <EmptyState
        icon={<LayoutGrid className="h-10 w-10" />}
        title="No project has an open card"
        description={`${data.off_board.count} projects are quiet. ${data.staged} items wait below the surfacing bar in Staging.`}
      />
    );
  }

  return (
    <div ref={surfaceRef} className="relative space-y-4">
      {/* ONE SUMMARY LINE, the owner's number first. */}
      <p className="text-sm tabular-nums text-fg-muted" data-testid="board-summary">
        <span className="text-fg">{data.waiting_on_you} waiting on you</span>
        {data.stale_gates > 0 && ` · ${data.stale_gates} of them over 48 h`}
        {` · ${data.totals.doing} doing · ${data.totals.other} blocked · ${data.done_this_week} done this week`}
      </p>

      {data.release && <ReleaseStrip release={data.release} />}

      <div className="space-y-2">
        <LaneHeads totals={data.totals} />
        <ul className="space-y-2" aria-label="Board swimlanes">
          {swimlanes.map((s) => (
            <Swimlane
              key={s.project || "(unassigned)"}
              lane={s}
              row={rowOf.get(s.project)}
              threshold={facts.data?.meta.stale_threshold_days}
              open={isOpen(s)}
              onToggle={() => toggle(s)}
              onDispose={onDispose}
              disabled={dispose.isPending}
              hidden={dock.hidden}
            />
          ))}
        </ul>
      </div>

      {/* SAID, NOT DROPPED — a silent omission is the ambiguity stressor
          (decision c726381f point 1); a stated one is a fact. */}
      <p className="text-sm text-fg-muted" data-testid="board-footer">
        {data.off_board.count} project{data.off_board.count === 1 ? "" : "s"} have no open card
        {" · "}
        {data.staged.toLocaleString("en-US")} item{data.staged === 1 ? "" : "s"} wait below the
        surfacing bar in Staging
        {data.older_stuck_runs > 0 &&
          ` · ${data.older_stuck_runs} stopped or failed runs older than 14 days are not shown`}
      </p>
      {dock.solveNode}
      <Dock id="board" label="Board tools" containerRef={surfaceRef} groups={[]} selection={dock.selection}
        rootRef={dock.selection ? coDock : undefined} />
    </div>
  );
}

type OnDispose = (id: string, action: "act" | "defer" | "dismiss") => void;

/** The five column heads: label · true total on one line, ≤ 3 words under it. */
function LaneHeads({ totals }: { totals: Record<BoardLane, number> }) {
  return (
    <div className="grid grid-cols-5 gap-2 px-1">
      {FLOW_LANES.map((l) => (
        <div key={l} className="min-w-0 px-1" data-column={l}>
          <div className="case-label text-2xs font-bold text-fg">
            {LANE_LABEL[l]} <span className="tabular-nums">{totals[l]}</span>
          </div>
          <div className="text-xs text-fg-muted">{LANE_MEANING[l]}</div>
        </div>
      ))}
    </div>
  );
}

function Swimlane({
  lane: s,
  row,
  threshold,
  open,
  onToggle,
  onDispose,
  disabled,
  hidden,
}: {
  lane: BoardSwimlane;
  /** The project's PROJECTS-page row; absent for "Unassigned" and until the
   *  facts read lands. */
  row?: ProjectRow;
  threshold?: number;
  open: boolean;
  onToggle: () => void;
  onDispose: OnDispose;
  disabled: boolean;
  /** rows dismissed a moment ago (their Undo is still up): not shown */
  hidden: ReadonlySet<string>;
}) {
  const name = s.project || "Unassigned";
  const you = s.lanes.you;
  const shown = (c: BoardCard) => c.type !== "inbox" || !hidden.has(c.item.id);
  // The ask IS the resume line when the project waits on the owner; it is
  // read in full in the band below, so the head does not print it twice
  // (memory c35d9708 #5).
  const askShown = you.cards.some((c) => c.type === "inbox" && c.item.kind === "ask");
  const flowCount = FLOW_LANES.reduce((n, l) => n + s.counts[l], 0);
  return (
    <li className="rounded-lg border border-border bg-surface-elevated" aria-label={name}>
      <LaneHead
        s={s}
        row={row}
        threshold={threshold}
        open={open}
        // Nothing to fold when every card waits on the owner: those rows
        // always show.
        onToggle={flowCount > 0 ? onToggle : undefined}
        showResume={!askShown}
      />
      {s.counts.you > 0 && (
        <div className="border-t border-border-subtle px-1 py-1.5">
          <div className="case-label px-2 text-2xs font-bold text-fg">
            {LANE_LABEL.you} <span className="tabular-nums">{s.counts.you}</span>
          </div>
          <div role="list" aria-label={`${name} · ${LANE_LABEL.you}`}>
            {you.cards.filter(shown).map((c) =>
              c.type === "inbox" ? (
                <InboxRow
                  key={c.item.id}
                  item={c.item}
                  layout="line"
                  dropProjectPrefix
                  onDispose={(action) => onDispose(c.item.id, action)}
                  disabled={disabled}
                />
              ) : (
                // The server sends only human-queue rows here; a run or done
                // card would still render rather than vanish.
                <Card key={cardKey(c)} card={c} onDispose={onDispose} disabled={disabled} />
              ),
            )}
          </div>
          {you.total > you.cards.length && <MoreLink swimlane={s} lane="you" />}
        </div>
      )}
      {flowCount > 0 && (
        <div className="grid grid-cols-5 gap-2 border-t border-border-subtle px-1 py-2">
          {FLOW_LANES.map((l) => (
            <div key={l} data-lane={l} className="min-w-0 space-y-1.5 px-1">
              {open ? (
                <>
                  <div className="space-y-1.5" role="list" aria-label={`${name} · ${LANE_LABEL[l]}`}>
                    {s.lanes[l].cards.filter(shown).map((c) => (
                      <Card key={cardKey(c)} card={c} onDispose={onDispose} disabled={disabled} />
                    ))}
                  </div>
                  {s.lanes[l].total > s.lanes[l].cards.length && <MoreLink swimlane={s} lane={l} />}
                </>
              ) : (
                <Count n={s.counts[l]} label={LANE_LABEL[l]} />
              )}
            </div>
          ))}
        </div>
      )}
    </li>
  );
}

/**
 * THE SWIMLANE HEAD — what /projects carries (b7), on ONE identity line plus
 * the resume line: name · state word with its dot (ages on hover) · open count
 * (staged on hover) · urgent · plan n/m · charter/path. Every word in fg or
 * fg-muted: the old chips were status hue as text (no charter 4.07, urgent
 * 3.00 on dark; LIVE 1.38 on light). Todo totals, brain rows and
 * "provisional" are one step away on the PROJECTS page — none changes the
 * next action here.
 */
function LaneHead({
  s,
  row,
  threshold,
  open,
  onToggle,
  showResume,
}: {
  s: BoardSwimlane;
  row?: ProjectRow;
  threshold?: number;
  open: boolean;
  onToggle?: () => void;
  showResume: boolean;
}) {
  const name = s.project || "Unassigned";
  const state = row ? STATE_META[boardState(row)] : null;
  const facts: string[] = [];
  if (row) {
    const urgent = row.counts.urgent_todos ?? 0;
    if (urgent > 0) facts.push(`${urgent} urgent`);
    if (row.phases.total > 0) facts.push(`plan ${row.phases.done ?? 0}/${row.phases.total}`);
    if (!row.has_charter) facts.push("no charter");
    if (!row.path_known) facts.push("no path");
  }
  const Chevron = open ? ChevronDown : ChevronRight;
  return (
    <div className="flex flex-col gap-1 px-3 py-2">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h2 className="min-w-0 text-base font-medium text-fg">
          {onToggle ? (
            // The toggle is only the name: the resume line's own more/less is
            // a button, and a button may not sit inside another.
            <button
              type="button"
              onClick={onToggle}
              aria-expanded={open}
              className="flex min-w-0 items-center gap-2 rounded text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/50"
            >
              <Chevron className="size-4 shrink-0 self-center text-fg-muted" aria-hidden="true" />
              <span className="truncate">{name}</span>
            </button>
          ) : (
            <span className="block truncate">{name}</span>
          )}
        </h2>
        {row && state && (
          <span className="flex items-center gap-1.5 text-xs text-fg-muted">
            <StateDot row={row} threshold={threshold} />
            <span className="case-label">{state.label}</span>
          </span>
        )}
        <span
          className="whitespace-nowrap text-xs tabular-nums text-fg-muted"
          title={`${s.staged} staged below the surfacing bar`}
        >
          {s.total} open
        </span>
        {facts.length > 0 && (
          <span className="text-xs tabular-nums text-fg-muted">{facts.join(" · ")}</span>
        )}
      </div>
      {row && showResume && (
        <div className="pl-6" data-testid="swimlane-resume">
          <ResumeOrAbsence progress={row.progress} />
        </div>
      )}
      {row?.progress?.blockers && (
        <div className="flex gap-2 pl-6">
          <TriangleAlert className="mt-1 size-3.5 shrink-0 text-warning" aria-hidden="true" />
          <p className="min-w-0 text-sm break-words text-fg">{row.progress.blockers}</p>
        </div>
      )}
    </div>
  );
}

/** Collapsed: the count sits where the cards would — same column. */
function Count({ n, label }: { n: number; label: string }) {
  return (
    <span className={cn("block px-1 text-sm tabular-nums", n > 0 ? "text-fg" : "text-fg-muted")}>
      <span className="sr-only">{label} </span>
      {n > 0 ? (
        n
      ) : (
        <>
          <span className="sr-only">0</span>
          <span aria-hidden="true">·</span>
        </>
      )}
    </span>
  );
}

function cardKey(c: BoardCard): string {
  return c.type === "inbox" ? c.item.id : `${c.type}:${c.id}`;
}

function Card({
  card,
  onDispose,
  disabled,
}: {
  card: BoardCard;
  onDispose: OnDispose;
  disabled: boolean;
}) {
  if (card.type === "run") return <RunCard run={card} />;
  if (card.type === "done") return <DoneCard done={card} />;
  return (
    <InboxRow
      item={card.item}
      layout="card"
      dropProjectPrefix
      onDispose={(action) => onDispose(card.item.id, action)}
      disabled={disabled}
    />
  );
}

/** Shared frame of the two read-only cards — the inbox card's anatomy: title
 *  first, one quiet foot line. */
function PlainCard({
  title,
  foot,
  href,
  quiet = false,
  coKey,
  elementKey,
}: {
  title: string;
  foot: string;
  href?: string;
  quiet?: boolean;
  /** co-presence: the entity this card is (`task:<id>`, `todo:<id>`) */
  coKey: string;
  /** the board Dock's key for this card (its Open the run is the Dock's line) */
  elementKey?: string;
}) {
  const { ref: coRef } = useCopresenceTarget(coKey);
  return (
    // the listitem of its lane, the card inside it: a card with a run to open is an element of the
    // board's Dock (its line: Open the run) — a tile, which a lane's list could not hold as an item
    <div ref={coRef} role="listitem">
    <div
      className="flex flex-col gap-1 rounded-md border border-border-subtle bg-surface-subtle px-2 py-1.5"
      {...(href && elementKey ? dockRow(elementKey, { shape: "tile" }) : {})}
    >
      <span className={cn("line-clamp-3 text-sm", quiet ? "text-fg-muted" : "text-fg")} title={title}>
        {title}
      </span>
      {/* The foot WRAPS rather than truncates: at 1366 a column is 142 px and
          "Run · completed partial · 3d" cut to "Run · co…" hid the status and
          the age — the two facts the line exists for. */}
      <div className="flex items-start gap-2 text-xs text-fg-muted">
        <span className="min-w-0">{foot}</span>
        <CoMark entity={coKey} />
      </div>
    </div>
    </div>
  );
}

function RunCard({ run }: { run: BoardRunCard }) {
  // "completed_partial" is the producer's enum; the board says it in words.
  const status = run.status.replace(/_/g, " ");
  const runs = run.runs && run.runs > 1 ? ` · ${run.runs} runs` : "";
  return (
    <PlainCard
      title={run.title}
      foot={`Run · ${status} · ${formatAgeShort(run.at)}${runs}`}
      href={run.href}
      quiet={run.status === "done"}
      coKey={`task:${run.id}`}
      elementKey={`run:${run.id}`}
    />
  );
}

function DoneCard({ done }: { done: BoardDoneCard }) {
  return <PlainCard title={done.title} foot={`Done · ${formatAgeShort(done.at)}`} quiet coKey={`todo:${done.id}`} />;
}

function MoreLink({ swimlane, lane }: { swimlane: BoardSwimlane; lane: BoardLane }) {
  const rest = swimlane.lanes[lane].total - swimlane.lanes[lane].cards.length;
  // Open work lives in the Inbox's bare address (its first section), filtered
  // to this project; runs and finished work have no inbox row, so their "more"
  // goes to WORK · TASKS. "—" is the inbox page's own token for "no project".
  const project = swimlane.project || "—";
  const href =
    lane === "done" || lane === "other"
      ? "/work/tasks"
      : `/start/inbox?project=${encodeURIComponent(project)}`;
  return (
    <Link to={href} className="block px-2 text-sm text-fg-muted underline-offset-2 hover:underline">
      {rest} more
    </Link>
  );
}

/**
 * THE RELEASE STRIP — decision 6: a strip, not a lane (a lane is dead pixels
 * ~360 days a year) and not a swimlane. CONDITIONAL: it renders only while
 * something about the release is pending — a written commit not pushed, dev
 * work the release does not carry yet, or a gate that found something. Facts
 * only, in sentence case; no colour escalates with age (decision 4).
 */
function ReleaseStrip({ release }: { release: BoardRelease }) {
  if (!releasePending(release)) return null;
  return (
    <div
      className="flex flex-wrap items-baseline gap-x-2 gap-y-1 rounded-md border border-border-subtle bg-surface-subtle px-3 py-2"
      data-testid="release-strip"
      role="status"
    >
      <span className="case-label text-2xs font-bold text-fg">Release</span>
      <span className="text-sm tabular-nums text-fg-muted">{releaseLine(release).join(" · ")}</span>
    </div>
  );
}
