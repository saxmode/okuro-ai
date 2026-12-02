/**
 * Pure reducer that folds an SSE event stream into the rendered
 * ``InlineSessionView`` state.
 *
 * Pulled out of ``use-session-stream`` so it can be unit-tested without
 * spinning up an EventSource. The hook owns the network; this file
 * owns the shape transitions.
 *
 * Contract behaviours preserved here:
 *
 *   1. ``token`` deltas append into the latest assistant message that
 *      matches ``message_id``. A token arriving before ``message_start``
 *      is tolerated — we materialise an empty assistant bubble on the fly.
 *   2. ``message_stop`` flips ``streaming=false`` and replaces ``text``
 *      with the authoritative ``text`` field (handles servers that send
 *      a final body without a token stream — gemini/codex case).
 *   3. ``tool_call_start`` → card in ``running``; ``mcp_server`` rides along so
 *      the card can say WHICH surface ran it (okuro's own, or an allowlisted
 *      external server); tier===read stays
 *      ``running`` until ``tool_call_done`` arrives with ``outcome=auto``.
 *   4. ``tool_approval_required`` flips the card to ``pending-approval``
 *      and records the expiry timestamp.
 *   5. ``tool_call_done`` resolves the card state from ``outcome``.
 *   6. Tool calls are anchored to the most-recent assistant message; if
 *      none exists yet (rare — adapter quirk), they live unanchored and
 *      the right column still renders them.
 *   7. ``last_seq`` only advances; out-of-order replay events are
 *      tolerated (the bus may re-emit during reconnect).
 *   8. ``tool_input_delta`` (live only, no seq) grows a DRAFTING card: the
 *      call's arguments as they are written (``args_text``). The call's
 *      ``tool_call_start`` ends the draft — the same id for a CLI's own tool;
 *      okuro's card, keyed by okuro's id, takes the draft over by
 *      ``provider_call_id`` so one call is one card.
 *   9. ``tool_approval_resolved`` moves an ASKING card to its decision
 *      (approved → running, denied → denied) the moment it is made; the
 *      browser's own click gets there first (``applyLocalDecisions``).
 *  10. THE TURN (lib/turn.ts) rides on every event (``followTurn``): the
 *      send — or any work — opens it, its end marker / a terminal status / an
 *      error closes it, and each event of an open turn moves ``turn_at``.
 *  11. A turn the SERVER says is over (``endLostCalls``) ends its calls.
 */
import type {
  ApprovalDecision,
  ApprovalVerdict,
  InlineEvent,
  InlineSessionView,
  ToolCard,
  TranscriptMessage,
} from "@/types/inline";
import { endsTurn, startsTurn } from "./turn";

export const initialSessionView: InlineSessionView = {
  last_seq: 0,
  state: "running",
  messages: [],
  tool_cards: [],
  usage: { input_tokens: 0, output_tokens: 0, cost_usd: 0 },
  connected: false,
};

function upsertMessage(
  messages: TranscriptMessage[],
  message_id: string,
  role: "assistant" | "user",
  ts: string,
): { list: TranscriptMessage[]; idx: number } {
  const idx = messages.findIndex((m) => m.message_id === message_id);
  if (idx >= 0) return { list: messages, idx };
  const next: TranscriptMessage = {
    message_id,
    role,
    text: "",
    streaming: role === "assistant",
    tool_call_ids: [],
    ts,
  };
  return { list: [...messages, next], idx: messages.length };
}

function anchorToolToLatestAssistant(
  messages: TranscriptMessage[],
  call_id: string,
  ts = "",
): TranscriptMessage[] {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (!m) continue;
    if (m.role === "user") break; // this turn has no assistant step yet
    if (m.tool_call_ids.includes(call_id)) return messages;
    const next = [...messages];
    next[i] = { ...m, tool_call_ids: [...m.tool_call_ids, call_id] };
    return next;
  }
  if (messages.some((m) => m.tool_call_ids.includes(call_id))) return messages;
  // A TOOL-ONLY FIRST STEP. A local model's first reply can be nothing but a
  // tool call — no message_start ever comes for it — and a card anchored to
  // the PREVIOUS turn's reply (or to nothing, on a fresh chat) was never
  // drawn: measured 2026-09-28, a chat's `make` call waited for approval
  // with no card to approve it on. The step gets its own (empty) reply.
  return [
    ...messages,
    {
      message_id: `tool-step-${call_id}`,
      role: "assistant",
      text: "",
      streaming: false,
      tool_call_ids: [call_id],
      ts,
    },
  ];
}

