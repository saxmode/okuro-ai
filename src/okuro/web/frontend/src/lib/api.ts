/**
 * Typed API client for the okuro orchestrator.
 *
 * Talks directly to the FastAPI backend (same origin in prod,
 * proxied via Vite in dev).  Bearer token auth for mutations.
 */

import type {
  TaskSummary,
  TaskDetail,
  TaskState,
  LogEntry,
  ArtifactInfo,
  ArtifactStatus,
  DeliveryInfo,
  ActivityEvent,
  CreateTaskRequest,
  CreateTaskResponse,
  ContinueTaskRequest,
  PhaseSummary,
  SystemStatus,
  RoleInfo,
  RoleDetail,
  RoleFitDetail,
  FleetFit,
  RoleKnowledgeEntry,
  RoleMaintenanceSummary,
  MaintenanceJob,
  MaintenanceBulkResponse,
  StructureSourceList,
  ToolCatalog,
  FlowSummary,
  FlowDetail,
  RolePlacement,
  RecurringDef,
  TaskKind,
  TaskTier,
  PanelRole,
  PositionSummary,
  DiscussionState,
  AuthorityEntry,
  GraphNode,
  GraphEdge,
  DeliberationStrategy,
  OnboardingState,
  DetectionResult,
  DesignOption,
  QuestionnaireItem,
  InferenceCli,
  CliState,
  CliActionResult,
  ConsumersResponse,
  PreviewState,
  CapabilityGap,
} from "@/types/api";
import { answerTokenHeader } from "./answer-token";
import type { RecipeComparison } from "@/types/projection";
import type { JobHandle } from "./jobs-api";
import { SCOPE_HEADER, noteScope, scopeHeader } from "./isolation-scope";
import { detachFiles } from "./upload-body";

// -- Auth --

let _token: string | null = null;

export async function getToken(force = false): Promise<string> {
  if (_token && !force) return _token;
  _token = null;
  const res = await fetch("/api/auth/token");
  if (!res.ok) {
    // 503 = the OS keyring is locked; the body names the fix (see
    // SecretsLockedBanner). Surface it instead of a generic failure.
    let detail: unknown;
    try { detail = await res.json(); } catch { detail = undefined; }
    const msg = (detail as { detail?: string } | undefined)?.detail;
    throw new ApiError(msg || "Failed to fetch auth token", res.status, detail);
  }
  const data = (await res.json()) as { token: string };
  _token = data.token;
  return _token;
}

/** Synchronously read the cached bearer (warm after the first authed call).
 *  Used to tokenize `<img src>` URLs that can't carry an Authorization header. */
export function cachedToken(): string {
  return _token ?? "";
}

async function authHeaders(): Promise<Record<string, string>> {
  const token = await getToken();
  return { Authorization: `Bearer ${token}` };
}

// -- External URL routing --

/**
 * Open ``url`` in the user's default system browser, working around
 * pywebview.
 *
 * pywebview's backends (Qt and WebView2 today; GTK and Cocoa did too) silently drop
 * ``window.open(url, "_blank")`` and ``<a target="_blank">`` clicks
 * unless the host wires a backend-specific new-window handler. We
 * route through a Python js_api bridge instead (web_launcher.py
 * ``_WindowApi.open_external``), which uses ``webbrowser.open``.
 *
 * In a real browser ``window.pywebview`` is undefined, so we fall back
 * to plain ``window.open`` — the regular OS browser handles it.
 *
 * Same-origin ``blob:`` URLs are NOT external — pywebview can render
 * them inline, and ``open_in_browser`` would refuse the scheme. Caller
 * keeps using ``window.open`` for those (see ``previewApi.openResult``).
 */
export async function openExternal(url: string): Promise<void> {
  if (window.pywebview?.api?.open_external) {
    try {
      await window.pywebview.api.open_external(url);
      return;
    } catch {
      // Fall through to window.open as a best-effort backup. In normal
      // operation the bridge call returns false (not throws) on refusal,
      // but if the backend is wedged we'd rather try the (likely-dropped)
      // window.open than do nothing.
    }
  }
  window.open(url, "_blank", "noopener,noreferrer");
}

// -- Fetch helpers --

export class ApiError extends Error {
  status: number;
  details?: unknown;
  constructor(message: string, status: number, details?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.details = details;
  }
}

export async function api<T>(
  endpoint: string,
  opts?: RequestInit,
  _retried = false,
): Promise<T> {
  // isolation-carryover — a write carries the isolated scope its page's state belongs
  // to, read NOW (before any await): the scope the caller checked its state against
  const stamp = scopeHeader(opts?.method);
  // All /api/* endpoints (except /api/auth/token and /api/health) require
  // bearer auth — see audit(C7).
  const auth = await authHeaders();

  // Don't force Content-Type for FormData — the browser sets it with the
  // multipart boundary. Same for Blob/ArrayBuffer direct uploads.
  const isFormLike =
    typeof FormData !== "undefined" && opts?.body instanceof FormData;
  // A file leaves as bytes in memory, never disk-backed: WebKit sends a
  // disk-backed File's multipart body EMPTY (lib/upload-body.ts). Once — the
  // 401 retry reuses the copy.
  if (isFormLike && !_retried) opts = { ...opts, body: await detachFiles(opts!.body as FormData) };
  const res = await fetch(endpoint, {
    ...opts,
    headers: {
      ...(isFormLike ? {} : { "Content-Type": "application/json" }),
      ...auth,
      // B8 (X01) — an answer carries the state its screen showed.
      ...answerTokenHeader(endpoint, opts?.method),
      ...stamp,
      ...opts?.headers,
    },
  });

  // Auto-recover from token rotation (the retry keeps the first stamp)
  if (res.status === 401 && !_retried) {
    await getToken(true);
    return api<T>(endpoint, { ...opts, headers: { ...stamp, ...(opts?.headers as Record<string, string> | undefined) } }, true);
  }

  if (!res.ok) {
    // a write refused because the isolated scope changed under this page: learn it now
    const scopeNow = res.status === 409 ? res.headers?.get?.(SCOPE_HEADER) : null;
    if (scopeNow) noteScope(scopeNow);
    let detail: unknown;
    try {
      detail = await res.json();
    } catch {
      detail = res.statusText;
    }
    // FastAPI returns string detail for HTTPException, but an ARRAY of
    // {loc, msg, type, input} for Pydantic validation errors. Naively
    // String()'ing the array yields "[object Object]" — useless. Flatten
    // validation errors into a readable "field: msg; field: msg" string.
    let msg = res.statusText;
    if (typeof detail === "object" && detail !== null) {
      const rec = detail as Record<string, unknown>;
      const inner = rec.detail;
      if (typeof inner === "string") {
        msg = inner;
      } else if (Array.isArray(inner)) {
        msg = inner
          .map((item) => {
            if (typeof item === "string") return item;
            if (item && typeof item === "object") {
              const e = item as { loc?: unknown[]; msg?: string };
              const where = Array.isArray(e.loc)
                ? e.loc.slice(1).join(".")
                : "";
              return where ? `${where}: ${e.msg ?? ""}` : (e.msg ?? "");
            }
            return String(item);
          })
          .filter(Boolean)
          .join("; ") || res.statusText;
      } else if (
        inner && typeof inner === "object" &&
        typeof (inner as { message?: unknown }).message === "string"
      ) {
        // okuro.notify.errors.plain_error: a plain sentence for the owner;
        // the raw error stays in `details` (shown folded — lib/error-toast).
        msg = (inner as { message: string }).message;
      } else if (
        inner && typeof inner === "object" &&
        typeof (inner as { error?: unknown }).error === "string"
      ) {
        // A structured refusal ({error, ...facts}) — the closed-task 409 (F3)
        // and the workflow-run refusals. Its sentence is the message; the
        // facts stay on `details` for a caller that wants them.
        msg = (inner as { error: string }).error;
      } else if (inner !== undefined) {
        msg = JSON.stringify(inner);
      }
    }
    throw new ApiError(msg, res.status, detail);
  }

  if (res.status === 204) return undefined as T;
  return res.json();
}

/** A bearer-gated route whose body is TEXT, not JSON — an emitted stylesheet,
    an artifact's raw content. Exported because the settings design tab reads a
    kit's sheet to draw its swatches. */
export async function apiText(endpoint: string): Promise<string> {
  const auth = await authHeaders();
  const res = await fetch(endpoint, { headers: auth });
  if (!res.ok) throw new ApiError(res.statusText, res.status);
  return res.text();
}

/**
 * POST a multipart form with upload progress. `fetch` reports no upload
 * progress, so this is XHR — the same send / 401-retry / detail shape as the
 * two inline copies in `taskApi.create` and `taskApi.continue`.
 */
export async function uploadForm<T>(
  endpoint: string,
  form: FormData,
  onProgress?: (loaded: number, total: number) => void,
): Promise<T> {
  // bytes in memory, never a disk-backed File (lib/upload-body.ts)
  const upload = await detachFiles(form);
  const send = (token: string) =>
    new Promise<{ status: number; body: unknown }>((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", endpoint);
      xhr.responseType = "json";
      xhr.setRequestHeader("Authorization", `Bearer ${token}`);
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) onProgress?.(e.loaded, e.total);
      };
      xhr.onload = () => resolve({ status: xhr.status, body: xhr.response });
      xhr.onerror = () => reject(new ApiError("Network error", 0));
      xhr.onabort = () => reject(new ApiError("Upload aborted", 0));
      xhr.send(upload);
    });

  let { status, body } = await send(await getToken());
  if (status === 401) ({ status, body } = await send(await getToken(true)));
  if (status < 200 || status >= 300) {
    const detail =
      body && typeof body === "object" && "detail" in body
        ? String((body as Record<string, unknown>).detail)
        : `HTTP ${status}`;
    throw new ApiError(detail, status, body);
  }
  return body as T;
}

/** GET a bearer-gated route as a Blob — for anything a native `<a href>` /
 *  `<img src>` would load, which cannot carry the Authorization header. */
export async function apiBlob(endpoint: string): Promise<Blob> {
  const send = async (token: string) =>
    fetch(endpoint, { headers: { Authorization: `Bearer ${token}` } });
  let res = await send(await getToken());
  if (res.status === 401) res = await send(await getToken(true));
  if (!res.ok) throw new ApiError(res.statusText, res.status);
  return res.blob();
}

function qs(params?: Record<string, string | number | boolean | undefined>): string {
  if (!params) return "";
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined) q.append(k, String(v));
  }
  const s = q.toString();
  return s ? `?${s}` : "";
}

// -- Task API --

