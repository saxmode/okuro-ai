/**
 * Unified inline-session event types — mirrors the SSE envelope shape
 * defined in docs/research/cli-streaming-contract.md §2.1.
 *
 * Every server event carries ``type``, ``session_id``, ``seq`` (monotonic
 * int) and ``ts`` (ISO-8601). The JSON ``type`` discriminator is the
 * wire-level union tag; the SSE ``event:`` channel is fixed to
 * ``"okuro"`` so we ignore it on the client.
 *
 * Keep this file free of React imports — the hook + reducer is the only
 * consumer of these types; widening into other modules would couple
 * unrelated layers to the streaming contract.
 */
export type SessionState =
  | "running"
  | "paused"
  | "done"
  | "cancelled"
  | "error";

export type ToolTier =
  | "read"
  | "write"
  | "shell-safe"
  | "shell-write"
  | "secrets"
  | "destructive";

export type ToolOutcome =
  | "auto"
  | "approved"
  | "denied"
  | "edited"
  | "timeout"
  | "error";

export type ApprovalDecision = "approve" | "deny" | "edit";

interface BaseEvent {
  session_id: string;
  seq: number;
  ts: string;
}

export interface StatusEvent extends BaseEvent {
  type: "status";
  /**
   * ``loading`` is a TRANSIENT signal, not a lifecycle state: the gateway is
   * cold-starting the model onto the GPU. The reducer never writes it into
   * ``view.state`` (that stays the session's real lifecycle) — it lights up
   * ``view.loading_model`` instead, cleared the moment the turn produces
   * anything. Every other value is a lifecycle transition.
   */
  state: SessionState | "loading";
  /** A string, or the adapter's structured detail (``{message, model, …}``). */
  detail?: string | Record<string, unknown>;
}

export interface MessageStartEvent extends BaseEvent {
  type: "message_start";
  message_id: string;
  role: "assistant" | "user";
}

export interface TokenEvent extends BaseEvent {
  type: "token";
  /** Null from an adapter that cannot name the streaming message (claude's
   *  deltas carry none — the adapter stamps it since 2026-10-13, the reducer
   *  still tolerates its absence). */
  message_id: string | null;
  delta: string;
  /** antigravity forwards stdout LINES under `text`, not `delta`. */
  text?: string;
}

export interface MessageStopEvent extends BaseEvent {
  type: "message_stop";
  message_id: string;
  text: string;
  stop_reason?: string;
}

export interface UserEchoEvent extends BaseEvent {
  type: "user_echo";
  message_id: string;
  text: string;
  /** The id the SENDING browser gave its optimistic bubble (POST /input
   *  ``client_id``), echoed back so that bubble is adopted, not doubled. */
  client_id?: string;
  /** Not the user's own words: "guide" is the page's report on a guide the
   *  user followed (shell/chat/guide.ts) — shown as okuro's note. */
  origin?: "guide";
}

export interface ToolCallStartEvent extends BaseEvent {
  type: "tool_call_start";
  call_id: string;
  tool_name: string;
  args: Record<string, unknown>;
  tier: ToolTier;
  mcp_server?: string;
  /** okuro's own card only: the CLIENT's id for the call (claude's
   *  ``toolu_…``) — the id its ``tool_input_delta`` fragments carried. */
  provider_call_id?: string;
}

/**
 * One fragment of a tool call's JSON arguments as the model writes them
 * (server ``LIVE_ONLY_EVENT_TYPES``). LIVE ONLY: no session ``seq``, never in
 * a replay — the complete arguments arrive on the call's ``tool_call_start``.
 * ``call_id`` is the CLIENT's id; okuro's card names it ``provider_call_id``.
 */
export interface ToolInputDeltaEvent extends Omit<BaseEvent, "seq"> {
  type: "tool_input_delta";
  seq?: undefined;
  call_id: string;
  tool_name: string;
  partial_json: string;
  /** Where the fragment starts, in UTF-16 code units (``string.length``). */
  offset: number;
  delta_index?: number;
}

export interface ToolApprovalRequiredEvent extends BaseEvent {
  type: "tool_approval_required";
  call_id: string;
  tool_name: string;
  args: Record<string, unknown>;
  tier: ToolTier;
  /** Which MCP surface runs it — "okuro", or an external server's name. */
  mcp_server?: string;
  expires_at?: string;
  default_action?: "deny" | "approve";
  diff?: string;
}

/**
 * The gate's DECISION on an asked call (server `approval_gate.consult`, and
 * the SSE replay for an ask whose waiter is gone). Moves the card off the
 * approval card the moment the decision is made — not when the tool ends.
 * ``already`` is the user-facing reading; ``status`` the gate's own word.
 * A replay-synthesised one carries no ``seq`` (it is not a transcript line).
 */
export interface ToolApprovalResolvedEvent extends Omit<BaseEvent, "seq" | "ts"> {
  type: "tool_approval_resolved";
  seq?: number;
  ts?: string;
  call_id: string;
  tool_name?: string;
  status: "approved" | "edited" | "denied" | "timeout" | "expired";
  already: ApprovalVerdict;
  /** The arguments the call runs with (the edited ones after an edit). */
  args?: Record<string, unknown>;
  replayed?: boolean;
}

/** What a decided call reads as: it runs, or it does not. */
export type ApprovalVerdict = "approved" | "denied";

