// <!-- AGENT_HEADER
// role: code
// purpose: Every Prompt Set run asks first (owner decision 11a7699f). The
//   ask-first card shows what POST /api/prompt-sets/runs/propose answered:
//   the count, the time with its basis (or "time unknown — Try 3 first
//   measures it"), the translations, the Recipe version. Run N = POST
//   /runs/confirm {token}; Try 3 first = the same proposal with limit 3; a 409
//   "changed since" asks again and says what changed. Nothing runs without
//   the yes. After the yes, one line follows the run and offers "Run the
//   rest" (a new proposal on the same run: same seed, same Recipe version)
//   and "Open in Made" — that run's group, by its run id (P5). Model chips:
//   a proposal over several models says "3 prompts × 2 models = 6 pictures",
//   the total time with the server's basis (one load per model, or which
//   model is unknown), each model's part, its own Recipe version and what
//   the paid routes cost. "N could not be made" (the line and each failed
//   row) carries an info bubble with okuro's recorded reasons (owner
//   2026-11-03). A researching run shows the research chip (research-chip:
//   each phrase stored or new; an isolation looks a new one up only once
//   ticked; "Research again for more detail?" for a researched list) and its
//   yes carries the choice. A run that starts from a picture says it ("Start
//   picture: harbour.png On every row."), as the camera and settings are said.
// index: useRunFlow | RunConfirm | RunLine
// AGENT_HEADER_END -->
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2, Play } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import {
  promptSetsApi, type MakeModel, type ProposeBody, type RunCamera, type RunProposal, type RunRow, type RunView,
} from "@/lib/make-api";
import { recipeWords, timeWords, translationWords } from "@/lib/make-words";
import { costLine, modelTimeLine, promptsByModels, proposalPrompts, recipeVersions } from "@/lib/model-chips";
import { FailureReasons, ReasonBubble } from "../reason-bubble";
import { listResearchChoice, ResearchChip, useResearchPick } from "../research-chip";
import { errorParts } from "@/lib/error-toast";

const TRY_FIRST = 3;

/** What the server said changed, in its words ("changed since the proposal: lists — ask again"). */
function changedSentence(e: unknown): string {
  return e instanceof Error ? e.message : "something changed since you were asked";
}

const BADGE_WORD: Record<string, string> = { exact: "exact", close: "close", words: "by words", none: "not sent" };

/** The camera of a run on the card: what every row is made with, and per model how it is taken —
 *  a setting a model snaps or ignores is said here, before the yes, never silently. */
function CameraLines({ camera }: { camera: RunCamera }) {
  return (
    <li data-slot="run-camera">
      <span className="text-fg">Camera: {camera.sentence}</span> On every row.
      <ul className="mt-0.5 space-y-0.5 text-xs" aria-label="How each model takes the camera">
        {camera.models.map((m) => (
          <li key={m.model} className="break-words">
            {m.name}: {m.attrs.map((a) => `${a.attr.replace("_at", "")} ${BADGE_WORD[a.badge] ?? a.badge}`).join(" · ")}
            {m.attrs.filter((a) => a.badge === "close" || a.badge === "none").map((a) => ` (${a.note})`).join("")}
          </li>
        ))}
      </ul>
    </li>
  );
}

/** The picture shape and the Module's knobs of a run on the card, as the server froze them. */
function settingsWords(settings?: Record<string, number | string>): string | null {
  const parts = Object.entries(settings ?? {}).map(([k, v]) => `${k.replace(/_/g, " ")} ${v}`);
  return parts.length ? parts.join(" · ") : null;
}

/**
 * The ask-first flow. `key` names what the page shows now; a proposal made
 * for another key is stale and never shown, so an edit after the card
 * appeared can never run the old words.
 */
