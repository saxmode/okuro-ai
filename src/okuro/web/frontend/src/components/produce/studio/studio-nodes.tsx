// <!-- AGENT_HEADER
// role: code
// purpose: The node kinds of okuro-studio's canvas (lib/studio-graph), each
//   drawn as a LENS (studio-lens, owner 2026-11-20): the medium is the hero —
//   at rest a node shows only its medium; a click or Enter opens the lens with
//   its recipe on glass; with no medium yet the recipe is the node's face.
//   WORDS (a prompt) is the Text node: the typed words are its medium.
//   PICTURE OR SOUND (an input: a Made item, or a file kept for Make) shows
//   where it came from and what it is used as. A MODULE (a step: one live
//   Module from GET /api/make) takes a typed port per input on its rail (left,
//   vertically centred; the port stays at the same height open or closed),
//   makes what its output port says, Quick / Best, its own Make (Run to here),
//   its state in the server's run in plain words (S1-e: waiting · running ·
//   done · failed · inputs changed · locked · waiting for you), the take that
//   flows on, and its takes: choose, lock / unlock, Another take. A THING
//   (studio-thing) is read into handles. Each medium has one colour
//   (MEDIA_SLOT) on ports and wires. Everything a node does goes through
//   StudioContext (studio-context) — no node holds flow state of its own.
//   Features kept from the packages before the Lens, each reachable from the
//   open lens ("More" holds what is not on its face): S3d a Module is a MAKER
//   (studio-maker: its sentence, its one question, its roles, its words, its
//   plan and the model's words; a Maker that cannot run disables Make and says
//   why); readiness — the ONE readiness words and its one fix (../readiness:
//   Make it live… / Find a model…), or a model tested here since; package A —
//   what a step makes from what, in one plain line; Film plan A3 — a step
//   whose words lost a kept fact (studio-facts FactsHold); Character I — a
//   step whose picture may not show a kept person (studio-identity
//   IdentityHold); package L — a step's state or a hold that waits for you is
//   said first (here: the note line under the name, and one dot at rest).
// index: StudioNodeView
// AGENT_HEADER_END -->
import { TONE_TEXT } from "@/lib/color-class";
import { roleOf } from "@/lib/status-vocabulary";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import type { NodeProps } from "@xyflow/react";
import { useQuery } from "@tanstack/react-query";
import {
  ArrowLeftRight, ChevronDown, CircleHelp, Eye, GalleryHorizontalEnd, Images, Loader2, Lock, LockOpen, MoreHorizontal, Play, Plus,
  RotateCcw, Trash2, Upload, X,
} from "lucide-react";
import { Progress } from "@/components/ui/progress";
import { errorParts } from "@/lib/error-toast";
import { madeApi, makeApi, modelShelfApi, type MadeItem } from "@/lib/make-api";
import { modelName } from "@/lib/studio-roles-api";
import {
  EMPTY_INPUT_WORDS, LINE_SLOT, MEDIA_SLOT, MEDIA_WORD, UNKNOWN_ITEM_WORDS, fileMedia, handleEdges, inputAsset, outputOf, portsOf,
  wires, type Media, type PaletteEntry, type PalettePort,
  type StudioNode,
} from "@/lib/studio-graph";
import type { LibraryKind } from "@/lib/made-library";
import { madeTakes, type NodeShow, type Take } from "@/lib/studio-runs-api";
import { moduleWords } from "@/lib/studio-goals";
import { MadeThumb } from "../made-thumb";
import { ACCEPT, isAcceptable, uploadInput } from "../make-input";
import { ReadinessNews, ReadinessNote } from "../readiness";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { useStudio } from "./studio-context";
import { ThingBody } from "./studio-thing";
import { MakerPlan, ROLES, ReferenceSlot, partName, useMaker, type Maker } from "./studio-maker";
import { PromptSlot } from "./studio-prompt";
import { FactsHold } from "./studio-facts";
import { IdentityHold } from "./studio-identity";
import { MadeLibrary } from "./studio-library";
import { Crossfade, LENS_GLASS, Lens, LensIconButton, LensIn, LensOut, LensTask, ScrollBox, useLens, useMore } from "./studio-lens";
import {
  MEDIUM_ICON, MediumView, OpenText, SourceThumb, mediumOf, mediumOfOutput, useFrame, useItem, useNodeMedium,
} from "./studio-lens-media";

function colour(media: Media | null | undefined): string {
  return `var(--${MEDIA_SLOT[media ?? ""] ?? LINE_SLOT})`;
}

const capital = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

function word(media: Media | null | undefined): string {
  return media ? MEDIA_WORD[media] ?? media : "nothing yet";
}

/** The glass every text over a medium sits on: the engine's blur background, primary ink only. */
const GLASS = LENS_GLASS;

/** The top of an open lens: the name on glass — it takes the row up to the end icons and
 *  wraps on whole words, never cut (owner rule 1, 2026-11-23) — then what sits at its end (a
 *  step's takes), More, and × — which CLOSES the lens, on every node (owner, 2026-11-21: the
 *  × used to delete the node); while a task is open (LensTask) × ends the task instead. What
 *  is passed as children (a step's model chip) has its own line under the name. A node with
 *  nothing to close (its recipe is its face) has no ×. Removing is its own icon (RemoveNode,
 *  a step's "Remove this step" in More) and can be undone. */
