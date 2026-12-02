// <!-- AGENT_HEADER
// role: code
// purpose: MarkdownContent — the long-standing door every tool renders
//   markdown through, now an ADAPTER onto okuro's one document engine
//   (components/doc/document-view.tsx). "viewer" = reading density with the
//   contents rail; "compact" = the same rules at chrome density. No second
//   pipeline, no second stylesheet (owner, 2026-11-12: "implemented once and
//   consumed by all the tools").
// index: markdownImages | slugify | MarkdownContent | extractToc | MarkdownToc
// AGENT_HEADER_END -->
import { useMemo } from "react";

import { DocumentView, markdownImages } from "@/components/doc/document-view";

export { markdownImages };

interface MarkdownContentProps {
  children: string;
  className?: string;
  /**
   * "compact" (default): inside chrome — sidebars, popovers, chat, inbox rows.
   * "viewer": a document to read — reading density, contents rail when the
   * text has 3+ sections. Both scale with `--md-scale` on any ancestor (the
   * profile's font_scale).
   */
  variant?: "compact" | "viewer";
}

// Slugify text for anchor ids. Mirrors the common github-style algorithm.
export function slugify(text: string): string {
  return text
    .toLowerCase()
    .trim()
    .replace(/[^\w\s-]/g, "")
    .replace(/\s+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-|-$/g, "");
}

export function MarkdownContent({
  children,
  className,
  variant = "compact",
}: MarkdownContentProps) {
  return (
    <DocumentView
      markdown={children}
      density={variant === "viewer" ? "reading" : "compact"}
      className={className}
    />
  );
}

export interface TocEntry {
  level: 1 | 2;
  text: string;
  id: string;
}

/**
 * Extracts h1 + h2 headings from a markdown source, skipping code fences.
 * Returns anchors compatible with the ids `MarkdownContent` assigns.
 */
export function extractToc(markdown: string): TocEntry[] {
  const entries: TocEntry[] = [];
  const lines = markdown.split("\n");
  let inFence = false;
  for (const raw of lines) {
    const line = raw.trim();
    if (line.startsWith("```") || line.startsWith("~~~")) {
      inFence = !inFence;
      continue;
    }
    if (inFence) continue;
    const m = /^(#{1,2})\s+(.+?)\s*#*\s*$/.exec(line);
    if (!m) continue;
    const level = m[1]!.length as 1 | 2;
    const text = m[2]!.trim();
    entries.push({ level, text, id: slugify(text) });
  }
  return entries;
}

interface MarkdownTocProps {
  source: string;
  onNavigate?: (id: string) => void;
  className?: string;
}

/**
 * Compact h1/h2 table-of-contents. Clicks scroll the matching heading into
 * view via `onNavigate` (caller controls the scroll surface) or the default
 * `scrollIntoView` fallback.
 */
export function MarkdownToc({
  source,
  onNavigate,
  className,
}: MarkdownTocProps) {
  const entries = useMemo(() => extractToc(source), [source]);

  if (entries.length === 0) return null;

  return (
    <nav aria-label="Contents" className={className}>
      <div className="mb-2 text-2xs font-semibold uppercase tracking-wider text-tertiary">
        Contents
      </div>
      <ul className="space-y-0.5 text-xs">
        {entries.map((e, i) => (
          <li key={`${e.id}-${i}`} className={e.level === 2 ? "ml-3" : ""}>
            <button
              onClick={(ev) => {
                ev.preventDefault();
                if (onNavigate) onNavigate(e.id);
                else
                  document.getElementById(e.id)?.scrollIntoView({
                    behavior: "smooth",
                    block: "start",
                  });
              }}
              className={`block w-full truncate rounded px-2 py-1 text-left transition-colors hover:bg-surface ${
                e.level === 1 ? "text-fg" : "text-fg-muted"
              }`}
            >
              {e.text}
            </button>
          </li>
        ))}
      </ul>
    </nav>
  );
}
