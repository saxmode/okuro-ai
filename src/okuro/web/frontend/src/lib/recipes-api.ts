// <!-- AGENT_HEADER
// role: code
// purpose: API client for Recipes in PRODUCE (okuro-produce R5): the Recipe
//   versions of a Module, an owner-only side by side of 2–3 versions on the
//   same words / start picture / seed (POST /api/recipes/{id}/compare), and the
//   verdicts — per result: rating, comment and the settings that ran
//   (GET /api/recipes/{id}/verdicts). A Recipe id is "<module>/<model>": its
//   slash stays a path separator (the server's {recipe_id:path}). The Modules
//   by status (GET /api/modules?status=draft) — what "Not on Make yet" lists.
// index: types | recipePath | recipesApi | RecipeTakes | ModulePort | ModuleRow | modulesApi
// AGENT_HEADER_END -->
import type { ChoiceProof } from "./readiness";
import { api } from "./api";

export type RecipeStatus = "draft" | "tested" | "live" | "retired";

export interface RecipeRow {
  id: string;
  version: number;
  module: string;
  model_ref: string;
  status: RecipeStatus;
  runner: string;
  modes: string[];
  settings: Record<string, Record<string, unknown>>;
}

export interface CompareJob {
  slot: string;
  job_id: string;
  version: number;
  status: RecipeStatus;
}

export interface CompareRow {
  group: string;
  words: string;
  image: string | null;
  seed: number;
  jobs: CompareJob[];
  /** the input files every version of the row got, by port */
  inputs?: Record<string, string>;
}

export interface RecipeCompareRun {
  group: string;
  recipe_id: string;
  module: string;
  versions: number[];
  quality: "quick" | "best";
  rows: CompareRow[];
}

/** What the submitted graph executed (inference/run_record.walk_executed). */
export type Executed = Record<string, unknown>;

export interface Verdict {
  asset_id: string;
  kind: string;
  url: string;
  recipe_id: string;
  version: number;
  pinned: boolean;
  words: string | null;
  image: string | null;
  seed: number | null;
  quality: string | null;
  batch: string | null;
  rating: number | null;
  comment: string | null;
  executed: Executed;
  /** the knobs the run was asked for ({seconds: 9}); absent on an older server */
  user_params?: Record<string, unknown>;
  /** the same in the server's words ("9 seconds · 3 hops"); null = the Recipe's own default */
  format_label?: string | null;
  output: Record<string, unknown>;
  mismatch: string[];
  made_at: string | null;
  wall_s: number | null;
}

/** "draw/image.x" -> "draw/image.x" with each segment encoded, the slash kept. */
export function recipePath(id: string): string {
  return id.split("/").map(encodeURIComponent).join("/");
}

export const recipesApi = {
  list: (p: { module?: string; status?: RecipeStatus }) => {
    const sp = new URLSearchParams();
    if (p.module) sp.set("module", p.module);
    if (p.status) sp.set("status", p.status);
    const q = sp.toString();
    return api<{ recipes: RecipeRow[] }>(`/api/recipes${q ? `?${q}` : ""}`);
  },
  /** Owner only: 2–3 versions x 0–6 prompt rows; same seed per row; the
   *  input files (by the Module's port) are shared by every row and version. */
  compare: (
    id: string,
    body: {
      versions: number[];
      prompts: { words: string; image?: string | null }[];
      inputs?: Record<string, string>;
      quality: "quick" | "best";
      seed?: number;
    },
  ) =>
    api<RecipeCompareRun>(`/api/recipes/${recipePath(id)}/compare`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  /** What each version can read: the Module's file ports and, per version,
   *  the ports its graph reads per mode and over all modes. */
  takes: (id: string) => api<RecipeTakes>(`/api/recipes/${recipePath(id)}/takes`),
  /** one version named by its test, as every go-live confirm names it */
  proof: (id: string, version: number) =>
    api<{ recipe: string; version: number; says: string; proof: ChoiceProof }>(
      `/api/recipes/${recipePath(id)}/proof?version=${version}`),
  /** Owner only: a tested version becomes the one Make uses (the one in use retires). */
  setLive: (id: string, version: number) =>
    api<RecipeRow>(`/api/recipes/${recipePath(id)}/live`, {
      method: "POST",
      body: JSON.stringify({ version, owner_action: true }),
    }),
  verdicts: (id: string, p: { version?: number; batch?: string }) => {
    const sp = new URLSearchParams();
    if (p.version != null) sp.set("version", String(p.version));
    if (p.batch) sp.set("batch", p.batch);
    const q = sp.toString();
    return api<{ verdicts: Verdict[] }>(`/api/recipes/${recipePath(id)}/verdicts${q ? `?${q}` : ""}`);
  },
};

/** What a Recipe's versions can read (GET /api/recipes/{id}/takes). */
export interface RecipeTakes {
  recipe_id: string;
  module: string;
  ports: Record<string, ModulePort>;
  versions: { version: number; status: RecipeStatus; reads: string[]; modes: Record<string, string[]> }[];
}

/** One port of a Module (data): its medium, whether a run needs it, and the
 *  role(s) its file plays. */
export interface ModulePort {
  media: string;
  required?: boolean;
  role?: string;
  roles?: string[];
}

/** A Module row (the Module contract) as the Modules API gives it. */
export interface ModuleRow {
  id: string;
  label: string;
  status: "draft" | "live" | "retired";
  modes: string[];
  ports?: Record<string, ModulePort>;
}

export const modulesApi = {
  list: (status?: ModuleRow["status"]) =>
    api<{ modules: ModuleRow[] }>(`/api/modules${status ? `?status=${encodeURIComponent(status)}` : ""}`),
  /** One Module row — a draft one too (what a Recipe compare reads its ports from). */
  get: (id: string) => api<ModuleRow>(`/api/modules/${encodeURIComponent(id)}`),
};
