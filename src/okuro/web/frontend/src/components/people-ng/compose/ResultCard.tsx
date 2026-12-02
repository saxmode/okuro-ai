/**
 * ONE COMPOSE RESULT (contract §4.5 `results[]`): who it is for, the text, and
 * the receipt — instructions used, checks, repaired, flags, missing must-claims.
 *
 * A BLOCKED result still shows its text (spec r3 §4.5: "text still returned to
 * the owner with the flag"); the card says so first, and Copy says "anyway".
 * Specific mode lists checks per result; General mode draws the per-member
 * matrix (`checkMatrix`). The text is Markdown, rendered like the channel
 * translate box; Copy keeps the raw text.
 */

import { useId } from "react";
import { Copy } from "lucide-react";
import { Button } from "@/components/ui/button";
import { dockRow } from "@/components/ui/dock";
import { useDockFunctions } from "@/hooks/dock-functions";
import { MarkdownContent } from "@/components/ui/markdown-content";
import { StatusBadge } from "@/components/ui/status-badge";
import { toast } from "@/components/ui/toast";
import type { Claim, ComposeMode, ComposeResult } from "@/lib/profile-v2-api";
import {
  MERGE_RULE_TEXT,
  checkMatrix,
  checkText,
  failedChecks,
  flagText,
  isBlocked,
  renderFailed,
  wholeTextChecks,
} from "./words";

function PassFail({ pass }: { pass: boolean | null }) {
  if (pass == null) return <span className="text-fg-faint">—</span>;
  return pass ? <span className="text-success">pass</span> : <span className="text-error">fail</span>;
}

