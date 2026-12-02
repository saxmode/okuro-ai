// <!-- AGENT_HEADER
// role: code
// purpose: Studio's SHOTS side panel (Film plan A2): plan a film shot by shot
//   — who is in it and where (the scope's kept cast), where it starts (a kept
//   picture, the last frame of the shot before once its clip is LOCKED, or a
//   picture from Made), ONE change in words, seconds (what the clip step
//   offers) and a camera move — then Run shot / Run all. Each shot shows
//   what it still needs in plain words, the truth badge of every role per
//   step (exact · by words · not possible: what really reaches the model),
//   each step's readiness when it is not ready (the one readiness truth and
//   its fix), and its Keyframe and Clip takes with Choose / Lock — approval is
//   Lock; a clip that is only chosen never starts the next shot. The server
//   plans and runs everything (/api/make/films, lib/studio-films-api); this
//   panel keeps no copy of its rules. Self-contained: it renders OUTSIDE
//   StudioContext and takes the scope and the palette as props. A save names its version; when another window
//   saved first it says so and offers "Load the saved version" — never a
//   silent adopt. Normal okuro's film inside an isolation opens read-only
//   with "Copy into this mode". openShots(film) opens the panel on one film
//   from anywhere (a film's read-only flow on the canvas: "Open in Shots").
//   Workspace S1 (2026-11-21): the toggle sits at the end of Studio's nav
//   line and the panel opens in the Inspector (studio-desk): it DOCKS beside
//   the canvas on a pane of 1100 px or more, else it lies over the canvas.
//   Package G (2026-11-19): each shot shows its progress — Keyframe → Clip →
//   Locked (ShotProgress) — from the takes and the film's run the panel
//   already reads; one legend line says what exact · by words · not possible
//   mean (BadgeLegend), in place; openShots(film, { waiting: true }) — the
//   run bar's "Waiting for you" — brings the first shot that waits into view.
//   Character I: a take that may not show a kept person waits with Make again
//   / Keep it anyway (studio-identity ShotIdentityHold); unsure is one line
//   under the take.
// index: openShots | useShotsPanel | ShotsToggle | ShotsPanel | FilmBody | ShotCard | ShotProgress | BadgeLegend | StepTakes | Badge
// AGENT_HEADER_END -->
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Check, Circle, Clapperboard, Hand, Loader2, Lock, Play, Plus, Trash2, Unlock, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { madeApi, type MadeItem } from "@/lib/make-api";
import { castKey, castApi, type CastEntry } from "@/lib/studio-cast-api";
import { scopedRead, plainReason } from "@/lib/studio-flows-api";
import type { PaletteEntry } from "@/lib/studio-graph";
import {
  factsWaitingIn, holdWords, identityNote, identityWaitingIn, isOpen, needsResume, studioRunsApi,
  type FlowRun, type NodeView,
} from "@/lib/studio-runs-api";
import {
  HOW_WORDS, STEPS, STEP_NAME, filmRefusal, filmsApi, filmsKey, newShot, refsWords, stepTakes,
  type FilmView, type RoleBadge, type Shot, type ShotPlan, type ShotStart, type StepId,
} from "@/lib/studio-films-api";
import { JoinFilm } from "./studio-film-join";
import { filmRunKey } from "./studio-guide";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import shots from "../camera/shots.json";
import { MadeThumb } from "../made-thumb";
import { ReadinessNote } from "../readiness";
import { ShotFactsHold } from "./studio-facts";
import { IdentityNote, ShotIdentityHold } from "./studio-identity";
import { MadeLibrary } from "./studio-library";

const MEMBERS = "button, input, select, textarea";
const STALE = "This film changed in another window, so your change was not saved.";
const PLACE = "place";

function Thumb({ asset, label }: { asset: string; label: string }) {
  const item = useQuery({ queryKey: ["made", "item", asset], queryFn: () => madeApi.get(asset), retry: false });
  if (!item.data) {
    return <div aria-label={label} className="aspect-square w-16 rounded-sm border border-border-subtle bg-surface-subtle" />;
  }
  return <div className="w-16" aria-label={label}><MadeThumb item={item.data as MadeItem} px={96} /></div>;
}

