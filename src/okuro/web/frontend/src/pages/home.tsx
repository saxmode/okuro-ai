import { Link } from "react-router";
import { useEffect, useState } from "react";
import { useTasks, useSystemStatus } from "@/hooks/use-tasks";
import { useDashboardBrain } from "@/hooks/use-dashboard";
import type { LiveAgent } from "@/hooks/use-activity-stream";
import { useShellPulse } from "@/shell/components/PulseData";
import { formatAge, shortId, displayAgent } from "@/lib/format";
import type { TaskSummary } from "@/types/api";
import { EmptyState } from "@/components/ui/empty-state";
import { WelcomePanel } from "@/components/dashboard/welcome-panel";
import { NeedsYouStrip, useDecisions } from "@/components/inbox/NeedsYouStrip";
import { RowGroups } from "@/components/ui/row-groups";
import { parseApiDate } from "@/lib/format";

const LAST_VISIT_KEY = "okuro-last-visit";

/**
 * `path` IS GONE (S8). It was stamped as `"/"`, which stopped being this
 * leaf's address when it became `/start/now`, and nothing has ever read the
 * field — the deltas below are computed from `counts` alone. A key that
 * outlives its last reader is the shape three post-p10 defects had, and a key
 * that outlives its last reader while ALSO holding a stale address is worse:
 * the first thing to read it would read a wrong answer.
 */
interface LastVisit {
  at: string;
  counts?: {
    memory: number;
    progress: number;
    sessions: number;
  };
}

function loadLastVisit(): LastVisit | null {
  try {
    const raw = localStorage.getItem(LAST_VISIT_KEY);
    return raw ? (JSON.parse(raw) as LastVisit) : null;
  } catch {
    return null;
  }
}

function saveLastVisit(v: LastVisit) {
  try {
    localStorage.setItem(LAST_VISIT_KEY, JSON.stringify(v));
  } catch {
    /* ignore */
  }
}

/**
 * / — the "Now" page. Answer three questions in <3 seconds each:
 *  1) Are my agents working right now?
 *  2) What needs me?
 *  3) Is anything broken?
 *
 * No 2×2 grid. One narrative sentence. Two focal zones. One resume anchor.
 */
