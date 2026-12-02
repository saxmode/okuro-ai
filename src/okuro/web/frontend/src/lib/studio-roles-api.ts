// <!-- AGENT_HEADER
// role: code
// purpose: Client of the ROLE COMPILER (S3c routes under /api/make, S3d page):
//   a Maker's role edges are compiled into a plan (POST /compile — pure: no
//   job, no model), each role with a badge (exact · two steps · by words ·
//   not possible) and its `why`, and at most ONE question with an answer
//   already picked; an answer is remembered (POST /compile/answer) so the
//   same drop asks nothing next time. The "use as" catalogue and one Maker's
//   coverage feed the role menu; POST /translate writes the words the
//   Maker's model would get and keeps a ticket (`preview`) the Make reuses.
//   Pure helpers: the badge of role i, the plan's step names, the read-step
//   slots {{step N: FIELD}} filled from a reading. (The SENTENCE FACE built
//   from a Maker's roles is gone since S3: its references are one slot,
//   studio-maker ReferenceSlot.)
//   Every call goes through api() (the isolation stamp); the caller drops an
//   answer that lands after the scope changed (scopeMark).
// index: How | HOW | HOW_WORD | HOW_TONE | UseAs | Catalogue | Badge | StepInput | PlanStep
//   | Question | Compiled | CompileRole | CompileBody | Translated | rolesApi | badgeOf
//   | roleOf | READ | SLOT | slotsIn | fillSlots | readField | modelName
// AGENT_HEADER_END -->
import { api } from "./api";
import type { MakeAbility } from "./make-api";
import type { Handle, Reading } from "./studio-reader-api";

/** How faithfully a Maker can follow one role (the badge ladder, best first). */
export type How = "exact" | "two_step" | "by_words" | "none";

export const HOW: readonly How[] = ["exact", "two_step", "by_words", "none"];

export const HOW_WORD: Record<How, string> = {
  exact: "exact", two_step: "two steps", by_words: "by words", none: "not possible",
};

/** The badge's look — the kit's status tokens only. */
export const HOW_TONE: Record<How, string> = {
  exact: "border-success text-success", two_step: "border-info text-info",
  by_words: "border-border text-fg-muted", none: "border-error text-error",
};

export interface UseAs {
  id: string;
  family: string;
  label: string;
  takes: string[];
  shapes: string[];
  words: boolean;
}

export interface Catalogue {
  families: string[];
  how: How[];
  use_as: UseAs[];
}

/** One role's badge in a compiled plan. `role` is the index of the role
 *  edge it belongs to (the order the page sent them in). */
export interface Badge {
  how: How;
  via: unknown[];
  why: string;
  role: number;
  remembered?: boolean;
  preselected?: boolean;
}

export interface StepInput {
  port: string;
  from: { role?: number; asset?: string; step?: number };
  focus?: string;
  as?: string;
}

/** One step of the plan: a read (module "read"), a step before the Maker, or the Maker itself (last). */
export interface PlanStep {
  step: number;
  module: string;
  engine?: string;
  uses: string[];
  inputs: StepInput[];
  /** the one words string the step's Make sends (the Maker step always) */
  words?: string;
  words_from?: unknown[];
  /** a read step: the fields the Maker's words take ("description" | "handle:<Name>") */
  output?: string[];
  note: string;
}

export interface Question {
  role: number;
  slot: "use_as";
  text: string;
  options: { id: string; label: string; how: How }[];
  preselected: string | null;
}

export interface Compiled {
  ok: boolean;
  badges: Record<string, Badge>;
  plan: PlanStep[];
  question?: Question;
  notice?: string;
}

export type CompileRole = {
  use_as?: string | null;
  from: { asset: string } | { text: string } | { reading: { id: string; handle: string } };
  focus?: { text: string };
};

export interface CompileBody {
  maker: string;
  engine?: string;
  quality?: "quick" | "best";
  words?: string;
  roles: CompileRole[];
}

