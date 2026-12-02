import { useCallback, useEffect, useId, useMemo, useRef, useState, type Ref } from "react";
import { Send, Loader2, Mic, MicOff, Volume2, VolumeX } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useDictation } from "@/lib/dictation";
import { shouldTakeFocus } from "@/lib/composer-focus";
import { cn } from "@/lib/utils";
import { usePhoneShell } from "@/shell/phone/usePhoneShell";
import { ComposerMenu, type ComposerSuggestion } from "@/components/inline/composer-menu";

interface MessageInputProps {
  onSubmit: (text: string) => Promise<void> | void;
  /** True while the session is terminal — input is hidden / disabled. */
  disabled?: boolean;
  /** Set while the most-recent submit is in flight. */
  busy?: boolean;
  /** Free-text reason rendered below the input — e.g. session_already_terminal. */
  hint?: string;
  /**
   * Read every finished reply aloud. Omitting ``onAutoReadChange`` hides the
   * toggle entirely — a surface opts out by not passing the handler.
   */
  autoRead?: boolean;
  onAutoReadChange?: (next: boolean) => void;
  /** Why this machine cannot speak, when the server said so. */
  voiceUnavailable?: string | null;
  /**
   * Take focus when this composer mounts — only when focus is FREE (on
   * <body>, or already inside this composer): `lib/composer-focus.ts`.
   */
  focusOnMount?: boolean;
  /**
   * Suggestions for the current text (the chat panel's slash commands), or
   * `null` for none. Absent = no menu at all — a surface whose commands do not
   * work must not offer them.
   */
  suggest?: (text: string) => readonly ComposerSuggestion[] | null;
  /** One line under the suggestions (e.g. how to send a literal `/`). */
  suggestFooter?: string;
  /** A host's co-presence registration for the message box (the chat
   *  panel's `ui:chat.composer`): on the field row, text box and buttons. */
  coRef?: Ref<HTMLDivElement>;
}

/**
 * Bottom-pinned composer. Cmd/Ctrl+Enter submits; bare Enter inserts a
 * newline. ONE LINE until the text needs more, then it grows to `max-h-48`
 * and scrolls.
 *
 * THE TEXTAREA IS THE FIELD. It used to sit borderless inside a bordered box
 * that painted its own accent ring on `focus-within` — while the engine's
 * register ring (`emit.py` `_focus_ring_rule`, 4px on every focusable
 * `textarea:focus-visible`, unlayered so it beats `outline-none`) painted a
 * SECOND, heavier rectangle around the bare textarea inside it. Measured
 * 2026-10-14: a white 4px outline hugging the inner text, inside a white
 * border, inside a 2px 30% ring. Now the textarea wears the field (border,
 * `data-slot="textarea"` for the engine's field hover) and the engine's one
 * ring lands on the edge the user sees. The buttons sit beside it.
 *
 * FOCUS IS NEVER DROPPED BY A SEND. The textarea used to be `disabled` while
 * a send was in flight, and a disabled element loses focus — the caret was
 * gone after every message. It stays editable now; `fire` refuses a second
 * send while one is in flight, and puts the caret back afterwards when focus
 * is free (`lib/composer-focus.ts`).
 *
 * VOICE IN AND OUT SIT IN THE SAME ROW. The mic dictates into the box and
 * nothing more: the transcript lands as text the user reads, edits and sends
 * themselves. Auto-sending what a speech model heard is how a mis-hearing
 * becomes a message — the review step is the feature, not friction.
 *
 * Dictation reuses ``lib/dictation``, the same capture path every other okuro
 * surface uses (raw Web Audio → JS-encoded WAV, because WebKitGTK ships no
 * MediaRecorder muxer). A second capture path here would be a second thing to
 * fix the next time that constraint moves.
 *
 * SUGGESTIONS (`suggest`) open above the field while the host has any for the
 * text: arrows move, Enter or Tab completes, Esc closes until the text
 * changes. Enter on a row the text already equals SENDS it — `/ne` Enter
 * `/new` Enter runs the command without reaching for Cmd+Enter. Focus never
 * leaves the textarea (`aria-activedescendant`).
 */
