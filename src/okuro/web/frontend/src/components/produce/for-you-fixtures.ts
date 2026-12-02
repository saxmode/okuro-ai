/**
 * "New for you" payloads shaped like the D5c API (judgement._shape / for_you /
 * budget / _create_request): the server sends `headline`, plain `reasons`,
 * expert `details`, the `budget` (the same object the onboarding request
 * gets) and `set_aside`. The strings below are what the server's
 * plain_reasons / headline produce for these rows.
 * Shared by new-for-you.test.tsx and the D5b visual check
 * (docs/research/discovery-for-you-2026-10-02/shoot.py, via a JSON dump).
 */
import type {
  DownloadBudget, ForYouItem, ForYouResponse, LicenceView, NewModeEntry, OnboardingRequest,
} from "@/lib/models-api";

/** Fixture data only — the numbers judgement.budget() returns for `gb`. */
export function budgetOf(gb: number, basis: string): DownloadBudget {
  const min = Math.round(((gb * 1024) / 50 / 60) * 10) / 10;
  return { download_gb: gb, disk_gb: Math.round(gb * 1.1 * 100) / 100,
           est_download_minutes: min, basis: `${basis}; time assumes 50 MB/s` };
}

const NEW_MODE = ["Nothing on this machine makes this yet.", "It would start a new Module."];

export const DISCLAIMER = "AI/metadata summary — not legal advice. Check the licence yourself.";
export const READ_COMMERCIAL = "okuro's reading: likely allows commercial use";

/** The licence view licence_evidence.view() sends for a row: the tag, the
 *  reading, the disclaimer and the source link; `base` adds a derivative's
 *  base licence (strictest first, as the server orders it). */
export function licenceView(cid: string, l: Partial<LicenceView> & Pick<LicenceView, "state">,
                            licenceId: string | null = "apache-2.0",
                            base?: { subject: string; state: LicenceView["state"]; reading: string }): LicenceView {
  const repo = cid.split(":").slice(1).join(":");
  const links = cid.startsWith("civitai:")
    ? [{ label: "Civitai page — licence and permissions", url: `https://civitai.com/models/${repo}` }]
    : [{ label: "Model page — licence stated there", url: `https://huggingface.co/${repo}` }];
  const tag = licenceId ? `Licence tag: ${licenceId} (declared by the uploader)`
                        : "Licence tag: none declared by the uploader";
  const reason = l.reason ?? READ_COMMERCIAL;
  const own = { role: "model" as const, subject: repo, license_id: licenceId, tag, state: l.state,
                reading: reason, known: l.state !== "unknown", links };
  const licences = base
    ? [{ role: "base" as const, subject: base.subject, license_id: null,
         tag: "Licence tag: none declared by the base model's uploader", state: base.state,
         reading: base.reading, known: base.state !== "unknown",
         links: [{ label: "Base model page — licence stated there", url: `https://huggingface.co/${base.subject}` }] },
       own]
    : [own];
  return {
    state: l.state, reason, gated: true, tag, disclaimer: DISCLAIMER,
    confirm_label: "I have checked the licence myself",
    links: licences.flatMap((x) => x.links), derivative: !!base, licences,
  };
}

export function item(o: Partial<ForYouItem> & Pick<ForYouItem, "catalog_id" | "name">): ForYouItem {
  const lic = o.licence ?? { state: "commercial" as const, reason: null, gated: true };
  return {
    display_name: null, source_url: null, primary_trigger: "T2", triggers: [],
    headline: "okuro could add: a new kind of result", reasons: NEW_MODE, details: [],
    budget: budgetOf(14, "placement estimate"),
    score: 0.6, modes: [], target: { kind: "new", module: null, mode: null, label: "new Module suggestion" },
    chains: [], chains_new: 0,
    fit: { runs_via: "itself", placement: "gpu", gpu: "gpu0", speed: "fast", est_vram_gb: 14, quant: null },
    install_state: null, status: "new", last_decision: null,
    ...o,
    licence: lic.licences ? lic : licenceView(o.catalog_id, { state: lic.state, reason: lic.reason ?? undefined },
                                              lic.state === "unknown" ? "other" : "apache-2.0"),
  };
}

