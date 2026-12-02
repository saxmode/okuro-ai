// <!-- AGENT_HEADER
// role: code
// purpose: What is out of order in okuro right now — the client half of
//   GET /api/health/alerts (okuro.system.health_alerts). Pure merge logic plus
//   the two fetches; the bottom-right bell and its panel render it
//   (components/system-health.tsx).
// index: HealthAlert | HealthTriage | fetchPublicHealth | fetchHealthAlerts | mergeAlerts |
//   worstSeverity | isMuted | activeAlerts | countedAlerts | mutedAlerts | agentRunning |
//   triageAlert
// AGENT_HEADER_END -->
import { api } from "@/lib/api";

/** One CAUSE, never one symptom — the server already grouped them. */
export interface HealthAlert {
  key: string;
  /** info = worth knowing, nothing is wrong (okuro.system.health_alerts.Severity):
   *  listed in the panel in the info colour, never in the bell's count. */
  severity: "error" | "warning" | "info";
  title: string;
  /** the one action that fixes it */
  fix: string;
  detail: string;
  count: number;
  items: string[];
  href: string | null;
  /** The owner's decision on this cause (okuro.system.health_triage). Absent
   *  on the client-only causes (unreachable, keyring) and when triage failed. */
  triage?: HealthTriage;
}

export type TriageState = "open" | "hidden" | "snoozed" | "fixing";

export interface HealthTriage {
  state: TriageState;
  signal_id?: string;
  /** why it is hidden */
  reason?: string;
  /** snoozed until (ISO), or "change" = until the cause itself changes */
  until?: string;
  todo?: { id: string; title: string | null; status: string | null };
  agent?: HealthAgent;
  /** why the last decision on it ended (resurfaced, snooze ended, …) */
  note?: string;
}

/** The orchestrator task working a cause (Ask an agent). */
export interface HealthAgent {
  task_id: string;
  status: string;
  /** present while the run waits for the owner's plan approval */
  gate?: { id: string; prompt: string; options: { id: string; label: string }[] };
  plan?: { phase: string; steps: { id: string; risk: string; description: string }[] }[];
  /** the plan gate's answer once given: "approve" | "reject" */
  plan_decision?: string;
  /** waiting for the owner on something else (a step's approval, …) */
  waiting?: string;
}

export interface HealthAlertsBody {
  status: "ok" | "degraded";
  alerts: HealthAlert[];
  checked_at: string;
}

export interface SecretsState {
  locked: boolean;
  state: string;
  hint: string;
}

/** The public /api/health — the only route that answers while secrets are
 *  locked, and the only way to tell "okuro is down" from "okuro is fine". */
export interface PublicHealth {
  reachable: boolean;
  secrets: SecretsState | null;
}

/**
 * Raw fetch, not `api()`: `api()` first asks /api/auth/token, which is the
 * very call that 503s while the keyring is locked.
 */
async function probeOnce(): Promise<PublicHealth> {
  try {
    const res = await fetch("/api/health");
    if (!res.ok) return { reachable: false, secrets: null };
    const body = (await res.json()) as { secrets?: SecretsState };
    return { reachable: true, secrets: body.secrets ?? null };
  } catch {
    return { reachable: false, secrets: null };
  }
}

/** How long a failed probe waits before the one confirming retry. */
export const UNREACHABLE_CONFIRM_MS = 5_000;

/**
 * "Not answering" is CONFIRMED by a second probe before it is believed.
 * Measured on the live deploy 2026-10-05 19:00: the first page load after the
 * deploy saw every /api/* fetch fail at once with net::ERR_FAILED at ~390 ms,
 * and a probe ~10 s later answered 200 (exact recovery time unmeasured, so the
 * retry waits 5 s rather than a guess at the minimum). One failed probe raised a red "okuro is not
 * answering" toast for a server that was up — the false alarm that teaches
 * the reader to ignore the channel.
 */
export async function fetchPublicHealth(confirmMs = UNREACHABLE_CONFIRM_MS): Promise<PublicHealth> {
  const first = await probeOnce();
  if (first.reachable) return first;
  await new Promise((r) => setTimeout(r, confirmMs));
  return probeOnce();
}

