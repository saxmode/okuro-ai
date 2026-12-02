/**
 * WHAT THE ENGINE ALREADY KNOWS ABOUT A KIT, ON THE SCREEN WHERE ONE IS CHOSEN.
 *
 * THE GAP THIS CLOSES (measured 2026-09-23, memory 69e8b158). `schema.lint`
 * runs on every route that AUTHORS a kit — `GET /kits/{id}`, `/essentials`,
 * `/nesting` — and ran on none that CHOOSES one. The picker read the LIST
 * route, whose rows carried an id, a colour and a typeface and no findings at
 * all, so a reader could activate a system whose own engine had already
 * measured its brand figure at 1.02 : 1 and see nothing. The list route now
 * lints each row (`design_engine/api.py::_kit_rows`); this is the surface that
 * renders it.
 *
 * A FINDING IS INFORMATION, NEVER A GATE — the owner's rule, and the engine's
 * own ("Even if the contrast isn't high enough. It's brand decision."). Nothing
 * here disables an option, reorders the list, repairs a kit or writes to one.
 * The picker still hands every system to the reader; it stops handing them over
 * silently.
 *
 * NOTHING IS DECIDED HERE. Severity, the topic label, the reader-facing
 * sentence and the acknowledgement store all come out of `lib/flags.ts`, which
 * reads the ENGINE's `severity` and nothing else. This file contributes a
 * layout and three class names — a second opinion about a finding is exactly
 * what that module exists to prevent.
 *
 * A SIGNAL FINDING IS ABOUT A CHOICE, AND THE ROW NOW SHOWS THE CHOICE —
 * 2026-09-23. `foreground.contrast-short` on `signals.error` reports what the
 * SELECTED ink reads; register rule 7 gives the role two candidates and the kit
 * author picks between them. The row carried the failing number alone, so "2 to
 * fix" on every kit read as "every kit is broken" — the misreading happened
 * twice in one session. `SignalInkReadout` puts the other candidate, its ratio
 * and which one is live underneath the sentence. It gates nothing, offers no
 * edit and writes nothing: this surface chooses a KIT, not an ink.
 *
 * WHY `note` FINDINGS ARE NOT SHOWN. A note is "legal, usually unfinished, or
 * the system working as designed" (`colour.py::SEVERITY`). On an AUTHORING page
 * that is worth reading; on a CHOOSING page it is noise in front of the two
 * ranks that answer "will this render badly". It is also what makes
 * acknowledgement work through the existing mechanism rather than a second one:
 * `withAcknowledgements` drops an answered finding to `note`, and a note is not
 * a warning here, so "Keep it" removes the row with no hide-list of its own.
 */

import { useMemo, useRef } from "react";
import { EyeOff } from "lucide-react";
import { Dock, DOCK_LIST, DOCK_OPTION_OFF, dockRow, type DockItem, type DockSelection } from "@/components/ui/dock";
import { InSurface, useListSelection } from "@/components/ui/dock-surface";
import { useCopresenceTarget } from "@/shell/chat/copresence";

import type { Flag, SignalInk } from "@/components/design-engine/types";
import { GLYPH_FOR } from "@/components/design-authoring/verdict";
import { signalInkOptions } from "@/components/design-authoring/signal-ink";
import {
  adviceFor,
  rankOf,
  severityOf,
  signalRoleIn,
  verdictCopy,
  verdictOf,
  whereReads,
  withAcknowledgements,
} from "@/lib/flags";

/** A kit row as the list route serves it, in the part this file reads. */
export interface FlaggedKit {
  id: string;
  name: string;
  /**
   * ABSENT IS NOT EMPTY. A kit whose file will not parse comes back marked
   * `unreadable` and carries no `flags` key at all, because the engine never
   * got to look at it. `[]` is the engine's answer that it looked and found
   * nothing; `undefined` is no answer, and neither a tick nor a warning may be
   * drawn from it.
   */
  flags?: Flag[];
  /**
   * Per signal role, the two candidate inks and both readings — `_signal_inks`,
   * as the list route now serves it.
   *
   * IT IS WHAT TURNS A FINDING BACK INTO A CHOICE. A `foreground.contrast-short`
   * on `signals.error` is the reading the SELECTED ink achieves; without the
   * pair beside it the row is a bare failing number and reads as a broken kit.
   * Optional because a kit that will not load has no signals either, and because
   * an older payload must not blank the panel.
   */
  signals?: Record<string, SignalInk>;
}

