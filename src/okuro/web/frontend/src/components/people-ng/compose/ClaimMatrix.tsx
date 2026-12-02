/**
 * VERSION × CLAIM — which ledger claim each version kept (COMPOSE response
 * `matrix`, X2b). Rows are the claims in ledger order, columns the results in
 * response order; a must-claim a version lost is the reason it is blocked.
 * `null` = that version has no text (failed or refused).
 */

import type { Claim, ClaimPresence, ComposeResult } from "@/lib/profile-v2-api";
import { TIER_LABEL } from "./words";

function Cell({ present }: { present: boolean | null }) {
  if (present == null) return <span className="text-fg-faint">—</span>;
  return present ? <span className="text-success">kept</span> : <span className="text-error">lost</span>;
}

export function ClaimMatrix({
  matrix,
  claims,
  results,
  personName,
}: {
  matrix: ClaimPresence[];
  claims: Claim[];
  results: ComposeResult[];
  personName: (id: string) => string;
}) {
  if (matrix.length === 0) return null;
  const text = (id: string) => claims.find((c) => c.id === id)?.text ?? id;
  const versionName = (r: ComposeResult) => r.person_ids.map(personName).join(", ");
  return (
    <section className="flex flex-col gap-1.5 rounded-md border border-border bg-surface p-3" aria-label="Facts kept per version">
      <h3 className="text-xs font-semibold text-fg">Facts kept per version</h3>
      <div className="overflow-x-auto">
        <table className="w-full text-2xs" aria-label="Facts kept">
          <thead>
            <tr className="text-left text-fg-subtle">
              <th className="py-1 pr-2 font-medium">Claim</th>
              {results.map((r, i) => (
                <th key={i} className="py-1 pr-2 font-medium" title={versionName(r)}>
                  V{i + 1}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {matrix.map((row) => (
              <tr key={row.claim_id} className="border-t border-border">
                <td className="py-1 pr-2 text-fg">
                  {text(row.claim_id)}
                  <span className="ml-2 text-fg-subtle">{TIER_LABEL[row.tier]}</span>
                </td>
                {row.present.map((p, i) => (
                  <td key={i} className="py-1 pr-2">
                    <Cell present={p} />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-2xs text-fg-subtle">
        {results.map((r, i) => `V${i + 1} = ${versionName(r)}`).join(" · ")}
      </p>
    </section>
  );
}
