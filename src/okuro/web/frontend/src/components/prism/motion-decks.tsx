// <!-- AGENT_HEADER
// role: code
// purpose: The "Motion decks" section of the /prism page — every okuro.stage run with a
//   built deck: title, reader, size, render gates and fact-check state per deck. A tile
//   opens the deck by its real URL (openStageDeck: OS browser in the desktop app, a new tab in
//   a browser), Script the same with #script, Sheet (a PNG) through previewApi.openResult.
//   A deck still being made (a launched run) shows its brief, the phase the agent is in and
//   its task's state; it opens the task. ELEMENT MODE (owner 2026-11-27): a built tile carries no
//   buttons — a click still opens the deck and picks the tile; the gallery's Dock comes to it with
//   motionDeckFunctions (Script · Sheet).
// AGENT_HEADER_END -->
import { AlertTriangle, CheckCircle2, CircleDashed, FileText, Film, Images, Loader2, XCircle } from "lucide-react";
import { useMemo } from "react";

import { dockRow, type DockItem } from "@/components/ui/dock";
import { previewApi } from "@/lib/api";
import { openStageDeck, prismStageApi, type StageDeck, type StagePhase, type StageRun } from "@/lib/prism-api";
import { errorParts } from "@/lib/error-toast";

/** Report a failed open instead of failing silently. */
async function attempt(open: () => Promise<void>) {
  try {
    await open();
  } catch (e) {
    window.alert(`Could not open: ${errorParts(e).message}`);
  }
}

function Gate({ d }: { d: StageDeck }) {
  if (d.gates_passed === null)
    return (
      <span className="flex items-center gap-1 text-tertiary" title="never render-checked">
        <CircleDashed size={12} /> not checked
      </span>
    );
  return d.gates_passed ? (
    <span className="flex items-center gap-1 text-accent" title="every render gate at zero, beat sheet unchanged">
      <CheckCircle2 size={12} /> gates pass
    </span>
  ) : (
    <span className="flex items-center gap-1 text-error" title="at least one render gate failed">
      <XCircle size={12} /> gates fail
    </span>
  );
}

function factLine(d: StageDeck): string {
  if (!d.factcheck_rounds) return "fact check: none recorded";
  const open = d.open_flags ? ` · ${d.open_flags} open` : " · 0 open";
  return `fact check: ${d.factcheck_rounds} round${d.factcheck_rounds === 1 ? "" : "s"}${open}`;
}

const PHASE_WORDS: Record<StagePhase, string> = {
  research: "researching the topic",
  facts: "numbering the facts",
  reader: "reading the reader",
  beats: "writing the beat sheet",
  scenes: "authoring the scenes",
  check: "render check",
  factcheck: "fact check",
  rulings: "ruling on flags",
  done: "done",
};

/** Task states that will not move on by themselves (orchestrator VALID_TASK_STATUSES). */
const HALTED = new Set(["failed", "halted", "blocked", "stopped", "completed_partial"]);
const WAITING = new Set(["waiting_user", "awaiting_decision"]);

/** What a deck in a launched run is doing now, in words, and whether it still moves. */
export function progressLine(run: StageRun, d: StageDeck): { text: string; moving: boolean; halted: boolean } {
  const status = run.task?.status ?? "";
  if (HALTED.has(status)) return { text: `stopped at: ${PHASE_WORDS[d.phase]}`, moving: false, halted: true };
  if (WAITING.has(status)) return { text: `waiting for you · ${PHASE_WORDS[d.phase]}`, moving: false, halted: true };
  if (status === "done")
    return { text: d.built ? "done" : `ended without a deck · ${PHASE_WORDS[d.phase]}`, moving: false, halted: !d.built };
  return { text: PHASE_WORDS[d.phase], moving: true, halted: false };
}

function InProgress({ run, d, onOpenTask }: { run: StageRun; d: StageDeck; onOpenTask?: (url: string) => void }) {
  const p = progressLine(run, d);
  const url = run.task?.url;
  return (
    <div
      onClick={() => url && onOpenTask?.(url)}
      className="flex cursor-pointer flex-col gap-2 rounded-lg border border-dashed border-border p-3 hover:border-accent/60"
      title="being made — open the task"
    >
      <div className="flex h-24 flex-col justify-center gap-1 rounded-md border border-border bg-surface-subtle p-3">
        <div className="line-clamp-3 text-sm leading-snug text-fg">{run.brief || d.title}</div>
        <div className="line-clamp-1 text-[11px] text-tertiary">for {d.reader_name}</div>
      </div>
      <div className={`flex items-center gap-1 text-[11px] ${p.halted ? "text-error" : "text-tertiary"}`}>
        {p.moving ? <Loader2 size={12} className="animate-spin" /> : p.halted ? <AlertTriangle size={12} /> : null}
        {p.text}
      </div>
    </div>
  );
}

