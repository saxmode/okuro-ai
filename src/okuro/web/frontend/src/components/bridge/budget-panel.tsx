// SPDX-License-Identifier: Apache-2.0
import { StatusBadge } from "@/components/ui/status-badge";
import { EmptyState } from "@/components/ui/empty-state";
import type { QuotaReading, QuotaSeries, QuotaWindow } from "@/lib/quota-api";
import { cn } from "@/lib/utils";
import { TONE_DOT } from "@/lib/color-class";
import { formatAge } from "@/lib/format";

/**
 * THE SUBSCRIPTION BUDGET — one card per cloud CLI the user is logged in to,
 * one row per plan window: how much is used, when it resets, and whether the
 * current pace runs out first. The numbers are the provider's own (the same
 * ones codex's `/status` shows). A provider whose terms keep its login to its
 * own app (Claude, Antigravity) gets a card that says "quota not available
 * for …" — never a number okuro could not read.
 *
 * TONE IS THE ONLY COLOUR CODE, AND IT IS ALSO TEXT: a window at 80 %+ is
 * warning, 95 %+ or forecast-to-run-out is error, and the row says so in
 * words — colour is never the sole carrier.
 */

const WARN_PCT = 80;
const ERROR_PCT = 95;

export function toneOf(w: QuotaWindow): "success" | "warning" | "error" {
  if (w.used_pct >= ERROR_PCT || w.forecast?.runs_out_first) return "error";
  if (w.used_pct >= WARN_PCT) return "warning";
  return "success";
}

/** "in 4 d 22 h" / "in 2 h 05 m" / "in 12 m" */
export function untilText(ts: number, now: number): string {
  const s = Math.max(0, ts - now);
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d > 0) return `in ${d} d ${h} h`;
  if (h > 0) return `in ${h} h ${String(m).padStart(2, "0")} m`;
  return `in ${m} m`;
}

