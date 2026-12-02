/**
 * Person 360 · Relations — typed edges between this person and another third
 * party, each side optionally wearing one of its hats (PLAN v2 §1).
 *
 * The type picker is the backend's vocabulary (`GET /relation-types`); an
 * asymmetric type asks which side THIS person is on, so "manager ↔ report" is
 * never stored the wrong way round by accident.
 */

import { useMemo, useState } from "react";
import { ArrowLeftRight, Pencil, Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DOCK_LIST, dockRow } from "@/components/ui/dock";
import { useDockFunctions } from "@/hooks/dock-functions";
import { useDeferredRemove } from "@/hooks/use-deferred-remove";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { StatusBadge } from "@/components/ui/status-badge";
import { toast } from "@/components/ui/toast";
import {
  peopleNgApi,
  type HatRef,
  type MapPerson,
  type Relation,
  type RelationPatch,
  type RelationType,
} from "@/lib/people-ng-api";
import { ArmButton, Choice, Dash, ErrorBox, Field, Loading, errorText, useInvalidateNg } from "./parts";
import { usePersonHats, useRelationTypes } from "./queries";
import { TERMS, hatText, pairLabel, pickableRelationTypes, relationFrom } from "./words";
import { useOwnerMutation } from "./owner/session";

type Side = "a" | "b";

type Draft = {
  other: string;
  type: string;
  side: Side;
  myHat: string;
  otherHat: string;
  status: "active" | "past";
  valid_from: string;
  valid_to: string;
  notes: string;
};

function draftOf(personId: string, rel?: Relation): Draft {
  if (!rel) {
    return { other: "", type: "", side: "a", myHat: "", otherHat: "", status: "active", valid_from: "", valid_to: "", notes: "" };
  }
  const v = relationFrom(rel, personId);
  return {
    other: v?.other.id ?? "",
    type: rel.type,
    side: v?.side ?? "a",
    myHat: v?.myHat?.id ?? "",
    otherHat: v?.otherHat?.id ?? "",
    status: rel.status,
    valid_from: rel.valid_from ?? "",
    valid_to: rel.valid_to ?? "",
    notes: rel.notes ?? "",
  };
}

function typeOption(t: RelationType) {
  return {
    value: t.key,
    label: t.symmetric ? `${t.label_a} (${t.category})` : `${pairLabel(t.label_a, t.label_b)} (${t.category})`,
  };
}

function hatOptions(hats: readonly HatRef[]) {
  return hats.map((h) => ({ value: h.id, label: hatText(h) + (h.status === "past" ? " (past)" : "") }));
}

