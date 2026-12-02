/**
 * EventSource consumer for ``/api/sessions/{id}/events``.
 *
 * The hook owns ONE EventSource per (sessionId, token) pair, normalises
 * frames into a typed ``InlineEvent``, and folds them through the
 * pure reducer in ``lib/inline-reducer``. Reconnect logic:
 *
 *   - EventSource auto-reconnects with the standard ``Last-Event-ID``
 *     header. The backend (Starlette) does not key its replay on that
 *     header — it uses the ``since_seq`` query param. So when we
 *     observe ``onerror``+readyState=CLOSED on a non-terminal session,
 *     we manually rebuild the URL with the latest ``last_seq`` and
 *     open a new EventSource.
 *   - On terminal status (``done | cancelled | error``) we close
 *     deliberately and do NOT reconnect.
 *
 * Heartbeats arrive as SSE comments (``: ping``) which EventSource
 * silently drops — no client work required.
 *
 * THE TURN'S TRUTH SURVIVES A LOST STREAM. A stream can go quiet without
 * ever erroring — measured 2026-11-06: okuro killed mid-turn (a deploy
 * restart) behind the dev proxy left the EventSource open and silent, so no
 * turn-end marker could ever arrive and okuro's arc spun on. So while a turn
 * is open (reducer behaviour 10) and the stream has said nothing for
 * ``RECONCILE_MS``, the hook asks ``/status`` (``live`` / ``turn_open``):
 *   - no agent lives for the session any more → the turn is over: one
 *     ``agent_gone`` turn end, folded and handed to ``onEvent`` like any
 *     event (the reducer ends its running calls, okuro's stage goes idle);
 *   - the agent lives but its turn is over → the stream missed the end:
 *     reopen it from ``last_seq`` so the real events replay; if a reopen
 *     already happened for this turn, end it (the server knows);
 *   - mid-turn → nothing; the stream is just quiet (a slow tool).
 *
 * The hook intentionally does not own POST mutations; those live on
 * the component side via ``sendInput`` / ``approveCall`` so React Query
 * mutation lifecycles stay co-located with the buttons that fire them.
 */
import { useEffect, useReducer, useRef, useState } from "react";
import type { InlineEvent, InlineSessionView, StatusEvent } from "@/types/inline";
import {
  applyEvent,
  initialSessionView,
  optimisticUserMessage,
} from "@/lib/inline-reducer";
import { fetchSessionStatus } from "@/lib/inline-api";

/** An open turn whose stream has said nothing this long is checked (/status). */
export const RECONCILE_MS = 10_000;

/** What reconciling reads off /status (registry.status). */
export interface TurnTruth {
  /** An agent for this session lives in this okuro (false after a restart). */
  live?: boolean;
  /** That agent is mid-turn. */
  turn_open?: boolean;
}

/** The turn end the hook folds when the server says it is over. */
export function turnOverEvent(sessionId: string, reason: "agent_gone" | "turn_over"): StatusEvent {
  return {
    type: "status",
    session_id: sessionId,
    seq: undefined as unknown as number, // derived, not a transcript line: never moves the cursor
    ts: new Date().toISOString(),
    state: "running",
    detail: { turn: "error", reason },
  };
}

type StreamAction =
  | { kind: "event"; event: InlineEvent }
  | { kind: "connected"; connected: boolean }
  | {
      kind: "optimistic_user";
      message_id: string;
      text: string;
    }
  | { kind: "reset" };

function reducer(state: InlineSessionView, action: StreamAction): InlineSessionView {
  switch (action.kind) {
    case "event":
      return applyEvent(state, action.event);
    case "connected":
      return state.connected === action.connected
        ? state
        : { ...state, connected: action.connected };
    case "optimistic_user":
      return optimisticUserMessage(state, action.message_id, action.text);
    case "reset":
      return initialSessionView;
    default:
      return state;
  }
}

const TERMINAL_STATES = new Set(["done", "cancelled", "error"]);

interface UseSessionStreamOpts {
  /** Disable opening the EventSource — used by tests + storybook stubs. */
  enabled?: boolean;
  /**
   * EventSource factory injection point — lets tests stub the network
   * without monkey-patching globals. Defaults to ``window.EventSource``.
   */
  eventSourceFactory?: (url: string) => EventSource;
  /**
   * Every parsed event, as it arrives, BEFORE the reducer — the chat panel's
   * action router (act in context) listens here. Replayed events come
   * through too; the listener decides what is new (by `seq`).
   */
  onEvent?: (event: InlineEvent) => void;
  /** Reads the server's turn truth (default ``/status``) — tests stub it. */
  statusFetcher?: (sessionId: string, token: string) => Promise<TurnTruth>;
}

interface UseSessionStreamResult {
  view: InlineSessionView;
  /** Local push for optimistic user bubbles before the server echo lands. */
  pushOptimisticUser: (message_id: string, text: string) => void;
  /** Force a reset — used after a manual reconnect or session swap. */
  reset: () => void;
}

