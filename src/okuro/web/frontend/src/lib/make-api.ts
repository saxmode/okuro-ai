// <!-- AGENT_HEADER
// role: code
// purpose: API client for PRODUCE's Make and Made tabs (/api/make, /api/made)
//   and Prompt Sets (/api/prompt-sets: expand, stored Prompts, the list
//   library with AI lists, ask-first runs). Abilities, states, words and
//   seconds only — no names of engines okuro picks travel here; the user's OWN
//   engines (added from their files) are offered by their names. The one
//   exception is the model shelf's pick preview (M1 naming rule: a pick names
//   the model it runs and why). Model chips: each Module lists its READY
//   models (`models`); a make with 2+ of them is one compare group (POST
//   /api/make `engines`, POST /api/make/estimate `per_model`), a Prompt Set
//   run multiplies its rows by them (`PromptModel.engines`). Prompt
//   persistence: the Make box saves a SavedPrompt (the Prompt + its draft
//   lists) and lists the recent ones (`prompts(recent)`). Model shelf M4
//   (the screens): a Module's kinds (draft, propose, the owner's confirm),
//   favourites per kind, the bench, the facts per model, the favourite nudge
//   (its accept / dismiss are calls the server hands over), the good-at lines
//   quoted from the research report (M4a), the owner's pick in a compare
//   group, and Change it's formats (M5: "Re-make as <label>", extend). A
//   Module's whole shelf is ONE read (`shelf`, M4a) composed from the M3
//   reads while the server has no such route.
// index: types | MakeModel | ModelEstimate | FormatValue | FormatsAnswer | makeApi
//   | madeApi | MadeFolder | MadeRunEntry | MadeRunDetails | RUN_SCOPE | madeFoldersApi
//   (the user's Made folders + the Runs by name)
//   | Prompt Sets types | promptSetsApi | ModelPick | ShelfKind
//   | ModuleKinds | GoodAt | ModelFacts | Nudge | ModelShelf | shelfOf | modelShelfApi
// AGENT_HEADER_END -->
import type { CameraReadback, CameraRequest, CameraVocab } from "@/components/produce/camera/camera-state";
import { api, ApiError } from "./api";
import type { Readiness } from "./readiness";
import { tokenizeApiSrc } from "./slides-api";

/** The eight Modules with code of their own (the seed rows of `modules`). */
export type SeedAbilityId =
  | "write" | "see" | "draw" | "film" | "speak" | "listen" | "compose" | "shape";
/** Any Module id: a seed one, or a data-only Module created from a mode (R7). */
export type AbilityId = SeedAbilityId | (string & {});

/** One knob a Module shows on Make (the Module contract's user_params). */
export interface UserParam {
  kind: "choice" | "range" | "picture" | "sound" | "clip" | "start_picture" | "own_engine";
  values?: (number | string)[];
  range?: [number, number];
  /** a range's step (Draw's strength: 0.05) */
  step?: number;
  default?: number | string;
  required?: boolean;
  /** the port this knob belongs to: it shows and goes only with that port's
   *  file (Draw's strength of its start picture — picture-in, 2026-11-04) */
  port?: string;
  /** the knob's own label, from the Module row */
  label?: string;
  /** what it changes (format | amount | effort | input — the Module row's word) */
  changes?: "format" | "amount" | "effort" | "input";
  /** a range's values in round steps, as the server offers them (set by the
   *  page from the ability's `format_bounds`; absent = every whole number) */
  offers?: number[];
}

/** What Make offers of one range format (Film's seconds), and why: the union
 *  over the Module's Ready models' Recipes (`settings.format_bounds`) and the
 *  Module's own range. `models` is the basis — which model makes which range
 *  ("up to 18 seconds with <model>"). */
export interface FormatBounds {
  /** the offer: the Module's own range widened by every Ready model's */
  range: [number, number];
  /** the Module row's own range */
  own: [number, number];
  /** the values the page can offer, in round steps over `range` */
  offers: number[];
  models: {
    id: string; name: string; range: [number, number];
    /** the model's Recipe says so (else it makes the Module's own range) */
    declared: boolean; benched: boolean;
  }[];
}

export type AbilityState = "ready" | "getting_ready" | "can_add" | "not_here";

export interface Estimate {
  seconds: number;
  /** "test" = the engine's own test here; "past" = this computer's past results */
  basis: "test" | "past";
  n?: number;
}

export interface SetupOffer {
  /** "Adds video clips." */
  adds: string;
  size_gb: number | null;
  time_s: number | null;
  free_gb: number | null;
  free_after_gb: number | null;
  /** true only where today's consent-gated set-up flow covers the ability */
  can_setup: boolean;
  /** why the button is off, when it is */
  note: string | null;
  /** false = the download is bigger than the free space (flow 4) */
  fits?: boolean | null;
  /** "Needs 30 GB, you have 12." */
  fit_text?: string | null;
}

export interface MakeAbility {
  id: AbilityId;
  name: string;
  state: AbilityState;
  label: string;
  message: string | null;
  runnable: boolean;
  /** ONE readiness truth (ai_models/readiness): usable, why not, the one fix —
   *  read through lib/readiness readinessOf; absent on an older server */
  readiness?: Readiness | null;
  /** the file sets its modes RUN, besides words (picture_in.module_runs): [] =
   *  words alone, ["image"] = a picture. Shape's ports take words or a
   *  picture, its one mode a picture: [["image"]]. Absent = unknown (ports decide) */
  runs?: string[][] | null;
  estimates: { quick: Estimate | null; best: Estimate | null };
  /** measured seconds to START the engine when it is not loaded; null = loaded or never measured */
  starts: { quick: Estimate | null; best: Estimate | null };
  settings: { quick: Record<string, number | string>; best: Record<string, number | string> };
  setup: SetupOffer | null;
  /** what it needs besides words: See a picture, Listen a sound (p7) */
  needs?: "picture" | "sound" | null;
  /** Film: the engine Quick / Best runs can start a clip from a picture */
  starts_from_picture?: { quick: boolean; best: boolean };
  /** Draw with no local engine runs on the cloud picture engine (Q6) */
  cloud?: boolean;
  /** the user's own engines (from their own files) that passed their test */
  own_engines?: OwnEngine[];
  /** model chips: every READY model of this Module (own ones included,
   *  marked `own`); absent on a server without model chips */
  models?: MakeModel[];
  /** the Module contract (R7): where the Make tab lists it… */
  placement?: "main" | "more" | null;
  position?: number | null;
  /** …the only knobs it shows, what it takes and what it makes */
  user_params?: Record<string, UserParam>;
  /** what it offers of each range format, with the basis; absent on an older
   *  server (the knob's own `range` is then all there is) */
  format_bounds?: Record<string, FormatBounds>;
  /** the Module's ports as data: a port's file plays ONE role, or (a reference
   *  port) one of several roles */
  ports?: Record<string, { media: string; required: boolean; role?: string; roles?: string[];
    /** Studio only (lib/studio-graph STUDIO_INPUTS): the run reads the item into the step's words */
    reads?: boolean }>;
  output?: string | null;
  /** what it DOES — the mode registry's variants of its modes ("music", "speech" …);
   *  behaviour keys on this, never on the Module's id. Absent on an older server */
  variants?: string[];
  /** its models installed and proven here that WAIT for room on the graphics card
   *  (same chip shape): listed, never a pin now. Absent on an older server */
  waiting_models?: MakeModel[];
  /** the node it is in Studio, by what it does (the mode registry's node_word:
   *  "Image", "Music" …); null = its own name. Absent on an older server */
  node?: string | null;
  /** how many results one make may ask for (Draw's count, Film's, …; owner
   *  2026-11-03) — empty when it makes one */
  counts?: number[];
  /** true = one of the eight Modules with code of their own */
  seed?: boolean;
  /** picture-in (owner 2026-11-04): the files it takes ("image", "audio" …),
   *  from its modes, when-modes and ports; absent on an older server */
  takes?: string[];
  /** what it does with a picture (Make's groups), null when it takes none */
  picture_group?: PictureGroup | null;
}

/** One of Make's picture groups: "Alter this picture", "Animate it" … */
export interface PictureGroup {
  id: string;
  label: string;
}

export interface OwnEngine {
  id: string;
  /** the name the user's file has */
  name: string;
  family: string | null;
}

/** One READY model of a Module, as Make's chip row offers it. */
export interface MakeModel {
  /** the engine id (what `engine` / `engines` take) */
  id: string;
  name: string;
  family: string | null;
  /** added from the user's own files */
  own: boolean;
  /** out of okuro's picks for this Module; a chip still runs it */
  benched: boolean;
  /** a paid route */
  paid: boolean;
  /** what the paid route costs, in the server's words (never a number);
   *  null = unknown — today always null (okuro holds no per-call price) */
  price: string | null;
  /** picture-in: the files this model takes (its Recipe's modes) */
  takes?: string[];
}

/** One model's part of a several-model estimate (POST /api/make/estimate). */
export interface ModelEstimate {
  model: string;
  name: string;
  /** the make itself, load not included; null = never measured */
  seconds: number | null;
  /** where the time comes from, in the server's words ("from your last 4
   *  runs of this model; load time unknown") — shown as written */
  basis: string | null;
  /** loading the model first; null counts as 0 in the sum (basis then says so) */
  load_s: number | null;
  /** a paid route's cost in the server's words; null = free or unknown */
  price: string | null;
}

