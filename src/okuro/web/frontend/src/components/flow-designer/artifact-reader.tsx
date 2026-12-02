// <!-- AGENT_HEADER
// role: code
// purpose: okuro-flow READER — the okuro artifacts a flow links, as readable
//   HTML beside the canvas (or alone at /work/flow/<id>?reader=1). Tabs per
//   artifact, a contents list, node <-> section anchors both ways, images in
//   okuro's lightbox, painted by the design system that owns the artifact's
//   project (the brand's kit as an engine guest, else the active kit).
// index: useGuestSheet | ArtifactReader
// AGENT_HEADER_END -->
import React from "react";

import {
  coTargetRef,
  useCopresenceRevealer,
  useCopresenceTarget,
} from "@/shell/chat/copresence";
import { sectionKey, sectionParts } from "@/shell/chat/copresence-tools";
import { flowDesignerApi, type ReaderArtifact } from "@/lib/api";
import { tokenizeApiSrc } from "@/lib/slides-api";

import {
  READ_LINE,
  ReaderContents,
  scrollerOf,
  usePinned,
  useReadingPosition,
} from "@/components/doc/doc-contents";
import { markdownImages } from "@/components/doc/document-view";

import { blockRef, sections } from "./artifact-headings";
import { loadArtifact, readerHref } from "./reader-data";
import "./artifact-reader.css";

const ArtifactMarkdown = React.lazy(() => import("./artifact-markdown"));
const PictureSetLightbox = React.lazy(() =>
  import("@/components/produce/compare-lightbox").then((m) => ({
    default: m.PictureSetLightbox,
  })),
);

// ---- brand: the guest sheet of a kit, added to the document once ----
const SHEETS = new Map<string, Promise<void>>();
/**
 * A brand kit that is not the app's own is an engine GUEST: its sheet holds
 * only `[data-brand="<kit>"]` blocks, so adding it to <head> changes nothing
 * outside an element that carries that attribute. Loaded once per kit per
 * page; `ready` is true once the rules are in.
 */
function useGuestSheet(kit: string | null, scoped: boolean): boolean {
  const [readyKit, setReadyKit] = React.useState<string | null>(null);
  React.useEffect(() => {
    if (!kit || !scoped) return;
    let live = true;
    let p = SHEETS.get(kit);
    if (!p) {
      p = flowDesignerApi.readerSheet(kit).then((r) => {
        if (!r.css || typeof document === "undefined") return;
        const el = document.createElement("style");
        el.dataset.okuroGuestKit = kit;
        el.textContent = r.css;
        document.head.appendChild(el);
      });
      p.catch(() => SHEETS.delete(kit));
      SHEETS.set(kit, p);
    }
    p.then(() => live && setReadyKit(kit)).catch(() => {});
    return () => {
      live = false;
    };
  }, [kit, scoped]);
  return !scoped || readyKit === kit;
}

export interface ReaderAnchor {
  nodeId: string;
  artifact: string;
  slug: string;
  /** a block of the section ("row:p07", "item:2.1", "p:3"), when the node names one */
  block?: string;
}

export interface ArtifactReaderProps {
  /** the flow's linked artifacts, in tab order */
  artifactIds: readonly string[];
  /** every node anchor of the flow */
  anchors?: readonly ReaderAnchor[];
  /** the section to show (the selected node's anchor) — scrolls there */
  focus?: {
    artifact: string;
    slug: string;
    block?: string;
    seq?: number;
  } | null;
  /** THE section in focus — marked with a bar and a wash (one at a time).
   *  The flow passes the selected node's section, else the section driving
   *  the canvas. Absent: the reader marks its own `focus` (the reader page). */
  active?: { artifact: string; slug: string; block?: string } | null;
  /** a heading's "N nodes" chip: highlight those nodes on the canvas */
  onPickSection?: (artifactId: string, nodeIds: string[], slug: string) => void;
  /** the flow, for the "open on its own" address */
  flowId?: string | null;
  /** reader-only page: wider measure, contents in a side column */
  standalone?: boolean;
  /** which tab opens first (else the first linked) */
  initialArtifact?: string | null;
  /** close the pane (split view only) */
  onClose?: () => void;
  /** READ-LED SYNC: the user scrolled the reader to a section — its nodes.
   *  Only for the user's own scrolling: a scroll the reader made itself (to a
   *  selected node's section, a contents click, okuro revealing a section)
   *  never calls it, so a highlight can never scroll the reader back. */
  onReadSection?: (
    artifactId: string,
    slug: string,
    nodeIds: string[],
    block?: string,
  ) => void;
  /** a strip above the document (the sync toast) */
  notice?: React.ReactNode;
  /** bump to re-read the documents (a linked report got a new version) */
  reloadKey?: number;
}

