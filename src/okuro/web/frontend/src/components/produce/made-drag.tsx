// <!-- AGENT_HEADER
// role: code
// purpose: Made's drags on POINTER events — results (one, or the whole
//   selection), a folder, a run — onto a folder, "No folder" or an
//   extension's drop place (owner 2026-11-05: "i cannot select multiple or
//   single images and move them to a folder"). WHY NOT HTML5 drag and drop:
//   the owner's window is pywebview + QtWebEngine on Qt's WAYLAND plugin
//   (Ubuntu 26.04 ships no X11 session — web_launcher.py), and an HTML5 drag
//   there goes through the platform's drag protocol, where Qt has a record of
//   drag-and-drop defects; measured in headless Chromium the same drop files
//   fine. Pointer events never leave the page, so the move works in every
//   engine — Qt on Wayland, Chromium, Firefox (which never starts a drag from
//   a <button>), WebKit.
//   How: a press on a source arms a drag; 6 px of movement starts it (a click
//   stays a click — select, Ctrl/Shift as before); a small label follows the
//   pointer; the drop place under it ([data-made-drop] = a folder's id ·
//   "none" · "x:<action id>" — the tree's own keys) lights up; release drops there, Escape or a
//   release elsewhere cancels; the tree's scroller follows the pointer near
//   its top or bottom edge. The click a drag's release would cause is
//   swallowed. Mouse and pen only — a finger scrolls (the bar's "Move to
//   folder" files on a phone). The tree says what a drop on a key does
//   (useMadeDrops) — its own fileInto / dropOnAction, the same as a drop.
//   A drop place also learns WHERE it was dropped (Studio's canvas, S2-b,
//   places the Thing there); the label's hint is the place's own words.
//   While a press is armed NO native drag may start from the source (a
//   picture or a link in it is natively draggable): the browser would start an
//   HTML5 drag, cancel the pointer (pointercancel) and the release would never
//   come (measured 2026-11-08: Studio's strip — dragstart on the IMG, then
//   pointercancel, no drop). A cancelled press ends the drag — nothing stays
//   armed for a later click to drop.
// index: StepDrag | DragWhat | useMadeDrag | useMadeDragging | useMadeDrops | pressToDrag | MadeDragGhost
// AGENT_HEADER_END -->
import { useEffect, useSyncExternalStore } from "react";
import { createPortal } from "react-dom";
import { useFrameStamp } from "@/lib/ground-portal";
import type { MadeDrag } from "./made-folders";

/** A STEP dragged from Studio's Library (S4): the canvas adds that step where it
 *  is dropped. Never a Made result: Made's own drop places ignore it. */
export type StepDrag = { step: string };

/** What a drag carries and what it is called on its label — and, when the
 *  source knows it, the medium it is (Studio's canvas pre-loads that medium's
 *  reader as the drag starts; unknown = nothing is pre-loaded). */
export type DragWhat = { what: MadeDrag | StepDrag; label: string; media?: string };

type Live = DragWhat & { x: number; y: number; over: string | null };

let live: Live | null = null;
const subs = new Set<() => void>();
const emit = () => subs.forEach((f) => f());
const subscribe = (f: () => void) => {
  subs.add(f);
  return () => subs.delete(f);
};

/** The drag under way (null = none) — what a drop place reads to light up. */
export function useMadeDrag(): Live | null {
  return useSyncExternalStore(subscribe, () => live, () => null);
}

/** Whether a drag is under way — a yes/no that changes twice a drag, so a page reads it
 *  without a render per pointer move (Studio's panel steps aside on a phone, S4). */
export function useMadeDragging(): boolean {
  return useSyncExternalStore(subscribe, () => live !== null, () => false);
}

type Resolve = (key: string, what: MadeDrag | StepDrag, at: { x: number; y: number }) => void;
let resolver: Resolve | null = null;

/** What a drop on a place's key does, while the caller (the tree) is mounted. */
export function useMadeDrops(resolve: Resolve) {
  useEffect(() => {
    resolver = resolve;
    return () => {
      if (resolver === resolve) resolver = null;
    };
  }, [resolve]);
}