/** What an "open Shots" ask names: the film, and whether to bring its first waiting shot into view. */
type Ask = { film: string; waiting?: boolean };

/** The last "open Shots on this film" ask (a new object per ask, so the same film asked again opens again). */
let asked: Ask | null = null;
const askers = new Set<() => void>();

/** Open the Shots panel on one film — from anywhere on the page (a film's
 *  read-only flow on the canvas offers it: the canvas never changes a film). */
export function openShots(film: string, opts: { waiting?: boolean } = {}): void {
  asked = { film, ...(opts.waiting ? { waiting: true } : {}) };
  askers.forEach((f) => f());
}

function useAsked(): Ask | null {
  return useSyncExternalStore((f) => {
    askers.add(f);
    return () => askers.delete(f);
  }, () => asked, () => null);
}

/** Shots open or closed — and the film openShots asked for while this page is
 *  mounted (an ask made before it does not open it). */
export function useShotsPanel(): {
  open: boolean;
  setOpen: (open: boolean) => void;
  /** the film the panel was asked to open on (openShots) */
  wanted: Ask | null;
} {
  const [open, setOpen] = useState(false);
  const ask = useAsked();
  const [seen] = useState(() => asked);
  useEffect(() => {
    if (ask && ask !== seen) setOpen(true);
  }, [ask, seen]);
  return { open, setOpen, wanted: ask && ask !== seen ? ask : null };
}

/** The Shots toggle, at the end of Studio's nav line: Shots opens in the Inspector (workspace S1). */
export function ShotsToggle({ open, onToggle }: { open: boolean; onToggle: () => void }) {
  const { ref: coOpenRef } = useCopresenceTarget("ui:studio.shots-open", "Shots");
  return (
    <Button ref={coOpenRef} type="button" variant={open ? "secondary" : "outline"} size="sm"
      aria-expanded={open} onClick={onToggle}>
      <Clapperboard /> <span className="sws-label">Shots</span>
    </Button>
  );
}

/** The open Shots panel. Where it sits is the caller's (`className`): Studio
 *  opens it in the workspace's Inspector (studio-desk), docked or over the canvas. */
export function ShotsPanel({ scope, palette, wanted, onClose, className }: {
  scope: string;
  palette: readonly PaletteEntry[];
  wanted: Ask | null;
  onClose: () => void;
  className?: string;
}) {
  const { ref: coPanelRef } = useCopresenceTarget("ui:studio.shots", "Shots panel");
  return (
    <aside ref={coPanelRef} data-okuro-members={MEMBERS} aria-label="Shots"
      className={cn("space-y-3 overflow-y-auto border-l border-border-subtle bg-surface p-4 text-base", className)}>
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-lg text-fg">Shots</h2>
        <Button type="button" variant="ghost" size="sm" aria-label="Close Shots" onClick={onClose}>
          <X />
        </Button>
      </div>
      <p className="text-fg-muted">
        A film is shots in order. Each shot makes a keyframe picture, then a clip from it. Lock a clip you are
        happy with: the next shot can start from its last frame.
      </p>
      <FilmBody scope={scope} palette={palette} wanted={wanted} />
    </aside>
  );
}

