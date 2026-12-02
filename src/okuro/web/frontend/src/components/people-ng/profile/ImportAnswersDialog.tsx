/**
 * IMPORT ANSWERS — a returned self-service form, checked before anything is
 * written (contract r2 §1 M1, M3, M6, M7; critique §4).
 *
 *   Pick     the .json file the form saved, or its text pasted (phones)
 *   Check    POST …/selfform/import?dry_run=1 — nothing is written
 *   Review   who it writes to (form row · new person · email — unverified ·
 *            possible duplicate), stored vs typed email, low information,
 *            each key old value + source → new, "kept, no effect yet",
 *            refused keys in the server's plain words (by code), what happens
 *            to access needs, the server's warnings
 *   Apply    one click, or the two-step arm when the match is an unverified
 *            email (sent as `confirm_email_match`)
 *   Result   created / updated, the counts, a link to the person
 *
 * Opened from a person, both calls carry `person_id`: the server refuses a
 * file for anyone else. Already imported (409), expired (410) and another
 * person's file are plain sentences, never a raw error; anything else shows
 * the server's sentence with the raw answer folded.
 */

import { useEffect, useId, useRef, useState, type ChangeEvent, type ReactNode } from "react";
import { Loader2, Upload } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { StatusBadge } from "@/components/ui/status-badge";
import { Textarea } from "@/components/ui/textarea";
import { ErrorText } from "@/lib/error-toast";
import { profileV2Api, type SelfformDryRun, type SelfformImportOptions } from "@/lib/profile-v2-api";
import { ArmButton, Fact, Facts, Field, useInvalidateNg } from "../parts";
import { useProfileMeta, useSelfformInfo } from "./queries";
import { SOURCE_LABEL } from "./words";
import {
  accessText,
  applyIsFinal,
  appliedText,
  changeCount,
  emailWarning,
  importErrorSentence,
  keyLabel,
  lowInfoLines,
  matchDetail,
  matchHeadline,
  needsConfirm,
  parsePayload,
  recheckReason,
  refusalText,
  sourceText,
  valueText,
  type ImportStep,
} from "./selfform-words";
import { useOwnerMutation } from "../owner/session";

function Problem({ e, at }: { e: unknown; at: ImportStep }) {
  return (
    <p role="alert" className="rounded border border-error/40 bg-error-subtle px-2.5 py-2 text-2xs text-fg">
      {importErrorSentence(e, at) ?? <ErrorText e={e} />}
    </p>
  );
}

function Warning({ children, label }: { children: ReactNode; label: string }) {
  return (
    <div
      role="note"
      aria-label={label}
      className="flex flex-col gap-1 rounded border border-warning/40 bg-warning-subtle px-2.5 py-2 text-2xs text-fg"
    >
      {children}
    </div>
  );
}

/** The explanations of the effect column, visible under the table (not only on hover). */
const KEPT_TEXT = "Kept, no effect yet: okuro cannot act on this side of the slider yet. The value is kept and used once it can.";
const REPLACES_TEXT = "Replaces: “Either is fine” sends no instruction; it only replaces the weaker value stored now.";

