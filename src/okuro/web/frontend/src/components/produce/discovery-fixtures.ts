/**
 * Fixtures shaped like GET /api/models/discoveries/capabilities (redesign
 * P1): picture editing with 24 options (the fal angles LoRA among them, its
 * base on disk only as a diffusers folder), picture → video with three,
 * one capability okuro already has (Draw), and text and code (Write). Also
 * the Try's questions (GET .../try-choices): three qualities, one version,
 * no files read.
 */
import type {
  CapabilitiesResponse, Capability, CapabilityModel, CapabilityOption, LicenceState,
  TryChoices, TryQualityId, TryQualityOption,
} from "@/lib/models-api";
import { budgetOf, item, licenceView } from "./for-you-fixtures";

export const FAL = "huggingface:fal/Qwen-Image-Edit-2511-Multiple-Angles-LoRA";
export const UNKNOWN_READING = "okuro's reading: licence not recognised (minimax) — read it before you use the results";

export function model(o: Partial<CapabilityModel> & { catalog_id: string; name: string;
                                                         state?: LicenceState; gb?: number;
                                                         seen?: string; vram?: number }): CapabilityModel {
  const { state = "commercial", gb = 5, seen = "2026-10-02 06:00:00", vram = 10, ...rest } = o;
  const base = item({
    catalog_id: o.catalog_id, name: o.name, display_name: o.name,
    source_url: `https://huggingface.co/${o.catalog_id.split(":")[1]}`,
    licence: licenceView(o.catalog_id, { state, reason: state === "unknown" ? UNKNOWN_READING : undefined },
                         state === "unknown" ? "other" : state === "non_commercial" ? "cc-by-nc-4.0" : "apache-2.0"),
    fit: { runs_via: "itself", placement: "gpu", gpu: "gpu0", speed: "fast", est_vram_gb: vram, quant: null },
  });
  return {
    ...base,
    budget: { ...budgetOf(gb * 3, "release manifest, 3 files"), one_variant_gb: gb,
              one_variant_basis: "smallest variant of the main weights", one_variant_minutes: gb / 3,
              collection: false },
    publisher: o.catalog_id.split(":")[1]!.split("/")[0]!,
    pipeline_tag: "image-to-image", first_seen_at: seen, popularity: 0.3, format: null,
    needs_base: null,
    ...rest,
  };
}

const opt = (cid: string, mode: string, main_job: boolean | null = true): CapabilityOption => ({
  catalog_id: cid, main_job, same_model: [],
  target: { kind: "new", module: mode, mode, label: `new Module suggestion: ${mode}` },
});

const EDITORS: CapabilityModel[] = [
  model({ catalog_id: "huggingface:black-forest-labs/FLUX.2-klein-4B", name: "FLUX.2-klein-4B", gb: 7.2,
          seen: "2026-10-01 06:00:00", popularity: 0.8,
          artifact: { kind: "original", label: "Original", of: null, others: 0,
                      text: "the original release" } }),
  model({ catalog_id: FAL, name: "Qwen-Image-Edit-2511-Multiple-Angles-LoRA", gb: 0.27,
          seen: "2026-10-05 06:00:00",
          artifact: { kind: "lora", label: "LoRA", of: "Qwen/Qwen-Image-Edit-2511", others: 0,
                      text: "an add-on for Qwen-Image-Edit-2511 — needs that base model" },
          description: { kind: "card",
                         text: "Turns one picture into the same scene from another camera angle." },
          source_words: ["lora", "multi-angle", "camera-angles", "camera-control", "image-editing"],
          needs_base: { name: "Qwen-Image-Edit-2511", catalog_id: "huggingface:Qwen/Qwen-Image-Edit-2511",
                        present: false, on_disk: { unit: "raid:store/qwen-2511", layout: "diffusers folder" },
                        download_gb: 20.5,
                        basis: "on this machine only as a diffusers folder — okuro's Recipes (ComfyUI) load single-file weights" } }),
  model({ catalog_id: "huggingface:o/Here-Lora", name: "Here-Lora", gb: 0.2,
          artifact: { kind: "lora", label: "LoRA", of: "o/Base-Single", others: 0,
                      text: "an add-on for Base-Single — needs that base model" },
          needs_base: { name: "Base-Single", catalog_id: "huggingface:o/Base-Single", present: true,
                        on_disk: { unit: "nvme:base", layout: "single file" }, download_gb: null,
                        basis: "already on this machine" } }),
  model({ catalog_id: "huggingface:o/NC-Edit", name: "NC-Edit", state: "non_commercial", gb: 3 }),
  model({ catalog_id: "huggingface:mlx-community/Edit-mlx", name: "Edit-mlx", gb: 2, format: "mlx" }),
  ...Array.from({ length: 19 }, (_, i) =>
    model({ catalog_id: `huggingface:o/Edit-${String(i).padStart(2, "0")}`,
            name: `Edit-${String(i).padStart(2, "0")}`, gb: 10 + i, state: i % 4 === 0 ? "unknown" : "commercial" })),
];

