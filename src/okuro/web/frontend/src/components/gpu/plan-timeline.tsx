// SPDX-License-Identifier: Apache-2.0
import { useRef, useState, type CSSProperties, type PointerEvent as ReactPointerEvent, type ReactNode, type WheelEvent } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { KIND_ICON } from "@/components/gpu/kind-icons";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { clock, gpuPlainApi, slotPaint, type PastBlock, type PlainBlock, type PlainView } from "@/lib/gpu-plain-api";

/**
 * The PLAN of the GPU page — what each card did, does and will do, on one
 * horizontal timeline per card (owner 2026-11-06: "the plan needs to keep the
 * historical data, i need to scroll back"). The live part (≈30 min back, now,
 * 3 h ahead) comes with the polled plain view; everything older is read from
 * `GET /api/gpu/past` for the window being looked at, as it scrolls into view.
 *
 * Drag the lanes (or scroll sideways) to go back; zoom 4 h / 24 h / 7 days;
 * "Now" returns to the live plan. Work from before okuro recorded each item's
 * card shows in its own lane, "card not recorded" — never guessed onto a card.
 */

const ZOOMS = [
  { id: "4h", label: "4 h", span: 4 * 3600, tick: 1800 },
  { id: "24h", label: "24 h", span: 24 * 3600, tick: 3 * 3600 },
  { id: "7d", label: "7 days", span: 7 * 86400, tick: 86400 },
] as const;
type Zoom = (typeof ZOOMS)[number];

type AnyBlock = (PlainBlock & Partial<Pick<PastBlock, "n" | "failed" | "models">>) & { fromPast?: boolean };
type Lane = { gpu: number | null; card: string; size?: string; blocks: AnyBlock[] };

/** "Thu 6 Nov" */
function day(ts: number): string {
  return new Date(ts * 1000).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
}

function tickLabel(t: number, z: Zoom): string {
  if (z.tick >= 86400) return day(t);
  const d = new Date(t * 1000);
  return d.getHours() === 0 && d.getMinutes() === 0 ? day(t) : clock(t);
}

/** Overlap-free rows, earliest first. */
function pack(blocks: AnyBlock[]): AnyBlock[][] {
  const rows: AnyBlock[][] = [];
  for (const b of [...blocks].sort((a, c) => a.start - c.start)) {
    const row = rows.find((r) => (r[r.length - 1]?.end ?? Number.POSITIVE_INFINITY) <= b.start + 1);
    if (row) row.push(b);
    else rows.push([b]);
  }
  return rows;
}

/** The lanes for [from, to]: the past (before the live plan starts) from
 *  `past`, the rest from the live plan — one source per moment, never both. */
function mergeLanes(v: PlainView, past: { lanes: { gpu: number | null; card: string; rows: PastBlock[][] }[] } | undefined,
  from: number, to: number): Lane[] {
  const tl = v.timeline;
  const lanes = new Map<string, Lane>();
  for (const l of tl.lanes) {
    lanes.set(String(l.gpu), { gpu: l.gpu, card: l.card, size: v.cards.find((c) => c.index === l.gpu)?.size, blocks: [] });
  }
  for (const l of past?.lanes ?? []) {
    const key = String(l.gpu);
    if (!lanes.has(key)) lanes.set(key, { gpu: l.gpu, card: l.card, blocks: [] });
    for (const b of l.rows.flat()) {
      if (b.start >= tl.from) continue;
      lanes.get(key)!.blocks.push({ ...b, end: Math.min(b.end ?? tl.from, tl.from), fromPast: true });
    }
  }
  for (const l of tl.lanes) {
    lanes.get(String(l.gpu))!.blocks.push(...l.rows.flat());
  }
  const out: Lane[] = [];
  for (const lane of lanes.values()) {
    lane.blocks = lane.blocks.filter((b) => (b.end ?? b.start + 1) > from && b.start < to);
    if (lane.gpu === null && lane.blocks.length === 0) continue; // "card not recorded" only when it has work here
    out.push(lane);
  }
  return out;
}