/** The assistant message of the CURRENT turn (after the last user message),
 *  newest first — where an id-less token belongs. */
function currentAssistantId(messages: TranscriptMessage[]): string | undefined {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (!m) continue;
    if (m.role === "user") return undefined;
    if (m.role === "assistant" && !m.message_id.startsWith("tool-step-")) return m.message_id;
  }
  return undefined;
}

/** A user bubble okuro has not echoed yet (its ``message_id`` is still the
 *  browser's own ``client_id``). */
function isUnconfirmed(m: TranscriptMessage): boolean {
  return m.role === "user" && !!m.client_id && m.message_id === m.client_id;
}

/**
 * The optimistic bubble a ``user_echo`` confirms: the one whose ``client_id``
 * the echo carries. An echo without one (an adapter that predates the field,
 * an old transcript) takes the OLDEST unconfirmed bubble with the same text —
 * echoes arrive in send order, so two identical messages pair up in order.
 */
function unconfirmedBubbleFor(
  messages: TranscriptMessage[],
  event: { client_id?: string; text: string },
): number {
  if (event.client_id) {
    return messages.findIndex((m) => isUnconfirmed(m) && m.client_id === event.client_id);
  }
  const text = event.text.trim();
  return messages.findIndex((m) => isUnconfirmed(m) && m.text.trim() === text);
}

/**
 * The id a confirmed user message is kept under. Normally the echo's own.
 * Transcripts written before 2026-10-14 can reuse one (`user-0` again after a
 * reattach): an id already confirmed by an echo of ANOTHER seq is a different
 * message, so it gets a seq-qualified id. A replay of the same echo has the
 * same seq and lands on the same message.
 */
function userEchoId(
  messages: TranscriptMessage[],
  event: { message_id: string; seq?: number },
): string {
  const taken = messages.find((m) => m.message_id === event.message_id);
  if (
    taken &&
    taken.role === "user" &&
    typeof taken.echo_seq === "number" &&
    typeof event.seq === "number" &&
    taken.echo_seq !== event.seq
  ) {
    return `${event.message_id}@${event.seq}`;
  }
  return event.message_id;
}

function patchCard(
  cards: ToolCard[],
  call_id: string,
  patch: Partial<ToolCard>,
): ToolCard[] {
  const idx = cards.findIndex((c) => c.call_id === call_id);
  if (idx < 0) return cards;
  const target = cards[idx];
  if (!target) return cards;
  const next = [...cards];
  next[idx] = { ...target, ...patch };
  return next;
}

/**
 * Hand a drafting card (keyed by the client's id) to the card that now owns
 * the call (okuro's id). The draft's slot in the transcript is kept; when the
 * owner already has a card, the draft simply goes.
 */
function adoptDraft(
  state: InlineSessionView,
  call_id: string,
  provider_call_id: string | undefined,
): Pick<InlineSessionView, "tool_cards" | "messages"> {
  const unchanged = { tool_cards: state.tool_cards, messages: state.messages };
  if (!provider_call_id || provider_call_id === call_id) return unchanged;
  const draftIdx = state.tool_cards.findIndex((c) => c.call_id === provider_call_id);
  if (draftIdx < 0) return unchanged;
  const ownerExists = state.tool_cards.some((c) => c.call_id === call_id);
  const tool_cards = ownerExists
    ? state.tool_cards.filter((_, i) => i !== draftIdx)
    : state.tool_cards.map((c, i) =>
        i === draftIdx
          ? { ...c, call_id, provider_call_id, args_text: undefined, args_gap: undefined }
          : c,
      );
  const messages = state.messages.map((m) =>
    m.tool_call_ids.includes(provider_call_id)
      ? {
          ...m,
          tool_call_ids: ownerExists
            ? m.tool_call_ids.filter((id) => id !== provider_call_id)
            : m.tool_call_ids.map((id) => (id === provider_call_id ? call_id : id)),
        }
      : m,
  );
  return { tool_cards, messages };
}