/** POST /api/make/estimate with `engines`: the sum (one load per model) and each part. */
export interface ManyEstimate {
  /** every model's make plus one load each; null when any model's time is unknown */
  seconds: number | null;
  /** the server's words for the sum (names any unknown model or unmeasured load) */
  basis: string | null;
  per_model: ModelEstimate[];
  /** the settings each make carries (model shelf M2: a Made item's own —
   *  Draw's `count` is the results one make gives) */
  settings?: Record<string, number | string>;
}

/** Results of one make with several models: same words, one seed. */
export interface CompareRef {
  group: string;
  /** this one's place among the models */
  index: number;
  total: number;
}

export type PictureShape = "square" | "portrait" | "landscape" | "tall" | "wide";
export const PICTURE_COUNTS = [1, 2, 4, 8, 16, 32] as const;
export type PictureCount = (typeof PICTURE_COUNTS)[number];

/** Draw's choices: picture shapes (size on a 1-megapixel engine) and counts. */
export interface DrawOptions {
  shapes: { id: PictureShape; label: string; width: number; height: number }[];
  counts: number[];
  default: { shape: PictureShape; count: number };
}

/** A file dropped on Make, kept as an input (never listed in Made). */
export interface MakeInput {
  id: string;
  kind: "picture" | "sound";
  name: string;
  url: string;
  /** what the file IS for a Studio wire (a clip …) — the server's
   *  media/file_media; absent from an older server */
  media?: string | null;
  /** the other port media it fits (a two-tone picture: a mask port) */
  fits?: string[];
}

export type JobState = "waiting" | "running" | "done" | "failed" | "cancelled";

export interface MakeJob {
  id: string;
  ability: AbilityId;
  words: string;
  quality: "quick" | "best";
  settings: Record<string, number | string | null>;
  state: JobState;
  message: string;
  pct: number | null;
  /** requests ahead of this one in line */
  ahead: number;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  wall_s: number | null;
  asset_ids: string[];
  error: string | null;
  from_asset: string | null;
  mode: "new" | "again" | "more" | "longer" | "compare" | "change" | "edit" | "extend" | "views";
  /** change / edit: what the way does, in plain words */
  says?: string | null;
  /** model shelf M1: the model that runs and why */
  pick?: ModelPick | null;
  /** one make of a several-model compare, when the server says so */
  compare?: CompareRef | null;
  /** what the model gets, once the run's prompt step made it — null before,
   *  or when it gets the words as typed */
  model_words?: string | null;
  /** Make views: this job's view of its set (server media/views.record_of) */
  views?: MakeJobViews | null;
}

/** One view of a Make views set, as a job carries it. */
export interface MakeJobViews {
  set: string;
  index: number;
  total: number;
  /** okuro's frame: the subject's own side */
  side: number;
  height: number | null;
  mechanism: "repeat" | "chain";
  label: string;
  sides?: number[];
  of?: string;
  cast?: string | null;
}

/** The time a job still takes (GET /api/make/running): the server's stored
 *  estimate and its basis minus what is done; `seconds` null = never
 *  measured here — never invented. */
export interface TimeLeft {
  seconds: number | null;
  basis: string | null;
}

/** One item of a running job: one request of a make, one row of a list run. */
export interface RunningItem {
  /** unique per item: the Make job id, or "<job id>/<n>" for one picture of a
   *  make of several (owner 2026-11-17: one square per picture) */
  key: string;
  /** the Make job this item belongs to — what Retry, Skip and Remove act on
   *  (absent from an older server: then `key` is the job) */
  job?: string;
  /** 1-based place in its job */
  n: number;
  words: string;
  /** what the model gets, only when it differs from `words` */
  model_words: string | null;
  /** the model's name, when okuro knows it */
  model: string | null;
  state: string;
  /** its own progress: done 100, running its percent (null = not said), ahead 0,
   *  not made null */
  pct: number | null;
  message: string | null;
  asset_id: string | null;
  /** a list run's (or a take's) prompt step for this item (owner 2026-11-06:
   *  writing prompt → prompt ready → checking → checks pass): being written
   *  now, written (its check still ahead, or no check in this mode), being
   *  checked (an isolation's check), written and checked ("passed"), refused
   *  before it was made; null = not reached yet, or no separate step (a make
   *  writes it inside its own run) */
  prompt?: "writing" | "written" | "checking" | "passed" | "refused" | null;
  /** a failed item: why, as okuro recorded it — null on every other item,
   *  and on a failed one okuro kept no reason for */
  error?: string | null;
  /** a failed make: Retry, recommended or not (owner decision 5ccd6f35: a
   *  permanent failure does not recommend it, except a cause fixed outside);
   *  null = not offered here (a list row, a test) */
  retry?: RetryOffer | null;
  /** waiting for GPU room (a queue state, not a failure): what it waits for */
  gpu_wait?: string | null;
  /** owner 2026-11-04: it can be skipped now (still in line, never made) */
  skip?: boolean;
  /** a take the owner paused (waits for Resume) */
  paused?: boolean;
  /** a list run's row: its index in the run (Skip / Retry name it) */
  row?: number;
  /** owner 2026-11-06: when it passed each step (UTC ISO) — its prompt being
   *  written, ready, being checked, kept (checks passed, or ready where nothing
   *  checks), and its picture in line, begun, ended */
  times?: Partial<Record<"writing" | "written" | "checking" | "kept" | "queued" | "started"
    | "finished", string>>;
}

/** What the owner can do with a job's bar now (the server says, owner 2026-11-04). */
export type JobAction = "pause" | "resume" | "cancel" | "remove";

/** Research before writing (owner 2026-11-03): one term of the words, as the
 *  research chip shows it — its latest round reused, or new (to look up). */
export interface ResearchTerm {
  term: string;
  key: string;
  state: "stored" | "new";
  /** the latest round of a stored term */
  round: number | null;
  brief: string | null;
}

/** What the research chip shows (POST /api/make/research, a More of this
 *  prefill, a list run's proposal). */
export interface ResearchView {
  terms: ResearchTerm[];
  /** normal mode searches new terms on its own; an isolation only ticked ones */
  auto: boolean;
  where: string;
  /** "Research again for more detail?" when a term was researched already */
  ask: string | null;
  stored?: number;
  new?: number;
  /** GET only: false = the finder was never asked for these words (no terms yet) */
  asked?: boolean;
}

/** A make's research choice: the terms, the new ones to look up, the stored
 *  ones to research again (a new round). */
export interface ResearchChoice {
  terms: string[];
  search: string[];
  deepen: string[];
}

/** "More of this" (owner 2026-11-03): its dialog, prefilled from a Made item. */
export interface MorePrefill {
  id: string;
  ability: AbilityId;
  /** the person's ORIGINAL words */
  words: string;
  quality: "quick" | "best";
  settings: Record<string, number | string | null>;
  /** the model that made it (pinned) */
  model: { id: string | null; name: string; cloud: boolean };
  /** the Recipe version that made it (pinned), when the record names one */
  recipe: { id: string; version: number } | null;
  levers: Record<string, number | string | boolean>;
  kind: string | null;
  /** notes the item already carries (kept) */
  notes: string[];
  /** whether a note can be worked into the words; else why not */
  can_note: boolean;
  note_why: string | null;
  counts: number[];
  says: string;
  /** the research chip of its words (nothing searched yet) */
  research?: ResearchView | null;
  /** the original's count — what Open in Make fills in (More asks its own) */
  count?: number | null;
  /** the camera the result was asked for (camera v1), or null: Open in Make restores the control from it */
  camera?: CameraRequest | null;
}

/** What "More of this" queued: the first job, every job, the takes' group. */
export interface MoreAnswer extends MakeJob {
  jobs: MakeJob[];
  more: { group: string; total: number } | null;
  says?: string;
}

/** Retry on a failed make: whether okuro recommends it, and why in words. */
export interface RetryOffer {
  recommended: boolean;
  says: string;
}

/** One job of Make, read back from the server: a make (one request, or one
 *  make of several models) or a Prompt Set list run. */
export interface RunningJob {
  key: string;
  kind: "make" | "list";
  module: string;
  module_name: string;
  description: string;
  total: number;
  done: number;
  failed: number;
  cancelled: number;
  state: string;
  /** one progress figure for the whole job, 0–100 */
  pct: number;
  /** what it does now; null when finished */
  now: string | null;
  /** null when nothing is left */
  time_left: TimeLeft | null;
  started_at: string | null;
  finished_at: string | null;
  items: RunningItem[];
  /** the make jobs still waiting or running (Cancel) */
  job_ids: string[];
  /** a make of several models: its compare group (Open in Made) */
  compare: string | null;
  /** a list run: its id (Open in Made: the run's group) */
  run: string | null;
  /** every prompt is checked before it is kept (an isolation): the squares
   *  show "Checking" and "Checks pass" */
  checks?: boolean;
  /** the owner paused it: nothing new starts until Resume */
  paused?: boolean;
  /** a list run whose job ended without finishing: why — Resume or Cancel */
  stopped?: string | null;
  /** the controls that apply now; absent = an older server (Cancel while active) */
  actions?: JobAction[];
}

/** GET /api/make/running — every job of Make, oldest first. `now` is the
 *  server's clock: the page keeps the last one as its next `done_since`. */
export interface RunningJobs {
  now: string;
  jobs: RunningJob[];
}

/** POST /api/make with 2+ `engines`: one job per model, one compare group. */
export interface CompareAnswer {
  jobs: MakeJob[];
  compare: { group: string; total: number };
}

export interface MakeState {
  abilities: MakeAbility[];
  jobs: MakeJob[];
  draw?: DrawOptions;
  /** picture-in: the groups Make shows once a picture is chosen, in order */
  picture_groups?: PictureGroup[];
}