export const taskApi = {
  list: (params?: { status?: string; limit?: number }) =>
    api<{ tasks: TaskSummary[]; total: number }>(`/api/tasks${qs(params)}`),

  get: (id: string) => api<TaskDetail>(`/api/tasks/${id}`),

  getState: (id: string) => api<TaskState>(`/api/tasks/${id}/state`),

  getAwaiting: (id: string) =>
    api<{ task_id: string; status?: string; awaiting: import("@/types/api").AwaitingState | null }>(
      `/api/tasks/${id}/awaiting`,
    ),

  getSnapshot: (id: string) =>
    api<import("@/types/api").TaskSnapshot>(`/api/tasks/${id}/snapshot`),

  getLogs: (id: string, limit = 100) =>
    api<{ task_id: string; logs: LogEntry[] }>(
      `/api/tasks/${id}/logs?limit=${limit}`,
    ),

  getArtifacts: (id: string) =>
    api<{ task_id: string; artifacts: ArtifactInfo[] }>(
      `/api/tasks/${id}/artifacts`,
    ),

  getDeliveries: (id: string) =>
    api<{ task_id: string; deliveries: DeliveryInfo[] }>(
      `/api/tasks/${id}/deliveries`,
    ),

  getDelivery: (deliveryId: string) =>
    api<DeliveryInfo & { body?: string | null }>(
      `/api/deliveries/${encodeURIComponent(deliveryId)}`,
    ),

  getArtifact: (id: string, name: string) =>
    apiText(`/api/tasks/${id}/artifacts/${encodeURIComponent(name)}`),

  /**
   * Fetch a binary artifact as a Blob. The browser won't attach an
   * Authorization header to `<img src>` / `<video src>` / `<iframe src>`
   * / `<a href download>`, so bearer-gated artifacts can't be loaded
   * directly by URL. Fetching here (with bearer) + converting to an
   * object URL lets those tags render normally from a blob: origin.
   * Caller owns the returned URL: `URL.revokeObjectURL` on unmount.
   */
  getArtifactBlob: async (id: string, name: string): Promise<Blob> => {
    const path = `/api/tasks/${id}/artifacts/${encodeURIComponent(name)}`;
    const send = async (token: string) =>
      fetch(path, { headers: { Authorization: `Bearer ${token}` } });
    let token = await getToken();
    let res = await send(token);
    if (res.status === 401) {
      token = await getToken(true);
      res = await send(token);
    }
    if (!res.ok) throw new ApiError(res.statusText, res.status);
    return res.blob();
  },

  getActivity: (id: string, limit = 20000) =>
    api<{ task_id: string; events: ActivityEvent[] }>(
      `/api/tasks/${id}/activity?limit=${limit}`,
    ),

  // Durable, authoritative review history from the task_events store —
  // verdict + load-bearing findings + scorer rubric for every review pass,
  // independent of the best-effort activity feed.
  getReview: (id: string, limit = 50) =>
    api<import("@/types/api").TaskReviewResponse>(
      `/api/tasks/${id}/review?limit=${limit}`,
    ),

  // F3 — post-flow rating. getFeedback 404s when the flow was never rated;
  // callers treat that as "unrated" rather than an error.
  getFeedback: (id: string) =>
    api<import("@/types/api").FlowFeedback>(`/api/tasks/${id}/feedback`),
  submitFeedback: (id: string, body: import("@/types/api").FlowFeedbackSubmit) =>
    api<import("@/types/api").FlowFeedback>(`/api/tasks/${id}/feedback`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  create: (
    data: CreateTaskRequest,
    opts?: {
      files?: File[];
      onProgress?: (loaded: number, total: number) => void;
      /** lib/task-start.ts — the click's start id header. */
      headers?: Record<string, string>;
    },
  ): Promise<CreateTaskResponse> => {
    const files = opts?.files ?? [];
    if (files.length === 0) {
      return api<CreateTaskResponse>("/api/tasks", {
        method: "POST",
        body: JSON.stringify(data),
        headers: opts?.headers,
      });
    }
    // Multipart path — files present. Switch to XHR so we get upload progress.
    return (async () => {
      const form = new FormData();
      form.append("description", data.description);
      if (data.mode) form.append("mode", data.mode);
      form.append("dry_run", String(data.dry_run ?? false));
      form.append("auto_approve", String(data.auto_approve ?? false));
      if (data.preferred_cli) form.append("preferred_cli", data.preferred_cli);
      if (data.intelligence) form.append("intelligence", data.intelligence);
      if (data.review_trigger)
        form.append("review_trigger", data.review_trigger);
      if (data.required_roles?.length)
        form.append("required_roles", data.required_roles.join(","));
      if (data.source_todo_id)
        form.append("source_todo_id", data.source_todo_id);
      if (data.source_thought_id)
        form.append("source_thought_id", data.source_thought_id);
      if (data.skip_intake) form.append("skip_intake", "true");
      // P5.4 — sent only as a complete instruction. A channel with no
      // recipient describes a delivery that will never happen, and the
      // backend drops it; not sending it keeps both sides agreeing on what
      // was asked for.
      if (data.fast_track) form.append("fast_track", "true");
      if (data.audience) {
        form.append("audience", data.audience);
        if (data.delivery_channel)
          form.append("delivery_channel", data.delivery_channel);
        if (data.delivery_brand_id)
          form.append("delivery_brand_id", data.delivery_brand_id);
      }
      if (data.autopilot != null)
        form.append("autopilot", String(data.autopilot));
      files.forEach((f, i) => form.append(`file_${i}`, f, f.name));
      // bytes in memory, never a disk-backed File (lib/upload-body.ts)
      const upload = await detachFiles(form);

      const send = (token: string) =>
        new Promise<{ status: number; body: unknown }>((resolve, reject) => {
          const xhr = new XMLHttpRequest();
          xhr.open("POST", "/api/tasks");
          xhr.responseType = "json";
          xhr.setRequestHeader("Authorization", `Bearer ${token}`);
          for (const [k, v] of Object.entries(opts?.headers ?? {})) xhr.setRequestHeader(k, v);
          xhr.upload.onprogress = (e) => {
            if (e.lengthComputable) opts?.onProgress?.(e.loaded, e.total);
          };
          xhr.onload = () => resolve({ status: xhr.status, body: xhr.response });
          xhr.onerror = () => reject(new ApiError("Network error", 0));
          xhr.onabort = () => reject(new ApiError("Upload aborted", 0));
          xhr.send(upload);
        });

      let token = await getToken();
      let { status, body } = await send(token);
      if (status === 401) {
        token = await getToken(true);
        ({ status, body } = await send(token));
      }
      if (status < 200 || status >= 300) {
        const detail =
          body && typeof body === "object" && "detail" in body
            ? String((body as Record<string, unknown>).detail)
            : `HTTP ${status}`;
        throw new ApiError(detail, status, body);
      }
      return body as CreateTaskResponse;
    })();
  },

  preview: (data: { description: string; required_roles?: string[] }) =>
    api<{
      phases: PhaseSummary[];
      required_roles: string[];
      description: string;
    }>("/api/tasks/preview", {
      method: "POST",
      body: JSON.stringify(data),
    }),

  continue: (
    id: string,
    data: ContinueTaskRequest,
    opts?: {
      files?: File[];
      onProgress?: (loaded: number, total: number) => void;
    },
  ): Promise<CreateTaskResponse> => {
    const files = opts?.files ?? [];
    if (files.length === 0) {
      return api<CreateTaskResponse>(`/api/tasks/${id}/continue`, {
        method: "POST",
        body: JSON.stringify(data),
      });
    }
    // Multipart path — files present. Mirrors taskApi.create: XHR for upload
    // progress; backend saves files under tasks/{id}/inputs/ and appends an
    // "Attached files:" block to the continuation prompt.
    return (async () => {
      const form = new FormData();
      form.append("description", data.description);
      form.append("dry_run", String(data.dry_run ?? false));
      form.append("auto_approve", String(data.auto_approve ?? false));
      if (data.preferred_cli) form.append("preferred_cli", data.preferred_cli);
      if (data.intelligence) form.append("intelligence", data.intelligence);
      if (data.review_trigger)
        form.append("review_trigger", data.review_trigger);
      files.forEach((f, i) => form.append(`file_${i}`, f, f.name));
      // bytes in memory, never a disk-backed File (lib/upload-body.ts)
      const upload = await detachFiles(form);

      const send = (token: string) =>
        new Promise<{ status: number; body: unknown }>((resolve, reject) => {
          const xhr = new XMLHttpRequest();
          xhr.open("POST", `/api/tasks/${id}/continue`);
          xhr.responseType = "json";
          xhr.setRequestHeader("Authorization", `Bearer ${token}`);
          xhr.upload.onprogress = (e) => {
            if (e.lengthComputable) opts?.onProgress?.(e.loaded, e.total);
          };
          xhr.onload = () => resolve({ status: xhr.status, body: xhr.response });
          xhr.onerror = () => reject(new ApiError("Network error", 0));
          xhr.onabort = () => reject(new ApiError("Upload aborted", 0));
          xhr.send(upload);
        });

      let token = await getToken();
      let { status, body } = await send(token);
      if (status === 401) {
        token = await getToken(true);
        ({ status, body } = await send(token));
      }
      if (status < 200 || status >= 300) {
        const detail =
          body && typeof body === "object" && "detail" in body
            ? String((body as Record<string, unknown>).detail)
            : `HTTP ${status}`;
        throw new ApiError(detail, status, body);
      }
      return body as CreateTaskResponse;
    })();
  },

  resume: (id: string) =>
    api<CreateTaskResponse>(`/api/tasks/${id}/resume`, { method: "POST" }),

  retry: (id: string) =>
    api<CreateTaskResponse & { subtasks_reset: number }>(
      `/api/tasks/${id}/retry`,
      { method: "POST" },
    ),

  cancel: (id: string) =>
    api<{ status: string; task_id: string; killed_pids: number[] }>(
      `/api/tasks/${id}/cancel`,
      { method: "POST" },
    ),

  delete: (id: string, force = false) =>
    api<{ status: string; task_id: string }>(
      `/api/tasks/${id}${force ? "?force=true" : ""}`,
      { method: "DELETE" },
    ),

  rename: (id: string, description: string) =>
    api<{ status: string; task_id: string; description: string }>(
      `/api/tasks/${id}`,
      { method: "PATCH", body: JSON.stringify({ description }) },
    ),

  deleteIntervention: (id: string, interventionId: string) =>
    api<{ status: string; task_id: string; intervention_id: string }>(
      `/api/tasks/${id}/interventions/${interventionId}`,
      { method: "DELETE" },
    ),

  /** Re-plan primitive — apply valid plan changes on their own (true) or
   *  ask the owner first (false). */
  setAutoReplan: (id: string, autoReplan: boolean) =>
    api<{ status: string; task_id: string; auto_replan: boolean }>(
      `/api/tasks/${id}/auto-replan`,
      { method: "PUT", body: JSON.stringify({ auto_replan: autoReplan }) },
    ),
  setIntelligence: (id: string, intelligence: string) =>
    api<{ status: string; task_id: string; intelligence: string }>(
      `/api/tasks/${id}/intelligence`,
      { method: "PUT", body: JSON.stringify({ intelligence }) },
    ),

  setProjectPath: (id: string, projectPath: string) =>
    api<{ status: string; task_id: string; project_path: string }>(
      `/api/tasks/${id}/project-path`,
      { method: "PUT", body: JSON.stringify({ project_path: projectPath }) },
    ),

  /**
   * Ranked candidate project_paths for the picker UI. Used when a task
   * has no declared project_path (legacy tasks, or subagents that
   * didn't set brief['project_path']). The user picks one explicitly
   * via setProjectPath — there is NO auto-apply.
   */
  projectPathSuggestions: (id: string, topN = 3) =>
    api<{
      suggestions: Array<{
        path: string;
        hits: number;
        build_markers: string[];
        has_git: boolean;
      }>;
    }>(`/api/tasks/${id}/project-path/suggestions?top_n=${topN}`),

  setSubtaskModel: (id: string, subtaskId: string, model: string) =>
    api<{ status: string; task_id: string; subtask_id: string; model: string }>(
      `/api/tasks/${id}/subtasks/${subtaskId}/model`,
      { method: "PATCH", body: JSON.stringify({ model }) },
    ),

  /** Owner decision A — answer a question a part's AI put to you. */
  answerOwnerQuestion: (id: string, questionId: string, body: { option_id?: string; text?: string }) =>
    api<{ status: string; task_id: string; question_id: string; effect: string; follow_up?: string }>(
      `/api/tasks/${id}/owner-questions/${encodeURIComponent(questionId)}/answer`,
      { method: "POST", body: JSON.stringify(body) },
    ),

  approve: (
    id: string,
    subtaskId: string,
    action: "approve" | "skip" | "reject",
  ) =>
    api<{ status: string; subtask_id: string; action: string }>(
      `/api/tasks/${id}/approve`,
      { method: "POST", body: JSON.stringify({ subtask_id: subtaskId, action }) },
    ),

  suggest: (id: string) =>
    api<{
      task_id: string;
      suggestion: string;
      suggestions: Array<{
        id: string;
        suggestion_text: string;
        source_role: string;
        category: string;
        effort: string;
        timestamp: string;
        dismissed: boolean;
      }>;
    }>(`/api/tasks/${id}/suggest`, {
      method: "POST",
    }),
};

// -- Deliberation API --

export const deliberationApi = {
  getProposedPanel: (taskId: string) =>
    api<PanelRole[]>(`/api/tasks/${taskId}/proposed-panel`),

  confirmPanel: (
    taskId: string,
    roles: string[],
    strategy: DeliberationStrategy = "parallel",
  ) =>
    api<{
      status: string;
      task_id: string;
      discussion_node: string;
      position_nodes: string[];
      strategy: string;
    }>(`/api/tasks/${taskId}/panel`, {
      method: "POST",
      body: JSON.stringify({ roles, strategy }),
    }),

  getCapabilityGap: async (taskId: string): Promise<CapabilityGap | null> => {
    try {
      return await api<CapabilityGap>(`/api/tasks/${taskId}/capability-gap`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) return null;
      throw err;
    }
  },

  acceptCapabilityGap: (taskId: string, creator_roles?: string[]) =>
    api<{
      status: string;
      task_id: string;
      phase0_node_ids: string[];
      discussion_id: string;
    }>(`/api/tasks/${taskId}/capability-gap/accept`, {
      method: "POST",
      body: JSON.stringify(creator_roles ? { creator_roles } : {}),
    }),

  addRole: (taskId: string, role: string) =>
    api<{
      status: string;
      discussion_node: string;
      position_node: string;
      role: string;
    }>(`/api/tasks/${taskId}/panel/add`, {
      method: "POST",
      body: JSON.stringify({ role }),
    }),

  removeRole: (taskId: string, role: string) =>
    api<{
      status: string;
      discussion_node: string;
      dismissed_node: string;
      role: string;
    }>(`/api/tasks/${taskId}/panel/remove`, {
      method: "POST",
      body: JSON.stringify({ role }),
    }),

  getPositions: (taskId: string, round?: number) =>
    api<PositionSummary[]>(
      `/api/tasks/${taskId}/positions${round ? `?round=${round}` : ""}`,
    ),

  getDiscussion: (taskId: string, nodeId: string) =>
    api<DiscussionState>(`/api/tasks/${taskId}/discussion/${nodeId}`),

  submitAssignments: (
    taskId: string,
    nodeId: string,
    assignments: Array<{
      role: string;
      action: string;
      leads: string;
      reasoning: string;
    }>,
  ) =>
    api<{ status: string; node: string; count: number }>(
      `/api/tasks/${taskId}/discussion/${nodeId}/assign`,
      { method: "POST", body: JSON.stringify({ assignments }) },
    ),

  submitStatement: (taskId: string, nodeId: string, statement: string) =>
    api<{ status: string; node: string }>(
      `/api/tasks/${taskId}/discussion/${nodeId}/statement`,
      { method: "POST", body: JSON.stringify({ statement }) },
    ),

  proceed: (taskId: string, nodeId: string) =>
    api<{ status: string; node: string; assignments: number }>(
      `/api/tasks/${taskId}/discussion/${nodeId}/proceed`,
      { method: "POST" },
    ),

  recouncil: (taskId: string, nodeId: string, roles?: string[]) =>
    api<{
      status: string;
      old_discussion: string;
      new_discussion: string;
      round: number;
      position_nodes: string[];
    }>(`/api/tasks/${taskId}/discussion/${nodeId}/recouncil`, {
      method: "POST",
      body: JSON.stringify({ roles: roles ?? null }),
    }),

  getAuthorityMap: (taskId: string) =>
    api<AuthorityEntry[]>(`/api/tasks/${taskId}/authority-map`),

  getGraph: (taskId: string) =>
    api<{ nodes: GraphNode[]; edges: GraphEdge[] }>(
      `/api/tasks/${taskId}/graph`,
    ),
};

// -- M1 Decision Gates API --

export interface GateOption {
  id: string;
  label: string;
  description: string;
  pros: string;
  cons: string;
  risk: string;
  recommended: boolean;
  /** O7 — "" / "continue" | "stop" | "skip_rounds_until:<phase>". */
  effect?: string;
  /** True for the option that makes the Recipe version live. */
  sets_recipe_live?: boolean;
  /** O9 = A — "gb": the answer carries a number of GB the owner enters. */
  amount?: string;
  /** Go-live per Recipe — "improve it": the answer needs the owner's note. */
  needs_note?: boolean;
}

/** Levers W2 — one lever a tested version proposes, with what the sweep measured. */
export interface GateLeverRow {
  id: string;
  term: string;
  label: string;
  says: string;
  kind?: string;
  values?: unknown;
  default?: unknown;
  /** selected (unproven) | proven | no_effect | curated */
  status: string;
  effect?: { measured?: { verdict?: string; cost_s?: number | null } } & Record<string, unknown>;
}

export interface GateLeversView {
  variants: { variant: number; recipe_id: string; version: number; levers: GateLeverRow[] }[];
}

/** The owner's curation sent with a keep / make-live answer. */
export interface LeverCuration {
  keep?: string[];
  drop?: string[];
  rename?: Record<string, string>;
}

export interface DecisionGateInfo {
  gate_id: string;
  phase_id: number;
  phase_name: string;
  /** B3 — "retired": its step was replaced before it was asked (no longer
   *  needed); "void": answered, then its step was replaced (no longer valid). */
  status: "pending" | "resolved" | "skipped" | "retired" | "void";
  prompt: string;
  options: GateOption[];
  selected_option_id: string;
  selected_rationale: string;
  resolved_at: string;
  /**
   * S2 — the artifact this decision is made AGAINST, and its body hash
   * when the gate was posed. Empty for a gate with no subject, which is
   * every gate created before the field existed. The backend refuses to
   * lock an ADR (409) when the artifact's body no longer matches.
   */
  subject_artifact_id: string;
  subject_sha256: string;
  /** Resolved server-side so the panel can name the basis, not just id it. */
  subject_title: string;
  /**
   * True when resolving would be refused right now. Computed for PENDING
   * gates only. Advisory: the verdict that decides anything is the one
   * the resolver takes under its file lock, so a submit can still come
   * back 409 even when this is false.
   */
  basis_moved: boolean;
  /**
   * F1 — true only for the gate the run is waiting on. Every other pending
   * gate is a future question: the backend refuses to resolve or skip it.
   */
  current?: boolean;
  /** F1 — what Skip does here: "stop" (resolves as skip_option_id) or
   *  "continue" (the gated step runs without a decision). */
  skip_effect?: "stop" | "continue";
  skip_option_id?: string;
  /** B3 (D3 = B) — false on a plan-change question: it has no Skip (the
   *  resolver refuses one). Absent on older backends = may be skipped. */
  skippable?: boolean;
  /** The subject artifact's own summary, capped server-side — the
   *  evidence line under its title. "" when it has none. */
  subject_summary?: string;
  /** The phase whose deliverable a late-bound gate rests on ("" = none),
   *  so a future gate can say what it will be decided against. */
  subject_from_phase?: string;
  /** The Recipe version(s) a review / go-live gate judges: the pinned
   *  version, or every version its basis phase tested (keep variant K =
   *  the K-th). Null for a gate about no Recipe or before the test ran. */
  subject_recipe?: GateRecipe | null;
  /** The automatic REVIEW AID of a review gate (owner decision 13677e0b):
   *  comparison sheet(s), the kind's checks with measured values, and a
   *  recommendation mapped to one option. Null when the basis ran no test. */
  review_aid?: ReviewAidView | null;
  /** Levers W2 — the levers each tested version proposes (null = none). */
  levers?: GateLeversView | null;
  /** Who locked the ADR: "owner" | "autopilot" | "policy"; "" unanswered. */
  resolved_by?: string;
  /** "skip" when the owner pressed Skip and it resolved as the stop. */
  resolved_via?: string;
  /** Go-live per Recipe (owner, 2026-10-15) — the Recipe this question asks
   *  about NOW (one at a time), null once every Recipe has its answer;
   *  absent on every other gate. */
  recipe_question?: GateRecipeQuestion | null;
  /** Go-live per Recipe — every Recipe of the question and its answer so far. */
  recipe_answers?: GateRecipeAnswer[];
}

export interface GateRecipeQuestion {
  id: string;
  recipe_id: string;
  version: number;
  /** "Draw · flux-2-klein-4b v2" */
  name: string;
  /** Recipe n of `of`. */
  n: number;
  of: number;
  /** The test sheets (owner documents) of the tests this question rests on. */
  test_sheets: { artifact_id: string; part_id: string; label: string }[];
}

export interface GateRecipeAnswer {
  id: string;
  recipe_id: string;
  version: number;
  name: string;
  /** "live" | "improve" | "drop" | "" (not answered yet) */
  answer: string;
  note: string;
  actor: string;
  surface: string;
  at: string;
}

/** One swept lever of a lever-sweep review aid (Recipe levers W2 — the
 *  effect strip): low · default · high per input, measured per kind. */
export interface LeverEffect {
  id: string;
  term: string;
  label: string;
  says: string;
  status: "proven" | "no_effect";
  visible: boolean;
  direction: "matches" | "opposite" | "flat" | "unchecked" | "unmeasured";
  claim: { metric: string; sign: number; source: string } | null;
  cost_s: number | null;
  verdict: string;
  why: string[];
  /** the strip sheet (input + low/default/high per input row) */
  image: string | null;
  positions: { position: string; value: unknown }[];
  metric_keys: string[];
  metric_words: Record<string, string>;
  /** position -> metric -> mean over the inputs */
  metrics: Record<string, Record<string, number | null>>;
  time_s: Record<string, number | null>;
  /** `input` is 0-based */
  cells: { input: number; position: string; value: unknown; asset_id: string | null; failed: string | null }[];
}

export interface ReviewAidView {
  kind: string;
  kind_words: string;
  /** "sweep" = a lever sweep: `effects` replaces variants/checks */
  mode?: "sweep";
  effects?: LeverEffect[];
  not_swept?: { id: string; reason: string }[];
  recommendation: {
    /** "none" — nothing to rank: one version of a Recipe, or a sheet of
     *  several Recipes, each judged on its own. */
    action: "keep" | "fix" | "sweep" | "none";
    variant: number | null;
    problem: string;
    settings?: string;
    reasons: string[];
    headline: string;
  };
  images: { url: string; caption: string }[];
  variants: {
    k: number;
    recipe_id: string;
    version: number;
    settings: string;
    time_s: number | null;
    failed: number;
    runs: number;
    flags: string[];
  }[];
  /** values: variant number (as string) -> measured value. Empty = by eye. */
  checks: { check: string; look: string; metric: string; values: Record<string, number | null> }[];
  auto: { name: string; failed: number }[];
  /** The gate option the recommendation maps to ("" = none fits). */
  option_id: string;
  /** The REAL assets behind the sheet, for the compare lightbox. `image` =
   *  the input picture's asset id (null for a words-only input). */
  inputs?: { n: number; image: string | null; words: string; format_label?: string | null }[];
  /** One per (input, variant): `input` is 0-based, `k` the variant (1-based). */
  cells?: { input: number; k: number; asset_id: string | null; failed: string | null }[];
}

export interface GateRecipe {
  variants: { recipe_id: string; version: number }[];
  source: "pinned" | "test_result";
}

export interface GatesListResponse {
  task_id: string;
  gates_enabled: boolean;
  /** F1 — the gate the run is waiting on, "" when none. */
  current_gate_id?: string;
  gates: DecisionGateInfo[];
}

export interface GateResolveResponse {
  /** "stopped" = a skip resolved as the gate's stop option (F1). */
  status: "resolved" | "skipped" | "stopped";
  task_id: string;
  gate_id: string;
  phase_id: number;
  selected_option_id?: string;
  adr: Record<string, unknown>;
}

export const gatesApi = {
  list: (taskId: string) =>
    api<GatesListResponse>(`/api/tasks/${taskId}/gates`),

  resolve: (
    taskId: string,
    gateId: string,
    body: {
      selected_option_id?: string;
      rationale?: string;
      skipped?: boolean;
      levers?: LeverCuration;
      /** O9 = A — with an "allow up to M GB more" answer. */
      amount_gb?: number;
      /** Go-live per Recipe — the Recipe the answer is about. */
      recipe_id?: string;
      recipe_version?: number;
    },
  ) =>
    api<GateResolveResponse>(
      `/api/tasks/${taskId}/gates/${gateId}/resolve`,
      { method: "POST", body: JSON.stringify(body) },
    ),

  /** The rating deck of one Recipe question, read for THIS request — a Try
   *  made inside an isolation is never in the (broadcast) projection
   *  (isolated-try-deck-2): comparisons, or `locked` with the sentence why. */
  deck: (taskId: string, gateId: string, recipeId: string, version: number) =>
    api<{
      comparisons?: RecipeComparison[];
      qualify?: Record<string, { rating: string; comment: string }>;
      ratings?: string[];
      locked?: string;
    }>(
      `/api/tasks/${taskId}/gates/${gateId}/comparisons?recipe_id=${encodeURIComponent(recipeId)}`
      + `&version=${version}`,
    ),

  /** The owner's rating + comment of one comparison of okuro's test. */
  qualify: (
    taskId: string,
    gateId: string,
    body: { recipe_id: string; version: number; key: string; rating: string; comment: string },
  ) =>
    api<{ qualify: Record<string, { rating: string; comment: string }> }>(
      `/api/tasks/${taskId}/gates/${gateId}/qualify`,
      { method: "PUT", body: JSON.stringify(body) },
    ),
};

// -- Other APIs --

export const recurringApi = {
  list: () => api<{ definitions: RecurringDef[] }>("/api/recurring"),
  history: (defId: string) =>
    api<{
      id: string;
      outcomes: Array<{
        run_id: string;
        outcome: string;
        summary: string;
        completed_at: string;
      }>;
    }>(`/api/recurring/${defId}/history`),
  patch: (defId: string, data: Record<string, unknown>) =>
    api<{ status: string; id: string; fields: string[] }>(
      `/api/recurring/${defId}`,
      { method: "PATCH", body: JSON.stringify(data) },
    ),
  create: (data: {
    title: string;
    description: string;
    role?: string;
    roles?: string[];
    schedule: string;
  }) =>
    api<{ status: string; id: string; title: string; schedule: string }>(
      "/api/recurring",
      { method: "POST", body: JSON.stringify(data) },
    ),
  remove: (defId: string) =>
    api<{ status: string; id: string }>(`/api/recurring/${defId}`, {
      method: "DELETE",
    }),
};

// systemd --user .timer units (Layer C of the schedule overview). Timing
// (OnCalendar) lives in the unit file so it is read-only here; enable/disable
// toggles the timer live via `systemctl --user enable/disable --now`.
export interface SystemTimer {
  unit: string;
  description: string;
  active: boolean;
  enabled: boolean;
  state: string;
  schedule: string | null;
  next_run: string | null;
  last_run: string | null;
  activates: string | null;
  okuro_owned: boolean;
}

export const timersApi = {
  list: () => api<{ timers: SystemTimer[] }>("/api/timers"),
  toggle: (unit: string, enabled: boolean) =>
    api<{ ok: boolean; unit: string; enabled: boolean }>(
      `/api/timers/${encodeURIComponent(unit)}/toggle`,
      { method: "POST", body: JSON.stringify({ enabled }) },
    ),
};

// Daemon cron tasks (Health → Schedules). Writes persist an override to
// ~/.okuro/daemon/config.yaml and SIGHUP the daemon so the change applies
// without a restart; `applied=false` means the daemon was unreachable and
// the change takes effect on its next start.
export interface ScheduleTask {
  id: string;
  description: string;
  cron: string;
  handler: string;
  enabled: boolean;
  run_on_startup: boolean;
  timeout_seconds: number;
  last_run: string | null;
  next_run: string | null;
  kind: TaskKind;
  tier: TaskTier;
  embeds: boolean;
  // Name of the switched-off feature holding this job back, or null. Distinct
  // from `enabled`, which is the user's own switch: a withheld job keeps
  // whatever the user saved and runs again when the feature is turned on.
  withheld_by: string | null;
}

type ScheduleWriteResult = {
  ok: boolean;
  task: ScheduleTask | null;
  applied: boolean;
  warning: string | null;
};

export const schedulesApi = {
  patch: (id: string, data: { enabled?: boolean; cron?: string }) =>
    api<ScheduleWriteResult>(`/api/schedules/${id}`, {
      method: "PATCH",
      body: JSON.stringify(data),
    }),
  reset: (id: string) =>
    api<ScheduleWriteResult>(`/api/schedules/${id}`, { method: "DELETE" }),
};

export const thoughtsApi = {
  setStatus: (id: string, status: "open" | "in_progress" | "resolved" | "dismissed") =>
    api<{ ok: boolean; message: string }>(
      `/api/dashboard/thought/${id}/status`,
      { method: "POST", body: JSON.stringify({ status }) },
    ),
};

export const systemApi = {
  health: () => api<{ status: string }>("/api/health"),
  status: () => api<SystemStatus>("/api/status"),
  tools: () => api<Record<string, unknown>>("/api/tools"),
  activeRoles: () =>
    api<{
      active: boolean;
      roles: Array<{
        task_id: string;
        subtask: string;
        role: string;
        description: string;
      }>;
    }>("/api/active-roles"),
};

export const roleApi = {
  list: async (domain?: string) => {
    const roles = await api<RoleInfo[]>(
      domain ? `/api/roles?domain=${domain}` : "/api/roles",
    );
    return { roles, count: roles.length };
  },
  get: (id: string) => api<RoleDetail>(`/api/roles/${id}`),

  // -- Fit analytics (five segments: structure, tiers, size, knowledge, hygiene) --
  fleetFit: () => api<FleetFit>("/api/roles/fit"),
  fit: (id: string) => api<RoleFitDetail>(`/api/roles/${id}/fit`),

  update: (id: string, data: Partial<RoleDetail>) =>
    api<{ status: string }>(`/api/roles/${id}`, {
      method: "PUT",
      body: JSON.stringify(data),
    }),
  create: (data: {
    role_id: string;
    domain: string;
    description: string;
    tier?: string;
    model?: string;
  }) =>
    api<{ status: string }>("/api/roles", {
      method: "POST",
      body: JSON.stringify(data),
    }),
  delete: (id: string) =>
    api<{ status: string }>(`/api/roles/${id}`, { method: "DELETE" }),
  promote: (id: string) =>
    api<{ status: string; role_id: string; from?: string; to?: string }>(
      `/api/roles/${id}/promote`,
      { method: "POST" },
    ),

  // -- Knowledge --
  listKnowledge: (
    id: string,
    opts: { min_confidence?: number; limit?: number; type?: string } = {},
  ) => {
    const params = new URLSearchParams();
    if (opts.min_confidence !== undefined)
      params.set("min_confidence", String(opts.min_confidence));
    if (opts.limit !== undefined) params.set("limit", String(opts.limit));
    if (opts.type) params.set("type", opts.type);
    const q = params.toString();
    return api<RoleKnowledgeEntry[]>(
      `/api/roles/${id}/knowledge${q ? `?${q}` : ""}`,
    );
  },
  addKnowledge: (
    id: string,
    data: {
      type: string;
      content: string;
      source_url?: string;
      confidence?: number;
      supersedes?: string;
    },
  ) =>
    api<{ id: string; status: string }>(`/api/roles/${id}/knowledge`, {
      method: "POST",
      body: JSON.stringify(data),
    }),
  deleteKnowledge: (id: string, entryId: string) =>
    api<{ status: string; entry_id: string; soft: boolean }>(
      `/api/roles/${id}/knowledge/${entryId}`,
      { method: "DELETE" },
    ),

  // -- The source registry, read-only --
  // S5 (2026-09-30) removed the dispatch and the whole structure-actions
  // surface with the engine behind them; this read has no writer left.
  structureSources: () =>
    api<StructureSourceList>("/api/roles/structure-sources"),

  // -- Maintenance --
  maintenanceAll: () =>
    api<RoleMaintenanceSummary[]>("/api/roles/maintenance"),
  mandatePreview: (id: string) =>
    api<{
      instructions?: string;
      research_mandate?: {
        searches?: string[];
        sources_to_check?: string[];
        current_knowledge_summary?: string;
      };
      [key: string]: unknown;
    }>(`/api/roles/${id}/maintenance/mandate`),
  runMaintenance: (id: string) =>
    api<{
      job_id: string;
      status: string;
      started_at: string;
      role_id: string;
      task_id: string | null;
    }>(`/api/roles/${id}/maintenance/run`, { method: "POST" }),
  runAllStale: () =>
    api<MaintenanceBulkResponse>(
      "/api/roles/maintenance/run-all-stale",
      { method: "POST" },
    ),
  maintenanceStatus: (jobId?: string) => {
    if (jobId) {
      return api<MaintenanceJob>(
        `/api/roles/maintenance/status?job_id=${jobId}`,
      );
    }
    return api<{ jobs: MaintenanceJob[]; count: number }>(
      "/api/roles/maintenance/status",
    );
  },
};

export const toolApi = {
  catalog: () => api<ToolCatalog>("/api/tools/catalog"),
};

export const flowApi = {
  list: () => api<{ flows: FlowSummary[] }>("/api/flows"),
  get: (id: string) => api<FlowDetail>(`/api/flows/${id}`),
  create: (data: {
    id?: string;
    name: string;
    description?: string;
    roles: RolePlacement[];
  }) =>
    api<FlowDetail>("/api/flows", {
      method: "POST",
      body: JSON.stringify(data),
    }),
  update: (id: string, data: {
    name: string;
    description?: string;
    roles: RolePlacement[];
  }) =>
    api<FlowDetail>(`/api/flows/${id}`, {
      method: "PUT",
      body: JSON.stringify(data),
    }),
  delete: (id: string) =>
    api<{ ok: boolean }>(`/api/flows/${id}`, { method: "DELETE" }),
};

// -- okuro-flow (generic node-graph canvas; separate from flowApi above) --

export interface FlowDesignerSummary {
  id: string;
  name: string;
  description: string;
  node_count: number;
  edge_count: number;
  rev: number;
  /** owning folder, or null when ungrouped */
  folder_id: string | null;
  created_at: string;
  updated_at: string;
  /** how many okuro artifacts the flow links for its reader (list only) */
  artifact_count?: number;
}
export interface FlowFolder {
  id: string;
  name: string;
  parent_id: string | null;
  created_at: string;
  updated_at: string;
}
export interface FlowDesignerGraph {
  nodes: unknown[];
  edges: unknown[];
  viewport?: unknown;
  settings?: unknown;
  /** okuro artifact ids the reader shows beside the canvas (flow_designer/links.py) */
  artifacts?: string[];
}
/** One heading of a linked artifact (backend parse; the reader derives its own ids). */
export interface ReaderHeading {
  level: number;
  text: string;
  slug: string;
}
/** An anchorable block of a section's own text (flow_designer/links.py
 *  parse_blocks): `ref` = "<heading slug>/<row|item|p>:<key>", `line` 0-based. */
export interface ReaderBlock {
  ref: string;
  slug: string;
  kind: "row" | "item" | "p";
  key: string;
  text: string;
  line: number;
}
/** What the reader shows for one artifact (GET /api/flow-designer/reader/{id}). */
export interface ReaderArtifact {
  artifact: {
    id: string;
    kind: string | null;
    title: string | null;
    summary: string | null;
    project: string | null;
    created_at: string | null;
    updated_at: string | null;
    media_type: string | null;
    body: string;
  };
  headings: ReaderHeading[];
  /** rows, list items and paragraphs a node can anchor to */
  blocks?: ReaderBlock[];
  /** the id the flow links */
  linked_id?: string;
  /** the newer version SHOWN (the report changed since it was linked), else null */
  successor: string | null;
  /** which design system paints it: the project's brand kit, else the active kit */
  brand: {
    source: "project" | "active";
    kit: string;
    brand_id: string | null;
    brand_name: string | null;
    /** true = the kit is not the app's; load its guest sheet, mark data-brand */
    scoped: boolean;
    /** the engine's contrast flags for this brand on the app's grounds */
    flags: string[];
  };
}
/** A flow <-> linked artifact pair against its sync point (flow_designer/sync.py). */
export interface SyncFlowDiff {
  added: { id: string; title: string }[];
  removed: { id: string; title: string }[];
  edited: { id: string; title: string; fields: string[]; was: Record<string, string | null>; now: Record<string, string | null> }[];
  edges_added: number;
  edges_removed: number;
}
export interface SyncReportDiff {
  added: { slug: string; text: string }[];
  removed: { slug: string; text: string }[];
  edited: { slug: string; text: string }[];
}
export type SyncState = "in-sync" | "flow-changed" | "report-changed" | "both" | "anchors-broken" | "missing";
/** A node whose section is not a heading of the report's newest version. */
export interface BrokenAnchor {
  node_id: string;
  title: string;
  anchor: string;
  slug: string;
  artifact_id: string;
  /** the one heading of that version with the same section number, if any */
  suggest: { slug: string; text: string } | null;
}
export interface SyncPair {
  artifact_id: string;
  state: SyncState;
  synced_at?: string;
  synced_by?: string;
  flow_rev_at_sync?: number;
  flow_rev?: number;
  artifact_version_at_sync?: string;
  artifact_version?: string;
  flow?: SyncFlowDiff | null;
  report?: SyncReportDiff | null;
  anchors_broken?: BrokenAnchor[];
}
export interface SyncStatus {
  flow_id: string;
  rev: number;
  pairs: SyncPair[];
}
export interface ArtifactHit {
  id: string;
  kind: string | null;
  title: string | null;
  summary: string | null;
  project: string | null;
  created_at: string | null;
  /** partial — still being written — or final; absent from an older API. */
  status?: ArtifactStatus | null;
}
export interface FlowDesignerDetail extends FlowDesignerSummary {
  graph: FlowDesignerGraph;
}
export interface FlowDesignerSavePayload {
  name: string;
  description?: string;
  graph: FlowDesignerGraph;
  origin?: string;
  /** rev the client loaded — server rejects (409) if it moved on (clobber guard). */
  base_rev?: number;
}
export interface FlowDesignerHistoryEntry {
  seq: number;
  flow_id: string;
  node_count: number;
  edge_count: number;
  rev: number;
  origin: string;
  ts: string;
}

export const flowDesignerApi = {
  list: () => api<{ flows: FlowDesignerSummary[] }>("/api/flow-designer"),
  get: (id: string) => api<FlowDesignerDetail>(`/api/flow-designer/${id}`),
  create: (data: FlowDesignerSavePayload) =>
    api<FlowDesignerDetail>("/api/flow-designer", {
      method: "POST",
      body: JSON.stringify(data),
    }),
  upsert: (id: string, data: FlowDesignerSavePayload) =>
    api<FlowDesignerDetail>(`/api/flow-designer/${id}`, {
      method: "PUT",
      body: JSON.stringify(data),
    }),
  remove: (id: string, origin?: string) =>
    api<{ ok: boolean }>(
      `/api/flow-designer/${id}?origin=${encodeURIComponent(origin || "")}`,
      { method: "DELETE" },
    ),
  history: (id: string) =>
    api<{ history: FlowDesignerHistoryEntry[] }>(
      `/api/flow-designer/${id}/history`,
    ),
  /** Where each linked artifact stands against the flow (sync point). */
  syncStatus: (flowId: string) => api<SyncStatus>(`/api/flow-designer/${encodeURIComponent(flowId)}/sync`),
  /** "They match": record the pair(s) as agreeing now. */
  syncMark: (flowId: string, artifactId?: string | null, origin?: string) =>
    api<SyncStatus>(`/api/flow-designer/${encodeURIComponent(flowId)}/sync`, {
      method: "POST",
      body: JSON.stringify({ artifact_id: artifactId || undefined, origin }),
    }),
  /** The reader's view of one linked artifact. */
  readerArtifact: (artifactId: string) =>
    api<ReaderArtifact>(`/api/flow-designer/reader/${encodeURIComponent(artifactId)}`),
  /** A brand kit's guest sheet, scoped to [data-brand="<kit>"]. */
  readerSheet: (kit: string) =>
    api<{ kit: string; css: string; flags: string[] }>(`/api/flow-designer/reader-sheet/${encodeURIComponent(kit)}`),
  /** Artifacts a flow can link: a query (meaning or exact id), else the newest. */
  searchArtifacts: (q: string, limit = 20) =>
    api<{ artifacts: ArtifactHit[] }>(
      `/api/flow-designer/artifacts?${new URLSearchParams({ q, limit: String(limit) }).toString()}`,
    ),
  /** Store a node screenshot (inspector upload / paste) in okuro's image
   *  store. The node then keeps only `{id, caption}` (node-media.tsx). */
  uploadImage: (file: Blob, flowId?: string | null, filename = "screenshot.png") => {
    const form = new FormData();
    form.append("file", file, (file as File).name || filename);
    if (flowId) form.append("flow_id", flowId);
    return api<{ id: string; url: string; width: number | null; height: number | null }>(
      "/api/flow-designer/images",
      { method: "POST", body: form },
    );
  },
  restore: (id: string, seq: number, origin?: string) =>
    api<FlowDesignerDetail>(`/api/flow-designer/${id}/restore`, {
      method: "POST",
      body: JSON.stringify({ seq, origin }),
    }),
  /** Chat-to-draw: turn a prompt into a flow graph, STREAMING live inference
   *  activity. Persists server-side (origin "agent-chat") so the open canvas
   *  live-syncs over SSE; resolves with the saved flow summary. */
  chat: async (
    body: { prompt: string; id?: string | null; name?: string; graph?: unknown },
    onActivity?: (msg: string) => void,
  ): Promise<{ flow: FlowDesignerSummary; url: string; node_count: number; edge_count: number }> => {
    const token = await getToken();
    const res = await fetch("/api/flow-designer/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body: JSON.stringify(body),
    });
    if (!res.ok || !res.body) throw new Error(`chat ${res.status}`);
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    let done: { flow: FlowDesignerSummary; url: string; node_count: number; edge_count: number } | null = null;
    for (;;) {
      const { done: fin, value } = await reader.read();
      if (fin) break;
      buf += dec.decode(value, { stream: true });
      let nl: number;
      while ((nl = buf.indexOf("\n")) >= 0) {
        const lineStr = buf.slice(0, nl).trim();
        buf = buf.slice(nl + 1);
        if (!lineStr) continue;
        let ev: any;
        try {
          ev = JSON.parse(lineStr);
        } catch {
          continue;
        }
        if (ev.type === "activity") onActivity?.(ev.msg);
        else if (ev.type === "done") done = ev;
        else if (ev.type === "error") throw new Error(ev.error);
      }
    }
    if (!done) throw new Error("chat ended without a result");
    return done;
  },
  // --- folders (gallery organisation) ---
  folders: () => api<{ folders: FlowFolder[] }>("/api/flow-designer/folders"),
  createFolder: (name: string, parent_id?: string | null) =>
    api<FlowFolder>("/api/flow-designer/folders", {
      method: "POST",
      body: JSON.stringify({ name, parent_id: parent_id ?? null }),
    }),
  updateFolder: (id: string, data: { name?: string; parent_id?: string | null }) =>
    api<FlowFolder>(`/api/flow-designer/folders/${id}`, {
      method: "PUT",
      body: JSON.stringify(data),
    }),
  removeFolder: (id: string) =>
    api<{ ok: boolean }>(`/api/flow-designer/folders/${id}`, { method: "DELETE" }),
  move: (id: string, folder_id: string | null, origin?: string) =>
    api<FlowDesignerSummary>(`/api/flow-designer/${id}/move`, {
      method: "POST",
      body: JSON.stringify({ folder_id, origin }),
    }),
};

