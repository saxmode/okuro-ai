// SPDX-License-Identifier: Apache-2.0
/**
 * THE BOTTOM-RIGHT ACTION CONTAINER — collapsed by default, opened by reaching.
 *
 * ===========================================================================
 * WHAT THE OWNER ASKED FOR (walkthrough 2026-09-15, todo `9a2e62aa`)
 * ===========================================================================
 * *"bottom-right action container COLLAPSED by default, opens on hover like the
 * window controls (R9); FEEDBACK and ADD TASK move inside it; the floating '+'
 * add-task bubble is removed from START."*
 *
 * The defect behind it is measurable rather than aesthetic. At 1366x1024 under
 * the active `standard` kit, BEFORE this change:
 *
 *   .genact plate            176.78 x 71.19 @ 1183.22, 952.81   (right 1360)
 *   floating feedback button  46 x 46       @ 1295.61, 959.61
 *
 * The feedback button sat INSIDE the plate's box — on top of its third glyph —
 * on every one of the 31 leaves. Two floating affordances and a blurred plate
 * were competing for the same corner, which is why the corner had to collapse
 * before anything else about it could be right.
 *
 * ===========================================================================
 * IT IS A NEW FILE BECAUSE OF A BOUNDARY, NOT BECAUSE OF SIZE
 * ===========================================================================
 * `Frame.tsx` states the rule: `App.tsx` is the signed-off shell — geometry,
 * motion, the three laws — and okuro's own furniture stays out of it so no
 * future session mistakes a feedback button for part of the design. This
 * container is BOTH: a Figma-measured plate that has to live inside `.app` to
 * be positioned by it, holding three okuro actions. So the plate moves here,
 * out of `Chrome`, and the actions arrive through a context that `Frame`
 * provides — `App.tsx` gains no prop and learns nothing about tasks or reviews.
 *
 * ===========================================================================
 * FOUR SLOTS WHERE THERE WERE THREE, AND THAT IS A MEASURED CONSEQUENCE
 * ===========================================================================
 * The plate had three anonymous placeholder boxes. Three behaviours have to
 * land here (search, feedback, add task) and the R9 precedent puts the TRIGGER
 * in the last slot — because the plate is anchored `right:0`, so whichever
 * element is last holds the same x in both states and nothing has to be
 * recomputed. Three behaviours plus a trigger is four slots, so the OPEN plate
 * grows by one glyph and one pitch:
 *
 *   closed   padding 36.8 + glyph 16 + padding 36.8             =  89.6
 *   open     + fold (3 x 16 + 2 x 27.6) + margin 27.6           = 220.4
 *   was      padding 73.6 + 3 x 16 + 2 x 27.6                   = 176.8
 *
 * NOTHING ALIGNS TO THIS PLATE, which is why the growth is affordable and the
 * window controls' was not. `--sh-gutter` encodes "the collapsed SYSTEM icon
 * centre equals the TOP plate's last glyph centre" (`880dfd28`); the bottom
 * plate carries no constraint, it is at the opposite corner from the rail, and
 * it grows leftward from a fixed right edge. The p1 proof that records its
 * 176.78 is therefore updated rather than defended.
 */

import { createContext, useContext, type ReactNode } from "react";
import { useLocation } from "react-router";
import { ChevronLeft, ChevronRight, ChevronUp, Compass, Maximize2, MessageSquare, Moon, Plus, RotateCw, Search, Sun } from "lucide-react";
import { FeedbackButton } from "@/components/review/feedback-button";
import { ReadAloudButton } from "@/components/voice/read-aloud-button";
import { HealthBell } from "@/components/system-health";
import { OPEN_COMMAND_PALETTE_EVENT } from "@/components/ui/command-palette";
import { useDisclosure } from "../hooks/useDisclosure";
import { jumpToTop, useContentScrolled } from "../hooks/useContentScrolled";
import { hardResetAndReload } from "../lib/hard-reset";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useChatPanel } from "../chat/panel-context";
import { useCopresenceTarget } from "../chat/copresence";
import { tour, useTour } from "../tour/player";
import type { TourId } from "../tour/script";
import "../styles/tour.css";

