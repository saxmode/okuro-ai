/**
 * OLDER PROFILE SOURCES + IMPORTS — one place on the Activity tab where the
 * owner sees what stands behind a person's record and takes it back
 * (PEOPLE-PORT W2b; owner decision ed15516e (2): the owner decides per
 * source, nothing is held out wholesale; lead rulings on review n3).
 *
 *   Older profile sources   GET /owner/persons/{id}/sources — the applied
 *            ledger rows behind the person's v1 fields, grouped by
 *            (source_type, source_ref): the removable unit. "Remove" (DELETE
 *            /api/people/{id}/sources): the fields it set go back to an older
 *            source, or are cleared. An import's group (`imp:`) is NOT listed:
 *            the Imports list is its one home.
 *   Imports  GET /owner/persons/{id}/imports — every active import, and a
 *            withdrawn one while something it brought is still undoable
 *            (backend r4 §3.3): file, kind, when, items proposed / accepted /
 *            pending / undone. Per import:
 *              · "Undo what you accepted from this import" (while `undoable`)
 *                — DELETE /api/people/{id}/sources on the import's own
 *                (source_type, imp:<id>): the COMPLETE undo — accepted facts
 *                revert (a fact it replaced is restored), its preferences are
 *                cleared; values changed since and pending items stay; the
 *                items read "undone", never "accepted".
 *              · "Withdraw" (active only; DELETE /owner/imports/{id}) — the
 *                pending items leave To confirm; accepted items stay and the
 *                row stays, minimised (no file name, hash or quotes): "an
 *                earlier import · withdrawn · N accepted kept", with its Undo.
 *              · "Delete this import record" (withdrawn only; the same DELETE
 *                purges it) — accepted values stay; only the Undo ends.
 *
 * Every take-back is two clicks (ArmButton), and what it does is written under
 * its list BEFORE anyone clicks. Each action is a co-presence group.
 *
 * OWNER LEVEL. Locked, or nothing stored → nothing rendered (whether anything
 * is stored is itself owner data). Reads are under OWNER_KEY, so a lock
 * purges them; writes go through useOwnerMutation.
 */