export function ResultCard({
  result,
  mode,
  claims,
  personName,
  channelLabel,
  labelOf,
}: {
  result: ComposeResult;
  mode: ComposeMode;
  /** The ledger the server used, to name missing must-claims in words. */
  claims: Claim[];
  personName: (id: string) => string;
  channelLabel: (id: string | null) => string | null;
  labelOf: (key: string) => string;
}) {
  const failedRender = renderFailed(result);
  const blocked = isBlocked(result);
  const failed = failedChecks(result);
  const who = result.person_ids.map(personName).join(", ");
  const channel = channelLabel(result.channel_id);
  const claimText = (id: string) => claims.find((c) => c.id === id)?.text ?? id;
  const matrix = mode === "general" ? checkMatrix(result) : null;
  // Whole-text rows only: a member's rows live in member_checks (one channel per fact).
  const textChecks = wholeTextChecks(result);
  // "blocked" is said by the banner; the rest are listed in words.
  const flags = result.flags.filter((f) => f !== "blocked");
  const copy = () =>
    navigator.clipboard?.writeText(result.text ?? "").then(
      () => toast.success("Copied"),
      () => toast.error("Could not copy"),
    );
  // ELEMENT MODE under COMPOSE's Dock (alone, the card keeps its button): a click picks the card,
  // Copy is the Dock's line at it
  const key = `result:${useId()}`;
  const host = useDockFunctions((k) => (k === key ? [
    { id: "el:copy", icon: Copy, label: blocked ? "Copy anyway — the checks say do not send as is" : "Copy the text",
      primary: true, disabled: result.text == null, member: "ui:compose.result-actions", onSelect: () => void copy() },
  ] : null));

  return (
    // a named group, not a button: a result is paragraphs and sections a button's name would flatten
    <article {...(host ? dockRow(key, { shape: "group", label: `Result for ${who}` }) : {})} className="flex flex-col gap-3 rounded-md border border-border bg-surface p-4" aria-label={`Result for ${who}`}>
      <header className="flex flex-wrap items-center gap-2">
        <span className="flex min-w-0 flex-1 flex-col">
          <span className="truncate text-sm font-semibold text-fg" title={who}>
            {mode === "general" ? `Group of ${result.person_ids.length}` : who}
          </span>
          <span className="truncate text-2xs text-fg-muted">
            {mode === "general" ? who : channel ?? "no channel — all-hats profile"}
          </span>
        </span>
        {failedRender && <StatusBadge tone="error" label="Not rendered" showDot />}
        {blocked && !failedRender && <StatusBadge tone="error" label="Blocked" showDot />}
        {result.repaired && <StatusBadge tone="info" label="Repaired" />}
        {(textChecks.length > 0 || (matrix?.checkIds.length ?? 0) > 0) &&
          (failed === 0 ? (
            <StatusBadge tone="success" label="Checks pass" />
          ) : (
            <StatusBadge tone="warning" label={`${failed} check${failed === 1 ? "" : "s"} failed`} />
          ))}
      </header>

      {failedRender && (
        <div role="alert" className="rounded-md border border-error/40 bg-error-subtle px-3 py-2 text-xs text-fg">
          <span className="font-medium">No text for {who}.</span> {result.error ?? "The render failed."}
        </div>
      )}

      {blocked && !failedRender && (
        <div role="alert" className="flex flex-col gap-1 rounded-md border border-error/40 bg-error-subtle px-3 py-2 text-xs">
          <span className="font-medium text-fg">Do not send as is.</span>
          {result.missing_must.length > 0 && (
            <span className="text-fg">
              Missing must-keep facts:
              <ul className="list-disc pl-4">
                {result.missing_must.map((id) => (
                  <li key={id}>{claimText(id)}</li>
                ))}
              </ul>
            </span>
          )}
        </div>
      )}

      {flags.length > 0 && (
        <ul className="flex flex-col gap-0.5" aria-label="Flags">
          {flags.map((f, i) => (
            <li key={i} className="text-2xs text-fg-muted" title={f}>
              {flagText(f, personName)}
            </li>
          ))}
        </ul>
      )}

      <div className="flex flex-col gap-1.5">
        <div className="flex items-center justify-between">
          <span className="text-2xs font-semibold text-fg-muted">Text</span>
          {!host && (
            <Button size="xs" variant="ghost" disabled={result.text == null} onClick={() => void copy()}>
              <Copy className="h-3 w-3" />
              {blocked ? "Copy anyway" : "Copy"}
            </Button>
          )}
        </div>
        <div className="rounded-md bg-surface-elevated p-3 text-fg" data-testid="compose-text">
          {result.text == null ? (
            <p className="text-xs text-fg-muted">No text — the render was refused. The flags above say why.</p>
          ) : (
            <MarkdownContent>{result.text}</MarkdownContent>
          )}
        </div>
      </div>

      {result.merge && (
        <section className="flex flex-col gap-1" aria-label="How the group was merged">
          <h4 className="text-2xs font-semibold text-fg-muted">Merged for the group</h4>
          <ul className="flex flex-col gap-0.5 text-2xs text-fg">
            {Object.entries(result.merge.rules)
              .filter(([, rule]) => rule !== "layout")
              .map(([key, rule]) => (
                <li key={key}>
                  <span className="text-fg-muted">{labelOf(key)}: </span>
                  {MERGE_RULE_TEXT[rule] ?? rule.replace(/_/g, " ")}
                </li>
              ))}
            {result.merge.layout.length > 0 && (
              <li>
                <span className="text-fg-muted">Both blocks, neutral order: </span>
                {result.merge.layout.map(labelOf).join(", ")}
              </li>
            )}
          </ul>
        </section>
      )}

      <section className="flex flex-col gap-1">
        <h4 className="text-2xs font-semibold text-fg-muted">Instructions used ({result.ops.length})</h4>
        {result.ops.length === 0 ? (
          <p className="text-2xs text-fg-subtle">None person-specific — the rules for everyone only.</p>
        ) : (
          <ol className="list-decimal pl-5 text-2xs text-fg" aria-label="Instructions used">
            {result.ops.map((o) => (
              <li key={o.key}>
                <span className="text-fg-muted">{labelOf(o.key)}: </span>
                {o.instruction}
              </li>
            ))}
          </ol>
        )}
      </section>

      {(result.conflicts?.length ?? 0) > 0 && (
        <section className="flex flex-col gap-1">
          <h4 className="text-2xs font-semibold text-fg-muted">Conflicts resolved</h4>
          <ul className="flex flex-col gap-0.5 text-2xs" aria-label="Conflicts resolved">
            {result.conflicts!.map((c, i) => (
              <li key={`${c.rule}-${i}`} className="text-fg-muted">
                <span className="font-mono text-fg-subtle">{c.rule}</span> — {c.resolution}
              </li>
            ))}
          </ul>
        </section>
      )}

      {matrix && matrix.checkIds.length > 0 && (
        <section className="flex flex-col gap-1">
          <h4 className="text-2xs font-semibold text-fg-muted">Checks per member</h4>
          {/* Checks down, members across: a group has a handful of members and a
              dozen checks, so this way the table fits the column (measured e2e). */}
          <div className="overflow-x-auto">
            <table className="w-full text-2xs" aria-label="Checks per member">
              <thead>
                <tr className="text-left text-fg-subtle">
                  <th className="py-1 pr-2 font-medium">Check</th>
                  {matrix.rows.map((row) => (
                    <th key={row.personId} className="py-1 pr-2 font-medium">
                      {personName(row.personId)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {matrix.checkIds.map((id, i) => (
                  <tr key={id} className="border-t border-border">
                    <td className="py-1 pr-2 text-fg">{id}</td>
                    {matrix.rows.map((row) => {
                      const c = row.cells[i];
                      return (
                        <td
                          key={row.personId}
                          className="py-1 pr-2"
                          title={c ? `${c.metric}: ${checkText(c)}` : "not checked for this member"}
                        >
                          <PassFail pass={c ? c.pass : null} />
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {textChecks.length > 0 && (
        <section className="flex flex-col gap-1">
          <h4 className="text-2xs font-semibold text-fg-muted">
            {mode === "general" ? "Checks against the merged instructions" : "Checks"}
          </h4>
          <table className="w-full text-2xs" aria-label="Checks">
            <tbody>
              {textChecks.map((c, i) => (
                <tr key={`${c.id}-${i}`} className="border-t border-border first:border-t-0">
                  <td className="py-1 pr-2 text-fg">{c.id}</td>
                  <td className="py-1 pr-2 text-fg-muted">{c.metric}</td>
                  <td className="py-1 pr-2 text-fg-muted">{checkText(c)}</td>
                  <td className="py-1">
                    <PassFail pass={c.pass} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </article>
  );
}
