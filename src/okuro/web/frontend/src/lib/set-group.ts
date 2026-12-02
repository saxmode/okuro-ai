// <!-- AGENT_HEADER
// role: code
// purpose: Prompt Sets P5 — a Made group as pure functions (okuro-produce plan
//   98062cf7 §3 step 7; owner decision 119d44b4 Q2). (Made's grid itself shows
//   runs since 2026-11-04 — lib/made-runs.) The group's grid: rows by any two AXES (rows
//   × columns), narrowed by value filters ("all owls"), and the same cells as
//   the rows and cells of the side-by-side lightbox (rows = one axis's values,
//   cells = another's). An AXIS IS ANY PER-ROW ATTRIBUTE — an attribute key,
//   its name and how each value reads — so a later compare-across-models view
//   can put "model" on an axis with the same grid; today the axes are a run's
//   sets (setAxes) and a run row's values come from the run's ROWS (GET
//   /api/prompt-sets/runs/{id}), never from a result's own record — a result
//   served from the store keeps its first run's record. MODEL CHIPS put
//   "model" on an axis the same way: a set run's rows carry their `engine`
//   (withModel), a several-model make's results their `model` (the server's
//   one reader, model shelf M2 fix pass — never `pick`) and `compare`
//   (compareRows). Nothing here names
//   a Module, a model or a list; model names come from the run or the record.
// index: NONE | AttrValue | Attributed | GridAxis | valueKey | valueLabel
//   | axisValues | filterRows | defaultAxes | gridOf | rowLabel | lightboxRows
//   | runRowCell | multiplies | setAxes | MODEL_AXIS | RESULT_AXIS | modelAxis
//   | withModel | CompareResultRow | compareRows | compareAxes | wordsText
// AGENT_HEADER_END -->
import type {
  MadeItem, PromptModel, PromptSetSpec, RunRow,
} from "./make-api";

/** "No second axis": the grid is one column. */
export const NONE = "";

/** One row's value of an attribute: an item, or several (a "together" set's picks). */
export type AttrValue = string | readonly string[];

/** Anything with per-row attributes — today a run row (its set values). */
export interface Attributed {
  values: Readonly<Record<string, AttrValue | undefined>>;
}

/** An axis the grid can use: the attribute's key, its name, how a value reads. */
export interface GridAxis {
  key: string;
  name: string;
  /** a value's words; default: the item, or the items joined */
  label?: (v: AttrValue) => string;
}

/** A value as a key: one item, or several as one key. */
export function valueKey(v: AttrValue | undefined): string {
  if (v === undefined) return "";
  return typeof v === "string" ? `s:${v}` : `l:${JSON.stringify(v)}`;
}

/** A value as it reads: the item, or the items joined. */
export function valueLabel(v: AttrValue | undefined): string {
  if (v === undefined) return "—";
  return typeof v === "string" ? v : v.join(", ");
}

const labelOf = (axis: Pick<GridAxis, "label">, v: AttrValue | undefined) =>
  v !== undefined && axis.label ? axis.label(v) : valueLabel(v);

export interface AxisValue {
  key: string;
  label: string;
}

/** An axis's values among `rows`, in row order, each once. */
export function axisValues(rows: readonly Attributed[], axis: GridAxis): AxisValue[] {
  const seen = new Map<string, AxisValue>();
  for (const r of rows) {
    const v = r.values[axis.key];
    const key = valueKey(v);
    if (!seen.has(key)) seen.set(key, { key, label: labelOf(axis, v) });
  }
  return [...seen.values()];
}

/** attribute key -> the value keys kept; an attribute with none kept is not filtered. */
export type Filters = Readonly<Record<string, readonly string[]>>;

/** The rows every active filter keeps (values of one attribute: any; across attributes: all). */
export function filterRows<R extends Attributed>(rows: readonly R[], filters: Filters): R[] {
  const active = Object.entries(filters).filter(([, keys]) => keys.length > 0);
  if (!active.length) return [...rows];
  return rows.filter((r) => active.every(([attr, keys]) => keys.includes(valueKey(r.values[attr]))));
}

