/**
 * IMPORT NOTES OR A FILE — first-person material about a person, read on the
 * LOCAL model, into To confirm (PEOPLE-PORT W2b; owner decisions 87f6c559 (1),
 * ed15516e; build report a6e18737 §3.1–3.2). The pattern is
 * ImportAnswersDialog's: pick or paste → check → review → send.
 *
 *   Pick     where it came from (they wrote and sent it · my own notes) — the
 *            owner's ATTESTATION, labelled so: okuro stores it and never
 *            checks it; then a file (.eml .pdf .txt .md) or pasted notes
 *   Check    POST …/imports?dry_run=1 — nothing is written. The local model
 *            only: when it is down or too slow the answer is 503 and the
 *            sentence says nothing was sent anywhere. A COLD model took 289 s
 *            (measured): the wait says it may take minutes, shows the time
 *            so far, and "Stop reading" aborts the BROWSER's wait. The
 *            server's dry run is not cancelled (review 143d9518 m1): the
 *            local model may still read and a draft sits in its memory until
 *            it expires — the stopped line says exactly that. Never retried
 *            on its own (retry: false) — a second long call is the owner's click.
 *   Review   every fact and trait the model found, in the registry's words,
 *            with its quote and what is stored now. EVERY ITEM STARTS
 *            UNTICKED (precision gate, review 5e3d9bdc §3 option B): the
 *            owner ticks only what is right. Refused items are listed.
 *   Send     POST …/imports {draft_id, item_ids} — each ticked item becomes a
 *            pending proposal on the Read tab's To confirm, where the owner
 *            accepts it. Nothing changes on the profile here.
 *
 * OWNER LEVEL. Locked → no request (the unlock dialog opens instead). The
 * draft — the pasted text, the picked file, the model's quotes — is owner
 * data: ANY purge (Lock, expiry, a 403 on a check or a send) drops it at once
 * (owner/session onOwnerPurge), and so does closing the dialog.
 */

import { useEffect, useId, useRef, useState, type ChangeEvent } from "react";
import { FileUp, Loader2 } from "lucide-react";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Segmented } from "@/components/ui/segmented";
import { Textarea } from "@/components/ui/textarea";
import { ErrorText } from "@/lib/error-toast";
import {
  COLLECTED_FROM,
  IMPORT_FILE_TYPES,
  captureApi,
  type CollectedFrom,
  type CurrentFact,
  type CurrentV2,
  type ImportDraft,
  type ImportInput,
  type ImportProposed,
} from "@/lib/people-ng-capture-api";
import type { ProfileMeta } from "@/lib/profile-v2-api";
import {
  COLLECTED_FROM_LABEL,
  IMPORT_REFUSAL_LABEL,
  IMPORT_WORDS,
  elapsedText,
  fieldPathLabel,
  foundText,
  importErrorSentence,
  isAborted,
  plainValue,
  sendLabel,
  sentText,
  truncatedText,
} from "../capture/words";
import { onOwnerPurge, refusedForLock, useOwnerMutation, useOwnerSession } from "../owner/session";
import { Field, useInvalidateNg } from "../parts";
import { factProvenance, valueProvenance } from "../person/badges";
import { SourceBadge } from "../person/SourceBadge";
import { useProfileMeta } from "./queries";
import { keyLabel, profileValueText } from "./selfform-words";

function Problem({ e }: { e: unknown }) {
  return (
    <p role="alert" className="rounded border border-error/40 bg-error-subtle px-2.5 py-2 text-2xs text-fg">
      {importErrorSentence(e) ?? <ErrorText e={e} />}
    </p>
  );
}

/**
 * The honest wait: what is happening, that it can take minutes, and the time
 * so far (a timer, not a live region — it would be announced every second).
 */
function Reading({ since }: { since: number }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, []);
  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-2xs text-fg-muted" data-testid="import-source-reading">
      <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
      <p role="status">{IMPORT_WORDS.checking}</p>
      <span role="timer" aria-label={IMPORT_WORDS.elapsed} className="tabular-nums text-fg" data-testid="import-source-elapsed">
        {elapsedText(now - since)}
      </span>
    </div>
  );
}

/** One item of the review, whatever its kind: words, quote, what is stored now. */
type Item = {
  id: string;
  label: string;
  value: string;
  evidence: string;
  now: { words: string; current: CurrentFact | CurrentV2 } | null;
};