/** A built tile's Dock key in the gallery (unique per run + reader). */
export const motionDeckKey = (run: StageRun, d: StageDeck) => `motion:${run.run_id}/${d.reader}`;

/** A built motion deck's functions in the gallery's Dock (the tile itself opens the deck): Script —
 *  the full speaker script with the why of every scene; Sheet — every rest point as one contact sheet. */
export function motionDeckFunctions(run: StageRun, d: StageDeck, member?: string): DockItem[] {
  return [
    { id: "el:script", icon: FileText, label: "Script — the speaker script with the why of every scene", member,
      onSelect: () => void attempt(() => openStageDeck(prismStageApi.deckPath(run.run_id, d.reader), "#script")) },
    ...(d.has_sheet ? [{ id: "el:sheet", icon: Images, label: "Sheet — every rest point as one contact sheet", member,
      onSelect: () => void attempt(() => previewApi.openResult(prismStageApi.sheetPath(run.run_id, d.reader, "rest"))) }] : []),
  ];
}

/** The tiles a search leaves: one per deck, built or being made. The gallery owns the fetch and uses this
 *  for its empty state, so the section never decides its own mounting (that looped). */
export function motionTiles(runs: StageRun[], search: string): { run: StageRun; d: StageDeck }[] {
  const q = search.trim().toLowerCase();
  const all = runs.flatMap((r) => r.decks.map((d) => ({ run: r, d })));
  return q
    ? all.filter(
        ({ run, d }) =>
          d.title.toLowerCase().includes(q) ||
          d.reader_name.toLowerCase().includes(q) ||
          run.label.toLowerCase().includes(q) ||
          (run.brief ?? "").toLowerCase().includes(q),
      )
    : all;
}

export function MotionDecks({
  runs,
  search,
  onOpenTask,
}: {
  runs: StageRun[];
  search: string;
  /** Open a launched run's task page (the gallery owns navigation). */
  onOpenTask?: (url: string) => void;
}) {
  const tiles = useMemo(() => motionTiles(runs, search), [runs, search]);
  if (tiles.length === 0) return null;
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center gap-1.5 text-xs font-semibold text-tertiary">
        <Film size={13} /> Motion decks · presenter-paced
      </div>
      <div className="grid grid-cols-[repeat(auto-fill,minmax(240px,1fr))] gap-3">
        {tiles.map(({ run, d }) =>
          !d.built ? (
            <InProgress key={`${run.run_id}/${d.reader}`} run={run} d={d} onOpenTask={onOpenTask} />
          ) : (
          <div
            key={`${run.run_id}/${d.reader}`}
            {...dockRow(motionDeckKey(run, d), { onOpen: () => void attempt(() => openStageDeck(prismStageApi.deckPath(run.run_id, d.reader))), shape: "tile" })}
            className="flex cursor-pointer flex-col gap-2 rounded-lg border border-border p-3 hover:border-accent/60"
            title="open the deck (F full screen · → next · P presenter view · S script · I why)"
          >
            <div className="flex h-24 flex-col justify-center gap-1 rounded-md border border-accent/30 bg-accent/5 p-3">
              <div className="line-clamp-3 text-sm font-semibold leading-snug text-accent">{d.title}</div>
              <div className="line-clamp-1 text-[11px] text-tertiary">
                for {d.reader_name}
                {d.lang ? ` · ${d.lang.toUpperCase()}` : ""}
              </div>
            </div>
            <div className="flex items-center justify-between text-[11px] text-tertiary">
              <Gate d={d} />
              <span>
                {d.scenes != null ? `${d.scenes} scenes · ` : ""}
                {d.clicks ?? "?"} clicks
              </span>
            </div>
            <div className="text-[11px] text-tertiary">{factLine(d)}</div>
            {run.task && progressLine(run, d).moving && d.phase !== "done" && (
              <div className="flex items-center gap-1 text-[11px] text-tertiary">
                <Loader2 size={11} className="animate-spin" /> still working: {PHASE_WORDS[d.phase]}
              </div>
            )}
            {run.label && (
              <span className="w-fit rounded-full border border-border px-1.5 py-0.5 text-[10px] text-tertiary">
                {run.label}
              </span>
            )}
          </div>
          ),
        )}
      </div>
    </div>
  );
}