function LensTop({ name, more = true, children, end }: {
  name: string; more?: boolean; children?: ReactNode; end?: ReactNode;
}) {
  const lens = useLens();
  // CO-PRESENCE: More opens the rest of a step's recipe inside the step; × closes the lens
  const { ref: coMoreRef } = useCopresenceTarget("ui:studio.lens-more", "More");
  const { ref: coCloseRef } = useCopresenceTarget("ui:studio.lens-close", "Close");
  const back = !!lens.task;
  return (
    <div className="lens-top">
      <span className={`lens-name ${GLASS}`}><b className="type-lead">{name}</b></span>
      <span className="lens-top-end">
        {end}
        {more && (
          <button ref={coMoreRef} type="button" className={`lens-icon-btn ${GLASS}`} aria-label={`More of ${name}`} aria-expanded={lens.more}
            title="More" onClick={() => lens.setMore(!lens.more)}>
            <MoreHorizontal aria-hidden="true" />
          </button>
        )}
        {(lens.open || back) && (
          <button ref={coCloseRef} type="button" onClick={() => (back ? lens.setTask(null) : lens.setOpen(false))}
            aria-label={back ? `Back to ${name}` : `Close ${name}`} title={back ? "Back" : "Close"} className={`lens-icon-btn lens-close ${GLASS}`}>
            <X aria-hidden="true" />
          </button>
        )}
      </span>
      {children && <div className="lens-top-sub">{children}</div>}
    </div>
  );
}

/** Remove, as its own icon — never the × (that closes). Undo brings it back with its wires (studio-tab). */
function RemoveNode({ node, name }: { node: StudioNode; name: string }) {
  const { actions } = useStudio();
  const { ref: coRemoveRef } = useCopresenceTarget("ui:studio.node-remove", "Remove");
  return (
    <LensIconButton ref={coRemoveRef} label={`Remove ${name}`} onClick={() => actions.remove(node.id)}>
      <Trash2 aria-hidden="true" />
    </LensIconButton>
  );
}

/** More: what is not on the lens's face, in the node, scrolling without a native bar. */
function LensMore({ name, children, always }: { name: string; children: ReactNode; always?: boolean }) {
  return (
    <ScrollBox label={`More of ${name}`} className={`lens-more lens-sheet ${GLASS} type-small${always ? " lens-more-always" : ""}`}>
      {children}
    </ScrollBox>
  );
}

/** A node's output port. With nothing to carry it still answers the pointer and SAYS
 *  why (`why`) — a port that silently refuses a drag is a broken port to a hand. */
function OutPort({ media, why }: { media: Media | null; why?: string | null }) {
  return <LensOut colour={colour(media)} label={`Puts out ${word(media)}`} connectable={!!media} why={media ? null : why} />;
}

/** WORDS — the Text node: typed words are its medium; click and type, no recipe. */
function PromptBody({ node }: { node: StudioNode }) {
  const { actions } = useStudio();
  const words = useMore<HTMLTextAreaElement>();
  return (
    <Lens label="Words" name="Words" medium="words" ratio={1} state="done" live
      hero={(
        <textarea
          ref={words}
          aria-label="Words"
          className="lens-words-medium type-body nowheel"
          placeholder="Say what you want…"
          defaultValue={node.text ?? ""}
          onBlur={(e) => actions.setText(node.id, e.currentTarget.value)}
        />
      )}
      out={<OutPort media="text" />}
      face={(
        <>
          <LensTop name="Words" more={false} />
          {/* the words are the medium: what they are needs no line (owner rule 3) */}
          <div className="lens-bottom" style={{ gridColumn: "1 / -1" }}>
            <div className="lens-actions"><RemoveNode node={node} name="Words" /></div>
          </div>
        </>
      )}
    />
  );
}

/** What a picture-or-sound input offers from Made: every kind but words. */
const INPUT_KINDS: readonly LibraryKind[] = ["image", "video", "audio", "3d", "mask", "depth"];

/** The input node's chooser (LensTask id): Made, as a picker. */
const PICK_MADE = "made";

/** PICTURE OR SOUND — an input node: its medium, and From Made · Add a file · Remove as icons.
 *  Choosing from Made is a TASK: it takes the node until a pick, Esc or × (owner rule 5). */
function InputBody({ node }: { node: StudioNode }) {
  const { actions } = useStudio();
  const [error, setError] = useState<string | null>(null);
  const file = useRef<HTMLInputElement>(null);
  const chosen = useItem(node.asset?.id);
  // what a port is given must say what it IS: an item of unknown medium is
  // refused here in plain words, never put out as a picture
  const UNKNOWN = UNKNOWN_ITEM_WORDS;
  const pick = (it: MadeItem) => {
    const asset = inputAsset(it);
    if (!asset) return setError(UNKNOWN);
    setError(null);
    actions.setAsset(node.id, asset);
    return true;
  };
  const upload = async (f: File) => {
    setError(null);
    if (!isAcceptable(f)) return setError("Takes a picture, a sound or a video file");
    try {
      const got = await uploadInput(f);
      const media = fileMedia(got);
      if (!media) return setError(UNKNOWN);
      actions.setAsset(node.id, { id: got.id, media, name: got.name,
        ...(got.fits?.length ? { fits: got.fits } : {}) });
    } catch (e) {
      setError(errorParts(e).message);
    }
  };
  const media = node.asset?.media ?? null;
  const medium = chosen.data ? mediumOf(chosen.data, null) : null;
  const frame = useFrame(chosen.data, medium);
  const title = node.asset ? node.asset.name : "Picture or sound";
  return (
    <Lens label="Picture or sound" name={title} medium={medium} ratio={frame.ratio}
      state={node.asset ? "done" : "needs"}
      hero={chosen.data && medium ? <MediumView item={chosen.data} medium={medium} onRatio={frame.onRatio} /> : null}
      placeholder={MEDIUM_ICON.picture}
      out={<OutPort media={media} why={EMPTY_INPUT_WORDS} />}
      face={<InputFace node={node} title={title} error={error} pick={pick} upload={upload} file={file} />}
    />
  );
}

