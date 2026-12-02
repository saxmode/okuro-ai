// SPDX-License-Identifier: Apache-2.0
/**
 * THE PHONE FORM OF THE FRAME — option A, ruled by the owner 2026-09-25.
 *
 * WHY IT EXISTS. The five-bar plane has no phone reading: measured at 390x844,
 * every one of the 32 leaves rendered 0px of content with the panel open and
 * 20-36px with it collapsed (artifact ffa184b2).
 *
 * WHAT IT IS — the owner's second round, same day: *"the footer should serve
 * both levels … bottom up all the way. blob needs to show on top right instead
 * of the burger menu. bottom bar needs to autohide on scroll."*
 *
 *   top right   the pulse blob, floating; a tap opens the panel (activity,
 *               actions, pins, briefs)
 *   middle      the addressed leaf, full width and full height — the scroller
 *   bottom      BOTH navigation levels, thumb-reachable: the active topic's
 *               leaves as one scrollable chip row, then the five topics. The
 *               two ride together and hide together on scroll.
 *
 * ONE IA, ONE ADDRESS LAYER, ONE LEAF REGISTRY — NOTHING IS FORKED. This reads
 * `IA`, resolves with `resolveEntry`, canonicalises the way `App` does,
 * remembers leaves the same way, renders `LeafView` from the same registry and
 * publishes titles through the same `PageTitleProvider` / `PlateTitle` channel
 * into a slot carrying the same id. A leaf cannot tell which frame it is in,
 * except by its size.
 *
 * WHAT IT DOES NOT DO: the desktop laws (five bars mounted, two-pane windowed
 * slide, rail geometry) are laws of the PLANE, and there is no plane here. One
 * leaf is mounted at a time; a topic change slides it in from the side its
 * topic sits on, in CSS, keyed off `data-dir`.
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router";
import { Moon, Plus, RotateCw, Search, Sun } from "lucide-react";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { FeedbackButton } from "@/components/review/feedback-button";
import { ReadAloudButton } from "@/components/voice/read-aloud-button";
import { HealthBell, HealthCount } from "@/components/system-health";
import { OPEN_COMMAND_PALETTE_EVENT } from "@/components/ui/command-palette";
import { applyThemeMode, currentThemeMode, type ThemeMode } from "@/lib/theme";
import { IA, leafTitle, type TopicId } from "../ia";
import { LEAF_ICONS, TOPIC_ICONS } from "../icons";
import { mergeHash, pathFor, pathWithView, resolveEntry } from "../routes";
import { loadLastLocation, loadRemembered, rememberLeaf, rememberLocation } from "../state";
import { hardResetAndReload } from "../lib/hard-reset";
import { LeafView } from "../components/LeafView";
import { CONFIG_FAB_MOUNT, ConfigFab, FRAME_OVERLAY_MOUNT, PageTitleProvider, PlateTitle, slotId } from "../components/PageTitle";
import { useCornerActions } from "../components/Corner";
import { PhoneChatDoor } from "../chat/PhoneChatDoor";
import { usePhonePeek } from "../chat/peek";
import { Blob } from "../components/Blob";
import { Sidebar } from "../components/Sidebar";
import { useTapAssist } from "./useTapAssist";
import { pageKeys } from "../chat/manual";
import { sectionSlugs } from "../views/sections";
import { AppWindowEdges } from "@/components/shell/window-chrome";

/**
 * EVERY LEAF IN IA ORDER, as one line — the order a swipe walks.
 *
 * The owner, 2026-09-25: *"swipe left and right, stays in the section until
 * the last element, then moves to the next section."* So a swipe steps the
 * LEAF, and a section boundary is just the step after a section's last leaf:
 * the next section's FIRST leaf going forward, the previous section's LAST
 * leaf going back. START's first leaf and SYSTEM's last are the two ends.
 */
export function leafLine(): { topic: TopicId; leaf: number }[] {
  return IA.flatMap((t) => t.kids.map((_, leaf) => ({ topic: t.id, leaf })));
}

/** The leaf one swipe away, or null at either end of the line. */
export function swipeTarget(
  topic: TopicId,
  leaf: number,
  delta: 1 | -1,
): { topic: TopicId; leaf: number } | null {
  const line = leafLine();
  const at = line.findIndex((x) => x.topic === topic && x.leaf === leaf);
  return at < 0 ? null : (line[at + delta] ?? null);
}

/** Scroll distance, in px, a direction has to hold before the footer reacts. */
const HIDE_THRESHOLD = 12;

