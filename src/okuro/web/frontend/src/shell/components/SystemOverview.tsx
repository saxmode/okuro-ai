// SPDX-License-Identifier: Apache-2.0
/**
 * SYSTEM — the machine at a glance, in the side panel.
 *
 * The owner, 2026-11-01: *"one section that i can open and see how my system
 * is used"* — CPU, RAM, GPU0, GPU1, and under them one thin line per attached
 * provider for the session usage.
 *
 * ONE ROW, FOUR CELLS, FOR EVERYTHING (owner, 2026-11-07: *"clearer and more
 * minimalistic … icons on the right side of the labels"*, *"the label VRAM can
 * go"*, then *"a minimalistic bar stack (higher more activity) that runs like
 * the agent activity but bars. if 100 % it can change color"*):
 *
 *   label · icon · strip · value
 *
 * The icon says what the row is about — a chip for the CPU, a memory stick for
 * RAM — and a GPU's icon says what it is DOING: the GPU page's own icon for the
 * kind of work (`components/gpu/kind-icons.ts`: image, video, text, …), or the
 * page's moon while it rests.
 *
 * THE STRIP RUNS ON THE AGENT METER'S CLOCK (owner, 2026-11-08: *"the
 * response time or the painting time isn't similar to the agentic bar"*): a
 * ring of `COLUMNS` solid columns, one written every `BUCKET_MS` — the meter's
 * own constant, imported, not copied — newest on the right, and a written
 * column never changes again (the meter's *"only move"*). Taller = busier, on a
 * fixed 0–100 axis. Each column EASES toward the latest reading with time
 * constant `EASE_TAU_MS`, as the meter smooths its call rate, so a new reading
 * is a ramp over ~1 s rather than a cliff. EVERY COLUMN IS FOREGROUND, and so
 * is every provider line (owner, 2026-11-08: *"no more warning colors. go
 * foreground all the way"*): the number beside it says 100 %. A reading older than
 * `LIVE_STALE_MS` (tab hidden, server slow) writes an EMPTY column: the strip
 * never repeats a number it no longer has.
 *
 * Ink is load (CPU, GPU), dim is memory (RAM), as everywhere in this panel;
 * under each strip sits a hairline, and under a GPU's it fills dim to its
 * VRAM share — so VRAM needs no label and no second chart. The hover has
 * every figure.
 *
 * THE LIVE SOURCE. The strip reads `/api/system/live` (`okuro/system/live.py`):
 * CPU %, RAM %, per GPU load + VRAM %, 53–117 ms per reading under full load,
 * cached 0.5 s server-side. `/api/host` and `/api/gpu` measured 0.4–2.4 s per
 * request under the same load (2026-11-08), so they only feed the hover and
 * the GPU names, slowly. Everything live is read ONLY while the drawer is
 * open; it opens on an empty strip that fills in `COLUMNS × BUCKET_MS`.
 *
 * Also read: `/api/gpu/plain` (what each GPU does — ~1.1 s server work, only
 * while open, an answer older than `DOING_STALE_MS` is never shown) and
 * `/api/quota/now` (plan windows).
 */

import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Cpu, MemoryStick, Moon, Sparkles, type LucideIcon } from "lucide-react";
import { useDashboardGpu, useHost } from "@/hooks/use-dashboard";
import { api } from "@/lib/api";
import { quotaApi, type QuotaReading, type QuotaWindow } from "@/lib/quota-api";
import { gpuPlainApi, mins, type PlainActivity, type PlainView } from "@/lib/gpu-plain-api";
import { usePaneInterval } from "@/lib/pane-active";
import { KIND_ICON } from "@/components/gpu/kind-icons";
import { BUCKET_MS } from "./ActivityMeter";

/** The strip's columns: the meter's column width (~2.9 px at 1 px gap) in the
 *  narrower strip column this drawer has — so ~5 s at the meter's step. */
const COLUMNS = 36;
/** How fast a column follows a new reading (the meter smooths with 1 s). */
const EASE_TAU_MS = 400;
const ALPHA = 1 - Math.exp(-BUCKET_MS / EASE_TAU_MS);
/** The live reading's pace while the drawer is open. */
const LIVE_POLL_MS = 1_000;
/** A live reading older than this writes an empty column. */
const LIVE_STALE_MS = 3_000;
/** Hover facts and GPU names only: the heavy endpoints, slowly. */
const FACTS_POLL_MS = 30_000;
/** The quota store is written every 5 min by the daemon; reading it is cheap. */
const QUOTA_POLL_MS = 60_000;
/** A plan window of this length is the provider's session. */
const SESSION_S = 5 * 3600;
/** A plain-view answer older than this says what a GPU DID, not what it does. */
const DOING_STALE_MS = 10_000;
/** The plain view's pace while the drawer is open (the GPU page polls it at the same). */
const PLAIN_POLL_MS = 3_000;

