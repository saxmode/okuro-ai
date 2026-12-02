/**
 * PROPOSALS TO CONFIRM — what agents suggested about this person, and what the
 * owner's imports read (W2b), waiting for the owner (contract r2 §3 RQ, frozen
 * shapes §5.6, build report a6e18737 §3.5). Agent claims and import items are
 * proposals, never silently written; the owner decides.
 *
 * ONE CARD PER CLUSTER: identical proposals (same field, same value) come as
 * one row with "seen N times", and Accept / Reject decide the whole cluster.
 * The current value is shown beside the proposal, so a disagreement is visible
 * (R3-D8). Reject has no undo, so it takes the two-step arm.
 *
 * WHO PROPOSED IT: `proposed_by` picks the sub-label — an agent's row is
 * GUESS · from agent, an import's is GUESS · imported · <file> with its quote.
 * A v2 trait (`profile_key`) reads in the registry's words, and its current
 * value carries its own source (CurrentV2).
 *
 * NO SILENT OVERWRITE (owner decision ed15516e): an Accept over a value the
 * owner set answers 409 owner_value_exists — the row shows "Yours: X · Import:
 * Y · Replace yours?" (ConflictNote, shared with the survey) and only that
 * button sends `replace: true`. The person's own value is never replaceable;
 * an identical value is said plainly ("Already stored"). A stronger value
 * nobody here set (409 stronger_source — your survey's, an agent's) is
 * kept: "Kept: from your survey (observed)" with a link to Edit › Profile, no
 * Replace (review m2, lead ruling A).
 *
 * OWNER LEVEL. Locked → nothing (see below). Nothing pending, or no
 * proposal routes on this server yet → nothing rendered.
 */

import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Check, X } from "lucide-react";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { Button } from "@/components/ui/button";
import { dockRow } from "@/components/ui/dock";
import { useDockFunctions } from "@/hooks/dock-functions";
import { useDeferredAct } from "@/hooks/use-deferred-remove";
import { toast } from "@/components/ui/toast";
import {
  captureApi,
  captureConflictOf,
  isCurrentV2,
  type CaptureConflict,
  type CurrentFact,
  type CurrentV2,
  type Proposal,
  type ProposalApplied,
} from "@/lib/people-ng-capture-api";
import { ownerErrorCode, type Origin } from "@/lib/people-ng-owner-api";
import { routeMissing, type ProfileMeta } from "@/lib/profile-v2-api";
import { refusedForLock, useOwnerSession } from "../owner/session";
import { ArmButton, ErrorBox, Loading, errorText, useInvalidateNg } from "../parts";
import { SUB, factProvenance, guess, importedGuess, valueProvenance, type Provenance } from "../person/badges";
import { listDate } from "../person/dates";
import { personPath } from "../person/model";
import { SourceBadge } from "../person/SourceBadge";
import { useProfileMeta } from "../profile/queries";
import { keyLabel, profileValueText } from "../profile/selfform-words";
import { ConflictNote } from "./ConflictNote";
import { captureKeys, useCaptureMutation, useProposals } from "./queries";
import {
  IMPORT_WORDS,
  PROPOSAL_WORDS,
  REPLACE_YOURS,
  keptFromText,
  notDone,
  plainValue,
  proposalIntro,
  seenText,
  sourceLink,
  unchangedText,
} from "./words";

/** A proposal's field in words: the registry's label for a v2 key, the server's for a fact. */
function labelOf(p: Proposal, meta: ProfileMeta | undefined): string {
  return p.profile_key ? keyLabel(p.profile_key, meta) : p.field_label;
}

/** A value of this proposal's field in words: registry words for a v2 key, plain text for a fact. */
function wordsOf(p: Proposal, value: unknown, meta: ProfileMeta | undefined): string {
  return p.profile_key ? profileValueText(p.profile_key, value, meta) : plainValue(value);
}

/** Who holds the current value: a v2 value by its own origin and source, a fact by the ledger's. */
function currentProvenance(c: CurrentFact | CurrentV2): Provenance {
  return isCurrentV2(c)
    ? valueProvenance({ origin: c.origin, source: c.source })
    : factProvenance({
        origin: c.origin,
        source_class: c.source_class,
        // the server's word only: "you accepted" never comes from a client rule
        accepted: c.accepted,
        source_note: c.source_note,
      });
}

