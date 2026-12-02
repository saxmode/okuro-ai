/**
 * THE CAPTURE CONFLICT LINE — ONE component for every capture tool that meets
 * a stored value (owner decision ed15516e: no silent overwrite, class scope):
 * an import's proposal on To confirm, and the survey about a person.
 *
 *   owner_value_exists   "Yours: X · Import: Y · Replace yours?" — the one
 *                        button that sends `replace: true`; nothing else does.
 *                        A stored fact no ledger row explains (existing_origin
 *                        "unknown"): "Stored value (source unknown): X ·
 *                        Import: Y · Replace?" (backend r4 §3.5). A trait
 *                        from an import the owner accepted, under a survey
 *                        or interview answer (existing_origin "import",
 *                        decision 92eeb79f): "From your import: X · Survey:
 *                        Y · Replace?"
 *   person_authored      "Kept: X · Import: Y" — they wrote it themselves, so
 *                        it is never replaced here (no button)
 *   anything else        "Kept: X · Survey: Y" — the stored value stays;
 *                        with `keptFrom` (review m2, lead ruling A): "Kept:
 *                        from your survey (observed) · X · Import: Y." and,
 *                        with `editHref`, the link "Edit it in Profile"
 *
 * Who holds the stored value comes from the page's one badge map
 * (person/badges.ts), passed in by the caller, which knows whether it is a v2
 * value or a ledger fact. Values arrive already in words.
 *
 * CO-PRESENCE (review 143d9518 n2): the note registers NOTHING. Its Replace is
 * a MEMBER (`data-okuro-member`) of the group its surface registers once —
 * `ui:people.replace-yours` on the To-confirm list, `ui:people.survey-replace-yours`
 * around the survey item's note — so several conflicts never fight over one id.
 */

import { Link } from "react-router";
import { Loader2, Replace } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { CaptureConflictCode } from "@/lib/people-ng-capture-api";
import type { Origin } from "@/lib/people-ng-owner-api";
import type { Provenance } from "../person/badges";
import { SourceBadge } from "../person/SourceBadge";
import { EDIT_IN_PROFILE, KEPT_FROM, conflictLead, conflictTail, replaceText, type CaptureTool } from "./words";

export function ConflictNote({
  code,
  tool,
  stored,
  incoming,
  provenance,
  at,
  pending,
  onReplace,
  keptFrom,
  editHref,
  storedOrigin,
  coGroup,
  testId,
}: {
  /** The server's code; absent on an older survey answer (then: kept). */
  code: CaptureConflictCode | undefined;
  tool: CaptureTool;
  /** The stored value, in words. */
  stored: string;
  /** The tool's value, in words. */
  incoming: string;
  provenance?: Provenance | null;
  at?: string | null;
  pending?: boolean;
  /** Offered only for owner_value_exists: resend with `replace: true`. */
  onReplace?: () => void;
  /** A kept value that is not the owner's or the person's: who holds it, "your survey (observed)". */
  keptFrom?: string | null;
  /** Where the owner changes a kept value by hand (Edit › Profile). */
  editHref?: string;
  /**
   * The SERVER's origin of the stored value (the conflict's `existing_origin`):
   * "unknown" (r4 §3.5) and "import" (92eeb79f) are not called yours.
   */
  storedOrigin?: Origin | null;
  /** The co-presence group the Replace button belongs to (the surface registers it). */
  coGroup: string;
  testId?: string;
}) {
  const replaceable = code === "owner_value_exists" && !!onReplace;
  const keptElsewhere = !!keptFrom && code !== "owner_value_exists" && code !== "person_authored";
  if (keptElsewhere) {
    return (
      <div
        role="status"
        className="flex flex-wrap items-center gap-x-1.5 gap-y-1 rounded-md border border-warning/40 bg-warning-subtle px-3 py-2 text-xs text-fg"
        data-testid={testId}
        data-conflict={code ?? "kept"}
      >
        <span>
          {KEPT_FROM} {keptFrom}
        </span>
        <span>· {stored}</span>
        {provenance && <SourceBadge p={provenance} at={at ?? null} />}
        <span>
          · {tool}: {incoming}.
        </span>
        {editHref && (
          <Link to={editHref} className="font-medium text-accent underline-offset-2 hover:underline">
            {EDIT_IN_PROFILE}
          </Link>
        )}
      </div>
    );
  }
  return (
    <div
      role="status"
      className="flex flex-wrap items-center gap-x-1.5 gap-y-1 rounded-md border border-warning/40 bg-warning-subtle px-3 py-2 text-xs text-fg"
      data-testid={testId}
      data-conflict={code ?? "kept"}
    >
      <span>
        {conflictLead(code, storedOrigin)}: {stored}
      </span>
      {provenance && <SourceBadge p={provenance} at={at ?? null} />}
      <span>
        · {tool}: {incoming}
      </span>
      <span className="text-fg-muted">· {conflictTail(code, storedOrigin)}</span>
      {replaceable && (
        <Button data-okuro-member={coGroup} size="xs" variant="outline" disabled={pending} onClick={onReplace}>
          {pending ? <Loader2 className="h-3 w-3 animate-spin" /> : <Replace className="h-3 w-3" />}
          {replaceText(storedOrigin)}
        </Button>
      )}
    </div>
  );
}