/** The end of a draft: the parsed arguments replace the text being written. */
const DRAFT_DONE: Partial<ToolCard> = { args_text: undefined, args_gap: undefined };

/**
 * Fold one event into the view. Returns a NEW object only when
 * something changed; identity-preserving on unknown event types so
 * React renders skip the no-op.
 */
export function applyEvent(
  state: InlineSessionView,
  event: InlineEvent,
): InlineSessionView {
  return followTurn(foldEvent(state, event), event);
}

/** Behaviour 10 (the header). The transcript's working row reads the turn
 *  (components/inline/transcript.tsx ``deriveWorking``). */
function followTurn(view: InlineSessionView, event: InlineEvent): InlineSessionView {
  if (endsTurn(event)) return view.turn_open ? { ...view, turn_open: false } : view;
  const at = event.ts ?? view.turn_at;
  if (startsTurn(event) && !view.turn_open) return { ...view, turn_open: true, turn_at: at };
  if (view.turn_open && at !== view.turn_at) return { ...view, turn_at: at };
  return view;
}

function foldEvent(
  state: InlineSessionView,
  event: InlineEvent,
): InlineSessionView {
  // Out-of-order replay tolerance — we still apply, but only advance
  // last_seq forward. (The transcript will end up correctly ordered
  // because the server replay phase delivers events in seq order; this
  // is belt-and-braces for bus jitter.)
  const next_last_seq =
    typeof event.seq === "number" && event.seq > state.last_seq
      ? event.seq
      : state.last_seq;

  switch (event.type) {
    case "status": {
      // ``loading`` is transient — the gateway is warming a model onto the GPU.
      // It NEVER becomes the session's lifecycle state; it lights up a separate
      // ``loading_model`` flag that the next token/message/tool clears.
      if (event.state === "loading") {
        const d = event.detail;
        const model =
          d && typeof d === "object"
            ? String((d as Record<string, unknown>).model ?? "the model")
            : typeof d === "string" && d
              ? d
              : "the model";
        return { ...state, last_seq: next_last_seq, loading_model: model };
      }
      return {
        ...state,
        last_seq: next_last_seq,
        state: event.state,
        // The turn is over on the server's word (behaviour 11): no call of
        // it is still running or asking, no reply of it still streaming.
        ...endLostTurn(state, event.detail),
        // A real lifecycle status ends any cold-start indicator.
        loading_model: undefined,
        state_detail:
          event.detail == null
            ? undefined
            : typeof event.detail === "string"
              ? event.detail
              : JSON.stringify(event.detail),
      };
    }

    case "message_start": {
      const { list } = upsertMessage(
        state.messages,
        event.message_id,
        event.role,
        event.ts,
      );
      // Anything the turn produces means the model is warm — drop the cold-start
      // indicator.
      return { ...state, last_seq: next_last_seq, messages: list, loading_model: undefined };
    }

    case "token": {
      // AN ID-LESS TOKEN BELONGS TO THE REPLY STREAMING NOW. claude's deltas
      // carried no message id until the adapter learned to stamp one
      // (2026-10-13); keyed `null`, every token grew a SECOND bubble beside
      // the message_start one, message_stop filled the first, and every
      // answer rendered twice. Old transcripts still replay that shape, so
      // the reducer resolves it too: the latest assistant message of this
      // turn, else a fresh bubble.
      const delta = event.delta ?? event.text ?? "";
      const messageId = event.message_id ?? currentAssistantId(state.messages) ?? `stream-${event.seq}`;
      const { list, idx } = upsertMessage(
        state.messages,
        messageId,
        "assistant",
        event.ts,
      );
      const target = list[idx];
      if (!target) return state;
      const replaced = [...list];
      replaced[idx] = {
        ...target,
        text: target.text + delta,
        streaming: true,
      };
      return { ...state, last_seq: next_last_seq, messages: replaced, loading_model: undefined };
    }

    case "message_stop": {
      const { list, idx } = upsertMessage(
        state.messages,
        event.message_id,
        "assistant",
        event.ts,
      );
      const target = list[idx];
      if (!target) return state;
      const replaced = [...list];
      replaced[idx] = {
        ...target,
        // Authoritative body — prefer event.text if non-empty, otherwise
        // keep whatever the token stream already accumulated. Some
        // adapters send empty text on stop (claude when interrupted).
        text: event.text || target.text,
        streaming: false,
      };
      return { ...state, last_seq: next_last_seq, messages: replaced, loading_model: undefined };
    }

    case "user_echo": {
      // ONE MESSAGE, ONE BUBBLE. The sending browser drew it already under
      // its OWN id (``optimisticUserMessage``); the adapter names it
      // ``user-{seq}``. Matching on ``message_id`` alone never met the two,
      // so every message after a session's first rendered twice (measured
      // 2026-10-14). The echo ADOPTS the bubble — it takes the server's id,
      // so a replayed echo finds it by id from then on.
      const echoId = userEchoId(state.messages, event);
      const mine = event.client_id
        ? unconfirmedBubbleFor(state.messages, event)
        : -1;
      const known = state.messages.findIndex((m) => m.message_id === echoId);
      const idx = mine >= 0 ? mine : known >= 0 ? known : unconfirmedBubbleFor(state.messages, event);
      const confirmed = {
        message_id: echoId, text: event.text, streaming: false, echo_seq: event.seq,
        ...(event.origin === "guide" ? { origin: "guide" as const } : {}),
      };
      if (idx < 0) {
        // Nothing of ours: an echo from another tab, a replay after a reload,
        // or the first message the panel sent without a bubble.
        const { list } = upsertMessage(state.messages, echoId, "user", event.ts);
        const added = [...list];
        added[added.length - 1] = { ...added[added.length - 1]!, ...confirmed };
        return { ...state, last_seq: next_last_seq, messages: added };
      }
      const replaced = [...state.messages];
      // Backfill any text drift from the adapter.
      replaced[idx] = { ...replaced[idx]!, ...confirmed };
      return { ...state, last_seq: next_last_seq, messages: replaced };
    }

    case "tool_input_delta": {
      const id = event.call_id;
      if (!id) return state;
      const idx = state.tool_cards.findIndex(
        (c) => c.call_id === id || c.provider_call_id === id,
      );
      const fragment = event.partial_json ?? "";
      if (idx < 0) {
        // THE CALL EXISTS FROM ITS FIRST FRAGMENT. A client that joined
        // mid-call (offset > 0) has lost the head: it shows the call working
        // and waits for the final arguments rather than a torn value.
        const joinedLate = (event.offset ?? 0) !== 0;
        const card: ToolCard = {
          call_id: id,
          tool_name: event.tool_name,
          tier: "read",
          args: {},
          state: "running",
          approval_required: false,
          started_at: event.ts,
          args_text: joinedLate ? "" : fragment,
          ...(joinedLate ? { args_gap: true } : {}),
        };
        const messages = anchorToolToLatestAssistant(state.messages, id, event.ts);
        return {
          ...state,
          tool_cards: [...state.tool_cards, card],
          messages,
          loading_model: undefined,
        };
      }
      const card = state.tool_cards[idx]!;
      // A finished call (args_text cleared) ignores a straggler; a gapped
      // draft waits for its tool_call_start.
      if (card.args_text === undefined || card.args_gap) return state;
      const have = card.args_text.length;
      if (event.offset < have) return state; // a fragment already folded in
      const patch: Partial<ToolCard> =
        event.offset > have ? { args_gap: true } : { args_text: card.args_text + fragment };
      return { ...state, tool_cards: patchCard(state.tool_cards, card.call_id, patch) };
    }

    case "tool_call_start": {
      const adopted = adoptDraft(state, event.call_id, event.provider_call_id);
      state = { ...state, ...adopted };
      const card: ToolCard = {
        call_id: event.call_id,
        tool_name: event.tool_name,
        mcp_server: event.mcp_server,
        tier: event.tier,
        args: event.args,
        state: "running",
        approval_required: false,
        started_at: event.ts,
      };
      // Idempotent — repeated start events (server replay) reuse the row.
      // When the card already exists the start still carries facts the
      // card may be missing (a card born from an out-of-order done has no
      // args and a guessed tier), so the DESCRIPTION is merged while the
      // LIFECYCLE fields the done already wrote are left alone.
      const existing = state.tool_cards.findIndex(
        (c) => c.call_id === event.call_id,
      );
      const tool_cards =
        existing >= 0
          ? patchCard(state.tool_cards, event.call_id, {
              tool_name: event.tool_name,
              args: event.args,
              tier: event.tier,
              ...DRAFT_DONE,
              ...(event.mcp_server ? { mcp_server: event.mcp_server } : {}),
              ...(event.provider_call_id ? { provider_call_id: event.provider_call_id } : {}),
            })
          : [
              ...state.tool_cards,
              event.provider_call_id ? { ...card, provider_call_id: event.provider_call_id } : card,
            ];
      const messages = anchorToolToLatestAssistant(state.messages, event.call_id, event.ts);
      return { ...state, last_seq: next_last_seq, tool_cards, messages, loading_model: undefined };
    }

    case "tool_approval_required": {
      // The tool_call_start may not have arrived yet on a fresh replay —
      // create the card on the fly so the user can act.
      let cards = state.tool_cards;
      if (!cards.some((c) => c.call_id === event.call_id)) {
        cards = [
          ...cards,
          {
            call_id: event.call_id,
            tool_name: event.tool_name,
            mcp_server: event.mcp_server,
            tier: event.tier,
            args: event.args,
            state: "pending-approval",
            approval_required: true,
            approval_expires_at: event.expires_at,
            started_at: event.ts,
          },
        ];
      } else {
        cards = patchCard(cards, event.call_id, {
          state: "pending-approval",
          approval_required: true,
          approval_expires_at: event.expires_at,
          args: event.args,
          // THE GATE'S TIER WINS. It classified the call it is asking about;
          // a start may have carried a guess (a native Write card read
          // "read" on its approval card, measured 2026-10-14).
          ...(event.tier ? { tier: event.tier } : {}),
          ...DRAFT_DONE,
          // An approval can be the FIRST thing a card hears about its
          // surface — the gate emits it before any start for an ask tier.
          ...(event.mcp_server ? { mcp_server: event.mcp_server } : {}),
        });
      }
      const messages = anchorToolToLatestAssistant(state.messages, event.call_id, event.ts);
      return { ...state, last_seq: next_last_seq, tool_cards: cards, messages, loading_model: undefined };
    }

    case "tool_approval_resolved": {
      // The decision, the moment it is made. Only an ASKING card moves: a
      // done that raced ahead of it already says how the call ended.
      const card = state.tool_cards.find((c) => c.call_id === event.call_id);
      if (!card) return next_last_seq === state.last_seq ? state : { ...state, last_seq: next_last_seq };
      const patch: Partial<ToolCard> =
        card.state === "pending-approval"
          ? decidedPatch(event.already, event.args, event.status)
          : { decision: event.already };
      return {
        ...state,
        last_seq: next_last_seq,
        tool_cards: patchCard(state.tool_cards, event.call_id, patch),
      };
    }

    case "tool_call_done": {
      state = { ...state, ...adoptDraft(state, event.call_id, event.provider_call_id) };
      const cardState =
        event.outcome === "denied" || event.outcome === "timeout"
          ? "denied"
          : event.outcome === "error"
            ? "error"
            : "done";
      const patch: Partial<ToolCard> = {
        state: cardState,
        outcome: event.outcome,
        result: event.result,
        error: event.error,
        duration_ms: event.duration_ms,
        approval_required: false,
        ...DRAFT_DONE,
        ...(event.mcp_server ? { mcp_server: event.mcp_server } : {}),
      };
      // A RESULT MUST NEVER LAND ON NOTHING. ``patchCard`` silently drops
      // a done whose start it has not seen, and there are real streams
      // where the done arrives first: SSE reconnect replay from a
      // mid-transcript cursor, and bus jitter between two publishers.
      // Materialise the card instead — a later ``tool_call_start`` for the
      // same id is already idempotent, so the two converge whichever way
      // round they arrive.
      if (!state.tool_cards.some((c) => c.call_id === event.call_id)) {
        const card: ToolCard = {
          call_id: event.call_id,
          tool_name: event.tool_name ?? "tool",
          mcp_server: event.mcp_server,
          // The tier lives on the start; a card born from a done only
          // knows it when the emitter volunteered it.
          tier: event.tier ?? "read",
          args: {},
          state: cardState,
          approval_required: false,
          started_at: event.ts,
          outcome: event.outcome,
          result: event.result,
          error: event.error,
          duration_ms: event.duration_ms,
        };
        const messages = anchorToolToLatestAssistant(
          state.messages,
          event.call_id,
        );
        return {
          ...state,
          last_seq: next_last_seq,
          tool_cards: [...state.tool_cards, card],
          messages,
          loading_model: undefined,
        };
      }
      const tool_cards = patchCard(state.tool_cards, event.call_id, patch);
      return { ...state, last_seq: next_last_seq, tool_cards, loading_model: undefined };
    }

    case "usage": {
      return {
        ...state,
        last_seq: next_last_seq,
        usage: {
          input_tokens: event.input_tokens ?? state.usage.input_tokens,
          output_tokens: event.output_tokens ?? state.usage.output_tokens,
          cost_usd: event.cost_usd ?? state.usage.cost_usd,
        },
      };
    }

    case "error": {
      return {
        ...state,
        last_seq: next_last_seq,
        last_error: { code: event.code, message: event.message },
        // The turn is over (even a recoverable error ends THIS turn), so any
        // cold-start indicator must stop — otherwise "Loading … onto the GPU…"
        // sticks forever after a gateway 503. Measured live 2026-09-25.
        loading_model: undefined,
        // An unrecoverable error implies the session is dying — surface
        // the state flip even if the server hasn't sent ``status:error``
        // yet (race window during shutdown).
        state: event.recoverable === false ? "error" : state.state,
      };
    }

    case "ui_stream":
      // The page renders it (shell/chat/action-router); the transcript only
      // moves its cursor so a reconnect does not replay it again.
      return next_last_seq === state.last_seq ? state : { ...state, last_seq: next_last_seq };

    default:
      return state;
  }
}

