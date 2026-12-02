// <!-- AGENT_HEADER
// role: code
// purpose: Model chips in Made: the results of ONE make with several models
//   (same words, one seed; each result's `compare` {group, index, total} and
//   `pick`) are one RUN in Made's grid (made-tab RunGroup, cut by model); its
//   "Open group" — `?compare=<group>` — opens CompareGroup, the generic grid of
//   sets/set-group (useGridAxes, AxisPicker, AttributeGrid) with "Model" as
//   its axis and, when a model made more than one, "Result" across; a tile
//   opens the side-by-side lightbox (every model's result in one row, a row
//   per result number) and picks it: the tile is an element of Made's Dock
//   (element mode, owner 2026-11-27), whose line at it is Open the card (the
//   result's own Made card) · Pick — the tile carries no buttons. The
//   opened group reads all of them: GET /api/made/compare/{group} (summary +
//   items in the models' order). Model shelf M4 (M3's route): the OWNER'S PICK — a tick on
//   each tile (GET|PUT|DELETE /api/model-shelf/compare/{group}/pick): the
//   result he prefers is marked (a ring and a tick), one per group (another pick moves it), and
//   counts as a win for its model (the favourite nudge reads it). Owner-only:
//   a refusal is shown as the server says it.
// index: CompareGroup | PickLine | CompareTile
// AGENT_HEADER_END -->
import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Check, PanelTop } from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { madeApi, modelShelfApi, type MadeItem } from "@/lib/make-api";
import { kindNouns } from "@/lib/make-words";
import { madeWithLine } from "@/lib/model-chips";
import {
  MODEL_AXIS, NONE, RESULT_AXIS, axisValues, compareAxes, compareRows, gridOf, rowLabel, valueKey,
  type CompareResultRow,
} from "@/lib/set-group";
import { MadeThumb } from "./made-thumb";
import { CompareRowsLightbox } from "./compare-lightbox";
import { AttributeGrid, AxisPicker, useGridAxes } from "./sets/set-group";
import { shelfKey, useShelfWrite } from "./shelf-hooks";
import { useDockElement } from "./produce-dock";

const nounOf = (members: readonly MadeItem[]) => kindNouns(members[0]?.kind);

/** One several-model make's results, read whole: the grid by model. */
export function CompareGroup({
  group,
  onClose,
  onOpenItem,
}: {
  group: string;
  onClose: () => void;
  /** open one result's own Made card; `around` = the group's results in grid order */
  onOpenItem?: (id: string, around: string[]) => void;
}) {
  const q = useQuery({ queryKey: ["made", "compare", group], queryFn: () => madeApi.compareGroup(group) });
  // the owner's pick in this group (one; another tick moves it)
  const pickQ = useQuery({
    queryKey: [...shelfKey, "compare-pick", group],
    queryFn: () => modelShelfApi.comparePick(group),
    retry: false,
  });
  const picked = pickQ.data?.picked ?? null;
  const w = useShelfWrite();
  const tick = (id: string) => void w.run(`pick:${id}`, () => (picked === id
    ? modelShelfApi.clearComparePick(group)
    : modelShelfApi.setComparePick(group, id)));
  const members = useMemo(() => q.data?.items ?? [], [q.data]);
  const rows = useMemo(() => compareRows(members), [members]);
  const axes = useMemo(() => compareAxes(rows), [rows]);
  const defaults = useMemo(
    () => ({ rowsBy: MODEL_AXIS, colsBy: axes.some((a) => a.key === RESULT_AXIS) ? RESULT_AXIS : NONE }),
    [axes],
  );
  const pick = useGridAxes(axes, defaults);
  const { rowsBy, colsBy, rowsAxis, colsAxis } = pick;
  const grid = useMemo(() => (rowsAxis ? gridOf(rows, rowsAxis, colsAxis) : null), [rows, rowsAxis, colsAxis]);
  const models = axisValues(rows, axes[0]!).length;
  // The lightbox is the compare itself: every model's result side by side in
  // ONE row (a row per result number when a model made several), whatever
  // axes the grid shows.
  const boxRows = useMemo(() => {
    const modelAx = axes[0]!;
    const resultAx = axes.find((a) => a.key === RESULT_AXIS) ?? null;
    const results = resultAx ? axisValues(rows, resultAx) : [{ key: "", label: "" }];
    return results.map((res) => ({
      key: res.key,
      label: resultAx ? `result ${res.label}` : `${models} models`,
      cells: rows
        .filter((r) => !resultAx || valueKey(r.values[RESULT_AXIS]) === res.key)
        .map((r) => ({ label: modelAx.label?.(r.values[MODEL_AXIS]!) ?? "", assetId: r.item.id })),
    }));
  }, [rows, axes, models]);
  const [open, setOpen] = useState<number | null>(null);

  const noun = nounOf(members);
  const total = q.data?.group.total ?? 0;
  const openAt = (r: CompareResultRow) => {
    const key = axes.some((a) => a.key === RESULT_AXIS) ? valueKey(r.values[RESULT_AXIS]) : "";
    const i = boxRows.findIndex((b) => b.key === key);
    if (i >= 0) setOpen(i);
  };
  const order = rows.map((r) => r.item.id);

  return (
    <section className="space-y-4" aria-label="Compare group" data-compare={group}>
      <Button variant="ghost" size="sm" onClick={onClose}>
        <ArrowLeft aria-hidden="true" />
        All of Made
      </Button>
      {q.isError ? (
        <p className="text-sm text-warning" role="alert">Could not read this group — {q.error.message}</p>
      ) : !q.data ? (
        <div className="h-40 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" />
      ) : members.length === 0 ? (
        <p className="text-sm text-fg-muted">No result of this make is in Made.</p>
      ) : (
        <>
          <header className="space-y-1">
            <h2 className="text-base font-medium text-fg">
              {noun(members.length)}
              <span className="font-normal text-fg-muted"> · {members[0]?.words}</span>
            </h2>
            <p className="text-xs text-fg-subtle">
              the same words, one seed · {total > models ? `results from ${models} of ${total} models` : `${models} models`}
            </p>
            <PickLine picked={members.find((m) => m.id === picked) ?? null} />
          </header>
          {axes.length > 1 && (
            <div className="flex flex-wrap items-center gap-3 text-sm">
              <AxisPicker axes={axes} rowsBy={rowsBy} colsBy={colsBy} onRows={pick.pickRows} onCols={pick.pickCols} />
            </div>
          )}
          {grid && (
            <AttributeGrid grid={grid} columns={colsBy !== NONE} rowKey={(r) => r.item.id}
              tile={(r) => (
                <CompareTile item={r.item} label={rowLabel(r, axes)}
                  onOpen={() => openAt(r)}
                  picked={picked === r.item.id} pickBusy={!!w.busy} onPick={() => tick(r.item.id)}
                  onCard={onOpenItem ? () => onOpenItem(r.item.id, order) : undefined} />
              )} />
          )}
          {w.error && <p className="text-xs text-warning" role="alert">{w.error}</p>}
        </>
      )}
      {open !== null && boxRows.length > 0 && (
        <CompareRowsLightbox
          rows={boxRows.map(({ label, cells }) => ({ label, cells }))}
          start={open}
          onClose={() => setOpen(null)}
          title="Side by side"
          noun="Result"
          description="the same words, one seed"
        />
      )}
    </section>
  );
}