// -- drawn orchestrator workflows (/workflows) --
//
// The SECOND kind of okuro workflow: a node graph arranged by hand and compiled
// to a plan, no LLM. Same store mechanism as okuro-flow above, separate tables,
// separate surface — /flow stays a standalone visualizer. The one endpoint with
// no flow-designer twin is `compile`.

export interface WorkflowSummary {
  id: string;
  name: string;
  description: string;
  node_count: number;
  edge_count: number;
  rev: number;
  /** owning folder, or null when ungrouped */
  folder_id: string | null;
  created_at: string;
  updated_at: string;
}
export interface WorkflowGraph {
  nodes: unknown[];
  edges: unknown[];
  viewport?: unknown;
  settings?: unknown;
  /** F5 — the run policy this workflow declares (absent = not declared). */
  run_policy?: WorkflowRunPolicy;
}
export interface WorkflowDetail extends WorkflowSummary {
  graph: WorkflowGraph;
  /** F5 — the {placeholders} a run must fill (the start's own check). */
  declared_params?: string[];
  /** F5 — the policy a run of this workflow gets, and where it came from. */
  run_policy?: WorkflowRunPolicyView;
}
/** F5 — how a run treats per-step approvals. Drawn gates always stop. */
export type AutoApproveRisk = "none" | "medium" | "high";
export interface WorkflowRunPolicy {
  auto_approve_risk: AutoApproveRisk;
}
export interface WorkflowRunPolicyView {
  auto_approve_risk?: AutoApproveRisk;
  /** declared = this workflow's graph; shipped = the bundled definition;
   *  default = neither declares one. */
  source?: "declared" | "shipped" | "default";
  /** A malformed declared policy — Compile and Run refuse it. */
  error?: string;
}
export interface WorkflowRunRequest {
  params: Record<string, string>;
  title?: string;
  /** B9 — who started it, recorded on the task (run_options.SOURCES). */
  source?: "designer";
}
export interface WorkflowRunResponse {
  status: string;
  task_id: string;
  url: string;
  workflow_id: string;
  workflow_rev: number;
  gates_armed: boolean;
  auto_approve_risk?: AutoApproveRisk;
  pid: number;
}
export interface WorkflowSavePayload {
  name: string;
  description?: string;
  graph: WorkflowGraph;
  origin?: string;
  /** rev the client loaded — server rejects (409) if it moved on (clobber guard). */
  base_rev?: number;
}
export interface WorkflowHistoryEntry {
  seq: number;
  flow_id: string;
  node_count: number;
  edge_count: number;
  rev: number;
  origin: string;
  ts: string;
}

