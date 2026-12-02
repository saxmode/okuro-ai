// <!-- AGENT_HEADER
// role: code
// purpose: Client of okuro-studio's server runner (S1-b routes under
//   /api/make/flows/{id}, S1-e page): a run of a flow is made on the server by
//   a `studio_flow` job, so closing the page never stops it. The page asks for
//   the estimate, starts a run (targets = nodes | "all"), finds the flow's open
//   run again when it reopens, follows it, and pauses / resumes / cancels it;
//   per node it reads the takes and chooses / locks / unlocks one, or asks for
//   another take (the server picks its seed — the page never writes one).
//   Pure helpers turn the server's answers into plain words: the estimate
//   ("≈ 10 min · from your last runs", "not measured yet" — never invented),
//   why a run waits (its hold's `says`), each node's state, and which node
//   Step makes next. S3d: a Maker's run follows its compiled plan — the run
//   node lists its steps ({step, module, state, take?}); a take names the
//   step that made it (0 = the final result, the only one that flows on).
//   Film plan A3: a step whose final words lost a kept fact parks the run; the
//   node carries its fact check, and Make anyway is one more run verb.
//   Character I: a picture or clip that may not show a kept person parks the
//   run after it is made; the node and its takes carry the same-person check,
//   and Make again / Keep it anyway are two more run verbs.
//   Package G (2026-11-19): waitingSteps — what in a run waits for YOUR choice
//   (the run bar's "Waiting for you: N" chip and Studio's Next line).
// index: RunState | RunHold | RunStep | FactsCheck | IdentityCheck | RunNode | FlowRun | Take | NodeView
//   | Estimate | Targets | RunAction | studioRunsApi | runRefusal | isOpen | needsResume | estimateWords
//   | holdWords | factsWaiting | factsWaitingIn | identityWaiting | identityWaitingIn | identityNote
//   | NodeShow | nodeShow | nextStep | madeTakes | stepTake | WaitingStep | waitingSteps
// AGENT_HEADER_END -->
import { api, ApiError } from "./api";
import { plainReason } from "./studio-flows-api";
import { runOrder, type StudioDoc } from "./studio-graph";

export type RunState = "waiting" | "running" | "parked" | "done" | "failed" | "cancelled";

/** Why a run waits — exactly {by, says}, `says` plain words with no prefix:
 *  parked (you · locked · ended — Resume), or waiting and going on by itself
 *  (quiet window · GPU room · update). */
export interface RunHold {
  by: "you" | "locked" | "ended" | "update" | "quiet" | "gpu" | (string & {});
  says: string;
  at?: string;
}

/** One step of a Maker's plan in a run (S3e): its state, and the take it made. */
export interface RunStep {
  step: number;
  module: string;
  state: "waiting" | "running" | "done" | "failed" | "skipped" | "cancelled" | (string & {});
  take?: string | null;
}

/** One lost or changed fact, as the server words it (Film plan A3). */
export interface FactLost { cast: string | null; name: string | null; fact: string; before?: boolean }
export interface FactChanged { cast: string | null; name: string | null; fact: string; was: string; now: string; family: string }

/** A step's FACT CHECK (Film plan A3): the final words it would send against
 *  the facts of the kept things it takes — lost (the run waits for you:
 *  Edit the words or Make anyway), made anyway (you said so), or every fact held. */
export interface FactsCheck {
  state: "lost" | "anyway" | "ok" | (string & {});
  step?: number;
  lost?: FactLost[];
  changed?: FactChanged[];
  checked?: number;
  /** the final words the step would send (after its translator) */
  sent?: string;
  /** the plain words of what was lost or changed */
  says?: string;
  anyway?: { by: string; at: string }[];
}

/** One kept person's answer in a same-person check (Character I). */
export interface IdentityPerson {
  cast: string;
  name: string | null;
  /** how the step was given the person: "exact" (a picture) or "by_words" */
  how?: string | null;
  same?: "yes" | "no" | "unsure" | null;
  reasons?: string[];
  state?: string;
  error?: string | null;
}

/** A take's SAME-PERSON CHECK (Character I): okuro's local vision model compared
 *  the picture or clip it made with the kept person's pictures — checking,
 *  the same person, unsure (shown, never waits), different (the run waits for
 *  you: Make again or Keep it anyway), kept anyway, made again, not checked. */