/** The 409 body when an ability cannot run now — the inline set-up card. */
export interface NotReadyDetail {
  state: AbilityState;
  label: string;
  message: string | null;
  ability: AbilityId;
  name: string;
  setup: SetupOffer | null;
  /** the Module's ONE readiness truth, when the page has it (GET /api/make) */
  readiness?: Readiness | null;
}

export type MadeFilter =
  | "all" | "pictures" | "clips" | "voice" | "music" | "text" | "3d" | "other";
export type MadeKind = "picture" | "clip" | "voice" | "music" | "text" | "3d";

/** The two ways behind a Made card's one "Change" entry (owner decision C):
 *  `change` = Change it (the note worked into the words, same seed), `edit` =
 *  Edit this (the result + the note to the live Edit of its kind). */
export type ChangeAction = "change" | "edit";
export interface ChangeWay {
  action: ChangeAction;
  /** what this way does, in plain words */
  says: string;
}

/** A result okuro made for its OWN use from an item (D10 = B): kept and reused,
 *  shown on its source, never in Made. */
export interface DerivedItem {
  id: string;
  kind: string;
  /** how it was made: "frame", "module:<id>" */
  way: string;
  /** in the source's words: "words, made by Listen" */
  label: string;
  url: string;
  made_at: string | null;
}

/** The camera of a Made result as its card shows it (server: made._camera_view). */
export interface MadeCamera {
  requested: Record<string, unknown>;
  sentence: string;
  sent: { attr: string; sent: unknown; badge: string; note: string; text: string | null }[] | null;
  checked: {
    outcome: string; tries: number; ok: boolean; missing: string[];
    competing: { attr: string; phrase: string; own?: boolean }[]; notice?: string;
  } | null;
}

export interface MadeItem {
  id: string;
  kind: MadeKind;
  /** what the file IS for a Studio wire: image, video, audio, text or 3d —
   *  the server's media/file_media */
  media?: string | null;
  /** the other port media it fits, from its stored pixel facts (a two-tone
   *  picture fits a mask port) — never what it is */
  fits?: string[];
  mime: string | null;
  byte_size?: number | null;
  width?: number | null;
  height?: number | null;
  file_type?: string | null;
  /** a few words that say what it is: "red fox running clip" */
  name: string;
  words: string | null;
  ability: AbilityId | null;
  ability_name: string | null;
  duration_s: number | null;
  made_at: string | null;
  wall_s: number | null;
  quality: "quick" | "best" | null;
  has_recipe: boolean;
  can_again: boolean;
  can_longer: boolean;
  url: string;
  text?: string;
  /** thumbs up (1) / down (-1); a bounded signal for Auto (p6) */
  rating?: number | null;
  /** okuro knows which engine made it, so a thumb can teach Auto */
  can_rate?: boolean;
  /** the owner's own words on this one (R5) — read with the rating as a verdict */
  comment?: string | null;
  /** the judge sheet's taps and tags on it (lib/judge-api, `meta.judge`) */
  judge?: { criteria?: Record<string, "good" | "ok" | "poor">; tags?: string[]; at?: string } | null;
  /** what it was made from: the picture See looked at / Shape built from,
   *  the recording Listen wrote down (p7) */
  made_from?: { id: string; kind: string; name: string; url: string; mime: string | null } | null;
  /** what the model got, when it was not the user's words as typed: the
   *  Recipe's translator made it (okuro-produce P2), or the Recipe's rewrite */
  model_words?: string | null;
  /** the Recipe's translator made `model_words` */
  translated?: boolean;
  /** advisory prompt adaptations saved with this generation */
  generation_comments?: { stage: "translation" | "review"; text: string }[];
  /** what the run was asked for, in words ("9 seconds · 3 hops"); absent = made at the Recipe's own default */
  format_label?: string;
  /** camera v1: what was asked (`requested`, its `sentence`), what the model got per setting
   *  (`sent`, each with its badge) and what the check said (`checked`: outcome, and for a
   *  conflict the `notice`). Absent when no camera was set. */
  camera?: MadeCamera | null;
  /** what the one "Change" entry offers; empty or absent = no entry */
  change_ways?: ChangeWay[];
  /** a re-run of an earlier result: which one, the note, every note it carries */
  tweak?: {
    of: string | null;
    group: string | null;
    words: string | null;
    changes?: string[];
  } | null;
  /** Prompt Sets P5: every row of a run said yes to that this result fills
   *  (read from the run's rows, newest run first); empty = in no group */
  set_groups?: { run: string; row: number }[];
  /** the model that made it — the server's ONE reader (make.model_named,
   *  model shelf M2): every page names a result's model from this, never
   *  from `pick` */
  model?: MadeModel | null;
  /** false = isolated work (okuro.extensions): never offered to chat */
  can_chat?: boolean;
  /** model chips: WHY okuro chose its model (meta.run.pick) */
  pick?: MadePick | null;
  /** model chips: one result of a make with several models */
  compare?: CompareRef | null;
  /** the user's Made folder it sits in (media/made_folders); null = in none */
  folder_id?: string | null;
  /** inside an isolation: normal okuro's result, read through (media/made_scope) —
   *  shown and used to make something new, never changed here (a write answers
   *  409 read_only_normal) */
  from_scope?: "normal";
  read_only?: boolean;
}

/** One of the user's Made folders (GET /api/made/folders). `count` = the
 *  results directly in it, `total` = in it and every folder below it,
 *  `latest` = when the newest of those was made (null: none). */
export interface MadeFolder {
  id: string;
  name: string;
  parent_id: string | null;
  sort: number;
  count: number;
  total?: number;
  latest?: string | null;
  /** the models that made its results (and its folders'), most first, each
   *  named as every page names it */
  models?: { name: string; count: number }[];
}

/** Made's `folder` view arg for a folder AND every folder below it
 *  (media/made_folders.DEEP). */
export const DEEP_FOLDER = "tree:";

/** Made's `folder` view arg for one run's results (media/made_folders.RUN):
 *  RUN_SCOPE + the run's key. */
export const RUN_SCOPE = "run:";

/** A run as Made's list shows it (owner 2026-11-17): by its neutral name —
 *  never a model's (media/run_names); every run of several results. */
export interface MadeRunEntry {
  /** "<kind>:<ref>" — as MadeRun.key */
  key: string;
  kind: MadeRunKind;
  name: string;
  count: number;
  /** when its newest result was made (UTC) */
  latest: string | null;
}

/** The tree beside Made's grid: folders, Runs, and how many results are in
 *  all / in no folder. */
export interface MadeFolders {
  folders: MadeFolder[];
  runs: MadeRunEntry[];
  all: number;
  none: number;
}

/** GET /api/made/runs/{key}/details — one run: its name, its models, the
 *  prompts it used (each reusable: `from` = the result "Open in Make" fills
 *  the box from). */
export interface MadeRunDetails {
  key: string;
  kind: MadeRunKind;
  /** the kind in the person's words ("test batch", "Make" …) */
  kind_words: string;
  name: string;
  made_at: string | null;
  first_at: string | null;
  count: number;
  models: (MadeModel & {
    count: number;
    /** how many at each quality ("quick", "best") */
    quality: Record<string, number>;
    /** the Recipe versions it ran */
    versions: number[];
  })[];
  prompts: { words: string; count: number; from: string; ability: string | null }[];
}

/** The model that made a Made result: its id and name; the cloud route as the
 *  record says (`cloud`); `id` null = the record names no model, and `name`
 *  then says so in plain words — never a guessed name. */
export interface MadeModel {
  id: string | null;
  name: string;
  cloud: boolean;
}

/** Which model made a result, and why — the record's pick with its words. */
export interface MadePick {
  model: string;
  /** null on the cloud picture route */
  name: string | null;
  rule: string;
  says: string;
}

/** One Prompt Set run as its Made group card shows it (GET /api/made `groups`). */
export interface SetGroupSummary {
  run: string;
  state: "running" | "paused" | "done" | "failed" | "cancelled" | (string & {});
  module: string;
  /** the kind the run's Module makes (its output type), read from data */
  output: string | null;
  /** rows said yes to */
  count: number;
  /** every row of the run */
  total: number;
  /** distinct results so far */
  results: number;
  failed: number;
  /** the frozen Prompt's words and sets */
  prompt: Pick<PromptModel, "segments" | "sets">;
  made_at: string | null;
}

/** What a Made item IS on a Studio wire (media/made MEDIA): a mask or a depth
 *  map is a picture a Module made as one. */
export type MadeMedium = "image" | "video" | "audio" | "text" | "3d" | "mask" | "depth";

/** One calendar day of a view, in list order: `n` items from the sum of the runs before it. */
export interface MadeDayRun {
  /** the viewer's day, YYYY-MM-DD ("" = no time known) */
  day: string;
  n: number;
}

export interface MadeList {
  items: MadeItem[];
  counts: Record<MadeFilter, number>;
  total: number;
  filters: { id: MadeFilter; label: string }[];
  /** with `index`: how many items each kind holds in the view (absent on an older server) */
  media?: Partial<Record<MadeMedium, number>>;
  /** with `index`: the view cut by the viewer's day, in list order */
  days?: MadeDayRun[];
  /** one summary per run an item of this page belongs to */
  groups?: Record<string, SetGroupSummary>;
}

/** What one click made, as a kind: a Make job, "More of this", a several-model
 *  make, a list run, a model's test batch — or a result with no run link (a
 *  run of one). */
export type MadeRunKind = "job" | "more" | "compare" | "list" | "batch" | "item";

/** One RUN of Made (media/made_runs): its models in its order, its first
 *  results, and a marker for the rest. */