export function useRunFlow(key: string) {
  const qc = useQueryClient();
  const [asked, setAsked] = useState<{ key: string; body: ProposeBody; proposal: RunProposal } | null>(null);
  const [changed, setChanged] = useState<string | null>(null);
  // a refusal belongs to what was asked: an edit since then hides it too
  const [failed, setFailed] = useState<{ key: string; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [runId, setRunId] = useState<string | null>(null);

  // the rest of a frozen run cannot go stale by an edit here: the server holds its words
  const current = asked && (asked.key === key || asked.body.run !== undefined) ? asked : null;

  const setError = (text: string | null, forKey: string = key) =>
    setFailed(text === null ? null : { key: forKey, text });

  async function ask(body: ProposeBody, forKey: string = key) {
    setBusy(true);
    setError(null);
    try {
      const proposal = await promptSetsApi.propose(body);
      setAsked({ key: forKey, body, proposal });
    } catch (e) {
      setAsked(null);
      setError(errorParts(e).message, forKey);
    } finally {
      setBusy(false);
    }
  }

  /** the yes; `research` = the research chip's choice (ticked phrases, research again) */
  async function yes(research?: { search: string[]; deepen: boolean }) {
    if (!current) return;
    setBusy(true);
    setError(null);
    try {
      const run = await promptSetsApi.confirm(current.proposal.token, research);
      setRunId(run.id);
      // the running-job bars read it at once, not at their next idle poll
      void qc.invalidateQueries({ queryKey: ["make", "running"] });
      setAsked(null);
      setChanged(null);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        // changed since the count was shown: ask again, say why, wait for a new yes
        setChanged(changedSentence(e));
        setBusy(false);
        await ask(current.body, current.key);
        return;
      }
      setError(errorParts(e).message, current.key);
    } finally {
      setBusy(false);
    }
  }

  const error = failed && (failed.key === key || failed.key.startsWith("run:")) ? failed.text : null;

  return {
    proposal: current?.proposal ?? null,
    body: current?.body ?? null,
    changed: current ? changed : null,
    error,
    busy,
    runId,
    ask,
    yes,
    /** "Try 3 first" on the card: the same question, the first three rows */
    tryFirst: () => current && ask({ ...current.body, limit: TRY_FIRST }, current.key),
    notNow: () => {
      setAsked(null);
      setChanged(null);
    },
    /** "Run the rest": a proposal on the same run */
    askRest: (run: string) => ask({ run }, `run:${run}`),
  };
}