/** The input's face: its name, and its actions on one line. With no medium yet it says what
 *  it takes (owner rule 3: a description only where there is no medium); with one, nothing
 *  more — no provenance (rule 2). From Made opens Made as the node's task (rule 5). */
function InputFace({ node, title, error, pick, upload, file }: {
  node: StudioNode; title: string; error: string | null;
  pick: (it: MadeItem) => true | void; upload: (f: File) => Promise<void>; file: RefObject<HTMLInputElement | null>;
}) {
  const { scope } = useStudio();
  const lens = useLens();
  // CO-PRESENCE: the input's two ways to a picture, pointable by okuro
  const { ref: coFromMadeRef } = useCopresenceTarget("ui:studio.input-from-made", "From Made");
  const { ref: coAddFileRef } = useCopresenceTarget("ui:studio.input-add-file", "Add a file");
  const picking = lens.task === PICK_MADE;
  const fromMade = node.asset ? "Other from Made" : "From Made";
  return (
    <>
      <LensTop name={title} more={false} />
      <div className="lens-bottom" style={{ gridColumn: "1 / -1" }}>
        {!node.asset && (
          <div className={`lens-src ${GLASS} type-small`}>
            <p>Add a picture, a sound or a clip — it passes on to the next step</p>
          </div>
        )}
        <div className="lens-actions">
          <LensIconButton ref={coFromMadeRef} label={fromMade} expanded={picking} onClick={() => lens.setTask(picking ? null : PICK_MADE)}>
            <Images aria-hidden="true" />
          </LensIconButton>
          <LensIconButton ref={coAddFileRef} label="Add a file" onClick={() => file.current?.click()}>
            <Upload aria-hidden="true" />
          </LensIconButton>
          <input ref={file} type="file" accept={ACCEPT} hidden aria-label="Add a file"
            onChange={(e) => { const f = e.currentTarget.files?.[0]; if (f) void upload(f); e.currentTarget.value = ""; }} />
          <RemoveNode node={node} name={title} />
        </div>
        {error && !picking && <p className={`lens-src ${GLASS} type-small`} role="alert">{error}</p>}
      </div>
      <LensTask id={PICK_MADE} label={`${fromMade} for ${title}`} fill>
        {/* the whole of Made (lib/made-library), as a picker: a picture input takes no words */}
        <MadeLibrary scope={scope} label="Your results" compact kinds={INPUT_KINDS}
          pick={{ label: (it) => `Use ${it.name}`, chosen: node.asset?.id ?? null, onPick: (it) => {
            if (pick(it)) lens.setTask(null);
          } }} />
        {error && <p role="alert">{error}</p>}
      </LensTask>
    </>
  );
}

// a node's state colours its run line through the ONE status vocabulary
// (lib/status-vocabulary.ts), like every other state shown in okuro
const toneOf = (kind: NodeShow["kind"]): string => TONE_TEXT[roleOf(kind)];

function RunLine({ show, entry }: { show: NodeShow | null | undefined; entry: PaletteEntry | undefined }) {
  if (!show) {
    // not ready: the ONE readiness truth — its words and its one fix, on the node;
    // ready: its news (a model tested here since waits for your go), if any
    if (!entry) return null;
    return entry.runnable
      ? <ReadinessNews readiness={entry.readiness} name={entry.name} size="base" />
      : <ReadinessNote readiness={entry.readiness} name={entry.name} size="base" warn />;
  }
  const going = show.kind === "running" || show.kind === "waiting";
  return (
    <div className="space-y-1" role="status" aria-live="polite" aria-label="Node state" data-state={show.kind}>
      {show.kind === "running" && show.pct != null && <Progress value={show.pct} className="h-1" />}
      <p className={toneOf(show.kind)}>
        {going && <Loader2 className="mr-1 inline size-4 animate-spin" />}
        {show.kind === "locked" && <Lock className="mr-1 inline size-4" />}
        {show.text}
      </p>
    </div>
  );
}

/** One take as a small tile: its first result. */
function TakeTile({ take, n }: { take: Take; n: number }) {
  const item = useItem(take.asset_ids[0]);
  return item.data ? <MadeThumb item={item.data} px={96} /> : <span>{n}</span>;
}

const SHOWN_TAKES = 6;

/** The step's chooser of takes (LensTask id). */
const PICK_TAKE = "takes";

/** The node's takes, newest first, as icons on More's one action line: choose another (a
 *  TASK: the takes take the node until a pick, Esc or ×), lock the chosen one (it is kept,
 *  never made again) or unlock it, ask for another take — and `end` (Remove this step). */