/**
 * The axes a grid opens on: the first two (in the order given) that took more
 * than one value, the `preferred` ones first. For a run, the preferred sets
 * are those that multiply (`multiplies`).
 */
export function defaultAxes(
  axes: readonly GridAxis[],
  rows: readonly Attributed[],
  preferred: (axis: GridAxis) => boolean = () => true,
): { rowsBy: string; colsBy: string } {
  const varied = axes.filter((a) => axisValues(rows, a).length > 1);
  const order = [...varied.filter(preferred), ...varied.filter((a) => !preferred(a))];
  const rowsBy = order[0]?.key ?? axes[0]?.key ?? NONE;
  const colsBy = order.find((a) => a.key !== rowsBy)?.key ?? NONE;
  return { rowsBy, colsBy };
}

export interface GroupGrid<R extends Attributed = Attributed> {
  rows: AxisValue[];
  cols: AxisValue[];
  /** the rows in one cell, in row order */
  cell: (rowKey: string, colKey: string) => R[];
}

/** The rows by one axis × another (`cols` null = one column). */
export function gridOf<R extends Attributed>(
  rows: readonly R[],
  rowsAxis: GridAxis,
  colsAxis: GridAxis | null,
): GroupGrid<R> {
  const colOf = (r: R) => (colsAxis ? valueKey(r.values[colsAxis.key]) : NONE);
  const cells = new Map<string, R[]>();
  for (const r of rows) {
    const at = `${valueKey(r.values[rowsAxis.key])}\u0000${colOf(r)}`;
    cells.set(at, [...(cells.get(at) ?? []), r]);
  }
  return {
    rows: axisValues(rows, rowsAxis),
    cols: colsAxis ? axisValues(rows, colsAxis) : [{ key: NONE, label: "" }],
    cell: (rowKey, colKey) => cells.get(`${rowKey}\u0000${colKey}`) ?? [],
  };
}

/** A row's values as words, in the order of `axes`: "owl · valley · ink". */
export function rowLabel(row: Attributed, axes: readonly GridAxis[], skip: readonly string[] = []): string {
  return axes
    .filter((a) => !skip.includes(a.key) && row.values[a.key] !== undefined)
    .map((a) => labelOf(a, row.values[a.key]))
    .join(" · ");
}

/** One cell of the lightbox (CompareRowsLightbox's cell shape). */
export interface LightboxCellSpec {
  label: string;
  assetId?: string | null;
  jobId?: string;
  failed?: string | null;
}
export type LightboxContent = Omit<LightboxCellSpec, "label">;

/**
 * The grid as the side-by-side lightbox's rows: one row per value of the rows
 * axis, its cells = the columns axis's values (each row of a cell, labelled
 * by the other axes' values when the cell holds more than one). `content`
 * says what a row shows there; null leaves it out. Rows left with no cell are
 * left out too.
 */
export function lightboxRows<R extends Attributed>(
  grid: GroupGrid<R>,
  axes: readonly GridAxis[],
  rowsBy: string,
  colsBy: string,
  content: (row: R) => LightboxContent | null,
): { label: string; key: string; cells: LightboxCellSpec[] }[] {
  const out: { label: string; key: string; cells: LightboxCellSpec[] }[] = [];
  for (const r of grid.rows) {
    const cells: LightboxCellSpec[] = [];
    for (const c of grid.cols) {
      const inCell = grid.cell(r.key, c.key);
      for (const x of inCell) {
        const shown = content(x);
        if (!shown) continue;
        const others = rowLabel(x, axes, [rowsBy, colsBy]);
        const label = [c.label, inCell.length > 1 || colsBy === NONE ? others : ""]
          .filter(Boolean).join(" · ") || r.label;
        cells.push({ label, ...shown });
      }
    }
    if (cells.length) out.push({ label: r.label, key: r.key, cells });
  }
  return out;
}

