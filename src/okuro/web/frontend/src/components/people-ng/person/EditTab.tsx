/**
 * The person page — EDIT tab (r1 FINAL §9: edit is a mode, not the reading
 * view). Owner level only: every write here needs the owner session (N3),
 * and every editor is fed from the OWNER projection, so a field the agent
 * level leaves out is never written back as empty.
 *
 *   Identity & hats   name, relation, how you know them, older record fields,
 *                     notes · hats: add, make primary, remove (L2 = A)
 *   Contact           the fixed key set as a form (moved from Person360)
 *   Profile           the v2 configurator, unchanged
 *   Relations         person ↔ person, unchanged
 *   Channels          owner hat × person, unchanged
 *   Projects & connections   engagements (project × hat) and how the owner
 *                     relates to them per context — add / remove (L2 = A)
 *   Export & erase    the export, and Erase (L2 = A)
 */

import { useMemo, useState } from "react";
import { useNavigate } from "react-router";
import { useQueryClient } from "@tanstack/react-query";
import { Download, Plus, Save, Star, Trash2, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { toast } from "@/components/ui/toast";
import { crmApi } from "@/lib/crm-api";
import { peopleApi, type PersonUpsert } from "@/lib/people-api";
import { CONTACT_KEYS, PEOPLE_NG_KEY, RELATION_TYPES, peopleNgApi, type ContactKey } from "@/lib/people-ng-api";
import { ownerApi, type Owner360 } from "@/lib/people-ng-owner-api";
import { ChannelsTab } from "../ChannelsTab";
import { ArmButton, Choice, Field, errorText, useInvalidateNg } from "../parts";
import { ProfileTab } from "../profile/ProfileTab";
import { roleClassOptions } from "../profile/words";
import { useCompanies, useProjects, useRoleClassCatalog, useRoleMap } from "../queries";
import { RelationsTab } from "../RelationsTab";
import {
  CONNECTION_TYPES,
  CONTACT_LABEL,
  TERMS,
  contactDraft,
  contactPayload,
  exportFileName,
  otherRow,
  hatText,
  type ContactDraft,
} from "../words";
import { peopleSectionPath } from "./model";
import { Section } from "./ReadTab";
import { useOwnerMutation } from "../owner/session";


// ── Identity ────────────────────────────────────────────────────────────────

type IdentityDraft = {
  display_name: string;
  relation_type: string;
  relation_to_user: string;
  organization: string;
  role: string;
  tags: string;
  notes: string;
};

function identityDraft(o: Owner360): IdentityDraft {
  const p = o.person;
  return {
    display_name: p.display_name,
    relation_type: p.relation_type ?? "",
    relation_to_user: p.relation_to_user ?? "",
    organization: p.organization ?? "",
    role: p.role ?? "",
    tags: p.tags.join(", "),
    notes: p.notes ?? "",
  };
}

/** Only the fields that changed are sent: PUT /api/people keeps an omitted field as it is. */
function identityPatch(before: IdentityDraft, after: IdentityDraft): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  const text = (k: keyof IdentityDraft) => {
    if (after[k].trim() !== before[k].trim()) out[k] = after[k].trim();
  };
  text("display_name");
  text("relation_to_user");
  text("organization");
  text("role");
  text("notes");
  if (after.relation_type !== before.relation_type && after.relation_type) out.relation_type = after.relation_type;
  const tags = (s: string) => s.split(",").map((t) => t.trim()).filter(Boolean);
  if (tags(after.tags).join("\u0000") !== tags(before.tags).join("\u0000")) out.tags = tags(after.tags);
  return out;
}