function Takes({ node, name, end }: { node: StudioNode; name: string; end?: ReactNode }) {
  const { views, busy, actions } = useStudio();
  const lens = useLens();
  const view = views[node.id];
  const made = madeTakes(view);
  const chosen = made.find((t) => t.id === view?.chosen);
  const choosing = lens.task === PICK_TAKE;
  return (
    <div className="lens-actions">
      <div className="lens-actions-group" role="group" aria-label={`Takes of ${name}`}>
        {made.length > 1 && (
          <LensIconButton label="Choose a take" expanded={choosing} onClick={() => lens.setTask(choosing ? null : PICK_TAKE)}>
            <GalleryHorizontalEnd aria-hidden="true" />
          </LensIconButton>
        )}
        {chosen && (view?.locked
          ? (
            <LensIconButton label="Unlock" onClick={() => actions.take(node.id, chosen.id, "unlock")}>
              <LockOpen aria-hidden="true" />
            </LensIconButton>
          ) : (
            <LensIconButton label="Lock this take" onClick={() => actions.take(node.id, chosen.id, "lock")}>
              <Lock aria-hidden="true" />
            </LensIconButton>
          ))}
        {made.length > 0 && (
          <LensIconButton label="Another take" disabled={busy || !!view?.locked} onClick={() => actions.anotherTake(node.id)}>
            <Plus aria-hidden="true" />
          </LensIconButton>
        )}
      </div>
      {end}
      <LensTask id={PICK_TAKE} label={`Choose a take of ${name}`}>
        <div className="lens-task-takes">
          {made.slice(0, SHOWN_TAKES).map((t, i) => {
            const n = made.length - i;
            const isChosen = t.id === view?.chosen;
            return (
              <button key={t.id} type="button" aria-pressed={isChosen} aria-label={`Take ${n}${isChosen ? " (flows on)" : ""}`}
                disabled={isChosen || (view?.locked && !isChosen)}
                onClick={() => {
                  actions.take(node.id, t.id, "choose");
                  lens.setTask(null);
                }}
                className={`overflow-hidden rounded-sm border ${isChosen ? "border-accent" : "border-border-subtle"}`}>
                <TakeTile take={t} n={n} />
              </button>
            );
          })}
        </div>
        {made.length > SHOWN_TAKES && <p>{made.length - SHOWN_TAKES} older takes are in Made</p>}
      </LensTask>
    </div>
  );
}

/** A step's state as the lens says it: the run's own word, else readiness, else what is missing. */
function stateOf(show: NodeShow | null | undefined, entry: PaletteEntry | undefined, missing: number): string {
  if (show) return show.kind;
  if (!entry) return "missing";
  if (!entry.runnable) return "not-live";
  return missing ? "needs" : "ready";
}

/** At rest, a state that needs you is one dot in the corner (a tested model
 *  waiting for your go included). */
function attOf(state: string, news: boolean): "warn" | "error" | null {
  if (state === "failed") return "error";
  return news || state === "stale" || state === "parked" || state === "not-live" || state === "missing" ? "warn" : null;
}

/** One input on a step's rail: what is wired into it now (its thumbnail), or a dashed "needs". */
function PortIn({ node, port, n, missing }: { node: StudioNode; port: { port: string; media: Media; required: boolean }; n: number; missing: boolean }) {
  const { doc, views, palette } = useStudio();
  const edge = wires(doc).find((e) => e.to === node.id && e.port === port.port);
  const handle = handleEdges(doc).some((e) => e.to.node === node.id && e.to.port === port.port);
  const from = edge ? doc.nodes.find((x) => x.id === edge.from) : undefined;
  const src = useNodeMedium(from, from ? views[from.id] : undefined, palette);
  const wired = !!edge || handle;
  // the words port is the step's Prompt slot: typed in the step, or a Words node wired here
  const slot = port.media === "text";
  const said = slot ? "prompt" : word(port.media);
  const what = `${said}${n > 1 ? ` ${n}` : ""}`;
  return (
    <LensIn port={port.port} colour={colour(port.media)} big={wired || port.required} missing={missing}
      label={slot ? `Takes a prompt — type it in the step, or wire Words in${port.required ? "" : " (optional)"}`
        : `Takes ${word(port.media)}${port.required ? "" : " (optional)"}`}
      tag={missing ? (slot ? "needs a prompt" : `needs ${word(port.media)}`) : `${what}${port.required ? "" : " · optional"}`}
      thumb={wired ? <SourceThumb {...src} />
        : port.media === "text" && (node.text ?? "").trim() ? <SourceThumb item={null} words={node.text ?? ""} medium="words" /> : null} />
  );
}

/** The REFERENCE SLOT's port on the rail (S3, replaces the roles handle): where a part okuro
 *  read lands (anywhere on the step does too); with references, the first one's picture
 *  and how many. */
function RefsIn({ maker, name }: { maker: Maker; name: string }) {
  const first = maker.edges[0];
  const thing = first ? maker.things.get(first.from.node) : undefined;
  const item = useItem(thing?.thing?.asset?.id);
  const n = maker.edges.length;
  return (
    <LensIn port={ROLES} colour={`var(--${LINE_SLOT})`} big={n > 0}
      tag={n ? `${n === 1 ? partName(first!, thing) : `${n} references`}` : "references"}
      label={`References of ${name} — drop a part okuro read here`}
      thumb={item.data ? <img src={madeApi.thumbUrl(item.data, 256)} alt="" draggable={false} /> : <span className="type-label">{n}</span>} />
  );
}

/** Seconds in plain words: "84.7 s", "5.9 min". */
function secs(s: number): string {
  return s < 90 ? `${Math.round(s * 10) / 10} s` : `${Math.round((s / 60) * 10) / 10} min`;
}

const MAC = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);

/** GET /api/make as StudioTab reads it (the same cache entry): each Module's models, by name. */
function useAbilities() {
  return useQuery({ queryKey: ["make", "state"], queryFn: makeApi.state, staleTime: 30_000 }).data?.abilities;
}

/** A step's model BEFORE any run: the one pinned on it, else the one its plan ends with,
 *  else the one Make's own ladder would pick now (the model shelf's pick preview: no make,
 *  no words, nothing remembered); and whether it is in GPU memory now (its load costs
 *  nothing: the estimate's own load rule). */