export interface MadeRun {
  /** "<kind>:<ref>" — the run's id in every /api/made/runs call */
  key: string;
  kind: MadeRunKind;
  /** the job's / take group's / compare group's / list run's / test batch's id */
  ref: string;
  /** its neutral name (a run of several results; media/run_names), else null */
  name: string | null;
  /** when its newest result in this view was made */
  made_at: string | null;
  /** its results in this view */
  count: number;
  /** how many it asked for, when its link says (a take's total, a compare's models) */
  total: number | null;
  /** its models in its order, each named as its results are, with how many */
  models: (MadeModel & { count: number })[];
  /** its first results, in its order (model, then the run's own order) */
  items: MadeItem[];
  /** the marker for the rest (GET /api/made/runs/{key}?cursor=); null = all shown */
  next: string | null;
  /** a list run's own summary (its words and sets); null otherwise */
  group: SetGroupSummary | null;
}

/** GET /api/made/runs — one page of runs, newest first (a keyset cursor). */
export interface MadeRunsPage {
  runs: MadeRun[];
  next: string | null;
  runs_total: number;
  /** results in the view */
  total: number;
  /** the lightbox's sequence length (a result in two runs counts twice) */
  entries: number;
}

/** GET /api/made/runs/{key} — one run's next results. */
export interface MadeRunItems {
  key: string;
  count: number;
  items: MadeItem[];
  next: string | null;
}

/** One place in Made's sequence: a result, in a run. */
export interface MadeAt {
  run: string;
  id: string;
}

/** GET /api/made/sequence — the lightbox's place in the WHOLE view. */
export interface MadeSequence {
  /** null = the view does not show this result */
  index: number | null;
  total: number;
  at?: MadeAt;
  prev?: MadeAt;
  next?: MadeAt;
  run?: { key: string; kind: MadeRunKind; index: number; count: number };
  runs?: { index: number; count: number; prev: MadeAt; next: MadeAt };
}

/** What Made's grid shows: the kind, the words, a folder or a run (folder RUN_SCOPE + key). */
export interface MadeViewArgs {
  filter?: MadeFilter;
  q?: string;
  folder?: string;
  tries?: string;
  /** inside an isolation: its own results only (the viewer's "Hide from normal") */
  own?: 1;
}

/** GET /api/made/groups/{run}: the run's results, in row order, each once. */
export interface SetGroupItems {
  group: SetGroupSummary;
  items: MadeItem[];
}

/** A make with several models as Made reads it (model chips). */
export interface CompareSummary {
  group: string;
  /** how many models the make ran on */
  total: number;
  module: string;
  /** the one seed every model used */
  seed: number | null;
  made_at: string | null;
}

/** GET /api/made/compare/{group}: its results in the models' order, each with its pick. */
export interface CompareGroupItems {
  group: CompareSummary;
  items: MadeItem[];
}

/** A format value as the Module's row holds it. */
export type FormatScalar = number | string;
/** One value a format offers: the row's raw value, or (model shelf M4a) the
 *  value with the server's own words for it ("5 seconds", "portrait"). The
 *  client shows the server's label as given and never builds one. */
export type FormatValue = FormatScalar | { value: FormatScalar; label: string };

/** One of a Module's own formats (GET /api/make/from/{id}/formats). */
export interface ResultFormat {
  /** the knob's name in the Module's row */
  param: string;
  kind: "choice" | "range";
  values?: FormatValue[];
  range?: [number, number];
  default?: FormatScalar;
  label?: string;
  /** the result's own value */
  current: FormatScalar | null;
}

/** GET /api/make/from/{id}/formats (model shelf M5). */
export interface FormatsAnswer {
  module: string | null;
  formats: ResultFormat[];
  current: Record<string, FormatScalar | null>;
  /** "Re-make as <format>" and its sentence; null = it cannot (see `why`) */
  remake: { action: string; says: string } | null;
  why: string | null;
  /** a LIVE Module can keep the picture and extend it */
  extend_available: boolean;
  extend?: { action: string; module: string; label: string | null; formats: string[]; says: string };
}

function qs(p: Record<string, string | number | undefined | null>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(p)) if (v !== undefined && v !== null && v !== "") sp.set(k, String(v));
  const s = sp.toString();
  return s ? `?${s}` : "";
}

/** Make's switch "Write prompts locally" (inference/prompt_assistant). */
export interface PromptAssistantState {
  /** the isolation that always writes locally; null = normal okuro */
  isolated: string | null;
  on: boolean;
  /** the registered model, null while none can write */
  model: { id: string; name: string } | null;
  /** registered, but it cannot write any more */
  missing: string | null;
}

export const makeApi = {
  state: () => api<MakeState>("/api/make"),
  promptAssistant: () => api<PromptAssistantState>("/api/make/prompt-assistant"),
  setPromptAssistant: (on: boolean) =>
    api<PromptAssistantState>("/api/make/prompt-assistant", { method: "PUT", body: JSON.stringify({ on }) }),
  estimate: (p: {
    ability: AbilityId;
    quality: "quick" | "best";
    words?: string;
    seconds?: number;
    /** a dropped file's id (Listen's time grows with its length) */
    input?: string;
    /** Draw: picture shape, pictures per run, one of the user's own engines */
    shape?: PictureShape;
    count?: number;
    engine?: string;
  }) =>
    api<{
      seconds: number | null;
      basis: string | null;
      start_seconds: number | null;
      settings: Record<string, number>;
    }>(
      `/api/make/estimate${qs(p)}`,
    ),
  /** The time of one make with several models: each model's part and the
   *  sum, one load per model (model chips). */
  estimateMany: (body: {
    ability: AbilityId;
    quality: "quick" | "best";
    words?: string;
    input?: string;
    shape?: PictureShape;
    count?: number;
    engines: string[];
    /** model shelf M2: time "Try other models" on this Made item — its own
     *  request decides the words, settings and quality */
    from_asset?: string;
  }) => api<ManyEstimate>("/api/make/estimate", { method: "POST", body: JSON.stringify(body) }),
  submit: (body: {
    words: string;
    ability: AbilityId;
    quality: "quick" | "best";
    /** numbers, plus `image` (a dropped file's or a Made picture's id: See,
     *  Shape, a clip's starting picture) / `audio` (a dropped recording) */
    settings?: Record<string, number | string>;
    /** the one model chip that is on (any of MakeAbility.models): a pin */
    engine?: string;
    /** model shelf M1/M4: the kind the user set on the kind chip (an id of
     *  the Module's confirmed kinds); absent = okuro guesses it */
    kind?: string;
    /** the research chip's choice; absent = okuro decides */
    research?: ResearchChoice;
    /** Open in Make (owner 2026-11-04): the Made result the box was filled
     *  from — the server pins its Recipe version while `engine` is its model */
    from_asset?: string;
    /** the levers of that Recipe version (sent only while it is pinned) */
    lever_values?: Record<string, number | string | boolean>;
    /** camera v1: only what the person set; absent = no camera, a request as before */
    camera?: CameraRequest;
  }) => api<MakeJob>("/api/make", { method: "POST", body: JSON.stringify(body) }),
  /** The camera's shared vocabulary and the 26-shot library (model-neutral). */
  cameraVocab: () => api<CameraVocab>("/api/make/camera"),
  /** What a camera will say, and per setting how the model takes it (the Recipe's own data). */
  cameraRead: (body: { ability: AbilityId; engine?: string; camera: CameraRequest }) =>
    api<CameraReadback>("/api/make/camera/read", { method: "POST", body: JSON.stringify(body) }),
  /** The same words with 2+ models: one job each, one shared seed, one
   *  compare group (model chips; ask first before calling this). */
  compare: (body: {
    words: string;
    ability: AbilityId;
    quality: "quick" | "best";
    settings?: Record<string, number | string>;
    engines: string[];
    kind?: string;
    research?: ResearchChoice;
    camera?: CameraRequest;
  }) => api<CompareAnswer>("/api/make", { method: "POST", body: JSON.stringify(body) }),
  /** Keep a dropped picture / sound / video as an input for Make. */
  input: (file: File) => {
    const fd = new FormData();
    fd.append("file", file, file.name);
    return api<MakeInput>("/api/make/input", { method: "POST", body: fd });
  },
  /** again / more / longer from a Made item; change / edit take the note. */
  fromItem: (assetId: string, action: "again" | "more" | "longer" | ChangeAction, note?: string) =>
    api<MakeJob>(`/api/make/from/${encodeURIComponent(assetId)}?action=${action}`, {
      method: "POST",
      ...(note !== undefined ? { body: JSON.stringify({ note }) } : {}),
    }),
  /** "Try other models" on a Made item (model shelf M2): its words, settings
   *  and seed on each of `engines` — one new compare group, the item itself
   *  first (index 0). Ask first (estimateMany `from_asset`) before calling this. */
  tryModels: (assetId: string, engines: string[]) =>
    api<CompareAnswer>(`/api/make/from/${encodeURIComponent(assetId)}?action=compare`, {
      method: "POST",
      body: JSON.stringify({ engines }),
    }),
  /** Model shelf M5: the result's Module's own formats, its values, whether
   *  it can be re-made in another and whether a live Module can extend it. */
  formats: (assetId: string) =>
    api<FormatsAnswer>(`/api/make/from/${encodeURIComponent(assetId)}/formats`),
  /** "Re-make as <format>": the same words and seed on the same model, a new
   *  result in the asked format ({param: value}); the note is optional. */
  remake: (assetId: string, format: Record<string, FormatScalar>, note?: string) =>
    api<MakeJob>(`/api/make/from/${encodeURIComponent(assetId)}?action=change`, {
      method: "POST",
      body: JSON.stringify({ format, ...(note ? { note } : {}) }),
    }),
  /** "Keep the picture, extend it" to the asked format (only while
   *  `extend_available`; the server answers 404 otherwise). */
  extend: (assetId: string, format: Record<string, FormatScalar>) =>
    api<MakeJob>(`/api/make/from/${encodeURIComponent(assetId)}?action=extend`, {
      method: "POST",
      body: JSON.stringify({ format }),
    }),
  jobs: () => api<{ jobs: MakeJob[] }>("/api/make/jobs"),
  /** Make's jobs across both job systems; finished ones only since `done_since` */
  running: (doneSince?: string | null) =>
    api<RunningJobs>(`/api/make/running${qs({ done_since: doneSince ?? undefined })}`),
  job: (id: string) => api<MakeJob>(`/api/make/jobs/${encodeURIComponent(id)}`),
  cancel: (id: string) =>
    api<{ cancelled: boolean }>(`/api/make/jobs/${encodeURIComponent(id)}/cancel`, {
      method: "POST",
    }),
  /** "More of this": its dialog, prefilled from the Made item */
  morePrefill: (assetId: string) =>
    api<MorePrefill>(`/api/make/from/${encodeURIComponent(assetId)}/more`),
  /** "More of this": the same model and Recipe version, an optional note,
   *  1–32 results — each its own job, Made item and prompt */
  /** the research chip of these words: their terms, stored or new (nothing searched); may ask
   *  the writer to find them — sent only for words the person typed (class A11) */
  research: (words: string) =>
    api<ResearchView>("/api/make/research", { method: "POST", body: JSON.stringify({ words }) }),
  /** the same chip READ ONLY: the terms already found for these words (`asked` false = never
   *  asked) — what the box reads for words it restored; no writer is asked, nothing is stored */
  researchStored: (words: string) =>
    api<ResearchView>(`/api/make/research?words=${encodeURIComponent(words)}`),
  more: (assetId: string, body: {
    note?: string; count: number; research?: ResearchChoice;
    /** "new prompts": the takes are a new set, never the remembered prompts */
    fresh?: boolean;
  }) =>
    api<MoreAnswer>(`/api/make/from/${encodeURIComponent(assetId)}?action=more`, {
      method: "POST", body: JSON.stringify(body),
    }),
  /** the SAME request of a failed make again — the answer is the new job */
  retry: (id: string) =>
    api<MakeJob>(`/api/make/jobs/${encodeURIComponent(id)}/retry`, { method: "POST" }),
  /** stop a list run: its job and every row not made yet (made rows stay) */
  cancelRun: (runId: string) =>
    api<{ cancelled: number; state: string }>(
      `/api/prompt-sets/runs/${encodeURIComponent(runId)}/cancel`, { method: "POST" }),
  // ── the owner's controls on a bar (owner decisions 2026-11-04) ──
  /** a make job still in line is not taken until Resume; a running one finishes */
  pause: (id: string) => jobAction<{ paused: boolean }>(id, "pause"),
  resume: (id: string) => jobAction<{ resumed: boolean }>(id, "resume"),
  /** a take still in line leaves it (one being made finishes) */
  skip: (id: string) => jobAction<{ skipped: boolean }>(id, "skip"),
  /** a finished bar's jobs leave the list for good (Made keeps the results) */
  remove: (ids: string[]) =>
    api<{ removed: string[] }>("/api/make/jobs/remove", { method: "POST", body: JSON.stringify({ ids }) }),
  pauseRun: (runId: string) => runAction(runId, "pause"),
  /** a paused or stopped run: one job for exactly the rows still to make */
  resumeRun: (runId: string) => runAction(runId, "resume"),
  removeRun: (runId: string) => runAction(runId, "remove"),
  skipRows: (runId: string, rows: number[]) => runAction(runId, "skip", { rows }),
  /** failed rows made again (the ones named, else every failed row) */
  retryRows: (runId: string, rows?: number[]) => runAction(runId, "retry", rows ? { rows } : {}),
};