/**
 * THE ACTIONS THE PLATE CANNOT OWN.
 *
 * `onAddTask` opens `CreateDialog`, which `Frame` mounts and whose open state
 * `Frame` holds — the same state the command palette's "create new task" entry
 * already drives. A context rather than a prop through `App.tsx`, for the
 * boundary reason in the header. An absent provider is not an error: the glyph
 * is then simply not rendered, which is what `?embed=1` wants.
 */
export interface CornerActions {
  onAddTask?: () => void;
  /**
   * THE PLATE'S OPEN STATE, held by `Frame` (owner 2026-11-04). Two reasons it
   * cannot live in the plate: it persists (`state.ts`, `okuro.shell.corner`),
   * and closing the plate hides the chat panel, which `Frame` hosts outside
   * `.app`. Absent = the plate keeps its own state, open.
   */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}

const CornerActionsContext = createContext<CornerActions>({});

export function CornerActionsProvider({
  value,
  children,
}: {
  value: CornerActions;
  children: ReactNode;
}) {
  return <CornerActionsContext.Provider value={value}>{children}</CornerActionsContext.Provider>;
}

/** The same actions for the phone frame's "more" sheet — one provider, two consumers. */
export function useCornerActions(): CornerActions {
  return useContext(CornerActionsContext);
}

/**
 * SEARCH GOES THROUGH THE PALETTE'S OWN DOOR, not through a fourth copy of its
 * open state. `command-palette.tsx:33-35` exports
 * `OPEN_COMMAND_PALETTE_EVENT` with the comment *"Fire this window event to
 * open the palette without the Cmd/Ctrl+K shortcut"* — it exists for exactly
 * this caller. Passing `open`/`onOpenChange` instead would make the palette
 * controlled, and its own props warn why that is worse: a controlled palette
 * stops answering Cmd+K on its own.
 */
function openSearch() {
  window.dispatchEvent(new Event(OPEN_COMMAND_PALETTE_EVENT));
}

/** What the corner's tour entry calls each tour. */
export const TOUR_WORDS: Readonly<Record<TourId, string>> = {
  intro: "Getting started",
  overview: "Overview",
  full: "All details",
  whatsnew: "What's new",
};

/**
 * "SHOW OKURO" — the guided tour, again (owner spec 2026-11-17: after the
 * tour is dismissed, an entry stays in this plate, beside the chat button,
 * offering Overview · All details · What's new). One glyph in a one-glyph
 * fold of its own, so it folds with the plate like the chat button. Absent
 * while the install has no tour script (shell/tour/player.ts `entries`).
 */
function TourEntry() {
  const { entries } = useTour();
  // CO-PRESENCE: "how do I see the tour again?" — okuro points here.
  const { ref: coTourRef } = useCopresenceTarget("ui:corner.tour", "Show okuro");
  if (!entries.length) return null;
  return (
    <div className="pl-fold sh-tour-fold">
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button
            ref={coTourRef}
            type="button"
            className="hit sh-ctl"
            aria-label="Show okuro — a guided tour"
            title="Show okuro — a guided tour"
            data-testid="tour-entry"
            onClick={(e) => e.stopPropagation()}
          >
            <Compass aria-hidden="true" />
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent side="top" align="end" data-testid="tour-entry-menu">
          <DropdownMenuLabel>Show okuro</DropdownMenuLabel>
          {entries.map((id) => (
            <DropdownMenuItem key={id} data-testid={`tour-entry-${id}`} onSelect={() => void tour.start(id)}>
              {TOUR_WORDS[id]}
            </DropdownMenuItem>
          ))}
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );
}