/**
 * The severity tone, in the app's own status tokens.
 *
 * NO NEW COLOUR. These are the two `--color-status-*` names the rest of the app
 * already wears for the same two meanings, which is the same pair
 * `ds-engine-codex.css` resolves `--dsc-severity` to for `[data-severity]`.
 * A picker that introduced a third would be a second severity vocabulary.
 */
const TONE: Record<string, string> = {
  "must-fix": "text-error",
  decide: "text-warning",
  note: "text-tertiary",
};

/**
 * The findings a CHOOSING surface shows for one kit, worst first.
 *
 * `undefined` flags answer `undefined` — see `FlaggedKit.flags`. An empty array
 * answers an empty array, which is the "nothing flagged" case and a different
 * thing from "not measured".
 */
export function warningsFor(
  kit: FlaggedKit,
  isAcknowledged: (kitId: string, code: string) => boolean,
): Flag[] | undefined {
  if (!kit.flags) return undefined;
  return withAcknowledgements(kit.flags, (code) => isAcknowledged(kit.id, code))
    .filter((flag) => severityOf(flag) !== "note")
    .sort((a, b) => rankOf(severityOf(b)) - rankOf(severityOf(a)));
}

/**
 * The mark beside a kit's name IN THE LIST, so a reader sees it BEFORE
 * choosing.
 *
 * Glyph and colour, never colour alone — the same rule and the same glyphs the
 * authoring pages use (`verdict.tsx::GLYPH_FOR`). The count is the whole
 * message here: what the findings ARE is one block below, where there is room
 * for the engine's sentence.
 *
 * IT COUNTS THE WORST RANK, NOT EVERY FINDING, because `verdictCopy` does —
 * its must-fix sentence is "{n} things to fix" where n is the must-fix count.
 * Measured live on a kit carrying two must-fix and two decide: a total here
 * put "4 to fix" beside a summary reading "2 things to fix", which is two
 * counts of two different things in one viewport. The rest are not hidden;
 * each keeps its own glyph in the list below.
 */
export function KitFlagMark({ warnings }: { warnings: Flag[] | undefined }) {
  if (!warnings?.length) return null;
  const worst = verdictOf(warnings);
  const count = warnings.filter((flag) => severityOf(flag) === worst).length;
  return (
    <span
      data-kit-mark={worst}
      className={`ml-2 shrink-0 text-3xs ${TONE[worst] ?? TONE.note}`}
    >
      <span aria-hidden>{GLYPH_FOR[worst]}</span>{" "}
      {count} {worst === "must-fix" ? "to fix" : "to decide"}
    </span>
  );
}

/**
 * Every kit's findings, under the picker.
 *
 * ALL KITS, NOT ONLY THE SELECTED ONE. Selecting a kit here ACTIVATES it — it
 * is written to the profile and repaints the app — so a panel that only spoke
 * about the current selection would ask a reader to adopt a system in order to
 * find out what is wrong with it.
 */
