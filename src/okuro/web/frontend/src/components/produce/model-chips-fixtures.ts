// <!-- AGENT_HEADER
// role: test
// purpose: Model chips — payloads shaped EXACTLY like the fixed contract
//   (team-lead, 2026-10-19) while the backend lands in parallel: GET /api/make
//   abilities[].models, POST /api/make/estimate per_model, POST /api/make
//   engines -> {jobs, compare}, Made items with pick + compare, a Prompt Set
//   proposal over models (count = prompts × models, per_model with recipe and
//   count) and a run with engines whose rows carry engine + pick. Tests import these; the
//   headless screenshots serve the same objects. Invented model names only.
// index: MODELS | drawAbility | makeState | manyEstimate | compareAnswer
//   | madeItem | compareItems | compareGroup | setsProposal | setsRun
// AGENT_HEADER_END -->
import type {
  CompareAnswer, CompareGroupItems, MadeItem, MakeAbility, MakeJob, MakeModel, MakeState, ManyEstimate,
  RunProposal, RunView,
} from "@/lib/make-api";

/** The READY models of Draw: a plain one, a benched one, the user's own one,
 *  a paid route with a price and one without. */
export const MODELS: MakeModel[] = [
  { id: "image.fast-draw-1", name: "Fast Draw 1", family: "flux", own: false, benched: false, paid: false, price: null },
  { id: "image.detail-xl", name: "Detail XL", family: "sdxl", own: false, benched: true, paid: false, price: null },
  { id: "image.ponyrealism-v23ultra.safetensors", name: "ponyRealism_V23ULTRA", family: "pony", own: true, benched: false, paid: false, price: null },
  { id: "cloud.picture-pro", name: "Cloud Picture Pro", family: null, own: false, benched: false, paid: true, price: "$0.04 a picture" },
  { id: "cloud.picture-lite", name: "Cloud Picture Lite", family: null, own: false, benched: false, paid: true, price: null },
];

const QUALITY = { kind: "choice" as const, values: ["quick", "best"], default: "quick" };

export function drawAbility(o: Partial<MakeAbility> = {}): MakeAbility {
  return {
    id: "draw", name: "Draw", state: "ready", label: "Ready", message: null, runnable: true,
    estimates: { quick: { seconds: 5.06, basis: "test" }, best: { seconds: 15.07, basis: "test" } },
    starts: { quick: null, best: null },
    settings: { quick: { shape: "square", count: 1, width: 1024, height: 1024 },
                best: { shape: "square", count: 1, width: 1024, height: 1024 } },
    setup: null, output: "image", user_params: { quality: QUALITY },
    own_engines: [{ id: MODELS[2]!.id, name: MODELS[2]!.name, family: "pony" }],
    models: MODELS, placement: "main", position: 1, ...o,
  };
}

export function makeState(jobs: MakeJob[] = [], draw: Partial<MakeAbility> = {}): MakeState {
  return {
    abilities: [
      { ...drawAbility({ id: "write", name: "Write", output: "text", models: [], own_engines: [],
          settings: { quick: {}, best: {} }, placement: "main", position: 0 }) },
      drawAbility(draw),
    ],
    jobs,
    draw: {
      shapes: [
        { id: "square", label: "Square", width: 1024, height: 1024 },
        { id: "portrait", label: "Portrait", width: 896, height: 1152 },
      ],
      counts: [1, 2, 4], default: { shape: "square", count: 1 },
    },
  };
}

/** Three chips on, in the backend's words (make.estimate_many): Fast Draw 1
 *  (its own test, loaded now), Detail XL (past runs, needs a load), Cloud
 *  Picture Pro (never measured) — so the sum is unknown and the basis says
 *  which. `known`: Cloud Picture Pro was measured but its load was not — the
 *  load counts as 0, both bases say so, the sum shows. */
export function manyEstimate(known = false): ManyEstimate {
  const per = [
    { model: MODELS[0]!.id, name: MODELS[0]!.name, seconds: 6, basis: "from this model's own test; loaded now",
      load_s: 0, price: null },
    { model: MODELS[1]!.id, name: MODELS[1]!.name, seconds: 14, basis: "from your last 4 runs of this model",
      load_s: 25, price: null },
    { model: MODELS[3]!.id, name: MODELS[3]!.name, seconds: known ? 9 : null,
      basis: known ? "from your last 2 runs of this model; load time unknown" : "time unknown — never measured here",
      load_s: null, price: "$0.04 a picture" },
  ];
  return known
    ? { seconds: 6 + 14 + 25 + 9, per_model: per,
        basis: "3 models one after another, each with one model load — the load of Cloud Picture Pro was never measured and is not counted" }
    : { seconds: null, per_model: per, basis: "time unknown for Cloud Picture Pro — never measured here" };
}

const PICK_SAYS: Record<string, string> = {
  pin: "you picked it for this make.",
  module: "the suggestion for Draw.",
};

export function job(id: string, model: MakeModel, o: Partial<MakeJob> = {}): MakeJob {
  return {
    id, ability: "draw", words: "a lighthouse at dusk", quality: "quick", settings: { shape: "square", count: 1 },
    state: "waiting", message: "", pct: null, ahead: 0, created_at: "", started_at: null, finished_at: null,
    wall_s: null, asset_ids: [], error: null, from_asset: null, mode: "new",
    pick: { model: model.id, name: model.name, kind: null, kind_name: null, kind_by: "unsure", rule: "pin",
            says: `${model.name} — ${PICK_SAYS.pin}` },
    ...o,
  };
}