/** `/api/system/live` (`okuro/system/live.py`). */
export interface LiveReading {
  at: number;
  cpu_pct: number | null;
  ram_pct: number | null;
  gpus: { id: number; util_pct: number; vram_pct: number | null }[];
}

/** A GPU row: `/api/gpu`'s fields this drawer reads (only id + name from the live list). */
interface GpuRow {
  id: number;
  name: string;
  model?: string;
  vram?: { total_mb: number; used_mb: number };
  temperature_c?: number | null;
  utilization_percent?: number | null;
}

/** One written column: its eased height (0–100), null = nothing drawn. */
export type Col = number | null;

/** The next eased value: the reading itself when there is no previous one,
 *  else one `BUCKET_MS` step of the exponential ease toward it. */
export function ease(prev: number | null | undefined, latest: number | null | undefined): number | null {
  if (latest == null || !Number.isFinite(latest)) return null;
  const v = Math.max(0, Math.min(100, latest));
  return prev == null ? v : prev + ALPHA * (v - prev);
}

/** The ring after one tick: `col` appended, the oldest dropped past `COLUMNS`. */
export function pushCol(ring: readonly Col[], col: Col): Col[] {
  const next = [...ring, col];
  return next.length > COLUMNS ? next.slice(next.length - COLUMNS) : next;
}

/** The ring as the strip draws it: `COLUMNS` long, empty on the left until it fills. */
export function padded(ring: readonly Col[]): Col[] {
  return [...new Array<Col>(Math.max(0, COLUMNS - ring.length)).fill(null), ...ring.slice(-COLUMNS)];
}

/** The readings the strip keys on: cpu, ram, gpu<id>. */
export function liveValues(r: LiveReading | undefined): Record<string, number | null> {
  if (!r) return {};
  const out: Record<string, number | null> = { cpu: r.cpu_pct, ram: r.ram_pct };
  for (const g of r.gpus) out[`gpu${g.id}`] = g.util_pct;
  return out;
}

/**
 * The session window, else the window that binds first.
 *
 * Measured 2026-11-01: Claude reported only its weekly windows, Codex a 5-hour
 * `primary`, Google per-family windows with no length. So "session" is the
 * window of `SESSION_S`, and a provider without one shows its fullest window —
 * the reset countdown beside the number says which kind it is.
 */
export function sessionWindow(r: QuotaReading): QuotaWindow | null {
  const session = r.windows.find((w) => w.window === "session" || w.window_s === SESSION_S);
  if (session) return session;
  return (
    [...r.windows].sort(
      (a, b) =>
        b.used_pct - a.used_pct || (a.resets_at ?? Infinity) - (b.resets_at ?? Infinity),
    )[0] ?? null
  );
}

/** The value of a provider row without a window, in the panel's uppercase
 *  idiom. "N/A" when the provider's terms forbid the read — the row's title
 *  carries the full "quota not available for …" sentence, and the column is
 *  max-content: an 11-letter word would narrow every strip above it. */
export function quotaStateWord(r: QuotaReading): string {
  return r.state === "unavailable" ? "N/A" : r.state.toUpperCase();
}

/** "12M" / "4H" / "3D" — the panel's uppercase idiom. */
export function resetsIn(ts: number | null | undefined, now: number): string {
  if (ts == null) return "";
  const s = Math.max(0, ts - now);
  if (s < 3600) return `${Math.max(1, Math.round(s / 60))}M`;
  if (s < 86400) return `${Math.round(s / 3600)}H`;
  return `${Math.round(s / 86400)}D`;
}

export interface GpuDoing {
  /** the kind of the first working activity — it picks the row's icon */
  kind: string;
  /** every working activity as a sentence, one per line, for the hover */
  title: string;
}

/**
 * What GPU `index` is doing: the kind of the plain view's first WORKING
 * activity, and every working activity in words. Loaded-but-idle models,
 * standby runtimes and the screen are not work. A card the view does not know,
 * or one with nothing working, answers null — it rests.
 */
