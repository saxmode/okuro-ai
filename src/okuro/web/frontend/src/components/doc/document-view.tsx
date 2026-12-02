// <!-- AGENT_HEADER
// role: code
// purpose: okuro's DOCUMENT ENGINE for any markdown body — the one renderer
//   every tool shows a document with (Knowledge, Tasks, detail modals, notes,
//   chat, inbox through MarkdownContent; the flow reader through
//   ArtifactReader). Same pipeline (artifact-markdown.tsx), same stylesheet
//   (artifact-reader.css), density as the only switch: "reading" gets the
//   contents rail when the text has 3+ sections, "compact" fits chrome
//   (sidebars, chat bubbles) and never sets a size container.
// index: markdownImages | DocumentView
// AGENT_HEADER_END -->
import React from "react";

import "@/components/flow-designer/artifact-reader.css";

import {
  ReaderContents,
  scrollerOf,
  usePinned,
  useReadingPosition,
  type ContentsEntry,
} from "./doc-contents";

const ArtifactMarkdown = React.lazy(
  () => import("@/components/flow-designer/artifact-markdown"),
);
const PictureSetLightbox = React.lazy(() =>
  import("@/components/produce/compare-lightbox").then((m) => ({
    default: m.PictureSetLightbox,
  })),
);

/**
 * Every image of a markdown document, in reading order (owner rule 0299d57f:
 * a click on one opens the lightbox with ALL of them as the set). Fenced code
 * is skipped — an image written inside a code block is not shown.
 */
export function markdownImages(
  markdown: string,
): { src: string; name: string }[] {
  const out: { src: string; name: string }[] = [];
  const text = markdown.replace(/^(```|~~~)[\s\S]*?^\1/gm, "");
  const re =
    /!\[([^\]]*)\]\(\s*<?([^\s)>]+)>?(?:\s+(?:"[^"]*"|'[^']*'|\([^)]*\)))?\s*\)/g;
  for (let m = re.exec(text); m; m = re.exec(text)) {
    if (m[2]) out.push({ src: m[2], name: m[1] ?? "" });
  }
  return out;
}

export type DocDensity = "reading" | "compact";

export interface DocumentViewProps {
  markdown: string;
  /** "reading" (documents) or "compact" (inside chrome: sidebars, chat) */
  density?: DocDensity;
  /** the title already shown above the document: a leading H1 saying the
   *  same is not drawn twice */
  title?: string | null;
  /** reading density: show the contents rail when there are 3+ sections */
  contents?: boolean;
  className?: string;
}

export function DocumentView({
  markdown,
  density = "reading",
  title = null,
  contents = true,
  className,
}: DocumentViewProps) {
  const prefix = `doc-${React.useId().replace(/[^a-zA-Z0-9]/g, "")}-`;
  const rootRef = React.useRef<HTMLDivElement>(null);
  const reading = density === "reading";

  // the contents: the H2/H3 the engine drew (their slugs are the engine's)
  const [toc, setToc] = React.useState<ContentsEntry[]>([]);
  React.useEffect(() => {
    const root = rootRef.current;
    if (!root || !reading || !contents) return undefined;
    const collect = () => {
      const next = [
        ...root.querySelectorAll<HTMLElement>(
          ".art-body h2[data-slug], .art-body h3[data-slug]",
        ),
      ].map((h) => ({
        slug: h.dataset.slug ?? "",
        text: (h.textContent ?? "").trim(),
        level: h.tagName === "H2" ? 2 : 3,
      }));
      setToc((cur) =>
        cur.length === next.length &&
        cur.every(
          (c, i) => c.slug === next[i]!.slug && c.text === next[i]!.text,
        )
          ? cur
          : next,
      );
    };
    const mo = new MutationObserver(collect);
    mo.observe(root, { childList: true, subtree: true });
    collect();
    return () => mo.disconnect();
  }, [markdown, reading, contents]);
  const showContents = reading && contents && toc.length > 2;
  const { at, progress, viewH, viewTop } = useReadingPosition(rootRef, [
    showContents,
    toc.length,
  ]);
  const [pinned, setPinned] = usePinned();

  const scrollTo = React.useCallback((slug: string) => {
    const root = rootRef.current;
    const el = root?.querySelector<HTMLElement>(
      `[data-slug="${CSS.escape(slug)}"]`,
    );
    if (!root || !el) return;
    const box = scrollerOf(root);
    const cs = getComputedStyle(box);
    const clear =
      parseFloat(cs.scrollPaddingTop) || parseFloat(cs.paddingTop) || 0;
    const top =
      box.scrollTop +
      el.getBoundingClientRect().top -
      box.getBoundingClientRect().top -
      clear -
      8;
    if (typeof box.scrollTo === "function")
      box.scrollTo({ top, behavior: "smooth" });
    else box.scrollTop = top;
  }, []);

  // images: every image of the document is one set in the lightbox
  const [shown, setShown] = React.useState<{
    set: { src: string; name: string }[];
    start: number;
  } | null>(null);
  const onImage = React.useCallback(
    (src: string) => {
      const set = markdownImages(markdown);
      let start = set.findIndex((p) => p.src === src);
      if (start < 0) {
        set.push({ src, name: "" });
        start = set.length - 1;
      }
      setShown({ set, start });
    },
    [markdown],
  );

  const md = (
    <React.Suspense fallback={<p className="art-fallback">{markdown}</p>}>
      <ArtifactMarkdown
        markdown={markdown}
        title={title}
        prefix={prefix}
        onImage={onImage}
        onAnchor={scrollTo}
      />
    </React.Suspense>
  );
  const lightbox = shown && (
    <React.Suspense fallback={null}>
      <PictureSetLightbox
        pictures={shown.set}
        start={shown.start}
        onClose={() => setShown(null)}
      />
    </React.Suspense>
  );

  // COMPACT: the root IS the body — no layout, no extra levels. Chat and
  // inbox address the blocks as direct children of the markdown root (the
  // co-stage depth rule: message > root > p | li | table wrapper | code).
  if (!reading) {
    return (
      <div
        ref={rootRef}
        className={["art-doc art-body", className ?? ""]
          .filter(Boolean)
          .join(" ")}
        data-density="compact"
        data-testid="document-view"
      >
        {md}
        {lightbox}
      </div>
    );
  }

  return (
    <div
      ref={rootRef}
      className={["art-doc art-layout", className ?? ""]
        .filter(Boolean)
        .join(" ")}
      data-density="reading"
      data-testid="document-view"
    >
      <div className="art-col">
        <div className="art-body">{md}</div>
      </div>
      {showContents && (
        <ReaderContents
          toc={toc}
          at={at}
          progress={progress}
          viewH={viewH}
                viewTop={viewTop}
          pinned={pinned}
          onPin={setPinned}
          onGo={scrollTo}
          hrefPrefix={prefix}
        />
      )}
      {lightbox}
    </div>
  );
}