export const I2V = item({
  catalog_id: "hf:Lightricks/LTX-2", name: "LTX-2", display_name: "Lightricks/LTX-2",
  source_url: "https://huggingface.co/Lightricks/LTX-2", primary_trigger: "T2",
  triggers: [{ id: "T2", modes: ["i2a-video"], reasons: ["does something no Module here does yet: picture → video with sound — suggest a new Module"] }],
  headline: "okuro could add: picture → video with sound", reasons: NEW_MODE,
  details: ["does something no Module here does yet: picture → video with sound — suggest a new Module"],
  budget: budgetOf(38, "placement estimate"),
  modes: [{ id: "i2a-video", label: "picture → video with sound", covered: false },
          { id: "t2a-video", label: "text → video with sound", covered: false }],
  target: { kind: "new", module: "i2a-video", mode: "i2a-video", label: "new Module suggestion: picture → video with sound" },
  licence: { state: "conditional", reason: "okuro's reading: likely a community licence — free below $10,000,000 yearly revenue, a paid licence above it", gated: true },
  fit: { runs_via: "itself", placement: "gpu", gpu: "gpu0", speed: "usable", est_vram_gb: 38, quant: null },
});

export const SONG = item({
  catalog_id: "hf:ace-step/ACE-Step-v1-3.5B", name: "ACE-Step-v1-3.5B",
  display_name: "ace-step/ACE-Step-v1-3.5B", source_url: "https://huggingface.co/ace-step/ACE-Step-v1-3.5B",
  primary_trigger: "T2",
  triggers: [{ id: "T2", modes: ["song"], reasons: ["does something no Module here does yet: lyrics → sung song — suggest a new Module"] }],
  headline: "okuro could add: lyrics → sung song", reasons: NEW_MODE,
  details: ["does something no Module here does yet: lyrics → sung song — suggest a new Module"],
  budget: budgetOf(7.6, "release manifest, 4 files (a repo with several variants needs only one of them)"),
  modes: [{ id: "song", label: "lyrics → sung song", covered: false }],
  target: { kind: "new", module: "song", mode: "song", label: "new Module suggestion: lyrics → sung song" },
  fit: { runs_via: "itself", placement: "gpu", gpu: "gpu1", speed: "fast", est_vram_gb: 8.2, quant: null },
});

export const SFX = item({
  catalog_id: "hf:stabilityai/stable-audio-open-1.0", name: "stable-audio-open-1.0",
  display_name: "stabilityai/stable-audio-open-1.0", primary_trigger: "T2",
  headline: "okuro could add: text → sound effect", budget: budgetOf(4.6, "placement estimate"),
  modes: [{ id: "sfx", label: "text → sound effect", covered: false }],
  target: { kind: "new", module: "sfx", mode: "sfx", label: "new Module suggestion: text → sound effect" },
  licence: { state: "non_commercial", reason: "okuro's reading: likely non-commercial — personal use only without the provider's licence", gated: true },
  fit: { runs_via: "itself", placement: "gpu", gpu: "gpu1", speed: "fast", est_vram_gb: 4.6, quant: null },
});

export const V2A = item({
  catalog_id: "hf:hkchengrex/MMAudio", name: "MMAudio", display_name: "hkchengrex/MMAudio",
  primary_trigger: "T2", headline: "okuro could add: video → matching sound",
  budget: budgetOf(6, "placement estimate"),
  modes: [{ id: "v2a", label: "video → matching sound", covered: false }],
  target: { kind: "new", module: "v2a", mode: "v2a", label: "new Module suggestion: video → matching sound" },
  licence: { state: "unknown", reason: "okuro's reading: licence not recognised (other) — read it before you use the results", gated: true },
  fit: { runs_via: "itself", placement: "gpu", gpu: "gpu1", speed: "fast", est_vram_gb: 6, quant: null },
});

export const FAMILY = item({
  catalog_id: "civitai:1234", name: "Chroma1-HD", display_name: "Chroma1-HD",
  source_url: "https://civitai.com/models/1234", primary_trigger: "T1",
  triggers: [{ id: "T1", reasons: ["a new model family on Civitai: Chroma"] }],
  headline: "text → picture",
  reasons: ["A new family of models — nothing from it is here yet.", "It would join Draw."],
  details: ["a new model family on Civitai: Chroma"],
  budget: budgetOf(17.8, "placement estimate"),
  modes: [{ id: "t2i", label: "text → picture", covered: true }],
  target: { kind: "existing", module: "draw", mode: "t2i", label: "add to Draw (text → picture)" },
  licence: { state: "commercial", reason: READ_COMMERCIAL, gated: true },
  fit: { runs_via: "itself", placement: "gpu", gpu: "gpu0", speed: "fast", est_vram_gb: 17.8, quant: null },
});