export function PlanTimeline({ v, onOpen }: { v: PlainView; onOpen: (id: string) => void }) {
  // CO-PRESENCE: the plan is a part of the page okuro's guide reads out.
  const { ref: coPlanRef } = useCopresenceTarget("ui:gpu.plan", "The plan");
  const tl = v.timeline;
  const [zoom, setZoom] = useState<Zoom>(ZOOMS[0]);
  // the right edge of the view; null = follows the live plan
  const [end, setEnd] = useState<number | null>(null);
  const liveEnd = tl.to;
  const to = end ?? liveEnd;
  const from = to - zoom.span;
  const span = zoom.span;

  // the past, read per window: snapped to the zoom so a small drag reuses it
  const needPast = from < tl.from;
  const qFrom = Math.floor((from - span / 2) / span) * span;
  const qTo = Math.ceil(Math.min(to, tl.from) / span) * span;
  const past = useQuery({
    queryKey: ["gpu", "past", qFrom, qTo],
    queryFn: () => gpuPlainApi.past(qFrom, qTo),
    enabled: needPast,
    placeholderData: keepPreviousData,
    staleTime: 60_000,
    refetchInterval: needPast && qTo > tl.now - span ? 60_000 : false,
  });

  const lanes = mergeLanes(v, needPast ? past.data : undefined, from, to);
  const night = [...tl.night, ...(needPast ? past.data?.night ?? [] : [])]
    .filter((n, i, all) => n.end > from && n.start < to && all.findIndex((m) => m.start === n.start) === i);

  const x = (t: number) => `${Math.min(100, Math.max(0, ((t - from) / span) * 100))}%`;
  const w = (a: number, b: number | null) =>
    `${Math.max(0.4, ((Math.min(b ?? a + span * 0.14, to) - Math.max(a, from)) / span) * 100)}%`;
  const ticks: number[] = [];
  for (let t = Math.ceil(from / zoom.tick) * zoom.tick; t <= to; t += zoom.tick) ticks.push(t);

  // drag / sideways scroll = move through time; a drag never opens a block
  const track = useRef<HTMLDivElement>(null);
  const drag = useRef<{ x: number; end: number; moved: boolean } | null>(null);
  const moveTo = (e: number) => setEnd(e >= liveEnd - 60 ? null : e);
  const pxToS = (px: number) => (px / Math.max(1, track.current?.clientWidth ?? 800)) * span;
  const onPointerDown = (e: ReactPointerEvent) => {
    if (e.button !== 0) return;
    drag.current = { x: e.clientX, end: to, moved: false };
  };
  const onPointerMove = (e: ReactPointerEvent) => {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.x;
    if (!d.moved && Math.abs(dx) < 4) return;
    if (!d.moved) (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
    d.moved = true;
    moveTo(d.end - pxToS(dx));
  };
  const onPointerUp = (e: ReactPointerEvent) => {
    const d = drag.current;
    drag.current = null;
    if (d?.moved) {
      (e.currentTarget as HTMLElement).releasePointerCapture?.(e.pointerId);
      const swallow = (ev: Event) => ev.stopPropagation();
      window.addEventListener("click", swallow, { capture: true, once: true });
      setTimeout(() => window.removeEventListener("click", swallow, { capture: true }), 0);
    }
  };
  const onWheel = (e: WheelEvent) => {
    const dx = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.shiftKey ? e.deltaY : 0;
    if (dx) moveTo(to + pxToS(dx));
  };
  const step = (dir: -1 | 1) => moveTo(to + dir * span * 0.5);

  return (
    <section ref={coPlanRef} aria-label="Plan">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-xs tracking-widest text-fg-subtle">
          PLAN{" "}
          <span className="tracking-normal text-fg-muted">
            · {day(from)} {clock(from)} – {day(to) === day(from) ? "" : `${day(to)} `}
            {clock(to)} · dashed = okuro's estimate
            {needPast && past.isFetching ? " · reading the past…" : ""}
          </span>
        </h2>
        <div className="flex items-center gap-1" role="group" aria-label="Move through time">
          {ZOOMS.map((z) => (
            <Chip key={z.id} on={z.id === zoom.id} onClick={() => setZoom(z)} label={`Show ${z.label}`}>
              {z.label}
            </Chip>
          ))}
          <span className="mx-1 h-4 w-px bg-border" aria-hidden />
          <Chip onClick={() => step(-1)} label="Earlier">
            <ChevronLeft className="size-3.5" aria-hidden />
          </Chip>
          <Chip onClick={() => step(1)} label="Later" disabled={end === null}>
            <ChevronRight className="size-3.5" aria-hidden />
          </Chip>
          <Chip onClick={() => setEnd(null)} label="Back to now" disabled={end === null}>
            Now
          </Chip>
        </div>
      </div>
      <div className="border border-border bg-surface-subtle p-3">
        <div className="overflow-x-auto">
          <div
            ref={track}
            className="min-w-[820px] cursor-grab touch-pan-y select-none active:cursor-grabbing"
            data-testid="plan-track"
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={onPointerUp}
            onPointerCancel={onPointerUp}
            onWheel={onWheel}
          >
            <div className="grid grid-cols-[96px_1fr]">
              <span />
              <div className="relative h-5 text-2xs text-fg-subtle">
                {ticks.map((t) => (
                  <span key={t} className="absolute -translate-x-1/2 whitespace-nowrap" style={{ left: x(t) }}>
                    {tickLabel(t, zoom)}
                  </span>
                ))}
              </div>
            </div>
            {lanes.map((lane, li) => (
              <div key={String(lane.gpu)} className="grid grid-cols-[96px_1fr] border-t border-border-subtle">
                <div className="py-2 pr-2 text-sm font-bold tracking-wide text-fg">
                  {lane.gpu === null ? <span className="text-xs font-normal text-fg-muted">{lane.card}</span> : lane.card}
                  {lane.size && (
                    <span className="block text-2xs font-normal tracking-normal text-fg-subtle">{lane.size} card</span>
                  )}
                </div>
                <div className="relative py-2">
                  {night.map((n) => (
                    <div
                      key={n.start}
                      className="pointer-events-none absolute inset-y-0 border-l border-border-hover"
                      style={{
                        left: x(n.start),
                        width: w(n.start, n.end),
                        background:
                          "repeating-linear-gradient(135deg, color-mix(in oklab, var(--color-fg-faint) 25%, transparent) 0 6px, transparent 6px 12px)",
                      }}
                    >
                      {li === lanes.length - 1 && zoom.tick < 86400 && (
                        <span className="absolute bottom-1 left-2 whitespace-nowrap text-2xs text-fg-subtle">{n.label}</span>
                      )}
                    </div>
                  ))}
                  {tl.now >= from && tl.now <= to && (
                    <div className="pointer-events-none absolute inset-y-0 z-10 w-0.5 bg-fg" style={{ left: x(tl.now) }}>
                      {li === 0 && (
                        <span className="absolute -top-5 left-1.5 whitespace-nowrap bg-fg px-1 text-2xs text-surface">now {clock(tl.now)}</span>
                      )}
                    </div>
                  )}
                  {lane.blocks.length === 0 && (
                    <div className="h-8 text-xs leading-8 text-fg-subtle">{to <= tl.now ? "nothing ran" : "nothing planned"}</div>
                  )}
                  {pack(lane.blocks).map((row, ri) => (
                    <div key={ri} className="relative my-1 h-8">
                      {row.map((b, bi) =>
                        b.fromPast ? (
                          <PastBar key={`${b.id}-${bi}`} b={b} left={x(b.start)} width={w(b.start, b.end)} />
                        ) : (
                          <TimelineBlock key={`${b.id}-${bi}`} b={b} left={x(b.start)} width={w(b.start, b.end)} onOpen={onOpen} />
                        ),
                      )}
                    </div>
                  ))}
                </div>
              </div>
            ))}
          </div>
        </div>
        {needPast && past.isError && (
          <p className="mt-2 text-xs text-fg-muted">The past could not be read just now — the live plan is shown.</p>
        )}
        <Legend />
      </div>
    </section>
  );
}

function Chip({ on, disabled, onClick, label, children }: { on?: boolean; disabled?: boolean; onClick: () => void; label: string; children: ReactNode }) {
  return (
    <button
      type="button"
      aria-label={label}
      aria-pressed={on}
      disabled={disabled}
      onClick={onClick}
      className={`inline-flex h-6 items-center rounded border px-2 text-xs ${
        on ? "border-fg bg-fg text-surface" : "border-border text-fg-muted hover:text-fg disabled:opacity-40 disabled:hover:text-fg-muted"
      }`}
    >
      {children}
    </button>
  );
}

/** A block of the past: what ran, how many, which models — read, not opened. */
function PastBar({ b, left, width }: { b: AnyBlock; left: string; width: string }) {
  const p = slotPaint(b.slot);
  const Icon = KIND_ICON[b.kind];
  const tip = [
    `${b.label} · ${day(b.start)} ${clock(b.start)} – ${clock(b.end ?? b.start)}`,
    b.models?.length ? b.models.join(", ") : "",
    b.failed ? `${b.failed} failed` : "",
  ].filter(Boolean).join(" · ");
  return (
    <div
      role="img"
      aria-label={tip}
      title={tip}
      className="absolute top-0 flex h-8 items-center gap-1.5 overflow-hidden whitespace-nowrap rounded px-2 text-xs"
      style={{ left, width, background: p.bg, color: p.fg, opacity: 0.55 }}
    >
      {Icon && <Icon className="relative size-3.5 shrink-0" aria-hidden />}
      <span className="relative">{b.label}</span>
      {b.failed ? <span className="relative font-bold">· {b.failed} failed</span> : null}
    </div>
  );
}

function TimelineBlock({ b, left, width, onOpen }: { b: PlainBlock; left: string; width: string; onOpen: (id: string) => void }) {
  const p = slotPaint(b.slot);
  const base = "absolute top-0 flex h-8 items-center gap-1.5 overflow-hidden whitespace-nowrap rounded px-2 text-xs";
  const tip = `${b.label} · ${clock(b.start)}${b.end ? ` – ${clock(b.end)}` : ""}${b.state === "plan" ? " (estimate)" : ""}`;
  let style: CSSProperties = { left, width };
  let cls = base;
  if (b.state === "plan") {
    style = { ...style, border: `2px dashed ${p.bg}`, color: "var(--color-fg-primary)" };
  } else if (b.state === "wait") {
    cls += " border-2 border-dashed border-border-hover text-fg-muted";
  } else {
    style = {
      ...style,
      background: b.open ? `linear-gradient(90deg, ${p.bg} 0 55%, transparent 100%)` : p.bg,
      color: p.fg,
      opacity: b.state === "past" ? 0.4 : 1,
    };
  }
  const Icon = KIND_ICON[b.kind];
  return (
    <button
      type="button"
      className={cls}
      style={style}
      title={tip}
      aria-label={tip}
      disabled={b.state === "past"}
      onClick={() => onOpen(b.id === "waiting" ? "waiting:all" : b.id)}
    >
      {b.state === "now" && b.progress != null && (
        <span className="pointer-events-none absolute inset-y-0 left-0 bg-surface/20" style={{ width: `${Math.round(b.progress * 100)}%` }} />
      )}
      {Icon && <Icon className="relative size-3.5 shrink-0" aria-hidden />}
      <span className="relative">{b.label}</span>
    </button>
  );
}

function Legend() {
  const items: [string, ReactNode][] = [
    ["Making a video", <i key="v" className="inline-block h-2.5 w-4 rounded-sm" style={{ background: "var(--category-1)" }} />],
    ["Making images", <i key="i" className="inline-block h-2.5 w-4 rounded-sm" style={{ background: "var(--category-2)" }} />],
    ["Looking at pictures", <i key="p" className="inline-block h-2.5 w-4 rounded-sm" style={{ background: "var(--category-3)" }} />],
    ["Writing text", <i key="t" className="inline-block h-2.5 w-4 rounded-sm" style={{ background: "var(--category-4)" }} />],
    ["Speech & sound", <i key="s" className="inline-block h-2.5 w-4 rounded-sm" style={{ background: "var(--category-5)" }} />],
    ["done", <i key="d" className="inline-block h-2.5 w-4 rounded-sm bg-fg-faint opacity-60" />],
    ["estimate (≈)", <i key="e" className="inline-block h-2.5 w-4 rounded-sm border-2 border-dashed border-fg-muted" />],
    ["waiting for space", <i key="w" className="inline-block h-2.5 w-4 rounded-sm border-2 border-dashed border-border-hover" />],
  ];
  return (
    <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-fg-muted">
      {items.map(([label, sw]) => (
        <span key={label} className="inline-flex items-center gap-1.5">
          {sw}
          {label}
        </span>
      ))}
      <span className="text-fg-subtle">· drag or scroll sideways to go back in time</span>
    </div>
  );
}
