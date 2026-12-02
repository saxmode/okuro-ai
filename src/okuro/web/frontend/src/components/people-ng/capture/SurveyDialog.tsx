/**
 * SURVEY ABOUT A PERSON — the owner answers the self-form's items about a
 * contact (contract r2 §3 K-P1, r3 §3.1, frozen shapes §5.4). Server-driven:
 * the session keeps its state, so closing the dialog keeps the answers and the
 * next open resumes where it stopped.
 *
 *   Start    resume an open session, or pick how answers are saved ("My
 *            impression" · "I've seen it" — never "They told me", R3-D10) and
 *            whether the 7 extra items are asked
 *   Item     owner UX rule 9443a492 — STATUS (progress, the topic, what is
 *            known now), OPTIONS (cards: one tap answers; a multi-select item
 *            toggles, then Done; "Not sure" is a quiet card), DESCRIPTION
 *            (smaller: the episode stem, who said it, the per-item source,
 *            how answers are used, Back). A stronger stored value is SHOWN
 *            next to the answer, never retried on its own (R3-D8); a value
 *            the owner set offers "Replace yours" (ConflictNote, shared with
 *            the import's To confirm — owner decision ed15516e)
 *   Done     what was saved; the survey todo closes on the server
 *
 * INTERVIEW MODE (plan c5cd5218 §5) is the same dialog on the same engine: the
 * header's "Interview about <name>" creates the session at once, so "nothing
 * to ask" is said by the action and no empty dialog opens (U4). An interview
 * with no answer yet then asks ONCE how its answers are saved (InterviewStart,
 * polish item 3: status, two cards, the rest smaller; the choice is the
 * session's own, so a resume keeps it). Its items are the empty keys and the owner's old answers; an old
 * answer is a RE-CHECK item (RecheckItem: Still true · Changed · Not sure),
 * and "Changed" turns it into the ordinary item, with the same Replace flow.
 * One open session per person across both modes: a resume reads the mode
 * from the session (E2).
 *
 * THE N1 LINE (owner ruling 7a1913fd) is on every item and on the done screen,
 * from the session's `held_out`. Every answer is written when it is given.
 *
 * THE SAVED BEAT (delta review 521aa815 B1, m1). One tap answers, so the next
 * item must not appear under the pointer inside a double tap: from the tap on,
 * the item is disabled ("Saving…" on the tapped card), and after the server's
 * OK it stays SAVED_MS with "Saved" on that card before the next one mounts. A
 * second tap or Enter lands on the disabled item. A kept (outranked) answer
 * does not advance, so it has no beat. The same hold covers every surface
 * shown with no write — options swapped in place ("Changed", or a Still true
 * that met a changed value), Next after a kept note, Back, the first item
 * after the interview's start card: its controls (the end screen's Finish
 * too) arm SAVED_MS after they appear.
 *
 * OWNER LEVEL. The survey sits under B3's OwnerGate: a lock (or an expired
 * session) UNMOUNTS it, so an unsent selection is lost — privacy over
 * convenience (lead ruling 8d2974a9 (2)). Every answer already sent is kept
 * by the server, and the next open resumes after it.
 */

import { useEffect, useId, useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ArrowRight, Check } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Progress } from "@/components/ui/progress";
import { Segmented } from "@/components/ui/segmented";
import { Switch } from "@/components/ui/switch";
import { toast } from "@/components/ui/toast";
import {
  NOTHING_TO_ASK,
  NOT_SURE,
  SURVEY_SOURCES,
  VALUE_CHANGED,
  captureApi,
  isSliderStep,
  type CaptureConflictCode,
  type FinishResult,
  type Outranked,
  type SliderAnswer,
  type SurveyAnswer,
  type SurveyItem,
  type SurveyMode,
  type SurveySession,
  type SurveySource,
} from "@/lib/people-ng-capture-api";
import { errorDetail, ownerErrorCode, type Origin } from "@/lib/people-ng-owner-api";
import type { LanguageEntry, PracticalValues, ProfileMeta } from "@/lib/profile-v2-api";
import { OwnerGate } from "../owner/OwnerLock";
import { refusedForLock } from "../owner/session";
import { ArmButton, ErrorBox, Loading, errorText, useInvalidateNg } from "../parts";
import { valueProvenance, type Provenance } from "../person/badges";
import { listDate } from "../person/dates";
import { practicalWords, valueWords } from "../person/profile-words";
import { useProfileMeta } from "../profile/queries";
import { keyLabel } from "../profile/selfform-words";
import { captureKeys, fetchOwnerOnce, useCaptureMutation, useOpenSurveys } from "./queries";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { ConflictNote } from "./ConflictNote";
import { RecheckItem, RecheckSaid } from "./RecheckItem";
import { ChoiceCard, SurveyItemBody, type BeatPhase, type ItemAnswer } from "./SurveyItem";
import {
  BACK_LABEL,
  ITEM_HINT,
  NOT_SURE_LABEL,
  NO_ANSWER_YET,
  RECHECK_QUESTION,
  REPLACE_YOURS,
  SAVED_AS,
  SAVED_LABEL,
  SAVE_ANSWERS_AS,
  SAVING_LABEL,
  SOURCE_PER_ITEM,
  SURVEY_SOURCE_HINT,
  SURVEY_SOURCE_LABEL,
  VALUE_CHANGED_STATUS,
  VALUE_CHANGED_TEXT,
  MODE_WORD,
  answeredHereText,
  finishLine,
  modeTitle,
  nothingToAskText,
  progressText,
  questionsText,
  recheckStatus,
  surveyUseLine,
  todoLine,
  tokenValue,
} from "./words";