export function DesignKitFlags({
  kits,
  selected,
  isAcknowledged,
  onAcknowledge,
}: {
  kits: FlaggedKit[];
  /** The active kit — its findings open first; the rest fold. */
  selected: string;
  isAcknowledged: (kitId: string, code: string) => boolean;
  onAcknowledge: (kitId: string, code: string) => void;
}) {
  const rows = useMemo(
    () =>
      kits.map((kit) => ({ kit, warnings: warningsFor(kit, isAcknowledged) })),
    [kits, isAcknowledged],
  );
  const flagged = rows.filter((row) => row.warnings?.length);

  /* TRIAGE IN THE DOCK (owner 2026-11-27, Q1 A): a finding carries no button; picked (a click, a
     right-click, j / k from one to the next) the Dock comes to it with its answer — the reader's own
     close ("I have read this") — as the line's primary. The surface is the page around the list
     (Settings marks one; components/ui/dock-surface). */
  const { ref: coFindingActions } = useCopresenceTarget("ui:settings.kit-flag-actions", "Finding answers");
  const ownRef = useRef<HTMLDivElement | null>(null);
  const { surface, sel } = useListSelection(ownRef);
  const picked = (() => {
    const key = sel.selected?.key;
    if (!key?.startsWith("kitflag:")) return null;
    for (const { kit, warnings } of flagged) {
      for (const [i, flag] of (warnings ?? []).entries()) {
        if (findingKey(kit.id, flag, i) === key) return { kit, flag };
      }
    }
    return null;
  })();
  const dismiss = picked ? adviceFor(picked.flag, null, { scenes: [] }).dismiss : null;
  const items: DockItem[] = picked && dismiss ? [
    { id: "el:acknowledge", icon: EyeOff, primary: true, label: dismiss.label, member: "ui:settings.kit-flag-actions",
      onSelect: () => { sel.clear("Acknowledge"); onAcknowledge(picked.kit.id, picked.flag.code); } },
  ] : [];
  const dockSelection: DockSelection | null = sel.selected && items.length
    ? { key: sel.selected.key, element: sel.selected.element, items, onClear: (how) => sel.clear(how) }
    : null;

  // one root from the first paint (empty while no kit is listed): the selection finds its surface through it
  if (!rows.length) return <div ref={ownRef} hidden />;

  return (
    <div ref={ownRef} className="pt-2" data-kit-flags>
      <FieldHeading />
      {flagged.length === 0 ? (
        <p className="text-2xs text-tertiary italic">
          Nothing flagged. The engine had no advice about these values.
        </p>
      ) : (
        <ul className="space-y-1.5">
          {flagged.map(({ kit, warnings }) => (
            <li key={kit.id}>
              <details
                open={kit.id === selected}
                data-kit-findings={kit.id}
                className="rounded border border-border bg-surface-elevated"
              >
                <summary className="flex cursor-pointer items-center gap-2 px-2 py-1.5 text-2xs">
                  <span
                    aria-hidden
                    className={TONE[verdictOf(warnings!)] ?? TONE.note}
                  >
                    {GLYPH_FOR[verdictOf(warnings!)]}
                  </span>
                  <span className="font-semibold text-fg">{kit.name}</span>
                  <span className="min-w-0 truncate text-tertiary">
                    {verdictCopy(warnings!, null).text}
                  </span>
                </summary>
                <ul {...DOCK_LIST(`Findings on ${kit.name}`)} className="space-y-2 border-t border-border px-2 py-2">
                  {warnings!.map((flag, i) => (
                    <FindingRow
                      key={`${flag.code}-${flag.where}-${i}`}
                      dockKey={findingKey(kit.id, flag, i)}
                      flag={flag}
                      signals={kit.signals}
                    />
                  ))}
                </ul>
              </details>
            </li>
          ))}
        </ul>
      )}
      <InSurface surface={surface}>
          <Dock id="kit-flags" label="Finding answers" containerRef={surface} groups={[]}
            selection={dockSelection} rootRef={coFindingActions} />
        </InSurface>
    </div>
  );
}

/** A finding's Dock key: its kit, code, address and place (one kit may carry a code twice). */
function findingKey(kitId: string, flag: Flag, i: number): string {
  return `kitflag:${kitId}:${flag.code}:${flag.where}:${i}`;
}

function FieldHeading() {
  return (
    <div className="mb-1.5">
      <span className="text-2xs font-semibold text-fg">
        What the engine flags
      </span>
      {/* THE RULE, SAID ONCE. A reader who sees ▲ beside a system needs to know
          it is a finding and not a refusal — a kit is the author's
          responsibility, and okuro neither repairs one nor withholds it. */}
      <p className="text-3xs text-tertiary">
        A kit is its author's to fix — okuro reports, never repairs. You can
        still choose a flagged system.
      </p>
    </div>
  );
}