/** Why a call never ended, by the server's word on its turn (use-session-stream). */
const LOST: Record<string, string> = {
  agent_gone: "okuro restarted, so this call's result was lost.",
  turn_over: "This call's result did not reach this window.",
};

/**
 * 11. A TURN THE SERVER SAYS IS OVER (use-session-stream's reconcile:
 *     ``detail.reason`` ``agent_gone`` / ``turn_over``) leaves no call
 *     running or asking and no reply streaming — nothing will ever end
 *     them, and either one left open keeps the working row (and okuro) busy
 *     forever (measured: a reply begun the moment okuro restarted).
 */
function endLostTurn(
  state: InlineSessionView,
  detail: unknown,
): Pick<InlineSessionView, "tool_cards" | "messages"> {
  const same = { tool_cards: state.tool_cards, messages: state.messages };
  const reason = detail && typeof detail === "object" ? (detail as Record<string, unknown>).reason : undefined;
  const why = typeof reason === "string" ? LOST[reason] : undefined;
  if (!why) return same;
  const openCall = state.tool_cards.some((c) => c.state === "running" || c.state === "pending-approval");
  const tool_cards = !openCall
    ? state.tool_cards
    : state.tool_cards.map((c) =>
        c.state === "running"
          ? { ...c, state: "error" as const, outcome: "error" as const, error: why }
          : c.state === "pending-approval"
            ? { ...c, ...decidedPatch("denied", undefined, "expired") }
            : c,
      );
  const messages = state.messages.some((m) => m.streaming)
    ? state.messages.map((m) => (m.streaming ? { ...m, streaming: false } : m))
    : state.messages;
  return { tool_cards, messages };
}

