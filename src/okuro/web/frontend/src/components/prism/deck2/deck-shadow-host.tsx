// <!-- AGENT_HEADER
// role: code
// purpose: okuro·prism deck v2 — shadow-DOM host. Renders the deck inside a
//   Shadow root so the kit stylesheet (which redefines --accent/--border/body)
//   cannot leak into the SPA and the SPA cannot leak into the deck — the kit
//   renders exactly as its specimen gallery. React events don't cross a shadow
//   boundary reliably, so the deck runs in its OWN React root created ON the
//   shadow root (listeners attach inside the boundary). PAINT = the deck's baked
//   kit theme (DeckDoc.theme) as a :host{} block after the kit sheets; a deck
//   without one renders the default theme.css. The viewer CHROME reads the
//   app's own design system, inherited through the shadow boundary (R4).
//   Deep-link nav is via the URL hash, so the nested root needs no router
//   context.
// AGENT_HEADER_END -->
import { useEffect, useRef } from "react";
import { createRoot, type Root } from "react-dom/client";
import type { DeckAppearance, DeckDoc, DeckLevel } from "./deck-types";
import { DeckApp, type StagePick } from "./deck-app";
import { KIT_SHADOW_CSS, ensureKitGlobals } from "./kit-assets";
import { deckThemeCss } from "./kit-css";
import chromeCss from "./deck-chrome.css?raw";

export interface DeckShadowHostProps {
  deck: DeckDoc;
  onPickAlt?: (row: "hero" | DeckLevel, col: number, pick: number) => void;
  /** Kits the deck can be re-baked in — only kits the server can resolve. */
  kits?: string[];
  onKitSwitch?: (kit: string, appearance: DeckAppearance) => void;
  onRetailor?: () => void;
  onExport?: () => void;
  onDelete?: () => void;
  canManage?: boolean;
  className?: string;
  /** element mode: the edit-mode cell handed to the page's Dock (DeckApp's StagePick) */
  onStagePick?: (pick: StagePick | null) => void;
}

const STYLE = KIT_SHADOW_CSS + "\n/* chrome */\n:host { display: block; height: 100%; }\n" + chromeCss;

/** Write the deck's baked kit theme into its style slot (idempotent). */
function paint(shadow: ShadowRoot, deck: DeckDoc) {
  const slot = shadow.querySelector<HTMLStyleElement>("style[data-prism-deck-theme]");
  const css = deckThemeCss(deck.theme);
  if (slot && slot.textContent !== css) slot.textContent = css;
}

export function DeckShadowHost(props: DeckShadowHostProps) {
  const { deck, className } = props;
  const hostRef = useRef<HTMLDivElement>(null);
  const rootRef = useRef<Root | null>(null);
  // latest props for the imperative nested render
  const propsRef = useRef(props);
  propsRef.current = props;

  // create shadow + nested React root once (StrictMode-safe: fresh mount node)
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    ensureKitGlobals();
    const shadow = host.shadowRoot ?? host.attachShadow({ mode: "open" });
    if (!shadow.querySelector("style[data-prism-kit-style]")) {
      const style = document.createElement("style");
      style.dataset.prismKitStyle = "1";
      style.textContent = STYLE;
      shadow.appendChild(style);
    }
    // The deck's own paint goes AFTER the kit sheets so it wins by order.
    if (!shadow.querySelector("style[data-prism-deck-theme]")) {
      const theme = document.createElement("style");
      theme.dataset.prismDeckTheme = "1";
      shadow.appendChild(theme);
    }
    // fresh mount node each setup so createRoot never double-binds a node
    shadow.querySelector(".deck-mount")?.remove();
    const mount = document.createElement("div");
    mount.className = "deck-mount";
    mount.style.height = "100%";
    shadow.appendChild(mount);
    const root = createRoot(mount);
    rootRef.current = root;
    const p = propsRef.current;
    paint(shadow, p.deck);
    root.render(<DeckApp {...p} />);
    return () => {
      rootRef.current = null;
      // This cleanup runs inside the OUTER root's commit; unmounting the
      // nested root synchronously here makes React log "Attempted to
      // synchronously unmount a root while React was already rendering".
      // Defer it past the commit, and remove THIS mount node rather than
      // querying — a StrictMode remount has already appended a fresh one.
      setTimeout(() => {
        root.unmount();
        mount.remove();
      }, 0);
    };
  }, []);

  // re-render the nested root when any prop changes
  useEffect(() => {
    const shadow = hostRef.current?.shadowRoot;
    if (shadow) paint(shadow, deck);
    rootRef.current?.render(<DeckApp {...props} />);
  });

  return <div ref={hostRef} className={className} style={{ height: "100%" }} data-testid="deck-host" />;
}