/** POST /api/make with engines: one job per model, in the models' order. */
export function compareAnswer(models: MakeModel[], group = "cmp-1"): CompareAnswer {
  return {
    jobs: models.map((m, i) => job(`j${i + 1}`, m, { ahead: i })),
    compare: { group, total: models.length },
  };
}

export function madeItem(id: string, o: Partial<MadeItem> = {}): MadeItem {
  return {
    id, kind: "picture", mime: "image/png", name: `${id} picture`, words: "a lighthouse at dusk",
    ability: "draw", ability_name: "Draw", duration_s: null, made_at: null, wall_s: 6, quality: "quick",
    has_recipe: true, can_again: true, can_longer: false, url: `/api/assets/media/${id}/file`, ...o,
  };
}

/** The results of one make with three models, newest first as Made lists them. */
export function compareItems(group = "cmp-1"): MadeItem[] {
  const ms = [MODELS[0]!, MODELS[1]!, MODELS[3]!];
  return ms.map((m, i) => madeItem(`c${i}`, {
    name: `lighthouse ${m.name}`,
    model: { id: m.id, name: m.name, cloud: false },
    pick: { model: m.id, name: m.name, rule: "pin", says: `${m.name} — ${PICK_SAYS.pin}` },
    compare: { group, index: i, total: ms.length },
  })).reverse();
}

/** GET /api/made/compare/{group}: the summary and the results in the models' order. */
export function compareGroup(group = "cmp-1"): CompareGroupItems {
  return {
    group: { group, total: 3, module: "draw", seed: 4242, made_at: null },
    items: [...compareItems(group)].reverse(),
  };
}

/** A Prompt Set proposal over two models, as propose.py answers it: 2
 *  prompts × 2 models = 4 rows, prompt-major (row = prompt × 2 + model), each
 *  model pinned to its own Recipe version. */
export function setsProposal(known = true): RunProposal {
  const prompts = ["owl", "fox"].map((x) => ({ values: { s1: x }, words: `an ${x} in a misty valley` }));
  const ms = [MODELS[0]!, MODELS[3]!];
  const engines = ms.map((m, i) => ({ engine: m.id, name: m.name, recipe_id: `rc-${i}`, version: [2, 5][i]! }));
  return {
    token: "run7.0.4.abc", run: "run7", state: "proposed", first: 0, upto: 4, count: 4, total: 4, rest: 0,
    rows: prompts.flatMap((p, i) => ms.map((m, k) => ({ index: i * ms.length + k, ...p, engine: m.id }))),
    module: "draw", quality: "quick", recipe: { id: "rc-0", version: 2 },
    estimate: known
      ? { seconds: 70, per_prompt: 17.5, source: "models", runs: null,
          basis: "2 models one after another, each with one model load" }
      : { seconds: null, per_prompt: null, source: null, runs: null,
          basis: "time unknown for Cloud Picture Pro — Try 3 first measures it" },
    translations: { translator: false, prompts: 0, fresh: 0, remembered: 0 },
    engines,
    per_model: [
      { model: ms[0]!.id, name: ms[0]!.name, seconds: 12, basis: "from 6 runs of this version", load_s: 0,
        price: null, recipe: { id: "rc-0", version: 2 }, count: 2 },
      { model: ms[1]!.id, name: ms[1]!.name, seconds: known ? 58 : null,
        basis: known ? "from 2 runs of this version" : "time unknown", load_s: 0,
        price: "$0.04 a picture", recipe: { id: "rc-1", version: 5 }, count: 2 },
    ],
  };
}

/** A run said yes to over two models: each row once per model. */
export function setsRun(): RunView {
  const ms = [MODELS[0]!, MODELS[3]!];
  const values = [{ s1: "owl" }, { s1: "fox" }];
  return {
    id: "run7", state: "done", module: "draw", quality: "quick", recipe_id: "rc", recipe_version: 2,
    image_seed: 9, pick_seed: 7, count: 4, total: 4, states: { done: 4 }, job_id: "j",
    prompt: {
      name: "", module: "draw", quality: "quick", pick_seed: 7, exclusions: [],
      segments: [{ text: "an " }, { set: "s1" }, { text: " in a misty valley" }],
      sets: [{ id: "s1", name: "animal", list: "L1", rule: "every", n: 1, fixed: null, weights: {} }],
      engines: ms.map((m) => m.id),
    },
    lists: { L1: { name: "animals", items: ["owl", "fox"] } },
    engines: ms.map((m, i) => ({ engine: m.id, name: m.name, recipe_id: `rc-${i}`, version: i + 2 })),
    rows: ms.flatMap((m, mi) => values.map((v, vi) => {
      const idx = mi * values.length + vi;
      return {
        idx, values: v, words: `an ${v.s1} in a misty valley`, state: "done", make_job_id: `m${idx}`,
        asset_id: `s${idx}`, error: null, asked: true, engine: m.id,
        pick: { model: m.id, name: m.name, rule: "pin", says: `${m.name} — ${PICK_SAYS.pin}` },
      };
    })),
  };
}