/** "Your pick: <model>" — the server's `item.model` names it — or how to pick. */
function PickLine({ picked }: { picked: MadeItem | null }) {
  return (
    <p className="text-xs text-fg-muted" data-slot="compare-pick" aria-live="polite">
      {picked
        ? `Your pick: ${picked.model?.name ?? picked.name} — it counts as a win for its model.`
        : "Click the one you prefer, then Pick: it counts as a win for its model."}
    </p>
  );
}

/** One result in the compare grid: its thumb, the model that made it on
 *  hover, and the owner's pick marked (a ring and a tick). A click opens the
 *  side by side and picks it for the Dock: Open the card · Pick. */
function CompareTile({
  item,
  label,
  onOpen,
  onCard,
  picked = false,
  pickBusy = false,
  onPick,
}: {
  item: MadeItem;
  label: string;
  onOpen: () => void;
  onCard?: () => void;
  /** the owner's pick in this group */
  picked?: boolean;
  pickBusy?: boolean;
  onPick?: () => void;
}) {
  const made = madeWithLine(item) ?? label;
  const member = "ui:produce.made-actions";
  // a named group: the tile keeps its own See-full-size button, which a widget role would swallow
  const el = useDockElement(`cmp:${item.id}`, onPick || onCard ? { items: [
    ...(onCard ? [{ id: "el:card", icon: PanelTop, member, label: `Open the card of ${label} — More like this, Change…`,
      onSelect: onCard }] : []),
    ...(onPick ? [{ id: "el:pick", icon: Check, member, primary: true, active: picked, disabled: pickBusy,
      label: picked ? `Your pick: ${label}. Press to clear it` : `Pick ${label}: a win for its model`,
      onSelect: onPick }] : []),
  ] } : null, { shape: "group", label });
  return (
    <div {...el} className="relative w-20 rounded-md sm:w-24" data-item={item.id} data-picked={picked || undefined}>
      <button type="button" onClick={onOpen} aria-label={`See ${label}`} title={made}
        className={cn("block w-full rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent",
          picked && "ring-2 ring-accent")}>
        <MadeThumb item={item} />
      </button>
      {picked && (
        <span className="pointer-events-none absolute bottom-1 left-1 flex size-5 items-center justify-center rounded-sm bg-accent text-accent-foreground"
          aria-hidden="true" title="Your pick">
          <Check className="size-3.5" />
        </span>
      )}
    </div>
  );
}