/** A long section starts this far above the reader's centre line (owner:
 *  "an y offset of -80px or so": beside its flow element, reading on the eye
 *  line). */
const ALIGN_ABOVE = 80;

/** How long a placement keeps re-aiming while the layout settles (an
 *  inspector opening beside the canvas animates the reader's width). */
const AIM_SETTLE_MS = 2500;

/** How far (a share of the reader's height) the reading line may pass beyond
 *  the section being read before another one takes over. */
const HOLD_BAND = 0.12;

/** The screen span of what `el` opens: a heading -> up to the next heading of
 *  the same or a higher level (or the end of the article); a block -> itself. */
function sectionSpan(el: HTMLElement): { top: number; height: number } {
  const r = el.getBoundingClientRect();
  if (!/^H[1-6]$/.test(el.tagName)) return { top: r.top, height: r.height };
  const art = el.closest("article") ?? el.parentElement;
  const heads = art
    ? [...art.querySelectorAll<HTMLElement>("[data-slug]")]
    : [];
  const lvl = headingLevel(el);
  const next = heads
    .slice(heads.indexOf(el) + 1)
    .find((x) => headingLevel(x) <= lvl);
  const end = next
    ? next.getBoundingClientRect().top
    : (art?.getBoundingClientRect().bottom ?? r.bottom);
  return { top: r.top, height: Math.max(r.height, end - r.top) };
}

/** h1..h6 -> 1..6; the hidden title marker counts as a level-1 heading. */
function headingLevel(el: HTMLElement): number {
  const m = /^H([1-6])$/.exec(el.tagName);
  return m ? Number(m[1]) : 1;
}

function fmtDate(s: string | null | undefined): string {
  if (!s) return "";
  return s.slice(0, 10);
}

