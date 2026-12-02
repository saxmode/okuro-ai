// <!-- AGENT_HEADER
// role: code
// purpose: THE licence lines okuro shows (owner rule 1d0f96a3, decision
//   776c7b47): per licence (a derivative: base model's and its own, strictest
//   first) a chip with okuro's READING — never a verdict —, the uploader's
//   tag and a link to the original text, then the disclaimer. Shared by
//   "New for you" and the cancelled task's Start again confirm.
// index: DISCLAIMER | CONFIRM_LABEL | licencesOf | LicenceChip | LicenceSummary
//   | licenceGate
// AGENT_HEADER_END -->
import { StatusBadge } from "@/components/ui/status-badge";
import type { LicenceEntry, LicenceState, LicenceView } from "@/lib/models-api";

/** Chip words: okuro's READING, never a grant (owner rule 1d0f96a3). */
const LICENCE: Record<LicenceState, { tone: "success" | "warning" | "error" | "neutral"; label: string }> = {
  commercial: { tone: "neutral", label: "Likely allows commercial use" },
  conditional: { tone: "warning", label: "Likely has conditions" },
  non_commercial: { tone: "error", label: "Likely not for commercial use" },
  unknown: { tone: "neutral", label: "Licence unknown" },
  not_here: { tone: "error", label: "Likely not usable here" },
};

/** Shown next to every licence line; the server sends the same words. */
export const DISCLAIMER = "AI/metadata summary — not legal advice. Check the licence yourself.";
export const CONFIRM_LABEL = "I have checked the licence myself";

/** The licence documents of a row — the server's list (a derivative: its
 *  base model's and its own, strictest first), or the row's one reading. */
export function licencesOf(lic: LicenceView): LicenceEntry[] {
  if (lic.licences?.length) return lic.licences;
  return [{ role: "model", subject: null, license_id: null, tag: lic.tag ?? "Licence tag: not given",
            state: lic.state, reading: lic.reason ?? "", known: lic.state !== "unknown",
            links: lic.links ?? [] }];
}

/** The chip; its reason is shown when `withReason` (the licence confirm) or
 *  when the state is unknown — every other reason lives in Details.
 *  `compact` (the discovery page, owner decision Q1 2026-10-06): never the
 *  reason on the face — it moves to the model's detail fold and to the
 *  confirm every Try passes, which always shows it. */
export function LicenceChip({ state, reason, withReason = false, base = false, compact = false }: {
  state: LicenceState; reason: string | null; withReason?: boolean; base?: boolean;
  compact?: boolean;
}) {
  const l = LICENCE[state] ?? LICENCE.unknown;
  const show = reason && (withReason || (state === "unknown" && !compact));
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
      <StatusBadge tone={l.tone} label={base ? `Base model: ${l.label}` : l.label} showDot />
      {show && <span className="text-xs text-fg-muted">{reason}</span>}
    </span>
  );
}

function LicenceLinks({ entry }: { entry: LicenceEntry }) {
  return (
    <>
      {entry.links.map((ln) => (
        <a key={ln.url} href={ln.url} target="_blank" rel="noreferrer" title={ln.label}
          className="text-accent underline-offset-2 hover:underline">
          {entry.role === "base" ? "Read the base model's licence" : "Read the licence"}
        </a>
      ))}
    </>
  );
}

/** The card face: each licence's chip and the uploader's tag, the disclaimer
 *  and the link(s) to the original text — on every card, every state.
 *  `compact`: the same lines without the reading's sentence (see LicenceChip). */
export function LicenceSummary({ lic, withReason = false, compact = false }: {
  lic: LicenceView; withReason?: boolean; compact?: boolean;
}) {
  const entries = licencesOf(lic);
  return (
    <div className="space-y-1" aria-label="Licence summary">
      {entries.map((e) => (
        <div key={e.role} className="space-y-0.5">
          <LicenceChip state={e.state} reason={e.reading || null} withReason={withReason}
            base={e.role === "base"} compact={compact} />
          <p className="flex flex-wrap gap-x-2 text-xs text-fg-subtle">
            <span>{e.tag}</span>
            <LicenceLinks entry={e} />
          </p>
        </div>
      ))}
      <p className="text-xs text-fg-subtle">{lic.disclaimer ?? DISCLAIMER}</p>
    </div>
  );
}

/** The 409 an unconfirmed Try / Start again answers with —
 *  `{detail: {needs: "accept_licence", licence, reason}}`. Duck-typed on the
 *  error's `status` / `details` so it holds for any ApiError-shaped error. */
export function licenceGate(e: unknown): LicenceView | null {
  const err = e as { status?: number; details?: unknown } | null;
  if (!err || err.status !== 409) return null;
  const d = (err.details as { detail?: { needs?: string; licence?: Partial<LicenceView>; reason?: string } })?.detail;
  if (d?.needs !== "accept_licence") return null;
  return { ...(d.licence ?? {}), state: d.licence?.state ?? "unknown",
           reason: d.licence?.reason ?? d.reason ?? null, gated: true };
}
