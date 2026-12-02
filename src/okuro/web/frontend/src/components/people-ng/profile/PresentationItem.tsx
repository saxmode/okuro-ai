/**
 * PRESENTATION — how information is SHOWN (presentation axis, W0): the sense
 * it reaches (modality) and the decisions the reader takes by SEEING a sample
 * of each option (decide_by_seeing). ONE component, three mounts, so the
 * owner reads themself in exactly a person's words:
 *
 *   read   the owner's You card (components/people-ng/you/YouCard.tsx)
 *   edit   a person's Practical panel (owner session, PUT …/profile)
 *   edit   the owner's Settings › Communication (bearer, PATCH /api/onboarding/profile)
 *
 * Controlled: `onChange` gets the next value (null = clear) and the mount
 * decides when it is saved — Practical saves on click, Settings on Save.
 *
 * SELF-STATED OPTIONS (owner decision 47791378): for a PERSON, "audio" is
 * accepted only from source "stated". The mount says whether that source is
 * chosen (`selfStatedAllowed`); when it is not, the option is unavailable and
 * `statedOnlyWhy` says why. A stored self-stated modality also locks the
 * decision kinds then: any write would carry it under the wrong source. The
 * owner's own editor passes `selfStatedAllowed` — the owner is the person.
 * Which options are self-stated comes from /profile/meta, never from here.
 *
 * CO-PRESENCE: each pill group is a "choice" okuro can fly to and the guide
 * can walk through. The MOUNT registers it (its own page, its own manual
 * entry: ui:people.presentation-* on a person, ui:settings.presentation-* in
 * Settings) and passes the refs in (coShown, coDecide); the pills are the
 * group's members (data-okuro-members), each named by its label.
 *
 * The refs are REQUIRED and typed as a registration's ref (sweep review d1):
 * the static gate counts the pills as reachable from data-okuro-members
 * alone, so only the type stops an edit mount that never registers the
 * groups (PresentationItem.test.tsx pins it with @ts-expect-error).
 */

import type { PresentationValue, ProfileMeta } from "@/lib/profile-v2-api";
import type { useCopresenceTarget } from "@/shell/chat/copresence";
import { pill } from "../parts";
import { PRESENTATION_WORDS, presentationLines, presentationOptions, presentationValue } from "./words";

/** What useCopresenceTarget hands back — never null, never a plain object ref. */
type CoRegistration = ReturnType<typeof useCopresenceTarget>["ref"];

type ReadProps = {
  mode: "read";
  value: PresentationValue | null | undefined;
  meta: ProfileMeta | undefined;
};

type EditProps = {
  mode: "edit";
  value: PresentationValue | null | undefined;
  meta: ProfileMeta | undefined;
  onChange: (next: PresentationValue | null) => void;
  disabled?: boolean;
  /** May a self-stated-only option be written now? Person: source "stated". Owner: always. */
  selfStatedAllowed: boolean;
  /** Why a self-stated-only option is unavailable (shown only when it is). */
  statedOnlyWhy?: string;
  /** The mount's co-presence registrations of the two pill groups (required). */
  coShown: CoRegistration;
  coDecide: CoRegistration;
};

export function PresentationItem(props: ReadProps | EditProps) {
  const { value, meta } = props;
  if (props.mode === "read") {
    const lines = presentationLines(value, meta);
    if (lines.length === 0) {
      return (
        <p className="text-2xs text-fg-subtle" data-testid="presentation-read">
          {PRESENTATION_WORDS.notSet}
        </p>
      );
    }
    return (
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs" data-testid="presentation-read">
        {lines.map((l) => (
          <div key={l.key} className="contents">
            <dt className="text-fg-muted">{l.label}</dt>
            <dd className="min-w-0 text-fg">{l.words}</dd>
          </div>
        ))}
      </dl>
    );
  }

  const { onChange, disabled = false, selfStatedAllowed, statedOnlyWhy, coShown, coDecide } = props;
  const o = presentationOptions(meta);
  const modality = value?.modality ?? null;
  const kinds: string[] = Array.isArray(value?.decide_by_seeing) ? [...value!.decide_by_seeing!] : [];
  const blocked = (v: string) => !selfStatedAllowed && o.selfStatedOnly.includes(v);
  // A stored self-stated modality rides along with every write: under another source it is refused.
  const kindsLocked = modality != null && blocked(modality);
  const unavailable = o.modalities.some((m) => blocked(m.value) && m.value !== modality) || kindsLocked;

  return (
    <div className="flex flex-col gap-2" data-testid="presentation-edit">
      <div className="flex flex-col gap-1">
        <span className="text-2xs text-fg-muted">{PRESENTATION_WORDS.modality}</span>
        <div
          ref={coShown}
          className="flex flex-wrap gap-1"
          role="group"
          aria-label={PRESENTATION_WORDS.modality}
          data-okuro-members="button"
        >
          {o.modalities.map((m) => {
            const on = modality === m.value;
            return (
              <button
                key={m.value}
                type="button"
                data-okuro-value={m.label}
                // Clearing a chosen option never carries it, so that stays possible.
                disabled={disabled || (blocked(m.value) && !on)}
                aria-pressed={on}
                className={pill(on)}
                onClick={() => onChange(presentationValue(on ? null : m.value, kinds))}
              >
                {m.label}
              </button>
            );
          })}
        </div>
      </div>
      <div className="flex flex-col gap-1">
        <span className="text-2xs text-fg-muted">{PRESENTATION_WORDS.kinds}</span>
        <span className="text-2xs text-fg-subtle">{PRESENTATION_WORDS.kindsHint}</span>
        <div
          ref={coDecide}
          className="flex flex-wrap gap-1"
          role="group"
          aria-label={PRESENTATION_WORDS.kinds}
          data-okuro-members="button"
        >
          {o.kinds.map((k) => {
            const on = kinds.includes(k.value);
            return (
              <button
                key={k.value}
                type="button"
                data-okuro-value={k.label}
                disabled={disabled || kindsLocked}
                aria-pressed={on}
                className={pill(on)}
                onClick={() =>
                  onChange(presentationValue(modality, on ? kinds.filter((x) => x !== k.value) : [...kinds, k.value]))
                }
              >
                {k.label}
              </button>
            );
          })}
        </div>
      </div>
      {unavailable && statedOnlyWhy && (
        <p className="text-2xs text-fg-muted" data-testid="presentation-stated-only">
          {statedOnlyWhy}
        </p>
      )}
    </div>
  );
}
