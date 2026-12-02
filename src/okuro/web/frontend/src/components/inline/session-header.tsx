import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { roleOf } from "@/lib/status-vocabulary";
import { chatApi } from "@/lib/chat-api";
import { modelWords } from "@/shell/chat/models";
import { Square, AlertCircle, Loader2, CircleDot } from "lucide-react";
import { Button } from "@/components/ui/button";
import { StatusBadge } from "@/components/ui/status-badge";
import { TONE_DOT } from "@/lib/color-class";
import { cn } from "@/lib/utils";
import type {
  InlineSessionView,
  SessionState,
} from "@/types/inline";
import type { SessionStatus } from "@/lib/inline-api";


const STATE_LABEL: Record<SessionState, string> = {
  running: "Running",
  paused: "Paused",
  done: "Done",
  cancelled: "Cancelled",
  error: "Error",
};

/** What a host's own header needs from the session (`InlineSessionView`
 *  `header`): the calm side panel draws mark · title · ⋯ · × from it. */
export interface SessionHeaderContext {
  sessionId: string;
  status?: SessionStatus | null;
  view: InlineSessionView;
  onCancel: () => Promise<void> | void;
  cancelling: boolean;
}

interface SessionHeaderProps {
  sessionId: string;
  status?: SessionStatus | null;
  view: InlineSessionView;
  onCancel: () => Promise<void> | void;
  cancelling?: boolean;
  /**
   * Extra controls at the end of the action group. They wrap WITH the group,
   * so a host control never squeezes the fields — which is what happened when
   * the tool-calls toggle was a sibling cell outside this header.
   */
  actions?: ReactNode;
  /**
   * Show provider · model. A host that renders its own model picker in
   * `actions` (the chat side panel) passes false, so the model is not printed
   * twice in one row.
   */
  showModel?: boolean;
}

/**
 * Sticky header for every inline chat host — ONE ROW.
 *
 * Measured in the side panel (403px) before: the fields wrapped onto two
 * lines and the action group onto a third, 113px of header, and the model
 * picker still ran off the right edge (clipped at "claud"). Now: state ·
 * model · tokens on the left, truncating; stop + the host's actions on the
 * right, never wrapping. Field LABELS appear only from `@3xl/session` (the
 * full chat page); in a narrow box the values speak for themselves.
 * The stop button is a two-stage confirm — first click arms, second fires.
 */
export function SessionHeader({
  sessionId,
  status,
  view,
  onCancel,
  cancelling,
  actions,
  showModel = true,
}: SessionHeaderProps) {
  const [armed, setArmed] = useState(false);
  const state = view.state;
  const terminal = state === "done" || state === "cancelled" || state === "error";
  // THE PANEL'S WORDS (shell/chat/models.ts): "Fast · Claude", not
  // "claude · haiku" — one choice, one name on every surface. The option
  // list is the picker's own (same query, cached); without it the words
  // still say where and what. A local engine is never named (X1).
  const options = useQuery({ queryKey: ["chat-models"], queryFn: chatApi.models, staleTime: 60_000 });
  const words =
    status?.model == null || !status.provider
      ? null
      : modelWords({ provider: status.provider, model: status.model }, options.data?.options ?? []);
  const model = words ? words.line : (status?.model ?? null);

  return (
    <header
      className="sticky top-0 z-20 border-b border-border-subtle bg-surface/95 backdrop-blur"
      data-testid="session-header"
    >
      <div className="mx-auto flex max-w-[1600px] items-center gap-2 px-3 py-1 @3xl/session:gap-6 @3xl/session:px-8 @3xl/session:py-3">
        {/* The state never truncates; the fields do, then the host's picker.
            RUNNING is a live session's resting state, so it is the dot alone
            (named for assistive tech and on hover); every other state — done,
            paused, cancelled, error — is news and says its word. */}
        {state === "running" ? (
          <span className="flex shrink-0 items-center" role="img" aria-label="Running" title="Running">
            <span aria-hidden className={cn("size-1.5 rounded-full", TONE_DOT[roleOf(state)])} />
          </span>
        ) : (
          <StatusBadge
            tone={roleOf(state)}
            label={STATE_LABEL[state]}
            showDot
            className="shrink-0"
          />
        )}
        <div className="flex min-w-0 flex-1 items-center gap-3 overflow-hidden @3xl/session:gap-6">
          <Field
            label="Session"
            value={shortId(sessionId)}
            mono
            className="hidden @3xl/session:flex"
          />
          {/* A local session runs on one of this computer's engines: say
              where, never the engine's name (okuro-ai-abilities X1). */}
          {showModel && model ? (
            <Field label="Model" value={model} truncate className="min-w-0" title={words ? `Model: ${words.title}` : undefined} />
          ) : null}
          {status?.todo_title ? (
            <Field
              label="Todo"
              value={status.todo_title}
              className="min-w-0 max-w-[28ch]"
              truncate
            />
          ) : null}
          <Field
            label="Tokens"
            value={`${compact(view.usage.input_tokens)}↓ ${compact(view.usage.output_tokens)}↑`}
            className="hidden shrink-0 @md/session:flex"
            title={`${view.usage.input_tokens} input / ${view.usage.output_tokens} output tokens`}
          />
        </div>

        <div className="flex min-w-0 items-center gap-1">
          <ConnectionDot connected={view.connected} terminal={terminal} />
          {!terminal && (
            <Button
              variant={armed ? "destructive" : "ghost"}
              size={armed ? "xs" : "icon-xs"}
              onClick={async () => {
                if (!armed) {
                  setArmed(true);
                  setTimeout(() => setArmed(false), 3_000);
                  return;
                }
                await onCancel();
                setArmed(false);
              }}
              disabled={cancelling}
              aria-label={armed ? "Confirm cancel" : "Cancel session"}
              title={armed ? "Click again to stop the session" : "Stop the session"}
              className={armed ? undefined : "text-tertiary"}
            >
              {cancelling ? (
                <Loader2 className="h-3 w-3 animate-spin" aria-hidden />
              ) : (
                <Square className="h-3 w-3" aria-hidden />
              )}
              {armed ? "Confirm cancel" : null}
            </Button>
          )}
          {actions}
        </div>
      </div>
      {view.last_error ? (
        <div className="border-t border-error/30 bg-error/10 px-3 py-1.5 text-xs text-error @3xl/session:px-8">
          <AlertCircle className="-mt-0.5 mr-2 inline-block h-3.5 w-3.5" aria-hidden />
          {view.last_error.code}: {view.last_error.message}
        </div>
      ) : null}
    </header>
  );
}

