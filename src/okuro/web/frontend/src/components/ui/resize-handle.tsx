// <!-- AGENT_HEADER
// role: code
// purpose: ResizeHandle — a vertical separator that sets the width of the pane
//   to its left (owner 2026-11-04: Made's folder list). Drag it (pointer
//   capture: the drag keeps going outside the handle), or focus it and use the
//   arrow keys (Shift = four steps, Home / End = the narrowest / widest);
//   double-click puts it back to its default. ARIA: role="separator",
//   aria-orientation="vertical", aria-valuenow/min/max in the caller's unit
//   (`unitPx` px each — Made keeps rem, the design system's unit, so a drag
//   reads pixels through the root font size). Drawn with the
//   design tokens the app's other separators use (task-detail's row handle):
//   a w-2 hit zone, a 1 px border-token hairline that grows to 3 px accent on
//   hover, focus or drag. The focus RING is the engine's, as for every
//   primitive (emit.py _focus_ring_rule) — a ring of its own was a second
//   focus answer (test_interaction one-focus-answer gate). The caller keeps
//   the value (and persists it).
// index: clampWidth | ResizeHandle
// AGENT_HEADER_END -->
import { useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { cn } from "@/lib/utils";

/** `value` held inside [min, max], to two decimals. */
export function clampWidth(value: number, min: number, max: number): number {
  return Math.round(Math.min(max, Math.max(min, value)) * 100) / 100;
}

export function ResizeHandle({
  value,
  min,
  max,
  onChange,
  onReset,
  label,
  step = 16,
  unitPx = 1,
  unit = "px",
  className,
}: {
  /** the pane's width now, in the caller's unit */
  value: number;
  min: number;
  max: number;
  onChange: (value: number) => void;
  /** double-click: back to the default */
  onReset: () => void;
  /** what it resizes: "Resize the folder list" */
  label: string;
  /** units per arrow key (Shift: four) */
  step?: number;
  /** px in one unit — how a drag's pixels become the unit (1 = px) */
  unitPx?: number;
  /** the unit's name, for aria-valuetext */
  unit?: string;
  className?: string;
}) {
  const drag = useRef<{ x: number; from: number; id: number } | null>(null);
  const [dragging, setDragging] = useState(false);
  const set = (v: number) => onChange(clampWidth(v, min, max));

  function onPointerDown(e: PointerEvent<HTMLDivElement>) {
    if (e.button !== 0) return;
    e.preventDefault();
    e.currentTarget.setPointerCapture?.(e.pointerId);
    drag.current = { x: e.clientX, from: value, id: e.pointerId };
    setDragging(true);
  }
  function onPointerMove(e: PointerEvent<HTMLDivElement>) {
    const d = drag.current;
    if (!d) return;
    set(d.from + (e.clientX - d.x) / unitPx);
  }
  function onPointerUp(e: PointerEvent<HTMLDivElement>) {
    const d = drag.current;
    if (!d) return;
    e.currentTarget.releasePointerCapture?.(d.id);
    drag.current = null;
    setDragging(false);
  }
  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    const by = e.shiftKey ? step * 4 : step;
    const next = e.key === "ArrowRight" ? value + by
      : e.key === "ArrowLeft" ? value - by
      : e.key === "Home" ? min
      : e.key === "End" ? max
      : null;
    if (next === null) return;
    e.preventDefault();
    set(next);
  }

  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      aria-valuenow={value}
      aria-valuemin={min}
      aria-valuemax={max}
      aria-valuetext={`${value} ${unit}`}
      tabIndex={0}
      title="Drag to resize · double-click resets"
      data-dragging={dragging || undefined}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerUp}
      onKeyDown={onKeyDown}
      onDoubleClick={onReset}
      className={cn(
        "group flex w-2 cursor-col-resize touch-none select-none justify-center rounded-sm",
        className,
      )}
    >
      <span aria-hidden="true" className={cn(
        "pointer-events-none block h-full w-px bg-border transition-all duration-150",
        "group-hover:w-[3px] group-hover:bg-accent/70 group-focus-visible:w-[3px] group-focus-visible:bg-accent/70",
        dragging && "w-[3px] bg-accent/70",
      )} />
    </div>
  );
}
