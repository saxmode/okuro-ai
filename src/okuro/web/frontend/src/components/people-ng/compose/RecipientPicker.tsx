/**
 * RECIPIENTS — people and/or channels, many at once (contract §4.5
 * `recipients:[{person_id, channel_id?}]`). A channel carries the hat, brand
 * and register the resolver picks; a bare person uses the profile's all-hats
 * lens. Picking a channel replaces the same person picked bare, and the
 * reverse (`toggleRecipient`).
 */

import { useMemo, useState } from "react";
import { Search, X } from "lucide-react";
import { Input } from "@/components/ui/input";
import type { AgentChannel, MapPerson } from "@/lib/people-ng-api";
import type { Recipient } from "@/lib/profile-v2-api";
import { cn } from "@/lib/utils";
import { ErrorBox, Loading } from "../parts";
import { useChannels, useRoleMap } from "../queries";
import { filterPersons, hatText, ownerHatText } from "../words";
import { useRecipientNames } from "./names";
import { recipientKey, toggleRecipient } from "./words";

function Option({
  selected,
  onClick,
  title,
  sub,
}: {
  selected: boolean;
  onClick: () => void;
  title: string;
  sub: string;
}) {
  return (
    <li>
      <button
        type="button"
        aria-pressed={selected}
        onClick={onClick}
        className={cn(
          "flex w-full flex-col items-start gap-0.5 rounded-md px-2.5 py-1.5 text-left transition-colors",
          selected ? "bg-accent-subtle" : "hover:bg-surface-elevated",
        )}
      >
        <span className="w-full truncate text-xs font-medium text-fg">{title}</span>
        <span className="w-full truncate text-2xs text-fg-muted">{sub}</span>
      </button>
    </li>
  );
}

export function RecipientPicker({
  value,
  onChange,
}: {
  value: Recipient[];
  onChange: (next: Recipient[]) => void;
}) {
  const mapQ = useRoleMap();
  const chQ = useChannels({ status: "active" });
  const names = useRecipientNames();
  const [query, setQuery] = useState("");

  const persons: MapPerson[] = useMemo(() => filterPersons(mapQ.data?.persons ?? [], query), [mapQ.data, query]);
  const channels: AgentChannel[] = useMemo(() => {
    const q = query.trim().toLowerCase();
    const all = [...(chQ.data?.channels ?? [])].sort(
      (a, b) => a.person.display_name.localeCompare(b.person.display_name) || a.label.localeCompare(b.label),
    );
    if (!q) return all;
    return all.filter((c) =>
      [c.person.display_name, c.label, c.owner_hat.label].some((s) => s.toLowerCase().includes(q)),
    );
  }, [chQ.data, query]);
  const selected = new Set(value.map(recipientKey));
  const toggle = (r: Recipient) => onChange(toggleRecipient(value, r));

  return (
    <div className="flex flex-col gap-2">
      {value.length > 0 ? (
        <ul className="flex flex-wrap gap-1" aria-label="Selected recipients">
          {value.map((r) => {
            const label = r.channel_id
              ? `${names.person(r.person_id)} · ${names.channel(r.channel_id)}`
              : names.person(r.person_id);
            return (
              <li
                key={recipientKey(r)}
                className="flex items-center gap-1 rounded-full border border-border bg-surface-subtle py-0.5 pr-1 pl-2 text-2xs text-fg"
              >
                {label}
                <button
                  type="button"
                  className="rounded-full p-0.5 text-fg-subtle hover:bg-surface-elevated hover:text-fg"
                  aria-label={`Remove ${label}`}
                  onClick={() => toggle(r)}
                >
                  <X className="h-3 w-3" />
                </button>
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="text-2xs text-fg-subtle">No recipient yet — pick people or channels below.</p>
      )}

      <div className="relative">
        <Search className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-fg-subtle" />
        <Input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search people and channels"
          aria-label="Search recipients"
          className="h-8 pl-8"
        />
      </div>

      <div className="flex max-h-72 flex-col gap-2 overflow-y-auto rounded-md border border-border p-1.5">
        <section aria-label="Channels" className="flex flex-col gap-0.5">
          <h4 className="px-1 text-2xs font-semibold text-fg-muted">Channels</h4>
          {chQ.isLoading ? (
            <Loading label="Loading channels…" className="py-3" />
          ) : chQ.isError ? (
            <ErrorBox what="channels" error={chQ.error} onRetry={() => chQ.refetch()} />
          ) : channels.length === 0 ? (
            <p className="px-1 py-1 text-2xs text-fg-subtle">
              {query ? "No channel matches." : "No active channel. Create one in a person's Channels tab."}
            </p>
          ) : (
            <ul className="flex flex-col gap-0.5">
              {channels.map((c) => {
                const r = { person_id: c.person.id, channel_id: c.id };
                return (
                  <Option
                    key={c.id}
                    selected={selected.has(recipientKey(r))}
                    onClick={() => toggle(r)}
                    title={`${c.person.display_name} — ${c.label}`}
                    sub={`as ${ownerHatText(c.owner_hat)}`}
                  />
                );
              })}
            </ul>
          )}
        </section>
        <section aria-label="People" className="flex flex-col gap-0.5">
          <h4 className="px-1 text-2xs font-semibold text-fg-muted">People</h4>
          {mapQ.isLoading ? (
            <Loading label="Loading people…" className="py-3" />
          ) : mapQ.isError ? (
            <ErrorBox what="people" error={mapQ.error} onRetry={() => mapQ.refetch()} />
          ) : persons.length === 0 ? (
            <p className="px-1 py-1 text-2xs text-fg-subtle">
              {query ? "No one matches." : "No people yet. Add a person in DELIVER › PEOPLE."}
            </p>
          ) : (
            <ul className="flex flex-col gap-0.5">
              {persons.map((p) => {
                const r = { person_id: p.id };
                return (
                  <Option
                    key={p.id}
                    selected={selected.has(recipientKey(r))}
                    onClick={() => toggle(r)}
                    title={p.display_name}
                    sub={p.hats[0] ? `${hatText(p.hats[0])} · no channel` : "no channel"}
                  />
                );
              })}
            </ul>
          )}
        </section>
      </div>
    </div>
  );
}