/**
 * A value (stored or answered) in the person page's words (B3
 * profile-words.ts): the registry's poles for a slider, the practical line
 * for a practical key. A survey formats answer carries no `required`.
 */
function answerWords(item: SurveyItem, value: unknown, meta: ProfileMeta | undefined): string {
  if (item.kind === "slider") {
    const n = typeof value === "string" ? tokenValue(value as SliderAnswer) : typeof value === "number" ? value : null;
    const slider = meta?.groups.flatMap((g) => g.sliders).find((s) => s.key === item.key);
    const poles = isSliderStep(item.step) ? item.step.poles : null;
    const words = slider ?? (poles ? { label: item.key, left: poles.low.label, right: poles.high.label } : null);
    return (words && valueWords(words, n)) || String(value);
  }
  const key = item.key as keyof PracticalValues;
  const typed =
    key === "formats" && value && typeof value === "object" ? { required: [], preferred: [], never: [], ...(value as object) } : value;
  return practicalWords(meta, key, typed as PracticalValues[typeof key]) || String(value);
}

/** What an item is about, in the registry's words: the slider's label, the practical key's name. */
function topicOf(item: SurveyItem, meta: ProfileMeta | undefined): string {
  return keyLabel(item.key, meta);
}

type Counts = { answered: number; total: number };

/**
 * How long a saved item stays, disabled and marked "Saved", before the next one
 * mounts (B1): longer than the gap of a double tap (about 300 ms), short enough
 * not to slow one tap per question.
 */
export const SAVED_MS = 400;

/**
 * THE ONE HOLD on the dialog's controls — every surface that appears under the
 * pointer goes through it, so a double action's second tap meets a disabled
 * control:
 *   saving · saved   a tap's write, from the tap to the next item: what was sent
 *                    (an answer, or the re-check's confirm) and where it goes
 *                    once SAVED_MS are over
 *   arming           a surface shown with no write — options swapped in place
 *                    (re-check "Changed", a Still true that met a changed
 *                    value), Next after a kept note, Back: its controls wait
 *                    SAVED_MS, set in the same event that shows it
 */
type Beat =
  | { key: string; phase: BeatPhase; sent: { answer: SurveyAnswer } | { confirm: true }; next?: SurveyItem | null }
  | { phase: "arming" };

/**
 * The disagreement shown, never retried on its own: the kept value, who holds
 * it, the owner's answer, and why it stayed (`code`). A value the owner set
 * (owner_value_exists) can be replaced by the owner's explicit click, which
 * sends the same answer again with `replace: true` (owner decision ed15516e).
 */
type KeptNote = {
  code: CaptureConflictCode | undefined;
  /** The server's origin of the stored value: words it "Yours" or "From your import" (92eeb79f). */
  origin: Origin;
  theirs: string;
  yours: string;
  provenance: Provenance;
  at: string | null;
  retry: { answer: SurveyAnswer; source: SurveySource | null };
};