function RelationForm({
  personId,
  personName,
  myHats,
  persons,
  initial,
  pending,
  onSubmit,
  onCancel,
}: {
  personId: string;
  personName: string;
  myHats: readonly HatRef[];
  persons: readonly MapPerson[];
  initial?: Relation;
  pending: boolean;
  onSubmit: (body: RelationPatch) => void;
  onCancel: () => void;
}) {
  const [d, setD] = useState<Draft>(() => draftOf(personId, initial));
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => setD((x) => ({ ...x, [k]: v }));
  const typesQ = useRelationTypes();
  const otherHats = usePersonHats(d.other || null);
  // Each pair once (Swap sides picks the direction), plus the stored type when editing.
  const storedType = initial?.type ?? null;
  const types = useMemo(
    () =>
      pickableRelationTypes(typesQ.data?.types ?? [], storedType).sort(
        (a, b) => a.category.localeCompare(b.category) || a.key.localeCompare(b.key),
      ),
    [typesQ.data, storedType],
  );
  const type = types.find((t) => t.key === d.type);
  const otherName = persons.find((p) => p.id === d.other)?.display_name ?? "the other person";
  const editing = !!initial;

  const submit = () => {
    const mine = { person: personId, hat: d.myHat || null };
    const theirs = { person: d.other, hat: d.otherHat || null };
    const [a, b] = d.side === "a" ? [mine, theirs] : [theirs, mine];
    const body: RelationPatch = {
      person_a: a.person,
      hat_a: a.hat,
      person_b: b.person,
      hat_b: b.hat,
      type: d.type,
      valid_from: d.valid_from || null,
      notes: d.notes.trim() || null,
    };
    if (editing) {
      body.status = d.status;
      body.valid_to = d.valid_to || null;
    }
    onSubmit(body);
  };

  return (
    <form
      className="grid gap-3 rounded-md border border-border bg-surface p-3 @lg:grid-cols-2"
      onSubmit={(e) => {
        e.preventDefault();
        if (d.other && d.type) submit();
      }}
    >
      <Field label="Other person">
        <Choice
          value={d.other}
          onChange={(v) => setD((x) => ({ ...x, other: v, otherHat: "" }))}
          options={persons.filter((p) => p.id !== personId).map((p) => ({ value: p.id, label: p.display_name }))}
          placeholder="Choose a person"
          ariaLabel="Other person"
          disabled={editing}
        />
      </Field>
      <Field label="Type">
        {typesQ.isError ? (
          <span className="text-2xs text-error">Could not load relation types — {errorText(typesQ.error)}</span>
        ) : (
          <Choice
            value={d.type}
            onChange={(v) => set("type", v)}
            options={types.map(typeOption)}
            placeholder={typesQ.isLoading ? "Loading types…" : "Choose a type"}
            ariaLabel="Relation type"
          />
        )}
      </Field>
      {type && !type.symmetric && (
        // A <div>, not `Field`: a <label> around the Swap button would make the
        // whole sentence that button's accessible name.
        <div className="flex flex-col gap-1 @lg:col-span-2">
          <span className="text-2xs font-medium text-fg-muted">Sides</span>
          <div className="flex flex-wrap items-center gap-2 text-xs text-fg">
            <span>
              {personName} is <strong>{d.side === "a" ? type.label_a : type.label_b}</strong>, {otherName} is{" "}
              <strong>{d.side === "a" ? type.label_b : type.label_a}</strong>
            </span>
            <Button
              type="button"
              size="xs"
              variant="ghost"
              onClick={() => set("side", d.side === "a" ? "b" : "a")}
            >
              <ArrowLeftRight className="h-3 w-3" />
              Swap sides
            </Button>
          </div>
        </div>
      )}
      <Field label={`${personName}'s hat`} hint="optional">
        <Choice value={d.myHat} onChange={(v) => set("myHat", v)} options={hatOptions(myHats)} noneLabel="Any hat" ariaLabel="This person's hat" />
      </Field>
      <Field label={`${otherName}'s hat`} hint="optional">
        <Choice
          value={d.otherHat}
          onChange={(v) => set("otherHat", v)}
          options={hatOptions(otherHats.hats)}
          noneLabel="Any hat"
          ariaLabel="Other person's hat"
          disabled={!d.other}
        />
      </Field>
      {editing && (
        <Field label="Status">
          <Choice
            value={d.status}
            onChange={(v) => set("status", (v || "active") as Draft["status"])}
            options={[
              { value: "active", label: "active" },
              { value: "past", label: "past" },
            ]}
            ariaLabel="Status"
          />
        </Field>
      )}
      <Field label="Valid from">
        <Input type="date" value={d.valid_from} onChange={(e) => set("valid_from", e.target.value)} />
      </Field>
      {editing && (
        <Field label="Valid to">
          <Input type="date" value={d.valid_to} onChange={(e) => set("valid_to", e.target.value)} />
        </Field>
      )}
      <Field label="Notes" className="@lg:col-span-2">
        <Textarea rows={2} value={d.notes} onChange={(e) => set("notes", e.target.value)} />
      </Field>
      <div className="flex justify-end gap-2 @lg:col-span-2">
        <Button type="button" size="sm" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
        <Button type="submit" size="sm" disabled={!d.other || !d.type || pending}>
          {editing ? "Save" : "Add relation"}
        </Button>
      </div>
    </form>
  );
}