export interface ToolCallDoneEvent extends BaseEvent {
  type: "tool_call_done";
  call_id: string;
  tool_name?: string;
  mcp_server?: string;
  /**
   * Only present when a done is the FIRST event a card hears (replay from
   * a mid-transcript cursor). The ordinary stream carries the tier on the
   * matching ``tool_call_start``.
   */
  tier?: ToolTier;
  outcome: ToolOutcome;
  result?: unknown;
  error?: string;
  duration_ms?: number;
  provider_call_id?: string;
}

export interface UsageEvent extends BaseEvent {
  type: "usage";
  input_tokens?: number;
  output_tokens?: number;
  cost_usd?: number;
}

/** okuro-authored: content the chat streams into the open page (act in
 *  context; server `okuro/web/ui_stream.py`). Display only — never saved. */
export interface UiStreamEvent extends BaseEvent {
  type: "ui_stream";
  target: string;
  kind: string;
  id: string;
  op: "begin" | "append" | "end";
  payload?: string;
  lines?: Record<string, unknown>[];
}

export interface ErrorEvent extends BaseEvent {
  type: "error";
  code: string;
  message: string;
  recoverable?: boolean;
}

export type InlineEvent =
  | StatusEvent
  | MessageStartEvent
  | TokenEvent
  | UiStreamEvent
  | MessageStopEvent
  | UserEchoEvent
  | ToolCallStartEvent
  | ToolInputDeltaEvent
  | ToolApprovalRequiredEvent
  | ToolApprovalResolvedEvent
  | ToolCallDoneEvent
  | UsageEvent
  | ErrorEvent;

// ---------------------------------------------------------------------------
// Reduced UI state — what components render.
// ---------------------------------------------------------------------------

export interface TranscriptMessage {
  message_id: string;
  role: "assistant" | "user";
  text: string;
  /** True while the assistant is still streaming tokens into ``text``. */
  streaming: boolean;
  /** Tool calls anchored to this message, in arrival order. */
  tool_call_ids: string[];
  ts: string;
  /** An optimistic user bubble's own id. While ``message_id`` still equals
   *  it, okuro has not echoed the message yet. */
  client_id?: string;
  /** The seq of the ``user_echo`` that confirmed this user message. */
  echo_seq?: number;
  /** A turn the user did not type (``user_echo.origin``): "guide" = okuro's
   *  report on a guide the user followed. */
  origin?: "guide";
}

export type ToolCardState =
  | "pending-approval"
  | "running"
  | "done"
  | "denied"
  | "error";

export interface ToolCard {
  call_id: string;
  tool_name: string;
  /**
   * The MCP surface that ran it. "okuro" for okuro's own tools; an external
   * server's name for one proxied from outside (``ext__<server>__<tool>``).
   * Undefined on an adapter-emitted card that never said.
   */
  mcp_server?: string;
  tier: ToolTier;
  args: Record<string, unknown>;
  state: ToolCardState;
  /** Set once ``tool_call_done`` arrives — drives card colour. */
  outcome?: ToolOutcome;
  result?: unknown;
  error?: string;
  duration_ms?: number;
  /**
   * The arguments AS THEY ARE WRITTEN (accumulated ``tool_input_delta``
   * fragments). Set only while the call is drafting; the call's
   * ``tool_call_start`` replaces it with the parsed ``args``.
   */
  args_text?: string;
  /** A fragment arrived out of order (joined mid-call): wait for the final args. */
  args_gap?: boolean;
  /** The client's id for the call, when okuro's card took over its draft. */
  provider_call_id?: string;
  /** Only set on tool_approval_required — drives approve/deny UI. */
  approval_required: boolean;
  approval_expires_at?: string;
  /**
   * The decision on an ASKED call — set the instant the user decides
   * (optimistic, `applyLocalDecisions`) or the gate announces it
   * (`tool_approval_resolved`). The line reads "approved — running" off it.
   */
  decision?: ApprovalVerdict;
  /** Why the user's decision did not reach okuro (rolled back to the card). */
  approval_error?: string;
  started_at: string;
}

export interface SessionUsage {
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
}

export interface InlineSessionView {
  /** Last seq we've seen — passed back as ``since_seq`` on reconnect. */
  last_seq: number;
  state: SessionState;
  /** Free-text from the last ``status`` event ``detail`` field. */
  state_detail?: string;
  /**
   * Set while the gateway is loading a local model onto the GPU (a
   * ``status: loading`` event carried the model's display name). Cleared the
   * moment the turn produces a token, a message, a tool call, or any lifecycle
   * status. The transcript shows a distinct "Loading <model> onto the GPU…"
   * indicator while it is set.
   */
  loading_model?: string;
  messages: TranscriptMessage[];
  /** Tool cards keyed by call_id, in arrival order. */
  tool_cards: ToolCard[];
  usage: SessionUsage;
  /** Last error event (non-fatal — for the banner). */
  last_error?: { code: string; message: string };
  /**
   * THE TURN (lib/turn.ts): open from the user's send — or any work — until
   * the adapter's turn-end marker, a terminal status or an error event.
   * ``turn_at`` is the ``ts`` of the open turn's latest event, so a turn whose
   * end never comes (and a replayed old one) stops counting after
   * ``TURN_SILENCE_MS``.
   */
  turn_open?: boolean;
  turn_at?: string;
  /** True while the EventSource is open and reading. */
  connected: boolean;
}