/**
 * A decided call's card fields. ``approved`` runs (state ``running`` until its
 * done arrives); ``denied`` is final. Shared by the gate's announcement and
 * the browser's own optimistic decision so the two can never draw it apart.
 */
export function decidedPatch(
  verdict: ApprovalVerdict,
  args?: Record<string, unknown>,
  status?: string,
): Partial<ToolCard> {
  if (verdict === "approved") {
    return {
      state: "running",
      approval_required: false,
      decision: "approved",
      approval_error: undefined,
      ...(args ? { args } : {}),
    };
  }
  return {
    state: "denied",
    outcome: status === "timeout" ? "timeout" : "denied",
    approval_required: false,
    decision: "denied",
    approval_error: undefined,
    ...(status === "expired"
      ? { error: "No longer waiting — the approval expired with the agent that asked." }
      : {}),
  };
}

/** One decision the user made in THIS browser, before okuro confirmed it. */
export interface LocalDecision {
  decision: ApprovalDecision;
  /** Edited arguments, for ``edit``. */
  args?: Record<string, unknown>;
  /** Set when the request failed: the card comes back with this error. */
  error?: string;
}

/**
 * OPTIMISTIC APPROVAL (owner ruling 2026-10-14). The card leaves the moment
 * the user decides — the server's ``tool_approval_resolved`` only confirms
 * it. A decision whose request failed is rolled back: the card is an
 * approval card again, carrying the error. Pure, so the view can derive it.
 */
