// SPDX-License-Identifier: Apache-2.0
/**
 * EVERY CONTROL ANSWERS IN A 44PX ZONE ON A PHONE — class C6 of the phone
 * audit (2026-09-27), option A as the owner ruled it: a larger tap zone with
 * no layout change.
 *
 * Measured before: at 390px, 265 of 265 tap targets on /start/inbox and 315 of
 * 334 on /work/tasks were under WCAG 2.5.8's 24px, most of them 16px icons.
 *
 * WHY NOT A CSS PSEUDO-ELEMENT. An `::after` inset of −14px on every control
 * would cover the next control's glyph wherever two sit closer than 28px (the
 * inbox row: play · snooze · dismiss, 8px apart). A tap on the dismiss glyph's
 * edge would then snooze. Here a DIRECT hit always keeps its own target. Only
 * a tap that lands on nothing interactive is resolved, to the control whose
 * 44x44 zone (centred on it, or its own box when larger) contains the point.
 * If several zones contain it, the nearest centre wins.
 *
 * Touch only (the preceding pointerdown decides); a mouse is never redirected.
 * A tap on anything that is clickable without a role (computed
 * `cursor:pointer`, or a React press handler anywhere up to the root, e.g. a
 * `Row` with an onClick) is left alone. So is a
 * target that is not reachable at its own centre (under a sheet or the
 * footer). Scope: `.ph-main`. Sheets portalled to `<body>` are not covered.
 */
import { useEffect, type RefObject } from "react";

export const INTERACTIVE =
  "button:not([disabled]),a[href],[role=button],[role=tab],[role=checkbox],[role=switch]," +
  "[role=menuitem],[role=option],summary,input:not([type=hidden]):not([disabled]),select,textarea";

/** Half of the 44px zone. */
export const ZONE = 22;

export interface Box {
  left: number;
  top: number;
  width: number;
  height: number;
}

/** The index of the control whose zone holds (x, y), nearest centre first; -1 for none. */
export function pickTapTarget(x: number, y: number, boxes: Box[]): number {
  let best = -1;
  let bestD = Infinity;
  boxes.forEach((b, i) => {
    if (!b.width || !b.height) return;
    const cx = b.left + b.width / 2;
    const cy = b.top + b.height / 2;
    const dx = Math.abs(x - cx);
    const dy = Math.abs(y - cy);
    if (dx > Math.max(b.width / 2, ZONE) || dy > Math.max(b.height / 2, ZONE)) return;
    const d = Math.hypot(dx, dy);
    if (d < bestD) {
      bestD = d;
      best = i;
    }
  });
  return best;
}

/** Radix activates tabs on mousedown and menus on pointerdown, so a bare
 *  `.click()` is not enough: replay the whole press at the control's centre. */
function press(el: HTMLElement) {
  if (el.matches("input,textarea,select")) {
    el.focus();
    return;
  }
  const r = el.getBoundingClientRect();
  const at = { bubbles: true, cancelable: true, composed: true, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2, button: 0 };
  const touch = { ...at, pointerType: "touch", isPrimary: true, pointerId: 1 };
  el.dispatchEvent(new PointerEvent("pointerdown", touch));
  el.dispatchEvent(new MouseEvent("mousedown", at));
  el.dispatchEvent(new PointerEvent("pointerup", touch));
  el.dispatchEvent(new MouseEvent("mouseup", at));
  el.click();
}

/** Does anything between the tapped node and the root handle the press itself?
 *  A `div` with a React onClick and no role is clickable without saying so (the
 *  inbox row expands on a tap); redirecting its tap would swallow its handler.
 *  React 19 keeps each host node's props under `__reactProps$<id>`. */
const PRESS_PROPS = ["onClick", "onPointerDown", "onPointerUp", "onMouseDown", "onMouseUp", "onTouchEnd"];
function handlesPress(from: HTMLElement, root: HTMLElement): boolean {
  for (let n: HTMLElement | null = from; n && n !== root; n = n.parentElement) {
    const key = Object.keys(n).find((k) => k.startsWith("__reactProps$"));
    const props = key ? (n as unknown as Record<string, Record<string, unknown>>)[key] : undefined;
    if (props && PRESS_PROPS.some((p) => typeof props[p] === "function")) return true;
  }
  return false;
}

export function useTapAssist(rootRef: RefObject<HTMLElement | null>) {
  useEffect(() => {
    const root = rootRef.current;
    if (!root) return;
    let lastPointer = "";
    const onDown = (e: PointerEvent) => {
      if (e.isTrusted) lastPointer = e.pointerType;
    };
    const onClick = (e: MouseEvent) => {
      if (!e.isTrusted || lastPointer !== "touch") return;
      const t = e.target as HTMLElement | null;
      if (!t || t.closest(INTERACTIVE) || t.isContentEditable) return;
      if (getComputedStyle(t).cursor === "pointer" || handlesPress(t, root)) return;
      const els = [...root.querySelectorAll<HTMLElement>(INTERACTIVE)];
      const i = pickTapTarget(
        e.clientX,
        e.clientY,
        els.map((el) => el.getBoundingClientRect()),
      );
      const el = els[i];
      if (!el) return;
      const r = el.getBoundingClientRect();
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      if (!hit || !el.contains(hit)) return;
      e.preventDefault();
      e.stopPropagation();
      press(el);
    };
    root.addEventListener("pointerdown", onDown, true);
    root.addEventListener("click", onClick, true);
    return () => {
      root.removeEventListener("pointerdown", onDown, true);
      root.removeEventListener("click", onClick, true);
    };
  }, [rootRef]);
}