export function fetchHealthAlerts(): Promise<HealthAlertsBody> {
  return api<HealthAlertsBody>("/api/health/alerts");
}

/** "Secrets locked — run: <cmd>" -> ["Secrets locked", "<cmd>"]. Same split
 *  as the server's keyring alert, so both paths read identically. */
function splitHint(hint: string): [string, string] {
  const at = hint.indexOf(" — ");
  if (at < 0) return [hint || "OS keyring locked", "Unlock the OS keyring"];
  const fix = hint.slice(at + 3);
  return [hint.slice(0, at), fix.startsWith("run: ") ? fix.slice(5) : fix];
}

/**
 * The alerts the UI shows. The server's list is the authority; two causes
 * can only be seen from here, because while they hold the server's list is
 * unreachable:
 *   - okuro itself not answering            -> one "unreachable" alert
 *   - secrets locked (every gated route 503s) -> the keyring alert, from the
 *     public probe's hint
 */
export function mergeAlerts(pub: PublicHealth | undefined, body: HealthAlertsBody | undefined): HealthAlert[] {
  if (pub && !pub.reachable) {
    return [{
      key: "unreachable",
      severity: "error",
      title: "okuro is not answering",
      fix: "systemctl --user restart okuro-orchestrator",
      detail: "The web UI cannot reach okuro's server. Nothing on this page is current.",
      count: 1,
      items: [],
      href: null,
    }];
  }
  const alerts = [...(body?.alerts ?? [])];
  if (pub?.secrets?.locked && !alerts.some((a) => a.key === "keyring")) {
    const [title, fix] = splitHint(pub.secrets.hint);
    alerts.unshift({
      key: "keyring",
      severity: "error",
      title,
      fix,
      detail: "okuro cannot read its secrets: the web API, repo sync and every "
        + "credentialed tool are blocked. It recovers by itself once unlocked.",
      count: 1,
      items: [],
      href: null,
    });
  }
  return alerts;
}

/** The worst of what the bell COUNTS — info never colours it. */
export function worstSeverity(alerts: HealthAlert[]): "error" | "warning" | null {
  const counted = alerts.filter((a) => a.severity !== "info");
  if (counted.some((a) => a.severity === "error")) return "error";
  return counted.length ? "warning" : null;
}

/** Hidden and snoozed causes: listed under Hidden, never in the count. */
export function isMuted(a: HealthAlert): boolean {
  const s = a.triage?.state;
  return s === "hidden" || s === "snoozed";
}

export function activeAlerts(alerts: HealthAlert[]): HealthAlert[] {
  return alerts.filter((a) => !isMuted(a));
}

/** What the bell's count shows: active causes that are wrong — not info. */
export function countedAlerts(alerts: HealthAlert[]): HealthAlert[] {
  return activeAlerts(alerts).filter((a) => a.severity !== "info");
}

export function mutedAlerts(alerts: HealthAlert[]): HealthAlert[] {
  return alerts.filter(isMuted);
}

/** okuro.orchestrator.state.TERMINAL_TASK_STATUSES */
const TASK_ENDED = new Set(["done", "failed", "halted", "completed_partial", "stopped"]);

/** An agent is on it: one at a time per cause (the todo's lease). */
export function agentRunning(a: HealthAlert): boolean {
  const agent = a.triage?.agent;
  return !!agent && !TASK_ENDED.has(agent.status);
}

export type TriageAction = "hide" | "snooze" | "restore" | "fix" | "agent" | "plan";

export interface TriageBody {
  key: string;
  reason?: string;
  snooze?: "1h" | "1d" | "change";
  seconds?: number;
  /** action "plan": the answer to the agent's plan */
  decision?: "approve" | "reject";
}

export function triageAlert(action: TriageAction, body: TriageBody): Promise<Record<string, unknown>> {
  return api(`/api/health/triage/${action}`, { method: "POST", body: JSON.stringify(body) });
}