/** Which side the incoming leaf slides in from — `data-dir` in phone.css. */
type Dir = "next" | "prev" | "same";

export function PhoneShell() {
  const { pathname, search, hash, state: locationState } = useLocation();
  const navigate = useNavigate();

  // Same resolution, same inputs, same memoisation key as `App`.
  const resolved = useMemo(
    () => resolveEntry(pathname, loadRemembered(), search, loadLastLocation()),
    [pathname, search],
  );
  const activeIndex = Math.max(0, IA.findIndex((t) => t.id === resolved.topic));
  const topic = IA[activeIndex] ?? IA[0]!;
  const leafIndex = resolved.leafIndex;
  const leafSlug = (topic.kids[leafIndex] ?? topic.kids[0] ?? "").toLowerCase();

  // Remember where we are — `App`'s effect, verbatim in meaning.
  useEffect(() => {
    if (!resolved.redirect) {
      rememberLeaf(resolved.topic, resolved.leafIndex);
      rememberLocation(pathname + search);
    }
  }, [resolved.redirect, resolved.topic, resolved.leafIndex]);

  // Canonicalise an incomplete address — `App`'s effect, and a passive effect
  // for `App`'s reason (F10: BrowserRouter subscribes in a layout effect).
  useEffect(() => {
    if (resolved.redirect) {
      navigate(mergeHash(resolved.redirect, hash), { replace: true, state: locationState });
    }
  }, [resolved.redirect, hash, locationState, navigate]);

  /* THE DIRECTION OF THE LAST TOPIC CHANGE, for the slide-in. Computed during
     render from the previous committed index, so the key change and the
     direction land in the same commit. */
  // Position on the whole leaf line, so a leaf change inside a section slides
  // the same way a section change does — which is what a swipe produces.
  const position = leafLine().findIndex((x) => x.topic === topic.id && x.leaf === leafIndex);
  /* THE PREVIOUS POSITION IS STATE, ADJUSTED DURING RENDER — React's own
     "adjusting state when a prop changes" (react.dev, You Might Not Need an
     Effect). It was a ref, read during render and written in an effect, which
     is the one shape that cannot deliver what the paragraph above asks for:
     the write landed a commit after the key change. A render-phase update
     re-runs THIS function before React descends into the children, so the
     direction and the new leaf still reach the DOM together. `dir` travels
     with the position, because the second pass compares a position with
     itself and would otherwise report "same". */
  const [slide, setSlide] = useState<{ pos: number; dir: Dir }>({ pos: position, dir: "same" });
  let dir: Dir = slide.dir;
  if (slide.pos !== position) {
    dir = position > slide.pos ? "next" : "prev";
    setSlide({ pos: position, dir });
  }

  const go = useCallback(
    (topicIndex: number, leaf?: number) => {
      const t = IA[topicIndex];
      if (!t) return;
      navigate(pathFor(t.id, leaf ?? loadRemembered()[t.id] ?? 0));
    },
    [navigate],
  );

  // Every leaf change starts at its top.
  const mainRef = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    mainRef.current?.scrollTo({ top: 0 });
  }, [resolved.topic, leafIndex]);

  // The active chip scrolls into view — a topic with 7-8 leaves overflows.
  const chipsRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = chipsRef.current?.querySelector<HTMLElement>("[aria-current=page]");
    el?.scrollIntoView({ block: "nearest", inline: "center" });
  }, [resolved.topic, leafIndex]);

  const footHidden = useAutoHideFooter(mainRef, `${resolved.topic}/${leafIndex}`);

  // A tap on empty space goes to the control whose 44px zone holds it (C6).
  useTapAssist(mainRef);

  // A horizontal swipe walks the leaf line — see `swipeTarget`.
  const leafRef = useRef<HTMLDivElement>(null);
  const swipeTo = useCallback(
    (delta: 1 | -1) => swipeTarget(topic.id, leafIndex, delta),
    [topic.id, leafIndex],
  );
  useSectionSwipe(mainRef, leafRef, swipeTo, (to) => navigate(pathFor(to.topic, to.leaf)));

  /* THE PANEL CLOSES ON A NEW ADDRESS — a pin, a brief or a topic tapped
     inside it navigates, and a sheet left standing over the next leaf is a
     trap. Same render-phase adjust as the direction above, for the same
     reason: a passive effect runs after the paint, so the reset arrived one
     commit after the new leaf. The inner `if` keeps it cheap — the address is
     recorded only when it actually moved, and the extra pass is this
     function's body, not a second commit. */
  const [panelOpen, setPanelOpen] = useState(false);
  const [panelAt, setPanelAt] = useState(pathname);
  if (panelAt !== pathname) {
    setPanelAt(pathname);
    if (panelOpen) setPanelOpen(false);
  }

  const onSelectView = useCallback(
    (v: number) => {
      const target = pathWithView(topic.id, leafIndex, v, search);
      // `App`'s duplicate-activation guard, for the same Radix Tabs reason.
      if (target === window.location.pathname + window.location.search) return;
      navigate(target);
    },
    [navigate, topic.id, leafIndex, search],
  );

  const leafIcons = LEAF_ICONS[topic.id];
  // The chat is down at its peek while okuro works on the page (shell/chat/
  // peek.ts): the peek takes the bottom edge, so the footer steps aside.
  const chatPeek = usePhonePeek().lowered;

  return (
    <div
      className="ph"
      data-topic={topic.id}
      {...(footHidden && !panelOpen ? { "data-foot-hidden": "" } : {})}
      {...(panelOpen ? { "data-panel-open": "" } : {})}
      {...(chatPeek ? { "data-chat-peek": "" } : {})}
    >
      <a href="#main-content" className="skip-link">
        Skip to content
      </a>
      {/* The desktop window's resize edges, phone layout (todo 5f8dc4e8). */}
      <AppWindowEdges phone />

      <main className="ph-main" ref={mainRef}>
        {/* THE KEY IS THE ADDRESS OF THE LEAF, so a leaf change remounts the
            slide wrapper and replays its entry animation; a detail id or a
            `?view=` change inside one leaf does not. */}
        <div className="ph-leaf" ref={leafRef} key={`${topic.id}/${leafSlug}`} data-dir={dir}>
          <PageTitleProvider owner={leafIndex}>
            {/* THE SLOT CARRIES THE DESKTOP SLOT'S ID, so `PlateTitle` portals
                the leaf's `<h1>`, its search/sort/filter/add and its detail back
                arrow here exactly as it does into the plate. */}
            <div className="ph-title c-slot" id={slotId(topic.id)} data-on="" />
            {/* okuro lands on this heading to show the page (shell/chat/manual.ts). */}
            <PlateTitle
              fallback={leafTitle(topic, leafIndex)}
              topic={topic.id}
              targets={pageKeys(topic.id, leafSlug, resolved.id ? null : sectionSlugs(topic.id, leafSlug)[resolved.viewIndex] ?? null)}
            />
            <ConfigFab active />
            <div className="c-panes" id="main-content">
              <div className="pane" data-on="">
                <LeafView
                  topic={topic.id}
                  leaf={leafSlug}
                  id={resolved.id}
                  view={resolved.viewIndex}
                  onSelectView={onSelectView}
                />
              </div>
            </div>
          </PageTitleProvider>
        </div>
      </main>

      {/* BOTH LEVELS, BOTTOM UP: leaves directly above topics, so the second
          tap of any route is one row up from the first. It floats over the page
          (position absolute): marked as the shell's screen overlay, so a canvas
          fit and a page's Dock keep clear of it, as of the desktop corner plate. */}
      <footer className="ph-foot" data-screen-overlay>
        <nav className="ph-chips" ref={chipsRef} aria-label={`${topic.label} pages`}>
          {topic.kids.map((k, i) => {
            const Icon = leafIcons[i];
            return (
              <button
                key={k}
                type="button"
                className="ph-chip sh-ctl"
                aria-current={i === leafIndex ? "page" : undefined}
                onClick={() => go(activeIndex, i)}
              >
                {Icon ? <Icon aria-hidden="true" /> : null}
                <span>{topic.titles[i] ?? k}</span>
              </button>
            );
          })}
        </nav>
        <nav className="ph-tabs" aria-label="Topics">
          {/* THE BLOB IS THE PANEL'S DOOR, AND THE FIRST ELEMENT OF THE BAR —
              the owner, 2026-09-25: "position it as the first element on the
              bottom bar". The same engine-driven `Blob` the desktop side panel
              mounts; a real button around it, because the blob itself is
              decorative and takes no role. No plate of its own: it sits on the
              footer's ground, so there is no second surface to go white. */}
          <button
            type="button"
            className="ph-tab ph-blob sh-ctl"
            aria-label="Open panel — activity, actions, pins and briefs"
            aria-expanded={panelOpen}
            onClick={() => setPanelOpen(true)}
          >
            <Blob />
            {/* The panel holds the health bell, so its door carries the count:
                the closed phone frame has no other bottom glyph to show it. */}
            <HealthCount />
          </button>
          {IA.map((t, i) => {
            const Icon = TOPIC_ICONS[t.id];
            return (
              <button
                key={t.id}
                type="button"
                className="ph-tab sh-ctl"
                aria-current={i === activeIndex ? "true" : undefined}
                onClick={() => (i === activeIndex ? go(i, 0) : go(i))}
              >
                <Icon aria-hidden="true" />
                <span>{t.label}</span>
              </button>
            );
          })}
        </nav>
      </footer>

      {/* The leaf's config opener lands here, OUTSIDE `.ph-main`: it rides the
          footer's state (`--sh-overlay-bottom`), never the leaf's scroll. */}
      <div className="sh-fab-mount" id={CONFIG_FAB_MOUNT} />
      {/* The frame's overlay layer (`FRAME_OVERLAY_MOUNT`) — see App.tsx. */}
      <div className="sh-overlay-mount" id={FRAME_OVERLAY_MOUNT} />

      <PanelSheet open={panelOpen} onOpenChange={setPanelOpen} />
    </div>
  );
}

