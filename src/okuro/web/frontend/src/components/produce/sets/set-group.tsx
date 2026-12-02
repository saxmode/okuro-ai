// <!-- AGENT_HEADER
// role: code
// purpose: Prompt Sets P5 — a run's Made GROUP (okuro-produce plan 98062cf7 §3
//   step 7 and its actions; owner decisions 119d44b4 Q2, a6f9ceed, 06513cc2).
//   THE GRID IS GENERIC: useGridAxes, AxisPicker, ValueFilters and
//   AttributeGrid take axes as any per-row attribute (lib/set-group GridAxis:
//   a key, its name, a label per value); SetGroup passes the run's sets, a
//   later compare-across-models view can pass "model" the same way.
//   GroupWords: the run's words with each set's name in its place (Made's run
//   heading shows them — made-tab RunGroup). SetGroup: the run's rows (GET /runs/{id}, the
//   result of each row by its asset id) as a grid by any two of its sets
//   (rows × columns), value filter chips per set ("all owls"), each tile the
//   ordinary Made tile; a click opens the side-by-side lightbox (rows = the
//   rows set's values, cells = the columns set's); rows not made yet, making
//   or failed say so. Tick results, then "Save their <set> as a list" (POST
//   /lists/from-group with exactly the ticked asset ids). "Roll again" on a
//   finished group asks first for a NEW run: the group's frozen words and
//   list items, a new pick seed drawn here, a new image seed at the yes —
//   the card says "new picks, new image seed"; never run without the yes.
//   There is no "Try failed rows again": P3's propose cannot name rows
//   already said yes to (it starts at the run's count, propose.py:469) and
//   the slice loop never resubmits a failed row (make_batch.py:135). "More like this" and "Change…" stay on each
//   result's own Made card. A tile is an element of Made's Dock (element mode,
//   owner 2026-11-27): a click opens the lightbox and picks it, and the Dock at it
//   holds Tick · Open the card — the tile carries no checkbox or button; a ticked
//   one shows a ring and a tick. Model chips: a run over several models
//   (RunView.engines, each row's `engine`) gets "Model" as one more axis and
//   says each model's Recipe version; its names come from the run. Nothing
//   here names a Module, a model or a list in code.
// index: GroupWords | rollAgainBody | ROLL_AGAIN_NOTE | useGridAxes
//   | AxisPicker | ValueFilters | AttributeGrid | SetGroup | GroupTile | TickBar
// AGENT_HEADER_END -->
import { Fragment, useMemo, useState, type ReactNode } from "react";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Check, Dices, Loader2, PanelTop, SquareCheck } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useDockElement } from "../produce-dock";
import { toast } from "@/components/ui/toast";
import { cn } from "@/lib/utils";
import {
  madeApi, promptSetsApi, type MadeItem, type PromptModel, type ProposeBody, type RunRow,
  type RunView,
} from "@/lib/make-api";
import { resultNouns } from "@/lib/make-words";
import { newPickSeed, setOrder, setSlot } from "@/lib/prompt-sets";
import {
  MODEL_AXIS, NONE, axisValues, defaultAxes, filterRows, gridOf, lightboxRows, modelAxis, multiplies,
  rowLabel, runRowCell, setAxes, valueKey, withModel, type Attributed, type Filters,
  type GridAxis, type GroupGrid,
} from "@/lib/set-group";
import { MadeThumb } from "../made-thumb";
import { CompareRowsLightbox } from "../compare-lightbox";
import { LISTS_KEY } from "./lists-query";
import { RunConfirm, RunLine, useRunFlow } from "./run-confirm";
import { errorParts } from "@/lib/error-toast";

const ACTIVE = new Set(["running", "paused"]);
/** The compact field the produce screens use (rule-editor, new-for-you). */
const PICK = "max-w-48 rounded border border-border bg-transparent px-1.5 py-0.5 text-sm text-fg";

