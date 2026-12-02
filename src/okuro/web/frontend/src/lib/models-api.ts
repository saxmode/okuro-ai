/**
 * Models API client — /api/models*.
 *
 * Lists AI models the okuro registry knows about — local GGUF files
 * scanned from the configured model-store dirs plus subscription models
 * (claude/sonnet, gemini/2.5-pro, codex/o3, ...) mapped in the
 * bridge config.
 */

import { api } from "./api";

export type ModelEntry = {
  id: string;
  name: string;
  alias: string;
  source: "local-gguf" | "subscription" | string;
  provider?: string | null;
  tier?: "fast" | "standard" | "quality" | string | null;
  path?: string | null;
  size_gb: number;
  parameters?: string | null;
  quantization?: string | null;
  capabilities: string[];
  prompt_ready?: boolean;
  prompt_syntax?: string | null;
};

export type ModelListResponse = {
  models: ModelEntry[];
  by_source: Record<string, number>;
  by_provider: Record<string, number>;
  total: number;
};

/**
 * THE REACT KEY FOR ONE MODEL ROW — key on what identifies the FILE, not the
 * model. `/api/models` is the ONE list endpoint in okuro whose `id` is not
 * unique, and this is the only place that rule has to be written down.
 *
 * WHY `id` ALONE IS NOT ENOUGH, measured against the live payload 2026-09-15:
 *
 *     rows returned by GET /api/models   48
 *     distinct id                        43   <- 5 short
 *     distinct id + source               43   <- the composite buys NOTHING
 *     distinct path                      40   <- 8 short
 *     distinct id + path                 48   <- unique
 *
 * A multi-part GGUF reports one `id` per FILE, so three shards of
 * `nvidia-nemotron-3-super-120b-a12b-ud` arrive as three rows with one id;
 * `qwen2-5-7b` likewise ×3 and `qwen3-32b` ×2 (two copies on different
 * disks). All three collisions sit inside ONE source (`local-gguf`), which is
 * why `id + source` — the fix memory 245d4942 recorded — concatenates to the
 * identical string for every colliding row and fixes nothing. React's own
 * warning says children "may be duplicated and/or omitted", so the list could
 * silently drop a row.
 *
 * AND WHY `path` ALONE IS NOT ENOUGH EITHER, which corrects the p3 spec
 * (`f39fa488` §7) and the brief it produced: both say "key on `path`". Nine of
 * the 48 rows are SUBSCRIPTION models with `path: null` — they are a bridge
 * config mapping, not a file — so `path` collapses them to one empty key and
 * trades five collisions for eight. Measured, not reasoned: 40 distinct.
 *
 * So the key is the pair. `id` disambiguates the rows that have no file, `path`
 * disambiguates the files that share an id, and neither is redundant.
 */
export function modelRowKey(m: Pick<ModelEntry, "id" | "path">): string {
  return `${m.id}|${m.path ?? ""}`;
}

/** One ranked result from the OSS catalog (HuggingFace + Civitai). */
export type CatalogEntry = {
  catalog_id: string;
  source: "huggingface" | "civitai" | string;
  display_name: string;
  modality: string;
  task: string;
  min_vram_gb: number;
  purpose_summary?: string | null;
  base_model?: string | null;
  family?: string | null;
  quality_signals?: { downloads?: number; likes?: number } | null;
  gated?: boolean;
  nsfw?: boolean;
  credential_required?: boolean;
  acquired?: boolean;
};

/** One durable row from the weekly model-scan (model_discoveries table). */
export type Discovery = {
  catalog_id: string;
  display_name: string;
  modality: string;
  min_vram_gb: number | null;
  fit_gpu: string | null;
  score: number | null;
  rationale: string | null;
  use_case: string | null;
  caveats: string | null;
  source_url: string | null;
  researched: boolean;
  commercial_status?: "commercial" | "conditional" | "non_commercial" | "unknown" | string;
  commercial_allowed?: boolean;
  license_id?: string | null;
  status: "new" | "acknowledged" | "installed" | "dismissed" | string;
  first_seen_at: string;
  last_seen_at: string;
  /** P4 — which wanted bucket this candidate came from. */
  category?: string | null;
  /** P4 — every variant tag the one parser found on the name. */
  variant_tags?: string[];
  /** P4 — the subset the `variants` toggle hides: abliterated, uncensored,
   *  and the tags okuro hides from every view. Tagged and kept, never dropped (ruling 3). */
  identity_variants?: string[];
  /** P4 — lineage relation to an installed unit. `null` means the pass has
   *  not judged this row, which is NOT the same as "unrelated". */
  relation?: string | null;
  relation_target?: string | null;
  relation_confidence?: number | null;
  /** P4 — runnable when idle AND (related, or its category is empty). */
  interesting?: boolean | null;
  interesting_why?: string | null;
  /** P3 — the best placement on THIS host, joined by the discoveries route.
   *  `null` means no placement fits when idle, which is a real answer. */
  best_fit?: BestFit | null;
};