export function RelationsTab({
  personId,
  personName,
  relations,
  myHats,
  persons,
  personsState,
}: {
  personId: string;
  personName: string;
  relations: readonly Relation[];
  myHats: readonly HatRef[];
  persons: readonly MapPerson[];
  personsState: { isLoading: boolean; error: unknown; refetch: () => void };
}) {
  const invalidate = useInvalidateNg();
  const [adding, setAdding] = useState(false);
  const [editId, setEditId] = useState<string | null>(null);
  const onError = (e: unknown) => toast.error(errorText(e));

  const create = useOwnerMutation({
    mutationFn: (body: RelationPatch) =>
      peopleNgApi.createRelation({
        person_a: body.person_a!,
        person_b: body.person_b!,
        type: body.type!,
        hat_a: body.hat_a,
        hat_b: body.hat_b,
        valid_from: body.valid_from,
        notes: body.notes,
      }),
    onSuccess: () => {
      setAdding(false);
      invalidate();
    },
    onError,
  });
  const update = useOwnerMutation({
    mutationFn: ({ id, body }: { id: string; body: RelationPatch }) => peopleNgApi.updateRelation(id, body),
    onSuccess: () => {
      setEditId(null);
      invalidate();
    },
    onError,
  });
  const remove = useOwnerMutation({
    mutationFn: (id: string) => peopleNgApi.deleteRelation(id),
    onSuccess: invalidate,
    onError,
  });

  const others = persons.filter((p) => p.id !== personId);

  // ELEMENT MODE under the person page's Dock (no host — the component alone — keeps its buttons):
  // a relation row → Edit · Remove (the row leaves at once; the DELETE goes when the Undo toast ends)
  const gone = useDeferredRemove((ids) => Promise.all(ids.map((id) => remove.mutateAsync(id))),
    "The relation could not be removed — it is back");
  const host = useDockFunctions((key) => {
    const rel = key.startsWith("relation:") ? relations.find((r) => `relation:${r.id}` === key) : undefined;
    const v = rel ? relationFrom(rel, personId) : null;
    if (!rel || !v) return null;
    return [
      { id: "el:edit", icon: Pencil, label: "Edit relation", primary: true, member: "ui:people.row-actions",
        onSelect: () => { host?.clear("Edit"); setEditId(rel.id); } },
      { id: "el:remove", icon: Trash2, label: "Remove relation — Undo in the toast (to keep its history, edit it and set it past)",
        member: "ui:people.row-actions",
        onSelect: () => { host?.clear("Remove"); gone.remove([rel.id], `Removed ${pairLabel(v.mine, v.theirs)} with ${v.other.display_name}`); } },
    ];
  });

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-center justify-between gap-2">
        <p className="text-2xs text-fg-muted">
          {TERMS.relations} connect {personName} to other people — never to you; your side is a {TERMS.channel.toLowerCase()}.
        </p>
        {!adding && (
          <Button size="xs" variant="ghost" onClick={() => setAdding(true)} disabled={others.length === 0}>
            <Plus className="h-3 w-3" />
            Add relation
          </Button>
        )}
      </div>

      {personsState.isLoading ? (
        <Loading label="Loading people…" className="py-3" />
      ) : personsState.error ? (
        <ErrorBox what="the people list" error={personsState.error} onRetry={personsState.refetch} />
      ) : null}

      {adding && (
        <RelationForm
          personId={personId}
          personName={personName}
          myHats={myHats}
          persons={persons}
          pending={create.isPending}
          onSubmit={(body) => create.mutate(body)}
          onCancel={() => setAdding(false)}
        />
      )}

      {relations.length === 0 && !adding ? (
        <p className="rounded-md border border-dashed border-border px-3 py-4 text-center text-2xs text-fg-muted">
          {others.length === 0
            ? "No other people yet — add people in DELIVER › PEOPLE, then relate them here."
            : `No relations yet. Add one to say how ${personName} stands to another person (e.g. manager ↔ report, board chair ↔ board member).`}
        </p>
      ) : (
        // a listbox while its rows are Dock rows (under a host); the row being edited is its form
        // for that moment (a listitem in a listbox — transient, like chat's rename)
        <ul {...(host ? DOCK_LIST("Relations") : {})} className="flex flex-col gap-1.5">
          {relations.filter((rel) => !gone.hidden.has(rel.id)).map((rel) => {
            const v = relationFrom(rel, personId);
            if (!v) return null;
            if (editId === rel.id) {
              return (
                <li key={rel.id}>
                  <RelationForm
                    personId={personId}
                    personName={personName}
                    myHats={myHats}
                    persons={persons}
                    initial={rel}
                    pending={update.isPending}
                    onSubmit={(body) => update.mutate({ id: rel.id, body })}
                    onCancel={() => setEditId(null)}
                  />
                </li>
              );
            }
            return (
              <li key={rel.id} {...(host ? dockRow(`relation:${rel.id}`, { shape: "option" }) : {})}
                className="flex flex-wrap items-start gap-2 rounded-md border border-border px-3 py-2">
                <div className="min-w-0 flex-1 text-xs">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium text-fg">{pairLabel(v.mine, v.theirs)}</span>
                    <span className="text-fg-muted">with</span>
                    <span className="font-medium text-fg">{v.other.display_name}</span>
                    {rel.status === "past" && <StatusBadge tone="neutral" label="Past" />}
                  </div>
                  <div className="mt-0.5 flex flex-wrap gap-x-3 text-2xs text-fg-muted">
                    <span>As: {v.myHat ? hatText(v.myHat) : <Dash />}</span>
                    <span>Their hat: {v.otherHat ? hatText(v.otherHat) : <Dash />}</span>
                    {(rel.valid_from || rel.valid_to) && (
                      <span>
                        {rel.valid_from ?? "…"} → {rel.valid_to ?? "now"}
                      </span>
                    )}
                    <span>Source: {rel.source}</span>
                  </div>
                  {rel.notes && <p className="mt-0.5 text-2xs text-fg-subtle">{rel.notes}</p>}
                </div>
                {!host && <div className="flex items-center gap-1">
                  <Button size="xs" variant="ghost" onClick={() => setEditId(rel.id)}>
                    <Pencil className="h-3 w-3" />
                    Edit
                  </Button>
                  <ArmButton
                    label="Remove"
                    armedLabel="Remove relation?"
                    title="Removes the relation. To keep its history, edit it and set it past."
                    icon={<Trash2 className="h-3 w-3" />}
                    pending={remove.isPending && remove.variables === rel.id}
                    onConfirm={() => remove.mutate(rel.id)}
                    resetKey={personId}
                  />
                </div>}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
