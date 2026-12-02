// <!-- AGENT_HEADER
// role: code
// purpose: Model judging (owner 2026-11-04): the judge sheet on a Made result,
//   strengths / weaknesses per model, the blind arena. Server:
//   orchestrator/api/judge_api.py (ai_models/judge_sheet + ai_models/arena).
//   Every path is a PRODUCE path, so inside an isolation it reads and writes
//   the isolation's store only. Names, criteria and plain-word lines are the server's.
// index: types | judgeApi | arenaApi | JUDGE_KEY / ARENA_KEY
// AGENT_HEADER_END -->
import { api } from "./api";
import type { MadeKind } from "./make-api";

/** One step of the three-step scale. */
export type JudgeStep = "good" | "ok" | "poor";

export interface JudgeCriterion {
  id: string;
  name: string;
  hint?: string | null;
}

/** What the sheet asks per Made kind (the server's data file) + tags used. */
export interface JudgeCriteria {
  scale: { id: JudgeStep; name: string }[];
  kinds: Partial<Record<MadeKind, JudgeCriterion[]>>;
  /** "picture" -> "Pictures" (the data file's words) */
  kind_names: Partial<Record<MadeKind, string>>;
  overall: JudgeCriterion;
  tags: { tag: string; n: number }[];
}

/** A result's sheet as stored (`meta.judge`). */
export interface JudgeState {
  criteria?: Record<string, JudgeStep>;
  tags?: string[];
  at?: string;
}

export interface JudgeLine {
  criterion: string;
  name: string;
  k: number;
  n: number;
  share: number;
  /** "Faces: 4 of 5 judged good" */
  says: string;
  examples: string[];
}

export interface ArenaPlace {
  rank: number | null;
  of: number;
  rating: number;
  votes: number;
  won: number;
  lost: number;
  even: number;
  both_bad: number;
  enough: boolean;
  /** "not enough judged yet (n)" under the rule */
  says: string | null;
}

export interface JudgedKind {
  kind: MadeKind;
  judged: number;
  criteria: { criterion: string; name: string; good: number; ok: number; poor: number; n: number; enough: boolean }[];
  strengths: JudgeLine[];
  weaknesses: JudgeLine[];
  tags: { tag: string; n: number }[];
  says: string | null;
  arena: ArenaPlace | null;
}

export interface JudgedModel {
  model: string;
  name: string;
  kinds: JudgedKind[];
}

export interface Judged {
  rule: { min_judged: number; strong_share: number; weak_share: number; top: number; examples: number };
  arena_rule: { min_votes: number; prior: number };
  models: JudgedModel[];
}

/** One side of a pair: what to show — nothing that names its model. */
export interface ArenaSide {
  id: string;
  kind: MadeKind;
  mime: string | null;
  url: string;
  duration_s: number | null;
}

export interface ArenaPair {
  pair: string | null;
  kind: MadeKind;
  words?: string;
  source?: "compare" | "list" | "words";
  left?: ArenaSide;
  right?: ArenaSide;
  left_to_judge?: number;
}

export type ArenaOutcome = "left" | "right" | "tie" | "both_bad";

export interface ArenaVote {
  id: number;
  pair: string;
  outcome: ArenaOutcome;
  criteria: string[];
  reveal: { left: { id: string | null; name: string }; right: { id: string | null; name: string } };
}

export interface ArenaRow extends ArenaPlace {
  model: string;
  name: string;
}

export interface ArenaRanking {
  kind: MadeKind;
  votes: number;
  models: ArenaRow[];
  criteria: { criterion: string; name: string; votes: number; models: ArenaRow[] }[];
}

export interface ArenaPage {
  kinds: { kind: MadeKind; pairs: number; models: number; voted: number }[];
  rule: { min_votes: number };
  rankings: Partial<Record<MadeKind, ArenaRanking>>;
}

export const JUDGE_KEY = ["judge"] as const;
export const ARENA_KEY = ["arena"] as const;

const post = (body: unknown) => ({ method: "POST", body: JSON.stringify(body) });

export const judgeApi = {
  criteria: () => api<JudgeCriteria>("/api/made/judge/criteria"),
  /** taps ({criterion: step | null}) and / or the whole tag list, one write */
  judge: (id: string, body: { criteria?: Record<string, JudgeStep | null>; tags?: string[] }) =>
    api<{ id: string; kind: MadeKind; judge: JudgeState | null }>(
      `/api/made/${encodeURIComponent(id)}/judge`, post(body)),
  judged: () => api<Judged>("/api/model-shelf/judged"),
};

export const arenaApi = {
  page: () => api<ArenaPage>("/api/model-shelf/arena"),
  pair: (kind: string, skip: readonly string[] = []) => {
    const sp = new URLSearchParams({ kind });
    for (const s of skip) sp.append("skip", s);
    return api<ArenaPair>(`/api/model-shelf/arena/pair?${sp.toString()}`);
  },
  vote: (body: { left: string; right: string; outcome: ArenaOutcome; criteria: string[] }) =>
    api<ArenaVote>("/api/model-shelf/arena/votes", post(body)),
  undo: (id: number) => api<{ ok: boolean }>(`/api/model-shelf/arena/votes/${id}`, { method: "DELETE" }),
};