/** Keyed by its stored values (see EditTab), so new server data starts a fresh draft. */
function IdentityEditor({ owner }: { owner: Owner360 }) {
  const invalidate = useInvalidateNg();
  const initial = useMemo(() => identityDraft(owner), [owner]);
  const [d, setD] = useState(initial);
  const patch = identityPatch(initial, d);
  const dirty = Object.keys(patch).length > 0;
  const save = useOwnerMutation({
    mutationFn: () => peopleApi.update(owner.person.id, patch as PersonUpsert),
    onSuccess: () => {
      toast.success("Saved");
      invalidate();
    },
    onError: (e) => toast.error(errorText(e)),
  });
  const set = (k: keyof IdentityDraft, v: string) => setD((x) => ({ ...x, [k]: v }));
  return (
    <form
      className="flex flex-col gap-3"
      data-testid="identity-editor"
      onSubmit={(e) => {
        e.preventDefault();
        if (dirty && d.display_name.trim()) save.mutate();
      }}
    >
      <div className="grid gap-3 @lg:grid-cols-2">
        <Field label="Name">
          <Input className="h-8" value={d.display_name} onChange={(e) => set("display_name", e.target.value)} required />
        </Field>
        <Field label="Relation to you" hint="a word agents may see">
          <Choice
            value={d.relation_type}
            onChange={(v) => set("relation_type", v)}
            options={RELATION_TYPES.map((t) => ({ value: t, label: t }))}
            ariaLabel="Relation to you"
          />
        </Field>
        <Field label="How you know them" hint="your words, owner only">
          <Input className="h-8" value={d.relation_to_user} onChange={(e) => set("relation_to_user", e.target.value)} />
        </Field>
        <Field label="Organisation" hint="older record field">
          <Input className="h-8" value={d.organization} onChange={(e) => set("organization", e.target.value)} />
        </Field>
        <Field label="Role description" hint="older record field, owner only" className="@lg:col-span-2">
          <Textarea rows={2} value={d.role} onChange={(e) => set("role", e.target.value)} />
        </Field>
        <Field label="Tags" hint="comma-separated, owner only" className="@lg:col-span-2">
          <Input className="h-8" value={d.tags} onChange={(e) => set("tags", e.target.value)} />
        </Field>
        <Field label="Notes" hint="shown verbatim under In short" className="@lg:col-span-2">
          <Textarea rows={4} value={d.notes} onChange={(e) => set("notes", e.target.value)} />
        </Field>
      </div>
      <div className="flex items-center gap-2">
        <span className="flex-1" />
        {dirty && (
          <Button type="button" size="xs" variant="ghost" onClick={() => setD(initial)}>
            Discard
          </Button>
        )}
        <Button type="submit" size="xs" disabled={!dirty || !d.display_name.trim() || save.isPending}>
          <Save className="h-3 w-3" />
          Save
        </Button>
      </div>
    </form>
  );
}

// ── Hats ────────────────────────────────────────────────────────────────────

/** The company picker's "make a new one" row (Radix refuses "" as a value). */
const NEW_COMPANY = "__new_company__";

/**
 * The id a company created here gets, chosen by the client: the server
 * upserts on id (`company_add`), so the hat is added to exactly this row —
 * never to a same-name company found by name afterwards (review n4).
 */
function newCompanyId(name: string): string {
  const slug = name
    .trim()
    .toLowerCase()
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "");
  return `${slug || "company"}-${Date.now().toString(36)}`;
}