/** What one wanted category found in the last scan — including nothing. */
export type CategoryScan = {
  category: string;
  source: string;
  selector: string | null;
  fetched: number;
  passed_gate: number;
  published: number;
  interesting: number;
  zero_result: boolean;
  note: string | null;
  scanned_at: string;
};

// --- Discovery v2 D5a: the one judgement, "New for you", Try it ------------------

/** T1 new family · T2 new mode (a new Module) · T3 upgrade of a live engine ·
 *  T4 chains unlocked · T5 a smaller version fits · T6 a kind okuro serves
 *  itself (text, vision …) that is not here yet (page only, no notice). */
export type TriggerId = "T1" | "T2" | "T3" | "T4" | "T5" | "T6";

export type DiscoveryTrigger = {
  id: TriggerId;
  /** Plain-word reasons, shown as is. */
  reasons: string[];
  /** T3 only: large → immediate notice, small → morning digest. */
  size?: "large" | "small";
  /** T2: the modes nothing here covers yet. */
  modes?: string[];
  /** T3: abilities upgraded and the engines it would take over from. */
  abilities?: string[];
  replaces?: (string | null)[];
  /** T5: the quantized child that fits. */
  quant?: QuantChild | null;
};

export type QuantChild = {
  child_repo: string;
  quant: string | null;
  size_gb: number | null;
  fits: string[];
};

/** commercial | conditional | non_commercial | unknown | not_here — okuro's
 *  READING of the licence, kept for ranking; never shown as a verdict. Every
 *  Try needs `accept_licence: true` (owner decision 776c7b47). */
export type LicenceState =
  | "commercial" | "conditional" | "non_commercial" | "unknown" | "not_here";

export type LicenceLink = { label: string; url: string };

/** One licence document: the model's own, or a derivative's base model's. */
export type LicenceEntry = {
  role: "model" | "base";
  subject: string | null;
  license_id: string | null;
  /** "Licence tag: apache-2.0 (declared by the uploader)". */
  tag: string;
  state: LicenceState;
  /** "okuro's reading: likely …" — never a grant. */
  reading: string;
  known: boolean;
  links: LicenceLink[];
};

/** THE licence payload (licence_evidence.view): the tag, okuro's reading,
 *  the disclaimer and links to the original text; `licences` holds a
 *  derivative's own and base licence, strictest first. */
export type LicenceView = {
  state: LicenceState;
  /** okuro's reading of the row's licence. */
  reason: string | null;
  /** Always true: every Try asks "I have checked the licence myself". */
  gated: boolean;
  tag?: string;
  disclaimer?: string;
  confirm_label?: string;
  links?: LicenceLink[];
  derivative?: boolean;
  licences?: LicenceEntry[];
};

/** One stored confirmation document (model_licence_acceptances, no text). */
export type LicenceEvidence = {
  acceptance_id: string;
  role: "model" | "base";
  subject: string | null;
  accepted_by: string;
  accepted_at: string;
  licence_id: string | null;
  licence_tag: string | null;
  licence_urls: string[];
  snapshot_url: string | null;
  snapshot_kind: string;
  snapshot_sha256: string | null;
  snapshot_bytes: number | null;
  fetch_error: string | null;
};

/** THE download budget — the same object on a "New for you" item and on the
 *  onboarding request its Try creates (judgement.budget). `basis` says where
 *  the size came from and the download speed the time assumes. */
export type DownloadBudget = {
  download_gb: number | null;
  disk_gb: number | null;
  est_download_minutes: number | null;
  basis: string;
};

export type ForYouItem = {
  catalog_id: string;
  name: string;
  display_name: string | null;
  source_url: string | null;
  primary_trigger: TriggerId | null;
  triggers: DiscoveryTrigger[];
  /** The card's first line, mode first ("okuro could add: …" for a new mode). */
  headline: string;
  /** 1–2 reasons in plain user words — never a model, family, file, quant or
   *  card name (server-checked). Shown on the card face as is. */
  reasons: string[];
  /** Expert evidence (family, repo, quant, card names) — Details only. */
  details: string[];
  score: number | null;
  modes: { id: string; label: string; covered: boolean }[];
  /** existing = add to a Module that covers the mode; new = suggest a new Module. */
  target: { kind: "existing" | "new"; module: string | null; mode: string | null;
            label: string };
  chains: { label: string; new: boolean; status: string | null; known_good: boolean }[];
  chains_new: number | null;
  licence: LicenceView;
  fit: { runs_via: "itself" | "smaller version"; placement: string | null;
         gpu: string | null; speed: string | null; est_vram_gb: number | null;
         quant: QuantChild | null };
  budget: DownloadBudget;
  install_state: string | null;
  status: string;
  last_decision: { decision: DiscoveryDecision; decided_at: string;
                   request_id: string | null } | null;
};

/** One new mode (T2) — ONE card: the mode in plain words and its best
 *  candidates, ranked by the same function the notices use (D5d). */
export type NewModeEntry = {
  mode: string;
  label: string;
  /** "okuro could add: <label>". */
  headline: string;
  /** Plain reasons for the card face (server-checked). */
  reasons: string[];
  /** "5 models could do this · 4 likely allow commercial use (okuro's reading) · …" (server words). */
  summary: string;
  candidate_count: number;
  /** licence state → candidates in that state. */
  licence: Partial<Record<LicenceState, number>>;
  fit: { full_speed: number; smaller_version: number };
  /** ≤3 best candidates; each one's target is a new Module for THIS mode. */
  best: ForYouItem[];
};