/**
 * THE CALM HEADER (option A, the side panel): mark · title · ⋯ · ×, ONE ROW
 * on the same 12px gutter and 4px rhythm as the header above. Everything about
 * the machine (model, tools, tokens, stop) lives one tap away in the host's
 * menu; the session's state is the mark's own dot. An error still gets its
 * row — it is news, not machinery.
 */
export function CalmHeader({
  mark,
  title,
  menu,
  close,
  error,
}: {
  mark: ReactNode;
  title: string;
  menu: ReactNode;
  close: ReactNode;
  error?: { code: string; message: string } | null;
}) {
  return (
    <header
      className="sticky top-0 z-20 border-b border-border-subtle bg-surface/95 backdrop-blur"
      data-testid="session-header"
      data-calm=""
    >
      <div className="flex items-center gap-2 px-3 py-1">
        {mark}
        <span className="min-w-0 flex-1 truncate text-xs text-fg-muted" title={title} data-testid="chat-title">
          {title}
        </span>
        <div className="flex shrink-0 items-center gap-1">
          {menu}
          {close}
        </div>
      </div>
      {error ? (
        <div className="border-t border-error/30 bg-error/10 px-3 py-1.5 text-xs text-error" role="alert">
          <AlertCircle className="-mt-0.5 mr-2 inline-block h-3.5 w-3.5" aria-hidden />
          {error.code}: {error.message}
        </div>
      ) : null}
    </header>
  );
}

/** The conversation's title as the chat list derives it: the todo it
 *  resolves, else the words the user first typed — null before either. */
export function sessionTitle(status: SessionStatus | null | undefined, view: InlineSessionView): string | null {
  if (status?.todo_title) return status.todo_title;
  const first = view.messages.find((m) => m.role === "user" && m.text.trim());
  return first ? first.text.trim().split(/\s+/).join(" ") : null;
}

/** 3276 -> "3.3k": a header count, not an invoice (the title has the exact). */
export function compact(n: number): string {
  if (n < 1000) return String(n);
  if (n < 1_000_000) return `${(n / 1000).toFixed(n < 10_000 ? 1 : 0)}k`;
  return `${(n / 1_000_000).toFixed(1)}M`;
}

function Field({
  label,
  value,
  mono,
  className,
  truncate,
  title,
}: {
  label: string;
  value: string;
  mono?: boolean;
  className?: string;
  truncate?: boolean;
  title?: string;
}) {
  return (
    <div className={cn("flex items-baseline gap-1.5 min-w-0", className)} title={title ?? `${label}: ${value}`}>
      <span className="case-label hidden text-3xs tracking-widest text-tertiary @3xl/session:inline">
        {label}
      </span>
      <span
        className={cn(
          "text-xs text-fg",
          mono && "font-mono",
          truncate && "truncate",
        )}
      >
        {value}
      </span>
    </div>
  );
}

/** Shown only while the stream is RECONNECTING — a healthy stream is what
 *  the state badge already says, and a second green dot repeated it. */
function ConnectionDot({
  connected,
  terminal,
}: {
  connected: boolean;
  terminal: boolean;
}) {
  if (terminal || connected) return null;
  return (
    <span
      title={connected ? "Streaming" : "Reconnecting..."}
      aria-label={connected ? "Streaming" : "Reconnecting"}
      className="inline-flex items-center"
    >
      <CircleDot
        className={cn(
          "h-3 w-3",
          connected ? "text-success" : "text-warning animate-pulse",
        )}
        aria-hidden
      />
    </span>
  );
}

function shortId(id: string): string {
  // ULIDs are 26 chars — first 8 is plenty for human identification
  // while staying mono-narrow on the header line.
  return id.length > 10 ? `${id.slice(0, 8)}…` : id;
}
