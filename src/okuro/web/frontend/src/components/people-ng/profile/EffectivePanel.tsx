/**
 * EFFECTIVE — what the translator will actually receive for this person and
 * lens, as the server compiled it (Profile.effective, contract §4). Nothing is
 * re-derived here: the order is the server's rank, the reasons are its words.
 *
 *   Sent         instructions with a rank, in rank order (cap 6)
 *   Fixed lines  access, language, address form, length — never counted in the cap
 *   For decks & agents  the presentation lines — only surfaces that draw get them
 *   Held back    set, but the slider pole is not active (not measured / did not pass)
 *   Dropped      active, but cut — over the cap — in the server's words
 *   For everyone the universal floor, always sent
 */

import type { ReactNode } from "react";
import type { Effective } from "@/lib/profile-v2-api";
import { PRESENTATION_WORDS, effectiveView } from "./words";

function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-1">
      <h4 className="text-2xs font-semibold text-fg-muted">{title}</h4>
      {children}
    </section>
  );
}

export function EffectivePanel({
  effective,
  labelOf,
}: {
  effective: Effective | undefined;
  /** A slider or practical key in the owner's words. */
  labelOf: (key: string) => string;
}) {
  const { sent, held, dropped, fixed, presentation, floor } = effectiveView(effective);
  return (
    <div className="flex flex-col gap-3 rounded border border-border bg-surface p-3" data-testid="effective-panel">
      <Block title={`Sent to the AI (${sent.length})`}>
        {sent.length === 0 ? (
          <p className="text-2xs text-fg-muted">No person-specific instruction — only the lines below.</p>
        ) : (
          <ol className="flex flex-col gap-1 text-xs" aria-label="Instructions sent">
            {sent.map((o) => (
              <li key={o.key} className="flex gap-2">
                <span className="w-4 shrink-0 text-right text-2xs text-fg-subtle">{o.rank}</span>
                <span className="min-w-0">
                  <span className="text-fg-muted">{labelOf(o.key)}: </span>
                  <span className="text-fg">{o.instruction}</span>
                </span>
              </li>
            ))}
          </ol>
        )}
      </Block>

      {fixed.length > 0 && (
        <Block title={`Fixed lines (${fixed.length})`}>
          <ul className="flex flex-col gap-1 text-xs" aria-label="Fixed lines">
            {fixed.map((f, i) => (
              <li key={`${f.key}-${i}`}>
                <span className="text-fg-muted">{labelOf(f.key)}: </span>
                <span className="text-fg">{f.instruction}</span>
              </li>
            ))}
          </ul>
        </Block>
      )}

      {presentation.length > 0 && (
        <Block title={`${PRESENTATION_WORDS.effectiveTitle} (${presentation.length})`}>
          <p className="text-2xs text-fg-subtle">{PRESENTATION_WORDS.effectiveHint}</p>
          <ul className="flex flex-col gap-1 text-xs" aria-label={PRESENTATION_WORDS.effectiveTitle}>
            {presentation.map((p, i) => (
              <li key={`${p.key}-${i}`} className="text-fg">
                {p.instruction}
              </li>
            ))}
          </ul>
        </Block>
      )}

      {held.length > 0 && (
        <Block title={`Held back — not active yet (${held.length})`}>
          <ul className="flex flex-col gap-1 text-xs" aria-label="Instructions held back">
            {held.map((o) => (
              <li key={o.key} className="text-fg-muted">
                {labelOf(o.key)}: <span className="text-fg-subtle">{o.instruction ?? o.why}</span>
                {o.instruction && <span className="block text-2xs text-fg-subtle">{o.why}</span>}
              </li>
            ))}
          </ul>
        </Block>
      )}

      {dropped.length > 0 && (
        <Block title={`Dropped (${dropped.length})`}>
          <ul className="flex flex-col gap-1 text-xs" aria-label="Instructions dropped">
            {dropped.map((d) => (
              <li key={d.key} className="text-fg-muted">
                {labelOf(d.key)} — <span className="text-fg-subtle">{d.why}</span>
              </li>
            ))}
          </ul>
        </Block>
      )}

      <Block title="Rules for everyone">
        {floor.length === 0 ? (
          <p className="text-2xs text-fg-subtle">The server sent no floor rules.</p>
        ) : (
          <ul className="list-disc pl-4 text-2xs text-fg-muted" aria-label="Rules for everyone">
            {floor.map((f, i) => (
              <li key={i}>{f}</li>
            ))}
          </ul>
        )}
      </Block>
    </div>
  );
}