function FilmBody({ scope, palette, wanted }: {
  scope: string;
  palette: readonly PaletteEntry[];
  /** the film the panel was asked to open on (openShots) */
  wanted: Ask | null;
}) {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: filmsKey.list(scope), queryFn: () => scopedRead(filmsApi.list, "the films") });
  const [chosen, setChosen] = useState<string | null>(wanted?.film ?? null);
  useEffect(() => {
    if (wanted) setChosen(wanted.film);
  }, [wanted]);
  const films = useMemo(() => list.data ?? [], [list.data]);
  const id = chosen ?? films.find((f) => !f.read_only)?.id ?? films[0]?.id ?? null;
  const { ref: coNewRef } = useCopresenceTarget("ui:studio.shots-new", "New film");
  const create = useMutation({
    mutationFn: () => filmsApi.create({ name: "Untitled film", shots: [newShot()] }),
    onSuccess: (f) => {
      setChosen(f.id);
      void qc.invalidateQueries({ queryKey: filmsKey.list(scope) });
    },
  });
  return (
    <div className="space-y-3" data-okuro-members={MEMBERS}>
      <div className="flex flex-wrap items-center gap-2">
        {films.length > 1 && (
          <select aria-label="Film" value={id ?? ""} onChange={(e) => setChosen(e.currentTarget.value || null)}
            className="rounded-sm border border-border-subtle bg-surface px-2 py-1 text-base text-fg">
            {films.map((f) => (
              <option key={f.id} value={f.id}>
                {f.name} · {f.shots} shot{f.shots === 1 ? "" : "s"}{f.from_scope === "normal" ? " · from normal" : ""}
              </option>
            ))}
          </select>
        )}
        <Button ref={coNewRef} type="button" variant="outline" size="sm" className="text-base"
          disabled={create.isPending} onClick={() => create.mutate()}>
          <Plus /> New film
        </Button>
      </div>
      {list.isLoading && <p className="text-fg-muted">Loading…</p>}
      {list.isError && <p className="text-warning" role="alert">{plainReason(list.error, "okuro could not read the films.")}</p>}
      {create.isError && <p className="text-warning" role="alert">{plainReason(create.error, "The film was not made.")}</p>}
      {list.isSuccess && !films.length && (
        <p className="text-fg-muted">No film yet. New film starts one with an empty first shot.</p>
      )}
      {id && <FilmEditor key={id} id={id} scope={scope} palette={palette}
        focus={wanted?.waiting && wanted.film === id ? wanted : null} />}
    </div>
  );
}

