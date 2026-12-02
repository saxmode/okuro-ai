/**
 * A channel's RESOLUTION (`GET /channels/{id}/resolve`) as one card, and the
 * translate box that sends text through it (`POST /channels/{id}/translate`).
 *
 * The card reads top-down in the order the resolver decides: who speaks, to
 * whom, under which brand and register, in which container — then what the
 * recipient's role needs, what is unknown, what to watch, and WHY, as the
 * ordered rule trace the backend returns. Nothing is re-derived here.
 */

import { useState, type ReactNode } from "react";
import { Copy, Languages, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { MarkdownContent } from "@/components/ui/markdown-content";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { StatusBadge } from "@/components/ui/status-badge";
import { toast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { peopleNgApi, type AgentResolve, type Resolution, type TranslateResult } from "@/lib/people-ng-api";
import { Dash, Fact, Facts, errorText } from "./parts";
import { SENDER_WORDS, hatText, modalityLabel, senderStanceNoneText, toleranceText } from "./words";
import { useOwnerMutation } from "./owner/session";

/** What each brand rule means, in words (PLAN v2 §3, channel_resolve). */
export const BRAND_RULE_TEXT: Record<Resolution["brand"]["rule"], string> = {
  override: "set on the channel",
  customer_side: "the recipient's company — they are the customer",
  internal: "shared company — internal",
  own_offer: "your hat's company — your own offer",
  none: "no brand — private",
};

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-1.5 border-t border-border pt-3 first:border-t-0 first:pt-0">
      <h3 className="text-2xs font-semibold text-fg-muted">{title}</h3>
      {children}
    </section>
  );
}