function jobAction<T>(id: string, action: "pause" | "resume" | "skip"): Promise<T> {
  return api<T>(`/api/make/jobs/${encodeURIComponent(id)}/${action}`, { method: "POST" });
}

function runAction(runId: string, action: string, body?: Record<string, unknown>) {
  return api<{ state: string }>(`/api/prompt-sets/runs/${encodeURIComponent(runId)}/${action}`, {
    method: "POST", ...(body ? { body: JSON.stringify(body) } : {}),
  });
}

export const madeApi = {
  /** `folder` = a folder id or "none" (in no folder); `tries` = one model's test results */
  list: (p: {
    filter?: MadeFilter; q?: string; limit?: number; offset?: number;
    folder?: string; tries?: string; own?: 1;
    /** Studio's Library (S4): one kind of what an item IS on a wire; `index`
     *  adds the kind chips' counts and the view cut by the viewer's day (`tz`) */
    medium?: MadeMedium; index?: 1; tz?: string;
  }) => api<MadeList>(`/api/made${qs(p)}`),
  get: (id: string) => api<MadeItem>(`/api/made/${encodeURIComponent(id)}`),
  delete: (ids: string[]) => api<{ deleted: string[] }>("/api/made/delete", {
    method: "POST", body: JSON.stringify({ ids }),
  }),
  /** What okuro derived from this item for its own use (a reading's
   *  transcript, a clip's frame) — never listed in Made; its source shows it. */
  derived: (id: string) => api<{ derived: DerivedItem[] }>(`/api/made/${encodeURIComponent(id)}/derived`),
  /** The view as RUNS, a page after `cursor` (media/made_runs). */
  runs: (p: MadeViewArgs & { cursor?: string | null; limit?: number; preview?: number }) =>
    api<MadeRunsPage>(`/api/made/runs${qs({ ...p })}`),
  /** One run's next results, after `cursor` (lazy loading inside its group). */
  runItems: (key: string, p: MadeViewArgs & { cursor?: string | null; limit?: number }) =>
    api<MadeRunItems>(`/api/made/runs/${encodeURIComponent(key)}${qs({ ...p })}`),
  /** One run's details: its name, models and the prompts it used. */
  runDetails: (key: string) =>
    api<MadeRunDetails>(`/api/made/runs/${encodeURIComponent(key)}/details`),
  /** Every result of one run, with its model — what selecting the run takes. */
  runIds: (key: string, p: MadeViewArgs) =>
    api<MadeIds>(`/api/made/runs/${encodeURIComponent(key)}/ids${qs({ ...p })}`),
  /** The lightbox's place in the whole view: N of TOTAL, prev/next, its run. */
  sequence: (at: { id: string; run?: string | null }, p: MadeViewArgs, flat = false) =>
    api<MadeSequence>(`/api/made/sequence${qs({ id: at.id, run: at.run, ...p, ...(flat ? { flat: 1 } : {}) })}`),
  /** A Prompt Set run's Made group: its summary and its results in row order. */
  group: (runId: string) => api<SetGroupItems>(`/api/made/groups/${encodeURIComponent(runId)}`),
  /** A several-model make's group: its summary and its results in the models' order. */
  compareGroup: (group: string) =>
    api<CompareGroupItems>(`/api/made/compare/${encodeURIComponent(group)}`),
  /** 1 = thumbs up, -1 = down, 0 = clear. */
  rate: (id: string, value: number) =>
    api<{ ok: boolean; rating: number | null }>(`/api/made/${encodeURIComponent(id)}/rating`, {
      method: "POST",
      body: JSON.stringify({ value }),
    }),
  /** A free-text note on one result; empty clears it (R5). */
  comment: (id: string, text: string) =>
    api<{ ok: boolean; comment: string | null }>(`/api/made/${encodeURIComponent(id)}/comment`, {
      method: "POST",
      body: JSON.stringify({ text }),
    }),
  /** Bearer-tokenised file URL for <img>/<video>/<audio> src. */
  fileUrl: (item: Pick<MadeItem, "url">) => tokenizeApiSrc(item.url) ?? item.url,
  /** A small preview of a picture or a clip's first frame, about `w` px on
   *  its short side (GET /api/assets/media/{id}/thumb; 404 = none) — from the
   *  item's own file URL, so a made-from picture works the same. */
  thumbUrl: (item: Pick<MadeItem, "url">, w: number) => {
    const url = item.url.replace(/\/file(?=$|\?)/, "/thumb");
    if (url === item.url) return madeApi.fileUrl(item);
    const sep = url.includes("?") ? "&" : "?";
    return tokenizeApiSrc(`${url}${sep}w=${Math.round(w)}`) ?? url;
  },
};

/** What a drop of a folder or a run moves: its results, and the model that
 *  made each (absent = none recorded). */
export interface MadeIds {
  ids: string[];
  models: Record<string, string>;
}

const FOLDERS = "/api/made/folders";
const json = (method: string, body?: unknown) =>
  ({ method, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });

/** The user's own Made folders (media/made_folders). In an isolated scope
 *  every call reads that scope's own folders. */