export type ForYouGroup = {
  trigger: TriggerId;
  label: string;
  /** Rows in the group; for T2 the number of new modes. */
  count: number;
  /** Empty for T2: its rows are shown inside the mode cards. */
  items: ForYouItem[];
  /** T2 only: one entry per new mode. */
  modes?: NewModeEntry[];
  /** T2 only: distinct candidate rows across the new modes. */
  candidates?: number;
};

export type ForYouResponse = {
  groups: ForYouGroup[];
  total: number;
  /** false = migration 179 not applied or never judged. */
  judged: boolean;
  /** Rows per trigger (a row with several triggers counts in each). */
  counts?: Record<TriggerId, number>;
  /** Rows set aside with "Not now" — left out of `groups` and `total`. */
  set_aside: number;
  /** Only with `include=later`: the set-aside rows (never inside `groups`). */
  set_aside_items?: ForYouItem[];
};

export type DiscoveryDecision = "try" | "dismiss" | "later";

// --- discovery page, capability first (redesign P1, plan ba0b1151) ------------------

/** The budget on the capability page: `download_gb` stays the sum of every
 *  file; `one_variant_gb` is ONE variant (a lower bound, `one_variant_basis`
 *  says how); `collection` = a repo of many models, size depends on which. */
export type CapabilityBudget = DownloadBudget & {
  one_variant_gb?: number | null;
  one_variant_basis?: string;
  one_variant_minutes?: number | null;
  collection?: boolean;
};

/** An adapter's base model. `present`: here in a form okuro's Recipes load
 *  (null = okuro has no row for it); `on_disk`: the copy that IS here, and
 *  its layout ("diffusers folder" is not loadable as is). */
export type NeedsBase = {
  name: string | null;
  catalog_id: string | null;
  present: boolean | null;
  on_disk: { unit: string; layout: string } | null;
  download_gb: number | null;
  basis: string;
};

export type CapabilityModel = Omit<ForYouItem, "budget"> & {
  budget: CapabilityBudget;
  publisher: string | null;
  pipeline_tag: string | null;
  first_seen_at: string | null;
  /** Downloads, likes, trending — 0..1. */
  popularity: number | null;
  /** "mlx" = Apple computers only. */
  format: "mlx" | "gguf" | null;
  needs_base: NeedsBase | null;
  /** Identity-variant tags (abliterated · uncensored; hidden ones never reach a view). */
  variants?: string[];
  /** The source's own words about the model (its tags, housekeeping left out):
   *  the scope and languages it states, shown as the source's, not okuro's. */
  source_words?: string[];
  /** A row okuro hides elsewhere (ai_models.hidden) — listed only where an
   *  extension's isolated mode shows them; marked with its `hidden_label`. */
  hidden?: boolean;
  /** The judge's verdict: worth a look (news). Without it the model runs here
   *  and adds nothing new — listed all the same, labelled, filterable. */
  interesting?: boolean;
  /** Level 3 from the model card (ai_models.digest). ai = okuro's AI summary,
   *  every line with a verbatim quote of the card; card = the card's own
   *  sections, verbatim; null = not read yet. */
  digest?: ModelDigest | null;
  /** WHAT the release is, from its source's own words (capabilities.
   *  artifact_kind): a LoRA (an add-on that needs its base), a quantized
   *  copy, a fine-tune, a merge, a checkpoint, an original release. null =
   *  the source said nothing okuro kept. */
  artifact?: ModelArtifact | null;
  /** What the model is in its source's own words (ai_models.describe): the
   *  describing paragraph of its card / Civitai description, verbatim. null =
   *  not read yet; text null = the source gives none okuro can use. */
  description?: { text: string | null; kind: "card" | "source" | null } | null;
  /** At a glance (capabilities.facts_of, owner 2026-10-31): where it is
   *  strong / weak (the digest's quote-checked lines), whether it makes sound
   *  and is uncensored (its modes and tags, else its card), and the steps,
   *  output, size and times its card states. null = an older server. */
  facts?: ModelFacts | null;
  /** How long one result takes on THIS computer (ai_models.speed_here): from
   *  a run measured here (family), else its card's time scaled to this card.
   *  null = unknown. */
  speed_here?: SpeedHere | null;
};

/** POST /api/models/discoveries/add — a model added by its link (or found
 *  already listed). `shown` false: on the list, but not on this page here (`why`). */
export type AddByLinkResult = {
  status: "added" | "listed";
  catalog_id: string;
  display_name: string;
  shown: boolean;
  why: string | null;
  message: string;
};

export type ModelFacts = {
  strong: string[];
  weak: string[];
  /** true = makes sound with its video; false = its card says silent; null = unknown */
  sound: boolean | null;
  uncensored: boolean | null;
  steps: number | null;
  output: string | null;
  size_gb: number | null;
  card_speed: { gpu: string; seconds: number; quote: string }[];
  /** which model read the card (provider/model), null = not AI-read */
  read_by: string | null;
};

