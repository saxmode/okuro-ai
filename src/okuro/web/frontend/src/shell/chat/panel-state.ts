// SPDX-License-Identifier: Apache-2.0
/**
 * THE CHAT PANEL'S PER-VIEWER STATE AND THE ONE LAYOUT TOKEN IT DRIVES.
 *
 * THE SQUEEZE IS ONE TOKEN. `--sh-right-edge` on `<html>` is the panel's live
 * width (0px while closed). `chat-panel.css` reads it in exactly the places
 * that anchor to the window's right edge: `.app`'s right padding (so `.plane`,
 * the 100cqw container, reflows by itself), `--sh-overlay-right` (the plate's
 * notch and every frame drawer), the bottom-right plate and the fixed hosts
 * beside it. The window controls are NOT on the list — `right:0` inside the
 * padded `.app` is still the window's edge, which is the owner's "the
 * window-control icons top right do not move" (D1).
 *
 * STORAGE (owner D1 + D3):
 *   width       localStorage   — a per-viewer convenience, every window
 *   open        sessionStorage — this window's panel, survives a reload
 *   session id  sessionStorage — ONE session per window, alive while it lives
 *   model       localStorage   — the viewer's last pick
 *   all tools   localStorage   — the "All okuro tools" switch, for new sessions
 *   auto-approve localStorage  — the "Auto-approve" switch, for new sessions
 *   co-presence localStorage   — "okuro on the page" (spike), this viewer
 *   (a running session's own switches live on its row; these are the
 *   defaults the next session starts with)
 * Every access is wrapped: a private window or blocked storage must still
 * render the panel, just without memory.
 */

export const PANEL_MIN_W = 340;
export const PANEL_MAX_W = 720;

const K_WIDTH = "okuro-chat-panel-width";
const K_OPEN = "okuro-chat-panel-open";
const K_SESSION = "okuro-chat-panel-session";
const K_MODEL = "okuro-chat-panel-model";
const K_ALL_TOOLS = "okuro-chat-panel-all-tools";
const K_AUTO_APPROVE = "okuro-chat-panel-auto-approve";
const K_COPRESENCE = "okuro-chat-panel-copresence";

/** `clamp(340px, 28vw, 480px)` — the analysis' default, in pixels. */
export function defaultPanelWidth(viewport: number): number {
  return Math.round(Math.min(480, Math.max(PANEL_MIN_W, viewport * 0.28)));
}

/** A width never wider than half the window, never under the minimum. */
export function clampPanelWidth(px: number, viewport: number): number {
  const max = Math.max(PANEL_MIN_W, Math.min(PANEL_MAX_W, Math.floor(viewport * 0.5)));
  return Math.round(Math.min(max, Math.max(PANEL_MIN_W, px)));
}

function read(store: "local" | "session", key: string): string | null {
  try {
    return (store === "local" ? window.localStorage : window.sessionStorage).getItem(key);
  } catch {
    return null;
  }
}

function write(store: "local" | "session", key: string, value: string | null): void {
  try {
    const s = store === "local" ? window.localStorage : window.sessionStorage;
    if (value == null) s.removeItem(key);
    else s.setItem(key, value);
  } catch {
    /* storage unavailable — the panel works, it just forgets */
  }
}

export function loadWidth(viewport: number): number {
  const n = Number(read("local", K_WIDTH));
  return Number.isFinite(n) && n > 0 ? clampPanelWidth(n, viewport) : defaultPanelWidth(viewport);
}
export const saveWidth = (px: number) => write("local", K_WIDTH, String(Math.round(px)));

export const loadOpen = () => read("session", K_OPEN) === "1";
export const saveOpen = (open: boolean) => write("session", K_OPEN, open ? "1" : null);

export const loadSessionId = () => read("session", K_SESSION);
export const saveSessionId = (id: string | null) => write("session", K_SESSION, id);

export interface ModelChoice {
  provider: string;
  model: string | null;
}
export function loadModel(): ModelChoice | null {
  try {
    const v = JSON.parse(read("local", K_MODEL) ?? "null") as ModelChoice | null;
    return v && typeof v.provider === "string" ? v : null;
  } catch {
    return null;
  }
}
export const saveModel = (m: ModelChoice) => write("local", K_MODEL, JSON.stringify(m));

export const loadAllTools = () => read("local", K_ALL_TOOLS) === "1";
export const saveAllTools = (on: boolean) => write("local", K_ALL_TOOLS, on ? "1" : null);
export const loadAutoApprove = () => read("local", K_AUTO_APPROVE) === "1";
export const saveAutoApprove = (on: boolean) => write("local", K_AUTO_APPROVE, on ? "1" : null);
export const loadCopresence = () => read("local", K_COPRESENCE) === "1";
export const saveCopresence = (on: boolean) => write("local", K_COPRESENCE, on ? "1" : null);

/** Write the layout token. `width` is the open width; closed writes 0px. */
export function applyRightEdge(open: boolean, width: number, root: HTMLElement = document.documentElement): void {
  root.style.setProperty("--sh-chat-w", `${width}px`);
  root.style.setProperty("--sh-right-edge", open ? `${width}px` : "0px");
  if (open) root.setAttribute("data-chat-panel", "open");
  else root.removeAttribute("data-chat-panel");
}

/** Cmd/Ctrl+J — a code search found no other owner of J (analysis §4). */
export function isPanelShortcut(e: Pick<KeyboardEvent, "key" | "metaKey" | "ctrlKey" | "altKey" | "shiftKey">): boolean {
  return (e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "j";
}