/** A run row in the lightbox: its result; why it failed; its job while it is
 *  made; nothing while it is not made yet and has no job. */
export function runRowCell(row: RunRow): LightboxContent | null {
  if (row.asset_id) return { assetId: row.asset_id };
  if (row.state === "failed") return { failed: row.error || "could not be made" };
  if (row.make_job_id) return { jobId: row.make_job_id };
  return null;
}

/** A set that multiplies the rows: every, and "N random, each its own". A
 *  "1 random" set is drawn once per combination of these (owner Q1). */
export function multiplies(s: Pick<PromptSetSpec, "rule" | "n">): boolean {
  return s.rule === "every" || (s.rule === "random" && s.n > 1);
}

/** A run's sets as grid axes (the set id is the attribute key of its rows). */
export function setAxes(sets: readonly Pick<PromptSetSpec, "id" | "name">[]): GridAxis[] {
  return sets.map((s) => ({ key: s.id, name: s.name || s.id }));
}

// --- model chips: "model" as an axis -----------------------------------------------

/** The attribute key of the model a row ran on. It starts with U+0000, so it
 *  can never be one of a Prompt's set ids. */
export const MODEL_AXIS = "\u0000model";
/** The attribute key of a model's 1st, 2nd … result in a several-model make. */
export const RESULT_AXIS = "\u0000result";

/** The model axis: a value is an engine id, read as its name. */
export function modelAxis(names: Readonly<Record<string, string>>): GridAxis {
  const one = (id: string) => names[id] ?? id;
  return { key: MODEL_AXIS, name: "Model", label: (v) => (typeof v === "string" ? one(v) : v.map(one).join(", ")) };
}

/** A run's rows with the model each runs on as one more attribute (rows
 *  without an engine stay as they are). */
export function withModel<R extends Attributed & { engine?: string | null }>(rows: readonly R[]): R[] {
  return rows.map((r) => (r.engine ? { ...r, values: { ...r.values, [MODEL_AXIS]: r.engine } } : r));
}

/** One result of a several-model make, as a grid row. */
export interface CompareResultRow extends Attributed {
  item: MadeItem;
}

/** The results of one several-model make as grid rows, in the models' order
 *  (compare.index): its model (the server's `model`; a record naming none
 *  keeps its own place), and which of that model's results it is. */
export function compareRows(items: readonly MadeItem[]): CompareResultRow[] {
  const sorted = [...items].sort((a, b) => (a.compare?.index ?? 0) - (b.compare?.index ?? 0));
  const nth = new Map<string, number>();
  return sorted.map((item) => {
    const model = item.model?.id ?? `#${item.compare?.index ?? 0}`;
    const n = (nth.get(model) ?? 0) + 1;
    nth.set(model, n);
    return { item, values: { [MODEL_AXIS]: model, [RESULT_AXIS]: String(n) } };
  });
}

/** The axes of a several-model make: Model, and — when a model made more than
 *  one — Result. Names come from each result's `model` (the server's words:
 *  the cloud route and "model not recorded" included). */
export function compareAxes(rows: readonly CompareResultRow[]): GridAxis[] {
  const names: Record<string, string> = {};
  for (const r of rows) {
    const id = r.values[MODEL_AXIS];
    if (typeof id === "string" && r.item.model) names[id] = r.item.model.name;
  }
  const axes = [modelAxis(names)];
  const result: GridAxis = { key: RESULT_AXIS, name: "Result" };
  if (axisValues(rows, result).length > 1) axes.push(result);
  return axes;
}

/** The words with each set's name in its place: "an subject in place". */
export function wordsText(p: Pick<PromptModel, "segments" | "sets">): string {
  const names = new Map(p.sets.map((s) => [s.id, s.name || s.id]));
  return p.segments.map((s) => (s.set !== undefined ? names.get(s.set) ?? "" : s.text)).join("");
}
