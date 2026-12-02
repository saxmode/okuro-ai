// <!-- AGENT_HEADER
// role: code
// purpose: THE NOTES EDITOR'S FORMATTING, AS DOCK ITEMS (component.dock, plan e4390f7c
//   §2.7 "Notes editor · text selection": the formatting commands, flown to the
//   selection; owner K1A D3). No bar of its own any more: with a text selection the
//   page's one Dock flies to it (above the words) holding these. One line of five
//   icons — the two most used (Bold, Italic) act at once; Heading, List and More open
//   their commands in the line and close on the answer; More holds Link, which opens
//   an address field in the line. Five fit the phone's 356 px leaf without a swipe
//   (six did not: round 2, D2). The editor owns the mapping to Milkdown
//   commands (wysiwyg-editor.tsx runCmd); this file only names and groups them.
//   Commands that only insert at a caret (Divider, an empty [[ ]]) left with the old
//   bar: with a selection they would replace the selected text; Crepe's / menu keeps
//   the divider, and Wikilink wraps the selection.
// index: ToolbarCmd | formatDockItems
// AGENT_HEADER_END -->
import {
  Baseline,
  Bold,
  Braces,
  Brackets,
  Code,
  Heading,
  Heading1,
  Heading2,
  Heading3,
  Italic,
  Link as LinkIcon,
  List,
  ListOrdered,
  Quote,
  Redo2,
  Strikethrough,
  Undo2,
  type LucideIcon,
} from "lucide-react";

import type { DockItem, DockLevel } from "@/components/ui/dock";

/** The formatting commands the Dock can send. The editor maps each to Milkdown. */
export type ToolbarCmd =
  | "bold"
  | "italic"
  | "strike"
  | "code"
  | "h1"
  | "h2"
  | "h3"
  | "bullet"
  | "ordered"
  | "quote"
  | "codeblock"
  | "link"
  | "wikilink"
  | "undo"
  | "redo";

interface FormatOpts {
  /** run one command on the editor's selection; `arg` = the link's address */
  run(cmd: ToolbarCmd, arg?: string): void;
  /** the Link field's words, kept by the page while the field is open */
  link: string;
  setLink(v: string): void;
  /** the co-presence group these controls belong to */
  member?: string;
}

/** The selection's functions, left → right (no primary: the text is edited in place). */
export function formatDockItems({ run, link, setLink, member }: FormatOpts): DockItem[] {
  const cmd = (id: ToolbarCmd, icon: LucideIcon, label: string): DockItem => ({
    id: `fmt:${id}`, icon, label, member, closeOnAnswer: true, onSelect: () => run(id),
  });
  const tool = (id: string, icon: LucideIcon, label: string, items: DockItem[]): DockItem => ({
    id: `fmt:${id}`, icon, label, member, open: () => ({ kind: "items", items }),
  });
  // Link: an address field in the line (inside More, drilled as "fmt:link"; ✓ or Enter links)
  const linkLevel = (): DockLevel => ({
    kind: "search", value: link, placeholder: "https://…", label: "Link address", onChange: setLink,
    onSubmit: (v) => { const href = v.trim(); if (href) run("link", href); },
  });
  const linkItem: DockItem = {
    id: "fmt:link", icon: LinkIcon, label: "Link — the selection links to an address", member,
    onSelect: () => setLink(""), open: linkLevel,
  };
  const moreItems: DockItem[] = [
    linkItem,
    cmd("strike", Strikethrough, "Strikethrough"),
    cmd("code", Code, "Inline code"),
    cmd("wikilink", Brackets, "Wikilink — [[ the selection ]]"),
    cmd("undo", Undo2, "Undo (Ctrl+Z)"),
    cmd("redo", Redo2, "Redo (Ctrl+Shift+Z)"),
  ];
  return [
    cmd("bold", Bold, "Bold (Ctrl+B)"),
    cmd("italic", Italic, "Italic (Ctrl+I)"),
    tool("heading", Heading, "Heading — 1, 2 or 3", [
      cmd("h1", Heading1, "Heading 1"),
      cmd("h2", Heading2, "Heading 2"),
      cmd("h3", Heading3, "Heading 3"),
    ]),
    tool("block", List, "List, quote or code block", [
      cmd("bullet", List, "Bullet list"),
      cmd("ordered", ListOrdered, "Numbered list"),
      cmd("quote", Quote, "Quote"),
      cmd("codeblock", Braces, "Code block"),
    ]),
    {
      id: "fmt:more", icon: Baseline, label: "More — link, strikethrough, inline code, wikilink, undo, redo", member,
      // the drilled path "fmt:link" is Link's field; anything else is More's own line
      open: (level) => (level === "fmt:link" ? linkLevel() : { kind: "items", items: moreItems }),
    },
  ];
}