function itemsOf(draft: ImportDraft, meta: ProfileMeta | undefined): Item[] {
  const facts: Item[] = draft.facts.map((f) => ({
    id: f.id,
    label: f.field_label,
    value: plainValue(f.value),
    evidence: f.evidence,
    now: f.current ? { words: plainValue(f.current.value), current: f.current } : null,
  }));
  const traits: Item[] = draft.traits.map((t) => ({
    id: t.id,
    label: keyLabel(t.key, meta),
    value: profileValueText(t.key, t.value, meta),
    evidence: t.evidence,
    now: t.current ? { words: profileValueText(t.key, t.current.value, meta), current: t.current } : null,
  }));
  return [...facts, ...traits];
}

function NowLine({ now }: { now: NonNullable<Item["now"]> }) {
  const c = now.current;
  const p =
    c.source_class === null
      ? valueProvenance({ origin: c.origin, source: (c as CurrentV2).source })
      : factProvenance({ origin: c.origin, source_class: c.source_class, accepted: c.accepted, source_note: c.source_note });
  return (
    <span className="flex flex-wrap items-center gap-x-1.5 text-2xs text-fg-muted">
      {IMPORT_WORDS.now}: <span className="text-fg">{now.words}</span>
      <SourceBadge p={p} at={c.at} />
    </span>
  );
}