/** The badge of the value a conflict kept: from the 409's entry, else from `current`. */
function keptProvenance(p: Proposal, c: CaptureConflict): Provenance | null {
  const e = c.entry;
  const origin = (e?.existing_origin ?? p.current?.origin ?? null) as Origin | null;
  if (p.profile_key) return valueProvenance({ origin, source: e?.existing_source ?? (p.current as CurrentV2 | null)?.source });
  const note = p.current && !isCurrentV2(p.current) ? p.current.source_note : null;
  return factProvenance({ origin, source_class: e?.existing_source ?? p.current?.source_class ?? "", source_note: note });
}

function proposer(p: Proposal): Provenance {
  if (p.proposed_by === "import") return importedGuess(p.import);
  // A PA3.2-queued owner row came from a file the owner dropped on the old page.
  if (p.proposed_by === "owner") return guess(SUB.imported);
  return guess(SUB.fromAgent);
}

function Row({ personId, p, meta }: { personId: string; p: Proposal; meta: ProfileMeta | undefined }) {
  const invalidate = useInvalidateNg();
  const queryClient = useQueryClient();
  const label = labelOf(p, meta);
  /** A refused Accept (409 capture conflict), shown in the row until decided. */
  const [conflict, setConflict] = useState<CaptureConflict | null>(null);

  const notPending = () => {
    toast.error(PROPOSAL_WORDS.decidedElsewhere);
    void queryClient.invalidateQueries({ queryKey: captureKeys.proposals(personId) });
  };

  const apply = useCaptureMutation<ProposalApplied, boolean>("proposal-apply", {
    // `replace` only from the conflict's own button (owner decision ed15516e).
    mutationFn: (replace) => (replace ? captureApi.proposalApply(p.id, true) : captureApi.proposalApply(p.id)),
    onSuccess: (r) => {
      setConflict(null);
      toast.success(r.applied.outcome === "unchanged" ? unchangedText(label) : PROPOSAL_WORDS.accepted(label));
      invalidate();
    },
    onError: (e: unknown) => {
      if (refusedForLock(e, PROPOSAL_WORDS.notDecided)) return;
      if (ownerErrorCode(e) === "not_pending") return notPending();
      const c = captureConflictOf(e);
      if (c) {
        setConflict(c);
        return;
      }
      toast.error(notDone(PROPOSAL_WORDS.notDecided, errorText(e)));
    },
  });
  const reject = useCaptureMutation<unknown>("proposal-reject", {
    mutationFn: () => captureApi.proposalReject(p.id),
    onSuccess: () => {
      toast.success(PROPOSAL_WORDS.rejected(label));
      invalidate();
    },
    onError: (e: unknown) => {
      if (refusedForLock(e, PROPOSAL_WORDS.notDecided)) return;
      if (ownerErrorCode(e) === "not_pending") return notPending();
      toast.error(notDone(PROPOSAL_WORDS.notDecided, errorText(e)));
    },
  });

  const source = sourceLink(p.source_ref);
  const seen = seenText(p.count);
  const busy = apply.isPending || reject.isPending;
  const fromImport = p.proposed_by === "import";
  // TRIAGE IN THE DOCK (Q1 A) under the person page's host: a proposal carries no buttons — a click
  // picks it and Reject · Accept are the Dock's line at it (Reject sent when its Undo toast ends;
  // a conflict's own Replace stays in the row: it is a choice, not the item's function)
  const later = useDeferredAct();
  const key = `proposal:${p.id}`;
  const host = useDockFunctions((k) => (k === key ? [
    { id: "el:reject", icon: X, label: `${PROPOSAL_WORDS.reject} — Undo in the toast`, member: "ui:people.row-actions", disabled: busy,
      onSelect: () => { host?.clear("Reject"); later(`Rejected ${label}`, () => reject.mutate()); } },
    { id: "el:accept", icon: Check, label: PROPOSAL_WORDS.accept, primary: true, member: "ui:people.row-actions", disabled: busy,
      onSelect: () => apply.mutate(false) },
  ] : null));
  return (
    // the Dock element is the row's inner group, never the <li>: it holds controls of its own (a
    // conflict's Replace, the source link) that an option would swallow, and a list holds listitems
    <li className="border-t border-border py-2 first:border-t-0" data-testid={`proposal-${p.id}`}>
    <div {...(host ? dockRow(key, { shape: "group", label }) : {})} className="flex flex-col gap-1.5">
      <p className="text-xs text-fg">
        <span className="text-fg-muted">{label}: </span>
        <span className="break-words font-medium">{wordsOf(p, p.value, meta)}</span>
      </p>
      {p.evidence && (
        <p className="break-words text-2xs text-fg-muted" data-testid="proposal-evidence">
          {IMPORT_WORDS.quote}: <q className="text-fg">{p.evidence}</q>
        </p>
      )}
      {p.current && (
        <p className="flex flex-wrap items-center gap-x-1.5 text-2xs text-fg-muted" data-testid="proposal-current">
          {PROPOSAL_WORDS.now}: <span className="text-fg">{wordsOf(p, p.current.value, meta)}</span>
          <SourceBadge p={currentProvenance(p.current)} at={p.current.at} />
        </p>
      )}
      {conflict && (
        <ConflictNote
          testId="proposal-conflict"
          code={conflict.code}
          tool="Import"
          stored={wordsOf(p, conflict.entry && "existing_value" in conflict.entry ? conflict.entry.existing_value : p.current?.value, meta)}
          incoming={wordsOf(p, conflict.entry && "new_value" in conflict.entry ? conflict.entry.new_value : p.value, meta)}
          provenance={keptProvenance(p, conflict)}
          at={p.current?.at}
          pending={apply.isPending}
          onReplace={() => apply.mutate(true)}
          // Who holds a kept value: the SERVER's origin and source of what governs the key now.
          keptFrom={p.current && isCurrentV2(p.current) ? keptFromText(p.current.origin, p.current.source) : null}
          editHref={personPath(personId, { edit: "profile" })}
          storedOrigin={conflict.entry?.existing_origin}
          coGroup="ui:people.replace-yours"
        />
      )}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-2xs text-fg-muted">
        <SourceBadge p={proposer(p)} />
        {/* An import's ref is its id (imp:…): the file is in the sub-label already. */}
        {!fromImport &&
          (source.href ? (
            <a href={source.href} target="_blank" rel="noopener noreferrer" className="underline-offset-2 hover:underline">
              {source.text}
            </a>
          ) : (
            <span>{source.text}</span>
          ))}
        <span>{listDate(p.created_at)}</span>
        {seen && <span>{seen}</span>}
        <span className="flex-1" />
        {!host && (
          <>
            <Button size="xs" disabled={busy} onClick={() => apply.mutate(false)}>
              <Check className="h-3 w-3" />
              {PROPOSAL_WORDS.accept}
            </Button>
            <ArmButton
              label={PROPOSAL_WORDS.reject}
              armedLabel={PROPOSAL_WORDS.rejectArmed(p.count)}
              icon={<X className="h-3 w-3" />}
              pending={reject.isPending}
              onConfirm={() => reject.mutate()}
              resetKey={p.id}
            />
          </>
        )}
      </div>
    </div>
    </li>
  );
}

