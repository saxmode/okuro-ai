/**
 * "ASK THEM TO FILL IT" / "BLANK FORM" — download the offline self-service
 * form (contract r2 §2–§3, critique M9, m1, m3).
 *
 *   Language     en · de · fr · it; an unreviewed translation says so, and
 *                `allow_unreviewed` is sent ONLY when the owner turns on
 *                "Send it anyway" — never on their behalf
 *   PRE-FILLED   from what okuro knows about the owner (owner decision
 *                2026-11-29, "you know who i am"; GET /selfform/sender, the
 *                hat that speaks to this person). Every field stays editable;
 *                an edit is for this download only.
 *   Sender       his full name — {sender}, in every sentence of the form;
 *                blank = the owner's profile name
 *   Responsible  the notice's "Responsible:" line, once: "<name>, <role>,
 *                <company>" of that hat (lead ruling 2026-11-29); blank = the
 *                sender; sent in the request body, kept only in the file
 *   Contact      the email the form's privacy notice names (review d5204cc4
 *                §3, required): that hat's email; sent in the request body
 *                and kept only in the file
 *   Gaps         what okuro does not know yet is said ONCE, with where to add
 *                it (Settings › Identity, People › Hats) — never a silent
 *                empty field
 *   Download     a POST (a per-person download issues a row), the bearer in
 *                the header; the file is saved under the name the server
 *                gives it (okuro-profile-<row id>-<lang>.html)
 *
 * A per-person file holds no name and no values — only the row id — so a
 * forwarded copy reveals nothing; a blank file may go to many people.
 */

import { useId, useState } from "react";
import { Download, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Segmented } from "@/components/ui/segmented";
import { Switch } from "@/components/ui/switch";
import { toast } from "@/components/ui/toast";
import { ErrorText } from "@/lib/error-toast";
import type { Scope } from "@/lib/people-ng-api";
import { profileV2Api, type SelfformFile } from "@/lib/profile-v2-api";
import { Field, Loading } from "../parts";
import { useNotices, useSelfformInfo, useSelfformSender } from "./queries";
import { downloadErrorSentence, languageName, selfformPause, senderGapSentence } from "./selfform-words";
import { useOwnerMutation } from "../owner/session";
import { useCopresenceTarget } from "@/shell/chat/copresence";

/** `scope` decides the notice pause: a test person (synthetic) is exempt (review m9). */
export type SelfformTarget = { kind: "person"; personId: string; personName: string; scope?: Scope } | { kind: "blank" };

