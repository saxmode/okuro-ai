// <!-- AGENT_HEADER
// role: code
// purpose: okuro-studio runs on the server (S1-e). useStudioRun follows the
//   flow's run: a reopened page asks the server for the run that has not
//   ended (GET …/runs) and follows it, so closing the tab never stops a run
//   and coming back shows it live; it polls while the run goes (slower while
//   it waits for you), and reads a node's takes again when its state moves.
//   useNodeViews reads each Module node's takes. The verbs — Step (the next
//   node; no key: E2), Run to here (the selected node), Run all — each say
//   the server's estimate before it runs ("≈ 10 min · from your last runs", or
//   "not measured yet"; never a number of our own). WORKSPACE (S1, 2026-11-21):
//   Run all is the band's one primary action (RunAll); Step and Run to here sit
//   in the floating toolbar (RunBar); while a run goes, what it is doing and
//   Pause / Resume / Stop are one line over the canvas (RunLine). An estimate
//   sits in a slot of ONE width whatever its words (studio-desk.css .sws-est):
//   a late estimate never moves a neighbour. The slot shows the short part
//   (≈ 10 min); the rest of the sentence is in its title and stays readable to
//   a screen reader.
// index: RUN_KEY | NODE_KEY | useStudioRun | useNodeViews | RunBar | RunAll | RunLine
// AGENT_HEADER_END -->
import { useEffect, useRef, useState } from "react";
import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pause, Play, Square, StepForward, Workflow } from "lucide-react";
import { Button } from "@/components/ui/button";
import { scopeMark } from "@/lib/studio-flows-api";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { GLASS } from "./studio-desk";
import {
  estimateWords, holdWords, isOpen, needsResume, runRefusal, studioRunsApi,
  type FlowRun, type NodeView, type RunAction, type Targets,
} from "@/lib/studio-runs-api";

export const RUN_KEY = (flow: string | null, run: string | null) => ["studio", "run", flow, run] as const;
export const NODE_KEY = (flow: string | null, node?: string) =>
  (node === undefined ? ["studio", "node", flow] : ["studio", "node", flow, node]) as readonly unknown[];

const WHY_NOT_STARTED = "okuro could not start the run. Try again in a moment.";

/** The flow's run: the one this page started, else the one the server says
 *  has not ended. `start` / `anotherTake` / `control` answer null, or why not
 *  in plain words. */
export function useStudioRun(flowId: string | null) {
  const qc = useQueryClient();
  const [pick, setPick] = useState<{ flow: string; run: string } | null>(null);
  const active = useQuery({
    queryKey: ["studio", "run-active", flowId],
    queryFn: () => studioRunsApi.active(flowId!),
    enabled: !!flowId,
    retry: false,
  });
  const runId = pick && pick.flow === flowId ? pick.run : active.data?.id ?? null;
  const run = useQuery({
    queryKey: RUN_KEY(flowId, runId),
    queryFn: () => studioRunsApi.get(flowId!, runId!),
    enabled: !!flowId && !!runId,
    initialData: () => (active.data && active.data.id === runId ? active.data : undefined),
    refetchInterval: (q) => {
      const r = q.state.data;
      if (!isOpen(r)) return false;
      return r?.state === "parked" ? 5000 : 1500;
    },
  });

  // a node whose state moved: its takes are read again (a finished take is chosen on the server);
  // a run that ended: Made has its results
  const seen = useRef<Record<string, string>>({});
  const ended = useRef<string | null>(null);
  useEffect(() => {
    const r = run.data;
    if (!r || !flowId) return;
    if (!isOpen(r) && ended.current !== r.id) {
      ended.current = r.id;
      void qc.invalidateQueries({ queryKey: ["made"] });
    }
    for (const [id, n] of Object.entries(r.nodes)) {
      const sig = `${r.state}:${n.state}:${n.chosen ?? ""}`;
      if (seen.current[id] === sig) continue;
      seen.current[id] = sig;
      void qc.invalidateQueries({ queryKey: NODE_KEY(flowId, id) });
    }
  }, [run.data, flowId, qc]);

  const follow = (flow: string, r: FlowRun) => {
    qc.setQueryData(RUN_KEY(flow, r.id), r);
    setPick({ flow, run: r.id });
  };
  /** A refused verb. `busy` names the run that is going (S1-b 4fc04cdda): the
   *  page simply follows it, live — no error. Anything else says why. */
  const refused = (flow: string, e: unknown, same: () => boolean): string | null => {
    if (!same()) return null; // asked in another scope: nothing of it is kept
    const why = runRefusal(e);
    if (why?.code === "busy" && why.run) {
      setPick({ flow, run: why.run });
      return null;
    }
    return why?.message ?? WHY_NOT_STARTED;
  };

  // every answer is kept only if the isolation scope is still the one it was asked in
  const asked = async <T,>(call: () => Promise<T>): Promise<{ got: T } | null> => {
    const same = scopeMark();
    const got = await call();
    return same() ? { got } : null;
  };

  return {
    run: run.data ?? null,
    start: async (flow: string, targets: Targets): Promise<string | null> => {
      const same = scopeMark();
      try {
        const a = await asked(() => studioRunsApi.start(flow, targets));
        if (a) follow(flow, a.got);
        return null;
      } catch (e) {
        return refused(flow, e, same);
      }
    },
    anotherTake: async (flow: string, node: string): Promise<string | null> => {
      const same = scopeMark();
      try {
        const a = await asked(() => studioRunsApi.anotherTake(flow, node));
        if (a) follow(flow, a.got);
        return null;
      } catch (e) {
        return refused(flow, e, same);
      }
    },
    control: async (action: RunAction): Promise<string | null> => {
      const r = run.data;
      if (!flowId || !r) return null;
      try {
        const a = await asked(() => studioRunsApi.control(flowId, r.id, action));
        if (a) follow(flowId, a.got);
        return null;
      } catch (e) {
        void run.refetch();
        return runRefusal(e)?.message ?? "okuro could not be reached. Try again in a moment.";
      }
    },
  };
}

