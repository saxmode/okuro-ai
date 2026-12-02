// <!-- AGENT_HEADER
// role: code
// purpose: The CONTENTS of okuro's document engine — a rail of ticks at the
//   far right of a document, its panel on hover / focus / tap, a pin that
//   docks it as a column (owner choice 2026-11-12, option A of
//   okuro/docs/research/artifact-reader-readability-2026-11-12). Plus where
//   the reader is (section, progress, visible height) for any scroller.
//   Used by the flow reader (ArtifactReader) and every DocumentView.
// index: scrollerOf | useReadingPosition | usePinned | ReaderContents
// AGENT_HEADER_END -->
import React from "react";

import { useCopresenceTarget } from "@/shell/chat/copresence";

/** The nearest element, from `el` up, that really scrolls vertically
 *  (overflow auto/scroll AND content taller than its box); the document's
 *  scroller when none does. */
export function scrollerOf(el: HTMLElement): HTMLElement {
  for (let e: HTMLElement | null = el; e; e = e.parentElement) {
    const oy = getComputedStyle(e).overflowY;
    if (
      (oy === "auto" || oy === "scroll") &&
      e.scrollHeight > e.clientHeight + 1
    )
      return e;
  }
  return (
    (document.scrollingElement as HTMLElement | null) ??
    document.documentElement
  );
}

/** Where the reading line sits: the CENTRE of the visible document — the
 *  same line the reader centres a section on (artifact-reader scrollTo), so
 *  what is placed there is what is reported as read. */
export const READ_LINE = 0.5;

export interface ReadingPosition {
  /** slug of the H2/H3 above the reading line */
  at: string | null;
  /** 0..1 through the scroller */
  progress: number;
  /** px of the document on screen, below what its scroller keeps clear */
  viewH: number | null;
  /** screen y where that visible part starts */
  viewTop: number | null;
}

/**
 * Where the reader is in the document under `rootRef`. Every scroll in the
 * page is heard (capture), because the element that scrolls differs per
 * surface: a pane's own scroller, a drawer, the shell's frame.
 */
