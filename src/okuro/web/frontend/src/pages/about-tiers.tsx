import { useQuery } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { useCopresenceTarget } from "@/shell/chat/copresence";

import {
  type CapabilityRow,
  type CellState,
  type EditionRow,
  type TiersResponse,
  changedRows,
  fetchTiers,
} from "@/lib/about-tiers-api";

/**
 * /system/about?view=tiers (linked as `/system/about/tiers`) — which tier this okuro is
 * on, every tier side by side, and what changes between them.
 *
 * ALL CONTENT IS FETCHED. `GET /api/about/tiers` computes each cell from the
 * gate that decides it, so this page holds layout and connective words only —
 * no edition name, threshold or engine is written here. The edition is the one
 * tier: every row follows it (dictation and embeddings through model_for)
 * except repo retrieval depth, which is chosen per repo and shown apart.
 */

/* State marks are drawn, not typed: the shell's mono font has no half-circle
   glyphs, so ◐/◑ rendered as slivers. Filled = included, ring = limited,
   dashed ring = depends on the GPU, bar = not available. */
const MARK: Record<CellState, string> = {
  on: "mt-1.5 h-2 w-2 rounded-full bg-fg",
  limited: "mt-1.5 h-2 w-2 rounded-full border border-fg-muted",
  varies: "mt-1.5 h-2 w-2 rounded-full border border-dashed border-fg-muted",
  off: "mt-2.5 h-px w-2 bg-fg-faint",
};
const STATE_WORD: Record<CellState, string> = {
  on: "Included",
  limited: "Included, limited",
  varies: "Depends on the GPU",
  off: "Not available",
};

function Cell({ row, edition }: { row: CapabilityRow; edition: string }) {
  const c = row.cells[edition];
  if (!c) return <span className="text-fg-faint">—</span>;
  return (
    <span className="flex items-start gap-2">
      <span role="img" aria-label={STATE_WORD[c.state]} title={STATE_WORD[c.state]}
            className={`shrink-0 ${MARK[c.state]}`} />
      <span className={c.state === "off" ? "text-fg-faint" : "text-fg-muted"}>{c.note}</span>
    </span>
  );
}

function SectionLabel({ children }: { children: React.ReactNode }) {
  return <h2 className="case-label text-2xs tracking-widest text-fg-muted">{children}</h2>;
}

function YourTier({ data }: { data: TiersResponse }) {
  // CO-PRESENCE: the tier this machine is on — a part of the page okuro's guide reads out.
  const { ref: coRef } = useCopresenceTarget("ui:about.your-tier", "Your tier");
  const cur = data.current;
  const decider = cur.gpus.find((g) => g.decides);
  const hwLabel =
    data.editions.find((e) => e.id === cur.hardware_edition)?.label ?? cur.hardware_edition;
  const axes = data.axes_current;
  return (
    <section ref={coRef} className="space-y-4" data-testid="tiers-current">
      <SectionLabel>Your tier</SectionLabel>
      <div className="rounded border border-border bg-surface-elevated p-5 space-y-4">
        <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
          <span className="text-2xl font-semibold text-fg" data-testid="tiers-current-label">
            {cur.label}
          </span>
          <span className="text-sm text-fg-muted">
            {cur.local_inference
              ? cur.vram_ceiling_gb
                ? `Local models on, sized to ${cur.vram_ceiling_gb} GB`
                : "Local models on, whole GPU"
              : "Cloud only — no local models"}
          </span>
        </div>

        <p className="text-sm text-fg-muted leading-relaxed">
          {cur.source === "override" ? (
            <>
              Set by <span className="font-mono text-fg">{cur.override_env}={cur.override}</span>.
              The hardware alone would give <span className="text-fg">{hwLabel}</span>.
            </>
          ) : decider ? (
            <>
              Detected from <span className="text-fg">{decider.name}</span>:{" "}
              {decider.usable_gb} GB usable
              {decider.reserve_gb > 0 ? ` (${decider.vram_gb} GB, ${decider.reserve_gb} GB kept for the desktop)` : ""}.
            </>
          ) : (
            <>No GPU okuro may use was detected.</>
          )}{" "}
          {data.entitlement.billing ? null : "Tiers follow the hardware; there is no subscription check."}
        </p>

        {cur.gpus.length > 0 && (
          <ul className="space-y-1 text-xs text-fg-muted" data-testid="tiers-gpus">
            {cur.gpus.map((g) => (
              <li key={g.index} className="flex flex-wrap gap-x-3">
                <span className="font-mono text-fg-faint">GPU{g.index}</span>
                <span className={g.decides ? "text-fg" : ""}>{g.name}</span>
                <span>{g.vram_gb} GB</span>
                {g.is_display && <span>drives the display</span>}
                {!g.servable && <span>not used for models</span>}
                {g.decides && <span className="text-fg">decides the tier</span>}
              </li>
            ))}
          </ul>
        )}

        <dl className="grid grid-cols-1 gap-3 border-t border-border pt-4 text-xs @lg:grid-cols-3">
          {[
            ["Dictation", axes.stt?.label ?? axes.stt?.value, axes.stt?.reason],
            ["Embeddings", axes.embed?.label ?? axes.embed?.value, axes.embed?.reason],
            ["Read-aloud voice", axes.tts?.value, null],
          ].map(([k, v, why]) => (
            <div key={k as string}>
              <dt className="case-label text-2xs tracking-widest text-fg-faint">{k}</dt>
              <dd className="text-fg">
                {v ?? "unknown"}
                {why ? <span className="text-fg-muted"> · {why}</span> : null}
              </dd>
            </div>
          ))}
        </dl>
      </div>
    </section>
  );
}

