import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { replanForGate } from "@/lib/replan";
import type { ReplanView } from "@/types/api";
import { useQueryClient } from "@tanstack/react-query";
import { Ban, Check, ChevronDown, ChevronLeft, ChevronRight, ChevronUp, MapPin, SkipForward } from "lucide-react";
import type { DecisionGateInfo } from "@/lib/api";
import { taskApi } from "@/lib/api";
import type { SnapshotSubtask, TaskSnapshot } from "@/types/api";
import { useGates } from "@/hooks/use-gates";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { BlockerCard } from "@/components/task/BlockerCard";
import { OwnerQuestionCard } from "@/components/task/owner-question-card";
import { QuestionDetails, QuestionDetailsOpen } from "@/components/task/question-details";
import { draftFor, dropDraft, QuestionDraftProvider } from "@/components/task/question-draft";
import {
  markPlanChangeShown,
  planChangeShown,
  PlanChangeOverlay,
  proposedChangeFor,
} from "@/components/task/plan-change-overlay";
import { OpenGate } from "@/components/task/process/process-gate";
import { gateState, type ProcessGate } from "@/lib/process";
import {
  collectQuestions,
  nextIndex,
  SHOW_QUESTION_EVENT,
  type Question,
  type QuestionKind,
} from "@/lib/question-deck";
import { parseApiDate, summaryLine } from "@/lib/format";
import { FrameOverlay } from "@/shell/components/PageTitle";
import { Dock, dockRow, type DockSelection } from "@/components/ui/dock";
import { DOCK_SURFACE, InSurface, useListSelection } from "@/components/ui/dock-surface";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { CardAnswers, DeckAnswers, type CardAnswer, type DeckAnswersHost } from "@/components/task/deck-answers";
import { indexProjection } from "@/lib/projection";
import type { Projection, ProjectionPart, ProjectionQuestion } from "@/types/projection";

/** The feed question a deck card is about (B6 snapshot.projection): a gate
 *  by its id, an engine blocker by "awaiting-{kind}" on the same step, an
 *  approval by the part it names. */
export function feedQuestionFor(
  q: Question,
  projection: Projection | undefined | null,
): ProjectionQuestion | undefined {
  const all = projection?.questions ?? [];
  if (q.source.type === "owner") return q.source.question;
  if (q.source.type === "gate") {
    const gid = q.source.gate.gate_id;
    return all.find((f) => f.id === gid);
  }
  if (q.source.type === "blocker") {
    const id = `awaiting-${q.source.blocker.kind}`;
    return all.find((f) => f.id === id && (q.step == null || f.step_id == null || f.step_id === q.step));
  }
  // An approval: the feed's approval question about THIS part.
  const sid = q.source.subtask.id;
  return all.find((f) => f.kind === "approval" && (f.part_ids ?? []).includes(sid));
}

/**
 * QUESTION DECK — every open question to the owner, ONE at a time, sliding
 * horizontally (owner decision 90083d8f). DOCKED AT THE BOTTOM (owner, after
 * the E2E run of task-20261004-185550): on the desktop it is the last block
 * of the pipeline column, so the pipeline's scroll area ends above it and is
 * never drawn over; on the phone it is a bottom sheet above the shell's foot
 * with a spacer of its own height at the end of the page, so the last nodes
 * scroll clear of it. Folds to one line ("1 of 1 · step 2 · decision gate
 * ▲") and opens by itself whenever a NEW question arrives.
 *
 * Moves: ←/→ buttons, the ←/→ keys while the deck has focus, a horizontal
 * swipe on touch. After an answer the deck shows the next open question.
 */