const VIDEO: CapabilityModel[] = [
  model({ catalog_id: "huggingface:Lightricks/LTX-2.3", name: "LTX-2.3", gb: 43, state: "conditional",
          pipeline_tag: "image-to-video", vram: 12,
          digest: { kind: "ai", card_url: "https://huggingface.co/Lightricks/LTX-2.3",
                    built_at: "2026-10-07 06:50:00", model: "fake/m1",
                    good: [{ text: "Makes video and matching sound together.",
                             quote: "designed to generate synchronized video and audio within a single model" }],
                    limits: [{ text: "It may not follow the prompt exactly.",
                               quote: "The model may fail to generate videos that matches the prompts perfectly." }],
                    licence: null, sections: [] } }),
  model({ catalog_id: "huggingface:Comfy-Org/MiniMax-H3", name: "MiniMax-H3", gb: 32.7, state: "unknown",
          pipeline_tag: "image-to-video", vram: 12,
          budget: { ...budgetOf(489, "release manifest, 30 files"), one_variant_gb: 32.7,
                    one_variant_basis: "smallest variant", one_variant_minutes: 11, collection: false } }),
  model({ catalog_id: "huggingface:Quiho/best-from-civitai", name: "best-from-civitai", gb: 0,
          budget: { ...budgetOf(809, "release manifest"), one_variant_gb: null,
                    one_variant_basis: "a collection of 120 different models", collection: true } }),
];

const PICTURE = model({ catalog_id: "huggingface:Qwen/Qwen-Image-2.1", name: "Qwen-Image-2.1", gb: 20,
                        primary_trigger: "T1", pipeline_tag: "text-to-image" });

const cap = (o: Partial<Capability> & Pick<Capability, "mode" | "name" | "kind">,
             models: CapabilityModel[], why: string[]): Capability => ({
  label: o.mode, what: "", status: "new", via: null, via_name: null,
  on_machine: { modules: [], weights: [], weights_count: 0, text: "Nothing on this machine does this yet." },
  count: models.length, licence: { commercial: models.filter((m) => m.licence.state === "commercial").length },
  fit: { full_speed: models.length },
  suggested: { catalog_id: models[0]!.catalog_id, why },
  options: models.map((m) => opt(m.catalog_id, o.mode)),
  ...o,
});

export const EDIT = cap({ mode: "i2i-edit", name: "Edit a picture by saying what to change", kind: "picture",
                          what: "\"Make the sky orange\", \"remove the cup\" — in words.",
                          on_machine: { modules: [], weights: [{ name: "qwen-2511", kind: "unit" }], weights_count: 1,
                                        text: "No okuro Module does this yet. Models that can do it are already on this machine." } },
                        EDITORS, ["Its licence likely allows commercial use (okuro's reading).", "This is its main job."]);
export const I2V_CAP = cap({ mode: "i2v", name: "Turn a picture into a video", kind: "video",
                             what: "Animate a still picture into a short clip.",
                             on_machine: { state: "trial", modules: [], weights: [], weights_count: 0,
                                           engines: [{ ability: "film", engine: "Wan2.2-TI2V-5B", state: "trial" }],
                                           text: "okuro already does this on trial in Film — not kept yet. These are other options." } },
                           VIDEO, ["Its licence likely has conditions — read them (okuro's reading)."]);
export const T2I_CAP = cap({ mode: "t2i", name: "Make a picture from a description", kind: "picture",
                             status: "covered", via: "draw", via_name: "Draw",
                             on_machine: { modules: ["draw"], weights: [], weights_count: 0,
                                           text: "okuro does this now with Draw." },
                             options: [{ ...opt(PICTURE.catalog_id, "t2i"),
                                         target: { kind: "existing", module: "draw", mode: "t2i", label: "add to Draw" } }] },
                           [PICTURE], ["Its licence likely allows commercial use (okuro's reading)."]);

// Text and code (owner, 2026-10-15): okuro writes with Write, so both are
// "newer options"; code is the text models made for programming (key "code",
// mode "text"). One abliterated chat model, one uncensored coder.
const WRITERS: CapabilityModel[] = [
  model({ catalog_id: "huggingface:Qwen/Qwen3.8-27B", name: "Qwen3.8-27B", gb: 17,
          pipeline_tag: "text-generation", popularity: 0.9 }),
  model({ catalog_id: "huggingface:huihui-ai/Qwen3.8-27B-abliterated", name: "Qwen3.8-27B-abliterated",
          gb: 17, pipeline_tag: "text-generation", variants: ["abliterated"] }),
];
const CODERS: CapabilityModel[] = [
  model({ catalog_id: "huggingface:Qwen/Qwen3-Coder-30B-A3B-Instruct", name: "Qwen3-Coder-30B-A3B-Instruct",
          gb: 18, pipeline_tag: "text-generation", popularity: 0.8 }),
  model({ catalog_id: "huggingface:o/Coder-9B-Uncensored", name: "Coder-9B-Uncensored", gb: 6,
          pipeline_tag: "text-generation", variants: ["uncensored"] }),
];
const writeTarget = (cid: string): CapabilityOption => ({
  ...opt(cid, "text"), target: { kind: "existing", module: "write", mode: "text", label: "add to Write" } });
