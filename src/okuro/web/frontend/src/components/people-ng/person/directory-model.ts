/**
 * DIRECTORY — the groups, the duplicate rule and the row's "how you know
 * them" slot (r1 FINAL §7). Pure, unit-tested.
 *
 *   groups       Work by company (the first active hat's company), then
 *                Private and Test records, both collapsed. The split is B2's
 *                `scope()` as the server sends it — never a UI-only rule.
 *   duplicates   same first name + a company in common across active hats;
 *                (r1 §7 measured 0 such pairs on the live store)
 */

import type { MapPerson } from "@/lib/people-ng-api";
import type { OwnerRow } from "@/lib/people-ng-owner-api";
import { hatText } from "../words";
import { currentHats, relationWord } from "./model";

export type DirRow = MapPerson & Partial<Pick<OwnerRow, "relation_to_user" | "last_touch" | "profile">>;

export type DirGroup = { key: string; title: string; rows: DirRow[]; collapsed: boolean };

const NO_COMPANY = "No company";

export function companyOf(r: Pick<MapPerson, "hats">): string {
  return currentHats(r.hats)[0]?.company_name ?? NO_COMPANY;
}

export function groupRows(rows: readonly DirRow[]): DirGroup[] {
  const work = new Map<string, DirRow[]>();
  const priv: DirRow[] = [];
  const test: DirRow[] = [];
  for (const r of rows) {
    if (r.scope === "synthetic") test.push(r);
    else if (r.scope === "private") priv.push(r);
    else {
      const c = companyOf(r);
      work.set(c, [...(work.get(c) ?? []), r]);
    }
  }
  const byName = (a: DirRow, b: DirRow) => a.display_name.localeCompare(b.display_name);
  const companies = [...work.keys()].sort((a, b) =>
    a === NO_COMPANY ? 1 : b === NO_COMPANY ? -1 : a.localeCompare(b),
  );
  const groups: DirGroup[] = companies.map((c) => ({
    key: `work:${c}`,
    title: `Work · ${c}`,
    rows: work.get(c)!.sort(byName),
    collapsed: false,
  }));
  if (priv.length) groups.push({ key: "private", title: "Private", rows: priv.sort(byName), collapsed: true });
  if (test.length) groups.push({ key: "test", title: "Test records", rows: test.sort(byName), collapsed: true });
  return groups;
}

function firstName(name: string): string {
  return name.trim().split(/\s+/)[0]?.toLocaleLowerCase() ?? "";
}

/** Ids of rows that share a first name and a company with another row. */
export function possibleDuplicates(rows: readonly DirRow[]): Set<string> {
  const out = new Set<string>();
  for (let i = 0; i < rows.length; i++) {
    for (let j = i + 1; j < rows.length; j++) {
      const a = rows[i]!;
      const b = rows[j]!;
      if (!firstName(a.display_name) || firstName(a.display_name) !== firstName(b.display_name)) continue;
      const ca = new Set(currentHats(a.hats).map((h) => h.company_id));
      if (currentHats(b.hats).some((h) => ca.has(h.company_id))) {
        out.add(a.id);
        out.add(b.id);
      }
    }
  }
  return out;
}

/** The row's second line: how you know them (owner words) · else the relation word · else the hat. */
export function knowsLine(r: DirRow): string {
  const hat = currentHats(r.hats)[0];
  const parts = [r.relation_to_user?.trim() || relationWord(r.relation_type), hat ? hatText(hat) : null];
  const line = parts.filter(Boolean).join(" · ");
  return line || "No hat recorded";
}