function FilmEditor({ id, scope, palette, focus }: {
  id: string;
  scope: string;
  palette: readonly PaletteEntry[];
  /** an ask to bring the first shot that waits for you into view (the run bar's chip) */
  focus: Ask | null;
}) {
  const qc = useQueryClient();
  const cast = useQuery({ queryKey: castKey.list(scope), queryFn: () => scopedRead(castApi.list, "the cast") });
  const [running, setRunning] = useState(false);
  const view = useQuery({
    queryKey: filmsKey.one(scope, id),
    queryFn: () => scopedRead(() => filmsApi.get(id), "the film"),
    refetchInterval: running ? 3000 : false,
  });
  const film = view.data;
  const run = useQuery({
    queryKey: filmRunKey(scope, film?.flow_id ?? "-"),
    queryFn: () => studioRunsApi.active(film!.flow_id!),
    enabled: !!film?.flow_id,
    refetchInterval: running ? 3000 : 15_000,
  });
  useEffect(() => setRunning(isOpen(run.data)), [run.data]);
  const [problem, setProblem] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  const { ref: coAddRef } = useCopresenceTarget("ui:studio.shots-add", "Add a shot");
  const { ref: coRunAllRef } = useCopresenceTarget("ui:studio.shots-run-all", "Run all shots");
  // the run bar's "Waiting for you": the first shot that waits comes into view, once per ask
  const focused = useRef<Ask | null>(null);
  useEffect(() => {
    if (!focus || !film || focused.current === focus) return;
    const shot = film.shots.find((s) => STEPS.some((st) => waits(film.takes[s.id]?.[st])));
    if (!shot) return;
    focused.current = focus;
    document.getElementById(shotDomId(film.id, shot.id))?.scrollIntoView?.({ block: "nearest" });
  }, [focus, film]);
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: filmsKey.one(scope, id) });
    void qc.invalidateQueries({ queryKey: filmsKey.list(scope) });
    void qc.invalidateQueries({ queryKey: ["studio", "film-run", scope] });
  };
  const save = useMutation({
    mutationFn: (next: { name?: string; shots?: Shot[] }) => filmsApi.save(id, {
      version: film!.version, name: next.name ?? film!.name, cast: film!.cast, shots: next.shots ?? film!.shots,
    }),
    onMutate: () => setProblem(null),
    onSuccess: () => { setStale(false); refresh(); },
    onError: (e) => {
      const r = filmRefusal(e);
      if (r?.kind === "stale") setStale(true);
      else setProblem(r?.kind === "readonly" ? "This came from normal okuro — copy it into this mode to change it."
        : plainReason(e, "The film was not saved."));
    },
  });
  const act = useMutation({
    mutationFn: (f: () => Promise<unknown>) => f(),
    onMutate: () => setProblem(null),
    onSuccess: (got) => {
      const skipped = (got as { skipped?: { n: number; says: string }[] } | undefined)?.skipped ?? [];
      if (skipped.length) setProblem(skipped.map((s) => `Shot ${s.n} waits: ${s.says}`).join(" · "));
      refresh();
    },
    onError: (e) => {
      const r = filmRefusal(e);
      if (r?.kind === "nothing") setProblem(r.skipped.map((s) => `Shot ${s.n} waits: ${s.says}`).join(" · ") || r.message);
      else if (r?.kind === "busy") setProblem("These shots are being made — wait for them, or pause or cancel the run.");
      else setProblem(plainReason(e, "That did not work."));
      refresh();
    },
  });
  if (view.isLoading) return <p className="text-fg-muted">Loading the film…</p>;
  if (view.isError || !film) return <p className="text-warning" role="alert">{plainReason(view.error, "okuro could not read this film.")}</p>;
  const ro = !!film.read_only;
  const busy = save.isPending || act.isPending;
  const entries = cast.data ?? [];
  const setShots = (next: Shot[]) => save.mutate({ shots: next });
  const runState = run.data;
  return (
    <div className="space-y-3" data-okuro-members={MEMBERS}>
      {ro && (
        <div className="space-y-1 rounded-sm border border-border-subtle p-2">
          <p className="text-fg-muted">This film is from normal okuro: it opens read-only here.</p>
          <Button type="button" variant="outline" size="sm" className="text-base" disabled={busy}
            onClick={() => act.mutate(() => filmsApi.copy(id))}>
            Copy into this mode
          </Button>
        </div>
      )}
      <label className="block space-y-1">
        <span className="text-fg-muted">Film name</span>
        <Input key={`${film.id}-${film.version}`} defaultValue={film.name} disabled={ro || busy} aria-label="Film name"
          onBlur={(e) => { if (e.currentTarget.value.trim() !== film.name) save.mutate({ name: e.currentTarget.value }); }} />
      </label>
      {stale && (
        <div className="space-y-1 rounded-sm border border-warning p-2" role="alert">
          <p className="text-warning">{STALE}</p>
          <Button type="button" variant="outline" size="sm" className="text-base" onClick={() => { setStale(false); refresh(); }}>
            Load the saved version
          </Button>
        </div>
      )}
      {problem && <p className="text-warning" role="alert">{problem}</p>}
      <div className="flex flex-wrap items-center gap-2">
        <Button ref={coRunAllRef} type="button" size="sm" className="text-base" disabled={ro || busy || !film.shots.length}
          onClick={() => act.mutate(() => filmsApi.run(id, "all"))}>
          <Play /> Run all
        </Button>
        {runState && isOpen(runState) && (
          <>
            <span className="text-fg-muted" role="status">{holdWords(runState) ?? "Making…"}</span>
            {needsResume(runState) ? (
              <Button type="button" variant="outline" size="sm" className="text-base" disabled={busy}
                onClick={() => act.mutate(() => studioRunsApi.control(film.flow_id!, runState.id, "resume"))}>Resume</Button>
            ) : (
              <Button type="button" variant="outline" size="sm" className="text-base" disabled={busy}
                onClick={() => act.mutate(() => studioRunsApi.control(film.flow_id!, runState.id, "pause"))}>Pause</Button>
            )}
            <Button type="button" variant="ghost" size="sm" className="text-base" disabled={busy}
              onClick={() => act.mutate(() => studioRunsApi.control(film.flow_id!, runState.id, "cancel"))}>Cancel</Button>
          </>
        )}
        <span className="text-fg-muted">
          Locked clips: {film.cut.shots.filter((s) => s.take).length} of {film.shots.length}
        </span>
      </div>
      <JoinFilm film={film} scope={scope} />
      {film.plan.shots.some((p) => p.roles.length) && <BadgeLegend />}
      <ol className="space-y-3">
        {film.shots.map((s, i) => (
          <ShotCard key={s.id} scope={scope} film={film} shot={s} i={i} plan={film.plan.shots[i]} entries={entries} run={runState ?? null}
            palette={palette} disabled={ro || busy}
            onChange={(next) => setShots(film.shots.map((x, j) => (j === i ? next : x)))}
            onMove={(d) => {
              const next = [...film.shots];
              const [moved] = next.splice(i, 1);
              next.splice(i + d, 0, moved!);
              setShots(next.map((x, j) => (j === 0 && x.start?.from === "previous" ? { ...x, start: null } : x)));
            }}
            onRemove={() => setShots(film.shots.filter((_, j) => j !== i)
              .map((x, j) => (j === 0 && x.start?.from === "previous" ? { ...x, start: null } : x)))}
            onRun={() => act.mutate(() => filmsApi.run(id, [s.id]))}
            onTake={(step, take, action) => act.mutate(() => filmsApi.take(id, s.id, step, take, action))}
            onNewTake={(step) => act.mutate(() => filmsApi.newTake(id, s.id, step))}
          />
        ))}
      </ol>
      <Button ref={coAddRef} type="button" variant="outline" size="sm" className="text-base" disabled={ro || busy}
        onClick={() => setShots([...film.shots, newShot(film.shots.length ? { from: "previous" } : null)])}>
        <Plus /> Add a shot
      </Button>
    </div>
  );
}