export function applyLocalDecisions(
  view: InlineSessionView,
  decisions: Readonly<Record<string, LocalDecision>>,
): InlineSessionView {
  let changed = false;
  const tool_cards = view.tool_cards.map((c) => {
    const local = decisions[c.call_id];
    if (!local || c.state !== "pending-approval") return c;
    changed = true;
    if (local.error) return { ...c, approval_error: local.error };
    const verdict: ApprovalVerdict = local.decision === "deny" ? "denied" : "approved";
    return { ...c, ...decidedPatch(verdict, local.decision === "edit" ? local.args : undefined) };
  });
  return changed ? { ...view, tool_cards } : view;
}

/**
 * Insert a user message before the SSE round-trip resolves. The
 * server will later send ``user_echo`` carrying ``message_id`` as its
 * ``client_id``; the echo adopts this bubble (see ``case "user_echo"``).
 */
export function optimisticUserMessage(
  state: InlineSessionView,
  message_id: string,
  text: string,
): InlineSessionView {
  // If the bubble already exists, no-op.
  if (state.messages.some((m) => m.message_id === message_id || m.client_id === message_id)) {
    return state;
  }
  const ts = new Date().toISOString();
  return {
    ...state,
    // A new turn clears the previous turn's error — otherwise the working
    // indicator would stay suppressed for a turn that IS now in flight (the
    // indicator gates "last message is the user's" on there being no error).
    last_error: undefined,
    // The send opens the turn (behaviour 10); its echo only confirms it.
    turn_open: true,
    turn_at: ts,
    messages: [
      ...state.messages,
      {
        message_id,
        role: "user",
        text,
        streaming: false,
        tool_call_ids: [],
        ts,
        // Sent to okuro with the message (POST /input ``client_id``) and
        // echoed back on ``user_echo`` — how the echo finds this bubble.
        client_id: message_id,
      },
    ],
  };
}

/**
 * DISPLAY-ONLY TOOLS draw no card. `ui_stream` puts the content INTO the page
 * the user is looking at (act in context) and persists nothing; a card per
 * chunk would bury the conversation under its own echo.
 */
export const CARDLESS_TOOLS = new Set(["ui_stream", "mcp__okuro__ui_stream"]);

export function withoutCardless(view: InlineSessionView): InlineSessionView {
  const hidden = new Set(
    view.tool_cards.filter((c) => CARDLESS_TOOLS.has(c.tool_name)).map((c) => c.call_id),
  );
  if (hidden.size === 0) return view;
  return {
    ...view,
    tool_cards: view.tool_cards.filter((c) => !hidden.has(c.call_id)),
    messages: view.messages
      .map((m) => ({ ...m, tool_call_ids: m.tool_call_ids.filter((id) => !hidden.has(id)) }))
      // A tool-only step whose only call was cardless leaves an empty bubble.
      .filter((m) => !(m.message_id.startsWith("tool-step-") && !m.text && !m.tool_call_ids.length)),
  };
}