function Body({ personId }: { personId: string }) {
  const q = useProposals(personId);
  const meta = useProfileMeta().data;
  // CO-PRESENCE: one registration for every conflict's Replace on this list (review n2).
  const { ref: coReplaceRef } = useCopresenceTarget("ui:people.replace-yours", REPLACE_YOURS);
  if (q.isLoading) return <Loading label={PROPOSAL_WORDS.loading} />;
  // A server without the proposal routes yet (404/501): nothing to confirm, not an error.
  if (q.isError) return routeMissing(q.error) ? null : <ErrorBox what={PROPOSAL_WORDS.what} error={q.error} onRetry={() => q.refetch()} />;
  const proposals = q.data?.proposals ?? [];
  if (proposals.length === 0) return null;
  const fromImports = proposals.some((p) => p.proposed_by !== "agent");
  const fromAgents = proposals.some((p) => p.proposed_by === "agent");
  return (
    <section
      className="flex flex-col gap-1 rounded-md border border-border bg-surface px-3 py-2"
      aria-label={PROPOSAL_WORDS.title}
      data-testid="proposal-card"
    >
      <h3 className="text-xs font-semibold text-fg">
        {PROPOSAL_WORDS.title} ({q.data?.total ?? proposals.length})
      </h3>
      <p className="text-2xs text-fg-muted">{proposalIntro(fromAgents, fromImports)}</p>
      <ul ref={coReplaceRef} className="flex flex-col" data-okuro-members="button[data-okuro-member]">
        {proposals.map((p) => (
          <Row key={p.id} personId={personId} p={p} meta={meta} />
        ))}
      </ul>
    </section>
  );
}

/** The Read tab's "To confirm" card, under the header (B3 mounts it). */
export function ProposalReviewCard({ personId }: { personId: string }) {
  // Locked: nothing at all, not a LockedBlock. Whether anything waits is
  // itself owner data, and the page's other sections already offer the
  // unlock; a block that may stand for "0 to confirm" is clutter.
  const { unlocked } = useOwnerSession();
  return unlocked ? <Body personId={personId} /> : null;
}
