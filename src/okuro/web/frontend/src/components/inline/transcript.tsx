import { useCallback, useEffect, useMemo, useRef, useState, type MutableRefObject } from "react";
import { Copy, Square, Volume2 } from "lucide-react";
import { cn } from "@/lib/utils";
import { dockRow, useDockToast, type DockItem } from "@/components/ui/dock";
import { useSessionDockItems } from "@/components/inline/session-dock";
import { TONE_DOT } from "@/lib/color-class";
import { ToolRun } from "@/components/inline/tool-line";
import { CalmRun } from "@/components/inline/calm-run";
import { WorkingBlob } from "@/components/inline/working-blob";
import { MarkdownContent } from "@/components/ui/markdown-content";
import { buildTranscriptItems } from "@/lib/tool-run";
import { TURN_SILENCE_MS } from "@/lib/turn";
import { parseApiDate } from "@/lib/format";
import type {
  ApprovalDecision,
  InlineSessionView,
  ToolCard,
  TranscriptMessage,
} from "@/types/inline";

interface TranscriptProps {
  view: InlineSessionView;
  /**
   * Approve / deny / edit-args for a tool call. Tool cards render INLINE in the
   * transcript flow now — the drawer is gone — so the transcript owns the
   * decision handler that the cards fire.
   */
  onDecide: (
    call_id: string,
    decision: ApprovalDecision,
    edited_args?: Record<string, unknown>,
  ) => Promise<void>;
  /**
   * Read this message aloud. Omitted = no read-aloud control is rendered,
   * which is how a surface opts out rather than by hiding a disabled button.
   */
  onSpeak?: (messageId: string, text: string) => void;
  /** Message id currently being spoken. */
  speakingId?: string | null;
  /** Message id whose audio is being rendered. */
  pendingId?: string | null;
  /** Option A (side panel): your words muted, tool runs as one footnote,
   *  consent docked above the composer (by the host), no housekeeping. */
  calm?: boolean;
  /** The host's handle on the scroller (its Dock's pick goes home when the person scrolls it). */
  scrollerRef?: MutableRefObject<HTMLDivElement | null>;
}

/**
 * Scrolling transcript column. Each message is keyed by message_id so
 * token deltas append in-place without remounting. Tool calls render as
 * compact RUNS between the messages (`tool-line.tsx`, `lib/tool-run.ts`).
 * Auto-scrolls to bottom whenever new content arrives unless the user has
 * scrolled up (within 80px of the bottom counts as "still anchored").
 */