/** The words with each set's name in its place, painted like its chip. */
export function GroupWords({ prompt }: { prompt: Pick<PromptModel, "segments" | "sets"> }) {
  const names = new Map(prompt.sets.map((s) => [s.id, s.name || s.id]));
  return (
    <>
      {prompt.segments.map((seg, i) =>
        seg.set !== undefined ? (
          <span key={i} data-set={seg.set}
            className="rounded-sm border bg-surface-subtle px-1 text-fg"
            style={{ borderColor: `var(--${setSlot(prompt, seg.set)})` }}>
            {names.get(seg.set) ?? seg.set}
          </span>
        ) : (
          <span key={i}>{seg.text}</span>
        ),
      )}
    </>
  );
}

/** The ask-first body of "Roll again": the group's frozen words and list
 *  items as they were, a NEW pick seed; the yes then draws a new image seed
 *  (P3's freeze). "every" and "fixed" sets stay as they are. */
export function rollAgainBody(run: RunView): ProposeBody | null {
  if (!run.prompt) return null;
  // model chips: the same models again (from the run when its Prompt does not carry them)
  const engines = run.prompt.engines ?? (run.engines?.length ? run.engines.map((e) => e.engine) : undefined);
  return {
    prompt: { ...run.prompt, pick_seed: newPickSeed(), layout: {}, ...(engines ? { engines } : {}) },
    lists: Object.entries(run.lists ?? {}).map(([id, l]) => ({ id, name: l.name, items: [...l.items] })),
    module: run.module,
    quality: run.quality,
  };
}

/** What Roll again changes, said plainly on its ask-first card (plan §3). */
export const ROLL_AGAIN_NOTE =
  "Roll again: new picks, new image seed — a new group. Every and fixed sets stay as they are.";

// --- the grid by any per-row attribute ---------------------------------------------
// Generic on purpose: an axis is a GridAxis (an attribute key, its name, how a
// value reads) and a row is anything Attributed. SetGroup passes a run's sets;
// a later compare-across-models view can pass "model" the same way.

/** Which two axes the grid shows: the person's pick, else `defaults`.
 *  Picking on one side the axis the other side shows swaps them. */
export function useGridAxes(axes: readonly GridAxis[], defaults: { rowsBy: string; colsBy: string }) {
  const [rowsPick, setRowsPick] = useState<string | null>(null);
  const [colsPick, setColsPick] = useState<string | null>(null);
  const rowsBy = rowsPick ?? defaults.rowsBy;
  const colsBy = colsPick ?? (defaults.colsBy === rowsBy ? NONE : defaults.colsBy);
  const pickRows = (key: string) => {
    if (key === colsBy) setColsPick(rowsBy);
    setRowsPick(key);
  };
  const pickCols = (key: string) => {
    if (key !== NONE && key === rowsBy) {
      // the same axis on both: rows take the other one (or there is no second axis)
      const other = colsBy !== NONE ? colsBy : axes.find((a) => a.key !== key)?.key;
      if (!other) {
        setColsPick(NONE);
        return;
      }
      setRowsPick(other);
    }
    setColsPick(key);
  };
  const axisOf = (key: string) => axes.find((a) => a.key === key) ?? null;
  return {
    rowsBy, colsBy, pickRows, pickCols,
    rowsAxis: axisOf(rowsBy),
    colsAxis: colsBy === NONE ? null : axisOf(colsBy),
  };
}

/** The Rows and Columns pickers ("—" = one column). */
export function AxisPicker({
  axes,
  rowsBy,
  colsBy,
  onRows,
  onCols,
}: {
  axes: readonly GridAxis[];
  rowsBy: string;
  colsBy: string;
  onRows: (key: string) => void;
  onCols: (key: string) => void;
}) {
  return (
    <>
      <label className="flex items-center gap-2">
        <span className="text-fg-muted">Rows</span>
        <select className={PICK} aria-label="Rows" value={rowsBy} onChange={(e) => onRows(e.target.value)}>
          {axes.map((a) => <option key={a.key} value={a.key}>{a.name}</option>)}
        </select>
      </label>
      <label className="flex items-center gap-2">
        <span className="text-fg-muted">Columns</span>
        <select className={PICK} aria-label="Columns" value={colsBy} onChange={(e) => onCols(e.target.value)}>
          <option value={NONE}>—</option>
          {axes.map((a) => <option key={a.key} value={a.key}>{a.name}</option>)}
        </select>
      </label>
    </>
  );
}

