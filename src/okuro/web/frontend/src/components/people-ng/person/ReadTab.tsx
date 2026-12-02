/**
 * The person page — READ tab (r1 FINAL §5). A read projection: nothing here
 * writes, except confirming a guess the owner can see.
 *
 *   In short             the person's notes verbatim + pinned quotes (R1-D2 = B)     owner
 *   How to reach         channels (agent) · language, form, length, formats,         owner
 *                        presentation, contact
 *   Working style        registry words over stored values (L1 = A)                  owner
 *                        + "Profile lines sent to the AI" (collapsed; W1)
 *   People around        relations as sentences, names that open                    agent
 *   Facts over time      hats with dates, accepted facts, older record fields        agent + owner
 *   Mentioned in memory  B1's gated link list                                        owner
 *
 * A locked page shows the agent parts and one locked line per owner part.
 */

import { useState, type ReactNode } from "react";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { Link } from "react-router";
import { Check } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DOCK_LIST, dockRow } from "@/components/ui/dock";
import { useDockFunctions } from "@/hooks/dock-functions";
import { SectionLabel } from "@/components/ui/section-label";
import { toast } from "@/components/ui/toast";
import type { Agent360, AgentRelation } from "@/lib/people-ng-api";
import type { Owner360, OwnerProfile } from "@/lib/people-ng-owner-api";
import { CONTACT_KEYS, type ContactKey } from "@/lib/people-ng-api";
import type { PracticalKey, PracticalValues } from "@/lib/profile-v2-api";
import { humanizeSlug } from "@/lib/format";
import { cn } from "@/lib/utils";
import { OwnerGate } from "../owner/OwnerLock";
import { ErrorBox, Loading, errorText } from "../parts";
import { EffectivePanel } from "../profile/EffectivePanel";
import { keyLabel } from "../profile/selfform-words";
import { isActive, suggestionSourceText } from "../profile/words";
import { useAllowlist, useProfile, useProfileMeta, useProfileWrite } from "../profile/queries";
import { CONTACT_LABEL, hatText, relationFrom } from "../words";
import { NOTE, PINNED, RECORD, UNSOURCED, factProvenance, guess, valueProvenance } from "./badges";
import type { CaptureSlots } from "./capture-slots";
import { listDate } from "./dates";
import { personPath } from "./model";
import { MemorySection } from "./MemorySection";
import {
  AI_WORDS,
  REACH_LOCKED,
  accessNeedNames,
  practicalWords,
  profileWords,
  refusalLine,
  topicGroups,
  unknownLine,
  valueWords,
} from "./profile-words";
import { SourceBadge } from "./SourceBadge";

export function Section({ title, children, testId }: { title: string; children: ReactNode; testId?: string }) {
  return (
    <section className="flex flex-col gap-2" data-testid={testId}>
      <SectionLabel as="h3">{title}</SectionLabel>
      {children}
    </section>
  );
}

function Line({ children, badge, className, dockKey }: { children: ReactNode; badge?: ReactNode; className?: string; dockKey?: string }) {
  return (
    <li {...(dockKey ? dockRow(dockKey, { shape: "option" }) : {})} className={cn("flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 py-1", className)}>
      <span className="min-w-0 text-sm text-fg">{children}</span>
      {badge}
    </li>
  );
}

const Muted = ({ children }: { children: ReactNode }) => <p className="text-xs text-fg-muted">{children}</p>;

// ── In short (owner) ────────────────────────────────────────────────────────

/**
 * R1-D2 = B: the notes verbatim, one owner line each, and pinned quotes — the
 * server's `in_short`, nothing else. Legacy persona prose (`persons.role`,
 * often agent-written) lives under Facts over time › older fields (review m10).
 */
function InShort({ owner }: { owner: Owner360 }) {
  const lines = owner.in_short;
  if (lines.length === 0) return <Muted>Nothing written about {owner.person.display_name} yet.</Muted>;
  return (
    <ul className="flex flex-col divide-y divide-border" data-testid="in-short">
      {/* One owner_line per line of the notes, all with the same ref: the index keys them. */}
      {lines.map((l, i) => (
        <Line key={`${l.ref.type}-${l.ref.id}-${i}`} badge={<SourceBadge p={l.kind === "pinned_quote" ? PINNED : NOTE} at={l.at} />}>
          <q className="whitespace-pre-line">{l.text}</q>
        </Line>
      ))}
    </ul>
  );
}

