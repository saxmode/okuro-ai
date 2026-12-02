/**
 * ONE SIGNAL'S INK — computed, or authored, with both numbers visible.
 *
 * His ruling of 2026-08-18 (register rule 7): the override is
 * "flagged-not-rejected with the contrast readout shown ... surface WCAG numbers
 * for both candidates next to the override control so the decision is
 * informed". So this is not a colour picker: rule 13 allows exactly two inks —
 * the brand's own black and its own white — and the choice between them is what
 * the control offers, each with the ratio it actually achieves on that signal.
 *
 * `Computed` is a real option rather than a reset link, because "accept what the
 * system says" is the default and a reader should be able to see it selected.
 * The engine, not this file, decides which of the two is the computed one.
 *
 * EVERY NUMBER IS READ, NONE IS COMPUTED. `api.py::_signal_inks` ships
 * `computed`, `alternative`, both contrasts and `aa` per role, precisely so a
 * rail never measures a ratio of its own. A projection that computes is a second
 * authority — and here the two authorities would disagree exactly where the
 * override matters, which is the case a reader is looking at.
 *
 * ── WAVE 2, 2026-09-13 ─────────────────────────────────────────────────────
 * It lived inside `components/design-engine/rail.tsx`, so `/design-engine` was
 * the only surface where a brand could state this exception at all: DESIGN had
 * no control, and register rule 7 is a RULED capability. Moved here whole; the
 * old rail imports it back and its DOM is unchanged, class names included,
 * because the class it paints is now handed in rather than typed.
 *
 * ── DISCOVERABILITY, 2026-09-23 ────────────────────────────────────────────
 * THE CLASS: a value the system models as the AUTHOR'S CHOICE was rendered with
 * the vocabulary of a defect, because no surface showed the candidate set the
 * choice is between. Read twice in one session as "the kit is broken" — the
 * picker's "2 to fix" is the CURRENT ink's ratio, not an authoring error.
 *
 * Two instances, one cause each:
 *
 *   1. THE SELECTED CHIP WAS NOT PAINTED. This is the only component in the
 *      folder that publishes `aria-checked` — correct for `role="radio"` — and
 *      NO stylesheet in the app styles that attribute. The host's chip rule is
 *      `.dsc-ground-chip[aria-pressed="true"]`, so both candidates rendered
 *      identical and muted and the selection was invisible. Fixed in the HOST's
 *      chrome (`ds-engine-codex.css`), which is where a class lives; this file
 *      additionally publishes `data-selected` so a gate never has to read a
 *      colour to know which ink is in force.
 *
 *   2. NOTHING SAID IT WAS A CHOICE. Two ratios side by side read as two
 *      measurements. The group now carries rule 13's own sentence — exactly two
 *      inks, the brand's own black and its own white — above the chips.
 *
 * `signalInkOptions` is the one place that answers "which of the two is in
 * force", against the ENGINE's own `resolved`. It is exported because a
 * CHOOSING surface (the kit picker in settings) renders the same two candidates
 * read-only, in its own chrome: logic is shared, chrome is not.
 */

import type { AuthoringVocabulary } from "./vocabulary";
import type {
  BrandColourModel,
  BrandJson,
  SignalInk,
} from "@/components/design-engine/types";

/**
 * slot -> role, because the override is keyed by ROLE and the colour by slot.
 *
 * The engine addresses a signal by its ROLE — a role is what the rule is about;
 * a brand authors the same colour under its HUE name, because that is what it
 * picked. The pairs are the engine's own (`schema.Signals.by_role`).
 */
export const SIGNAL_ROLE_OF: Record<string, string> = {
  red: "error",
  green: "success",
  blue: "info",
  pink: "warning",
};

/**
 * The four signals: the AUTHORED slot name, and the role it plays.
 *
 * `as const` rather than a widened annotation, because the slot names ARE the
 * four keys of `BrandJson["signals"]` and a caller reading `brand.signals[slot]`
 * should be told so by the compiler rather than casting.
 */
export const SIGNAL_ROLES = [
  ["red", "Error"],
  ["green", "Success"],
  ["blue", "Info"],
  ["pink", "Warning"],
] as const;

/**
 * The one write for a signal foreground override, on either rail.
 *
 * `null` removes the role's entry, and an EMPTY map becomes `null` rather than
 * `{}` — absent is what "compute it" means in the schema, and a brand storing an
 * empty override map is a brand claiming an exception it did not make.
 */
export function setSignalForeground(
  brand: BrandJson,
  role: string,
  value: string | null,
): BrandJson {
  const next = { ...(brand.signals.foregrounds ?? {}) };
  if (value === null) delete next[role];
  else next[role] = value;
  return {
    ...brand,
    signals: {
      ...brand.signals,
      foregrounds: Object.keys(next).length ? next : null,
    },
  };
}

/**
 * ONE CANDIDATE INK, as every surface has to read it.
 *
 * `value` is what `setSignalForeground` writes — `null` accepts the
 * computation, which is why it is not simply the colour.
 */
export interface SignalInkOption {
  /** What the write path stores. `null` means "compute it" (register rule 7). */
  value: string | null;
  /** The ink itself. Painted; never compared against a literal. */
  hex: string;
  /** The engine's own name for the candidate: its payload key, Title Case. */
  label: string;
  /** READ from the model. Nothing here measures a ratio — see the header. */
  contrast: number;
  /** In force on this kit right now. */
  selected: boolean;
  /** Clears the ENGINE's AA figure, which travels in the payload as `aa`. */
  passes: boolean;
}

