// SPDX-License-Identifier: Apache-2.0
/**
 * THE FRAME — the redesigned shell plus the global furniture that used to live
 * in `components/shell/app-shell.tsx`.
 *
 * WHY THIS FILE EXISTS AND `App.tsx` DID NOT ABSORB IT. `App.tsx` is the shell:
 * geometry, motion, the three laws, the address layer, measured against Figma
 * over ~20 rounds. Everything below is okuro's, not the shell's — a command
 * palette, a create dialog, a feedback button, a handover host. Keeping them out
 * of `App.tsx` keeps the signed-off file free of anything a future session could
 * mistake for part of the design.
 *
 * WHAT `AppShell` COMPOSED AND WHERE EACH PIECE WENT — the W1 table, in code:
 *   NavBar, Sidebar, WindowChrome, MobileTopBar    replaced by the shell;
 *                                                  MobileTopBar and the
 *                                                  HealthDot it alone imported
 *                                                  were DELETED 2026-09-17
 *   OkuroThinker                                   DELETED 2026-09-17 — it had
 *                                                  no importer at all
 *   SidebarPanels                                  untouched, unmounted, with
 *                                                  the owner (p2 question 4)
 *   PulseCanvas                                    C3 — the engine is back, as
 *                                                  the sidebar's blob
 *   ChatCapabilities, CommandPalette, CreateDialog,
 *   HandoverHost, ChromeProvider                   rehomed here, unchanged
 *   FeedbackButton                                 C2 — moved INTO the shell's
 *                                                  bottom-right container; its
 *                                                  state is `FeedbackHost`, here
 *   the skip link                                  rehomed here
 *
 * CHROMEPROVIDER IS NOT DEAD WITH THE OLD CHROME, which is the trap in dropping
 * it. `useChrome()` no-ops outside its provider, so two live features would have
 * gone quiet with no error: `pages/ds-engine-codex.tsx:75` and
 * `components/flow-designer/flow-designer.tsx:235` both call `hide()`/`show()`
 * as a real fullscreen gesture. The provider stays mounted; what the old chrome
 * did with `hidden` is now the shell's own content-max axis.
 */

import { useEffect, useState } from "react";
import { useLocation } from "react-router";
import { ChromeProvider } from "@/lib/chrome-context";
import { ChatCapabilities } from "@/components/shell/chat-capabilities";
import { CommandPalette } from "@/components/ui/command-palette";
import { CreateDialog } from "@/components/task/create-dialog";
import { HandoverHost } from "@/components/handover/handover-host";
import { TaskStartedWatcher } from "@/components/shell/task-started-watcher";
import { App as Shell } from "./App";
import { PhoneShell } from "./phone/PhoneShell";
import { FeedbackHost } from "@/components/review/feedback-button";
import { ReadAloudHost } from "@/components/voice/read-aloud-button";
import { usePhoneShell } from "./phone/usePhoneShell";
import { CornerActionsProvider } from "./components/Corner";
import { ChatPanelProvider } from "./components/ChatPanel";
import { TourHost } from "./components/TourHost";
import { LeafView } from "./components/LeafView";
import { PulseDataProvider } from "./components/PulseData";
import { PinsProvider } from "./components/Pins";
import { leafSlugs, resolveEntry } from "./routes";
import { loadCornerOpen, loadLastLocation, loadRemembered, saveCornerOpen } from "./state";

/**
 * `?embed=1` — the chrome-less mode, ported rather than dropped.
 *
 * It exists so a live okuro·flow chart can be embedded inside a slide
 * (`app-shell.tsx:107-121`), and it renders the addressed page and nothing else:
 * no sidebar, no bars, no pulse. The palette and the handover host still mount,
 * because the view has to be reachable from everywhere and `#main-content` is
 * what `captureSnapshot` targets — the same three the old branch kept, for the
 * same stated reasons.
 *
 * IT READS THE ADDRESS ITSELF rather than borrowing the shell's resolution,
 * because the shell is not rendered in this mode at all. `resolveEntry` is a
 * pure function of the path and the IA, so there is no second source of truth
 * here — just the same function called from a second place.
 */
function EmbeddedLeaf() {
  const { pathname, search } = useLocation();
  const [createOpen, setCreateOpen] = useState(false);
  const r = resolveEntry(pathname, loadRemembered(), search, loadLastLocation());
  const slug = leafSlugs(r.topic)[r.leafIndex] ?? leafSlugs(r.topic)[0] ?? "";

  return (
    <div id="main-content" className="h-screen w-full overflow-hidden bg-surface">
      <LeafView topic={r.topic} leaf={slug} id={r.id} view={r.viewIndex} />
      <CommandPalette onCreateTask={() => setCreateOpen(true)} />
      <CreateDialog open={createOpen} onOpenChange={setCreateOpen} />
      <HandoverHost />
    </div>
  );
}