function useStepModel(node: StudioNode, entry: PaletteEntry | undefined) {
  const { reports } = useStudio();
  const abilities = useAbilities();
  const models = abilities?.find((a) => a.id === node.module)?.models ?? [];
  const quality = node.quality ?? "quick";
  const planned = node.engine ?? reports[node.id]?.engine ?? null;
  const pick = useQuery({
    queryKey: ["studio", "pick", node.module, quality],
    queryFn: () => modelShelfApi.pick({ ability: node.module!, quality }),
    enabled: !!node.module && !planned && !!entry?.runnable && models.length > 1,
    staleTime: 60_000,
    retry: false,
  });
  const engine = planned ?? pick.data?.pick?.model ?? (models.length === 1 ? models[0]!.id : null);
  const name = engine
    ? modelName(abilities, node.module, engine) ?? (pick.data?.pick?.model === engine ? pick.data.pick?.name ?? null : null)
    : null;
  const warm = useQuery({
    queryKey: ["studio", "warm", node.module, quality, engine],
    queryFn: () => makeApi.estimateMany({ ability: node.module!, quality, engines: [engine!] }),
    enabled: !!node.module && !!engine && !!entry?.runnable,
    staleTime: 30_000,
    refetchInterval: 60_000,
    retry: false,
  });
  const load = warm.data?.per_model?.[0]?.load_s;
  return { models, engine, name, pinned: !!node.engine, warm: load === 0, estimate: entry ? abilities?.find((a) => a.id === node.module)?.estimates[quality] ?? null : null };
}

type StepModel = ReturnType<typeof useStepModel>;

/** The model chip: a warm dot (in GPU memory now; hollow: on disk), its name, and the picker. */
function ModelChip({ m, name, open, onToggle }: { m: StepModel; name: string; open: boolean; onToggle: () => void }) {
  // CO-PRESENCE: "which model does this step use?" points here
  const { ref: coModelRef } = useCopresenceTarget("ui:studio.step-model", "Model");
  if (!m.name) return null;
  return (
    <button ref={coModelRef} type="button" className={`lens-model ${GLASS} type-label`} aria-expanded={open}
      aria-label={`${name}: model ${m.name}${m.warm ? ", in GPU memory" : ""}${m.pinned ? ", pinned" : ""} — change`}
      onClick={onToggle}>
      <i className="lens-warm" data-cold={m.warm ? undefined : ""} aria-hidden="true" />
      <span>{m.name}</span>
      <ChevronDown aria-hidden="true" />
    </button>
  );
}

/** The step's chooser of models (LensTask id). */
const PICK_MODEL = "model";

/** The picker the chip opens, inside the step (a TASK, owner rule 5): every ready model of its Module, and "Let okuro pick". */
function ModelList({ node, m, onDone }: { node: StudioNode; m: StepModel; onDone: () => void }) {
  const { actions } = useStudio();
  const { ref: coModelsRef } = useCopresenceTarget("ui:studio.step-models", "Models");
  return (
    <div ref={coModelsRef} data-okuro-members="button" role="listbox" aria-label="Models" className="grid gap-1">
      {m.models.map((x) => (
        <button key={x.id} type="button" role="option" aria-selected={x.id === m.engine}
          className={`lens-chip type-label${x.id === m.engine ? " lens-chip-on" : ""}`}
          onClick={() => {
            actions.update(node.id, { engine: x.id, preview: null });
            onDone();
          }}>
          <span>{x.name}</span>
        </button>
      ))}
      {node.engine && (
        <button type="button" className="lens-chip type-label" onClick={() => {
          actions.update(node.id, { engine: null, preview: null });
          onDone();
        }}>
          <span>Let okuro pick</span>
        </button>
      )}
    </div>
  );
}

/** A step's takes, newest first: the one SHOWN can run ahead of the one that flows
 *  on (a flip previews at once and chooses it after a pause — one choice per pause,
 *  never one per take flipped past); a locked step keeps its take. */
function useTakes(node: StudioNode) {
  const { views, actions } = useStudio();
  const view = views[node.id];
  const made = madeTakes(view);
  const chosenAt = Math.max(0, made.findIndex((t) => t.id === view?.chosen));
  const [shown, setShown] = useState<string | null>(null);
  const [dir, setDir] = useState(0);
  const timer = useRef<number | null>(null);
  const at = shown ? made.findIndex((t) => t.id === shown) : -1;
  const index = at >= 0 ? at : chosenAt;
  useEffect(() => () => {
    if (timer.current) window.clearTimeout(timer.current);
  }, []);
  // the server chose another (a new take landed): show the one that flows on
  useEffect(() => {
    setShown(null);
  }, [view?.chosen]);
  const flip = (d: 1 | -1) => {
    if (made.length < 2 || view?.locked) return;
    // › goes to the next take made (newer), ‹ to the one before; round
    const next = (index - d + made.length) % made.length;
    const take = made[next]!;
    setDir(d);
    setShown(take.id);
    if (timer.current) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      if (take.id !== view?.chosen) actions.take(node.id, take.id, "choose");
    }, 500);
  };
  return { made, index, take: made[index] ?? null, n: made.length - index, count: made.length, dir, flip, locked: !!view?.locked };
}

type Takes = ReturnType<typeof useTakes>;

/** ‹ n / N ›: the takes, flipped by a click (a drag on a node always moves it). `rest`: the
 *  copy shown on hover of a closed step — okuro points at the one in the open lens. */
function TakesPill({ t, rest }: { t: Takes; rest?: boolean }) {
  const { ref: coTakesRef } = useCopresenceTarget("ui:studio.step-takes", "Takes");
  if (t.count < 2) return null;
  return (
    <span ref={rest ? undefined : coTakesRef} data-okuro-members="button" className={`lens-takes ${GLASS} type-label`} role="group" aria-label="Takes"
      aria-hidden={rest || undefined /* the hover copy: the keys and the open lens carry it for everyone else */}>
      <button type="button" aria-label="Previous take" disabled={t.locked} tabIndex={rest ? -1 : undefined} onClick={() => t.flip(-1)}>‹</button>
      <span aria-live={rest ? undefined : "polite"}>{t.n} / {t.count}</span>
      <button type="button" aria-label="Next take" disabled={t.locked} tabIndex={rest ? -1 : undefined} onClick={() => t.flip(1)}>›</button>
    </span>
  );
}