/**
 * The two candidates rule 13 allows, and which one is in force.
 *
 * SELECTION IS DECIDED AGAINST `resolved`, the engine's own answer for
 * "whichever of the two it actually resolved" — not against `authored === null`,
 * which was the old test and only ever agreed by coincidence. A kit file a human
 * edited can hold a third colour under `signals.foregrounds`; then `resolved`
 * matches neither candidate and NEITHER is marked, which is the truthful
 * reading. Inventing a third chip for it would break the rule the control exists
 * to state.
 *
 * FIRST MATCH WINS, for the degenerate kit whose black and white are the same
 * colour: two chips may not both claim to be the live one.
 */
export function signalInkOptions(ink: SignalInk): SignalInkOption[] {
  const same = ink.alternative.toLowerCase() === ink.computed.toLowerCase();
  const draft: Omit<SignalInkOption, "selected">[] = [
    {
      value: null,
      hex: ink.computed,
      label: "Computed",
      contrast: ink.computed_contrast,
      passes: ink.computed_contrast >= ink.aa,
    },
    {
      value: ink.alternative,
      hex: ink.alternative,
      /* THE ENGINE'S OWN KEY. It read "Override" — a name for an ACT, printed on
         a candidate nobody had chosen yet, so the unchosen chip described a
         decision that had not been made. `alternative` is what the payload calls
         it either way. */
      label: same ? "Same" : "Alternative",
      contrast: ink.alternative_contrast,
      passes: ink.alternative_contrast >= ink.aa,
    },
  ];
  let taken = false;
  return draft.map((option) => {
    const selected =
      !taken && option.hex.toLowerCase() === ink.resolved.toLowerCase();
    if (selected) taken = true;
    return { ...option, selected };
  });
}

export function SignalInkChoice({
  role,
  ink,
  vocabulary: v,
  onChange,
}: {
  role: string;
  ink: NonNullable<BrandColourModel["signals"]>[string];
  vocabulary: AuthoringVocabulary;
  onChange: (value: string | null) => void;
}) {
  const options = signalInkOptions(ink);
  const live = options.find((option) => option.selected);

  return (
    <div className={v.stackTight} data-signal-ink={role}>
      {/* IT IS A CHOICE, AND THE GROUP SAYS SO BEFORE THE NUMBERS DO. Two ratios
          side by side read as two measurements; rule 13's own sentence is what
          makes them two candidates. */}
      <span className={v.label}>Ink</span>
      <span className={`${v.micro} ${v.dim}`}>
        Two are allowed here — the brand's own black or its own white. Which one
        is yours to choose; okuro reports the reading, never repairs it.
      </span>
      <div
        className={v.row}
        data-signal-foreground={role}
        role="radiogroup"
        aria-label={`${role} foreground`}
        style={{ gap: 8, flexWrap: "wrap" }}
      >
        {options.map((option) => (
          <button
            key={option.label}
            type="button"
            role="radio"
            className={v.chip}
            aria-checked={option.selected}
            data-ink={option.value ?? "computed"}
            /* WHICH ONE IS IN FORCE, AS AN ATTRIBUTE. `aria-checked` is the
               correct a11y state for `role="radio"` and no stylesheet in the app
               paints it — that is the bug this closes, and a gate should not have
               to read a colour to answer the question either. */
            data-selected={option.selected || undefined}
            /* THE NUMBER IS THE LABEL, and it is published as an attribute too,
               so a gate can assert it equals what the MODEL says rather than
               parsing a sentence or pinning a literal. */
            data-contrast={option.contrast}
            onClick={() => onChange(option.value)}
          >
            <span
              aria-hidden
              className={v.swatch}
              style={{
                background: ink.background,
                color: option.hex,
                display: "inline-flex",
                alignItems: "center",
                justifyContent: "center",
                fontSize: 10,
              }}
            >
              Aa
            </span>
            {option.label} · {option.contrast.toFixed(2)} : 1
            {/* NOT COLOUR ALONE, per the in-line-alert rule: the glyph carries
                pass/fail as well as the number. */}
            <span aria-hidden>{option.passes ? "✓" : "▲"}</span>
          </button>
        ))}
        {/* THE SELECTION, IN WORDS. The chip's own state is visual and assistive;
            this is the sentence a reader takes away — and it is why a kit sitting
            on the computed ink does not read as an accident.

            IT STAYS INSIDE THE `data-signal-foreground` GROUP. `data-signal-aa`
            is published as a child of that element and the browser gate reads it
            as `group.querySelector('[data-signal-aa]')`
            (`test_codex_colour_roles.py`). Lifting it one level out for tidier
            markup left the threshold unreachable from the address the gate was
            written against — the row wraps, so the sentence sits on its own line
            either way and nothing was bought for it. */}
        <span
          className={`${v.micro} ${v.dim}`}
          data-signal-aa={ink.aa}
          data-signal-live={live?.value ?? (live ? "computed" : undefined)}
        >
          {live
            ? `${live.label} is selected — ${live.hex}, ${live.contrast.toFixed(2)} : 1.`
            : `This kit carries an ink outside the two — ${ink.resolved}.`}{" "}
          AA needs {ink.aa} : 1.
        </span>
      </div>
    </div>
  );
}