function Review({ dry }: { dry: SelfformDryRun }) {
  const meta = useProfileMeta().data;
  const ids = useId();
  const keptId = `${ids}-kept`;
  const replacesId = `${ids}-replaces`;
  const anyKept = dry.changes.some((c) => c.effect === "kept_no_effect_yet");
  const anyReplaces = dry.changes.some((c) => c.effect === "no_instruction" && c.replaces);
  // The check replaced the input: focus goes to what it found, so a second
  // Enter cannot land on Apply unread.
  const headingRef = useRef<HTMLHeadingElement>(null);
  useEffect(() => headingRef.current?.focus(), [dry]);
  const detail = matchDetail(dry);
  const warn = emailWarning(dry);
  const low = lowInfoLines(dry.low_information);
  const access = accessText(dry.access);
  const email = dry.email;
  return (
    <div className="flex min-w-0 flex-col gap-3">
      <section aria-label="Who it writes to" className="flex flex-col gap-1.5 rounded border border-border bg-surface p-2.5">
        <h3 ref={headingRef} tabIndex={-1} className="text-xs font-medium text-fg outline-none" data-testid="import-headline">
          {matchHeadline(dry)}
        </h3>
        {warn && (
          <Warning label="Unverified email">
            <p>
              <span className="font-medium">Unverified email.</span> {warn}
            </p>
          </Warning>
        )}
        {detail && <p className="text-2xs text-fg-muted">{detail}</p>}
        {email && (email.payload || email.stored) && (
          <Facts>
            <Fact label="Email in the form">{email.payload || "—"}</Fact>
            {dry.match !== "new" && <Fact label="Stored email">{email.stored || "—"}</Fact>}
          </Facts>
        )}
      </section>

      {low.length > 0 && (
        <Warning label="Low information">
          <p className="font-medium">Low information — these answers say little.</p>
          {low.map((l) => (
            <p key={l} className="text-fg-muted">
              {l}
            </p>
          ))}
          <p className="text-fg-muted">An “Either is fine” replaces your view of that key. Ask again if this looks rushed.</p>
        </Warning>
      )}

      {dry.changes.length === 0 ? (
        <p className="text-2xs text-fg-muted">Nothing to write — every answer was skipped or refused.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-xs" aria-label="Changes">
            <thead>
              <tr className="text-left text-2xs text-fg-subtle">
                <th className="py-1 pr-3 font-medium">What</th>
                <th className="py-1 pr-3 font-medium">Stored now</th>
                <th className="py-1 pr-3 font-medium">From the form</th>
                <th className="py-1 font-medium">
                  <span className="sr-only">Effect</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {dry.changes.map((c) => (
                <tr key={`${c.kind}-${c.key}`} className="border-t border-border align-top" data-testid={`change-${c.key}`}>
                  <td className="py-1.5 pr-3 text-fg">{keyLabel(c.key, meta)}</td>
                  <td className="py-1.5 pr-3 text-fg-muted">
                    {c.old ? (
                      <>
                        {valueText(c.key, c.kind, c.old.value, meta)}{" "}
                        <span className="text-2xs text-fg-subtle">({sourceText(c.old)})</span>
                      </>
                    ) : (
                      <span className="text-fg-subtle">not set</span>
                    )}
                  </td>
                  <td className="py-1.5 pr-3 text-fg">
                    {c.new == null ? "cleared" : valueText(c.key, c.kind, c.new, meta)}
                  </td>
                  <td className="py-1.5">
                    {c.effect === "kept_no_effect_yet" ? (
                      <span aria-describedby={keptId}>
                        <StatusBadge tone="neutral" label="kept, no effect yet" />
                      </span>
                    ) : c.effect === "no_instruction" && c.replaces ? (
                      <span className="text-2xs text-warning" aria-describedby={replacesId}>
                        replaces {SOURCE_LABEL[c.replaces] ?? c.replaces}
                      </span>
                    ) : c.change === "unchanged" ? (
                      <span className="text-2xs text-fg-subtle">already stored</span>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {(anyKept || anyReplaces) && (
            <div className="mt-1.5 flex flex-col gap-0.5 text-2xs text-fg-muted">
              {anyKept && <p id={keptId}>{KEPT_TEXT}</p>}
              {anyReplaces && <p id={replacesId}>{REPLACES_TEXT}</p>}
            </div>
          )}
        </div>
      )}

      {dry.refused.length > 0 && (
        <section aria-label="Refused" className="flex flex-col gap-1">
          <h4 className="text-2xs font-medium text-fg">Refused — not written</h4>
          <ul className="flex flex-col gap-0.5 text-2xs text-fg-muted">
            {dry.refused.map((r) => (
              <li key={r.key}>
                <span className="text-fg">{keyLabel(r.key, meta)}</span> — {refusalText(r)}
              </li>
            ))}
          </ul>
        </section>
      )}

      {access && <p className="text-2xs text-fg-muted">{access}</p>}

      {(dry.warnings ?? []).map((w) => (
        <Warning key={w.code} label="Check the profile">
          <p>{w.message}</p>
        </Warning>
      ))}
    </div>
  );
}

export function ImportAnswersDialog({
  open,
  onOpenChange,
  personId,
  personName,
  onOpenPerson,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Opened from a person: both calls carry person_id, so the server refuses another person's file at the check. */
  personId?: string;
  personName?: string;
  /** Where "Open <person>" goes after the apply. */
  onOpenPerson?: (personId: string) => void;
}) {
  const invalidate = useInvalidateNg();
  // The server's limits (byte cap, days) — read, never copied (review m6).
  const limits = useSelfformInfo().data;
  const fileRef = useRef<HTMLInputElement>(null);
  const [text, setText] = useState("");
  const [fileName, setFileName] = useState<string | null>(null);
  const [parseError, setParseError] = useState<string | null>(null);
  const [payload, setPayload] = useState<Record<string, unknown> | null>(null);

  const dry = useOwnerMutation({
    mutationFn: (p: Record<string, unknown>) => profileV2Api.selfformDryRun(p, { personId }),
  });
  /** Why the plan on screen was checked again (review M2), or null. */
  const [recheck, setRecheck] = useState<string | null>(null);
  const apply = useOwnerMutation({
    mutationFn: ({ p, opts }: { p: Record<string, unknown>; opts: SelfformImportOptions }) =>
      profileV2Api.selfformApply(p, opts),
    onSuccess: () => void invalidate(),
    // The server would write something other than the reviewed plan: check
    // again and show the new plan — never apply what nobody reviewed.
    onError: (e, { p }) => {
      const reason = recheckReason(e);
      if (!reason) return;
      setRecheck(reason);
      apply.reset();
      dry.mutate(p);
    },
  });

  // Every opening starts clean: no answers of the last file linger.
  useEffect(() => {
    if (!open) return;
    setText("");
    setFileName(null);
    setParseError(null);
    setPayload(null);
    setRecheck(null);
    dry.reset();
    apply.reset();
  }, [open]);

  const check = () => {
    const parsed = parsePayload(text, limits?.max_bytes);
    if (!parsed.ok) {
      setParseError(parsed.error);
      return;
    }
    setParseError(null);
    setRecheck(null);
    setPayload(parsed.payload);
    dry.mutate(parsed.payload);
  };

  const back = () => {
    setRecheck(null);
    dry.reset();
    apply.reset();
  };

  const onPick = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = ""; // the same file can be picked again
    if (!file) return;
    setFileName(file.name);
    setParseError(null);
    dry.reset();
    setText(await file.text());
  };

  const result = dry.data;
  const done = apply.data;
  // After the apply the Review (and its focused heading) is gone: focus the result.
  const doneRef = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (done) doneRef.current?.focus();
  }, [done]);
  // Only "already imported" and "expired" end the import; a changed plan is checked again (onError).
  const final = apply.isError && applyIsFinal(apply.error);
  const name = result?.display_name || "this person";
  const confirm = result ? needsConfirm(result) : false;
  // The apply names the reviewed plan: its person and its digest (review M2).
  const send = () =>
    payload &&
    result &&
    apply.mutate({
      p: payload,
      opts: { personId: result.person_id, plan: result.plan, confirmEmailMatch: needsConfirm(result) },
    });

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl" data-testid="import-answers">
        <DialogHeader>
          <DialogTitle>Import answers</DialogTitle>
          <DialogDescription>
            A filled self-service form. okuro checks it first and shows what would change; nothing is written until you
            apply.
          </DialogDescription>
        </DialogHeader>

        {/* One polite live region announces what the check found; the focus moves there too. */}
        <p className="sr-only" aria-live="polite" data-testid="import-announce">
          {result && !done ? `${recheck ? `${recheck} ` : ""}Checked. ${matchHeadline(result)}. ${changeCount(result)}.` : ""}
        </p>
        {done ? (
          <p ref={doneRef} tabIndex={-1} role="status" className="text-xs text-fg outline-none">
            {appliedText(done)}
          </p>
        ) : result ? (
          <>
            {recheck && (
              <Warning label="Checked again">
                <p>{recheck}</p>
              </Warning>
            )}
            <Review dry={result} />
            {apply.isError && <Problem e={apply.error} at={{ step: "apply", forPerson: !!personId, personName, limits }} />}
          </>
        ) : (
          <div className="flex min-w-0 flex-col gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <Button size="sm" variant="outline" onClick={() => fileRef.current?.click()}>
                <Upload className="h-3.5 w-3.5" />
                Choose file
              </Button>
              <span className="min-w-0 truncate text-2xs text-fg-muted">{fileName ?? "or paste the text below"}</span>
              <input
                ref={fileRef}
                type="file"
                accept="application/json,.json"
                className="hidden"
                aria-label="Answer file"
                data-testid="import-file"
                onChange={(e) => void onPick(e)}
              />
            </div>
            <Field label="Answers" hint="the .json file's text">
              <Textarea
                rows={6}
                className="font-mono text-2xs"
                value={text}
                onChange={(e) => {
                  setText(e.target.value);
                  setParseError(null);
                }}
              />
            </Field>
            {parseError && (
              <p role="alert" className="text-2xs text-error">
                {parseError}
              </p>
            )}
            {dry.isError && <Problem e={dry.error} at={{ step: "check", forPerson: !!personId, personName, limits }} />}
          </div>
        )}

        <DialogFooter>
          {done ? (
            <>
              {onOpenPerson && done.person_id !== personId && (
                <Button
                  key="open"
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    onOpenPerson(done.person_id);
                    onOpenChange(false);
                  }}
                >
                  Open {done.display_name}
                </Button>
              )}
              <Button key="done" size="sm" onClick={() => onOpenChange(false)}>
                Done
              </Button>
            </>
          ) : result ? (
            <>
              <Button key="back" size="sm" variant="ghost" onClick={back} disabled={apply.isPending}>
                Back
              </Button>
              {confirm && !final ? (
                <ArmButton
                  key="apply-arm"
                  label={`Apply to ${name}`}
                  armedLabel={`Yes, this is ${name} — apply`}
                  pending={apply.isPending}
                  onConfirm={send}
                  resetKey={result}
                />
              ) : (
                <Button key="apply" size="sm" disabled={apply.isPending || final} onClick={send}>
                  {apply.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                  Apply
                </Button>
              )}
            </>
          ) : (
            <>
              <Button key="cancel" size="sm" variant="ghost" onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button key="check" size="sm" disabled={!text.trim() || dry.isPending} onClick={check}>
                {dry.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                Check answers
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
