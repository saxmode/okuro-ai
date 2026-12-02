// SPDX-License-Identifier: Apache-2.0
/**
 * THE NOTE THE CHAT IS WRITING, AS IT WRITES IT (owner ruling 4, act in
 * context). The chat streams markdown with `ui_stream(note:…)`; the panel's
 * action router folds it into `useLiveStream("note")`; this card shows it over
 * the editor. When `note_create` / `note_update` returns, the router marks the
 * stream SAVED and opens the stored note — the card then steps aside for the
 * real editor, which loads what was saved. Nothing here writes anything.
 */
import { useEffect, useRef } from "react";
import { Loader2 } from "lucide-react";
import { MarkdownContent } from "@/components/ui/markdown-content";
import { clearLiveStream, useLiveStream } from "@/shell/chat/live-stream";

/** How long the saved card lingers once its note is open, so the swap reads. */
const SAVED_LINGER_MS = 900;

export function LiveDraft({ activeId }: { activeId: string | null }) {
  const live = useLiveStream("note");
  // THE PAGE FOLLOWS THE WRITER: while the chat writes, the newest line stays
  // in view — and okuro, which writes beside it (co-presence), stays with it.
  // Measured live: a six-paragraph draft wrote 1.5k px below the window, and
  // the scroller was the shell's pane, not this card (the card is as tall as
  // the notes list beside it) — so a marker right after the text is brought
  // into view through every scrolling ancestor, "nearest" (no jump while it
  // is already visible).
  // The markdown lays out after this component's own commit (measured: an
  // effect on the text scrolled to where the text WAS), so it follows the
  // prose's DOM as it changes.
  const proseRef = useRef<HTMLDivElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const streaming = live?.status === "streaming";
  useEffect(() => {
    const prose = proseRef.current;
    const end = endRef.current;
    if (!streaming || !prose || !end) return undefined;
    const follow = () => end.scrollIntoView({ block: "nearest" });
    follow();
    const watch = new MutationObserver(follow);
    watch.observe(prose, { childList: true, subtree: true, characterData: true });
    return () => watch.disconnect();
  }, [streaming]);

  const savedAndOpen = live?.status === "saved" && !!live.savedId && live.savedId === activeId;
  useEffect(() => {
    if (!savedAndOpen) return undefined;
    const t = window.setTimeout(() => clearLiveStream("note"), SAVED_LINGER_MS);
    return () => window.clearTimeout(t);
  }, [savedAndOpen]);

  if (!live) return null;
  // An UPDATE stream belongs over the note it updates, nowhere else.
  if (live.id !== "new" && live.status !== "saved" && live.id !== activeId) return null;
  // A save with nothing streamed (the chat called note_create directly) needs
  // no draft — the router already opens the stored note.
  if (live.status === "saved" && !live.text) return null;

  const label =
    live.status === "streaming"
      ? "okuro is writing this note…"
      : live.status === "ended"
        ? "Written — saving…"
        : "Saved";

  return (
    <div
      className="absolute inset-0 z-10 flex min-h-0 flex-col bg-surface"
      role="status"
      aria-live="polite"
      data-testid="note-live-draft"
      data-status={live.status}
    >
      <div className="flex items-center gap-2 border-b border-border px-4 py-1.5 text-3xs text-tertiary">
        {live.status !== "saved" ? <Loader2 className="h-3 w-3 animate-spin" aria-hidden /> : null}
        <span>{label}</span>
      </div>
      <div ref={proseRef} className="note-prose min-h-0 flex-1 overflow-y-auto p-4">
        <MarkdownContent variant="viewer">{live.text || "…"}</MarkdownContent>
        <div ref={endRef} aria-hidden data-testid="note-live-draft-end" />
      </div>
    </div>
  );
}