export function Transcript({
  view,
  onDecide,
  onSpeak,
  speakingId,
  pendingId,
  calm = false,
  scrollerRef,
}: TranscriptProps) {
  const ownScrollRef = useRef<HTMLDivElement | null>(null);
  const scrollRef = scrollerRef ?? ownScrollRef;
  const contentRef = useRef<HTMLDivElement>(null);
  const [autoscroll, setAutoscroll] = useState(true);
  // PINNED TO THE BOTTOM UNTIL THE USER SCROLLS AWAY. A scroll EVENT is not
  // a user decision: layout changes fire them too — the lazy markdown chunk
  // replacing its fallback, a run folding, the browser's own scroll anchoring
  // — and reading "distance > 80px" off those unpinned the transcript with
  // nobody touching it (measured 2026-10-14: "Jump to latest" showing on a
  // freshly opened panel). So only a GESTURE (wheel up, touch, a key, a
  // scrollbar drag) may unpin, any scroll back near the bottom re-pins, and a
  // ResizeObserver keeps a pinned transcript at the bottom as content grows.
  const pinnedRef = useRef(true);
  const gestureAt = useRef(0);
  const pin = useCallback((next: boolean) => {
    pinnedRef.current = next;
    setAutoscroll(next);
  }, []);
  const gesture = useCallback(() => {
    gestureAt.current = Date.now();
  }, []);

  // Lookup for the cards anchored to each bubble.
  const toolMap = useMemo(() => {
    const m = new Map<string, ToolCard>();
    for (const c of view.tool_cards) m.set(c.call_id, c);
    return m;
  }, [view.tool_cards]);

  // MESSAGES AND RUNS (lib/tool-run.ts): consecutive tool calls that no text
  // interrupts render as ONE run, folded to a line once it is done.
  const items = useMemo(
    () => buildTranscriptItems(view.messages, toolMap),
    [view.messages, toolMap],
  );

  // THE WORKING INDICATOR — shown while a turn is IN FLIGHT and there is no
  // visible assistant text yet, and BETWEEN tool calls. It stops the instant
  // tokens stream (the pulse cursor takes over) or the turn goes terminal.
  // `now` is a clock that moves only when the turn's silence runs out (the
  // timer below): the mount time reads a replayed old turn as long over.
  const [now, setNow] = useState(Date.now);
  const working = useMemo(() => deriveWorking(view, now), [view, now]);
  useEffect(() => {
    const until = working.until;
    if (until === undefined) return undefined;
    const t = setTimeout(() => setNow(Math.max(Date.now(), until)), Math.max(0, until - Date.now()));
    return () => clearTimeout(t);
  }, [working.until]);

  const handleScroll = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
    if (distance < 80) {
      if (!pinnedRef.current) pin(true);
    } else if (pinnedRef.current && Date.now() - gestureAt.current < 800) {
      pin(false);
    }
  }, [pin]);

  useEffect(() => {
    if (!autoscroll) return;
    const el = scrollRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
  }, [view.messages, view.tool_cards, working.show, autoscroll]);

  const hasContent = view.messages.length > 0 || working.show;
  useEffect(() => {
    const el = scrollRef.current;
    const content = contentRef.current;
    if (!el || !content || typeof ResizeObserver === "undefined") return undefined;
    const ro = new ResizeObserver(() => {
      if (pinnedRef.current) el.scrollTop = el.scrollHeight;
    });
    ro.observe(content);
    return () => ro.disconnect();
  }, [hasContent]);

  return (
    <div className="flex flex-1 flex-col overflow-hidden">
      {/* KEYED TO THE SESSION BOX (`@container/session`): a 403px side panel
          gets a 12px gutter, the full chat page its reading margins.
          `transcript-scroll` is a host's hook, not a style: the chat panel's
          stage floats over this scroller and insets its top (chat-panel.css). */}
      <div
        ref={scrollRef}
        onScroll={handleScroll}
        onWheel={(e) => {
          if (e.deltaY < 0) gesture();
        }}
        onTouchMove={gesture}
        onPointerDown={gesture}
        onKeyDown={(e) => {
          if (["ArrowUp", "PageUp", "Home"].includes(e.key)) gesture();
        }}
        data-testid="transcript-scroll"
        className="transcript-scroll flex-1 overflow-y-auto px-3 py-3 [overflow-anchor:none] @3xl/session:px-8 @3xl/session:py-6"
      >
        {!hasContent ? (
          <EmptyHint />
        ) : (
          // THE CHAT'S TYPE, token to token: body text plays the kit's `small`
          // role (size and line), headings play `lead`. Case is reset to
          // none: the kit's body role is the PAGE-COPY voice (uppercase under
          // standard) and a conversation is quoted text — what the user and
          // the agent wrote, in the case they wrote it.
          <div ref={contentRef} className="mx-auto max-w-[68ch] space-y-3 [--type-body-line:var(--type-small-line)] [--type-body-size:var(--type-small-size)] [--type-body-transform:none] [--type-subtitle-size:var(--type-lead-size)] [--type-title-size:var(--type-lead-size)]">
            {items.map((item) =>
              item.kind === "run" ? (
                calm ? (
                  <CalmRun key={`run-${item.id}`} cards={item.cards} onDecide={onDecide} />
                ) : (
                  <ToolRun key={`run-${item.id}`} cards={item.cards} onDecide={onDecide} />
                )
              ) : (
                <Message
                  key={item.message.message_id}
                  message={item.message}
                  calm={calm}
                  onSpeak={onSpeak}
                  speaking={speakingId === item.message.message_id}
                  pending={pendingId === item.message.message_id}
                />
              ),
            )}
            {working.show && !(calm && working.waiting) ? (
              <WorkingRow loadingModel={working.loadingModel} waiting={working.waiting} />
            ) : null}
          </div>
        )}
      </div>
      {!autoscroll && (
        <button
          type="button"
          onClick={() => {
            pin(true);
            const el = scrollRef.current;
            if (el) el.scrollTop = el.scrollHeight;
          }}
          className={cn(
            "absolute bottom-3 left-1/2 -translate-x-1/2",
            "case-label rounded-full border border-border bg-surface-elevated px-3 py-1 text-3xs tracking-wider",
            "text-tertiary hover:text-fg transition-colors",
          )}
        >
          Jump to latest
        </button>
      )}
    </div>
  );
}

