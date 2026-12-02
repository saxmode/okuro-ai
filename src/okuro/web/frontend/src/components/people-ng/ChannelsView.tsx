/**
 * CHANNELS — every channel, grouped by the owner hat it speaks from. Selecting
 * one shows its Resolution card and the translate box (PLAN v2 §5).
 *
 * Channels are ADDED on a person (DIRECTORY › Person 360 › Channels), because a
 * channel is about one person; this section is where they are read and used.
 */

import { useMemo, useState, type ReactNode } from "react";
import { Route, UserRound } from "lucide-react";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { Segmented } from "@/components/ui/segmented";
import { SidePanel } from "@/components/ui/side-panel";
import { StatusBadge } from "@/components/ui/status-badge";
import type { ChannelStatus } from "@/lib/people-ng-api";
import { cn } from "@/lib/utils";
import { ErrorBox, Loading } from "./parts";
import { useChannels, useOwnerHats, useResolution } from "./queries";
import { ResolutionCard, TranslateBox } from "./Resolution";
import { TERMS, groupByOwnerHat, hatText, ownerHatText } from "./words";

type StatusFilter = "active" | "archived" | "all";

function ChannelDetail({
  channelId,
  onOpenPerson,
}: {
  channelId: string;
  onOpenPerson: (personId: string) => void;
}) {
  const q = useResolution(channelId);
  if (q.isLoading) return <Loading label="Resolving channel…" />;
  if (q.isError || !q.data) {
    return <ErrorBox what="this channel's resolution" error={q.error} onRetry={() => q.refetch()} />;
  }
  const r = q.data;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex justify-end">
        <Button size="xs" variant="ghost" onClick={() => onOpenPerson(r.recipient.person.id)}>
          <UserRound className="h-3 w-3" />
          Open {r.recipient.person.display_name}
        </Button>
      </div>
      <ResolutionCard r={r} />
      {/* Keyed: a result belongs to the channel it went through. */}
      <TranslateBox
        key={channelId}
        channelId={channelId}
        archived={r.channel.status === "archived"}
        hatRetired={r.channel.owner_hat.status === "past"}
      />
    </div>
  );
}

