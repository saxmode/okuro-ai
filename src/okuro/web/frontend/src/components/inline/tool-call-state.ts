// SPDX-License-Identifier: Apache-2.0
/**
 * A tool call's STATE helpers, shared by the full card (`tool-card.tsx`) and
 * the compact transcript line (`tool-line.tsx`): whose server ran it, and the
 * approve / deny / edit-args state of a call waiting at the gate. Kept out of
 * the component files so those export components only (react-refresh).
 */
import { useCallback, useState } from "react";
import type { ApprovalDecision, ToolCard } from "@/types/inline";
import { errorParts } from "@/lib/error-toast";

export type OnDecide = (
  call_id: string,
  decision: ApprovalDecision,
  edited_args?: Record<string, unknown>,
) => Promise<void>;

/**
 * Whether a card's surface is somebody ELSE's server.
 *
 * The badge means "this did not run on okuro". Several of okuro's own labels
 * are not the bare string "okuro" — the local agent's meta tools report
 * ``okuro-local`` — and badging those said "external server" about okuro's own
 * tool search, which is exactly the claim the badge exists to make truthfully.
 * Measured on the live local session, 2026-09-23.
 */
export function isOutsideServer(server: string | undefined): server is string {
  return !!server && !server.startsWith("okuro");
}

export function outsideServerOf(card: ToolCard): string | null {
  return isOutsideServer(card.mcp_server) ? card.mcp_server : null;
}

/** The approve / deny / edit-args state of one gated call. */
export interface Approval {
  card: ToolCard;
  busy: ApprovalDecision | null;
  editing: boolean;
  editValue: string;
  editError: string | null;
  setEditValue(v: string): void;
  fire(decision: ApprovalDecision, edited?: Record<string, unknown>): Promise<void>;
  startEdit(): void;
  cancelEdit(): void;
  submitEdit(): Promise<void>;
}

export function useApproval(
  card: ToolCard,
  onDecide: OnDecide,
): Approval {
  const [busy, setBusy] = useState<ApprovalDecision | null>(null);
  const [editing, setEditing] = useState(false);
  const [editValue, setEditValue] = useState(() =>
    JSON.stringify(card.args, null, 2),
  );
  const [editError, setEditError] = useState<string | null>(null);

  const fire = useCallback(
    async (decision: ApprovalDecision, edited?: Record<string, unknown>) => {
      setBusy(decision);
      try {
        await onDecide(card.call_id, decision, edited);
      } catch (e) {
        setEditError(errorParts(e).message);
      } finally {
        setBusy(null);
      }
    },
    [card.call_id, onDecide],
  );

  const submitEdit = useCallback(async () => {
    let parsed: unknown;
    try {
      parsed = JSON.parse(editValue);
    } catch (e) {
      setEditError(
        e instanceof Error ? `invalid JSON: ${e.message}` : "invalid JSON",
      );
      return;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      setEditError("args must be a JSON object");
      return;
    }
    setEditError(null);
    setEditing(false);
    await fire("edit", parsed as Record<string, unknown>);
  }, [editValue, fire]);

  const startEdit = useCallback(() => {
    setEditing(true);
    setEditValue(JSON.stringify(card.args, null, 2));
    setEditError(null);
  }, [card.args]);

  const cancelEdit = useCallback(() => {
    setEditing(false);
    setEditError(null);
    setEditValue(JSON.stringify(card.args, null, 2));
  }, [card.args]);

  return { card, busy, editing, editValue, editError, setEditValue, fire, startEdit, cancelEdit, submitEdit };
}

