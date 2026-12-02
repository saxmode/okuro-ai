import { useMemo, useRef, useState } from "react";
import { useInboxImpression } from "@/components/inbox/use-inbox-impression";
import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import { Inbox } from "lucide-react";
import { Segmented } from "@/components/ui/segmented";
import { BandFilter, type BandFilterChip } from "@/components/ui/band-filter";
import { EmptyState } from "@/components/ui/empty-state";
import { LoadingSkeleton } from "@/components/ui/loading-skeleton";
import { RowGroups } from "@/components/ui/row-groups";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { InboxRow, KIND_LABEL, KIND_ORDER } from "@/components/inbox/InboxRow";
import { ASK_GROUPS } from "@/components/inbox/ask-groups";
import { useInboxDispose } from "@/components/inbox/use-inbox-dispose";
import { inboxApi, type InboxItem, type InboxKind, type InboxState } from "@/lib/inbox-api";
import { sectionSlugs } from "@/shell/views/sections";
import type { LeafViewProps } from "@/shell/views/registry";
import { useSectionTitle } from "@/shell/components/PageTitle";
import { SectionSwitch } from "@/shell/components/SectionSwitch";
import { Button } from "@/components/ui/button";
import { BoardView } from "@/components/board/BoardView";
import { Dock } from "@/components/ui/dock";
import { useInboxDock } from "@/components/inbox/inbox-dock";
import { useCopresenceTarget } from "@/shell/chat/copresence";

// Sentinel project value for inbox rows with no project association, so the
// unscoped items stay filterable as an explicit choice (`?project=—`).
const NO_PROJECT = "—";
/** The rows while nothing has answered — one stable array (see `rawItems`). */
const NO_ITEMS: InboxItem[] = [];
/** The project Select's "no filter" value (a Select item cannot be empty). */
const ALL_PROJECTS = "__all__";


/**
 * /inbox — unified, ranked, deduped attention surface.
 *
 * Consumes the live backend (okuro.sense.inbox): every actionable item —
 * continuations, tasks, signals, research, reminders, forgotten threads —
 * projected into one queue ordered by salience DESC. Per-row disposition
 * (act / defer / dismiss) writes back via POST /api/inbox/{id}/dispose.
 *
 * Additive surface — runs alongside the legacy Todos / Signals / Reminders
 * tabs until they are retired in a later step.
 */

// The two surfacing partitions the page toggles between, plus the board — the
// same open work regrouped by project and lane (okuro-kanban b6).
type InboxView = Extract<InboxState, "surfaced" | "staging"> | "board";

/** Rows the LIST renders. Since the list groups by what an item asks of you
 *  (2026-11-21), it needs the whole partition: at 50, a decision ranked 51st
 *  was missing from "Needs a decision". The surfacing gate keeps surfaced at
 *  ~40–70 rows (per-kind caps, sense/inbox/reducer.py). */
const LIST_LIMIT = 200;

/**
 * Rows the COUNTING fetch asks for, and why it is not the same number.
 *
 * R7 (372ccdb2) — "a capped list shows the TRUE TOTAL, never the cap; unknown
 * values render as a dash". The counts used to come from a `limit=50` fetch,
 * so every chip described the first fifty rows rather than the partition.
 * Measured live on 2026-09-15, kit `standard`:
 *
 *     GET /api/inbox?state=surfaced&limit=50   50 rows, 7 kinds
 *     GET /api/inbox?state=surfaced&limit=200  60 rows, 9 kinds
 *
 * So `All` read 50 against a real 60, `Signal` read 1 against 5, `Reminder` 9
 * against 11, and `Research` and `Forgotten` read **0 while the partition held
 * 3 and 1** — those kinds were cut off below the cap, so the chips stated as
 * fact that there was nothing there.
 *
 * 200 IS THE SERVER'S OWN CEILING, not a guess: `_LIMIT_CAP` in
 * `okuro/sense/inbox/__init__.py` clamps silently, measured — `limit=201` and
 * `limit=500` both answer 200 rows. So a fetch that comes back with exactly
 * 200 rows may be complete or may be truncated, and the honest reading of an
 * ambiguous number is that it is UNKNOWN. That is the dash, and STAGING is
 * live proof it fires: 200 rows at `limit=200`.
 *
 * WHAT THIS IS NOT. It is not the real fix. The real fix is one count query on
 * the server — `SELECT kind, COUNT(*) … GROUP BY kind` — which would give true
 * totals at every size AND delete this second fetch. Two costs argue for it and
 * both are measured: the endpoint runs one `inbox_detail` lookup per row, so
 * this asks for 200 detail resolutions to render nine numbers (3 ms today, but
 * it scales with the table); and `log_impression` writes one row per GET, so
 * the counting fetch already tells `inbox_impressions` that 200 items were
 * "seen" when 50 were rendered. That is a backend change and it is the owner's
 * call — carried as a question, not taken here.
 */
