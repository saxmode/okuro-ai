/**
 * Person 360 · Channels — how the owner reaches this person: an owner hat ×
 * this person (in one of their hats, or in a private capacity) × a purpose or
 * project (PLAN v2 §1). Add, edit, archive, restore.
 *
 * Archive is DELETE on the API and is reversible (status → archived), so it
 * still takes the two-step arm — but Restore is one click.
 */

import { useMemo, useState } from "react";
import { ArchiveRestore, Archive, Pencil, Plus, Route } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DOCK_LIST, dockRow, useDockToast, type DockItem } from "@/components/ui/dock";
import { useDockFunctions } from "@/hooks/dock-functions";
import { Input } from "@/components/ui/input";
import { Segmented } from "@/components/ui/segmented";
import { StatusBadge } from "@/components/ui/status-badge";
import { toast } from "@/components/ui/toast";
import {
  peopleNgApi,
  type Capacity,
  type Channel,
  type ChannelPatch,
  type HatRef,
  type Register,
  type RelationType,
} from "@/lib/people-ng-api";
import { ArmButton, Choice, Field, errorText, useInvalidateNg } from "./parts";
import { orderHats } from "./map-layout";
import { useCompanies, useOwnerHats, useProjects, useRelationTypes } from "./queries";
import {
  PURPOSE_KINDS,
  REGISTERS,
  TERMS,
  hatText,
  ownerHatText,
  pairLabel,
  pickableRelationTypes,
  relationKeyFor,
} from "./words";
import { useOwnerMutation } from "./owner/session";

type Draft = {
  owner_hat_id: string;
  capacity: Capacity;
  hat_id: string;
  relation_type: string;
  /** UI only: which label the owner picked. Sent as the key or its inverse. */
  side: "a" | "b";
  purpose_kind: string;
  purpose: string;
  project_slug: string;
  brand_company_id: string;
  language: string;
  register: string;
};

/**
 * capacity "hat" REQUIRES a hat (contract v2.1, 400 otherwise): a new channel
 * starts on the person's primary hat, and a person with no hat recorded can
 * only be reached in a private capacity.
 */
function draftOf(c: Channel | undefined, defaultHat: string | undefined, personHats: readonly HatRef[]): Draft {
  const primary = personHats.find((h) => h.is_primary && h.status === "active") ?? personHats[0];
  return {
    owner_hat_id: c?.owner_hat.id ?? defaultHat ?? "",
    capacity: c?.capacity ?? (personHats.length ? "hat" : "private"),
    hat_id: c ? (c.hat?.id ?? "") : (primary?.id ?? ""),
    relation_type: c?.relation_type ?? "",
    // A stored channel's owner is side A of its stored key, by definition.
    side: "a",
    purpose_kind: c?.purpose_kind ?? "general",
    purpose: c?.purpose ?? "",
    project_slug: c?.project_slug ?? "",
    brand_company_id: c?.brand_company_id ?? "",
    language: c?.language ?? "",
    register: c?.register ?? "",
  };
}

function bodyOf(d: Draft, type: RelationType | undefined): ChannelPatch {
  return {
    owner_hat_id: d.owner_hat_id,
    capacity: d.capacity,
    hat_id: d.capacity === "hat" ? d.hat_id || null : null,
    relation_type: !d.relation_type ? null : type ? relationKeyFor(type, d.side) : d.relation_type,
    purpose_kind: d.purpose_kind || "general",
    purpose: d.purpose.trim() || null,
    project_slug: d.project_slug || null,
    brand_company_id: d.brand_company_id || null,
    language: d.language.trim() || null,
    register: (d.register || null) as Register | null,
  };
}