export function ArtifactReader({
  artifactIds,
  anchors = [],
  focus = null,
  active,
  onPickSection,
  flowId = null,
  standalone = false,
  initialArtifact = null,
  onClose,
  onReadSection,
  notice,
  reloadKey = 0,
}: ArtifactReaderProps) {
  // okuro's guide can point at the reader; its tabs, contents and chips are members
  const { ref: coReaderRef } = useCopresenceTarget(
    "ui:flow.reader-doc",
    "The linked document",
  );
  const [tab, setTab] = React.useState<string | null>(
    initialArtifact ?? artifactIds[0] ?? null,
  );
  const current =
    tab && artifactIds.includes(tab) ? tab : (artifactIds[0] ?? null);
  // a focus on another artifact switches the tab (state adjusted during
  // render when the focus changes — no effect, no extra paint)
  const [seenFocus, setSeenFocus] = React.useState(focus);
  if (focus !== seenFocus) {
    setSeenFocus(focus);
    if (focus && artifactIds.includes(focus.artifact) && focus.artifact !== tab)
      setTab(focus.artifact);
  }

  const [data, setData] = React.useState<
    Record<string, ReaderArtifact | { error: string }>
  >({});
  // a new version somewhere: everything shown is read again
  const [seenReload, setSeenReload] = React.useState(reloadKey);
  if (reloadKey !== seenReload) {
    setSeenReload(reloadKey);
    setData({});
  }
  React.useEffect(() => {
    if (!current || data[current]) return;
    let live = true;
    loadArtifact(current)
      .then((d) => live && setData((m) => ({ ...m, [current]: d })))
      .catch(
        (e: unknown) =>
          live &&
          setData((m) => ({
            ...m,
            [current]: { error: String((e as Error)?.message || e) },
          })),
      );
    return () => {
      live = false;
    };
  }, [current, data]);

  const doc = current ? data[current] : undefined;
  const payload = doc && !("error" in doc) ? doc : null;
  const ready = useGuestSheet(
    payload?.brand.kit ?? null,
    !!payload?.brand.scoped,
  );

  // node counts per heading: nodes anchored anywhere inside its section
  const sectionOf = React.useMemo(
    () => sections(payload?.headings ?? []),
    [payload],
  );
  const nodesBySlug = React.useMemo(() => {
    const m = new Map<string, string[]>();
    for (const a of anchors) {
      if (a.artifact !== current) continue;
      m.set(a.slug, [...(m.get(a.slug) ?? []), a.nodeId]);
    }
    return m;
  }, [anchors, current]);
  // nodes anchored to a BLOCK (row / item / paragraph), by its ref
  const nodesByBlock = React.useMemo(() => {
    const m = new Map<string, string[]>();
    for (const a of anchors) {
      if (a.artifact !== current || !a.block) continue;
      const ref = blockRef(a.slug, a.block);
      m.set(ref, [...(m.get(ref) ?? []), a.nodeId]);
    }
    return m;
  }, [anchors, current]);
  const nodesIn = React.useCallback(
    (slug: string) =>
      (sectionOf.get(slug) ?? [slug]).flatMap((s) => nodesBySlug.get(s) ?? []),
    [sectionOf, nodesBySlug],
  );
  const nodeCount = React.useCallback(
    (slug: string) => nodesIn(slug).length,
    [nodesIn],
  );
  const onHeading = React.useCallback(
    (slug: string) => current && onPickSection?.(current, nodesIn(slug), slug),
    [current, onPickSection, nodesIn],
  );

  // ---- scrolling to a section ----
  const bodyRef = React.useRef<HTMLDivElement>(null);
  const [rendered, setRendered] = React.useState(0);
  // until when a scroll is the READER's own (not the user's) — read-led sync
  // ignores it; smooth scrolling runs ~0.5 s, the margin covers a slow frame
  const ownScrollUntil = React.useRef(0);
  // the last section (or block) the reader reported as read — the reader's own
  // scroll sets it to where it lands, so landing never reports a stale one
  const lastRead = React.useRef<string | null>(null);
  // the re-aim window of the last scrollTo (see there); a new one ends it
  const aimStop = React.useRef<(() => void) | null>(null);
  React.useEffect(() => () => aimStop.current?.(), []);
  const scrollTo = React.useCallback(
    (slug: string, flash = true, block?: string) => {
      const root = bodyRef.current;
      // a block (the node's row / item) when it is drawn, else its heading
      const el =
        (block
          ? root?.querySelector<HTMLElement>(
              `[data-block="${CSS.escape(blockRef(slug, block))}"]`,
            )
          : null) ??
        root?.querySelector<HTMLElement>(`[data-slug="${CSS.escape(slug)}"]`);
      if (!el || !root) return false;
      ownScrollUntil.current = performance.now() + 1200;
      // Scroll the ONE element that actually scrolls the document. In the split
      // pane that is the reader's own scroller; on the reader page the shell's
      // frame is (the pane grows to the document's height and .art-scroll never
      // overflows — measured 2026-11-12: clientHeight 11824 = scrollHeight, so
      // setting its scrollTop did nothing and ?at= stayed at the top).
      // scrollIntoView is not used: it scrolls EVERY ancestor and slid the
      // shell's frame under its header.
      const box = scrollerOf(root);
      // The frame's scroller reserves its top for the shell's header, which
      // floats over it (.content: padding-top 136px under the header bar,
      // measured) — land below that, not under it.
      const cs = getComputedStyle(box);
      const clear =
        parseFloat(cs.scrollPaddingTop) || parseFloat(cs.paddingTop) || 0;
      // THE ONE PLACEMENT RULE (owner 2026-11-13), the same for every trigger
      // (a flow click, a node chip, the contents, an anchor): the text in
      // focus stands beside its flow element, which the canvas centres.
      //  - shorter than the visible reader: CENTRED on the reader's centre line
      //  - taller: its start sits ALIGN_ABOVE px above that line, so reading
      //    begins on the eye line beside the flow element
      // The read-led detector uses the same centre line (READ_LINE 0.5), so a
      // section placed here is the section reported as read — never the next.
      const isDoc =
        box === document.scrollingElement || box === document.documentElement;
      const target = () => {
        const portTop = (isDoc ? 0 : box.getBoundingClientRect().top) + clear;
        const portH = (isDoc ? window.innerHeight : box.clientHeight) - clear;
        const span = sectionSpan(el);
        const centreY = portTop + portH * READ_LINE;
        const want =
          span.height <= portH * 0.85
            ? centreY - span.height / 2
            : centreY - ALIGN_ABOVE;
        return Math.max(0, box.scrollTop + span.top - want);
      };
      const go = (top: number) => {
        if (typeof box.scrollTo === "function")
          box.scrollTo({ top, behavior: "smooth" });
        else box.scrollTop = top;
      };
      lastRead.current = block ? blockRef(slug, block) : slug;
      let aimed = target();
      go(aimed);
      // KEEP AIMING WHILE THE LAYOUT SETTLES. A flow click can open the
      // inspector, the reader narrows, the text rewraps and the section moves
      // down — the smooth scroll then landed on the stale target (measured
      // 2026-11-13: stopped at 13 543 px, the heading 2 300 px below view).
      // For a short window every resize of the document or the pane re-aims.
      aimStop.current?.();
      if (typeof ResizeObserver !== "undefined") {
        const until = performance.now() + AIM_SETTLE_MS;
        const ro = new ResizeObserver(() => {
          if (performance.now() > until) return stop();
          const next = target();
          if (Math.abs(next - aimed) > 4) {
            aimed = next;
            ownScrollUntil.current = performance.now() + 1200;
            go(next);
          }
        });
        const art = el.closest("article");
        if (art) ro.observe(art);
        ro.observe(box);
        const timer = window.setTimeout(() => stop(), AIM_SETTLE_MS);
        const stop = () => {
          ro.disconnect();
          window.clearTimeout(timer);
          if (aimStop.current === stop) aimStop.current = null;
        };
        aimStop.current = stop;
      }
      if (flash) {
        el.classList.remove("art-flash");
        void el.offsetWidth;
        el.classList.add("art-flash");
      }
      return true;
    },
    [],
  );
  // ONE identity for the document's in-text links. ArtifactMarkdown builds its
  // react-markdown `components` from this (memo); a new function per render made
  // React remount EVERY heading on any re-render of the reader — the focus flash
  // (set on the element) was lost, and the whole document's DOM was rebuilt.
  const onAnchor = React.useCallback((slug: string) => void scrollTo(slug), [scrollTo]);
  // a NEW focus (another click — seq) scrolls once; a re-render of the same
  // document (fonts, a reload, the lazy chunk) never scrolls the reader back
  const doneFocus = React.useRef("");
  React.useEffect(() => {
    if (!focus || focus.artifact !== current || !rendered) return;
    const key = `${current}|${focus.slug}|${focus.block ?? ""}|${focus.seq ?? ""}`;
    if (key === doneFocus.current) return;
    if (scrollTo(focus.slug, true, focus.block)) doneFocus.current = key;
  }, [focus, current, rendered, scrollTo]);
  // headings exist once the lazy markdown chunk painted: watch for them
  React.useEffect(() => {
    const root = bodyRef.current;
    if (!root || !payload) return;
    const check = () => {
      if (root.querySelector("[data-slug]") || !payload.headings.length)
        setRendered((n) => n + 1);
    };
    const mo = new MutationObserver(() => {
      if (root.querySelector("[data-slug]")) {
        mo.disconnect();
        check();
      }
    });
    mo.observe(root, { childList: true, subtree: true });
    check();
    return () => mo.disconnect();
  }, [payload]);

  // ---- THE SECTION IN FOCUS: one bar + wash behind it ----
  // From its heading to the next heading of the same or a higher level (the
  // span whose nodes the flow rings). Drawn as ONE layer behind the text, so
  // margins between blocks do not break it; re-placed when the body resizes
  // (fonts, images, the pane's width).
  const articleRef = React.useRef<HTMLElement>(null);
  const markRef = React.useRef<HTMLDivElement>(null);
  const mark = active !== undefined ? active : focus;
  const markOn =
    !!mark &&
    !!current &&
    (mark.artifact === current || mark.artifact === payload?.successor);
  const markSlug = markOn ? mark!.slug : null;
  const markBlock =
    markOn && mark!.block ? blockRef(mark!.slug, mark!.block) : null;
  React.useLayoutEffect(() => {
    const art = articleRef.current;
    const el = markRef.current;
    if (!art || !el) return undefined;
    const place = () => {
      // a block in focus: mark just that row / item / paragraph
      const blk = markBlock
        ? art.querySelector<HTMLElement>(
            `[data-block="${CSS.escape(markBlock)}"]`,
          )
        : null;
      if (blk) {
        const base = art.getBoundingClientRect().top;
        const r = blk.getBoundingClientRect();
        el.style.top = `${Math.max(0, r.top - base)}px`;
        el.style.height = `${Math.max(0, r.bottom - r.top)}px`;
        el.dataset.section = markBlock!;
        el.dataset.kind = "block";
        el.hidden = false;
        return;
      }
      el.dataset.kind = "section";
      const heads = [...art.querySelectorAll<HTMLElement>("[data-slug]")];
      const i = markSlug
        ? heads.findIndex((h) => h.dataset.slug === markSlug)
        : -1;
      const h = i >= 0 ? heads[i] : undefined;
      if (!h || h.classList.contains("art-h-dup")) {
        el.hidden = true;
        delete el.dataset.section;
        return;
      }
      const lvl = headingLevel(h);
      const next = heads.slice(i + 1).find((x) => headingLevel(x) <= lvl);
      const base = art.getBoundingClientRect().top;
      const half = (x: HTMLElement) =>
        (parseFloat(getComputedStyle(x).marginTop) || 0) / 2;
      const top = h.getBoundingClientRect().top - base - half(h);
      const end = next
        ? next.getBoundingClientRect().top - half(next)
        : art.getBoundingClientRect().bottom;
      el.style.top = `${Math.max(0, top)}px`;
      el.style.height = `${Math.max(0, end - base - Math.max(0, top))}px`;
      el.dataset.section = markSlug!;
      el.hidden = false;
    };
    // EVERYTHING OUTSIDE THE FOCUS RECEDES (owner 2026-11-13): in the flow
    // split the blocks outside the marked span are dimmed and softened, so
    // the text in focus and its flow element read as one pair. Only where
    // the flow drives the mark (`active` passed), never on the reader page.
    const dimOn = active !== undefined;
    const tag = () => {
      const kids = [...art.children].filter((k) => k !== el) as HTMLElement[];
      if (el.hidden || !dimOn) {
        delete art.dataset.dim;
        for (const k of kids) delete k.dataset.inSec;
        return;
      }
      const from = el.offsetTop;
      const to = from + el.offsetHeight;
      for (const k of kids) {
        const inside =
          k.offsetTop < to - 1 && k.offsetTop + k.offsetHeight > from + 1;
        if (inside) k.dataset.inSec = "";
        else delete k.dataset.inSec;
      }
      art.dataset.dim = "";
    };
    const run = () => {
      place();
      tag();
    };
    run();
    if (typeof ResizeObserver === "undefined") return undefined;
    const ro = new ResizeObserver(run);
    ro.observe(art);
    return () => ro.disconnect();
  }, [markSlug, markBlock, rendered, payload, active]);

  // ---- READ-LED SYNC: the section the user is reading ----
  // The CURRENT section is the last heading above the reading line (a third
  // down the reader). Reported once per change, and only for the user's own
  // scrolling (see ownScrollUntil).
  React.useEffect(() => {
    const root = bodyRef.current;
    if (!root || !payload || !current || !onReadSection) return undefined;
    let raf = 0;
    const onScroll = () => {
      if (raf) return;
      raf = requestAnimationFrame(() => {
        raf = 0;
        if (performance.now() < ownScrollUntil.current) return;
        // the READING LINE: the reader's centre, where a section is placed
        const line =
          root.getBoundingClientRect().top + root.clientHeight * READ_LINE;
        // HYSTERESIS: what is being read changes only once the line has
        // clearly LEFT it — a placed item whose edge sits near the line no
        // longer flips the scene to its neighbour (measured 2026-11-13: an
        // item placed 30 px high left the line 13 px from its edge, and the
        // canvas jumped to the item above)
        const held = lastRead.current
          ? root.querySelector<HTMLElement>(
              lastRead.current.includes("/")
                ? `[data-block="${CSS.escape(lastRead.current)}"]`
                : `[data-slug="${CSS.escape(lastRead.current)}"]`,
            )
          : null;
        if (held) {
          const band = root.clientHeight * HOLD_BAND;
          const span = sectionSpan(held);
          if (span.top - band <= line && span.top + span.height + band > line)
            return;
        }
        let slug: string | null = null;
        for (const h of root.querySelectorAll<HTMLElement>("[data-slug]")) {
          if (h.getBoundingClientRect().top <= line)
            slug = h.dataset.slug ?? null;
          else break;
        }
        // a block at the line that a node targets wins over its section; the
        // innermost one (a nested item inside its parent item)
        let block: string | null = null;
        let tall = Infinity;
        if (nodesByBlock.size) {
          for (const b of root.querySelectorAll<HTMLElement>("[data-block]")) {
            const ref = b.dataset.block ?? "";
            if (!nodesByBlock.has(ref)) continue;
            const r = b.getBoundingClientRect();
            if (r.top <= line && r.bottom > line && r.height < tall) {
              block = ref;
              tall = r.height;
            }
          }
        }
        const key = block ?? slug;
        if (!key || key === lastRead.current) return;
        lastRead.current = key;
        if (block) {
          const [bslug, bpart] = block.split("/") as [string, string];
          onReadSection(current, bslug, nodesByBlock.get(block) ?? [], bpart);
        } else onReadSection(current, slug!, nodesIn(slug!));
      });
    };
    root.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      root.removeEventListener("scroll", onScroll);
      cancelAnimationFrame(raf);
    };
  }, [payload, current, onReadSection, nodesIn, nodesByBlock]);

  // ---- co-presence: every heading is `section:<artifact>.<slug>` ----
  React.useEffect(() => {
    const root = bodyRef.current;
    if (!root || !current || !rendered) return undefined;
    const offs: (() => void)[] = [];
    // the linked id AND the version shown (a newer one) both reach a heading
    const ids = [
      ...new Set([current, payload?.successor].filter((x): x is string => !!x)),
    ];
    for (const h of root.querySelectorAll<HTMLElement>("[data-slug]")) {
      const slug = h.dataset.slug;
      if (!slug) continue;
      for (const id of ids)
        offs.push(
          coTargetRef(
            sectionKey(id, slug),
            (h.textContent || slug).slice(0, 120),
          )(h),
        );
    }
    return () => offs.forEach((off) => off());
  }, [current, rendered, payload]);
  // okuro asks for a section this reader can show: switch tab, scroll there
  useCopresenceRevealer("section", async (id) => {
    const p = sectionParts(id);
    if (!p) return false;
    // a section of a newer version belongs to the tab that shows it
    const tabFor = artifactIds.includes(p.artifact)
      ? p.artifact
      : artifactIds.find((a) => {
          const d = data[a];
          return !!d && !("error" in d) && d.successor === p.artifact;
        });
    if (!tabFor) return false;
    if (tabFor !== current) setTab(tabFor);
    for (let i = 0; i < 40; i += 1) {
      if (bodyRef.current?.querySelector(`[data-slug="${CSS.escape(p.slug)}"]`))
        break;
      await new Promise((r) => setTimeout(r, 75));
    }
    return scrollTo(p.slug);
  });

  // ---- images: every image of the document is one set ----
  const pictures = React.useMemo(
    () =>
      markdownImages(payload?.artifact.body ?? "").map((p) => ({
        src: tokenizeApiSrc(p.src) ?? p.src,
        raw: p.src,
        name: p.name,
      })),
    [payload],
  );
  const [shown, setShown] = React.useState<number | null>(null);
  const onImage = React.useCallback(
    (src: string) => {
      const i = pictures.findIndex((p) => p.raw === src);
      setShown(i < 0 ? 0 : i);
    },
    [pictures],
  );

  // ---- WHERE THE READER IS: the contents' current entry + progress ----
  const {
    at: readAt,
    progress,
    viewH,
    viewTop,
  } = useReadingPosition(bodyRef, [rendered, current]);
  const [tocPinned, setTocPinned] = usePinned();

  const headings = payload?.headings ?? [];
  const toc = headings.filter((h) => h.level >= 2 && h.level <= 3);
  const prefix = current ? `art-${current.slice(0, 8)}-` : "art-";

  if (!artifactIds.length) {
    return (
      <div className="art-reader art-empty">
        <p>No artifact is linked to this flow yet.</p>
        <p className="art-muted">
          Link one in the inspector (Reader), or pass `artifacts` to
          flow_designer_save.
        </p>
      </div>
    );
  }

  return (
    <div
      ref={coReaderRef}
      data-okuro-members="button, [role=tab]"
      className={"art-reader" + (standalone ? " art-standalone" : "")}
      data-brand={payload?.brand.scoped ? payload.brand.kit : undefined}
      data-testid="artifact-reader"
      aria-busy={!payload || !ready}
    >
      {(artifactIds.length > 1 || onClose) && (
        <div className="art-tabs" role="tablist" aria-label="Linked artifacts">
          {artifactIds.map((id) => {
            const d = data[id];
            const title = d && !("error" in d) ? d.artifact.title : null;
            return (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={id === current}
                className="art-tab"
                title={title || id}
                onClick={() => setTab(id)}
              >
                {title || id.slice(0, 8)}
              </button>
            );
          })}
          {onClose && (
            <button
              type="button"
              className="art-close"
              aria-label="Close the reader"
              title="Close the reader"
              onClick={onClose}
            >
              ×
            </button>
          )}
        </div>
      )}

      {notice}
      {doc && "error" in doc && (
        <div className="art-error" role="alert">
          This artifact could not be loaded ({doc.error}).
        </div>
      )}
      {!doc && <div className="art-loading">Loading…</div>}

      {payload && (
        <div className="art-scroll" ref={bodyRef}>
          <header className="art-masthead">
            {/* The brand's own colour, as the engine resolves the BRAND ground
                (data-branded) on the app's ground. A stripe, never a text
                ground: measured on kit "standard" in light, its brand pair is
                1.76:1 — fine for a colour field, unreadable under a title. */}
            {/* only an artifact with a brand of its own shows one: the app's
                own kit is not news on every document */}
            {payload.brand.source === "project" && (
              <div
                className="art-brandbar"
                data-branded=""
                aria-hidden="true"
              />
            )}
            <div className="art-kicker">
              <span>{payload.artifact.kind || "artifact"}</span>
              {payload.artifact.project && (
                <span>{payload.artifact.project}</span>
              )}
              {payload.artifact.created_at && (
                <span>{fmtDate(payload.artifact.created_at)}</span>
              )}
            </div>
            <h1 className="art-title">
              {payload.artifact.title || "Untitled artifact"}
            </h1>
            {payload.artifact.summary && (
              <p className="art-summary">{payload.artifact.summary}</p>
            )}
          </header>
          <div className="art-meta">
            {payload.brand.source === "project" && (
              <span title={`design system: ${payload.brand.kit}`}>
                {`Brand: ${payload.brand.brand_name || payload.brand.brand_id} (${payload.brand.kit})`}
              </span>
            )}
            {flowId && !standalone && current && (
              <a
                href={readerHref(flowId, current)}
                target="_blank"
                rel="noopener noreferrer"
              >
                Open on its own
              </a>
            )}
            {payload.brand.flags.length > 0 && (
              <details className="art-flags">
                <summary>
                  {payload.brand.flags.length} contrast note
                  {payload.brand.flags.length === 1 ? "" : "s"}
                </summary>
                <ul>
                  {payload.brand.flags.map((f) => (
                    <li key={f}>{f}</li>
                  ))}
                </ul>
              </details>
            )}
          </div>
          {payload.successor && (
            <div className="art-notice" role="note">
              Showing the newer version of this report (
              {payload.successor.slice(0, 8)}) — the flow still links the
              earlier one until the two are brought in step.
            </div>
          )}

          <div className="art-layout">
            {/* the text's column: tables measure their breakout against IT
                (a container), never against the pinned contents beside it */}
            <div className="art-col">
              <article className="art-body" ref={articleRef}>
                <div
                  ref={markRef}
                  className="art-sec-mark"
                  aria-hidden="true"
                  data-testid="art-sec-mark"
                  hidden
                />
                <React.Suspense
                  fallback={<div className="art-loading">Rendering…</div>}
                >
                  <ArtifactMarkdown
                    markdown={payload.artifact.body}
                    title={payload.artifact.title}
                    blocks={payload.blocks}
                    prefix={prefix}
                    onImage={onImage}
                    onAnchor={onAnchor}
                    nodeCount={onPickSection ? nodeCount : undefined}
                    onHeading={onPickSection ? onHeading : undefined}
                  />
                </React.Suspense>
              </article>
            </div>
            {toc.length > 2 && (
              <ReaderContents
                toc={toc}
                at={readAt}
                progress={progress}
                viewH={viewH}
                viewTop={viewTop}
                pinned={tocPinned}
                onPin={setTocPinned}
                nodeCount={onPickSection ? nodeCount : undefined}
                onNodes={onHeading}
                onGo={(slug) => scrollTo(slug)}
                hrefPrefix={prefix}
              />
            )}
          </div>
        </div>
      )}

      {shown !== null && pictures.length > 0 && (
        <React.Suspense fallback={null}>
          <PictureSetLightbox
            pictures={pictures.map((p) => ({ src: p.src, name: p.name }))}
            start={shown}
            onClose={() => setShown(null)}
            title={payload?.artifact.title || undefined}
          />
        </React.Suspense>
      )}
    </div>
  );
}