function startValue(start: ShotStart | null): string {
  if (!start) return "";
  if (start.from === "previous") return "previous";
  if (start.from === "made") return `made:${start.asset}`;
  return `cast:${start.cast}:${start.picture ?? ""}`;
}

/** A shot's own element id: the run bar's "Waiting for you" brings it into view. */
const shotDomId = (film: string, shot: string) => `shot-${film}-${shot}`;

/** A step that waits for your choice: its words lost a kept fact, or it may not show the kept person. */
const waits = (view: NodeView | undefined) => !!(factsWaitingIn(view) || identityWaitingIn(view));

type Stage = "done" | "making" | "waits" | "todo";
const STAGE_WORDS: Record<Stage, string> = { done: "done", making: "being made", waits: "waits for you", todo: "not yet" };

/** Where a shot's step stands: it waits for you, okuro makes it now, it made a take that flows on, or not yet. */
function stageOf(view: NodeView | undefined, node: string | undefined, run: FlowRun | null): Stage {
  if (waits(view)) return "waits";
  if (node && isOpen(run) && run!.nodes[node]?.state === "running") return "making";
  return view?.chosen && stepTakes(view).length ? "done" : "todo";
}

const STAGE_ICON: Record<Stage, React.ReactNode> = {
  done: <Check className="size-4" aria-hidden="true" />,
  making: <Loader2 className="size-4 animate-spin" aria-hidden="true" />,
  waits: <Hand className="size-4" aria-hidden="true" />,
  todo: <Circle className="size-3" aria-hidden="true" />,
};

/** A shot's progress — Keyframe → Clip → Locked — each in words, never by colour alone. */
function ShotProgress({ film, shot, n, plan, run }: {
  film: FilmView;
  shot: Shot;
  n: number;
  plan: ShotPlan | undefined;
  run: FlowRun | null;
}) {
  const views = film.takes[shot.id] ?? {};
  const key = stageOf(views.key, plan?.nodes.key, run);
  const clip = stageOf(views.clip, plan?.nodes.clip, run);
  const locked: Stage = views.clip?.locked ? "done" : "todo";
  const parts: [string, Stage][] = [["Keyframe", key], ["Clip", clip], ["Locked", locked]];
  return (
    <ol className="flex flex-wrap items-center gap-x-2 gap-y-1"
      aria-label={`Shot ${n}: ${parts.map(([name, st]) => `${name} ${st === "done" && name === "Locked" ? "yes" : STAGE_WORDS[st]}`).join(", ")}`}>
      {parts.map(([name, st], i) => (
        <li key={name} data-state={st}
          className={cn("flex items-center gap-1", st === "todo" ? "text-fg-muted" : "text-fg")}>
          {i > 0 && <span aria-hidden="true" className="text-fg-subtle">→</span>}
          {STAGE_ICON[st]}
          {name}
        </li>
      ))}
    </ol>
  );
}

