// <!-- AGENT_HEADER
// role: code
// purpose: The okuro-flow reader's markdown -> HTML (lazy chunk: react-markdown
//   + GFM). Headings carry the shared slug (artifact-headings.ts); tables sit
//   in their own horizontal scroller; images are figures with their caption
//   and open okuro's lightbox with every image of the document.
// index: ArtifactMarkdown (default)
// AGENT_HEADER_END -->
import React from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

import { CodeBlock } from "@/components/doc/code-block";
import { tokenizeApiSrc } from "@/lib/slides-api";

import {
  remarkBlockIds,
  remarkDropLeadingTitle,
  remarkHeadingIds,
} from "./artifact-headings";

export interface ArtifactMarkdownProps {
  markdown: string;
  /** the artifact's title, already shown above the document: a leading H1
   *  that says the same is not drawn twice (remarkDropLeadingTitle) */
  title?: string | null;
  /** id prefix for this document's headings (two readers on one page) */
  prefix: string;
  /** the backend's anchorable blocks (ref + line): stamped as data-block */
  blocks?: readonly { ref: string; kind: string; line: number }[];
  /** an image was clicked: its source as written in the markdown */
  onImage: (src: string) => void;
  /** a `#slug` link inside the document was followed */
  onAnchor: (slug: string) => void;
  /** nodes of the flow anchored inside a heading's section (0 = none) */
  nodeCount?: (slug: string) => number;
  /** the "N nodes" chip of a heading was pressed */
  onHeading?: (slug: string) => void;
}

type HeadingTag = "h1" | "h2" | "h3" | "h4" | "h5" | "h6";

interface HastNode {
  type: string;
  tagName?: string;
  value?: string;
  properties?: Record<string, unknown>;
  children?: HastNode[];
}

function hastText(n: HastNode): string {
  if (n.type === "text") return n.value ?? "";
  return (n.children ?? []).map(hastText).join("");
}

/**
 * rehype plugin: every body cell carries its column's header as
 * `data-label`, so a table too narrow for its columns can be read as
 * stacked rows ("Created by: Invisible team") — artifact-reader.css.
 */
export function rehypeCellLabels() {
  return (tree: HastNode) => {
    const visit = (n: HastNode) => {
      if (n.type === "element" && n.tagName === "table") {
        const els = (x: HastNode, tag: string) =>
          (x.children ?? []).filter(
            (c) => c.type === "element" && c.tagName === tag,
          );
        const thead = els(n, "thead")[0];
        const head = thead ? els(thead, "tr")[0] : undefined;
        const labels = head
          ? els(head, "th").map((th) => hastText(th).trim())
          : [];
        for (const body of els(n, "tbody")) {
          for (const tr of els(body, "tr")) {
            els(tr, "td").forEach((td, i) => {
              if (labels[i])
                td.properties = {
                  ...(td.properties ?? {}),
                  dataLabel: labels[i],
                };
            });
          }
        }
        return;
      }
      for (const c of n.children ?? []) visit(c);
    };
    visit(tree);
  };
}

/** Below this many px per column a table reads as stacked rows. */
const STACK_COL_PX = 150;

/**
 * A table in its own horizontal scroller that switches to stacked rows when
 * its width per column gets too small to hold a phrase (data-stack).
 */
function DocTable({ children }: { children: React.ReactNode }) {
  const ref = React.useRef<HTMLDivElement>(null);
  const [stack, setStack] = React.useState(false);
  React.useLayoutEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return undefined;
    const cols = el.querySelectorAll("thead th").length;
    if (cols < 3) return undefined;
    const check = () => setStack(el.clientWidth / cols < STACK_COL_PX);
    check();
    const ro = new ResizeObserver(check);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return (
    // the TABLE scrolls, never the page: a 7-column matrix stays readable
    <div
      ref={ref}
      className="art-table"
      data-stack={stack || undefined}
      role="region"
      aria-label="table"
      tabIndex={0}
      data-okuro-skip
    >
      <table>{children}</table>
    </div>
  );
}

type Actions = Pick<ArtifactMarkdownProps, "onImage" | "onAnchor" | "nodeCount" | "onHeading">;
const Actions = React.createContext<Actions>({ onImage: () => {}, onAnchor: () => {} });