// ── How to reach ────────────────────────────────────────────────────────────

function Channels({ agent }: { agent: Agent360 }) {
  const active = agent.channels.filter((c) => c.status === "active");
  if (active.length === 0) return <Muted>No channel yet — add one in Edit › Channels.</Muted>;
  return (
    <ul className="flex flex-col divide-y divide-border">
      {active.map((c) => (
        <Line key={c.id} badge={<SourceBadge p={RECORD} />}>
          {c.label} <span className="text-fg-muted">· {c.purpose_kind}</span>
        </Line>
      ))}
    </ul>
  );
}

/** The practical keys "How to reach" lists; access needs follow behind their own open. */
const REACH_KEYS: PracticalKey[] = ["language", "address_form", "length", "formats", "presentation"];

function PracticalLines({ profile, name }: { profile: OwnerProfile; name: string }) {
  const meta = useProfileMeta().data;
  const [showAccess, setShowAccess] = useState(false);
  const rows = REACH_KEYS.map((k) => ({ key: k, v: profile.practical[k] ?? null }));
  const unset = rows.filter((r) => !r.v || r.v.value === "none").map((r) => r.key);
  const access = profile.practical.access_needs;
  return (
    <ul className="flex flex-col divide-y divide-border" data-testid="reach-practical">
      {rows.map(({ key, v }) =>
        v && v.value !== "none" ? (
          <Line key={key} badge={<SourceBadge p={valueProvenance(v)} at={v.updated_at} confirmedAt={v.confirmed_at} />}>
            {practicalWords(meta, key, v.value as PracticalValues[typeof key])}
            {v.held_out && <span className="text-fg-muted"> · AI: held back</span>}
          </Line>
        ) : null,
      )}
      {unset.length > 0 && (
        <Line>
          <span className="text-fg-muted">
            Not stated by {name}: {unset.map((k) => k.replace("_", " ")).join(", ")}
          </span>
        </Line>
      )}
      {access && access.value !== "none" && (
        <Line badge={<SourceBadge p={valueProvenance(access)} at={access.updated_at} confirmedAt={access.confirmed_at} />}>
          {practicalWords(meta, "access_needs", access.value as PracticalValues["access_needs"])}{" "}
          <Button size="xs" variant="ghost" aria-expanded={showAccess} onClick={() => setShowAccess((s) => !s)}>
            {showAccess ? "hide" : "show"}
          </Button>
          {showAccess && (
            <span className="block text-fg-muted">
              {accessNeedNames(access.value as PracticalValues["access_needs"]).join(", ")}
            </span>
          )}
        </Line>
      )}
    </ul>
  );
}

function ContactLines({ owner }: { owner: Owner360 }) {
  const c = owner.person.contact ?? {};
  const set = CONTACT_KEYS.filter((k) => typeof c[k] === "string" && (c[k] as string).trim());
  const other = Array.isArray(c.other) ? c.other : [];
  if (set.length === 0 && other.length === 0) return <Muted>No contact details stored — add them in Edit › Contact.</Muted>;
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm" data-testid="reach-contact">
      {set.map((k: ContactKey) => (
        <div key={k} className="contents">
          <dt className="text-xs text-fg-muted">{CONTACT_LABEL[k]}</dt>
          <dd className="min-w-0 break-words text-fg">{c[k] as string}</dd>
        </div>
      ))}
      {other.map((o, i) => (
        <div key={`o${i}`} className="contents">
          <dt className="text-xs text-fg-muted">{o.label}</dt>
          <dd className="min-w-0 break-words text-fg">{o.value}</dd>
        </div>
      ))}
    </dl>
  );
}

function ProfileGate({ personId, children }: { personId: string; children: (p: OwnerProfile) => ReactNode }) {
  const q = useProfile(personId, "all");
  if (q.isLoading) return <Loading label="Loading profile…" className="py-3" />;
  if (q.isError || !q.data) return <ErrorBox what="the profile" error={q.error} onRetry={() => q.refetch()} />;
  return <>{children(q.data as OwnerProfile)}</>;
}

// ── Working style (owner, L1 = A) ───────────────────────────────────────────

