/**
 * "CHECK THE FACTS THAT MUST SURVIVE" — the claim ledger (contract §4.4). The
 * server proposes each claim's tier; the owner flips must / may per claim and
 * confirms. A confirmed ledger goes out with Run; a must-claim missing from a
 * render then BLOCKS that result (spec r3 §4.5). Skipping lets the server use
 * its own proposal.
 *
 * The ledger belongs to the text it was built from: editing the text drops it
 * (`liveLedger`), so a stale ledger can never be sent.
 */

import { Check, ListChecks, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { Segmented } from "@/components/ui/segmented";
import { StatusBadge } from "@/components/ui/status-badge";
import { profileV2Api, routeMissing, type ClaimTier } from "@/lib/profile-v2-api";
import { errorText } from "../parts";
import { TIER_LABEL, isStale, liveLedger, setTier, type LedgerState } from "./words";
import { useOwnerMutation } from "../owner/session";

const TIERS: ClaimTier[] = ["must", "may_demote"];

export function LedgerStep({
  text,
  state,
  onChange,
}: {
  text: string;
  state: LedgerState;
  onChange: (next: LedgerState) => void;
}) {
  const build = useOwnerMutation({
    mutationFn: () => profileV2Api.ledger(text),
    onSuccess: (l) =>
      onChange({ status: "review", forText: text, sourceHash: l.source_hash, claims: l.claims, partial: !!l.partial }),
  });
  // CO-PRESENCE: Check facts is a step of okuro's guide (it asks a model for the claims in the text).
  const { ref: coFactsRef } = useCopresenceTarget("ui:compose.facts", "Check facts");
  const live = liveLedger(state, text);
  const stale = isStale(state, text);
  const mustCount = live.status === "none" ? 0 : live.claims.filter((c) => c.tier === "must").length;

  return (
    <section className="flex flex-col gap-2 rounded-md border border-border bg-surface p-3" aria-label="Check the facts">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-xs font-semibold text-fg">Check the facts that must survive</h3>
        {live.status === "confirmed" && <StatusBadge tone="success" label={`${mustCount} must keep · confirmed`} />}
        <span className="flex-1" />
        {live.status !== "review" && (
          <Button ref={coFactsRef} size="xs" variant="outline" disabled={!text.trim() || build.isPending} onClick={() => build.mutate()}>
            {build.isPending ? <Loader2 className="h-3 w-3 animate-spin" /> : <ListChecks className="h-3 w-3" />}
            {live.status === "confirmed" ? "Check again" : "Check facts"}
          </Button>
        )}
      </div>

      {stale && (
        <p role="status" className="text-2xs text-fg-muted">
          The text changed, so the checked facts were dropped. Check them again, or run without.
        </p>
      )}
      {build.isError && (
        <p role="alert" className="text-2xs text-error">
          {routeMissing(build.error)
            ? "The fact check is not available on this server yet. Run works without it."
            : `Could not check the facts — ${errorText(build.error)}`}
        </p>
      )}
      {live.status === "none" && !stale && !build.isError && (
        <p className="text-2xs text-fg-muted">
          Optional. Lists the claims in your text so you can mark the ones no version may drop.
        </p>
      )}

      {live.status === "review" && live.partial && (
        <p role="status" className="text-2xs text-fg-muted">
          Partial: the model step failed, so only the rule-based claims (asks, decisions, deadlines, amounts) are listed.
        </p>
      )}
      {live.status !== "none" && (
        <>
          {live.claims.length === 0 ? (
            <p className="text-2xs text-fg-muted">No claims found in this text.</p>
          ) : (
            <ol className="flex flex-col gap-1.5" aria-label="Claims">
              {live.claims.map((c) => (
                <li key={c.id} className="flex flex-wrap items-start gap-2 border-t border-border pt-1.5 first:border-t-0 first:pt-0">
                  <span className="min-w-0 flex-1 text-xs text-fg">
                    {c.text}
                    <span className="ml-2 text-2xs text-fg-subtle">{c.kind}</span>
                  </span>
                  {live.status === "review" ? (
                    <Segmented
                      variant="ghost"
                      ariaLabel={`Tier for: ${c.text}`}
                      value={c.tier}
                      onChange={(t) => onChange({ ...live, claims: setTier(live.claims, c.id, t) })}
                      options={TIERS.map((t) => ({ value: t, label: TIER_LABEL[t] }))}
                    />
                  ) : (
                    <span className="text-2xs text-fg-muted">{TIER_LABEL[c.tier]}</span>
                  )}
                </li>
              ))}
            </ol>
          )}
          {live.status === "review" && (
            <div className="flex items-center justify-end gap-2">
              <Button size="xs" variant="ghost" onClick={() => onChange({ status: "none" })}>
                Skip the check
              </Button>
              <Button
                size="xs"
                onClick={() =>
                  onChange({ status: "confirmed", forText: live.forText, sourceHash: live.sourceHash, claims: live.claims })
                }
              >
                <Check className="h-3 w-3" />
                Confirm {live.claims.filter((c) => c.tier === "must").length} must keep
              </Button>
            </div>
          )}
        </>
      )}
    </section>
  );
}