function StartStep({
  personId,
  personName,
  onSession,
}: {
  personId: string;
  personName: string;
  onSession: (s: SurveySession) => void;
}) {
  const q = useOpenSurveys(personId);
  const queryClient = useQueryClient();
  const [source, setSource] = useState<SurveySource>("your_view");
  const [more, setMore] = useState(false);
  const open = q.data?.sessions.find((s) => s.status === "open") ?? null;

  const fail = (what: string) => (e: unknown) => {
    if (refusedForLock(e, what)) return;
    toast.error(`${what} — ${errorText(e)}`);
  };

  const create = useCaptureMutation("survey-create", {
    mutationFn: () => captureApi.surveyCreate(personId, { source_default: source, include_optional: more }),
    onSuccess: onSession,
    onError: async (e) => {
      // Another tab opened one meanwhile: resume it rather than refuse.
      const sid = ownerErrorCode(e) === "session_open" ? errorDetail(e).session_id : null;
      if (typeof sid === "string") {
        try {
          onSession(await fetchOwnerOnce(queryClient, captureKeys.survey(sid), () => captureApi.surveyGet(sid)));
          return;
        } catch (inner) {
          fail("Survey not started")(inner);
          return;
        }
      }
      fail("Survey not started")(e);
    },
  });
  const cancel = useCaptureMutation("survey-cancel", {
    mutationFn: (sid: string) => captureApi.surveyCancel(sid),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: captureKeys.surveyOpen(personId) }),
    onError: fail("Not discarded"),
  });

  if (q.isLoading) return <Loading label="Looking for an unfinished survey…" />;
  if (q.isError) return <ErrorBox what="the surveys" error={q.error} onRetry={() => q.refetch()} />;

  if (open) {
    return (
      <div className="flex flex-col gap-3" data-testid="survey-resume">
        <p className="text-sm text-fg">
          An unfinished {MODE_WORD[open.mode].toLowerCase()} about {personName}:{" "}
          {progressText(open.answered, open.items_total)}, started{" "}
          {listDate(open.created_at)}.
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" onClick={() => onSession(open)}>
            Resume
          </Button>
          <ArmButton
            label="Discard and start over"
            armedLabel="Discard it — answers already saved stay. Click again"
            pending={cancel.isPending}
            onConfirm={() => cancel.mutate(open.session_id)}
            resetKey={open.session_id}
          />
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-4" data-testid="survey-start">
      <p className="text-sm text-fg">
        About 3 minutes. Most questions show two short messages to {personName}; pick the one closer to what feels
        right to them. “{NOT_SURE_LABEL}” saves nothing.
      </p>
      <div className="flex flex-col gap-1">
        <span className="text-2xs font-medium text-fg-muted" id="survey-source-label">
          {SAVE_ANSWERS_AS}
        </span>
        <Segmented
          options={SURVEY_SOURCES.map((s) => ({ value: s, label: SURVEY_SOURCE_LABEL[s] }))}
          value={source}
          onChange={setSource}
          ariaLabelledBy="survey-source-label"
        />
        <span className="text-2xs text-fg-muted">{SOURCE_PER_ITEM}</span>
      </div>
      <label className="flex items-center gap-2 text-xs text-fg">
        <Switch checked={more} onCheckedChange={setMore} aria-label="Also ask the 7 detailed questions" />
        Also ask the 7 detailed questions (about 3 minutes more)
      </label>
      <div>
        <Button size="sm" disabled={create.isPending} onClick={() => create.mutate()}>
          {create.isPending ? "Starting…" : "Start"}
        </Button>
      </div>
    </div>
  );
}

/**
 * THE INTERVIEW'S START STEP (polish item 3) — how its answers are saved,
 * asked once, laid out by the owner UX rule 9443a492: STATUS (how many
 * questions, the question), OPTIONS (two one-tap cards: plain buttons, m2),
 * DESCRIPTION (smaller: the per-item change, how answers are used). The tapped
 * card says "Saving…" while the session takes a changed source.
 */
function InterviewStart({
  session,
  saving,
  disabled,
  onPick,
}: {
  session: SurveySession;
  /** The source being written to the session, or null. */
  saving: SurveySource | null;
  disabled: boolean;
  onPick: (source: SurveySource) => void;
}) {
  const questionId = useId();
  return (
    <div className="flex flex-col gap-5" data-testid="interview-start">
      {/* 1 · STATUS — how many questions, then the one asked here. */}
      <div className="flex flex-col gap-1" data-testid="interview-start-status">
        <span className="type-small text-fg-muted">{questionsText(session.items_total)}</span>
        <h3 id={questionId} className="type-lead text-fg">
          {SAVE_ANSWERS_AS}
        </h3>
        <p className="sr-only" aria-live="polite">
          {saving ? SAVING_LABEL : ""}
        </p>
      </div>

      {/* 2 · OPTIONS — one tap chooses and starts. */}
      <div className="@container">
        <div role="group" aria-labelledby={questionId} className="grid gap-2 @md:grid-cols-2">
          {SURVEY_SOURCES.map((s) => (
            <ChoiceCard
              key={s}
              title={SURVEY_SOURCE_LABEL[s]}
              description={SURVEY_SOURCE_HINT[s]}
              disabled={disabled}
              beat={saving === s ? "saving" : undefined}
              onClick={() => onPick(s)}
            />
          ))}
        </div>
      </div>

      {/* 3 · DESCRIPTION — smaller and quieter. */}
      <div className="flex flex-col gap-2 type-small text-fg-muted" data-testid="survey-description">
        <p>{SOURCE_PER_ITEM}</p>
        <p data-testid="survey-use-line">{surveyUseLine(session)}</p>
      </div>
    </div>
  );
}

/**
 * What is known now about the item's topic — the STATUS line under the topic
 * (owner UX rule 9443a492), from what the client holds; null when it holds
 * nothing it can say truly (a survey item carries no stored value).
 */