function WorkingStyle({ personId, name, profile }: { personId: string; name: string; profile: OwnerProfile }) {
  const meta = useProfileMeta().data;
  const allowlist = useAllowlist().data;
  const write = useProfileWrite(personId, "all");
  const { known, unknown } = profileWords(meta, (k) => profile.sliders[k]?.value ?? null);
  const sliderMeta = new Map((meta?.groups ?? []).flatMap((g) => g.sliders).map((s) => [s.key, s]));
  const stated = known.filter((r) => profile.sliders[r.key]?.origin === "self");
  const guesses = unknown
    .map((u) => ({ ...u, s: profile.sliders[u.key] }))
    .filter((u) => u.s?.suggestion != null);

  const confirm = (key: string, value: number) =>
    write.mutate(
      { source: "your_view", sliders: { [key]: value } },
      { onError: (e) => toast.error(errorText(e)), onSuccess: () => toast.success("Saved as your view") },
    );
  // TRIAGE IN THE DOCK (Q1 A) under the person page's host: a guess carries no button — a click
  // picks it and Confirm is the Dock's line at it (alone, the row keeps its button)
  const host = useDockFunctions((k) => {
    const g = k.startsWith("guess:") ? guesses.find((x) => `guess:${x.key}` === k) : undefined;
    return g && g.s?.suggestion != null ? [
      { id: "el:confirm", icon: Check, label: "Confirm — save the guess as your view", primary: true, member: "ui:people.row-actions",
        disabled: write.isPending, onSelect: () => { host?.clear("Confirm"); confirm(g.key, g.s!.suggestion!); } },
    ] : null;
  });

  return (
    <div className="flex flex-col gap-2" data-testid="working-style">
      {stated.length === 0 && <Muted>Nothing stated by {name} yet.</Muted>}
      {known.length > 0 && (
        <ul className="flex flex-col divide-y divide-border">
          {known.map((r) => {
            const s = profile.sliders[r.key]!;
            const m = sliderMeta.get(r.key);
            const ai = s.held_out ? "AI: held back" : m && isActive(m, allowlist, r.value) ? "AI: yes" : "AI: not yet";
            return (
              <Line key={r.key} badge={<SourceBadge p={valueProvenance(s)} at={s.updated_at} confirmedAt={s.confirmed_at} />}>
                {r.words} <span className="text-xs text-fg-muted">· {ai}</span>
              </Line>
            );
          })}
        </ul>
      )}
      {guesses.length > 0 && (
        <ul {...(host ? DOCK_LIST("Guesses") : {})} className="flex flex-col divide-y divide-border" data-testid="working-style-guesses">
          {guesses.map((g) => {
            const m = sliderMeta.get(g.key);
            const words = m ? valueWords(m, g.s!.suggestion) : null;
            if (!words) return null;
            return (
              <Line
                key={g.key}
                className="border-dashed"
                dockKey={host ? `guess:${g.key}` : undefined}
                badge={
                  <span className="flex items-center gap-1">
                    <SourceBadge p={guess(suggestionSourceText(g.s!.suggestion_source) || "role")} />
                    {!host && (
                      <Button size="xs" variant="outline" disabled={write.isPending} onClick={() => confirm(g.key, g.s!.suggestion!)}>
                        Confirm
                      </Button>
                    )}
                  </span>
                }
              >
                {words}
              </Line>
            );
          })}
        </ul>
      )}
      {unknown.length > 0 && <Muted>{unknownLine(unknown)}</Muted>}
      <AiLines name={name} profile={profile} />
    </div>
  );
}

// ── What the AI is told (owner, PEOPLE-PORT W1 A1 + H2) ─────────────────────

/**
 * Instruction text, labelled as what the AI is told — never as a description
 * of the person, and never in In short (R1-D2). Everything comes from the
 * owner profile read ProfileGate already holds (no second request):
 *   refusal      which renders a safety constraint stops — shown even when collapsed
 *   lines        EffectivePanel (the one rendering of the effective view)
 *   topic lines  exactly the lines a text scan can send (render_disclosure),
 *                v1 data outside the hold-out, said so (review m2)
 * Words: ./profile-words.ts.
 */
