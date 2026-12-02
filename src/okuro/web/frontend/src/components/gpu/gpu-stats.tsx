// SPDX-License-Identifier: Apache-2.0
import { useEffect, useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { KIND_ICON } from "@/components/gpu/kind-icons";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { gpuPlainApi, mins, slotPaint, type CardStats, type GpuStats } from "@/lib/gpu-plain-api";

/**
 * STATISTICS on the GPU page — where the GPU time went (owner 2026-11-06),
 * per card, for a chosen period: how much of the time the card worked, the
 * hours per kind of work, the models that took the most time, and how many
 * items were done, failed or had to wait for room. Backend:
 * `okuro/web/gpu_past.py` `stats` over `GET /api/gpu/stats`.
 *
 * Colour = the kind of work (`--category-N`), the same as the plan and the
 * cards; numbers and names stay in ink. Every bar says its value on hover and
 * in the list beside it, so nothing is colour alone.
 */

const PERIODS = [
  { id: "24h", label: "24 h", s: 86400 },
  { id: "7d", label: "7 days", s: 7 * 86400 },
  { id: "30d", label: "30 days", s: 30 * 86400 },
  { id: "90d", label: "90 days", s: 90 * 86400 },
] as const;

/** hours as said: "48 h", "3.5 h", "12 min" */
function hours(s: number): string {
  if (s < 3600) return mins(s);
  const h = s / 3600;
  return `${h < 10 ? h.toFixed(1).replace(/\.0$/, "") : Math.round(h)} h`;
}

function minuteNow(): number {
  return Math.ceil(Date.now() / 60_000) * 60;
}

export function GpuStatsPanel() {
  // CO-PRESENCE: the statistics are a part of the page okuro's guide reads out.
  const { ref: coStatsRef } = useCopresenceTarget("ui:gpu.stats", "Statistics");
  const [period, setPeriod] = useState<(typeof PERIODS)[number]>(PERIODS[1]);
  // the window moves on the minute, so the answer is reused while the page polls
  const [until, setUntil] = useState(minuteNow);
  useEffect(() => {
    const t = setInterval(() => setUntil(minuteNow()), 60_000);
    return () => clearInterval(t);
  }, []);
  const stats = useQuery({
    queryKey: ["gpu", "stats", period.id, until],
    queryFn: () => gpuPlainApi.stats(until - period.s, until),
    placeholderData: keepPreviousData,
    staleTime: 60_000,
  });
  return (
    <section ref={coStatsRef} aria-label="Statistics" data-testid="gpu-stats">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-xs tracking-widest text-fg-subtle">
          STATISTICS <span className="tracking-normal text-fg-muted">· where the GPU time went</span>
        </h2>
        <div className="flex items-center gap-1" role="group" aria-label="Period">
          {PERIODS.map((p) => (
            <button
              key={p.id}
              type="button"
              aria-pressed={p.id === period.id}
              onClick={() => setPeriod(p)}
              className={`inline-flex h-6 items-center rounded border px-2 text-xs ${
                p.id === period.id ? "border-fg bg-fg text-surface" : "border-border text-fg-muted hover:text-fg"
              }`}
            >
              {p.label}
            </button>
          ))}
        </div>
      </div>
      {stats.isLoading ? (
        <p className="text-sm text-fg-muted">Counting…</p>
      ) : stats.data ? (
        <StatsBody s={stats.data} />
      ) : (
        <p className="text-sm text-fg-muted">The statistics could not be read just now.</p>
      )}
    </section>
  );
}

function StatsBody({ s }: { s: GpuStats }) {
  return (
    <div className="@container space-y-3">
      <div className="grid grid-cols-1 gap-4 @min-[760px]:grid-cols-2">
        {s.cards.map((c) => (
          <CardBlock key={String(c.gpu)} c={c} windowS={s.window_s} />
        ))}
      </div>
      {s.unknown && <CardBlock c={s.unknown} windowS={s.window_s} muted />}
      <p className="text-xs text-fg-subtle">{s.basis}</p>
    </div>
  );
}

function CardBlock({ c, windowS, muted }: { c: CardStats; windowS: number; muted?: boolean }) {
  const kinds = c.by_kind;
  const sum = kinds.reduce((a, k) => a + k.seconds, 0);
  const scale = Math.max(windowS, sum); // two kinds at once can add up past the window
  const topMax = Math.max(1, ...c.top.map((m) => m.seconds));
  return (
    <div className={`border border-border p-4 ${muted ? "bg-surface" : "bg-surface-subtle"}`} data-testid={`stats-${c.card}`}>
      <div className="flex items-baseline justify-between gap-2">
        <span className={muted ? "text-sm text-fg-muted" : "text-sm font-bold tracking-wide text-fg"}>{c.card}</span>
        {!muted && c.busy_pct !== null && (
          <span className="text-xs text-fg-muted">
            in use <b className="text-2xl font-bold text-fg">{Math.round(c.busy_pct)} %</b> of the time · {hours(c.busy_s)}
          </span>
        )}
        {muted && <span className="text-xs text-fg-muted">{hours(c.busy_s)} of work</span>}
      </div>

      {kinds.length > 0 ? (
        <>
          <div
            className="mt-3 flex h-3 w-full gap-[2px] overflow-hidden rounded-sm bg-surface"
            role="img"
            aria-label={`Hours per kind of work: ${kinds.map((k) => `${k.verb} ${hours(k.seconds)}`).join(", ")}`}
          >
            {kinds.map((k) => (
              <span
                key={k.kind}
                title={`${k.verb} · ${hours(k.seconds)}`}
                className="h-full first:rounded-l-sm last:rounded-r-sm"
                style={{ width: `${(k.seconds / scale) * 100}%`, background: slotPaint(k.slot).bg }}
              />
            ))}
          </div>
          <ul className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-fg-muted">
            {kinds.map((k) => (
              <li key={k.kind} className="inline-flex items-center gap-1.5">
                <i className="inline-block h-2.5 w-4 rounded-sm" style={{ background: slotPaint(k.slot).bg }} />
                {k.verb} <span className="text-fg">{hours(k.seconds)}</span>
              </li>
            ))}
          </ul>
        </>
      ) : (
        <p className="mt-3 text-xs text-fg-subtle">No work in this period.</p>
      )}

      {c.top.length > 0 && (
        <table className="mt-4 w-full table-fixed text-xs">
          <caption className="mb-1 text-left text-2xs tracking-widest text-fg-subtle">TOOK THE MOST TIME</caption>
          <colgroup>
            <col className="w-[22px]" />
            <col />
            <col className="w-[30%]" />
            <col className="w-[52px]" />
            <col className="w-[76px]" />
          </colgroup>
          <tbody>
            {c.top.map((m) => {
              const Icon = KIND_ICON[m.kind];
              return (
                <tr key={m.name} className="align-middle">
                  <td className="py-1 pr-2">{Icon && <Icon className="size-3.5 text-fg-muted" aria-hidden />}</td>
                  <td className="truncate py-1 pr-2 text-fg" title={m.name}>{m.name}</td>
                  <td className="py-1 pr-2">
                    <span
                      className="block h-2 rounded-r-sm"
                      title={`${m.name} · ${hours(m.seconds)}`}
                      style={{ width: `${Math.max(2, (m.seconds / topMax) * 100)}%`, background: slotPaint(m.slot).bg }}
                    />
                  </td>
                  <td className="whitespace-nowrap py-1 text-right text-fg">{hours(m.seconds)}</td>
                  <td className="whitespace-nowrap py-1 pl-2 text-right text-fg-subtle">
                    {m.items} {m.unit === "items" ? (m.items === 1 ? "item" : "items") : m.items === 1 ? "load" : "loads"}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}

      <dl className="mt-4 grid grid-cols-3 gap-2 border-t border-border-subtle pt-3 text-xs">
        <Count label="items done" n={c.done} />
        <Count label="failed" n={c.failed} />
        <Count label="had to wait for room" n={c.waited} />
      </dl>
    </div>
  );
}

function Count({ label, n }: { label: string; n: number }) {
  return (
    <div>
      <dt className="text-fg-subtle">{label}</dt>
      <dd className="text-lg font-bold text-fg">{n}</dd>
    </div>
  );
}