/**
 * A HORIZONTAL SWIPE WALKS THE LEAF LINE — through a section's leaves, then
 * over into the next section (`swipeTarget`). The leaf follows the finger, and
 * commits past 80px (or a quick flick past 40px); otherwise it springs back.
 * At the two ends of the line it only gives a little, so the edge is felt
 * rather than hit.
 *
 * THE GESTURE YIELDS TO ANYTHING THAT OWNS HORIZONTAL MOTION ITSELF. The owner,
 * 2026-09-25: *"generally sliders do not work if the horizontal swiping is
 * activated"*. NOT REPRODUCED in Chromium under real (CDP) touch: the one
 * slider touchable at phone width (voice Pace, a native range) and every wide
 * table work with the frame on. But the earlier list knew text entry,
 * canvases and scrollers and NOTHING about a widget that drags itself — a
 * kit slider (`role="slider"` on a `touch-action:none` track) would have been
 * swiped away. The class is "a widget that handles its own horizontal drag",
 * so the answer is signals every such widget gives off, not a list:
 *
 *   STATIC, on the touched element and its ancestors up to the leaf:
 *   - `touch-action` that withholds horizontal pan (`none`, `pan-y`, …) — the
 *     platform's own way of saying "I take this gesture". Radix Slider's track,
 *     React Flow, the notes draw canvas all declare it.
 *   - an ARIA drag role — slider, scrollbar, a valued separator (a splitter) —
 *     or `draggable`
 *   - a real horizontal scroller — `overflow-x` auto/scroll AND wider than its box
 *   - text entry — input (a native range included), textarea, contenteditable
 *   - a `<canvas>`, React Flow, or an explicit `data-no-swipe`
 *
 * `touch-action` IS THE GENERIC ONE, and not by convenience: on a touch screen a
 * widget that drags horizontally only works at all if it withholds pan-x from
 * the browser — otherwise the browser takes the pan and cancels the pointer. So
 * every working touch drag widget already carries the signal.
 *
 * POINTER CAPTURE WAS TRIED AS A BACKSTOP AND IS WRONG ON TOUCH: the platform
 * captures every touch pointer to its target implicitly on press, so
 * `gotpointercapture` fires for every gesture and the swipe never ran (traced
 * under real CDP touch input, 2026-09-25).
 *
 * DIRECTION IS LOCKED ONCE, on the first 10px: a gesture that starts vertical is
 * a scroll for its whole life and never moves the leaf.
 */