function AiLines({ name, profile }: { name: string; profile: OwnerProfile }) {
  const meta = useProfileMeta().data;
  const [open, setOpen] = useState(false);
  // CO-PRESENCE: "what is the AI told about them?" lands here.
  const { ref: coAiLinesRef } = useCopresenceTarget("ui:people.ai-lines", "Profile lines sent to the AI");
  const refusal = profile.render_refusal;
  const topics = topicGroups(profile.topic_lines);
  return (
    <div className="flex flex-col gap-2" data-testid="ai-lines">
      {refusal && (
        <p role="status" className="text-xs text-warning" data-testid="ai-refusal">
          {refusalLine(name, refusal)}
        </p>
      )}
      <Button
        ref={coAiLinesRef}
        size="xs"
        variant="ghost"
        className="self-start"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        {open ? AI_WORDS.hide : AI_WORDS.open}
      </Button>
      {open && (
        <>
          <EffectivePanel effective={profile.effective} labelOf={(k) => keyLabel(k, meta)} />
          <section className="flex flex-col gap-1" data-testid="ai-topic-lines">
            <h4 className="text-2xs font-semibold text-fg-muted">{AI_WORDS.topicsTitle}</h4>
            <p className="text-2xs text-fg-subtle">{AI_WORDS.topicsWhen}</p>
            <ul className="flex flex-col gap-0.5 text-xs" aria-label="Topic lines">
              {topics.known.map((t, i) => (
                <li key={`k-${t.label}-${i}`}>
                  <span className="text-fg">{t.label}:</span> <span className="text-fg-muted">{t.says}</span>
                </li>
              ))}
              {topics.unknown.map((g) => (
                <li key={`u-${g.says}`}>
                  <span className="text-fg">{g.labels.join(", ")}:</span> <span className="text-fg-muted">{g.says}</span>
                </li>
              ))}
            </ul>
            {topics.known.length > 0 && topics.unknown.length > 0 && (
              <p className="text-2xs text-fg-subtle">{AI_WORDS.closeArea}</p>
            )}
            <p className="text-2xs text-fg-subtle">{AI_WORDS.olderProfile}</p>
          </section>
          <Muted>{AI_WORDS.perHat}</Muted>
        </>
      )}
    </div>
  );
}

// ── People around (agent) ───────────────────────────────────────────────────

function PeopleAround({ personId, name, relations }: { personId: string; name: string; relations: readonly AgentRelation[] }) {
  // Keyed on the relation: two to the same person under one label are valid data (one per hat).
  const rows = relations
    .filter((r) => r.status === "active")
    .flatMap((r) => {
      const side = relationFrom(r, personId);
      return side ? [{ id: r.id, ...side }] : [];
    });
  if (rows.length === 0) return <Muted>No relations to other people recorded.</Muted>;
  return (
    <ul className="flex flex-col divide-y divide-border" data-testid="people-around">
      {rows.map((r) => (
        <Line key={r.id} badge={<SourceBadge p={RECORD} />}>
          <Link to={personPath(r.other.id)} className="font-medium text-fg underline-offset-2 hover:underline">
            {r.other.display_name}
          </Link>{" "}
          is {name}&rsquo;s {r.theirs}
          {r.otherHat && <span className="text-fg-muted"> ({hatText(r.otherHat)})</span>}
        </Line>
      ))}
    </ul>
  );
}

// ── Facts over time ─────────────────────────────────────────────────────────

function span(from: string | null, to: string | null): string {
  if (from && to) return `${listDate(from)} – ${listDate(to)}`;
  if (from) return `since ${listDate(from)}`;
  if (to) return `until ${listDate(to)}`;
  return "no dates";
}

