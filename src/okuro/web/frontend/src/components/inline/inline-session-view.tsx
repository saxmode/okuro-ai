import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ComponentProps,
  type ReactNode,
} from "react";
import { useQuery } from "@tanstack/react-query";
import { X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { toast } from "@/components/ui/toast";
import { useSessionStream } from "@/hooks/use-session-stream";
import { useAutoRead, useReadAloud } from "@/hooks/use-read-aloud";
import { SessionHeader, type SessionHeaderContext } from "@/components/inline/session-header";
import { Transcript } from "@/components/inline/transcript";
import { ConsentDock, askKey } from "@/components/inline/calm-run";
import { SessionDockContext, useSessionDockRegistry } from "@/components/inline/session-dock";
import { Dock, useDockSelection, type DockSelection } from "@/components/ui/dock";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { MessageInput } from "@/components/inline/message-input";
import {
  approveCall,
  cancelSession,
  fetchSessionStatus,
  sendInput,
  SessionApiError,
} from "@/lib/inline-api";
import type { ApprovalDecision, InlineEvent } from "@/types/inline";
import { applyLocalDecisions, withoutCardless, type LocalDecision } from "@/lib/inline-reducer";
import { cn } from "@/lib/utils";

interface InlineSessionViewProps {
  /** Required — drives the SSE URL and POST targets. */
  sessionId: string;
  /** Required — Authorization bearer for SSE query + POST headers. */
  bearer: string;
  /**
   * Optional — if provided, the view renders a "close panel" affordance
   * (separate from the session-Cancel button). Calling onClose hides
   * the panel WITHOUT cancelling the underlying session.
   */
  onClose?: () => void;
  /**
   * Tweak the document.title while this view is mounted. Defaults to
   * true on the full-page route; the slide-over passes false to avoid
   * mutating the host page's title.
   */
  manageDocumentTitle?: boolean;
  className?: string;
  /**
   * The chat side panel's seams (Frame-level host, `shell/chat/`). All four
   * are optional and absent on the chat leaf, the Solve slide-over and the
   * popout, so those three behave exactly as before.
   *
   * `onBeforeSubmit` sees the text first and returns true when it handled it
   * (a slash command) — it is then NOT sent. `inputExtras` adds fields to the
   * `/input` body (the view packet). `header` replaces the session header
   * with the host's own (the panel's calm mark · title · ⋯ · ×), drawn from
   * the session's state; `subheader` renders under the header, above the
   * transcript (the panel's settings row); `notice` renders above the
   * composer.
   */
  onBeforeSubmit?: (text: string) => boolean | Promise<boolean>;
  inputExtras?: () => Record<string, unknown> | undefined;
  header?: (session: SessionHeaderContext) => ReactNode;
  subheader?: ReactNode;
  notice?: ReactNode;
  /** Option A, the calm chat (the side panel, the chat page, Solve): see
   *  Transcript `calm`. The waiting call is asked in a dock above the
   *  composer, on the composer's own reading column. */
  calm?: boolean;
  /** Hands this view's decide handler to a host that answers calls from
   *  elsewhere (co-presence: Allow / Not now on the page); null on unmount. */
  onDecider?: (fn: ((callId: string, decision: "approve" | "deny") => Promise<void>) | null) => void;
  /** Keep the composer usable on an ended session, so the host's commands
   *  (`/mcp reconnect okuro`, `/new`) can still be typed. Plain text is not
   *  sent there; the hint says what to do instead. */
  keepComposer?: boolean;
  /** Every stream event as it arrives (the panel's action router). */
  onEvent?: (event: InlineEvent) => void;
  /** Give the composer focus on mount when focus is free
   *  (`lib/composer-focus.ts`) — never taken from a field elsewhere. */
  focusComposerOnMount?: boolean;
  /** The composer's suggestion menu (the panel's slash commands) —
   *  `MessageInput.suggest`; absent on hosts without commands. */
  composerSuggest?: ComponentProps<typeof MessageInput>["suggest"];
  composerSuggestFooter?: string;
  /** The host's co-presence registration for the message box (`MessageInput.coRef`). */
  coComposerRef?: ComponentProps<typeof MessageInput>["coRef"];
}


/**
 * Presentational inline-session shell. Hosts the SSE consumer, transcript,
 * and composer. Identical behaviour across its three hosts — the chat leaf
 * inside the shell, the Solve slide-over, and the full-page ``/inline/:id``
 * popout.
 *
 * TOOLS LIVE IN THE TRANSCRIPT NOW. Tool calls used to render as a pill in the
 * transcript that opened a side ``ToolCardStack`` drawer; every tool card —
 * args, result, and the approve/deny/edit controls — is rendered INLINE in the
 * transcript flow instead (``transcript.tsx`` → ``ToolCallCard``). That removed
 * the fixed side column that starved the transcript to a sliver in the narrow
 * chat leaf (measured 134px), and it means a pending approval is right where
 * the eye already is, never off-canvas behind a closed drawer.
 *
 * Accepts the bearer directly via props — no URL/postMessage reading.
 * The thin route wrapper handles bearer sourcing (legacy share links).
 */
export function InlineSessionView({
  sessionId,
  bearer,
  onClose,
  manageDocumentTitle = false,
  className,
  onBeforeSubmit,
  inputExtras,
  header,
  subheader,
  notice,
  calm = false,
  onDecider,
  keepComposer = false,
  onEvent,
  focusComposerOnMount = true,
  composerSuggest,
  composerSuggestFooter,
  coComposerRef,
}: InlineSessionViewProps) {
  const [sendBusy, setSendBusy] = useState(false);
  const [cancelBusy, setCancelBusy] = useState(false);
  const [inputHint, setInputHint] = useState<string | undefined>();

  const { view: rawView, pushOptimisticUser } = useSessionStream(sessionId, bearer, { onEvent });
  // OPTIMISTIC APPROVAL: the user's decisions, by call id, laid over the
  // stream until the server's `tool_approval_resolved` agrees.
  const [decisions, setDecisions] = useState<Record<string, LocalDecision>>({});
  const view = useMemo(
    () => applyLocalDecisions(withoutCardless(rawView), decisions),
    [rawView, decisions],
  );
  // The calm chat asks one question at a time, docked above the composer.
  const asking = useMemo(
    () => (calm ? view.tool_cards.find((c) => c.state === "pending-approval") : undefined),
    [calm, view.tool_cards],
  );

  // Voice out. The hook owns the single audio element for this conversation;
  // the toggle is remembered per conversation in the browser.
  const readAloud = useReadAloud();
  const [autoRead, setAutoRead] = useAutoRead(sessionId);
  // Assistant messages this view has already decided about.
  const handledRef = useRef(new Set<string>());
  // AUTO-READ IS ARMED BY A SEND, NOT BY TIME. The obvious rule — "mark
  // whatever is on screen at mount as handled, read the rest" — is wrong, and
  // wrong in the loudest possible way: at mount the transcript is EMPTY,
  // because the stored conversation arrives afterwards as an SSE replay. Every
  // replayed message therefore looks new, and opening an old conversation with
  // the toggle on read its last answer out loud. Measured in a browser on
  // 2026-09-23: one 43-second synth request fired on a page load nobody asked
  // anything on. Arming on the user's own send needs no clock, no grace period
  // and no guess about when a replay is "done" — a replay can never arm it.
  const armedRef = useRef(false);
  // Read by the submit handler (declared before `terminal` is derived).
  const terminalRef = useRef(false);

  useEffect(() => {
    // Leaving a conversation is not a reason to keep talking about it, and the
    // next one has to earn its own arming. The chat page remounts per
    // conversation; the slide-over does not have to.
    handledRef.current = new Set<string>();
    armedRef.current = false;
    readAloud.stop();
    // Only on a change of conversation.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId]);

  const finishedAssistant = useMemo(
    () =>
      view.messages.filter(
        (m) => m.role === "assistant" && !m.streaming && m.text.trim(),
      ),
    [view.messages],
  );

  useEffect(() => {
    const handled = handledRef.current;
    const fresh = finishedAssistant.filter((m) => !handled.has(m.message_id));
    for (const m of fresh) handled.add(m.message_id);
    // Marked either way: switching the toggle on mid-conversation means "read
    // what comes next", never "catch me up".
    if (!autoRead || !armedRef.current || fresh.length === 0) return;
    // The newest wins. A tool-using turn emits several assistant messages and
    // the last one is the answer; letting it supersede the earlier fragments is
    // better than reading a fragment to the end.
    const last = fresh[fresh.length - 1];
    if (last) void readAloud.speak(last.message_id, last.text);
  }, [finishedAssistant, autoRead, readAloud]);

  const { data: status } = useQuery({
    queryKey: ["inline-session-status", sessionId, bearer],
    queryFn: () => fetchSessionStatus(sessionId, bearer),
    enabled: Boolean(sessionId && bearer),
    staleTime: 30_000,
    retry: 1,
  });

  useEffect(() => {
    if (!manageDocumentTitle) return;
    const title = status?.todo_title
      ? `${status.todo_title} · okuro`
      : `Session ${sessionId.slice(0, 8)} · okuro`;
    document.title = title;
  }, [manageDocumentTitle, sessionId, status?.todo_title]);

  const handleSubmit = useCallback(
    async (text: string) => {
      if (onBeforeSubmit && (await onBeforeSubmit(text))) return;
      if (terminalRef.current) {
        setInputHint("This session has ended. Type /mcp reconnect okuro to resume it, or /new for a fresh one.");
        return;
      }
      // A new turn supersedes the last answer — nobody wants to be read the
      // previous reply while the next one is being written. It also ARMS
      // auto-read: the reply to this is a reply the user asked for.
      readAloud.stop();
      armedRef.current = true;
      setSendBusy(true);
      setInputHint(undefined);
      const msgId = `local-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
      pushOptimisticUser(msgId, text);
      try {
        // `client_id` comes back on the user_echo, so the echo adopts the
        // bubble just drawn instead of drawing the message a second time.
        await sendInput(sessionId, bearer, text, undefined, {
          ...(inputExtras ? inputExtras() : {}),
          client_id: msgId,
        });
      } catch (e) {
        if (e instanceof SessionApiError) {
          setInputHint(`${e.message} (${e.status})`);
        } else {
          setInputHint(e instanceof Error ? e.message : String(e));
        }
        toast.error("Send failed", {
          description:
            e instanceof Error ? e.message : "unknown error sending input",
        });
        throw e;
      } finally {
        setSendBusy(false);
      }
    },
    [sessionId, bearer, pushOptimisticUser, readAloud, onBeforeSubmit, inputExtras],
  );

  // Calls whose decision is on its way or landed. A ref, not state: a double
  // click or a key repeat arrives before React re-renders the card away, and
  // must find the first decision already recorded.
  const decidedRef = useRef(new Set<string>());
  const handleDecide = useCallback(
    async (
      call_id: string,
      decision: ApprovalDecision,
      edited_args?: Record<string, unknown>,
    ) => {
      if (decidedRef.current.has(call_id)) return; // the first decision wins
      decidedRef.current.add(call_id);
      // The card goes NOW — the request only confirms it.
      setDecisions((d) => ({ ...d, [call_id]: { decision, args: edited_args } }));
      try {
        // A call decided before (another tab, a replayed card) answers 200
        // `{already}` — the server's word on it arrives as an event.
        await approveCall(sessionId, bearer, call_id, decision, edited_args);
      } catch (e) {
        // ROLLBACK: the decision did not reach okuro (network, 5xx, a token
        // that no longer holds). The card comes back, saying why.
        decidedRef.current.delete(call_id);
        const reason = e instanceof Error ? e.message : "unknown error";
        setDecisions((d) => ({ ...d, [call_id]: { decision, error: `Not sent — ${reason}. Try again.` } }));
        toast.error("Your decision did not reach okuro", { description: reason });
      }
    },
    [sessionId, bearer],
  );
  useEffect(() => {
    if (!onDecider) return undefined;
    onDecider((callId, decision) => handleDecide(callId, decision));
    return () => onDecider(null);
  }, [onDecider, handleDecide]);

  const handleCancel = useCallback(async () => {
    setCancelBusy(true);
    try {
      await cancelSession(sessionId, bearer);
      toast("Cancel requested");
    } catch (e) {
      toast.error("Cancel failed", {
        description: e instanceof Error ? e.message : "unknown error",
      });
    } finally {
      setCancelBusy(false);
    }
  }, [sessionId, bearer]);

  const terminal = useMemo(
    () =>
      view.state === "done" ||
      view.state === "cancelled" ||
      view.state === "error",
    [view.state],
  );
  useEffect(() => {
    terminalRef.current = terminal;
  }, [terminal]);

  // ======== THE DOCK (element mode, owner 2026-11-27): the session's one instrument ========
  // An answer, a Made result and the call waiting on the person carry no buttons of their own: a
  // click on an answer or a result picks it and the bar comes to it with its functions; a call that
  // waits brings the bar to its sentence by itself (its answers: Allow · Not now · Details · Change
  // the arguments). Each element offers its own line (session-dock.ts); the view owns the bar.
  const rootRef = useRef<HTMLDivElement | null>(null);
  const scrollerRef = useRef<HTMLDivElement | null>(null);
  const sel = useDockSelection(rootRef, scrollerRef);
  const askingKey = asking ? askKey(asking.call_id) : null;
  const { registry, lineOf } = useSessionDockRegistry([sel.selected?.key, askingKey]);
  const [askEl, setAskEl] = useState<HTMLElement | null>(null);
  useLayoutEffect(() => {
    const el = asking
      ? rootRef.current?.querySelector<HTMLElement>(`[data-dock-ask="${CSS.escape(asking.call_id)}"]`) ?? null
      : null;
    if (el !== askEl) setAskEl(el);
  });
  const picked = sel.selected ? lineOf(sel.selected.key) : [];
  const askLine = askingKey ? lineOf(askingKey) : [];
  const dockSelection: DockSelection | null = sel.selected && picked.length
    ? { key: sel.selected.key, element: sel.selected.element, items: picked, onClear: (how) => sel.clear(how) }
    // the question sits right above the composer: the bar asks from above it, never over the box
    : askingKey && askEl && askLine.length
      ? { key: askingKey, element: askEl, items: askLine, onClear: () => undefined, prefer: "above" }
      : null;
  const { ref: coMessage } = useCopresenceTarget("ui:chat.message-actions", "Answer functions");
  const { ref: coMade } = useCopresenceTarget("ui:chat.made-actions", "Result functions");
  const { ref: coConsent } = useCopresenceTarget("ui:chat.consent", "Allow or not now");
  const on = dockSelection?.key.split(":")[0] ?? null;
  const dockRoot = useCallback((el: HTMLElement | null) => {
    const off = on === "msg" ? coMessage(el) : on === "made" || on === "setup" ? coMade(el) : on === "ask" ? coConsent(el) : undefined;
    return () => { if (typeof off === "function") off(); };
  }, [on, coMessage, coMade, coConsent]);

  return (
    // `@container/session` is kept so the transcript and its inline cards can
    // key any responsive layout to THIS box (chat leaf ~500px, Solve slide-over,
    // full-page popout) rather than to the window — the shell's R3 rule.
    <SessionDockContext.Provider value={registry}>
    <div
      ref={rootRef}
      className={cn("@container/session relative flex h-full min-h-0 flex-col bg-surface text-fg", className)}
      data-testid="inline-session-view"
    >
      <div className="flex items-stretch">
        <div className="flex-1 min-w-0">
          {header ? (
            header({ sessionId, status, view, onCancel: handleCancel, cancelling: cancelBusy })
          ) : (
            <SessionHeader
              sessionId={sessionId}
              status={status}
              view={view}
              onCancel={handleCancel}
              cancelling={cancelBusy}
            />
          )}
        </div>
        {onClose ? (
          <div className="flex items-center border-b border-border-subtle bg-surface/95 pr-3 backdrop-blur">
            <Button
              size="icon-xs"
              variant="ghost"
              onClick={onClose}
              aria-label="Close panel"
              data-testid="inline-close-panel"
              title="Close panel (session keeps running)"
            >
              <X className="h-3.5 w-3.5" aria-hidden />
            </Button>
          </div>
        ) : null}
      </div>
      {subheader}
      <main className="relative flex min-h-0 flex-1 overflow-hidden">
        <Transcript
          view={view}
          onDecide={handleDecide}
          onSpeak={readAloud.speak}
          speakingId={readAloud.speakingId}
          pendingId={readAloud.pendingId}
          calm={calm}
          scrollerRef={scrollerRef}
        />
      </main>
      {notice}
      {calm && asking ? (
        // The composer's own geometry (`message-input.tsx`: 12px gutter, a
        // centred 68ch column), so on the wide chat page the question sits
        // right above the box it is answered in, not across the full width.
        <div className="px-3">
          <div className="mx-auto max-w-[68ch]">
            <ConsentDock key={asking.call_id} card={asking} onDecide={handleDecide} />
          </div>
        </div>
      ) : null}
      <MessageInput
        onSubmit={handleSubmit}
        disabled={terminal && !keepComposer}
        busy={sendBusy}
        hint={
          terminal
            ? `Session ${view.state}${view.state_detail ? ` — ${view.state_detail}` : ""}`
            : calm && asking
              ? "okuro is waiting for your answer"
              : inputHint
        }
        autoRead={autoRead}
        onAutoReadChange={setAutoRead}
        voiceUnavailable={readAloud.unavailable}
        focusOnMount={focusComposerOnMount}
        suggest={composerSuggest}
        suggestFooter={composerSuggestFooter}
        coRef={coComposerRef}
      />
      {/* THE DOCK — at home it is the session's quiet bar; at an element it holds that element's line */}
      <Dock id="chat" label="Chat tools" containerRef={rootRef} groups={[]} selection={dockSelection} rootRef={dockRoot} />
    </div>
    </SessionDockContext.Provider>
  );
}
