// <!-- AGENT_HEADER
// role: code
// purpose: "What do you want to make?" — the picker okuro-studio shows first (right
//   under its one tool row, package L) while the canvas is EMPTY: a new flow, a cleared one, the first visit. Each card is an
//   outcome in plain words ("A picture from words") with the way to it, from
//   lib/studio-goals (generated from the live palette, at most seven, ready
//   first). A card with a step that is not ready says that step's readiness
//   words and offers its one fix (../readiness: Make it live… / Find a
//   model… / See its models); it can still be picked — the node says the same.
//   Picking a card hands its chain to the canvas (studio-tab), which saves it
//   like any other change. Presentational; kit components and tokens only, no
//   text below the body size. CO-PRESENCE: the picker is one target, its card
//   buttons are its members.
//   Package G (2026-11-19): a card whose result other starts can also make
//   offers "Other ways…" — each of them pickable like a card (lib/studio-goals
//   `others`: never a way that is a card already).
// index: OtherWays | GoalPicker
// AGENT_HEADER_END -->
import { useMemo } from "react";
import { Button } from "@/components/ui/button";
import { goalCards, wayWords, type GoalCard } from "@/lib/studio-goals";
import type { PaletteEntry } from "@/lib/studio-graph";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { ReadinessNote } from "../readiness";

/** "Other ways…" under a card: the other starts for the same result, each one pickable. */
function OtherWays({ card, onPick }: { card: GoalCard; onPick: (card: GoalCard) => void }) {
  return (
    // its buttons are members of the picker's co-presence target (ui:studio.goal-picker)
    <details className="space-y-2" data-okuro-members="button">
      <summary className="cursor-pointer text-fg-muted">Other ways…</summary>
      <ul className="space-y-2" aria-label={`Other ways to ${card.title.charAt(0).toLowerCase()}${card.title.slice(1)}`}>
        {(card.others ?? []).map((o) => (
          <li key={o.id} className="space-y-1" data-ready={o.ready}>
            <Button variant="outline" size="sm" className="h-auto min-h-9 w-full justify-start whitespace-normal text-left text-base"
              onClick={() => onPick(o)}>
              {o.title}
            </Button>
            <p className="text-fg-muted">{wayWords(o)}</p>
            {o.steps.filter((s) => !s.ready).map((s) => (
              <ReadinessNote key={s.module} readiness={s.readiness} name={s.name} size="base" warn />
            ))}
          </li>
        ))}
      </ul>
    </details>
  );
}

export function GoalPicker({ palette, onPick }: {
  palette: readonly PaletteEntry[];
  /** the card picked: its chain goes onto the canvas */
  onPick: (card: GoalCard) => void;
}) {
  const cards = useMemo(() => goalCards(palette), [palette]);
  const { ref: coRef } = useCopresenceTarget("ui:studio.goal-picker", "What do you want to make?");
  return (
    <section ref={coRef} data-okuro-members="button" aria-label="What do you want to make?"
      className="space-y-3 rounded-md border border-border-subtle p-4 text-base">
      <h2 className="text-lg font-medium text-fg">What do you want to make?</h2>
      <p className="text-fg-muted">
        Pick one: okuro puts the steps on the canvas. Then type your words or add your file, and press Run all.
      </p>
      {cards.length > 0
        ? (
          <ul className="grid gap-2 sm:grid-cols-2" aria-label="Things you can make">
            {cards.map((c) => (
              <li key={c.id} className="space-y-2 rounded-md border border-border-subtle bg-surface-elevated p-3"
                data-ready={c.ready}>
                <Button variant="outline" className="h-auto min-h-9 w-full justify-start whitespace-normal text-left text-base font-medium"
                  onClick={() => onPick(c)}>
                  {c.title}
                </Button>
                <p className="text-fg-muted">{wayWords(c)}</p>
                {c.steps.filter((s) => !s.ready).map((s) => (
                  <ReadinessNote key={s.module} readiness={s.readiness} name={s.name} size="base" warn />
                ))}
                {c.others?.length ? <OtherWays card={c} onPick={onPick} /> : null}
              </li>
            ))}
          </ul>
        )
        : (
          <p className="text-fg-muted">
            Nothing on this computer makes something from words, a picture, a sound or a clip yet.
          </p>
        )}
      <p className="text-fg-subtle">Or build it yourself: add words, a picture or a step with the buttons at the bottom.</p>
    </section>
  );
}