function HatsEditor({ owner }: { owner: Owner360 }) {
  const personId = owner.person.id;
  const invalidate = useInvalidateNg();
  const companies = useCompanies();
  // The server's one catalog — the same list Profile › Change shows (review M1).
  const roleClasses = roleClassOptions(useRoleClassCatalog().data?.role_classes ?? []);
  const [company, setCompany] = useState("");
  const [newCompany, setNewCompany] = useState("");
  const [role, setRole] = useState("");
  const [roleClass, setRoleClass] = useState("");
  const onError = (e: unknown) => toast.error(errorText(e));
  const done = () => invalidate();

  const add = useOwnerMutation({
    mutationFn: async () => {
      let companyId = company;
      if (company === NEW_COMPANY) {
        companyId = newCompanyId(newCompany);
        await crmApi.createCompany({ name: newCompany.trim(), company_id: companyId });
      }
      return crmApi.addAffiliation(personId, {
        company_id: companyId,
        role: role.trim() || undefined,
        role_class: roleClass || undefined,
        is_primary: owner.hats.every((h) => h.status === "past"),
      });
    },
    onSuccess: () => {
      setCompany("");
      setNewCompany("");
      setRole("");
      setRoleClass("");
      toast.success("Hat added");
      done();
    },
    onError,
  });
  const primary = useOwnerMutation({
    mutationFn: (id: string) => crmApi.setPrimaryAffiliation(personId, id),
    onSuccess: done,
    onError,
  });
  const remove = useOwnerMutation({
    mutationFn: (id: string) => crmApi.removeAffiliation(personId, id),
    onSuccess: done,
    onError,
  });
  const canAdd = (company && company !== NEW_COMPANY) || (company === NEW_COMPANY && newCompany.trim());

  return (
    <div className="flex flex-col gap-3" data-testid="hats-editor">
      {owner.hats.length === 0 ? (
        <p className="text-xs text-fg-muted">No hats yet.</p>
      ) : (
        <ul className="flex flex-col divide-y divide-border">
          {owner.hats.map((h) => (
            <li key={h.id} className="flex flex-wrap items-center gap-2 py-1.5 text-sm">
              <span className="min-w-0 flex-1 text-fg">
                {hatText(h)}
                {h.role_class && <span className="text-xs text-fg-muted"> · {h.role_class}</span>}
                {h.status === "past" && <span className="text-xs text-fg-muted"> · past</span>}
              </span>
              {h.is_primary ? (
                <span className="flex items-center gap-1 text-xs text-fg-muted">
                  <Star className="h-3 w-3" aria-hidden /> Primary
                </span>
              ) : (
                h.status !== "past" && (
                  <Button size="xs" variant="ghost" disabled={primary.isPending} onClick={() => primary.mutate(h.id)}>
                    <Star />
                    Make primary
                  </Button>
                )
              )}
              <ArmButton
                label="Remove"
                armedLabel="Remove this hat?"
                icon={<X className="h-3 w-3" />}
                pending={remove.isPending && remove.variables === h.id}
                onConfirm={() => remove.mutate(h.id)}
              />
            </li>
          ))}
        </ul>
      )}
      <div className="grid gap-2 @lg:grid-cols-4">
        <Field label="Company">
          <Choice
            value={company}
            onChange={setCompany}
            options={[...companies, { value: NEW_COMPANY, label: "New company…" }]}
            ariaLabel="Company"
          />
        </Field>
        {company === NEW_COMPANY && (
          <Field label="New company name">
            <Input className="h-8" value={newCompany} onChange={(e) => setNewCompany(e.target.value)} />
          </Field>
        )}
        <Field label="Role">
          <Input className="h-8" value={role} onChange={(e) => setRole(e.target.value)} placeholder="e.g. CTO" />
        </Field>
        <Field label="Role class">
          <Choice value={roleClass} onChange={setRoleClass} options={roleClasses} noneLabel="None" ariaLabel="Role class" />
        </Field>
      </div>
      <div className="flex justify-end">
        <Button size="xs" disabled={!canAdd || add.isPending} onClick={() => add.mutate()}>
          <Plus className="h-3 w-3" />
          Add hat
        </Button>
      </div>
    </div>
  );
}

// ── Contact (moved from Person360) ──────────────────────────────────────────

