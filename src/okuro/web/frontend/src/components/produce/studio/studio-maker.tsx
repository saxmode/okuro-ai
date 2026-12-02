// <!-- AGENT_HEADER
// role: code
// purpose: A MAKER on okuro-studio's canvas (S3d, concept §1/§4; S3 one Prompt
//   slot): a Module node takes ROLE EDGES — a Thing's part, its description, a
//   question's or a focused answer, or the whole Thing (lib/studio-graph
//   RoleEdge). Since S3 they are its REFERENCES: a part dragged onto the step
//   (anywhere on it) or picked with "@" in its Prompt slot (studio-prompt) lands
//   in ONE reference slot (ReferenceSlot), which replaced the roles handle, the
//   sentence and the role rows: per reference its picture, "<part> · from
//   <thing>", what it is used as with its badge (exact · two steps · by words ·
//   not possible, the badge's `why` on hover or focus) and its menu (use it as
//   …, focus on …, remove); at most ONE question, with okuro's pick already
//   chosen (an answer sets the edge's use_as and is remembered — the same drop
//   asks nothing next time). Every change of them compiles the Maker (POST
//   /api/make/compile, lib/studio-roles-api: pure, no model) with the step's
//   words (makerWords: its Prompt slot); the PLAN shows as steps with badges
//   ("Read → Edit → Film"), each step's state and take while a run makes it;
//   and "Show the model's words": the compile's FINAL words of the Maker step
//   (the person's words folded onto one line by the compiler — exactly what
//   the runner sends) with every {{step N: FIELD}} filled from the Thing's own
//   reading, translated by the Make's own code (POST /api/make/translate) — its
//   ticket (`preview`) is kept on the node so the Make sends exactly those
//   words. A Maker that cannot run (`ok: false`, or a compile refused) says why
//   in plain words, and every verb that would run it is disabled with that
//   reason. Readings come from the same cache entries the Thing nodes fill;
//   every answer is dropped when the isolation scope moved while it was out
//   (scopeMark) — and every answer that writes Maker state is dropped when what
//   the Maker is given changed while it was out (a compile lands in its own
//   request's cache entry only; a preview or a remembered answer re-checks the
//   request it was made for). Models and roles are shown by name, never by id.
// index: ROLES | useMaker | partName | useMentions | ReferenceSlot | MakerPlan | Maker
// AGENT_HEADER_END -->
import { useContext, useEffect, useId, useMemo, useRef, useState } from "react";
import { useQueries, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { Check, Crop, Loader2, MessageSquareText, Pin, PinOff, Sparkles, SlidersHorizontal, Trash2, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { madeApi, makeApi } from "@/lib/make-api";
import { plainReason, scopeMark } from "@/lib/studio-flows-api";
import {
  makerWords, outputOf, rolesOf, type PaletteEntry, type RoleEdge, type StudioNode,
} from "@/lib/studio-graph";
import {
  handleKey, isReading, readingKey, readingQuery, refOf, type Reading, type ThingRef,
} from "@/lib/studio-reader-api";
import {
  HOW_WORD, READ, badgeOf, fillSlots, modelName, readField, roleOf, rolesApi, slotsIn,
  type Compiled, type CompileBody, type CompileRole, type How, type PlanStep, type UseAs,
} from "@/lib/studio-roles-api";
import { stepTake, type RunStep } from "@/lib/studio-runs-api";
import { MadeThumb } from "../made-thumb";
import { useStudio } from "./studio-context";
import { LensIconButton, LensTask, LensWiring, useLens } from "./studio-lens";

/** The Maker's target handle for role edges (no port: the plan decides). */
export const ROLES = "roles";

/** A reference's "use it as" chooser, as the step's task (LensTask id prefix + the edge id). */
const ROLE_TASK = "role:";

type Opts = { lens?: string; focus?: string };
interface Need { ref: ThingRef; opts: Opts }

/** What one role edge needs read before it can be planned. */
function needsOf(edge: RoleEdge, thing: StudioNode | undefined): Need[] {
  const ref = thing ? refOf(thing) : null;
  const h = edge.from.handle ?? null;
  if (!ref || h === null) return [];
  if (h.startsWith("lens:")) return [{ ref, opts: { lens: h.slice(5) } }];
  const base: Need = { ref, opts: {} };
  return h !== "description" && edge.focus?.text ? [{ ref, opts: { focus: edge.focus.text } }, base] : [base];
}

const needKey = (scope: string, n: Need) => JSON.stringify(readingKey(scope, n.ref, n.opts));

function thingName(t: StudioNode): string {
  if (t.thing?.asset) return t.thing.asset.name || "the picture";
  const w = (t.thing?.text ?? "").trim();
  return w ? `“${w.length > 24 ? `${w.slice(0, 24)}…` : w}”` : "the words";
}

/** A role edge's source in plain words: "Clothes from red coat", "red coat". */
function sourceLabel(edge: RoleEdge, t: StudioNode | undefined): string {
  const n = t ? thingName(t) : "something that is gone";
  const h = edge.from.handle ?? null;
  if (h === null) return n;
  if (h === "description") return `the description of ${n}`;
  return `${h.startsWith("lens:") ? h.slice(5) : h} from ${n}`;
}

/** One role edge, ready for the compiler — or why it is not yet. */
type Resolved =
  | { role: CompileRole; aspect: string }
  | { waiting: string }
  | { problem: string };

function resolve(edge: RoleEdge, thing: StudioNode | undefined, read: (n: Need) => { data?: Reading; error?: unknown }): Resolved {
  if (!thing) return { problem: "What it came from is gone." };
  const ref = refOf(thing);
  if (!ref) return { problem: `${thingName(thing)} has nothing to read yet.` };
  const extra: Pick<CompileRole, "use_as" | "focus"> = {
    ...(edge.use_as ? { use_as: edge.use_as } : {}), ...(edge.focus?.text ? { focus: { text: edge.focus.text } } : {}),
  };
  const h = edge.from.handle ?? null;
  if (h === null) {
    return "asset" in ref
      ? { role: { from: { asset: ref.asset }, ...extra }, aspect: "picture" }
      : { role: { from: { text: ref.text }, ...extra }, aspect: "words" };
  }
  const name = thingName(thing);
  // the readings it needs, in order (a focused reading first, then the plain one)
  for (const n of needsOf(edge, thing)) {
    const g = read(n);
    if (g.error) return { problem: `okuro could not read ${name}.` };
    if (!g.data || isReading(g.data)) return { waiting: `okuro is still reading ${name}.` };
    const r = g.data;
    if (r.state !== "done") return { problem: r.error || `okuro could not read ${name}.` };
    if (h.startsWith("lens:")) {
      const handle = r.handles[0]?.name ?? h.slice(5);
      return { role: { from: { reading: { id: r.id, handle } }, ...extra }, aspect: handle.toLowerCase() };
    }
    if (h === "description") {
      return { role: { from: { reading: { id: r.id, handle: "Description" } }, ...extra }, aspect: "description" };
    }
    const found = r.handles.find((x) => x.name.toLowerCase() === h.toLowerCase());
    if (found) return { role: { from: { reading: { id: r.id, handle: found.name } }, ...extra }, aspect: found.name.toLowerCase() };
    // not in the focused reading: the plain reading may name it
  }
  return { problem: `okuro finds no “${h}” in ${name} any more.` };
}

/** A reading, read to the end (polled while okuro reads it). */
async function readDone(qc: QueryClient, scope: string, ref: ThingRef, opts: Opts): Promise<Reading> {
  const q = readingQuery(scope, qc, ref, opts);
  let r = await qc.fetchQuery(q);
  for (let i = 0; isReading(r) && i < 600; i++) {
    await new Promise((res) => setTimeout(res, 1000));
    r = await qc.fetchQuery({ ...q, staleTime: 0 });
  }
  if (r.state !== "done") throw new Error(r.error || `okuro could not read this (${r.state}).`);
  return r;
}

/** Everything one Maker knows about its roles: the edges, each resolved,
 *  the compile, why it cannot run, and the words it was compiled with. */
export function useMaker(node: StudioNode) {
  const { doc, palette, scope, actions } = useStudio();
  const qc = useQueryClient();
  const edges = useMemo(() => rolesOf(doc, node.id), [doc, node.id]);
  const things = useMemo(() => new Map(doc.nodes.filter((n) => n.kind === "thing").map((n) => [n.id, n])), [doc.nodes]);
  // every reading a role needs — the same cache entries the Thing nodes fill
  const needs = useMemo(() => {
    const all = new Map<string, Need>();
    for (const e of edges) for (const n of needsOf(e, things.get(e.from.node))) all.set(needKey(scope, n), n);
    return [...all.entries()];
  }, [edges, things, scope]);
  const reads = useQueries({ queries: needs.map(([, n]) => readingQuery(scope, qc, n.ref, n.opts)) });
  const byKey = new Map(needs.map(([k], i) => [k, reads[i]!]));
  const resolved = edges.map((e) => resolve(e, things.get(e.from.node), (n) => {
    const q = byKey.get(needKey(scope, n));
    return { data: q?.data, error: q?.error ?? undefined };
  }));
  const words = makerWords(doc, palette, node.id);
  const ready = edges.length > 0 && resolved.every((r) => "role" in r);
  const body: CompileBody | null = ready && node.module ? {
    maker: node.module,
    ...(node.engine ? { engine: node.engine } : {}),
    quality: node.quality ?? "quick",
    ...(words ? { words } : {}),
    roles: resolved.map((r) => (r as { role: CompileRole }).role),
  } : null;
  const sig = body ? JSON.stringify(body) : "";
  const compiled = useQuery({
    queryKey: ["studio", "compile", scope, sig],
    enabled: !!body,
    retry: false,
    staleTime: 30_000,
    queryFn: async (): Promise<Compiled> => {
      const same = scopeMark();
      const got = await rolesApi.compile(body!);
      if (!same()) throw new Error("the isolation scope changed while this was planned");
      return got;
    },
  });
  const problem = resolved.find((r): r is { problem: string } => "problem" in r)?.problem ?? null;
  const reason = !edges.length ? null
    : problem ?? (compiled.error ? plainReason(compiled.error, "okuro could not plan this step right now.")
      : compiled.data && !compiled.data.ok ? compiled.data.notice || "Something it is given cannot be used." : null);
  const engine = compiled.data?.plan.at(-1)?.engine ?? null;
  // the canvas learns why this Maker cannot run and which model its plan ends with
  const report = useRef(actions.report);
  useEffect(() => {
    report.current = actions.report;
  });
  const has = edges.length > 0;
  useEffect(() => {
    report.current(node.id, has ? { reason, engine } : null);
  }, [node.id, has, reason, engine]);
  useEffect(() => () => report.current(node.id, null), [node.id]);
  const waiting = resolved.find((r): r is { waiting: string } => "waiting" in r)?.waiting ?? null;
  return { edges, things, resolved, words, body, sig, compiled, reason, waiting };
}

export type Maker = ReturnType<typeof useMaker>;

function useCatalogue(on: boolean) {
  const { scope } = useStudio();
  return useQuery({
    queryKey: ["studio", "use-as", scope],
    enabled: on,
    retry: false,
    staleTime: Infinity,
    queryFn: async () => {
      const same = scopeMark();
      const got = await rolesApi.catalogue();
      if (!same()) throw new Error("the isolation scope changed while the roles were read");
      return got;
    },
  });
}

/** A role's name — the catalogue's label (never its id; "…" until it is read). */
function label(useAs: string | null, cat: UseAs[] | undefined, c?: Compiled): string {
  if (!useAs) return "Not decided";
  return cat?.find((u) => u.id === useAs)?.label
    ?? c?.question?.options.find((o) => o.id === useAs)?.label
    ?? "…";
}

/** GET /api/make as StudioTab reads it (the same cache entry): the Modules and their model chips. */
function useAbilities() {
  return useQuery({ queryKey: ["make", "state"], queryFn: makeApi.state, staleTime: 30_000 }).data?.abilities;
}

/** A badge: how faithfully the Maker can follow this role — its `why` on hover or focus. */
function BadgeWord({ how, why }: { how: How; why?: string }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  // on the step's glass: a chip in the kit's label role (the glass's primary ink)
  const tone = "lens-chip type-label";
  if (!why) return <span className={tone}>{HOW_WORD[how]}</span>;
  return (
    <span className="relative inline-flex flex-col">
      <button type="button" className={`${tone}`} aria-describedby={id}
        onMouseEnter={() => setOpen(true)} onMouseLeave={() => setOpen(false)}
        onFocus={() => setOpen(true)} onBlur={() => setOpen(false)}>
        {HOW_WORD[how]}
      </button>
      <span id={id} role="tooltip" className={open ? "text-base text-fg-muted" : "sr-only"}>{why}</span>
    </span>
  );
}

/** The ONE question the compile asks, okuro's pick already chosen. */
function Ask({ m, i, onAnswer }: { m: Maker; i: number; onAnswer: (i: number, useAs: string) => void }) {
  const q = m.compiled.data?.question;
  if (!q || q.role !== i || !m.edges[q.role]) return null;
  // on the reference it is about: okuro's pick already chosen — a click keeps one (remembered)
  return (
    <div className="lens-ask" role="group" aria-label="okuro asks">
      <p><MessageSquareText aria-hidden="true" /> {q.text}</p>
      <div className="lens-sentence">
        {q.options.map((o) => {
          const picked = o.id === q.preselected;
          return (
            <button key={o.id} type="button" className={`lens-chip type-label${picked ? " lens-chip-on" : ""}`}
              aria-pressed={picked} onClick={() => onAnswer(q.role, o.id)}>
              {picked && <Check aria-hidden="true" />}<span>{o.label} · {HOW_WORD[o.how]}</span>
            </button>
          );
        })}
      </div>
      <p className="sr-only">Already picked — choose one to keep it; okuro remembers your answer.</p>
    </div>
  );
}

/** A role's menu: what it is used as, which part of the thing, remove. */
function RoleMenu({ m, i, node, kind, onAnswer, onClose }: {
  m: Maker; i: number; node: StudioNode; kind: string | null;
  onAnswer: (i: number, useAs: string) => void; onClose: () => void;
}) {
  const { scope, actions } = useStudio();
  const edge = m.edges[i]!;
  const cat = useCatalogue(true);
  const cover = useQuery({
    queryKey: ["studio", "coverage", scope, node.module, node.engine ?? ""],
    enabled: !!node.module,
    retry: false,
    staleTime: 60_000,
    queryFn: async () => {
      const same = scopeMark();
      const got = await rolesApi.coverage(node.module!, node.engine);
      if (!same()) throw new Error("the isolation scope changed while the badges were read");
      return got;
    },
  });
  const [focus, setFocus] = useState(edge.focus?.text ?? "");
  const now = roleOf(m.compiled.data, i, edge.use_as);
  const fits = (cat.data?.use_as ?? []).filter((u) => !kind || u.shapes.includes(kind));
  return (
    <div className="space-y-2 rounded-sm border border-border-subtle p-2" role="menu"
      aria-label={`${sourceLabel(edge, m.things.get(edge.from.node))}: what it is used as`}>
      <div className="flex items-center justify-between">
        <p className="text-base text-fg-muted">Use it as</p>
        <button type="button" aria-label="Close this menu" onClick={onClose}
          className="rounded-sm p-0.5 text-fg-subtle hover:text-fg">
          <X className="size-4" />
        </button>
      </div>
      {cat.isLoading && <p className="text-base text-fg-muted">Loading the choices…</p>}
      <div className="nowheel flex max-h-40 flex-wrap gap-1 overflow-y-auto">
        {fits.map((u) => {
          const how = cover.data?.[u.id]?.how;
          return (
            <Button key={u.id} variant={u.id === now ? "default" : "outline"} size="sm" className="text-base"
              role="menuitemradio" aria-checked={u.id === now} onClick={() => onAnswer(i, u.id)}>
              {u.label}{how ? <span className="opacity-80"> · {HOW_WORD[how]}</span> : null}
            </Button>
          );
        })}
      </div>
      <form className="flex items-center gap-1" onSubmit={(e) => {
        e.preventDefault();
        actions.setRoleFocus(edge.id, focus.trim() || null);
        onClose();
      }}>
        <Input aria-label="Which part" placeholder="Only… e.g. the grey top" className="h-8 md:text-base"
          value={focus} onChange={(e) => setFocus(e.currentTarget.value)} />
        <LensIconButton type="submit" label="Only this part">
          <Check aria-hidden="true" />
        </LensIconButton>
      </form>
      {/* its actions: icons on one line (owner rule 4) */}
      <div className="lens-actions">
        {edge.use_as && (
          <LensIconButton role="menuitem" label="Let okuro pick" onClick={() => actions.setUseAs(edge.id, null)}>
            <Sparkles aria-hidden="true" />
          </LensIconButton>
        )}
        {edge.focus && (
          <LensIconButton role="menuitem" label="Use all of it"
            onClick={() => {
              actions.setRoleFocus(edge.id, null);
              onClose();
            }}>
            <Crop aria-hidden="true" />
          </LensIconButton>
        )}
        <LensIconButton role="menuitem" label="Stop using it here"
          onClick={() => {
            actions.removeEdge(edge.id);
            onClose();
          }}>
          <Trash2 aria-hidden="true" />
        </LensIconButton>
      </div>
    </div>
  );
}

/** The words a part is named by in a prompt (its chip): its own name ("Person"), a
 *  question's name, or the thing's name for the whole thing and its description. */
export function partName(edge: Pick<RoleEdge, "from">, t: StudioNode | undefined): string {
  const h = edge.from.handle ?? null;
  if (h !== null && h !== "description") return h.startsWith("lens:") ? h.slice(5) : h;
  const asset = t?.thing?.asset;
  if (asset) return (asset.name || "the picture").replace(/\.[a-z0-9]{2,4}$/i, "");
  return "the words";
}

/** One part okuro read, as "@" offers it. */
export interface Mention { thing: string; handle: string | null; label: string; name: string }

/** Every part okuro read on the canvas: each Thing as it is, the parts okuro read in
 *  it, its description, and the questions asked of it (what "@" offers). */
export function useMentions(): Mention[] {
  const { doc, scope } = useStudio();
  const qc = useQueryClient();
  const things = doc.nodes.filter((n) => n.kind === "thing");
  const reads = useQueries({
    queries: things.map((t) => ({ ...readingQuery(scope, qc, refOf(t)), enabled: false })),
  });
  return things.flatMap((t, i) => {
    const name = thingName(t);
    const r = reads[i]?.data?.state === "done" ? reads[i]!.data! : null;
    const of = (handle: string | null, label: string): Mention => ({
      thing: t.id, handle, label, name: partName({ from: { node: t.id, handle } }, t),
    });
    return [
      of(null, `${name} (as it is)`),
      ...(r?.handles ?? []).slice(0, 5).map((h) => of(handleKey(h), `${h.name} from ${name}`)),
      ...(r?.description.trim() ? [of("description", `the description of ${name}`)] : []),
      ...(t.lenses ?? []).map((l) => of(`lens:${l}`, `${l} from ${name} (your question)`)),
    ];
  });
}

/** THE REFERENCE SLOT (S3, replaces the roles handle and the sentence): the parts okuro
 *  read that this step uses — each dragged onto it (or picked with "@"): its picture,
 *  "<part> · from <thing>", what it is used as (okuro's pick until you answer; the
 *  answer is remembered) with its badge, and its menu (use it as …, only one part,
 *  stop using it). Shown when the step has one, and while a part is dragged. */
export function ReferenceSlot({ node, m, name }: { node: StudioNode; m: Maker; name: string }) {
  const { palette, scope, actions } = useStudio();
  const qc = useQueryClient();
  const lit = useContext(LensWiring)?.has(`${node.id}|${ROLES}`) ?? false;
  // what a reference is used as is chosen as the step's TASK (owner rule 5): it takes the step
  const lens = useLens();
  const menuFor = lens.task?.startsWith(ROLE_TASK) ? lens.task.slice(ROLE_TASK.length) : null;
  const setMenuFor = (id: string | null) => lens.setTask(id ? `${ROLE_TASK}${id}` : null);
  const [problem, setProblem] = useState<string | null>(null);
  const kind = outputOf(palette, node);
  const cat = useCatalogue(m.edges.length > 0);
  const c = m.compiled.data;
  // the Maker's role edges as of now — a remembered answer is re-checked against them
  const edgesNow = useRef(m.edges);
  useEffect(() => {
    edgesNow.current = m.edges;
  });
  if (!m.edges.length && !lit) return null;
  const answer = (i: number, useAs: string) => {
    const edge = m.edges[i];
    const r = m.resolved[i];
    if (!edge) return;
    setProblem(null);
    actions.setUseAs(edge.id, useAs);
    if (!r || !("aspect" in r) || !node.module) return;
    const same = scopeMark();
    // still the answer on that edge? (changed again, or the edge removed: drop it)
    const still = () => edgesNow.current.find((e) => e.id === edge.id)?.use_as === useAs;
    rolesApi.answer({ aspect: r.aspect, maker_kind: node.module, use_as: useAs }).then(() => {
      // a remembered answer changes what the other Makers ask
      if (same() && still()) void qc.invalidateQueries({ queryKey: ["studio", "compile", scope] });
    }, (e: unknown) => {
      if (same() && still()) setProblem(plainReason(e, "okuro could not keep this answer."));
    });
  };
  return (
    <div className="lens-slot" role="group" aria-label={`${name}: references`} data-lit={lit ? "" : undefined}>
      <div className="lens-slot-head type-label">
        <span>References</span>
        {/* a compile in flight (≈ 1 s today): said, never in the way */}
        {m.compiled.isFetching && !m.waiting && (
          <span role="status" aria-label={`${name}: checking`}><Loader2 className="inline size-4 animate-spin" aria-hidden="true" /> checking…</span>
        )}
      </div>
      {!m.edges.length && <p className="type-label">Drop it here</p>}
      {m.waiting && <p role="status"><Loader2 className="mr-1 inline size-4 animate-spin" aria-hidden="true" />{m.waiting}</p>}
      {m.edges.length > 0 && (
        <ul className="lens-refs" aria-label={`${name}: its references`}>
          {m.edges.map((e, i) => {
            const b = badgeOf(c, i);
            const use = roleOf(c, i, e.use_as);
            const source = sourceLabel(e, m.things.get(e.from.node));
            return (
              <li key={e.id} className="lens-ref">
                <div className="lens-row">
                  <span className="lens-chip type-label" style={{ ["--lens-c" as string]: "var(--color-accent)" }}>
                    <RoleFace edge={e} things={m.things} />
                    <span>{label(use, cat.data?.use_as, c)}</span>
                  </span>
                  <span className="lens-ref-src">{source}{e.focus ? ` · only ${e.focus.text}` : ""}</span>
                  {b ? <BadgeWord how={b.badge.how} why={b.badge.why} />
                    : c ? <span>not used</span> : null}
                  <button type="button" aria-label={`Change how ${source} is used`} aria-expanded={menuFor === e.id}
                    title={`Change how ${source} is used`}
                    onClick={() => setMenuFor(menuFor === e.id ? null : e.id)}
                    className="lens-chip type-label">
                    <SlidersHorizontal aria-hidden="true" />
                  </button>
                </div>
                <Ask m={m} i={i} onAnswer={answer} />
                <LensTask id={`${ROLE_TASK}${e.id}`} label={`${source}: what it is used as`}>
                  <RoleMenu m={m} i={i} node={node} kind={kind} onAnswer={(k, u) => {
                    answer(k, u);
                    setMenuFor(null);
                  }} onClose={() => setMenuFor(null)} />
                </LensTask>
              </li>
            );
          })}
        </ul>
      )}
      {problem && <p role="alert">{problem}</p>}
    </div>
  );
}

/** A role chip's face: the Thing's own picture (its small preview), else its family's dot. */
function RoleFace({ edge, things }: { edge: RoleEdge | undefined; things: Map<string, StudioNode> }) {
  const asset = edge ? things.get(edge.from.node)?.thing?.asset?.id ?? null : null;
  const item = useQuery({ queryKey: ["made", "item", asset], queryFn: () => madeApi.get(asset!), enabled: !!asset, retry: false });
  return item.data && item.data.kind === "picture"
    ? <img src={madeApi.thumbUrl(item.data, 256)} alt="" draggable={false} />
    : <i className="lens-chip-dot" aria-hidden="true" />;
}

function stepName(s: PlanStep, palette: readonly PaletteEntry[]): string {
  if (s.module === READ) return "Read";
  return palette.find((p) => p.module === s.module)?.name ?? "a Module not on this computer";
}

const STEP_WORD: Record<string, string> = {
  waiting: "waiting", running: "making", done: "done", failed: "did not finish", skipped: "skipped", cancelled: "stopped",
};

function StepThumb({ asset }: { asset: string }) {
  const item = useQuery({ queryKey: ["made", "item", asset], queryFn: () => madeApi.get(asset), retry: false });
  return item.data ? <div className="w-16"><MadeThumb item={item.data} px={96} /></div> : null;
}

/** The plan under the Maker: its steps with their badges; in a run, each step's state and take. */
function PlanView({ node, m, name }: { node: StudioNode; m: Maker; name: string }) {
  const { palette, run, views, actions } = useStudio();
  const cat = useCatalogue(true);
  const abilities = useAbilities();
  const c = m.compiled.data;
  if (!c?.plan.length) return null;
  const steps: RunStep[] = run?.nodes?.[node.id]?.steps ?? [];
  const final = c.plan.at(-1)!;
  return (
    <div className="space-y-1" role="group" aria-label={`${name}: the plan`}>
      <p className="text-base text-fg">
        <span className="text-fg-muted">Plan: </span>{c.plan.map((s) => stepName(s, palette)).join(" → ")}
      </p>
      <ol className="space-y-1">
        {c.plan.map((s) => {
          const r = steps.find((x) => x.step === s.step);
          const take = stepTake(views[node.id], r?.take);
          return (
            <li key={s.step} className="space-y-0.5 text-base" aria-label={`Step ${s.step}: ${stepName(s, palette)}`}>
              <div className="flex flex-wrap items-center gap-1">
                <span className="text-fg">{s.step} · {stepName(s, palette)}</span>
                {s.uses.map((u) => {
                  const b = c.badges[u];
                  return b ? <span key={u} className="text-fg-muted">{label(u, cat.data?.use_as).toLowerCase()} <BadgeWord how={b.how} /></span> : null;
                })}
                {r && (
                  <span className={r.state === "failed" ? "text-error" : "text-fg-muted"} role="status" aria-label={`Step ${s.step}: state`}>
                    {(r.state === "running" || r.state === "waiting") && <Loader2 className="mr-1 inline size-4 animate-spin" />}
                    {STEP_WORD[r.state] ?? r.state}
                  </span>
                )}
              </div>
              <p className="text-fg-muted">{s.note}</p>
              {take && <StepThumb asset={take.asset_ids[0]!} />}
            </li>
          );
        })}
      </ol>
      {final.engine && (
        <div className="flex flex-wrap items-center gap-1 text-base text-fg-muted">
          <span>
            Model: {modelName(abilities, final.module, final.engine) ?? "the one okuro picked"}
            {node.engine ? " (pinned)" : " — pinned when you run it"}
          </span>
          {node.engine && (
            <LensIconButton label="Let okuro pick" onClick={() => actions.update(node.id, { engine: null, preview: null })}>
              <PinOff aria-hidden="true" />
            </LensIconButton>
          )}
          {!node.engine && <Pin className="size-4" aria-hidden="true" />}
        </div>
      )}
    </div>
  );
}

/** "Show the model's words": the plan's words, slots filled from the Thing's reading, translated. */
function ModelWords({ node, m }: { node: StudioNode; m: Maker }) {
  const { scope, actions } = useStudio();
  const qc = useQueryClient();
  const cat = useCatalogue(true);
  const [shown, setShown] = useState<{ sig: string; preview: string | null; sent: string; notice: string | null; notes: string[] } | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const c = m.compiled.data;
  // what the Maker is given NOW (the compile's request and its final words) —
  // an answer for anything else is dropped when it lands
  const now = { sig: m.sig, words: c?.plan.at(-1)?.words ?? null };
  const latest = useRef(now);
  useEffect(() => {
    latest.current = now;
  });
  if (!c?.ok || !node.module) return null;
  const show = async () => {
    const plan = c.plan;
    const maker = plan.at(-1)!;
    setBusy(true);
    setProblem(null);
    const same = scopeMark();
    const asked = { sig: m.sig, words: maker.words ?? null };
    const still = () => latest.current.sig === asked.sig && latest.current.words === asked.words;
    try {
      const notes: string[] = [];
      const values = new Map<string, string>();
      for (const { step, field } of slotsIn(maker.words ?? "")) {
        const s = plan.find((x) => x.step === step);
        const inp = s?.inputs[0];
        const edge = inp?.from.role != null ? m.edges[inp.from.role] : undefined;
        const thing = edge ? m.things.get(edge.from.node) : undefined;
        const ref = thing ? refOf(thing) : null;
        if (!ref) throw new Error(`step ${step} has nothing to read`);
        const r = await readDone(qc, scope, ref, inp?.focus ? { focus: inp.focus } : {});
        const got = readField(r, field);
        if (got.missing) notes.push(`okuro found no ${field.slice("handle:".length)} in ${thingName(thing!)}; its description goes in instead.`);
        values.set(`${step}:${field}`, got.text);
      }
      // the compile's FINAL words of the Maker step — never the request's words:
      // the ticket matches only what the runner sends
      const words = fillSlots(maker.words ?? "", (n, f) => values.get(`${n}:${f}`) ?? "");
      // the files the Make brings: what a role gives directly (a step's result is made in the run)
      const settings: Record<string, string> = {};
      for (const inp of maker.inputs) {
        if (inp.from.asset) settings[inp.port] = inp.from.asset;
        else if (inp.from.role != null) {
          const r = m.resolved[inp.from.role];
          const from = r && "role" in r ? r.role.from : null;
          const thing = m.edges[inp.from.role] ? m.things.get(m.edges[inp.from.role]!.from.node) : undefined;
          const asset = from && "asset" in from ? from.asset : thing?.thing?.asset?.id;
          if (asset) settings[inp.port] = asset;
        } else if (inp.from.step != null) {
          notes.push(`The ${inp.as ? label(inp.as, cat.data?.use_as).toLowerCase() : "picture"} comes from step ${inp.from.step} in the run; okuro writes the words again if the run differs.`);
        }
      }
      if (!same() || !still()) return;
      const got = await rolesApi.translate({
        ability: node.module!, words, quality: node.quality ?? "quick",
        ...(maker.engine ? { engine: maker.engine } : {}),
        ...(Object.keys(settings).length ? { settings } : {}),
      });
      // landed after the Maker's words or roles changed: not these words — no ticket, nothing shown
      if (!same() || !still()) return;
      actions.update(node.id, { preview: got.preview ?? null });
      setShown({ sig: m.sig, preview: got.preview ?? null, sent: got.sent, notice: got.notice ?? null, notes });
    } catch (e) {
      if (same() && still()) setProblem(e instanceof Error && !("status" in e) ? e.message : plainReason(e, "okuro could not write the model's words right now."));
    } finally {
      setBusy(false);
    }
  };
  // shown while its ticket is the node's (any change of what the Maker is
  // given drops the ticket); without a ticket, while nothing changed
  const fresh = shown && (shown.preview ? node.preview === shown.preview : shown.sig === m.sig) ? shown : null;
  return (
    <div className="space-y-1">
      <LensIconButton label="Show the model's words" disabled={busy} onClick={() => void show()}>
        {busy ? <Loader2 className="animate-spin" aria-hidden="true" /> : <MessageSquareText aria-hidden="true" />}
      </LensIconButton>
      {fresh && (
        <div className="space-y-1" role="group" aria-label="The model's words">
          <p className="text-base text-fg-muted">What the model gets{node.preview ? " — Make sends exactly these words" : ""}:</p>
          <p className="nowheel max-h-40 overflow-y-auto whitespace-pre-wrap text-base text-fg">{fresh.sent}</p>
          {fresh.notice && <p className="text-base text-fg-muted">{fresh.notice}</p>}
          {fresh.notes.map((n) => <p key={n} className="text-base text-fg-subtle">{n}</p>)}
        </div>
      )}
      {problem && <p className="text-base text-warning" role="alert">{problem}</p>}
    </div>
  );
}

/** The bottom of a Maker: the plan (and its run) and the model's words. */
export function MakerPlan({ node, m, name }: { node: StudioNode; m: Maker; name: string }) {
  if (!m.edges.length) return null;
  return (
    <div className="space-y-2">
      <PlanView node={node} m={m} name={name} />
      <ModelWords node={node} m={m} />
    </div>
  );
}