export const madeFoldersApi = {
  /** `own`: inside an isolation, its own results only (the counts follow the grid) */
  tree: (own = false) => api<MadeFolders>(`${FOLDERS}${qs({ own: own ? 1 : undefined })}`),
  create: (name: string, parentId: string | null) =>
    api<MadeFolder>(FOLDERS, json("POST", { name, parent_id: parentId })),
  rename: (id: string, name: string) =>
    api<{ ok: boolean }>(`${FOLDERS}/${encodeURIComponent(id)}`, json("PATCH", { name })),
  /** null = the top level */
  move: (id: string, parentId: string | null) =>
    api<{ ok: boolean }>(`${FOLDERS}/${encodeURIComponent(id)}`, json("PATCH", { parent_id: parentId })),
  /** its results (and child folders, unless withSubfolders) go to its parent */
  remove: (id: string, withSubfolders = false) =>
    api<{ deleted: string[]; results: number }>(
      `${FOLDERS}/${encodeURIComponent(id)}${qs({ with_subfolders: withSubfolders ? "true" : undefined })}`,
      json("DELETE")),
  /** file results into a folder; null = out of every folder */
  put: (ids: string[], folderId: string | null) =>
    api<{ filed: number }>(`${FOLDERS}/put`, json("POST", { ids, folder_id: folderId })),
  /** the results in a folder and below it, with the model that made each */
  ids: (id: string) => api<MadeIds>(`${FOLDERS}/${encodeURIComponent(id)}/ids`),
};

// ── Prompt Sets (okuro-produce plan 98062cf7; server: media/prompt_sets) ────────────
// The ONE stored model: a Prompt holds the words with sets in them. The chips
// of the Make box and the nodes of a canvas are two views of this shape
// (lib/prompt-sets-graph.ts maps between them).

/** every · random (n = 1 one random, n > 1 each its own) · together · fixed */
export type SetRule = "every" | "random" | "together" | "fixed";

/** One piece of the words: plain text, or the place of a set. Exactly one key. */
export type PromptSegment = { text: string; set?: undefined } | { set: string; text?: undefined };

export interface PromptSetSpec {
  id: string;
  name: string;
  /** a list id: the library's, or one the request carries */
  list: string;
  rule: SetRule;
  n: number;
  /** the item TEXT a fixed set always takes (kept whatever the rule) */
  fixed: string | null;
  /** item text -> weight above 0; only random picks read it */
  weights: Record<string, number>;
}

/** "never `item` of `set` with `with_item` of `with_set`" */
export interface PromptExclusion {
  set: string;
  item: string;
  with_set: string;
  with_item: string;
}

/** The stored Prompt. `layout` is view state only (canvas positions). */
export interface PromptModel {
  name: string;
  module: string | null;
  quality: string | null;
  /** 0 … 2^32-1: which random items are drawn (not the image seed) */
  pick_seed: number;
  segments: PromptSegment[];
  sets: PromptSetSpec[];
  exclusions: PromptExclusion[];
  layout: Record<string, unknown>;
  /** model chips: the models every row runs on (rows × models); absent = okuro picks */
  engines?: string[];
  /** prompt research: look up what the run's phrases mean before writing */
  research?: boolean;
}

/** A Prompt as the Make box saves it (Prompt persistence): the Prompt and
 *  the DRAFT lists its sets read, kept WITH it — never in the library. */
export interface SavedPrompt extends PromptModel {
  drafts: PromptListBody[];
}

export interface StoredPrompt extends PromptModel {
  id: string;
  /** the draft lists kept with the Prompt (absent before Prompt persistence) */
  drafts?: PromptListBody[];
  created_at: string;
  updated_at: string;
}

/** A list as the rules read it, carried in a request body. */
export interface PromptListBody {
  id: string;
  name: string;
  items: string[];
}

export type ListOrigin = "yours" | "ai" | "made";

/** A list of the library (GET /api/prompt-sets/lists). */
export interface PromptListRecord {
  id: string;
  name: string;
  items: string[];
  origin: ListOrigin;
  /** project ids */
  tags: string[];
  /** AI lists: what the person asked for, how many, how many came back */
  request: string | null;
  asked: number | null;
  got: number | null;
  provider: string | null;
  model: string | null;
  /** null = an AI list nobody said "Looks right" to yet */
  checked_at: string | null;
  source_run_id: string | null;
  created_at: string;
  updated_at: string;
  /** P6: archived — out of GET /lists and the drawer, still read by id by old
   *  Prompts and frozen runs. Absent in fixtures written before P6 = false. */
  archived?: boolean;
  /** research before writing (owner 2026-11-03): a run looked up a phrase of
   *  it — its next run asks "Research again for more detail?" */
  researched?: boolean;
  /** When it was archived (the column archived_at); null = live. */
  archived_at?: string | null;
  /** P6, GET /lists only: how many stored Prompts and runs said yes to use it */
  used?: { prompts: number; runs: number };
  /** An AI list after a recreate: the list as it was, which "Undo recreate"
   *  brings back (one step); null or absent = nothing to undo. */
  before_recreate?: ListBeforeRecreate | null;
}

/** The one step a recreate keeps: the items and AI record from before it. */
export interface ListBeforeRecreate {
  items: string[];
  request: string | null;
  asked: number | null;
  got: number | null;
  provider: string | null;
  model: string | null;
  checked_at: string | null;
  /** when the recreate happened */
  at: string;
}

/** POST /lists/ai — the unchecked AI list. */
export interface AiListAnswer {
  id: string;
  items: string[];
  asked: number;
  got: number;
  provider: string | null;
  model: string | null;
  checked_at: null;
}

export type SetValue = string | string[];

export interface ExpandRow {
  index: number;
  /** set id -> its item (a "together" set: its picks) */
  values: Record<string, SetValue>;
  words: string;
}

export interface ExpandFactor {
  set: string;
  name: string;
  rule: SetRule;
  n: number;
  list: string;
  size: number;
  factor: number;
}

export interface ExpandNote {
  kind:
    | "list_missing" | "list_empty" | "list_repeats" | "list_short" | "fixed_missing"
    | "excluded" | "pool_short" | "dropped" | (string & {});
  set: string | null;
  at: Record<string, SetValue>;
  asked: number | null;
  got: number | null;
  /** the server's sentence */
  text: string;
  never?: PromptExclusion;
}

/** POST /expand: the exact rows; count === rows.length. */
export interface Expansion {
  count: number;
  nominal: number;
  excluded: number;
  factors: ExpandFactor[];
  /** the count if every list multiplied */
  cross: number;
  /** the count if lists paired by position */
  pair: number;
  pick_seed: number;
  rows: ExpandRow[];
  notes: ExpandNote[];
}

export interface RunEstimate {
  seconds: number | null;
  per_prompt: number | null;
  /** "models": the total over several models (model chips), one load each */
  source: "version" | "model" | "models" | null;
  runs: number | null;
  /** the basis in words, or the server's "time unknown" sentence */
  basis: string;
}

export interface RunTranslations {
  /** false = this Recipe sends the words as written */
  translator: boolean;
  /** distinct words to translate */
  prompts: number;
  fresh: number | null;
  remembered: number | null;
}

/** POST /runs/propose — what a yes would run. */
export interface RunProposal {
  token: string;
  run: string;
  state: string;
  first: number;
  upto: number;
  /** rows this yes covers */
  count: number;
  /** every row of the run */
  total: number;
  /** rows left after this yes */
  rest: number;
  rows: ExpandRow[];
  module: string;
  quality: string;
  recipe: { id: string; version: number };
  estimate: RunEstimate;
  translations: RunTranslations;
  factors?: ExpandFactor[];
  nominal?: number;
  excluded?: number;
  notes?: ExpandNote[];
  image_seed?: number;
  /** model chips: the models every prompt runs on (`estimate` is then their
   *  total, one load each, with its basis in words) */
  engines?: RunEngine[];
  /** model chips: each model's part — time, load, cost, its pinned Recipe
   *  version and how many rows it makes */
  per_model?: ProposalModel[];
  /** prompt research: the phrases this run looks up before it writes (the
   *  yes covers exactly these), how many are known already, where they go */
  /** camera on Lists: what every row of this run is made with, and how each model takes it */
  camera?: RunCamera | null;
  options?: RunOptions;
  /** the file every row starts from, as the server read it (absent: the run starts from words) */
  start?: RunStart[] | null;
  research?: {
    phrases: string[]; known: number; where: string;
    /** the research chip (owner 2026-11-03): each phrase stored or new … */
    terms?: ResearchTerm[]; auto?: boolean; ask?: string | null;
    lists?: { id: string; researched: boolean }[];
  } | null;
}

/** One model's part of a Prompt Set proposal over several models. */
export interface ProposalModel extends ModelEstimate {
  recipe: { id: string; version: number };
  /** rows this model makes (the prompts) */
  count: number;
}

/** One model of a run with model chips, and the Recipe version it runs. */
export interface RunEngine {
  engine: string;
  name: string;
  recipe_id: string;
  version: number;
}

/** What a single Make sends beside its words, carried by EVERY row of a Lists run (frozen on the run). */
export interface RunOptions {
  camera?: CameraRequest;
  /** the picture's shape and the Module's own knobs, only what differs from the Module's default (never a
   *  count, the engine or the quality: a run keeps its own) — a knob of the start picture too (strength) */
  settings?: Record<string, number | string>;
  /** the file EVERY row starts from, under its port's name: `{ image: <id> }` or `{ audio: <id> }` (a
   *  Made result or a dropped file) — the same picture on every row */
  input?: Record<string, string>;
}

/** The start file of a run, as the ask-first card says it ("Start picture: harbour.png"). */
export interface RunStart {
  port: string;
  asset: string;
  media: string;
  noun: string;
  name: string;
  sentence: string;
}

/** Exactly one of prompt / prompt_id / run. */
export interface ProposeBody {
  prompt?: PromptModel;
  prompt_id?: string;
  run?: string;
  lists?: PromptListBody[];
  module?: string;
  quality?: string;
  limit?: number;
  /** what the run carries beside its words: the camera, the shape, the knobs, the start file (only when set; the rest of a run keeps its own) */
  options?: RunOptions;
}