export interface IdentityCheck {
  state: "checking" | "same" | "unsure" | "different" | "anyway" | "again" | "unchecked" | "skipped" | (string & {});
  /** the plain words of what okuro thinks, with why */
  says?: string;
  checks?: IdentityPerson[];
  who?: { cast: string; name: string | null; how?: string | null }[];
  /** the people the step got only as words (the model never saw their picture) */
  by_words?: string[];
  anyway?: { by: string; at: string };
  /** a take's check: its run is parked on it now */
  waits?: boolean;
  /** a node's check in a run: the take it is on, and the plan step that made it */
  take?: string;
  step?: number;
}

/** One node of a run, as the server follows it. */
export interface RunNode {
  state: "waiting" | "running" | "done" | "failed" | "skipped" | "cancelled" | "locked" | (string & {});
  job: string | null;
  pct: number | null;
  message: string | null;
  error: string | null;
  take: string;
  asset_ids: string[];
  chosen: string | null;
  locked: boolean;
  stale: boolean;
  stale_why: string | null;
  /** a Maker run by its plan: each step's state (S3e) */
  steps?: RunStep[];
  /** its fact check (Film plan A3) */
  facts?: FactsCheck | null;
  /** its same-person check (Character I) — its own take or a step of its plan */
  identity?: IdentityCheck | null;
}

export interface FlowRun {
  id: string;
  flow_id: string;
  flow_version: number;
  targets: string[] | "all";
  state: RunState;
  hold: RunHold | null;
  job_id: string | null;
  started_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  finished_at: string | null;
  nodes: Record<string, RunNode>;
}

/** One take of a node (newest first in a NodeView). */
export interface Take {
  id: string;
  run_id: string;
  state: string;
  asset_ids: string[];
  chosen: boolean;
  locked: boolean;
  error: string | null;
  created_at: string | null;
  finished_at: string | null;
  /** the plan step that made it: 0 (or absent) = the node's final result */
  step?: number;
  /** its fact check (Film plan A3) */
  facts?: FactsCheck | null;
  /** its same-person check (Character I) */
  identity?: IdentityCheck | null;
  /** a score for a film (Music's Film): the film's length, the music's, and why they differ */
  score?: { clip_s: number | null; seconds: number | null; says: string | null } | null;
  /** picked from the Library by Replace (no run made it, owner F18b "A") */
  adopted?: boolean;
}

/** GET …/nodes/{node}: the node's takes and which one flows on. */
export interface NodeView {
  node: string;
  chosen: string | null;
  locked: boolean;
  stale: boolean;
  stale_why: string | null;
  takes: Take[];
}

export interface Estimate {
  /** the work + every MEASURED model load; null when a node's work was never measured */
  seconds: number | null;
  /** a model of the run must load and its load was never measured here */
  first_use?: boolean;
  per_node: {
    node: string;
    seconds: number | null;
    basis: "test" | "past" | (string & {}) | null;
    /** the node's model load, measured (null: loaded now, loaded before it, or never measured) */
    load_s?: number | null;
    first_use?: boolean;
    /** a role Maker: every step of its plan, each timed (null: no plan yet) */
    steps?: { step: number; module: string; seconds: number | null; basis: string | null }[] | null;
    /** why a node's time is not known yet, in the server's words */
    says?: string | null;
  }[];
}

/** What the estimate adds when a model's load was never measured (the
 *  server's studio_runs.FIRST_USE_SAYS). */
export const FIRST_USE_WORDS = "may take longer on first use";

export type Targets = string[] | "all";

/** What a person may do to a run: again / keep answer a same-person check (Character I). */
export type RunAction = "cancel" | "pause" | "resume" | "anyway" | "again" | "keep";

const BASE = "/api/make/flows";
const enc = encodeURIComponent;
const post = (body: unknown = {}): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