/** One subtask of a compiled plan — the compiler's output shape. */
export interface CompiledSubtask {
  id: string;
  role: string;
  description: string;
  risk: string;
  complexity: string;
  dependencies?: string[];
  artifact_name?: string;
  outputs?: string[];
  acceptance_criteria?: string[];
  /** provenance: the drawn node this subtask came from */
  _node_id?: string;
}
export interface CompiledPhase {
  id: number;
  name: string;
  serialize: boolean;
  subtasks: CompiledSubtask[];
}
export interface CompiledPlan {
  phases: CompiledPhase[];
}
export interface CompileRequest {
  params?: Record<string, string>;
  phases?: number[];
  fanout?: Record<string, Array<Record<string, unknown>>>;
}
/** Compilation is EXPECTED to fail while a workflow is being authored, so the
 *  failure is a value rather than an exception — showing the compiler's message
 *  to the author is the whole point of the endpoint. */
export type CompileResult =
  | { ok: true; plan: CompiledPlan; subtask_count: number }
  | { ok: false; error: string };

export const workflowApi = {
  list: () => api<{ workflows: WorkflowSummary[] }>("/api/workflows"),
  get: (id: string) => api<WorkflowDetail>(`/api/workflows/${id}`),
  create: (data: WorkflowSavePayload) =>
    api<WorkflowDetail>("/api/workflows", {
      method: "POST",
      body: JSON.stringify(data),
    }),
  upsert: (id: string, data: WorkflowSavePayload) =>
    api<WorkflowDetail>(`/api/workflows/${id}`, {
      method: "PUT",
      body: JSON.stringify(data),
    }),
  remove: (id: string, origin?: string) =>
    api<{ ok: boolean }>(
      `/api/workflows/${id}?origin=${encodeURIComponent(origin || "")}`,
      { method: "DELETE" },
    ),
  history: (id: string) =>
    api<{ history: WorkflowHistoryEntry[] }>(`/api/workflows/${id}/history`),
  restore: (id: string, seq: number, origin?: string) =>
    api<WorkflowDetail>(`/api/workflows/${id}/restore`, {
      method: "POST",
      body: JSON.stringify({ seq, origin }),
    }),
  /** Compile to an orchestrator plan, or return the FlowCompileError message.
   *  A 400 is an authoring mistake, not a transport failure — anything else
   *  (404, 500, offline) still throws. */
  compile: async (id: string, body: CompileRequest = {}): Promise<CompileResult> => {
    try {
      const res = await api<{ plan: CompiledPlan; subtask_count: number }>(
        `/api/workflows/${id}/compile`,
        { method: "POST", body: JSON.stringify(body) },
      );
      return { ok: true, ...res };
    } catch (e) {
      if (e instanceof ApiError && e.status === 400) {
        const detail = e.details as { error?: string } | undefined;
        return { ok: false, error: detail?.error || e.message };
      }
      throw e;
    }
  },
  /** F5 — start a run (POST /api/workflows/{id}/run, the same start the MCP
   *  tool and the onboarding consumer use). Refusals (404 / 400 missing /
   *  422 reasons) throw an ApiError whose `details.detail` carries them. */
  run: (id: string, body: WorkflowRunRequest, headers?: Record<string, string>) =>
    api<WorkflowRunResponse>(`/api/workflows/${id}/run`, {
      method: "POST",
      body: JSON.stringify(body),
      headers,
    }),
  // --- folders (gallery organisation) ---
  folders: () => api<{ folders: FlowFolder[] }>("/api/workflows/folders"),
  createFolder: (name: string, parent_id?: string | null) =>
    api<FlowFolder>("/api/workflows/folders", {
      method: "POST",
      body: JSON.stringify({ name, parent_id: parent_id ?? null }),
    }),
  updateFolder: (id: string, data: { name?: string; parent_id?: string | null }) =>
    api<FlowFolder>(`/api/workflows/folders/${id}`, {
      method: "PUT",
      body: JSON.stringify(data),
    }),
  removeFolder: (id: string) =>
    api<{ ok: boolean }>(`/api/workflows/folders/${id}`, { method: "DELETE" }),
  move: (id: string, folder_id: string | null, origin?: string) =>
    api<WorkflowSummary>(`/api/workflows/${id}/move`, {
      method: "POST",
      body: JSON.stringify({ folder_id, origin }),
    }),
};