/**
 * One finding: topic, address, the sentence — and the reader's own close, which is the Dock's.
 *
 * THE SENTENCE IS `adviceFor`'s, with no model and no reachable scene. That
 * combination is not a degradation — it is exactly what this host is: there is
 * no canvas here to "show me" on, and no resolved model to propose a shade
 * from, so the advice falls to the form that names the slot a brand fixes it in
 * ("Move the on-dark shade") and offers only the acknowledgement. A chip the
 * host cannot honour is never drawn; that is what `scenes: []` says.
 */
function FindingRow({
  dockKey,
  flag,
  signals,
}: {
  /** null while its kit's findings are folded away */
  dockKey: string | null;
  flag: Flag;
  signals?: Record<string, SignalInk>;
}) {
  const advice = adviceFor(flag, null, { scenes: [] });
  const severity = severityOf(flag);
  const role = signalRoleIn(flag.where);
  const ink = role ? signals?.[role] : undefined;
  return (
    // a Dock element when it has an answer (its close); the answer is the Dock's, never the row's.
    // In the kit's findings (a DOCK_LIST) a finding with no answer is a disabled option
    <li {...(advice.dismiss && dockKey ? dockRow(dockKey, { shape: "option" }) : dockKey ? DOCK_OPTION_OFF : {})} data-flag={flag.code} data-severity={severity}
      className={`flex gap-2${advice.dismiss && dockKey ? " cursor-pointer" : ""}`}>
      <span aria-hidden className={`text-2xs ${TONE[severity] ?? TONE.note}`}>
        {GLYPH_FOR[severity]}
      </span>
      <div className="min-w-0 flex-1">
        <p className="text-2xs">
          <span className="font-semibold text-fg">{advice.label}</span>{" "}
          <span className="text-tertiary">on {whereReads(flag)}</span>
        </p>
        <p className="text-3xs text-tertiary">{advice.body}</p>
        {ink && <SignalInkReadout role={role!} ink={ink} />}
      </div>
    </li>
  );
}

/**
 * THE TWO CANDIDATES AND THE LIVE ONE, on the screen that CHOOSES a kit.
 *
 * READ-ONLY, ON PURPOSE. Editing a kit's ink is the authoring page's job and
 * this panel is not even looking at the kit the reader has open — it speaks
 * about every kit at once, including ones that are not active. What it owes a
 * reader is the fact the bare finding withholds: the number above is one of TWO
 * measured outcomes and a person chose which one is in force.
 *
 * `signalInkOptions` DECIDES NOTHING HERE EITHER. Which candidate is live, what
 * each reads, and whether it clears AA all come out of the shared function the
 * authoring control uses, over the engine's own payload — so the two surfaces
 * cannot disagree about a kit, which is the failure the whole flag module
 * exists to prevent. This file contributes the layout and three class names.
 *
 * NO NEW COLOUR. The ink itself is painted on its own signal ground because
 * that is the thing being judged — those two values are the KIT's, read out of
 * the payload — and every other colour here is the panel's existing text
 * tokens.
 */
function SignalInkReadout({ role, ink }: { role: string; ink: SignalInk }) {
  const options = signalInkOptions(ink);
  return (
    <ul
      className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1"
      data-signal-readout={role}
    >
      {options.map((option) => (
        <li
          key={option.label}
          data-ink={option.value ?? "computed"}
          data-contrast={option.contrast}
          data-selected={option.selected || undefined}
          className={`flex items-center gap-1 text-3xs ${
            option.selected ? "text-fg" : "text-tertiary"
          }`}
        >
          <span
            aria-hidden
            className="inline-flex h-4 w-4 items-center justify-center rounded-sm text-[8px] leading-none"
            style={{ background: ink.background, color: option.hex }}
          >
            Aa
          </span>
          <span className={option.selected ? "font-semibold" : undefined}>
            {option.label}
          </span>
          <span>{option.contrast.toFixed(2)} : 1</span>
          {/* GLYPH AND WORD, NEVER WEIGHT ALONE — the same rule the marks above
              follow. "Selected" is the whole point of the row. */}
          <span aria-hidden>{option.passes ? "✓" : "▲"}</span>
          {option.selected && <span className="text-fg">· selected</span>}
        </li>
      ))}
      <li className="text-3xs text-tertiary" data-signal-aa={ink.aa}>
        AA needs {ink.aa} : 1
      </li>
    </ul>
  );
}