export function MessageInput({
  onSubmit,
  disabled,
  busy,
  hint,
  autoRead,
  onAutoReadChange,
  voiceUnavailable,
  focusOnMount = false,
  suggest,
  suggestFooter,
  coRef,
}: MessageInputProps) {
  const [text, setText] = useState("");
  const [active, setActive] = useState(0);
  // The text Esc closed the menu on; it reopens when the text changes.
  const [dismissedAt, setDismissedAt] = useState<string | null>(null);
  const menuId = useId();
  const suggestions = useMemo(
    () => (suggest && !disabled && dismissedAt !== text ? suggest(text) : null),
    [suggest, disabled, dismissedAt, text],
  );
  const menuOpen = suggestions !== null;
  const activeIdx = suggestions && suggestions.length ? Math.min(active, suggestions.length - 1) : -1;
  const [voiceHint, setVoiceHint] = useState<string | null>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);
  const hostRef = useRef<HTMLDivElement>(null);
  const phone = usePhoneShell();

  // Auto-resize to the content. The ceiling is the CSS `max-h-48` — max-height
  // clamps an inline height — so no second copy of the number lives here.
  useEffect(() => {
    const ta = taRef.current;
    if (!ta) return;
    ta.style.height = "auto";
    const borders = ta.offsetHeight - ta.clientHeight;
    ta.style.height = `${ta.scrollHeight + borders}px`;
  }, [text]);

  useEffect(() => {
    if (!focusOnMount) return;
    if (shouldTakeFocus("mount", hostRef.current)) taRef.current?.focus({ preventScroll: true });
    // Mount only.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const refocus = useCallback(() => {
    requestAnimationFrame(() => {
      const ta = taRef.current;
      if (ta && !ta.disabled && shouldTakeFocus("send", hostRef.current)) {
        ta.focus({ preventScroll: true });
      }
    });
  }, []);

  const appendTranscript = useCallback((spoken: string) => {
    const said = (spoken ?? "").trim();
    if (!said) return;
    setVoiceHint(null);
    setText((prev) => (prev.trim() ? `${prev.trimEnd()} ${said}` : said));
    // Land the caret after what was just dictated so the next keystroke edits
    // it rather than replacing a selection the user never made.
    requestAnimationFrame(() => {
      const ta = taRef.current;
      if (!ta) return;
      ta.focus();
      const end = ta.value.length;
      try {
        ta.setSelectionRange(end, end);
      } catch {
        /* jsdom and older engines */
      }
    });
  }, []);

  const { recording, toggle } = useDictation(appendTranscript, (m) =>
    setVoiceHint(m),
  );

  const fire = useCallback(async () => {
    const trimmed = text.trim();
    if (!trimmed || disabled || busy) return;
    setText("");
    try {
      await onSubmit(trimmed);
    } catch {
      // Restore so the user can retry — the page surfaces the toast.
      setText(trimmed);
    }
    refocus();
  }, [text, disabled, busy, onSubmit, refocus]);

  const footnote = voiceHint ?? voiceUnavailable ?? hint;

  const complete = useCallback((item: ComposerSuggestion) => {
    setText(item.completion);
    setActive(0);
    requestAnimationFrame(() => {
      const ta = taRef.current;
      if (!ta) return;
      ta.focus({ preventScroll: true });
      const end = item.completion.length;
      try {
        ta.setSelectionRange(end, end);
      } catch {
        /* jsdom */
      }
    });
  }, []);

  /** The menu's keys. True when the key was the menu's. */
  const menuKey = (e: React.KeyboardEvent<HTMLTextAreaElement>): boolean => {
    if (!menuOpen || !suggestions) return false;
    if (e.key === "Escape") {
      setDismissedAt(text);
      return true;
    }
    if (!suggestions.length || e.metaKey || e.ctrlKey || e.altKey) return false;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      const step = e.key === "ArrowDown" ? 1 : -1;
      setActive((activeIdx + step + suggestions.length) % suggestions.length);
      return true;
    }
    if ((e.key === "Enter" && !e.shiftKey) || e.key === "Tab") {
      const item = suggestions[activeIdx];
      if (!item || item.disabled) return e.key === "Tab";
      if (e.key === "Enter" && item.completion.trim() === text.trim()) {
        void fire();
      } else {
        complete(item);
      }
      return true;
    }
    return false;
  };

  return (
    <div
      ref={hostRef}
      data-testid="composer"
      className="@container/composer border-t border-border-subtle bg-surface px-3 py-2 @3xl/composer:px-8 @3xl/composer:py-3"
    >
      <div className="mx-auto max-w-[68ch]">
        {/* ON A PHONE, NARROW (under @md/composer, 448px): the text takes the
            whole first line and the controls sit under it, right-aligned (W4,
            2026-09-28). db96d36bb (2026-10-14) dropped this when the controls
            became icon buttons; beside them the box was 226 of 334px at 390.
            Phone frame only: the desktop side panel is as narrow at its
            default width and keeps the one line it has had since then. */}
        <div
          ref={coRef}
          className={cn("relative flex items-end gap-1", phone && "flex-wrap @md/composer:flex-nowrap")}
        >
          {menuOpen && suggestions ? (
            <ComposerMenu
              id={menuId}
              items={suggestions}
              active={activeIdx}
              onPick={complete}
              onHover={setActive}
              footer={suggestFooter}
            />
          ) : null}
          <textarea
            ref={taRef}
            data-slot="textarea"
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              setActive(0);
            }}
            role={suggest ? "combobox" : undefined}
            aria-expanded={suggest ? menuOpen : undefined}
            aria-controls={menuOpen ? menuId : undefined}
            aria-autocomplete={suggest ? "list" : undefined}
            aria-activedescendant={menuOpen && activeIdx >= 0 ? `${menuId}-${activeIdx}` : undefined}
            onKeyDown={(e) => {
              if (menuKey(e)) {
                e.preventDefault();
                return;
              }
              if (
                e.key === "Enter" &&
                (e.metaKey || e.ctrlKey) &&
                !e.shiftKey &&
                !e.altKey
              ) {
                e.preventDefault();
                void fire();
              }
            }}
            disabled={disabled}
            rows={1}
            placeholder={
              disabled ? "Session is closed — input disabled." : "Message okuro…"
            }
            aria-keyshortcuts="Control+Enter Meta+Enter"
            className={cn(
              "min-w-0 flex-1 resize-none rounded-md border border-input bg-transparent px-3 py-1 text-sm leading-relaxed",
              phone && "min-w-full @md/composer:min-w-0",
              "max-h-48 overflow-y-auto placeholder:text-tertiary disabled:cursor-not-allowed disabled:opacity-50",
            )}
            aria-label="Message input"
          />
          <div className="ml-auto flex items-end gap-1">
          {onAutoReadChange ? (
            <Button
              onClick={() => onAutoReadChange(!autoRead)}
              // NOT disabled with the session. This is a preference about the
              // conversation, not an action on it — a finished thread can still
              // be the place you decide okuro should read replies, and the
              // setting outlives the session that was open when it was made.
              size="icon-sm"
              variant="ghost"
              role="switch"
              aria-checked={!!autoRead}
              aria-label="Read replies aloud"
              title={
                autoRead
                  ? "Replies are read aloud in this conversation"
                  : "Read replies aloud in this conversation"
              }
              data-testid="auto-read-toggle"
              className={autoRead ? "text-accent" : "text-tertiary"}
            >
              {autoRead ? (
                <Volume2 className="h-3.5 w-3.5" aria-hidden />
              ) : (
                <VolumeX className="h-3.5 w-3.5" aria-hidden />
              )}
            </Button>
          ) : null}
          <Button
            onClick={() => void toggle()}
            disabled={disabled || busy}
            size="icon-sm"
            variant="ghost"
            aria-pressed={recording}
            aria-label={recording ? "Stop dictating" : "Dictate a message"}
            title={
              recording
                ? "Stop — the transcript lands in the box for you to check"
                : "Dictate (the text lands in the box, it is not sent)"
            }
            data-testid="chat-mic"
            className={recording ? "text-error" : "text-tertiary"}
          >
            {recording ? (
              <MicOff className="h-3.5 w-3.5 motion-safe:animate-pulse" aria-hidden />
            ) : (
              <Mic className="h-3.5 w-3.5" aria-hidden />
            )}
          </Button>
          <Button
            onClick={fire}
            disabled={!text.trim() || disabled || busy}
            size="icon-sm"
            variant="default"
            aria-label="Send message"
            title="Send (Cmd/Ctrl+Enter)"
            data-testid="composer-send"
          >
            {busy ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
            ) : (
              <Send className="h-3.5 w-3.5" aria-hidden />
            )}
          </Button>
          </div>
        </div>
        {recording && (
          <p className="mt-1 text-3xs text-tertiary" data-testid="chat-mic-hint">
            Listening — press the mic again to stop. The transcript lands in the
            box; nothing is sent until you send it.
          </p>
        )}
        {footnote && (
          <p className="mt-1 text-3xs text-tertiary" data-testid="composer-hint">
            {footnote}
          </p>
        )}
      </div>
    </div>
  );
}