function useSectionSwipe(
  mainRef: React.RefObject<HTMLElement | null>,
  leafRef: React.RefObject<HTMLElement | null>,
  targetOf: (delta: 1 | -1) => { topic: TopicId; leaf: number } | null,
  onStep: (to: { topic: TopicId; leaf: number }) => void,
): void {
  const stepRef = useRef(onStep);
  const targetRef = useRef(targetOf);
  /* THE CALLBACKS ARE REFRESHED AFTER THE COMMIT, NOT DURING RENDER. Both
     change identity on every render (they close over the leaf index), and the
     listeners below must NOT be torn down for that: re-subscribing resets
     `x0`, `lock` and `tracking`, so a gesture in flight would be dropped
     mid-swipe. An effect with no dependency array is the sanctioned form of
     the latest-callback ref — a touch handler can only fire after a commit,
     so it never reads a stale one. */
  useEffect(() => {
    stepRef.current = onStep;
    targetRef.current = targetOf;
  });

  useEffect(() => {
    const main = mainRef.current;
    if (!main) return;
    let x0 = 0, y0 = 0, t0 = 0, dx = 0;
    let lock: "x" | "y" | null = null;
    let blocked = false;
    let tracking = false;

    // A leftward drag (d < 0) brings in what lies to the RIGHT: the next leaf.
    const targetFor = (d: number) => targetRef.current(d < 0 ? 1 : -1);
    const canGo = (d: number) => targetFor(d) !== null;
    const setX = (px: number, animate: boolean) => {
      const leaf = leafRef.current;
      if (!leaf) return;
      leaf.style.transition = animate ? "transform 200ms ease-out" : "none";
      leaf.style.transform = px ? `translateX(${px}px)` : "";
    };

    const onStart = (e: TouchEvent) => {
      if (e.touches.length !== 1) {
        tracking = false;
        return;
      }
      const t = e.touches[0]!;
      x0 = t.clientX;
      y0 = t.clientY;
      t0 = e.timeStamp;
      dx = 0;
      lock = null;
      tracking = true;
      blocked = swipeBlocked(e.target as Element | null, main);
    };
    const onMove = (e: TouchEvent) => {
      if (!tracking || blocked) return;
      const t = e.touches[0];
      if (!t) return;
      const mx = t.clientX - x0;
      const my = t.clientY - y0;
      if (lock === null) {
        if (Math.abs(mx) < 10 && Math.abs(my) < 10) return;
        lock = Math.abs(mx) > Math.abs(my) * 1.3 ? "x" : "y";
      }
      if (lock !== "x") return;
      dx = mx;
      setX(dx * (canGo(dx) ? 0.6 : 0.15), false);
    };
    const onEnd = (e: TouchEvent) => {
      if (!tracking) return;
      tracking = false;
      if (blocked || lock !== "x") return;
      const dist = Math.abs(dx);
      const speed = dist / Math.max(1, e.timeStamp - t0);
      const to = targetFor(dx);
      if (to && (dist > 80 || (dist > 40 && speed > 0.5))) {
        // The leaf is replaced by the incoming one, which slides in from the
        // side it lives on (`data-dir`); this one needs no exit animation.
        setX(0, false);
        stepRef.current(to);
      } else {
        setX(0, true);
      }
    };
    const onCancel = () => {
      if (tracking && lock === "x") setX(0, true);
      tracking = false;
    };

    main.addEventListener("touchstart", onStart, { passive: true });
    main.addEventListener("touchmove", onMove, { passive: true });
    main.addEventListener("touchend", onEnd, { passive: true });
    main.addEventListener("touchcancel", onCancel, { passive: true });
    return () => {
      main.removeEventListener("touchstart", onStart);
      main.removeEventListener("touchmove", onMove);
      main.removeEventListener("touchend", onEnd);
      main.removeEventListener("touchcancel", onCancel);
    };
  }, [mainRef, leafRef]);
}

