// SPDX-License-Identifier: Apache-2.0
/**
 * WHAT THE SHELL SHOWS FOR A PAGE'S FULL SCREEN — and the request ends with its page.
 *
 * A page asks through the chrome switch (lib/chrome-context: hide/show); the shell
 * shows its content-max mode for it (state.ts shownChrome), never saved over the
 * owner's own choice. THE REQUEST BELONGS TO THE PANE THAT MADE IT: when the active
 * pane changes (another topic or leaf — by the palette, a bar, a tab, the history),
 * the shell ends it (show()) in the same render, so no page can leave the frame
 * maximised behind it — a page the shell keeps mounted off screen never calls its
 * own unmount show(). Coming back does not maximise again unless the page asks again.
 *
 * `here` is the active pane's identity (App.tsx: topic and leaf).
 */
import { useEffect, useState } from "react";
import { useChrome } from "@/lib/chrome-context";
import { shownChrome, type ChromeState } from "../state";

export function useShownChrome(saved: ChromeState, here: string): ChromeState {
  const { hidden, show } = useChrome();
  // the pane that asked; null until the render after the request is seen
  const [heldAt, setHeldAt] = useState<string | null>(null);
  const held = hidden && (heldAt === null || heldAt === here);
  useEffect(() => {
    if (!hidden) {
      if (heldAt !== null) setHeldAt(null);
      return;
    }
    if (heldAt === null) setHeldAt(here);
    else if (heldAt !== here) {
      setHeldAt(null);
      show();
    }
  }, [hidden, here, heldAt, show]);
  return shownChrome(saved, held);
}