export function ChannelsView({
  selectedId,
  onSelect,
  onOpenPerson,
  onGoToHats,
  onGoToDirectory,
}: {
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  onOpenPerson: (personId: string) => void;
  onGoToHats: () => void;
  onGoToDirectory: () => void;
}) {
  const [status, setStatus] = useState<StatusFilter>("active");
  const hatsQ = useOwnerHats();
  const channelsQ = useChannels(status === "all" ? {} : { status: status as ChannelStatus });
  const groups = useMemo(
    () => groupByOwnerHat(channelsQ.data?.channels ?? [], hatsQ.data?.hats ?? []),
    [channelsQ.data, hatsQ.data],
  );
  const hasHats = (hatsQ.data?.hats.length ?? 0) > 0;
  const count = channelsQ.data?.channels.length ?? 0;

  let list: ReactNode;
  if (hatsQ.isLoading || channelsQ.isLoading) {
    list = <Loading label="Loading channels…" />;
  } else if (hatsQ.isError) {
    list = <ErrorBox what="your hats" error={hatsQ.error} onRetry={() => hatsQ.refetch()} />;
  } else if (channelsQ.isError) {
    list = <ErrorBox what="channels" error={channelsQ.error} onRetry={() => channelsQ.refetch()} />;
  } else if (!hasHats) {
    list = (
      <EmptyState
        bare
        icon={<Route className="h-8 w-8" />}
        title="No owner hats yet"
        description="A channel starts from one of your hats. Add your roles in HATS first."
        action={
          <Button size="sm" onClick={onGoToHats}>
            Go to HATS
          </Button>
        }
      />
    );
  } else if (count === 0) {
    list = (
      <EmptyState
        bare
        icon={<Route className="h-8 w-8" />}
        title={status === "archived" ? "No archived channels" : "No channels yet"}
        description={
          status === "archived"
            ? "Archived channels appear here and can be restored from the person's Channels tab."
            : "Open a person in DIRECTORY and add a channel on their Channels tab: which of your hats speaks to them, and what for."
        }
        action={
          status === "archived" ? undefined : (
            <Button size="sm" onClick={onGoToDirectory}>
              Go to DIRECTORY
            </Button>
          )
        }
      />
    );
  } else {
    list = (
      <div className="flex flex-col gap-4">
        {groups.map((g) => (
          <section key={g.hat?.id ?? "other"} aria-label={g.hat ? ownerHatText(g.hat) : "Other"}>
            <h3 className="mb-1 flex items-center gap-2 px-2 text-2xs font-semibold text-fg-muted">
              {g.hat ? ownerHatText(g.hat) : "Other hats"}
              {g.hat?.is_default && <StatusBadge tone="accent" label="Default" />}
              <span className="font-normal text-fg-subtle">{g.channels.length}</span>
            </h3>
            {g.channels.length === 0 ? (
              <p className="px-2 text-2xs text-fg-subtle">No {status === "all" ? "" : `${status} `}channels from this hat.</p>
            ) : (
              <ul className="flex flex-col gap-0.5">
                {g.channels.map((c) => (
                  <li key={c.id}>
                    <button
                      type="button"
                      onClick={() => onSelect(c.id)}
                      aria-current={c.id === selectedId ? "true" : undefined}
                      className={cn(
                        "flex w-full flex-col items-start gap-0.5 rounded-md px-2.5 py-2 text-left transition-colors",
                        c.id === selectedId ? "bg-accent-subtle" : "hover:bg-surface-elevated",
                      )}
                    >
                      <span className="flex w-full items-center gap-2">
                        <span className="min-w-0 flex-1 truncate text-sm font-medium text-fg">
                          {c.person.display_name}
                        </span>
                        {c.status === "archived" && <StatusBadge tone="neutral" label="Archived" />}
                      </span>
                      <span className="w-full truncate text-2xs text-fg-muted">{c.label}</span>
                      <span className="w-full truncate text-2xs text-fg-subtle">
                        {c.purpose_kind}
                        {c.project_slug ? ` · ${c.project_slug}` : ""}
                        {c.capacity === "private" ? " · private" : c.hat ? ` · ${hatText(c.hat)}` : " · hat removed"}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>
        ))}
      </div>
    );
  }

  return (
    // `.sh-bounded`: the frame's leaf box, not `h-full` (see RoleMapView).
    <div className="@container sh-bounded flex min-h-0 overflow-hidden">
      <div className="flex w-full min-w-0 flex-col border-r border-border md:w-80 md:shrink-0">
        <div className="border-b border-border p-3">
          <Segmented
            ariaLabel="Channel status"
            value={status}
            onChange={(v) => setStatus(v as StatusFilter)}
            options={[
              { label: "Active", value: "active" },
              { label: "Archived", value: "archived" },
              { label: "All", value: "all" },
            ]}
          />
        </div>
        <div className="sh-bounded-scroll min-h-0 flex-1 overflow-y-auto p-2">{list}</div>
      </div>
      <SidePanel
        side="right"
        desktopClassName="min-w-0 flex-1 overflow-y-auto"
        contentClassName="p-0"
        sheetClassName="w-[min(600px,96vw)]"
        open={selectedId != null}
        onOpenChange={(open) => !open && onSelect(null)}
        title={`${TERMS.channel} resolution`}
      >
        <div className="p-4 md:p-6">
          {selectedId ? (
            <ChannelDetail channelId={selectedId} onOpenPerson={onOpenPerson} />
          ) : (
            <p className="py-16 text-center text-sm text-fg-muted">
              {count > 0
                ? "Select a channel to see how it resolves — brand, register, container and why — and to translate through it."
                : ""}
            </p>
          )}
        </div>
      </SidePanel>
    </div>
  );
}