/** Keyed by its stored values (see EditTab), so new server data starts a fresh draft. */
function ContactEditor({ personId, contact }: { personId: string; contact: Record<string, unknown> }) {
  const invalidate = useInvalidateNg();
  const initial = useMemo(() => contactDraft(contact), [contact]);
  const [draft, setDraft] = useState<ContactDraft>(initial);
  const baseline = useMemo(() => JSON.stringify(contactPayload(initial)), [initial]);
  // Folded legacy keys only reach the new shape on a save, so they count as a change.
  const dirty = JSON.stringify(contactPayload(draft)) !== baseline || initial.folded.length > 0;

  const save = useOwnerMutation({
    mutationFn: () => peopleNgApi.putContact(personId, contactPayload(draft)),
    onSuccess: () => {
      toast.success("Contact saved");
      invalidate();
    },
    onError: (e: unknown) => toast.error(errorText(e)),
  });

  const setField = (k: ContactKey, v: string) => setDraft((d) => ({ ...d, fields: { ...d.fields, [k]: v } }));
  const setOther = (i: number, patch: Partial<ContactDraft["other"][number]>) =>
    setDraft((d) => ({ ...d, other: d.other.map((o, j) => (j === i ? { ...o, ...patch } : o)) }));

  return (
    <section className="flex flex-col gap-2" data-testid="contact-editor">
      <div className="grid gap-2 @lg:grid-cols-2">
        {CONTACT_KEYS.map((k) => (
          <Field key={k} label={CONTACT_LABEL[k]}>
            <Input
              className="h-8"
              type={k === "email" ? "email" : k === "website" || k === "linkedin" ? "url" : "text"}
              value={draft.fields[k]}
              onChange={(e) => setField(k, e.target.value)}
            />
          </Field>
        ))}
      </div>
      <div className="flex flex-col gap-1.5">
        <span className="text-2xs font-medium text-fg-muted">Other</span>
        {initial.folded.length > 0 && (
          <p className="text-2xs text-fg-muted">
            Moved here from older fields: {initial.folded.join(", ")}. Save to keep them in the new shape.
          </p>
        )}
        {draft.other.map((o, i) => (
          <div key={o.key} className="flex items-center gap-2">
            <Input
              className="h-8 w-32 shrink-0"
              aria-label="Other label"
              placeholder="Label"
              value={o.label}
              onChange={(e) => setOther(i, { label: e.target.value })}
            />
            <Input
              className="h-8 min-w-0 flex-1"
              aria-label={`${o.label || "Other"} value`}
              placeholder="Value"
              value={o.value}
              onChange={(e) => setOther(i, { value: e.target.value })}
            />
            <Button
              size="icon-xs"
              variant="ghost"
              aria-label={`Remove ${o.label || "row"}`}
              onClick={() => setDraft((d) => ({ ...d, other: d.other.filter((_, j) => j !== i) }))}
            >
              <X />
            </Button>
          </div>
        ))}
      </div>
      <div className="flex items-center gap-2">
        <Button
          size="xs"
          variant="ghost"
          onClick={() => setDraft((d) => ({ ...d, other: [...d.other, otherRow()] }))}
        >
          <Plus className="h-3 w-3" />
          Add other
        </Button>
        <span className="flex-1" />
        {dirty && (
          <Button size="xs" variant="ghost" onClick={() => setDraft(initial)}>
            Discard
          </Button>
        )}
        <Button size="xs" disabled={!dirty || save.isPending} onClick={() => save.mutate()}>
          <Save className="h-3 w-3" />
          Save contact
        </Button>
      </div>
    </section>
  );
}

// ── Records: older records, export, erase ──────────────────────────────────

/**
 * Projects and connections (L2 = A, parity with the retired v1 page). The
 * rows are the owner 360's (they carry context); a change is add or remove,
 * the CRM routes have no update.
 *
 * ENGAGEMENTS MATTER BEYOND THIS PAGE: they decide which projects' memories
 * may show for this person (memory gate step 2) and which brand a deck for
 * that project resolves to (`engagement_resolve`).
 */