/** A row of value chips per axis with more than one value ("all owls"). */
export function ValueFilters({
  rows,
  axes,
  filters,
  onChange,
}: {
  rows: readonly Attributed[];
  axes: readonly GridAxis[];
  filters: Filters;
  onChange: (next: Filters) => void;
}) {
  const toggle = (attr: string, key: string) => {
    const now = filters[attr] ?? [];
    onChange({ ...filters, [attr]: now.includes(key) ? now.filter((k) => k !== key) : [...now, key] });
  };
  const filtering = Object.values(filters).some((k) => k.length > 0);
  return (
    <div className="space-y-1" aria-label="Filter">
      {axes.map((a) => {
        const values = axisValues(rows, a);
        if (values.length < 2) return null;
        const on = filters[a.key] ?? [];
        return (
          <div key={a.key} role="group" aria-label={`Only some ${a.name}`}
            className="flex flex-wrap items-center gap-1">
            <span className="mr-1 text-xs text-fg-muted">{a.name}</span>
            {values.map((v) => (
              <Button key={v.key} size="xs" variant={on.includes(v.key) ? "default" : "outline"}
                aria-pressed={on.includes(v.key)} title={`Only the results with ${v.label}`}
                onClick={() => toggle(a.key, v.key)}>
                {v.label}
              </Button>
            ))}
          </div>
        );
      })}
      {filtering && (
        <Button variant="ghost" size="xs" onClick={() => onChange({})}>Show all</Button>
      )}
    </div>
  );
}

/** The grid as a table: one axis's values down, the other's across, each
 *  cell's rows as tiles. */