export function RunConfirm({
  proposal,
  noun,
  models = [],
  changed,
  busy,
  note,
  onRun,
  onTry,
  onNotNow,
}: {
  proposal: RunProposal;
  noun: (n: number) => string;
  /** model chips: the chips on in the Make box (their paid marks) */
  models?: readonly MakeModel[];
  /** the 409 sentence when okuro had to ask again */
  changed: string | null;
  busy?: boolean;
  /** what this run is, in one plain line (P5: Roll again's "new picks, new image seed") */
  note?: string;
  /** the yes, with the research chip's choice when the run researches */
  onRun: (research?: { search: string[]; deepen: boolean }) => void;
  onTry: () => void;
  onNotNow: () => void;
}) {
  const rest = proposal.first > 0;
  const canTry = !rest && proposal.count > TRY_FIRST;
  // the research chip (owner 2026-11-03): each phrase stored or new, ticks, research again
  const research = useResearchPick();
  const chip = proposal.research?.terms ? {
    terms: proposal.research.terms, auto: proposal.research.auto ?? true,
    where: proposal.research.where, ask: proposal.research.ask ?? null,
  } : null;
  const per = proposal.per_model ?? [];
  const several = per.length > 1;
  // the cost reads the chips' paid marks; without chips, a part with a price is paid
  const paidOf: MakeModel[] = models.length ? [...models] : per.filter((e) => e.price).map((e) => ({
    id: e.model, name: e.name, family: null, own: false, benched: false, paid: true, price: e.price,
  }));
  return (
    <section className="space-y-3 rounded-md border border-accent bg-surface-elevated p-4" aria-label="Ask first">
      {changed && <p className="text-sm text-warning" role="alert">{changed}</p>}
      <p className="text-sm font-medium text-fg">
        {rest ? `Make the rest — ${noun(proposal.count)}?` : `Make ${noun(proposal.count)}?`}
        {proposal.count < proposal.total && !rest && (
          <span className="font-normal text-fg-muted"> · the first {proposal.count} of {proposal.total}</span>
        )}
      </p>
      {note && <p className="text-sm text-fg">{note}</p>}
      <ul className="space-y-1 text-sm text-fg-muted">
        {several && <li>{promptsByModels(proposalPrompts(per) ?? 0, per.length, proposal.count, noun)}</li>}
        {/* the time and its basis as the server wrote them (over several models: the sum, one load each) */}
        <li>{timeWords(proposal.estimate)}</li>
        {per.length > 0 && <li>{costLine(paidOf, per)}</li>}
        <li>{translationWords(proposal.translations)}</li>
        {/* the file every row starts from, as the server read it: the same one on every row */}
        {(proposal.start ?? []).map((s) => (
          <li key={s.port} data-slot="run-start" className="break-words">
            <span className="text-fg">{s.sentence}</span> On every row.
          </li>
        ))}
        {proposal.camera && <CameraLines camera={proposal.camera} />}
        {settingsWords(proposal.options?.settings) && (
          <li data-slot="run-settings">
            <span className="text-fg">Settings: {settingsWords(proposal.options?.settings)}</span> On every row.
          </li>
        )}
        {proposal.research && (
          <li>
            {proposal.research.phrases.length
              ? `Looks up first: ${proposal.research.phrases.length} term${proposal.research.phrases.length === 1 ? "" : "s"} via ${proposal.research.where}`
              : "Looks up nothing new — every term is known already"}
            {proposal.research.known > 0 && proposal.research.phrases.length > 0
              ? ` · ${proposal.research.known} known already` : ""}
          </li>
        )}
        <li>
          {several ? recipeVersions(per) : recipeWords(proposal.recipe)}
          {rest ? " · the same seed and version as the first ones" : ""}
        </li>
      </ul>
      {chip ? (
        <ResearchChip view={chip} pick={research.pick} onPick={research.setPick} />
      ) : !!proposal.research?.phrases.length && (
        <ul className="flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-fg" aria-label="Looked up before writing">
          {proposal.research.phrases.map((p) => <li key={p}>{p}</li>)}
        </ul>
      )}
      {several && (
        <ul className="space-y-0.5 text-xs text-fg-muted" aria-label="Each model">
          {per.map((e) => <li key={e.model} className="break-words">{modelTimeLine(e)}</li>)}
        </ul>
      )}
      <div className="flex flex-wrap gap-2">
        <Button onClick={() => onRun(chip ? listResearchChoice(chip, research.pick) : undefined)}
          disabled={busy}>
          {busy ? <Loader2 className="animate-spin" aria-hidden="true" /> : <Play aria-hidden="true" />}
          Run {proposal.count}
        </Button>
        {canTry && (
          <Button variant="outline" onClick={onTry} disabled={busy}>
            Try {TRY_FIRST} first
          </Button>
        )}
        <Button variant="ghost" onClick={onNotNow} disabled={busy}>Not now</Button>
      </div>
    </section>
  );
}

const ACTIVE = new Set(["running", "paused"]);

const ROW_STATE: Record<string, string> = {
  pending: "words being written", queued: "waiting", running: "making", done: "done",
  failed: "could not be made", skipped: "skipped", cancelled: "cancelled",
};