import { useQuery } from "@tanstack/react-query";
import { Trash2, Undo2 } from "lucide-react";
import { useNavigate } from "react-router";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { DOCK_LIST, dockRow, type DockItem } from "@/components/ui/dock";
import { useDockFunctions, useDockHost } from "@/hooks/dock-functions";
import { useDeferredAct } from "@/hooks/use-deferred-remove";
import { toast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { captureApi, type Import, type ImportWithdrawn } from "@/lib/people-ng-capture-api";
import { errorDetail, ownerApi, ownerErrorCode, type SourceRemoved } from "@/lib/people-ng-owner-api";
import { routeMissing, type ProfileMeta } from "@/lib/profile-v2-api";
import {
  BACKFILL_REF_TEXT,
  COLLECTED_FROM_LABEL,
  EDIT_IN_PROFILE,
  IMPORTS_WORDS,
  IMPORT_PURGED,
  IMPORT_UNDO,
  OLDER_SOURCES,
  SOURCE_REMOVE_NOTHING_LEFT,
  fieldPathLabel,
  importCountsText,
  importDropRefusal,
  importName,
  isBackfillRef,
  notDone,
  removeArmedLabel,
  removedText,
  sourceLink,
  sourceTypeLabel,
  undoArmedLabel,
  undoneText,
  withdrawArmedLabel,
  droppedText,
  withdrawnLine,
} from "../capture/words";
import { OWNER_READ, ownerKey, refusedForLock, useOwnerMutation, useOwnerSession } from "../owner/session";
import { ArmButton, ErrorBox, Loading, errorText, useInvalidateNg } from "../parts";
import { useProfileMeta } from "../profile/queries";
import { listDate } from "./dates";
import { personPath, sourceGroups, type SourceGroup } from "./model";
import { Section } from "./ReadTab";

function fieldWords(fields: readonly string[], meta: ProfileMeta | undefined): string {
  return fields.map((f) => fieldPathLabel(f, meta)).join(", ");
}

const ROW = "flex flex-wrap items-baseline gap-x-3 gap-y-1 border-t border-border py-1.5 text-xs first:border-t-0";
/** The list item of a row whose Dock element is an inner group (with ROW, its only child — so its own
 *  `first:border-t-0` drops its divider): the item draws the divider between rows */
const ROW_BOX = "border-t border-border first:border-t-0";

/** The DELETE of one source group, retired-page source or import (its `imp:` ref). */
function useRemove(personId: string, group: { source_type: string; source_ref: string | null }, undo: boolean) {
  const invalidate = useInvalidateNg();
  const navigate = useNavigate();
  const what = undo ? OLDER_SOURCES.notUndone : OLDER_SOURCES.notRemoved;
  return useOwnerMutation<SourceRemoved, Error, void>({
    mutationFn: () => ownerApi.removeSource(personId, group),
    onSuccess: (r) => {
      toast.success(undo ? undoneText(r) : removedText(r));
      void invalidate();
    },
    onError: (e) => {
      if (refusedForLock(e, what)) return;
      // An import whose every value was changed since: nothing of it is left.
      if (undo && e instanceof ApiError && e.status === SOURCE_REMOVE_NOTHING_LEFT) {
        toast.error(IMPORT_UNDO.nothingLeft);
        void invalidate();
        return;
      }
      // 410: the import was deleted for good (elsewhere, or this list is stale) — its
      // undo ended. The server's sentence, and the way to the value: Edit › Profile.
      if (ownerErrorCode(e) === IMPORT_PURGED) {
        const said = errorDetail(e).message;
        toast.error(typeof said === "string" && said ? said : IMPORT_UNDO.purged, {
          action: { label: EDIT_IN_PROFILE, onClick: () => navigate(personPath(personId, { edit: "profile" })) },
        });
        void invalidate();
        return;
      }
      toast.error(notDone(what, errorText(e)));
    },
  });
}

/** The Undo button; its wrapper marks it a member of `ui:people.import-undo`. */
function UndoButton({ personId, group, undoable }: {
  personId: string;
  group: { source_type: string; source_ref: string };
  undoable: number;
}) {
  const undo = useRemove(personId, group, true);
  return (
    <span data-action="undo">
      <ArmButton
        label={IMPORT_UNDO.label}
        armedLabel={undoArmedLabel(undoable)}
        icon={<Undo2 className="h-3 w-3" />}
        pending={undo.isPending}
        onConfirm={() => undo.mutate()}
        resetKey={group.source_ref}
      />
    </span>
  );
}

/** A retired People page source (or the owner's own record), with Remove. */
function GroupRow({ personId, g, meta }: { personId: string; g: SourceGroup; meta: ProfileMeta | undefined }) {
  const remove = useRemove(personId, { source_type: g.source_type, source_ref: g.source_ref }, false);
  const ref = isBackfillRef(g.source_ref) ? { href: null, text: BACKFILL_REF_TEXT } : sourceLink(g.source_ref);
  // ELEMENT MODE under the person page's Dock (alone, the row keeps its button): Remove, sent when
  // its Undo toast ends (it reverts the fields this source set)
  const later = useDeferredAct();
  const key = `older:${g.source_type}|${g.source_ref}`;
  const host = useDockFunctions((k) => (k === key ? [
    { id: "el:remove", icon: Trash2, label: `${OLDER_SOURCES.remove} — reverts ${g.fields.length} field${g.fields.length === 1 ? "" : "s"}; Undo in the toast`,
      member: "ui:people.older-sources", disabled: remove.isPending,
      onSelect: () => { host?.clear("Remove"); later(`Removing ${sourceTypeLabel(g.source_type)}`, () => remove.mutate()); } },
  ] : null));
  return (
    // the Dock element is the row's inner group, never the <li>: it holds the source's own link,
    // which an option would swallow, and a list holds listitems
    <li className={ROW_BOX} data-testid="older-source">
    <div {...(host ? dockRow(key, { shape: "group", label: sourceTypeLabel(g.source_type) }) : {})} className={ROW}>
      <span className="font-medium text-fg">{sourceTypeLabel(g.source_type)}</span>
      {g.source_ref &&
        (ref.href ? (
          <a href={ref.href} target="_blank" rel="noopener noreferrer" className="text-2xs text-fg-muted underline-offset-2 hover:underline">
            {ref.text}
          </a>
        ) : (
          <span className="min-w-0 break-all text-2xs text-fg-muted">{ref.text}</span>
        ))}
      <span className="min-w-0 flex-1 text-2xs text-fg-muted">{fieldWords(g.fields, meta)}</span>
      <span className="text-2xs text-fg-muted">{listDate(g.latest)}</span>
      {!host && (
        <ArmButton
          label={OLDER_SOURCES.remove}
          armedLabel={removeArmedLabel(g.fields.length)}
          icon={<Trash2 className="h-3 w-3" />}
          pending={remove.isPending}
          onConfirm={() => remove.mutate()}
          resetKey={`${g.source_type}|${g.source_ref}`}
        />
      )}
    </div>
    </li>
  );
}

function ImportRow({ personId, imp }: { personId: string; imp: Import }) {
  const invalidate = useInvalidateNg();
  const withdrawn = imp.status === "withdrawn";
  // Two acts, two explicit intents (delta review 0c20f33d m-d1): Withdraw on an
  // active import is a plain DELETE; "Delete this import record" on a withdrawn
  // one sends ?purge=1. The toast says what the SERVER did (`outcome`).
  const what = withdrawn ? IMPORTS_WORDS.notDeleted : OLDER_SOURCES.notWithdrawn;
  const drop = useOwnerMutation<ImportWithdrawn, Error, void>({
    mutationFn: () => (withdrawn ? captureApi.importPurge(imp.id) : captureApi.importWithdraw(imp.id)),
    onSuccess: (r) => {
      toast.success(droppedText(r));
      void invalidate();
    },
    onError: (e) => {
      if (refusedForLock(e, what)) return;
      // The pinned refusals (IMPORT_DROP_REFUSALS): already_withdrawn is said and
      // the list read again — never purged on the owner's behalf; one without its
      // own words (invalid_body) shows the server's sentence below.
      const refusal = importDropRefusal(ownerErrorCode(e));
      if (refusal?.text) {
        toast.error(refusal.text);
        if (refusal.reload) void invalidate();
        return;
      }
      toast.error(notDone(what, errorText(e)));
    },
  });
  // ELEMENT MODE under the person page's Dock (alone, the row keeps its buttons): Undo what you
  // accepted · Withdraw (or, withdrawn, Delete this import record) — each sent when its Undo toast ends
  const later = useDeferredAct();
  const undoImport = useRemove(personId, { source_type: imp.source_type, source_ref: `imp:${imp.id}` }, true);
  const key = `import:${imp.id}`;
  const host = useDockFunctions((k) => {
    if (k !== key) return null;
    const items: DockItem[] = [];
    if (imp.undoable > 0) items.push({ id: "el:undo-import", icon: Undo2, label: `${IMPORT_UNDO.label} — Undo in the toast`,
      member: "ui:people.import-undo", disabled: undoImport.isPending,
      onSelect: () => { host?.clear("Undo import"); later(`Taking back what you accepted from ${importName(imp)}`, () => undoImport.mutate()); } });
    items.push(withdrawn
      ? { id: "el:delete-record", icon: Trash2, label: `${IMPORTS_WORDS.deleteRecord} — Undo in the toast`,
        member: "ui:people.import-delete", disabled: drop.isPending,
        onSelect: () => { host?.clear("Delete"); later("Deleting the import record", () => drop.mutate()); } }
      : { id: "el:withdraw", icon: Trash2, label: `${IMPORTS_WORDS.withdraw} — Undo in the toast`,
        member: "ui:people.import-withdraw", disabled: drop.isPending,
        onSelect: () => { host?.clear("Withdraw"); later(`Withdrawing ${importName(imp)}`, () => drop.mutate()); } });
    return items;
  });
  return (
    <li {...(host ? dockRow(key, { shape: "option" }) : {})} className={ROW} data-testid="import-row" data-status={imp.status}>
      <span className="font-medium text-fg">{importName(imp)}</span>
      <span className="text-2xs text-fg-muted">
        {sourceTypeLabel(imp.source_type)} · {COLLECTED_FROM_LABEL[imp.collected_from]}
      </span>
      <span className="min-w-0 flex-1 text-2xs text-fg-muted">
        {withdrawn ? withdrawnLine(imp.counts.accepted) : importCountsText(imp)}
      </span>
      <span className="text-2xs text-fg-muted">{listDate(imp.created_at)}</span>
      {host ? null : imp.undoable > 0 && (
        <UndoButton
          personId={personId}
          group={{ source_type: imp.source_type, source_ref: `imp:${imp.id}` }}
          undoable={imp.undoable}
        />
      )}
      {host ? null : withdrawn ? (
        <span data-action="delete">
          <ArmButton
            label={IMPORTS_WORDS.deleteRecord}
            armedLabel={IMPORTS_WORDS.deleteArmed}
            icon={<Trash2 className="h-3 w-3" />}
            pending={drop.isPending}
            onConfirm={() => drop.mutate()}
            resetKey={imp.id}
          />
        </span>
      ) : (
        <span data-action="withdraw">
          <ArmButton
            label={IMPORTS_WORDS.withdraw}
            armedLabel={withdrawArmedLabel(imp.counts.pending, imp.counts.accepted)}
            icon={<Trash2 className="h-3 w-3" />}
            pending={drop.isPending}
            onConfirm={() => drop.mutate()}
            resetKey={imp.id}
          />
        </span>
      )}
    </li>
  );
}

function Body({ personId }: { personId: string }) {
  const meta = useProfileMeta().data;
  const host = useDockHost();
  const sourcesQ = useQuery({
    ...OWNER_READ,
    queryKey: ownerKey("sources", personId),
    queryFn: () => ownerApi.sources(personId),
  });
  const importsQ = useQuery({
    ...OWNER_READ,
    queryKey: ownerKey("imports", personId),
    queryFn: () => captureApi.imports(personId),
  });
  // CO-PRESENCE: each action is a group whose buttons are its members.
  const { ref: coRemoveRef } = useCopresenceTarget("ui:people.older-sources", OLDER_SOURCES.coRemove);
  const { ref: coUndoRef } = useCopresenceTarget("ui:people.import-undo", IMPORT_UNDO.label);
  const { ref: coWithdrawRef } = useCopresenceTarget("ui:people.import-withdraw", OLDER_SOURCES.coWithdraw);
  const { ref: coDeleteRef } = useCopresenceTarget("ui:people.import-delete", IMPORTS_WORDS.coDelete);

  if (sourcesQ.isLoading || importsQ.isLoading) return <Loading className="py-3" label={OLDER_SOURCES.loading} />;
  // A server without one of the routes yet (404/501): that list is empty, not an error.
  const failed = [sourcesQ, importsQ].find((q) => q.isError && !routeMissing(q.error));
  if (failed) return <ErrorBox what={OLDER_SOURCES.what} error={failed.error} onRetry={() => void failed.refetch()} />;

  const imports = importsQ.data?.imports ?? [];
  // An import's group is undone from its own row in Imports — one home, never twice.
  const older = sourceGroups(sourcesQ.data?.sources ?? []).filter((g) => g.importId == null);
  if (older.length === 0 && imports.length === 0) return null;

  return (
    <div ref={coUndoRef} className="flex flex-col gap-6" data-okuro-members="[data-action=undo] button">
      {older.length > 0 && (
        <Section title={OLDER_SOURCES.title}>
          <div className="flex flex-col gap-1.5" data-testid="older-sources">
            <p className="text-2xs text-fg-muted">{OLDER_SOURCES.intro}</p>
            <ul ref={coRemoveRef} className="flex flex-col" data-okuro-members="button">
              {older.map((g) => (
                <GroupRow key={`${g.source_type}|${g.source_ref}`} personId={personId} g={g} meta={meta} />
              ))}
            </ul>
            <p className="text-2xs text-fg-muted" data-testid="older-sources-help">
              {OLDER_SOURCES.removeHelp}
            </p>
          </div>
        </Section>
      )}
      {imports.length > 0 && (
        <Section title={IMPORTS_WORDS.title}>
          <div className="flex flex-col gap-1.5" data-testid="imports">
            <p className="text-2xs text-fg-muted">{IMPORTS_WORDS.intro}</p>
            <div ref={coDeleteRef} data-okuro-members="[data-action=delete] button">
              <ul ref={coWithdrawRef} {...(host ? DOCK_LIST(IMPORTS_WORDS.title) : {})} className="flex flex-col" data-okuro-members="[data-action=withdraw] button">
                {imports.map((imp) => (
                  <ImportRow key={imp.id} personId={personId} imp={imp} />
                ))}
              </ul>
            </div>
            <p className="text-2xs text-fg-muted" data-testid="import-undo-help">
              {IMPORT_UNDO.help}
            </p>
            <p className="text-2xs text-fg-muted" data-testid="imports-help">
              {IMPORTS_WORDS.withdrawHelp}
            </p>
            {imports.some((i) => i.status === "withdrawn") && (
              <p className="text-2xs text-fg-muted" data-testid="imports-delete-help">
                {IMPORTS_WORDS.deleteHelp}
              </p>
            )}
          </div>
        </Section>
      )}
    </div>
  );
}

/** The Activity tab's "Older profile sources" and "Imports" (owner only). */
export function OlderSources({ personId }: { personId: string }) {
  const { unlocked } = useOwnerSession();
  return unlocked ? <Body personId={personId} /> : null;
}