export function Corner({
  maxed,
  appearance,
  onToggleMax,
  onToggleAppearance,
}: {
  maxed: boolean;
  appearance: "dark" | "light";
  onToggleMax(): void;
  onToggleAppearance(): void;
}) {
  const { onAddTask, open: heldOpen, onOpenChange } = useContext(CornerActionsContext);
  const { open, plate, toggle } = useDisclosure(
    true,
    heldOpen !== undefined && onOpenChange ? { open: heldOpen, onOpenChange } : undefined,
  );
  const chat = useChatPanel();
  // CO-PRESENCE: the chat button is a step of okuro's guide ("open the chat beside the page").
  const { ref: coChatRef } = useCopresenceTarget("ui:chat.toggle", "The chat button");
  // …and search and a new task (the guided tour v2.1 cues them).
  const { ref: coSearchRef } = useCopresenceTarget("ui:corner.search", "Search okuro");
  const { ref: coNewTaskRef } = useCopresenceTarget("ui:corner.new-task", "Create new task");
  const { pathname, search } = useLocation();
  const scrolled = useContentScrolled(pathname + search);

  return (
    // it floats over the page's corner: a graph canvas frames around it (graph/canvas canvas-insets)
    <div className="genact sh-plate" data-screen-overlay {...plate}>
      {/* JUMP TO TOP — the one glyph the arrow never folds away (owner
          2026-11-04). It shows while the active page is scrolled and folds away
          at the top. Its own one-glyph `.pl-fold`, opened by its wrapper's
          `data-open`, so it reuses the plate's fold motion and its keyboard
          rule: `visibility:hidden` takes it out of the tab order at the top.
          FIRST IN THE ROW because it comes and goes on every scroll: the plate
          is anchored right, so only the plate's left edge moves when it does. */}
      <div className="sh-jump" {...(scrolled ? { "data-open": "" } : {})}>
        <div className="pl-fold">
          <button
            type="button"
            className="hit sh-ctl"
            aria-label="Jump to top"
            title="Jump to top"
            onClick={(e) => {
              e.stopPropagation();
              jumpToTop();
            }}
          >
            <ChevronUp aria-hidden="true" />
          </button>
        </div>
      </div>

      {/* THE FOLD — the shared collapsing wrapper, `.pl-fold`, the same class
          the window controls wear. `--pl-n` is its glyph COUNT, read by the
          one width formula in the stylesheet; three here, four there. A wrapper
          rather than three collapsing children, because `gap` still applies
          between zero-width flex items and three would leave 2 x 27.6px of dead
          plate behind. */}
      {/* SIX, NOT THREE. Section-maximise, appearance and hard-refresh moved
          here from the window plate on 2026-09-19 — okuro's own controls belong
          with okuro's own actions, and the window plate keeps only what talks
          to the OS. */}
      <div className="pl-fold" style={{ ["--pl-n" as string]: 7 }}>
        <button
          type="button"
          className="hit wc-max sh-ctl"
          title="maximise section"
          aria-label="Maximise section"
          aria-pressed={maxed}
          {...(maxed ? { "data-on": "" } : {})}
          onClick={(e) => { e.stopPropagation(); onToggleMax(); }}
        >
          <Maximize2 aria-hidden="true" />
        </button>
        <button
          type="button"
          className="hit wc-appearance sh-ctl"
          aria-label={`Switch to ${appearance === "dark" ? "light" : "dark"} appearance`}
          aria-pressed={appearance === "light"}
          title="Toggle dark / light"
          {...(appearance === "light" ? { "data-on": "" } : {})}
          onClick={(e) => { e.stopPropagation(); onToggleAppearance(); }}
        >
          {appearance === "dark" ? <Moon aria-hidden="true" /> : <Sun aria-hidden="true" />}
        </button>
        <button
          type="button"
          className="hit wc-reload sh-ctl"
          aria-label="Hard refresh — clear caches and reload"
          title="Hard refresh (clears the service worker + caches)"
          onClick={(e) => { e.stopPropagation(); void hardResetAndReload(); }}
        >
          <RotateCw aria-hidden="true" />
        </button>
        <button
          ref={coSearchRef}
          type="button"
          className="hit sh-ctl"
          aria-label="Search okuro"
          title="Search — or press Cmd/Ctrl + K"
          onClick={(e) => {
            e.stopPropagation();
            openSearch();
          }}
        >
          <Search aria-hidden="true" />
        </button>

        <ReadAloudButton variant="glyph" />

        {/* FEEDBACK, THE WHOLE COMPONENT, IN GLYPH FORM.
            It is not a copy of the button — it is the same `FeedbackButton`
            that `Frame` used to float here, asked to render its trigger as a
            16px glyph and its panel through a portal. Everything the component
            owns stays its own: pick mode, the severity row, the sync warning,
            the route evidence, the "what was the pointer over" resolution.
            Re-implementing the trigger here would have forked that. */}
        <FeedbackButton variant="glyph" />

        {/* ADD TASK — rendered only when a provider supplied the action, so the
            plate never shows a glyph that does nothing. */}
        {onAddTask && (
          <button
            ref={coNewTaskRef}
            type="button"
            className="hit sh-ctl"
            aria-label="Create new task"
            title="Create new task"
            onClick={(e) => {
              e.stopPropagation();
              onAddTask();
            }}
          >
            <Plus aria-hidden="true" />
          </button>
        )}
      </div>

      {/* HEALTH — OUTSIDE THE FOLD, ON PURPOSE. The owner, 2026-10-05: okuro's
          health is a notification glyph in this plate (memory 285dabf2). Inside
          the fold it would vanish whenever the plate is collapsed, which is
          exactly when nobody is looking for it — so it sits between the fold
          and the trigger and shows in both states. Its count and
          panel are `components/system-health.tsx`'s. */}
      <HealthBell />

      {/* THE CHAT SIDE PANEL'S TRIGGER — owner ruling D1 (2026-10-13): inside
          this plate, bottom right; the arrow stays last for the geometry reason
          below. Absent provider (`?embed=1`, the phone frame) = no glyph.
          IT FOLDS WITH THE PLATE NOW (owner 2026-11-04): a closed bar hides the
          chat — this glyph here, the panel in `Frame` — and reopening it brings
          the chat back as it was. Its own one-glyph fold rather than a seventh
          glyph in the big one, so its place beside the arrow does not change. */}
      {/* SHOW OKURO — the guided tour, beside the chat it plays in. */}
      {chat && <TourEntry />}

      {chat && (
        <div className="pl-fold sh-chat-fold">
          <button
            ref={coChatRef}
            type="button"
            className="hit sh-ctl sh-chat-toggle"
            aria-label={chat.open ? "Close chat panel" : "Open chat panel"}
            aria-pressed={chat.open}
            title="Chat with okuro — Cmd/Ctrl + J"
            {...(chat.open ? { "data-on": "" } : {})}
            onClick={(e) => {
              e.stopPropagation();
              chat.toggle();
            }}
          >
            <MessageSquare aria-hidden="true" />
          </button>
        </div>
      )}

      {/* THE TRIGGER IS LAST, AND THAT IS GEOMETRY BEFORE IT IS DESIGN — the
          same argument R9 made for the window controls. `right:0` plus the
          plate's own padding means the last element in the row holds its x in
          both states, so the fold grows leftward out from under it and the
          closed plate's glyph sits exactly where the open plate's last one did.
          `pin` only ever opens: the pointer path has already opened it by the
          time a click lands, so a toggle would shut it under the cursor. */}
      {/* AN ARROW, NOT THREE DOTS, AND IT TOGGLES. The owner, 2026-09-19:
          "not with a three dot icon but an arrow right. when collapsed: arrow
          left." The plate is anchored right and the fold grows LEFTWARD out
          from under this glyph, so the arrow points the way the fold will go:
          RIGHT while open (press to send it away), LEFT while collapsed (press
          to bring it back).
          `toggle`, not `pin` — the old trigger only ever opened, because hover
          had already opened the plate by the time a click landed and a toggle
          would have shut it under the cursor. Hover no longer opens anything,
          so the click is the whole interaction. */}
      <button
        type="button"
        className="hit ga-more sh-ctl"
        aria-expanded={open}
        aria-label={open ? "Collapse actions" : "Expand actions"}
        title={open ? "Collapse" : "Expand"}
        onClick={(e) => {
          e.stopPropagation();
          toggle();
        }}
      >
        {open ? <ChevronRight aria-hidden="true" /> : <ChevronLeft aria-hidden="true" />}
      </button>
    </div>
  );
}