const COUNT_LIMIT = 200;

/**
 * THE PARTITION IS A SECTION, so it lives in `?view=` and not in `useState`.
 *
 * Resolved from the declared list rather than pinned, the rule
 * `mounts/work-tasks.tsx:46` states: inserting a section above STAGING must not
 * silently start rendering the other partition.
 */
const SECTION_OF: Record<InboxView, number> = {
  surfaced: Math.max(0, sectionSlugs("start", "inbox").indexOf("surfaced")),
  staging: Math.max(0, sectionSlugs("start", "inbox").indexOf("staging")),
  board: Math.max(0, sectionSlugs("start", "inbox").indexOf("board")),
};
const VIEW_OF_SECTION = (index: number): InboxView =>
  index === SECTION_OF.staging ? "staging" : index === SECTION_OF.board ? "board" : "surfaced";

/**
 * THREE SUB-STATES, ALL THREE ADDRESSABLE — ruled S1/S2, 2026-09-15.
 *
 * Before this pass all three lived in `useState`: the Inbox/Staging partition,
 * the kind facet, and the project facet — and `?project=` was read ONCE on
 * mount and never written back, so a deep link worked and then the URL lay
 * about what was on screen from the first chip click onward.
 *
 *   partition -> `?view=surfaced|staging`, because it is a different SET of
 *                rows, which is what a section is. The prop comes from the
 *                router; `onSelectView` navigates.
 *   kind      -> `?kind=<kind>`, a facet over one set.
 *   project   -> `?project=<slug>`, likewise, and already inbound-only today.
 *
 * `onSelectView` IS ABSENT OUTSIDE THE SHELL and for a pane on its way out
 * (`TopicBar.tsx:429`), so the partition keeps a local fallback. Without it
 * `?embed=1`, `/onboarding` and every unit test would render a control that
 * does nothing — the same reason `pane-active`'s default is `true`.
 *
 * FACETS WRITE WITH `replace`, the section pushes. Fifty chip clicks are not
 * fifty places you meant to come back to; a partition switch is.
 */
