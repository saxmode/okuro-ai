import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react";
import { Crepe } from "@milkdown/crepe";
import { editorViewCtx } from "@milkdown/kit/core";
import { callCommand, replaceAll } from "@milkdown/kit/utils";
import { NodeSelection, TextSelection } from "@milkdown/kit/prose/state";
import {
  createCodeBlockCommand,
  toggleEmphasisCommand,
  toggleInlineCodeCommand,
  toggleLinkCommand,
  toggleStrongCommand,
  wrapInBlockquoteCommand,
  wrapInBulletListCommand,
  wrapInHeadingCommand,
  wrapInOrderedListCommand,
} from "@milkdown/kit/preset/commonmark";
import { toggleStrikethroughCommand } from "@milkdown/kit/preset/gfm";
import { redoCommand, undoCommand } from "@milkdown/kit/plugin/history";

import "@milkdown/crepe/theme/common/style.css";
import "@milkdown/crepe/theme/nord-dark.css";
// Loaded last so its okuro-token overrides win over the nord-dark theme.
import "./wysiwyg-theme.css";
// the editor's box and the Dock's room at the end of the text
import "./note-toolbar.css";

import type { ToolbarCmd } from "./note-format-toolbar";
import { imageFilesFrom, uploadImageToMarkdown } from "@/lib/note-images";
import { tokenizeApiSrc } from "@/lib/slides-api";

// Reuses the NoteEditor handle shape so the notes page can dictate into
// whichever editor is mounted.
export interface WysiwygEditorHandle {
  insertAtCursor: (text: string) => void;
  focus: () => void;
  /** one formatting command on the selection (the page's Dock sends them); `arg` = a link's address */
  run: (cmd: ToolbarCmd, arg?: string) => void;
  /** the editor's own selection: text chosen (`empty` false) and whether the editor has the focus.
   *  Read from ProseMirror's state, so it holds while the focus is in the Dock's Link field. */
  selection: () => { empty: boolean; focused: boolean } | null;
  /** the selected text's box on screen (the Dock flies to it), or null */
  selectionRect: () => DOMRect | null;
}

interface Props {
  value: string;
  onChange: (value: string) => void;
  /** Owning note id — pasted/dropped images are associated with it. */
  noteId?: string | null;
  placeholder?: string;
  className?: string;
}

/**
 * WYSIWYG markdown surface (Milkdown Crepe). The rendered document IS the
 * editor — markdown stays the source of truth (round-trips to the DB and RAG
 * unchanged), so [[wikilinks]] and ![[drawing:id]] embeds survive as literal
 * text. Lifecycle is imperative (mirrors note-editor.tsx): the instance is
 * created once and external value changes are diffed in without clobbering
 * the caret. Crepe's own selection toolbar is disabled — the formatting is the
 * page's Dock (component.dock): with a text selection it flies to the selection
 * holding note-format-toolbar.tsx's commands, and runs them through `run`.
 */
