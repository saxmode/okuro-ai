// <!-- AGENT_HEADER
// role: code
// purpose: The Studio WORKSPACE (option A, slice S1, owner go 2026-11-21, on the
//   Workbench template). Studio lays out INSIDE the Studio section of the
//   Produce leaf, in normal flow: the leaf gives it the rest of its height (the
//   shell's canvas-leaf function, shell/mounts/deliver-produce). It never
//   changes, hides, covers or measures okuro's shell (owner rule 2026-11-21:
//   "Do not touch okuro ui" — the side panel, bars, plate, window controls,
//   corner actions and the chat panel are the shell's; the PRODUCE tabs, header
//   actions and banner are the leaf's). MORE ROOM comes only from the shell's
//   own function: Full screen (FullScreenToggle) asks the shell for its
//   content-max mode through the chrome switch (lib/chrome-context).
//   Regions (studio-desk.css):
//     nav     the ONE top line: Library toggle, the band, Full screen and the
//             Shots toggle. Two rows only under 720 px.
//     band    in the top line: which flow is open, its save line, and the ONE
//             primary Run all with its estimate
//     canvas  full bleed under the top line; it never moves
//     guide   over the canvas, top left: Next, Waiting, notices
//     tools   the floating toolbar, bottom left: add, Step, Run to here
//     lib     the Library (Items · Steps · Cast), left
//     insp    the Inspector, right — Shots opens there; empty = not drawn
//   A panel DOCKS when the Studio pane is at least 1100 px wide and lies over
//   the canvas below that. NOTHING ABOVE OR AROUND THE CANVAS TAKES ITS SIZE
//   FROM TEXT THAT ARRIVES LATE: every region is placed absolutely, and the
//   late words (estimates, the save line) sit in fixed slots or at the end of
//   their row (owner complaint "the top flickers", measured root cause
//   studio-run.tsx:223, a flex-wrap run bar).
//   The Library stays MOUNTED while closed and keeps every tab mounted, so a
//   cast entry being edited keeps its draft.
//   Presentational: studio-tab decides what goes in each slot.
//   CO-PRESENCE: the toggle is ui:studio.library-open, the open Library
//   ui:studio.library (its buttons are its members). Every panel root carries
//   data-okuro-members.
//   STEPS OUT OF VIEW: EdgeHints, "‹ 1 more" at the free part's edge (option C).
// index: LIBRARY_ID | StudioWorkspace | FullScreenToggle | useFullScreenExit | EdgeHints | LibraryToggle | StudioLibrary
// AGENT_HEADER_END -->
import "./studio-desk.css";
import { useEffect, type ReactNode } from "react";
import { Library, Maximize2, Minimize2, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useIsPaneActive, usePaneKeyboardArmed } from "@/lib/pane-active";
import { useChrome } from "@/lib/chrome-context";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import type { Rect, Side } from "@/lib/studio-frame";

/** The Library's element id: the toggle names what it opens (aria-controls). */
export const LIBRARY_ID = "studio-library";

const MEMBERS = "button, input, select, textarea, a";

/** THE ENGINE'S GLASS — what floats over the canvas floats over unknown media (the
 *  over-media contract, live on main 1928a683a): `.ds-blur-background` paints the
 *  ground and the primary ink, `.ds-elevated-blurred` the blur and the shadow;
 *  `.sws-glass` (studio-desk.css) keeps every text on it in that ink. No opaque box
 *  floats over the canvas (tests/web/test_studio_workspace_live.py). */
export const GLASS = "sws-glass ds-blur-background ds-elevated-blurred";

export interface StudioWorkspaceProps {
  /** the Library's open state and its switch */
  libOpen: boolean;
  onLibOpen: (open: boolean) => void;
  /** the nav line's end: the Shots toggle (on a phone also the header actions) */
  navEnd?: ReactNode;
  /** the band's start: which flow is open and its save line */
  flow?: ReactNode;
  /** the band's end: Run all and its estimate */
  run?: ReactNode;
  /** the Library (StudioLibrary); absent while the page is loading */
  library?: ReactNode;
  /** the Inspector's content (the Shots panel); null = no Inspector */
  inspector?: ReactNode;
  /** over the canvas, top left: banner, Next, Waiting, notices */
  guide?: ReactNode;
  /** over the canvas, in the middle: what you can make on an empty canvas */
  middle?: ReactNode;
  /** the floating toolbar */
  tools?: ReactNode;
  /** the canvas, or what stands in for it while the page loads */
  children: ReactNode;
  /** something is dragged from the Library (S4): on a phone-wide pane the open panel
   *  steps aside so the canvas under it takes the drop */
  dragging?: boolean;
}

