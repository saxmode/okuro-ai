/**
 * ONE ITEM of the survey about a person — its OPTIONS, as simple cards (owner
 * UX rule 9443a492: "status, options, the rest is description and needs to be
 * smaller"). The dialog draws the status above and the description below;
 * this file draws only what is tapped. The steps are the self-form's own (one
 * definition: `_slider_step` / `_practical_step`, frozen shapes §5.4).
 *
 *   slider     two sample cards (sides from the server, against primacy); the
 *              picked card opens "Clearly · A bit", and that second tap answers
 *              (the self-form's branching, two taps). "Either works" answers
 *              at once.
 *   length     one card per length; one tap answers
 *   language   toggle cards, then how easy each one is, ranked (first = best) · Done
 *   address    formal / informal per language of the step · Done
 *   formats    toggle cards: preferred (in the order tapped) · never; the rest
 *              are fine (never "required") · Done
 *   every kind "Not sure" (a quiet card) writes nothing
 *
 * ChoiceCard is the one card: a real button, its title the option, its sample
 * description (smaller, muted, clamped). Two kinds (delta review 521aa815 m2):
 * a TOGGLE (`pressed`: the slider's side, a multi-select card) carries
 * aria-pressed, false while off; a ONE-TAP card answers and moves on, so it is
 * a plain button, and on Back the earlier answer (`chosen`) shows a check mark
 * and says "Your answer" as its description. Never by colour alone. The component builds
 * the answer and hands it to `onAnswer`; the dialog sends it. `initial` marks
 * an earlier answer again (Back). `beat` is the dialog's write of the answer
 * (delta review 521aa815 B1, m1): its card says "Saving…", then "Saved".
 */

import { useEffect, useId, useRef, useState, type ComponentProps, type ReactNode } from "react";
import { ArrowUp, Check, CircleAlert, Plus, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  NOT_SURE,
  isSliderStep,
  type PracticalStep,
  type SliderAnswer,
  type SliderStep,
  type SurveyAnswer,
  type SurveyItem as Item,
  type SurveyPole,
} from "@/lib/people-ng-capture-api";
import type { Format, LanguageEntry } from "@/lib/profile-v2-api";
import { cn } from "@/lib/utils";
import {
  DONE_LABEL,
  EITHER_LABEL,
  FORMAT_GROUP_LABEL,
  HOW_MUCH,
  LANGUAGES_RANKED,
  NOT_SURE_LABEL,
  SAVED_LABEL,
  SAVING_LABEL,
  STRENGTH_LABEL,
  YOUR_ANSWER,
  addressLanguages,
  answerParts,
  formatsAnswer,
  langName,
  sliderAnswer,
  type Strength,
} from "./words";

/** A bar's width in twelfths — classes spelled out so the build keeps them (no inline style). */
const TWELFTHS = [
  "w-1/12", "w-1/12", "w-2/12", "w-3/12", "w-4/12", "w-5/12", "w-6/12",
  "w-7/12", "w-8/12", "w-9/12", "w-10/12",
] as const;

function Chart({ bars }: { bars: NonNullable<SurveyPole["chart"]> }) {
  const max = Math.max(1, ...bars.map((b) => Number(b.value) || 0));
  return (
    <span className="flex w-full flex-col gap-1" role="img" aria-label={bars.map((b) => `${b.label} ${b.value}`).join(", ")}>
      {bars.map((b) => (
        <span key={b.label} className="flex items-center gap-2" aria-hidden>
          <span className="w-20 shrink-0 truncate type-small text-fg-muted">{b.label}</span>
          <span className="flex min-w-0 flex-1">
            <span className={cn("h-2 rounded-sm bg-fg-subtle", TWELFTHS[Math.round((10 * (Number(b.value) || 0)) / max)] ?? "w-1/12")} />
          </span>
          <span className="type-small text-fg">{b.value}</span>
        </span>
      ))}
    </span>
  );
}