export function Frame() {
  const [createOpen, setCreateOpen] = useState(false);
  // THE CORNER'S OPEN STATE SITS HERE, ABOVE BOTH OF ITS READERS (owner
  // 2026-11-04): the corner plate inside `.app`, and the chat panel beside it,
  // which a collapsed corner hides. Persisted like the rest of the chrome.
  const [cornerOpen, setCornerOpen] = useState(loadCornerOpen);
  useEffect(() => saveCornerOpen(cornerOpen), [cornerOpen]);
  const { search } = useLocation();
  // THE PHONE FORM — option A, ruled 2026-09-25. Below `md`, or a phone held
  // landscape, the five-bar plane has no room; `PhoneShell` is the same IA,
  // address layer and leaf registry in a phone layout. See `phone/`.
  const phone = usePhoneShell();

  if (new URLSearchParams(search).get("embed") === "1") return <EmbeddedLeaf />;

  return (
    <ChromeProvider>
      {/* The skip link targets the ACTIVE bar's content slot — see the id's note
          in TopicBar. It stays first in the tree so it is the first tab stop. */}
      <a href="#main-content" className="skip-link">
        Skip to content
      </a>
      <ChatCapabilities />
      {/* C2 — THE CORNER'S ACTIONS ARE PROVIDED HERE AND CONSUMED INSIDE `.app`.
          `createOpen` already lived here because the command palette's "create
          new task" entry drives it; the corner's add-task glyph is a SECOND
          caller of the same state, not a second dialog. A context rather than a
          prop through `App.tsx`, so the signed-off shell file learns nothing
          about tasks. */}
      {/* THE BLOB AND THE PANEL'S BAR METER BOTH READ AGENT ACTIVITY, so one
          subscription is provided here and consumed inside `.app` — the same
          boundary reason as `CornerActionsProvider` above. `Blob.tsx`'s old
          "no activity is fed in" subtraction is what this reverses; see
          `PulseData.tsx` for the cost this moves onto every route and the three
          things that keep it affordable. */}
      <PulseDataProvider>
        {/* The panel's five slots are a PROFILE preference, so their store sits
            beside the other frame-level providers rather than inside the shell —
            same boundary reason as the two above. */}
        <PinsProvider>
          <CornerActionsProvider
            value={{ onAddTask: () => setCreateOpen(true), open: cornerOpen, onOpenChange: setCornerOpen }}
          >
            {/* FEEDBACK'S STATE SITS ABOVE BOTH FRAMES. Its triggers are glyphs
                in the desktop corner and in the phone's panel sheet; the sheet
                closes (and unmounts its glyph) before the panel opens, so the
                open state and a half-typed comment must outlive the trigger. */}
            <FeedbackHost frame={phone ? "phone" : "desktop"}>
              <ReadAloudHost frame={phone ? "phone" : "desktop"}>
              {/* THE CHAT SIDE PANEL — beside the shell, not inside it, so it
                  outlives every route change and `App.tsx` learns nothing
                  about it. On the desktop it squeezes the shell through one
                  token (`--sh-right-edge`); on the phone it is a full-screen
                  sheet opened from the panel sheet's toolbar. */}
              {/* The phone has no corner, so only the desktop hides with it.
                  Cmd/Ctrl+J while hidden reopens the corner (owner 2026-11-04). */}
              <ChatPanelProvider
                enabled
                phone={phone}
                hidden={!phone && !cornerOpen}
                onReveal={() => setCornerOpen(true)}
              >
                {phone ? <PhoneShell /> : <Shell />}
                {/* THE GUIDED TOUR (owner spec 2026-11-17): the first open of
                    a version shows its splash; the tour plays in this panel. */}
                <TourHost
                  revealCorner={() => setCornerOpen(true)}
                  corner={{ open: cornerOpen, setOpen: setCornerOpen }}
                />
              </ChatPanelProvider>
              </ReadAloudHost>
            </FeedbackHost>
          </CornerActionsProvider>
        </PinsProvider>
      </PulseDataProvider>
      <CommandPalette onCreateTask={() => setCreateOpen(true)} />
      {/* THE ONE `CreateDialog` IN THE FRAME. p3 START S6 found it mounted
          twice — here and again inside `pages/home.tsx`, each with its own
          state, so NOW had a private copy of the dialog behind its own floating
          bubble. C2 removed that bubble and its dialog; this is the survivor,
          and both the palette and the corner's glyph open it. */}
      <CreateDialog open={createOpen} onOpenChange={setCreateOpen} />
      <HandoverHost />
      {/* EVERY TASK START TOASTS, wherever it was launched (owner rule
          2026-10-04). Here and not in `app.tsx` beside `MakeWatcher`: it holds
          the authenticated activity socket, which the public questionnaire
          route and the embedded slide view must not open. */}
      <TaskStartedWatcher />
      {/* THE FEEDBACK BUTTON IS NO LONGER FLOATING HERE. The owner ruled it INTO
          the bottom-right action container (todo `9a2e62aa`), and measurement
          said why: its 46x46 fixed button sat at 1295.61,959.61 — inside the
          `.genact` plate's own box (1183.22..1360 x 952.81..1024), on top of the
          plate's third glyph, on all 31 leaves. It now renders as one glyph of
          that container, from `Corner.tsx`. */}
    </ChromeProvider>
  );
}