export const studioRunsApi = {
  /** How long a run of `targets` takes — Make's own measured numbers; nothing is queued. */
  estimate: (flow: string, targets: Targets) => api<Estimate>(`${BASE}/${enc(flow)}/estimate`, post({ targets })),
  /** `startedBy: "tonight"` — the run waits for the night rule's start (Run tonight, owner 2026-11-24). */
  start: async (flow: string, targets: Targets, startedBy?: "page" | "tonight") =>
    (await api<{ run: FlowRun }>(`${BASE}/${enc(flow)}/runs`, post(startedBy ? { targets, started_by: startedBy } : { targets }))).run,
  /** The flow's run that has not ended (one at a time), or null — how a reopened page finds it. */
  active: async (flow: string) =>
    (await api<{ active?: FlowRun | null }>(`${BASE}/${enc(flow)}/runs`)).active ?? null,
  get: (flow: string, run: string) => api<FlowRun>(`${BASE}/${enc(flow)}/runs/${enc(run)}`),
  /** Pause / Resume / Stop a run — or MAKE ANYWAY (Film plan A3): a run that waits on lost
   *  facts records your choice on the step's take and goes on with those words. */
  control: async (flow: string, run: string, action: RunAction) =>
    (await api<{ run: FlowRun }>(`${BASE}/${enc(flow)}/runs/${enc(run)}/${action}`, post())).run,
  node: (flow: string, node: string) => api<NodeView>(`${BASE}/${enc(flow)}/nodes/${enc(node)}`),
  take: (flow: string, node: string, take: string, action: "choose" | "lock" | "unlock") =>
    api<NodeView>(`${BASE}/${enc(flow)}/nodes/${enc(node)}/takes/${enc(take)}/${action}`, post()),
  /** REPLACE ON A MAKER (owner F18b "A"): a Library item becomes the node's chosen
   *  version — no run; 409 no_item / wrong_medium / busy / locked in plain words. */
  adopt: (flow: string, node: string, asset: string) =>
    api<NodeView>(`${BASE}/${enc(flow)}/nodes/${enc(node)}/takes/adopt`, post({ asset })),
  /** Another take of one node: a run of it the server gives a new seed. */
  anotherTake: async (flow: string, node: string) =>
    (await api<{ run: FlowRun }>(`${BASE}/${enc(flow)}/nodes/${enc(node)}/takes`, post())).run,
};

/** A refused run request, read by its `code` (S1-b): `busy` names the run
 *  that is going (the page follows it); the rest say why in `message`. */
export function runRefusal(e: unknown): { code: string; run?: string; message: string } | null {
  if (!(e instanceof ApiError)) return null;
  if (e.status === 404) return { code: "gone", message: "This flow or run is not here any more." };
  const body = e.details && typeof e.details === "object" ? (e.details as { detail?: unknown }).detail : undefined;
  const d = body && typeof body === "object" && !Array.isArray(body) ? (body as Record<string, unknown>) : {};
  if (e.status === 409 && typeof d.code === "string") {
    const said = typeof d.error === "string" ? d.error : e.message;
    switch (d.code) {
      // with its run id the page follows that run quietly; without one it says
      // plainly why nothing started — and where the run shows (the flow, opened again)
      case "busy":
        return { code: "busy", run: typeof d.run === "string" ? d.run : undefined,
          message: "Another run of this flow is already going. Open the flow again to see it." };
      case "nothing_to_run":
        return { code: "nothing_to_run", message: "Nothing to make: every node asked for is locked." };
      case "other_scope":
        return { code: "other_scope", message: "This flow belongs to another isolation, so it is not run here." };
      case "nothing_lost":
        return { code: "nothing_lost", message: "Nothing waits for Make anyway any more." };
      case "nothing_parked":
        return { code: "nothing_parked", message: "Nothing waits on a same-person check any more." };
      default:
        return { code: d.code, message: said.charAt(0).toUpperCase() + said.slice(1) };
    }
  }
  // a run route's 422 is {message, details} in plain words; FastAPI's own validation 422 is not
  if (e.status === 422) return { code: "bad", message: plainReason(e, "okuro could not read that request.") };
  return null;
}

const OPEN: ReadonlySet<string> = new Set(["waiting", "running", "parked"]);

/** A run that has not ended (waiting, running or parked). */
export function isOpen(run: FlowRun | null | undefined): boolean {
  return !!run && OPEN.has(run.state);
}

function duration(seconds: number): string {
  if (seconds < 60) return `${Math.max(1, Math.round(seconds))} s`;
  const min = Math.round(seconds / 60);
  if (min < 60) return `${min} min`;
  const h = Math.floor(min / 60);
  return min % 60 ? `${h} h ${min % 60} min` : `${h} h`;
}

/** Holds a run gets out of by itself — no Resume: the night quiet window,
 *  room on a card, okuro updating (S1-b 4fc04cdda: a deploy parks a running
 *  flow with `update`, "okuro is updating — it continues by itself"). */
const GOES_ON: ReadonlySet<string> = new Set(["quiet", "gpu", "update", "tonight"]);

