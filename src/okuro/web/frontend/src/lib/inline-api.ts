/**
 * Per-session HTTP helpers — bearer auth via ``Authorization`` header.
 *
 * Distinct from ``src/lib/api.ts`` (which uses the global okuro bearer)
 * because every inline session has its own scoped token minted at
 * ``bridge_stream_start``. The bearer arrives in the URL query string;
 * the page hands it to these helpers.
 *
 * Security trade-off acknowledged: the SSE consumer must put the token
 * in ``?t=`` because EventSource cannot set custom headers (see
 * docs/research/cli-streaming-contract.md §3.1). The bearer is
 * single-session and bound to ``sessions_inline.id`` server-side, so
 * leak surface is limited to one session's transcript. POST routes
 * accept the header form too — we use the header here.
 */
import type { ApprovalDecision } from "@/types/inline";

export class SessionApiError extends Error {
  readonly status: number;
  readonly detail: unknown;
  constructor(message: string, status: number, detail: unknown) {
    super(message);
    this.name = "SessionApiError";
    this.status = status;
    this.detail = detail;
  }
}

interface PostOpts {
  signal?: AbortSignal;
}

async function post(
  url: string,
  token: string,
  body: Record<string, unknown>,
  { signal }: PostOpts = {},
): Promise<Record<string, unknown>> {
  const res = await fetch(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(body),
    signal,
  });
  const contentType = res.headers.get("content-type") ?? "";
  const payload = contentType.includes("application/json")
    ? ((await res.json()) as Record<string, unknown>)
    : { detail: await res.text() };
  if (!res.ok) {
    const msg =
      typeof payload.error === "string"
        ? payload.error
        : `request failed (${res.status})`;
    throw new SessionApiError(msg, res.status, payload);
  }
  return payload;
}

export async function sendInput(
  sessionId: string,
  token: string,
  message: string,
  opts?: PostOpts,
  /** Extra body fields — the chat side panel sends its `view` packet here. */
  extra?: Record<string, unknown>,
): Promise<void> {
  await post(
    `/api/sessions/${encodeURIComponent(sessionId)}/input`,
    token,
    { ...(extra ?? {}), message },
    opts,
  );
}

/** Store the page's view packet on the session (chat side panel, D5 push).
 *  Never reaches the agent by itself — read at the next turn or via ui_context(). */
export async function postView(
  sessionId: string,
  token: string,
  packet: Record<string, unknown>,
  opts?: PostOpts,
): Promise<{ seq: number; changed: boolean; pending: boolean }> {
  const out = await post(`/api/sessions/${encodeURIComponent(sessionId)}/view`, token, packet, opts);
  return out as unknown as { seq: number; changed: boolean; pending: boolean };
}

export interface ReattachResult {
  ok: boolean;
  provider: string;
  model: string;
  /** false = a spawn-per-turn provider already connects fresh every turn */
  respawned: boolean;
  history: "carried" | "not_carried";
  detail?: string;
}

/** `/mcp reconnect okuro` and `/model` — a fresh agent process and okuro MCP
 *  connection on the same conversation (`StreamRegistry.reattach`). */
export async function reattachSession(
  sessionId: string,
  token: string,
  model?: string,
  opts?: PostOpts,
): Promise<ReattachResult> {
  const out = await post(
    `/api/sessions/${encodeURIComponent(sessionId)}/reattach`,
    token,
    model ? { model } : {},
    opts,
  );
  return out as unknown as ReattachResult;
}

export async function approveCall(
  sessionId: string,
  token: string,
  invocationId: string,
  decision: ApprovalDecision,
  editedArgs?: Record<string, unknown>,
  opts?: PostOpts,
): Promise<void> {
  const body: Record<string, unknown> = {
    invocation_id: invocationId,
    decision,
  };
  if (decision === "edit" && editedArgs) body.edited_args = editedArgs;
  await post(
    `/api/sessions/${encodeURIComponent(sessionId)}/approve`,
    token,
    body,
    opts,
  );
}

export async function cancelSession(
  sessionId: string,
  token: string,
  opts?: PostOpts,
): Promise<void> {
  await post(
    `/api/sessions/${encodeURIComponent(sessionId)}/cancel`,
    token,
    {},
    opts,
  );
}

interface SessionStatus {
  id: string;
  provider?: string;
  model?: string;
  status?: string;
  todo_id?: string;
  todo_title?: string;
  /** An agent for this session lives in this okuro (false after a restart). */
  live?: boolean;
  /** That agent is mid-turn (registry.status). */
  turn_open?: boolean;
  [key: string]: unknown;
}

export async function fetchSessionStatus(
  sessionId: string,
  token: string,
): Promise<SessionStatus> {
  const res = await fetch(
    `/api/sessions/${encodeURIComponent(sessionId)}/status`,
    { headers: { Authorization: `Bearer ${token}` } },
  );
  if (!res.ok) {
    throw new SessionApiError(
      `status fetch failed (${res.status})`,
      res.status,
      await res.text(),
    );
  }
  return (await res.json()) as SessionStatus;
}

export type { SessionStatus };
