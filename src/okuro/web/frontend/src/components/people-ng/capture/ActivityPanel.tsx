/**
 * ACTIVITY — the capture habit on the person page (contract r2 §3 U-P1, r1 §6):
 * a composer (note · met · follow-up) over the owner's own log of entries.
 *
 *   Composer   one kind, a date where it means something (met = when,
 *              follow-up = due), the text, Save. The N1 line sits under the box.
 *   Log        the person_activity rows only (B4-R9: the 360 timeline excludes
 *              them), newest first, by month; a follow-up shows its todo and Done;
 *              any own entry can be deleted (B4-R6).
 *
 * OWNER LEVEL. Locked → the gate's placeholder and no request. The DRAFT lives
 * in capture/drafts (memory only, by person): a tab switch or a 403 on Save
 * keeps it; a Lock or an expired session clears it (lead ruling 8d2974a9 (1)).
 */

import { useEffect, useId, useRef } from "react";
import { Check, Quote, Save, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DOCK_LIST, dockRow } from "@/components/ui/dock";
import { useDockFunctions, useDockHost } from "@/hooks/dock-functions";
import { useDeferredRemove } from "@/hooks/use-deferred-remove";
import { Input } from "@/components/ui/input";
import { Segmented } from "@/components/ui/segmented";
import { Textarea } from "@/components/ui/textarea";
import { toast } from "@/components/ui/toast";
import { COMPOSER_KINDS, captureApi, type Activity, type ComposerKind } from "@/lib/people-ng-capture-api";
import { OwnerGate } from "../owner/OwnerLock";
import { refusedForLock } from "../owner/session";
import { ArmButton, ErrorBox, Field, Loading, errorText, useInvalidateNg } from "../parts";
import { groupByMonth, listDate } from "../person/dates";
import { useCaptureDraft } from "./drafts";
import { useActivity, useCaptureMutation } from "./queries";
import {
  KIND_LABEL,
  activityPayload,
  activityUseLine,
  composerPrompt,
  dateLabel,
  draftProblem,
  emptyDraft,
  followupDone,
  type ComposerDraft,
} from "./words";

/**
 * A refusal as the owner reads it. A 403 `owner_session_required` (the
 * session ended while typing) opens the unlock dialog; the leaf's session
 * watch locks the page, and the draft above the gate waits for the unlock.
 */
function useCaptureFailure() {
  return (what: string) => (e: unknown) => {
    if (refusedForLock(e, what)) return;
    toast.error(`${what} — ${errorText(e)}`);
  };
}

function Composer({
  personId,
  personName,
  draft,
  setDraft,
  maxChars,
  focusKey,
}: {
  personId: string;
  personName: string;
  draft: ComposerDraft;
  setDraft: (d: ComposerDraft | ((d: ComposerDraft) => ComposerDraft)) => void;
  maxChars: number | null;
  focusKey?: unknown;
}) {
  const invalidate = useInvalidateNg();
  const fail = useCaptureFailure();
  const textRef = useRef<HTMLTextAreaElement>(null);
  const lineId = useId();
  useEffect(() => {
    if (focusKey !== undefined) textRef.current?.focus();
  }, [focusKey]);

  const save = useCaptureMutation("activity-add", {
    mutationFn: () => captureApi.activityAdd(personId, activityPayload(draft)),
    onSuccess: (a) => {
      toast.success(`${KIND_LABEL[a.kind]} saved`);
      setDraft(emptyDraft(draft.kind));
      invalidate();
    },
    onError: fail(`${KIND_LABEL[draft.kind]} not saved`),
  });

  const problem = draftProblem(draft, maxChars);
  const label = dateLabel(draft.kind);
  const n = draft.text.trim().length;

  return (
    <section className="flex flex-col gap-2" aria-label={`Log something about ${personName}`} data-testid="activity-composer">
      <Segmented
        options={COMPOSER_KINDS.map((k) => ({ value: k, label: KIND_LABEL[k] }))}
        value={draft.kind}
        onChange={(kind) => setDraft((d) => ({ ...d, kind }))}
        ariaLabel="What to log"
      />
      {label && (
        <Field label={label} className="max-w-48">
          <Input
            type="date"
            className="h-8"
            value={draft.date}
            onChange={(e) => setDraft((d) => ({ ...d, date: e.target.value }))}
          />
        </Field>
      )}
      <Textarea
        ref={textRef}
        aria-label={composerPrompt(draft.kind, personName)}
        aria-describedby={lineId}
        placeholder={composerPrompt(draft.kind, personName)}
        value={draft.text}
        onChange={(e) => setDraft((d) => ({ ...d, text: e.target.value }))}
        className="min-h-20 text-sm"
      />
      <div className="flex flex-wrap items-center gap-2">
        <p id={lineId} className="min-w-0 flex-1 text-2xs text-fg-muted" data-testid="activity-use-line">
          {activityUseLine(personName)}
        </p>
        {maxChars != null && n > maxChars * 0.8 && (
          <span className="text-2xs text-fg-muted" aria-live="polite">
            {n} / {maxChars}
          </span>
        )}
        <Button
          size="xs"
          disabled={!!problem || save.isPending}
          title={problem ?? undefined}
          onClick={() => save.mutate()}
        >
          <Save className="h-3 w-3" />
          {save.isPending ? "Saving…" : "Save"}
        </Button>
      </div>
    </section>
  );
}