export function InboxPage({ view: section, onSelectView }: Partial<LeafViewProps> = {}) {
  const [searchParams, setSearchParams] = useSearchParams();
  const [localSection, setLocalSection] = useState(0);
  const sectionIndex = section ?? localSection;
  const view = VIEW_OF_SECTION(sectionIndex);
  const selectSection = (index: number) => {
    if (onSelectView) onSelectView(index);
    else setLocalSection(index);
  };
  // The board's plate command (Expand all / Collapse all). `n` counts presses
  // so the board can tell a new command from a re-render.
  const [boardExpand, setBoardExpand] = useState<{ all: boolean; n: number } | null>(null);

  /** Merge one facet into the query. Never replaces the whole string — that is
   *  the mistake `work-gantt.tsx:247` is the enumerated instance of (p2 Q2). */
  const setFacet = (key: "kind" | "project", value: string | null) => {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (value == null) next.delete(key);
        else next.set(key, value);
        return next;
      },
      { replace: true },
    );
  };

  // A `?kind=` the vocabulary does not contain is IGNORED rather than sent to
  // the server. An unknown kind would refetch, match nothing, and render an
  // empty queue that looks like an empty inbox — a typo reading as news.
  const rawKind = searchParams.get("kind");
  const kindFilter: InboxKind | null =
    rawKind && (KIND_ORDER as string[]).includes(rawKind)
      ? (rawKind as InboxKind)
      : null;
  const setKindFilter = (next: InboxKind | null) => setFacet("kind", next);

  const projectFilter = searchParams.get("project");
  const setProjectFilter = (next: string | null) => setFacet("project", next);

  // The board fetches its own aggregate; the two list fetches below serve the
  // partitions only and stay idle while the board is on screen.
  const isBoard = view === "board";
  const listState: InboxState = isBoard ? "surfaced" : view;
  const { data, isLoading } = useQuery({
    queryKey: ["inbox", listState, kindFilter],
    queryFn: () =>
      inboxApi.list({
        kind: kindFilter ?? undefined,
        state: listState,
        limit: LIST_LIMIT,
      }),
    enabled: !isBoard,
  });

  // Project filter is applied client-side over the already-loaded (kind +
  // view filtered) rows so kind AND project compose without a refetch.
  // ONE empty array, not a new `[]` per render: `projectOptions` derives from
  // it and the plate's header memo depends on that, so a fresh array while
  // loading republished the plate on every render — a render loop (measured
  // 2026-11-21: the page test hung).
  const rawItems = data?.inbox ?? NO_ITEMS;
  /** The projects on the loaded rows, most items first, for the band's filter. */
  const projectOptions = useMemo(() => {
    const n = new Map<string, number>();
    for (const it of rawItems) n.set(it.project ?? NO_PROJECT, (n.get(it.project ?? NO_PROJECT) ?? 0) + 1);
    return [...n.entries()].sort((a, b) => b[1] - a[1]);
  }, [rawItems]);
  const items = useMemo(
    () =>
      projectFilter == null
        ? rawItems
        : rawItems.filter((it) => (it.project ?? NO_PROJECT) === projectFilter),
    [rawItems, projectFilter],
  );

  // THE VIEW, stated by the pane that shows it — once per activation, never
  // by the reads above or below (useInboxImpression). The board is a
  // different aggregate and logs nothing, as before.
  useInboxImpression("inbox", data ? items.map((it) => it.id) : undefined, {
    state: listState,
    kind: kindFilter,
    enabled: !isBoard,
  });

  // Counts per kind for the filter chips. Computed from the unfiltered
  // (kind="All") fetch for the active view so the badges stay stable while
  // a facet is active.
  const { data: allData } = useQuery({
    queryKey: ["inbox", listState, null, COUNT_LIMIT],
    queryFn: () => inboxApi.list({ state: listState, limit: COUNT_LIMIT }),
    enabled: !isBoard,
  });
  const counts = useMemo(() => {
    const acc: Record<string, number> = {};
    for (const it of allData?.inbox ?? []) {
      acc[it.kind] = (acc[it.kind] ?? 0) + 1;
    }
    return acc;
  }, [allData]);

  // R7. `null` = the number is not knowable from this fetch, which is true in
  // two cases: nothing has answered yet, and the answer came back at exactly
  // the server's ceiling so it may be truncated. Both render a dash rather
  // than a zero — a chip reading 0 is a claim, and it was a false one.
  const countsAreTotals =
    allData !== undefined && allData.inbox.length < COUNT_LIMIT;
  const totalCount = countsAreTotals ? allData.inbox.length : null;
  const countFor = (kind: InboxKind): number | null =>
    countsAreTotals ? (counts[kind] ?? 0) : null;

  const dispose = useInboxDispose();
  // ======== THE DOCK (element mode, owner 2026-11-27; Q1 A): the queue's one bar ========
  // A row carries no verbs: a click picks it (its title still opens it in place), and the bar comes
  // to it with Defer · Dismiss · (Solve) · Act / Open. j / k walk the queue; Enter runs the last.
  const surfaceRef = useRef<HTMLDivElement | null>(null);
  const dock = useInboxDock({
    surfaceRef,
    items,
    onDispose: (id, action) => dispose.mutate({ id, action }),
    disabled: dispose.isPending,
  });
  const { ref: coRowActions } = useCopresenceTarget("ui:inbox.row-actions", "Item functions");

  const kindOptions = useMemo(
    () => [
      { value: null as InboxKind | null, label: "All", count: totalCount },
      ...KIND_ORDER.map((k) => ({
        value: k as InboxKind | null,
        label: KIND_LABEL[k],
        count: countFor(k),
      })),
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps -- countFor closes
    // over `counts` and `countsAreTotals`, both listed.
    [counts, countsAreTotals, totalCount],
  );

  // Best salience per kind among the rows actually on screen. The row's bar
  // fills against its own kind's peak, because salience is not comparable
  // across kinds (ceilings differ ~35x by TYPE_WEIGHT/GRAVITY). Recomputed
  // from the filtered list, so the bar always describes what is in view.
  const peerMaxByKind = useMemo(() => {
    const peaks: Partial<Record<InboxKind, number>> = {};
    for (const it of items) {
      const best = peaks[it.kind];
      if (best === undefined || it.salience > best) peaks[it.kind] = it.salience;
    }
    return peaks;
  }, [items]);

  /**
   * What the list is showing, which is NOT the same as what the partition
   * holds. The list asks for 50 and the surfaced partition has 60, so "50
   * ranked items" was the cap printed as a quantity — the same R7 fault as
   * the chips, one line lower. The total is only quoted when it IS the scope
   * on screen: a project facet filters client-side over the fetched rows, so
   * no server total describes it.
   */
  const listCapped = rawItems.length >= LIST_LIMIT;
  const scopeTotal =
    projectFilter != null ? null : kindFilter != null ? countFor(kindFilter) : totalCount;
  const listLabel = isLoading
    ? "Loading…"
    : listCapped && typeof scopeTotal === "number"
      ? `${items.length} of ${scopeTotal} ranked items`
      : listCapped
        ? `${items.length} shown (the list stops at ${LIST_LIMIT})`
        : `${items.length} ranked item${items.length === 1 ? "" : "s"}`;

  const subtitle = isBoard
    ? "Every open item, one swimlane per project that has one — what waits on you first, then left to right by progress"
    : "Below the bar — staged items not yet surfaced";

  /* THE LIST'S GROUPS AND ITS LEAD (owner, 2026-11-21, option A). The lead
     answers the collection's question — what needs me? — from the rows on
     screen, so a filter changes it with the list. */
  const groups = useMemo(
    () =>
      ASK_GROUPS.map((g) => {
        const rows = items.filter((it) => g.kinds.includes(it.kind) && !dock.hidden.has(it.id));
        if (g.key === "decide") rows.sort((a, b) => Number(b.kind === "gate") - Number(a.kind === "gate"));
        return { ...g, rows };
      }),
    [items, dock.hidden],
  );
  const nOf = (key: string) => groups.find((g) => g.key === key)?.rows.length ?? 0;
  const nGates = items.filter((it) => it.kind === "gate").length;
  const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;
  const lead =
    view === "staging"
      ? subtitle
      : [
          nOf("decide") > 0
            ? `${plural(nOf("decide"), "item needs", "items need")} a decision from you${
                nGates > 0 ? ` — ${plural(nGates, "gate blocks", "gates block")} a run` : ""
              }.`
            : "Nothing needs a decision from you.",
          nOf("do") > 0 ? `${nOf("do")} to do.` : "",
          nOf("know") > 0 ? `${nOf("know")} for your information.` : "",
        ]
          .filter(Boolean)
          .join(" ");

  /**
   * THE TWO FILTER GROUPS ARE ONE ITEM NOW — D7, the owner 2026-09-17.
   *
   * *"the filter groups COLLAPSE into ONE item labelled 'Filter'; on click it
   * takes the full width and shows all filter elements; on collapse only the
   * ACTIVE filters stay visible."*
   *
   * WHAT IT COST BEFORE, measured at 1366: these two `Segmented` groups laid
   * out 1085.2px of controls into an 840px band, and `.c-band{overflow:clip}`
   * simply removed 245.2px of filters with nothing on screen saying so. R7's
   * shrink stopped the clip by making them wrap, which then spent the TITLE —
   * the heading was offered 60.53px for a 95px word. Neither is a filter
   * problem; both are ten facets asking for a row that does not exist.
   *
   * A CHIP IS SHOWN ONLY WHERE THE FACET IS NOT ITS DEFAULT, which is the
   * difference between "what is filtered" and "what is selected". `All` is
   * the unfiltered queue — printing it as an active filter would make the
   * collapsed item claim a filter on a page with none, and the whole point of
   * collapsing is that the item says what is on.
   *
   * THE SECTION IS NOT A FILTER (board redesign 2026-11-01, research B1-B4).
   * Surfaced · Staging · Board are different SETS of rows, so they are the
   * leaf's view tabs (`SectionSwitch`, options from `sectionsFor`) — not a
   * hand-typed switch inside the Filter that then printed "Board" as an
   * active filter chip.
   */
  // CO-PRESENCE: the controls okuro can SHOW here (ui_point targets).
  const { ref: coSectionsRef } = useCopresenceTarget("ui:inbox.sections", "Surfaced, staging or board");
  const { ref: coExpandRef } = useCopresenceTarget("ui:inbox.expand", "Open every board lane");
  const { ref: coProjectsRef } = useCopresenceTarget("ui:inbox.projects", "Filter by project");
  const { ref: coQueueRef } = useCopresenceTarget("ui:inbox.queue", "The ranked queue");
  const { ref: coGroupsRef } = useCopresenceTarget("ui:inbox.groups", "Inbox groups");

  const activeChips = useMemo<BandFilterChip[]>(
    () => [
      ...(kindFilter ? [{ key: "kind", label: KIND_LABEL[kindFilter] }] : []),
      ...(projectFilter ? [{ key: "project", label: projectFilter === NO_PROJECT ? "No project" : projectFilter }] : []),
    ],
    [kindFilter, projectFilter],
  );

  /* MEMOISED HERE BECAUSE THE DEPENDENCIES LIVE HERE — `useSectionTitle` keys
     on the slot's identity and deliberately does not guess at a dependency list
     for state it cannot see (`PageTitle.tsx`). The disclosure's OPEN state is
     deliberately NOT in this list: it lives inside `BandFilter`, so opening the
     panel is a local re-render rather than a republished slot. */
  const header = useMemo(
    () => ({
      actions: (
        <>
          <SectionSwitch
            topic="start"
            leaf="inbox"
            view={sectionIndex}
            onSelectView={selectSection}
            ariaLabel="Inbox sections"
            rootRef={coSectionsRef}
          />
          {isBoard ? (
            // The board's one control lives in the plate, not in its body
            // (research B5). Labelled by what the press will do.
            <Button
              ref={coExpandRef}
              variant="ghost"
              size="xs"
              onClick={() =>
                setBoardExpand((e) => ({ all: !(e?.all ?? false), n: (e?.n ?? 0) + 1 }))
              }
            >
              {boardExpand?.all ? "Collapse all" : "Expand all"}
            </Button>
          ) : (
            // The kind facet filters a ranked list; the board groups by
            // project and lane instead, so the facet has nothing to act on.
            <BandFilter chips={activeChips} ariaLabel="Inbox filters">
              <Segmented<InboxKind | null>
                ariaLabel="Filter inbox by kind"
                value={kindFilter}
                onChange={setKindFilter}
                options={kindOptions}
              />
              {/* THE PROJECT FILTER JOINED THE KIND FILTER (owner, 2026-11-21,
                  option A): the chip block above the list took a third of a
                  phone screen and was a second filter beside this one. */}
              <div>
                <Select
                  value={projectFilter ?? ALL_PROJECTS}
                  onValueChange={(v) => setProjectFilter(v === ALL_PROJECTS ? null : v)}
                >
                  <SelectTrigger ref={coProjectsRef} aria-label="Project" className="w-field-sm">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={ALL_PROJECTS}>All projects</SelectItem>
                    {projectOptions.map(([p, n]) => (
                      <SelectItem key={p} value={p}>
                        {p === NO_PROJECT ? "No project" : p} · {n}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </BandFilter>
          )}
        </>
      ),
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [sectionIndex, kindFilter, kindOptions, activeChips, isBoard, boardExpand, coSectionsRef, coExpandRef, projectFilter, projectOptions, coProjectsRef],
  );
  useSectionTitle(header);

  // Sentence case for the lead line: kit `standard` uppercases every .type-*
  // role, and a sentence in capitals reads as a shout, not a rule.
  if (isBoard) {
    return (
      <div className="page-shell space-y-4">
        <p className="text-sm text-fg-muted">{subtitle}</p>
        <BoardView expandAll={boardExpand} />
      </div>
    );
  }

  return (
    <div ref={surfaceRef} className="page-shell relative space-y-6">
      {/* R1 (86b8f1f0) — THE LEAF TITLE IS THE SHELL'S; this block's lead says
          what needs you (collection template, owner 2026-11-21, option A) and
          the line under it how much is on screen. View switch, kind and
          project filters are on the plate. */}
      <div className="flex flex-col gap-1">
        <p className="type-body text-fg-muted max-w-[var(--prose-max)]" data-testid="inbox-lead">
          {isLoading ? "Loading…" : lead}
        </p>
        <p className="type-small text-fg-muted">{listLabel}</p>
      </div>

      {isLoading ? (
        <LoadingSkeleton lines={6} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={<Inbox className="h-10 w-10" />}
          title={view === "staging" ? "Staging empty" : "Inbox clear"}
          description={
            view === "staging"
              ? "Nothing is waiting below the bar. New items land here before the surfacing gate promotes the high-value ones to the Inbox."
              : "Nothing needs your attention right now. High-value signals, tasks, and continuations surface here as the system finds them."
          }
        />
      ) : (
        <div ref={coQueueRef} role="list" aria-label="Inbox items">
          {/* The "+ more" controls RowGroups draws are this group's members. */}
          <div ref={coGroupsRef} data-okuro-members={'button[data-okuro-member="ui:inbox.groups"]'}>
          <RowGroups
            testId="inbox-groups"
            memberKey="ui:inbox.groups"
            groups={groups.map((g) => ({
              key: g.key,
              label: g.label,
              meta: g.key === "decide" && nGates > 0 ? `${g.rows.length} · gates first` : `${g.rows.length}`,
              items: g.rows,
              preview: g.preview,
              moreNoun: g.moreNoun,
            }))}
            renderItem={(item) => (
              <InboxRow
                key={item.id}
                item={item}
                layout="two-line"
                dropProjectPrefix
                peerMax={peerMaxByKind[item.kind]}
                onDispose={(action) => dispose.mutate({ id: item.id, action })}
                disabled={dispose.isPending}
              />
            )}
          />
          </div>
        </div>
      )}
      {dock.solveNode}
      <Dock id="inbox" label="Inbox tools" containerRef={surfaceRef} groups={[]} selection={dock.selection}
        rootRef={dock.selection ? coRowActions : undefined} />
    </div>
  );
}