export function AttributeGrid<R extends Attributed>({
  grid,
  columns,
  rowKey,
  tile,
}: {
  grid: GroupGrid<R>;
  /** false = one column without a header */
  columns: boolean;
  rowKey: (row: R) => string | number;
  tile: (row: R) => ReactNode;
}) {
  return (
    <div className="overflow-x-auto">
      <table className="border-separate border-spacing-2 text-left">
        {columns && (
          <thead>
            <tr>
              <td />
              {grid.cols.map((c) => (
                <th key={c.key} scope="col" className="max-w-20 truncate text-xs font-medium text-fg sm:max-w-24"
                  title={c.label}>
                  {c.label}
                </th>
              ))}
            </tr>
          </thead>
        )}
        <tbody>
          {grid.rows.map((r) => (
            <tr key={r.key}>
              <th scope="row" className="max-w-20 truncate align-top text-xs font-medium text-fg sm:max-w-24"
                title={r.label}>
                {r.label}
              </th>
              {grid.cols.map((c) => (
                <td key={c.key} className="align-top">
                  <div className="flex flex-wrap gap-1">
                    {grid.cell(r.key, c.key).map((x) => <Fragment key={rowKey(x)}>{tile(x)}</Fragment>)}
                  </div>
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// --- one run's group ---------------------------------------------------------------

export function SetGroup({
  runId,
  onClose,
  onOpenGroup,
  onOpenItem,
}: {
  runId: string;
  onClose: () => void;
  /** open another run's group (the new run after "Roll again") */
  onOpenGroup: (runId: string) => void;
  /** open one result's own Made card (More like this, Change…); `around` =
   *  the group's results in row order, for ←/→ there */
  onOpenItem?: (id: string, around: string[]) => void;
}) {
  const runQ = useQuery({
    queryKey: ["prompt-sets", "run", runId],
    queryFn: () => promptSetsApi.run(runId),
    refetchInterval: (s) => (s.state.data && ACTIVE.has(s.state.data.state) ? 3000 : false),
  });
  const run = runQ.data;
  const withResult = run ? run.rows.filter((r) => r.asset_id).length : 0;
  const groupQ = useQuery({
    queryKey: ["made", "group", runId, withResult],
    queryFn: () => madeApi.group(runId),
    placeholderData: keepPreviousData,
    enabled: !!run,
  });
  const byId = useMemo(() => new Map((groupQ.data?.items ?? []).map((i) => [i.id, i])), [groupQ.data]);
  const noun = resultNouns(groupQ.data?.group.output);

  // a run's sets are its axes; the sets that multiply open the grid. A run
  // over several models (model chips) has "Model" as one more axis — it
  // multiplies the rows too.
  const sets = useMemo(() => (run?.prompt ? setOrder(run.prompt) : []), [run?.prompt]);
  const engines = useMemo(() => run?.engines ?? [], [run?.engines]);
  const severalModels = engines.length > 1
    || new Set((run?.rows ?? []).map((r) => r.engine).filter(Boolean)).size > 1;
  const axes = useMemo(() => {
    if (!severalModels) return setAxes(sets);
    const names = Object.fromEntries(engines.map((e) => [e.engine, e.name]));
    for (const r of run?.rows ?? []) if (r.engine && !names[r.engine] && r.pick?.name) names[r.engine] = r.pick.name;
    return [...setAxes(sets), modelAxis(names)];
  }, [sets, severalModels, engines, run?.rows]);
  const allRows = useMemo(() => (severalModels ? withModel(run?.rows ?? []) : run?.rows ?? []),
    [severalModels, run?.rows]);
  const defaults = useMemo(() => {
    const byKey = new Map(sets.map((s) => [s.id, s]));
    return defaultAxes(axes, allRows, (a) => {
      if (a.key === MODEL_AXIS) return true;
      const s = byKey.get(a.key);
      return !!s && multiplies(s);
    });
  }, [sets, axes, allRows]);
  const pick = useGridAxes(axes, defaults);
  const { rowsBy, colsBy, rowsAxis, colsAxis } = pick;
  const [filters, setFilters] = useState<Filters>({});
  const [ticked, setTicked] = useState<string[]>([]);
  const [open, setOpen] = useState<number | null>(null);
  const flow = useRunFlow(`group:${runId}`);

  const shown = useMemo(() => filterRows(allRows, filters), [allRows, filters]);
  const grid = useMemo(() => (rowsAxis ? gridOf(shown, rowsAxis, colsAxis) : null), [shown, rowsAxis, colsAxis]);
  const boxRows = useMemo(
    () => (grid ? lightboxRows(grid, axes, rowsBy, colsBy, runRowCell) : []),
    [grid, axes, rowsBy, colsBy],
  );

  if (runQ.isError) {
    return (
      <section className="space-y-3" aria-label="Group">
        <BackButton onClose={onClose} />
        <p className="text-sm text-warning" role="alert">Could not read this group — {runQ.error.message}</p>
      </section>
    );
  }
  if (!run) {
    return (
      <section className="space-y-3" aria-label="Group">
        <BackButton onClose={onClose} />
        <div className="h-40 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" />
      </section>
    );
  }

  const nameOf = (key: string) => axes.find((a) => a.key === key)?.name ?? key;
  const tick = (asset: string) =>
    setTicked((t) => (t.includes(asset) ? t.filter((a) => a !== asset) : [...t, asset]));
  const openAt = (row: RunRow) => {
    const i = boxRows.findIndex((r) => r.key === valueKey(row.values[rowsBy]));
    if (i >= 0) setOpen(i);
  };
  const finished = !ACTIVE.has(run.state);
  const roll = rollAgainBody(run);

  return (
    <section className="space-y-4" aria-label="Group">
      <BackButton onClose={onClose} />
      <header className="space-y-1">
        <h2 className="text-base font-medium text-fg">
          {noun(groupQ.data?.group.results ?? withResult)}
          {run.prompt && (
            <span className="font-normal text-fg-muted"> · <GroupWords prompt={run.prompt} /></span>
          )}
        </h2>
        <p className="text-xs text-fg-subtle">
          one seed for every result · {engines.length > 1
            ? engines.map((e) => `${e.name}: Recipe version ${e.version}`).join(" · ")
            : `Recipe version ${run.recipe_version}`}
        </p>
      </header>

      <RunLine runId={run.id} noun={noun} busy={flow.busy} onRest={(r) => void flow.askRest(r.id)} />

      {axes.length > 0 && (
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <AxisPicker axes={axes} rowsBy={rowsBy} colsBy={colsBy} onRows={pick.pickRows} onCols={pick.pickCols} />
          {finished && roll && (
            <Button variant="outline" size="sm" className="ml-auto" disabled={flow.busy}
              onClick={() => void flow.ask(roll)}>
              <Dices aria-hidden="true" />
              Roll again
            </Button>
          )}
        </div>
      )}

      <ValueFilters rows={allRows} axes={axes} filters={filters} onChange={setFilters} />

      {flow.proposal && (
        <RunConfirm proposal={flow.proposal} noun={noun} changed={flow.changed} busy={flow.busy}
          note={flow.body?.run === undefined ? ROLL_AGAIN_NOTE : undefined}
          onRun={(research) => void flow.yes(research)} onTry={() => void flow.tryFirst()} onNotNow={flow.notNow} />
      )}
      {flow.error && <p className="text-sm text-warning" role="alert">{flow.error}</p>}
      {flow.runId && flow.runId !== run.id && (
        <RunLine runId={flow.runId} noun={noun} busy={flow.busy}
          onRest={(r) => void flow.askRest(r.id)} onOpenMade={onOpenGroup} openLabel="Open its group" />
      )}

      {ticked.length > 0 && (
        <TickBar runId={run.id} sets={sets} preferred={colsBy !== NONE ? colsBy : rowsBy}
          ticked={ticked} onDone={() => setTicked([])} />
      )}

      {shown.length === 0 ? (
        <p className="text-sm text-fg-muted">No result matches these filters.</p>
      ) : grid && (
        <AttributeGrid grid={grid} columns={colsBy !== NONE} rowKey={(x) => x.idx}
          tile={(x) => (
            <GroupTile row={x} label={rowLabel(x, axes)}
              item={x.asset_id ? byId.get(x.asset_id) : undefined}
              loading={groupQ.isLoading}
              ticked={!!x.asset_id && ticked.includes(x.asset_id)}
              onTick={() => x.asset_id && tick(x.asset_id)}
              onOpen={() => openAt(x)}
              onCard={onOpenItem && x.asset_id
                ? () => onOpenItem(x.asset_id as string, [...byId.keys()]) : undefined} />
          )} />
      )}

      {open !== null && boxRows.length > 0 && (
        <CompareRowsLightbox
          rows={boxRows.map(({ label, cells }) => ({ label, cells }))}
          start={open}
          onClose={() => setOpen(null)}
          title={nameOf(rowsBy)}
          noun={nameOf(rowsBy)}
          description={colsBy !== NONE ? `side by side by ${nameOf(colsBy)}` : undefined}
        />
      )}
    </section>
  );
}

function BackButton({ onClose }: { onClose: () => void }) {
  return (
    <Button variant="ghost" size="sm" onClick={onClose}>
      <ArrowLeft aria-hidden="true" />
      All of Made
    </Button>
  );
}

const TILE = "flex aspect-square w-20 flex-col items-center justify-center gap-1 rounded-md border border-border-subtle bg-surface-subtle p-1 text-center text-xs sm:w-24";

/** One row of the run as a tile: its result, or what it is waiting for. */
export function GroupTile({
  row,
  label,
  item,
  loading,
  ticked,
  onTick,
  onOpen,
  onCard,
}: {
  row: RunRow;
  /** the row's values as words */
  label: string;
  item: MadeItem | undefined;
  loading?: boolean;
  ticked: boolean;
  onTick: () => void;
  onOpen: () => void;
  /** its own Made card: More like this, Change… */
  onCard?: () => void;
}) {
  const member = "ui:produce.made-actions";
  const el = useDockElement(`row:${row.idx}`, row.asset_id && item ? { items: [
    { id: "el:tick", icon: SquareCheck, member, active: ticked, primary: !onCard,
      label: ticked ? `Untick ${label}` : `Tick ${label} — save the ticked as a list`, onSelect: onTick },
    ...(onCard ? [{ id: "el:card", icon: PanelTop, member, primary: true,
      label: `Open the card of ${label} — More like this, Change…`, onSelect: onCard }] : []),
    // a named group: the tile keeps its own See-full-size button, which a widget role would swallow
  ] } : null, { shape: "group", label });
  if (row.asset_id && item) {
    return (
      <div {...el} className="relative w-20 rounded-md sm:w-24" data-row={row.idx} data-ticked={ticked || undefined}>
        <button type="button" onClick={onOpen} aria-label={`See ${label}`} title={label}
          className={cn("block w-full rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent",
            ticked && "ring-2 ring-accent")}>
          <MadeThumb item={item} />
        </button>
        {ticked && (
          <span className="pointer-events-none absolute left-1 top-1 flex size-5 items-center justify-center rounded-sm bg-accent text-accent-foreground"
            aria-hidden="true" title="Ticked">
            <Check className="size-3.5" />
          </span>
        )}
      </div>
    );
  }
  if (row.asset_id) {
    return (
      <div className={cn(TILE, "text-fg-muted")} data-row={row.idx} title={label}>
        {loading ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : "Not in Made any more"}
      </div>
    );
  }
  if (row.state === "failed") {
    return (
      <button type="button" onClick={onOpen} data-row={row.idx} title={row.error ?? label}
        aria-label={`${label}: could not be made`} className={cn(TILE, "text-warning")}>
        Could not be made
      </button>
    );
  }
  if (row.state === "queued" || row.state === "running") {
    return (
      <div className={cn(TILE, "text-fg-muted")} data-row={row.idx} title={label}>
        <Loader2 className="size-4 animate-spin" aria-hidden="true" />
        Making…
      </div>
    );
  }
  return (
    <div className={cn(TILE, "text-fg-subtle")} data-row={row.idx} title={label}>
      {row.state === "pending" ? (row.asked ? "Waits in line" : "Not run yet") : row.state}
    </div>
  );
}

/** "Save their <set> as a list" for exactly the ticked results (owner Q2). */
function TickBar({
  runId,
  sets,
  preferred,
  ticked,
  onDone,
}: {
  runId: string;
  sets: { id: string; name: string }[];
  /** the set offered first: the columns set, else the rows set */
  preferred: string;
  ticked: string[];
  onDone: () => void;
}) {
  const qc = useQueryClient();
  const [pick, setPick] = useState<string | null>(null);
  const set = pick ?? (sets.some((s) => s.id === preferred) ? preferred : sets[0]?.id ?? "");
  const setName = sets.find((s) => s.id === set)?.name ?? set;
  const [name, setListName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save() {
    setBusy(true);
    setError(null);
    try {
      const list = await promptSetsApi.fromGroup({
        run_id: runId, set, asset_ids: ticked, ...(name.trim() ? { name: name.trim() } : {}),
      });
      await qc.invalidateQueries({ queryKey: LISTS_KEY });
      toast(`“${list.name}” is in your lists · ${list.items.length} ${list.items.length === 1 ? "item" : "items"}`);
      onDone();
    } catch (e) {
      setError(errorParts(e).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-label="Ticked results"
      className="flex flex-wrap items-center gap-2 rounded-md border border-border-subtle bg-surface-subtle p-2 text-sm">
      <span className="text-fg">{ticked.length} ticked</span>
      {sets.length > 1 && (
        <select className={PICK} aria-label="Which set" value={set} onChange={(e) => setPick(e.target.value)}>
          {sets.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
        </select>
      )}
      <input className={cn(PICK, "w-40")} aria-label="Name of the list" placeholder={setName}
        value={name} onChange={(e) => setListName(e.target.value)} />
      <Button size="sm" onClick={() => void save()} disabled={busy || !set}>
        {busy && <Loader2 className="animate-spin" aria-hidden="true" />}
        Save their {setName} as a list
      </Button>
      <Button variant="ghost" size="sm" onClick={onDone} disabled={busy}>Untick all</Button>
      {error && <p className="w-full text-sm text-warning" role="alert">{error}</p>}
    </section>
  );
}