function EntryRow({ a, hidden, onDelete }: { a: Activity; hidden?: boolean; onDelete?: (a: Activity) => void }) {
  const invalidate = useInvalidateNg();
  const fail = useCaptureFailure();
  const done = useCaptureMutation("activity-done", {
    mutationFn: () => captureApi.activityDone(a.id),
    onSuccess: () => {
      toast.success("Follow-up done");
      invalidate();
    },
    onError: fail("Not marked done"),
  });
  const remove = useCaptureMutation("activity-delete", {
    mutationFn: () => captureApi.activityDelete(a.id),
    onSuccess: () => {
      toast.success(`${KIND_LABEL[a.kind]} deleted`);
      invalidate();
    },
    onError: fail("Not deleted"),
  });
  const isDone = followupDone(a);
  // ELEMENT MODE under the person page's Dock (alone, the row keeps its buttons): an entry →
  // Delete (it leaves at once; the DELETE goes when the Undo toast ends) · Done (an open follow-up)
  const key = `activity:${a.id}`;
  const host = useDockFunctions((k) => (k === key ? [
    { id: "el:delete", icon: Trash2, label: `Delete ${KIND_LABEL[a.kind].toLowerCase()} — Undo in the toast`, member: "ui:people.row-actions",
      onSelect: () => { host?.clear("Delete"); onDelete?.(a); } },
    ...(a.kind === "followup" && !isDone ? [{ id: "el:done", icon: Check, label: "Done — the follow-up is done", primary: true,
      member: "ui:people.row-actions", disabled: done.isPending, onSelect: () => done.mutate() }] : []),
  ] : null));
  if (hidden) return null;

  return (
    <li {...(host ? dockRow(key, { shape: "option" }) : {})} className="flex flex-col gap-1 border-t border-border py-2 first:border-t-0" data-testid={`activity-${a.id}`}>
      <div className="flex flex-wrap items-center gap-2 text-2xs">
        <span className="w-14 shrink-0 text-fg-muted">{listDate(a.at)}</span>
        {/* The kind as plain text, not a StatusBadge: at 10 px its tones fail AA
            (axe: neutral 3.89 in light, warning 4.07 in dark). The words beside it
            ("Due 12 Nov", "Done 4 Nov") carry a follow-up's state. */}
        <span className="font-semibold text-fg-muted">{KIND_LABEL[a.kind]}</span>
        {a.kind === "followup" && (
          <span className="text-fg-muted">
            {isDone ? `Done ${a.done_at ? listDate(a.done_at) : ""}`.trim() : a.due_at ? `Due ${listDate(a.due_at)}` : "No due date"}
          </span>
        )}
        <span className="flex-1" />
        {!host && a.kind === "followup" && !isDone && (
          <Button size="xs" variant="ghost" disabled={done.isPending} onClick={() => done.mutate()}>
            <Check className="h-3 w-3" />
            Done
          </Button>
        )}
        {!host && (
          <ArmButton
            label="Delete"
            armedLabel="Delete — click again"
            title="Removes this entry; history keeps that it existed, without the text"
            icon={<Trash2 className="h-3 w-3" />}
            pending={remove.isPending}
            onConfirm={() => remove.mutate()}
            resetKey={a.id}
          />
        )}
      </div>
      {a.kind === "pin" ? (
        <blockquote className="flex gap-1.5 border-l-2 border-border pl-2 text-xs text-fg">
          <Quote className="mt-0.5 h-3 w-3 shrink-0 text-fg-subtle" aria-hidden />
          <span className="min-w-0 whitespace-pre-wrap break-words">{a.text}</span>
        </blockquote>
      ) : (
        <p className="min-w-0 whitespace-pre-wrap break-words text-xs text-fg">{a.text}</p>
      )}
    </li>
  );
}