/** What a badge means, once above the shots — no hover needed (the prototype's legend). */
function BadgeLegend() {
  return (
    // a term never breaks inside ("not possible"); its meaning wraps like any words
    <p className="text-fg-muted" aria-label="What the badges mean">
      <span className="whitespace-nowrap"><Badge badge={{ how: "exact", says: "The picture itself reaches the model." }} /></span>
      {" the picture itself · "}
      <span className="whitespace-nowrap"><Badge badge={{ how: "by_words", says: "Only described to the model in words." }} /></span>
      {" told in words · "}
      <span className="whitespace-nowrap"><Badge badge={{ how: "none", says: "This step cannot use it." }} /></span>
      {" cannot reach the model"}
    </p>
  );
}

function Badge({ badge }: { badge: RoleBadge | null | undefined }) {
  if (!badge) return <span className="text-fg-subtle">—</span>;
  const tone = badge.how === "exact" ? "text-success" : badge.how === "by_words" ? "text-fg" : "text-warning";
  // CHAR-R: which of the step's pictures show it, when it goes in as pictures
  const pics = refsWords(badge.refs);
  return (
    <span className={tone} title={badge.says}>
      {HOW_WORDS[badge.how] ?? badge.how}{pics ? ` · ${pics}` : ""}
    </span>
  );
}