const covered = { status: "covered" as const, via: "write", via_name: "Write",
                  on_machine: { state: "module" as const, modules: ["write"], weights: [], weights_count: 0,
                                text: "okuro already does this with Write — these are newer options." } };
export const TEXT_CAP = cap({ key: "text", category: "text", mode: "text", kind: "text",
                              name: "Write and answer in text", ...covered,
                              options: WRITERS.map((m) => writeTarget(m.catalog_id)) },
                            WRITERS, ["Writing text is what it was made for."]);
export const CODE_CAP = cap({ key: "code", category: "code", mode: "text", kind: "text",
                              name: "Write and fix code", ...covered,
                              options: CODERS.map((m) => writeTarget(m.catalog_id)) },
                            CODERS, ["Writing code is what it was made for."]);

export const EMBED_CAP = cap({ key: "embed", category: "text", mode: "embed", kind: "text",
                               name: "Search text by meaning" },
                             [model({ catalog_id: "huggingface:google/embeddinggemma-300m",
                                      name: "embeddinggemma-300m", gb: 1.2,
                                      pipeline_tag: "sentence-similarity" })],
                             ["Searching text by meaning is what it was made for."]);

export const CAPS: CapabilitiesResponse = {
  schema: "okuro.discovery.capabilities/v1",
  // the server sends new capabilities first: search by meaning before writing
  capabilities: [I2V_CAP, EDIT, EMBED_CAP, T2I_CAP, TEXT_CAP, CODE_CAP],
  models: Object.fromEntries([...EDITORS, ...VIDEO, PICTURE, ...WRITERS, ...CODERS,
                              ...EMBED_CAP.options.map((o) => model({ catalog_id: o.catalog_id,
                                name: "embeddinggemma-300m", gb: 1.2, pipeline_tag: "sentence-similarity" }))]
    .map((m) => [m.catalog_id, m])),
  total: EDITORS.length + VIDEO.length + 1 + WRITERS.length + CODERS.length + 1, judged: true,
  set_aside: 0,
};

// --- the Try's questions (GET /api/models/discoveries/{id}/try-choices) ----------------

const choice = (id: TryQualityId, label: string, gb: number, precision: string,
                recommended = false, speed: TryQualityOption["speed"] = "fast"): TryQualityOption => {
  const allow = Math.ceil(gb * 10) / 10;
  return {
    id, label, recommended, size_gb: gb, size_text: `${gb} GB`, speed,
    speed_text: speed === "fast" ? "Runs at full speed here" : "Runs at usable speed here",
    detail: `${precision} · Model-12B-${precision}.gguf (${gb} GB)`, precision,
    files: [{ path: `Model-12B-${precision}.gguf`, size_gb: gb }],
    allow_gb: allow, allow_label: `Download without asking, up to ${allow} GB`,
  };
};

const DOWNLOAD = {
  question: "May okuro download it without asking?",
  ask_label: "Ask me before every download",
  ask_note: "okuro asks you at each download, with its size.",
  recommended: "allow" as const,
  covers: "Covers the download and the draft Module okuro makes for it. Anything bigger asks you. Going live always asks you after the test.",
};

/** Three qualities, balanced recommended — the shape of a five-quant repo. */
export const THREE_QUALITIES: TryChoices = {
  catalog_id: "x", ask_quality: true,
  quality: {
    question: "Which quality should okuro download?",
    options: [choice("small", "Smallest that runs well here", 7.03, "MXFP4"),
              choice("balanced", "Balanced", 10.88, "Q6_K", true),
              choice("best", "Best quality that fits this machine", 24.31, "BF16", false, "usable")],
    basis: "Sizes are the files the source lists; speed is okuro's estimate for this machine.",
  },
  download: DOWNLOAD,
};

/** One version: no quality question, the download question still sized. */
export const ONE_VERSION: TryChoices = {
  catalog_id: "x", ask_quality: false,
  quality: { question: "Which quality should okuro download?", basis: "",
             options: [choice("only", "The one version there is", 7.75, "", true)] },
  download: DOWNLOAD,
};

/** No files read: only "Ask me". */
export const NO_FILES: TryChoices = {
  catalog_id: "x", ask_quality: false,
  quality: { question: "Which quality should okuro download?", basis: "", options: [] },
  download: { ...DOWNLOAD, recommended: "ask",
              unknown: "okuro cannot read this model's files yet — it does not know the download size, so it asks you first." },
};
