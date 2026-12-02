import { useCallback, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronUp } from "lucide-react";
import type { DecisionGateInfo, GateLeversView, GateOption, LeverCuration } from "@/lib/api";
import { useResolveGate } from "@/hooks/use-gates";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { formatAge, formatTime } from "@/lib/format";
import { skipLabel } from "@/lib/gates";
import { answeredBy, effectLabel, recipeLabel, type ProcessGate } from "@/lib/process";
import { GateEvidence, InlineReader } from "./evidence";
import type { ReplanView } from "@/types/api";
import { ReplanDiff } from "@/components/task/replan-card";
import { replanWho } from "@/lib/replan";
import type { ProjectionQuestion } from "@/types/projection";
import { QuestionDetails } from "@/components/task/question-details";
import { useDraft } from "@/components/task/question-draft";
import { tokenizeApiSrc } from "@/lib/slides-api";
import { QualifyDeck, qualifiedCount } from "./qualify-deck";
import { gatesApi } from "@/lib/api";
import { useScopeEpoch } from "@/lib/isolation-scope";

/** Go-live per Recipe — every judged result with the owner's words next to
 *  the words the model got (owner decision C, 2026-10-15). Labels and text
 *  are the feed's; the picture is the Made file when the result has one. */
function RecipeResults({
  results,
}: {
  results: NonNullable<NonNullable<ProjectionQuestion["recipe"]>["results"]>;
}) {
  return (
    <div className="mt-2 space-y-1.5" data-testid="recipe-results">
      {results.map((r, i) => (
        <div
          key={r.asset_id ?? i}
          className="flex gap-2 rounded-md border border-border bg-surface p-2"
          data-testid="recipe-result"
        >
          {r.url && (
            <img
              src={tokenizeApiSrc(r.url)}
              alt=""
              className="h-16 w-16 shrink-0 rounded object-cover"
              loading="lazy"
            />
          )}
          <div className="min-w-0 flex-1 grid gap-1 sm:grid-cols-2">
            {r.words.map((w) => (
              <div key={w.label} className="min-w-0">
                <div className="text-3xs case-label tracking-wider text-tertiary">
                  {w.label}
                  {r.quality && w === r.words[0] ? ` · ${r.quality}` : ""}
                  {r.format_label && w === r.words[0] ? ` · ${r.format_label}` : ""}
                </div>
                <p className="whitespace-pre-wrap break-words text-xs leading-snug text-fg">
                  {w.text}
                </p>
              </div>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}

/** The gate's question, clamped to three lines with its own expander. */
function Question({ text, muted }: { text: string; muted?: boolean }) {
  const [open, setOpen] = useDraft("gate.questionOpen", false);
  const long = text.length > 220;
  return (
    <div className="mt-1.5">
      <p
        className={`whitespace-pre-wrap text-sm leading-relaxed ${muted ? "text-tertiary" : "text-fg"} ${
          long && !open ? "line-clamp-3" : ""
        }`}
      >
        {text}
      </p>
      {long && (
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="mt-0.5 inline-flex items-center gap-1 text-2xs text-tertiary hover:text-fg-muted"
          aria-expanded={open}
        >
          {open ? "less" : "whole question"}
          {open ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
        </button>
      )}
    </div>
  );
}

function OptionChips({
  option,
  suggested,
  worded,
}: {
  option: GateOption;
  suggested?: boolean;
  /** The feed words this option's effect as a sentence below it. */
  worded?: boolean;
}) {
  const effect = worded ? "" : effectLabel(option.effect);
  return (
    <>
      {option.recommended && (
        <span className="rounded bg-accent/20 px-1.5 py-0.5 text-3xs case-label tracking-wider text-accent">
          recommended
        </span>
      )}
      {suggested && (
        <span
          className="rounded border border-accent/60 px-1.5 py-0.5 text-3xs case-label tracking-wider text-accent"
          data-testid="aid-suggested"
        >
          suggested by the review aid
        </span>
      )}
      {option.risk && (
        <span className="rounded border border-border px-1.5 py-0.5 text-3xs case-label tracking-wider text-tertiary">
          risk {option.risk.toLowerCase()}
        </span>
      )}
      {effect && (
        <span className="rounded border border-border px-1.5 py-0.5 text-3xs case-label tracking-wider text-fg-muted">
          {effect}
        </span>
      )}
    </>
  );
}

/** Levers W2 — does this answer keep a version for good (and so curate its levers)? */
export function curatesLevers(opt?: GateOption): boolean {
  return !!opt && (!!opt.sets_recipe_live || opt.id === "keep");
}

const LEVER_STATUS_WORDS: Record<string, string> = {
  proven: "proven",
  no_effect: "no visible effect",
  selected: "not measured",
  curated: "kept before",
};

/** The default curation: every lever the sweep did not find inert is ticked. */
export function initialTicks(view: GateLeversView): Record<string, boolean> {
  const out: Record<string, boolean> = {};
  for (const lv of view.variants[0]?.levers ?? []) out[lv.id] = lv.status !== "no_effect";
  return out;
}

/** The levers the kept version proposes: tick to keep, rename in place. */
function LeverCurationPanel({
  view,
  ticks,
  labels,
  onTick,
  onLabel,
}: {
  view: GateLeversView;
  ticks: Record<string, boolean>;
  labels: Record<string, string>;
  onTick: (id: string, on: boolean) => void;
  onLabel: (id: string, label: string) => void;
}) {
  const v = view.variants[0];
  if (!v) return null;
  return (
    <fieldset className="mt-3 rounded border border-border bg-surface p-3" data-testid="lever-curation">
      <legend className="px-1 text-2xs font-semibold case-label tracking-wider text-fg-muted">
        Levers of v{v.version} — keep the ticked ones
      </legend>
      <ul className="space-y-1.5">
        {v.levers.map((lv) => {
          const verdict = lv.effect?.measured?.verdict;
          return (
            <li key={lv.id} className="flex flex-wrap items-start gap-2">
              <input
                type="checkbox"
                className="mt-1.5"
                checked={!!ticks[lv.id]}
                onChange={(e) => onTick(lv.id, e.target.checked)}
                aria-label={`keep lever ${lv.label}`}
              />
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <input
                    value={labels[lv.id] ?? lv.label}
                    onChange={(e) => onLabel(lv.id, e.target.value)}
                    className="min-w-0 rounded border border-border bg-surface-elevated px-1.5 py-0.5 text-xs text-fg"
                    aria-label={`name of lever ${lv.id}`}
                  />
                  <span className="rounded border border-border px-1.5 py-0.5 text-3xs case-label tracking-wider text-tertiary">
                    {LEVER_STATUS_WORDS[lv.status] ?? lv.status}
                  </span>
                </div>
                <p className="mt-0.5 text-2xs text-fg-muted">{lv.says}</p>
                {verdict && <p className="text-2xs text-tertiary">{verdict}</p>}
              </div>
            </li>
          );
        })}
      </ul>
    </fieldset>
  );
}

/** The curation a keep answer sends: the ticked ids + the changed names. */
export function curationOf(
  view: GateLeversView,
  ticks: Record<string, boolean>,
  labels: Record<string, string>,
): LeverCuration {
  const levers = view.variants[0]?.levers ?? [];
  const rename: Record<string, string> = {};
  for (const lv of levers) {
    const name = (labels[lv.id] ?? "").trim();
    if (name && name !== lv.label) rename[lv.id] = name;
  }
  return {
    keep: levers.filter((lv) => ticks[lv.id]).map((lv) => lv.id),
    ...(Object.keys(rename).length ? { rename } : {}),
  };
}

/** THE OPEN QUESTION — inline at its step, with the evidence it rests on. */
export function OpenGate({
  entry,
  taskId,
  since,
  onResolved,
  replan,
  feed,
  planAction,
}: {
  entry: ProcessGate;
  taskId: string;
  /** When the run parked on it (snapshot.blocker.since). */
  since?: string;
  /** Called once the backend accepted the answer (the deck advances). */
  onResolved?: () => void;
  /** Re-plan primitive — set when this is a plan-change question: its diff
   *  (removed / added / your questions / the finding) is the basis shown. */
  replan?: ReplanView;
  /** B6 feed question: why now, each option's consequence, who may answer. */
  feed?: ProjectionQuestion;
  /** A proposed plan change: the action that opens the old and new plan
   *  (owner 2026-10-12, fb55aa4a), shown under the question. */
  planAction?: ReactNode;
}) {
  const consequence = (id: string) => feed?.options.find((o) => o.option_id === id)?.consequence;
  // Owner 2026-10-12 (fb55aa4a): the question, its options and the answer
  // stay in view; everything that explains them is behind "Details".
  const explained = (o: GateOption) => !!(consequence(o.id) || o.description || o.pros || o.cons);
  const gate = entry.gate;
  const recommended = gate.options.find((o) => o.recommended);
  // Only an option the workflow itself marks recommended is preselected. The
  // review aid's suggestion is a rule over measurements: it is marked on its
  // option, never preselected, so "Lock decision" never ratifies it unread.
  // The owner's answer in progress lives in the question's draft, so it
  // survives the deck moving the card between dock and modal.
  const [selected, setSelected] = useDraft("gate.selected", recommended?.id ?? "");
  const [rationale, setRationale] = useDraft("gate.rationale", "");
  const resolve = useResolveGate();
  // Levers W2 — the curation travels with the answer that keeps for good.
  const levers = gate.levers && gate.levers.variants.length ? gate.levers : null;
  const [ticks, setTicks] = useDraft<Record<string, boolean>>("gate.ticks", () =>
    levers ? initialTicks(levers) : {},
  );
  const [labels, setLabels] = useDraft<Record<string, string>>("gate.labels", {});
  const curating = !!levers && curatesLevers(gate.options.find((o) => o.id === selected));
  const hasDetails = !!(feed?.why_now || feed?.who_may_answer?.text || replan || gate.subject_artifact_id
    || gate.options.some(explained));
  // O9 = A — "allow up to M GB more": the owner enters M (above 0; never
  // unlimited); the words for it are the feed's.
  const [amountText, setAmountText] = useDraft("gate.amount", "");
  const wantsAmount = gate.options.find((o) => o.id === selected)?.amount === "gb";
  const amountWords =
    feed?.options.find((o) => o.option_id === selected)?.amount?.text || "GB more";
  const amount = Number(amountText);
  const amountOk = amountText.trim() !== "" && Number.isFinite(amount) && amount > 0;
  // Go-live per Recipe — "improve it" carries the owner's note (required).
  const rq = gate.recipe_question ?? null;
  // Owner 2026-10-25 — one comparison per test input, rated right under it;
  // the ratings and comments ARE the note "improve it" hands the next round.
  // isolated-try-deck-2 — a Try made inside an isolation: the (broadcast) feed
  // never carries its results; the deck is read per request, in this
  // viewer's own scope, and no push can replace it
  const isolated = rq ? feed?.recipe?.isolated ?? "" : "";
  const scopeEpoch = useScopeEpoch();
  const deckQ = useQuery({
    queryKey: ["gate-deck", taskId, gate.gate_id, rq?.recipe_id, rq?.version, scopeEpoch],
    queryFn: () => gatesApi.deck(taskId, gate.gate_id, rq!.recipe_id, rq!.version),
    enabled: !!rq && !!isolated,
    refetchOnWindowFocus: true,
    refetchInterval: 30_000,
  });
  const comps = rq
    ? (isolated ? deckQ.data?.comparisons ?? [] : feed?.recipe?.comparisons ?? [])
    : [];
  const locked = isolated ? deckQ.data?.locked ?? "" : "";
  const ratingsKnown = (isolated ? deckQ.data?.ratings : undefined) ?? feed?.recipe?.ratings;
  const [marks, setMarks] = useState<Record<string, { rating: string; comment: string }>>(
    () => feed?.recipe?.qualify ?? {});
  const onMarks = useCallback((m: typeof marks) => setMarks(m), []);
  const qualified = Object.values(marks).some((m) => m.rating || m.comment.trim());
  const rated = qualifiedCount(marks);
  const wantsNote = !!gate.options.find((o) => o.id === selected)?.needs_note;
  const noteOk = rationale.trim() !== "" || qualified;

  const submit = (skip: boolean) => {
    if (!skip && !selected) return;
    if (!skip && wantsAmount && !amountOk) return;
    if (!skip && wantsNote && !noteOk) return;
    resolve.mutate(
      {
        taskId,
        gateId: gate.gate_id,
        selectedOptionId: skip ? undefined : selected,
        rationale: rationale || undefined,
        skipped: skip,
        levers: !skip && curating && levers ? curationOf(levers, ticks, labels) : undefined,
        amountGb: !skip && wantsAmount ? amount : undefined,
        recipeId: rq ? rq.recipe_id : undefined,
        recipeVersion: rq ? rq.version : undefined,
      },
      { onSuccess: () => onResolved?.() },
    );
  };

  // The answer itself — the card's and, while the owner rates full screen,
  // the full-screen view's (owner, 2026-10-25: answering included).
  const answerBlock = (
    <>
        <div role="radiogroup" aria-label="Options" className="mt-3 space-y-1.5">
          {gate.options.map((opt) => {
            const active = selected === opt.id;
            return (
              <button
                key={opt.id}
                type="button"
                role="radio"
                aria-checked={active}
                onClick={() => setSelected(opt.id)}
                className={`w-full rounded border p-2.5 text-left transition-colors ${
                  active
                    ? "border-accent bg-surface-elevated"
                    : "border-border bg-surface hover:border-border-hover"
                }`}
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span
                    className={`inline-block h-2 w-2 shrink-0 rounded-full ${active ? "bg-accent" : "bg-border"}`}
                    aria-hidden
                  />
                  <span className="text-xs font-medium text-fg">{opt.label}</span>
                  <OptionChips
                    option={opt}
                    suggested={!!gate.review_aid?.option_id && gate.review_aid.option_id === opt.id}
                    worded={!!consequence(opt.id)}
                  />
                </div>
              </button>
            );
          })}
        </div>
  
        {curating && levers && (
          <LeverCurationPanel
            view={levers}
            ticks={ticks}
            labels={labels}
            onTick={(id, on) => setTicks((t) => ({ ...t, [id]: on }))}
            onLabel={(id, label) => setLabels((l) => ({ ...l, [id]: label }))}
          />
        )}
  
        {wantsAmount && (
          <label className="mt-3 flex flex-wrap items-center gap-2 text-xs text-fg">
            <input
              type="number"
              min={0.1}
              step="any"
              inputMode="decimal"
              value={amountText}
              onChange={(e) => setAmountText(e.target.value)}
              aria-label={amountWords}
              className="w-20 rounded border border-border bg-transparent px-1.5 py-0.5 text-fg"
              data-testid="gate-amount"
            />
            <span>{amountWords}</span>
          </label>
        )}
  
        <Textarea
          placeholder={
            wantsNote && qualified
              ? "Anything beyond the comparisons (optional) — your ratings and comments go with it"
              : wantsNote
                ? feed?.note?.text || "Your note — what should change (needed for improve it)"
                : "Why (optional) — kept with the decision and given to every later step"
          }
          aria-required={wantsNote}
          value={rationale}
          onChange={(e) => setRationale(e.target.value)}
          rows={2}
          className="mt-3 text-xs"
        />
        <div className="mt-2 flex flex-wrap items-center justify-end gap-2">
          {gate.skippable !== false && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => submit(true)}
              disabled={resolve.isPending}
            >
              {skipLabel(gate)}
            </Button>
          )}
          <Button size="sm" onClick={() => submit(false)}
            disabled={resolve.isPending || !selected || (wantsAmount && !amountOk)
              || (wantsNote && !noteOk)}>
            {resolve.isPending ? "Locking…" : "Lock decision"}
          </Button>
        </div>
        {/* The refusal sits NEXT TO the button that caused it (2026-11-02): with
            the rating deck open, this block is drawn inside the deck, and the
            sentence used to render at the bottom of the section — out of sight,
            so a refused "Lock decision" looked like nothing happened. */}
        {resolve.isError && (
          <p className="mt-1 text-right text-2xs text-error" role="alert" data-testid="gate-lock-error">
            {(resolve.error as Error)?.message ?? "Could not lock the decision"}
          </p>
        )}
    </>
  );

  return (
    <section
      aria-labelledby={`${entry.key}-title`}
      className="rounded-lg border border-accent/40 bg-accent-subtle p-4"
      data-testid="open-gate"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3
          id={`${entry.key}-title`}
          className="text-2xs font-semibold case-label tracking-wider text-accent"
        >
          {replan
            ? `Your decision · plan change by ${replanWho(replan)}`
            : rq
              ? `Your decision · Recipe ${rq.n} of ${rq.of}`
              : `Your decision · before step ${entry.beforeStep}`}
        </h3>
        {since && (
          <span className="text-3xs tabular-nums text-tertiary">
            waiting since {formatTime(since)} · {formatAge(since)}
          </span>
        )}
      </div>
      <Question text={gate.prompt} />
      {rq && locked && (
        <p className="mt-1.5 text-xs text-fg-muted" data-testid="recipe-locked">
          {locked}
        </p>
      )}
      {rq && rq.test_sheets.length > 0 && (
        <div className="mt-1.5 space-y-1" data-testid="recipe-test-sheets">
          {rq.test_sheets.map((s) => (
            <InlineReader key={s.artifact_id} taskId={taskId} artifactId={s.artifact_id}
              label={`Test sheet — ${s.label}`} />
          ))}
        </div>
      )}
      {rq && comps.length > 0 && (
        <>
          <QualifyDeck taskId={taskId} gateId={gate.gate_id} recipeId={rq.recipe_id}
            version={rq.version} comparisons={comps} saved={feed?.recipe?.qualify ?? {}}
            ratings={ratingsKnown ?? ["good", "wrong", "unusable"]} onMarks={onMarks}
            answer={answerBlock} />
          <p className="mt-2 text-xs text-fg-muted" data-testid="qualify-summary">
            {rated === comps.length
              ? `Every comparison rated: ${(ratingsKnown ?? []).map((r) =>
                  `${Object.values(marks).filter((m) => m.rating === r).length} ${r}`).join(" · ")}. `
                + "Now your answer — improve it hands every rating and comment to the next round."
              : `${rated} of ${comps.length} comparisons rated. Rate them, then answer.`}
          </p>
        </>
      )}
      {rq && comps.length === 0 && (feed?.recipe?.results?.length ?? 0) > 0 && (
        <RecipeResults results={feed!.recipe!.results!} />
      )}
      {planAction}

      {answerBlock}
      {hasDetails && (
        <QuestionDetails className="mt-2">
          {feed?.why_now && (
            <p className="text-xs text-fg-muted" data-testid="gate-why-now">
              {feed.why_now}
            </p>
          )}
          {gate.options.some(explained) && (
            <ul className="space-y-1.5" data-testid="gate-option-details">
              {gate.options.filter(explained).map((opt) => (
                <li key={opt.id} className="text-xs">
                  {consequence(opt.id) && (
                    <p className="text-fg" data-testid="gate-consequence">
                      <span className="font-medium">{opt.label}</span>
                      <span className="text-tertiary"> → </span>
                      {consequence(opt.id)}
                    </p>
                  )}
                  {opt.description && (
                    <p className="text-fg-muted">
                      {!consequence(opt.id) && <span className="font-medium text-fg">{opt.label}: </span>}
                      {opt.description}
                    </p>
                  )}
                  {(opt.pros || opt.cons) && (
                    <div className="mt-0.5 grid gap-x-3 gap-y-0.5 text-2xs md:grid-cols-2">
                      {opt.pros && (
                        <p>
                          <span className="text-success">+ </span>
                          <span className="text-fg-muted">{opt.pros}</span>
                        </p>
                      )}
                      {opt.cons && (
                        <p>
                          <span className="text-warning">− </span>
                          <span className="text-fg-muted">{opt.cons}</span>
                        </p>
                      )}
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
          {replan && (
            <div className="rounded border border-border bg-surface p-3">
              <ReplanDiff view={replan} />
            </div>
          )}
          {gate.subject_artifact_id && !replan && (
            <GateEvidence
              taskId={taskId}
              artifactId={gate.subject_artifact_id}
              title={gate.subject_title}
              summary={gate.subject_summary}
              basisMoved={gate.basis_moved}
              recipe={recipeLabel(gate.subject_recipe) || undefined}
              reviewAid={gate.review_aid}
            />
          )}
          {feed?.who_may_answer?.text && (
            <p className="text-3xs text-tertiary" data-testid="gate-who">
              {feed.who_may_answer.text}
            </p>
          )}
        </QuestionDetails>
      )}
    </section>
  );
}

/** AN ANSWERED GATE stays where it was asked: choice, why, who, when. */
export function AnsweredGate({ entry, taskId }: { entry: ProcessGate; taskId: string }) {
  const gate = entry.gate;
  const chosen = gate.options.find((o) => o.id === gate.selected_option_id);
  const effect = effectLabel(chosen?.effect);
  const who = answeredBy(gate);
  return (
    <div className="rounded border border-border bg-surface px-3 py-2" data-testid="answered-gate">
      <div className="flex flex-wrap items-baseline gap-x-2 text-3xs case-label tracking-wider text-tertiary">
        <span>Decided · before step {entry.beforeStep}</span>
        <span className="tabular-nums">
          {who} · {gate.resolved_at ? formatTime(gate.resolved_at) : "—"}
        </span>
      </div>
      <p className="mt-1 line-clamp-1 text-xs text-tertiary">{gate.prompt}</p>
      {gate.recipe_answers?.length ? (
        // Go-live per Recipe: each Recipe's own answer and note.
        <ul className="mt-1 space-y-0.5" data-testid="recipe-answers">
          {gate.recipe_answers.map((a) => (
            <li key={a.id} className="text-sm text-fg">
              <span className="text-tertiary">→ </span>
              {a.name}: <span className="font-medium">{a.answer === "improve" ? "improve it" : a.answer}</span>
              {a.note && <span className="text-xs text-fg-muted"> · “{a.note}”</span>}
            </li>
          ))}
        </ul>
      ) : (
        <>
          <p className="mt-1 text-sm text-fg">
            <span className="text-tertiary">→ </span>
            <span className="font-medium">{chosen?.label ?? gate.selected_option_id}</span>
            {effect && <span className="text-fg-muted"> · {effect}</span>}
          </p>
          {gate.selected_rationale && (
            <p className="mt-0.5 text-xs text-fg-muted">“{gate.selected_rationale}”</p>
          )}
        </>
      )}
      {gate.subject_artifact_id && (
        <div className="mt-1.5">
          <InlineReader
            taskId={taskId}
            artifactId={gate.subject_artifact_id}
            label={`Based on: ${gate.subject_title || "document"}`}
          />
        </div>
      )}
    </div>
  );
}

/** A QUESTION STILL TO COME, greyed: what it will ask and its options. */
export function FutureGate({ entry }: { entry: ProcessGate }) {
  const gate = entry.gate;
  return (
    <div
      className="rounded border border-dashed border-border-subtle px-3 py-2"
      data-testid="future-gate"
    >
      <div className="text-3xs case-label tracking-wider text-disabled">
        Will ask · before step {entry.beforeStep}
      </div>
      <p className="mt-0.5 line-clamp-2 text-xs text-tertiary">{gate.prompt}</p>
      {gate.subject_from_phase && (
        <p className="mt-0.5 text-2xs text-disabled">
          decided on what step {gate.subject_from_phase} delivers
        </p>
      )}
      <p className="mt-0.5 text-2xs text-disabled">
        {gate.options.map((o) => o.label).join(" · ")}
      </p>
    </div>
  );
}

/** A gate that was never asked — its step was skipped by an earlier answer. */
export function SkippedGate({ entry }: { entry: ProcessGate }) {
  return (
    <div className="rounded border border-dashed border-border-subtle px-3 py-1.5" data-testid="skipped-gate">
      <span className="text-3xs case-label tracking-wider text-disabled">
        Not asked · before step {entry.beforeStep}
      </span>
      <span className="ml-2 text-2xs text-disabled">{entry.gate.prompt}</span>
    </div>
  );
}

export function gateDecisionLine(gate: DecisionGateInfo): string {
  const chosen = gate.options.find((o) => o.id === gate.selected_option_id);
  return chosen?.label ?? gate.selected_option_id;
}