function ShotCard({ scope, film, shot, i, plan, run, entries, palette, disabled, onChange, onMove, onRemove, onRun, onTake, onNewTake }: {
  /** the page's isolation scope: Made is read under it (lib/made-library) */
  scope: string;
  film: FilmView;
  shot: Shot;
  i: number;
  plan: ShotPlan | undefined;
  /** the film's open run (null: none) */
  run: FlowRun | null;
  entries: CastEntry[];
  palette: readonly PaletteEntry[];
  disabled: boolean;
  onChange: (next: Shot) => void;
  onMove: (d: -1 | 1) => void;
  onRemove: () => void;
  onRun: () => void;
  onTake: (step: StepId, take: string, action: "choose" | "lock" | "unlock") => void;
  onNewTake: (step: StepId) => void;
}) {
  const [fromMade, setFromMade] = useState(false);
  const people = entries.filter((e) => e.role !== PLACE);
  const places = entries.filter((e) => e.role === PLACE);
  const offers = film.plan.length?.offers ?? [];
  return (
    <li id={shotDomId(film.id, shot.id)} className="space-y-2 rounded-sm border border-border-subtle p-2"
      data-okuro-members={MEMBERS} aria-label={`Shot ${i + 1}`}>
      <div className="flex items-center gap-1">
        <h3 className="flex-1 text-fg">Shot {i + 1}</h3>
        <Button type="button" variant="ghost" size="sm" aria-label={`Move shot ${i + 1} up`} disabled={disabled || i === 0}
          onClick={() => onMove(-1)}><ArrowUp /></Button>
        <Button type="button" variant="ghost" size="sm" aria-label={`Move shot ${i + 1} down`}
          disabled={disabled || i === film.shots.length - 1} onClick={() => onMove(1)}><ArrowDown /></Button>
        <Button type="button" variant="ghost" size="sm" aria-label={`Remove shot ${i + 1}`} disabled={disabled}
          onClick={onRemove}><Trash2 /></Button>
      </div>
      <ShotProgress film={film} shot={shot} n={i + 1} plan={plan} run={run} />
      <fieldset className="space-y-1" disabled={disabled}>
        <legend className="text-fg-muted">Who</legend>
        {!people.length && <p className="text-fg-subtle">Nobody kept yet. On a picture okuro read, choose Keep for every shot… to keep a person.</p>}
        <div className="flex flex-wrap gap-2">
          {people.map((e) => (
            <label key={e.id} className="flex items-center gap-1">
              <input type="checkbox" checked={shot.who.includes(e.id)}
                onChange={(ev) => onChange({ ...shot, who: ev.currentTarget.checked ? [...shot.who, e.id] : shot.who.filter((w) => w !== e.id) })} />
              {e.name}
            </label>
          ))}
        </div>
      </fieldset>
      <label className="block space-y-1">
        <span className="text-fg-muted">Where</span>
        <select aria-label={`Where shot ${i + 1} is`} value={shot.where ?? ""} disabled={disabled}
          onChange={(e) => onChange({ ...shot, where: e.currentTarget.value || null })}
          className="w-full rounded-sm border border-border-subtle bg-surface px-2 py-1 text-base text-fg">
          <option value="">No kept place</option>
          {places.map((e) => <option key={e.id} value={e.id}>{e.name}</option>)}
        </select>
      </label>
      <label className="block space-y-1">
        <span className="text-fg-muted">Starts from</span>
        <select aria-label={`Where shot ${i + 1} starts`} value={startValue(shot.start)} disabled={disabled}
          onChange={(e) => {
            const v = e.currentTarget.value;
            if (v === "pick-made") { setFromMade(true); return; }
            if (!v) onChange({ ...shot, start: null });
            else if (v === "previous") onChange({ ...shot, start: { from: "previous" } });
            else if (v.startsWith("made:")) onChange({ ...shot, start: { from: "made", asset: v.slice(5) } });
            else {
              const [, cast, picture] = v.split(":");
              onChange({ ...shot, start: { from: "cast", cast: cast!, ...(picture ? { picture } : {}) } });
            }
          }}
          className="w-full rounded-sm border border-border-subtle bg-surface px-2 py-1 text-base text-fg">
          <option value="">Choose where it starts…</option>
          {entries.flatMap((e) => e.pictures.map((p, k) => (
            <option key={`${e.id}:${p.asset}`} value={`cast:${e.id}:${p.asset}`}>
              {e.name}{p.view ? ` — ${p.view}` : k ? ` — picture ${k + 1}` : ""}
            </option>
          )))}
          {i > 0 && <option value="previous">The last frame of shot {i} (once its clip is locked)</option>}
          {shot.start?.from === "made" && <option value={startValue(shot.start)}>A picture from Made</option>}
          <option value="pick-made">Pick a picture from Made…</option>
        </select>
      </label>
      {fromMade && (
        <div className="space-y-1">
          {/* the whole of Made's pictures (lib/made-library), as a picker */}
          <MadeLibrary scope={scope} label="Pictures from Made" fixed="image" compact
            pick={{
              label: (it) => `Start from ${it.name || "this picture"}`,
              chosen: shot.start?.from === "made" ? shot.start.asset : null,
              onPick: (it) => { setFromMade(false); onChange({ ...shot, start: { from: "made", asset: it.id } }); },
            }} />
          <Button type="button" variant="ghost" size="sm" className="text-base" onClick={() => setFromMade(false)}>Close</Button>
        </div>
      )}
      {plan?.start.asset && <Thumb asset={plan.start.asset} label={`Start of shot ${i + 1}`} />}
      <label className="block space-y-1">
        <span className="text-fg-muted">What changes</span>
        <textarea key={`${shot.id}-${film.version}`} defaultValue={shot.change} disabled={disabled} rows={2}
          aria-label={`What changes in shot ${i + 1}`} placeholder="She turns to the window and smiles"
          onBlur={(e) => { if (e.currentTarget.value.trim() !== shot.change) onChange({ ...shot, change: e.currentTarget.value }); }}
          className="w-full rounded-sm border border-border-subtle bg-surface px-2 py-1 text-base text-fg" />
      </label>
      <div className="flex flex-wrap gap-2">
        <label className="space-y-1">
          <span className="block text-fg-muted">Seconds</span>
          <select aria-label={`Seconds of shot ${i + 1}`} value={shot.seconds ?? ""} disabled={disabled || !offers.length}
            onChange={(e) => onChange({ ...shot, seconds: e.currentTarget.value ? Number(e.currentTarget.value) : null })}
            className="rounded-sm border border-border-subtle bg-surface px-2 py-1 text-base text-fg">
            <option value="">As the clip step makes it</option>
            {offers.map((v) => <option key={v} value={v}>{v} s</option>)}
          </select>
        </label>
        {film.plan.camera && (
          <label className="space-y-1">
            <span className="block text-fg-muted">Camera</span>
            <select aria-label={`Camera of shot ${i + 1}`} value={shot.camera?.move.name ?? ""} disabled={disabled}
              onChange={(e) => onChange({ ...shot, camera: e.currentTarget.value ? { v: 1, move: { name: e.currentTarget.value }, set: ["move"] } : null })}
              className="rounded-sm border border-border-subtle bg-surface px-2 py-1 text-base text-fg">
              <option value="">No camera move</option>
              {(shots as { id: string; name: string }[]).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
          </label>
        )}
      </div>
      {plan && plan.seconds.asked != null && plan.seconds.snapped != null && plan.seconds.snapped !== plan.seconds.asked && (
        <p className="text-fg-muted">The clip makes {plan.seconds.snapped} s (the nearest it offers).</p>
      )}
      {plan && (
        <table className="w-full text-left">
          <thead>
            <tr className="text-fg-muted"><th className="font-normal">What it uses</th>
              {STEPS.map((s) => <th key={s} className="font-normal">{STEP_NAME[s]}</th>)}</tr>
          </thead>
          <tbody>
            {plan.roles.map((r, k) => (
              <tr key={`${r.role}-${r.cast ?? k}`}>
                <td>{r.label}{r.name ? ` · ${r.name}` : ""}</td>
                {STEPS.map((s) => <td key={s}><Badge badge={r.steps[s]} /></td>)}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <p className={plan?.blocked ? "text-warning" : "text-fg-muted"}>
        {plan?.blocked ? `Waits: ${plan.blocked}` : "Ready to run."}
      </p>
      <Button type="button" size="sm" className="text-base" disabled={disabled || !!plan?.blocked} onClick={onRun}>
        <Play /> Run shot
      </Button>
      {STEPS.map((step) => (
        <StepTakes key={step} film={film} shot={shot} step={step} palette={palette} disabled={disabled}
          onTake={(take, action) => onTake(step, take, action)} onNewTake={() => onNewTake(step)} />
      ))}
    </li>
  );
}

function StepTakes({ film, shot, step, palette, disabled, onTake, onNewTake }: {
  film: FilmView;
  shot: Shot;
  step: StepId;
  palette: readonly PaletteEntry[];
  disabled: boolean;
  onTake: (take: string, action: "choose" | "lock" | "unlock") => void;
  onNewTake: () => void;
}) {
  const st = film.plan.steps[step];
  const entry = st ? palette.find((p) => p.module === st.module) : undefined;
  const view = film.takes[shot.id]?.[step];
  const takes = stepTakes(view).slice(0, 6);
  return (
    <div className="space-y-1" data-okuro-members={MEMBERS} aria-label={`${STEP_NAME[step]} takes`}>
      <p className="text-fg-muted">{STEP_NAME[step]}{st?.name ? ` · ${st.name}` : ""}</p>
      {entry && <ReadinessNote readiness={entry.readiness} name={entry.name} size="base" warn />}
      {view?.stale && <p className="text-warning">Its chosen take is out of date: {view.stale_why}</p>}
      <ShotFactsHold view={view} flowId={film.flow_id} disabled={disabled} />
      <ShotIdentityHold view={view} flowId={film.flow_id} disabled={disabled} />
      <div className="flex flex-wrap gap-2">
        {takes.map((t) => (
          <div key={t.id} className={`space-y-1 rounded-sm border p-1 ${t.chosen ? "border-border" : "border-border-subtle"}`}>
            <Thumb asset={t.asset_ids[0]!} label={`${STEP_NAME[step]} take`} />
            <p className="text-fg-muted">{t.locked ? "Locked" : t.chosen ? "Chosen" : "Take"}</p>
            {identityNote(t.identity) && <IdentityNote text={identityNote(t.identity)!} />}
            {!t.chosen && !view?.locked && (
              <Button type="button" variant="outline" size="sm" disabled={disabled} onClick={() => onTake(t.id, "choose")}>Choose</Button>
            )}
            {t.locked ? (
              <Button type="button" variant="ghost" size="sm" disabled={disabled} aria-label="Unlock"
                onClick={() => onTake(t.id, "unlock")}><Unlock /></Button>
            ) : !view?.locked && (
              <Button type="button" variant="outline" size="sm" disabled={disabled} aria-label="Lock"
                onClick={() => onTake(t.id, "lock")}><Lock /> Lock</Button>
            )}
          </div>
        ))}
      </div>
      {takes.length > 0 && !view?.locked && (
        <Button type="button" variant="ghost" size="sm" className="text-base" disabled={disabled} onClick={onNewTake}>
          Another take
        </Button>
      )}
    </div>
  );
}