function statusLine(
  session: SurveySession,
  item: SurveyItem,
  initial: ItemAnswer,
  kept: boolean,
  recheckText: string,
  forceChange: boolean,
): { text: string; known: boolean } | null {
  if (forceChange) return { text: VALUE_CHANGED_STATUS, known: false };
  const answered = initial != null && initial !== NOT_SURE;
  // An answer written in this session is newer than any snapshot.
  if (answered && !kept) return { text: answeredHereText(session.mode), known: true };
  // Kept (outranked): the stored value still stands — the re-check's, or one the item never carried.
  if (item.recheck) return { text: recheckStatus(recheckText, item.recheck), known: true };
  if (kept) return null;
  // An interview asks only empty keys besides its re-checks (plan E9: a cleared re-check is a gap too).
  return session.mode === "interview" ? { text: NO_ANSWER_YET, known: false } : null;
}

function ItemStep({
  session,
  item,
  topic,
  counts,
  initial,
  canBack,
  note,
  kept,
  knownLanguages,
  pending,
  beat,
  onBack,
  onSwap,
  onAnswer,
  onContinue,
  onReplace,
  onConfirm,
  recheckText,
  forceChange,
}: {
  session: SurveySession;
  item: SurveyItem;
  topic: string;
  counts: Counts;
  /** The answer already sent (Back): its card is marked. */
  initial: ItemAnswer;
  canBack: boolean;
  /** The answer sent for this item was kept out (outranked): the stored value stands. */
  kept: boolean;
  /** A stronger stored value was kept for this item: shown, then Next. */
  note: KeptNote | null;
  knownLanguages: readonly string[];
  /** Writing, or the Saved beat: nothing can be tapped. */
  pending: boolean;
  /** This item's write (saving, then saved): the tapped card and the live region say so. */
  beat: Extract<Beat, { sent: unknown }> | null;
  onBack: () => void;
  /** "Changed" swapped the options in place: the dialog holds the new cards for SAVED_MS. */
  onSwap: () => void;
  onAnswer: (answer: SurveyAnswer, source: SurveySource | null) => void;
  onContinue: () => void;
  /** "Replace yours": the kept answer again, with `replace: true`. */
  onReplace: () => void;
  /** Interview "Still true" on a re-check item (the server's confirm). */
  onConfirm: () => void;
  /** The stored value of a re-check item, in the page's words. */
  recheckText: string;
  /** A "Still true" met a value that changed since: show the ordinary item. */
  forceChange: boolean;
}) {
  // A re-check item shows Still true · Changed · Not sure until "Changed" (or
  // an earlier Changed answer, on Back) opens the ordinary item.
  const [changing, setChanging] = useState(false);
  const recheck = item.recheck && !changing && !forceChange && (initial == null || initial === NOT_SURE) ? item.recheck : null;
  const [source, setSource] = useState<SurveySource>(item.source_default ?? session.source_default);
  const sourceId = `survey-item-source-${item.key}`;
  const sendSource = source === session.source_default ? null : source;
  const pct = counts.total > 0 ? Math.round((100 * counts.answered) / counts.total) : 0;
  const status = statusLine(session, item, initial, kept, recheckText, forceChange);
  const hint = recheck ? null : ITEM_HINT[item.step.kind];
  // CO-PRESENCE: the item's Replace (review n2) — one registration around the note, its button a member.
  const { ref: coReplaceRef } = useCopresenceTarget("ui:people.survey-replace-yours", REPLACE_YOURS);
  // The beat on the card that was tapped: an answer's card, or the re-check's Still true / Not sure.
  const answerBeat = beat && "answer" in beat.sent ? { answer: beat.sent.answer, phase: beat.phase } : null;
  const recheckBeat = beat
    ? "confirm" in beat.sent
      ? { card: "still_true" as const, phase: beat.phase }
      : beat.sent.answer === NOT_SURE
        ? { card: "not_sure" as const, phase: beat.phase }
        : null
    : null;

  return (
    <div className="flex flex-col gap-5" data-testid={`survey-item-${item.key}`}>
      {/* 1 · STATUS — progress (small), the topic, and what is known now. */}
      <div className="flex flex-col gap-1" data-testid="survey-status">
        <div className="flex items-center gap-3">
          <span className="whitespace-nowrap type-small text-fg-muted">{progressText(counts.answered, counts.total)}</span>
          <Progress value={pct} className="h-1 max-w-32" aria-label="Survey progress" />
        </div>
        <h3 className="type-lead text-fg">{topic}</h3>
        {status && (
          <p className={status.known ? "type-body text-fg" : "type-body text-fg-muted"} data-testid="survey-status-line">
            {status.text}
          </p>
        )}
        {/* The beat aloud (the card shows it): one polite region, there before it speaks. */}
        <p className="sr-only" aria-live="polite" data-testid="survey-beat">
          {beat ? (beat.phase === "saved" ? SAVED_LABEL : SAVING_LABEL) : ""}
        </p>
      </div>

      {/* 2 · OPTIONS — cards; one tap answers (a multi-select item: toggles, then Done). */}
      <div className="@container">
        {recheck ? (
          <RecheckItem
            itemKey={item.key}
            topic={topic}
            pending={pending}
            beat={recheckBeat}
            onStillTrue={onConfirm}
            onChanged={() => {
              // The ordinary cards take this slot at once: held in the same click (B1).
              setChanging(true);
              onSwap();
            }}
            onNotSure={() => onAnswer(NOT_SURE, null)}
          />
        ) : (
          <SurveyItemBody
            item={item}
            topic={topic}
            initial={initial}
            knownLanguages={knownLanguages}
            disabled={pending || !!note}
            beat={answerBeat}
            onAnswer={(a) => onAnswer(a, sendSource)}
            onNotSure={() => onAnswer(NOT_SURE, sendSource)}
          />
        )}
      </div>

      {note && (
        <div className="flex flex-col items-start gap-3">
          <div ref={coReplaceRef} data-okuro-members="button[data-okuro-member]" className="self-stretch">
            <ConflictNote
              testId="survey-outranked"
              code={note.code}
              tool={MODE_WORD[session.mode]}
              stored={note.theirs}
              incoming={note.yours}
              provenance={note.provenance}
              at={note.at}
              pending={pending}
              onReplace={onReplace}
              storedOrigin={note.origin}
              coGroup="ui:people.survey-replace-yours"
            />
          </div>
          <Button size="sm" onClick={onContinue}>
            Next
            <ArrowRight />
          </Button>
        </div>
      )}

      {/* 3 · DESCRIPTION — smaller and quieter: the question's wording, who said
          what, how answers are saved and used, Back. The step's own question
          and hint are NOT shown: they are written to the person ("You always
          get both", "Imagine … your own field"). */}
      <div className="flex flex-col gap-2 type-small text-fg-muted" data-testid="survey-description">
        <p>{recheck ? RECHECK_QUESTION : item.stem}</p>
        {hint && <p>{hint}</p>}
        {item.recheck && !forceChange && <RecheckSaid recheck={item.recheck} />}
        {!recheck && (
          <div role="group" aria-labelledby={sourceId} className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
            <span id={sourceId}>{SAVED_AS}</span>
            {SURVEY_SOURCES.map((s) => (
              <Button
                key={s}
                size="xs"
                variant={source === s ? "secondary" : "ghost"}
                aria-pressed={source === s}
                disabled={pending}
                onClick={() => setSource(s)}
              >
                {source === s && <Check aria-hidden />}
                {SURVEY_SOURCE_LABEL[s]}
              </Button>
            ))}
          </div>
        )}
        <p data-testid="survey-use-line">{surveyUseLine(session)}</p>
        {canBack && (
          <div>
            <Button size="xs" variant="link" className="px-0" disabled={pending} onClick={onBack}>
              <ArrowLeft />
              {BACK_LABEL}
            </Button>
          </div>
        )}
      </div>
    </div>
  );
}

