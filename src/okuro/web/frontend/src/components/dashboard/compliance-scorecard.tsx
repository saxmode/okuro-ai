import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { SectionLabel } from "@/components/ui/section-label";
import { LoadingSkeleton } from "@/components/ui/loading-skeleton";
import { EmptyState } from "@/components/ui/empty-state";
import { Segmented } from "@/components/ui/segmented";
import { ResponsiveTable } from "@/components/ui/responsive-table";
import { cn } from "@/lib/utils";
import { displayAgent } from "@/lib/format";

type Population = "interactive" | "headless" | "subagent" | "unclassified";
type Window = "7" | "30" | "90";

interface ComplianceRow {
  provider: string;
  total_sessions: number;
  scored_sessions: number;
  avg_score: number | null;
  avg_normalized: number | null;
  bootstrap_rate: number;
  report_rate: number;
  cortex_rate: number;
  memory_rate: number;
  progress_rate: number;
}

interface ComplianceGroup {
  population: Population;
  total_sessions: number;
  providers: ComplianceRow[];
}

interface ComplianceData {
  window_days: number;
  groups: ComplianceGroup[];
}

const WINDOWS: ReadonlyArray<{ label: string; value: Window }> = [
  { label: "7d", value: "7" },
  { label: "30d", value: "30" },
  { label: "90d", value: "90" },
];

/**
 * What each population IS, said on its group row. The split exists because
 * one average over all of them was meaningless: headless `claude -p` probes
 * were 86% of claude-code sessions and pulled session_report to 39% while
 * terminal sessions closed out every time (measured 2026-10-13).
 */
const POPULATION_META: Record<Population, { label: string; hint: string }> = {
  interactive: { label: "Interactive", hint: "launched from a terminal — a human is present" },
  headless: { label: "Headless", hint: "claude -p and other SDK launches — probes, spawns, no human" },
  subagent: { label: "Subagent", hint: "spawned by okuro's own dispatcher" },
  unclassified: { label: "Unclassified", hint: "provider exposes no launch label, or an old session with no transcript" },
};

const COLUMNS = 8;

/**
 * Per-provider compliance, computed live over a chosen window, every
 * population visible at once as a group in ONE table — side by side is the
 * point: the gap between groups is what explains a provider's numbers.
 * Rates are over scored conversations (those that used okuro).
 * Color cue on avg_normalized (green ≥0.8, neutral foreground ≥0.6, error below).
 */
export function ComplianceScorecard() {
  const [days, setDays] = useState<Window>("30");
  const { data, isLoading } = useQuery({
    queryKey: ["compliance", days],
    queryFn: () => api<ComplianceData>(`/api/dashboard/compliance?days=${days}`),
    refetchInterval: 60_000,
    staleTime: 30_000,
  });
  const groups = (data?.groups ?? []).map((g) => ({
    ...g,
    providers: g.providers.filter((p) => p.provider && p.provider.toLowerCase() !== "unknown"),
  }));

  return (
    <section className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <SectionLabel>Provider compliance</SectionLabel>
        <Segmented<Window> ariaLabel="Time window" value={days} onChange={setDays} options={WINDOWS} />
      </div>
      {isLoading ? (
        <LoadingSkeleton lines={3} />
      ) : groups.every((g) => g.providers.length === 0) ? (
        <EmptyState title="No sessions" description={`No sessions in the last ${days} days.`} />
      ) : (
        <div className="overflow-x-auto">
          <ResponsiveTable className="w-full text-xs">
            <thead>
              <tr className="text-3xs case-label tracking-wider text-tertiary text-left">
                <th className="py-2 pr-3 font-medium">Provider</th>
                <th
                  className="py-2 pr-3 font-medium text-right"
                  title="Conversations that used okuro (the rate denominator) / all conversations in the window"
                >
                  Scored
                </th>
                <th className="py-2 pr-3 font-medium text-right">Score</th>
                <th className="py-2 pr-3 font-medium text-right">Bootstrap</th>
                <th className="py-2 pr-3 font-medium text-right">Cortex</th>
                <th className="py-2 pr-3 font-medium text-right">Memory</th>
                <th className="py-2 pr-3 font-medium text-right">Progress</th>
                <th className="py-2 pr-3 font-medium text-right">Report</th>
              </tr>
            </thead>
            {groups.map((g) => (
              <tbody key={g.population}>
                <tr className="border-t border-border">
                  <th scope="rowgroup" colSpan={COLUMNS} className="pt-4 pb-1 pr-3 text-left font-normal">
                    <span className="text-sm font-medium text-fg">{POPULATION_META[g.population].label}</span>
                    <span className="ml-2 tabular-nums text-fg-muted">{g.total_sessions}</span>
                    <span className="ml-2 text-fg-subtle">{POPULATION_META[g.population].hint}</span>
                  </th>
                </tr>
                {g.providers.length === 0 ? (
                  <tr>
                    <td colSpan={COLUMNS} className="py-2 pr-3 text-fg-subtle">
                      none in this window
                    </td>
                  </tr>
                ) : (
                  g.providers.map((p) => <ProviderRow key={p.provider} row={p} />)
                )}
              </tbody>
            ))}
          </ResponsiveTable>
        </div>
      )}
    </section>
  );
}

function ProviderRow({ row }: { row: ComplianceRow }) {
  const scoreTone = row.avg_normalized == null ? "text-fg-subtle" : scoreColor(row.avg_normalized);
  return (
    <tr className="border-t border-border-subtle">
      <td className="py-2 pr-3 text-sm font-medium text-fg" title={row.provider}>
        {displayAgent(row.provider)}
      </td>
      <td className="py-2 pr-3 text-right tabular-nums text-fg-muted">
        {row.scored_sessions}
        <span className="text-fg-subtle"> / {row.total_sessions}</span>
      </td>
      <td className="py-2 pr-3 text-right tabular-nums">
        <span className={cn("font-medium", scoreTone)}>
          {row.avg_normalized == null ? "—" : Math.round(row.avg_normalized * 100)}
        </span>
      </td>
      <RateCell value={row.bootstrap_rate} />
      <RateCell value={row.cortex_rate} />
      <RateCell value={row.memory_rate} />
      <RateCell value={row.progress_rate} />
      <RateCell value={row.report_rate} />
    </tr>
  );
}

function RateCell({ value }: { value: number }) {
  return (
    <td className="py-2 pr-3 text-right tabular-nums">
      <div className="inline-flex items-center gap-1.5">
        <div className="h-1 w-10 rounded-full bg-border">
          <div
            className={cn("h-full rounded-full", rateFill(value))}
            style={{ width: `${Math.max(0, Math.min(100, value))}%` }}
            aria-hidden="true"
          />
        </div>
        <span className={cn("w-8 text-right", rateText(value))}>
          {Math.round(value)}
        </span>
      </div>
    </td>
  );
}

// The middle tier is NEUTRAL foreground, not `warning`: in this theme warning
// (#c52998) and error (#f92f77) sit 20° apart in hue and read as one colour,
// so a 70 and a 30 looked equally alarming. Only below 60 is red.
function scoreColor(v: number): string {
  if (v >= 0.8) return "text-success";
  if (v >= 0.6) return "text-fg";
  return "text-error";
}

function rateFill(v: number): string {
  if (v >= 80) return "bg-success";
  if (v >= 60) return "bg-fg";
  return "bg-error";
}

function rateText(v: number): string {
  if (v >= 80) return "text-fg-muted";
  if (v >= 60) return "text-fg";
  return "text-error";
}