/** Each Module node's takes (undefined until read). */
export function useNodeViews(flowId: string | null, nodes: readonly string[]): Record<string, NodeView | undefined> {
  const got = useQueries({
    queries: nodes.map((id) => ({
      queryKey: NODE_KEY(flowId, id),
      queryFn: () => studioRunsApi.node(flowId!, id),
      enabled: !!flowId,
      retry: false,
    })),
  });
  const out: Record<string, NodeView | undefined> = {};
  nodes.forEach((id, i) => {
    out[id] = got[i]?.data;
  });
  return out;
}

function useEstimate(flowId: string | null, version: number, targets: Targets | null, on: boolean) {
  return useQuery({
    queryKey: ["studio", "estimate", flowId, version, targets === "all" ? "all" : targets?.join("\n") ?? ""],
    queryFn: () => studioRunsApi.estimate(flowId!, targets!),
    enabled: on && !!flowId && !!targets,
    retry: false,
    staleTime: 30_000,
  });
}

/** An estimate's words: the short part the slot shows, and the rest (its basis). */
function split(words: string): [string, string] {
  const at = words.startsWith("≈") ? words.indexOf(" · ") : -1;
  return at < 0 ? [words, ""] : [words.slice(0, at), words.slice(at)];
}

/** The estimate's slot — one width whatever the words (`.sws-est`). */
function Est({ label, words }: { label: string; words: string | null }) {
  const [short, rest] = split(words ?? "");
  return (
    <span className="sws-est type-small" aria-label={`${label}: how long`} title={words ?? undefined}>
      {short}{rest ? <span className="sr-only">{rest}</span> : null}
    </span>
  );
}

function Verb({ label, icon, onClick, disabled, words }: {
  label: string; icon: React.ReactNode; onClick: () => void; disabled: boolean;
  words: string | null;
}) {
  return (
    <div className="sws-verb">
      <Button variant="outline" size="sm" disabled={disabled} onClick={onClick}
        title={words ?? undefined}>
        {icon} <span className="sws-short">{label}</span>
      </Button>
      <Est label={label} words={words} />
    </div>
  );
}

function runLine(run: FlowRun): string {
  // parked, or waiting by itself (quiet window, GPU room): the run says why
  const waits = holdWords(run);
  if (waits) return waits;
  const nodes = Object.values(run.nodes);
  const made = nodes.filter((n) => n.state === "done" || n.state === "locked").length;
  if (run.state === "waiting") return "The run is starting…";
  if (run.state === "running") return `Running: ${made} of ${nodes.length} made`;
  if (run.state === "done") return "The run is done.";
  if (run.state === "cancelled") return "The run was stopped.";
  return "The run ended: some nodes did not finish.";
}