/** A parked run that waits for the user's Resume (you · locked · ended) —
 *  never one that goes on by itself. */
export function needsResume(run: FlowRun | null | undefined): boolean {
  return !!run && run.state === "parked" && !GOES_ON.has(run.hold?.by ?? "");
}

/** The estimate in plain words — never a number the server did not give. */
export function estimateWords(est: Estimate | null | undefined): string | null {
  if (!est) return null;
  if (!est.per_node.length) return "nothing to make";
  if (est.seconds === null) return est.per_node.find((n) => n.says)?.says ?? "not measured yet";
  const bases = new Set(est.per_node.map((n) => n.basis));
  const from = bases.size === 1 && bases.has("past") ? "from your last runs"
    : bases.size === 1 && bases.has("test") ? "from okuro's test runs"
      : "from your last runs and okuro's tests";
  return `≈ ${duration(est.seconds)} · ${from}${est.first_use ? ` · ${FIRST_USE_WORDS}` : ""}`;
}

/** The server's words of a Pause (studio_runs.PAUSED_SAYS). */
const PAUSED_SAYS = "Paused by you";

/** Why a run waits, in plain words — the controller's hold rule: you →
 *  "Paused" (a Pause) or "Waiting for you: " + says (a step that needs you:
 *  its words lost a kept fact, its roles cannot be planned) · locked →
 *  "Waiting for you: " + says · quiet / gpu / update / ended → says as the
 *  server words it (`says` never carries a prefix). A parked run (you,
 *  locked, ended) is resumed with Resume; the others go on by themselves. */
export function holdWords(run: FlowRun | null | undefined): string | null {
  if (!run || !isOpen(run)) return null;
  const says = (run.hold?.says ?? "").trim();
  switch (run.hold?.by) {
    case "you": return says && says !== PAUSED_SAYS ? `Waiting for you: ${says}` : "Paused";
    case "locked": return says ? `Waiting for you: ${says}` : "Waiting for you";
    case undefined: return run.state === "parked" ? "Waiting for you" : null;
    default: return says || (run.state === "parked" ? "Waiting for you" : null);
  }
}

/** One step of a run that waits for the user's choice: the node it waits on
 *  (null = the run waits as a whole, no one node named) and the hold's words. */
export interface WaitingStep {
  node: string | null;
  says: string;
}

/** What in a run waits for YOUR choice — a step parked on lost facts or on a
 *  same-person check (each its own entry), or a run parked for you with no one
 *  node named (one entry). Never a Pause you made (you know about it: Resume),
 *  nor a run that goes on by itself (quiet window, GPU room, update). */
export function waitingSteps(run: FlowRun | null | undefined): WaitingStep[] {
  if (!run || !needsResume(run)) return [];
  const says = (run.hold?.says ?? "").trim();
  if (run.hold?.by === "you" && (!says || says === PAUSED_SAYS)) return [];
  const nodes = Object.keys(run.nodes ?? {}).filter((id) => factsWaiting(run, id) || identityWaiting(run, id));
  return nodes.length ? nodes.map((node) => ({ node, says })) : [{ node: null, says }];
}

/** The fact check a node's step WAITS on (Film plan A3): its run is parked and
 *  its words lost or changed a kept fact — null otherwise. */
export function factsWaiting(run: FlowRun | null | undefined, nodeId: string): FactsCheck | null {
  const f = run?.nodes?.[nodeId]?.facts;
  // the run's hold IS this check (a later Pause is not)
  return run?.state === "parked" && run.hold?.by === "you" && f?.state === "lost" && f.says === run.hold.says
    ? f : null;
}

/** The same, read from a node's takes (a view that has no run at hand: the Shots panel). */
export function factsWaitingIn(view: NodeView | undefined): { facts: FactsCheck; run: string } | null {
  const t = (view?.takes ?? []).find((x) => x.state === "waiting" && !x.step && x.facts?.state === "lost");
  return t?.facts ? { facts: t.facts, run: t.run_id } : null;
}

/** The same-person check a node WAITS on (Character I): its run is parked and a
 *  picture or clip it made may not show the kept person — null otherwise. */
export function identityWaiting(run: FlowRun | null | undefined, nodeId: string): IdentityCheck | null {
  const i = run?.nodes?.[nodeId]?.identity;
  // the run's hold IS this check (a later Pause is not)
  return run?.state === "parked" && run.hold?.by === "you" && i?.state === "different" && i.says === run.hold.says
    ? i : null;
}