/** The note under the name: the step's state in plain words and its ONE action —
 *  the run's own word, a hold that waits for you, the readiness truth and its fix. */
function StepNote({ node, show, entry, missing, onMore }: {
  node: StudioNode; show: NodeShow | null | undefined; entry: PaletteEntry | undefined; missing: string[]; onMore: () => void;
}) {
  const { actions, views } = useStudio();
  const { ref: coNoteRef } = useCopresenceTarget("ui:studio.step-note", "What the step says");
  const view = views[node.id];
  const chosen = madeTakes(view).find((t) => t.id === view?.chosen);
  const holds = <><FactsHold node={node} /><IdentityHold node={node} /></>;
  if (show?.kind === "done") {
    return (
      <>
        <p className="sr-only" role="status" aria-live="polite" aria-label="Node state" data-state="done">{show.text}</p>
        {holds}
      </>
    );
  }
  // the ONE action of the state: its words, its icon and what it does
  const act: [string, ReactNode, () => void] | null = !show ? null
    : show.kind === "stale" ? ["Make again", <RotateCcw aria-hidden="true" />, () => actions.run(node.id)]
      : show.kind === "locked" && chosen ? ["Unlock", <LockOpen aria-hidden="true" />, () => actions.take(node.id, chosen.id, "unlock")]
        : show.kind === "failed" ? ["Why?", <CircleHelp aria-hidden="true" />, onMore]
          : show.kind === "parked" ? ["Review", <Eye aria-hidden="true" />, onMore]
            : null;
  const tone = show?.kind === "failed" ? "error" : show?.kind === "running" ? "success" : undefined;
  return (
    <div ref={coNoteRef} data-okuro-members="button" className={`lens-note ${GLASS} type-label`} data-tone={tone}>
      {show && <i aria-hidden="true" />}
      {show ? <RunLine show={show} entry={entry} /> : <RunLine show={null} entry={entry} />}
      {!show && missing.length > 0 && entry?.runnable && <span title={`Needs ${missing.join(" and ")}`}>Needs {missing.join(" and ")}</span>}
      {act && <LensIconButton label={act[0]} onClick={act[2]}>{act[1]}</LensIconButton>}
      {holds}
    </div>
  );
}

/** THE META LINE CHOOSES ITS FIELDS BY WIDTH (F2, 2026-11-22: "≈ 21.7 s Ctrl↵" was cut
 *  to "Ctrl…"): the time first; the key hint only while both fit — it drops whole
 *  (data-tight), before the time is ever shortened. Measured on the line's own row,
 *  so any node width, zoom or sheet chooses right. */
function useMetaFit(meta: RefObject<HTMLElement | null>, row: RefObject<HTMLElement | null>, key: unknown): void {
  const fit = useCallback(() => {
    const m = meta.current;
    if (!m) return;
    m.removeAttribute("data-tight");
    if (m.scrollWidth > m.clientWidth + 0.5) m.setAttribute("data-tight", "");
  }, [meta]);
  useLayoutEffect(fit, [fit, key]);
  useEffect(() => {
    const r = row.current;
    if (!r || typeof ResizeObserver === "undefined") return undefined;
    const ro = new ResizeObserver(fit);
    ro.observe(r);
    return () => ro.disconnect();
  }, [fit, row]);
}

/** The open lens of a step: name, model, takes; its state; More; words with their
 *  inputs as chips; one quality chip, the measured time, ⌘↵, and a round Make. */