export function QuestionDeck({
  taskId,
  snapshot,
  onShowInProcess,
  hideKinds,
  phone = false,
}: {
  taskId: string;
  snapshot: TaskSnapshot | null | undefined;
  /** Opens the process view at a step / gate anchor. */
  onShowInProcess?: (anchor: string) => void;
  /** Kinds another surface on the page answers right now. */
  hideKinds?: QuestionKind[];
  /** Phone frame: a bottom sheet instead of the column's last block. */
  phone?: boolean;
}) {
  const { data } = useGates(taskId);
  const projection = snapshot?.projection;
  const deck = useMemo(() => {
    const d = collectQuestions(taskId, snapshot, data?.gates_enabled === false ? [] : data?.gates);
    return hideKinds?.length
      ? { ...d, questions: d.questions.filter((q) => !hideKinds.includes(q.kind)) }
      : d;
  }, [taskId, snapshot, data, hideKinds]);
  return (
    <QuestionDeckView
      taskId={taskId}
      questions={deck.questions}
      later={deck.later}
      onShowInProcess={onShowInProcess}
      phone={phone}
      replans={snapshot?.replans}
      projection={projection}
      defaultFolded
    />
  );
}

export function QuestionDeckView({
  taskId,
  questions,
  later,
  onShowInProcess,
  phone = false,
  replans,
  projection,
  defaultFolded = false,
}: {
  taskId: string;
  questions: Question[];
  later: number;
  onShowInProcess?: (anchor: string) => void;
  phone?: boolean;
  /** Re-plan primitive — the plan-change views, so a plan-change question
   *  shows its diff (snapshot.replans). */
  replans?: ReplanView[];
  /** B6 feed — the subject line and the card words come from here. */
  projection?: Projection | null;
  /** L-1 (owner 2026-10-10): the deck starts as ONE line "Needs you:
   *  {question} · Answer", opens on a click or when a question arrives while
   *  the page is open, and folds again after an answer. */
  defaultFolded?: boolean;
}) {
  // Answered here but not yet gone from the server's list: hidden at once,
  // so the deck advances in the same frame as the click.
  const [answered, setAnswered] = useState<ReadonlySet<string>>(new Set());
  const queryClient = useQueryClient();
  const visible = useMemo(
    () => questions.filter((q) => !answered.has(q.key)),
    [questions, answered],
  );
  const keys = useMemo(() => visible.map((q) => q.key), [visible]);

  const [index, setIndex] = useState(0);
  const [dir, setDir] = useState<"next" | "prev">("next");
  const [folded, setFolded] = useState(defaultFolded);
  const mountedAt = useRef(Date.now());
  const prevKeys = useRef<string[]>(keys);
  const indexRef = useRef(0);
  indexRef.current = index;
  // Until the owner moves or answers, the deck stays on the FIRST question —
  // sources load at different times (the gate list arrives after the
  // snapshot) and the first card must not drift to whatever loaded first.
  const touched = useRef(false);

  // Follow the list: keep the open card in place, or step to the next one.
  useEffect(() => {
    if (prevKeys.current.join("|") === keys.join("|")) return;
    setIndex(touched.current ? nextIndex(prevKeys.current, indexRef.current, keys) : 0);
    prevKeys.current = keys;
  }, [keys]);

  // A NEW question opens a folded deck: the owner folded what he had seen,
  // not what arrives later.
  const seen = useRef<Set<string>>(new Set(keys));
  useEffect(() => {
    const unseen = visible.filter((q) => !seen.current.has(q.key));
    keys.forEach((k) => seen.current.add(k));
    // Folded by default (L-1): only a question raised while the page is
    // open counts as new — sources loading after mount do not open it.
    const fresh = defaultFolded
      ? unseen.some((q) => {
          const t = parseApiDate(q.since).getTime();
          return Number.isFinite(t) && t >= mountedAt.current - 2000;
        })
      : unseen.length > 0;
    if (fresh) setFolded(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [keys]);

  // Forget optimistic hides once the server agrees.
  useEffect(() => {
    const live = new Set(questions.map((q) => q.key));
    if ([...answered].some((k) => !live.has(k))) {
      setAnswered((prev) => new Set([...prev].filter((k) => live.has(k))));
    }
  }, [questions, answered]);

  const go = useCallback(
    (delta: number) => {
      touched.current = true;
      setIndex((i) => {
        const n = Math.max(0, Math.min(keys.length - 1, i + delta));
        if (n !== i) setDir(delta > 0 ? "next" : "prev");
        return n;
      });
    },
    [keys.length],
  );

  const onAnswered = useCallback((key: string) => {
    dropDraft(queryClient, taskId, key);
    touched.current = true;
    setDir("next");
    setAnswered((prev) => new Set(prev).add(key));
    if (defaultFolded) setFolded(true);
  }, [defaultFolded, taskId, queryClient]);

  // A plan card's "Your answer is asked below." — open at that question.
  const deckRef = useRef<HTMLElement>(null);
  useEffect(() => {
    const onShow = (e: Event) => {
      const id = (e as CustomEvent<{ id?: string }>).detail?.id;
      if (!id) return;
      const at = visible.findIndex(
        (v) =>
          (v.source.type === "gate" && v.source.gate.gate_id === id) ||
          feedQuestionFor(v, projection)?.id === id,
      );
      if (at < 0) return;
      touched.current = true;
      setIndex(at);
      setFolded(false);
      deckRef.current?.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
      deckRef.current?.focus({ preventScroll: true });
    };
    window.addEventListener(SHOW_QUESTION_EVENT, onShow);
    return () => window.removeEventListener(SHOW_QUESTION_EVENT, onShow);
  }, [visible, projection]);

  const touchX = useRef<number | null>(null);

  // A PROPOSED plan change opens its overlay (owner 2026-10-12, fb55aa4a):
  // from the card's primary action, and on its own once per question per
  // page session. It closes when its question is no longer open.
  const planOf = useCallback(
    (v: Question) => (v.source.type === "gate" ? proposedChangeFor(projection, v.source.gate.gate_id) : undefined),
    [projection],
  );
  const [overlayKey, setOverlayKey] = useState<string | null>(null);
  useEffect(() => {
    if (overlayKey && visible.some((v) => v.key === overlayKey)) return;
    const next = visible.find(
      (v) => v.source.type === "gate" && planOf(v) && !planChangeShown(taskId, v.source.gate.gate_id),
    );
    if (next && next.source.type === "gate") {
      markPlanChangeShown(taskId, next.source.gate.gate_id);
      setOverlayKey(next.key);
    }
  }, [visible, planOf, taskId, overlayKey]);

  // A card's "Details" opened: the deck may take the full viewport height
  // (owner 2026-10-12, fb55aa4a). Back to its usual height on another card.
  const [expanded, setExpanded] = useState(false);
  const shownKey = visible[Math.min(index, visible.length - 1)]?.key;
  useEffect(() => setExpanded(false), [shownKey, folded]);

  /* THE SHOWN CARD'S ANSWERS ARE ITS DOCK LINE (triage, owner Q1 A, 2026-11-27): the card hands them
     over (deck-answers.tsx) and draws no buttons; a click on the card picks it and the one Dock comes
     to it with them, the main answer rightmost; turning the deck keeps the pick on the next card.
     Answers are kept per card: a card that hands none (a gate) never shows the one before's. */
  const answersRef = useRef<{ key: string; answers: CardAnswer[] }>({ key: "", answers: [] });
  const [, setAnswersSig] = useState("");
  const answersHost = useMemo<DeckAnswersHost>(() => ({
    set: (answers) => {
      answersRef.current = { key: shownKey ?? "", answers };
      const sig = `${shownKey}:${answers.map((a) => [a.id, a.label, a.disabled, a.busy, a.primary].join("|")).join(",")}`;
      setAnswersSig((p) => (p === sig ? p : sig));
    },
  }), [shownKey]);

  // THE WHOLE QUESTION OR A MODAL (owner 2026-10-15). An open question docks
  // only when all of it fits: the dock may take the column less one step row
  // of the Pipeline. A question cut off there — its answer buttons and its
  // Details below the edge, MEASURED on the live quality-check card under the
  // old 28dvh cap — opens as a modal instead, every kind alike. Measured on
  // the docked card before paint, when the deck opens, when the question
  // changes and when the window or the column changes size; never on its own
  // content (an opened Details or a typed note grows the card in place).
  // Moving between the two never loses the owner's input: what he typed or
  // chose is in the question's draft (question-draft.tsx), not in the card.
  const cardRef = useRef<HTMLDivElement>(null);
  const [modalKey, setModalKey] = useState<string | null>(null);
  const [boxTick, setBoxTick] = useState(0);
  const asModal = !folded && !!shownKey && modalKey === shownKey;
  useEffect(() => {
    const bump = () => setBoxTick((t) => t + 1);
    window.addEventListener("resize", bump);
    const column = deckRef.current?.parentElement;
    const ro = column && typeof ResizeObserver !== "undefined" ? new ResizeObserver(bump) : null;
    if (column) ro?.observe(column);
    return () => {
      window.removeEventListener("resize", bump);
      ro?.disconnect();
    };
  }, [visible.length > 0]);
  // The room the dock grows with: its column on the desktop, the window on
  // the phone (the sheet sits in the frame's overlay layer, not in a column).
  const roomOf = () =>
    phone ? window.innerHeight : (deckRef.current?.parentElement?.clientHeight ?? window.innerHeight);
  // The last decision: for which question, at which size, how many px the
  // dock lacked, and the room it had then.
  const decided = useRef({ key: null as string | null, tick: -1, need: 0, room: 0 });
  useLayoutEffect(() => {
    if (folded || !shownKey) {
      if (modalKey !== null) setModalKey(null);
      decided.current = { key: null, tick: -1, need: 0, room: 0 };
      return;
    }
    const d = decided.current;
    if (d.key === shownKey && d.tick === boxTick) return; // nothing moved since
    if (modalKey === shownKey) {
      // Back to the dock only once the room grew by what the dock lacked —
      // then measured on the docked card like any other decision.
      if (roomOf() - d.room < d.need) {
        decided.current = { ...d, tick: boxTick };
        return;
      }
      setModalKey(null);
      return;
    }
    const card = cardRef.current;
    const need = card ? card.scrollHeight - card.clientHeight : 0;
    decided.current = { key: shownKey, tick: boxTick, need, room: roomOf() };
    if (need > 1) setModalKey(shownKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [folded, shownKey, modalKey, boxTick]);

  if (visible.length === 0) {
    return later > 0 ? (
      <div className="shrink-0 border-t border-border py-2 text-2xs text-tertiary" data-testid="question-deck-empty">
        No question open · {later} later
      </div>
    ) : null;
  }

  const i = Math.min(index, visible.length - 1);
  const q = visible[i]!;
  const where = q.step ? `step ${q.step}` : "whole run";
  const fq = feedQuestionFor(q, projection);
  const feedIx = indexProjection(projection);
  const aboutIds =
    fq?.part_ids && fq.part_ids.length
      ? fq.part_ids
      : q.source.type === "blocker" && typeof q.source.blocker.payload?.subtask_id === "string"
        ? [q.source.blocker.payload.subtask_id as string]
        : [];
  const partNames = aboutIds
    .map((pid) => feedIx.parts.get(pid)?.worker.role.name)
    .filter((n): n is string => !!n);
  const partView = q.source.type === "approval" ? feedIx.parts.get(q.source.subtask.id) : undefined;
  const overlayQ = overlayKey ? visible.find((v) => v.key === overlayKey) : undefined;
  const overlayPlan = overlayQ ? planOf(overlayQ) : undefined;

  const open = !folded;
  // Folded, or answered in the modal: the dock shows the one-line bar.
  const bar = folded || asModal;
  const onDeckKey = (e: KeyboardEvent<HTMLElement>) => {
    const t = e.target as HTMLElement;
    if (t.closest("textarea, input, select, [contenteditable=true]")) return;
    if (e.key === "ArrowRight") {
      e.preventDefault();
      go(1);
    } else if (e.key === "ArrowLeft") {
      e.preventDefault();
      go(-1);
    }
  };
  // One line in the dock; the modal has the room to say it whole.
  const position = (oneLine = true) => (
    <span
      className={`min-w-0 text-xs tabular-nums text-fg ${oneLine ? "truncate" : "break-words"}`}
      aria-live="polite"
      data-testid="deck-position"
    >
      <span className="font-semibold text-warning">
        {i + 1} of {visible.length}
      </span>{" "}
      · {where} · {fq ? fq.subject : q.kindLabel}
    </span>
  );
  const answers = answersRef.current.key === q.key ? answersRef.current.answers : [];
  const body = (cardClass: string, hostAnswers: boolean) => (
    <>
      <div
        key={q.key}
        // a Dock element while its answers are the Dock's (in the deck, not the modal)
        {...(hostAnswers && answers.length ? dockRow(`q:${q.key}`, { shape: "group", label: `${i + 1} of ${visible.length}` }) : {})}
        ref={cardRef}
        role="group"
        aria-roledescription="slide"
        aria-label={`${i + 1} of ${visible.length}`}
        data-testid="deck-card"
        data-question={q.key}
        className={`${cardClass} min-w-0 overflow-x-hidden break-words animate-in fade-in-0 duration-200 ${
          dir === "next" ? "slide-in-from-right-8" : "slide-in-from-left-8"
        }`}
      >
        <QuestionDraftProvider value={draftFor(queryClient, taskId, q.key)}>
        <QuestionDetailsOpen.Provider value={setExpanded}>
        <DeckAnswers.Provider value={hostAnswers ? answersHost : null}>
          <QuestionCard
            taskId={taskId}
            question={q}
            onAnswered={() => onAnswered(q.key)}
            replans={replans}
            feed={fq}
            partNames={partNames}
            partView={partView}
            onShowPlan={planOf(q) ? () => setOverlayKey(q.key) : undefined}
          />
        </DeckAnswers.Provider>
        </QuestionDetailsOpen.Provider>
        </QuestionDraftProvider>
      </div>
      <div className="mt-1.5 flex shrink-0 items-center justify-between gap-2">
        <ol className="flex flex-wrap gap-1" aria-hidden>
          {visible.map((v, n) => (
            <li
              key={v.key}
              className={`h-1.5 w-1.5 rounded-full ${n === i ? "bg-accent" : "bg-border"}`}
            />
          ))}
        </ol>
        {later > 0 && (
          <span className="shrink-0 text-2xs text-tertiary" title="Questions the run has not reached yet">
            {later} later
          </span>
        )}
        {onShowInProcess && q.processAnchor && (
          <button
            type="button"
            onClick={() => onShowInProcess(q.processAnchor)}
            className="inline-flex items-center gap-1 text-2xs text-fg-muted hover:text-fg"
          >
            <MapPin className="h-3 w-3" aria-hidden />
            Show in process
          </button>
        )}
      </div>
    </>
  );
  const deck = (frame: string) => (
    <section
      ref={deckRef}
      aria-label="Questions for you"
      aria-roledescription="carousel"
      tabIndex={0}
      data-testid="question-deck"
      onKeyDown={onDeckKey}
      onTouchStart={(e) => {
        touchX.current = e.touches[0]?.clientX ?? null;
      }}
      onTouchEnd={(e) => {
        const start = touchX.current;
        touchX.current = null;
        const end = e.changedTouches[0]?.clientX;
        if (start == null || end == null) return;
        const dx = end - start;
        if (Math.abs(dx) < 48) return;
        go(dx < 0 ? 1 : -1);
      }}
      data-placement={phone ? "sheet" : "dock"}
      // the phone's sheet is its card's Dock surface (on the desktop the page is)
      {...(phone ? DOCK_SURFACE : {})}
      data-folded={bar}
      data-expanded={open && expanded}
      // The "Needs you" bar (owner 2026-10-12, fb55aa4a): folded, the deck
      // stands on the design system's INFO ground — its colour as the full
      // background and the ink that meets contrast on it.
      data-signal={bar ? "info" : undefined}
      className={`${frame} outline-none focus-visible:ring-1 focus-visible:ring-accent`}
    >
      <header className="flex shrink-0 items-center gap-x-3">
        {bar && fq ? (
          <span className="min-w-0 truncate text-xs text-fg" aria-live="polite" data-testid="deck-folded-line">
            <span className="font-semibold">Needs you:</span> {fq.subject}
            {visible.length > 1 && (
              <span className="text-fg-muted"> · {i + 1} of {visible.length}</span>
            )}
          </span>
        ) : (
          position()
        )}
        {bar && (
          <Button size="sm" className="shrink-0" onClick={() => setFolded(false)} data-testid="deck-answer">
            Answer
          </Button>
        )}
        <span className="ml-auto flex shrink-0 items-center gap-1">
          <Button variant="ghost" size="icon-sm" aria-label="Previous question" disabled={i === 0} onClick={() => go(-1)}>
            <ChevronLeft />
          </Button>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label="Next question"
            disabled={i === visible.length - 1}
            onClick={() => go(1)}
          >
            <ChevronRight />
          </Button>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={bar ? "Show the question" : "Fold the questions"}
            aria-expanded={!bar}
            onClick={() => setFolded((f) => !f)}
          >
            {bar ? <ChevronUp /> : <ChevronDown />}
          </Button>
        </span>
      </header>

      {!bar && body("mt-2 min-h-0 flex-1 overflow-y-auto overscroll-contain", true)}
      {!bar && <DeckDock anchor={cardRef} cardKey={`q:${q.key}`} answers={answers} />}
    </section>
  );

  return (
    <>
    {phone ? (
      /* PHONE: a bottom sheet over the frame's bottom chrome
         (`--sh-overlay-bottom`: the footer, or the safe area while it hides),
         in the frame's overlay layer so no scroller can capture its fixed
         position. It appears with the questions, so it does not take focus. */
      <FrameOverlay takeFocus={false}>
        {deck(`fixed inset-x-0 bottom-[var(--sh-overlay-bottom,var(--ph-foot-h))] z-40 flex flex-col overflow-hidden rounded-t-xl border-t px-4 py-2 shadow-2xl ${
          bar ? "border-info bg-info" : "border-border bg-surface-elevated"
        } ${
          !bar && expanded
            ? "max-h-[calc(100dvh-var(--sh-overlay-bottom,var(--ph-foot-h)))]"
            : "max-h-[60dvh]"
        }`)}
      </FrameOverlay>
    ) : (
      // Docked open, the deck may shrink to its column less one step row of
      // the Pipeline (8rem: a step divider and its nodes); with Details open
      // it may take the whole column (fb55aa4a).
      deck(`border-t py-2 ${
        bar
          ? "shrink-0 border-info bg-info px-3"
          : `flex min-h-0 shrink flex-col border-border bg-surface ${expanded ? "" : "max-h-[calc(100%-8rem)]"}`
      }`)
    )}
    {/* Too tall for the dock: the same question as a modal — centred, it
        scrolls inside, and closing it folds the deck to its bar. Not while a
        plan change shows its own overlay. */}
    <Dialog open={asModal && !overlayQ} onOpenChange={(o) => !o && setFolded(true)}>
      <DialogContent
        data-testid="question-modal"
        className="sm:max-w-2xl"
        onKeyDown={onDeckKey}
        // Focus the dialog itself, as the plan-change overlay does: a ring on
        // the note field or the first answer reads as "this is chosen".
        onOpenAutoFocus={(e) => {
          e.preventDefault();
          (e.target as HTMLElement | null)?.focus?.();
        }}
      >
        <div className="flex min-w-0 items-center gap-x-3 pr-6">
          <DialogTitle className="min-w-0 text-xs font-normal">{position(false)}</DialogTitle>
          {visible.length > 1 && (
            <span className="ml-auto flex shrink-0 items-center gap-1">
              <Button variant="ghost" size="icon-sm" aria-label="Previous question" disabled={i === 0} onClick={() => go(-1)}>
                <ChevronLeft />
              </Button>
              <Button
                variant="ghost"
                size="icon-sm"
                aria-label="Next question"
                disabled={i === visible.length - 1}
                onClick={() => go(1)}
              >
                <ChevronRight />
              </Button>
            </span>
          )}
        </div>
        <DialogDescription className="sr-only">
          A question for you. Closing it folds it to the bar under the Pipeline.
        </DialogDescription>
        {/* the modal is its card's Dock surface: the answers' bar sits in it (at the card, or at its foot
            when the card fills it) */}
        <div className="relative min-w-0" {...DOCK_SURFACE}>
          {asModal && body("", true)}
          {asModal && <DeckDock anchor={cardRef} cardKey={`q:${q.key}`} answers={answers} />}
        </div>
      </DialogContent>
    </Dialog>
    {overlayQ && overlayQ.source.type === "gate" && overlayPlan && (
      <PlanChangeOverlay
        open
        onOpenChange={(o) => !o && setOverlayKey(null)}
        taskId={taskId}
        entry={overlayPlan}
        gate={overlayQ.source.gate}
        feed={feedQuestionFor(overlayQ, projection)}
        replan={replanForGate(replans, overlayQ.source.gate.gate_id)}
        steps={feedIx.steps}
        stacked={phone}
        onAnswered={() => {
          setOverlayKey(null);
          onAnswered(overlayQ.key);
        }}
      />
    )}
    {/* PHONE: the page's last nodes scroll clear of the sheet. */}
    {phone && (
      <div aria-hidden className={bar ? "h-16 shrink-0" : "h-[60dvh] shrink-0"} data-testid="deck-spacer" />
    )}
    </>
  );
}

function QuestionCard({
  taskId,
  question,
  onAnswered,
  replans,
  feed,
  partNames,
  partView,
  onShowPlan,
}: {
  taskId: string;
  question: Question;
  onAnswered: () => void;
  replans?: ReplanView[];
  feed?: ProjectionQuestion;
  partNames?: string[];
  partView?: ProjectionPart;
  /** A proposed plan change: opens its overlay (old and new plan). */
  onShowPlan?: () => void;
}) {
  const s = question.source;
  if (s.type === "gate") {
    return (
      <GateCard
        taskId={taskId}
        gate={s.gate}
        onAnswered={onAnswered}
        replan={replanForGate(replans, s.gate.gate_id)}
        feed={feed}
        onShowPlan={onShowPlan}
      />
    );
  }
  if (s.type === "approval") {
    return <ApprovalCard taskId={taskId} subtask={s.subtask} onAnswered={onAnswered} view={partView} />;
  }
  if (s.type === "owner") {
    return <OwnerQuestionCard taskId={taskId} question={s.question} onAnswered={onAnswered} partNames={partNames} />;
  }
  return (
    <BlockerCard
      blocker={s.blocker}
      taskId={taskId}
      onResolve={onAnswered}
      feed={feed}
      partNames={partNames}
    />
  );
}

function GateCard({
  taskId,
  gate,
  onAnswered,
  replan,
  feed,
  onShowPlan,
}: {
  taskId: string;
  gate: DecisionGateInfo;
  onAnswered: () => void;
  replan?: ReplanView;
  feed?: ProjectionQuestion;
  onShowPlan?: () => void;
}) {
  const entry: ProcessGate = {
    kind: "gate",
    key: `deck-gate-${gate.gate_id}`,
    gate,
    state: gateState(gate),
    beforeStep: gate.phase_id,
  };
  return (
    <OpenGate
      entry={entry}
      taskId={taskId}
      onResolved={onAnswered}
      replan={replan}
      feed={feed}
      planAction={
        onShowPlan && (
          <Button size="sm" className="mt-2" onClick={onShowPlan} data-testid="deck-show-plan">
            Show old and new plan
          </Button>
        )
      }
    />
  );
}

/** One part waiting for a go — the same three answers ApprovalBanner gave. */
function ApprovalCard({
  taskId,
  subtask,
  onAnswered,
  view,
}: {
  taskId: string;
  subtask: SnapshotSubtask;
  onAnswered: () => void;
  /** B6 feed view of the part: role name + model + title, no part number. */
  view?: ProjectionPart;
}) {
  const qc = useQueryClient();
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const answer = async (action: "approve" | "skip" | "reject") => {
    setPending(action);
    setError(null);
    try {
      await taskApi.approve(taskId, subtask.id, action);
      qc.invalidateQueries({ queryKey: ["taskSnapshot", taskId] });
      qc.invalidateQueries({ queryKey: ["taskState", taskId] });
      onAnswered();
    } catch (e) {
      setError((e as Error).message ?? "Request failed");
    } finally {
      setPending(null);
    }
  };
  return (
    <div className="rounded border border-warning/40 bg-warning-subtle/40 p-3" data-testid="approval-card">
      <div className="text-2xs case-label tracking-wider text-warning">
        {view ? "Approval" : `Approval · part ${subtask.id}`}
      </div>
      <p className="mt-1 text-sm text-fg">
        {view
          ? `${view.worker.role.name}${view.worker.kind === "ai" ? ` · ${view.worker.model.display}` : ""} — ${view.title || summaryLine(subtask.description)}`
          : `${subtask.role} — ${summaryLine(subtask.description)}`}
      </p>
      <CardAnswers className="mt-3 flex flex-wrap justify-end gap-2" answers={[
        { id: "reject", label: "Reject", icon: Ban, variant: "destructive", disabled: !!pending, busy: pending === "reject",
          onSelect: () => void answer("reject") },
        { id: "skip", label: "Skip this part", icon: SkipForward, disabled: !!pending, busy: pending === "skip",
          onSelect: () => void answer("skip") },
        { id: "approve", label: "Approve", icon: Check, primary: true, disabled: !!pending, busy: pending === "approve",
          onSelect: () => void answer("approve") },
      ]} />
      <QuestionDetails className="mt-2">
        <p className="text-2xs text-tertiary">
          Risk: <span className="case-label text-fg-muted">{subtask.risk || "—"}</span>
        </p>
      </QuestionDetails>
      {error && <p className="mt-1 text-2xs text-error">{error}</p>}
    </div>
  );
}

/** The deck's Dock (element mode): at the picked card, its answers. Its anchor is the card — an EARLIER
 *  SIBLING, so its ref is attached when this starts listening (an ancestor's is not yet) — and the
 *  surface the nearest marked one around it: the page on the desktop, the sheet on a phone, the modal. */
function DeckDock({ anchor, cardKey, answers }: {
  anchor: React.RefObject<HTMLElement | null>; cardKey: string; answers: CardAnswer[];
}) {
  const { surface, sel } = useListSelection(anchor);
  const { ref: coAnswers } = useCopresenceTarget("ui:task.question-answers", "Question answers");
  // turning the deck (← / →, a swipe) keeps the pick: the bar goes on to the next card
  const picked = !!sel.selected?.key.startsWith("q:");
  const wasPicked = useRef(false);
  const { select } = sel;
  useEffect(() => { if (wasPicked.current) select(cardKey); }, [cardKey, select]);
  useEffect(() => { wasPicked.current = picked; });
  const selection: DockSelection | null = sel.selected && sel.selected.key === cardKey && answers.length ? {
    key: sel.selected.key, element: sel.selected.element, onClear: (how) => sel.clear(how),
    // the deck sits at the column's foot: over the card, the bar never covers its answers' context
    prefer: "above",
    items: answers.map((a) => ({
      id: `a:${a.id}`, icon: a.icon, label: a.label, text: a.chip ? a.label : undefined, primary: a.primary,
      disabled: a.disabled, busy: a.busy, member: "ui:task.question-answers", onSelect: a.onSelect,
    })),
  } : null;
  return (
    <InSurface surface={surface}>
      <Dock id="task-questions" label="Question answers" containerRef={surface} groups={[]}
        selection={selection} rootRef={coAnswers} />
    </InSurface>
  );
}
