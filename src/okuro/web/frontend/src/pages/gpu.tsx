// SPDX-License-Identifier: Apache-2.0
import { createContext, useContext, useMemo, useState, type ReactNode } from "react";
import { Link } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { Segmented } from "@/components/ui/segmented";
import { StatusBadge } from "@/components/ui/status-badge";
import { toast } from "@/components/ui/toast";
import { ErrorText, errorParts, toastError } from "@/lib/error-toast";
import { formatElapsedSince } from "@/lib/format";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { UsageChart } from "@/components/gpu/usage-chart";
import { GpuPlainView } from "@/components/gpu/plain-view";
import { gpuPlainApi } from "@/lib/gpu-plain-api";
import { ApiError } from "@/lib/api";
import { CLASS_WORDS, gpuLabel, plainWord, type GpuNames } from "@/lib/plain-words";
import {
  gpuApi,
  recordSamples,
  samplesFor,
  SAMPLE_WINDOW_S,
  type AllowedBy,
  type GpuEngine,
  type GpuEvent,
  type GpuMemory,
  type GpuProblem,
  type HistoryDetail,
  type GpuGate,
  type GpuLease,
  type GpuNow,
  type GpuNowCard,
  type GpuProcess,
  type GpuRuntime,
} from "@/lib/gpu-api";
import { usePaneInterval } from "@/lib/pane-active";

/**
 * SYSTEM › GPU (P6). FIRST, the plain view (owner, 2026-11-05): what each
 * graphics card does in plain words, how long, what is next, who waits, the
 * timeline — `components/gpu/plain-view.tsx` over `GET /api/gpu/plain`.
 * Below it, folded, ALL DETAILS: live usage, who holds each GPU and what
 * allowed it, the actions, and the history (`GpuDetails`, `GET /api/gpu/now`
 * — polled only while it is open). Backend: `okuro/web/gpu_page.py`.
 *
 * READ TOP TO BOTTOM, ONE THREAD: the cards answer "how busy, and who is on
 * it"; Runtimes and Engines are the only place anything can be changed; the
 * history answers "who was on it, and why". Nothing on the page acts without
 * a click, and Stop asks first.
 *
 * Edition-gated: the leaf is not in the IA on air (`shell/ia.ts`). A page that
 * still reaches here (a stale bundle) gets the server's 404 and says why.
 */

/** Air-gate link — the Tiers overview in About (built by its own leaf). */
const TIERS_ROUTE = "/system/about/tiers";
const POLL_MS = 2_000;
/** The page's column template — the live grid and the history grid share it. */
const COLUMNS = "grid grid-cols-1 gap-x-6 gap-y-8 min-[768px]:grid-cols-2";

const ALLOWED_LABEL: Record<AllowedBy, string> = {
  runtime: "runtime",
  serving: "serving",
  standing: "standing",
  "gpu-run": "gpu run",
  "legacy-protocol": "legacy protocol",
  lease: plainWord("lease"),
};

/** Holder class → plain words (P5 renamed `intruder` to `user_program`; both read "program"). */
const classLabel = (c: string) => CLASS_WORDS[c] ?? plainWord(c);

// ── formatting ───────────────────────────────────────────────────────

const gb = (v: number | null | undefined) => (v == null ? "—" : `${v.toFixed(1)} GB`);
const mbToGb = (mb: number | null | undefined) => (mb == null ? null : mb / 1024);