function StepFace({ node, name, entry, maker, show, missing, ports, why, make, going, result, chosenCount, t, media, timed, onDraft, reads }: {
  node: StudioNode; name: string; entry: PaletteEntry | undefined; maker: Maker; show: NodeShow | null | undefined;
  missing: string[]; ports: PalettePort[]; why: string | null; make: () => void; going: boolean;
  /** the Prompt slot's words while they are typed (null: none being typed) */
  onDraft: (draft: string | null) => void;
  result: MadeItem | null; chosenCount: number; t: Takes;
  /** a clip's or a sound's element: its timeline sits above the words */
  media: React.RefObject<HTMLMediaElement | null>; timed: boolean;
  /** the words it made, when its medium is words: read in full in the open face */
  reads: MadeItem | null;
}) {
  const { busy, actions } = useStudio();
  const lens = useLens();
  const model = useStepModel(node, entry);
  const picking = lens.task === PICK_MODEL;
  const { ref: coQualityRef } = useCopresenceTarget("ui:studio.step-quality", "Quick or Best");
  const { ref: coMakeRef } = useCopresenceTarget("ui:studio.step-make", "Make");
  const { ref: coRemoveRef } = useCopresenceTarget("ui:studio.step-remove", "Remove this step");
  const quality = node.quality ?? "quick";
  const time = result?.wall_s ? secs(result.wall_s)
    : model.estimate ? `≈ ${secs(model.estimate.seconds)}` : null;
  const rowRef = useRef<HTMLDivElement>(null);
  const metaRef = useRef<HTMLSpanElement>(null);
  useMetaFit(metaRef, rowRef, time);
  return (
    <>
      <LensTop name={name}
        end={<TakesPill t={t} />}>
        {entry && <ModelChip m={model} name={name} open={picking}
          onToggle={() => lens.setTask(picking ? null : PICK_MODEL)} />}
      </LensTop>
      <LensTask id={PICK_MODEL} label={`Models of ${name}`}>
        <ModelList node={node} m={model} onDone={() => lens.setTask(null)} />
      </LensTask>
      <StepNote node={node} show={show} entry={entry} missing={missing} onMore={() => lens.setMore(true)} />
      {ports.length > 0 && <span className="lens-ghost ds-container-size" aria-hidden="true" />}
      {reads && lens.open && !lens.more && <OpenText item={reads} name={name} />}
      <LensMore name={name}>
        {/* what the step does, from what: on demand (owner rule 3 — "we can see what it is") */}
        {entry && <p>{capital(moduleWords(entry))}</p>}
        {!entry && <p>This Module is not on this computer now.</p>}
        {why && <p id={`why-${node.id}`} role="alert">{why}</p>}
        <MakerPlan node={node} m={maker} name={name} />
        {result && chosenCount > 1 && <p>First of {chosenCount} — the others are in Made</p>}
        <Takes node={node} name={name} end={(
          <LensIconButton ref={coRemoveRef} label={`Remove ${name}`} onClick={() => actions.remove(node.id)}>
            <Trash2 aria-hidden="true" />
          </LensIconButton>
        )} />
      </LensMore>
      <div className="lens-bottom">
        {timed && <Timeline media={media} name={name} />}
        <div className={`lens-words ${GLASS} type-small`}
          onFocus={(e) => {
            if ((e.target as HTMLElement).tagName === "TEXTAREA") lens.setEditing(true);
          }}
          onBlur={(e) => {
            if ((e.target as HTMLElement).tagName === "TEXTAREA") lens.setEditing(false);
          }}>
          {/* A STEP'S WORDS NEVER RUN PAST ITS FRAME (Prompt slot review 2026-11-22, defect 2: the
              "Use this picture as …?" options were cut at the bottom): the step grows to show
              them whole up to its room (the free area); past it they scroll here, the edge
              that holds more fading (studio-lens.css .lens-bottom) */}
          <ScrollBox className="lens-words-scroll" whole>
            <PromptSlot node={node} m={maker} name={name} onDraft={onDraft} />
            <ReferenceSlot node={node} m={maker} name={name} />
          </ScrollBox>
        </div>
        <div ref={rowRef} className="lens-row">
          <button ref={coQualityRef} type="button" className={`lens-quality lens-pill ${GLASS} type-label`}
            aria-label={`${name}: ${quality === "best" ? "Best" : "Quick"} — switch to ${quality === "best" ? "Quick" : "Best"}`}
            onClick={() => actions.setQuality(node.id, quality === "best" ? "quick" : "best")}>
            {quality === "best" ? "Best" : "Quick"}
            <ArrowLeftRight aria-hidden="true" />
          </button>
          <span ref={metaRef} className={`lens-meta lens-pill ${GLASS} type-label`} title={time ?? undefined}>
            {time && <span>{time}</span>}
            <kbd aria-label={MAC ? "Command Enter" : "Control Enter"}>{MAC ? "⌘↵" : "Ctrl↵"}</kbd>
          </span>
          <button ref={coMakeRef} type="button" className="lens-make ds-container-size" disabled={busy || !entry || !!why || missing.length > 0}
            onClick={make} aria-label={`Make ${name} (and what feeds it)`}
            aria-describedby={why ? `why-${node.id}` : undefined}>
            {going ? <Loader2 className="animate-spin" aria-hidden="true" /> : <Play aria-hidden="true" />}
          </button>
        </div>
      </div>
    </>
  );
}

/** A clip's or a sound's TIME, above the words: it follows the medium as it plays, and it is
 *  the one place to scrub — press or drag along it, or ←/→ on it (owner, 2026-11-22: a drag
 *  on the node moves the node; scrubbing moved here from a drag across the closed medium). */
function Timeline({ media, name }: { media: React.RefObject<HTMLMediaElement | null>; name: string }) {
  const bar = useRef<HTMLDivElement>(null);
  const { ref: coTimeRef } = useCopresenceTarget("ui:studio.lens-timeline", "Timeline");
  useEffect(() => {
    let raf = 0;
    const tick = () => {
      const m = media.current;
      if (m && m.duration && bar.current) {
        const pct = (100 * m.currentTime) / m.duration;
        bar.current.style.setProperty("--lens-tp", `${pct}%`);
        bar.current.setAttribute("aria-valuenow", String(Math.round(pct)));
      }
      raf = window.requestAnimationFrame(tick);
    };
    raf = window.requestAnimationFrame(tick);
    return () => window.cancelAnimationFrame(raf);
  }, [media]);
  /** Go to a fraction of the length (0–1). */
  const seek = (f: number) => {
    const m = media.current;
    if (!m || !m.duration || !Number.isFinite(m.duration)) return;
    m.currentTime = Math.max(0, Math.min(m.duration - 0.05, f * m.duration));
  };
  const at = (e: React.PointerEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    if (r.width) seek((e.clientX - r.left) / r.width);
  };
  return (
    <div ref={(el) => {
      bar.current = el;
      return coTimeRef(el);
    }} className="lens-timeline" role="slider" tabIndex={0} aria-label={`${name}: its time`}
      aria-valuemin={0} aria-valuemax={100} aria-valuenow={0}
      onPointerDown={(e) => {
        if (e.button !== 0) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        media.current?.pause();
        at(e);
      }}
      onPointerMove={(e) => {
        if (e.currentTarget.hasPointerCapture(e.pointerId)) at(e);
      }}
      onKeyDown={(e) => {
        const m = media.current;
        if (!m?.duration || (e.key !== "ArrowRight" && e.key !== "ArrowLeft")) return;
        e.preventDefault();
        e.stopPropagation();
        seek(m.currentTime / m.duration + (e.key === "ArrowRight" ? 0.05 : -0.05));
      }}>
      <i />
    </div>
  );
}

/** A STEP: one live Module — its medium (the take that flows on, or the one a flip
 *  shows), its recipe in the lens. */