function saveFile({ blob, filename }: SelfformFile) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export function SelfformSend({ target, onDone }: { target: SelfformTarget; onDone?: () => void }) {
  const info = useSelfformInfo();
  const languages = info.data?.languages ?? [];
  const labelId = useId();
  const [lang, setLang] = useState("en");
  const [allow, setAllow] = useState(false);
  const person = target.kind === "person" ? target : null;
  // null = not edited: the field shows okuro's default (owner decision 2026-11-29).
  const [senderEdit, setSender] = useState<string | null>(null);
  const [responsibleEdit, setResponsible] = useState<string | null>(null);
  const [contactEdit, setContact] = useState<string | null>(null);
  const defaults = useSelfformSender(person ? person.personId : null).data;
  const sender = senderEdit ?? defaults?.sender ?? "";
  const responsible = responsibleEdit ?? defaults?.responsible ?? "";
  const contact = contactEdit ?? defaults?.email ?? "";
  const gaps = senderGapSentence(defaults?.missing);
  const { ref: coResponsibleRef } = useCopresenceTarget("ui:people.selfform-responsible", "Responsible");
  const { ref: coContactRef } = useCopresenceTarget("ui:people.selfform-contact", "Contact email");
  const noContact = !contact.trim();
  const chosen = languages.find((l) => l.code === lang) ?? languages[0];
  // null = the server did not say: shown as unreviewed, the download still tries.
  const unreviewed = chosen?.reviewed !== true;
  const blocked = chosen?.reviewed === false && !allow;
  const days = info.data?.expires_days;
  // A person whose scope is not known is a real person: paused like one.
  const paused = selfformPause(useNotices().data?.notices, person ? (person.scope ?? "professional") : null);

  const download = useOwnerMutation({
    mutationFn: () => {
      if (!chosen) throw new Error("no language");
      const sendAnyway = unreviewed && allow;
      return person
        ? profileV2Api.selfformDownload(person.personId, chosen.code, sendAnyway, sender, contact, responsible)
        : profileV2Api.selfformBlank(chosen.code, sendAnyway, sender, contact, responsible);
    },
    onSuccess: (file) => {
      saveFile(file);
      toast.success(`Form saved as ${file.filename}`, {
        description: person
          ? `Send it to ${person.personName}. When the answers come back, use Import answers.`
          : "One file can go to many people. Each returned answer creates or matches a person when you import it.",
      });
      onDone?.();
    },
  });

  const title = person ? "Ask them to fill it" : "Blank form";
  // No languages route, or no catalogue: this server has no self-form to offer (no fallback list — review m6).
  if (info.isLoading) return <Loading label="Loading the form languages…" />;
  if (!chosen) {
    return (
      <div role="group" aria-label={title} className="flex flex-col gap-2 rounded-md border border-border bg-surface p-3">
        <p role="status" className="text-2xs text-fg-muted">
          The self-service form is not available on this server yet.
        </p>
        {onDone && (
          <div className="flex justify-end">
            <Button size="xs" variant="ghost" onClick={onDone}>
              Close
            </Button>
          </div>
        )}
      </div>
    );
  }
  return (
    <div
      role="group"
      aria-label={title}
      className="flex flex-col gap-2 rounded-md border border-border bg-surface p-3"
      data-testid={person ? "selfform-send" : "selfform-blank"}
    >
      <p className="text-2xs text-fg-muted">
        {person
          ? `An offline page ${person.personName} fills in alone; it saves their answers as a file they send back. It greets them without a name and holds no values — only a form number.${days ? ` Answers can be imported for ${days} days.` : ""}`
          : "An offline page for anyone: each person enters their own name, fills it in and sends back the file it saves. Nothing is created until you import an answer."}
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <span id={labelId} className="text-2xs font-medium text-fg-muted">
          Language
        </span>
        <Segmented
          options={languages.map((l) => ({ value: l.code, label: languageName(l) }))}
          value={chosen.code}
          onChange={(v) => {
            setLang(v);
            setAllow(false);
            download.reset();
          }}
          ariaLabelledBy={labelId}
        />
      </div>
      {unreviewed && (
        <div className="flex flex-col gap-1.5 rounded border border-warning/40 bg-warning-subtle px-2.5 py-2 text-2xs">
          <p className="text-fg">
            <span className="font-medium">Translation not yet reviewed.</span>{" "}
            <span className="text-fg-muted">
              {chosen.note ||
                "Nobody has checked this wording yet; a drifted item measures something else. Fine for a test, not for a real send."}
            </span>
          </p>
          <span className="flex items-center gap-2 text-fg-muted">
            <Switch
              checked={allow}
              onCheckedChange={(v) => {
                setAllow(v);
                download.reset();
              }}
              aria-label="Send it anyway — I know the wording is not reviewed"
            />
            Send it anyway — I know the wording is not reviewed
          </span>
        </div>
      )}
      {paused && (
        <p role="status" className="text-2xs text-fg" data-testid="selfform-paused">
          {paused}
        </p>
      )}
      {gaps && (
        <p className="type-small text-fg-muted" data-testid="selfform-sender-gaps">
          {gaps}
        </p>
      )}
      <Field label="Sender" hint="your full name, as every sentence of the form says it; from your profile">
        <Input className="h-8" value={sender} onChange={(e) => setSender(e.target.value)} />
      </Field>
      <Field label="Responsible" hint="the notice's “Responsible:” line, once — your name, role and company, from your hat">
        <Input
          ref={coResponsibleRef}
          className="h-8"
          value={responsible}
          onChange={(e) => {
            setResponsible(e.target.value);
            download.reset();
          }}
        />
      </Field>
      <Field label="Contact email" hint="required; your hat's email; the form's privacy notice names it as the address to write to, and it is kept only in the file">
        <Input
          ref={coContactRef}
          className="h-8"
          type="email"
          required
          aria-required="true"
          autoComplete="email"
          value={contact}
          onChange={(e) => {
            setContact(e.target.value);
            download.reset();
          }}
        />
      </Field>
      {download.isError && (
        <p role="alert" className="text-2xs text-error">
          {downloadErrorSentence(download.error) ?? <ErrorText e={download.error} />}
        </p>
      )}
      <div className="flex flex-wrap justify-end gap-2">
        {onDone && (
          <Button size="xs" variant="ghost" onClick={onDone}>
            Cancel
          </Button>
        )}
        <Button size="xs" disabled={!!paused || blocked || noContact || download.isPending} onClick={() => download.mutate()}>
          {download.isPending ? <Loader2 className="h-3 w-3 animate-spin" /> : <Download className="h-3 w-3" />}
          Download form ({languageName(chosen)})
        </Button>
      </div>
    </div>
  );
}