function Review({
  draft,
  picked,
  onToggle,
}: {
  draft: ImportDraft;
  picked: ReadonlySet<string>;
  onToggle: (id: string) => void;
}) {
  const meta = useProfileMeta().data;
  const items = itemsOf(draft, meta);
  // CO-PRESENCE: the list of what the model found, one tick per item.
  const { ref: coItemsRef } = useCopresenceTarget("ui:people.import-source-items", IMPORT_WORDS.itemsLabel);
  // The check replaced the input: focus goes to what it found.
  const headingRef = useRef<HTMLHeadingElement>(null);
  useEffect(() => headingRef.current?.focus(), [draft]);
  const from = draft.filename;
  return (
    <div className="flex min-w-0 flex-col gap-3" data-testid="import-source-review">
      <section aria-label={IMPORT_WORDS.whatWasRead} className="flex flex-col gap-1 rounded border border-border bg-surface p-2.5">
        <h3 ref={headingRef} tabIndex={-1} className="text-xs font-medium text-fg outline-none" data-testid="import-source-found">
          {foundText(items.length, from)}
        </h3>
        <p className="text-2xs text-fg-muted" data-testid="import-source-attestation">
          {IMPORT_WORDS.fromLabel}: <span className="text-fg">{COLLECTED_FROM_LABEL[draft.collected_from]}</span> —{" "}
          {draft.attestation}
        </p>
        {draft.truncated && <p className="text-2xs text-warning">{truncatedText(draft.chars_read)}</p>}
      </section>

      {items.length === 0 ? (
        <p className="text-2xs text-fg-muted">{IMPORT_WORDS.nothingFound}</p>
      ) : (
        <div className="flex flex-col gap-1">
          <p className="text-2xs text-fg-muted">{IMPORT_WORDS.noneTicked}</p>
          <ul
            ref={coItemsRef}
            aria-label={IMPORT_WORDS.itemsLabel}
            className="flex flex-col"
            data-okuro-members="input[type=checkbox]"
          >
            {items.map((it) => (
              <li key={it.id} className="border-t border-border py-1.5 first:border-t-0">
                <label className="flex min-w-0 items-start gap-2 text-xs">
                  <input
                    type="checkbox"
                    className="mt-0.5"
                    checked={picked.has(it.id)}
                    onChange={() => onToggle(it.id)}
                    data-testid={`import-item-${it.id}`}
                  />
                  <span className="flex min-w-0 flex-col gap-0.5">
                    <span className="text-fg">
                      <span className="text-fg-muted">{it.label}: </span>
                      <span className="break-words font-medium">{it.value}</span>
                    </span>
                    <span className="break-words text-2xs text-fg-muted">
                      {IMPORT_WORDS.quote}: <q className="text-fg">{it.evidence}</q>
                    </span>
                    {it.now && <NowLine now={it.now} />}
                  </span>
                </label>
              </li>
            ))}
          </ul>
        </div>
      )}

      {draft.refused.length > 0 && (
        <section aria-label={IMPORT_WORDS.refusedHeading} className="flex flex-col gap-1">
          <h4 className="text-2xs font-medium text-fg">{IMPORT_WORDS.refusedHeading}</h4>
          <ul className="flex flex-col gap-0.5 text-2xs text-fg-muted">
            {draft.refused.map((r) => (
              <li key={`${r.field}-${r.reason}`}>
                <span className="text-fg">{fieldPathLabel(r.field, meta)}</span> —{" "}
                {IMPORT_REFUSAL_LABEL[r.reason] ?? r.reason}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

export function ImportSourceDialog({
  open,
  onOpenChange,
  personId,
  personName,
  lens,
  lensLabel,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  personId: string;
  personName: string;
  /** The Profile's "Applies to": "all" or a hat id — the traits land there. */
  lens: string;
  lensLabel: string;
}) {
  const { unlocked, requestUnlock } = useOwnerSession();
  const invalidate = useInvalidateNg();
  const fileRef = useRef<HTMLInputElement>(null);
  const fromId = useId();
  const [from, setFrom] = useState<CollectedFrom | null>(null);
  const [text, setText] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [picked, setPicked] = useState<ReadonlySet<string>>(new Set());

  // CO-PRESENCE: every control of the dialog is a point okuro can show.
  const { ref: coFromRef } = useCopresenceTarget("ui:people.import-source-from", IMPORT_WORDS.fromLabel);
  const { ref: coFileRef } = useCopresenceTarget("ui:people.import-source-file", IMPORT_WORDS.chooseFile);
  const { ref: coNotesRef } = useCopresenceTarget("ui:people.import-source-notes", IMPORT_WORDS.notesLabel);
  const { ref: coCheckRef } = useCopresenceTarget("ui:people.import-source-check", IMPORT_WORDS.check);
  const { ref: coStopRef } = useCopresenceTarget("ui:people.import-source-stop", IMPORT_WORDS.stop);
  const { ref: coSendRef } = useCopresenceTarget("ui:people.import-source-send", IMPORT_WORDS.send);
  const { ref: coBackRef } = useCopresenceTarget("ui:people.import-source-back", IMPORT_WORDS.back);
  const { ref: coCancelRef } = useCopresenceTarget("ui:people.import-source-cancel", IMPORT_WORDS.cancel);
  const { ref: coDoneRef } = useCopresenceTarget("ui:people.import-source-done", IMPORT_WORDS.done);

  // gcTime 0: the pasted text, the file and the quotes leave the MutationCache
  // as soon as nothing shows them (a reset, a close), not after five minutes.
  /** The check in flight: Stop, a close and a purge abort its fetch. */
  const abortRef = useRef<AbortController | null>(null);
  const [startedAt, setStartedAt] = useState(0);
  const check = useOwnerMutation<ImportDraft, Error, { input: ImportInput; signal: AbortSignal }>({
    gcTime: 0,
    retry: false, // a call that may run for minutes is never sent again on its own
    mutationFn: ({ input, signal }) => captureApi.importCheck(personId, input, signal),
    onSuccess: () => setPicked(new Set()), // a new check starts with nothing ticked
    onError: (e) => void refusedForLock(e, IMPORT_WORDS.notChecked),
  });
  const stopReading = () => {
    abortRef.current?.abort();
    abortRef.current = null;
  };
  const send = useOwnerMutation<ImportProposed, Error, { draftId: string; ids: string[] }>({
    gcTime: 0,
    retry: false,
    mutationFn: ({ draftId, ids }) => captureApi.importPropose(personId, draftId, ids),
    onSuccess: () => void invalidate(),
    onError: (e) => void refusedForLock(e, IMPORT_WORDS.notSent),
  });

  /** Drop the whole draft: the text, the file, the ticks, the model's quotes. */
  const clear = () => {
    stopReading();
    setFrom(null);
    setText("");
    setFile(null);
    setPicked(new Set());
    check.reset();
    send.reset();
  };
  const clearRef = useRef(clear);
  useEffect(() => {
    clearRef.current = clear; // the latest closure, for the two effects below
  });
  // Every opening and every closing starts clean: no quote lingers in memory.
  useEffect(() => clearRef.current(), [open]);
  // Lock, expiry or a 403: the purge drops the draft whatever the reason.
  useEffect(() => onOwnerPurge(() => clearRef.current()), []);

  const draft = check.data;
  const done = send.data;
  const ready = from != null && (file != null || text.trim().length > 0);

  const runCheck = () => {
    if (!unlocked) return requestUnlock(); // locked: no request
    if (!from || !ready) return;
    send.reset();
    stopReading();
    const controller = new AbortController();
    abortRef.current = controller;
    setStartedAt(Date.now());
    check.mutate({
      input: file ? { kind: "file", file, collected_from: from, lens } : { kind: "notes", text, collected_from: from, lens },
      signal: controller.signal,
    });
  };
  const runSend = () => {
    if (!unlocked) return requestUnlock();
    if (!draft || picked.size === 0) return;
    // In the order the review lists them: facts, then traits.
    const ids = [...draft.facts, ...draft.traits].map((i) => i.id).filter((id) => picked.has(id));
    send.mutate({ draftId: draft.draft_id, ids });
  };
  const back = () => {
    check.reset();
    send.reset();
    setPicked(new Set());
  };
  const toggle = (id: string) =>
    setPicked((p) => {
      const next = new Set(p);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const onPick = (e: ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0];
    e.target.value = ""; // the same file can be picked again
    if (!f) return;
    setFile(f);
    setText("");
    check.reset();
  };

  const doneRef = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (done) doneRef.current?.focus();
  }, [done]);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl" data-testid="import-source">
        <DialogHeader>
          <DialogTitle>{IMPORT_WORDS.open}</DialogTitle>
          <DialogDescription>{IMPORT_WORDS.description(personName)}</DialogDescription>
        </DialogHeader>

        {done ? (
          <p ref={doneRef} tabIndex={-1} role="status" className="text-xs text-fg outline-none" data-testid="import-source-sent">
            {sentText(done.proposals.length, done.skipped.length)}
          </p>
        ) : draft ? (
          <>
            <Review draft={draft} picked={picked} onToggle={toggle} />
            {send.isError && <Problem e={send.error} />}
          </>
        ) : (
          <div className="flex min-w-0 flex-col gap-3">
            <div className="flex flex-col gap-1">
              <span className="text-2xs font-medium text-fg-muted" id={fromId}>
                {IMPORT_WORDS.fromLabel}
                <span className="ml-1 font-normal text-fg-subtle">— {IMPORT_WORDS.fromHint}</span>
              </span>
              <Segmented<CollectedFrom | null>
                rootRef={coFromRef}
                options={COLLECTED_FROM.map((v) => ({ value: v, label: COLLECTED_FROM_LABEL[v] }))}
                value={from}
                onChange={setFrom}
                ariaLabelledBy={fromId}
              />
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button ref={coFileRef} size="sm" variant="outline" onClick={() => fileRef.current?.click()}>
                <FileUp className="h-3.5 w-3.5" />
                {IMPORT_WORDS.chooseFile}
              </Button>
              <span className="min-w-0 truncate text-2xs text-fg-muted" data-testid="import-source-file-name">
                {file ? file.name : IMPORT_WORDS.fileTypes}
              </span>
              <input
                ref={fileRef}
                type="file"
                accept={IMPORT_FILE_TYPES.join(",")}
                className="hidden"
                aria-label={IMPORT_WORDS.fileInput}
                data-testid="import-source-file"
                onChange={onPick}
              />
            </div>
            <Field label={IMPORT_WORDS.notesLabel} hint={IMPORT_WORDS.notesHint}>
              <Textarea
                ref={coNotesRef}
                rows={6}
                className="text-xs"
                value={text}
                onChange={(e) => {
                  setText(e.target.value);
                  if (e.target.value) setFile(null); // notes replace a picked file
                }}
              />
            </Field>
            <p className="text-2xs text-fg-muted">
              {IMPORT_WORDS.appliesTo}: <span className="text-fg">{lensLabel}</span>
            </p>
            {check.isPending && <Reading since={startedAt} />}
            {check.isError &&
              (isAborted(check.error) ? (
                <p role="status" className="text-2xs text-fg-muted" data-testid="import-source-stopped">
                  {IMPORT_WORDS.stopped}
                </p>
              ) : (
                <Problem e={check.error} />
              ))}
          </div>
        )}

        <DialogFooter>
          {done ? (
            <Button key="done" ref={coDoneRef} size="sm" onClick={() => onOpenChange(false)}>
              {IMPORT_WORDS.done}
            </Button>
          ) : draft ? (
            <>
              <Button key="back" ref={coBackRef} size="sm" variant="ghost" onClick={back} disabled={send.isPending}>
                {IMPORT_WORDS.back}
              </Button>
              <Button key="send" ref={coSendRef} size="sm" disabled={picked.size === 0 || send.isPending} onClick={runSend}>
                {send.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                {sendLabel(picked.size)}
              </Button>
            </>
          ) : (
            <>
              {check.isPending ? (
                <Button key="stop" ref={coStopRef} size="sm" variant="outline" onClick={stopReading}>
                  {IMPORT_WORDS.stop}
                </Button>
              ) : (
                <Button key="cancel" ref={coCancelRef} size="sm" variant="ghost" onClick={() => onOpenChange(false)}>
                  {IMPORT_WORDS.cancel}
                </Button>
              )}
              <Button
                key="check"
                ref={coCheckRef}
                size="sm"
                disabled={!ready || check.isPending}
                title={from == null ? IMPORT_WORDS.pickFrom : undefined}
                onClick={runCheck}
              >
                {check.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                {IMPORT_WORDS.check}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