export interface NoteSummary {
  id: string;
  title: string;
  project: string | null;
  /** owning folder, or null when at the vault root */
  folder_id: string | null;
  /** 1 once someone renamed the note; 0 while the title tracks the first body
   *  line. The list carries it too (a rename's Undo reads it). */
  title_explicit?: number;
  /** the body's length in characters — the list's "Longest" order (never the body) */
  chars?: number;
  pinned: number;
  archived: number;
  created_at: string;
  updated_at: string;
}

export interface NoteFolder {
  id: string;
  name: string;
  parent_id: string | null;
  sort: number;
  created_at?: string;
}

export interface NoteDetail extends NoteSummary {
  body: string;
  frontmatter: Record<string, unknown>;
}

export interface NoteSearchHit {
  id: string;
  title: string;
  project: string | null;
  updated_at: string;
  similarity?: number;
}

export interface NoteBacklink {
  id: string;
  title: string;
  link_text: string;
}

export interface NoteOutgoing {
  target_type: string;
  target_id: string | null;
  link_text: string;
}

export interface NoteSavePayload {
  title?: string;
  body?: string;
  frontmatter?: Record<string, unknown>;
  project?: string | null;
  /** present only when moving the note; omit to leave the folder unchanged */
  folder_id?: string | null;
  origin?: string;
}