/** Studio in its section of the leaf, in normal flow. */
export function StudioWorkspace(p: StudioWorkspaceProps) {
  return (
    <section className="sws" aria-label="Studio" data-lib={p.libOpen ? "" : undefined} data-insp={p.inspector ? "" : undefined}
      data-dragging={p.dragging ? "" : undefined}>
      <div className="sws-canvas">{p.children}</div>
      {p.middle ? <div className="sws-middle">{p.middle}</div> : null}
      <div className="sws-guide">{p.guide}</div>
      <div className="sws-nav" role="group" aria-label="Studio top line" data-okuro-members={MEMBERS}>
        <div className={`sws-nav-start ${GLASS}`}>
          <LibraryToggle open={p.libOpen} onToggle={() => p.onLibOpen(!p.libOpen)} />
        </div>
        {/* which flow is open and Run all: on the top line between the Library and
            Full screen · Shots; its own row on a pane under 720 px (studio-desk.css) */}
        <div className="sws-band" role="group" aria-label="Open flow" data-okuro-members={MEMBERS}>
          <div className="sws-band-start">{p.flow}</div>
          {p.run ? <div className={`sws-band-end ${GLASS}`}>{p.run}</div> : null}
        </div>
        <div className={`sws-nav-end ${GLASS}`}>{p.navEnd}</div>
      </div>
      {p.tools ? (
        <div className={`sws-tools ${GLASS}`} role="group" aria-label="Studio tools" data-okuro-members={MEMBERS}>
          {p.tools}
        </div>
      ) : null}
      {p.library}
      {p.inspector ? (
        <div className="sws-insp" data-okuro-members={MEMBERS}>{p.inspector}</div>
      ) : null}
    </section>
  );
}

/** FULL SCREEN — the shell's own space function (owner 2026-11-21, option A): the
 *  chrome switch (lib/chrome-context, as okuro·flow uses it) asks the shell for its
 *  content-max mode, and the shell decides what that means. The side panel stays the
 *  owner's own control. Never switched on by entering Studio. */
export function FullScreenToggle() {
  const chrome = useChrome();
  const { ref } = useCopresenceTarget("ui:studio.full-screen", "Full screen");
  return (
    <Button ref={ref} type="button" variant={chrome.hidden ? "secondary" : "outline"} size="sm" className="sws-pill-btn"
      aria-pressed={chrome.hidden} aria-keyshortcuts={chrome.hidden ? "Escape" : undefined}
      title={chrome.hidden ? "Leave full screen (Esc)" : "Full screen"} onClick={chrome.toggle}>
      {chrome.hidden ? <Minimize2 /> : <Maximize2 />} <span className="sws-label">Full screen</span>
    </Button>
  );
}

const HINT: Record<Side, { words: (n: number) => string; label: (n: number) => string }> = {
  left: { words: (n) => `‹ ${n} more`, label: (n) => `${n} more ${n === 1 ? "step" : "steps"} to the left — show` },
  right: { words: (n) => `${n} more ›`, label: (n) => `${n} more ${n === 1 ? "step" : "steps"} to the right — show` },
  top: { words: (n) => `˄ ${n} more`, label: (n) => `${n} more ${n === 1 ? "step" : "steps"} above — show` },
  bottom: { words: (n) => `˅ ${n} more`, label: (n) => `${n} more ${n === 1 ? "step" : "steps"} below — show` },
};

/** STEPS OUT OF VIEW (coordinator review F1, option C): a step the view cannot show
 *  whole lies wholly outside the free part, never cut, and a small glass hint at
 *  that edge names how many lie there. Pressing it brings the nearest one in. The
 *  hints stand in the band the opening keeps clear inside the free part: left and
 *  right at the band's ends below, above and below in the middle (`free` is px
 *  from the canvas's top left). */