function FactsOverTime({ agent, owner }: { agent: Agent360; owner: Owner360 | undefined }) {
  const hats = owner
    ? [...owner.hats].sort((a, b) => Number(a.status === "past") - Number(b.status === "past") || Number(b.is_primary) - Number(a.is_primary))
    : agent.person.hats.map((h) => ({ ...h, started_at: null, ended_at: null }));
  const legacy = owner
    ? ([
        ["Organisation", owner.person.organization],
        ["Role description", owner.person.role?.trim() || null],
        ["Tags", owner.person.tags.length ? owner.person.tags.join(", ") : null],
      ] as const).filter(([, v]) => v)
    : [];
  return (
    <div className="flex flex-col gap-2" data-testid="facts-over-time">
      {hats.length === 0 ? (
        <Muted>No hats recorded.</Muted>
      ) : (
        <ul className="flex flex-col divide-y divide-border">
          {hats.map((h) => (
            <Line key={h.id} badge={<SourceBadge p={RECORD} />} className={h.status === "past" ? "text-fg-muted" : undefined}>
              {hatText(h)}
              {h.is_primary && h.status !== "past" ? " ★" : ""}{" "}
              <span className="text-xs text-fg-muted">
                · {h.status === "past" ? "past" : "current"}
                {owner ? ` · ${span(h.started_at, h.ended_at)}` : ""}
              </span>
            </Line>
          ))}
        </ul>
      )}
      {owner && owner.facts.length > 0 && (
        <ul className="flex flex-col divide-y divide-border" data-testid="facts">
          {owner.facts.map((f) => (
            <Line key={`${f.field_path}-${f.at ?? ""}`} badge={<SourceBadge p={factProvenance(f)} at={f.at} />}>
              <span className="text-fg-muted">{f.field_label ?? humanizeSlug(f.field_path)}:</span> {String(f.value)}
            </Line>
          ))}
        </ul>
      )}
      {legacy.length > 0 && (
        <ul className="flex flex-col divide-y divide-border" data-testid="older-fields">
          {legacy.map(([label, v]) => (
            <Line key={label} badge={<SourceBadge p={{ badge: null, sub: UNSOURCED }} />}>
              <span className="text-fg-muted">{label}:</span> {v}
            </Line>
          ))}
        </ul>
      )}
    </div>
  );
}

// ── The tab ─────────────────────────────────────────────────────────────────

export type ReadSection = "in_short" | "reach" | "style" | "around" | "facts" | "memory";

export function ReadTab({
  agent,
  owner,
  ownerState,
  slots,
  only,
}: {
  agent: Agent360;
  owner: Owner360 | undefined;
  ownerState: { isLoading: boolean; error: unknown; refetch: () => void };
  slots: CaptureSlots;
  /** The peek shows a subset; the page shows all. */
  only?: readonly ReadSection[];
}) {
  const show = (s: ReadSection) => !only || only.includes(s);
  const person = agent.person;
  const name = person.display_name;
  const ownerPart = (what: string, render: (o: Owner360) => ReactNode) => (
    <OwnerGate what={what}>
      {owner ? (
        render(owner)
      ) : ownerState.isLoading ? (
        <Loading className="py-3" />
      ) : (
        <ErrorBox what={what} error={ownerState.error} onRetry={ownerState.refetch} />
      )}
    </OwnerGate>
  );

  return (
    <div className="flex flex-col gap-6" data-testid="read-tab">
      {!only && slots.readTop?.({ personId: person.id, personName: name })}

      {show("in_short") && (
        <Section title="In short" testId="section-in-short">
          {ownerPart("what you wrote about them", (o) => <InShort owner={o} />)}
        </Section>
      )}

      {show("reach") && (
      <Section title={`How to reach ${name}`} testId="section-reach">
        <Channels agent={agent} />
        <OwnerGate what={REACH_LOCKED}>
          <ProfileGate personId={person.id}>{(p) => <PracticalLines profile={p} name={name} />}</ProfileGate>
          {owner && <ContactLines owner={owner} />}
        </OwnerGate>
      </Section>
      )}

      {show("style") && (
        <Section title="Working style" testId="section-style">
          <OwnerGate what="their working style">
            <ProfileGate personId={person.id}>{(p) => <WorkingStyle personId={person.id} name={name} profile={p} />}</ProfileGate>
          </OwnerGate>
        </Section>
      )}

      {show("around") && (
        <Section title={`People around ${name}`} testId="section-around">
          <PeopleAround personId={person.id} name={name} relations={agent.relations} />
        </Section>
      )}

      {show("facts") && (
        <Section title="Facts over time" testId="section-facts">
          <FactsOverTime agent={agent} owner={owner} />
        </Section>
      )}

      {show("memory") && person.scope !== "private" && (
        <Section title="Mentioned in okuro memory" testId="section-memory">
          <OwnerGate what="where okuro memory mentions them">
            <MemorySection personId={person.id} name={name} />
          </OwnerGate>
        </Section>
      )}
    </div>
  );
}