export function ChannelForm({
  personName,
  personHats,
  initial,
  pending,
  error,
  onSubmit,
  onCancel,
}: {
  personName: string;
  personHats: readonly HatRef[];
  initial?: Channel;
  pending: boolean;
  /** The last submit's error, shown in place — a duplicate (400) says which channel exists. */
  error?: unknown;
  onSubmit: (body: ChannelPatch) => void;
  onCancel: () => void;
}) {
  const hatsQ = useOwnerHats();
  const ownerHats = orderHats(hatsQ.data?.hats ?? []);
  const defaultHat = ownerHats.find((h) => h.is_default && h.status === "active")?.id;
  const [d, setD] = useState<Draft>(() => draftOf(initial, defaultHat, personHats));
  const needsHat = d.capacity === "hat" && !d.hat_id;
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => setD((x) => ({ ...x, [k]: v }));
  const typesQ = useRelationTypes();
  const projects = useProjects();
  const companies = useCompanies();
  const ownerHatId = d.owner_hat_id || defaultHat || "";

  const storedType = initial?.relation_type ?? null;
  const relationOptions = useMemo(
    () =>
      pickableRelationTypes(typesQ.data?.types ?? [], storedType).map((t) => ({
        value: t.key,
        label: `${t.symmetric ? t.label_a : pairLabel(t.label_a, t.label_b)} (${t.category})`,
      })),
    [typesQ.data, storedType],
  );
  const relType = typesQ.data?.types.find((t) => t.key === d.relation_type);

  return (
    <form
      className="grid gap-3 rounded-md border border-border bg-surface p-3 @lg:grid-cols-2"
      onSubmit={(e) => {
        e.preventDefault();
        if (ownerHatId) onSubmit(bodyOf({ ...d, owner_hat_id: ownerHatId }, relType));
      }}
    >
      <Field label={TERMS.ownerHat} hint="who is speaking">
        {ownerHats.length === 0 && !hatsQ.isLoading ? (
          <span className="text-2xs text-fg-muted">No owner hats yet — add one in HATS first.</span>
        ) : (
          <Choice
            value={ownerHatId}
            onChange={(v) => set("owner_hat_id", v)}
            // A retired hat speaks to no one new; an existing channel keeps showing its own.
            options={ownerHats
              .filter((h) => h.status === "active" || h.id === initial?.owner_hat.id)
              .map((h) => ({
                value: h.id,
                label: ownerHatText(h) + (h.status === "past" ? " (retired)" : ""),
              }))}
            placeholder={hatsQ.isLoading ? "Loading hats…" : "Choose a hat"}
            ariaLabel="Owner hat"
          />
        )}
      </Field>
      <Field label="Capacity" hint={`how ${personName} is reached`}>
        <Choice
          value={d.capacity}
          onChange={(v) => set("capacity", (v || "hat") as Capacity)}
          options={[
            ...(personHats.length ? [{ value: "hat", label: "In one of their hats" }] : []),
            { value: "private", label: "Private capacity" },
          ]}
          ariaLabel="Capacity"
        />
      </Field>
      {d.capacity === "hat" ? (
        <Field label={`${personName}'s hat`}>
          <Choice
            value={d.hat_id}
            onChange={(v) => set("hat_id", v)}
            options={personHats.map((h) => ({
              value: h.id,
              label: hatText(h) + (h.status === "past" ? " (past)" : ""),
            }))}
            placeholder="Choose their hat"
            ariaLabel="Their hat"
          />
        </Field>
      ) : (
        personHats.length === 0 && (
          <p className="self-end text-2xs text-fg-muted">
            No hats recorded for {personName} — add one in DELIVER › PEOPLE to reach them in a role.
          </p>
        )
      )}
      <Field label="Relation" hint="drives brand, register and role requirements">
        <Choice
          value={d.relation_type}
          onChange={(v) => setD((x) => ({ ...x, relation_type: v, side: "a" }))}
          options={relationOptions}
          noneLabel="Not set"
          ariaLabel="Relation type"
        />
      </Field>
      {relType && !relType.symmetric && (
        <div className="flex flex-col gap-1 @lg:col-span-2">
          <span className="text-2xs font-medium text-fg-muted">I am</span>
          <Segmented
            ariaLabel="Which side you are"
            value={d.side}
            onChange={(v) => set("side", v as Draft["side"])}
            options={[
              { label: relType.label_a, value: "a" },
              { label: relType.label_b, value: "b" },
            ]}
          />
          <span className="text-2xs text-fg-subtle">
            {personName} is {d.side === "a" ? relType.label_b : relType.label_a}.
          </span>
        </div>
      )}
      <Field label="Purpose kind">
        <Choice
          value={d.purpose_kind}
          onChange={(v) => set("purpose_kind", v || "general")}
          options={PURPOSE_KINDS.map((k) => ({ value: k, label: k }))}
          ariaLabel="Purpose kind"
        />
      </Field>
      <Field label="Purpose" hint="optional">
        <Input value={d.purpose} onChange={(e) => set("purpose", e.target.value)} placeholder="What this channel is for" />
      </Field>
      <Field label="Project" hint="optional">
        <Choice value={d.project_slug} onChange={(v) => set("project_slug", v)} options={projects} noneLabel="No project" ariaLabel="Project" />
      </Field>
      <Field label="Brand" hint="override the rule">
        <Choice
          value={d.brand_company_id}
          onChange={(v) => set("brand_company_id", v)}
          options={companies}
          noneLabel="Automatic (by rule)"
          ariaLabel="Brand company"
        />
      </Field>
      <Field label="Language" hint="e.g. de, en, fr">
        <Input value={d.language} onChange={(e) => set("language", e.target.value)} placeholder="Automatic" />
      </Field>
      <Field label="Register">
        <Choice
          value={d.register}
          onChange={(v) => set("register", v)}
          options={REGISTERS.map((r) => ({ value: r, label: r }))}
          noneLabel="Automatic (from relation)"
          ariaLabel="Register"
        />
      </Field>
      <div className="flex flex-wrap items-center justify-end gap-2 @lg:col-span-2">
        {error != null && (
          <p role="alert" className="mr-auto text-2xs text-error">
            {errorText(error)}
          </p>
        )}
        <Button type="button" size="sm" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
        <Button type="submit" size="sm" disabled={!ownerHatId || needsHat || pending}>
          {initial ? "Save" : "Add channel"}
        </Button>
      </div>
    </form>
  );
}

