/**
 * Uploaded files — the client for /api/files (src/okuro/web/app.py, backed by
 * okuro.files.store). The original is kept in the blob store; units, vectors
 * and an evidence artifact are derived from it.
 *
 * Versions: a file can be replaced by a new version (POST /{id}/version, or
 * POST /{id}/link-version for a file already uploaded). The old version stays
 * but is left out of the list unless `include_versions` is set.
 */
import { api, apiBlob, ApiError, uploadForm } from "@/lib/api";
import type { CaptionEstimate, CaptionSummary } from "@/lib/corpus-media";
import type { JobHandle } from "@/lib/jobs-api";

/** `archive` (a zip) and `folder` are CONTAINERS: their files are rows of
 *  their own carrying `parent_id`. Both are the multi-file contract the
 *  backend is adding; until it lands a zip upload answers 415 "no reader". */
export type FileKind =
  | "text" | "document" | "slides" | "image" | "audio" | "video" | "archive" | "folder";
export type FileStatus = "ok" | "empty" | "failed";

export const FILE_KINDS: readonly FileKind[] = [
  "text", "document", "slides", "image", "audio", "video", "archive", "folder",
];

/** The detail route of one file — the one deep link every page uses. */
export const fileDetailPath = (id: string) => `/know/corpora/${encodeURIComponent(id)}?view=files`;

export function isContainer(kind: FileKind): boolean {
  return kind === "archive" || kind === "folder";
}

export interface ExtractMeta {
  pages?: number;
  slides?: number;
  duration_s?: number;
  language?: string;
  [key: string]: unknown;
}

export interface FileRow {
  id: string;
  sha256: string;
  filename: string;
  mime: string | null;
  byte_size: number;
  kind: FileKind;
  project: string | null;
  title: string;
  artifact_id: string | null;
  extractor: string | null;
  extractor_version: string | null;
  extract_meta: ExtractMeta;
  status: FileStatus;
  error: string | null;
  created_at: string;
  extracted_at: string | null;
  unit_count?: number;
  /** units that have a vector; equal to unit_count once the file is searchable */
  vector_count?: number;
  /** every unit embedded — semantic search can find this file */
  search_ready?: boolean;
  /** live claims this file stands for: KG triples citing its artifact, plus claims its own
   *  extraction repeated that the KG stored for an earlier version (file_claims) */
  claim_count?: number;
  /** the archive or folder this file came from; absent on a top-level file */
  parent_id?: string | null;
  /** id of the first version (= own id for a v1) */
  lineage_id?: string;
  /** the version this one replaced */
  supersedes_id?: string | null;
  /** the version that replaced this one; null on the current version */
  superseded_by?: string | null;
  is_current?: boolean;
  /** 1-based position in the lineage */
  version?: number;
  version_count?: number;
  /** where a discovered file came from (library discover); null or absent on an upload */
  file_source?: FileSource | null;
  /** the corpus page or folder an attachment came from; null on an upload */
  corpus?: FileCorpus | null;
}

/** Where a corpus attachment lives at its source. */
export interface FileCorpus {
  corpus_id: string;
  item_key: string;
  title: string | null;
  url: string | null;
}

/** Provenance of a file ingested from library discover. */
export interface FileSource {
  source: string;
  source_id: string;
  url: string;
  licence: string;
  doi: string;
  isbn: string;
  authors: string[];
  year: number | null;
  fetched_at: string;
}

/** A plain upload whose filename matches a current file with other bytes. */
export interface VersionCandidate {
  id: string;
  title: string;
  version: number;
}

/** What POST /api/files returns on top of the row. Optional because a
 *  container row (archive / folder) need not carry them. */
export interface IngestedFile extends FileRow {
  existed?: boolean;
  units?: number;
  vectors?: number;
  claims_added?: number;
  /** offer "replace it?" — the backend never links on its own */
  version_candidate?: VersionCandidate;
  /** a new version that could not be read: stored on its own, this id stays current */
  kept_current?: string;
  version_error?: string;
  /** what was done with images in this ingest — present only when it held any */
  captions?: CaptionSummary;
}

/**
 * The cloud-cost estimate. Its shape is not fixed yet, so every plausible one
 * is read: a bare USD number, a preformatted string, or an object with an
 * amount and a currency. Absent / null = show nothing.
 */
export type Estimate =
  | number
  | string
  | { amount?: number; usd?: number; currency?: string; label?: string }
  | null;

/** POST /api/files and POST /api/files/folder. `children` is present for a
 *  container (archive / folder); `estimate` may be on the response or the row. */
export interface IngestResponse {
  file: IngestedFile & { estimate?: Estimate };
  children?: IngestedFile[];
  estimate?: Estimate;
}