function ProjectsEditor({ owner }: { owner: Owner360 }) {
  const personId = owner.person.id;
  const invalidate = useInvalidateNg();
  const projects = useProjects();
  const [project, setProject] = useState("");
  const [hatId, setHatId] = useState("");
  const onError = (e: unknown) => toast.error(errorText(e));
  const hatById = new Map(owner.hats.map((h) => [h.id, h]));
  const add = useOwnerMutation({
    mutationFn: () => {
      const hat = hatById.get(hatId);
      // "No hat" is an explicit null: the server keeps a stored hat only when the key is left out.
      return crmApi.addEngagement(personId, {
        project_slug: project,
        affiliation_id: hat ? hat.id : null,
        company_id: hat?.company_id,
      });
    },
    onSuccess: () => {
      setProject("");
      setHatId("");
      invalidate();
    },
    onError,
  });
  const remove = useOwnerMutation({
    mutationFn: (id: string) => crmApi.removeEngagement(personId, id),
    onSuccess: () => invalidate(),
    onError,
  });
  const rows = owner.legacy.engagements;
  return (
    <div className="flex flex-col gap-3" data-testid="projects-editor">
      <p className="text-2xs text-fg-muted">
        A project here lets its okuro memories show on this page, and picks the brand a deck for that project uses.
      </p>
      {rows.length === 0 ? (
        <p className="text-xs text-fg-muted">No projects yet.</p>
      ) : (
        <ul className="flex flex-col divide-y divide-border">
          {rows.map((e) => {
            const hat = e.affiliation_id ? hatById.get(e.affiliation_id) : undefined;
            return (
              <li key={e.id} className="flex flex-wrap items-center gap-2 py-1.5 text-sm">
                <span className="min-w-0 flex-1 text-fg">
                  {e.project_slug}
                  {hat && <span className="text-xs text-fg-muted"> · as {hatText(hat)}</span>}
                </span>
                <ArmButton
                  label="Remove"
                  armedLabel="Remove this project?"
                  icon={<X className="h-3 w-3" />}
                  pending={remove.isPending && remove.variables === e.id}
                  onConfirm={() => remove.mutate(e.id)}
                />
              </li>
            );
          })}
        </ul>
      )}
      <div className="grid gap-2 @lg:grid-cols-3">
        <Field label="Project">
          <Choice value={project} onChange={setProject} options={projects} ariaLabel="Project" />
        </Field>
        <Field label="In which hat" hint="optional">
          <Choice
            value={hatId}
            onChange={setHatId}
            options={owner.hats.filter((h) => h.status !== "past").map((h) => ({ value: h.id, label: hatText(h) }))}
            noneLabel="No hat"
            ariaLabel="In which hat"
          />
        </Field>
        <div className="flex items-end justify-end">
          <Button size="xs" disabled={!project || add.isPending} onClick={() => add.mutate()}>
            <Plus className="h-3 w-3" />
            Add project
          </Button>
        </div>
      </div>
    </div>
  );
}

