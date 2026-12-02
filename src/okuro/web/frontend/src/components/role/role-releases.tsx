import { useEffect, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import { Loader2, Lock, Upload } from "lucide-react";
import { Button } from "@/components/ui/button";
import { StatusBadge } from "@/components/ui/status-badge";
import { ErrorText } from "@/lib/error-toast";
import { formatAge } from "@/lib/format";
import {
  COLUMN_LABEL,
  COLUMN_ORDER,
  roleReleasesApi,
  type PendingRelease,
} from "@/lib/role-releases-api";
import { cn } from "@/lib/utils";
import { useCopresenceTarget } from "@/shell/chat/copresence";

/**
 * WORK · Agents — WAITING FOR YOUR RELEASE.
 *
 * A role is private until the owner releases its exact text to public (owner
 * rule 2026-11-03). Only released text may go into a migration, and from there
 * into the public release. The commit guard and the export gate file a request
 * for every text they refuse; each lands here, and the inbox's "Release" item
 * opens its card (`?release=<role id>`, scrolled to and highlighted).
 *
 * ONE TAP EACH (owner 2026-11-17, todo d27d6151: "i had to double click. stupid
 * ux."). Release used to take two taps, the first only arming a confirm that
 * read like a result — he thought he had released and had not. The card shows
 * the exact text it releases, and the release covers only that text's sha, so
 * the tap is the decision. Renders nothing while nothing waits. One card per
 * text, stacked, so it reads at 390 px.
 */
export function RoleReleases() {
  const q = useQuery({ queryKey: ["role-releases"], queryFn: roleReleasesApi.list });
  const [params] = useSearchParams();
  const focus = params.get("release");
  // CO-PRESENCE: the texts waiting for a release — okuro's guide reads the section out, never releases.
  const { ref: coReleasesRef } = useCopresenceTarget("ui:roles.releases", "Waiting for your release");

  if (q.isLoading) return null;
  if (q.error || !q.data) {
    return (
      <p className="text-xs text-error">
        <ErrorText e={q.error ?? new Error("no answer")} />
      </p>
    );
  }
  if (q.data.count === 0) return null;

  return (
    <section ref={coReleasesRef} aria-labelledby="role-releases-heading" className="flex flex-col gap-3">
      <div className="flex flex-col gap-1">
        <h2 id="role-releases-heading" className="text-sm font-semibold text-fg-primary">
          Waiting for your release
        </h2>
        <p className="type-small text-fg-muted">
          A role is private until you release its text. Only released text can go into the repo,
          and from there into the public release. The role works in your store either way.
        </p>
      </div>
      <ul className="flex flex-col gap-3">
        {q.data.pending.map((p) => (
          <ReleaseCard key={`${p.role_id}@${p.body_sha}`} row={p} highlighted={focus === p.role_id} />
        ))}
      </ul>
    </section>
  );
}

function ReleaseCard({ row, highlighted }: { row: PendingRelease; highlighted: boolean }) {
  const qc = useQueryClient();
  const ref = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (highlighted) ref.current?.scrollIntoView?.({ block: "center", behavior: "smooth" });
  }, [highlighted]);

  const decide = useMutation({
    mutationFn: (release: boolean) => roleReleasesApi.decide(row.role_id, row.body_sha, release),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ["role-releases"] });
      void qc.invalidateQueries({ queryKey: ["inbox"] });
    },
  });

  const columns = COLUMN_ORDER.filter((c) => row.body[c]);

  return (
    <li
      ref={ref}
      aria-label={`Role ${row.role_id}`}
      className={cn(
        "flex flex-col gap-2 rounded border border-border p-3",
        highlighted && "ring-2 ring-accent",
      )}
    >
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <span className="min-w-0 break-all font-mono text-sm text-fg-primary">{row.role_id}</span>
        <span className="shrink-0 text-xs text-fg-tertiary">
          {row.new_role ? "New role" : "Changed text"} · asked {formatAge(row.requested_at)}
        </span>
      </div>
      <p className="text-xs text-fg-muted">
        Asked by {row.requested_by || "an agent"}
        {row.request_line ? ` — ${row.request_line}` : ""}
      </p>
      {row.private_words.length > 0 && (
        <StatusBadge
          tone="warning"
          showDot
          label={`Words from your private list: ${row.private_words.join(", ")}`}
        />
      )}

      {row.changes.length > 0 && (
        <div className="flex flex-col gap-2">
          <h3 className="text-xs font-semibold text-fg-secondary">What changed since the last release</h3>
          {row.changes.map((c) => (
            <div key={c.column} className="flex flex-col gap-1">
              <span className="text-3xs text-fg-tertiary">{COLUMN_LABEL[c.column]}</span>
              <pre className="max-h-64 overflow-auto rounded bg-surface-subtle p-2 text-3xs leading-snug">
                {c.diff.map((line, i) => (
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
          ))}
        </div>
      )}

      <details className="flex flex-col gap-1" open={row.new_role}>
        <summary className="cursor-pointer text-xs font-semibold text-fg-secondary">
          The text you release
        </summary>
        {columns.map((c) => (
          <div key={c} className="mt-2 flex flex-col gap-1">
            <span className="text-3xs text-fg-tertiary">{COLUMN_LABEL[c]}</span>
            <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded bg-surface-subtle p-2 text-3xs leading-snug">
              {row.body[c]}
            </pre>
          </div>
        ))}
      </details>

      {/* side by side, wrapping only when the pane has no room — `sm:` was a
          window breakpoint that is always true under the 8px root */}
      <div className="flex flex-wrap gap-2">
        <Button
          variant="default"
          size="sm"
          disabled={decide.isPending}
          onClick={() => decide.mutate(true)}
        >
          {decide.isPending && decide.variables === true ? (
            <Loader2 className="animate-spin" aria-hidden="true" />
          ) : (
            <Upload aria-hidden="true" />
          )}
          Release to public
        </Button>
        <Button
          variant="ghost"
          size="sm"
          disabled={decide.isPending}
          onClick={() => decide.mutate(false)}
        >
          <Lock aria-hidden="true" />
          Keep private
        </Button>
      </div>
      {decide.error && (
        <p className="text-xs text-error">
          <ErrorText e={decide.error} />
        </p>
      )}
    </li>
  );
}
