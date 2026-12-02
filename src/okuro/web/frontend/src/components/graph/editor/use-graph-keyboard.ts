// <!-- AGENT_HEADER
// role: code
// purpose: KEYBOARD SHORTCUTS shared by the graph editors — undo/redo,
//   copy/paste, WASD align, the Space-pan guard — armed only while the
//   editor's pane is the one on screen.
// AGENT_HEADER_END -->
import React from "react";

export type AlignDir = "left" | "right" | "top" | "bottom";

// Keyed by e.code (physical key) — macOS Option+letter mutates e.key into a
// special char (å/ß/∑/∂), so e.key would never match here.
const ALIGN_KEYS: Record<string, AlignDir> = { KeyA: "left", KeyD: "right", KeyW: "top", KeyS: "bottom" };

/** What a view answers to. A missing action is a key that falls through to
 *  the browser — that is how a view opts out. */
export interface GraphKeyActions {
  undo?: () => void;
  redo?: () => void;
  copy?: () => boolean;
  /** true when something was pasted (the key is then swallowed) */
  paste?: () => boolean;
  /** true when it aligned — with fewer than two selected the chord falls
   *  through, so the OS default (Ctrl+A select-all) still works */
  align?: (dir: AlignDir) => boolean;
  /** The view's own keys, asked after the shared ones. `k` is the lower-cased
   *  key. Return true when handled. */
  extra?: (e: KeyboardEvent, k: string) => boolean | void;
}

export interface GraphKeyboardOptions {
  /** usePaneKeyboardArmed(): a mounted editor on another pane must not
   *  answer keys meant for the one on screen. */
  armed: boolean;
  /** Read on every key, so handlers are this render's, never a stale closure. */
  actions: () => GraphKeyActions;
  /** The editor's root, for the Space-pan guard. Default `.fd-root`. */
  rootSelector?: string;
  /** The Space-pan guard (default on). A view whose own controls sit beside the
   *  canvas (Studio's Library, its dots) turns it off: the guard swallows Space
   *  everywhere outside a text box, so Space would no longer press a button. */
  spaceGuard?: boolean;
}

/**
 * One keyboard, every editor — /flow's handler, lifted out unchanged
 * (owner ruling 2026-10-11, option A, step 3).
 */
export function useGraphKeyboard({ armed, actions, rootSelector = ".fd-root", spaceGuard = true }: GraphKeyboardOptions) {
  const live = React.useRef(actions);
  live.current = actions;

  React.useEffect(() => {
    if (!armed) return;
    // Figma-style align modifier differs by OS: Option(Alt) on macOS, Ctrl on
    // Windows, Super(Meta) on Linux — so the chord feels native everywhere.
    const ua = (typeof navigator !== "undefined" && navigator.userAgent) || "";
    const isMac = /Mac/i.test(ua);
    const isWin = /Win/i.test(ua);
    const root = () => document.querySelector(rootSelector);

    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      const tag = (t && t.tagName) || "";
      if (t && (t.isContentEditable || tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT")) return;
      // Space is the canvas pan-activation key (flow-canvas panActivationKeyCode).
      // React Flow reads it off window without preventDefault, so the browser
      // also scrolls the page and keyboard-activates whatever shell control
      // still holds focus — lighting its focus-visible underline. Swallow the
      // default, blur any focused control outside the editor root, and flag
      // .fd-panning so the Space+drag pan can't start a native text selection.
      if (e.code === "Space") {
        if (!spaceGuard) return;
        e.preventDefault();
        const r = root();
        const ae = document.activeElement as HTMLElement | null;
        if (ae && ae !== document.body && !(r && r.contains(ae)) && typeof ae.blur === "function") ae.blur();
        if (r) r.classList.add("fd-panning");
        return;
      }
      const a = live.current();
      const k = (e.key || "").toLowerCase();
      const alignMod = isMac ? e.altKey : isWin ? e.ctrlKey : e.metaKey;
      if (alignMod && ALIGN_KEYS[e.code]) {
        if (a.align && a.align(ALIGN_KEYS[e.code]!)) e.preventDefault();
        return;
      }
      if (e.metaKey || e.ctrlKey) {
        if (k === "z" && a.undo && a.redo) {
          e.preventDefault();
          if (e.shiftKey) a.redo();
          else a.undo();
          return;
        }
        if (k === "y" && a.redo) {
          e.preventDefault();
          a.redo();
          return;
        }
        if (k === "c" && a.copy) {
          a.copy();
          return;
        }
        if (k === "v" && a.paste) {
          if (a.paste()) e.preventDefault();
          return;
        }
      }
      if (a.extra && a.extra(e, k)) e.preventDefault();
    };
    // Clear the pan flag when Space is released (or focus is lost mid-pan, e.g.
    // alt-tab) so text selection is restored immediately.
    const onKeyUp = (e: KeyboardEvent) => {
      if (e.code === "Space") root()?.classList.remove("fd-panning");
    };
    const onBlur = () => root()?.classList.remove("fd-panning");
    window.addEventListener("keydown", onKey);
    window.addEventListener("keyup", onKeyUp);
    window.addEventListener("blur", onBlur);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("keyup", onKeyUp);
      window.removeEventListener("blur", onBlur);
    };
  }, [armed, rootSelector, spaceGuard]);
}
