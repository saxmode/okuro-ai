// SPDX-License-Identifier: Apache-2.0
/**
 * The chat page's client for ``/api/chat/*`` — conversation list, create,
 * rename, delete, bearer, model picker, tool surfaces.
 *
 * TWO TOKENS LIVE IN THIS FLOW AND THEY ARE NOT INTERCHANGEABLE.
 *
 *   - The GLOBAL api bearer authenticates everything here. ``api()`` from
 *     ``lib/api.ts`` attaches it.
 *   - The PER-SESSION bearer authenticates ``/api/sessions/{id}/*`` — the
 *     SSE stream, input, approve, cancel. It is minted per conversation and
 *     handed to ``InlineSessionView`` as a prop; ``lib/inline-api.ts`` is
 *     the only module that sends it.
 *
 * Keeping the two clients separate is deliberate: a helper that could send
 * either would eventually send the wrong one, and the per-session bearer is
 * the credential the spawned agent's own tool calls travel on.
 */
import { api } from "@/lib/api";

export type ChatSessionStatus =
  | "running"
  | "paused"
  | "done"
  | "cancelled"
  | "error";

export interface ChatSessionSummary {
  id: string;
  title: string;
  provider: string;
  model?: string | null;
  status: ChatSessionStatus;
  started_at?: string | null;
  last_event_at?: string | null;
  ended_at?: string | null;
  todo_id?: string | null;
  /** ``chat`` when opened here, ``todo`` when a Solve button opened it. */
  kind: "chat" | "todo";
  /** The adapter is still in the server process — only then can it take a turn. */
  live: boolean;
  /** The title was authored by a rename rather than derived. */
  titled: boolean;
  /** The panel's Auto-approve switch: calls that would ask run without a card. */
  auto_approve?: boolean;
}

export interface ChatSessionList {
  sessions: ChatSessionSummary[];
  total: number;
}

export interface CreateChatRequest {
  /** ``auto``, ``local`` (model ``quick``/``best``) or a cloud provider. */
  provider: string;
  model?: string | null;
  title?: string | null;
  message?: string | null;
  system?: string | null;
  /** Made items the conversation starts with ("Use in chat"). */
  attach?: string[];
  /** Opened by the chat side panel — stored as session_type 'panel'. */
  panel?: boolean;
  /** The page the panel was opened on; picks the session's TOOL SCOPE
   *  (core + that section's tools — `okuro/mcp/tool_scope.py`). */
  route?: { topic?: string; leaf?: string };
  /** An explicit section, overriding the route's. */
  scope?: string;
  /** The panel's Auto-approve switch, set before the first turn can ask. */
  auto_approve?: boolean;
}

/** `PUT /api/chat/sessions/{id}/auto-approve`. */
export interface ChatAutoApprove {
  session_id: string;
  auto_approve: boolean;
  /** Cards that were waiting and were approved by switching it on. */
  released: number;
}

/** The panel header's `12 tools · Knowledge` (`/api/chat/sessions/{id}/scope`). */
export interface ChatToolScope {
  section: string;
  label: string;
  all: boolean;
  count: number;
  tools: string[];
  sections: { section: string; label: string }[];
  /** After a change: the agent lists tools at MCP connect — re-attach. */
  reattach_required: boolean;
}

/** What the side panel's first message will cost (`/api/chat/panel/estimate`). */
export interface PanelEstimate {
  provider: string;
  model?: string | null;
  first_turn_tokens: number;
  per_turn_view_tokens: number;
  cloud: boolean;
  /** Labelled lines: which number is measured and which is an estimate. */
  basis: string[];
}

export interface CreateChatResponse {
  session_id: string;
  bearer: string;
  provider: string;
  model?: string | null;
  chat_url: string;
  /** The picker choice ("Auto", "Local Quick", …) and, when it decided
   *  something worth saying, why — user-facing words. */
  choice_label?: string | null;
  choice_reason?: string | null;
}

export interface ChatBearer {
  bearer: string;
  session_id: string;
  status: ChatSessionStatus;
  live: boolean;
}

