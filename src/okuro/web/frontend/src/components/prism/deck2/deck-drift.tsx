// <!-- AGENT_HEADER
// role: code
// purpose: okuro·prism deck v2 — DRIFT REPORT rendering (P1.4). The top-bar chip
//   states how many of the deck's statements the source does not support; the
//   panel lists every statement with its verdict, the source span it cites, the
//   facts the judge could not find in the source, and any repaired first draft.
//   A row opens the cell it belongs to.
// index: driftCoord | DriftChip | DriftPanel
// AGENT_HEADER_END -->
import { useState } from "react";
import type { DeckDrift, DeckLevel, DriftStatement, GridCoord } from "./deck-types";

/** The reader's level names (L1–L4) → the viewer's grid keys (L0–L3). */
const READER_TO_GRID: Record<string, DeckLevel> = { L1: "L0", L2: "L1", L3: "L2", L4: "L3" };

/** Where a statement lives in the grid. */
export function driftCoord(s: DriftStatement): GridCoord {
  const row = READER_TO_GRID[s.level];
  return row && s.col >= 0 ? { row, col: s.col } : { row: "hero", col: 0 };
}

function notSupported(d: DeckDrift): number {
  return d.counts.unsupported + d.counts.unverified;
}

export function DriftChip({ drift, onOpen }: { drift: DeckDrift; onOpen: () => void }) {
  const bad = notSupported(drift);
  const { statements, unsupported, unverified } = drift.counts;
  const label = bad
    ? `${unsupported} unsupported${unverified ? ` · ${unverified} unverified` : ""}`
    : "0 unsupported";
  return (
    <button type="button" className={`deck-btn drift-chip ${bad ? "drift-bad" : "drift-ok"}`}
      data-testid="drift-chip" onClick={onOpen}
      title={`Drift check: ${statements} statements compared with the source document`}>
      drift · {label} <span className="drift-of">/ {statements}</span>
    </button>
  );
}

function where(s: DriftStatement): string {
  if (s.level === "hero") return `Cover · ${s.path.split("/")[1] ?? ""}`;
  return `Topic ${s.col + 1} · ${s.level}`;
}

export function DriftPanel({ drift, onClose, onNavigate }: {
  drift: DeckDrift; onClose: () => void; onNavigate: (c: GridCoord) => void;
}) {
  const [all, setAll] = useState(notSupported(drift) === 0);
  const rows = all ? drift.statements : drift.statements.filter((s) => s.verdict !== "supported");
  const c = drift.counts;
  return (
    <div className="deck-help drift-overlay" data-testid="drift-panel" onClick={onClose}>
      <div className="deck-help-card drift-card" onClick={(e) => e.stopPropagation()}>
        <div className="drift-head">
          <h3>Drift check · every statement vs the source</h3>
          <button type="button" className="deck-peek-close" onClick={onClose} aria-label="Close drift report">✕</button>
        </div>
        <p className="drift-counts" data-testid="drift-counts">
          {c.statements} statements · {c.supported} supported · {c.unsupported} unsupported
          {c.unverified ? ` · ${c.unverified} unverified` : ""}
          {c.repaired ? ` · ${c.repaired} repaired before save` : ""}
        </p>
        <label className="drift-filter">
          <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} />
          show supported statements too
        </label>
        {rows.length ? (
          <ol className="drift-list">
            {rows.map((s) => (
              <li key={s.path} className={`drift-row drift-${s.verdict}`} data-testid="drift-row">
                <button type="button" className="drift-where" onClick={() => onNavigate(driftCoord(s))}
                  title="Open this cell">
                  <span className={`drift-verdict drift-v-${s.verdict}`}>{s.verdict}</span>
                  {where(s)}{s.repaired ? <span className="drift-repaired">repaired</span> : null}
                </button>
                <div className="drift-text">{s.text}</div>
                {s.spans.length ? (
                  <blockquote className="drift-span" data-testid="drift-span">{s.spans.join(" … ")}</blockquote>
                ) : null}
                {s.added.length ? (
                  <ul className="drift-added">
                    {s.added.map((a, i) => (
                      <li key={i}>not in the source: <strong>{a.fact}</strong>{a.why ? ` — ${a.why}` : ""}</li>
                    ))}
                  </ul>
                ) : s.verdict === "unverified" && s.note ? <div className="drift-note">{s.note}</div> : null}
                {s.before ? (
                  <details className="drift-before">
                    <summary>first draft · {s.before.added.map((a) => a.fact).join("; ")}</summary>
                    <div>{s.before.text}</div>
                  </details>
                ) : null}
              </li>
            ))}
          </ol>
        ) : <div className="drift-note">Every statement is supported by the source.</div>}
      </div>
    </div>
  );
}