export function ResolutionCard({ r }: { r: Resolution | AgentResolve }) {
  const { sender, recipient, brand, modality, role_requirements: rr, sender_stance: stance, profile } = r;
  // The agent level carries only the chosen container (AgentResolve): the
  // reasons, alternatives and tolerance come from v2 values and show unlocked.
  const alternatives = modality.alternatives ?? [];
  const reasons = modality.reasons;
  return (
    <div className="flex flex-col gap-3 rounded-md border border-border bg-surface p-4" data-testid="resolution-card">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-semibold text-fg">{r.channel.label}</span>
        {r.channel.status === "archived" && <StatusBadge tone="neutral" label="Archived" />}
      </div>

      {r.warnings.length > 0 && (
        <ul className="flex flex-col gap-1" aria-label="Warnings">
          {r.warnings.map((w, i) => (
            <li key={`${w.kind}-${i}`} className="flex items-baseline gap-2 text-xs">
              <StatusBadge tone="warning" label={w.kind.replace(/_/g, " ")} showDot className="shrink-0 whitespace-nowrap" />
              <span className="text-fg">{w.message}</span>
            </li>
          ))}
        </ul>
      )}

      <Section title="Who">
        <Facts>
          <Fact label="Sender">
            {sender.label}
            {(sender.role || sender.company_name) && (
              <span className="text-fg-muted"> · {[sender.role, sender.company_name].filter(Boolean).join(" @ ")}</span>
            )}
          </Fact>
          <Fact label="Recipient">
            {recipient.person.display_name}
            <span className="text-fg-muted">
              {" · "}
              {recipient.capacity === "private" ? "private capacity" : recipient.hat ? hatText(recipient.hat) : "hat removed"}
            </span>
          </Fact>
          <Fact label="Relation">{r.relation_label ?? <Dash />}</Fact>
        </Facts>
      </Section>

      <Section title="Shape">
        <Facts>
          <Fact label="Brand">
            {brand.company_name ?? brand.brand_id ?? "none"}
            <span className="ml-2 text-fg-muted">
              rule <code className="text-fg-subtle">{brand.rule}</code> — {BRAND_RULE_TEXT[brand.rule]}
            </span>
          </Fact>
          <Fact label="Register">{r.register}</Fact>
          <Fact label="Language">{r.language ?? <span className="text-fg-muted">not set — the source's</span>}</Fact>
          <Fact label="Container">
            {modality.container ? (
              <span className="font-medium">{modalityLabel(modality.container)}</span>
            ) : (
              // Every container is prohibited for this person (warning no_allowed_container).
              <span className="font-medium text-error">No allowed format — check communication needs</span>
            )}
            {alternatives.length > 0 && (
              <span className="ml-2 text-fg-muted">
                alternatives: {alternatives.map(modalityLabel).join(", ")}
              </span>
            )}
          </Fact>
          {reasons === undefined ? (
            <Fact label="Reasons">
              <span className="text-fg-muted">Unlock the owner view to see why this container</span>
            </Fact>
          ) : (
            <>
              <Fact label="Reasons">
                {reasons.length ? (
                  <ul className="list-disc pl-4">
                    {reasons.map((x, i) => (
                      <li key={i}>{x}</li>
                    ))}
                  </ul>
                ) : (
                  <Dash />
                )}
              </Fact>
              <Fact label="Tolerance">{toleranceText(modality.tolerance)}</Fact>
            </>
          )}
        </Facts>
      </Section>

      <Section title="Role requirements">
        {rr ? (
          <Facts>
            <Fact label="Role class">{rr.role_class}</Fact>
            <Fact label="Decides">{rr.decides}</Fact>
            <Fact label="Information need">{rr.information_need}</Fact>
            <Fact label="Cadence">{rr.cadence}</Fact>
            <Fact label="Format">{rr.format}</Fact>
            {rr.rights_note && <Fact label="Rights">{rr.rights_note}</Fact>}
          </Facts>
        ) : (
          <p className="text-2xs text-fg-muted">
            None — the recipient's hat has no role class. Set one on their hat to get requirements.
          </p>
        )}
      </Section>

      {/* The SENDER side (W3b): what the owner hat's role class — or the
          relation that outranks it — keeps in the text. Server-resolved. */}
      <Section title={SENDER_WORDS.section}>
        {stance?.line ? (
          <Facts>
            <Fact label="Role class">{stance.role_class}</Fact>
            <Fact label="Voice">{stance.line}</Fact>
            <Fact label="Register default">
              {stance.register ? SENDER_WORDS.registerDefault(stance.register) : <Dash />}
            </Fact>
            <Fact label="From">{stance.via}</Fact>
          </Facts>
        ) : (
          <p className="text-2xs text-fg-muted">
            {stance ? SENDER_WORDS.noneDefined(stance.role_class, stance.via) : senderStanceNoneText(r)}
          </p>
        )}
      </Section>

      <Section title="Profile">
        <Facts>
          {profile ? (
            <>
              <Fact label="Preferences set">
                {profile.sliders_set} of {profile.sliders_total} · {profile.practical_set} practical
              </Fact>
              {profile.held_out > 0 && (
                <Fact label="Held back">
                  {profile.held_out} not used — no one knows who wrote {profile.held_out === 1 ? "it" : "them"}
                </Fact>
              )}
            </>
          ) : (
            // The agent level carries no profile (B1): the counts are owner level.
            <Fact label="Preferences">
              <span className="text-fg-muted">Unlock the owner view to see what is set</span>
            </Fact>
          )}
          <Fact label="Lens">{r.lens_key ?? <Dash />}</Fact>
        </Facts>
      </Section>

      <Section title="Why">
        {r.why.length ? (
          <ol className="list-decimal pl-5 font-mono text-2xs text-fg" aria-label="Why">
            {r.why.map((w, i) => (
              <li key={i} className="py-0.5">
                {w}
              </li>
            ))}
          </ol>
        ) : (
          <p className="text-2xs text-fg-muted">The resolver returned no trace.</p>
        )}
      </Section>
    </div>
  );
}

/**
 * A server without the translate route answers 404 (not mounted) or 501 (not
 * implemented). That is "not available yet", not an error: the card above
 * works without it (contract v2.1, cut line).
 */
export function translateUnavailable(err: unknown): boolean {
  return err instanceof ApiError && (err.status === 404 || err.status === 501);
}

/** 502 = the model failed or refused (W1's status table); the detail says which. */
export function translateErrorText(err: unknown): string {
  if (err instanceof ApiError && err.status === 502) return `The model failed or refused — ${errorText(err)}`;
  return errorText(err);
}

export function TranslateBox({
  channelId,
  archived,
  hatRetired = false,
}: {
  channelId: string;
  archived: boolean;
  /** The channel's owner hat is retired: the server answers 400, so do not offer the call. */
  hatRetired?: boolean;
}) {
  const [text, setText] = useState("");
  const [context, setContext] = useState("");
  const [result, setResult] = useState<TranslateResult | null>(null);
  const run = useOwnerMutation({
    mutationFn: () =>
      peopleNgApi.translate(channelId, { text, ...(context.trim() ? { context: context.trim() } : {}) }),
    onSuccess: setResult,
  });
  const unavailable = translateUnavailable(run.error);

  return (
    <section className="flex flex-col gap-2 rounded-md border border-border bg-surface p-4" aria-label="Translate">
      <h3 className="text-xs font-semibold text-fg">Translate through this channel</h3>
      <Textarea
        rows={5}
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder="Write what you want to say — it comes back in this channel's shape."
        aria-label="Text to translate"
      />
      <div className="flex flex-wrap items-center gap-2">
        <Input
          className="h-8 min-w-0 flex-1"
          value={context}
          onChange={(e) => setContext(e.target.value)}
          placeholder="Context (optional) — e.g. reply to their question about budget"
          aria-label="Context"
        />
        <Button
          size="sm"
          disabled={!text.trim() || run.isPending || unavailable || archived || hatRetired}
          onClick={() => run.mutate()}
        >
          {run.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Languages className="h-3.5 w-3.5" />}
          {run.isPending ? "Translating…" : "Translate"}
        </Button>
      </div>
      {archived ? (
        <p className="text-2xs text-fg-muted">
          This channel is archived, so it does not translate. Restore it in the person's Channels tab first.
        </p>
      ) : (
        hatRetired && (
          <p className="text-2xs text-fg-muted">
            The owner hat is retired, so this channel does not translate. Make the hat active in HATS first.
          </p>
        )
      )}
      {unavailable ? (
        <p role="status" className="text-2xs text-fg-muted">
          Translate not available yet — this server has no translate route. Everything above works without it.
        </p>
      ) : (
        run.isError && (
          <p role="alert" className="text-2xs text-error">
            {translateErrorText(run.error)}
          </p>
        )
      )}
      {result && (
        <div className="flex flex-col gap-2 border-t border-border pt-3">
          <div className="flex items-center justify-between">
            <span className="text-2xs font-semibold text-fg-muted">Result</span>
            <Button
              size="xs"
              variant="ghost"
              onClick={() =>
                navigator.clipboard?.writeText(result.translated_text).then(
                  () => toast.success("Copied"),
                  () => toast.error("Could not copy"),
                )
              }
            >
              <Copy className="h-3 w-3" />
              Copy
            </Button>
          </div>
          {/* The model answers in Markdown (measured: bold headings + bullets for a
              deck container), so it is rendered with the kit's compact sizes;
              Copy keeps the raw text. */}
          <div className="rounded-md bg-surface-elevated p-3 text-fg" data-testid="translated-text">
            <MarkdownContent>{result.translated_text}</MarkdownContent>
          </div>
          {result.why.length > 0 && (
            <ol className="list-decimal pl-5 font-mono text-2xs text-fg-muted" aria-label="Translation why">
              {result.why.map((w, i) => (
                <li key={i}>{w}</li>
              ))}
            </ol>
          )}
          {result.log_id && <p className="text-2xs text-fg-subtle">Logged as {result.log_id}</p>}
        </div>
      )}
    </section>
  );
}