export type SpeedHere = {
  seconds: number;
  /** "≈ 25 s" */
  text: string;
  /** what one result is: clip · picture · piece · object */
  per: string | null;
  /** family = scaled from a run measured here; card = its card's own time */
  basis: "family" | "card";
  /** the plain source of the number */
  from: string;
};

export type ArtifactKind =
  | "lora" | "quant" | "finetune" | "merge" | "checkpoint" | "derived" | "original" | "other";

export type ModelArtifact = {
  kind: ArtifactKind;
  /** One word: LoRA · Quantized · Fine-tune · Merge · Checkpoint · Original … */
  label: string;
  /** Plain words: "an add-on for Krea 2 — needs that base model". */
  text: string;
  /** The base model, as the source names it. */
  of: string | null;
  others: number;
};

export type DigestLine = { text: string; quote: string };

export type ModelDigest = {
  kind: "ai" | "card";
  card_url: string | null;
  built_at: string;
  model: string | null;
  good: DigestLine[];
  limits: DigestLine[];
  licence: { state: "commercial" | "conditional" | "non_commercial"; quote: string } | null;
  sections: { title: string; text: string }[];
};

export type CapabilityOption = {
  catalog_id: string;
  target: ForYouItem["target"];
  /** Is this capability the model's own task? null = the source states none. */
  main_job: boolean | null;
  same_model: string[];
};

export type CapabilityKind = "video" | "picture" | "sound" | "text" | "3d" | "other";

/** The page's categories (capabilities.CATEGORIES), in the bar's order. */
export type CapabilityCategory =
  | "text" | "code" | "vision" | "picture" | "video" | "voice" | "sound" | "3d";

export type Capability = {
  /** Unique per capability: the mode, or "code" for the text models made for
   *  programming (whose mode stays "text"). */
  key?: string;
  category?: CapabilityCategory;
  mode: string;
  /** Compact arrow form ("picture → video"). */
  label: string;
  /** Plain words: "Turn a picture into a video". */
  name: string;
  what: string;
  kind: CapabilityKind;
  /** new = no okuro Module does it; covered = newer options for one that does. */
  status: "new" | "covered";
  via: string | null;
  via_name: string | null;
  /** Checked against the live Module list: module = a ready engine serves it ·
   *  trial = only an engine on trial · not tested · weights = models on disk,
   *  no Module · none. `text` is the server's sentence. */
  on_machine: { state?: "module" | "trial" | "not tested" | "weights" | "none";
                modules: string[]; weights: { name: string; kind: string }[];
                weights_count: number;
                engines?: { ability: string; engine: string; state: string }[];
                text: string };
  /** Every option; count === options.length. */
  count: number;
  licence: Partial<Record<LicenceState, number>>;
  fit: { full_speed: number };
  suggested: { catalog_id: string; why: string[] };
  /** In suggestion order, the suggested one first. */
  options: CapabilityOption[];
};

export type CapabilitiesResponse = {
  schema?: string;
  capabilities: Capability[];
  models: Record<string, CapabilityModel>;
  total: number;
  judged: boolean;
  set_aside: number;
  set_aside_items?: CapabilityModel[];
};

/** A "Try it" — work for onboarding (D6). */
export type OnboardingRequest = {
  id: string;
  catalog_id: string;
  display_name: string | null;
  modes: string[];
  target_module: string | null;
  target_kind: "existing" | "new";
  target_label: string | null;
  chains: string[];
  licence: LicenceView & { accepted: boolean };
  /** Every "I have checked the licence myself" for this request. */
  licence_evidence?: LicenceEvidence[];
  fit: { placement: string | null; gpu: string | null; speed: string | null;
         est_vram_gb: number | null; quant: QuantChild | null };
  budget: DownloadBudget;
  triggers: TriggerId[];
  /** queued → researching → testing → waiting (an owner gate) → done | failed | cancelled */
  status: "queued" | "researching" | "testing" | "waiting" | "done" | "failed" | "cancelled" | string;
  /** How a done run ended (null until then). */
  outcome?: "live" | "rejected" | "stopped" | null;
  /** The onboarding task working this request (null while queued). */
  task_id?: string | null;
  /** Plain reason for a failed / cancelled end. */
  note?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  /** The owner's advance download permission given with this Try (null: none
   *  — the run asks at its download question). */
  pre_consent?: PreConsent | null;
  created_at: string;
  updated_at: string;
};

/** "Download allowed up to N GB without asking" as stored on a request
 *  (orchestrator authority.validate_pre_consent). */
export type PreConsent = {
  id: string;
  covers: string;
  subjects: { catalog_id: string; file: string; nodes: string[] }[];
  budget_gb: number;
  licence_checked: boolean;
  given_by: string;
  surface: string;
  at: string;
  request_id?: string;
};

/** POST …/decision answer. A 409 carries `{needs: "accept_licence", licence}`
 *  (the LicenceView) — every Try without `accept_licence` gets it. */
