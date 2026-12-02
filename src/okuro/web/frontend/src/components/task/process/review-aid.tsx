import { useState } from "react";
import { Columns3 } from "lucide-react";
import type { LeverEffect, ReviewAidView } from "@/lib/api";
import { tokenizeApiSrc } from "@/lib/slides-api";
import { Button } from "@/components/ui/button";
import {
  CompareRowsLightbox,
  PictureSetLightbox,
  type CompareRow,
} from "@/components/produce/compare-lightbox";

/** A row's name: "input 2 — a red fox · 9 seconds": the words clipped, then what the
 *  input was asked at (the server's words; absent = the Recipe's own default). */
function inputLabel(inp: NonNullable<ReviewAidView["inputs"]>[number]): string {
  const words = inp.words.trim();
  const clipped = words.length > 60 ? `${words.slice(0, 59)}…` : words;
  return `input ${inp.n}${clipped ? ` — ${clipped}` : ""}${inp.format_label ? ` · ${inp.format_label}` : ""}`;
}

/** The aid's inputs × variants as compare rows: per input, the input
 *  picture and then V1..Vn — the REAL Made assets, not the composed sheet.
 *  Empty when the aid carries no assets (then the sheet itself opens). */
export function aidRows(aid: ReviewAidView): CompareRow[] {
  const cells = aid.cells ?? [];
  if (!aid.inputs?.length || cells.length === 0) return [];
  const rec = aid.recommendation.action === "keep" ? aid.recommendation.variant : null;
  return aid.inputs.map((inp, i) => {
    const row: CompareRow = { label: inputLabel(inp), cells: [] };
    if (inp.image) row.cells.push({ label: "Input", assetId: inp.image });
    for (const v of aid.variants) {
      const c = cells.find((x) => x.input === i && x.k === v.k);
      row.cells.push({
        label: `V${v.k}${rec === v.k ? " ★" : ""} · ${v.settings}`,
        assetId: c?.asset_id ?? null,
        failed: c ? c.failed : "no result",
      });
    }
    return row;
  });
}

/**
 * THE REVIEW AID (owner decision 13677e0b): what to look at before choosing.
 * A suggested option with its reasons, the inputs × variants sheet, what
 * differs between the variants, and the kind's checks with what was measured.
 * The suggestion is labelled as such and never preselected — the owner picks.
 */
export function ReviewAid({ aid }: { aid: ReviewAidView }) {
  if (aid.effects?.length) return <EffectStrips aid={aid} />;
  return <VariantsAid aid={aid} />;
}

const fmtNum = (v: number | null | undefined) =>
  v === null || v === undefined ? "—" : Number.isInteger(v) ? String(v) : v.toFixed(2).replace(/\.?0+$/, "");
const fmtVal = (v: unknown) => (v === null || v === undefined ? "?" : String(v));

/** One lever's strip as compare rows: per input, the input picture and then
 *  low · default · high — the REAL Made assets. */
export function effectRows(aid: ReviewAidView, lv: LeverEffect): CompareRow[] {
  return (aid.inputs ?? []).map((inp, i) => {
    const row: CompareRow = { label: inputLabel(inp), cells: [] };
    if (inp.image) row.cells.push({ label: "Input", assetId: inp.image });
    for (const p of lv.positions) {
      const c = lv.cells.find((x) => x.input === i && x.position === p.position);
      row.cells.push({
        label: `${p.position} · ${fmtVal(p.value)}`,
        assetId: c?.asset_id ?? null,
        failed: c ? c.failed : "no run",
      });
    }
    return row;
  });
}

/**
 * THE EFFECT STRIP (Recipe levers W2): what each swept lever does — per
 * input low · default · high, the kind's measurements, and a verdict
 * (effect visible · direction vs the claim · cost). A lever without a
 * visible effect is marked "no effect". A click opens the compare lightbox.
 */