/** POST /api/make/translate: the words the model gets (`sent`) and the ticket. */
export interface Translated {
  sent: string;
  translated?: boolean;
  notice?: string | null;
  preview?: string | null;
  engine?: string | null;
  words?: string;
}

const post = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });
const enc = encodeURIComponent;

export const rolesApi = {
  catalogue: () => api<Catalogue>("/api/make/use-as"),
  /** {use_as: badge} of every catalogue role on one Maker (a model, or the best of its models) */
  coverage: (module: string, engine?: string | null) =>
    api<Record<string, { how: How }>>(`/api/make/use-as/coverage?module=${enc(module)}${engine ? `&engine=${enc(engine)}` : ""}`),
  compile: (body: CompileBody) => api<Compiled>("/api/make/compile", post(body)),
  /** remember one answer: (aspect -> this Maker's kind) is used as `use_as` */
  answer: (b: { aspect: string; maker_kind: string; use_as: string }) =>
    api<{ aspect: string; maker_kind: string; use_as: string; count: number }>("/api/make/compile/answer", post(b)),
  translate: (b: {
    ability: string; words: string; quality: "quick" | "best"; engine?: string; settings?: Record<string, string>;
  }) => api<Translated>("/api/make/translate", post(b)),
};

/** The role (use-as id) and badge the compile gave role edge `i` — null when
 *  it was left out (two things on one role, or nothing can use it). */
export function badgeOf(c: Compiled | null | undefined, i: number): { use_as: string; badge: Badge } | null {
  if (!c) return null;
  for (const [use_as, badge] of Object.entries(c.badges)) if (badge.role === i) return { use_as, badge };
  return null;
}

/** What role edge `i` is used as: the answer on the edge, else what the compile picked. */
export function roleOf(c: Compiled | null | undefined, i: number, asked: string | null): string | null {
  return asked ?? badgeOf(c, i)?.use_as ?? null;
}

/** The plan's read step module. */
export const READ = "read";

/** A read step's slot in the Maker's words: {{step N: FIELD}}. */
export const SLOT = /\{\{step (\d+): ([^}]+)\}\}/g;

/** The slots in `words`, in order. */
export function slotsIn(words: string): { step: number; field: string }[] {
  return [...words.matchAll(SLOT)].map((m) => ({ step: Number(m[1]), field: m[2]!.trim() }));
}

/** `words` with every slot filled by `value(step, field)`. */
export function fillSlots(words: string, value: (step: number, field: string) => string): string {
  return words.replace(SLOT, (_m, n: string, f: string) => value(Number(n), f.trim()));
}

/** What a reading answers for one slot FIELD: its description, or the peek of
 *  the handle "handle:<Name>" (by name, any case) — that handle missing, the
 *  description (`missing` says so). */
export function readField(r: Pick<Reading, "description" | "handles">, field: string): { text: string; missing: boolean } {
  if (field.startsWith("handle:")) {
    const name = field.slice("handle:".length).toLowerCase();
    const h: Handle | undefined = r.handles.find((x) => x.name.toLowerCase() === name);
    if (h) return { text: h.peek, missing: false };
    return { text: r.description, missing: true };
  }
  return { text: r.description, missing: false };
}

/** A model's plain name (okuro's model chips, GET /api/make `models[{id,
 *  name}]`) — the Module's own list first, then any Module's. Null when no
 *  list names it: the page then says so in words, never shows the id. */
export function modelName(
  abilities: readonly Pick<MakeAbility, "id" | "models">[] | undefined, module: string | null | undefined,
  engine: string | null | undefined,
): string | null {
  if (!engine || !abilities) return null;
  const own = abilities.find((a) => a.id === module)?.models?.find((m) => m.id === engine);
  if (own) return own.name;
  for (const a of abilities) {
    const m = a.models?.find((x) => x.id === engine);
    if (m) return m.name;
  }
  return null;
}