export type DiscoveryDecisionResponse = {
  ok: boolean;
  catalog_id: string;
  decision: DiscoveryDecision;
  request?: OnboardingRequest;
  /** Set when the Try carried `download_allowed_gb`: the stored permission,
   *  or null with `pre_consent_note` when the run had already started. */
  pre_consent?: PreConsent | null;
  pre_consent_note?: string;
  /** Set when the Try carried `quality`: the choice stored on the request. */
  quality?: TryQualityChoice | null;
};

// --- the questions a Try asks after the licence (owner, 2026-10-15) ------------------

/** "small" | "balanced" | "best" | "only" — and, when a release ships several
 *  models (one choice set each, the newest first), the later sets' ids carry
 *  their model's words ("balanced:2509"). Opaque: sent back as it came. */
export type TryQualityId = string;

/** One quality choice, from the model's real files (server: try_choices). The
 *  face is `label` · `size_text` · `speed_text`; `detail` holds the technical
 *  words (quant, precision, file names). `allow_gb` / `allow_label`: the
 *  download permission this choice offers. */
export type TryQualityOption = {
  id: TryQualityId;
  /** The plain quality words — or, when the release ships several models,
   *  the model's words first ("2511 · fp8mixed 20.5 GB"). */
  label: string;
  /** The plain quality words ("Balanced"); absent from an older server. */
  quality?: string;
  /** The model this choice is of, when the release ships several; else null. */
  model?: string | null;
  recommended: boolean;
  size_gb: number;
  size_text: string;
  speed: "fast" | "usable" | "slow" | "no";
  speed_text: string;
  detail: string;
  precision: string;
  files: { path: string; size_gb: number }[];
  allow_gb: number;
  allow_label: string;
};

/** GET /api/models/discoveries/{id}/try-choices. `ask_quality` false: one
 *  version (its one option still sizes the download question) or no files
 *  read (`options` empty, `download.unknown` says why — only "Ask me"). */
export type TryChoices = {
  catalog_id: string;
  ask_quality: boolean;
  quality: { question: string; options: TryQualityOption[]; basis: string };
  download: {
    question: string;
    ask_label: string;
    ask_note: string;
    recommended: "allow" | "ask";
    covers: string;
    unknown?: string;
  };
};

/** The quality stored on the onboarding request. */
export type TryQualityChoice = {
  choice: TryQualityId;
  label: string;
  size_gb: number;
  precision: string;
  speed: string;
  files: { path: string; size_gb: number }[];
};

/** Deployment edition + whether local inference is offered here. */
export type EditionInfo = {
  edition: "air" | "advanced" | "pro" | string;
  local_inference: boolean;
  vram_ceiling_gb: number | null;
  usable_vram_gb: number;
};

/** A non-okuro process holding VRAM, with how it can be reclaimed. */
export type GpuHolder = {
  tenant: string;
  pid: number;
  vram_mb: number;
  reclaim: "graceful_api" | "process_stop" | "none";
  endpoint?: string | null;
  models: string[];
};

export type GpuInfo = {
  gpu_index: number;
  total_gb: number;
  smi_free_gb: number | null;
  okuro_leases: { model_id: string; tier: string; vram_gb: number }[];
  external: GpuHolder[];
};

export type PullState = "idle" | "downloading" | "done" | "error";

export type PullStatus = {
  job_id?: string;
  catalog_id?: string;
  display_name?: string;
  state: PullState;
  error?: string | null;
  bundle_id?: string | null;
  /** "store" = a declared model store (P6), "bundle" = okuro's own store. */
  into?: "store" | "bundle";
  destination?: string | null;
  headroom?: Headroom | null;
  unit_ids?: string[];
  results?: ResultsLink[];
  downloaded_bytes?: number;
  total_bytes?: number;
  progress?: number; // 0..1
  started_at?: string;
  updated_at?: string;
};

/** Free space on the destination store against what a pull adds.
 *
 *  `warn` is NEVER a refusal — ruling 8, 2026-09-15: there is no headroom
 *  floor. The page shows the numbers and keeps the pull button live beside
 *  them. `size_known: false` means the source publishes no size, which is a
 *  different fact from "it fits". */
export type Headroom = {
  store: string;
  free_gb: number | null;
  total_gb: number | null;
  size_gb: number | null;
  after_gb: number | null;
  margin_gb: number;
  warn: boolean;
  size_known: boolean;
  text: string;
};

/** Where a person goes to SEE what a model produces. */
export type ResultsLink = { label: string; url: string; via: string };

export type PullPlan = {
  ok: boolean;
  dry_run: boolean;
  reason?: string;
  catalog_id?: string;
  display_name?: string;
  destination?: {
    store: string;
    tier: string;
    path: string;
    rel_path: string;
    why: string;
  };
  files?: {
    files: { name: string; size_bytes: number | null }[];
    total_gb: number | null;
    why: string;
  };
  headroom?: Headroom;
  results?: ResultsLink[];
};


/* ── P1/P2/P3/P5 — the store-aware inventory, the consumer map, swap plans ──
 *
 * Every one of these endpoints answers "not configured" as its own shape
 * (`configured: false` with a reason) and HTTP 200. A host that declares no
 * model stores is a supported install, and rendering that as "zero models
 * found" is the confusion these types exist to prevent.
 */