export interface Claim {
  subject: string;
  predicate: string;
  object: string;
  confidence: number;
}

/** POST /api/files/{id}/claims */
export interface ClaimsResponse {
  file: FileRow;
  claims_added: number;
  claims: Claim[];
}

export interface FileUnit {
  unit_idx: number;
  locator: string | null;
  text: string;
}

export interface FileHit {
  id: string;
  file_id: string;
  /** 0-based unit index — the reader's ?unit= is unit_idx + 1 */
  unit_idx: number;
  locator: string | null;
  text: string;
  title: string;
  filename: string;
  kind: FileKind;
  project: string | null;
  artifact_id: string | null;
  /** null when the search fell back to a text match (embed service down) */
  similarity: number | null;
}

export interface DiffUnit {
  unit_idx: number;
  locator: string | null;
  text: string;
}

export interface DiffChange {
  old_locator: string | null;
  new_locator: string | null;
  old_unit_idx: number;
  new_unit_idx: number;
  similarity: number;
  measure: "identical" | "vector" | "text";
  matched_by: "text" | "locator" | "similarity" | "position";
  /** unified diff lines: "+ added", "- removed", " context", "@@ …" */
  diff: string[];
  diff_truncated: boolean;
}

export interface DiffSide {
  id: string;
  title: string;
  filename: string;
  version: number;
  created_at: string;
  unit_count: number;
  is_current: boolean;
}

export interface ClaimTriple {
  subject: string;
  predicate: string;
  object: string;
}

/** GET /api/files/{id}/diff */
export interface VersionDiff {
  old: DiffSide;
  new: DiffSide;
  summary: {
    units_old: number;
    units_new: number;
    added: number;
    removed: number;
    changed: number;
    unchanged: number;
    /** share of the OLD version's units that are word for word the same */
    percent_unchanged: number | null;
    claims_old: number;
    claims_new: number;
    claims_added: number;
    claims_removed: number;
    claims_kept: number;
  };
  added: DiffUnit[];
  removed: DiffUnit[];
  changed: DiffChange[];
  claims: { added: ClaimTriple[]; removed: ClaimTriple[]; kept: number; note: string | null };
}

/** GET /api/files/{id}/units — one window of units; `end` is exclusive. */
export interface UnitWindow {
  file_id: string;
  total: number;
  start: number;
  end: number;
  /** the `from` of the following window; null at the end */
  next: number | null;
  units: FileUnit[];
}

/** GET /api/files/{id}/search — find inside one file. */
export interface InFileHit {
  unit_idx: number;
  locator: string | null;
  /** null in text mode (no vectors / embedder down) */
  similarity: number | null;
  /** the query text itself occurs in the unit */
  exact: boolean;
  snippet: string;
}

export interface InFileSearch {
  file_id: string;
  query: string;
  mode: "semantic" | "text";
  hits: InFileHit[];
}

/** GET /api/files/{id}/claims — one claim the file stands for. */
export interface FileClaim {
  triple_id: string;
  subject: string;
  predicate: string;
  object: string;
  confidence: number;
  created_at: string | null;
  /** false = the KG row cites an earlier version's artifact */
  cites_file: boolean;
  source_artifact_id: string | null;
}

export interface FileClaimsPage {
  file_id: string;
  /** equals the row's claim_count */
  count: number;
  limit: number;
  offset: number;
  claims: FileClaim[];
}

/** DELETE /api/files/{id} — what went (or, with dryRun, what would). */
export interface FileDeleteResult {
  dry_run?: boolean;
  files: Pick<FileRow, "id" | "title" | "filename" | "kind" | "project" | "parent_id" | "sha256">[];
  units: number;
  now_current?: string[];
  blobs_removed?: string[];
  blobs_kept?: { sha256: string; why: string }[];
  [count: string]: unknown;
}

export interface UploadOptions {
  project?: string;
  title?: string;
  claims?: boolean;
  force?: boolean;
  /** tri-state: undefined = this machine's engine only, true = cloud allowed, false = off */
  captionImages?: boolean;
}

function query(params: Record<string, string | number | undefined>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== "") q.append(k, String(v));
  }
  const s = q.toString();
  return s ? `?${s}` : "";
}