function ConnectionsEditor({ owner }: { owner: Owner360 }) {
  const personId = owner.person.id;
  const invalidate = useInvalidateNg();
  const companies = useCompanies();
  const [type, setType] = useState("");
  const [context, setContext] = useState("");
  const [company, setCompany] = useState("");
  const onError = (e: unknown) => toast.error(errorText(e));
  const companyName = new Map(companies.map((c) => [c.value, c.label]));
  const add = useOwnerMutation({
    mutationFn: () =>
      crmApi.addConnection(personId, {
        connection_type: type,
        context: context.trim() || undefined,
        company_id: company || undefined,
      }),
    onSuccess: () => {
      setType("");
      setContext("");
      setCompany("");
      invalidate();
    },
    onError,
  });
  const remove = useOwnerMutation({
    mutationFn: (id: string) => crmApi.removeConnection(personId, id),
    onSuccess: () => invalidate(),
    onError,
  });
  const rows = owner.legacy.connections;
  return (
    <div className="flex flex-col gap-3" data-testid="connections-editor">
      <p className="text-2xs text-fg-muted">
        How you relate to {owner.person.display_name}, per context. Agents see only the type, never the context.
      </p>
      {rows.length === 0 ? (
        <p className="text-xs text-fg-muted">No connections yet.</p>
      ) : (
        <ul className="flex flex-col divide-y divide-border">
          {rows.map((c) => (
            <li key={c.id} className="flex flex-wrap items-center gap-2 py-1.5 text-sm">
              <span className="min-w-0 flex-1 text-fg">
                {c.connection_type}
                {c.context && <span className="text-fg-muted"> · {c.context}</span>}
                {c.company_id && <span className="text-xs text-fg-muted"> · {companyName.get(c.company_id) ?? c.company_id}</span>}
              </span>
              <ArmButton
                label="Remove"
                armedLabel="Remove this connection?"
                icon={<X className="h-3 w-3" />}
                pending={remove.isPending && remove.variables === c.id}
                onConfirm={() => remove.mutate(c.id)}
              />
            </li>
          ))}
        </ul>
      )}
      <div className="grid gap-2 @lg:grid-cols-4">
        <Field label="Type">
          <Choice
            value={type}
            onChange={setType}
            options={CONNECTION_TYPES.map((t) => ({ value: t, label: t }))}
            ariaLabel="Connection type"
          />
        </Field>
        <Field label="Context" hint="owner only">
          <Input className="h-8" value={context} onChange={(e) => setContext(e.target.value)} placeholder="e.g. the joint venture" />
        </Field>
        <Field label="Company" hint="optional">
          <Choice value={company} onChange={setCompany} options={companies} noneLabel="None" ariaLabel="Connection company" />
        </Field>
        <div className="flex items-end justify-end">
          <Button size="xs" disabled={!type || add.isPending} onClick={() => add.mutate()}>
            <Plus className="h-3 w-3" />
            Add connection
          </Button>
        </div>
      </div>
    </div>
  );
}

function ExportPanel({ personId, name }: { personId: string; name: string }) {
  const download = useOwnerMutation({
    mutationFn: () => ownerApi.exportPerson(personId),
    onSuccess: (data) => {
      const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
      const a = document.createElement("a");
      a.href = url;
      a.download = exportFileName(personId);
      a.click();
      URL.revokeObjectURL(url);
    },
    onError: (e: unknown) => toast.error(errorText(e)),
  });
  return (
    <div className="flex flex-col items-start gap-2">
      <p className="text-2xs text-fg-muted">Every row okuro holds about {name}, as one JSON file.</p>
      <Button size="sm" variant="outline" disabled={download.isPending} onClick={() => download.mutate()}>
        <Download className="h-3.5 w-3.5" />
        {download.isPending ? "Preparing…" : "Download JSON"}
      </Button>
    </div>
  );
}

/** The erase receipt when the erased name could not be blocked (review fe879606 m5). */
const ERASED_UNBLOCKED =
  "Erased. okuro could not block this name from being proposed again — check the keyring; a todo in your Inbox says so.";

function ErasePanel({ personId, name }: { personId: string; name: string }) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const invalidate = useInvalidateNg();
  const erase = useOwnerMutation({
    mutationFn: () => peopleApi.delete(personId, true),
    onSuccess: (receipt) => {
      // The block could not be written: said without a name (the todo it filed names nobody either).
      if (receipt?.name_block_skipped) toast.warning(ERASED_UNBLOCKED);
      else toast.success(`${name} erased`);
      navigate(peopleSectionPath("directory"));
      // Every cached read of the erased person goes now, not at gc (review n2):
      // both levels, the capture cards' and the CRM's — wherever the id sits in the key.
      queryClient.removeQueries({
        predicate: (q) => (q.queryKey[0] === PEOPLE_NG_KEY || q.queryKey[0] === "crm") && q.queryKey.includes(personId),
      });
      invalidate();
    },
    onError: (e: unknown) => toast.error(errorText(e)),
  });
  return (
    <div className="flex flex-col items-start gap-2" data-testid="erase-panel">
      <p className="text-2xs text-fg-muted">
        Erasing removes {name} and every row about them from okuro&rsquo;s people records: hats, relations, channels,
        profile, activity and history. okuro&rsquo;s own memories, artifacts and notes that mention them are not erased.
      </p>
      <ArmButton
        label={`Erase ${name}`}
        armedLabel={`Erase ${name} for good?`}
        icon={<Trash2 className="h-3 w-3" />}
        pending={erase.isPending}
        onConfirm={() => erase.mutate()}
        className="border border-border"
      />
    </div>
  );
}