export const notesApi = {
  list: (opts?: { project?: string; archived?: boolean }) =>
    api<{ notes: NoteSummary[]; count: number }>(
      `/api/notes?archived=${opts?.archived ? "true" : "false"}` +
        (opts?.project ? `&project=${encodeURIComponent(opts.project)}` : ""),
    ),
  get: (id: string) => api<{ note: NoteDetail }>(`/api/notes/${id}`),
  create: (data: NoteSavePayload) =>
    api<{ note: NoteDetail }>("/api/notes", {
      method: "POST",
      body: JSON.stringify(data),
    }),
  update: (id: string, data: NoteSavePayload) =>
    api<{ note: NoteDetail }>(`/api/notes/${id}`, {
      method: "PUT",
      body: JSON.stringify(data),
    }),
  remove: (id: string) =>
    api<{ success: boolean }>(`/api/notes/${id}`, { method: "DELETE" }),
  search: (q: string, project?: string) =>
    api<{ results: NoteSearchHit[]; count: number }>(
      `/api/notes/search?q=${encodeURIComponent(q)}` +
        (project ? `&project=${encodeURIComponent(project)}` : ""),
    ),
  backlinks: (id: string) =>
    api<{ backlinks: NoteBacklink[]; outgoing: NoteOutgoing[] }>(
      `/api/notes/${id}/backlinks`,
    ),
  graph: () =>
    api<{ nodes: { id: string; title: string }[]; edges: { source: string; target: string }[] }>(
      "/api/notes/graph",
    ),
  // --- folder tree ---
  folders: () => api<{ folders: NoteFolder[] }>("/api/notes/folders"),
  folderCreate: (name: string, parent_id?: string | null) =>
    api<{ folder: NoteFolder }>("/api/notes/folders", {
      method: "POST",
      body: JSON.stringify({ name, parent_id: parent_id ?? null }),
    }),
  folderUpdate: (id: string, data: { name?: string; parent_id?: string | null }) =>
    api<{ success: boolean }>(`/api/notes/folders/${id}`, {
      method: "PUT",
      body: JSON.stringify(data),
    }),
  folderDelete: (id: string) =>
    api<{ success: boolean }>(`/api/notes/folders/${id}`, { method: "DELETE" }),
  /** Move a note into a folder (null = root). Cheap — no re-embed server-side. */
  setFolder: (id: string, folder_id: string | null) =>
    api<{ success: boolean }>(`/api/notes/${id}/folder`, {
      method: "PUT",
      body: JSON.stringify({ folder_id }),
    }),
  drawingsList: (noteId: string) =>
    api<{ drawings: { id: string; note_id: string | null; title: string; updated_at: string }[] }>(
      `/api/notes/drawings?note_id=${encodeURIComponent(noteId)}`,
    ),
  drawingGet: (id: string) =>
    api<{ drawing: { id: string; note_id: string | null; title: string; scene: Record<string, unknown> } }>(
      `/api/notes/drawings/${id}`,
    ),
  drawingSave: (data: {
    id?: string;
    note_id?: string | null;
    title?: string;
    scene: Record<string, unknown>;
    png_base64?: string;
  }) =>
    api<{ drawing: { id: string; note_id: string | null; title: string } }>(
      "/api/notes/drawings",
      { method: "POST", body: JSON.stringify(data) },
    ),
  /** Upload a pasted/dropped image; returns its id + embed url. Reference the
   *  url from the note body as ![alt](url) — it renders in preview + editor. */
  imageUpload: (file: File | Blob, noteId?: string | null) => {
    const form = new FormData();
    form.append("file", file, file instanceof File ? file.name : "pasted-image");
    if (noteId) form.append("note_id", noteId);
    return api<{ image: { id: string; url: string; mime: string } }>(
      "/api/notes/images",
      { method: "POST", body: form },
    );
  },
};

export interface SuggestedEpic {
  id: string;
  title: string;
  durationDays: number;
  depends_on: string[];
}

export const ganttApi = {
  /** LLM-decompose a project description -> epic graph (P1), STREAMING the live
   *  inference activity. onActivity fires per event for the UI toast. */
  suggest: async (
    body: { name?: string; description: string; project?: string },
    onActivity?: (msg: string) => void,
  ): Promise<{ epics: SuggestedEpic[] }> => {
    const token = await getToken();
    const res = await fetch("/api/gantt/suggest", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body: JSON.stringify(body),
    });
    if (!res.ok || !res.body) throw new Error(`suggest ${res.status}`);
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    let epics: SuggestedEpic[] = [];
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let nl: number;
      while ((nl = buf.indexOf("\n")) >= 0) {
        const lineStr = buf.slice(0, nl).trim();
        buf = buf.slice(nl + 1);
        if (!lineStr) continue;
        let ev: any;
        try {
          ev = JSON.parse(lineStr);
        } catch {
          continue;
        }
        if (ev.type === "activity") onActivity?.(ev.msg);
        else if (ev.type === "done") epics = ev.epics || [];
        else if (ev.type === "error") throw new Error(ev.error);
      }
    }
    return { epics };
  },
  /** RAG pre-fill: existing memory relevant to an epic (intake Tier 2). */
  context: (body: { query: string; project?: string }) =>
    api<{ context: string }>("/api/gantt/context", { method: "POST", body: JSON.stringify(body) }),
};

/** Transcribe a recorded audio clip via the backend (Groq Whisper). */
export async function transcribeAudio(blob: Blob): Promise<string> {
  const token = await getToken();
  // Groq sniffs container by extension/mime — derive both from the blob type.
  const ext = ((blob.type.split("/")[1] || "webm").split(";")[0]) || "webm";
  const fd = new FormData();
  fd.append("file", blob, `clip.${ext}`);
  // bytes in memory, never a disk-backed File (lib/upload-body.ts)
  const upload = await detachFiles(fd);
  const res = await fetch("/api/stt", { method: "POST", headers: { Authorization: `Bearer ${token}` }, body: upload });
  if (!res.ok) {
    let detail = "";
    try {
      detail = (await res.json()).detail || "";
    } catch {
      /* ignore */
    }
    throw new Error(`STT ${res.status}${detail ? " — " + detail : ""}`);
  }
  return ((await res.json()).text as string) || "";
}

/** Authed EventSource URL for the okuro-flow change-feed (bearer via query). */
export async function flowDesignerEventsUrl(): Promise<string> {
  const token = await getToken();
  return `/api/flow-designer/events?token=${encodeURIComponent(token)}`;
}

/** POST /api/onboarding/keyring. A FRESH vault also opens a keyring session
 *  (`session_token`) so the wizard's Keys step can store keys right away —
 *  a generated master password is never shown to the user. */
export type KeyringInitResponse = {
  status: string;
  storage?: string;
  generated?: boolean;
  session_token?: string;
  expires_at?: number;
};

/** One directory okuro could write its backups to (GET /api/onboarding/backup). */
export interface BackupDirCheck {
  path: string;
  exists: boolean;
  writable: boolean;
  free_bytes: number | null;
  error: string | null;
  mountpoint?: string;
  home_volume?: boolean;
  /** Candidates only: the dir backups go to now. */
  in_use?: boolean;
  /** Candidates only: the default dir (~/.okuro/backups). */
  is_default?: boolean;
  /** Candidates only: okuro backups already in this dir. */
  items?: number;
}

export interface BackupLocation {
  current: string;
  chosen: string | null;
  default: string;
  existing_items: number;
  candidates: BackupDirCheck[];
}