export function EffectStrips({ aid }: { aid: ReviewAidView }) {
  const [open, setOpen] = useState<string | null>(null);
  const effects = aid.effects ?? [];
  const lv = effects.find((e) => e.id === open);
  return (
    <div className="mt-3 space-y-3" data-testid="effect-strips">
      <div className="rounded border border-accent/40 bg-surface-elevated p-2.5">
        <div className="text-3xs case-label tracking-wider text-tertiary">
          Lever sweep · measured automatically, nothing applied
        </div>
        <p className="mt-0.5 text-sm font-medium text-fg">{aid.recommendation.headline}</p>
      </div>
      {effects.map((e) => (
        <section key={e.id} className="rounded border border-border p-2.5" data-testid={`effect-${e.id}`}
          aria-label={`Lever ${e.label}`}>
          <div className="flex flex-wrap items-baseline gap-x-2">
            <span className="text-sm font-medium text-fg">{e.label}</span>
            <span className="text-2xs text-tertiary">
              {e.id}
              {e.term ? ` → ${e.term}` : ""}
            </span>
            <span
              className={`ml-auto rounded border px-1.5 text-3xs case-label tracking-wider ${
                e.status === "proven" ? "border-accent/40 text-accent" : "border-border text-tertiary"
              }`}
            >
              {e.status === "proven" ? "effect" : "no effect"}
            </span>
          </div>
          <p className="mt-1 text-xs text-fg-muted">{e.verdict}</p>
          {e.says && <p className="mt-0.5 text-2xs text-tertiary">Claim: {e.says}</p>}
          {e.image ? (
            <button
              type="button"
              onClick={() => setOpen(e.id)}
              aria-label={`${e.label}: compare low, default and high side by side`}
              className="mt-2 block w-full rounded text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
            >
              <img
                src={tokenizeApiSrc(e.image)}
                alt={`${e.label}: low · default · high per input`}
                loading="lazy"
                className="max-h-[28rem] w-full rounded border border-border object-contain object-left"
              />
              <span className="mt-0.5 block text-3xs text-tertiary">
                low · default · high per input · click to compare side by side
              </span>
            </button>
          ) : (
            <Button variant="outline" size="xs" className="mt-2" onClick={() => setOpen(e.id)}>
              <Columns3 aria-hidden="true" />
              Compare low · default · high
            </Button>
          )}
          <div className="mt-2 overflow-x-auto">
            <table className="w-full text-left text-2xs" aria-label={`${e.label} measured`}>
              <thead className="text-tertiary">
                <tr>
                  <th className="py-1 pr-2 font-normal">measured</th>
                  {e.positions.map((p) => (
                    <th key={p.position} className="py-1 pr-2 font-normal tabular-nums">
                      {p.position} · {fmtVal(p.value)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="text-fg-muted">
                {e.metric_keys.map((k) => (
                  <tr key={k} className="border-t border-border-subtle">
                    <td className={`py-1 pr-2 ${e.claim?.metric === k ? "text-fg" : ""}`}>
                      {e.metric_words[k] ?? k}
                      {e.claim?.metric === k ? (e.claim.sign > 0 ? " ↑ claimed" : " ↓ claimed") : ""}
                    </td>
                    {e.positions.map((p) => (
                      <td key={p.position} className="py-1 pr-2 tabular-nums">
                        {fmtNum(e.metrics[p.position]?.[k])}
                      </td>
                    ))}
                  </tr>
                ))}
                <tr className="border-t border-border-subtle">
                  <td className="py-1 pr-2">time per run s</td>
                  {e.positions.map((p) => (
                    <td key={p.position} className="py-1 pr-2 tabular-nums">
                      {fmtNum(e.time_s[p.position])}
                    </td>
                  ))}
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      ))}
      {(aid.not_swept ?? []).length > 0 && (
        <p className="text-2xs text-fg-muted">
          <span className="text-tertiary">Not swept: </span>
          {(aid.not_swept ?? []).map((s) => `${s.id} (${s.reason})`).join(" · ")}
        </p>
      )}
      {lv && (
        <CompareRowsLightbox rows={effectRows(aid, lv)} onClose={() => setOpen(null)}
          title={`Lever ${lv.label} — low · default · high`}
          description={lv.verdict} />
      )}
    </div>
  );
}

function VariantsAid({ aid }: { aid: ReviewAidView }) {
  const rec = aid.recommendation;
  const vs = aid.variants;
  // owner rule 0299d57f: a click on the sheet opens the compare lightbox
  const [open, setOpen] = useState(false);
  const rows = aidRows(aid);
  const fmt = (v: number | null | undefined) =>
    v === null || v === undefined ? "—" : Number.isInteger(v) ? String(v) : v.toFixed(2).replace(/\.?0+$/, "");
  return (
    <div className="mt-3 space-y-3" data-testid="review-aid">
      <div className="rounded border border-accent/40 bg-surface-elevated p-2.5">
        <div className="text-3xs case-label tracking-wider text-tertiary">
          {rec.action === "none"
            ? "Review aid · from the test records, nothing ranked"
            : "Suggested by the review aid · automatic, not applied"}
        </div>
        <p className="mt-0.5 text-sm font-medium text-fg">{rec.headline}</p>
        {rec.reasons.length > 0 && (
          <ul className="mt-1 list-disc space-y-0.5 pl-4 text-xs text-fg-muted">
            {rec.reasons.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        )}
      </div>

      {aid.images.map((img) => (
        <button
          key={img.url}
          type="button"
          onClick={() => setOpen(true)}
          aria-label={rows.length ? "Compare the variants side by side" : `${img.caption} — open full size`}
          className="block w-full rounded text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
        >
          <img
            src={tokenizeApiSrc(img.url)}
            alt={img.caption}
            loading="lazy"
            className="max-h-[28rem] w-full rounded border border-border object-contain object-left"
          />
          <span className="mt-0.5 block text-3xs text-tertiary">
            {img.caption} · {rows.length ? "click to compare side by side" : "click for full size"}
          </span>
        </button>
      ))}
      {rows.length > 0 && (
        <Button variant="outline" size="xs" onClick={() => setOpen(true)}>
          <Columns3 aria-hidden="true" />
          Compare side by side · {rows.length} input{rows.length === 1 ? "" : "s"} × {vs.length} variant
          {vs.length === 1 ? "" : "s"}
        </Button>
      )}
      {open && rows.length > 0 && (
        <CompareRowsLightbox rows={rows} onClose={() => setOpen(false)}
          title={`Review aid — ${aid.kind_words}`}
          description={`Suggested: ${rec.headline}`} />
      )}
      {open && rows.length === 0 && aid.images.length > 0 && (
        <PictureSetLightbox start={0} onClose={() => setOpen(false)}
          pictures={aid.images.map((img) => ({ src: img.url, name: img.caption }))} />
      )}

      <div className="overflow-x-auto">
        <table className="w-full text-left text-2xs" aria-label="Variants">
          <thead className="text-tertiary">
            <tr>
              <th className="py-1 pr-2 font-normal">variant</th>
              <th className="py-1 pr-2 font-normal">what differs</th>
              <th className="py-1 pr-2 font-normal">time / run</th>
              <th className="py-1 pr-2 font-normal">failed</th>
              <th className="py-1 font-normal">look closely</th>
            </tr>
          </thead>
          <tbody className="text-fg-muted">
            {vs.map((v) => (
              <tr key={v.k} className="border-t border-border-subtle">
                <td className={`py-1 pr-2 ${rec.variant === v.k ? "font-medium text-accent" : "text-fg"}`}>
                  V{v.k}
                  {rec.variant === v.k ? " ★" : ""}
                </td>
                <td className="py-1 pr-2">{v.settings}</td>
                <td className="py-1 pr-2 tabular-nums">{v.time_s === null ? "—" : `${fmt(v.time_s)} s`}</td>
                <td className="py-1 pr-2 tabular-nums">
                  {v.failed} of {v.runs}
                </td>
                <td className="py-1">{v.flags.join("; ") || "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="overflow-x-auto">
        <div className="text-3xs case-label tracking-wider text-tertiary">What to check — {aid.kind_words}</div>
        <table className="mt-1 w-full text-left text-2xs" aria-label="What to check">
          <thead className="text-tertiary">
            <tr>
              <th className="py-1 pr-2 font-normal">check</th>
              <th className="py-1 pr-2 font-normal">where to look</th>
              <th className="py-1 pr-2 font-normal">measured</th>
              {vs.map((v) => (
                <th key={v.k} className="py-1 pr-2 font-normal tabular-nums">
                  V{v.k}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="text-fg-muted">
            {aid.checks.map((c) => {
              const measured = Object.keys(c.values).length > 0;
              return (
                <tr key={c.check} className="border-t border-border-subtle align-top">
                  <td className="py-1 pr-2 text-fg">{c.check}</td>
                  <td className="py-1 pr-2">{c.look}</td>
                  <td className="py-1 pr-2">{measured ? c.metric : "by eye"}</td>
                  {vs.map((v) => (
                    <td key={v.k} className="py-1 pr-2 tabular-nums">
                      {measured ? fmt(c.values[String(v.k)]) : "·"}
                    </td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {(aid.auto ?? []).length > 0 && (
        <p className="text-2xs text-fg-muted">
          <span className="text-tertiary">Automatic checks: </span>
          {(aid.auto ?? [])
            .map((a) => (a.failed ? `${a.name} ✗ ${a.failed}` : `${a.name} ✓`))
            .join(" · ")}
        </p>
      )}
    </div>
  );
}
