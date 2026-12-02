// SPDX-License-Identifier: Apache-2.0
import { useEffect, useRef, useState } from "react";
import type { GpuSample } from "@/lib/gpu-api";
import { cn } from "@/lib/utils";

/**
 * ONE GPU'S CURRENT ACTIVITY — utilisation and VRAM as two curves on one
 * 0–100 % axis, against seconds ago. The arrangement follows nvtop (tall, two
 * lines, a time axis); the look is the design system's.
 *
 * ONE AXIS, NOT TWO: both series are percentages of their own whole, so they
 * share 0–100 honestly. The legend names each line with its current value, so
 * identity is never colour alone; the values are text tokens, only the lines
 * and swatches carry the series colour (chart-1, chart-2).
 *
 * DRAWN IN REAL PIXELS. The SVG is measured (ResizeObserver) and drawn at its
 * own width, so the axis text is never stretched the way a `viewBox` with
 * `preserveAspectRatio="none"` would stretch it.
 */
const H = 240;
const PAD = { left: 32, right: 8, top: 8, bottom: 20 } as const;
const Y_TICKS = [0, 25, 50, 75, 100];

export function UsageChart({
  samples,
  windowS,
  className,
  vramText,
}: {
  samples: readonly GpuSample[];
  /** How many seconds the x axis spans (the right edge is the newest sample). */
  windowS: number;
  /** "20.1 / 48.0 GB" — shown beside the VRAM legend entry. */
  vramText?: string;
  className?: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [w, setW] = useState(0);
  const [hover, setHover] = useState<number | null>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => setW(Math.floor(entry?.contentRect.width ?? 0)));
    ro.observe(el);
    setW(Math.floor(el.getBoundingClientRect().width));
    return () => ro.disconnect();
  }, []);

  const last = samples[samples.length - 1];
  const end = last?.t ?? 0;
  const plotW = Math.max(0, w - PAD.left - PAD.right);
  const plotH = H - PAD.top - PAD.bottom;
  const x = (t: number) => PAD.left + plotW * (1 - Math.min(windowS, Math.max(0, end - t)) / windowS);
  const y = (v: number) => PAD.top + plotH * (1 - Math.max(0, Math.min(100, v)) / 100);
  const path = (pick: (s: GpuSample) => number) =>
    samples.map((s, i) => `${i ? "L" : "M"}${x(s.t).toFixed(1)},${y(pick(s)).toFixed(1)}`).join("");
  const xTicks = Array.from({ length: Math.floor(windowS / 60) + 1 }, (_, i) => i * 60);
  const shown = hover === null ? undefined : samples[hover];

  return (
    <div className={cn("min-w-0", className)}>
      <div className="mb-1 flex flex-wrap items-baseline gap-x-4 gap-y-1 text-xs tabular-nums">
        <span className="inline-flex items-baseline gap-1.5">
          <span aria-hidden="true" className="inline-block h-[2px] w-[12px] self-center bg-chart-1" />
          <span className="text-fg-muted">Busy</span>
          <span className="font-medium text-fg">{last ? `${Math.round(last.util)} %` : "—"}</span>
        </span>
        <span className="inline-flex items-baseline gap-1.5">
          <span aria-hidden="true" className="inline-block h-[2px] w-[12px] self-center bg-chart-2" />
          <span className="text-fg-muted">VRAM</span>
          <span className="font-medium text-fg">{last ? `${Math.round(last.vramPct)} %` : "—"}</span>
          {vramText && <span className="text-fg-muted">{vramText}</span>}
        </span>
      </div>
      <div ref={ref} className="relative h-[240px] w-full">
        {w > 0 && (
          <svg
            width={w}
            height={H}
            className="block"
            role="img"
            aria-label={
              last
                ? `Busy ${Math.round(last.util)} percent, memory ${Math.round(last.vramPct)} percent, last ${Math.round(windowS / 60)} minutes`
                : "No readings yet"
            }
            onPointerMove={(e) => {
              if (samples.length < 2) return;
              const px = e.clientX - e.currentTarget.getBoundingClientRect().left;
              let best = 0;
              samples.forEach((s, i) => {
                if (Math.abs(x(s.t) - px) < Math.abs(x(samples[best]!.t) - px)) best = i;
              });
              setHover(best);
            }}
            onPointerLeave={() => setHover(null)}
          >
            {Y_TICKS.map((v) => (
              <g key={v}>
                <line
                  x1={PAD.left}
                  x2={w - PAD.right}
                  y1={y(v)}
                  y2={y(v)}
                  className="stroke-border"
                  strokeWidth={1}
                  strokeDasharray={v === 0 ? undefined : "2 4"}
                />
                <text x={PAD.left - 6} y={y(v) + 3} textAnchor="end" className="fill-fg-faint text-3xs">
                  {v}
                </text>
              </g>
            ))}
            {xTicks.map((s) => (
              <text
                key={s}
                x={PAD.left + plotW * (1 - s / windowS)}
                y={H - 4}
                textAnchor={s === 0 ? "end" : s === windowS ? "start" : "middle"}
                className="fill-fg-faint text-3xs"
              >
                {s === 0 ? "now" : `${s} s`}
              </text>
            ))}
            {samples.length > 1 && (
              <>
                <path d={path((s) => s.vramPct)} fill="none" className="stroke-chart-2" strokeWidth={2}
                  strokeLinejoin="round" strokeLinecap="round" />
                <path d={path((s) => s.util)} fill="none" className="stroke-chart-1" strokeWidth={2}
                  strokeLinejoin="round" strokeLinecap="round" />
              </>
            )}
            {shown && (
              <line x1={x(shown.t)} x2={x(shown.t)} y1={PAD.top} y2={PAD.top + plotH}
                className="stroke-fg-muted" strokeWidth={1} />
            )}
          </svg>
        )}
        {samples.length < 2 && (
          <p className="absolute inset-0 flex items-center justify-center text-xs text-fg-faint">
            Collecting readings…
          </p>
        )}
        {shown && (
          <div className="pointer-events-none absolute right-2 top-2 rounded border border-border bg-surface-elevated px-2 py-1 text-2xs tabular-nums text-fg">
            {Math.round(end - shown.t)} s ago · busy {Math.round(shown.util)} % · VRAM{" "}
            {Math.round(shown.vramPct)} %
          </div>
        )}
      </div>
    </div>
  );
}