// ── The tab ─────────────────────────────────────────────────────────────────

const SUB_TABS = [
  ["identity", "Identity & hats"],
  ["contact", "Contact"],
  ["profile", "Profile"],
  ["relations", TERMS.relations],
  ["channels", TERMS.channels],
  ["projects", "Projects & connections"],
  ["records", "Export & erase"],
] as const;
export type EditSubTab = (typeof SUB_TABS)[number][0];
type SubTab = EditSubTab;

export function EditTab({
  owner,
  onOpenChannel,
  initialSub,
}: {
  owner: Owner360;
  onOpenChannel?: (channelId: string) => void;
  /** The sub-tab it opens on (the page's `?edit=profile` deep link); Identity otherwise. */
  initialSub?: SubTab;
}) {
  const [tab, setTab] = useState<SubTab>(initialSub ?? "identity");
  const mapQ = useRoleMap();
  const p = owner.person;
  return (
    <Tabs value={tab} onValueChange={(v) => setTab(v as SubTab)} className="flex flex-col gap-3" data-testid="edit-tab">
      <TabsList
        className="data-[orientation=horizontal]:flex-wrap data-[orientation=horizontal]:overflow-visible"
        aria-label="What to edit"
      >
        {SUB_TABS.map(([value, label]) => (
          <TabsTrigger key={value} value={value}>
            {label}
          </TabsTrigger>
        ))}
      </TabsList>
      <TabsContent value="identity" className="flex flex-col gap-6">
        <Section title="Identity">
          <IdentityEditor key={JSON.stringify(identityDraft(owner))} owner={owner} />
        </Section>
        <Section title={TERMS.hats}>
          <HatsEditor owner={owner} />
        </Section>
      </TabsContent>
      <TabsContent value="contact">
        <ContactEditor key={`${p.id}:${JSON.stringify(p.contact ?? {})}`} personId={p.id} contact={p.contact ?? {}} />
      </TabsContent>
      <TabsContent value="profile">
        <ProfileTab personId={p.id} personName={p.display_name} scope={p.scope} hats={owner.hats} />
      </TabsContent>
      <TabsContent value="relations">
        <RelationsTab
          personId={p.id}
          personName={p.display_name}
          relations={owner.relations}
          myHats={owner.hats}
          persons={mapQ.data?.persons ?? []}
          personsState={{ isLoading: mapQ.isLoading, error: mapQ.error, refetch: () => mapQ.refetch() }}
        />
      </TabsContent>
      <TabsContent value="channels">
        <ChannelsTab
          personId={p.id}
          personName={p.display_name}
          channels={owner.channels}
          personHats={owner.hats}
          onOpenChannel={onOpenChannel}
        />
      </TabsContent>
      <TabsContent value="projects" className="flex flex-col gap-6">
        <Section title="Projects">
          <ProjectsEditor owner={owner} />
        </Section>
        <Section title="Connections to you">
          <ConnectionsEditor owner={owner} />
        </Section>
      </TabsContent>
      <TabsContent value="records" className="flex flex-col gap-6">
        <Section title="Export">
          <ExportPanel personId={p.id} name={p.display_name} />
        </Section>
        <Section title="Erase">
          <ErasePanel personId={p.id} name={p.display_name} />
        </Section>
      </TabsContent>
    </Tabs>
  );
}
