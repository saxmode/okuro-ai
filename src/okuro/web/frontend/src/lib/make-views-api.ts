// <!-- AGENT_HEADER
// role: code
// purpose: MAKE VIEWS (/api/make/views, server media/views): one request makes
//   a SET of views of one picture — front, half-right, right, back, left,
//   half-left by default — with one model. `plan` says what it would do before
//   anything runs (the model and why, the mechanism, the angles, the default
//   words, the room left in the kept thing); `start` queues the set (a kept
//   thing's main picture, or a Made picture — kept first when `keep` names it);
//   `status` follows it, one row per view. Every call goes through api(), so a
//   start carries the page's X-Okuro-Scope stamp and the set runs, lands in
//   Made and joins the kept thing in the scope the page runs in.
// index: ViewsPlan | ViewsAngle | ViewsStart | ViewsStatus | ViewRow | viewsApi | viewsKey | VIEW_DONE
// AGENT_HEADER_END -->
import { api } from "./api";
import type { MakeJob } from "./make-api";

const BASE = "/api/make/views";

export interface ViewsAngle {
  /** okuro's frame: the subject's own side, 0 = front, 90 = their right */
  side: number;
  label: string;
  ticked: boolean;
}

/** GET /api/make/views/plan — what one set would do, before anything runs. */
export interface ViewsPlan {
  asset: string;
  cast: string | null;
  module: string;
  module_label: string;
  engine: string | null;
  engine_name: string | null;
  /** "same": the model that made the picture; "quick": the Edit's quick choice */
  rule: "same" | "quick";
  says: string;
  mechanism: "repeat" | "chain";
  mechanism_says: string;
  refs: number;
  angles: ViewsAngle[];
  /** what a side's name means, said once */
  frame: string;
  words: string;
  /** how many more pictures the kept thing holds */
  room: number;
}

export interface ViewsStartBody {
  asset?: string;
  cast?: string;
  keep?: { name: string; role?: string; facts?: string[] };
  sides?: number[];
  height?: number;
  words?: string;
}

export interface ViewsStart {
  views: {
    set: string;
    total: number;
    mechanism: "repeat" | "chain";
    since: number;
    cast: string | null;
    engine: string | null;
    rule: "same" | "quick";
    says: string;
  };
  jobs: MakeJob[];
}

/** One view of a set: a chain's view not reached yet is "next"; after a view
 *  that did not finish, the rest are "stopped". */
export interface ViewRow {
  index: number;
  side: number;
  label: string;
  state: "waiting" | "running" | "done" | "failed" | "cancelled" | "next" | "stopped";
  job: string | null;
  asset: string | null;
  pct: number | null;
  message: string | null;
  error: string | null;
}

export interface ViewsStatus {
  set: string;
  total: number;
  mechanism: "repeat" | "chain";
  cast: string | null;
  of: string;
  frame: string;
  views: ViewRow[];
}

/** The states after which a view changes no more. */
export const VIEW_DONE: ReadonlySet<ViewRow["state"]> = new Set(["done", "failed", "cancelled", "stopped"]);

export const viewsApi = {
  plan: (q: { asset?: string; cast?: string }) => {
    const p = new URLSearchParams();
    if (q.asset) p.set("asset", q.asset);
    if (q.cast) p.set("cast", q.cast);
    return api<ViewsPlan>(`${BASE}/plan?${p.toString()}`);
  },
  start: (body: ViewsStartBody) => api<ViewsStart>(BASE, { method: "POST", body: JSON.stringify(body) }),
  status: (set: string, since: number) =>
    api<ViewsStatus>(`${BASE}/${encodeURIComponent(set)}?since=${encodeURIComponent(String(since))}`),
};

/** The query keys, per scope: nothing of a set inside an isolation is cached for normal okuro. */
export const viewsKey = {
  plan: (scope: string | null, asset: string | null, cast: string | null) =>
    ["make", "views-plan", scope ?? "-", asset ?? "-", cast ?? "-"] as const,
  status: (scope: string | null, set: string) => ["make", "views", scope ?? "-", set] as const,
};
