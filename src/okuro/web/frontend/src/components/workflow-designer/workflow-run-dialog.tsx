// <!-- AGENT_HEADER
// role: code
// purpose: F5 — the designer's Run. A params form generated from the
//   workflow's declared {placeholders}, the run policy the run will get, and
//   POST /api/workflows/{id}/run — the same start the MCP tool and the
//   onboarding consumer use, so a run from here behaves like a run from there.
// AGENT_HEADER_END -->
import React from "react";

import { Button } from "@/components/ui/button";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  ApiError,
  type AutoApproveRisk,
  type WorkflowRunPolicyView,
  type WorkflowRunResponse,
} from "@/lib/api";

/** Plain words for each policy value — shared by the dialog and the
 *  Workflow panel's select, so both name a policy the same way. */
export const RUN_POLICY_LABEL: Record<AutoApproveRisk, string> = {
  none: "Ask before medium- and high-risk steps",
  medium: "Run medium-risk steps without asking",
  high: "Run every step without asking",
};

export const RUN_POLICY_SOURCE: Record<string, string> = {
  declared: "set on this workflow",
  shipped: "from the shipped definition",
  default: "the default",
};

export interface RunDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  workflowName: string;
  /** The {placeholders} the start will check — from GET /api/workflows/{id}. */
  params: string[];
  policy?: WorkflowRunPolicyView;
  /** Posts the run; resolves with the started task. */
  onRun: (params: Record<string, string>, title: string) => Promise<WorkflowRunResponse>;
  /** Called after a successful start (e.g. to open the task). */
  onStarted?: (res: WorkflowRunResponse) => void;
}

/** The refusal's own words. /run answers {error, missing?, reasons?}. */
function refusalText(e: unknown): string {
  if (e instanceof ApiError) {
    const d = (e.details as { detail?: { error?: string; missing?: string[]; reasons?: string[] } })
      ?.detail;
    if (d?.missing?.length) return `Needs a value for ${d.missing.map((m) => `{${m}}`).join(", ")}.`;
    if (d?.reasons?.length) return d.reasons.join("; ");
    return d?.error || e.message;
  }
  return e instanceof Error ? e.message : String(e);
}

export function WorkflowRunDialog({
  open,
  onOpenChange,
  workflowName,
  params,
  policy,
  onRun,
  onStarted,
}: RunDialogProps) {
  // CO-PRESENCE: the dialog's own Run starts the task — okuro's guide points at it, the user presses it.
  const { ref: coSubmit } = useCopresenceTarget("ui:workflows.run-confirm", "Run");
  const [values, setValues] = React.useState<Record<string, string>>({});
  const [title, setTitle] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState("");

  // A fresh form each time it opens: params may have changed since the last run.
  React.useEffect(() => {
    if (open) {
      setValues(Object.fromEntries(params.map((p) => [p, ""])));
      setTitle("");
      setError("");
    }
  }, [open, params]);

  const risk = policy?.auto_approve_risk ?? "none";

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const res = await onRun(values, title.trim());
      onStarted?.(res);
      onOpenChange(false);
    } catch (err) {
      setError(refusalText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg" data-testid="wf-run-dialog">
        <DialogHeader>
          <DialogTitle>Run “{workflowName}”</DialogTitle>
          <DialogDescription>
            Starts a task from this workflow — the same start the onboarding
            consumer and the MCP tool use.
          </DialogDescription>
        </DialogHeader>
        <form className="space-y-3" onSubmit={submit}>
          {params.length === 0 ? (
            <p className="text-xs text-fg-muted">This workflow takes no parameters.</p>
          ) : (
            params.map((p) => (
              <label key={p} className="block space-y-1">
                <span className="font-mono text-2xs text-fg-muted">{`{${p}}`}</span>
                <input
                  className="w-full rounded border border-border bg-surface px-2 py-1.5 text-sm text-fg"
                  aria-label={p}
                  value={values[p] ?? ""}
                  onChange={(e) => setValues((v) => ({ ...v, [p]: e.target.value }))}
                />
              </label>
            ))
          )}
          <label className="block space-y-1">
            <span className="text-2xs text-fg-muted">Task title (optional)</span>
            <input
              className="w-full rounded border border-border bg-surface px-2 py-1.5 text-sm text-fg"
              aria-label="Task title"
              placeholder={`Workflow run: ${workflowName}`}
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
          </label>
          <div className="rounded border border-border bg-surface/60 px-2 py-1.5 text-2xs text-fg-muted"
               data-testid="wf-run-policy">
            {policy?.error ? (
              <span className="text-error">Run policy is invalid: {policy.error}</span>
            ) : (
              <>
                <span className="font-semibold text-fg">Run policy:</span>{" "}
                {RUN_POLICY_LABEL[risk]} ({RUN_POLICY_SOURCE[policy?.source ?? "default"]}).
                Decision gates always stop for you.
              </>
            )}
          </div>
          {error && (
            <p className="text-2xs text-error" role="alert">
              {error}
            </p>
          )}
          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" size="sm" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button ref={coSubmit} type="submit" size="sm" disabled={busy} data-testid="wf-run-submit">
              {busy ? "Starting…" : "Run"}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