export function gpuDoing(v: PlainView | undefined, index: number): GpuDoing | null {
  const card = v?.cards.find((c) => c.index === index);
  if (!v || !card) return null;
  const working = card.activities
    .map((id) => v.activities[id])
    .filter((a): a is PlainActivity => a?.state === "working");
  const first = working[0];
  if (!first) return null;
  return {
    kind: first.kind,
    title: working
      .map((a) => {
        const left = a.end_known && a.left_s != null && a.left_s > 0 ? a.left_s : null;
        return [a.verb, a.model || a.subject, a.item, a.for ? `for ${a.for}` : "", left != null ? `≈ ${mins(left)} left` : ""]
          .filter(Boolean)
          .join(" · ");
      })
      .join("\n"),
  };
}

const pct = (v: number | null | undefined) => (v == null ? "—" : `${Math.round(v)}%`);
const gb = (mb: number | null | undefined) => (mb == null ? "—" : (mb / 1024).toFixed(1));
const share = (v: number | null | undefined) => Math.max(0, Math.min(1, (v ?? 0) / 100));

/** A provider's line, 0–100 %. */
function Bar({ v }: { v: number | null | undefined }) {
  return <span className="sb-sys-bar" style={{ ["--p" as string]: share(v) }} />;
}

/**
 * One strip of columns over its hairline — the agent meter's grammar, solid
 * bars. `dim` paints the columns in dim ink (RAM: memory is dim); `mem` fills
 * the hairline dim to that share (a GPU's VRAM). CSS owns every pixel; a
 * column only carries its share.
 */
function Strip({ ring, dim, mem }: { ring: readonly Col[] | undefined; dim?: boolean; mem?: number | null }) {
  return (
    <span className="sb-sys-chart" data-dim={dim ? "" : undefined}>
      <span className="sb-sys-cols" aria-hidden="true">
        {padded(ring ?? []).map((c, i) => (
          <b
            key={i}
            style={c == null || c <= 0 ? undefined : { ["--v" as string]: share(c) }}
          />
        ))}
      </span>
      <span
        className="sb-sys-base"
        data-mem={mem !== undefined ? "" : undefined}
        style={mem !== undefined ? { ["--p" as string]: share(mem) } : undefined}
      />
    </span>
  );
}

function Icon({ of: I, on }: { of: LucideIcon; on?: boolean }) {
  return <I className="sb-sys-i" data-on={on ? "" : undefined} aria-hidden="true" />;
}