/** The same, read from a node's takes (the Shots panel): the take whose run is parked on it. */
export function identityWaitingIn(view: NodeView | undefined): { identity: IdentityCheck; run: string; take: string } | null {
  const t = (view?.takes ?? []).find((x) => !x.step && x.identity?.state === "different" && x.identity.waits);
  return t?.identity ? { identity: t.identity, run: t.run_id, take: t.id } : null;
}

/** What a take's same-person check SHOWS when it does not wait — one plain line,
 *  or null (checked the same person, nothing to compare, or it waits: the hold says it). */
export function identityNote(i: IdentityCheck | null | undefined): string | null {
  switch (i?.state) {
    case "checking": return "Checking it is the same person…";
    case "unsure": return i.says ?? "okuro is not sure this is the same person.";
    case "unchecked": return i.says ?? "okuro could not check whether this is the same person.";
    case "anyway": return "Kept anyway — okuro thought it may not be the same person.";
    case "again": return "Made again — okuro thought it may not be the same person.";
    default: return null;
  }
}

/** How one node is drawn: its state in plain words. */
export interface NodeShow {
  kind: "waiting" | "running" | "done" | "failed" | "stale" | "locked" | "parked" | "skipped" | "stopped";
  text: string;
  pct?: number | null;
}

/** A node's state: the run's own word while it is in the run (a parked run
 *  says why it waits), what an ended run left (a failure stays visible), else
 *  its takes — locked, stale ("inputs changed"), done. Null = never made. */
export function nodeShow(
  run: FlowRun | null | undefined, nodeId: string, view: NodeView | undefined,
): NodeShow | null {
  const n = run?.nodes?.[nodeId];
  if (run && n) {
    const open = isOpen(run);
    // a step whose picture may not show the kept person (Character I) waits for you
    if (open && identityWaiting(run, nodeId)) return { kind: "parked", text: holdWords(run)! };
    if (open && run.state === "parked" && n.state === "waiting") {
      // a step parked on its lost facts (or a same-person check) says so; the steps after it only wait for you
      const parkedOn = Object.keys(run.nodes).find((id) => factsWaiting(run, id) || identityWaiting(run, id));
      return { kind: "parked", text: parkedOn && parkedOn !== nodeId ? "Waiting for you" : holdWords(run)! };
    }
    if (open && n.state === "waiting") return { kind: "waiting", text: n.message || "Waiting its turn" };
    if (open && n.state === "running") return { kind: "running", text: n.message || "Making", pct: n.pct };
    if (n.state === "failed") return { kind: "failed", text: n.error || "It did not finish" };
    if (n.state === "skipped") return { kind: "skipped", text: n.message || "Skipped: what feeds it did not finish" };
    if (n.state === "cancelled") return { kind: "stopped", text: n.message || "Stopped" };
  }
  if (view?.locked) return { kind: "locked", text: "Locked: it keeps its chosen take" };
  if (view?.stale) return { kind: "stale", text: `Inputs changed: ${view.stale_why ?? "make it again to follow them"}` };
  if (view?.chosen || n?.state === "done") return { kind: "done", text: "Done" };
  return null;
}

/** The Module node Step makes next: the first in run order with no chosen
 *  take, or a stale one — never a locked one. Null = nothing left, or a node's
 *  takes are not read yet (Step waits for them). */
export function nextStep(doc: StudioDoc, views: Readonly<Record<string, NodeView | undefined>>): string | null {
  const modules = new Set(doc.nodes.filter((n) => n.kind === "module").map((n) => n.id));
  for (const id of runOrder(doc)) {
    if (!modules.has(id)) continue;
    const v = views[id];
    if (!v) return null;
    if (v.locked) continue;
    if (!v.chosen || v.stale) return id;
  }
  return null;
}

/** The takes a node can choose from (they made something), newest first —
 *  final results only: what a plan's earlier step made never flows on. */
export function madeTakes(view: NodeView | undefined): Take[] {
  return (view?.takes ?? []).filter((t) => t.state === "done" && t.asset_ids.length > 0 && !t.step);
}

/** A plan step's take in a run: the take `take` names, when it made something. */
export function stepTake(view: NodeView | undefined, take: string | null | undefined): Take | null {
  if (!take) return null;
  const t = (view?.takes ?? []).find((x) => x.id === take);
  return t && t.asset_ids.length > 0 ? t : null;
}