export const WysiwygEditor = forwardRef<WysiwygEditorHandle, Props>(
  function WysiwygEditor({ value, onChange, noteId, placeholder, className }, ref) {
    const hostRef = useRef<HTMLDivElement | null>(null);
    const crepeRef = useRef<Crepe | null>(null);
    const [ready, setReady] = useState(false);

    const onChangeRef = useRef(onChange);
    onChangeRef.current = onChange;
    const noteIdRef = useRef(noteId);
    noteIdRef.current = noteId;
    // Last markdown we emitted or pushed in — lets the value effect tell an
    // external change apart from an echo of the user's own typing.
    const lastValueRef = useRef(value);
    // WHAT THE EDITOR MADE OF THE LAST VALUE PUSHED IN (create, replaceAll), until the person
    // changes it. Milkdown reports a pushed-in document as markdownUpdated in ITS OWN
    // spelling ("- a" comes back "* a"), so a note opened with no edit was written back
    // re-spelled (measured 2026-11-28: PUT /api/notes/<id> on every open). That echo is the
    // page's own value, not the person's edit: onChange stays silent for it (class A11,
    // __tests__/correctness/editor-no-write-on-open.test.ts). Cleared at the first real
    // edit, so an undo back to the loaded text still reaches the page.
    const pushedRef = useRef<string | null>(null);

    // Run a ProseMirror text insertion at the caret. `back` leaves the caret
    // that many chars from the end of the inserted text (e.g. inside [[ ]]).
    const insertText = (text: string, back = 0) => {
      const crepe = crepeRef.current;
      if (!crepe) return;
      crepe.editor.action((ctx) => {
        const view = ctx.get(editorViewCtx);
        const tr = view.state.tr.insertText(text);
        if (back > 0) {
          const pos = tr.selection.from - back;
          tr.setSelection(TextSelection.create(tr.doc, pos));
        }
        view.dispatch(tr);
        view.focus();
      });
    };

    const call = (key: Parameters<typeof callCommand>[0], payload?: unknown) => {
      const crepe = crepeRef.current;
      if (!crepe) return;
      crepe.editor.action(callCommand(key, payload));
      crepe.editor.action((ctx) => ctx.get(editorViewCtx).focus());
    };

    // Link needs an href — toggleLinkCommand throws without one. The address comes
    // from the Dock's Link field; it wraps the selection, or is inserted as its own
    // linked text when nothing is selected.
    const applyLink = (href: string) => {
      const crepe = crepeRef.current;
      if (!crepe || !href) return;
      crepe.editor.action((ctx) => {
        const view = ctx.get(editorViewCtx);
        const { state } = view;
        if (state.selection.empty) {
          const from = state.selection.from;
          const tr = state.tr.insertText(href, from);
          tr.setSelection(TextSelection.create(tr.doc, from, from + href.length));
          view.dispatch(tr);
        }
      });
      crepe.editor.action(callCommand(toggleLinkCommand.key, { href }));
      crepe.editor.action((ctx) => ctx.get(editorViewCtx).focus());
    };

    // [[ the selection ]] — a wikilink to the words chosen; at a bare caret, [[ ]]
    // with the caret inside (the old bar's insert)
    const wrapWikilink = () => {
      const crepe = crepeRef.current;
      if (!crepe) return;
      crepe.editor.action((ctx) => {
        const view = ctx.get(editorViewCtx);
        const { from, to, empty } = view.state.selection;
        if (empty) { insertText("[[]]", 2); return; }
        const words = view.state.doc.textBetween(from, to, " ");
        const tr = view.state.tr.insertText(`[[${words}]]`, from, to);
        tr.setSelection(TextSelection.create(tr.doc, from + 2, from + 2 + words.length));
        view.dispatch(tr);
        view.focus();
      });
    };

    const runCmd = (cmd: ToolbarCmd, arg?: string) => {
      switch (cmd) {
        case "bold": return call(toggleStrongCommand.key);
        case "italic": return call(toggleEmphasisCommand.key);
        case "strike": return call(toggleStrikethroughCommand.key);
        case "code": return call(toggleInlineCodeCommand.key);
        case "h1": return call(wrapInHeadingCommand.key, 1);
        case "h2": return call(wrapInHeadingCommand.key, 2);
        case "h3": return call(wrapInHeadingCommand.key, 3);
        case "bullet": return call(wrapInBulletListCommand.key);
        case "ordered": return call(wrapInOrderedListCommand.key);
        case "quote": return call(wrapInBlockquoteCommand.key);
        case "codeblock": return call(createCodeBlockCommand.key);
        case "link": return applyLink(arg ?? "");
        case "undo": return call(undoCommand.key);
        case "redo": return call(redoCommand.key);
        case "wikilink": return wrapWikilink();
      }
    };

    // ProseMirror's view, or null before Crepe is ready
    const viewOf = () => {
      const crepe = crepeRef.current;
      if (!crepe) return null;
      try { return crepe.editor.action((ctx) => ctx.get(editorViewCtx)); } catch { return null; }
    };

    useImperativeHandle(ref, () => ({
      insertAtCursor: (text: string) => insertText(text),
      focus: () =>
        crepeRef.current?.editor.action((ctx) => ctx.get(editorViewCtx).focus()),
      run: runCmd,
      selection: () => {
        const view = viewOf();
        if (!view) return null;
        const sel = view.state.selection;
        // a picked image or drawing is a node, not words: it has no formatting
        return { empty: sel.empty || sel instanceof NodeSelection, focused: view.hasFocus() };
      },
      selectionRect: () => {
        const view = viewOf();
        if (!view) return null;
        const { from, to } = view.state.selection;
        try {
          // the words' own box, built from ProseMirror's positions (the live DOM selection
          // is in the Dock's field while Link is open)
          const a = view.domAtPos(from);
          const b = view.domAtPos(to);
          const range = document.createRange();
          range.setStart(a.node, a.offset);
          range.setEnd(b.node, b.offset);
          const r = range.getBoundingClientRect();
          if (r.width || r.height) return r;
        } catch { /* a position between blocks: the caret boxes below */ }
        const s = view.coordsAtPos(from);
        const e = view.coordsAtPos(to);
        return new DOMRect(Math.min(s.left, e.left), s.top, Math.abs(e.left - s.left), e.bottom - s.top);
      },
    }));

    // Mount once. Crepe.create() is async, so guard against unmount-before-ready.
    useEffect(() => {
      if (!hostRef.current) return;
      let disposed = false;
      const crepe = new Crepe({
        root: hostRef.current,
        defaultValue: value,
        features: {
          // Our persistent bar replaces Crepe's floating selection toolbar.
          [Crepe.Feature.Toolbar]: false,
          // Off: the image-block feature wraps images in a resizable widget,
          // rewrites alt to a size ratio, and gives each image its own width —
          // which fights the note-width scribble embeds. Plain commonmark <img>
          // renders consistently and honors our CSS.
          [Crepe.Feature.ImageBlock]: false,
        },
        featureConfigs: {
          [Crepe.Feature.Placeholder]: {
            text: placeholder ?? "Write… use [[Title]] to link notes.",
          },
        },
      });
      crepe.on((listener) => {
        listener.markdownUpdated((_ctx, markdown) => {
          if (pushedRef.current !== null && markdown === pushedRef.current) return;
          pushedRef.current = null;
          lastValueRef.current = markdown;
          onChangeRef.current(markdown);
        });
      });
      crepe.create().then(() => {
        if (disposed) {
          void crepe.destroy();
          return;
        }
        crepeRef.current = crepe;
        pushedRef.current = crepe.getMarkdown();
        setReady(true);
      });
      return () => {
        disposed = true;
        setReady(false);
        crepeRef.current = null;
        void crepe.destroy();
      };
      // Mount once; value/placeholder sync via the effect + refs.
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    // Sync external value (switching notes, dictation via parent) without
    // resetting the caret when the change came from the editor itself.
    useEffect(() => {
      if (!ready) return;
      const crepe = crepeRef.current;
      if (!crepe) return;
      if (value === lastValueRef.current) return;
      if (value === crepe.getMarkdown()) return;
      lastValueRef.current = value;
      crepe.editor.action(replaceAll(value));
      pushedRef.current = crepe.getMarkdown();
    }, [value, ready]);

    // Paste/drop an image → upload → insert ![alt](url). Capture phase so we
    // preempt Crepe's own image handling; markdown stays the source of truth.
    useEffect(() => {
      const host = hostRef.current;
      if (!host || !ready) return;
      const onImages = (dt: DataTransfer | null, ev: Event) => {
        const files = imageFilesFrom(dt);
        if (files.length === 0) return;
        ev.preventDefault();
        ev.stopPropagation();
        files.forEach((file) => {
          void uploadImageToMarkdown(file, noteIdRef.current)
            .then((md) => insertText(`\n${md}\n`))
            .catch(() => {
              /* best-effort — a failed upload just inserts nothing. */
            });
        });
      };
      const onPaste = (e: ClipboardEvent) => onImages(e.clipboardData, e);
      const onDrop = (e: DragEvent) => onImages(e.dataTransfer, e);
      host.addEventListener("paste", onPaste, true);
      host.addEventListener("drop", onDrop, true);
      return () => {
        host.removeEventListener("paste", onPaste, true);
        host.removeEventListener("drop", onDrop, true);
      };
      // insertText is stable (defined in the component body); ready gates mount.
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [ready]);

    // Embedded scribbles/images point at bearer-gated /api/ URLs. An <img> can't
    // send the Authorization header, so ProseMirror renders them broken. Rewrite
    // the *displayed* src to carry ?token= (the node's own src attr — hence the
    // saved markdown — stays clean, so no token leaks into the note body/RAG).
    useEffect(() => {
      const host = hostRef.current;
      if (!host || !ready) return;
      const patch = () => {
        host.querySelectorAll("img").forEach((img) => {
          const raw = img.getAttribute("src") || "";
          if (raw.startsWith("/api/") && !raw.includes("token=")) {
            const t = tokenizeApiSrc(raw);
            if (t && t !== raw) img.setAttribute("src", t);
          }
        });
      };
      patch();
      const obs = new MutationObserver(patch);
      obs.observe(host, { childList: true, subtree: true, attributes: true, attributeFilter: ["src"] });
      return () => obs.disconnect();
    }, [ready]);

    return (
      // `nft-wrap` / `nft-host`: the editor's geometry (note-toolbar.css) — the host fills
      // the wrapper; its text keeps room at the end for the page's Dock
      <div className={`nft-wrap ${className ?? ""}`} style={{ position: "relative", minHeight: 0 }}>
        <div ref={hostRef} className="milkdown-host nft-host overflow-y-auto" />
      </div>
    );
  },
);
