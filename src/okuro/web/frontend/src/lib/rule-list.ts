/**
 * Some owner-profile list fields (patterns, pet_peeves, hates, loves,
 * preferred, avoid, …) were upgraded from `string[]` to `Array<string | {rule,
 * rationale?, evidence?}>` by the Meta-Harness rule-enrichment work. The
 * frontend reads them as strings, so rows that arrive as objects render as
 * "[object Object]" unless they are flattened first.
 *
 * Contract: lossy — rationale/evidence fields are dropped on save. The
 * enrichment daemon regenerates them on the next refresh.
 *
 * ONE home (moved from pages/settings.tsx, PEOPLE-PORT W3): Settings' editors
 * and the PEOPLE-NG You card read the same lists.
 */
export function flattenRuleList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value
    .map((v) => {
      if (typeof v === "string") return v;
      if (v && typeof v === "object" && typeof (v as { rule?: unknown }).rule === "string") {
        return (v as { rule: string }).rule;
      }
      return "";
    })
    .filter((s): s is string => s.length > 0);
}