/** Each picture of a running run: its words, where it stands, its progress. */
function RunRows({ rows }: { rows: RunRow[] }) {
  return (
    <ol className="w-full space-y-1" aria-label="Pictures in this run">
      {rows.map((r) => {
        const pct = r.state === "done" ? 100 : r.live?.pct ?? null;
        const said = r.state === "running" && r.live?.message ? r.live.message
          : ROW_STATE[r.state] ?? r.state;
        return (
          <li key={r.idx} className="grid grid-cols-[2rem_1fr_auto] items-center gap-2 text-xs">
            <span className="tabular-nums text-fg-subtle">{r.n ?? r.idx + 1}</span>
            <span className="min-w-0">
              <span className="block truncate text-fg" title={r.words}>{r.words}</span>
              <span className="block h-1 overflow-hidden rounded bg-border-subtle" aria-hidden>
                <span className={r.state === "failed" ? "block h-full bg-warning" : "block h-full bg-accent"}
                  style={{ width: `${pct ?? (r.state === "running" ? 5 : 0)}%` }} />
              </span>
            </span>
            <span className={r.state === "failed" ? "flex items-center gap-1 text-warning" : "text-fg-muted"}>
              {said}{pct != null && r.state === "running" ? ` · ${pct} %` : ""}
              {r.state === "failed" && (
                <ReasonBubble label={`Why picture ${r.idx + 1} could not be made`}>
                  <FailureReasons failed={[{ n: r.idx + 1, error: r.error }]}
                    title={`Why #${r.idx + 1} could not be made`} />
                </ReasonBubble>
              )}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

/** The run after the yes: how far it is, and "Run the rest" once it stopped.
 *  "Open in Made" opens THIS run's group (P5); without `onOpenMade` (inside
 *  the group itself) there is no such button. */
export function RunLine({
  runId,
  noun,
  busy,
  onRest,
  onOpenMade,
  openLabel = "Open in Made",
  rows = true,
}: {
  runId: string;
  noun: (n: number) => string;
  busy?: boolean;
  /** one line per asked row while it runs — off where the running-job bars
   *  show the rows (Make, J-F1) */
  rows?: boolean;
  onRest: (run: RunView) => void;
  /** opens the run's Made group, by its run id */
  onOpenMade?: (runId: string) => void;
  openLabel?: string;
}) {
  const q = useQuery({
    queryKey: ["prompt-sets", "run", runId],
    queryFn: () => promptSetsApi.run(runId),
    refetchInterval: (s) => (s.state.data && ACTIVE.has(s.state.data.state) ? 3000 : false),
  });
  const run = q.data;
  if (!run) return null;
  const made = run.states.done ?? 0;
  const failed = run.states.failed ?? 0;
  const left = run.total - run.count;
  const status =
    run.state === "running" ? `Making · ${made} of ${run.count} done`
      : run.state === "paused" ? `Paused for the quiet hours · ${made} of ${run.count} done`
        : run.state === "done" ? `${noun(made)} made`
          : run.state === "failed" ? `Stopped · ${made} of ${run.count} done`
            : run.state;
  const asked = run.rows.filter((r) => r.asked);
  const lost = run.rows.filter((r) => r.state === "failed").map((r) => ({ n: r.idx + 1, error: r.error }));
  return (
    <section className="flex flex-wrap items-center gap-3 rounded-md border border-border-subtle bg-surface-subtle px-3 py-2"
      aria-label="This run">
      <p className="flex min-w-0 flex-1 flex-wrap items-center gap-1 text-sm text-fg">
        {status}
        {failed > 0 && <span className="text-warning"> · {failed} could not be made</span>}
        {lost.length > 0 && (
          <ReasonBubble label={`Why ${lost.length} could not be made`}>
            <FailureReasons failed={lost}
              title={lost.length === 1 ? `Why #${lost[0]!.n} could not be made`
                : `Why ${lost.length} could not be made`} />
          </ReasonBubble>
        )}
      </p>
      {run.stage && (
        <p className="w-full text-xs text-fg-muted" role="status" aria-live="polite">{run.stage}</p>
      )}
      {run.options_line && (
        <p className="w-full text-xs text-fg-muted" data-slot="run-options">{run.options_line} · on every row</p>
      )}
      {rows && ACTIVE.has(run.state) && asked.length > 0 && <RunRows rows={asked} />}
      {!ACTIVE.has(run.state) && left > 0 && (
        <Button size="sm" onClick={() => onRest(run)} disabled={busy}>Run the rest ({left})</Button>
      )}
      {made > 0 && onOpenMade && (
        <Button variant="outline" size="sm" onClick={() => onOpenMade(run.id)}>{openLabel}</Button>
      )}
    </section>
  );
}
