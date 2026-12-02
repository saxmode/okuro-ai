// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · Make — the front door (wireframes 5.1 + 5.2). One big box;
//   ability chips Auto · Write · Draw · Film · Speak · Compose · + more, where
//   Auto shows its guess as the selected chip before anything runs; Quick /
//   Best; an estimate line from MEASURED speed only; Make. An ability that is
//   not set up answers with ONE inline card instead of an error. Requests show
//   their progress in place, the user can leave, and a notice arrives when a
//   piece is done. "Recently made" under the box. A picture, sound or video
//   dropped on the box (or added) is what See, Shape and Listen work from (p7).
//   Draw adds its picture choices (G1-G3): shape and how many pictures. A
//   finished run with 2 or 4 results opens them together in the lightbox
//   (compare-lightbox). MODEL CHIPS (owner decision 672cee4e) in the chip
//   row: every READY model of the chosen Module, any number on (own models
//   fold in as "yours"). None on = okuro picks (the line says which); one =
//   that model for this make (`engine`); two or more = "Make with N models",
//   which asks first (model-chips CompareConfirm) and makes one compare
//   group (`engines`, one seed); with sets, the run is rows × the models on.
//   Prompt Sets (P4): the box's words take chips (sets/prompt-field) — with
//   no sets it is today's Textarea and today's Make; with sets, the lists
//   drawer, the count bar from /api/prompt-sets/expand and the ask-first
//   card replace the Make button (every run asks first). With sets, a
//   Words · Canvas toggle in the chip row shows the same Prompt as a canvas
//   (P7, sets/set-canvas, loaded on first use); the words stay mounted under
//   it, and on a narrow screen the canvas only shows. PROMPT PERSISTENCE
//   (owner decision 2026-10-19 12:20): the box's Prompt — words or sets with
//   their draft lists, Module, quality, chips, canvas layout — is saved as
//   one stored Prompt per box session (lib/prompt-persist: created on first
//   content, then one PUT about 1 s after the last edit), and comes back on
//   reload (this device's current Prompt, else the most recent, else empty).
//   "Recent" in the chip row reopens one, starts a new one, names it.
//   LIST DELETE (owner 2026-10-19 14:06 "B: Prompts never block"): a set
//   whose list was deleted (read by id: 404 — sets/lists-query useSetLists;
//   an archived list still reads) says so on its chip and canvas node and
//   offers "pick another list" (the drawer, bound to that set) and "remove the
//   set"; the count bar says the sentence instead of a count and nothing is
//   expanded or run. A rebind keeps only the weights and exclusions the new
//   list holds and says in one line how many went (lib/prompt-sets prunedBy).
//   MODEL SHELF M4 (plan 4697741f; owner decisions 53352c1a, d4d2e134): the
//   KIND CHIP in the chip row — "kind: <set | guessed | unsure>" — opens the
//   Module's confirmed kinds (model-shelf KindPicker); the kind set goes as
//   the make's `kind`, nothing set = okuro guesses (the pick preview reads
//   the words about GUESS_AFTER_MS after the last keystroke, only while the
//   Module has confirmed kinds), and unsure never blocks a make. It is kept
//   with the box's Prompt (layout.make.kind). "Models" in the chip row opens
//   the MODEL DRAWER (model-shelf ModelDrawer): its "use only this one" and
//   ticks ARE the model chips; "Make with N models" asks first as they do.
//   RUNNING JOBS (owner requirement 26763ccf, ruling 76d9ad75): the bars at
//   the TOP of Make (running-jobs) — one per job across both job systems,
//   read from the server on every visit — replace the request list and a
//   run card's row list; the run card keeps "Run the rest" and "Open in Made".
//   OPEN IN MAKE (owner 2026-11-04): a Made result's "Open in Make" (?open=
//   <id>, or this page's own lightbox) fills the box from the ONE prefill
//   "More of this" reads — a new prompt session with the person's words to
//   edit, the model chip of the model that made it, its kind, settings and
//   count; its Recipe version (and levers) stay pinned while that model is the
//   one chip on (Run sends `from_asset`; the server pins), another model drops
//   the pin for good. Run is the normal submit.
//   PICTURE-IN (owner 2026-11-04, lib/picture-in): a chosen file ALWAYS goes
//   with the request. Once one is chosen the What row offers only the Modules
//   that take it, a row per thing they do with it (FileChoices: the server's
//   picture groups), and names the ones that can't; the model chips offer only
//   the models that take it and say how many can't; a Module that can't take
//   it says so and makes nothing; Auto + words that change a picture never
//   turns into See. A knob of the file's port shows with it (FileKnob: Draw's
//   strength). A list run never runs with a file chosen (it would not send it).
//   WRITER (owner 2026-11-08, ./prompt-assistant): the switch "Write prompts
//   locally" — inactive, with a link to Abilities, until a text model is
//   registered as the local prompt assistant.
// index: MakeTab | OpenedLine | FileChoices | FileKnob | MakeRow | PictureOptions | SetupCard | RunResults
// AGENT_HEADER_END -->
import { Suspense, lazy, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { Boxes, History, List, Loader2, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Segmented } from "@/components/ui/segmented";
import { SectionLabel } from "@/components/ui/section-label";
import { toast } from "@/components/ui/toast";
import { errorParts, toastError } from "@/lib/error-toast";
import { ApiError } from "@/lib/api";
import { retryOnce } from "@/lib/lazy-with-retry";
import { useIsMobile } from "@/hooks/use-is-mobile";
import {
  madeApi,
  makeApi,
  promptSetsApi,
  type MadeItem,
  type AbilityId,
  type MakeAbility,
  type UserParam,
  type MakeInput,
  type MakeJob,
  type MorePrefill,
  type NotReadyDetail,
  type DrawOptions,
  type PictureShape,
  type PromptListBody,
  type PromptModel,
  type ProposeBody,
  type RunOptions,
  type SavedPrompt,
  type StoredPrompt,
  PICTURE_COUNTS,
} from "@/lib/make-api";
import {
  estimateLine, guessWithInput, listDeletedLine, prunedLine, resultNouns, setupLine,
} from "@/lib/make-words";
import { activeModels, chipModels, toggled } from "@/lib/model-chips";
import {
  NOUN as FILE_NOUN, cantLine, knowsFiles, mediumOf, modelsCantLine, modelsFor, moduleRows, noModelLine, picksAmongLine,
  portKnobs, refusedLine, takesFile, type Medium, type ModuleRow,
} from "@/lib/picture-in";
import { guessWords, sendableKind } from "@/lib/model-shelf";
import { newPickSeed, prunedBy, readingOf, setOrder } from "@/lib/prompt-sets";
import {
  NEW_PROMPT, PromptSaver, RECENT_SHOWN, boxOf, boxPrompt, expandShape, hasContent, readCurrent, restorePrompt,
  writeCurrent, type BoxFields,
} from "@/lib/prompt-persist";
import { CompareConfirm, ModelChips, PicksLine, useShelfPick } from "./model-chips";
import { KindChip, KindPicker, ModelDrawer } from "./model-shelf";
import { useModuleKinds } from "./shelf-hooks";
import { RecentPrompts } from "./recent-prompts";
import { PromptField, fieldLists, type PromptFieldHandle, type SetsState } from "./sets/prompt-field";
import { ListDrawer } from "./sets/list-drawer";
import { useLists, useSetLists } from "./sets/lists-query";
import { CountBar, FirstRows } from "./sets/count-bar";
import { RunConfirm, RunLine, useRunFlow } from "./sets/run-confirm";
import { ResearchChip, researchChoice, useResearchPick } from "./research-chip";
import { PromptWriterSwitch } from "./prompt-assistant";
import { RunningJobs } from "./running-jobs";
import type { SetCanvasHandle } from "./sets/set-canvas";
import {
  AddSource, InputChip, MadePicker, isAcceptable, uploadInput, useDropInput,
} from "./make-input";
import { madeToInput } from "@/lib/made-input";
import { addAgainAbility, setUpAbility } from "@/lib/setup-and-make";
import { trackMakeJob } from "./make-watch";
import { mergeOffer, useSetupLookup } from "./setup-lookup";
import { ReadinessNews, ReadinessNote } from "./readiness";
import { MakeChainLine } from "./make-chain";
import { readinessOf } from "@/lib/readiness";
import { MadeThumb } from "./made-thumb";
import { dragData } from "./made-folders";
import { BestForCard, Thumbs, bestForQuestion } from "./better";
import { CompareLightbox, LightboxCell } from "./compare-lightbox";
import { ItemCard } from "./made-tab";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { ProduceDock } from "./produce-dock";
import { MakeCamera } from "./camera/make-camera";
import { NO_CAMERA, cameraMediumOf, cameraValueOf, toMoveRequest, toShotRequest, type CameraValue } from "./camera/camera-state";

/** The canvas view of the Prompt (P7): its own chunk — the shared canvas
 *  and its library load the first time someone switches to it. */
const SetCanvas = lazy(retryOnce(() => import("./sets/set-canvas").then((m) => ({ default: m.SetCanvas }))));

/** The chips as drawn: Auto first, then the main row, then "+ more". These
 *  are the SEED rows — the page lists what the `modules` table says
 *  (placement + position, via /api/make/state); the seed only stands in
 *  until that read arrives. */
const SEED_MAIN: readonly AbilityId[] = ["write", "draw", "film", "speak", "compose"];
const SEED_MORE: readonly AbilityId[] = ["see", "listen", "shape"];
const NAME: Record<string, string> = {
  write: "Write", see: "See", draw: "Draw", film: "Film", speak: "Speak",
  listen: "Listen", compose: "Compose", shape: "Shape",
};

/** Make's chip rows from the Module list: placement main / more, by position. */
function chipRows(list?: MakeAbility[]): { main: AbilityId[]; more: AbilityId[] } {
  if (!list || !list.some((a) => a.placement)) return { main: [...SEED_MAIN], more: [...SEED_MORE] };
  const by = (p: "main" | "more") =>
    list.filter((a) => a.placement === p)
      .sort((a, b) => (a.position ?? 0) - (b.position ?? 0))
      .map((a) => a.id);
  return { main: by("main"), more: by("more") };
}

/** A data-only Module's own knobs (choice / short range), quality aside —
 *  pictures and sounds come from the box (drop or add). A range the Module's
 *  models widened past ten whole numbers (Film's seconds, up to 18) is shown
 *  in the round steps the server offers (`format_bounds.<knob>.offers`). */
function moduleKnobs(a?: MakeAbility): [string, UserParam][] {
  if (!a || a.seed !== false) return [];
  return Object.entries(a.user_params ?? {})
    .map(([k, p]): [string, UserParam] => {
      const offers = a.format_bounds?.[k]?.offers;
      return [k, p.kind === "range" && (offers?.length ?? 0) > 1 ? { ...p, offers } : p];
    })
    .filter(([k, p]) =>
      k !== "quality" && !p.port && (p.kind === "choice" && (p.values?.length ?? 0) > 1
        || p.kind === "range" && !!p.range
          && (p.range[1] - p.range[0] <= 10 || (p.offers?.length ?? 0) > 1)));
}

function knobValues(p: UserParam): (number | string)[] {
  if (p.kind === "choice") return p.values ?? [];
  if (p.offers?.length) return p.offers;
  const [lo, hi] = p.range ?? [0, 0];
  return Array.from({ length: hi - lo + 1 }, (_, i) => lo + i);
}

type Choice = "auto" | AbilityId;

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

const ALL: readonly AbilityId[] = [...SEED_MAIN, ...SEED_MORE];

/** The kind chip asks okuro to guess the kind this long after the last
 *  keystroke (each guess is one language-model call on the server, kept for
 *  the make that follows). */
const GUESS_AFTER_MS = 1200;

/** "Recent prompts": the server's list (the same on every device). */
const RECENT_KEY = ["prompt-sets", "recent"] as const;

export function MakeTab({
  onOpenMade,
  onOpenAbilities,
}: {
  /** Made; `group` = a Prompt Set run's group there (P5), `compare` = a
   *  several-model make's group there (model chips) */
  onOpenMade: (to?: { group?: string; compare?: string }) => void;
  onOpenAbilities?: () => void;
}) {
  const qc = useQueryClient();
  // CO-PRESENCE: what the user decides on Make — okuro's guide points at each, never presses Make.
  const { ref: coWhatRef } = useCopresenceTarget("ui:produce.what", "What to make");
  const { ref: coQualityRef } = useCopresenceTarget("ui:produce.quality", "Quick or best");
  const { ref: coMakeRef } = useCopresenceTarget("ui:produce.make", "Make");
  // Make's Dock (element mode): the bar, and an item's functions while it is at one
  const { ref: coDockRef } = useCopresenceTarget("ui:produce.make-dock", "Make tools");
  const { ref: coActionsRef } = useCopresenceTarget("ui:produce.make-actions", "An item's functions in Make");
  // A data-only Module's knobs (R7): name -> the value picked.
  const [knobs, setKnobs] = useState<Record<string, number | string>>({});
  const [params, setParams] = useSearchParams();
  const asked = params.get("ability") as AbilityId | null;
  // "Use in Make" on a Made result opens Make with it as the input (?use=<id>)
  const useId = params.get("use");
  const [words, setWords] = useState("");
  // The words as the PERSON last typed them in this box. The research chip may ask the writer
  // (POST) only for those; words the box restored (a stored Prompt on load, Open in Make) are
  // only read (GET) — opening Produce never asks the writer or stores a row (class A11).
  const [typedWords, setTypedWords] = useState<string | null>(null);
  // An ability's own "Make a picture" opens Make with that ability chosen.
  const [choice, setChoice] = useState<Choice>(asked && ALL.includes(asked) ? asked : "auto");
  const [quality, setQuality] = useState<"quick" | "best">("quick");
  // Draw's picture choices: shape and pictures per run.
  const [shape, setShape] = useState<PictureShape>("square");
  // camera v1: what the person set (nothing = no camera, a request as before)
  const [cameraValue, setCameraValue] = useState<CameraValue>(NO_CAMERA);
  const [count, setCount] = useState<number>(1);
  // how many results of any other kind that offers counts (Film's clips …)
  const [results, setResults] = useState<number>(1);
  // Model chips: per Module, the chips that are on (none = okuro picks).
  const [chipsOn, setChipsOn] = useState<Record<string, string[]>>({});
  // "Make with N models" asked first for exactly this request (its key)
  const [askedMany, setAskedMany] = useState<string | null>(null);
  // Model shelf M4: per Module, the kind set on the kind chip (absent = okuro guesses)
  const [kindOn, setKindOn] = useState<Record<string, string>>({});
  const [kindOpen, setKindOpen] = useState(false);
  // the model drawer ("Models" in the chip row), and its kinds editor opened at once
  const [modelsOpen, setModelsOpen] = useState(false);
  const [editKinds, setEditKinds] = useState(false);
  const [showMore, setShowMore] = useState(false);
  const [card, setCard] = useState<NotReadyDetail | null>(null);
  const [busy, setBusy] = useState(false);
  const [setupMsg, setSetupMsg] = useState<string | null>(null);
  // A dropped picture / sound / video (p7): what See, Shape and Listen use.
  const [input, setInput] = useState<MakeInput | null>(null);
  const [uploading, setUploading] = useState(false);
  // Prompt Sets (P4): the words with sets, while they have any (null = today's words).
  const [sets, setSets] = useState<SetsState | null>(null);
  // the lists drawer: null = open while there are sets, else as the person left it
  const [listsOpen, setListsOpen] = useState<boolean | null>(null);
  // "pick another list" for a set whose list was deleted: the drawer binds to it
  const [pickFor, setPickFor] = useState<string | null>(null);
  // after a rebind: how many weights / exclusions did not match the new list
  const [rebound, setRebound] = useState<string | null>(null);
  const field = useRef<PromptFieldHandle | null>(null);
  // P7: the same Prompt as words or as a canvas; the canvas only while there are sets
  const [shown, setShown] = useState<"words" | "canvas">("words");
  const canvas = useRef<SetCanvasHandle | null>(null);
  // Prompt persistence: the box's stored Prompt (also this device's current
  // one), its name, the "Recent" panel, and the line a failed save writes.
  const [promptId, setPromptId] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [promptsOpen, setPromptsOpen] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  // the box opened its stored Prompt (or found none): saving may start
  const [restored, setRestored] = useState(false);
  // an edit made before the stored Prompt arrived wins over it
  const touched = useRef(false);
  // A Prompt the box OPENED is taken as saved in the box's own reading at the first render that
  // has read everything (`ready`): what the box fills in on open is not an edit, so opening
  // Produce never PUTs the stored Prompt back (class A11). The person's edit before then clears it.
  const adoptOpened = useRef(false);
  // The Prompt the box OPENED, by id, and what expand reads of it: while the box still shows exactly
  // that, its count is the stored Prompt's, read by a GET (class A11, todo 2f4e02df). An edit to the
  // words, sets or lists makes the shapes differ: the box then POSTs what it shows.
  const openedExpand = useRef<{ id: string; shape: string } | null>(null);
  // each open re-runs the save effect, so the adoption happens even when the box looks the same
  const [opens, setOpens] = useState(0);
  // a words-only Prompt's pick seed (a Prompt with sets keeps its own)
  const [wordsSeed, setWordsSeed] = useState(newPickSeed);
  // one saver for the page's life (its callbacks only set state)
  const [saver] = useState(() => new PromptSaver(
    { create: promptSetsApi.create, replace: promptSetsApi.replace },
    {
      saved: (rec, mine) => {
        if (mine) {
          setPromptId(rec.id);
          writeCurrent(rec.id);
          setSaveError(null);
        }
        void qc.invalidateQueries({ queryKey: RECENT_KEY });
      },
      failed: (message) => setSaveError(`Not saved: ${message}`),
    },
  ));
  const narrow = useIsMobile();
  const canvasShown = !!sets && shown === "canvas";
  const showLists = listsOpen ?? !!sets;
  const listsQ = useLists(showLists || !!sets);
  const library = useMemo(() => listsQ.data?.lists ?? [], [listsQ.data]);
  // the lists the sets read: the library, an archived one read by its id, and
  // the ids that answered 404 — deleted (owner 2026-10-19 "B: Prompts never block")
  const named = useMemo(
    () => (sets ? sets.prompt.sets.map((s) => s.list).filter((id) => !sets.drafts[id]) : []),
    [sets],
  );
  const setLists = useSetLists(named, library, !!sets && listsQ.isFetched);
  const known = setLists.lists;
  const gone = setLists.gone;

  async function takeFile(f: File) {
    if (!isAcceptable(f)) {
      toast.error("Make takes a picture, a sound or a video file");
      return;
    }
    setUploading(true);
    try {
      setInput(await uploadInput(f));
      setCard(null);
    } catch (e) {
      toastError("Could not add this file", e);
    } finally {
      setUploading(false);
    }
  }
  /** One of the user's own results as the input (owner 2026-10-31: "choose
   *  sources from Made"): picked, dragged onto the box, or "Use in Make". */
  function takeMade(it: MadeItem) {
    const taken = madeToInput(it);
    if (!taken) {
      toast.error("Make starts from a picture, a clip, a voice or music");
      return;
    }
    setInput(taken);
    setCard(null);
    setPicking(false);
  }
  async function takeMadeId(id: string) {
    try {
      takeMade(await madeApi.get(id));
    } catch (e) {
      toastError("Could not use this one", e);
    }
  }
  // a file from the computer, or a Made tile, dropped anywhere on the box
  const drop = useDropInput({ onFile: (f) => void takeFile(f), onMade: (id) => void takeMadeId(id) });
  // "From Made": the picker of the user's results, under the chip row
  const [picking, setPicking] = useState(false);
  // "Use in Make" (?use=<id>): the result is read once and becomes the input;
  // then the address forgets it (a reload does not attach it again)
  const useQ = useQuery({
    queryKey: ["made", "item", useId], queryFn: () => madeApi.get(useId!),
    enabled: !!useId, retry: false,
  });
  const [usedId, setUsedId] = useState<string | null>(null);
  if (useId && usedId !== useId && (useQ.data || useQ.isError)) {
    setUsedId(useId);
    const taken = useQ.data ? madeToInput(useQ.data) : null;
    if (taken) {
      setInput(taken);
      setCard(null);
    }
  }
  useEffect(() => {
    if (!useId || usedId !== useId) return;
    if (useQ.isError) toastError("Could not use this one", useQ.error);
    setParams((p) => {
      const next = new URLSearchParams(p);
      next.delete("use");
      return next;
    }, { replace: true });
  }, [useId, usedId, useQ.isError, useQ.error, setParams]);

  // "Open in Make" on a Made result (owner 2026-11-04; ?open=<id>, or the
  // lightbox on this page): the box is filled from the ONE prefill "More of
  // this" reads — the person's words to edit, the same model and Recipe
  // version (pinned), settings, levers, kind and count. Run is a new request.
  const [opened, setOpened] = useState<OpenedFrom | null>(null);
  const openId = params.get("open");
  const openedParam = useRef<string | null>(null);
  useEffect(() => {
    if (!openId || openedParam.current === openId) return;
    openedParam.current = openId;
    void openInMake(openId);
    setParams((p) => {
      const next = new URLSearchParams(p);
      next.delete("open");
      return next;
    }, { replace: true });
    // once per id in the address
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openId]);

  const stateQ = useQuery({
    queryKey: ["make", "state"],
    queryFn: makeApi.state,
    refetchInterval: (q) =>
      (q.state.data?.jobs ?? []).some((j) => j.state === "waiting" || j.state === "running")
        ? 2500
        : false,
  });
  // A click on a recently made one opens it in the lightbox, over Make
  // (owner rule 0299d57f), with ←/→ through the strip.
  const [recentOpen, setRecentOpen] = useState<string | null>(null);
  const recentQ = useQuery({
    queryKey: ["made", "recent"],
    queryFn: () => madeApi.list({ filter: "all", limit: 6 }),
  });

  // "What is best for logos?" is a question, not something to make (flow 5).
  const [asking, setAsking] = useState<string | null>(null);
  const isQuestion = !sets && bestForQuestion(words);
  const lists = useMemo(() => fieldLists(known, sets?.drafts ?? {}), [known, sets?.drafts]);
  // sets whose list was deleted, in the order of the words: nothing runs until fixed
  const lost = useMemo(() => (sets ? setOrder(sets.prompt).filter((s) => gone.has(s.list)) : []), [sets, gone]);
  const lostLine = lost.length ? listDeletedLine(lost.map((s) => s.name)) : null;
  const pickingSet = pickFor ? lost.find((s) => s.id === pickFor) ?? null : null;
  const abilities = useMemo(() => {
    const m = new Map<AbilityId, MakeAbility>();
    for (const a of stateQ.data?.abilities ?? []) m.set(a.id, a);
    return m;
  }, [stateQ.data]);
  // PICTURE-IN (owner 2026-11-04): a chosen file is what the request starts
  // from — the Modules and models that take it are offered, grouped by what
  // they do with it; the ones that can't are named, never silently skipped
  const medium = mediumOf(input);
  const fileRows = useMemo(
    () => (medium && (stateQ.data?.abilities ?? []).some(knowsFiles)
      ? moduleRows(stateQ.data?.abilities ?? [], stateQ.data?.picture_groups ?? [], medium)
      : null),
    [medium, stateQ.data],
  );
  // Auto + a picture + words that change it: the first Module that alters a
  // picture with a model that can (never See in its place)
  const alterId = fileRows?.rows.find((r) => r.id === "alter")?.modules.find((m) => !m.disabled)?.id ?? null;
  // with sets, Auto guesses from the words as one sentence (each set as its first item)
  const reading = sets ? readingOf(sets.prompt, (id) => lists[id]?.items) : words;
  const guess = guessWithInput(reading, input?.kind ?? null, alterId);
  const effective: Choice = choice === "auto" ? (guess ?? "auto") : choice;
  // The row as drawn: Auto · Write · Draw · Film · Speak · Compose · + more.
  // An ability behind "+ more" that is chosen or guessed (a dropped picture ->
  // See) takes the "+ more" slot as the selected chip; "+ more" stays right
  // after it for the other two. Only a click on "+ more" shows all three.
  const { main: MAIN, more: MORE } = useMemo(() => chipRows(stateQ.data?.abilities), [stateQ.data]);
  const moreShown: readonly AbilityId[] = showMore
    ? MORE
    : effective !== "auto" && MORE.includes(effective) ? [effective] : [];

  const current = effective === "auto" ? undefined : abilities.get(effective);
  // Model chips: the Module's READY models; with a file, only the ones that
  // take it (the others are not offered, and the row says so)
  const allModels = useMemo(() => chipModels(current), [current]);
  const { able: models, unable } = useMemo(() => modelsFor(allModels, medium), [allModels, medium]);
  // the chosen Module can't take the file: said, and nothing is made
  const fileRefused = !!medium && !!current && !takesFile(current, medium);
  // it takes the file, but none of its Ready models can yet
  const noFileModel = !!medium && !fileRefused && allModels.length > 0 && models.length === 0;
  // "+ add a starting picture": a Module whose picture port is optional (Film,
  // Draw's picture-to-picture) with a model that can start from one — Film
  // keeps its own engine test for the model Quick / Best runs
  const optionalPicture = !!current?.ports?.image && !current.ports.image.required
    && (current.takes ?? []).includes("image");
  const canStartFromPicture = effective === "film"
    ? !!current?.starts_from_picture?.[quality]
    : optionalPicture && modelsFor(allModels, "image").able.length > 0;
  const ownKnobs = moduleKnobs(current);
  const knobSettings: Record<string, number | string> = Object.fromEntries(
    ownKnobs.map(([k, p]) => [k, knobs[k] ?? p.default ?? knobValues(p)[0] ?? ""]));
  // A Lists run carries the Module's knobs too, but not a count (the run's rows are its count) and
  // not the engine or quality (the run keeps its own): the server refuses those three by name.
  const listKnobs = ownKnobs.filter(([k]) => !LIST_OWN.has(k));
  // Counts for every kind (owner 2026-11-03): a Module that offers counts and
  // shows no count of its own (Draw: Pictures; a data Module's own knob)
  const resultCounts = current?.counts ?? [];
  const offersCount = !!current?.runnable && resultCounts.length > 1
    && !(effective === "draw" && !current?.cloud) && !ownKnobs.some(([k]) => k === "count");
  const howMany = offersCount && resultCounts.includes(results) ? results : 1;
  // a chosen file ALWAYS goes with the request (picture-in): a Module or model
  // that can't take it is refused — here, and by the server with the same reason
  const usedInput = input;
  const missingFile = !!current?.needs && !(input && input.kind === current.needs);
  // a file the chosen Module or its models can't take: nothing is made
  const fileBlocked = fileRefused || noFileModel;
  // The cloud picture route makes one picture at its own size: no choices.
  const drawing = effective === "draw" && !!current?.runnable && !current?.cloud;
  // the chips that are on make the request (only ones that take the file)
  const on = useMemo(() => activeModels(models, chipsOn[effective] ?? []), [models, chipsOn, effective]);
  const onIds = useMemo(() => on.map((m) => m.id), [on]);
  const onNames = useMemo(() => on.map((m) => m.name), [on]);
  const pinned = on.length === 1 ? on[0]!.id : "";
  const many = on.length > 1;
  // the camera is for a picture (Draw) or a clip (Film); what it makes is sent only while set
  const cameraMedium = cameraMediumOf(current);
  const cameraRequest = cameraMedium === "image" ? toShotRequest(cameraValue.draft)
    : cameraMedium === "video" ? toMoveRequest(cameraValue.move) : null;
  const withCamera = cameraRequest ? { camera: cameraRequest } : {};
  // Open in Make: the item's Recipe version stays pinned through every edit
  // while its model is the one model on; another model (or none) drops it
  const pinHolds = !!opened && !opened.dropped && !sets && effective === opened.ability
    && !!opened.model && pinned === opened.model;
  useEffect(() => {
    if (opened && !opened.dropped && stateQ.data && !pinHolds) setOpened({ ...opened, dropped: true });
  }, [opened, pinHolds, stateQ.data]);
  const fromItem = pinHolds && opened
    ? { from_asset: opened.from, ...(Object.keys(opened.levers).length ? { lever_values: opened.levers } : {}) }
    : {};
  // Model shelf M4 — the kind chip: the kind set (only one of the Module's
  // CONFIRMED kinds is sent), else okuro's guess from the words, else unsure.
  // A Prompt Set run takes no kind, so the chip is the words' alone.
  const kindsQ = useModuleKinds(current?.id, !!current?.runnable && !sets);
  const chosenKind = current ? sendableKind(kindsQ.data, kindOn[current.id]) : null;
  const dGuess = useDebounced(words, GUESS_AFTER_MS);
  const pickWords = sets ? "" : guessWords(kindsQ.data, chosenKind, dGuess);
  // the kind guess may be ASKED (POST) only for words the person typed; restored words are read (class A11)
  const typedPick = !!pickWords && typedWords !== null && typedWords.trim() === pickWords;
  const guessQ = useShelfPick({
    ability: current?.id ?? "", quality, words: pickWords, typed: typedPick, enabled: !!current && !!pickWords,
  });
  const guessed = pickWords && guessQ.data?.pick.kind_by === "guess" ? guessQ.data.pick.kind_name : null;
  const withKind = chosenKind ? { kind: chosenKind.id } : {};
  // Research before writing (owner 2026-11-03): the chip of these words — the
  // terms okuro looks up first, stored or new (a list run's card has its own)
  const research = useResearchPick();
  const dResearch = useDebounced(words.trim(), GUESS_AFTER_MS);
  const typedResearch = typedWords !== null && typedWords.trim() === dResearch;
  const researchQ = useQuery({
    queryKey: ["make", "research", dResearch, typedResearch ? "ask" : "read"],
    queryFn: async () => {
      const view = typedResearch ? await makeApi.research(dResearch) : await makeApi.researchStored(dResearch);
      // a server without research answers no terms: no chip
      return { words: dResearch, view: { ...view, terms: Array.isArray(view?.terms) ? view.terms : [] } };
    },
    enabled: !!current?.runnable && !sets && dResearch.length > 2,
    staleTime: 60_000,
    retry: false,
  });
  // the chip's choice goes with the request only while it is of THESE words
  const chipView = researchQ.data && researchQ.data.words === words.trim() ? researchQ.data.view : null;
  const withResearch = chipView?.terms.length ? { research: researchChoice(chipView, research.pick) } : {};
  const draw = drawing ? { shape, count, ...(pinned ? { engine: pinned } : {}) } : pinned ? { engine: pinned } : {};

  // Speak and Write take longer the more words there are, so their estimate
  // is asked with the words (debounced). Measured, or absent.
  const dWords = useDebounced(words, 500);
  const wordy = effective === "speak" || effective === "write";
  const estQ = useQuery({
    queryKey: ["make", "estimate", effective, quality, wordy ? dWords : "", usedInput?.id ?? "",
      drawing ? `${shape}:${count}:${pinned}` : `${pinned}:${howMany}`],
    queryFn: () =>
      makeApi.estimate({
        ability: effective as AbilityId, quality, words: wordy ? dWords : undefined,
        input: usedInput?.id, ...draw, ...(!drawing && howMany > 1 ? { count: howMany } : {}),
      }),
    // several models: the ask-first card asks for each one's time instead
    enabled: effective !== "auto" && !!current?.runnable && !missingFile && !fileBlocked
      && (!wordy || !!dWords.trim()) && !many,
  });
  // The page's own estimate is for ONE square picture by okuro's pick; for
  // another shape, count or model only the asked estimate can answer (a
  // 4-picture portrait has no measurement yet: nothing, not the 1-picture time).
  const askedDefault = !pinned && !many && howMany === 1
    && (!drawing || (shape === "square" && count === 1));
  const estimate =
    estQ.data?.seconds != null
      ? { seconds: estQ.data.seconds, basis: (estQ.data.basis ?? "test") as "test" | "past" }
      : askedDefault ? current?.estimates?.[quality] ?? null : null;
  const startSeconds = estQ.data
    ? estQ.data.start_seconds
    : current?.starts?.[quality]?.seconds ?? null;

  const chipOptions = [
    { label: "Auto", value: "auto" as Choice },
    ...MAIN.map((id) => ({ label: abilities.get(id)?.name ?? NAME[id] ?? id, value: id as Choice })),
    ...moreShown.map((id) => ({ label: abilities.get(id)?.name ?? NAME[id] ?? id, value: id as Choice })),
  ];

  // Prompt Sets: the Prompt a run would send (the chosen Module and quality),
  // its exact count from the server, and the ask-first flow keyed by it.
  const runModule = effective !== "auto" ? effective : null;
  const declares = !!current?.user_params?.quality?.values?.includes(quality);
  // model chips: every row runs on each chip that is on (rows × models); none = okuro picks
  const runPrompt: PromptModel | null = sets
    ? {
        ...sets.prompt, module: runModule, quality: runModule && declares ? quality : null,
        ...(onIds.length ? { engines: onIds } : {}),
      }
    : null;
  const runLists: PromptListBody[] = useMemo(() => (sets ? Object.values(sets.drafts) : []), [sets]);
  // Where the canvas's nodes sit is view state and the name is a label: the
  // server's proposal ignores both (propose.digest), so moving a node or
  // renaming the Prompt neither re-counts nor hides a proposal.
  // What a single Make sends beside its words reaches EVERY row of a run: the camera, the picture's
  // shape and the Module's own knobs. Only what differs from the Module's own default goes (the server
  // drops a default anyway), so a run with nothing changed asks exactly what it always asked.
  // The chosen file (a Made result or a dropped one) is what EVERY row starts from (owner 2026-11-17:
  // "Lists need to work in edit mode"): sent as the run's input under its port's name, as a single
  // Make sends it in its settings; a knob of that picture (Draw's strength) goes with it.
  const runInput: Record<string, string> | null = usedInput
    ? { [usedInput.kind === "picture" ? "image" : "audio"]: usedInput.id } : null;
  const shapeDefault = String(current?.user_params?.shape?.default ?? "square");
  const runSettings: Record<string, number | string> = {
    ...(drawing && shape !== shapeDefault ? { shape } : {}),
    ...Object.fromEntries([...listKnobs, ...portKnobs(current, runInput ?? {})].flatMap(([k, p]) =>
      knobs[k] !== undefined && knobs[k] !== p.default ? [[k, knobs[k]!]] : [])),
  };
  const runOptions: RunOptions | null = cameraRequest || Object.keys(runSettings).length || runInput
    ? { ...(cameraRequest ? { camera: cameraRequest } : {}),
        ...(Object.keys(runSettings).length ? { settings: runSettings } : {}),
        ...(runInput ? { input: runInput } : {}) }
    : null;
  // The options are part of the question a run asks (one changed after the card appeared hides it,
  // as words do); a run without any keeps the key it always had.
  const runKey = sets && runPrompt
    ? JSON.stringify([{ ...runPrompt, layout: {}, name: "" }, runLists, ...(runOptions ? [runOptions] : [])])
    : "";
  const flow = useRunFlow(runKey);
  const dRun = useDebounced(runKey, 300);
  const expandQ = useQuery({
    queryKey: ["prompt-sets", "expand", dRun],
    queryFn: () => {
      const [p, l] = JSON.parse(dRun) as [PromptModel, PromptListBody[]];
      // the opened Prompt, unchanged: its stored rows (GET); anything else: what the box shows (POST)
      const opened = openedExpand.current;
      return opened && expandShape(p, l) === opened.shape
        ? promptSetsApi.expandStored(opened.id) : promptSetsApi.expand(p, l);
    },
    // a deleted list: the server would refuse; the count bar says why instead
    // (and while a list is still being looked up by its id, nothing is asked).
    // Only the box's CURRENT key is asked: the gates above are live, the key is debounced, so a
    // gate that opens (a lost list re-picked) would otherwise ask the pre-edit key once — the
    // opened Prompt's shape, read as its stored rows by a GET (class A11). Meanwhile the last
    // count stays (keepPreviousData).
    enabled: !!sets && !!dRun && dRun === runKey && !lostLine && !setLists.pending,
    placeholderData: keepPreviousData,
    retry: false,
  });
  const noun = resultNouns(current?.output);
  // the quality a run uses: the chosen one, else the Module's default (propose._module)
  const qualitySpec = current?.user_params?.quality;
  const runQuality = runPrompt?.quality ?? String(qualitySpec?.default ?? qualitySpec?.values?.[0] ?? "quick");
  const runBody = (limit?: number): ProposeBody => ({
    prompt: runPrompt ?? undefined, lists: runLists, module: runModule ?? undefined,
    ...(declares ? { quality } : {}), ...(limit ? { limit } : {}),
    // what a single Make sends beside its words reaches EVERY row (only what is set)
    ...(runOptions ? { options: runOptions } : {}),
  });

  // ── Prompt persistence: what the box keeps, saved as one stored Prompt ──
  const box: BoxFields = {
    name, words, sets, pickSeed: wordsSeed, module: runModule, auto: choice === "auto",
    quality: runModule && declares ? quality : null,
    // the chips as pressed (not only the READY ones): a model that is busy
    // or gone for a while keeps its chip
    engines: runModule ? chipsOn[runModule] ?? [] : [],
    shown,
    kind: runModule ? kindOn[runModule] ?? null : null,
  };
  const savedKey = JSON.stringify(boxPrompt(box));
  const content = hasContent(box);
  // The quality kept depends on the Modules (which declare it) and Auto's
  // guess on the lists' items: save only once both are read, so a reload
  // never writes a half-read box over the stored one.
  const ready = restored && !!stateQ.data && (!sets || listsQ.isFetched);
  useEffect(() => {
    if (!ready) return;
    const now = JSON.parse(savedKey) as SavedPrompt;
    if (adoptOpened.current) {
      adoptOpened.current = false;
      saver.adopt(now);
      return;
    }
    saver.change(now, content);
  }, [ready, savedKey, content, saver, opens]);
  useEffect(() => {
    // leaving the page or Make: the edit still waiting goes at once
    const leave = () => void saver.flush(true);
    window.addEventListener("pagehide", leave);
    return () => {
      window.removeEventListener("pagehide", leave);
      void saver.flush();
    };
  }, [saver]);

  /** The box's sets carry the box's name: ONE name, which the canvas shows
   *  on its Prompt node and a run keeps (every path that sets the sets). */
  function takeSets(s: SetsState | null) {
    // a set pointed at another list keeps only what the new list holds: say what went
    setRebound(sets && s ? prunedLine(prunedBy(sets.prompt, s.prompt)) : null);
    setSets(s && s.prompt.name !== name ? { ...s, prompt: { ...s.prompt, name } } : s);
  }

  /** "pick another list" on a set whose list was deleted: the drawer opens, bound to it. */
  function pickList(setId: string) {
    setPickFor(setId);
    setListsOpen(true);
  }

  /** A list card's "Use": on the set being picked for, else on the canvas or in the words. */
  function takeList(id: string) {
    if (pickingSet) {
      field.current?.place(id, pickingSet.id);
      setPickFor(null);
    } else if (canvasShown && !narrow) {
      canvas.current?.place(id);
    } else {
      field.current?.place(id);
    }
  }
  function rename(n: string) {
    setName(n);
    setSets((s) => s && { ...s, prompt: { ...s.prompt, name: n } });
  }

  /** A stored Prompt in the box: it becomes the box's session and this device's current one. */
  function openPrompt(p: StoredPrompt) {
    setOpened(null);
    const b = boxOf(p);
    setName(b.name);
    setWords(b.words);
    setSets(b.sets);
    setWordsSeed(b.pickSeed);
    // an ability asked by the address ("Make a picture") stays chosen
    if (!asked) setChoice(b.auto || !b.module ? "auto" : (b.module as AbilityId));
    if (b.quality === "quick" || b.quality === "best") setQuality(b.quality);
    const m = b.module;
    if (m) setChipsOn((c) => ({ ...c, [m]: b.engines }));
    if (m) {
      setKindOn((c) => {
        const next = { ...c };
        if (b.kind) next[m] = b.kind;
        else delete next[m];
        return next;
      });
    }
    setShown(b.shown);
    setCard(null);
    setAskedMany(null);
    setSaveError(null);
    setPromptId(p.id);
    writeCurrent(p.id);
    saver.open(p.id, boxPrompt(b));
    openedExpand.current = b.sets ? { id: p.id, shape: expandShape(b.sets.prompt, Object.values(b.sets.drafts)) } : null;
    adoptOpened.current = true;
    setOpens((n) => n + 1);
  }

  // On load: this device's current Prompt, else the most recent, else empty.
  // Nothing re-proposes or runs: the box only shows what was there.
  useEffect(() => {
    let gone = false;
    restorePrompt(promptSetsApi, readCurrent())
      .then((found) => {
        if (!gone && found && !touched.current) openPrompt(found);
      })
      .catch((e: unknown) => {
        if (!gone) setSaveError(`Could not open your last prompt: ${errorParts(e).message}`);
      })
      .finally(() => {
        if (!gone) setRestored(true);
      });
    return () => {
      gone = true;
    };
    // once, on mount
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const recentPromptsQ = useQuery({
    queryKey: RECENT_KEY,
    queryFn: () => promptSetsApi.prompts(RECENT_SHOWN),
    enabled: promptsOpen,
  });

  /** "Recent": one click reopens a stored Prompt. */
  async function reopen(id: string) {
    setPromptsOpen(false);
    if (id === promptId) return;
    try {
      openPrompt(await promptSetsApi.get(id));
    } catch (e) {
      setSaveError(`Could not open this prompt: ${errorParts(e).message}`);
      void qc.invalidateQueries({ queryKey: RECENT_KEY });
    }
  }

  /** Open in Make: the box filled from a Made result's prefill, as a NEW
   *  prompt session (the box's earlier Prompt stays as it was saved). */
  function fillFrom(pre: MorePrefill) {
    touched.current = true;           // the stored Prompt arriving late never wins over it
    newPrompt();
    const ability = pre.ability;
    setWords(pre.words);
    setChoice(ability);
    if (pre.quality === "quick" || pre.quality === "best") setQuality(pre.quality);
    setChipsOn((c) => ({ ...c, [ability]: pre.model.id ? [pre.model.id] : [] }));
    setKindOn((c) => {
      const next = { ...c };
      if (pre.kind) next[ability] = pre.kind;
      else delete next[ability];
      return next;
    });
    const s = pre.settings ?? {};
    if (typeof s.shape === "string") setShape(s.shape as PictureShape);
    const n = pre.count && pre.count > 0 ? pre.count : 1;
    if (ability === "draw") setCount(n);
    else setResults(n);
    // a data Module's own knobs (seconds …): the box sends the ones its Module has
    setKnobs(Object.fromEntries(Object.entries(s).filter(
      ([k, v]) => v != null && !["shape", "count", "image", "audio", "end_image"].includes(k),
    )) as Record<string, number | string>);
    const from = s.image ?? s.audio;
    if (typeof from === "string") void takeMadeId(from);
    setOpened({
      from: pre.id, ability, model: pre.model.id, modelName: pre.model.name, recipe: pre.recipe,
      levers: pre.levers ?? {}, dropped: false,
    });
    // the camera the result was asked for: the control shows it again (newPrompt cleared the old one)
    setCameraValue(cameraValueOf(pre.camera));
  }

  async function openInMake(id: string) {
    try {
      fillFrom(await qc.fetchQuery({ queryKey: ["make", "more", id], queryFn: () => makeApi.morePrefill(id) }));
    } catch (e) {
      toastError("Could not open this one in Make", e);
    }
  }

  /** "New prompt": an empty box, a new session; a reload keeps it empty. */
  function newPrompt() {
    adoptOpened.current = false;      // a new session: its first content is created, as before
    setOpened(null);
    setCameraValue(NO_CAMERA);        // a new prompt starts with no camera, never the last one's
    setShape("square");               // ... and the last one's picture shape and knobs never ride on it
    setKnobs({});
    setName("");
    setWords("");
    setSets(null);
    setShown("words");
    setWordsSeed(newPickSeed());
    setCard(null);
    setAskedMany(null);
    setSaveError(null);
    setPromptId(null);
    writeCurrent(NEW_PROMPT);
    saver.open(null, null);
    openedExpand.current = null;
    setPromptsOpen(false);
  }

  // What one make sends besides words, Module and quality (the same for one
  // model or several). The input — a Made result or a file — goes as the
  // picture / sound the Module takes (a clip's starting picture too).
  const countOf: Record<string, number> = howMany > 1 ? { count: howMany } : {};
  const fileSettings: Record<string, string> = usedInput
    ? { [usedInput.kind === "picture" ? "image" : "audio"]: usedInput.id } : {};
  // a knob of the file's port (Draw's strength of its start picture)
  const fileKnobs = portKnobs(current, fileSettings);
  const fileKnobSettings: Record<string, number | string> = Object.fromEntries(
    fileKnobs.map(([k, p]) => [k, knobs[k] ?? p.default ?? p.range?.[0] ?? p.values?.[0] ?? ""]));
  const settings: { settings?: Record<string, number | string> } =
    usedInput
      ? { settings: { ...(drawing ? { shape, count } : {}), ...knobSettings, ...countOf,
          ...fileKnobSettings, ...fileSettings } }
      : ownKnobs.length
        ? { settings: { ...knobSettings, ...countOf } }
        : drawing
          ? { settings: { shape, count } }
          : howMany > 1 ? { settings: countOf } : {};
  // results one make gives: Draw's pictures, a data-only Module's own count,
  // any other kind's count
  const perMake = drawing ? count : offersCount ? howMany : Number(knobSettings.count) || 1;
  // "Make with N models" asks first for THIS request: any change hides the card
  const manyKey = many ? JSON.stringify([words.trim(), effective, quality, onIds, settings]) : "";
  const askingMany = many && !sets && askedMany === manyKey;
  const manyQ = useQuery({
    queryKey: ["make", "estimate-many", manyKey],
    queryFn: () =>
      makeApi.estimateMany({
        ability: effective as AbilityId, quality, words: wordy ? words.trim() : undefined,
        input: usedInput?.id, ...(drawing ? { shape, count } : howMany > 1 ? { count: howMany } : {}), engines: onIds,
      }),
    enabled: askingMany,
    retry: false,
  });

  /** The Module cannot run now: the inline set-up card instead. */
  function notRunnable(): boolean {
    const a = abilities.get(effective);
    if (a && !a.runnable) {
      setCard({
        state: a.state, label: a.label, message: a.message, ability: a.id,
        name: a.name, setup: a.setup, readiness: a.readiness,
      });
      return true;
    }
    return false;
  }

  /** The yes of "Make with N models": one job per model, one compare group. */
  async function makeMany() {
    if (!askingMany || notRunnable()) return;
    setBusy(true);
    try {
      const answer = await makeApi.compare({
        words: words.trim(), ability: effective, quality, ...settings, engines: onIds, ...withKind,
        ...withResearch, ...withCamera,
      });
      answer.jobs.forEach(trackMakeJob);
      setAskedMany(null);
      setCard(null);
      await qc.invalidateQueries({ queryKey: ["make", "state"] });
      void qc.invalidateQueries({ queryKey: ["make", "running"] });
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        setCard((e.details as { detail: NotReadyDetail }).detail);
      } else {
        toastError("Could not start this", e);
      }
    } finally {
      setBusy(false);
    }
  }

  async function make() {
    if (effective === "auto" || (!words.trim() && !usedInput) || missingFile || fileBlocked) return;
    // several models: ask first (the card's yes makes them)
    if (many) {
      if (!notRunnable()) setAskedMany(manyKey);
      return;
    }
    if (notRunnable()) return;
    setBusy(true);
    try {
      const job = await makeApi.submit({
        words: words.trim(), ability: effective, quality,
        ...settings, ...(pinned ? { engine: pinned } : {}), ...withKind, ...withResearch, ...fromItem,
        ...withCamera,
      });
      research.reset();
      trackMakeJob(job);
      setCard(null);
      await qc.invalidateQueries({ queryKey: ["make", "state"] });
      void qc.invalidateQueries({ queryKey: ["make", "running"] });
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        setCard((e.details as { detail: NotReadyDetail }).detail);
      } else {
        toastError("Could not start this", e);
      }
    } finally {
      setBusy(false);
    }
  }

  /** Today's consent-gated set-up flow (pictures only), then the request —
   *  the same action chat's card runs (lib/setup-and-make). */
  async function setupAndMake() {
    if (!card?.setup?.can_setup) return;
    const ok = await setUpAbility(card, setSetupMsg, (msg) => toast.error(msg));
    if (!ok) return;
    setCard(null);
    await qc.invalidateQueries({ queryKey: ["make", "state"] });
    await make();
  }

  /**
   * "Can add again" (accepted 2026-09-28): bring the removed engine back — its
   * files still here are linked, else it downloads (this click is the yes) —
   * wait until it passed its test, then make the request.
   */
  async function addAgainAndMake(engine: string) {
    if (!card) return;
    // The same action chat's card runs (lib/setup-and-make).
    const ok = await addAgainAbility(card.ability, engine, setSetupMsg,
      (msg) => toast.error("Could not add it again", { description: msg }));
    if (!ok) return;
    setCard(null);
    await qc.invalidateQueries({ queryKey: ["make", "state"] });
    await make();
  }

  // Make B's Options row shows only while one of its parts does
  // a Lists run starts from the chosen file too: its knobs (strength) and "+ add a starting picture" show
  const fileKnobsShown = !!current?.runnable && fileKnobs.length > 0 && !fileRefused;
  // a Lists run carries the picture's shape and the Module's own knobs (not a count: the rows are the count)
  const pictureShown = drawing && !!stateQ.data?.draw;
  const startShown = canStartFromPicture && !usedInput && !picking;
  const shownKnobs = sets ? listKnobs : ownKnobs;
  const knobsShown = !!current?.runnable && shownKnobs.length > 0;
  const countShown = offersCount && !sets;
  const missingShown = !!current?.runnable && missingFile;
  // the camera is a request option of a Lists run too: every row of the run carries it
  const cameraShown = !!cameraMedium;
  const hasOptions = pictureShown || startShown || knobsShown || countShown || missingShown
    || fileKnobsShown || cameraShown;
  // the time, under Run (several models: on the ask-first card instead)
  const estimateText = current?.runnable && !isQuestion && !missingFile && !fileBlocked && !sets && !many
    ? estimateLine(
        current.name,
        current.id,
        drawing ? { ...current.settings?.[quality], count } : current.settings?.[quality],
        estimate,
        startSeconds,
      )
    : null;

  return (
    <ProduceDock id="make" label="Make tools" rootRef={coDockRef} actionsRef={coActionsRef} className="page-shell space-y-8">
      {/* what still runs and when it is done — read back from the server on
          every visit, so leaving Make or a reload keeps it (J-F1) */}
      <RunningJobs onOpenMade={onOpenMade} />
      {/* MAKE B (owner ruling 76d9ad75, report 092fe06a §4): the words, the
          tools that feed them on one line, then ONE ROW PER DECISION in the
          order they depend on each other — What (the ability) · Model (the
          kind, the chips folded after the first, okuro's pick) · Options (the
          Module's own) · Run (Quick / Best, Make, the time). */}
      <section className="space-y-3">
        <div {...drop.handlers} className={drop.over ? "rounded-md ring-2 ring-accent" : undefined}>
          {/* the words stay mounted under the canvas: one Prompt, two views */}
          <div hidden={canvasShown}>
            <PromptField
              ref={field}
              words={words}
              onWords={(w) => {
                touched.current = true;
                adoptOpened.current = false;
                setWords(w);
                setTypedWords(w);
                setCard(null);
              }}
              sets={sets}
              onSets={(s) => {
                touched.current = true;
                adoptOpened.current = false;
                takeSets(s);
                if (!s) setShown("words");
              }}
              library={known}
              gone={gone}
              onPickList={pickList}
              placeholder="A red fox running through fresh snow at dusk, slow motion…"
              label="Say what you want to make"
            />
          </div>
          {canvasShown && sets && (
            <Suspense fallback={<p className="text-sm text-fg-muted"><Loader2 className="inline animate-spin" aria-hidden="true" /> Loading the canvas…</p>}>
              <SetCanvas
                ref={canvas}
                sets={sets}
                onSets={takeSets}
                library={known}
                gone={gone}
                onPickList={pickList}
                onRemoveSet={(id) => field.current?.unset(id)}
                module={runModule ? { id: runModule, name: current?.name ?? runModule } : null}
                quality={runModule ? runQuality : null}
                count={expandQ.data && !lostLine ? noun(expandQ.data.count) : null}
                runId={flow.runId}
                onOpenMade={(group) => onOpenMade({ group })}
                readOnly={narrow}
                onWords={() => setShown("words")}
                models={onNames}
              />
            </Suspense>
          )}
        </div>
        {rebound && <p className="text-xs text-fg-muted" role="status">{rebound}</p>}
        {/* the tools line: what the request starts from, the Prompt's other view,
            and the prompt tools */}
        <div className="flex flex-wrap items-center gap-2" data-slot="make-tools">
          {input ? (
            <InputChip input={input} onClear={() => setInput(null)}
              label={(effective === "film" || optionalPicture) && usedInput?.kind === "picture" && !fileRefused
                ? `Starts from ${input.name}` : undefined} />
          ) : (
            <AddSource onFile={(f) => void takeFile(f)} busy={uploading}
              picking={picking} onPicking={setPicking} />
          )}
          {sets && (
            <Segmented
              variant="ghost"
              ariaLabel="Show the Prompt as"
              value={canvasShown ? "canvas" : "words"}
              onChange={(v) => setShown(v as "words" | "canvas")}
              options={[{ label: "Words", value: "words" }, { label: "Canvas", value: "canvas" }]}
            />
          )}
          <span className="ml-auto flex items-center gap-1">
            <Button variant="ghost" size="xs" onClick={() => setListsOpen(!showLists)} aria-expanded={showLists}
              title="Your lists: drag one onto a word or a set">
              <List aria-hidden="true" /> Lists
            </Button>
            <Button variant="ghost" size="xs" onClick={() => setPromptsOpen(!promptsOpen)} aria-expanded={promptsOpen}
              title="Your recent prompts: open one again, start a new one, or name this one">
              <History aria-hidden="true" /> Recent
            </Button>
          </span>
        </div>
        {picking && !input && <MadePicker onPick={takeMade} />}
        <div className="space-y-3">
          <MakeRow label="What">
            {fileRows && medium ? (
              /* PICTURE-IN: with a file, only what takes it — in rows by what
                 it does with it; the Modules that can't are named under them */
              <FileChoices rows={fileRows.rows} cannot={fileRows.cannot} medium={medium}
                value={effective} auto={choice === "auto"}
                onChange={(v) => {
                  setChoice(v);
                  setCard(null);
                }} />
            ) : (
              <>
                <Segmented
                  rootRef={coWhatRef}
                  variant="ghost"
                  ariaLabel="Ability"
                  value={effective}
                  onChange={(v) => {
                    setChoice(v);
                    setCard(null);
                  }}
                  options={chipOptions}
                />
                {moreShown.length < MORE.length && (
                  <Button variant="ghost" size="xs" onClick={() => setShowMore(true)}>
                    + more
                  </Button>
                )}
              </>
            )}
            {current && medium && fileRefused && (
              <p className="basis-full text-sm text-warning" role="status" data-slot="file-refused">
                {refusedLine(current.name, medium)}
              </p>
            )}
            {!current && medium && fileRows && choice === "auto" && (
              <p className="basis-full text-xs text-fg-muted" role="status">
                Choose what to do with the {medium === "image" ? "picture" : "sound"}.
              </p>
            )}
          </MakeRow>
          {current && (
            /* THE MODEL ROW: the kind chip, the model chips (any number on —
               folded after the first; a chip that is on never hides), the
               model drawer, and what okuro picks when none is on */
            <MakeRow label="Model" slot="make-chips">
              {current.runnable && !sets && (
                <KindChip chosen={chosenKind} guessed={guessed} asking={!!pickWords && guessQ.isFetching}
                  open={kindOpen} onToggle={() => setKindOpen(!kindOpen)} />
              )}
              {models.length > 0 && (
                <ModelChips models={models} on={onIds} limit={1}
                  onToggle={(id) => setChipsOn((c) => ({ ...c, [effective]: toggled(onIds, id) }))} />
              )}
              <Button variant="ghost" size="xs" aria-expanded={modelsOpen}
                onClick={() => { setModelsOpen(!modelsOpen); setEditKinds(false); }}
                title={`The models of ${current.name}: what each is good at, its speed, your favourites`}>
                <Boxes aria-hidden="true" /> All models
              </Button>
              {models.length > 0 && on.length === 0 && (
                <div className="basis-full">
                  {/* okuro's preview does not see the file: with models left out,
                      the line says only what the make will do */}
                  {medium && unable.length > 0
                    ? <p className="text-xs text-fg-muted" data-slot="okuro-picks">
                        {picksAmongLine(models.length, medium)}</p>
                    : <PicksLine ability={current.id} quality={sets ? runQuality : quality}
                        kind={sets ? null : chosenKind?.id} words={pickWords} typed={typedPick} />}
                </div>
              )}
              {medium && !fileRefused && unable.length > 0 && (
                <p className="basis-full text-xs text-fg-muted" data-slot="models-cant">
                  {noFileModel ? noModelLine(current.name, medium)
                    : modelsCantLine(current.name, unable.length, medium)}
                </p>
              )}
              {opened && <OpenedLine opened={opened} holds={pinHolds} />}
              {/* not ready: the ONE readiness truth — why, and its one fix, before Make is pressed */}
              {!current.runnable && current.readiness && !card && (
                <ReadinessNote readiness={current.readiness} name={current.name} size="xs" className="basis-full" />
              )}
              {/* ready, and a model tested here since waits for your go (readiness news) */}
              {current.runnable && (
                <ReadinessNews readiness={current.readiness} name={current.name} size="xs" className="basis-full" />
              )}
              {/* draw-first: what okuro makes first when words alone are not what it runs */}
              <MakeChainLine abilities={stateQ.data?.abilities ?? []} ability={current.id} hasFile={!!medium}
                className="basis-full" />
            </MakeRow>
          )}
          {hasOptions && (
            <MakeRow label="Options">
            {cameraMedium && (
              <MakeCamera key={opened?.from ?? "new"} ability={effective as AbilityId} medium={cameraMedium} engine={pinned || undefined}
                shape={drawing ? shape : undefined} request={cameraRequest} value={cameraValue}
                onChange={setCameraValue} />
            )}
            {pictureShown && stateQ.data?.draw && (
              <PictureOptions
                options={stateQ.data.draw}
                shape={shape}
                count={sets ? undefined : count}
                size={sets ? undefined : estQ.data?.settings ?? current?.settings?.[quality]}
                onShape={setShape}
                onCount={sets ? undefined : setCount}
              />
            )}
            {/* "+ add a starting picture" (5.1) — only when the Film engine that
                would run can start from a picture on this computer (an affordance
                that cannot work is not shown). The picture becomes THE input, the
                same one "From Made", a drop or "Use in Make" sets. */}
            {startShown && <StartPicture onPick={takeMade} />}
            {fileKnobsShown && (
              <div className="flex flex-wrap items-center gap-x-4 gap-y-2" role="group"
                aria-label={`${current?.name ?? ""} with the picture`}>
                {fileKnobs.map(([k, p]) => (
                  <FileKnob key={k} name={k} param={p} value={fileKnobSettings[k]!}
                    onChange={(v) => setKnobs((o) => ({ ...o, [k]: v }))} />
                ))}
              </div>
            )}
            {current?.runnable && knobsShown && (
              <div className="flex flex-wrap items-center gap-x-4 gap-y-2" role="group" aria-label={current.name}>
                {shownKnobs.map(([k, p]) => (
                  <div key={k} className="flex items-center gap-2">
                    <span id={`make-knob-${k}`} className="text-xs text-fg-muted">{KNOB_LABEL[k] ?? k}</span>
                    <Segmented
                      ariaLabelledBy={`make-knob-${k}`}
                      value={String(knobSettings[k])}
                      onChange={(v) => setKnobs((o) => ({ ...o, [k]: typeof knobValues(p)[0] === "number" ? Number(v) : v }))}
                      options={knobValues(p).map((v) => ({ label: String(v), value: String(v) }))}
                    />
                  </div>
                ))}
              </div>
            )}
            {countShown && (
              <div className="flex items-center gap-2">
                <span id="make-results-label" className="text-xs text-fg-muted">
                  {RESULTS_LABEL[effective] ?? "Results"}
                </span>
                <Segmented
                  ariaLabelledBy="make-results-label"
                  value={String(howMany)}
                  onChange={(v) => setResults(Number(v))}
                  options={resultCounts.map((n) => ({ label: String(n), value: String(n) }))}
                />
              </div>
            )}
            {current?.runnable && missingFile && (
              <p className="text-sm text-fg-muted">
                {current.needs === "sound"
                  ? `${current.name} writes down what is said in a recording. Add a sound or video file.`
                  : current.seed === false
                    ? `${current.name} starts from a picture. Add one.`
                    : `${current.name} answers about a picture. Add one.`}
              </p>
            )}
            </MakeRow>
          )}
          {!sets && !!chipView?.terms.length && (
            <MakeRow label="Research">
              <ResearchChip view={chipView} pick={research.pick} onPick={research.setPick} />
            </MakeRow>
          )}
          <MakeRow label="Writer">
            <PromptWriterSwitch />
          </MakeRow>
          <MakeRow label="Run">
            <Segmented
              rootRef={coQualityRef}
              ariaLabel="Quick or best"
              value={quality}
              onChange={(v) => setQuality(v as "quick" | "best")}
              options={[
                { label: "Quick", value: "quick" },
                { label: "Best", value: "best" },
              ]}
            />
            <span className="ml-auto flex items-center gap-2">
              {isQuestion && (
                <Button onClick={() => setAsking(words.trim())}>Ask</Button>
              )}
              {/* with sets, Run N in the count bar asks first instead */}
              {!sets && (
                <Button ref={coMakeRef} onClick={make} variant={isQuestion ? "outline" : "default"}
                  disabled={busy || uploading || (!words.trim() && !usedInput) || effective === "auto" || missingFile
                    || fileBlocked}>
                  {busy ? (
                    <Loader2 className="animate-spin" aria-hidden="true" />
                  ) : (
                    <Sparkles aria-hidden="true" />
                  )}
                  {many ? `Make with ${on.length} models` : "Make"}
                </Button>
              )}
            </span>
            {/* several models: their times are on the ask-first card, not here */}
            {estimateText && <p className="basis-full text-xs text-fg-muted">{estimateText}</p>}
          </MakeRow>
        </div>
        {askingMany && (
          <CompareConfirm models={on} estimate={manyQ.data ?? null} loading={manyQ.isFetching}
            error={manyQ.error?.message ?? null} perMake={perMake} noun={noun} busy={busy}
            onYes={() => void makeMany()} onNotNow={() => setAskedMany(null)} />
        )}
        {kindOpen && current?.runnable && !sets && (
          <KindPicker moduleName={current.name} kinds={kindsQ.data ?? null} loading={kindsQ.isLoading}
            error={kindsQ.error?.message ?? null} value={chosenKind?.id ?? ""}
            onChange={(k) => {
              touched.current = true;
              adoptOpened.current = false;
              setKindOn((c) => {
                const next = { ...c };
                if (k) next[current.id] = k;
                else delete next[current.id];
                return next;
              });
            }}
            onOpenModels={() => { setModelsOpen(true); setEditKinds(true); setKindOpen(false); }} />
        )}
        {modelsOpen && current && (
          <ModelDrawer key={`${current.id}:${editKinds}`} module={current.id} moduleName={current.name}
            chips={models} on={onIds} editKinds={editKinds}
            onPin={(id) => setChipsOn((c) => ({ ...c, [effective]: [id] }))}
            onTick={(id) => setChipsOn((c) => ({ ...c, [effective]: toggled(onIds, id) }))}
            onMakeMany={() => void make()}
            canMake={!sets && !busy && effective !== "auto" && !missingFile && !fileBlocked
              && (!!words.trim() || !!usedInput)} />
        )}
        {promptsOpen && (
          <RecentPrompts
            current={promptId}
            name={name}
            onName={rename}
            prompts={recentPromptsQ.data?.prompts ?? []}
            loading={recentPromptsQ.isLoading}
            error={recentPromptsQ.error?.message ?? null}
            moduleName={(id) => abilities.get(id as AbilityId)?.name ?? NAME[id] ?? id}
            onOpen={(id) => void reopen(id)}
            onNew={newPrompt}
          />
        )}
        {showLists && (
          <ListDrawer lists={library} loading={listsQ.isLoading} error={listsQ.error?.message ?? null}
            pickingFor={pickingSet?.name ?? null} onCancelPick={() => setPickFor(null)}
            onUse={takeList} />
        )}
        {sets && runPrompt && (
          <div className="space-y-3">
            <CountBar
              expansion={expandQ.data ?? null}
              error={expandQ.error?.message ?? null}
              loading={expandQ.isFetching}
              noun={noun}
              proposal={flow.proposal && flow.body?.run === undefined ? flow.proposal : null}
              canRoll={sets.prompt.sets.some((s) => s.rule === "random" || s.rule === "together")}
              models={on.length}
              blocked={!runModule || !current ? "Choose what to make first"
                // picture-in: every row starts from the chosen file, so the Module and a model must take it
                : medium && fileRefused ? refusedLine(current.name, medium)
                  : medium && noFileModel ? noModelLine(current.name, medium)
                    : missingFile ? `${current.name} starts from ${current.needs === "sound" ? "a sound" : "a picture"}. Add one to run the list.`
                      : null}
              lost={lostLine}
              busy={flow.busy}
              onRoll={() => setSets({ ...sets, prompt: { ...sets.prompt, pick_seed: newPickSeed() } })}
              onTry={() => void flow.ask(runBody(3))}
              onRun={() => void flow.ask(runBody())}
            />
            {expandQ.data && !lostLine && (
              <FirstRows prompt={runPrompt} rows={expandQ.data.rows} total={expandQ.data.count} />
            )}
          </div>
        )}
        {flow.proposal && (
          <RunConfirm
            proposal={flow.proposal}
            noun={noun}
            models={on}
            changed={flow.changed}
            busy={flow.busy}
            onRun={(research) => void flow.yes(research)}
            onTry={() => void flow.tryFirst()}
            onNotNow={flow.notNow}
          />
        )}
        {/* the error line: a run's, and a save's (the server's sentence; the box keeps everything) */}
        {(flow.error || saveError) && (
          <p className="text-sm text-warning" role="alert">{[flow.error, saveError].filter(Boolean).join(" ")}</p>
        )}
        {flow.runId && (
          <RunLine runId={flow.runId} noun={noun} busy={flow.busy} rows={false}
            onRest={(r) => void flow.askRest(r.id)} onOpenMade={(group) => onOpenMade({ group })} />
        )}
        {asking && <BestForCard question={asking} onClose={() => setAsking(null)} />}
        {card && (
          <SetupCard
            card={card}
            busyMsg={setupMsg}
            onSetup={setupAndMake}
            onAddAgain={addAgainAndMake}
            onNotNow={() => setCard(null)}
            onFreeUpSpace={onOpenAbilities}
          />
        )}
      </section>

      <section className="space-y-3">
        <SectionLabel>Recently made</SectionLabel>
        {(recentQ.data?.items ?? []).length === 0 ? (
          <p className="text-sm text-fg-muted">Nothing made yet.</p>
        ) : (
          <div className="grid grid-cols-3 gap-2 sm:grid-cols-6">
            {(recentQ.data?.items ?? []).map((it) => (
              <button
                key={it.id}
                type="button"
                onClick={() => setRecentOpen(it.id)}
                // drag it onto the box above: it becomes what the request starts from
                draggable={!!madeToInput(it)}
                onDragStart={(e) => dragData(e, { items: [{ id: it.id }] })}
                title={madeToInput(it) ? `${it.name} — drag it onto the box to start from it` : it.name}
                aria-label={`See ${it.name}`}
                className="min-w-0 space-y-1 overflow-hidden rounded-md text-left transition-opacity hover:opacity-80"
              >
                <MadeThumb item={it} />
                <span className="block truncate text-xs text-fg-muted">{it.name}</span>
              </button>
            ))}
          </div>
        )}
        {recentOpen && (
          <ItemCard id={recentOpen} onClose={() => setRecentOpen(null)}
            onOpenMake={() => setRecentOpen(null)}
            onUse={(it) => { takeMade(it); setRecentOpen(null); }}
            onOpenInMake={(id) => { setRecentOpen(null); void openInMake(id); }}
            set={(recentQ.data?.items ?? []).map((x) => x.id)} onPick={setRecentOpen} />
        )}
      </section>
    </ProduceDock>
  );
}

/** Open in Make (owner 2026-11-04): the Made result the box was filled from. */
interface OpenedFrom {
  from: string;
  ability: AbilityId;
  model: string | null;
  modelName: string;
  recipe: { id: string; version: number } | null;
  levers: Record<string, number | string | boolean>;
  /** the model was changed: the Recipe pin is gone for good */
  dropped: boolean;
}

/** What Open in Make pinned, under the model row — or that the pin went. */
export function OpenedLine({ opened, holds }: { opened: OpenedFrom; holds: boolean }) {
  const levers = Object.entries(opened.levers).map(([k, v]) => `${k} ${v}`).join(" · ");
  return (
    <p className="basis-full text-xs text-fg-muted" data-slot="opened-from">
      {holds
        ? <>From a Made result · {opened.modelName}
            {opened.recipe ? ` · Recipe v${opened.recipe.version} pinned` : " · no Recipe version kept"}
            {levers ? ` · levers ${levers}` : ""} — edit anything, then Run.</>
        : <>From a Made result · another model now: it runs its own live Recipe — the Recipe pin
            of {opened.modelName} is dropped.</>}
    </p>
  );
}

/** PICTURE-IN (owner 2026-11-04): with a file chosen, the What row offers only
 *  the Modules that take it, a row per thing they do with it (the server's
 *  groups), and names the ones that can't. A Module none of whose models can
 *  take it yet is shown off, with its reason. */
export function FileChoices({ rows, cannot, medium, value, auto, onChange }: {
  rows: ModuleRow[];
  cannot: string[];
  medium: Medium;
  value: Choice;
  /** Auto is chosen (its guess is `value`) */
  auto: boolean;
  onChange: (v: Choice) => void;
}) {
  return (
    <div className="flex min-w-0 basis-full flex-col gap-1.5" data-slot="file-choices">
      <Segmented variant="ghost" ariaLabel="Let okuro choose" value={auto ? "auto" : ""}
        onChange={() => onChange("auto")} options={[{ label: "Auto", value: "auto" }]} />
      {rows.map((r) => (
        <div key={r.id} className="flex flex-wrap items-center gap-2" data-slot="file-group">
          {r.label && <span id={`make-group-${r.id}`} className="text-xs text-fg-muted">{r.label}</span>}
          <Segmented variant="ghost" value={value}
            {...(r.label ? { ariaLabelledBy: `make-group-${r.id}` } : { ariaLabel: "Ability" })}
            onChange={(v) => onChange(v as Choice)}
            options={r.modules.map((m) => ({
              label: m.name, value: m.id, disabled: m.disabled, ...(m.reason ? { reason: m.reason } : {}),
            }))} />
        </div>
      ))}
      {rows.length === 0 && (
        <p className="text-xs text-fg-muted">Nothing on this computer can use {FILE_NOUN[medium]} yet.</p>
      )}
      {cannot.length > 0 && <p className="text-xs text-fg-subtle" data-slot="file-cannot">{cantLine(cannot, medium)}</p>}
    </div>
  );
}

/** A knob of the file's port (Draw's strength of its start picture): a range
 *  as a slider with its own step, a choice as chips. */
function FileKnob({ name, param, value, onChange }: {
  name: string;
  param: UserParam;
  value: number | string;
  onChange: (v: number | string) => void;
}) {
  const id = `make-file-knob-${name}`;
  const label = param.label ?? KNOB_LABEL[name] ?? name;
  if (param.kind === "range" && param.range) {
    const [lo, hi] = param.range;
    return (
      <div className="flex items-center gap-2">
        <label className="text-xs text-fg-muted" htmlFor={id}>{label}</label>
        <input id={id} type="range" min={lo} max={hi} step={param.step ?? (hi - lo) / 10}
          value={Number(value)} onChange={(e) => onChange(parseFloat(e.target.value))}
          className="h-2 w-28 accent-accent" />
        <span className="w-8 text-right text-xs tabular-nums text-fg-muted" aria-hidden="true">
          {Number(value)}
        </span>
      </div>
    );
  }
  return (
    <div className="flex items-center gap-2">
      <span id={id} className="text-xs text-fg-muted">{label}</span>
      <Segmented ariaLabelledBy={id} value={String(value)}
        onChange={(v) => onChange(typeof param.values?.[0] === "number" ? Number(v) : v)}
        options={(param.values ?? []).map((v) => ({ label: String(v), value: String(v) }))} />
    </div>
  );
}

/** One decision of Make B: its name in a fixed column, its controls beside it. */
function MakeRow({ label, slot, children }: { label: string; slot?: string; children: ReactNode }) {
  return (
    <div className="flex items-start gap-4" data-slot={slot}>
      <span className="w-20 shrink-0 pt-1.5 text-xs text-fg-muted">{label}</span>
      <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">{children}</div>
    </div>
  );
}

/**
 * Draw's picture choices, one row under the chips: the SHAPE (its size on the
 * engine that runs is shown beside it) and how many PICTURES one run makes.
 * Which model makes them is the chip row's (model chips). Sizes follow the
 * engine's own rule; nobody needs to know it.
 */
export function PictureOptions({
  options,
  shape,
  count,
  size,
  onShape,
  onCount,
}: {
  options: DrawOptions;
  shape: PictureShape;
  /** without a count (a Lists run: its rows are the count) the Pictures choice is not shown */
  count?: number;
  /** the settings the run will use (width / height for the engine's family) */
  size?: Record<string, number | string | null>;
  onShape: (s: PictureShape) => void;
  onCount?: (n: number) => void;
}) {
  const counts = options.counts.length ? options.counts : [...PICTURE_COUNTS];
  const w = size?.width;
  const h = size?.height;
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2" role="group" aria-label="Picture">
      <div className="flex flex-wrap items-center gap-2">
        <span id="make-shape-label" className="text-xs text-fg-muted">Shape</span>
        <Segmented
          ariaLabelledBy="make-shape-label"
          value={shape}
          onChange={(v) => onShape(v as PictureShape)}
          options={options.shapes.map((s) => ({ label: s.label, value: s.id }))}
        />
        {w && h ? (
          <span className="text-xs tabular-nums text-fg-subtle" aria-live="polite">
            {w} × {h}
          </span>
        ) : null}
      </div>
      {onCount && count !== undefined && (
        <div className="flex items-center gap-2">
          <span id="make-count-label" className="text-xs text-fg-muted">Pictures</span>
          <Segmented
            ariaLabelledBy="make-count-label"
            value={String(count)}
            onChange={(v) => onCount(Number(v))}
            options={counts.map((n) => ({ label: String(n), value: String(n) }))}
          />
        </div>
      )}
    </div>
  );
}