function MatrixTable({ editions, rows }: { editions: EditionRow[]; rows: CapabilityRow[] }) {
  const groups: [string, string, CapabilityRow[]][] = [
    ["edition", "Follows the tier", rows.filter((r) => r.axis === "edition")],
    ["per_repo", "Chosen per repo, on every tier", rows.filter((r) => r.axis === "per_repo")],
  ];
  const col = (e: EditionRow) => (e.current ? "bg-surface-subtle" : "");
  return (
    <>
      {/* Wide pane: one table, editions as columns. */}
      <table className="hidden w-full table-fixed border-collapse text-sm @2xl:table"
             data-testid="tiers-matrix">
        <thead>
          <tr className="border-b border-border text-left align-bottom">
            <th className="w-[26%] py-3 pr-4 font-normal" />
            {editions.map((e) => (
              <th key={e.id} className={`px-4 py-3 font-normal ${col(e)}`}>
                <div className="flex items-baseline gap-2">
                  <span className="font-semibold text-fg">{e.label}</span>
                  {e.current && <span className="case-label text-2xs tracking-widest text-fg-muted">yours</span>}
                </div>
                <div className="text-xs text-fg-muted">{e.hardware}</div>
              </th>
            ))}
          </tr>
        </thead>
        {groups.map(([key, title, list]) => (
          <tbody key={key}>
            <tr>
              <td colSpan={editions.length + 1} className="pt-6 pb-2">
                <SectionLabel>{title}</SectionLabel>
              </td>
            </tr>
            {list.map((r) => (
              <tr key={r.id} className="border-b border-border-subtle align-top">
                <td className="py-3 pr-4 text-fg">{r.label}</td>
                {editions.map((e) => (
                  <td key={e.id} className={`px-4 py-3 ${col(e)}`}><Cell row={r} edition={e.id} /></td>
                ))}
              </tr>
            ))}
          </tbody>
        ))}
      </table>

      {/* Narrow pane: one block per capability, editions stacked inside. */}
      <div className="space-y-6 @2xl:hidden" data-testid="tiers-matrix-stacked">
        <div className="grid grid-cols-1 gap-2">
          {editions.map((e) => (
            <div key={e.id} className={`rounded border border-border p-3 ${col(e)}`}>
              <div className="flex items-baseline gap-2">
                <span className="font-semibold text-fg">{e.label}</span>
                {e.current && <span className="case-label text-2xs tracking-widest text-fg-muted">yours</span>}
              </div>
              <div className="text-xs text-fg-muted">{e.hardware}</div>
            </div>
          ))}
        </div>
        {groups.map(([key, title, list]) => (
          <div key={key} className="space-y-3">
            <SectionLabel>{title}</SectionLabel>
            {list.map((r) => (
              <div key={r.id} className="border-b border-border-subtle pb-3 text-sm">
                <div className="mb-1.5 text-fg">{r.label}</div>
                <dl className="space-y-1">
                  {editions.map((e) => (
                    <div key={e.id} className="grid grid-cols-[11rem_minmax(0,1fr)] gap-2">
                      <dt className={e.current ? "text-fg" : "text-fg-muted"}>{e.label}</dt>
                      <dd><Cell row={r} edition={e.id} /></dd>
                    </div>
                  ))}
                </dl>
              </div>
            ))}
          </div>
        ))}
      </div>
    </>
  );
}