export const UPGRADE = item({
  catalog_id: "hf:Wan-AI/Wan2.2-I2V-A14B", name: "Wan2.2-I2V-A14B", display_name: "Wan-AI/Wan2.2-I2V-A14B",
  primary_trigger: "T3",
  triggers: [{ id: "T3", size: "large", abilities: ["film"], replaces: ["video.wan21"],
               reasons: ["a newer version of the engine Film uses now"] }],
  headline: "picture → video",
  reasons: ["Newer than what Film uses now.", "A big step up."],
  details: ["a newer version of the engine Film uses now"],
  budget: budgetOf(27, "placement estimate"),
  modes: [{ id: "i2v", label: "picture → video", covered: true }],
  target: { kind: "existing", module: "film", mode: "i2v", label: "add to Film (picture → video)" },
  licence: { state: "commercial", reason: READ_COMMERCIAL, gated: true },
  fit: { runs_via: "itself", placement: "gpu", gpu: "gpu0", speed: "fast", est_vram_gb: 27, quant: null },
});

export const CHAINS = item({
  catalog_id: "hf:fudan-generative-ai/hallo3", name: "hallo3", display_name: "fudan-generative-ai/hallo3",
  primary_trigger: "T4",
  triggers: [{ id: "T4", reasons: ["makes 3 new chains possible: text → speech → talking video"] }],
  headline: "picture + speech → talking video",
  reasons: ["Makes 3 new combinations possible, like text → speech → talking video.", "It would join Film."],
  details: ["makes 3 new chains possible: text → speech → talking video"],
  budget: budgetOf(22, "placement estimate"),
  modes: [{ id: "s2v-avatar", label: "picture + speech → talking video", covered: true }],
  target: { kind: "existing", module: "film", mode: "s2v-avatar", label: "add to Film (picture + speech → talking video)" },
  chains: [
    { label: "text → speech → talking video", new: true, status: null, known_good: false },
    { label: "text → picture → talking video", new: true, status: null, known_good: false },
    { label: "speech in another voice → talking video", new: true, status: null, known_good: false },
  ],
  chains_new: 3,
  licence: { state: "commercial", reason: READ_COMMERCIAL, gated: true },
  fit: { runs_via: "itself", placement: "gpu", gpu: "gpu0", speed: "usable", est_vram_gb: 22, quant: null },
});

export const SMALLER = item({
  catalog_id: "hf:Qwen/Qwen-Image", name: "Qwen-Image", display_name: "Qwen/Qwen-Image",
  primary_trigger: "T5",
  triggers: [{ id: "T5", reasons: ["a smaller version fits (Q4_K_M, 12.3 GB on gpu1)"],
               quant: { child_repo: "city96/Qwen-Image-gguf", quant: "Q4_K_M", size_gb: 12.3, fits: ["gpu1"] } }],
  headline: "edit a picture by instruction",
  reasons: ["A smaller version now fits this machine.", "It would join Draw."],
  details: ["a smaller version fits (Q4_K_M, 12.3 GB on gpu1)"],
  budget: budgetOf(12.3, "size of the smaller version that fits, from the source"),
  modes: [{ id: "i2i-edit", label: "edit a picture by instruction", covered: true }],
  target: { kind: "existing", module: "draw", mode: "i2i-edit", label: "add to Draw (edit a picture by instruction)" },
  licence: { state: "commercial", reason: READ_COMMERCIAL, gated: true },
  fit: { runs_via: "smaller version", placement: "gpu", gpu: "gpu1", speed: "usable", est_vram_gb: 13,
         quant: { child_repo: "city96/Qwen-Image-gguf", quant: "Q4_K_M", size_gb: 12.3, fits: ["gpu1"] } },
});

export const EXTRA = item({
  catalog_id: "hf:Comfy-Org/Wan_2.2_ComfyUI_Repackaged", name: "Wan_2.2_ComfyUI_Repackaged", primary_trigger: "T2",
  headline: "okuro could add: first + last picture → video",
  modes: [{ id: "flf2v", label: "first + last picture → video", covered: false }],
  target: { kind: "new", module: "flf2v", mode: "flf2v", label: "new Module suggestion: first + last picture → video" },
});

/** A new-mode card as judgement._mode_entry builds it: the server's words,
 *  its best candidates (each targeting a new Module for THIS mode). */