/** ARIA roles whose widget is dragged along an axis. */
const DRAG_ROLES = new Set(["slider", "scrollbar"]);

/** True when the touched element, or an ancestor inside `stop`, owns horizontal motion. */
export function swipeBlocked(target: Element | null, stop: Element): boolean {
  for (let el: Element | null = target; el && el !== stop; el = el.parentElement) {
    const role = el.getAttribute("role");
    if (role && DRAG_ROLES.has(role)) return true;
    // A separator with a value is a splitter the user drags.
    if (role === "separator" && el.hasAttribute("aria-valuenow")) return true;
    if (el.getAttribute("draggable") === "true") return true;
    if (el.classList.contains("react-flow") || el.hasAttribute("data-no-swipe")) return true;
    if (el.tagName === "CANVAS") return true;
    const cs = getComputedStyle(el);
    // "I take horizontal pans myself": any touch-action that is not a default
    // and does not grant pan-x to the browser.
    const ta = cs.touchAction;
    if (ta && ta !== "auto" && ta !== "manipulation" && !ta.includes("pan-x")) return true;
    if (el instanceof HTMLElement) {
      if (el.isContentEditable) return true;
      if (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT") return true;
      if ((cs.overflowX === "auto" || cs.overflowX === "scroll") && el.scrollWidth > el.clientWidth + 1) {
        return true;
      }
    }
  }
  return false;
}

/**
 * THE FOOTER HIDES ON THE WAY DOWN AND COMES BACK ON THE WAY UP.
 *
 * Shown again, whatever the direction:
 *   - at the top of the leaf (nothing to read under it yet)
 *   - at the very end (the last row must not stay covered)
 *   - on every leaf change (`resetKey`)
 * Hidden, whatever the scroll:
 *   - while a text field or editor has focus — on a phone that is the keyboard
 *     being up, and the footer would sit on top of what is being typed. This is
 *     what makes NOTES writable: its editor is a contenteditable.
 *
 * Scroll is read on `.ph-main`, the one scroller. A leaf with its own inner
 * scroller (the notes editor, a chat transcript) never moves `.ph-main`, so its
 * footer stays put — which is correct: there is nothing under it to reveal.
 */
function useAutoHideFooter(ref: React.RefObject<HTMLElement | null>, resetKey: string): boolean {
  const [scrollHidden, setScrollHidden] = useState(false);
  const [typing, setTyping] = useState(false);

  /* THE NEW LEAF ARRIVES WITH ITS FOOTER SHOWING, in the leaf's own commit.
     This was an effect, and a passive effect runs after the paint, so the
     reset reached the DOM one commit behind the leaf it belongs to. Same
     render-phase adjust as the shell's slide direction. */
  const [shownFor, setShownFor] = useState(resetKey);
  if (shownFor !== resetKey) {
    setShownFor(resetKey);
    if (scrollHidden) setScrollHidden(false);
  }

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    let last = el.scrollTop;
    let travel = 0;
    const onScroll = () => {
      const y = el.scrollTop;
      const atTop = y <= HIDE_THRESHOLD;
      const atEnd = y + el.clientHeight >= el.scrollHeight - 2;
      const delta = y - last;
      last = y;
      if (atTop || atEnd) {
        travel = 0;
        setScrollHidden(false);
        return;
      }
      // Travel accumulates per direction, so a jitter of a few px either way
      // does not flicker the footer.
      travel = Math.sign(delta) === Math.sign(travel) ? travel + delta : delta;
      if (travel > HIDE_THRESHOLD) setScrollHidden(true);
      else if (travel < -HIDE_THRESHOLD) setScrollHidden(false);
    };
    el.addEventListener("scroll", onScroll, { passive: true });
    return () => el.removeEventListener("scroll", onScroll);
  }, [ref]);

  useEffect(() => {
    const editable = (t: EventTarget | null) => {
      const el = t as HTMLElement | null;
      if (!el || !el.closest?.(".ph-main")) return false;
      if (el.isContentEditable) return true;
      if (el.tagName === "TEXTAREA") return true;
      if (el.tagName !== "INPUT") return false;
      const type = (el as HTMLInputElement).type;
      return !["button", "checkbox", "radio", "range", "submit", "reset", "file", "color"].includes(type);
    };
    const onIn = (e: FocusEvent) => setTyping(editable(e.target));
    const onOut = (e: FocusEvent) => {
      if (!editable(e.relatedTarget)) setTyping(false);
    };
    document.addEventListener("focusin", onIn);
    document.addEventListener("focusout", onOut);
    return () => {
      document.removeEventListener("focusin", onIn);
      document.removeEventListener("focusout", onOut);
    };
  }, []);

  return scrollHidden || typing;
}