/** The drop place under a point (the label never is: pointer-events none). */
function placeAt(x: number, y: number): string | null {
  const el = document.elementFromPoint(x, y);
  const place = el && (el as Element).closest ? (el as Element).closest("[data-made-drop]") : null;
  return place?.getAttribute("data-made-drop") ?? null;
}

/** Keep the tree's list moving while the pointer rests near its top or bottom. */
function edgeScroll(x: number, y: number) {
  const box = document.querySelector<HTMLElement>("[data-made-tree-scroll]");
  if (!box) return;
  const r = box.getBoundingClientRect();
  if (x < r.left || x > r.right) return;
  const edge = 32;
  if (y > r.bottom - edge && y <= r.bottom) box.scrollTop += 12;
  else if (y < r.top + edge && y >= r.top) box.scrollTop -= 12;
}

const THRESHOLD = 6;

/** The press on a drag source: arms the drag; `start` says what it carries,
 *  read only when the pointer has moved far enough (a click never asks). */
export function pressToDrag(e: React.PointerEvent, start: () => DragWhat | null) {
  if (e.button !== 0 || e.pointerType === "touch") return;
  const x0 = e.clientX;
  const y0 = e.clientY;
  let started = false;
  const finish = () => {
    window.removeEventListener("pointermove", move, true);
    window.removeEventListener("pointerup", up, true);
    window.removeEventListener("pointercancel", cancel, true);
    window.removeEventListener("dragstart", noNative, true);
    window.removeEventListener("keydown", key, true);
    live = null;
    emit();
  };
  // the source's picture or link would start an HTML5 drag and cancel the pointer
  const noNative = (ev: DragEvent) => ev.preventDefault();
  const cancel = () => finish();
  const move = (ev: PointerEvent) => {
    if (!started) {
      if (Math.hypot(ev.clientX - x0, ev.clientY - y0) < THRESHOLD) return;
      const what = start();
      if (!what) return finish();
      started = true;
      live = { ...what, x: ev.clientX, y: ev.clientY, over: null };
    }
    ev.preventDefault();
    edgeScroll(ev.clientX, ev.clientY);
    live = { ...live!, x: ev.clientX, y: ev.clientY, over: placeAt(ev.clientX, ev.clientY) };
    emit();
  };
  const up = (ev: PointerEvent) => {
    if (started && live) {
      const place = placeAt(ev.clientX, ev.clientY);
      const what = live.what;
      // the click this release would cause is not a selection
      const swallow = (c: MouseEvent) => {
        c.stopPropagation();
        c.preventDefault();
      };
      window.addEventListener("click", swallow, { capture: true, once: true });
      setTimeout(() => window.removeEventListener("click", swallow, true), 0);
      finish();
      if (place && resolver) resolver(place, what, { x: ev.clientX, y: ev.clientY });
      return;
    }
    finish();
  };
  const key = (ev: KeyboardEvent) => {
    if (ev.key === "Escape" && started) {
      ev.preventDefault();
      finish();
    }
  };
  window.addEventListener("pointermove", move, true);
  window.addEventListener("pointerup", up, true);
  window.addEventListener("pointercancel", cancel, true);
  window.addEventListener("dragstart", noNative, true);
  window.addEventListener("keydown", key, true);
}

/** The label that follows the pointer while something is dragged. It leaves
 *  the tree for <body>, so it carries the ground (and rung) of the tab it was
 *  rendered in — read off a probe that stays where the tab put it. */
export function MadeDragGhost({ hint = "drop on a folder" }: { hint?: string } = {}) {
  const d = useMadeDrag();
  const { probe, frameProps } = useFrameStamp();
  return (
    <>
      <span {...probe} />
      {d && createPortal(
        <div {...frameProps} aria-hidden="true" style={{ left: d.x + 12, top: d.y + 12 }}
          className="pointer-events-none fixed z-50 rounded-sm border border-border bg-surface-elevated px-[var(--sh-s-8)] py-[var(--sh-s-4)] text-2xs text-fg shadow-lg">
          {d.label}
          {d.over ? null : <span className="ml-[var(--sh-s-8)] text-3xs text-fg-muted">{hint}</span>}
        </div>,
        document.body,
      )}
    </>
  );
}
