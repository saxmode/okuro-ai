/**
 * Plain words for okuro's internal terms — the GPU page's copy of
 * `okuro.notify.vocab.VOCAB` (the Python side words ntfy, desktop and CLI
 * messages). tests/notify/test_vocab_parity.py fails when the two differ.
 */
export const VOCAB: Record<string, string> = {
  lease: "GPU reservation",
  leases: "GPU reservations",
  leased: "reserved",
  booking: "reservation",
  booked: "reserved",
  headroom: "safety margin",
  "desktop reserve": "space kept for the screen",
  admissible: "usable",
  usable: "usable",
  user_program: "program",
  "user program": "program",
  intruder: "program",
  tenant: "okuro service",
  okuro_tenant: "okuro service",
  overcommit: "over-reserved",
  overcommitted: "over-reserved",
  evict: "unload",
  evicted: "unloaded",
  vram: "GPU memory",
  queue: "waiting line",
  "night rule": "night rule",
  governor: "idle unloader",
  runtime: "AI program",
};

/** The plain word for one internal term (unknown terms: underscores → spaces). */
export const plainWord = (term: string): string =>
  VOCAB[term.toLowerCase()] ?? term.replace(/_/g, " ");

/** gpu_truth holder classes → what the owner reads (same as `okuro gpu status`). */
export const CLASS_WORDS: Record<string, string> = {
  leased: "okuro · reserved",
  governed: "okuro service",
  okuro: "okuro",
  desktop: "screen",
  user_program: "program",
  intruder: "program",
};

/** `{ "0": "ALPHA" }` — the GPU names the API sends (conventions.gpus). */
export type GpuNames = Record<string, string>;

/** The GPU's configured name (ALPHA), else "GPU n" — same rule as okuro.notify.vocab.gpu_name. */
export const gpuLabel = (names: GpuNames | undefined, index: number | null | undefined): string =>
  index == null ? "the GPU" : (names?.[String(index)] ?? `GPU ${index}`);