export function EdgeHints({ free, counts, onBring }: {
  free: Rect;
  counts: Record<Side, number>;
  onBring: (side: Side) => void;
}) {
  const { ref } = useCopresenceTarget("ui:studio.more-steps", "More steps");
  const sides = (["left", "top", "bottom", "right"] as const).filter((s) => counts[s] > 0);
  const mid = (free.left + free.right) / 2;
  const place = (s: Side) => (s === "left" ? { left: free.left + 4, top: free.bottom - 4, translate: "0 -100%" }
    : s === "right" ? { left: free.right - 4, top: free.bottom - 4, translate: "-100% -100%" }
      : s === "top" ? { left: mid, top: free.top + 4, translate: "-50% 0" }
        : { left: mid, top: free.bottom - 4, translate: "-50% -100%" });
  return (
    <div className="sws-hints" data-okuro-members={MEMBERS}>
      {sides.map((s, i) => (
        <button key={s} ref={i === 0 ? ref : undefined} type="button" data-side={s}
          className={`sws-hint type-small ${GLASS}`} style={place(s)}
          aria-label={HINT[s].label(counts[s])} title={HINT[s].label(counts[s])} onClick={() => onBring(s)}>
          {HINT[s].words(counts[s])}
        </button>
      ))}
    </div>
  );
}

/** How Full screen ends, for as long as Studio is mounted (StudioTab): Esc, while this
 *  pane is the one addressed (a pane kept mounted elsewhere never takes the key), and
 *  leaving Studio — another section (it unmounts) or another topic (the shell keeps
 *  this pane mounted, off screen): the shell gets its chrome back, so Full screen
 *  never follows you to another page. */
export function useFullScreenExit() {
  const chrome = useChrome();
  const armed = usePaneKeyboardArmed();
  const active = useIsPaneActive();
  useEffect(() => () => chrome.show(), [chrome.show]);
  useEffect(() => {
    if (!active) chrome.show();
  }, [active, chrome.show]);
  useEffect(() => {
    if (!chrome.hidden || !armed) return undefined;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") chrome.show();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [chrome.hidden, chrome.show, armed]);
}

/** The Library's switch, first on Studio's nav line. */
export function LibraryToggle({ open, onToggle }: { open: boolean; onToggle: () => void }) {
  const { ref } = useCopresenceTarget("ui:studio.library-open", "Library");
  return (
    <Button ref={ref} type="button" variant={open ? "secondary" : "outline"} size="sm" className="sws-pill-btn"
      aria-expanded={open} aria-controls={LIBRARY_ID} onClick={onToggle}>
      <Library /> <span className="sws-label">Library</span>
    </Button>
  );
}

/** The Library: Items · Steps · Cast, and the open flow's own tools. Every tab stays
 *  mounted (hidden while another shows), and so does the closed Library. */
export function StudioLibrary({ open, onClose, items, steps, cast, flowTools }: {
  open: boolean;
  onClose: () => void;
  /** what goes onto the canvas: the whole of Made (studio-library MadeLibrary), read a file or words */
  items: ReactNode;
  /** the steps okuro can add, by what they make (studio-library StepCatalogue) */
  steps: ReactNode;
  /** cast and places */
  cast: ReactNode;
  /** the open flow's name, New flow, Clear canvas, Delete flow */
  flowTools: ReactNode;
}) {
  const { ref } = useCopresenceTarget("ui:studio.library", "Library panel");
  return (
    <aside ref={ref} id={LIBRARY_ID} aria-label="Library" data-open={open ? "" : undefined}
      data-okuro-members={MEMBERS} className="sws-lib">
      <div className="sws-panel-head">
        <h2 className="type-lead text-fg">Library</h2>
        <Button type="button" variant="ghost" size="sm" aria-label="Close the library" onClick={onClose}>
          <X />
        </Button>
      </div>
      <Tabs defaultValue="items" className="sws-lib-tabs">
        <TabsList aria-label="Library" className="sws-lib-tablist">
          <TabsTrigger value="items">Items</TabsTrigger>
          <TabsTrigger value="steps">Steps</TabsTrigger>
          <TabsTrigger value="cast">Cast</TabsTrigger>
        </TabsList>
        <div className="sws-panel-body">
          <TabsContent value="items" forceMount className="sws-tab">{items}</TabsContent>
          <TabsContent value="steps" forceMount className="sws-tab">{steps}</TabsContent>
          <TabsContent value="cast" forceMount className="sws-tab">{cast}</TabsContent>
        </div>
      </Tabs>
      <div className="sws-panel-foot">{flowTools}</div>
    </aside>
  );
}
