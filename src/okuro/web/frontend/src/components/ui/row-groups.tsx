// SPDX-License-Identifier: Apache-2.0
/**
 * ROW GROUPS — the collection template's grouped body (owner, 2026-11-21,
 * "A + system": one part for every list that groups its rows).
 *
 * WHAT IT DRAWS. Per group: a head (the group's name as a SectionLabel — the
 * label role — and a fact line in type-small), the rows, and while a group is
 * longer than its preview a "+ N more" control that opens it. The ROWS are the
 * caller's (`renderItem`) — a StackedRow on Files, an InboxRow on the Inbox —
 * so the part owns grouping geometry, never what a row says.
 *
 * WHY A PART. Files (grouped by source) and the Inbox (grouped by what an item
 * asks of you) drew the same head + rows + "+ more" twice; a third list would
 * have drawn it a third way. Rulebook: `template.collection`, and the rule
 * `rule.collection-groups-by-ask` for what to group by.
 *
 * CO-PRESENCE. Every "+ more" is a member of `memberKey` (one manual entry for
 * the page), valued by the group's key — the same pattern as a list's rows.
 */
import { useState, type ReactNode } from "react";

import { SectionLabel } from "@/components/ui/section-label";

export interface RowGroup<T> {
  key: string;
  /** The group's name — the label role (caps under kit `standard`). */
  label: ReactNode;
  /** One fact line beside the name: a count, the newest age. */
  meta?: ReactNode;
  items: T[];
  /** Rows shown until "+ more"; omit to show all. */
  preview?: number;
  /** Open regardless of the preview — e.g. it holds the row open in a reader. */
  forceOpen?: boolean;
  /** What "+ N more …" calls the rest: "in this folder", "notices". */
  moreNoun?: string;
  /** Drawn after the rows — e.g. a link to the full list on another page. */
  footer?: ReactNode;
}

export function RowGroups<T>({
  groups,
  renderItem,
  memberKey,
  testId,
}: {
  groups: RowGroup<T>[];
  renderItem: (item: T) => ReactNode;
  /** The co-presence key every "+ more" control is a member of. Needed only
   *  when a group has a preview; without it the control is out of okuro's reach. */
  memberKey?: string;
  testId?: string;
}) {
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(() => new Set());
  const toggle = (key: string) =>
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  return (
    <div className="flex flex-col gap-6" data-testid={testId}>
      {groups
        .filter((g) => g.items.length > 0)
        .map((g) => {
          const limit = g.preview ?? g.items.length;
          const open = g.forceOpen || expanded.has(g.key);
          const shown = open ? g.items : g.items.slice(0, limit);
          const rest = g.items.length - limit;
          return (
            <section key={g.key} aria-label={typeof g.label === "string" ? g.label : g.key}>
              <div className="flex items-baseline justify-between gap-3 border-b border-border pb-2">
                <SectionLabel as="h3" className="min-w-0 truncate">
                  {g.label}
                </SectionLabel>
                {g.meta != null && <span className="type-small shrink-0 text-fg-muted">{g.meta}</span>}
              </div>
              {shown.map(renderItem)}
              {rest > 0 && !g.forceOpen && (
                <button
                  type="button"
                  data-okuro-member={memberKey}
                  data-okuro-value={memberKey ? g.key : undefined}
                  data-okuro-skip={memberKey ? undefined : true}
                  onClick={() => toggle(g.key)}
                  className="type-small py-2 text-accent hover:underline"
                >
                  {open ? "show fewer" : `+ ${rest} more${g.moreNoun ? ` ${g.moreNoun}` : ""}`}
                </button>
              )}
              {g.footer}
            </section>
          );
        })}
    </div>
  );
}