export const filesApi = {
  list: (opts: { project?: string; kind?: FileKind; limit?: number; includeVersions?: boolean } = {}) => {
    const { includeVersions, ...rest } = opts;
    return api<{ files: FileRow[] }>(
      `/api/files${query({ ...rest, include_versions: includeVersions ? 1 : undefined })}`,
    );
  },

  get: (id: string) =>
    // `children` is read when a container's detail carries them (assumed, not
    // yet in the contract); otherwise the page falls back to the list.
    api<{ file: FileRow; units: FileUnit[]; children?: FileRow[] }>(
      `/api/files/${encodeURIComponent(id)}`,
    ),

  search: (q: string, opts: { project?: string; limit?: number } = {}) =>
    api<{ hits: FileHit[] }>(`/api/files/search${query({ q, ...opts })}`),

  upload: (
    file: File,
    opts: UploadOptions = {},
    onProgress?: (loaded: number, total: number) => void,
  ) => {
    const form = new FormData();
    form.append("file", file, file.name);
    if (opts.project) form.append("project", opts.project);
    if (opts.title) form.append("title", opts.title);
    form.append("claims", String(opts.claims ?? false));
    form.append("force", String(opts.force ?? false));
    if (opts.captionImages !== undefined) form.append("caption_images", String(opts.captionImages));
    // 202 job handle for audio/video, > 25 MB or a zip of > 20 files — see splitJob
    return uploadForm<IngestResponse | JobHandle>("/api/files", form, onProgress);
  },

  /** Ingest a folder on the okuro host. 404/405 = the backend has no such
   *  route yet — see `isNotAvailable`. */
  ingestFolder: (
    path: string,
    opts: { project?: string; recursive?: boolean; captionImages?: boolean } = {},
  ) =>
    api<IngestResponse | JobHandle>("/api/files/folder", {
      method: "POST",
      body: JSON.stringify({
        path,
        project: opts.project || null,
        recursive: opts.recursive ?? true,
        // omitted, not null: absent = this machine's engine only
        ...(opts.captionImages !== undefined ? { caption_images: opts.captionImages } : {}),
      }),
    }),

  /** Dry run of a folder ingest: the caption estimate only, nothing ingested. */
  estimateFolderCaptions: (path: string, opts: { recursive?: boolean; captionImages?: boolean } = {}) =>
    api<{ estimate: CaptionEstimate }>("/api/files/folder", {
      method: "POST",
      body: JSON.stringify({
        path,
        recursive: opts.recursive ?? true,
        estimate_captions: true,
        ...(opts.captionImages !== undefined ? { caption_images: opts.captionImages } : {}),
      }),
    }),

  /** New title (3+ characters); the evidence artifact follows. */
  rename: (id: string, title: string) =>
    api<{ file: FileRow }>(`/api/files/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify({ title }),
    }),

  /** Extract claims from an already ingested file — one LLM call over its units. */
  extractClaims: (id: string) =>
    api<ClaimsResponse | JobHandle>(`/api/files/${encodeURIComponent(id)}/claims`, { method: "POST" }),

  /** A window of units by 0-based unit_idx: `from` inclusive, `to` exclusive (default 50, cap 500). */
  units: (id: string, opts: { from?: number; to?: number; limit?: number } = {}) =>
    api<UnitWindow>(`/api/files/${encodeURIComponent(id)}/units${query(opts)}`),

  /** Find inside one file — every unit ranked; text match in reading order without vectors. */
  searchIn: (id: string, q: string, limit?: number) =>
    api<InFileSearch>(`/api/files/${encodeURIComponent(id)}/search${query({ q, limit })}`),

  /** The claims a file stands for (count = claim_count), paged. */
  claims: (id: string, opts: { limit?: number; offset?: number } = {}) =>
    api<FileClaimsPage>(`/api/files/${encodeURIComponent(id)}/claims${query(opts)}`),

  /** Delete a file for good (owner-confirmed). `dryRun` lists what would go. */
  remove: (id: string, opts: { cascade?: boolean; lineage?: boolean; dryRun?: boolean } = {}) =>
    api<FileDeleteResult>(
      `/api/files/${encodeURIComponent(id)}${query({
        confirm: opts.dryRun ? undefined : "true",
        dry_run: opts.dryRun ? "true" : undefined,
        cascade: opts.cascade ? "true" : undefined,
        lineage: opts.lineage ? "true" : undefined,
      })}`,
      { method: "DELETE" },
    ),

  /** Every version of a file, oldest first. */
  versions: (id: string) =>
    api<{ versions: FileRow[] }>(`/api/files/${encodeURIComponent(id)}/versions`),

  /** What changed from `against` (default: the version `id` replaced) to `id`. */
  diff: (id: string, against?: string) =>
    api<VersionDiff>(`/api/files/${encodeURIComponent(id)}/diff${query({ against })}`),

  /** Upload a new version of `id`; the old one stays. Title defaults to the old title. */
  uploadVersion: (
    id: string,
    file: File,
    opts: { title?: string; claims?: boolean } = {},
    onProgress?: (loaded: number, total: number) => void,
  ) => {
    const form = new FormData();
    form.append("file", file, file.name);
    if (opts.title) form.append("title", opts.title);
    form.append("claims", String(opts.claims ?? false));
    return uploadForm<IngestResponse | JobHandle>(`/api/files/${encodeURIComponent(id)}/version`, form, onProgress);
  },

  /** Make the already uploaded file `id` the new version of `supersedes`. */
  linkVersion: (id: string, supersedes: string) =>
    api<{ file: FileRow }>(`/api/files/${encodeURIComponent(id)}/link-version`, {
      method: "POST",
      body: JSON.stringify({ supersedes }),
    }),

  /** The stored original, fetched with the bearer — see `apiBlob`. */
  original: (id: string) => apiBlob(`/api/files/${encodeURIComponent(id)}/original`),
};

/**
 * "v2" on the current version of a file that has several, "v1 · replaced by
 * v2" on an older one, null on a file with one version (or an older backend).
 * A lineage is a straight line, so the replacement is always the next number.
 */
export function versionNote(f: FileRow): string | null {
  if (!f.version || (f.version_count ?? 1) < 2) return null;
  if (f.is_current === false) return `v${f.version} · replaced by v${f.version + 1}`;
  return `v${f.version}`;
}

/** "+" / "-" / "@@" / context — how one unified-diff line is drawn. */
export function diffLineKind(line: string): "add" | "remove" | "hunk" | "context" {
  if (line.startsWith("@@")) return "hunk";
  if (line.startsWith("+")) return "add";
  if (line.startsWith("-")) return "remove";
  return "context";
}

/** "page 3 · 4 pages" style facts from extract_meta, in a fixed order. */
export function metaFacts(meta: ExtractMeta): string[] {
  const out: string[] = [];
  if (typeof meta.pages === "number") out.push(`${meta.pages} ${meta.pages === 1 ? "page" : "pages"}`);
  if (typeof meta.slides === "number") out.push(`${meta.slides} ${meta.slides === 1 ? "slide" : "slides"}`);
  if (typeof meta.duration_s === "number") out.push(clock(meta.duration_s));
  if (typeof meta.language === "string" && meta.language) out.push(meta.language);
  return out;
}

/** "arxiv · CC BY 4.0 · 2024 · doi 10.1/x" — the Source fact, null on an upload. */
export function sourceFact(src: FileSource | null | undefined): string | null {
  if (!src) return null;
  const parts = [src.source, src.licence || "licence unknown"];
  if (src.year) parts.push(String(src.year));
  if (src.doi) parts.push(`doi ${src.doi}`);
  else if (src.isbn) parts.push(`ISBN ${src.isbn}`);
  return parts.join(" · ");
}

/** Seconds as h:mm:ss (or m:ss under an hour) — the same clock the locators use. */
export function clock(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const ss = String(s % 60).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

/** A route the running backend does not have: 404, or 405 because
 *  `/api/files/{id}` matches the path for GET only. */
export function isNotAvailable(e: unknown): boolean {
  return e instanceof ApiError && (e.status === 404 || e.status === 405);
}

/** The estimate as one display string, or null when there is nothing to show. */
export function formatEstimate(res: Pick<IngestResponse, "file" | "estimate">): string | null {
  const e = res.estimate ?? res.file.estimate;
  if (e === null || e === undefined || e === "") return null;
  if (typeof e === "string") return e;
  if (typeof e === "number") return Number.isFinite(e) ? `$${e.toFixed(2)}` : null;
  if (e.label) return e.label;
  const amount = e.amount ?? e.usd;
  if (typeof amount !== "number" || !Number.isFinite(amount)) return null;
  const currency = e.currency ?? "USD";
  return currency === "USD" ? `$${amount.toFixed(2)}` : `${amount.toFixed(2)} ${currency}`;
}

export interface FileGroup {
  row: FileRow;
  children: FileRow[];
}

/**
 * Rows under their container. A row whose `parent_id` names a row in the same
 * list goes under it; any other row is top-level — so a list without
 * `parent_id` (the backend before the column) stays flat, and a child whose
 * container is filtered out or paged away is shown on its own rather than lost.
 * Order is the list's own (newest first) at both levels.
 */
export function groupByParent(rows: FileRow[]): FileGroup[] {
  const ids = new Set(rows.map((r) => r.id));
  const kids = new Map<string, FileRow[]>();
  const top: FileRow[] = [];
  for (const r of rows) {
    if (r.parent_id && r.parent_id !== r.id && ids.has(r.parent_id)) {
      const list = kids.get(r.parent_id) ?? [];
      list.push(r);
      kids.set(r.parent_id, list);
    } else {
      top.push(r);
    }
  }
  return top.map((row) => ({ row, children: kids.get(row.id) ?? [] }));
}
