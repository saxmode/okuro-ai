// THE ONE role -> class renderer. The BE (state_reader.py) decides which ROLE
// a backend state plays and ships it as `color_class`; FE-only states get
// their role from lib/status-vocabulary.ts. This file is the only place a
// role becomes a class or a CSS custom-property name, and every value here
// is a NAME the design engine refills per ground (adapter.ground_declarations)
// — never a colour. The kit decides what accent / info / ... look like.
//
// Role meanings (owner ruling 2026-10-05): accent = in flight, info =
// waiting on the system, warning = waiting on a human, success = done,
// error = failed, neutral = not started / closed.
//
// History: docs/audit-2026-05-26/02-frontend-state-audit.md §6.

import type { ColorClass } from "@/types/api";

export const COLOR_CLASSES: readonly ColorClass[] = [
  "neutral",
  "accent",
  "info",
  "warning",
  "error",
  "success",
];

/** Narrow an untyped role string (BE payload, legacy prop) to a ColorClass.
 *  Unknown and empty collapse to neutral, as `_color_for` does server-side. */
export function asColorClass(value: string | null | undefined): ColorClass {
  return (COLOR_CLASSES as readonly string[]).includes(value ?? "")
    ? (value as ColorClass)
    : "neutral";
}

export const TONE_BORDER: Record<ColorClass, string> = {
  neutral: "border-border",
  accent: "border-accent/50",
  info: "border-info/50",
  warning: "border-warning/50",
  error: "border-error/50",
  success: "border-success/50",
};

export const TONE_BG: Record<ColorClass, string> = {
  neutral: "bg-surface",
  accent: "bg-accent-subtle/30",
  info: "bg-info-subtle/30",
  warning: "bg-warning-subtle/30",
  error: "bg-error-subtle/30",
  success: "bg-success-subtle/30",
};

export const TONE_TEXT: Record<ColorClass, string> = {
  neutral: "text-tertiary",
  accent: "text-accent",
  info: "text-info",
  warning: "text-warning",
  error: "text-error",
  success: "text-success",
};

export const TONE_RAIL: Record<ColorClass, string> = {
  neutral: "bg-tertiary/40",
  accent: "bg-accent/60",
  info: "bg-info/60",
  warning: "bg-warning/60",
  error: "bg-error/60",
  success: "bg-success/60",
};

/** Solid dot / pip fill — status dots, timeline markers. */
export const TONE_DOT: Record<ColorClass, string> = {
  neutral: "bg-tertiary",
  accent: "bg-accent",
  info: "bg-info",
  warning: "bg-warning",
  error: "bg-error",
  success: "bg-success",
};

/** CSS colour VALUE for places that take a value, not a class: SVG
 *  stroke/fill attributes, inline style. A var() name with no fallback —
 *  the engine sheet always emits these, and a literal fallback is how a
 *  retired colour outlives its kit (DS audit 2026-10-04). */
export const TONE_VAR: Record<ColorClass, string> = {
  // Neutral = the tertiary ink, the same role neutral text uses (TONE_TEXT).
  // It was the border colour: #353535 on the dark ground, so a line into a
  // not-started part was invisible (MEASURED 2026-10-11, Pipeline replay).
  neutral: "var(--color-tertiary)",
  accent: "var(--color-accent)",
  info: "var(--color-status-info)",
  warning: "var(--color-status-warning)",
  error: "var(--color-status-error)",
  success: "var(--color-status-success)",
};

/**
 * Bundle the tone-token classes for one ColorClass into a single
 * object. C10 helper: replaces inline conditional chains in SubtaskCard,
 * PhaseDivider and BlockerCard with a single lookup. Undefined input
 * collapses to the neutral row — never thrown, since BE-supplied
 * snapshots always carry a value.
 */
export function renderTone(
  colorClass: ColorClass | undefined,
): { border: string; bg: string; rail: string; text: string; dot: string; value: string } {
  const cc = asColorClass(colorClass);
  return {
    border: TONE_BORDER[cc],
    bg: TONE_BG[cc],
    rail: TONE_RAIL[cc],
    text: TONE_TEXT[cc],
    dot: TONE_DOT[cc],
    value: TONE_VAR[cc],
  };
}
