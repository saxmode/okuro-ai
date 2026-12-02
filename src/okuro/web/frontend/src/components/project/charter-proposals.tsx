import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import { Check, Loader2, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ErrorText } from "@/lib/error-toast";
import { formatAge } from "@/lib/format";
import { charterProposalsApi, type PendingCharter } from "@/lib/charter-proposals-api";
import { cn } from "@/lib/utils";
import { useCopresenceTarget } from "@/shell/chat/copresence";

/**
 * WORK · Projects — CHARTER WAITING FOR YOUR APPROVAL.
 *
 * A project's charter is the doctrine every agent session on it reads as yours
 * (option B, 2026-11-27: your authority only ever comes from something you
 * did). Agents may only PROPOSE a charter; each proposal lands here, and the
 * inbox's "Review" item opens its card (`?charter=<project>`, scrolled to and
 * highlighted).
 *
 * Approve takes two taps — the second confirms — because it changes what every
 * session on the project is told. Decline takes one: the live charter stays.
 * Renders nothing while nothing waits. One card per project, stacked, so it
 * reads at 390 px. Type roles only (type-literals ratchet).
 */
export function CharterProposals() {
  const q = useQuery({ queryKey: ["charter-proposals"], queryFn: charterProposalsApi.list });
  const [params] = useSearchParams();
  const focus = params.get("charter");
  // CO-PRESENCE: the charter texts waiting for approval — okuro's guide reads the section out, never approves.
  const { ref: coCharterRef } = useCopresenceTarget("ui:projects.charter", "Charter waiting for your approval");

  if (q.isLoading) return null;
  if (q.error || !q.data) {
    return (
      <p className="type-small text-error">
        <ErrorText e={q.error ?? new Error("no answer")} />
      </p>
    );
  }
  if (q.data.count === 0) return null;

  return (
    <section ref={coCharterRef} aria-labelledby="charter-proposals-heading" className="flex flex-col gap-3">
      <div className="flex flex-col gap-1">
        <h2 id="charter-proposals-heading" className="type-lead text-fg-primary">
          Charter waiting for your approval
        </h2>
        <p className="type-small text-fg-muted">
          An agent proposed a new charter. Every agent session on the project reads the charter as
          your doctrine, so it changes only when you approve it here.
        </p>
      </div>
      <ul className="flex flex-col gap-3">
        {q.data.pending.map((p) => (
          <CharterCard key={`${p.project}@${p.body_sha}`} row={p} highlighted={focus === p.project} />
        ))}
      </ul>
    </section>
  );
}

function CharterCard({ row, highlighted }: { row: PendingCharter; highlighted: boolean }) {
  const qc = useQueryClient();
  const ref = useRef<HTMLLIElement>(null);
  const [confirming, setConfirming] = useState(false);
  useEffect(() => {
    if (highlighted) ref.current?.scrollIntoView?.({ block: "center", behavior: "smooth" });
  }, [highlighted]);

  const decide = useMutation({
    mutationFn: (approve: boolean) => charterProposalsApi.decide(row.project, row.body_sha, approve),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ["charter-proposals"] });
      void qc.invalidateQueries({ queryKey: ["inbox"] });
    },
  });

  return (
    <li
      ref={ref}
      aria-label={`Charter for ${row.project}`}
      // CO-PRESENCE: one member per proposed text — okuro's guide can point at
      // a card's Approve / Decline, never press them.
      data-okuro-member="ui:projects.charter"
      data-okuro-value={row.project}
      className={cn(
        "flex flex-col gap-2 rounded border border-border p-3",
        highlighted && "ring-2 ring-accent",
      )}
    >
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <span className="min-w-0 break-all font-mono type-body text-fg-primary">{row.project}</span>
        <span className="shrink-0 type-small text-fg-tertiary">
          {row.new_charter ? "First charter" : "Changed charter"} · proposed {formatAge(row.requested_at)}
        </span>
      </div>
      <p className="type-small text-fg-muted">
        Proposed by {row.requested_by || "an agent"}
        {row.request_line ? ` — ${row.request_line}` : ""}
      </p>

      {!row.new_charter && row.diff.length > 0 && (
        <div className="flex flex-col gap-1">
          <h3 className="type-label text-fg-secondary">What changes</h3>
          <pre className="max-h-64 overflow-auto rounded bg-surface-subtle p-2 type-small">
            {row.diff.map((line, i) => (
              <span
                key={i}
                className={cn(
                  "block whitespace-pre-wrap break-words",
                  line.startsWith("+") && "text-success",
                  line.startsWith("-") && "text-error",
                  line.startsWith("@@") && "text-fg-tertiary",
                )}
              >
                {line || " "}
              </span>
            ))}
          </pre>
        </div>
      )}

      <details className="flex flex-col gap-1" open={row.new_charter}>
        <summary className="cursor-pointer type-label text-fg-secondary">The text you approve</summary>
        <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words rounded bg-surface-subtle p-2 type-small">
          {row.body}
        </pre>
      </details>

      <div className="flex flex-wrap gap-2">
        <Button
          variant={confirming ? "default" : "secondary"}
          size="sm"
          disabled={decide.isPending}
          onClick={() => (confirming ? decide.mutate(true) : setConfirming(true))}
        >
          {decide.isPending && decide.variables === true ? (
            <Loader2 className="animate-spin" aria-hidden="true" />
          ) : (
            <Check aria-hidden="true" />
          )}
          {confirming ? "Confirm: make this the charter" : "Approve charter"}
        </Button>
        <Button
          variant="ghost"
          size="sm"
          disabled={decide.isPending}
          onClick={() => {
            setConfirming(false);
            decide.mutate(false);
          }}
        >
          <X aria-hidden="true" />
          Decline
        </Button>
      </div>
      {decide.error && (
        <p className="type-small text-error">
          <ErrorText e={decide.error} />
        </p>
      )}
    </li>
  );
}
