// THE author-picked colour palette — one module, every surface that lets a
// person (or an agent) colour something: flow nodes, groups, edges, gantt
// bars, mermaid export, scribble strokes.
//
// Owner ruling 2026-10-05 (option C): every colour comes from the design
// engine. A picked colour is therefore a SLOT, never a hex:
//
//   category-1 … category-5    the standard set every kit carries
//                              (engine Categories: blue green amber pink violet)
//   additional-1 … additional-10   the kit's own extras, when it authors them
//
// The engine emits each slot with its computed ink (`--<slot>-foreground`), so
// text on a coloured ground is the engine's answer too — no luminance maths
// here. What is STORED is the slot name; what is PAINTED is `var(--<slot>)`,
// so a kit switch repaints every saved flow with no data change.
//
// LEGACY: flows saved before the ruling carry `#rrggbb` (the retired 16-hue
// swatch set). They are mapped to the nearest category ON READ — nothing is
// rewritten until the author picks again.

import { useEffect, useState } from "react";

const SLOT_RE = /^(category-[1-5]|additional-(?:10|[1-9]))$/;
const SLOT_VAR_RE = /^var\(--(category-[1-5]|additional-(?:10|[1-9]))\)$/;
const SIGNAL_VAR_RE = /^var\(--color-(?:status-)?(error|warning|info|success)\)$/;
const HEX_RE = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i;

export const CATEGORY_SLOTS = ["category-1", "category-2", "category-3", "category-4", "category-5"] as const;
export const ADDITIONAL_SLOTS = Array.from({ length: 10 }, (_, i) => `additional-${i + 1}`);

export function isSlot(value: unknown): value is string {
  return typeof value === "string" && SLOT_RE.test(value);
}

function rootValue(name: string): string {
  try {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  } catch {
    return "";
  }
}

function rgbOf(hex: string): [number, number, number] | null {
  const m = HEX_RE.exec(hex.trim());
  if (!m) return null;
  let h = m[1]!;
  if (h.length === 3) h = h.split("").map((c) => c + c).join("");
  return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16)) as [number, number, number];
}

/** The category whose colour is closest to `hex`. `values` are the categories'
 *  CURRENT values (read from the engine sheet by default), so the mapping
 *  follows the kit; with no readable sheet it falls back to category-1. */
export function nearestCategory(hex: string, values?: readonly string[]): string {
  const target = rgbOf(hex);
  const vals = values ?? CATEGORY_SLOTS.map((s) => rootValue(`--${s}`));
  if (!target) return CATEGORY_SLOTS[0];
  let best: string = CATEGORY_SLOTS[0];
  let bestD = Infinity;
  vals.forEach((v, i) => {
    const rgb = rgbOf(v);
    if (!rgb) return;
    const d = rgb.reduce((acc, c, k) => acc + (c - target[k]!) ** 2, 0);
    if (d < bestD) {
      bestD = d;
      best = CATEGORY_SLOTS[i]!;
    }
  });
  return best;
}

/** The slot a stored colour stands for: a slot as-is, a legacy hex mapped to
 *  its nearest category, anything else (empty, a var(), garbage) → undefined. */
export function slotOf(stored: unknown): string | undefined {
  if (isSlot(stored)) return stored;
  if (typeof stored === "string" && HEX_RE.test(stored)) return nearestCategory(stored);
  return undefined;
}

/** What to PAINT for a stored colour: `var(--<slot>)`. A value that is already
 *  a var() (a view's own role colour, e.g. the accent) passes through. */
export function paintOf(stored: unknown): string | undefined {
  if (typeof stored === "string" && stored.startsWith("var(")) return stored;
  const slot = slotOf(stored);
  return slot ? `var(--${slot})` : undefined;
}

/** The ink for text ON a painted colour — the engine's computed foreground for
 *  a slot, the per-role ink for a signal colour, and for the accent (or any
 *  other role var) the engine's contrast partner of the accent,
 *  `--color-fg-inverse`. */
export function inkOf(paint: string | undefined): string {
  const m = paint ? SLOT_VAR_RE.exec(paint) : null;
  if (m) return `var(--${m[1]}-foreground)`;
  // A signal role colour (a /workflows node by risk): the engine's per-role ink.
  const sig = paint ? SIGNAL_VAR_RE.exec(paint) : null;
  if (sig) return `var(--color-status-${sig[1]}-foreground)`;
  return "var(--color-fg-inverse)";
}

/** Resolve a painted var() to the literal the active sheet gives it — ONLY for
 *  sinks that cannot read CSS (mermaid source text, a PNG). Read at the moment
 *  of export, never cached, so it is never stale. */
export function resolvePaint(paint: string | undefined, fallback = ""): string {
  if (!paint) return fallback;
  const m = /^var\((--[a-z0-9-]+)\)$/.exec(paint);
  if (!m) return paint;
  return rootValue(m[1]!) || fallback;
}

/** The slots a picker offers: the five categories, then each additional colour
 *  the ACTIVE kit actually emits. Read at render; re-read on kit change. */
export function availableSlots(): string[] {
  return [...CATEGORY_SLOTS, ...ADDITIONAL_SLOTS.filter((s) => rootValue(`--${s}`) !== "")];
}

/** `availableSlots()` as React state, re-read when the engine sheet changes
 *  (lib/theme reloadEngineSheet dispatches `okuro:engine-sheet-changed`), so a
 *  kit that adds or drops additional colours updates every open picker. */
export function usePaletteSlots(): string[] {
  const [slots, setSlots] = useState<string[]>(() => availableSlots());
  useEffect(() => {
    const reread = () => setSlots(availableSlots());
    window.addEventListener("okuro:engine-sheet-changed", reread);
    return () => window.removeEventListener("okuro:engine-sheet-changed", reread);
  }, []);
  return slots;
}