/** The best stored placement for a subject — P3's placement space, ranked. */
export type BestFit = {
  mode: string;
  gpu: string | null;
  est_vram_gb: number;
  est_ram_gb: number;
  speed_class: "fast" | "usable" | "slow" | string;
  offloaded_pct: number | null;
  fits_idle: boolean;
  fits_now: boolean | null;
  basis: string;
};

/** One model unit on one configured store. */
export type ModelUnit = {
  unit_id: string;
  name: string;
  store: string;
  rel_path: string;
  size_bytes: number;
  size_gb: number;
  format: string;
  layout: string;
  status: "ok" | "broken" | "missing" | string;
  note: string | null;
  identity: string | null;
  family?: string | null;
  version?: string | null;
  quant?: string | null;
  variant_tags?: string[] | null;
  /** From P2's join — an EMPTY list means no DECLARED consumer names it, */
  /** never that nothing uses it. A loader can build a path at runtime. */
  consumers?: string[];
  tier?: "PROTECTED" | "ACTIVE" | "ARCHIVE" | null;
  reachable?: boolean;
  best_fit?: BestFit | null;
  /** P6 — where to SEE what this model produces. Empty when the host has
   *  declared no results_urls for this unit's consumers or modality. */
  results?: ResultsLink[];
  last_seen?: string;
};

export type StoreSummary = {
  store: string;
  units: number;
  size_bytes: number;
  size_gb: number;
  broken: number;
  missing: number;
  identified: number;
  last_scanned: string | null;
};

export type StoreInfo = {
  name: string;
  path: string;
  tier: "hot" | "cold" | string;
  exists: boolean;
  /** Measured on the request, not cached with the unit table — the same
   *  number the swap plan's headroom warning reads. `null` when the path
   *  cannot be stat'd, which is not the same as zero. */
  free_gb: number | null;
  total_gb: number | null;
  used_pct: number | null;
};

export type InventoryResponse = {
  configured: boolean;
  reason?: string;
  stores: StoreInfo[];
  summary: StoreSummary[];
  units: ModelUnit[];
  totals: { units: number; size_bytes: number; size_gb: number };
  twins?: { identity: unknown[]; size: unknown[] };
  scan?: Record<string, unknown>;
};

/** One reference, proven by a config file:line. */
export type ConsumerRef = {
  consumer: string;
  run_mode: string;
  config_path: string;
  line: number;
  model_ref: string;
  unit_id: string | null;
  match_kind: string | null;
  tier: "PROTECTED" | "ACTIVE" | "ARCHIVE" | string;
  state: string;
  reachable: boolean;
  note: string | null;
  location: string;
};

export type ConsumerSummary = {
  consumer: string;
  run_mode: string;
  tier: string;
  state: string;
  refs: number;
  units: number;
  dead: number;
  unreachable: number;
  last_seen: string | null;
};

export type ConsumersResponse = {
  configured: boolean;
  reason?: string;
  roots: { name: string; path: string; kind: string; exists: boolean }[];
  protected: string[];
  consumers: ConsumerSummary[];
  rows: ConsumerRef[];
  unreferenced?: { unit_id: string; rel_path: string; store: string; size_gb: number }[];
  totals: { rows: number; consumers: number; dead: number; unreachable: number };
};

/** One checklist item on a swap plan's gate. */
export type SwapChecklistItem = { item: string; done: boolean; done_at: string | null };

/** severity "warn" NEVER refuses an apply — ruling 8 removed the floor. */
export type SwapBlocker = { code: string; severity: "block" | "warn" | string; text: string; resolved: boolean };

/** One config LINE a swap would change. */
export type SwapRow = {
  id: number;
  config_path: string;
  line: number;
  old_ref: string;
  new_ref_written: string | null;
  match_kind: string | null;
  rewritable: boolean;
  rewrite_note: string | null;
  diff: string | null;
  location: string;
};

export type SwapPlan = {
  plan_group: string;
  consumer: string;
  tier: "PROTECTED" | "ACTIVE" | "ARCHIVE" | string;
  unit_old: string;
  new_kind: "unit" | "release" | string;
  new_ref: string;
  relation: string | null;
  relation_why: string | null;
  mode: "replace" | "side-by-side" | string;
  state: "proposed" | "testing" | "applied" | "rejected" | string;
  note: string | null;
  checklist: SwapChecklistItem[];
  blockers: SwapBlocker[];
  rows: SwapRow[];
  created_at: string;
  updated_at: string;
  totals: {
    rows: number;
    rewritable: number;
    unrewritable: number;
    files: number;
    checklist_done: number;
    checklist_total: number;
    blocking: number;
    warnings: number;
  };
};

export type SwapListResponse = {
  configured: boolean;
  reason?: string;
  plans: SwapPlan[];
  checklists?: { default_active: string[]; config_key: string };
  totals: { plans: number; by_state: Record<string, number> };
};

/** A mutation's answer. `ok: false` with a plan is a REFUSAL, not an error. */
export type SwapActionResponse = {
  ok?: boolean;
  reason?: string;
  plan?: SwapPlan;
  apply_by_hand?: string;
  undone?: string[];
  blockers?: SwapBlocker[];
};