export function useReadingPosition(
  rootRef: React.RefObject<HTMLElement | null>,
  deps: React.DependencyList,
): ReadingPosition {
  const [pos, setPos] = React.useState<ReadingPosition>({
    at: null,
    progress: 0,
    viewH: null,
    viewTop: null,
  });
  React.useEffect(() => {
    const root = rootRef.current;
    if (!root) return undefined;
    let raf = 0;
    const measure = () => {
      raf = 0;
      const box = root.getBoundingClientRect();
      const sc = scrollerOf(root);
      const port =
        sc === document.scrollingElement || sc === document.documentElement
          ? { top: 0, bottom: window.innerHeight }
          : sc.getBoundingClientRect();
      const scs = getComputedStyle(sc);
      const clear =
        parseFloat(scs.scrollPaddingTop) || parseFloat(scs.paddingTop) || 0;
      const top = Math.max(box.top, port.top + clear);
      const bottom = Math.min(box.bottom, port.bottom);
      const line = top + Math.max(0, bottom - top) * READ_LINE;
      let at: string | null = null;
      for (const h of root.querySelectorAll<HTMLElement>(
        "h2[data-slug], h3[data-slug]",
      )) {
        if (h.getBoundingClientRect().top <= line) at = h.dataset.slug ?? null;
        else break;
      }
      const max = sc.scrollHeight - sc.clientHeight;
      const progress =
        max > 0 ? Math.min(1, Math.max(0, sc.scrollTop / max)) : 0;
      const viewH = Math.round(Math.max(0, bottom - top));
      const viewTop = Math.round(top);
      setPos((p) =>
        p.at === at &&
        p.progress === progress &&
        p.viewH === viewH &&
        p.viewTop === viewTop
          ? p
          : { at, progress, viewH, viewTop },
      );
    };
    const onScroll = () => {
      if (!raf) raf = requestAnimationFrame(measure);
    };
    document.addEventListener("scroll", onScroll, {
      capture: true,
      passive: true,
    });
    window.addEventListener("resize", onScroll);
    measure();
    return () => {
      document.removeEventListener("scroll", onScroll, { capture: true });
      window.removeEventListener("resize", onScroll);
      cancelAnimationFrame(raf);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the caller names what re-renders the document
  }, deps);
  return pos;
}

const PIN_KEY = "okuro.reader.contents-pinned";
/** Pinned or not, remembered per viewer (a convenience, never shared state). */
export function usePinned(): [boolean, (v: boolean) => void] {
  const [pinned, setPinned] = React.useState<boolean>(() => {
    try {
      return window.localStorage.getItem(PIN_KEY) === "1";
    } catch {
      return false;
    }
  });
  const set = React.useCallback((v: boolean) => {
    setPinned(v);
    try {
      window.localStorage.setItem(PIN_KEY, v ? "1" : "0");
    } catch {
      /* storage blocked: the choice lasts this page only */
    }
  }, []);
  return [pinned, set];
}

export interface ContentsEntry {
  slug: string;
  text: string;
  level: number;
}

export interface ContentsProps {
  toc: readonly ContentsEntry[];
  /** the slug of the section being read */
  at: string | null;
  /** 0..1 through the document */
  progress: number;
  /** px of the document visible on screen (places the rail, panel, column) */
  viewH: number | null;
  /** screen y where the visible document starts */
  viewTop?: number | null;
  pinned: boolean;
  onPin: (v: boolean) => void;
  /** flow reader: nodes anchored in a section (0 = none, no chip) */
  nodeCount?: (slug: string) => number;
  onNodes?: (slug: string) => void;
  onGo: (slug: string) => void;
  hrefPrefix: string;
}

/**
 * Unpinned: a rail of ticks — one per section, the one being read in the
 * accent — that takes no room in the reading line; hover, keyboard focus or
 * a tap opens the panel over the text. Pinned: the same panel as a column at
 * the far right. Never placed between a flow's canvas and its text.
 */
export function ReaderContents({
  toc,
  at,
  progress,
  viewH,
  viewTop,
  pinned,
  onPin,
  nodeCount,
  onNodes,
  onGo,
  hrefPrefix,
}: ContentsProps) {
  const [open, setOpen] = React.useState(false);
  const atIndex = toc.findIndex((h) => h.slug === at);
  // okuro can point at the contents (rail, pin, entries) on every page
  const { ref: coContentsRef } = useCopresenceTarget(
    "ui:doc.contents",
    "Contents",
  );
  const navRef = React.useRef<HTMLElement>(null);
  // THE RAIL AND ITS PANEL STAND IN THE VISIBLE READER, not at the column's
  // place in the document: before the column sticks (top of the document) it
  // sits below the masthead, and a rail placed from there hung 918-1057 px —
  // under the corner actions at 1920x1080 (measured 2026-11-13).
  React.useLayoutEffect(() => {
    const col = navRef.current?.parentElement;
    if (!col || viewH == null || viewTop == null) return;
    const colTop = col.getBoundingClientRect().top;
    col.style.setProperty("--art-rail-y", `${Math.max(0, viewTop + viewH * 0.3 - colTop)}px`);
    col.style.setProperty("--art-pop-y", `${Math.max(0, viewTop + viewH * 0.08 - colTop)}px`);
  }, [viewTop, viewH, progress, pinned]);
  // the entry being read stays visible inside the panel; only the panel's own
  // scrollTop moves (scrollIntoView would scroll every ancestor too)
  React.useEffect(() => {
    const nav = navRef.current;
    const li = nav?.querySelector<HTMLElement>("li[data-on]");
    if (!nav || !li) return;
    // position inside the panel's scrolled content, whatever its offsetParent
    const top =
      li.getBoundingClientRect().top -
      nav.getBoundingClientRect().top +
      nav.scrollTop;
    if (
      top < nav.scrollTop + 40 ||
      top + li.offsetHeight > nav.scrollTop + nav.clientHeight - 40
    ) {
      nav.scrollTop = Math.max(0, top - nav.clientHeight / 3);
    }
  }, [atIndex, pinned, open]);
  React.useEffect(() => {
    if (!open) return undefined;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    const onDown = (e: PointerEvent) => {
      const col = navRef.current?.parentElement;
      if (col && !col.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onDown);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onDown);
    };
  }, [open]);
  return (
    <div
      ref={coContentsRef}
      className="art-toc-col"
      data-pinned={pinned || undefined}
      data-open={open || undefined}
      data-testid="art-contents"
      style={
        viewH
          ? ({ "--art-view-h": `${viewH}px` } as React.CSSProperties)
          : undefined
      }
    >
      {!pinned && (
        <button
          type="button"
          className="art-rail"
          data-okuro-member="ui:doc.contents"
          aria-label={`Contents: ${toc.length} sections${atIndex >= 0 ? `, reading ${atIndex + 1}` : ""}`}
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
        >
          {toc.map((h, i) => (
            <i
              key={h.slug}
              className="art-rail-tick"
              data-level={h.level}
              data-on={i === atIndex || undefined}
              data-read={(atIndex >= 0 && i < atIndex) || undefined}
            />
          ))}
        </button>
      )}
      <nav ref={navRef} className="art-toc art-toc-pop" aria-label="Contents">
        <div className="art-toc-head">
          <span>Contents · {toc.length}</span>
          <button
            type="button"
            className="art-toc-pin"
            data-okuro-member="ui:doc.contents"
            aria-pressed={pinned}
            title={pinned ? "Unpin: back to the rail" : "Pin to the right"}
            onClick={() => {
              onPin(!pinned);
              setOpen(false);
            }}
          >
            {pinned ? "Unpin" : "Pin"}
          </button>
        </div>
        <div className="art-toc-prog" aria-hidden="true">
          <i style={{ width: `${Math.round(progress * 100)}%` }} />
        </div>
        <ol>
          {toc.map((h, i) => {
            const n = nodeCount ? nodeCount(h.slug) : 0;
            return (
              <li
                key={h.slug}
                className={"art-toc-l" + h.level}
                data-on={i === atIndex || undefined}
                data-read={(atIndex >= 0 && i < atIndex) || undefined}
              >
                <a
                  href={`#${hrefPrefix}${h.slug}`}
                  data-okuro-member="ui:doc.contents"
                  data-okuro-value={h.text}
                  aria-current={i === atIndex ? "location" : undefined}
                  onClick={(e) => {
                    e.preventDefault();
                    onGo(h.slug);
                    setOpen(false);
                  }}
                >
                  {h.text}
                </a>
                {n > 0 && onNodes && (
                  <button
                    type="button"
                    className="art-nodes"
                    data-okuro-member="ui:doc.contents"
                    data-okuro-value={`${h.text} nodes`}
                    onClick={() => onNodes(h.slug)}
                    aria-label={`Show ${n} nodes for ${h.text}`}
                  >
                    {n}
                  </button>
                )}
              </li>
            );
          })}
        </ol>
      </nav>
    </div>
  );
}