/**
 * THE PANEL — THE DESKTOP SIDE PANEL ITSELF, IN A BOTTOM SHEET.
 *
 * The owner, 2026-09-25: *"onclick on blob: bottom sheet up, blob animates
 * bigger towards the center and the sheet needs to look and behave like the
 * desktop sidepanel."*
 *
 * SO IT IS NOT A LOOK-ALIKE, IT IS `Sidebar`. The same component the desktop
 * frame mounts — head with the arrow and the wordmark, the blob, the rotating
 * quote, the one-at-a-time rows (daily briefs, messages, activity), the pinned
 * row with its picker and the agent meter — so it cannot drift from the
 * desktop panel: there is only one. Its collapse arrow closes the sheet.
 *
 * THE BLOB FLIES. The bar's blob and the panel's blob are two engines on two
 * canvases, and the flight makes them read as one: on open, the panel's blob
 * starts at the bar blob's box and grows into the centre of the sheet while the
 * sheet rises; on close it shrinks back into the bar. The bar blob is hidden
 * while the panel is open, so only one is ever visible.
 *
 * THE CORNER'S ACTIONS RIDE AT THE FOOT — search, create task, appearance, hard
 * refresh, feedback — where the desktop keeps them: bottom right. The window
 * controls do not come: a phone has no window.
 *
 * DRAG DOWN CLOSES, the way every bottom sheet does, once the panel is scrolled
 * to its top.
 */