export interface RunBarProps {
  flowId: string | null;
  /** the stored version (estimates follow the saved flow) */
  version: number;
  run: FlowRun | null;
  /** the node Step makes next (null: nothing left · undefined: not known yet) */
  next: string | null | undefined;
  /** the selected Module node (Run to here) */
  selected: string | null;
  hasModules: boolean;
  /** a verb or control is under way */
  working: boolean;
  /** why a run of these targets cannot start (a Maker in it cannot run), or null */
  why?: (targets: Targets) => string | null;
  onRun: (targets: Targets) => void;
}

/** Step and Run to here, each with its estimate — in the floating toolbar. While a
 *  run goes they stay where they are, off (RunLine says what the run does). */
export function RunBar(p: RunBarProps) {
  const open = isOpen(p.run);
  const est = !open && !p.working;
  const step = useEstimate(p.flowId, p.version, p.next ? [p.next] : null, est);
  const here = useEstimate(p.flowId, p.version, p.selected ? [p.selected] : null, est);
  const words = (q: { data?: Parameters<typeof estimateWords>[0] }) => (p.flowId ? estimateWords(q.data) : null);
  // a verb that would run a Maker that cannot run is off, and says why
  const stepWhy = p.next ? p.why?.([p.next]) ?? null : null;
  const hereWhy = p.selected ? p.why?.([p.selected]) ?? null : null;
  return (
    <div className="sws-tools-group" role="group" aria-label="Run the flow">
      <Verb label="Step" icon={<StepForward />} disabled={open || p.working || !p.next || !!stepWhy}
        onClick={() => p.next && p.onRun([p.next])}
        words={open ? null : stepWhy ?? (p.next ? words(step) : p.next === null && p.hasModules ? "every node is made" : null)} />
      <Verb label="Run to here" icon={<Play />} disabled={open || p.working || !p.selected || !!hereWhy}
        onClick={() => p.selected && p.onRun([p.selected])}
        words={open ? null : hereWhy ?? (p.selected ? words(here) : "select a node first")} />
    </div>
  );
}

/** Run all — the band's one primary action, its estimate in a slot before it. */
export function RunAll(p: Omit<RunBarProps, "next" | "selected">) {
  const open = isOpen(p.run);
  const all = useEstimate(p.flowId, p.version, p.hasModules ? "all" : null, !open && !p.working);
  const allWhy = p.hasModules ? p.why?.("all") ?? null : null;
  const words = open ? null : allWhy ?? (p.hasModules && p.flowId ? estimateWords(all.data) : null);
  const { ref } = useCopresenceTarget("ui:studio.run-all", "Run all");
  return (
    <div className="sws-verb" role="group" aria-label="Run all">
      <Est label="Run all" words={words} />
      <Button ref={ref} size="sm" disabled={open || p.working || !p.hasModules || !!allWhy} title={words ?? undefined}
        onClick={() => p.onRun("all")}>
        <Workflow /> <span className="sws-short">Run all</span>
      </Button>
    </div>
  );
}

/** What the run does, with Pause / Resume / Stop while it goes — one line over the
 *  canvas, under Next. The buttons come first: the words after them may change. */
export function RunLine({ run, working, onControl }: {
  run: FlowRun | null;
  working: boolean;
  onControl: (action: "cancel" | "pause" | "resume") => void;
}) {
  if (!run) return null;
  const open = isOpen(run);
  return (
    <div className={`sws-pill sws-note type-small ${GLASS}`} role="group" aria-label="The run">
      {open ? (
        <>
          {/* Resume only for a run that waits for the user; one that goes on by itself
              (okuro updating, the quiet window, GPU room) offers Pause like a running one */}
          {needsResume(run) ? (
            <Button variant="outline" size="sm" disabled={working} onClick={() => onControl("resume")}>
              <Play /> Resume
            </Button>
          ) : (
            <Button variant="outline" size="sm" disabled={working} onClick={() => onControl("pause")}>
              <Pause /> Pause
            </Button>
          )}
          <Button variant="outline" size="sm" disabled={working} onClick={() => onControl("cancel")}>
            <Square /> Stop the run
          </Button>
        </>
      ) : null}
      <p role="status" aria-live="polite" aria-label="Run"
        className={open && needsResume(run) ? "text-warning" : open ? "text-fg" : "text-fg-muted"}>
        {runLine(run)}
      </p>
    </div>
  );
}
