/**
 * HATS — the owner's own side: first the You card (a read-only digest of the
 * owner's profile, PEOPLE-PORT W3), then the owner's own roles (owner_hats):
 * add, edit, make default, retire, make active again. Two blocks, two
 * subsystems: the card reads the yu profile (bearer) and links to Settings;
 * the hats are written with the owner session. They never share a write.
 *
 * A channel always starts from one of these, so this section is where an empty
 * PEOPLE-NG begins. There is no delete (contract v2.1): RETIRE sets the hat
 * past and archives its channels — reversible, so it is the two-step arm, never
 * a modal. "Make active" brings the hat back; its channels are restored one by
 * one from the person's Channels tab.
 */

import { useMemo, useState } from "react";
import { Archive, ArchiveRestore, Pencil, Plus, Star } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dock, DOCK_LIST, dockRow, type DockItem } from "@/components/ui/dock";
import { useElementDock } from "@/hooks/use-element-dock";
import { useDeferredAct } from "@/hooks/use-deferred-remove";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Switch } from "@/components/ui/switch";
import { EmptyState } from "@/components/ui/empty-state";
import { Segmented } from "@/components/ui/segmented";
import { StatusBadge } from "@/components/ui/status-badge";
import { toast } from "@/components/ui/toast";
import {
  peopleNgApi,
  type AgentOwnerHat,
  type OwnerHat,
  type OwnerHatContext,
  type OwnerHatPatch,
} from "@/lib/people-ng-api";
import { LockedBlock } from "./owner/OwnerLock";
import { useOwnerMutation, useOwnerSession } from "./owner/session";
import { Choice, Dash, ErrorBox, Field, Loading, errorText, useInvalidateNg } from "./parts";
import { orderHats } from "./map-layout";
import { roleClassOptions } from "./profile/words";
import { useCompanies, useOwnerHats, useRoleClassCatalog } from "./queries";
import { YouCard } from "./you/YouCard";
import { OWNER_HAT_CONTEXTS, SENDER_WORDS, TERMS, hatVoiceText } from "./words";

type HatDraft = {
  label: string;
  company_id: string;
  role: string;
  role_class: string;
  context: OwnerHatContext;
  is_default: boolean;
  valid_from: string;
  valid_to: string;
  notes: string;
  email: string;
};

function draftOf(h?: OwnerHat): HatDraft {
  return {
    label: h?.label ?? "",
    company_id: h?.company_id ?? "",
    role: h?.role ?? "",
    role_class: h?.role_class ?? "",
    context: h?.context ?? "work",
    is_default: h?.is_default ?? false,
    valid_from: h?.valid_from ?? "",
    valid_to: h?.valid_to ?? "",
    notes: h?.notes ?? "",
    email: h?.email ?? "",
  };
}

function bodyOf(d: HatDraft, editing: boolean): OwnerHatPatch {
  const body: OwnerHatPatch = {
    label: d.label.trim(),
    company_id: d.company_id || null,
    role: d.role.trim() || null,
    role_class: d.role_class || null,
    context: d.context,
    is_default: d.is_default,
    valid_from: d.valid_from || null,
    notes: d.notes.trim() || null,
    email: d.email.trim() || null,
  };
  if (editing) body.valid_to = d.valid_to || null;
  return body;
}