/** A tap's write as the dialog runs it: out ("saving"), then the short beat before the next item ("saved"). */
export type BeatPhase = "saving" | "saved";

/** The answer the dialog is writing (or just wrote) for this item; its card carries the beat. */
export type ItemBeat = { answer: SurveyAnswer; phase: BeatPhase } | null;

/**
 * The beat on the tapped card: "Saving…", then a check mark and "Saved" — state
 * in words, never by colour alone. Out of the card's name: the dialog's live
 * region says it aloud.
 */
function BeatMark({ phase }: { phase: BeatPhase }) {
  return (
    <span className="flex shrink-0 items-center gap-1 type-small" aria-hidden data-testid="survey-beat-mark">
      {phase === "saved" && <Check className="size-4 shrink-0" />}
      {phase === "saved" ? SAVED_LABEL : SAVING_LABEL}
    </span>
  );
}

type ChoiceCardProps = Omit<ComponentProps<"button">, "title" | "children"> & {
  /** The option's name: the card's accessible name. */
  title: string;
  /** Sample text — description: smaller, muted, clamped. */
  description?: string;
  chart?: SurveyPole["chart"];
  /** A TOGGLE (the slider's side, a multi-select card): on or off, said by aria-pressed. */
  pressed?: boolean;
  /** A one-tap card that holds the earlier answer (Back): marked, and described "Your answer" — no aria-pressed. */
  chosen?: boolean;
  /** "Either works", "Not sure", and the small per-row choices: smaller type. */
  quiet?: boolean;
  /** This card's answer is being written, or was just written (the dialog's beat). */
  beat?: BeatPhase;
};

/**
 * THE CARD: one button, the whole card is the target; a card that is on (a
 * toggle) or holds the earlier answer (one-tap) shows a check mark. A card
 * with a description is a block; one without is a single line, so a set of
 * short options stays compact.
 */
export function ChoiceCard({ title, description, chart, pressed, chosen = false, quiet = false, beat, className, ...rest }: ChoiceCardProps) {
  const id = useId();
  const described = description || chart;
  const marked = !!pressed || chosen;
  const describedBy = [described && `${id}-d`, chosen && `${id}-c`].filter(Boolean).join(" ");
  return (
    <Button
      type="button"
      variant={marked ? "secondary" : "outline"}
      aria-pressed={pressed}
      aria-labelledby={`${id}-t`}
      aria-describedby={describedBy || undefined}
      className={cn(
        "h-auto min-w-0 flex-col items-stretch justify-start gap-1.5 whitespace-normal text-left",
        described ? "p-3" : "px-3 py-1.5",
        className,
      )}
      {...rest}
    >
      <span className="flex items-start gap-2">
        <span id={`${id}-t`} className={cn("min-w-0 flex-1 break-words", quiet ? "type-small" : "type-body")}>
          {title}
        </span>
        {beat ? <BeatMark phase={beat} /> : marked && <Check className="size-4 shrink-0" aria-hidden />}
      </span>
      {chosen && (
        <span id={`${id}-c`} className="sr-only">
          {YOUR_ANSWER}
        </span>
      )}
      {described && (
        <span id={`${id}-d`} className="flex flex-col gap-2">
          {description && <span className="line-clamp-4 whitespace-pre-wrap break-words type-small text-fg-muted">{description}</span>}
          {chart && <Chart bars={chart} />}
        </span>
      )}
    </Button>
  );
}

/** The quiet cards under the options ("Either works", "Not sure") and, for a multi-select item, Done. */
function QuietRow({ children, done }: { children: ReactNode; done?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      {children}
      {done && (
        <>
          <span className="flex-1" />
          {done}
        </>
      )}
    </div>
  );
}

type BodyProps = {
  topic: string;
  initial: ItemAnswer;
  /** Saving, or a kept answer is shown: nothing can be tapped. */
  disabled: boolean;
  /** The dialog's write of an answer of this item: its card says so. */
  beat: ItemBeat;
  onAnswer: (a: SurveyAnswer) => void;
  onNotSure: () => void;
};