export interface ChatModelOption {
  provider: string;
  /** null = let the provider resolve its own default. */
  model: string | null;
  label: string;
  group: string;
  available: boolean;
  tier?: string | null;
  bundle_id?: string | null;
  warm?: boolean | null;
  detail?: string | null;
  /** Why a choice cannot answer now, or what Auto would do today. */
  note?: string | null;
  /** The folded Details — the only place an engine name is shown. */
  details?: { label: string; value: string }[];
  default: boolean;
}

export interface ChatModels {
  options: ChatModelOption[];
  default_provider: string;
  default_model: string | null;
}

/** A surface a conversation can call tools on. */
export interface ChatToolSurface {
  name: string;
  label: string;
  /** ``builtin`` = okuro's own; ``external`` = an allowlisted outside server. */
  kind: "builtin" | "external";
  enabled: boolean;
  /** okuro's own surface cannot be switched off — that is a different session. */
  can_disable: boolean;
  /** The allowlisted tool names of an external server. */
  tools?: string[] | null;
  detail?: string | null;
}

export interface ChatToolSurfaces {
  surfaces: ChatToolSurface[];
}

/** A picker option's stable identity — provider + model, since a provider
 *  offers several models and ``local`` offers several tiers. */
export function optionKey(o: {
  provider: string;
  model?: string | null;
}): string {
  return `${o.provider}:${o.model ?? ""}`;
}

export const chatApi = {
  list: (limit = 50) =>
    api<ChatSessionList>(`/api/chat/sessions?limit=${limit}`),

  get: (id: string) =>
    api<ChatSessionSummary>(`/api/chat/sessions/${encodeURIComponent(id)}`),

  create: (body: CreateChatRequest) =>
    api<CreateChatResponse>("/api/chat/sessions", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  rename: (id: string, title: string) =>
    api<ChatSessionSummary>(`/api/chat/sessions/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify({ title }),
    }),

  remove: (id: string) =>
    api<{ ok: boolean }>(`/api/chat/sessions/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),

  /** Mint a per-session bearer so the view can attach (live or replay). */
  bearer: (id: string) =>
    api<ChatBearer>(`/api/chat/sessions/${encodeURIComponent(id)}/bearer`, {
      method: "POST",
    }),

  models: () => api<ChatModels>("/api/chat/models"),

  panelEstimate: (provider: string, model?: string | null) =>
    api<PanelEstimate>(
      `/api/chat/panel/estimate?provider=${encodeURIComponent(provider)}${
        model ? `&model=${encodeURIComponent(model)}` : ""
      }`,
    ),

  /** Which tool surfaces this conversation can reach. */
  tools: (id: string) =>
    api<ChatToolSurfaces>(`/api/chat/sessions/${encodeURIComponent(id)}/tools`),

  /** Which okuro tools this conversation sees (its scope). */
  scope: (id: string) =>
    api<ChatToolScope>(`/api/chat/sessions/${encodeURIComponent(id)}/scope`),

  /** `/tools all` · `/tools <section>` — takes effect after a re-attach.
   *  `{ route }` instead of a section: the server picks that page's section
   *  (the panel's "All okuro tools" switch going back off). */
  setScope: (id: string, target: string | { route: { topic?: string; leaf?: string } }) =>
    api<ChatToolScope>(`/api/chat/sessions/${encodeURIComponent(id)}/scope`, {
      method: "PUT",
      body: JSON.stringify(typeof target === "string" ? { section: target } : target),
    }),

  /** The panel's Auto-approve switch — holds from the next call, no re-attach. */
  setAutoApprove: (id: string, on: boolean) =>
    api<ChatAutoApprove>(`/api/chat/sessions/${encodeURIComponent(id)}/auto-approve`, {
      method: "PUT",
      body: JSON.stringify({ on }),
    }),

  /** Turn one outside server on or off for this conversation only. */
  setTool: (id: string, server: string, enabled: boolean) =>
    api<ChatToolSurfaces>(
      `/api/chat/sessions/${encodeURIComponent(id)}/tools/${encodeURIComponent(server)}`,
      { method: "PATCH", body: JSON.stringify({ enabled }) },
    ),
};