/** The camera of a proposal: the sentence the owner reads and, per model, how each takes each setting. */
export interface RunCamera {
  requested: CameraRequest;
  sentence: string;
  models: { model: string; name: string;
    attrs: { attr: string; badge: "exact" | "close" | "words" | "none"; note: string; text: string | null }[] }[];
}

export interface RunRow {
  idx: number;
  /** its place in the order the run makes its rows (by model): 1, 2, … */
  n?: number;
  values: Record<string, SetValue>;
  words: string;
  state: "pending" | "queued" | "done" | "failed" | (string & {});
  make_job_id: string | null;
  asset_id: string | null;
  error: string | null;
  /** the owner said yes to this row */
  asked: boolean;
  /** model chips: the model this row runs on */
  engine?: string | null;
  pick?: MadePick | null;
  /** queued / running rows: what its Make job says now (message + percent) */
  live?: { state: string; message: string | null; pct: number | null } | null;
  /** the words its model gets, kept when the run translated them ahead */
  model_words?: string | null;
}

/** GET /runs/{id} and the answer of POST /runs/confirm. */
export interface RunView {
  id: string;
  state: "proposed" | "running" | "paused" | "done" | "failed" | (string & {});
  module: string;
  quality: string;
  recipe_id: string;
  recipe_version: number;
  image_seed: number | null;
  pick_seed: number;
  /** rows said yes to (a prefix) */
  count: number;
  total: number;
  /** one plain line: what a running run is doing right now (null when not running) */
  stage?: string | null;
  states: Record<string, number>;
  rows: RunRow[];
  job_id: string | null;
  /** the Prompt as frozen at the yes (no layout) */
  prompt?: Omit<PromptModel, "layout">;
  /** the list items the run used: from the request, or read from the library */
  lists?: Record<string, { name: string; items: string[]; from?: "request" | "library" | (string & {}) }>;
  /** model chips: the models the rows run on, each with its own live Recipe */
  engines?: RunEngine[];
  /** the time the last yes was shown, and its basis (null = never measured) */
  estimate_s?: number | null;
  estimate_basis?: string | null;
  /** when the owner said yes; when it finished */
  confirmed_at?: string | null;
  finished_at?: string | null;
  /** what the run froze beside its words (the camera, the shape, the knobs) and one plain line for its card */
  options?: RunOptions;
  options_line?: string | null;
}

/** POST /lists/from-group — "Save their <set> as a list" (owner Q2). */
export interface FromGroupBody {
  run_id: string;
  /** the set id whose values become the list */
  set: string;
  /** the ticked results */
  asset_ids: string[];
  name?: string;
  tags?: string[];
}

/** GET /lists/{id}/uses — where a list is used (P6). Delete never refuses;
 *  the Lists page shows this first. */
export interface ListUses {
  list: string;
  /** stored Prompts with a set that reads the list, most recently changed first */
  prompts: {
    id: string;
    name: string;
    /** the names of the sets that read this list */
    sets: string[];
    prompt: Pick<PromptModel, "segments" | "sets">;
    updated_at: string;
  }[];
  /** runs said yes to whose frozen Prompt reads the list, newest first */
  runs: {
    id: string;
    state: SetGroupSummary["state"];
    /** rows said yes to */
    count: number;
    sets: string[];
    prompt: Pick<PromptModel, "segments" | "sets">;
    made_at: string;
  }[];
}

const PS = "/api/prompt-sets";
const post = (body: unknown) => ({ method: "POST", body: JSON.stringify(body) });

export const promptSetsApi = {
  /** Stateless: the exact rows a Prompt writes (stores nothing) — for a Prompt the person changed. */
  expand: (prompt: PromptModel, lists: PromptListBody[] = []) =>
    api<Expansion>(`${PS}/expand`, post({ prompt, lists })),
  /** The same rows for a STORED Prompt, its drafts as the lists — a GET (class A11: a read on open). */
  expandStored: (id: string) => api<Expansion>(`${PS}/expand?prompt=${encodeURIComponent(id)}`),
  /** The stored Prompts, the most recently changed first; `recent` = only that many. */
  prompts: (recent?: number) => api<{ prompts: StoredPrompt[] }>(`${PS}${qs({ recent })}`),
  /** `keepalive`: the save made while the page goes away (Prompt persistence). */
  create: (prompt: PromptModel | SavedPrompt, keepalive = false) =>
    api<StoredPrompt>(PS, { ...post(prompt), ...(keepalive ? { keepalive } : {}) }),
  get: (id: string) => api<StoredPrompt>(`${PS}/${encodeURIComponent(id)}`),
  replace: (id: string, prompt: PromptModel | SavedPrompt, keepalive = false) =>
    api<StoredPrompt>(`${PS}/${encodeURIComponent(id)}`,
      { method: "PUT", body: JSON.stringify(prompt), ...(keepalive ? { keepalive } : {}) }),
  remove: (id: string) =>
    api<{ deleted: string }>(`${PS}/${encodeURIComponent(id)}`, { method: "DELETE" }),

  /** The library; `archived` true = only the archived lists (P6). */
  lists: (tag?: string, archived = false) =>
    api<{ lists: PromptListRecord[] }>(`${PS}/lists${qs({ tag, archived: archived ? "true" : undefined })}`),
  list: (id: string) => api<PromptListRecord>(`${PS}/lists/${encodeURIComponent(id)}`),
  createList: (body: { name: string; items: string[]; tags?: string[] }) =>
    api<PromptListRecord>(`${PS}/lists`, post(body)),
  changeList: (id: string, change: { name?: string; items?: string[]; tags?: string[] }) =>
    api<PromptListRecord>(`${PS}/lists/${encodeURIComponent(id)}`,
      { method: "PUT", body: JSON.stringify(change) }),
  /** Always deletes (owner 2026-11-04): runs keep their own copy; a saved
   *  Prompt's set says its list was deleted. */
  removeList: (id: string) =>
    api<{ deleted: string }>(`${PS}/lists/${encodeURIComponent(id)}`, { method: "DELETE" }),
  /** Out of the library and the drawer; old Prompts and frozen runs still read it (P6). */
  archiveList: (id: string) =>
    api<PromptListRecord>(`${PS}/lists/${encodeURIComponent(id)}/archive`, { method: "POST" }),
  unarchiveList: (id: string) =>
    api<PromptListRecord>(`${PS}/lists/${encodeURIComponent(id)}/unarchive`, { method: "POST" }),
  /** "Make a list with AI": the list comes back unchecked. */
  aiList: (body: { words: string; asked: number; name?: string; tags?: string[] }) =>
    api<AiListAnswer>(`${PS}/lists/ai`, post(body)),
  /** "Recreate": ask the AI again; the new items replace the list's items, it
   *  is unchecked again, and the old ones can come back (undoRecreate). */
  recreateList: (id: string, body: { words: string; asked: number }) =>
    api<PromptListRecord>(`${PS}/lists/${encodeURIComponent(id)}/recreate`, post(body)),
  /** "Undo recreate": the list as it was before its last recreate. */
  undoRecreate: (id: string) =>
    api<PromptListRecord>(`${PS}/lists/${encodeURIComponent(id)}/undo-recreate`, { method: "POST" }),
  /** "Looks right": from now on a run may use this AI list. */
  checkList: (id: string) =>
    api<PromptListRecord>(`${PS}/lists/${encodeURIComponent(id)}/check`, { method: "POST" }),
  /** "Save their <set> as a list": the ticked results' values of one set. */
  fromGroup: (body: FromGroupBody) => api<PromptListRecord>(`${PS}/lists/from-group`, post(body)),
  /** Where a list is used: the stored Prompts and the runs said yes to (P6). */
  listUses: (id: string) => api<ListUses>(`${PS}/lists/${encodeURIComponent(id)}/uses`),

  /** Ask first: what a yes would run. Writes a proposed run, runs nothing. */
  propose: (body: ProposeBody) => api<RunProposal>(`${PS}/runs/propose`, post(body)),
  /** The yes: 409 when anything changed since the proposal. */
  confirm: (token: string, research?: { search: string[]; deepen: boolean }) =>
    api<RunView>(`${PS}/runs/confirm`, post(research ? { token, research } : { token })),
  /** The runs said yes to; `proposed` adds the ones nobody said yes to. */
  runs: (p: { proposed?: boolean } = {}) =>
    api<{ runs: Omit<RunView, "rows" | "states">[] }>(
      `${PS}/runs${p.proposed ? "?proposed=true" : ""}`),
  run: (id: string) => api<RunView>(`${PS}/runs/${encodeURIComponent(id)}`),
};

// ── Model shelf (M1, server: orchestrator/api/model_shelf_api.py) ────────────────────

/** Which model a make would run, and why — Make's own ladder (media/make.pick_for). */
export interface ModelPick {
  /** the engine id */
  model: string;
  /** its name; null on the cloud picture route */
  name: string | null;
  kind: string | null;
  kind_name: string | null;
  kind_by: "user" | "guess" | "unsure";
  /** pin · favourite · suggestion · module */
  rule: string;
  /** the server's own sentence: "<model> — the suggestion for <Module>." */
  says: string;
  skipped?: { rule: string; model: string; why: string }[];
}

export interface PickBody {
  ability: string;
  words?: string;
  quality?: string;
  kind?: string;
  engine?: string;
}

/** One kind of a Module (GET /api/model-shelf/modules/{id}/kinds). */
export interface ShelfKind {
  id: string;
  name: string;
  description: string;
  position?: number;
  confirmed?: boolean;
  /** the owner's favourite model for this kind (an engine id), else null */
  favourite: string | null;
}

/** A Module's kinds: `confirmed` = the owner confirmed this exact list (until
 *  then every make is "kind: unsure"). */