export function SystemOverview({ open }: { open: boolean }) {
  const host = useHost(FACTS_POLL_MS);
  const gpu = useDashboardGpu(FACTS_POLL_MS);
  const live = useQuery({
    queryKey: ["system", "live"],
    queryFn: () => api<LiveReading>("/api/system/live"),
    enabled: open,
    refetchInterval: usePaneInterval(open ? LIVE_POLL_MS : false),
    retry: false,
  });
  const quota = useQuery({
    queryKey: ["quota", "now"],
    queryFn: () => quotaApi.now(),
    refetchInterval: QUOTA_POLL_MS,
  });
  // The GPU page's query key: one cache, one request per tick when both show.
  const plain = useQuery({
    queryKey: ["gpu", "plain"],
    queryFn: gpuPlainApi.plain,
    enabled: open,
    refetchInterval: usePaneInterval(open ? PLAIN_POLL_MS : false),
    retry: false,
  });

  // THE RING. The tick reads the latest reading through refs, so a new answer
  // never restarts the clock; the clock runs only while the drawer is open,
  // and every open starts an empty strip (nothing old is shown as now).
  const latest = useRef<{ values: Record<string, number | null>; at: number }>({ values: {}, at: 0 });
  useEffect(() => {
    latest.current = { values: liveValues(live.data), at: live.dataUpdatedAt };
  }, [live.data, live.dataUpdatedAt]);
  const eased = useRef<Record<string, number | null>>({});
  const [rings, setRings] = useState<Record<string, Col[]>>({});
  useEffect(() => {
    if (!open) return;
    const id = window.setInterval(() => {
      const { values, at } = latest.current;
      const fresh = Date.now() - at <= LIVE_STALE_MS;
      setRings((prev) => {
        const next: Record<string, Col[]> = {};
        for (const key of new Set([...Object.keys(prev), ...Object.keys(values)])) {
          const reading = fresh ? values[key] : null;
          const v = ease(eased.current[key], reading);
          eased.current[key] = v;
          next[key] = pushCol(prev[key] ?? [], v);
        }
        return next;
      });
    }, BUCKET_MS);
    return () => {
      // closing forgets the strip: the next open starts empty, never stale
      window.clearInterval(id);
      eased.current = {};
      latest.current = { values: {}, at: 0 };
      setRings({});
    };
  }, [open]);

  const lr = live.data;
  const h = host.data;
  // The rows' GPUs: the slow list for names and facts; the live one until it lands.
  const gpus: GpuRow[] = gpu.data?.gpus?.length
    ? gpu.data.gpus
    : (lr?.gpus ?? []).map((g) => ({ id: g.id, name: `GPU${g.id}` }));
  const providers = (quota.data?.providers ?? []).filter((q) => q.state !== "absent");
  const now = Math.max(live.dataUpdatedAt, host.dataUpdatedAt, gpu.dataUpdatedAt) / 1000;
  const quotaNow = quota.data?.at ?? now;
  const doingView =
    open && plain.data && now * 1000 - plain.dataUpdatedAt <= DOING_STALE_MS ? plain.data : undefined;
  // The numbers beside the strips: the live reading, else the slow one.
  const cpuPct = lr?.cpu_pct ?? h?.cpu?.utilization_percent;
  const ramPct = lr?.ram_pct ?? h?.memory?.utilization_percent;

  return (
    <div className="sb-sys">
      <div
        className="sb-sys-row"
        title={
          h?.cpu
            ? `CPU ${pct(cpuPct)} · ${h.cpu.count_physical ?? "?"} cores / ${h.cpu.count_logical} threads`
            : "CPU"
        }
      >
        <span className="sb-sys-k">CPU</span>
        <Icon of={Cpu} />
        <Strip ring={rings.cpu} />
        <span className="sb-sys-v">{pct(cpuPct)}</span>
      </div>
      <div
        className="sb-sys-row"
        title={h?.memory ? `RAM ${gb(h.memory.used_mb)} / ${gb(h.memory.total_mb)} GB` : "RAM"}
      >
        <span className="sb-sys-k">RAM</span>
        <Icon of={MemoryStick} />
        <Strip ring={rings.ram} dim />
        <span className="sb-sys-v">{pct(ramPct)}</span>
      </div>
      {gpus.map((g) => {
        const lg = lr?.gpus.find((x) => x.id === g.id);
        const util = lg?.util_pct ?? g.utilization_percent;
        const vramPct =
          lg?.vram_pct ?? (g.vram?.total_mb ? (g.vram.used_mb / g.vram.total_mb) * 100 : null);
        const doing = gpuDoing(doingView, g.id);
        const facts =
          `${g.name}${g.model ? ` · ${g.model}` : ""} · load ${pct(util)}` +
          (g.vram ? ` · VRAM ${gb(g.vram.used_mb)} / ${gb(g.vram.total_mb)} GB` : "") +
          (g.temperature_c != null ? ` · ${g.temperature_c}°C` : "");
        return (
          <div
            key={g.id}
            className="sb-sys-row"
            data-testid={`sb-gpu-${g.id}`}
            data-doing={doing?.kind}
            title={`${facts}\n${doing ? doing.title : doingView ? "Resting" : ""}`.trim()}
          >
            <span className="sb-sys-k">{g.name.toUpperCase()}</span>
            {/* not known yet (the drawer just opened): an empty cell, never a
                moon that may be wrong */}
            {doing ? (
              <Icon of={KIND_ICON[doing.kind] ?? Sparkles} on />
            ) : doingView ? (
              <Icon of={Moon} />
            ) : (
              <span className="sb-sys-i" aria-hidden="true" />
            )}
            <Strip ring={rings[`gpu${g.id}`]} mem={vramPct} />
            <span className="sb-sys-v">{pct(util)}</span>
          </div>
        );
      })}

      {quota.isSuccess && (
        <div className="sb-sys-quota" role="group" aria-label="Session usage per provider">
          {providers.length === 0 && <p className="sb-note">NO PROVIDER SIGNED IN</p>}
          {providers.map((r) => {
            const w = r.state === "ok" ? sessionWindow(r) : null;
            const used = w ? (w.reset_passed ? 0 : w.used_pct) : null;
            const until = w && !w.reset_passed ? resetsIn(w.resets_at, quotaNow) : "";
            return (
              <div
                key={r.provider}
                className="sb-sys-row"
                title={
                  w
                    ? `${r.label} · ${w.label} ${pct(used)}${until ? ` · resets in ${until.toLowerCase()}` : ""}`
                    : `${r.label} · ${r.error ?? r.state}`
                }
              >
                <span className="sb-sys-k">{r.provider.toUpperCase()}</span>
                <Bar v={used} />
                <span className="sb-sys-v">
                  {w ? (
                    <span>
                      {pct(used)}
                      {until && <i>{until}</i>}
                    </span>
                  ) : (
                    <span>{quotaStateWord(r)}</span>
                  )}
                </span>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