export function HomePage() {
  const { data: status } = useSystemStatus();
  const { data: tasksData } = useTasks({ limit: 20 });
  const { data: brain } = useDashboardBrain();
  const { activeRoles, liveAgents, activity, connected } = useShellPulse();
  const [previousVisit] = useState(() => loadLastVisit());

  // Persist this visit after first paint so `previousVisit` reflects the
  // *previous* session's counts, not the one we just rendered.
  useEffect(() => {
    if (!brain) return;
    saveLastVisit({
      at: new Date().toISOString(),
      counts: {
        memory: brain.memory.length,
        progress: brain.progress.length,
        sessions: brain.sessions.length,
      },
    });
  }, [brain]);

  const activeTasks = (tasksData?.tasks ?? []).filter(
    (t) => t.status === "active" || t.status === "planning",
  );
  const recentTasks = (tasksData?.tasks ?? [])
    .filter((t) => t.status !== "active" && t.status !== "planning")
    .slice(0, 5);

  // Stale thoughts: open, older than 3 days
  const threeDaysAgoMs = Date.now() - 3 * 24 * 60 * 60 * 1000;
  const staleThoughts = (brain?.thoughts ?? []).filter((t) => {
    if (t.status !== "open") return false;
    const ts = parseApiDate(t.created_at).getTime();
    return !isNaN(ts) && ts < threeDaysAgoMs;
  });

  // Counts delta since last visit (only meaningful if we have prior counts)
  const sinceCounts = previousVisit?.counts
    ? {
        memory: Math.max(0, (brain?.memory.length ?? 0) - previousVisit.counts.memory),
        progress: Math.max(0, (brain?.progress.length ?? 0) - previousVisit.counts.progress),
        sessions: Math.max(0, (brain?.sessions.length ?? 0) - previousVisit.counts.sessions),
      }
    : null;

  // Live-agent count comes from the new agents layer (heartbeat-based),
  // NOT from `sessions.ended_at IS NULL` which silently dropped CLIs every
  // time they called session_report. activeRoles (orchestrator-task scope)
  // is kept as a supplement for roles that don't surface as their own agent.
  const agentsRunning = liveAgents.length;
  const callsPerMin = activity?.calls ?? 0;

  const { decisions, gates, isLoading: decisionsLoading } = useDecisions();

  /* PAGE PLAN — Now on the Inbox's parts (owner, 2026-11-21, option A).
   *   lead      what needs a decision, then who is working   type-body
   *   coverage  activity counts + system status              type-small
   *   groups    Needs a decision (top 5, gates first, + more in Inbox) ·
   *             Working now · Resume — RowGroups, two-line rows, one column,
   *             decisions first. Before/after: okuro-now-2026-11-21. */
  const liveRows = [
    ...liveAgents.map((a) => ({ key: a.id, agent: a, role: undefined as string | undefined })),
    ...activeRoles
      .filter((r) => !liveAgents.some((a) => a.provider === r))
      .map((role) => ({ key: `role:${role}`, agent: undefined, role })),
  ];
  const lastTask = recentTasks[0];

  return (
    <div className="page-shell space-y-8">
      <WelcomePanel />
      <NarrativeHeader
        decisions={decisionsLoading ? null : decisions.length}
        gates={gates}
        agentsRunning={agentsRunning}
        callsPerMin={callsPerMin}
        activeTasks={activeTasks.length}
        staleThoughts={staleThoughts.length}
        connected={connected}
        status={status ? `${status.tasks_count} tasks · ${status.tools_count} tools · up ${formatUptime(status.uptime_seconds)}` : null}
      />

      {/* `min-w-0`: a live agent's hint is an arbitrary sentence; a track sized
          by min-content once pushed the pane to 1072px inside 728 (S3). */}
      <section className="min-w-0">
        <NeedsYouStrip asks="decide" />
      </section>

      <section className="min-w-0">
        {liveRows.length === 0 ? (
          <EmptyState title="No agents running" description="Nothing is running. Start a task, or wait for a scheduled one." />
        ) : (
          <RowGroups
            groups={[{ key: "working", label: "Working now", meta: liveRows.length === 1 ? "1 agent" : `${liveRows.length} agents`, items: liveRows }]}
            renderItem={(r) => <LiveAgentRow key={r.key} agent={r.agent} roleOnly={r.role} />}
          />
        )}
      </section>

      {(previousVisit || lastTask) && (
        <section className="min-w-0">
          <RowGroups
            groups={[
              {
                key: "resume",
                label: "Resume",
                meta: lastTask ? "last task" : undefined,
                items: lastTask ? [lastTask] : [],
                footer: <SinceLastVisit sinceCounts={sinceCounts} />,
              },
            ]}
            renderItem={(t) => <ResumeRow key={t.id} task={t} />}
          />
        </section>
      )}
    </div>
  );
}

/**
 * R1 (86b8f1f0) — WHAT IS LEFT OF THIS AFTER THE TITLE WENT.
 *
 * It used to be a `PageHeader`: `<h1>Now</h1>` plus a live sentence. The shell
 * renders `<h1 class="c-title">Now</h1>` above this pane, and on NOW the
 * duplication was literal — START's topic sentence is "Start with okuro now"
 * and the leaf is "NOW". So the h1 is gone and only the sentence remains.
 *
 * The SENTENCE IS NOT A SUBTITLE and that is why it survived the cut: it is
 * assembled from four live counts and degrades to "Connecting to orchestrator…"
 * while the socket is down, so it is the page's only statement of whether
 * anything is running. A title removal that took it with it would have deleted
 * content, not chrome.
 */
