// <!-- AGENT_HEADER
// role: code
// purpose: The editor SIDE PANEL's open/closed state, shared by the graph
//   editors — phone: a drawer opened from the frame's config opener, never
//   by a tap on the canvas; desktop: a column whose policy the view picks.
// AGENT_HEADER_END -->
import React from "react";

import { useIsMobile } from "@/hooks/use-is-mobile";
import { useConfigOpener } from "@/shell/components/PageTitle";

export interface EditorSidePanelOptions {
  /** How many nodes are selected (useGraphSelection().count). */
  selCount: number;
  /** "selection" — /flow's inspector: opens on desktop the moment a node is
   *  selected, closes when the selection clears.
   *  "pinned" — /workflows: the panel ALSO holds the document's own settings,
   *  so on desktop it stays open; only the author closes it. */
  policy: "selection" | "pinned";
  /** The frame opener's label on a phone ("inspector", "settings"). */
  openerLabel: string;
  /** "selection" policy: a selection does NOT open the panel while true (the
   *  view has no room for it — /flow with its reader open on a narrow pane).
   *  Clearing the selection still closes it; an explicit setCollapsed(false)
   *  still opens it. */
  holdAutoOpen?: boolean;
}

export interface EditorSidePanel {
  collapsed: boolean;
  setCollapsed: React.Dispatch<React.SetStateAction<boolean>>;
  isMobile: boolean;
}

/**
 * ON A PHONE THE PANEL IS A DRAWER, opened from the frame's one bottom-right
 * opener (owner, 2026-09-26) and closed by default. A tap on a node is also
 * the start of a drag, so auto-opening there slams a full-screen drawer over
 * the canvas — which is exactly what /workflows did before this was shared:
 * its panel had no collapsed state at all and covered the whole canvas on a
 * phone (parity audit 2026-10-11: a 358×659 overlay on a 358×539 canvas).
 * Clearing the selection always closes it under the "selection" policy.
 */
export function useEditorSidePanel({ selCount, policy, openerLabel, holdAutoOpen = false }: EditorSidePanelOptions): EditorSidePanel {
  const isMobile = useIsMobile();
  const [collapsed, setCollapsed] = React.useState(() => policy === "selection" || isMobile);

  // Read through a ref: the hold changing (the reader closing) is not a
  // selection — it must not open the panel by itself.
  const hold = React.useRef(holdAutoOpen);
  hold.current = holdAutoOpen;
  React.useEffect(() => {
    if (policy === "selection") {
      if (selCount === 0) setCollapsed(true);
      else if (!isMobile && !hold.current) setCollapsed(false);
    }
  }, [policy, selCount, isMobile]);

  // Crossing the phone breakpoint resets a pinned panel to that size's
  // default: open beside the canvas, closed over it.
  React.useEffect(() => {
    if (policy === "pinned") setCollapsed(isMobile);
  }, [policy, isMobile]);

  const opener = React.useMemo(
    () => (isMobile ? { label: openerLabel, open: !collapsed, onToggle: () => setCollapsed((v) => !v) } : null),
    [isMobile, collapsed, openerLabel],
  );
  useConfigOpener(opener);

  return { collapsed, setCollapsed, isMobile };
}