function clock(ts: number): string {
  return new Date(ts * 1000).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function gateOf(err: unknown): GpuGate | null {
  if (!(err instanceof ApiError) || err.status !== 404) return null;
  const d = (err.details as { detail?: GpuGate } | undefined)?.detail;
  return d && d.gated ? d : null;
}

// ── the page ─────────────────────────────────────────────────────────

const PLAIN_POLL_MS = 3_000;

export function GpuPage() {
  const plain = useQuery({
    queryKey: ["gpu", "plain"],
    queryFn: gpuPlainApi.plain,
    refetchInterval: usePaneInterval(PLAIN_POLL_MS),
  });
  const [details, setDetails] = useState(false);
  const gate = gateOf(plain.error);
  if (gate) return <GatedNote gate={gate} />;
  return (
    <div className="page-shell space-y-10" data-testid="gpu-page">
      {plain.data && !plain.data.owner?.up && (
        <p className="type-small rounded border border-border bg-warning-subtle px-3 py-2 text-fg">
          The GPU owner (okuro-gpu) is not answering — what is shown may be incomplete. {plain.data.owner?.error}
        </p>
      )}
      {plain.isLoading ? (
        <p className="text-sm text-fg-muted">Reading the graphics cards…</p>
      ) : plain.data ? (
        <GpuPlainView v={plain.data} />
      ) : (
        <EmptyState title="GPU state unavailable" description={errorParts(plain.error).message} />
      )}
      <section aria-label="All details" className="border-t border-border pt-4">
        <button
          type="button"
          className="text-xs tracking-widest text-fg-subtle hover:text-fg"
          aria-expanded={details}
          onClick={() => setDetails((d) => !d)}
        >
          {details ? "▾" : "▸"} ALL DETAILS <span className="tracking-normal text-fg-muted">· programs, memory bookings, start / stop, history</span>
        </button>
        {details && (
          <div className="mt-6">
            <GpuDetails />
          </div>
        )}
      </section>
    </div>
  );
}

/** The detailed GPU page (before 2026-11-05 the whole page): live usage, who
 *  holds each GPU and what allowed it, actions, history. */
export function GpuDetails() {
  const now = useQuery({
    queryKey: ["gpu", "now"],
    queryFn: gpuApi.now,
    refetchInterval: usePaneInterval(POLL_MS),
  });

  // Recorded DURING the render that shows this poll (memoised per poll;
  // recordSamples drops a repeat): an effect ran after it, so the chart's
  // "Busy" legend showed the PREVIOUS poll beside this poll's sentence —
  // the first-time-user re-test read them as contradicting (2026-11-04).
  useMemo(() => {
    if (now.data) recordSamples(now.data);
  }, [now.data]);

  const gate = gateOf(now.error);
  if (gate) return <GatedNote gate={gate} />;

  if (now.isLoading) {
    return <div className="text-sm text-fg-muted">Reading the GPUs…</div>;
  }
  if (now.isError || !now.data) {
    return <EmptyState title="GPU state unavailable" description={errorParts(now.error).message} />;
  }

  const data = now.data;
  return (
    <div className="space-y-8" data-testid="gpu-details">
      {!data.owner.up && (
        <p className="type-small rounded border border-border bg-warning-subtle px-3 py-2 text-fg">
          The GPU owner (okuro-gpu) is not answering — usage below is live, holders and
          actions are not. {data.owner.error}
        </p>
      )}

      {/* ONE COLUMN PER GPU (owner, 2026-10-03), and — below, in the same
          column — its history. Stacked on a phone (< 768px). ONE LIST PER GPU
          (owner, 2026-11-04): the card's "Using this GPU" rows carry their own
          Start / Stop / Unload; the separate "AI programs" and "Loaded models"
          lists repeated the same holders under other words and are gone. */}
      <GpuActionsProvider names={data.names} ownerUp={data.owner.up}>
        <section aria-label="GPUs" className={COLUMNS}>
          {data.gpus.map((g) => (
            <div key={g.index} className="min-w-0" data-testid={`gpu-column-${g.index}`}>
              <GpuCard
                g={g}
                queue={data.queue.filter((q) => queuedOn(q.gpus, g.index))}
                runtimes={data.runtimes.filter((rt) => (rt.gpu ?? data.gpus[0]?.index) === g.index)}
                engines={data.engines.filter((e) => e.gpu === g.index)}
              />
            </div>
          ))}
        </section>
      </GpuActionsProvider>

      <History gpus={data.gpus.map((g) => g.index)} names={data.names} />
    </div>
  );
}

function queuedOn(gpus: unknown, index: number): boolean {
  if (!Array.isArray(gpus) || gpus.length === 0) return true;
  return gpus.some((x) => Number(x) === index);
}

function GatedNote({ gate }: { gate: GpuGate }) {
  return (
    <div className="page-shell">
      <EmptyState
        title="No GPU management on this edition"
        description={`okuro ${gate.edition}: ${gate.why}.`}
        action={
          <Link className="text-sm text-primary underline-offset-4 hover:underline" to={TIERS_ROUTE}>
            Compare the tiers
          </Link>
        }
      />
    </div>
  );
}

// ── one GPU ──────────────────────────────────────────────────────────

/**
 * ONE GPU, TOLD FOR SOMEONE WHO DOES NOT KNOW OKURO (owner, 2026-11-04: "what
 * is free, what is used, what is planned — communicate for the most stupid
 * person in the room"). Top to bottom: what it is doing (one sentence), its
 * memory (one bar whose parts add up to the card), who uses it (name first),
 * who waits for it — and only then the curve. Every number comes from the
 * server (`gpu_page.memory_model`, `gpu_words.gpu_summary`); the page adds
 * none of its own. Ids stay one hover away.
 */
function GpuCard({
  g,
  queue,
  runtimes,
  engines,
}: {
  g: GpuNowCard;
  queue: GpuNow["queue"];
  runtimes: GpuRuntime[];
  engines: GpuEngine[];
}) {
  const series = samplesFor(g.index);
  const usedGb = mbToGb(g.vram_used_mb);
  const totalGb = mbToGb(g.vram_total_mb);
  const waiting = g.waiting ?? queue;

  return (
    <article
      className="min-w-0 space-y-5 rounded-lg border border-border bg-card p-4"
      data-testid={`gpu-card-${g.index}`}
    >
      <header className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <h2 className="min-w-0 text-sm font-medium text-fg">
          {g.label ?? g.name ?? gpuLabel(undefined, g.index)}
          {g.model && <span className="ml-2 font-normal text-fg-muted">{g.model}</span>}
        </h2>
        <span className="text-xs tabular-nums text-fg-muted">
          {g.temp_c != null ? `${g.temp_c} °C` : "—"}
          {" · "}
          {g.power_w != null ? `${Math.round(g.power_w)} W` : "—"}
          {g.power_limit_w ? ` of ${Math.round(g.power_limit_w)} W` : ""}
        </span>
      </header>

      <Summary g={g} />
      <Problems rows={g.problems} />
      <MemoryBar m={g.memory} />
      <Holders g={g} runtimes={runtimes} engines={engines} />
      <Waiting rows={waiting} />
      {/* a runtime still holding a reservation here is not "off" — right after
          an okuro-gpu restart it reads stopped until it is re-adopted (~1 min),
          and it showed "Start" twice (live, 2026-11-04) */}
      <Startable runtimes={runtimes.filter((rt) => !g.leases.some((ln) => ln.subject === `runtime:${rt.name}`))} />

      <UsageChart
        samples={series}
        windowS={SAMPLE_WINDOW_S}
        vramText={usedGb != null && totalGb ? `${usedGb.toFixed(1)} / ${totalGb.toFixed(1)} GB` : undefined}
      />
    </article>
  );
}

/** The card's sentence → its badge (the word carries it, never colour alone). */
const SUMMARY_BADGE: Record<string, { label: string; tone: "success" | "warning" | "neutral"; means: string }> = {
  busy: { label: "busy", tone: "success", means: "Something on this GPU is computing right now." },
  waiting: { label: "waiting", tone: "warning", means: "A job is waiting for free memory on this GPU." },
  idle: { label: "idle", tone: "neutral", means: "Programs are loaded on this GPU, but nothing is computing." },
  empty: { label: "unused", tone: "neutral", means: "Nothing is using this GPU." },
};

/**
 * A badge that says what it means on hover (owner, 2026-11-04: a key for the
 * state words, as hover text). The word stays the signal; the sentence is
 * one hover away, never extra lines on the card.
 */
function Badge({ tone, label, means }: { tone: "success" | "warning" | "info" | "neutral"; label: string; means: string }) {
  return (
    <span title={means} className="shrink-0 cursor-help" data-testid="gpu-badge">
      <StatusBadge tone={tone} label={label} className="whitespace-nowrap" />
    </span>
  );
}

/** WHAT THIS GPU IS DOING, in one sentence — the first thing a stranger reads. */
function Summary({ g }: { g: GpuNowCard }) {
  if (!g.summary) return null;
  const badge = SUMMARY_BADGE[g.summary.state] ?? { label: g.summary.state, tone: "neutral" as const, means: "" };
  return (
    <p className="flex items-baseline gap-2 text-base text-fg" data-testid="gpu-summary">
      <Badge tone={badge.tone} label={badge.label} means={badge.means} />
      <span className="min-w-0">{g.summary.text}</span>
    </p>
  );
}

/**
 * PROBLEMS IN THE LAST HOUR — right under the sentence, never only in the
 * history (owner, 2026-11-04: the card said IDLE while "could not get room ×9"
 * sat in the history). One line per program and what happened; a problem the
 * program got past says when, in quieter ink.
 */
function Problems({ rows }: { rows?: GpuProblem[] }) {
  if (!rows || rows.length === 0) return null;
  const open = rows.some((p) => p.resolved_at == null);
  return (
    <div
      className={`space-y-1 rounded border border-border px-3 py-2 ${open ? "bg-warning-subtle" : ""}`}
      data-testid="gpu-problems"
    >
      <h3 className="case-label text-2xs tracking-wider text-fg">Problems in the last hour</h3>
      <ul className="space-y-1.5">
        {rows.map((p, i) => (
          <li key={`${p.title}-${p.label}-${i}`} className="text-xs" title={p.detail}>
            <p className={p.resolved_at == null ? "text-fg" : "text-fg-muted"}>
              <span className="font-medium">{p.title}</span> {p.label}
              {p.count > 1 ? ` — ${p.count} times` : ""}, last at {hm(p.last_at)}
              {p.resolved_at != null && <> · then got room at {hm(p.resolved_at)}</>}
            </p>
            {p.detail && <p className="line-clamp-2 text-fg-muted">{p.detail}</p>}
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * The four parts of a GPU's memory, in the order a stranger asks about them.
 * Each says what it means right under its number — no hover needed.
 */
// A BRIGHTNESS RAMP, NOT HUES: the live brand theme is monochrome, where
// chart-2 / chart-3 both render grey and "In use" read like "Kept free"
// (measured 2026-11-04). Brightest = filled, then promised, then held back;
// free is the empty track (an outline in the legend). Holds in every theme.
const MEMORY_PARTS = [
  { key: "used_gb", label: "In use", swatch: "bg-fg", means: "filled right now" },
  { key: "planned_gb", label: "Planned", swatch: "bg-fg-muted", means: "promised to a program, not filled yet" },
  { key: "kept_gb", label: "Kept free", swatch: "bg-fg-faint", means: "safety space okuro never hands out" },
  { key: "free_gb", label: "Free", swatch: "border border-fg-muted", means: "what a new job can get now" },
] as const;

/**
 * ONE BAR PER GPU: in use · planned · kept free · free. The parts add up to
 * the card (the server clamps them); "free" is the broker's own answer to
 * "what would a new request get now". Unknown parts say so.
 */
function MemoryBar({ m }: { m?: GpuMemory }) {
  if (!m || !m.total_gb) return null;
  const total = m.total_gb;
  const width = (v: number | null) => `${Math.max(0, ((v ?? 0) / total) * 100)}%`;
  const said = MEMORY_PARTS.map((p) => `${p.label} ${m[p.key] == null ? "unknown" : gb(m[p.key])}`).join(", ");
  return (
    <div className="space-y-2" data-testid="gpu-memory">
      <h3 className="case-label text-2xs tracking-wider text-fg-muted">
        Memory
        <span className="ml-2 normal-case tracking-normal tabular-nums">{gb(total)} in total</span>
      </h3>
      <div
        className="flex h-3 w-full overflow-hidden rounded-sm bg-border"
        role="img"
        aria-label={`Memory of ${gb(total)}: ${said}`}
      >
        {MEMORY_PARTS.filter((p) => p.key !== "free_gb").map((p) => (
          <div key={p.key} className={p.swatch} style={{ width: width(m[p.key]) }} />
        ))}
      </div>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-xs">
        {MEMORY_PARTS.map((p) => (
          <div key={p.key} className="min-w-0" data-testid={`gpu-memory-${p.key}`}>
            <dt className="flex items-center gap-1.5 text-fg-muted">
              <span aria-hidden="true" className={`inline-block h-2 w-2 shrink-0 rounded-sm ${p.swatch}`} />
              {p.label}
            </dt>
            <dd className="font-medium tabular-nums text-fg">{m[p.key] == null ? "unknown" : gb(m[p.key])}</dd>
            <dd className="text-2xs text-fg-faint">{p.means}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

/**
 * WHO USES THIS GPU. Name first, then what it is doing, then its memory —
 * the same numbers as the bar above ("uses" = in use, "planned" = promised to
 * it, not filled yet). The screen's dozen compositor processes are one line.
 */
function Holders({ g, runtimes, engines }: { g: GpuNowCard; runtimes: GpuRuntime[]; engines: GpuEngine[] }) {
  const desktop = g.processes.filter((p) => p.class === "desktop");
  const programs = groupPrograms(g.processes.filter((p) => p.class !== "desktop"));
  const desktopMb = desktop.reduce((n, p) => n + p.used_mb, 0);
  const desktopSm = smSum(desktop.map((p) => p.sm_pct));
  const byLease = new Map<string, GpuRuntime>(runtimes.map((rt) => [`runtime:${rt.name}`, rt]));
  const engineOf = new Map<string, GpuEngine>(engines.map((e) => [e.lease_id, e]));
  // a runtime that runs without a reservation row of its own (its starter
  // books it, or it is still starting) is still on this GPU: its own row
  const shown = new Set(g.leases.map((ln) => ln.subject));
  const unbooked = runtimes.filter(
    (rt) => (rt.state === "running" || rt.state === "starting") && !shown.has(`runtime:${rt.name}`),
  );
  if (g.leases.length === 0 && g.processes.length === 0 && unbooked.length === 0) return null;
  return (
    <div className="space-y-1">
      <h3 className="case-label text-2xs tracking-wider text-fg-muted">Using this GPU</h3>
      <ul className="divide-y divide-border">
        {g.leases.map((ln) => (
          <LeaseRow
            key={ln.lease_id}
            ln={ln}
            runtime={ln.allowed_by === "runtime" ? live(byLease.get(ln.subject)) : undefined}
            engine={ln.allowed_by === "serving" ? engineOf.get(ln.lease_id) : undefined}
          />
        ))}
        {unbooked.map((rt) => (
          <RuntimeRow key={rt.name} rt={rt} />
        ))}
        {programs.map((p) => (
          <ProcessRow key={`${p.class}-${p.name}`} p={p} />
        ))}
        {desktop.length > 0 && (
          <li className="space-y-0.5 py-2 text-xs" title={desktop.map((p) => p.name).join(", ")}>
            <div className="flex flex-wrap items-baseline gap-x-2">
              <span className="font-medium text-fg">Your screen</span>
              {desktop.some((p) => p.busy) && <WorkingBadge />}
              <span className="text-fg-muted">
                {desktop.length} program{desktop.length === 1 ? "" : "s"}
              </span>
            </div>
            <div className="tabular-nums text-fg-muted">{usesText(desktopMb / 1024, null, desktopSm)}</div>
          </li>
        )}
      </ul>
    </div>
  );
}

/** A holder's state → the one word a stranger reads (and its badge tone). */
const MEANS = {
  working: "Computing on the GPU right now.",
  idle: "Loaded on the GPU, but not computing right now.",
  waiting: "Waiting for free GPU memory before it can start.",
  starting: "Starting up and loading onto the GPU.",
  off: "Not running and holds no GPU memory. It starts by itself when something needs it.",
  failed: "Tried to start and could not — the reason is shown below it.",
} as const;

const STATE_WORD: Record<string, { label: string; tone: "success" | "warning" | "info" | "neutral"; means: string }> = {
  working: { label: "working", tone: "success", means: MEANS.working },
  ready: { label: "idle", tone: "neutral", means: MEANS.idle },
  reserved: { label: "idle", tone: "neutral", means: MEANS.idle },
  waiting: { label: "waiting", tone: "warning", means: MEANS.waiting },
  starting: { label: "starting", tone: "info", means: MEANS.starting },
  off: { label: "off", tone: "neutral", means: MEANS.off },
};

/** "uses 20.9 GB · 8.3 GB planned · 96 % busy" — what is zero stays unsaid. */
function usesText(usedGb: number | null | undefined, plannedGb: number | null | undefined, sm: number | null | undefined): string {
  return [
    `uses ${gb(usedGb)}`,
    plannedGb != null && plannedGb >= 0.1 ? `${gb(plannedGb)} planned` : "",
    sm ? `${sm} % busy` : "",
  ]
    .filter(Boolean)
    .join(" · ");
}

/** Several processes' load together (null: none measured), capped at 100. */
function smSum(values: (number | null | undefined)[]): number | null {
  const seen = values.filter((v): v is number => v != null);
  return seen.length ? Math.min(100, seen.reduce((n, v) => n + v, 0)) : null;
}

function WorkingBadge() {
  return <Badge tone="success" label="working" means={MEANS.working} />;
}

function LeaseRow({ ln, runtime, engine }: { ln: GpuLease; runtime?: GpuRuntime; engine?: GpuEngine }) {
  const pids = ln.processes
    .map((p) => `${p.identity ?? "?"} (pid ${p.pid}${p.sm_pct ? `, ${p.sm_pct} % busy` : ""})`)
    .join(", ");
  const technical = [
    ln.subject,
    `${ALLOWED_LABEL[ln.allowed_by] ?? ln.allowed_by} · asked by ${ln.caller || "—"}`,
    `${plainWord("booked")} ${gb(ln.booked_gb)}${ln.whole ? " · whole GPU" : ""}`,
    pids,
    ln.lease_id,
  ]
    .filter(Boolean)
    .join("\n");
  const word = STATE_WORD[ln.state] ?? { label: ln.state, tone: "neutral" as const, means: "" };
  const sub = [ln.headline, ln.state === "working" && ln.since ? `for ${formatElapsedSince(ln.since)}` : "", ln.detail]
    .filter(Boolean)
    .join(" · ");
  return (
    <li className="space-y-0.5 py-2 text-xs" data-testid="gpu-lease" title={technical}>
      {/* STACKED, never side by side: in the live (monospaced) theme a name
          beside the number column collapsed to zero width — the row read
          "WORKINGuses 28.1 GB" with no name (2026-11-04) */}
      <div className="flex flex-wrap items-baseline gap-x-2">
        <span className="font-medium text-fg">{ln.title}</span>
        <Badge tone={word.tone} label={word.label} means={word.means} />
      </div>
      <div className="tabular-nums text-fg-muted">{usesText(ln.real_gb, ln.unfilled_gb, ln.sm_pct)}</div>
      {sub && <div className="line-clamp-2 text-fg-muted">{sub}</div>}
      {runtime && <RuntimeButtons rt={runtime} />}
      {!runtime && ln.allowed_by === "serving" && (
        <EngineButton bundle={ln.subject} title={ln.title} inFlight={engine?.in_flight ?? ln.in_flight} />
      )}
    </li>
  );
}

/** One line per program: four windows of one app are one app. */
function groupPrograms(ps: GpuProcess[]): (GpuProcess & { count: number; pids: number[] })[] {
  const out = new Map<string, GpuProcess & { count: number; pids: number[] }>();
  for (const p of ps) {
    const key = `${p.class}\u0000${p.name}`;
    const hit = out.get(key);
    if (hit) {
      hit.count += 1;
      hit.used_mb += p.used_mb;
      hit.sm_pct = smSum([hit.sm_pct, p.sm_pct]);
      hit.busy = Boolean(hit.busy || p.busy);
      hit.pids.push(p.pid);
    } else out.set(key, { ...p, count: 1, pids: [p.pid] });
  }
  return [...out.values()];
}

function ProcessRow({ p }: { p: GpuProcess & { count: number; pids: number[] } }) {
  return (
    <li className="space-y-0.5 py-2 text-xs" title={`${p.identity ?? "unknown"} · pid ${p.pids.join(", ")}`}>
      {/* stacked like LeaseRow: the name never shares a line with the numbers */}
      <div className="flex flex-wrap items-baseline gap-x-2">
        <span className="font-medium text-fg">{p.name}</span>
        {p.count > 1 && <span className="text-fg-muted">×{p.count}</span>}
        {p.busy && <WorkingBadge />}
        <span className="text-fg-faint">{classLabel(p.class)}</span>
      </div>
      <div className="tabular-nums text-fg-muted">{usesText(p.used_mb / 1024, null, p.sm_pct)}</div>
    </li>
  );
}

/** WHO WAITS FOR THIS GPU — what is planned next, and why it has to wait. */
function Waiting({ rows }: { rows: GpuNow["queue"] }) {
  if (rows.length === 0) return null;
  return (
    <div className="space-y-1" data-testid="gpu-waiting">
      <h3 className="case-label text-2xs tracking-wider text-fg-muted">Waiting for this GPU</h3>
      <ul className="divide-y divide-border">
        {rows.map((q, i) => (
          <li
            key={`${q.model_id}-${i}`}
            className="space-y-0.5 py-2 text-xs"
            title={`${q.model_id} · asked by ${q.requested_by} · ${q.priority}`}
          >
            <p className="text-fg">
              <span className="font-medium">{q.title}</span>
              <span className="text-fg-muted">
                {q.need_gb ? ` · needs ${q.need_gb.toFixed(1)} GB` : ""} · waiting {formatElapsedSince(q.since)}
              </span>
            </p>
            {q.detail && <p className="text-fg-muted">{q.detail}</p>}
          </li>
        ))}
      </ul>
    </div>
  );
}

// ── actions ──────────────────────────────────────────────────────────

/**
 * THE ONLY THINGS ON THE PAGE THAT CHANGE ANYTHING — now on the holder rows
 * themselves (owner, 2026-11-04: one list per GPU). Every button calls the GPU
 * owner's own endpoint; its busy probe has the last word (409 + why, shown).
 * A button is disabled up front, with the reason beside it, when the owner's
 * cheap counters already say the runtime is busy. One Stop dialog per page.
 */
interface GpuActions {
  /** the GPU owner answers: actions only then */
  ownerUp: boolean;
  /** one action at a time, page-wide */
  working: boolean;
  pending: { kind: string; name: string } | null;
  start(rt: GpuRuntime): void;
  unload(rt: GpuRuntime): void;
  askStop(rt: GpuRuntime): void;
  unloadEngine(bundle: string, title: string): void;
}

const ActionsCtx = createContext<GpuActions | null>(null);

function GpuActionsProvider({ names, ownerUp, children }: { names?: GpuNames; ownerUp: boolean; children: ReactNode }) {
  const qc = useQueryClient();
  const [confirmStop, setConfirmStop] = useState<GpuRuntime | null>(null);
  const act = useMutation({
    mutationFn: ({ kind, name }: { kind: "start" | "stop" | "unload" | "engine"; name: string; title: string }): Promise<unknown> =>
      kind === "start"
        ? gpuApi.startRuntime(name)
        : kind === "stop"
          ? gpuApi.stopRuntime(name)
          : kind === "unload"
            ? gpuApi.unloadRuntime(name)
            : gpuApi.unloadEngine(name),
    onSuccess: (_r, { kind, title }) => {
      toast.success(
        kind === "start" ? `Starting ${title}` : kind === "stop" ? `${title} stopped` : `${title} unloaded`,
      );
      setConfirmStop(null);
      qc.invalidateQueries({ queryKey: ["gpu"] });
    },
    onError: (err, { kind, title }) =>
      toastError(`Couldn't ${kind === "engine" ? "unload" : kind} ${title}`, err),
  });
  const pending = act.isPending ? act.variables : null;
  const value: GpuActions = {
    ownerUp,
    working: act.isPending,
    pending,
    start: (rt) => act.mutate({ kind: "start", name: rt.name, title: rt.title }),
    unload: (rt) => act.mutate({ kind: "unload", name: rt.name, title: rt.title }),
    askStop: (rt) => setConfirmStop(rt),
    unloadEngine: (bundle, title) => act.mutate({ kind: "engine", name: bundle, title }),
  };
  return (
    <ActionsCtx.Provider value={value}>
      {children}
      <Dialog open={confirmStop !== null} onOpenChange={(v) => !v && setConfirmStop(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Stop {confirmStop?.title}?</DialogTitle>
            <DialogDescription>
              It stops and its {plainWord("lease")} on {gpuLabel(names, confirmStop?.gpu)} is
              released. The next job that needs it starts it again, which takes a moment.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" size="sm" onClick={() => setConfirmStop(null)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              size="sm"
              disabled={act.isPending}
              onClick={() =>
                confirmStop && act.mutate({ kind: "stop", name: confirmStop.name, title: confirmStop.title })
              }
            >
              {isStopPending(pending) && <Loader2 className="mr-1.5 animate-spin" />}Stop
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </ActionsCtx.Provider>
  );
}

/** The runtime only while it runs or starts: a reservation row never offers "Start". */
function live(rt: GpuRuntime | undefined): GpuRuntime | undefined {
  return rt && (rt.state === "running" || rt.state === "starting") ? rt : undefined;
}

/** A runtime's buttons on its row: Start when it is not running, else Unload + Stop. */
function RuntimeButtons({ rt }: { rt: GpuRuntime }) {
  const a = useContext(ActionsCtx);
  if (!a || !a.ownerUp) return null;
  const busy = busyReason(rt);
  const isPending = (k: string) => a.pending?.name === rt.name && a.pending.kind === k;
  return (
    <div className="flex flex-wrap items-center gap-2 pt-1" data-testid="gpu-row-actions">
      {rt.state !== "running" ? (
        <Button
          size="xs"
          variant="outline"
          disabled={a.working || rt.state === "starting"}
          onClick={() => a.start(rt)}
        >
          {isPending("start") && <Loader2 className="animate-spin" />}Start
        </Button>
      ) : (
        <>
          <Button
            size="xs"
            variant="outline"
            disabled={a.working || !!busy}
            title={busy ? `busy: ${busy}` : "Free its GPU memory; it keeps running"}
            onClick={() => a.unload(rt)}
          >
            {isPending("unload") && <Loader2 className="animate-spin" />}Unload
          </Button>
          <Button
            size="xs"
            variant="outline"
            disabled={a.working || !!busy}
            title={busy ? `busy: ${busy}` : `Stop it and release its ${plainWord("lease")}`}
            onClick={() => a.askStop(rt)}
          >
            Stop
          </Button>
        </>
      )}
      {/* never a silent disable: the reason sits beside the buttons */}
      {busy && <span className="text-fg-muted">busy: {busy}</span>}
    </div>
  );
}

/** A loaded model's one button: Unload — waits while it answers. */
function EngineButton({ bundle, title, inFlight }: { bundle: string; title: string; inFlight: number }) {
  const a = useContext(ActionsCtx);
  if (!a || !a.ownerUp) return null;
  const busy = inFlight > 0 ? `${inFlight} request(s) running` : null;
  return (
    <div className="flex flex-wrap items-center gap-2 pt-1" data-testid="gpu-row-actions">
      <Button
        size="xs"
        variant="outline"
        disabled={a.working || !!busy}
        title={busy ? `busy: ${busy}` : "Unload this model; its GPU memory is freed"}
        onClick={() => a.unloadEngine(bundle, title)}
      >
        Unload
      </Button>
      {busy && <span className="text-fg-muted">busy: {busy}</span>}
    </div>
  );
}

/**
 * A runtime that runs (or starts) without a reservation row of its own — its
 * starter books it, or it is still coming up. Same shape as a holder row.
 */
function RuntimeRow({ rt }: { rt: GpuRuntime }) {
  const word = STATE_WORD[rt.doing.state] ?? { label: rt.doing.state, tone: "neutral" as const, means: "" };
  return (
    <li
      className="space-y-0.5 py-2 text-xs"
      data-testid="gpu-runtime"
      title={`${rt.name} · ${rt.state}${rt.door ? ` · door ${rt.door}` : ""}`}
    >
      <div className="flex flex-wrap items-baseline gap-x-2">
        <span className="font-medium text-fg">{rt.title}</span>
        <Badge tone={word.tone} label={word.label} means={word.means} />
      </div>
      {rt.vram_gb != null && <div className="tabular-nums text-fg-muted">{usesText(rt.vram_gb, null, null)}</div>}
      <div className="line-clamp-2 text-fg-muted">
        {[rt.doing.headline, rt.doing.detail].filter(Boolean).join(" · ")}
      </div>
      <RuntimeButtons rt={rt} />
    </li>
  );
}

/**
 * CAN START HERE — the programs okuro can start on this GPU that are off (or
 * failed to start). Off means it holds nothing: no memory figure is shown.
 */
function Startable({ runtimes }: { runtimes: GpuRuntime[] }) {
  const off = runtimes.filter((rt) => rt.state !== "running" && rt.state !== "starting");
  if (off.length === 0) return null;
  return (
    <div className="space-y-1" data-testid="gpu-startable">
      <h3 className="case-label text-2xs tracking-wider text-fg-muted">Can start here</h3>
      <ul className="divide-y divide-border">
        {off.map((rt) => (
          <li
            key={rt.name}
            className="space-y-0.5 py-2 text-xs"
            data-testid="gpu-runtime"
            title={`${rt.name} · ${rt.state}`}
          >
            <div className="flex flex-wrap items-baseline gap-x-2">
              <span className="font-medium text-fg">{rt.title}</span>
              <Badge
                tone={rt.state === "failed" ? "warning" : "neutral"}
                label={rt.state === "failed" ? "could not start" : "off"}
                means={rt.state === "failed" ? MEANS.failed : MEANS.off}
              />
            </div>
            {rt.doing.detail && <div className="line-clamp-2 text-fg-muted">{rt.doing.detail}</div>}
            <RuntimeButtons rt={rt} />
          </li>
        ))}
      </ul>
    </div>
  );
}

function isStopPending(p: { kind: string } | null | undefined): boolean {
  return p?.kind === "stop";
}

/** The owner's cheap busy counters (the K2 probe itself answers on the act). */
function busyReason(rt: GpuRuntime): string | null {
  if (rt.in_flight > 0) return `${rt.in_flight} request(s) running`;
  if (rt.ws_open > 0) return `${rt.ws_open} live connection(s) open`;
  return null;
}

// ── history ──────────────────────────────────────────────────────────

const RANGES = [
  { label: "1 h", value: "3600" },
  { label: "24 h", value: "86400" },
  { label: "7 d", value: "604800" },
  { label: "30 d", value: "2592000" },
] as const;

/** One line of plain language per event — what happened, in the owner's words. */
function eventLabel(e: GpuEvent): string {
  if (e.source === "lease") {
    if (e.kind === "granted") {
      return e.allowed_by === "runtime"
        ? "started"
        : e.allowed_by === "serving"
          ? "model loaded"
          : `${plainWord("lease")} granted`;
    }
    if (e.allowed_by === "runtime" && e.kind === "released") return "stopped";
    if (e.allowed_by === "serving" && e.kind === "released") return "model unloaded";
    return `${plainWord("lease")} ${e.kind}`;
  }
  if (e.source === "event") {
    if (e.kind === "grown") return "reservation grew";
    if (e.kind === "shrunk") return "reservation settled";
    return ADMISSION_LABEL[e.kind] ?? e.kind;
  }
  return e.kind;
}

/**
 * Admission decisions (gpu_events): the broker's refusal, and P5's admission
 * policy — final kinds, p5-builder 2026-10-03. Their rows carry the job in
 * `subject`, GB free in `from_gb`, GB needed in `to_gb`.
 */
const ADMISSION_LABEL: Record<string, string> = {
  refused: "job refused",
  blocked: "job waiting",
  alerted: "job waiting · you were told",
  skipped: "job skipped",
  resolved: "job started",
  gave_up: "job stopped waiting",
};

/**
 * The plain history's amount, saying WHAT it is: a reservation's figure is
 * what was BOOKED for it (the card's "uses" is what it fills now — "43.7 GB
 * here, 5.8 GB on the card" read as a contradiction in the re-test), an
 * unload's is what it HELD, a program's what it USED.
 */
function plainGb(e: GpuEvent): string {
  if (e.gb == null) return eventGb(e);
  if (e.source === "lease") return `${gb(e.gb)} booked`;
  if (e.source === "governor") return `held ${gb(e.gb)}`;
  if (e.source === "intruder") return `used ${gb(e.gb)}`;
  return eventGb(e);
}

function eventGb(e: GpuEvent): string {
  if (e.source === "event" && e.kind in ADMISSION_LABEL && e.kind !== "refused" && e.to_gb != null) {
    return `needs ${e.to_gb.toFixed(1)} GB` + (e.from_gb != null ? ` · ${e.from_gb.toFixed(1)} free` : "");
  }
  if (e.from_gb != null && e.to_gb != null) return `${e.from_gb.toFixed(1)} → ${e.to_gb.toFixed(1)} GB`;
  return e.gb != null ? gb(e.gb) : "";
}

/**
 * WHO HELD WHICH GPU, AND WHY — INFORMATION LEVEL 3 (owner, 2026-10-03).
 *
 * Under its GPU, in the same column template as the live view, so "what ran
 * on GPU1 at 04:00" is read straight down. Quieter than the live charts by
 * construction: smaller type, muted and faint ink, no colour. One fetch for
 * every GPU, split here; an event the ledger could not pin to one GPU (a
 * refusal with options on both) is listed under each.
 */
const DETAILS = [
  { label: "Plain", value: "simple" },
  { label: "All details", value: "all" },
] as const;

function History({ gpus, names }: { gpus: number[]; names?: GpuNames }) {
  const [range, setRange] = useState<string>("86400");
  // PLAIN BY DEFAULT (owner, 2026-11-04): one row per program that held the
  // GPU — from when to when, how it ended — routines folded, bookkeeping out.
  // "All details" is the raw ledger, unchanged.
  const [detail, setDetail] = useState<HistoryDetail>("simple");
  // the window slides: each fetch reads the last `range` seconds up to now
  const hist = useQuery({
    queryKey: ["gpu", "history", range, detail],
    queryFn: () =>
      gpuApi.history({ gpu: null, since: Math.floor(Date.now() / 1000) - Number(range), limit: 1000, detail }),
    refetchInterval: usePaneInterval(15_000),
  });
  const events = hist.data?.events ?? [];
  const Row = detail === "simple" ? PlainHistoryRow : HistoryRow;

  return (
    <section aria-label="History" className="space-y-3" data-testid="gpu-history">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="case-label text-2xs tracking-wider text-fg-faint">What happened</h2>
        <div className="flex flex-wrap gap-2">
          <Segmented ariaLabel="How much detail" value={detail} onChange={(v) => setDetail(v as HistoryDetail)} options={DETAILS} />
          <Segmented ariaLabel="Time range" value={range} onChange={setRange} options={RANGES} />
        </div>
      </div>
      {hist.isLoading ? (
        <p className="text-2xs text-fg-faint">Reading the ledgers…</p>
      ) : hist.isError ? (
        <p className="text-2xs text-fg-faint">History unavailable. <ErrorText e={hist.error} /></p>
      ) : (
        <div className={COLUMNS}>
          {gpus.map((g) => {
            const mine = events.filter((e) => e.gpu === g || e.gpu == null);
            return (
              <div key={g} className="min-w-0" data-testid={`gpu-history-${g}`}>
                <h3 className="case-label pb-1 text-3xs tracking-wider text-fg-faint">{gpuLabel(names, g)}</h3>
                {mine.length === 0 ? (
                  <p className="text-2xs text-fg-faint">Nothing held this GPU in this window.</p>
                ) : (
                  <ol className="divide-y divide-border-subtle">
                    {mine.map((e, i) => (
                      <Row key={`${e.at}-${e.kind}-${e.lease_id ?? e.subject}-${i}`} e={e} />
                    ))}
                  </ol>
                )}
              </div>
            );
          })}
        </div>
      )}
      {hist.data?.truncated && (
        <p className="text-2xs text-fg-faint">Showing the newest {events.length}; narrow the window for older events.</p>
      )}
    </section>
  );
}

/** "23:47", or "Nov 3, 23:47" when not today. */
function hm(ts: number): string {
  const d = new Date(ts * 1000);
  const today = new Date().toDateString() === d.toDateString();
  return d.toLocaleString(undefined, {
    ...(today ? {} : { month: "short", day: "numeric" }),
    hour: "2-digit",
    minute: "2-digit",
  });
}

function dur(s: number): string {
  s = Math.max(0, s);
  if (s < 60) return `${Math.round(s)} s`;
  const total = Math.round(s / 60);
  if (total < 60) return `${total} min`;
  const h = Math.floor(total / 60);
  const m = total % 60; // rounded once: never "7 h 60 min"
  return m ? `${h} h ${m} min` : `${h} h`;
}

/**
 * One row of the PLAIN history: who, from when to when, what happened and
 * how it ended — "Mistral… · 23:47 → 23:58 (11 min) · loaded · unloaded to
 * make room". A routine that repeats says how often ("6 times since 22:10").
 */
function PlainHistoryRow({ e }: { e: GpuEvent }) {
  const when =
    e.kind === "span"
      ? `${hm(e.start_at ?? e.at)} → ${e.end_at ? hm(e.end_at) : "now"}` +
        (e.end_at && e.start_at ? ` (${dur(e.end_at - e.start_at)})` : "")
      : hm(e.at);
  const what = [
    e.label,
    e.ended,
    e.count && e.count > 1 ? `${e.count} times${e.first_at ? ` since ${hm(e.first_at)}` : ""}` : "",
    e.detail,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <li
      className="space-y-0.5 py-1.5 text-xs"
      data-testid="gpu-history-row"
      title={[e.subject, e.detail].filter(Boolean).join(" — ")}
    >
      <div className="flex items-baseline justify-between gap-2">
        <span className="min-w-0 truncate font-medium text-fg">{e.title || e.subject}</span>
        <span className="shrink-0 tabular-nums text-fg-faint">{plainGb(e)}</span>
      </div>
      {/* a broker reason can run to six lines: two here, all of it on hover */}
      <div className="line-clamp-2 text-fg-muted">
        <span className="tabular-nums">{when}</span> · {what}
      </div>
    </li>
  );
}

function HistoryRow({ e }: { e: GpuEvent }) {
  return (
    <li className="space-y-0.5 py-1.5 text-2xs">
      <div className="flex items-baseline justify-between gap-2">
        <span className="min-w-0 truncate">
          <span className="tabular-nums text-fg-faint">{clock(e.at)}</span>
          <span className="text-fg-muted"> · {eventLabel(e)}</span>
          {e.count && e.count > 1 ? (
            <span className="text-fg-faint" title={e.first_at ? `${e.count} times since ${clock(e.first_at)}` : undefined}>
              {" "}×{e.count}
            </span>
          ) : null}
        </span>
        <span className="shrink-0 tabular-nums text-fg-faint">{eventGb(e)}</span>
      </div>
      <div className="truncate text-fg-faint" title={[e.subject, e.detail].filter(Boolean).join(" — ")}>
        <span className="text-fg-muted">{e.title || e.subject}</span>
        {e.requested_by && e.requested_by !== e.subject && <> · by {e.requested_by}</>}
        {/* runtime / serving: the event's own words already say what allowed it */}
        {e.allowed_by && e.kind === "granted" && e.allowed_by !== "runtime" && e.allowed_by !== "serving" && (
          <> · {ALLOWED_LABEL[e.allowed_by] ?? e.allowed_by}</>
        )}
        {e.whole && <> · whole GPU</>}
        {e.detail && <> · {e.detail}</>}
      </div>
    </li>
  );
}
