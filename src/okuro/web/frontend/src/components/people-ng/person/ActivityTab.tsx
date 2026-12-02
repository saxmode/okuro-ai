/**
 * The person page — ACTIVITY tab (r1 FINAL §6). Owner level throughout.
 *
 *   top     B4's ActivityPanel: the composer (note · met · follow-up) and
 *           what the owner logged (B4-R9: those rows live only there)
 *   below   the 360 timeline — people events by month, newest first, system
 *           events (translations, sources, changes …) folded into one line
 *   last    "Older profile sources" (the retired People page's sources with
 *           Remove; what was accepted from an import, with Undo) and
 *           "Imports" with Withdraw (OlderSources, PEOPLE-PORT W2b) — only
 *           when any exist
 */

import { useState } from "react";
import { Button } from "@/components/ui/button";
import type { Owner360 } from "@/lib/people-ng-owner-api";
import { OwnerGate } from "../owner/OwnerLock";
import { ErrorBox, Loading } from "../parts";
import type { CaptureSlots } from "./capture-slots";
import { listDate } from "./dates";
import { OlderSources } from "./OlderSources";
import { Section } from "./ReadTab";
import { foldTimeline } from "./timeline-fold";

function Timeline({ owner }: { owner: Owner360 }) {
  const [expanded, setExpanded] = useState(false);
  const f = foldTimeline(owner.timeline, expanded);
  if (owner.timeline.length === 0) {
    return (
      <p className="text-xs text-fg-muted">
        Nothing recorded yet. Deliveries, surveys and changes to {owner.person.display_name}&rsquo;s record appear here.
      </p>
    );
  }
  return (
    <div className="flex flex-col gap-3" data-testid="activity-timeline">
      {f.months.map((m) => (
        <div key={m.key} className="flex flex-col gap-1">
          <h4 className="text-xs font-semibold text-fg-muted">{m.heading}</h4>
          <ol className="flex flex-col">
            {m.items.map((t) => (
              <li key={`${t.kind}-${t.ref_id}-${t.at}`} className="flex items-baseline gap-3 py-1 text-sm">
                <span className="w-16 shrink-0 text-xs text-fg-muted">{listDate(t.at)}</span>
                <span className="min-w-0 flex-1 break-words text-fg">{t.title}</span>
                <span className="shrink-0 text-xs text-fg-muted">{t.kind.replace("_", " ")}</span>
              </li>
            ))}
          </ol>
        </div>
      ))}
      {f.systemTotal > 0 && (
        <p className="flex flex-wrap items-center gap-2 text-xs text-fg-muted" data-testid="activity-folded">
          {expanded ? `Showing ${f.systemTotal} system events.` : `+ ${f.folded} system events (${f.foldedDetail})`}
          <Button size="xs" variant="ghost" aria-expanded={expanded} onClick={() => setExpanded((e) => !e)}>
            {expanded ? "hide" : "show"}
          </Button>
        </p>
      )}
    </div>
  );
}

export function ActivityTab({
  personId,
  personName,
  owner,
  ownerState,
  slots,
  focusKey,
}: {
  personId: string;
  personName: string;
  owner: Owner360 | undefined;
  ownerState: { isLoading: boolean; error: unknown; refetch: () => void };
  slots: CaptureSlots;
  focusKey: number;
}) {
  return (
    <div className="flex flex-col gap-6" data-testid="activity-tab">
      {slots.activityTop?.({ personId, personName, focusKey })}
      <Section title="What happened">
        <OwnerGate what="what happened with this person">
          {owner ? (
            <Timeline owner={owner} />
          ) : ownerState.isLoading ? (
            <Loading className="py-3" />
          ) : (
            <ErrorBox what="the timeline" error={ownerState.error} onRetry={ownerState.refetch} />
          )}
        </OwnerGate>
      </Section>
      <OlderSources personId={personId} />
    </div>
  );
}