/**
 * Wireframe 5.2 — the one inline card for an ability that is not set up.
 *
 * ONLY "Can add" gets the set-up card (size · time · free space after, "Set
 * up <Ability> and make this"). An ability that is "Not here" cannot be set
 * up, so it gets its reason — the ONE readiness words and their one fix
 * (Make it live… / Find a model…) — and a way to dismiss; never a set-up
 * button, greyed or not.
 */
export function SetupCard({
  card,
  busyMsg,
  onSetup,
  onAddAgain,
  onNotNow,
  onFreeUpSpace,
}: {
  card: NotReadyDetail;
  busyMsg: string | null;
  onSetup: () => void;
  /** the ability had an engine the user removed: bring it back */
  onAddAgain?: (engine: string) => void;
  onNotNow: () => void;
  /** Flow 4: the download does not fit — go to what can go. */
  onFreeUpSpace?: () => void;
}) {
  // The real size of what set-up would fetch, looked up when the card opens.
  const looked = useSetupLookup(card.ability, card.state === "can_add");
  const offer = mergeOffer(card.setup, looked.data);
  if (card.state !== "can_add") {
    // why, in the ONE readiness words, and its one fix (Make it live… / Find a model…)
    return (
      <div className="space-y-3 rounded-md border border-border-subtle bg-surface-elevated p-4" role="region" aria-label={card.name}>
        <p className="text-sm font-medium text-fg">{card.name}</p>
        <ReadinessNote readiness={readinessOf(card)} name={card.name} />
        <Button variant="outline" onClick={onNotNow}>
          Not now
        </Button>
      </div>
    );
  }
  const again = looked.data?.again ?? null;
  const canAgain = !!again && !!onAddAgain && offer?.fits !== false;
  const can = !!offer?.can_setup || canAgain;
  return (
    <div className="space-y-3 rounded-md border border-accent bg-surface-elevated p-4" role="region" aria-label={`${card.name} set-up`}>
      <p className="text-sm font-medium text-fg">{card.name} is not set up on this computer yet.</p>
      {offer && <p className="text-sm text-fg-muted">{setupLine(offer)}</p>}
      <div className="flex flex-wrap gap-2">
        <Button
          onClick={() => (canAgain && again ? onAddAgain?.(again.engine) : onSetup())}
          disabled={!can || !!busyMsg}
          title={can ? undefined : offer?.note ?? undefined}
        >
          {busyMsg ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
          Set up {card.name} and make this
        </Button>
        <Button variant="outline" onClick={onNotNow}>
          Not now
        </Button>
        {offer?.fits === false && onFreeUpSpace && (
          <Button variant="outline" onClick={onFreeUpSpace}>
            Free up space
          </Button>
        )}
      </div>
      {busyMsg && <p className="text-sm text-fg-muted">{busyMsg}</p>}
      {can ? (
        <p className="text-sm text-fg-muted">
          Your request waits in line. You get a notice when the piece is done.
        </p>
      ) : (
        offer?.note && <p className="text-sm text-fg-subtle">{offer.note}</p>
      )}
    </div>
  );
}

/** How a Module's results are counted on the Options row (the count of a
 *  kind with no count of its own: Film's clips …); "Results" otherwise. */
const RESULTS_LABEL: Record<string, string> = { film: "Clips", compose: "Pieces", shape: "Objects" };

/** Words for a data-only Module's knobs (the contract's param names). */
const KNOB_LABEL: Record<string, string> = { count: "Pictures", seconds: "Seconds" };

/** Settings a Lists run never carries (propose.settings_checked refuses them by name). */
const LIST_OWN = new Set(["count", "quality", "engine"]);

const NOUN: Record<string, string> = {
  draw: "picture", film: "clip", speak: "voice", write: "text",
  compose: "music", shape: "3D object", listen: "text", see: "answer",
};
const NOUNS: Record<string, string> = { draw: "pictures", film: "clips" };

function secs(s: number | null | undefined): string | null {
  if (s == null) return null;
  return s < 90 ? `${Math.round(s)} s` : `${Math.round(s / 60)} min`;
}

/** A run's 2 or 4 results together, in the lightbox, with thumbs on each. */
export function RunResults({ job, onClose }: { job: MakeJob; onClose: () => void }) {
  const noun = NOUN[job.ability] ?? "result";
  const n = job.asset_ids.length;
  const took = secs(job.wall_s);
  return (
    <CompareLightbox open onOpenChange={(o) => !o && onClose()}
      title={`“${job.words}” · ${n} ${NOUNS[job.ability] ?? "results"}`}
      description={took ? `Made together in ${took}` : undefined}
      count={n}>
      {job.asset_ids.map((id, i) => (
        <RunResultCell key={id} index={i} id={id} label={`${noun.charAt(0).toUpperCase()}${noun.slice(1)} ${i + 1}`} />
      ))}
    </CompareLightbox>
  );
}

function RunResultCell({ index, id, label }: { index: number; id: string; label: string }) {
  const itemQ = useQuery({ queryKey: ["made", "item", id], queryFn: () => madeApi.get(id) });
  const it = itemQ.data;
  return (
    <LightboxCell index={index} label={label} item={it ?? null}
      waiting="Loading…" failed={itemQ.isError ? "Could not load this one" : undefined}
      actions={it ? <Thumbs item={it} /> : undefined} />
  );
}

/** "+ add a starting picture": choose one of your pictures from Made. */
function StartPicture({ onPick }: { onPick: (it: MadeItem) => void }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="space-y-2">
      <Button variant="ghost" size="xs" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        + add a starting picture
      </Button>
      {open && <MadePicker only="pictures" verb="Start from" onPick={onPick} />}
    </div>
  );
}
