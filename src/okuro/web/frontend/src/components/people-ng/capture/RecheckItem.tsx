/**
 * THE RE-CHECK ITEM — interview mode's third item type (plan c5cd5218 §5 U3),
 * laid out by the owner UX rule 9443a492 (status · options · description). An
 * answer the owner gave more than 3 months ago, asked again. The dialog draws
 * the STATUS (the topic, the value in the person page's words, since when);
 * this file draws:
 *
 *   RecheckItem      the OPTIONS — three cards, Still true · Changed · Not sure
 *                    (the last one quieter)
 *   RecheckSaid      DESCRIPTION — who set the value and when, from the page's
 *                    one badge map (person/badges.ts valueProvenance + SourceBadge)
 *
 * "Still true" keeps the value and moves its date (the server's confirm, a
 * compare-and-set); "Changed" opens the ordinary item (the caller switches);
 * "Not sure" saves nothing. Click answers only, no text field, so no mic (U5).
 *
 * CO-PRESENCE (U6): one registration around the three cards,
 * `ui:people.interview-recheck`; each card is a member, so okuro can point at
 * "Still true" in the guide without a key per card.
 */

import type { Recheck } from "@/lib/people-ng-capture-api";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { valueProvenance } from "../person/badges";
import { SourceBadge } from "../person/SourceBadge";
import { ChoiceCard, type BeatPhase } from "./SurveyItem";
import { CHANGED_HINT, CHANGED_LABEL, NOT_SURE_LABEL, STILL_TRUE_HINT, STILL_TRUE_LABEL, recheckSaidLine } from "./words";

export const RECHECK_GROUP = "ui:people.interview-recheck";

/** The dialog's write of a re-check card (B1): "Still true" (the confirm) or "Not sure". "Changed" writes nothing. */
export type RecheckBeat = { card: "still_true" | "not_sure"; phase: BeatPhase } | null;

export function RecheckItem({
  itemKey,
  topic,
  pending,
  beat = null,
  onStillTrue,
  onChanged,
  onNotSure,
}: {
  itemKey: string;
  /** What the item is about, in the registry's words: the cards' group name. */
  topic: string;
  pending: boolean;
  /** Saving, then the Saved beat, on the tapped card. */
  beat?: RecheckBeat;
  onStillTrue: () => void;
  onChanged: () => void;
  onNotSure: () => void;
}) {
  // The key as a literal: the manual's drift check reads registrations from the source.
  const { ref } = useCopresenceTarget("ui:people.interview-recheck", STILL_TRUE_LABEL);
  const beatOf = (card: "still_true" | "not_sure") => (beat?.card === card ? beat.phase : undefined);
  return (
    <div
      ref={ref}
      data-okuro-members="button[data-okuro-member]"
      role="group"
      aria-label={topic}
      className="flex flex-col gap-2"
      data-testid={`survey-recheck-${itemKey}`}
    >
      <div className="grid gap-2 @md:grid-cols-2">
        <ChoiceCard
          data-okuro-member={RECHECK_GROUP}
          title={STILL_TRUE_LABEL}
          description={STILL_TRUE_HINT}
          disabled={pending}
          beat={beatOf("still_true")}
          onClick={onStillTrue}
        />
        <ChoiceCard data-okuro-member={RECHECK_GROUP} title={CHANGED_LABEL} description={CHANGED_HINT} disabled={pending} onClick={onChanged} />
      </div>
      <div className="flex flex-wrap gap-2">
        <ChoiceCard
          data-okuro-member={RECHECK_GROUP}
          quiet
          title={NOT_SURE_LABEL}
          disabled={pending}
          beat={beatOf("not_sure")}
          onClick={onNotSure}
        />
      </div>
    </div>
  );
}

/** Who set the re-checked value and when — description, under the options. */
export function RecheckSaid({ recheck }: { recheck: Recheck }) {
  return (
    <p className="flex flex-wrap items-center gap-x-1.5 gap-y-1 type-small text-fg-muted" data-testid="survey-recheck-value">
      <span>{recheckSaidLine(recheck)}:</span>
      <SourceBadge p={valueProvenance({ origin: recheck.origin, source: recheck.source })} at={recheck.confirmed_at ?? recheck.set_at} />
    </p>
  );
}