/** The beat for the card whose answer is `a`, or none. */
function beatOf(beat: ItemBeat, a: SurveyAnswer | null): BeatPhase | undefined {
  return beat && a != null && beat.answer === a ? beat.phase : undefined;
}

function NotSureCard({ initial, disabled, beat, onNotSure }: Pick<BodyProps, "initial" | "disabled" | "beat" | "onNotSure">) {
  return (
    <ChoiceCard quiet title={NOT_SURE_LABEL} chosen={initial === NOT_SURE} disabled={disabled} beat={beatOf(beat, NOT_SURE)} onClick={onNotSure} />
  );
}

function SliderBody({ step, topic, initial, disabled, beat, onAnswer, onNotSure }: BodyProps & { step: SliderStep }) {
  const start = answerParts(initial === NOT_SURE ? null : (initial as SliderAnswer | null));
  const [pick, setPick] = useState<"low" | "high" | null>(start.pick === "low" || start.pick === "high" ? start.pick : null);
  const [sent, setSent] = useState<{ pick: string | null; strength: Strength | null }>(start);
  const howId = useId();
  const how = useRef<HTMLDivElement>(null);
  const tapped = useRef(false);
  const order: ("low" | "high")[] = step.side === "high_left" ? ["high", "low"] : ["low", "high"];
  // After a side is tapped, the second question takes the focus AS A GROUP, not
  // its first card: a double Enter on the side then activates nothing (B1), and
  // one Tab reaches "Clearly".
  useEffect(() => {
    if (pick && tapped.current) how.current?.focus();
  }, [pick]);
  const answer = (token: SliderAnswer | null) => {
    if (!token) return;
    setSent(answerParts(token));
    onAnswer(token);
  };
  return (
    <div className="flex flex-col gap-3">
      <div role="group" aria-label={topic} className="grid gap-2 @md:grid-cols-2">
        {order.map((p) => (
          <ChoiceCard
            key={p}
            title={step.poles[p].label}
            description={step.poles[p].sample}
            chart={step.poles[p].chart}
            pressed={pick === p}
            disabled={disabled}
            onClick={() => {
              tapped.current = true;
              setPick(p);
            }}
          />
        ))}
      </div>
      {pick && (
        // A focus target only (tabIndex -1): the engine's ring is for the cards, a programmatic target gets none.
        <div ref={how} tabIndex={-1} role="group" aria-labelledby={howId} className="flex flex-col gap-1.5 outline-none">
          <span id={howId} className="type-small text-fg-muted">
            {HOW_MUCH}
          </span>
          <div className="flex flex-wrap gap-2">
            {(["clearly", "a_bit"] as const).map((s) => (
              <ChoiceCard
                key={s}
                title={STRENGTH_LABEL[s]}
                chosen={sent.pick === pick && sent.strength === s}
                disabled={disabled}
                beat={beatOf(beat, sliderAnswer(pick, s))}
                onClick={() => answer(sliderAnswer(pick, s))}
              />
            ))}
          </div>
        </div>
      )}
      <QuietRow>
        <ChoiceCard
          quiet
          title={EITHER_LABEL}
          chosen={sent.pick === "either"}
          disabled={disabled}
          beat={beatOf(beat, "either")}
          onClick={() => {
            setPick(null);
            answer("either");
          }}
        />
        <NotSureCard initial={initial} disabled={disabled} beat={beat} onNotSure={onNotSure} />
      </QuietRow>
    </div>
  );
}