function HatForm({
  initial,
  submitLabel,
  pending,
  onSubmit,
  onCancel,
}: {
  initial?: OwnerHat;
  submitLabel: string;
  pending: boolean;
  onSubmit: (body: OwnerHatPatch) => void;
  onCancel: () => void;
}) {
  const [d, setD] = useState<HatDraft>(() => draftOf(initial));
  const companies = useCompanies();
  // ONE list for a role class, the owner's hats included (todo dfdb0eb5): the
  // catalog a person's hat uses. A stored class it does not list stays shown.
  const roleClasses = roleClassOptions(useRoleClassCatalog().data?.role_classes ?? [], initial?.role_class ?? "");
  const set = <K extends keyof HatDraft>(k: K, v: HatDraft[K]) => setD((x) => ({ ...x, [k]: v }));
  const editing = !!initial;
  const { ref: coEmailRef } = useCopresenceTarget("ui:people.hat-email", "Email");

  return (
    <form
      className="grid gap-3 rounded-md border border-border bg-surface p-3 @2xl:grid-cols-3"
      onSubmit={(e) => {
        e.preventDefault();
        if (d.label.trim()) onSubmit(bodyOf(d, editing));
      }}
    >
      <Field label="Label" hint="how this hat reads on a channel">
        <Input
          value={d.label}
          onChange={(e) => set("label", e.target.value)}
          placeholder="e.g. Chief officer"
          required
          autoFocus
        />
      </Field>
      <Field label="Company">
        <Choice
          value={d.company_id}
          onChange={(v) => set("company_id", v)}
          options={companies}
          noneLabel="No company"
          ariaLabel="Company"
        />
      </Field>
      <Field label="Role">
        <Input value={d.role} onChange={(e) => set("role", e.target.value)} placeholder="Free text" />
      </Field>
      <Field label="Role class" hint={SENDER_WORDS.roleClassHint}>
        <Choice
          value={d.role_class}
          onChange={(v) => set("role_class", v)}
          options={roleClasses}
          noneLabel="None"
          ariaLabel="Role class"
        />
      </Field>
      <Field label="Context">
        <Choice
          value={d.context}
          onChange={(v) => set("context", (v || "work") as OwnerHatContext)}
          options={OWNER_HAT_CONTEXTS.map((c) => ({ value: c, label: c }))}
          ariaLabel="Context"
        />
      </Field>
      <Field label="Email" hint={SENDER_WORDS.hatEmailHint}>
        <Input
          ref={coEmailRef}
          type="email"
          autoComplete="email"
          value={d.email}
          onChange={(e) => set("email", e.target.value)}
          placeholder="name@example.ch"
        />
      </Field>
      <Field label="Valid from">
        <Input type="date" value={d.valid_from} onChange={(e) => set("valid_from", e.target.value)} />
      </Field>
      {editing && (
        <Field label="Valid to">
          <Input type="date" value={d.valid_to} onChange={(e) => set("valid_to", e.target.value)} />
        </Field>
      )}
      <Field label="Notes" className="@2xl:col-span-2">
        <Textarea rows={2} value={d.notes} onChange={(e) => set("notes", e.target.value)} />
      </Field>
      <div className="flex flex-wrap items-center gap-3 @2xl:col-span-3">
        <span className="flex items-center gap-2 text-xs text-fg-muted">
          <Switch
            checked={d.is_default}
            onCheckedChange={(v) => set("is_default", v)}
            aria-label="Default hat"
          />
          Default hat — channels and the map start here
        </span>
        <span className="flex-1" />
        <Button type="button" size="sm" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
        <Button type="submit" size="sm" disabled={!d.label.trim() || pending}>
          {submitLabel}
        </Button>
      </div>
    </form>
  );
}