const PANEL_MS = 380;
const PANEL_EASE = "cubic-bezier(0.32, 0.72, 0, 1)";

function PanelSheet({ open, onOpenChange }: { open: boolean; onOpenChange(o: boolean): void }) {
  const { onAddTask } = useCornerActions();
  const [appearance, setAppearance] = useState<ThemeMode>(currentThemeMode);
  const contentRef = useRef<HTMLDivElement>(null);
  const close = useCallback(() => onOpenChange(false), [onOpenChange]);
  // CLOSE, THEN OPEN AN OVERLAY. The sheet is a modal Radix dialog: its focus
  // trap and the aria-hidden it puts on the rest of the page stay until its
  // 300ms exit animation ends, not when `open` turns false. An overlay opened
  // in the same click was painted under that modality — the feedback textarea's
  // autofocus was pulled back into the sheet (measured: focus ended on the
  // panel's close button, typing went nowhere). So the overlay's `open` waits
  // for `onCloseAutoFocus`, which Radix fires as the trap unmounts.
  // FOCUS GOES TO THE SHEET'S DOOR FIRST. The overlay's trigger left with the
  // sheet, and Radix returns focus only to a `Dialog.Trigger`, which the blob
  // tab is not — so without this the overlay recorded <body> as `before` and
  // Escape left focus nowhere (measured). The blob tab is the control that
  // leads back to the trigger; the overlay records it and hands focus back.
  const afterClose = useRef<(() => void) | null>(null);
  const closeThen = useCallback(
    (next: () => void) => {
      afterClose.current = next;
      close();
    },
    [close],
  );
  // EVERY close lands on the blob tab, not only a close-then-open. Radix's own
  // return target is whatever held focus before the sheet opened — the bar blob,
  // which is hidden while the sheet is up — so an arrow/swipe close left focus
  // on <body> (measured 2026-10-07). The blob tab is the door back in.
  const onCloseAutoFocus = useCallback((event: Event) => {
    const next = afterClose.current;
    afterClose.current = null;
    const door = document.querySelector<HTMLElement>(".ph-tabs .ph-blob");
    if (door) {
      event.preventDefault();
      door.focus({ preventScroll: true });
    }
    next?.();
  }, []);

  // The flight, both ways. Runs after the sheet has mounted (open) or while it
  // is still mounted and animating out (close) — Radix keeps it for its exit.
  useLayoutEffect(() => {
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    if (reduced) return;
    let raf = 0;
    const fly = () => {
      const sheet = contentRef.current;
      const target = sheet?.querySelector<HTMLElement>(".sb-blob");
      const source = document.querySelector<HTMLElement>(".ph-tabs .ph-blob .sb-blob");
      if (!sheet || !target || !source) {
        if (open) raf = requestAnimationFrame(fly);
        return;
      }
      const s = source.getBoundingClientRect();
      const t = target.getBoundingClientRect();
      // The sheet is itself translating while this runs; measure the target
      // where it will REST — the sheet's resting top is the viewport bottom
      // minus its height.
      const sheetBox = sheet.getBoundingClientRect();
      const lift = sheetBox.top - (window.innerHeight - sheetBox.height);
      const ty = t.top - lift;
      const dx = s.left + s.width / 2 - (t.left + t.width / 2);
      const dy = s.top + s.height / 2 - (ty + t.height / 2);
      const k = s.width / t.width;
      const small = `translate(${dx}px, ${dy}px) scale(${k})`;
      target.animate(
        open
          ? [{ transform: small }, { transform: "translate(0, 0) scale(1)" }]
          : [{ transform: "translate(0, 0) scale(1)" }, { transform: small }],
        { duration: PANEL_MS, easing: PANEL_EASE, fill: open ? "none" : "forwards" },
      );
    };
    raf = requestAnimationFrame(fly);
    return () => cancelAnimationFrame(raf);
  }, [open]);

  // Drag down to close, from the top of the panel's scroll.
  useEffect(() => {
    if (!open) return;
    let el: HTMLElement | null = null;
    let y0 = 0, dy = 0, dragging = false, lock: "y" | "x" | null = null, x0 = 0;
    const onStart = (e: TouchEvent) => {
      el = contentRef.current;
      if (!el || e.touches.length !== 1 || el.scrollTop > 0) return;
      y0 = e.touches[0]!.clientY;
      x0 = e.touches[0]!.clientX;
      dy = 0;
      lock = null;
      dragging = true;
    };
    const onMove = (e: TouchEvent) => {
      if (!dragging || !el) return;
      const t = e.touches[0];
      if (!t) return;
      const my = t.clientY - y0, mx = t.clientX - x0;
      if (lock === null) {
        if (Math.abs(my) < 8 && Math.abs(mx) < 8) return;
        lock = my > 0 && Math.abs(my) > Math.abs(mx) ? "y" : "x";
      }
      if (lock !== "y") return;
      dy = Math.max(0, my);
      el.style.transition = "none";
      el.style.transform = `translateY(${dy}px)`;
    };
    const onEnd = () => {
      if (!dragging || !el) return;
      dragging = false;
      if (lock !== "y") return;
      if (dy > 100) {
        close();
      } else {
        el.style.transition = `transform 200ms ${PANEL_EASE}`;
        el.style.transform = "";
      }
    };
    const doc = document;
    doc.addEventListener("touchstart", onStart, { passive: true });
    doc.addEventListener("touchmove", onMove, { passive: true });
    doc.addEventListener("touchend", onEnd, { passive: true });
    return () => {
      doc.removeEventListener("touchstart", onStart);
      doc.removeEventListener("touchmove", onMove);
      doc.removeEventListener("touchend", onEnd);
    };
  }, [open, close]);

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        ref={contentRef}
        side="bottom"
        showCloseButton={false}
        className="ph-panel"
        onPointerDownOutside={close}
        onCloseAutoFocus={onCloseAutoFocus}
      >
        <SheetTitle className="sr-only">okuro panel</SheetTitle>
        <SheetDescription className="sr-only">
          Pulse, quote, daily briefs, pinned pages, agent activity and actions
        </SheetDescription>
        <div className="ph-panel-grip" aria-hidden="true" />
        {/* THE DESKTOP PANEL, UNCHANGED. `collapsed` is only its toggle's label
            and pressed state; the arrow is the sheet's close. */}
        <Sidebar collapsed={false} onToggle={close} />
        <div className="ph-panel-actions" role="toolbar" aria-label="Actions">
          <button
            type="button"
            className="hit sh-ctl"
            aria-label="Search okuro"
            onClick={() => {
              close();
              window.dispatchEvent(new Event(OPEN_COMMAND_PALETTE_EVENT));
            }}
          >
            <Search aria-hidden="true" />
          </button>
          {onAddTask ? (
            <button
              type="button"
              className="hit sh-ctl"
              aria-label="Create new task"
              onClick={() => {
                close();
                onAddTask();
              }}
            >
              <Plus aria-hidden="true" />
            </button>
          ) : null}
          <button
            type="button"
            className="hit sh-ctl"
            aria-label={`Switch to ${appearance === "dark" ? "light" : "dark"} appearance`}
            aria-pressed={appearance === "light"}
            onClick={() => {
              const next: ThemeMode = appearance === "dark" ? "light" : "dark";
              applyThemeMode(next);
              setAppearance(next);
            }}
          >
            {appearance === "dark" ? <Moon aria-hidden="true" /> : <Sun aria-hidden="true" />}
          </button>
          <button
            type="button"
            className="hit sh-ctl"
            aria-label="Hard refresh — clear caches and reload"
            onClick={() => void hardResetAndReload()}
          >
            <RotateCw aria-hidden="true" />
          </button>
          {/* Both glyphs close the sheet and open their panel once it is gone
              (`closeThen`): it is modal, so a panel opened over it is painted
              behind it and inert. Their panels' state
              lives above the sheet (`FeedbackHost` in Frame, `SystemHealth` in
              app.tsx), so it survives the sheet unmounting its triggers. */}
          {/* The chat's door on a phone — inside the sheet, never a fixed
              control (PhoneChatDoor says why). */}
          <PhoneChatDoor closeThen={closeThen} />
          <ReadAloudButton variant="glyph" onActivate={closeThen} />
          <FeedbackButton variant="glyph" onActivate={closeThen} />
          {/* Last, as on the desktop plate where it sits beside the arrow. */}
          <HealthBell onActivate={closeThen} />
        </div>
      </SheetContent>
    </Sheet>
  );
}