/**
 * Decide whether — and how — to show the working indicator.
 *
 * Turn IN FLIGHT with nothing visible yet is one of:
 *   1. the last message is the user's (the assistant has not started);
 *   2. the last message is an assistant bubble still streaming but empty
 *      (message_start fired, no token yet — the "thinking" gap);
 *   3. a tool call is RUNNING (mid tool step, and the gap between one card's
 *      done and the next message_start).
 * A finished answer with no running tool is IDLE — nothing shows. A pending
 * approval is NOT "working": okuro is waiting for the USER. The row says so
 * ("Waiting for your approval", no blob) and wins over every working reason —
 * measured 2026-10-14: the row read "okuro is working…" under a native Write
 * card that was waiting on the user, because the assistant step that asked
 * was still an open (streaming) message.
 *
 * ``loadingModel`` (set by a ``status: loading`` event during a gateway cold
 * start) rides on top: same blob, different words.
 *
 * BETWEEN TOOL STEPS the row follows THE TURN (lib/turn.ts, reducer behaviour
 * 10), not the messages: a step whose calls are all done, with no next step
 * yet, is the model reading the results — still working until the turn's end
 * marker. A final answer has no calls, so its end shows nothing. A turn whose
 * end never comes stops counting TURN_SILENCE_MS after its latest event
 * (``until``: when to look again), and so does a replayed old one.
 */
function deriveWorking(view: InlineSessionView, now: number): {
  show: boolean;
  loadingModel?: string;
  waiting?: boolean;
  /** When the turn's silence runs out (epoch ms) — the row is read again then. */
  until?: number;
} {
  const terminal =
    view.state === "done" ||
    view.state === "cancelled" ||
    view.state === "error";
  if (terminal) return { show: false };
  if (view.tool_cards.some((c) => c.state === "pending-approval")) {
    return { show: true, waiting: true };
  }

  const loadingModel = view.loading_model ?? undefined;
  const last = view.messages[view.messages.length - 1];
  const runningTool = view.tool_cards.some((c) => c.state === "running");
  const assistantStreamingText =
    last?.role === "assistant" && last.streaming && last.text.trim().length > 0;

  // Tokens are visible → the cursor carries it, not the blob (unless we are
  // explicitly in a model cold-start, which supersedes).
  if (assistantStreamingText && !loadingModel) return { show: false };

  const deadline = view.turn_open && view.turn_at ? parseApiDate(view.turn_at).getTime() + TURN_SILENCE_MS : NaN;
  const turnLive = deadline > now;
  const until = turnLive ? deadline : undefined;
  const stepDone = last?.role === "assistant" && !last.streaming && last.tool_call_ids.length > 0;

  const inFlight =
    !!loadingModel ||
    runningTool ||
    // The user's message with no reply yet means the turn is thinking — UNLESS
    // the turn just errored (a gateway 503, say): then the last bubble is the
    // user's and nothing is coming, so the blob must not spin forever. A new
    // send clears last_error, so the next turn shows the blob again.
    (last?.role === "user" && !view.last_error) ||
    (last?.role === "assistant" && last.streaming) ||
    (turnLive && stepDone);

  return inFlight ? { show: true, loadingModel, until } : { show: false, until };
}

function WorkingRow({ loadingModel, waiting }: { loadingModel?: string; waiting?: boolean }) {
  if (waiting) {
    // Nothing is working — the blob would say otherwise. The approval card
    // above is the thing to act on; this row only names the state.
    return (
      <div
        className="flex items-center gap-2 px-1.5 text-xs text-warning"
        data-testid="chat-working"
        data-waiting="approval"
        aria-live="polite"
      >
        <span aria-hidden className={cn("size-1.5 shrink-0 rounded-full", TONE_DOT.warning)} />
        <span>Waiting for your approval</span>
      </div>
    );
  }
  return (
    <div
      className="flex items-center gap-2 px-1.5 text-xs text-tertiary"
      data-testid="chat-working"
      data-loading={loadingModel ? "model" : undefined}
      aria-live="polite"
    >
      <WorkingBlob size={20} />
      <span>
        {/* Never the engine's name (okuro-ai-abilities X1): the user picked
            "this computer", not a model. */}
        {loadingModel
          ? "Getting this computer ready to answer…"
          : "okuro is working…"}
      </span>
    </div>
  );
}

function EmptyHint() {
  return (
    <div className="flex h-full items-center justify-center text-sm text-tertiary">
      Waiting for the assistant to begin...
    </div>
  );
}