export interface ModuleKinds {
  module: string;
  kinds: ShelfKind[];
  confirmed: boolean;
  /** POST …/kinds/propose: what the language model was asked and gave */
  proposed?: { asked: number; got: number; provider: string | null; model: string | null };
}

/** One good-at line: a sentence of the model's research report, with the
 *  report section it stands in (model shelf M4a; M3 sends plain strings). */
export interface GoodAtLine {
  text: string;
  section: string | null;
  anchor: string | null;
}

/** What a model is good at — only from its linked research report. */
export interface GoodAt {
  lines: (string | GoodAtLine)[];
  /** the linked report (an artifact id), else null */
  report: string | null;
  title: string | null;
  /** the report's page, when the server gives one (model shelf M4a) */
  href?: string | null;
  linked_at: string | null;
  /** the server's sentence instead of lines ("not researched yet"), else null */
  says: string | null;
  /** research reports the records point at, not linked yet */
  found: { report: string; title: string }[];
}

/** One weakness of a model as its Recipe stores it: the sentence and where
 *  it is from (measured 2026-10-20: every stored weakness is {text,
 *  evidence}; a plain string is read too). */
export type Weakness = string | { text: string; evidence?: string | null };

/** One quality's speed, from the ask-first reader: `basis` is the server's words. */
export interface ShelfSpeed {
  seconds: number | null;
  source: string | null;
  runs: number | null;
  basis: string;
}

export interface KindCount {
  kind: string | null;
  /** the kind's name, or the server's "kind not recorded" */
  name: string;
}

/** The pre-adopt code-safety verdict of a model's files (okuro ai_models.safety,
 *  stored per unit at pull): `level` clean | flagged | quarantined, with honest
 *  reasons. A clean scan is necessary, not sufficient. */
export interface ModelSafety {
  level: "clean" | "flagged" | "quarantined";
  reasons: string[];
  pickle_files: string[];
  /** the scanner that ran (e.g. "picklescan"), or null when none was available */
  scanner: string | null;
  scanned_at: string | null;
}

/** What okuro knows about one installed model of one Module (model shelf M3). */
export interface ModelFacts {
  model: string;
  name: string;
  status: string | null;
  own: boolean;
  /** the code-safety scan of this model's files; null = not scanned yet
   *  (pulled before the scan shipped, a backfill fills it) */
  safety?: ModelSafety | null;
  recipe: { id: string; version: number; status: string } | null;
  good_at: GoodAt;
  weaknesses: Weakness[];
  ratings_by_kind: (KindCount & { up: number; down: number })[];
  speed: Record<"quick" | "best", ShelfSpeed>;
  /** Made result ids, newest first */
  last_results: string[];
  benched: boolean;
  /** the kinds this model is the owner's favourite for */
  favourite_for: string[];
  wins_by_kind: (KindCount & { wins: number; thumbs: number; compares: number })[];
}

/** A call the server hands the page to make as it is (a nudge's accept / dismiss). */
export interface ServerCall {
  method: string;
  path: string;
  body?: unknown;
}

/** okuro suggests a favourite (owner decision d4d2e134 (3)); it never switches one. */
export interface Nudge {
  module: string;
  kind: string;
  kind_name: string;
  model: string;
  name: string;
  favourite: string | null;
  wins: number;
  of: number;
  groups: string[];
  /** "X won 3 of 4 compares for illustration — make it your favourite?" */
  says: string;
  accept: ServerCall;
  dismiss: ServerCall;
}

export interface ModuleNudges {
  module: string;
  rule: { wins: number; of: number; dismiss_days: number };
  nudges: Nudge[];
}

/** One Module's shelf in one read (model shelf M4a: GET …/modules/{id}/shelf). */
export interface ModelShelf {
  module: string;
  /** the Module's name */
  name: string;
  kinds: ModuleKinds;
  models: ModelFacts[];
  nudges: ModuleNudges;
}

/** GET /api/model-shelf/models: every installed model, its facts per Module. */
export interface ShelfModels {
  models: {
    model: string;
    name: string;
    modules: (Omit<ModelFacts, "model" | "name"> & { module: string; module_name: string })[];
  }[];
}

/** GET …/good-at/candidates (model shelf M4a): the report's sentences, verbatim. */
export interface GoodAtCandidates {
  module?: string;
  model?: string;
  report?: string | null;
  title?: string | null;
  href?: string | null;
  candidates: GoodAtLine[];
  /** "not researched yet" only when no report exists */
  says?: string | null;
}

/** The owner's pick in one compare group (`picked` null: none yet). */
export interface ComparePick {
  group: string;
  picked: string | null;
  at: string | null;
}

const MS = "/api/model-shelf";
const mod = (id: string) => `${MS}/modules/${encodeURIComponent(id)}`;
const put = (body: unknown) => ({ method: "PUT", body: JSON.stringify(body) });
const del = { method: "DELETE" };

/** One Module's shelf: the one read when the server has it (M4a), else
 *  composed from the M3 reads it replaces (facts, kinds, nudges). */
async function shelfOf(module: string): Promise<ModelShelf> {
  try {
    return await api<ModelShelf>(`${mod(module)}/shelf`);
  } catch (e) {
    if (!(e instanceof ApiError) || e.status !== 404) throw e;
  }
  const [facts, kinds, nudges] = await Promise.all([
    api<{ module: string; name: string; models: ModelFacts[] }>(`${mod(module)}/facts`),
    api<ModuleKinds>(`${mod(module)}/kinds`),
    api<ModuleNudges>(`${mod(module)}/nudges`),
  ]);
  return { module: facts.module, name: facts.name, kinds, models: facts.models, nudges };
}

/** The pick preview's read: GET with the body as the query (only the fields set). */
export function pickQuery(body: PickBody): string {
  const q = new URLSearchParams({ ability: body.ability });
  if (body.words) q.set("words", body.words);
  if (body.quality) q.set("quality", body.quality);
  if (body.kind) q.set("kind", body.kind);
  if (body.engine) q.set("engine", body.engine);
  return `/api/model-shelf/pick?${q.toString()}`;
}

export const modelShelfApi = {
  /** The pick preview, no make — READ ONLY (GET, class A11: opening a page never writes): the
   *  ladder and the kind set, else a guess already REMEMBERED for these words, else unsure. No
   *  words and no kind: the ladder alone, the engine a Prompt Set run pins (propose.MakeSide.pin). */
  pick: (body: PickBody) =>
    api<{ ability: string; quality: string; pick: ModelPick }>(pickQuery(body)),
  /** The pick preview that may GUESS the kind of these words (POST: the translator or one short
   *  call is asked and the guess remembered, so the make that follows reads it). Only for words
   *  the person TYPED; words a page restored are read with `pick`. */
  guess: (body: PickBody) =>
    api<{ ability: string; quality: string; pick: ModelPick }>("/api/model-shelf/pick", post(body)),
  shelf: shelfOf,
  models: () => api<ShelfModels>(`${MS}/models`),
  kinds: (module: string) => api<ModuleKinds>(`${mod(module)}/kinds`),
  /** A draft: any change clears the owner's confirmation (the server's rule). */
  putKinds: (module: string, kinds: { id?: string; name: string; description: string }[]) =>
    api<ModuleKinds>(`${mod(module)}/kinds`, put({ kinds })),
  proposeKinds: (module: string, force = false) =>
    api<ModuleKinds>(`${mod(module)}/kinds/propose`, post({ force })),
  /** The owner's own action (the web UI session), with his edits when given. */
  confirmKinds: (module: string, kinds?: { id?: string; name: string; description: string }[]) =>
    api<ModuleKinds>(`${mod(module)}/kinds/confirm`, post({ owner_action: true, ...(kinds ? { kinds } : {}) })),
  setFavourite: (module: string, kind: string, engine: string) =>
    api<ModuleKinds>(`${mod(module)}/favourites/${encodeURIComponent(kind)}`, put({ engine })),
  clearFavourite: (module: string, kind: string) =>
    api<ModuleKinds>(`${mod(module)}/favourites/${encodeURIComponent(kind)}`, del),
  bench: (module: string, engine: string) =>
    api<{ module: string; engine: string; benched: boolean }>(`${mod(module)}/bench/${encodeURIComponent(engine)}`, { method: "PUT" }),
  unbench: (module: string, engine: string) =>
    api<{ module: string; engine: string; benched: boolean }>(`${mod(module)}/bench/${encodeURIComponent(engine)}`, del),
  /** A nudge's accept or dismiss, exactly as the server handed it. */
  call: <T = unknown>(c: ServerCall) =>
    api<T>(c.path, { method: c.method, ...(c.body !== undefined ? { body: JSON.stringify(c.body) } : {}) }),
  goodAtCandidates: (module: string, engine: string) =>
    api<GoodAtCandidates | GoodAtLine[]>(`${mod(module)}/good-at/candidates${qs({ engine })}`),
  putGoodAt: (module: string, engine: string, lines: GoodAtLine[]) =>
    api<GoodAt>(`${mod(module)}/good-at`, put({ engine, lines })),
  removeGoodAt: (module: string, engine: string) =>
    api<GoodAt>(`${mod(module)}/good-at${qs({ engine })}`, del),
  comparePick: (group: string) => api<ComparePick>(`${MS}/compare/${encodeURIComponent(group)}/pick`),
  setComparePick: (group: string, asset: string) =>
    api<ComparePick>(`${MS}/compare/${encodeURIComponent(group)}/pick`, put({ asset })),
  clearComparePick: (group: string) =>
    api<ComparePick>(`${MS}/compare/${encodeURIComponent(group)}/pick`, del),
};