function NarrativeHeader({
  decisions,
  gates,
  agentsRunning,
  callsPerMin,
  activeTasks,
  staleThoughts,
  connected,
  status,
}: {
  /** null while the inbox has not answered */
  decisions: number | null;
  gates: number;
  agentsRunning: number;
  callsPerMin: number;
  activeTasks: number;
  staleThoughts: number;
  connected: boolean;
  status: string | null;
}) {
  // THE LEAD ANSWERS "WHAT NEEDS ME?" FIRST (owner, 2026-11-21, option A),
  // then who is working; the activity counts and the system status are the
  // coverage line under it. While the socket is down the coverage line says
  // so — it is still the page's only statement of whether anything runs.
  const lead: string[] = [];
  if (decisions != null) {
    lead.push(
      decisions === 0
        ? "Nothing needs a decision from you."
        : `${decisions === 1 ? "1 item needs" : `${decisions} items need`} a decision from you${
            gates > 0 ? ` — ${gates === 1 ? "1 gate blocks" : `${gates} gates block`} a run` : ""
          }.`,
    );
  }
  if (connected) {
    lead.push(
      agentsRunning === 0 ? "No agent is working." : agentsRunning === 1 ? "1 agent is working." : `${agentsRunning} agents are working.`,
    );
  }

  const facts: string[] = [];
  if (!connected) facts.push("Connecting to okuro…");
  if (connected && callsPerMin > 0)
    facts.push(callsPerMin === 1 ? "1 agent step in the last minute" : `${callsPerMin} agent steps in the last minute`);
  if (activeTasks > 0) facts.push(activeTasks === 1 ? "1 active task" : `${activeTasks} active tasks`);
  if (staleThoughts > 0)
    facts.push(staleThoughts === 1 ? "1 idea not looked at for a while" : `${staleThoughts} ideas not looked at for a while`);
  if (status) facts.push(status);

  return (
    <div className="flex flex-col gap-1">
      {lead.length > 0 && (
        <p className="type-body text-fg-muted max-w-[var(--prose-max)]" data-testid="now-lead">
          {lead.join(" ")}
        </p>
      )}
      {facts.length > 0 && <p className="type-small text-fg-muted">{facts.join(" · ")}</p>}
    </div>
  );
}

/** A working agent as a collection row: who and what on line 1 (lead role),
 *  the project on line 2 (small role). The process id stays a hover detail. */
function LiveAgentRow({ agent, roleOnly }: { agent?: LiveAgent; roleOnly?: string }) {
  const label = agent ? displayAgent(agent.provider) : (roleOnly ?? "agent");
  const hint = agent?.current_task_hint;
  const project = agent?.current_project;
  return (
    <div className="flex items-center gap-3 border-b border-border-subtle px-2 py-3">
      <span aria-hidden="true" className="h-1.5 w-1.5 shrink-0 rounded-full bg-accent motion-safe:animate-pulse" />
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <span
          className="type-lead line-clamp-2 text-fg"
          title={agent?.pid ? `process ${agent.pid}` : undefined}
        >
          {label}
          {hint ? ` — ${hint}` : ""}
        </span>
        <span className="type-small text-fg-muted">{[project, hint ? null : "idle"].filter(Boolean).join(" · ") || "—"}</span>
      </div>
    </div>
  );
}

/** The last task as a collection row: what it was (lead), its id and age (small). */
function ResumeRow({ task }: { task: TaskSummary }) {
  return (
    <div className="flex flex-col gap-1 border-b border-border-subtle px-2 py-3">
      <span className="type-lead line-clamp-2 text-fg">{task.description}</span>
      <span className="type-small text-fg-muted">
        {/* `/work/tasks/{id}`, not `/work/{id}` (S8) — home.test.tsx asserts
            the rendered href. */}
        <Link to={`/work/tasks/${task.id}`} className="text-accent hover:underline">
          {shortId(task.id)}
        </Link>{" "}
        · {formatAge(task.created_at)}
      </span>
    </div>
  );
}

function SinceLastVisit({
  sinceCounts,
}: {
  sinceCounts: { memory: number; progress: number; sessions: number } | null;
}) {
  if (!sinceCounts) return null;
  const parts: string[] = [];
  if (sinceCounts.memory > 0) parts.push(sinceCounts.memory === 1 ? "1 new memory" : `${sinceCounts.memory} new memories`);
  if (sinceCounts.progress > 0)
    parts.push(sinceCounts.progress === 1 ? "1 new progress entry" : `${sinceCounts.progress} new progress entries`);
  if (sinceCounts.sessions > 0) parts.push(sinceCounts.sessions === 1 ? "1 new session" : `${sinceCounts.sessions} new sessions`);
  if (parts.length === 0) return null;
  return <p className="type-small py-2 text-fg-muted">Since your last visit: {parts.join(" · ")}</p>;
}

function formatUptime(seconds: number): string {
  if (seconds < 3600) return `${Math.round(seconds / 60)}m`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)}h`;
  return `${Math.round(seconds / 86400)}d`;
}
