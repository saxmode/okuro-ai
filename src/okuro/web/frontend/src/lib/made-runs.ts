// <!-- AGENT_HEADER
// role: code
// purpose: Made runs on the page (owner 2026-11-04): the pure rules of how the
//   server's runs (media/made_runs — one click's results each, newest first,
//   inside a run its models in order) become Made's grid. Consecutive runs of
//   ONE result flow together as plain tiles; a run of several is its own
//   group; a run of several models is cut into one part per model — by the
//   server's own counts, since a run's results always come model by model
//   and what is loaded is a prefix of them. A tile's place is (run, id): a
//   result a list run was served stands in that run too.
// index: RunBlock | runBlocks | ModelPart | modelParts | cellKey | mergeItems
//   | runLabel
// AGENT_HEADER_END -->
import type { MadeItem, MadeModel, MadeRun } from "./make-api";
import { kindNouns, resultNouns } from "./make-words";

export type RunBlock =
  | { kind: "tiles"; runs: MadeRun[] }
  | { kind: "run"; run: MadeRun };

/** Runs as the grid lays them out: one-result runs together, the rest one by one. */
export function runBlocks(runs: readonly MadeRun[]): RunBlock[] {
  const out: RunBlock[] = [];
  for (const run of runs) {
    if (run.count > 1) {
      out.push({ kind: "run", run });
      continue;
    }
    const last = out.at(-1);
    if (last?.kind === "tiles") last.runs.push(run);
    else out.push({ kind: "tiles", runs: [run] });
  }
  return out;
}

export interface ModelPart {
  model: MadeModel & { count: number };
  items: MadeItem[];
}

/** A run's loaded results cut by model, in the run's model order. The
 *  server sends a run's results model by model, so the first `count` of the
 *  first model are its own, and so on; a model none of whose results is
 *  loaded yet is left out. */
export function modelParts(run: Pick<MadeRun, "models">, loaded: readonly MadeItem[]): ModelPart[] {
  const out: ModelPart[] = [];
  let at = 0;
  for (const model of run.models) {
    const items = loaded.slice(at, at + model.count);
    at += model.count;
    if (items.length) out.push({ model, items });
  }
  if (at < loaded.length) {
    // more loaded than the counts say (the run grew meanwhile): keep them, unnamed
    const rest = loaded.slice(at);
    out.push({ model: { ...(rest[0]?.model ?? { id: null, name: "", cloud: false }), count: rest.length }, items: rest });
  }
  return out;
}

/** A tile's place in the grid and in the lightbox's sequence. */
export const cellKey = (run: string, id: string) => `${run}\n${id}`;

/** Loaded pages of one run, each result once, in order. */
export function mergeItems(...pages: readonly (readonly MadeItem[])[]): MadeItem[] {
  const seen = new Set<string>();
  const out: MadeItem[] = [];
  for (const page of pages) {
    for (const it of page) {
      if (seen.has(it.id)) continue;
      seen.add(it.id);
      out.push(it);
    }
  }
  return out;
}

/** What a run's heading says: "8 pictures · Draw", "4 clips · More of this",
 *  "6 pictures · 3 models", "30 pictures · list", "10 pictures · test batch". */
export function runLabel(run: MadeRun, first?: MadeItem | null): { what: string; how: string } {
  const what = run.kind === "list" && run.group
    ? resultNouns(run.group.output)(run.count)
    : kindNouns(first?.kind)(run.count);
  const how = run.kind === "more" ? "More of this"
    : run.kind === "compare" ? `${run.total ?? run.models.length} models`
    : run.kind === "list" ? "list"
    : run.kind === "batch" ? "test batch"
    : first?.ability_name ?? "one request";
  return { what, how };
}