function SingleBody({ step, topic, initial, disabled, beat, onAnswer, onNotSure }: BodyProps & { step: PracticalStep }) {
  const [value, setValue] = useState<string | null>(typeof initial === "string" && initial !== NOT_SURE ? initial : null);
  return (
    <div className="flex flex-col gap-3">
      <div role="group" aria-label={topic} className="grid grid-cols-2 gap-2">
        {step.options.map((o) => (
          <ChoiceCard
            key={o.value}
            title={o.label}
            chosen={value === o.value}
            disabled={disabled}
            beat={beatOf(beat, o.value as SurveyAnswer)}
            onClick={() => {
              setValue(o.value);
              onAnswer(o.value as SurveyAnswer);
            }}
          />
        ))}
      </div>
      <QuietRow>
        <NotSureCard initial={initial} disabled={disabled} beat={beat} onNotSure={onNotSure} />
      </QuietRow>
    </div>
  );
}

function Languages({
  step,
  topic,
  initial,
  disabled,
  onChange,
}: {
  step: PracticalStep;
  topic: string;
  initial: LanguageEntry[] | null;
  disabled: boolean;
  onChange: (v: LanguageEntry[] | null) => void;
}) {
  const [rows, setRows] = useState<LanguageEntry[]>(initial ?? []);
  const [other, setOther] = useState("");
  const [otherBad, setOtherBad] = useState(false);
  const max = step.max ?? 6;
  const pattern = step.lang_pattern ? new RegExp(step.lang_pattern) : null;
  const comfortDefault = step.options[0]?.value as LanguageEntry["comfort"];
  const commit = (next: LanguageEntry[]) => {
    setRows(next);
    onChange(next.length ? next : null);
  };
  const has = (tag: string) => rows.some((r) => r.lang.toLowerCase() === tag.toLowerCase());
  const toggle = (tag: string) =>
    commit(has(tag) ? rows.filter((r) => r.lang.toLowerCase() !== tag.toLowerCase()) : rows.length < max ? [...rows, { lang: tag, comfort: comfortDefault }] : rows);
  const add = () => {
    const tag = other.trim();
    if (!tag || (pattern && !pattern.test(tag)) || rows.length >= max) {
      setOtherBad(true);
      return;
    }
    setOtherBad(false);
    setOther("");
    if (!has(tag)) commit([...rows, { lang: tag, comfort: comfortDefault }]);
  };
  return (
    <div className="flex flex-col gap-3">
      <div role="group" aria-label={topic} className="flex flex-wrap gap-2">
        {(step.choices ?? []).map((tag) => (
          <ChoiceCard key={tag} title={langName(tag)} pressed={has(tag)} disabled={disabled} onClick={() => toggle(tag)} />
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Input
          className="w-field-xs"
          aria-label="Another language (tag, e.g. nl)"
          aria-invalid={otherBad || undefined}
          placeholder="Another, e.g. nl"
          value={other}
          disabled={disabled}
          onChange={(e) => setOther(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && add()}
        />
        <Button size="sm" variant="ghost" disabled={disabled} onClick={add}>
          <Plus />
          Add
        </Button>
      </div>
      {otherBad && (
        <p className="flex items-center gap-1.5 type-small text-fg">
          <CircleAlert className="size-4 shrink-0" aria-hidden />A language tag such as “nl” or “pt-BR”, at most {max} languages.
        </p>
      )}
      {rows.length > 0 && (
        <div className="flex flex-col gap-1.5">
          <span className="type-small text-fg-muted">{LANGUAGES_RANKED}</span>
          <ol className="flex flex-col gap-2" aria-label={LANGUAGES_RANKED}>
            {rows.map((r, i) => (
              <li key={r.lang} className="flex flex-wrap items-center gap-2">
                <span className="w-28 shrink-0 type-body text-fg">
                  {i + 1}. {langName(r.lang)}
                </span>
                <span role="group" aria-label={`How easy ${langName(r.lang)} is`} className="flex flex-wrap gap-1.5">
                  {step.options.map((o) => (
                    <ChoiceCard
                      key={o.value}
                      quiet
                      title={o.label}
                      pressed={r.comfort === o.value}
                      disabled={disabled}
                      onClick={() => commit(rows.map((x, j) => (j === i ? { ...x, comfort: o.value as LanguageEntry["comfort"] } : x)))}
                    />
                  ))}
                </span>
                {i > 0 && (
                  <Button
                    size="icon-xs"
                    variant="ghost"
                    aria-label={`Move ${langName(r.lang)} up`}
                    disabled={disabled}
                    onClick={() => commit(rows.map((x, j) => (j === i - 1 ? rows[i]! : j === i ? rows[i - 1]! : x)))}
                  >
                    <ArrowUp />
                  </Button>
                )}
                <Button size="icon-xs" variant="ghost" aria-label={`Remove ${langName(r.lang)}`} disabled={disabled} onClick={() => toggle(r.lang)}>
                  <X />
                </Button>
              </li>
            ))}
          </ol>
        </div>
      )}
    </div>
  );
}

function Address({
  step,
  topic,
  languages,
  initial,
  disabled,
  onChange,
}: {
  step: PracticalStep;
  topic: string;
  languages: readonly string[];
  initial: Record<string, string> | null;
  disabled: boolean;
  onChange: (v: Record<string, string> | null) => void;
}) {
  const [value, setValue] = useState<Record<string, string>>(initial ?? {});
  // The step's own language list (lead ruling: render what the step gives);
  // the languages answered in this session come first, under their own tag.
  const words = step.address_words ?? {};
  const rows = addressLanguages([...languages, ...Object.keys(words)], words);
  return (
    <div role="group" aria-label={topic} className="flex flex-col gap-2">
      {rows.map((row) => (
        <div key={row.tag} role="group" aria-label={`Address form in ${langName(row.tag)}`} className="flex flex-wrap items-center gap-2">
          <span className="w-28 shrink-0 type-body text-fg">{langName(row.tag)}</span>
          {step.options.map((o) => (
            <ChoiceCard
              key={o.value}
              quiet
              title={row.words[o.value] ? `${row.words[o.value]} (${o.label})` : o.label}
              pressed={value[row.tag] === o.value}
              disabled={disabled}
              onClick={() => {
                const next = { ...value, [row.tag]: o.value };
                setValue(next);
                onChange(next);
              }}
            />
          ))}
        </div>
      ))}
    </div>
  );
}

function Formats({
  step,
  initial,
  disabled,
  onChange,
}: {
  step: PracticalStep;
  initial: { preferred: Format[]; never: Format[] } | null;
  disabled: boolean;
  onChange: (v: { preferred: Format[]; never: Format[] } | null) => void;
}) {
  const answers = step.answers ?? ["preferred", "fine", "never"];
  const neutral = answers.find((a) => a !== "preferred" && a !== "never") ?? "fine";
  const groups = (["preferred", "never"] as const).filter((g) => answers.includes(g));
  const [order, setOrder] = useState<Format[]>(initial?.preferred ?? []);
  const [never, setNever] = useState<Format[]>(initial?.never ?? []);
  const id = useId();
  const answerOf = (c: Format) => (order.includes(c) ? "preferred" : never.includes(c) ? "never" : neutral);
  const set = (c: Format, a: string) => {
    const nextOrder = order.filter((x) => x !== c);
    const nextNever = never.filter((x) => x !== c);
    if (a === "preferred") nextOrder.push(c);
    if (a === "never") nextNever.push(c);
    setOrder(nextOrder);
    setNever(nextNever);
    onChange(formatsAnswer(nextOrder, nextNever));
  };
  return (
    <div className="flex flex-col gap-3">
      {groups.map((g) => (
        <div key={g} role="group" aria-labelledby={`${id}-${g}`} className="flex flex-col gap-1.5">
          <span id={`${id}-${g}`} className="type-small text-fg-muted">
            {FORMAT_GROUP_LABEL[g]}
          </span>
          <div className="flex flex-wrap gap-2">
            {step.options.map((o) => {
              const c = o.value as Format;
              const on = answerOf(c) === g;
              return <ChoiceCard key={o.value} title={o.label} pressed={on} disabled={disabled} onClick={() => set(c, on ? neutral : g)} />;
            })}
          </div>
        </div>
      ))}
    </div>
  );
}

/** A multi-select item: toggle cards, then one Done that sends what is chosen. */
function MultiBody({
  step,
  topic,
  initial,
  knownLanguages,
  disabled,
  beat,
  onAnswer,
  onNotSure,
}: BodyProps & { step: PracticalStep; knownLanguages: readonly string[] }) {
  const earlier = initial === NOT_SURE ? null : initial;
  const [draft, setDraft] = useState<ItemAnswer>(earlier);
  // Done sent every answer but "Not sure": the beat is on Done.
  const doneBeat = beat && beat.answer !== NOT_SURE ? beat.phase : undefined;
  const done = (
    <Button size="sm" disabled={disabled || draft == null} onClick={() => draft != null && onAnswer(draft)}>
      {DONE_LABEL}
      {doneBeat && <BeatMark phase={doneBeat} />}
    </Button>
  );
  let body: ReactNode;
  if (step.kind === "language") {
    body = (
      <Languages
        step={step}
        topic={topic}
        initial={Array.isArray(earlier) ? (earlier as LanguageEntry[]) : null}
        disabled={disabled}
        onChange={setDraft}
      />
    );
  } else if (step.kind === "address_form") {
    body = (
      <Address
        step={step}
        topic={topic}
        languages={knownLanguages}
        initial={earlier && typeof earlier === "object" && !Array.isArray(earlier) ? (earlier as Record<string, string>) : null}
        disabled={disabled}
        onChange={(v) => setDraft(v as ItemAnswer)}
      />
    );
  } else {
    body = (
      <Formats
        step={step}
        initial={earlier && typeof earlier === "object" && "preferred" in earlier ? (earlier as { preferred: Format[]; never: Format[] }) : null}
        disabled={disabled}
        onChange={setDraft}
      />
    );
  }
  return (
    <div className="flex flex-col gap-3">
      {body}
      <QuietRow done={done}>
        <NotSureCard initial={initial} disabled={disabled} beat={beat} onNotSure={onNotSure} />
      </QuietRow>
    </div>
  );
}

/** The kinds that are several taps and one Done; every other kind answers on its tap. */
const MULTI_KINDS = new Set(["language", "address_form", "formats"]);

/** The answer the item sends, or null while it is incomplete. */
export type ItemAnswer = SurveyAnswer | null;

export function SurveyItemBody({
  item,
  topic,
  initial,
  knownLanguages,
  disabled = false,
  beat = null,
  onAnswer,
  onNotSure,
}: {
  item: Item;
  /**
   * What the item is about, in the registry's words ("Start with", "Length"):
   * the options' group name. The self-form's own question asks the PERSON
   * ("Which do you want first?"), and asked of the owner that wording invites
   * answering for oneself (projection, r3 M12), so it is never shown.
   */
  topic: string;
  /** The answer already sent (Back): its card is marked. */
  initial: ItemAnswer;
  /** The person's languages, for the address-form item. */
  knownLanguages: readonly string[];
  disabled?: boolean;
  /** The dialog's write of an answer of this item (saving, then the Saved beat): its card says so. */
  beat?: ItemBeat;
  /** A card (or Done) answered: the dialog sends it. */
  onAnswer: (a: SurveyAnswer) => void;
  /** "Not sure": writes nothing. */
  onNotSure: () => void;
}): ReactNode {
  const step = item.step;
  const common = { topic, initial, disabled, beat, onAnswer, onNotSure };
  if (isSliderStep(step)) return <SliderBody step={step} {...common} />;
  if (MULTI_KINDS.has(step.kind)) return <MultiBody step={step} knownLanguages={knownLanguages} {...common} />;
  return <SingleBody step={step} {...common} />;
}