function Moves({ data }: { data: TiersResponse }) {
  const eds = data.editions;
  const steps = eds.slice(1).flatMap((to, i) => {
    const from = eds[i];
    return from ? [{ from, to }] : [];
  });
  const edRows = data.capabilities.filter((r) => r.axis === "edition");
  return (
    <section className="space-y-4" data-testid="tiers-moves">
      <SectionLabel>Moving up or down</SectionLabel>
      <div className="grid grid-cols-1 gap-4 @2xl:grid-cols-2">
        {steps.map(({ from, to }) => {
          const gains = changedRows(edRows, from.id, to.id);
          return (
            <div key={to.id} className="rounded border border-border p-4 text-sm space-y-2">
              <div className="text-fg">
                <span className="font-semibold">{from.label}</span>
                <span className="text-fg-muted"> → </span>
                <span className="font-semibold">{to.label}</span>
              </div>
              <p className="text-fg-muted">
                Needs: {to.hardware}
                {from.local_inference ? "" : `, one okuro may serve on (a display card counts from ${data.current.display_servable_min_gb} GB)`}.
              </p>
              <ul className="space-y-0.5 text-fg-muted">
                {gains.map((r) => (
                  <li key={r.id}>
                    <span className="text-fg">{r.label}</span>: {r.cells[to.id]?.note}
                  </li>
                ))}
              </ul>
              <p className="text-xs text-fg-faint">Moving back down removes the same.</p>
            </div>
          );
        })}
      </div>
    </section>
  );
}

function GpuNote({ data }: { data: TiersResponse }) {
  const gpu = data.capabilities.find((r) => r.id === "gpu");
  if (!gpu) return null;
  const where = data.editions.filter((e) => gpu.cells[e.id]?.state !== "off").map((e) => e.label);
  const here = data.current.local_inference;
  return (
    <section className="rounded border border-border p-4 text-sm" data-testid="tiers-gpu-note">
      <p className="text-fg">GPU management exists on {where.join(" and ")} only.</p>
      <p className="mt-1 text-fg-muted">
        Leases, runtimes, model serving and the GPU page need a GPU okuro may use.{" "}
        {here ? "Your tier includes it." : "Your tier runs everything in the cloud, so these are hidden."}
      </p>
    </section>
  );
}

function Overrides({ data }: { data: TiersResponse }) {
  return (
    <section className="space-y-3" data-testid="tiers-overrides">
      <SectionLabel>What you can change</SectionLabel>
      <ul className="space-y-2 text-sm">
        {data.overrides.map((o) => (
          <li key={o.env} className="grid grid-cols-1 gap-1 @2xl:grid-cols-[30rem_minmax(0,1fr)]">
            <span className="font-mono text-xs text-fg">
              {o.env}
              {o.value ? <span className="text-fg-muted">={o.value}</span> : null}
            </span>
            <span className="text-fg-muted">{o.effect}</span>
          </li>
        ))}
      </ul>
      <p className="text-xs text-fg-faint">
        Environment variables of the okuro service; a restart applies them.
      </p>
    </section>
  );
}

export function AboutTiersPage() {
  // CO-PRESENCE: the side-by-side tiers, for okuro's guide.
  const { ref: coAllRef } = useCopresenceTarget("ui:about.all-tiers", "All tiers");
  const { data, isLoading, error } = useQuery({
    queryKey: ["about", "tiers"],
    queryFn: fetchTiers,
    staleTime: 60_000,
  });

  if (isLoading) {
    return (
      <div className="page-shell flex items-center text-sm text-fg-muted">
        <Loader2 size={14} className="mr-2 animate-spin" /> Reading this machine…
      </div>
    );
  }
  if (error || !data) {
    return <div className="page-shell text-sm text-error">Could not read the tiers: {String(error)}</div>;
  }
  return (
    <div className="page-shell space-y-10" data-testid="about-tiers">
      <p className="type-small text-fg-muted">Which tier you are on, and what each tier does</p>
      <YourTier data={data} />
      <section ref={coAllRef} className="space-y-2">
        <SectionLabel>All tiers</SectionLabel>
        <MatrixTable editions={data.editions} rows={data.capabilities} />
        <p className="flex flex-wrap gap-x-4 gap-y-1 pt-2 text-xs text-fg-faint" data-testid="tiers-legend">
          {(Object.keys(MARK) as CellState[]).map((k) => (
            <span key={k} className="flex items-start gap-1.5">
              <span className={`shrink-0 ${MARK[k]}`} />
              {STATE_WORD[k]}
            </span>
          ))}
        </p>
      </section>
      <GpuNote data={data} />
      <Moves data={data} />
      <Overrides data={data} />
    </div>
  );
}