function Survey({
  personId,
  personName,
  onClose,
  initialSession = null,
  onMode,
}: {
  personId: string;
  personName: string;
  onClose: () => void;
  /** Interview: the session the header's action created (or the open one it found) — no start step. */
  initialSession?: SurveySession | null;
  /** The shown session's mode, for the dialog's title. */
  onMode?: (mode: SurveyMode) => void;
}) {
  const invalidate = useInvalidateNg();
  const queryClient = useQueryClient();
  const metaQ = useProfileMeta();
  const [session, setSession] = useState<SurveySession | null>(null);
  const [history, setHistory] = useState<SurveyItem[]>([]);
  const [pos, setPos] = useState(0);
  const [counts, setCounts] = useState<Counts>({ answered: 0, total: 0 });
  const [answers, setAnswers] = useState<Record<string, SurveyAnswer>>({});
  const [notes, setNotes] = useState<Record<string, KeptNote>>({});
  /** After a kept (outranked) answer: where Next goes. */
  const [afterNote, setAfterNote] = useState<SurveyItem | null | undefined>(undefined);
  const [atEnd, setAtEnd] = useState(false);
  const [finished, setFinished] = useState<FinishResult | null>(null);
  const [loadingNext, setLoadingNext] = useState(false);
  const [nextError, setNextError] = useState<unknown>(null);
  /** Re-check items whose "Still true" met a changed value: asked as ordinary items now. */
  const [changed, setChanged] = useState<Record<string, true>>({});
  /** A tap's write, from the tap (set in the click itself, so the cards are disabled before any reply) to the next item. */
  const [beat, setBeat] = useState<Beat | null>(null);
  /** A surface shown with no write: called in the same event that shows it, so its controls are held from their first frame. */
  const arm = () => setBeat({ phase: "arming" });
  /** An interview with no answer yet: its start step asks how answers are saved before the first item. */
  const [asking, setAsking] = useState(false);

  const failSession = (what: string) => (e: unknown) => {
    if (refusedForLock(e, what)) return;
    if (ownerErrorCode(e) === "session_closed") {
      toast.error("This survey was closed elsewhere. Start a new one to go on.");
      setSession(null);
      setHistory([]);
      return;
    }
    toast.error(`${what} — ${errorText(e)}`);
  };

  const goTo = (next: SurveyItem | null) => {
    setAfterNote(undefined);
    if (!next) {
      setAtEnd(true);
      return;
    }
    setAtEnd(false);
    const at = history.findIndex((h) => h.key === next.key);
    if (at >= 0) {
      setPos(at);
    } else {
      setHistory((h) => [...h, next]);
      setPos(history.length);
    }
  };

  /** `armFirst`: the first item comes right after a tap (the start card), so it is held SAVED_MS from its first frame (B1). */
  const loadNext = async (s: SurveySession, armFirst = false) => {
    setLoadingNext(true);
    setNextError(null);
    try {
      const n = await fetchOwnerOnce(queryClient, captureKeys.surveyNext(s.session_id), () =>
        captureApi.surveyNext(s.session_id),
      );
      setCounts({ answered: n.answered, total: n.items_total });
      if (n.item) {
        setHistory([n.item]);
        setPos(0);
        setAtEnd(false);
        if (armFirst) arm();
      } else {
        setAtEnd(true);
      }
    } catch (e) {
      setNextError(e);
    } finally {
      setLoadingNext(false);
    }
  };

  const begin = (s: SurveySession) => {
    setSession(s);
    onMode?.(s.mode);
    setCounts({ answered: s.answered, total: s.items_total });
    // An interview asks its source once, before its first answer (a resume with answers goes on).
    if (s.mode === "interview" && s.answered === 0) {
      setAsking(true);
      return;
    }
    void loadNext(s);
  };

  /** Past the start step: the first item, held SAVED_MS from its first frame (it shows under the tapped card). */
  const afterStart = (s: SurveySession) => {
    setSession(s);
    setAsking(false);
    void loadNext(s, true);
  };

  const sourceSet = useCaptureMutation("interview-source", {
    mutationFn: (source: SurveySource) => captureApi.surveySetSource(session!.session_id, source),
    onSuccess: afterStart,
    onError: (e) => {
      if (ownerErrorCode(e) === "session_started") {
        // An answer was saved meanwhile (another tab): the session keeps its source; go on.
        toast.error(`Not changed — ${errorText(e)}`);
        afterStart(session!);
        return;
      }
      failSession("Interview not started")(e);
    },
  });

  const pickSource = (source: SurveySource) => {
    if (!session) return;
    if (source === session.source_default) afterStart(session);
    else sourceSet.mutate(source);
  };

  // The interview opens on its session: the action already created (or found) it.
  useEffect(() => {
    if (initialSession) begin(initialSession);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const current = history[pos] ?? null;
  const knownLanguages = useMemo(() => {
    const langs = answers.language;
    return Array.isArray(langs) ? (langs as LanguageEntry[]).map((l) => l.lang) : [];
  }, [answers]);

  const answer = useCaptureMutation("survey-answer", {
    mutationFn: (v: { item: SurveyItem; answer: SurveyAnswer; source: SurveySource | null; replace?: boolean }) =>
      // `replace` only from the conflict's own button (owner decision ed15516e).
      v.replace
        ? captureApi.surveyAnswer(session!.session_id, v.item.key, v.answer, v.source, true)
        : captureApi.surveyAnswer(session!.session_id, v.item.key, v.answer, v.source),
    onSuccess: (r, v) => {
      setAnswers((a) => ({ ...a, [v.item.key]: v.answer }));
      setCounts({ answered: r.answered, total: r.items_total });
      if (r.outcome === "outranked" && r.outranked) {
        setBeat(null);
        setNotes((n) => ({ ...n, [v.item.key]: keptNote(v.item, r.outranked!, v.answer, v.source) }));
        setAfterNote(r.next);
        return;
      }
      setNotes((n) => {
        const copy = { ...n };
        delete copy[v.item.key];
        return copy;
      });
      setBeat({ key: v.item.key, sent: { answer: v.answer }, phase: "saved", next: r.next });
    },
    onError: (e) => {
      setBeat(null);
      failSession("Answer not saved")(e);
    },
  });

  const confirm = useCaptureMutation("survey-confirm", {
    mutationFn: (item: SurveyItem) => captureApi.surveyConfirm(session!.session_id, item.key),
    onSuccess: (r, item) => {
      // "Still true" keeps the stored value: nothing of ours to show on Back.
      setAnswers((a) => {
        const copy = { ...a };
        delete copy[item.key];
        return copy;
      });
      setCounts({ answered: r.answered, total: r.items_total });
      setBeat({ key: item.key, sent: { confirm: true }, phase: "saved", next: r.next });
    },
    onError: (e, item) => {
      if (ownerErrorCode(e) === VALUE_CHANGED) {
        // The ordinary cards replace Still true under the pointer: held, in the same render as the swap.
        arm();
        toast.error(VALUE_CHANGED_TEXT);
        setChanged((c) => ({ ...c, [item.key]: true }));
        return;
      }
      setBeat(null);
      failSession("Not saved")(e);
    },
  });

  // The hold's one timer: SAVED_MS after the server's OK the next item mounts;
  // SAVED_MS after a swap the new cards arm. An unmount (a lock, a close)
  // clears it, and nothing advances.
  useEffect(() => {
    if (beat?.phase !== "saved" && beat?.phase !== "arming") return;
    const timer = window.setTimeout(() => {
      setBeat(null);
      if (beat.phase === "saved") goTo(beat.next ?? null);
    }, SAVED_MS);
    return () => window.clearTimeout(timer);
  }, [beat]); // eslint-disable-line react-hooks/exhaustive-deps

  /** The tap itself: the item is held from here (cards disabled, "Saving…") until the beat is over. */
  const hold = (item: SurveyItem, sent: Extract<Beat, { sent: unknown }>["sent"]) =>
    setBeat({ key: item.key, sent, phase: "saving" });

  const finish = useCaptureMutation("survey-finish", {
    mutationFn: () => captureApi.surveyFinish(session!.session_id),
    onSuccess: (r) => {
      setFinished(r);
      invalidate();
    },
    onError: failSession("Survey not finished"),
  });

  /** A stronger stored value, with WHO holds it from the page's one badge map (R3-D8). */
  function keptNote(item: SurveyItem, o: Outranked, mine: SurveyAnswer, source: SurveySource | null): KeptNote {
    const meta = metaQ.data;
    return {
      code: o.code,
      origin: o.existing_origin,
      theirs: answerWords(item, o.existing_value, meta),
      yours: answerWords(item, mine, meta),
      provenance: valueProvenance({ origin: o.existing_origin, source: o.existing_source }),
      at: o.existing_at,
      retry: { answer: mine, source },
    };
  }

  // Fresh writes show on the page behind the dialog when it closes.
  const close = () => {
    invalidate();
    onClose();
  };

  if (finished) {
    return (
      <div className="flex flex-col gap-3" data-testid="survey-done">
        <p className="type-body text-fg">{finishLine(finished)}</p>
        {todoLine(personName, finished.todo_closed, finished.session.mode) && (
          <p className="type-small text-fg-muted">{todoLine(personName, finished.todo_closed, finished.session.mode)}</p>
        )}
        <p className="type-small text-fg-muted" data-testid="survey-use-line">
          {surveyUseLine(finished.session)}
        </p>
        <DialogFooter>
          <Button size="sm" onClick={close}>
            Close
          </Button>
        </DialogFooter>
      </div>
    );
  }

  if (!session) {
    if (initialSession) return <Loading label="Loading the next question…" />;
    return <StartStep personId={personId} personName={personName} onSession={begin} />;
  }
  if (asking) {
    return (
      <InterviewStart
        session={session}
        saving={sourceSet.isPending ? (sourceSet.variables ?? null) : null}
        disabled={sourceSet.isPending}
        onPick={pickSource}
      />
    );
  }
  if (loadingNext) return <Loading label="Loading the next question…" />;
  if (nextError) return <ErrorBox what="the next question" error={nextError} onRetry={() => void loadNext(session)} />;

  if (atEnd || !current) {
    return (
      <div className="flex flex-col gap-3" data-testid="survey-end">
        <p className="type-body text-fg">
          All questions answered — {progressText(counts.answered, counts.total)}.
        </p>
        <p className="type-small text-fg-muted" data-testid="survey-use-line">
          {surveyUseLine(session)}
        </p>
        <DialogFooter>
          {history.length > 0 && (
            <Button
              size="sm"
              variant="ghost"
              disabled={beat !== null}
              onClick={() => {
                arm();
                setAtEnd(false);
                setPos(history.length - 1);
              }}
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              Back
            </Button>
          )}
          <Button size="sm" disabled={finish.isPending || beat !== null} onClick={() => finish.mutate()}>
            {finish.isPending ? "Finishing…" : "Finish"}
          </Button>
        </DialogFooter>
      </div>
    );
  }

  return (
    <ItemStep
      key={current.key}
      session={session}
      item={current}
      topic={topicOf(current, metaQ.data)}
      counts={counts}
      initial={(answers[current.key] as ItemAnswer) ?? null}
      canBack={pos > 0}
      note={afterNote !== undefined ? (notes[current.key] ?? null) : null}
      kept={!!notes[current.key]}
      knownLanguages={knownLanguages}
      pending={answer.isPending || confirm.isPending || beat !== null}
      beat={beat && beat.phase !== "arming" && beat.key === current.key ? beat : null}
      onSwap={arm}
      recheckText={current.recheck ? answerWords(current, current.recheck.value, metaQ.data) : ""}
      forceChange={!!changed[current.key]}
      onConfirm={() => {
        hold(current, { confirm: true });
        confirm.mutate(current);
      }}
      onBack={() => {
        arm();
        setAfterNote(undefined);
        setPos((p) => Math.max(0, p - 1));
      }}
      onAnswer={(a, source) => {
        hold(current, { answer: a });
        answer.mutate({ item: current, answer: a, source });
      }}
      onContinue={() => {
        arm();
        goTo(afterNote ?? null);
      }}
      onReplace={() => {
        const note = notes[current.key];
        if (!note) return;
        hold(current, { answer: note.retry.answer });
        answer.mutate({ item: current, answer: note.retry.answer, source: note.retry.source, replace: true });
      }}
    />
  );
}

/**
 * The interview's start, run by the action itself (plan U4): it creates the
 * interview session before any dialog shows. A session (new, or the open one
 * of either mode — E2) opens the dialog on it; "nothing to ask" is a toast
 * and no dialog; any other refusal is a toast too.
 */
function useInterviewStart(personId: string, personName: string, onOpenChange: (open: boolean) => void) {
  const queryClient = useQueryClient();
  const [launched, setLaunched] = useState<SurveySession | null>(null);
  const fail = (e: unknown) => {
    onOpenChange(false);
    if (refusedForLock(e, "Interview not started")) return;
    toast.error(`Interview not started — ${errorText(e)}`);
  };
  const start = useCaptureMutation("interview-create", {
    mutationFn: () => captureApi.surveyCreate(personId, { mode: "interview", source_default: "your_view" }),
    onSuccess: (s) => setLaunched(s),
    onError: async (e) => {
      const code = ownerErrorCode(e);
      if (code === NOTHING_TO_ASK) {
        onOpenChange(false);
        toast.info(nothingToAskText(personName));
        return;
      }
      const sid = code === "session_open" ? errorDetail(e).session_id : null;
      if (typeof sid === "string") {
        try {
          setLaunched(await fetchOwnerOnce(queryClient, captureKeys.survey(sid), () => captureApi.surveyGet(sid)));
          return;
        } catch (inner) {
          fail(inner);
          return;
        }
      }
      fail(e);
    },
  });
  return { launched, setLaunched, start };
}

/**
 * The survey dialog (B3 opens it from the header's ⋯ › "Survey about them" and
 * from `?capture=survey`; "Interview about them" and `?capture=interview` open
 * it with `mode="interview"`). Closing keeps the session; it resumes next time.
 */
export function SurveyDialog({
  open,
  onOpenChange,
  personId,
  personName,
  mode = "survey",
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  personId: string;
  personName: string;
  /** "interview": the action creates the session first (no start step, no empty dialog). */
  mode?: SurveyMode;
}) {
  // A new person or a reopen starts from the resume check, never mid-state.
  const [round, setRound] = useState(0);
  const [shownMode, setShownMode] = useState<SurveyMode>(mode);
  const wasOpen = useRef(open);
  const interview = useInterviewStart(personId, personName, onOpenChange);
  useEffect(() => {
    if (open && !wasOpen.current) {
      setRound((r) => r + 1);
      setShownMode(mode);
      interview.setLaunched(null);
      if (mode === "interview") interview.start.mutate();
    }
    wasOpen.current = open;
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps
  // The first open (mounted open, e.g. by the deep link) starts the interview too.
  useEffect(() => {
    if (open && mode === "interview") interview.start.mutate();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const waiting = mode === "interview" && !interview.launched;
  const title = modeTitle(shownMode, personName);
  return (
    <Dialog open={open && !waiting} onOpenChange={onOpenChange}>
      <DialogContent
        className="sm:max-w-2xl"
        data-testid="survey-dialog"
        // Focus the dialog itself, as the question deck and the plan-change
        // overlay do: a ring on the first card reads as "this is chosen"
        // (polish D1 — the start step's "My impression" looked preselected).
        onOpenAutoFocus={(e) => {
          e.preventDefault();
          (e.target as HTMLElement | null)?.focus?.();
        }}
      >
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>
            Your answers about how {personName} prefers messages. Each one is saved as you go.
          </DialogDescription>
        </DialogHeader>
        <OwnerGate what={`the ${MODE_WORD[shownMode].toLowerCase()} about ${personName}`}>
          <Survey
            key={`${personId}|${round}|${interview.launched?.session_id ?? ""}`}
            personId={personId}
            personName={personName}
            onClose={() => onOpenChange(false)}
            initialSession={mode === "interview" ? interview.launched : null}
            onMode={setShownMode}
          />
        </OwnerGate>
      </DialogContent>
    </Dialog>
  );
}