export function modeEntry(mode: string, label: string, best: ForYouItem[], count = best.length): NewModeEntry {
  const lic: Partial<Record<ForYouItem["licence"]["state"], number>> = {};
  for (const c of best) lic[c.licence.state] = (lic[c.licence.state] ?? 0) + 1;
  const fast = best.filter((c) => c.fit.speed === "fast").length;
  const bits = [`${count} model${count === 1 ? "" : "s"} could do this`];
  if (lic.commercial) bits.push(`${lic.commercial} likely allow${lic.commercial === 1 ? "s" : ""} commercial use (okuro's reading)`);
  if (fast) bits.push(`${fast} run${fast === 1 ? "s" : ""} at full speed`);
  return {
    mode, label, headline: `okuro could add: ${label}`, reasons: NEW_MODE,
    summary: bits.join(" · "), candidate_count: count, licence: lic,
    fit: { full_speed: fast, smaller_version: 0 },
    best: best.map((c) => ({ ...c, target: { kind: "new", module: mode, mode,
                                             label: `new Module suggestion: ${label}` } })),
  };
}

/** Two more ways to a sung song — the grouped card's best three. */
export const SONG_B = item({
  catalog_id: "hf:m-a-p/YuE-s1-7B", name: "YuE-s1-7B", display_name: "m-a-p/YuE-s1-7B",
  primary_trigger: "T2", headline: "okuro could add: lyrics → sung song",
  budget: budgetOf(15.2, "placement estimate"),
  modes: [{ id: "song", label: "lyrics → sung song", covered: false }],
  licence: { state: "commercial", reason: READ_COMMERCIAL, gated: true },
  fit: { runs_via: "itself", placement: "gpu", gpu: "gpu0", speed: "usable", est_vram_gb: 15.2, quant: null },
});
export const SONG_C = item({
  catalog_id: "hf:ace-step/ACE-Step-v1.5", name: "ACE-Step-v1.5", display_name: "ace-step/ACE-Step-v1.5",
  primary_trigger: "T2", headline: "okuro could add: lyrics → sung song",
  budget: budgetOf(9.4, "placement estimate"),
  modes: [{ id: "song", label: "lyrics → sung song", covered: false }],
  licence: { state: "unknown", reason: "okuro's reading: licence not recognised (other) — read it before you use the results", gated: true },
  fit: { runs_via: "itself", placement: "gpu", gpu: "gpu1", speed: "fast", est_vram_gb: 9.4, quant: null },
});

/** The T2 group as the D5d API answers: one entry per new mode. */
export const T2_MODES: NewModeEntry[] = [
  modeEntry("i2a-video", "picture → video with sound", [I2V]),
  modeEntry("song", "lyrics → sung song", [SONG]),
  modeEntry("sfx", "text → sound effect", [SFX]),
  modeEntry("v2a", "video → matching sound", [V2A]),
  modeEntry("flf2v", "first + last picture → video", [EXTRA]),
];

/** A crowded new mode: 7 candidates, the best 3 shown. */
export const SONG_MANY = modeEntry("song", "lyrics → sung song", [SONG, SONG_B, SONG_C], 7);

export const POPULATED: ForYouResponse = {
  groups: [
    { trigger: "T1", label: "new family", count: 1, items: [FAMILY] },
    { trigger: "T2", label: "new mode", count: 5, candidates: 5, items: [], modes: T2_MODES },
    { trigger: "T3", label: "upgrade", count: 1, items: [UPGRADE] },
    { trigger: "T4", label: "chains unlocked", count: 1, items: [CHAINS] },
    { trigger: "T5", label: "a smaller version fits", count: 1, items: [SMALLER] },
  ],
  total: 9, judged: true, counts: { T1: 1, T2: 5, T3: 1, T4: 3, T5: 1, T6: 0 }, set_aside: 0,
};

/** What the live API answers today (2026-10-02: judged, nothing interesting yet). */
export const EMPTY: ForYouResponse = {
  groups: [], total: 0, judged: true, counts: { T1: 0, T2: 0, T3: 0, T4: 0, T5: 0, T6: 0 }, set_aside: 0,
};

export function request(o: Partial<OnboardingRequest> = {}): OnboardingRequest {
  return {
    id: "onb-3f2a9c1d0b7e", catalog_id: SONG.catalog_id, display_name: SONG.display_name,
    modes: ["song"], target_module: "song", target_kind: "new",
    target_label: "new Module suggestion: lyrics → sung song", chains: [],
    licence: { state: "commercial", reason: READ_COMMERCIAL, gated: true, accepted: true },
    fit: { placement: "gpu", gpu: "gpu1", speed: "fast", est_vram_gb: 8.2, quant: null },
    // the SAME object the SONG item carries (one budget function on the server)
    budget: SONG.budget,
    triggers: ["T2"], status: "queued",
    created_at: "2026-10-02T09:12:00Z", updated_at: "2026-10-02T09:12:00Z",
    ...o,
  };
}