function clock(ts: number): string {
  return new Date(ts * 1000).toLocaleString(undefined, {
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** The current cycle's line, 0–100 %, drawn in a fixed 64×16 box. */
function Spark({
  points,
  windowS,
}: {
  points: [number, number][];
  windowS: number | null;
}) {
  if (points.length < 2) return null;
  const t1 = points[points.length - 1]![0];
  const t0 = Math.min(points[0]![0], t1 - (windowS ?? 7 * 86400));
  const span = Math.max(1, t1 - t0);
  const d = points
    .map(
      ([t, p], i) =>
        `${i ? "L" : "M"}${(((t - t0) / span) * 64).toFixed(1)},${(16 - (p / 100) * 16).toFixed(1)}`,
    )
    .join(" ");
  return (
    <svg
      width={64}
      height={16}
      className="shrink-0 overflow-visible"
      aria-hidden="true"
    >
      <line
        x1={0}
        x2={64}
        y1={16}
        y2={16}
        className="stroke-border"
        strokeWidth={1}
      />
      <path d={d} fill="none" className="stroke-chart-1" strokeWidth={1.5} />
    </svg>
  );
}

/** Points of the current cycle only — the samples after the last drop. */
function cyclePoints(series: QuotaSeries | undefined): [number, number][] {
  const pts = series?.points ?? [];
  let start = 0;
  for (let i = 1; i < pts.length; i++)
    if (pts[i]![1] < pts[i - 1]![1]) start = i;
  return pts.slice(start);
}

function WindowRow({
  w,
  series,
  now,
}: {
  w: QuotaWindow;
  series?: QuotaSeries;
  now: number;
}) {
  const tone = toneOf(w);
  const pct = Math.min(100, Math.max(0, w.used_pct));
  return (
    // STACKED AT EVERY WIDTH: a card is ~270 px in the three-column grid, and
    // a one-line label | bar | spark | % row left the bar 0 px wide there.
    <li className="flex flex-col gap-1">
      <div className="flex items-center gap-3">
        <span
          className="min-w-0 flex-1 truncate text-xs text-fg"
          title={w.label}
        >
          {w.label}
        </span>
        <span className="w-9 text-right text-xs tabular-nums text-fg">
          {w.used_pct.toFixed(0)}%
        </span>
      </div>
      <div
        role="meter"
        aria-label={`${w.label} used`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
        className="relative h-2 overflow-hidden rounded-full bg-border-subtle"
      >
        <div
          className={cn("h-full rounded-full", TONE_DOT[tone])}
          style={{ width: `${pct}%` }}
        />
      </div>
      <div className="flex items-start gap-3">
        <span className="min-w-0 flex-1 text-3xs text-tertiary">
          {w.reset_passed
            ? "reset since the last reading"
            : w.resets_at
              ? `resets ${clock(w.resets_at)} (${untilText(w.resets_at, now)})`
              : "reset time not reported"}
          {w.forecast && (
            <span className={cn(w.forecast.runs_out_first && "text-error")}>
              {" · "}
              {w.forecast.runs_out_first
                ? `runs out ${clock(w.forecast.full_at)} at this pace`
                : `${w.forecast.pct_per_hour.toFixed(1)} %/h`}
            </span>
          )}
          {w.worst_model && w.used_pct > 0 && (
            <> · most used: {w.worst_model}</>
          )}
        </span>
        <Spark points={cyclePoints(series)} windowS={w.window_s} />
      </div>
    </li>
  );
}

const STATE_BADGE = {
  ok: { tone: "success", label: "LIVE" },
  expired: { tone: "warning", label: "STALE" },
  error: { tone: "error", label: "ERROR" },
  absent: { tone: "neutral", label: "NOT LOGGED IN" },
  unavailable: { tone: "neutral", label: "NOT AVAILABLE" },
} as const;

function ProviderBudget({
  r,
  series,
  now,
}: {
  r: QuotaReading;
  series: QuotaSeries[];
  now: number;
}) {
  const badge = STATE_BADGE[r.state];
  const passive = r.provider === "codex";
  return (
    <div className="flex flex-col gap-3 rounded-md border border-border-subtle bg-surface-elevated p-3">
      <div className="flex items-center justify-between gap-2">
        <span className="min-w-0 truncate text-sm font-bold text-fg">
          {r.label}
          {r.plan && !r.label.toLowerCase().includes(r.plan.toLowerCase()) && (
            <span className="ml-2 text-2xs font-normal case-label text-tertiary">
              {r.plan}
            </span>
          )}
        </span>
        <StatusBadge tone={badge.tone} label={badge.label} showDot />
      </div>
      {r.error && <p className="text-xs text-fg-muted">{r.error}</p>}
      {r.windows.length > 0 && (
        <ul className="flex flex-col gap-3">
          {r.windows.map((w) => (
            <WindowRow
              key={w.window}
              w={w}
              now={now}
              series={series.find(
                (s) => s.provider === r.provider && s.window === w.window,
              )}
            />
          ))}
        </ul>
      )}
      {r.spend && r.spend.limit != null && (
        <div className="text-xs text-fg-muted">
          {r.spend.label}:{" "}
          <span className="tabular-nums text-fg">
            {r.spend.used != null && `${r.spend.used.toFixed(2)} / `}
            {r.spend.limit.toFixed(2)} {r.spend.currency}
          </span>
        </div>
      )}
      {r.state !== "unavailable" && (
        <div className="text-3xs text-tertiary">
          {passive ? "as of the last codex run" : "read"}{" "}
          {formatAge(r.observed_at, now)}
        </div>
      )}
    </div>
  );
}

export function BudgetPanel({
  providers,
  series,
  now,
}: {
  providers: QuotaReading[];
  series: QuotaSeries[];
  /** epoch seconds — passed in so the panel is pure for tests */
  now: number;
}) {
  if (providers.length === 0) {
    return (
      <EmptyState
        title="No cloud subscription found"
        description="Log in to Codex on this machine and its budget shows here."
      />
    );
  }
  return (
    <div className="grid grid-cols-1 gap-3 xl:grid-cols-3">
      {providers.map((r) => (
        <ProviderBudget key={r.provider} r={r} series={series} now={now} />
      ))}
    </div>
  );
}
