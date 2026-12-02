/**
 * CancelledBanner — the top-of-detail surface for a CANCELLED task (F3).
 *
 * A cancelled task is closed: the backend refuses Retry, Resume, Continue,
 * approvals and overrides on it (state.revive_refusal), so this banner offers
 * none of them. Before, a cancelled task kept the halted banner's Retry, and
 * pressing it revived the task into a "Waiting on you" it could never leave
 * (task-20261004-090903).
 *
 * The one forward action is "Start again", offered only when the task came
 * from an onboarding request (`snapshot.start_again`): it opens a NEW request
 * from the same request data, and the onboarding consumer starts a fresh task
 * for it. This task stays as the record of the run that was stopped.
 *
 * Like a Try, a start needs the owner's "I have checked the licence myself"
 * (owner decision 776c7b47): the first POST answers 409 with the licence,
 * the banner shows it (tag, okuro's reading, link, disclaimer) and the
 * confirm posts again with `accept_licence: true`, which the server records
 * as evidence.
 */
import { useState } from "react";
import { Ban, RotateCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { startTask } from "@/lib/task-start";
import type { LicenceView } from "@/lib/models-api";
import type { SnapshotStartAgain } from "@/types/api";
import {
  CONFIRM_LABEL, LicenceSummary, licenceGate,
} from "@/components/models/licence-summary";

export interface StartAgainResult {
  ok: boolean;
  reused: boolean;
  from_request: string;
  request: { id: string; status: string; task_id?: string | null };
}

export function CancelledBanner({
  startAgain,
  onStarted,
}: {
  /** snapshot.start_again — null when there is no request to start over from. */
  startAgain?: SnapshotStartAgain | null;
  /** Called with the new (or already open) request after a successful start. */
  onStarted?: (res: StartAgainResult) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState<StartAgainResult | null>(null);
  const [licence, setLicence] = useState<LicenceView | null>(null);

  async function handleStartAgain(accept = false) {
    if (!startAgain || busy) return;
    setBusy(true);
    setError("");
    try {
      // The consumer starts the new task later: the toast opens now and is
      // matched by the new request's id (the consumer's start token).
      const res = await startTask(
        "Onboarding — started again",
        (headers) => api<StartAgainResult>(startAgain.endpoint, accept
          ? { method: startAgain.method, headers, body: JSON.stringify({ accept_licence: true }) }
          : { method: startAgain.method, headers }),
        {
          // The licence question is not a failed start.
          isNotAStart: (e) => licenceGate(e) !== null,
          link: (r) => ({
            taskId: r.request?.task_id,
            startIds: [r.request?.id],
            alreadyRunning: r.reused && r.request?.status !== "queued",
          }),
        },
      );
      setLicence(null);
      setDone(res);
      onStarted?.(res);
    } catch (e) {
      const gate = licenceGate(e);
      if (gate) setLicence(gate);
      else setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      data-testid="cancelled-banner"
      className="flex items-start gap-3 border-b-2 border-border bg-surface/60 px-10 py-3"
    >
      <Ban className="mt-0.5 h-4 w-4 shrink-0 text-fg-muted" aria-hidden="true" />
      <div className="min-w-0 flex-1 space-y-2">
        <div className="flex flex-wrap items-baseline gap-2">
          <span className="text-2xs font-bold case-label tracking-wider text-fg-muted">
            Cancelled
          </span>
          <span className="text-2xs text-fg-muted">
            This task was cancelled. A cancelled task stays closed — it cannot
            be retried or resumed. Your completed work is saved.
          </span>
        </div>

        {startAgain && !done && licence && (
          <div role="group" aria-label="Licence" data-testid="start-again-licence"
            className="space-y-2 rounded-md border border-warning bg-surface-subtle p-3">
            <p className="text-2xs font-medium text-fg">Check the licence yourself first</p>
            <LicenceSummary lic={licence} withReason />
            <div className="flex flex-wrap gap-2">
              <Button size="sm" className="text-2xs" disabled={busy || licence.state === "not_here"}
                onClick={() => handleStartAgain(true)}>
                {licence.confirm_label ?? CONFIRM_LABEL}
              </Button>
              <Button size="sm" variant="outline" className="text-2xs" onClick={() => setLicence(null)}>
                Cancel
              </Button>
            </div>
          </div>
        )}

        {startAgain && !done && !licence && (
          <div className="flex flex-wrap items-center gap-3">
            <Button
              size="sm"
              variant="outline"
              onClick={() => handleStartAgain()}
              disabled={busy}
              className="text-2xs"
              data-testid="start-again"
            >
              <RotateCw className="mr-1 h-3 w-3" aria-hidden="true" />
              {busy ? "Starting…" : startAgain.label || "Start again"}
            </Button>
            <p className="text-3xs text-tertiary">
              Opens a new run from the same request. This one stays as the
              record of what was stopped.
            </p>
          </div>
        )}

        {done && (
          <p className="text-2xs text-fg" data-testid="start-again-done">
            {done.reused
              ? `A run for this model is already open (${done.request.id}).`
              : `Started again as ${done.request.id} — queued. It starts as a new task.`}
          </p>
        )}

        {error && (
          <p className="text-2xs text-error" role="alert">
            Could not start again: {error}
          </p>
        )}
      </div>
    </div>
  );
}

export default CancelledBanner;