const GUIDE_STATUS: Record<string, string> = {
  done: "done", stopped: "stopped", stuck: "stuck — okuro is looking at it",
};

/** "Guide · Write a new note — done, 3 of 3 steps" from the report's head. */
export function guideLine(text: string): string {
  const attr = (k: string) => new RegExp(`${k}="([^"]*)"`).exec(text)?.[1] ?? "";
  const status = attr("status");
  const [at, of] = attr("step").split("/");
  const where = status === "done" ? `${of} of ${of} steps` : at && of ? `at step ${at} of ${of}` : "";
  return `Guide · ${attr("title") || "okuro's guide"} — ${GUIDE_STATUS[status] ?? status}${where ? `, ${where}` : ""}`;
}

/**
 * ONE MESSAGE. No bubble chrome and no "You" / "Assistant" label above every
 * turn — in a 403px panel the border, the padding and the label cost a fifth
 * of the width and a line of height per message. The user's words sit on the
 * subtle surface; the assistant's are plain markdown on the ground. Both read
 * the type roles the transcript column remaps (body plays `small`).
 */
function Message({
  message,
  onSpeak,
  speaking,
  pending,
  calm = false,
}: {
  message: TranscriptMessage;
  onSpeak?: (messageId: string, text: string) => void;
  speaking?: boolean;
  pending?: boolean;
  calm?: boolean;
}) {
  const isUser = message.role === "user";
  // Only a FINISHED assistant message can be read: speaking a half-streamed
  // reply would render a sentence that is about to change, and the user would
  // hear a different answer than the one on screen.
  const finished = !isUser && !message.streaming && !!message.text.trim();
  const canSpeak = finished && !!onSpeak;
  // ELEMENT MODE (owner 2026-11-27): a finished answer carries no icon of its own — a click picks it
  // and the session's Dock comes to it with Read aloud · Copy (components/inline/session-dock.ts).
  const toast = useDockToast();
  const items: DockItem[] = [];
  if (canSpeak) {
    items.push({
      id: "msg:read", icon: speaking ? Square : Volume2, member: "ui:chat.message-actions",
      label: speaking || pending ? "Stop reading aloud" : "Read aloud", busy: pending, active: speaking,
      onSelect: () => onSpeak?.(message.message_id, message.text),
    });
  }
  if (finished) {
    items.push({
      id: "msg:copy", icon: Copy, label: "Copy the answer", primary: true, member: "ui:chat.message-actions",
      onSelect: () => {
        void navigator.clipboard?.writeText(message.text).then(
          () => toast("Copied the answer"),
          () => toast("The answer could not be copied"),
        );
      },
    });
  }
  const hosted = useSessionDockItems(finished ? `msg:${message.message_id}` : null, items);

  // okuro's report on a guide the user followed (shell/chat/guide.ts): one
  // line of okuro's, never shown as words the user typed.
  if (isUser && message.origin === "guide") {
    return (
      <p className="px-1.5 text-xs text-tertiary" data-testid="transcript-guide" data-message-id={message.message_id}>
        {guideLine(message.text)}
      </p>
    );
  }

  if (isUser) {
    return (
      <article
        className={cn(
          "type-body whitespace-pre-wrap break-words",
          calm
            ? "border-l border-border pl-3 text-tertiary"
            : "rounded-md bg-surface-subtle px-3 py-2 text-fg",
        )}
        data-testid="transcript-user"
        data-message-id={message.message_id}
        aria-label="You"
      >
        {message.text}
      </article>
    );
  }

  return (
    <article
      className="relative px-1.5 text-fg"
      data-testid="transcript-assistant"
      data-message-id={message.message_id}
      data-speaking={speaking ? "" : undefined}
      // a named group, not a button: an answer is markdown (paragraphs, links) a button's name would flatten
      {...(hosted && finished ? dockRow(`msg:${message.message_id}`, { shape: "group", label: "okuro's answer" }) : {})}
    >
      {message.text ? (
        <MarkdownContent
          variant="compact"
          className="break-words [&>*:first-child]:mt-0 [&>*:last-child]:mb-0"
        >
          {message.text}
        </MarkdownContent>
      ) : (
        <span className="text-xs text-tertiary">…</span>
      )}
      {message.streaming && message.text ? (
        <span
          aria-hidden
          className="ml-1 inline-block h-3 w-2 bg-accent align-middle motion-safe:animate-pulse"
        />
      ) : null}
    </article>
  );
}