export function HatsView() {
  const hatsQ = useOwnerHats();
  // Every hat write needs the owner session (N3), and the notes and email come only with it.
  const { unlocked, requestUnlock } = useOwnerSession();
  const invalidate = useInvalidateNg();
  const [adding, setAdding] = useState(false);
  const [editId, setEditId] = useState<string | null>(null);

  const onError = (e: unknown) => toast.error(errorText(e));
  const create = useOwnerMutation({
    mutationFn: (body: OwnerHatPatch) =>
      peopleNgApi.createOwnerHat({ ...body, label: body.label ?? "" }),
    onSuccess: (h) => {
      toast.success(`${TERMS.ownerHat} “${h.label}” added`);
      setAdding(false);
      invalidate();
    },
    onError,
  });
  const update = useOwnerMutation({
    mutationFn: ({ id, body }: { id: string; body: OwnerHatPatch }) =>
      peopleNgApi.updateOwnerHat(id, body),
    onSuccess: () => {
      setEditId(null);
      invalidate();
    },
    onError,
  });
  const retire = useOwnerMutation({
    mutationFn: (id: string) => peopleNgApi.retireOwnerHat(id),
    onSuccess: () => {
      toast.success(`${TERMS.ownerHat} retired — its channels are archived`);
      invalidate();
    },
    onError,
  });

  // Each role class's sender voice (W3b): the server's one table, with the catalog.
  const voices = useRoleClassCatalog().data?.voices;
  const all = orderHats<AgentOwnerHat>(hatsQ.data?.hats ?? []);
  // The notes, the email and an editor's starting values, only from the owner level (review m7).
  const ownerHat = useMemo(() => {
    const d = hatsQ.data;
    return new Map<string, OwnerHat>(d?.level === "owner" ? d.hats.map((h) => [h.id, h]) : []);
  }, [hatsQ.data]);
  // Retire is soft (status past), so retired hats stay listed — behind a filter.
  const [show, setShow] = useState<"active" | "past" | "all">("active");
  const hats = show === "all" ? all : all.filter((h) => h.status === show);
  const retiredCount = all.filter((h) => h.status === "past").length;

  // ELEMENT MODE (owner 2026-11-27): a hat row carries no buttons; a click picks it (owner session
  // only — the functions are writes) and the view's one Dock comes to it with Edit · Retire (sent when
  // its Undo toast ends; reversible: Make active) · Make default.
  const later = useDeferredAct();
  const { ref: coHatActions } = useCopresenceTarget("ui:people.hat-actions", "Hat functions");
  const dock = useElementDock((key): DockItem[] | null => {
    const h = unlocked && key.startsWith("hat:") ? all.find((x) => `hat:${x.id}` === key) : undefined;
    if (!h) return null;
    const m = "ui:people.hat-actions";
    return [
      { id: "el:edit", icon: Pencil, label: "Edit hat", member: m, onSelect: () => { dock.sel.clear("Edit"); setEditId(h.id); } },
      h.status === "active"
        ? { id: "el:retire", icon: Archive, label: "Retire hat — archives its channels; Undo in the toast", member: m,
          disabled: retire.isPending,
          onSelect: () => later(`Retiring “${h.label}” and archiving its channels`, () => retire.mutate(h.id)) }
        : { id: "el:activate", icon: ArchiveRestore, label: "Make active", member: m, disabled: update.isPending,
          onSelect: () => update.mutate({ id: h.id, body: { status: "active" } }) },
      ...(!h.is_default && h.status === "active" ? [{ id: "el:default", icon: Star, label: "Make this the default hat",
        primary: true, member: m, disabled: update.isPending,
        onSelect: () => update.mutate({ id: h.id, body: { is_default: true } }) }] : []),
    ];
  });

  return (
    <div ref={dock.surface} className="relative h-full">
    <div ref={dock.scroller} className="@container h-full overflow-y-auto">
      <div className="mx-auto flex max-w-5xl flex-col gap-4 p-4">
        <YouCard />
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="max-w-2xl text-xs text-fg-muted">
            {TERMS.ownerHats} are your own roles. Every {TERMS.channel.toLowerCase()} starts from one:
            it decides who is speaking, the brand and the register.
          </p>
          <div className="flex items-center gap-2">
            {retiredCount > 0 && (
              <Segmented
                ariaLabel="Which hats"
                value={show}
                onChange={(v) => setShow(v as typeof show)}
                options={[
                  { label: "Active", value: "active" },
                  { label: "Retired", value: "past", count: retiredCount },
                  { label: "All", value: "all" },
                ]}
              />
            )}
            {unlocked && !adding && all.length > 0 && (
              <Button size="sm" onClick={() => setAdding(true)}>
                <Plus className="h-3.5 w-3.5" />
                Add hat
              </Button>
            )}
          </div>
        </div>

        {!unlocked && <LockedBlock what="the notes on your hats and to change them" />}

        {unlocked && adding && (
          <HatForm
            submitLabel="Add hat"
            pending={create.isPending}
            onSubmit={(body) => create.mutate(body)}
            onCancel={() => setAdding(false)}
          />
        )}

        {hatsQ.isLoading ? (
          <Loading label="Loading your hats…" />
        ) : hatsQ.isError ? (
          <ErrorBox what="your hats" error={hatsQ.error} onRetry={() => hatsQ.refetch()} />
        ) : all.length > 0 && hats.length === 0 ? (
          <p className="rounded-md border border-dashed border-border px-3 py-6 text-center text-xs text-fg-muted">
            {show === "active"
              ? "Every hat is retired. Make one active again under Retired, or add a new hat."
              : "No retired hats."}
          </p>
        ) : hats.length === 0 && !adding ? (
          <EmptyState
            title="No owner hats yet"
            description="Add the roles you speak from — a job at a company, a board seat, a private capacity. Then open a person in DIRECTORY and add a channel from one of these hats."
            action={
              <Button size="sm" onClick={() => (unlocked ? setAdding(true) : requestUnlock())}>
                <Plus className="h-3.5 w-3.5" />
                Add your first hat
              </Button>
            }
          />
        ) : (
          // a listbox while its rows are Dock rows (unlocked); the hat being edited is its form for that
          // moment (a listitem in a listbox — transient, like chat's rename)
          <ul {...(unlocked ? DOCK_LIST("Hats") : {})} className="flex flex-col gap-2">
            {hats.map((h) =>
              unlocked && editId === h.id && ownerHat.has(h.id) ? (
                <li key={h.id}>
                  <HatForm
                    initial={ownerHat.get(h.id)}
                    submitLabel="Save"
                    pending={update.isPending}
                    onSubmit={(body) => update.mutate({ id: h.id, body })}
                    onCancel={() => setEditId(null)}
                  />
                </li>
              ) : (
                <li
                  key={h.id}
                  {...(unlocked ? dockRow(`hat:${h.id}`, { shape: "option" }) : {})}
                  className="flex flex-wrap items-start gap-x-4 gap-y-2 rounded-md border border-border bg-surface px-3 py-2.5"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-semibold text-fg">{h.label}</span>
                      {h.is_default && <StatusBadge tone="accent" label="Default" showDot />}
                      {h.status === "past" && <StatusBadge tone="neutral" label="Retired" />}
                      <StatusBadge tone="info" label={h.context} />
                    </div>
                    <div className="mt-1 flex flex-wrap gap-x-4 gap-y-0.5 text-2xs text-fg-muted">
                      <span>Company: {h.company_name ?? <Dash />}</span>
                      <span>Role: {h.role ?? <Dash />}</span>
                      {ownerHat.has(h.id) && <span>Email: {ownerHat.get(h.id)?.email ?? <Dash />}</span>}
                      <span>
                        Role class: {h.role_class ?? <Dash />}
                        {hatVoiceText(h, voices) && <> · {hatVoiceText(h, voices)}</>}
                      </span>
                      {(h.valid_from || h.valid_to) && (
                        <span>
                          {h.valid_from ?? "…"} → {h.valid_to ?? "now"}
                        </span>
                      )}
                    </div>
                    {ownerHat.get(h.id)?.notes && <p className="mt-1 text-2xs text-fg-subtle">{ownerHat.get(h.id)?.notes}</p>}
                  </div>
                </li>
              ),
            )}
          </ul>
        )}
      </div>
    </div>
    <Dock id="hats" label="Hat functions" containerRef={dock.containerRef} groups={[]} selection={dock.selection}
      rootRef={dock.key ? coHatActions : undefined} />
    </div>
  );
}