export interface BackupDirSet {
  dir: string;
  previous: string;
  moved: string[];
  left_behind: string[];
  env_override: string | null;
}

/** A folder new models could land in (GET /api/onboarding/model-store/check). */
export interface ModelStoreCheck {
  path: string;
  exists: boolean;
  writable: boolean;
  free_bytes: number | null;
  total_bytes: number | null;
  /** Folders the picture/video runtime (ComfyUI) reads inside this path. */
  runtime_dirs: number;
  error: string | null;
}

/** One declared model store. */
export interface ModelStoreRow {
  name: string;
  path: string;
  tier: string;
  exists: boolean;
  free_bytes: number | null;
  total_bytes: number | null;
  used_pct: number | null;
  runtime_dirs: number;
  /** New models land here now. */
  in_use: boolean;
}

/** Where new models land (GET /api/onboarding/model-store). */
export interface ModelStoreLocation {
  configured: boolean;
  /** True when the owner chose it; false = the default (first hot store). */
  chosen: boolean;
  why: string;
  current: ModelStoreRow | null;
  candidates: ModelStoreRow[];
  /** One new-store folder per volume that holds no model store yet. */
  suggestions: (ModelStoreCheck & { mountpoint: string; home_volume: boolean })[];
  /** okuro's own models (its bundle store): they follow the chosen store. */
  bundles: ModelStoreBundles;
  /** A `model_store_move` job still running (the picker follows it), or null. */
  move_job: { id: string; status: string | null } | null;
}

export interface ModelStoreBundles {
  root: string;
  /** env | config | store | default */
  source: string;
  why: string;
  /** True when they live in the chosen store's okuro folder. */
  follows_store: boolean;
  /** What holds them in place regardless of the pick (env / config.yaml). */
  pinned: string | null;
  /** okuro items a move would carry (bundles + okuro's state files). */
  items: number;
  /** Model folders an earlier move left behind (in use then): a move to the
   *  current store carries them. */
  leftovers: { path: string; store: string; bundles: string[]; why: string | null }[];
}

export interface ModelStoreSet {
  /** false: the move was refused or undone — nothing changed, `error` says why. */
  ok: boolean;
  error: string | null;
  store: string | null;
  path: string | null;
  why: string;
  previous: string | null;
  declared: { name: string; path: string; tier: string } | null;
  env_override: string | null;
  bundles_root: string;
  bundles_why: string;
  previous_bundles_root: string;
  bundles_pinned: string | null;
  moved: string[];
  /** Model folders okuro downloaded that moved with it. */
  moved_files: { rel: string; from: string; to: string; bundles: string[] }[];
  not_moved: { name: string; why: string; bundles?: string[] }[];
  warnings: string[];
  left_behind: string[];
}

/**
 * The owner's own profile (yu `user_profile`, GET/PATCH /api/onboarding/profile —
 * bearer auth, not the PEOPLE-NG owner session). ONE query key for every reader
 * of it, so a Settings save refreshes the PEOPLE-NG You card too.
 */
export const ONBOARDING_PROFILE_KEY = ["onboarding", "profile"] as const;