export function useSessionStream(
  sessionId: string | undefined,
  token: string | undefined,
  opts: UseSessionStreamOpts = {},
): UseSessionStreamResult {
  const [view, dispatch] = useReducer(reducer, initialSessionView);
  // Mirror last_seq into a ref so reconnect can read the latest value
  // without re-running the effect on every event.
  const lastSeqRef = useRef(0);
  lastSeqRef.current = view.last_seq;

  const stateRef = useRef(view.state);
  stateRef.current = view.state;

  const { enabled = true, eventSourceFactory } = opts;
  // Read through a ref: a new callback identity must not reopen the stream.
  const onEventRef = useRef(opts.onEvent);
  const fetcherRef = useRef(opts.statusFetcher ?? fetchSessionStatus);
  useEffect(() => {
    onEventRef.current = opts.onEvent;
    fetcherRef.current = opts.statusFetcher ?? fetchSessionStatus;
  });
  // When the stream last said anything, and a nonce that reopens it.
  const heardAtRef = useRef(0); // set when a turn opens, and by every event
  const [reopen, setReopen] = useState(0);

  // RECONCILE an open turn against the server (see the header).
  const turnOpen = !!view.turn_open;
  useEffect(() => {
    if (!enabled || !sessionId || !token || !turnOpen) return undefined;
    let alive = true;
    let reopened = false;
    heardAtRef.current = Date.now(); // a turn just opened: its silence starts now
    const end = (reason: "agent_gone" | "turn_over") => {
      const event = turnOverEvent(sessionId, reason);
      onEventRef.current?.(event);
      dispatch({ kind: "event", event });
    };
    const check = async () => {
      if (Date.now() - heardAtRef.current < RECONCILE_MS) return;
      let truth: TurnTruth;
      try {
        truth = await fetcherRef.current(sessionId, token);
      } catch {
        return; // okuro unreachable right now: ask again next time
      }
      if (!alive) return;
      if (truth.live === false) end("agent_gone");
      else if (truth.live === true && truth.turn_open === false) {
        if (reopened) end("turn_over");
        else {
          reopened = true;
          heardAtRef.current = Date.now();
          setReopen((n) => n + 1);
        }
      }
    };
    const id = setInterval(() => void check(), RECONCILE_MS / 2);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, [enabled, sessionId, token, turnOpen]);

  useEffect(() => {
    if (!enabled) return;
    if (!sessionId || !token) return;

    let es: EventSource | null = null;
    let cancelled = false;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let backoffMs = 500;

    const open = () => {
      if (cancelled) return;
      const since = lastSeqRef.current;
      const qs = new URLSearchParams({
        since_seq: String(since),
        t: token,
      });
      const url = `/api/sessions/${encodeURIComponent(sessionId)}/events?${qs.toString()}`;
      const factory =
        eventSourceFactory ?? ((u: string) => new EventSource(u));
      es = factory(url);

      es.onopen = () => {
        if (cancelled) return;
        backoffMs = 500;
        dispatch({ kind: "connected", connected: true });
      };

      const onMessage = (raw: MessageEvent) => {
        if (cancelled) return;
        if (typeof raw.data !== "string" || !raw.data) return;
        let parsed: unknown;
        try {
          parsed = JSON.parse(raw.data);
        } catch {
          // Heartbeats are comments and never reach onmessage; any
          // unparseable payload is a server bug — drop quietly.
          return;
        }
        if (!parsed || typeof parsed !== "object") return;
        const candidate = parsed as { type?: unknown };
        if (typeof candidate.type !== "string") return;
        heardAtRef.current = Date.now();
        onEventRef.current?.(parsed as InlineEvent);
        dispatch({ kind: "event", event: parsed as InlineEvent });
      };

      // The backend uses ``event: <type>`` for every frame (e.g.
      // ``event: okuro``, ``event: end``, ``event: status``). We
      // listen to the generic ``message`` channel for everything that
      // carries a JSON payload, plus the explicit ``end`` channel for
      // the close marker so we know to stop reconnecting.
      es.onmessage = onMessage;
      // Backend session_sse formats frames as `event: <evt.type>` —
      // listen to every contract event type explicitly so they don't
      // fall through into 'message'.
      for (const t of [
        "okuro",
        "status",
        "message_start",
        "token",
        "message_stop",
        "user_echo",
        "tool_call_start",
        "tool_approval_required",
        "tool_approval_resolved",
        "tool_call_done",
        "usage",
        "error",
        "ui_stream",
        "ui_point",
        "ui_walk",
        "ui_guide",
        "tool_input_delta",
      ]) {
        es.addEventListener(t, onMessage as EventListener);
      }
      es.addEventListener("end", () => {
        // Server closed cleanly — terminal status already applied.
        cancelled = true;
        es?.close();
        dispatch({ kind: "connected", connected: false });
      });

      es.onerror = () => {
        if (cancelled) return;
        dispatch({ kind: "connected", connected: false });
        // EventSource keeps trying on its own, but the backend's
        // replay-from-zero on a fresh connection will re-emit history
        // (already deduped by seq in the reducer). Close + manually
        // reopen with ``since_seq`` set so the replay window is small.
        es?.close();
        es = null;
        if (TERMINAL_STATES.has(stateRef.current)) {
          cancelled = true;
          return;
        }
        // Exponential backoff capped at 8s.
        reconnectTimer = setTimeout(() => {
          backoffMs = Math.min(backoffMs * 2, 8_000);
          open();
        }, backoffMs);
      };
    };

    open();

    return () => {
      cancelled = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      es?.close();
      es = null;
      dispatch({ kind: "connected", connected: false });
    };
    // eventSourceFactory is intentionally read once per (id,token) pair
    // — re-opening on factory identity churn would thrash the connection.
    // `reopen` is the reconcile's: the stream missed a turn's end.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId, token, enabled, reopen]);

  return {
    view,
    pushOptimisticUser: (message_id, text) =>
      dispatch({ kind: "optimistic_user", message_id, text }),
    reset: () => dispatch({ kind: "reset" }),
  };
}