export const modelsApi = {
  list: (params?: { source?: string; provider?: string }) => {
    const qs = new URLSearchParams();
    if (params?.source) qs.set("source", params.source);
    if (params?.provider) qs.set("provider", params.provider);
    const q = qs.toString();
    return api<ModelListResponse>(`/api/models${q ? `?${q}` : ""}`);
  },
  get: (id: string) => api<ModelEntry>(`/api/models/${encodeURIComponent(id)}`),

  /** This deployment's edition + local-inference availability. */
  edition: () => api<EditionInfo>(`/api/models/edition`),

  /** Per-GPU tenants (okuro leases + external holders + reclaim methods). */
  gpu: () => api<{ gpus: GpuInfo[] }>(`/api/models/gpu`),

  /** Identify an unknown VRAM holder by pid (read-only). */
  identify: (pid: number, name = "") =>
    api<{ label: string; is_inference: boolean; reclaim_hint: string; source: string }>(
      `/api/models/identify`,
      { method: "POST", body: JSON.stringify({ pid, name }) },
    ),

  /** Execute one reclaim. process_stop is destructive → pass confirm=true. */
  reclaim: (holder: GpuHolder, confirm = false) =>
    api<{ ok: boolean; reason?: string; action?: string }>(`/api/models/reclaim`, {
      method: "POST",
      body: JSON.stringify({ holder, confirm }),
    }),

  /** The durable discoveries list — the Discover tab's default content. */
  discoveries: (params?: {
    query?: string;
    status?: string;
    limit?: number;
    category?: string;
    /** "hide" (default) omits rows tagged abliterated/uncensored (hidden rows: never listed).
     *  They are never deleted — this only decides what is rendered. */
    variants?: "hide" | "show";
    interesting?: boolean;
  }) => {
    const qs = new URLSearchParams();
    if (params?.query) qs.set("query", params.query);
    if (params?.status) qs.set("status", params.status);
    if (params?.category) qs.set("category", params.category);
    if (params?.variants) qs.set("variants", params.variants);
    if (params?.interesting) qs.set("interesting", "true");
    qs.set("limit", String(params?.limit ?? 100));
    return api<{ discoveries: Discovery[]; categories: CategoryScan[] }>(
      `/api/models/discoveries?${qs.toString()}`,
    );
  },

  /** Advance a discovery's lifecycle (acknowledged | installed | dismissed). */
  setDiscoveryStatus: (catalog_id: string, status: string) =>
    api<{ ok: boolean; catalog_id: string; status: string }>(
      `/api/models/discoveries/status`,
      { method: "POST", body: JSON.stringify({ catalog_id, status }) },
    ),

  /** "New for you": the one judgement's interesting rows, grouped by trigger.
   *  Set-aside rows are left out (counted in `set_aside`); `includeLater`
   *  also returns them as `set_aside_items`. */
  forYou: (limit = 100, includeLater = false) =>
    api<ForYouResponse>(
      `/api/models/discoveries/for-you?limit=${limit}${includeLater ? "&include=later" : ""}`,
    ),

  /** The discovery page, capability first: every capability okuro could add
   *  with ALL its options; each model once in `models`. */
  capabilities: (includeLater = false) =>
    api<CapabilitiesResponse>(
      `/api/models/discoveries/capabilities${includeLater ? "?include=later" : ""}`,
    ),

  /** try | dismiss | later. Every try needs `accept_licence` (else 409). */
  /** `mode`: a Try from a new-mode card — the request targets that mode.
   *  `downloadAllowedGb`: the owner's "Download allowed up to N GB without
   *  asking" (owner decisions P1 = A, P2 = A) — sent only when given.
   *  `quality`: the Try's quality answer (an option id of tryChoices). */
  decideDiscovery: (catalog_id: string, decision: DiscoveryDecision,
                    accept_licence = false, mode?: string, headers?: Record<string, string>,
                    downloadAllowedGb?: number | null, quality?: TryQualityId | null) =>
    api<DiscoveryDecisionResponse>(
      `/api/models/discoveries/${encodeURIComponent(catalog_id)}/decision`,
      { method: "POST",
        body: JSON.stringify({
          decision, accept_licence,
          ...(mode ? { mode } : {}),
          ...(downloadAllowedGb != null ? { download_allowed_gb: downloadAllowedGb } : {}),
          ...(quality ? { quality } : {}),
        }),
        headers },
    ),

  /** Add ONE model by its Hugging Face link (or <org>/<repo>): a normal row
   *  with Try. Errors carry {code, message, url} (not_a_link · not_found ·
   *  gated · source). */
  addByLink: (link: string) =>
    api<AddByLinkResult>("/api/models/discoveries/add",
                         { method: "POST", body: JSON.stringify({ link }) }),

  /** The questions a Try asks after the licence: quality, then downloads. */
  tryChoices: (catalog_id: string) =>
    api<TryChoices>(`/api/models/discoveries/${encodeURIComponent(catalog_id)}/try-choices`),

  /** Onboarding requests created by Try it. */
  onboardingRequests: (status?: string) =>
    api<{ requests: OnboardingRequest[] }>(
      `/api/models/requests${status ? `?status=${encodeURIComponent(status)}` : ""}`,
    ),

  /** Search the OSS catalog, ranked for this box. */
  search: (params: { query?: string; modality?: string; limit?: number }) => {
    const qs = new URLSearchParams();
    if (params.query) qs.set("query", params.query);
    qs.set("modality", params.modality ?? "text");
    qs.set("limit", String(params.limit ?? 20));
    return api<CatalogEntry[]>(`/api/models/search?${qs.toString()}`);
  },

  /** Plan a pull without downloading: destination, headroom, file list.
   *
   *  The page calls this BEFORE `pull`, so a headroom shortfall is on screen
   *  before any byte moves. It never refuses — see the Headroom type. */
  pullDryRun: (catalog_id: string, opts?: { store?: string; file?: string }) =>
    api<PullPlan>(`/api/models/pull/dry-run`, {
      method: "POST",
      body: JSON.stringify({ catalog_id, ...(opts ?? {}) }),
    }),

  /** Start a background pull. Into a declared model store when this host has
   *  one, otherwise into okuro's bundle store. */
  pull: (catalog_id: string, force = false, display_name?: string) =>
    api<PullStatus>(`/api/models/pull`, {
      method: "POST",
      body: JSON.stringify({ catalog_id, force, display_name }),
    }),

  /** Poll a pull's state. */
  pullStatus: (catalog_id: string) =>
    api<PullStatus>(
      `/api/models/pull/status?catalog_id=${encodeURIComponent(catalog_id)}`,
    ),

  /** All tracked pull jobs — rehydrates the downloads tray after a refresh. */
  pullActive: () => api<{ jobs: PullStatus[] }>(`/api/models/pull/active`),

  /** Drop a finished job from the tray (downloading jobs are kept). */
  pullDismiss: (catalog_id: string) =>
    api<{ ok: boolean }>(`/api/models/pull/dismiss`, {
      method: "POST",
      body: JSON.stringify({ catalog_id }),
    }),
  /** Unit inventory over the configured stores. `refresh: "stat"` is the live
   *  dir-stat walk — ruling 5's page-load path for the cold store. It never
   *  opens a model file. */
  inventory: (params?: {
    store?: string;
    format?: string;
    status?: string;
    refresh?: "stat" | "identity";
    twins?: boolean;
    limit?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params?.store) qs.set("store", params.store);
    if (params?.format) qs.set("format", params.format);
    if (params?.status) qs.set("status", params.status);
    if (params?.refresh) qs.set("refresh", params.refresh);
    if (params?.twins) qs.set("twins", "true");
    qs.set("limit", String(params?.limit ?? 1000));
    return api<InventoryResponse>(`/api/models/inventory?${qs.toString()}`);
  },

  /** The code-derived consumer map — every row proven by a config file:line. */
  consumers: (params?: {
    unit?: string;
    consumer?: string;
    tier?: string;
    dead?: boolean;
    unreachable?: boolean;
    unreferenced?: boolean;
    refresh?: boolean;
    limit?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params?.unit) qs.set("unit", params.unit);
    if (params?.consumer) qs.set("consumer", params.consumer);
    if (params?.tier) qs.set("tier", params.tier);
    if (params?.dead) qs.set("dead", "true");
    if (params?.unreachable) qs.set("unreachable", "true");
    if (params?.unreferenced) qs.set("unreferenced", "true");
    if (params?.refresh) qs.set("refresh", "true");
    qs.set("limit", String(params?.limit ?? 1000));
    return api<ConsumersResponse>(`/api/models/consumers?${qs.toString()}`);
  },

  /** Swap plans — proposed line edits that nothing executes. */
  swaps: (params?: { consumer?: string; state?: string; unit?: string; limit?: number }) => {
    const qs = new URLSearchParams();
    if (params?.consumer) qs.set("consumer", params.consumer);
    if (params?.state) qs.set("state", params.state);
    if (params?.unit) qs.set("unit", params.unit);
    qs.set("limit", String(params?.limit ?? 50));
    return api<SwapListResponse>(`/api/models/swaps?${qs.toString()}`);
  },

  /** Tick one checklist item (1-based). The first tick opens `testing`. */
  swapTick: (plan: string, item: number) =>
    api<SwapActionResponse>(`/api/models/swaps/${encodeURIComponent(plan)}/tick`, {
      method: "POST",
      body: JSON.stringify({ item }),
    }),

  /** Mark a plan applied and get the patch back. okuro edits NO consumer file. */
  swapApply: (plan: string) =>
    api<SwapActionResponse>(`/api/models/swaps/${encodeURIComponent(plan)}/apply`, {
      method: "POST",
      body: JSON.stringify({}),
    }),

  /** Close a plan without applying it. The reason is the point. */
  swapReject: (plan: string, why: string) =>
    api<SwapActionResponse>(`/api/models/swaps/${encodeURIComponent(plan)}/reject`, {
      method: "POST",
      body: JSON.stringify({ why }),
    }),
};
