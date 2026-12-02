// <!-- AGENT_HEADER
// role: code
// purpose: okuro-flow SYNC TOAST — a quiet strip that says the flow or its
//   linked report moved past the point where they last agreed, what changed,
//   and offers the one action: okuro brings them in step (in the chat panel,
//   visibly) — or "They match" to record that they already do.
// index: SyncToast
// AGENT_HEADER_END -->
import { X } from "lucide-react";

import { Button } from "@/components/ui/button";
import type { SyncPair } from "@/lib/api";
import { useCopresenceTarget } from "@/shell/chat/copresence";

import { summaryLines, toastTitle } from "./reconcile";
import "./artifact-reader.css";

export interface SyncToastProps {
  pair: SyncPair;
  /** the linked report's title (for the line) */
  reportTitle?: string | null;
  /** okuro is already on it (a reconcile turn is running) */
  working?: boolean;
  onReconcile: () => void;
  onMatch: () => void;
  onDismiss: () => void;
}

export function SyncToast({ pair, reportTitle, working = false, onReconcile, onMatch, onDismiss }: SyncToastProps) {
  const { ref: coToastRef } = useCopresenceTarget("ui:flow.sync-toast", "Flow and report out of step");
  const title = toastTitle(pair);
  if (!title) return null;
  const lines = summaryLines(pair);
  const action =
    pair.state === "flow-changed" ? "Update the report"
      : pair.state === "report-changed" ? "Update the flow"
        : pair.state === "anchors-broken" ? "Re-anchor"
          : "Bring them in step";
  return (
    <div
      ref={coToastRef}
      className="fd-sync-toast"
      role="status"
      aria-live="polite"
      data-state={pair.state}
      data-testid="fd-sync-toast"
      data-okuro-members="button"
    >
      <div className="fd-sync-head">
        <span className="fd-sync-title">{working ? "okuro is bringing them in step…" : title}</span>
        <button type="button" className="fd-sync-x" aria-label="Hide until the next change" title="Hide until the next change" onClick={onDismiss}>
          <X size={13} aria-hidden />
        </button>
      </div>
      {reportTitle && <div className="fd-sync-line fd-sync-report">{reportTitle}</div>}
      {lines.map((l) => (
        <div key={l} className="fd-sync-line">
          {l}
        </div>
      ))}
      {!working && (
        <div className="fd-sync-actions">
          <Button size="xs" onClick={onReconcile} data-testid="fd-sync-reconcile">
            {action} with okuro
          </Button>
          <Button size="xs" variant="ghost" onClick={onMatch} title="They already agree — record it">
            They match
          </Button>
        </div>
      )}
    </div>
  );
}