/** Why an archived channel cannot be restored from here, or null. Restoring under a retired owner
 *  hat is a server 400, and so is a hat channel without a hat: say what to do instead of a click that fails. */
function channelHint(c: { status: string; capacity: string; hat: unknown; owner_hat: { status: string } }): string | null {
  if (c.status !== "archived") return null;
  if (c.owner_hat.status === "past") return "Make the hat active in HATS to restore";
  if (c.capacity === "hat" && !c.hat) return "Edit to pick a hat, then restore";
  return null;
}

export function ChannelsTab({
  personId,
  personName,
  channels,
  personHats,
  onOpenChannel,
}: {
  personId: string;
  personName: string;
  channels: readonly Channel[];
  personHats: readonly HatRef[];
  onOpenChannel?: (channelId: string) => void;
}) {
  const invalidate = useInvalidateNg();
  const [adding, setAdding] = useState(false);
  const [editId, setEditId] = useState<string | null>(null);
  const onError = (e: unknown) => toast.error(errorText(e));

  // Create/update errors (a 400 duplicate above all) render inside the form.
  const create = useOwnerMutation({
    mutationFn: (body: ChannelPatch) =>
      peopleNgApi.createChannel({ ...body, owner_hat_id: body.owner_hat_id!, person_id: personId }),
    onSuccess: (c) => {
      toast.success(`${TERMS.channel} “${c.label}” added`);
      setAdding(false);
      invalidate();
    },
  });
  const update = useOwnerMutation({
    mutationFn: ({ id, body }: { id: string; body: ChannelPatch }) => peopleNgApi.updateChannel(id, body),
    onSuccess: () => {
      setEditId(null);
      invalidate();
    },
    onError: (e: unknown, v) => {
      // Restore is a one-click row action with no form to show the error in.
      if (v.body.status === "active" && Object.keys(v.body).length === 1) onError(e);
    },
  });
  const typesQ = useRelationTypes();
  const relationText = (c: Channel) => {
    const t = typesQ.data?.types.find((x) => x.key === c.relation_type);
    if (!t) return c.relation_type ?? "";
    // The owner is side A of the stored key.
    return t.symmetric ? t.label_a : `you ${t.label_a} ↔ ${t.label_b}`;
  };
  const archive = useOwnerMutation({
    mutationFn: (id: string) => peopleNgApi.archiveChannel(id),
    onSuccess: invalidate,
    onError,
  });

  // ELEMENT MODE under the person page's Dock (no host keeps the buttons): a channel row →
  // Resolve · Edit · Archive (at once; Undo in the toast restores it) or Restore
  const dockToast = useDockToast();
  const host = useDockFunctions((key) => {
    const c = key.startsWith("channel:") ? channels.find((x) => `channel:${x.id}` === key) : undefined;
    if (!c) return null;
    const m = "ui:people.row-actions";
    const items: DockItem[] = [];
    if (onOpenChannel) items.push({ id: "el:resolve", icon: Route, label: "Resolve — open its resolution in CHANNELS", member: m,
      onSelect: () => onOpenChannel(c.id) });
    items.push({ id: "el:edit", icon: Pencil, label: "Edit channel", primary: true, member: m,
      onSelect: () => { host?.clear("Edit"); update.reset(); setEditId(c.id); } });
    if (c.status !== "archived") {
      items.push({ id: "el:archive", icon: Archive, label: "Archive — it stays on record; Undo in the toast", member: m,
        onSelect: () => {
          archive.mutate(c.id, { onSuccess: () => dockToast(`Archived ${c.label}`, {
            action: { label: "Undo", onClick: () => update.mutate({ id: c.id, body: { status: "active" } }) } }) });
        } });
    } else if (!channelHint(c)) {
      items.push({ id: "el:restore", icon: ArchiveRestore, label: "Restore channel", member: m,
        disabled: update.isPending, onSelect: () => update.mutate({ id: c.id, body: { status: "active" } }) });
    }
    return items;
  });

  const sorted = [...channels].sort(
    (a, b) => Number(a.status === "archived") - Number(b.status === "archived") || a.label.localeCompare(b.label),
  );

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-center justify-between gap-2">
        <p className="text-2xs text-fg-muted">
          A {TERMS.channel.toLowerCase()} is one of your hats speaking to {personName} for one purpose.
          Translations through it take its brand, register and container.
        </p>
        {!adding && (
          <Button size="xs" variant="ghost" onClick={() => setAdding(true)}>
            <Plus className="h-3 w-3" />
            Add channel
          </Button>
        )}
      </div>

      {adding && (
        <ChannelForm
          personName={personName}
          personHats={personHats}
          pending={create.isPending}
          error={create.error}
          onSubmit={(body) => create.mutate(body)}
          onCancel={() => {
            create.reset();
            setAdding(false);
          }}
        />
      )}

      {sorted.length === 0 && !adding ? (
        <p className="rounded-md border border-dashed border-border px-3 py-4 text-center text-2xs text-fg-muted">
          No channels yet. Add one: pick the hat you speak from and what it is for.
        </p>
      ) : (
        // a listbox while its rows are Dock rows (under a host); the row being edited is its form
        // for that moment (a listitem in a listbox — transient, like chat's rename)
        <ul {...(host ? DOCK_LIST("Channels") : {})} className="flex flex-col gap-1.5">
          {sorted.map((c) =>
            editId === c.id ? (
              <li key={c.id}>
                <ChannelForm
                  personName={personName}
                  personHats={personHats}
                  initial={c}
                  pending={update.isPending}
                  error={update.variables?.id === c.id ? update.error : null}
                  onSubmit={(body) => update.mutate({ id: c.id, body })}
                  onCancel={() => {
                    update.reset();
                    setEditId(null);
                  }}
                />
              </li>
            ) : (
              <li key={c.id} {...(host ? dockRow(`channel:${c.id}`, { shape: "option" }) : {})}
                className="flex flex-wrap items-start gap-2 rounded-md border border-border px-3 py-2">
                <div className="min-w-0 flex-1 text-xs">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium text-fg">{c.label}</span>
                    {c.status === "archived" && <StatusBadge tone="neutral" label="Archived" />}
                    {c.capacity === "private" && <StatusBadge tone="info" label="Private" />}
                  </div>
                  <div className="mt-0.5 flex flex-wrap gap-x-3 text-2xs text-fg-muted">
                    <span>From: {ownerHatText(c.owner_hat)}</span>
                    {/* A hat channel with no hat had its hat removed later (ON DELETE
                        SET NULL); the resolver reports hat_missing and never guesses. */}
                    <span>To: {c.hat ? hatText(c.hat) : c.capacity === "private" ? "private" : "hat removed — edit to pick one"}</span>
                    <span>
                      Purpose: {c.purpose_kind}
                      {c.purpose ? ` — ${c.purpose}` : ""}
                    </span>
                    {c.project_slug && <span>Project: {c.project_slug}</span>}
                    {c.relation_type && <span>Relation: {relationText(c)}</span>}
                    {(c.language || c.register) && (
                      <span>
                        {[c.language, c.register].filter(Boolean).join(" · ")}
                      </span>
                    )}
                  </div>
                </div>
                {channelHint(c) && <span className="px-1 text-2xs text-fg-muted">{channelHint(c)}</span>}
                {!host && <div className="flex items-center gap-1">
                  {onOpenChannel && (
                    <Button size="xs" variant="ghost" title="Open its resolution in CHANNELS" onClick={() => onOpenChannel(c.id)}>
                      <Route className="h-3 w-3" />
                      Resolve
                    </Button>
                  )}
                  <Button
                    size="xs"
                    variant="ghost"
                    onClick={() => {
                      update.reset();
                      setEditId(c.id);
                    }}
                  >
                    <Pencil className="h-3 w-3" />
                    Edit
                  </Button>
                  {channelHint(c) ? null : c.status === "archived" ? (
                    <Button
                      size="xs"
                      variant="ghost"
                      disabled={update.isPending}
                      onClick={() => update.mutate({ id: c.id, body: { status: "active" } })}
                    >
                      <ArchiveRestore className="h-3 w-3" />
                      Restore
                    </Button>
                  ) : (
                    <ArmButton
                      label="Archive"
                      armedLabel="Archive channel?"
                      title="Archived channels stay on record and can be restored"
                      icon={<Archive className="h-3 w-3" />}
                      pending={archive.isPending && archive.variables === c.id}
                      onConfirm={() => archive.mutate(c.id)}
                      resetKey={personId}
                    />
                  )}
                </div>}
              </li>
            ),
          )}
        </ul>
      )}
    </div>
  );
}

