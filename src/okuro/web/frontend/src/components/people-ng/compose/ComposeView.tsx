/**
 * COMPOSE — one text, many recipients (spec draft r3 §4, contract §4.4–4.5).
 *
 *   1  Text (+ optional context)
 *   2  Recipients — people and/or channels
 *   3  Mode — Specific (one version each) | General (one for the group)
 *   4  Check the facts that must survive — optional ledger, owner confirms
 *   5  Run → results: a card per result (Specific) or one card with a
 *      per-member check matrix (General); an escalation notice when the server
 *      switched General to Specific (language or address-form mismatch)
 *
 * Input on the left, results on the right once there is room; each column
 * scrolls inside the frame's leaf box (`.sh-bounded`, memory 9c2d569c).
 */

import { useMemo, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router";
import { Loader2, Send } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { Dock } from "@/components/ui/dock";
import { DockFunctionsProvider, useElementDock } from "@/hooks/use-element-dock";
import { Input } from "@/components/ui/input";
import { Segmented } from "@/components/ui/segmented";
import { Textarea } from "@/components/ui/textarea";
import {
  profileV2Api,
  type ComposeMode,
  type ComposeRequest,
  type ComposeResponse,
  type Recipient,
} from "@/lib/profile-v2-api";
import { useProfileMeta } from "../profile/queries";
import { keyLabel } from "../profile/selfform-words";
import { ClaimMatrix } from "./ClaimMatrix";
import { LedgerStep } from "./LedgerStep";
import { useRecipientNames } from "./names";
import { RecipientPicker } from "./RecipientPicker";
import { ResultCard } from "./ResultCard";
import { MODE_TEXT, composeErrorText, liveLedger, runBlocker, type LedgerState } from "./words";
import { useOwnerMutation } from "../owner/session";

const MODES: { value: ComposeMode; label: string }[] = [
  { value: "specific", label: "Specific" },
  { value: "general", label: "General" },
];

function Step({ n, title, children }: { n: number; title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2" aria-label={title}>
      <h3 className="flex items-center gap-2 text-xs font-semibold text-fg">
        <span className="flex h-5 w-5 items-center justify-center rounded-full bg-surface-subtle text-2xs text-fg-muted">
          {n}
        </span>
        {title}
      </h3>
      {children}
    </section>
  );
}

export function ComposeView() {
  // CO-PRESENCE: the text, the recipients, the mode and Run are steps of okuro's guide.
  // Run asks a model to write each version (nothing is sent to the recipients); okuro never presses it.
  const { ref: coTextRef } = useCopresenceTarget("ui:compose.text", "Text to compose");
  // ELEMENT MODE (owner 2026-11-27): a result card's Copy is this view's one Dock at the card
  const results = useElementDock(() => null);
  const { ref: coResultActions } = useCopresenceTarget("ui:compose.result-actions", "Result functions");
  const { ref: coRecipientsRef } = useCopresenceTarget("ui:compose.recipients", "Recipients");
  const { ref: coRunRef } = useCopresenceTarget("ui:compose.run", "Run");
  // "Write to" on a person page lands here with `?to=<person id>` preselected,
  // plus `&channel=<id>` when that person has exactly one active channel
  // (person/model.ts writeToPath). A channel alone picks nothing.
  const [params] = useSearchParams();
  const to = params.get("to");
  const channel = params.get("channel");
  const [text, setText] = useState("");
  const [context, setContext] = useState("");
  const [recipients, setRecipients] = useState<Recipient[]>(() =>
    to ? [channel ? { person_id: to, channel_id: channel } : { person_id: to }] : [],
  );
  const [mode, setMode] = useState<ComposeMode>("specific");
  const [ledger, setLedger] = useState<LedgerState>({ status: "none" });
  const [response, setResponse] = useState<ComposeResponse | null>(null);

  const names = useRecipientNames();
  const metaQ = useProfileMeta();
  const labelOf = useMemo(() => (key: string) => keyLabel(key, metaQ.data), [metaQ.data]);

  const run = useOwnerMutation({
    mutationFn: (body: ComposeRequest) => profileV2Api.compose(body),
    onSuccess: setResponse,
  });

  const live = liveLedger(ledger, text);
  const blocker = runBlocker(text, recipients, ledger);
  const submit = () => {
    const body: ComposeRequest = { text, mode, recipients };
    if (live.status === "confirmed") body.ledger = { source_hash: live.sourceHash, claims: live.claims };
    if (context.trim()) body.context = context.trim();
    run.mutate(body);
  };

  return (
    <DockFunctionsProvider value={results.host}>
    <div ref={results.surface} className="@container sh-bounded relative flex min-h-0 flex-col overflow-hidden @3xl:flex-row">
      <div className="sh-bounded-scroll flex min-h-0 flex-col gap-5 overflow-y-auto border-border p-4 @3xl:w-1/2 @3xl:border-r">
        <Step n={1} title="Text">
          <Textarea
            ref={coTextRef}
            rows={8}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="Write what you want to say once — each recipient gets it in their shape."
            aria-label="Text to compose"
          />
          <Input
            className="h-8"
            value={context}
            onChange={(e) => setContext(e.target.value)}
            placeholder="Context (optional) — e.g. a reply to their question about budget"
            aria-label="Context"
          />
        </Step>

        <Step n={2} title="Recipients">
          <div ref={coRecipientsRef} data-okuro-members="button[aria-pressed]">
            <RecipientPicker value={recipients} onChange={setRecipients} />
          </div>
        </Step>

        <Step n={3} title="Mode">
          <Segmented ariaLabel="Mode" value={mode} onChange={setMode} options={MODES} />
          <p className="text-2xs text-fg-muted">{MODE_TEXT[mode]}</p>
        </Step>

        <Step n={4} title="Facts">
          <LedgerStep text={text} state={ledger} onChange={setLedger} />
        </Step>

        <div className="flex flex-col items-end gap-1">
          <Button ref={coRunRef} size="sm" disabled={blocker != null || run.isPending} onClick={submit}>
            {run.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Send className="h-3.5 w-3.5" />}
            {run.isPending ? "Composing…" : `Run for ${recipients.length || "—"}`}
          </Button>
          {blocker && <p className="text-2xs text-fg-subtle">{blocker}</p>}
        </div>
      </div>

      <div
        ref={results.scroller}
        className="sh-bounded-scroll flex min-h-0 flex-col gap-3 overflow-y-auto border-t border-border p-4 @3xl:w-1/2 @3xl:border-t-0"
        aria-label="Results"
        role="region"
        aria-busy={run.isPending}
      >
        {run.isError ? (
          <p role="alert" className="rounded-md border border-border px-3 py-4 text-xs text-error">
            {composeErrorText(run.error)}
          </p>
        ) : run.isPending && !response ? (
          <p role="status" className="py-8 text-center text-xs text-fg-muted">
            Composing {recipients.length} version{recipients.length === 1 ? "" : "s"}…
          </p>
        ) : !response ? (
          <p className="py-8 text-center text-xs text-fg-muted">
            Results appear here: the text for each recipient, the instructions used and what was checked.
          </p>
        ) : (
          <>
            {response.escalated && (
              <div role="status" className="rounded-md border border-warning/40 bg-warning-subtle px-3 py-2 text-xs text-fg">
                <span className="font-medium">Sent as Specific instead of General.</span>{" "}
                {response.escalation_reason ?? "The group could not share one version."}
              </div>
            )}
            {response.ledger.partial && (
              <p role="status" className="text-2xs text-fg-muted">
                The fact check was partial (its model step failed): only rule-based claims were checked.
              </p>
            )}
            {response.results.length > 0 && response.matrix && (
              <ClaimMatrix
                matrix={response.matrix}
                claims={response.ledger.claims}
                results={response.results}
                personName={names.person}
              />
            )}
            {response.results.length === 0 ? (
              <p className="text-xs text-fg-muted">The server returned no result.</p>
            ) : (
              response.results.map((r, i) => (
                <ResultCard
                  key={`${r.spec_hash}-${i}`}
                  result={r}
                  mode={response.mode}
                  claims={response.ledger.claims}
                  personName={names.person}
                  channelLabel={names.channel}
                  labelOf={labelOf}
                />
              ))
            )}
          </>
        )}
      </div>
      <Dock id="compose" label="Result functions" containerRef={results.containerRef} groups={[]} selection={results.selection}
        rootRef={results.key ? coResultActions : undefined} />
    </div>
    </DockFunctionsProvider>
  );
}