function ModuleBody({ node }: { node: StudioNode }) {
  const { palette, doc, shows, views, busy, actions } = useStudio();
  const maker = useMaker(node);
  const why = maker.reason;
  const entry = palette.find((p) => p.module === node.module);
  const ports = portsOf(palette, node);
  const out = outputOf(palette, node);
  const view = views[node.id];
  const t = useTakes(node);
  const media = useRef<HTMLMediaElement | null>(null);
  const chosen = madeTakes(view).find((x) => x.id === view?.chosen);
  // the medium: the take shown (a flip runs ahead of the choice), else the one that flows on
  const shown = t.take ?? chosen ?? null;
  const result = useItem(shown?.asset_ids[0]);
  const show = shows[node.id];
  // never the id: a Module not on this computer says so (in More)
  const name = entry?.name ?? "A Module";
  const wiredPort = (port: string) => wires(doc).some((e) => e.to === node.id && e.port === port)
    || handleEdges(doc).some((e) => e.to.node === node.id && e.to.port === port);
  // THE PROMPT SLOT'S LIVE DRAFT (S3): the words being typed into it, before they are saved
  // on the step (on blur) — Make and "Needs a prompt" read them, so Make is on as soon as
  // words exist, and Make (a click, ⌘↵ in the slot) saves them first
  const [draft, setDraft] = useState<string | null>(null);
  const typedNow = draft ?? node.text ?? "";
  // a needed input with nothing in it: dashed on the rail (its words may be the step's own)
  const missingPorts = ports.filter((p) => p.required && !wiredPort(p.port) && !maker.edges.length
    && !(p.media === "text" && typedNow.trim()));
  const missing = new Set(missingPorts.map((p) => p.port));
  const state = stateOf(show, entry, missing.size);
  const medium = result.data ? mediumOf(result.data, out) : null;
  const frame = useFrame(result.data, medium);
  const timed = medium === "clip" || medium === "sound";
  const counts: Record<string, number> = {};
  const going = show?.kind === "running" || show?.kind === "waiting";
  const make = () => {
    if (busy || !entry || why || missing.size) return;
    // the draft is the step's words now: saved before the run is made from them
    if (draft !== null && draft !== (node.text ?? "")) actions.setText(node.id, draft);
    actions.run(node.id);
  };
  return (
    <Lens label={`${name} node`} name={name}
      medium={medium} ratio={frame.ratio} state={state}
      att={attOf(state, !show && !!entry?.runnable && !!entry.readiness.news)}
      hero={result.data && medium ? <Crossfade dir={t.dir} layer={{ key: result.data.id, node: <MediumView ref={media} item={result.data} medium={medium} onRatio={frame.onRatio} /> }} /> : null}
      placeholder={MEDIUM_ICON[mediumOfOutput(out) ?? "picture"]}
      making={going ? { pct: show?.kind === "running" ? show.pct ?? null : null, text: show?.text ?? "" } : null}
      takes={t.count > 1 ? <TakesPill t={t} rest /> : null}
      onFlip={t.count > 1 && !t.locked ? t.flip : null}
      onMake={make}
      rail={(
        <>
          <RefsIn maker={maker} name={name} />
          {ports.map((p) => {
            counts[p.media] = (counts[p.media] ?? 0) + 1;
            return <PortIn key={p.port} node={node} port={p} n={counts[p.media]!} missing={missing.has(p.port)} />;
          })}
        </>
      )}
      out={<OutPort media={out} why={entry ? "this step makes nothing a wire carries" : "this Module is not on this computer now"} />}
      face={(
        <StepFace node={node} name={name} entry={entry} maker={maker} show={show}
          missing={missingPorts.map((p) => (p.media === "text" ? "a prompt" : word(p.media)))} ports={ports} why={why} make={make} going={going}
          onDraft={setDraft}
          result={result.data ?? null} chosenCount={chosen?.asset_ids.length ?? 0} t={t} media={media} timed={timed}
          reads={medium === "words" ? result.data ?? null : null} />
      )}
    />
  );
}

/** A THING: what was dropped (a picture or words), read by okuro into handles. */
function ThingNode({ node }: { node: StudioNode }) {
  const item = useItem(node.thing?.asset?.id);
  const typed = !node.thing?.asset;
  const medium = typed ? "words" : item.data ? mediumOf(item.data, null) : null;
  const frame = useFrame(typed ? null : item.data, medium);
  return (
    <ThingBody node={node} shell={(p) => {
      const hero = typed
        ? p.medium
        : item.data && medium ? <MediumView item={item.data} medium={medium} onRatio={frame.onRatio} /> : null;
      return (
        <Lens label={p.label} name={p.title} medium={medium} ratio={frame.ratio} state="done" live={typed}
          hero={hero}
          placeholder={MEDIUM_ICON.picture}
          face={(
            <>
              <LensTop name={p.title} more={false} />
              <ScrollBox label={`What is in ${p.title}`} className={`lens-more lens-more-always lens-sheet ${GLASS} type-small`}>
                {/* what okuro does with it: only while there is no medium to see (owner rule 3) */}
                {!hero && p.sub && <p>{p.sub}</p>}
                {p.actions(<RemoveNode node={node} name={p.title} />)}
                {p.children}
              </ScrollBox>
            </>
          )}
        />
      );
    }} />
  );
}

/** One node of the studio canvas; `data.node` names it in the flow. */
export function StudioNodeView({ id }: NodeProps) {
  const { doc } = useStudio();
  const node = doc.nodes.find((n) => n.id === id);
  if (!node) return null;
  if (node.kind === "prompt") return <PromptBody node={node} />;
  if (node.kind === "input") return <InputBody node={node} />;
  if (node.kind === "thing") return <ThingNode node={node} />;
  return <ModuleBody node={node} />;
}