// THE COMPONENT MAP IS BUILT ONCE, at module level. It used to be a memo of the
// caller's callbacks, and react-markdown takes each entry as a component TYPE:
// a callback with a new identity (an inline arrow, a handler re-made per
// render, anchors re-derived on every node move) gave every heading a new
// type, so React remounted the whole document on any re-render of its reader —
// the focus flash set on a heading was lost, and the DOM was rebuilt. The
// callbacks now reach the components through context: a new callback
// re-renders them (a count stays current) and never replaces a node.
const heading = (Tag: HeadingTag) =>
  function Heading({
    children,
    ...props
  }: React.HTMLAttributes<HTMLHeadingElement> & { node?: unknown }) {
    const { nodeCount, onHeading } = React.useContext(Actions);
    const { node: _node, ...rest } = props as typeof props & {
      node?: unknown;
    };
    const slug = (rest as Record<string, unknown>)["data-slug"] as
      string | undefined;
    // the leading title, already in the masthead: an empty, unseen marker
    // that keeps its slug (a node anchored to it still has a place to go)
    if ((rest as Record<string, unknown>)["data-title-dup"] !== undefined) {
      return (
        <div
          id={rest.id}
          data-slug={slug}
          className="art-h-dup"
          aria-hidden="true"
        />
      );
    }
    const n = slug && nodeCount ? nodeCount(slug) : 0;
    return (
      <Tag {...rest} className="art-h">
        {children}
        {n > 0 && slug && (
          <button
            type="button"
            className="art-nodes"
            data-okuro-member="ui:flow.reader-doc"
            title={`Show the ${n} flow node${n === 1 ? "" : "s"} for this section`}
            aria-label={`Show ${n} node${n === 1 ? "" : "s"} for this section on the canvas`}
            onClick={() => onHeading?.(slug)}
          >
            {n} node{n === 1 ? "" : "s"}
          </button>
        )}
      </Tag>
    );
  };

function Img({ src, alt, title }: { src?: unknown; alt?: string; title?: string }) {
  const { onImage } = React.useContext(Actions);
  const raw = typeof src === "string" ? src : "";
  return (
    <span className="art-figure">
      <button
        type="button"
        className="art-img"
        data-okuro-member="ui:flow.reader-doc"
        data-testid="markdown-image"
        onClick={(e) => {
          // a document row may itself be clickable — the picture wins
          e.stopPropagation();
          if (raw) onImage(raw);
        }}
        aria-label={`Open ${alt || "the image"} full size`}
      >
        <img
          src={tokenizeApiSrc(raw)}
          alt={alt ?? ""}
          title={title}
          loading="lazy"
        />
      </button>
      {alt && <span className="art-caption">{alt}</span>}
    </span>
  );
}

function Link({ href, children }: { href?: string; children?: React.ReactNode }) {
  const { onAnchor } = React.useContext(Actions);
  const h = href ?? "";
  if (h.startsWith("#")) {
    return (
      <a
        href={h}
        data-okuro-member="ui:flow.reader-doc"
        onClick={(e) => {
          e.preventDefault();
          onAnchor(h.slice(1));
        }}
      >
        {children}
      </a>
    );
  }
  return (
    <a href={h} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  );
}

const COMPONENTS: Components = {
  h1: heading("h1"),
  h2: heading("h2"),
  h3: heading("h3"),
  h4: heading("h4"),
  h5: heading("h5"),
  h6: heading("h6"),
  table: ({ children }) => <DocTable>{children}</DocTable>,
  img: Img,
  pre: ({ children }) => <CodeBlock>{children}</CodeBlock>,
  a: Link,
};

export default function ArtifactMarkdown({
  markdown,
  title,
  prefix,
  blocks,
  onImage,
  onAnchor,
  nodeCount,
  onHeading,
}: ArtifactMarkdownProps) {
  const actions = React.useMemo<Actions>(
    () => ({ onImage, onAnchor, nodeCount, onHeading }),
    [onImage, onAnchor, nodeCount, onHeading],
  );

  const plugins = React.useMemo(
    () =>
      [
        remarkGfm,
        [remarkHeadingIds, { prefix }],
        [remarkBlockIds, { blocks: blocks ?? [], prefix }],
        [remarkDropLeadingTitle, { title: title ?? "" }],
      ] as const,
    [prefix, title, blocks],
  );

  return (
    <Actions.Provider value={actions}>
      <ReactMarkdown
        // eslint-disable-next-line @typescript-eslint/no-explicit-any -- the plugin tuple type of react-markdown is not exported
        remarkPlugins={plugins as any}
        rehypePlugins={[rehypeCellLabels]}
        components={COMPONENTS}
      >
        {markdown}
      </ReactMarkdown>
    </Actions.Provider>
  );
}