export const onboardingApi = {
  state: () => api<OnboardingState>("/api/onboarding/state"),
  modelStore: () => api<ModelStoreLocation>("/api/onboarding/model-store"),
  checkModelStore: (path: string) =>
    api<ModelStoreCheck>(`/api/onboarding/model-store/check?path=${encodeURIComponent(path)}`),
  /** The set's result — or, for a move with something to carry, the 202
   *  handle of its `model_store_move` job (follow it with useJob). */
  setModelStore: (target: string, move = false) =>
    api<ModelStoreSet | JobHandle>("/api/onboarding/model-store", {
      method: "POST",
      body: JSON.stringify({ target, move }),
    }),
  backup: () => api<BackupLocation>("/api/onboarding/backup"),
  checkBackupDir: (path: string) =>
    api<BackupDirCheck>(`/api/onboarding/backup/check?path=${encodeURIComponent(path)}`),
  setBackupDir: (dir: string, move = false) =>
    api<BackupDirSet>("/api/onboarding/backup", {
      method: "POST",
      body: JSON.stringify({ dir, move }),
    }),
  detect: () => api<DetectionResult>("/api/onboarding/detect"),
  listClis: () => api<InferenceCli[]>("/api/onboarding/clis"),
  cliState: (toolId: string) =>
    api<CliState>(`/api/onboarding/clis/${toolId}/state`),
  installCli: (toolId: string) =>
    api<CliActionResult>(`/api/onboarding/clis/${toolId}/install`, {
      method: "POST",
    }),
  authenticateCli: (toolId: string) =>
    api<CliActionResult>(`/api/onboarding/clis/${toolId}/authenticate`, {
      method: "POST",
    }),
  /** Per-consumer install / auth / MCP-registration board (Settings). */
  consumers: () => api<ConsumersResponse>("/api/onboarding/consumers"),
  canonTargets: () =>
    api<{
      targets: Array<{ id: string; name: string; detected: boolean }>;
      mcp_servers: string[];
    }>("/api/onboarding/canon/targets"),
  canonDeploy: (targets?: string[]) =>
    api<Record<string, unknown>>("/api/onboarding/canon/deploy", {
      method: "POST",
      body: JSON.stringify(targets ? { targets } : {}),
    }),
  profile: () => api<Record<string, unknown>>("/api/onboarding/profile"),
  patchProfile: (patch: Record<string, unknown>) =>
    api<Record<string, unknown>>("/api/onboarding/profile", {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  complete: () =>
    api<OnboardingState>("/api/onboarding/complete", { method: "POST" }),
  designOptions: () =>
    api<DesignOption[]>("/api/onboarding/design/options"),
  extractDesign: (urls: string[], name?: string) =>
    api<DesignOption>("/api/onboarding/design/extract", {
      method: "POST",
      body: JSON.stringify({ urls, name }),
    }),
  questionnaire: () =>
    api<QuestionnaireItem[]>("/api/onboarding/questionnaire"),
  submitQuestionnaire: (
    answers: Record<string, string>,
    neurodivergence?: { disclosed: boolean; details?: string },
  ) =>
    api<Record<string, unknown>>("/api/onboarding/questionnaire", {
      method: "POST",
      body: JSON.stringify({ answers, neurodivergence }),
    }),
  initKeyring: (password: string) =>
    api<KeyringInitResponse>(
      "/api/onboarding/keyring",
      {
        method: "POST",
        body: JSON.stringify({ password }),
      },
    ),
  initKeyringGenerated: () =>
    api<KeyringInitResponse>(
      "/api/onboarding/keyring",
      {
        method: "POST",
        body: JSON.stringify({ generate: true }),
      },
    ),
  cognitiveTraits: () =>
    api<Array<{ id: number; question: string; option_a: string; option_b: string; trait: string }>>(
      "/api/onboarding/cognitive-traits",
    ),
  saveCognitiveTraits: (answers: Record<string, string>, neurodivergent = false) =>
    api<{ traits: Record<string, string>; implications: string[]; overrides: Record<string, unknown> }>(
      "/api/onboarding/cognitive-traits",
      {
        method: "POST",
        body: JSON.stringify({ answers, neurodivergent }),
      },
    ),
  principles: () =>
    api<{
      available: Array<{ id: string; name: string; description: string }>;
      selected: string[];
      custom: Array<{ id: string; name: string; description: string }>;
    }>("/api/onboarding/principles"),
  savePrinciples: (selected: string[], custom: Array<{ id: string; name: string; description: string }>) =>
    api<{ selected: string[]; custom: typeof custom }>("/api/onboarding/principles", {
      method: "POST",
      body: JSON.stringify({ selected, custom }),
    }),
  formulatePrinciple: (need: string) =>
    api<{ id: string; name: string; description: string }>("/api/onboarding/principles/formulate", {
      method: "POST",
      body: JSON.stringify({ need }),
    }),
  extractLinkedIn: async (file: File) => {
    const token = await getToken();
    const form = new FormData();
    form.append("file", file);
    // bytes in memory, never a disk-backed File (lib/upload-body.ts)
    const upload = await detachFiles(form);
    const res = await fetch("/api/onboarding/sources/linkedin", {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
      body: upload,
    });
    if (!res.ok) throw new ApiError(await res.text(), res.status);
    return res.json() as Promise<Record<string, unknown>>;
  },
  extractGitHub: (handle: string) =>
    api<Record<string, unknown>>("/api/onboarding/sources/github", {
      method: "POST",
      body: JSON.stringify({ handle }),
    }),
  extractUrl: (url: string, sourceType = "website") =>
    api<Record<string, unknown>>("/api/onboarding/sources/url", {
      method: "POST",
      body: JSON.stringify({ url, source_type: sourceType }),
    }),
  mergeSources: (extracts: Record<string, unknown>[]) =>
    api<Record<string, unknown>>("/api/onboarding/sources/merge", {
      method: "POST",
      body: JSON.stringify({ extracts }),
    }),
};

// -- Preview API (see-result button) --

export const previewApi = {
  status: (taskId: string) =>
    api<PreviewState>(`/api/preview/${encodeURIComponent(taskId)}`),

  start: (taskId: string, opts?: { force_rebuild?: boolean }) =>
    api<PreviewState>(`/api/preview/${encodeURIComponent(taskId)}/start`, {
      method: "POST",
      body: JSON.stringify(opts ?? {}),
    }),

  stop: (taskId: string) =>
    api<PreviewState>(`/api/preview/${encodeURIComponent(taskId)}/stop`, {
      method: "POST",
    }),

  /** One-shot tail of the unit's journal — N most recent lines. */
  logs: (taskId: string, lines = 200) =>
    api<{ lines: string[] }>(
      `/api/preview/${encodeURIComponent(taskId)}/logs?tail=${lines}`,
    ),

  /**
   * Open the preview's result in a new tab / system viewer.
   *
   * Two URL shapes flow through `state.url`:
   *   - Absolute `http(s)://…` (kind=web/static/api) — route via
   *     openExternal so pywebview hands off to the system browser.
   *   - Same-origin `/api/preview/{id}/file` (kind=doc/image/download) —
   *     bearer-gated. Two sub-paths:
   *       · Inside pywebview: append `?token=<bearer>` and route via
   *         openExternal so the OS opens the file in its default
   *         viewer (image viewer for PNG, PDF reader for PDF, etc.).
   *         pywebview's BearerAuthMiddleware accepts query-token auth
   *         specifically for this case (see main.py).
   *       · Real browser: fetch as a Blob (carrying the bearer in a
   *         header) and open the resulting `blob:` URL — keeps the
   *         token out of the browser history.
   */
  openResult: async (url: string): Promise<void> => {
    const isApiPath = url.startsWith("/api/");
    if (!isApiPath) {
      await openExternal(url);
      return;
    }
    // Directory-served docs (kind=doc with relative assets) carry their
    // capability token in the PATH — /api/preview/{id}/serve/{token}/… —
    // so the browser preserves it for every relative sub-resource (CSS,
    // JS, iframes). Open the URL directly; the blob path below resolves
    // relative refs against blob: and would render the doc unstyled.
    if (url.includes("/serve/")) {
      await openExternal(`${window.location.origin}${url}`);
      return;
    }
    if (window.pywebview?.api?.open_external) {
      const token = await getToken();
      const sep = url.includes("?") ? "&" : "?";
      const absolute = `${window.location.origin}${url}${sep}token=${encodeURIComponent(token)}`;
      await openExternal(absolute);
      return;
    }
    const send = async (token: string) =>
      fetch(url, { headers: { Authorization: `Bearer ${token}` } });
    let token = await getToken();
    let res = await send(token);
    if (res.status === 401) {
      token = await getToken(true);
      res = await send(token);
    }
    if (!res.ok) throw new ApiError(res.statusText, res.status);
    const blobUrl = URL.createObjectURL(await res.blob());
    window.open(blobUrl, "_blank", "noopener,noreferrer");
    // Browsers hold blob: URLs alive while referenced; revoke after the
    // popup loaded so memory can be reclaimed when the user closes the tab.
    setTimeout(() => URL.revokeObjectURL(blobUrl), 60_000);
  },
};

// ── Embedding tier API ───────────────────────────────────────────────

export type EmbedGpu = {
  index: number;
  name: string;
  vram_gb: number;
  is_display: boolean;
};

export type EmbedDetection = {
  system: string;
  display_gpu_index: number | null;
  display_gpu_indices: number[];
  gpus: EmbedGpu[];
  cpu_cores: number;
  ram_gb: number;
};

export type EmbedConfigPayload = {
  tier: "low" | "high";
  device: string;
  chosen_at: string;
  chosen_by: "onboarding" | "web" | "cli" | "auto";
  last_detection: EmbedDetection | Record<string, never>;
};

export type EmbedTierOption = {
  tier: "low" | "high";
  model_id: string;
  dim: number;
  description: string;
};

export type EmbedTierOptions = {
  tiers: EmbedTierOption[];
  recommended: "low" | "high";
  recommended_device: string;
};

export type EmbedSwitchEstimate = {
  current_tier: "low" | "high";
  new_tier: "low" | "high";
  current_dim: number;
  new_dim: number;
  dim_changed: boolean;
  files_affected: number;
  eta_seconds: number | null;
  search_disabled_until_done: boolean;
};

export type EmbedSwitchResult = {
  tier: "low" | "high";
  device: string;
  chosen_at: string;
  chosen_by: "onboarding" | "web" | "cli";
  reindex_required: boolean;
  reindex_job_id: string | null;
};

export type EmbedHealth = {
  status: string;
  model?: string;
  tier?: string;
  loaded?: boolean;
  load_time_s?: number;
  dimensions?: number;
  detail?: string;
  url?: string;
};

export const embedApi = {
  getConfig: () => api<EmbedConfigPayload>("/api/embed/config"),
  detect:    () => api<EmbedDetection>("/api/embed/detect"),
  tiers:     () => api<EmbedTierOptions>("/api/embed/tiers"),
  estimate:  (tier: "low" | "high") =>
    api<EmbedSwitchEstimate>(`/api/embed/switch-estimate?tier=${tier}`),
  putConfig: (body: { tier: "low" | "high"; device: string; chosen_by: "onboarding" | "web" | "cli" }) =>
    api<EmbedSwitchResult>("/api/embed/config", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  health:    () => api<EmbedHealth>("/api/embed/health"),
};

// ── Voice / dictation STT tier ────────────────────────────────────────
/** Dictation levels. okuro's tier is the edition; it picks the level (model_for). */
export type SttTier = "light" | "standard" | "best";

export type SttTierOption = {
  tier: SttTier;
  label: string;
  stream_model: string;
  batch_model: string;
  needs_gpu: boolean;
  characteristics: string;
  best_for: string;
};

export type SttTiersResponse = {
  tiers: SttTierOption[];
  recommended: SttTier; // the level this host's edition gives
  recommended_device: string; // "cuda:1" | "cpu" | "mps"
  entitled: SttTier; // OKURO_ENTITLEMENT stub ceiling (no billing exists)
  effective: SttTier; // what dictation uses right now
  reason: "env-override" | "settings" | "auto";
  selected: SttTier | null; // saved choice, or null (= auto)
  stream_backend: string;
  batch_backend: string;
};

export type SttTierResult = {
  effective: SttTier;
  reason: "env-override" | "settings" | "auto";
  stream_backend: string;
  batch_backend: string;
};

export const sttApi = {
  tiers:   () => api<SttTiersResponse>("/api/voice/stt/tiers"),
  setTier: (tier: SttTier) =>
    api<SttTierResult>("/api/voice/stt/tier", {
      method: "PUT",
      body: JSON.stringify({ tier }),
    }),
};

// ── Voice / delivery TTS (podcast / summary / morning brief voices) ───
// One model, every engine: a standard female voice + a standard male voice, and
// `okuro_gender` saying which of the two okuro itself speaks with. Roles are
// derived server-side (narrator/host_a = okuro, host_b = the other), so there
// are no per-role fields to keep in sync here.
export type TtsGender = "female" | "male";
export type TtsEngine = "qwen" | "kokoro";

export type TtsVoiceOption = {
  id: string;
  label: string;
  gender: TtsGender;
  has_preview: boolean;
};

export type TtsPreviewStatus = {
  ready: boolean;
  pending: boolean;
  missing: string[];
  total: number;
};

export type TtsConfig = {
  sample_text: string;
  engine: TtsEngine;
  edition: string;
  female: string;
  male: string;
  okuro_gender: TtsGender;
  speed: number;
  // okuro's house post-fx chain. One global switch — the chain is applied at the
  // synth seam, so it governs every voice on every engine, not just this tier's.
  fx_enabled: boolean;
  voices: TtsVoiceOption[];
  previews: TtsPreviewStatus;
  speed_min: number;
  speed_max: number;
};

export type TtsConfigUpdate = Partial<
  Pick<TtsConfig, "female" | "male" | "okuro_gender" | "speed" | "fx_enabled">
>;

export const ttsApi = {
  getConfig: () => api<TtsConfig>("/api/voice/tts/config"),
  setConfig: (body: TtsConfigUpdate) =>
    api<TtsConfig>("/api/voice/tts/config", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  // Start the background prerender of this tier's missing previews. Idempotent —
  // Qwen's whole roster rides one model load, which is minutes, so readiness is
  // polled via getConfig().previews rather than awaited here.
  generatePreviews: () =>
    api<TtsPreviewStatus>("/api/voice/tts/previews", { method: "POST" }),
  // Fetch a voice's preview mp3 WITH bearer auth (an <audio src> can't carry the
  // token) and hand back an object URL the caller plays then revokes.
  previewObjectUrl: async (engine: string, voice: string): Promise<string> => {
    const auth = await authHeaders();
    const res = await fetch(
      `/api/voice/tts/preview/${engine}/${encodeURIComponent(voice)}`,
      { headers: { ...auth } },
    );
    if (!res.ok) throw new ApiError(`preview ${engine}/${voice} failed`, res.status);
    return URL.createObjectURL(await res.blob());
  },
  // Read one passage aloud in okuro's OWN configured voice. No voice/engine
  // argument by design — those are settings, and a second place to choose them
  // is a second place for them to drift. The server reports what it actually
  // rendered in headers, so a caller can say "qwen · sohee" without a second
  // request. A 503 carries a readable reason (no engine installed) — surface
  // it, don't swallow it: silence with no explanation is the failure mode this
  // endpoint exists to avoid.
  speak: async (text: string): Promise<SpokenClip> => {
    const auth = await authHeaders();
    const res = await fetch("/api/voice/tts/speak", {
      method: "POST",
      headers: { ...auth, "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    if (!res.ok) {
      let detail = "";
      try {
        detail = (await res.json())?.detail ?? "";
      } catch {
        /* a non-JSON error body is still an error */
      }
      throw new ApiError(detail || `speak failed (${res.status})`, res.status);
    }
    const blob = await res.blob();
    return {
      url: URL.createObjectURL(blob),
      engine: res.headers.get("X-TTS-Engine") ?? "",
      voice: res.headers.get("X-TTS-Voice") ?? "",
      seconds: Number(res.headers.get("X-TTS-Seconds") ?? 0),
      truncated: res.headers.get("X-TTS-Truncated") === "1",
      bytes: blob.size,
    };
  },
  // Read a picked DOM container aloud via the audio-summary chain ("summary" or "full").
  readContainer: async (
    text: string,
    mode: "summary" | "full",
  ): Promise<SpokenClip> => {
    const auth = await authHeaders();
    const res = await fetch("/api/voice/tts/read", {
      method: "POST",
      headers: { ...auth, "Content-Type": "application/json" },
      body: JSON.stringify({ text, mode }),
    });
    if (!res.ok) {
      let detail = "";
      try {
        detail = (await res.json())?.detail ?? "";
      } catch {
        /* a non-JSON error body is still an error */
      }
      throw new ApiError(detail || `read failed (${res.status})`, res.status);
    }
    const blob = await res.blob();
    return {
      url: URL.createObjectURL(blob),
      engine: res.headers.get("X-TTS-Engine") ?? "",
      voice: res.headers.get("X-TTS-Voice") ?? "",
      seconds: Number(res.headers.get("X-TTS-Seconds") ?? 0),
      truncated: res.headers.get("X-TTS-Truncated") === "1",
      bytes: blob.size,
    };
  },
};

export type SpokenClip = {
  /** Object URL for the rendered mp3 — the caller revokes it. */
  url: string;
  engine: string;
  voice: string;
  seconds: number;
  truncated: boolean;
  bytes: number;
};

// ---------------------------------------------------------------------------
// Reviews — contextual feedback on any okuro surface.
//
// `surface_id` is the DECLARED identity of what was reviewed. Route and
// viewport travel as evidence only: this app has already renamed /tasks ->
// /work and /roles -> /agents, so identity derived from location would rot.
// ---------------------------------------------------------------------------
export const reviewApi = {
  submit: (body: import("@/types/api").ReviewSubmit) =>
    api<import("@/types/api").Review>("/api/reviews", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  list: (params: { surface_id?: string; target_type?: string; target_id?: string; limit?: number } = {}) => {
    const q = new URLSearchParams();
    if (params.surface_id) q.set("surface_id", params.surface_id);
    if (params.target_type) q.set("target_type", params.target_type);
    if (params.target_id) q.set("target_id", params.target_id);
    if (params.limit) q.set("limit", String(params.limit));
    const qs = q.toString();
    return api<{ reviews: import("@/types/api").Review[]; count: number }>(
      `/api/reviews${qs ? `?${qs}` : ""}`,
    );
  },

  surfaces: (includeOrphaned = false) =>
    api<{ surfaces: import("@/types/api").ReviewSurface[]; count: number }>(
      `/api/reviews/surfaces?include_orphaned=${includeOrphaned}`,
    ),

  // Reported once on boot. Surfaces missing from this list are TOMBSTONED
  // server-side, never deleted — a removed surface's complaint may be exactly
  // why it was removed.
  registerSurfaces: (surfaces: import("@/types/api").ReviewSurfaceEntry[]) =>
    api<{ registered: number; orphaned: number; skipped_empty: boolean }>(
      "/api/reviews/surfaces",
      { method: "POST", body: JSON.stringify({ surfaces }) },
    ),
};

// Review sync — forwarding to the maintainer. `status` drives the guidance an
// install that UPDATED into this feature needs: it has no org_label yet, and
// the user will try to give feedback long before reading a changelog.
export const reviewSyncApi = {
  status: () =>
    api<{
      enabled: boolean;
      ready: boolean;
      missing: string[];
      org_label: string;
      install_id: string;
      /** Will send. */
      pending: number;
      /** Gave up after repeated rejection — recoverable via retry(). */
      failed: number;
    }>("/api/reviews/sync"),

  /** The exact bytes that would be transmitted — consent has to be literal. */
  preview: () =>
    api<{ fields: string[]; payload: Record<string, unknown>; note: string }>(
      "/api/reviews/sync/preview",
    ),

  run: () =>
    api<{ sent: number; skipped?: string | null; error?: string }>(
      "/api/reviews/sync",
      { method: "POST" },
    ),

  /** Save the two fields the operator owns; the server drains after saving. */
  save: (body: { sync_enabled?: boolean; org_label?: string }) =>
    api<{
      enabled: boolean; ready: boolean; missing: string[];
      org_label: string; install_id: string; pending: number; failed: number;
    }>("/api/reviews/sync", { method: "PUT", body: JSON.stringify(body) }),

  /** Release reviews that gave up, once the cause is fixed. */
  retry: () =>
    api<{ released: number; sent?: number; error?: string }>(
      "/api/reviews/sync/retry",
      { method: "POST" },
    ),
};