function Log({ personId, personName }: { personId: string; personName: string }) {
  const q = useActivity(personId);
  const host = useDockHost();
  const invalidate = useInvalidateNg();
  // the Dock's Delete: the entry leaves at once and the DELETE goes when its Undo toast ends
  const gone = useDeferredRemove(async (ids) => {
    await Promise.all(ids.map((id) => captureApi.activityDelete(id)));
    void invalidate();
  }, "The entry could not be deleted — it is back");
  if (q.isLoading) return <Loading label="Loading the log…" />;
  if (q.isError) return <ErrorBox what="the log" error={q.error} onRetry={() => q.refetch()} />;
  const items = q.data?.pages.flatMap((p) => p.items) ?? [];
  if (items.length === 0) {
    return (
      <p className="rounded-md border border-dashed border-border px-3 py-4 text-center text-2xs text-fg-muted" data-testid="activity-empty">
        No notes, meetings or follow-ups logged yet. Entries here are dated, linked to {personName}, and erased with
        the person.
      </p>
    );
  }
  return (
    <section className="flex flex-col gap-3" aria-label="Logged by you">
      {groupByMonth(items).map((g) => (
        <div key={g.key || "unknown"} className="flex flex-col">
          <h4 className="text-3xs font-semibold case-label tracking-wider text-fg-muted">{g.heading}</h4>
          <ul {...(host ? DOCK_LIST(`Logged in ${g.heading}`) : {})} className="flex flex-col">
            {g.items.map((a) => (
              <EntryRow key={a.id} a={a} hidden={gone.hidden.has(a.id)}
                onDelete={(x) => gone.remove([x.id], `Deleted the ${KIND_LABEL[x.kind].toLowerCase()} of ${listDate(x.at)}`)} />
            ))}
          </ul>
        </div>
      ))}
      {q.hasNextPage && (
        <Button
          size="xs"
          variant="ghost"
          className="self-start"
          disabled={q.isFetchingNextPage}
          onClick={() => void q.fetchNextPage()}
        >
          {q.isFetchingNextPage ? "Loading…" : "Show older"}
        </Button>
      )}
    </section>
  );
}

function Body({
  personId,
  personName,
  draft,
  setDraft,
  focusKey,
}: {
  personId: string;
  personName: string;
  draft: ComposerDraft;
  setDraft: (d: ComposerDraft | ((d: ComposerDraft) => ComposerDraft)) => void;
  focusKey?: unknown;
}) {
  const q = useActivity(personId);
  const maxChars = q.data?.pages[0]?.max_chars ?? null;
  return (
    <div className="flex flex-col gap-4" data-testid="activity-panel">
      <Composer
        personId={personId}
        personName={personName}
        draft={draft}
        setDraft={setDraft}
        maxChars={maxChars}
        focusKey={focusKey}
      />
      <Log personId={personId} personName={personName} />
    </div>
  );
}

/**
 * The Activity tab's top (B3 mounts it). `focusKey`: change it to put the
 * cursor in the text box (the header's "Add note"); `initialKind` picks the
 * kind the first time it mounts.
 */
export function ActivityPanel({
  personId,
  personName,
  focusKey,
  initialKind = "note",
}: {
  personId: string;
  personName: string;
  focusKey?: unknown;
  initialKind?: ComposerKind;
}) {
  // One draft per person (a note never moves to the wrong record), held in
  // capture/drafts: kept across a tab switch and a 403, cleared on Lock/expiry.
  const [draft, setDraft] = useCaptureDraft(personId, initialKind);
  return (
    <OwnerGate what="notes, meetings and follow-ups">
      <Body personId={personId} personName={personName} draft={draft} setDraft={setDraft} focusKey={focusKey} />
    </OwnerGate>
  );
}
