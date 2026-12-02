// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · Modules (Abilities tab) · "New for you" (Discovery v2 D5b).
//   The one judgement's interesting discoveries (GET /api/models/discoveries/
//   for-you), grouped by trigger in plain words: New kind of result (T2) · New
//   family (T1) · Better than what you use (T3, links into the ability's Can get
//   better side by side) · New combinations (T4) · Now fits this machine (T5) ·
//   Runs here, not here yet (T6: a text, vision … model okuro serves itself).
//   The SERVER owns every fact on a card (D5c): `headline` (mode first),
//   `reasons` (plain words, server-checked), `details` (expert evidence),
//   `budget` (the same object the onboarding request gets) and which rows are
//   set aside (`set_aside`; `include=later` lists them). This file only lays
//   them out. New kind of result (T2) is ONE card per new mode with its best
//   candidates inside (D5d: the server's `modes`, ranked by the same function
//   the notices use); each candidate has its own Try, which asks for THAT mode.
//   Actions Try · Not now · Not for me, optimistic with rollback,
//   then a refetch. EVERY Try first opens the licence confirm (owner decision
//   776c7b47): the licence(s) with links, the disclaimer and "I have checked
//   the licence myself", which sends accept_licence; a 409 {needs:
//   accept_licence} opens the same confirm. Next to that tick: "Download
//   allowed up to N GB without asking" (owner decisions P1 = A, P2 = A),
//   sent as download_allowed_gb. Licence words are the server's
//   tag and reading — never a verdict. "Being prepared" lists
//   GET /api/models/requests. Model names appear ONLY inside the Details fold.
// index: NewForYou | SetAside | ForYouGroup | NewModeCard | CandidateRow |
//   ForYouCard | useDecision | Actions | ItemDetails | LicenceConfirm |
//   BeingPrepared | groupsInOrder | sizeLine | minutesText | needsLicence
//   (licence lines: components/models/licence-summary)
// AGENT_HEADER_END -->
import { useEffect, useRef, useState, type Ref } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { SectionLabel } from "@/components/ui/section-label";
import {
  CONFIRM_LABEL, LicenceSummary, licenceGate, licencesOf,
} from "@/components/models/licence-summary";
import { toastError } from "@/lib/error-toast";
import { ApiError } from "@/lib/api";
import { startTask, type StartHeaders } from "@/lib/task-start";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import {
  modelsApi,
  type DiscoveryDecision,
  type ForYouItem,
  type ForYouResponse,
  type LicenceView,
  type NewModeEntry,
  type OnboardingRequest,
  type TriggerId,
} from "@/lib/models-api";
import type { AbilityId } from "@/lib/make-api";

export const FOR_YOU_KEY = ["produce", "for-you"] as const;
/** The set-aside list (include=later). Starts with FOR_YOU_KEY, so one
 *  invalidation refreshes both. */
export const SET_ASIDE_KEY = ["produce", "for-you", "later"] as const;
export const REQUESTS_KEY = ["produce", "requests"] as const;

/** Display order and plain group names (ruling 2e63f311, design 8383f73e). */
export const GROUPS: { trigger: TriggerId; title: string }[] = [
  { trigger: "T2", title: "New kind of result" },
  { trigger: "T1", title: "New family" },
  { trigger: "T3", title: "Better than what you use" },
  { trigger: "T4", title: "New combinations" },
  { trigger: "T5", title: "Now fits this machine" },
  { trigger: "T6", title: "Runs here, not here yet" },
];

/** Cards shown per group before "Show N more" — one row on desktop. */
const FIRST = 2;

const ABILITY_NAME: Record<string, string> = {
  write: "Write", see: "See", draw: "Draw", film: "Film",
  speak: "Speak", listen: "Listen", compose: "Compose", shape: "Shape",
};

const SPEED: Record<string, string> = {
  fast: "runs at full speed", usable: "runs at usable speed", slow: "runs slowly",
};

type Group = {
  trigger: TriggerId; title: string; items: ForYouItem[]; count: number;
  /** T2: one card per new mode. */
  modes?: NewModeEntry[];
};

/** The API's groups in the approved order, under their plain titles. What is
 *  in a group is the server's answer (set-aside rows are already left out). */
export function groupsInOrder(data: ForYouResponse | undefined): Group[] {
  const groups: Group[] = [];
  for (const g of GROUPS) {
    const src = (data?.groups ?? []).find((x) => x.trigger === g.trigger);
    const items = src?.items ?? [];
    const modes = src?.modes ?? [];
    if (items.length || modes.length) {
      groups.push({ ...g, items, count: src?.count ?? (modes.length || items.length),
                    ...(modes.length ? { modes } : {}) });
    }
  }
  return groups;
}

function abilityOf(it: ForYouItem): string | null {
  const t3 = it.triggers.find((t) => t.id === "T3");
  const ab = t3?.abilities?.[0] ?? (it.target?.kind === "existing" ? it.target.module : null);
  return ab && ABILITY_NAME[ab] ? ab : null;
}

/** "3 min" from the server's estimate (never under a minute). */
export function minutesText(min: number): string {
  return `${Math.max(1, Math.round(min))} min`;
}

/** The server's budget and speed, laid out: size · download time · speed. */
export function sizeLine(it: ForYouItem): string | null {
  const gb = it.budget?.download_gb ?? null;
  const min = it.budget?.est_download_minutes ?? null;
  const bits: string[] = [];
  if (gb) bits.push(`About ${gb < 10 ? gb.toFixed(1) : Math.round(gb)} GB`);
  if (min) bits.push(`roughly ${minutesText(min)} to download`);
  const speed = it.fit?.speed ? SPEED[it.fit.speed] : null;
  if (speed) bits.push(speed);
  return bits.length ? bits.join(" · ") : null;
}

/** The 409 every unconfirmed Try answers with: `{detail: {needs, licence, reason}}`. */
export function needsLicence(e: unknown): LicenceView | null {
  return e instanceof ApiError ? licenceGate(e) : null;
}

/** The optimistic answer, until the server's refetch: Try marks the row
 *  queued; Not now / Not for me take it off (Not now counts as set aside) —
 *  from every group and every new-mode card it is in. */
function applyDecision(data: ForYouResponse | undefined, id: string, decision: DiscoveryDecision) {
  if (!data) return data;
  const mark = (it: ForYouItem): ForYouItem =>
    it.catalog_id === id
      ? { ...it, last_decision: { decision, decided_at: new Date().toISOString(), request_id: null } }
      : it;
  if (decision === "try") {
    return {
      ...data,
      groups: data.groups.map((g) => ({
        ...g,
        items: g.items.map(mark),
        ...(g.modes ? { modes: g.modes.map((m) => ({ ...m, best: m.best.map(mark) })) } : {}),
      })),
    };
  }
  const had = data.groups.some((g) =>
    g.items.some((it) => it.catalog_id === id) ||
    (g.modes ?? []).some((m) => m.best.some((it) => it.catalog_id === id)));
  if (!had) return data;
  return {
    ...data,
    groups: data.groups
      .map((g) => {
        if (g.modes) {
          const modes = g.modes
            .map((m) => {
              const best = m.best.filter((it) => it.catalog_id !== id);
              return { ...m, best, candidate_count: m.candidate_count - (m.best.length - best.length) };
            })
            .filter((m) => m.best.length > 0);
          return { ...g, modes, count: modes.length };
        }
        const items = g.items.filter((it) => it.catalog_id !== id);
        return { ...g, items, count: g.count - (g.items.length - items.length) };
      })
      .filter((g) => g.items.length > 0 || (g.modes?.length ?? 0) > 0),
    total: Math.max(0, data.total - 1),
    set_aside: (data.set_aside ?? 0) + (decision === "later" ? 1 : 0),
  };
}

export function NewForYou({ onOpen }: { onOpen: (id: AbilityId) => void }) {
  const q = useQuery({ queryKey: FOR_YOU_KEY, queryFn: () => modelsApi.forYou() });
  if (q.isLoading) {
    return (
      <section className="space-y-3" aria-label="New for you" aria-busy="true">
        <SectionLabel>New for you</SectionLabel>
        <div className="h-32 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" />
      </section>
    );
  }
  // An install without the D5a API: the Modules view works as before.
  if (q.isError) return null;
  const groups = groupsInOrder(q.data);
  const setAside = q.data?.set_aside ?? 0;
  return (
    <section className="space-y-4" aria-label="New for you">
      <SectionLabel>New for you</SectionLabel>
      {groups.length === 0 ? (
        <p className="text-sm text-fg-muted">
          Nothing new for you right now. okuro looks every day and shows here what would run on
          this machine and add something you do not have yet.
        </p>
      ) : (
        groups.map((g) => <ForYouGroup key={g.trigger} group={g} onOpen={onOpen} />)
      )}
      {setAside > 0 && <SetAside count={setAside} onOpen={onOpen} />}
      <BeingPrepared />
    </section>
  );
}

/** "Show N set aside for later" — the count is the server's; opening it asks
 *  the server for the rows (include=later). */
function SetAside({ count, onOpen }: { count: number; onOpen: (id: AbilityId) => void }) {
  const [open, setOpen] = useState(false);
  const q = useQuery({
    queryKey: SET_ASIDE_KEY,
    queryFn: () => modelsApi.forYou(100, true),
    enabled: open,
  });
  const items = q.data?.set_aside_items ?? [];
  return (
    <div className="space-y-2">
      <button
        type="button"
        className="text-xs text-fg-muted underline-offset-2 hover:text-fg hover:underline"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        {open ? "Hide" : "Show"} {count} set aside for later
      </button>
      {open &&
        (q.isLoading ? (
          <div className="h-16 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" aria-busy="true" />
        ) : (
          <ul className="grid grid-cols-1 gap-3 sm:grid-cols-2" aria-label="Set aside for later">
            {items.map((it) => (
              <ForYouCard key={it.catalog_id} it={it} onOpen={onOpen} />
            ))}
          </ul>
        ))}
    </div>
  );
}

function ForYouGroup({ group, onOpen }: { group: Group; onOpen: (id: AbilityId) => void }) {
  const [all, setAll] = useState(false);
  const modes = group.modes ?? [];
  const total = modes.length || group.items.length;
  const more = total - FIRST;
  const headId = `for-you-${group.trigger}`;
  return (
    <div className="space-y-2" role="group" aria-labelledby={headId}>
      <h3 id={headId} className="text-sm font-semibold text-fg">
        {group.title} <span className="font-normal text-fg-subtle">· {group.count}</span>
      </h3>
      <ul className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        {modes.length
          ? (all ? modes : modes.slice(0, FIRST)).map((m) => (
              <NewModeCard key={m.mode} entry={m} onOpen={onOpen} />
            ))
          : (all ? group.items : group.items.slice(0, FIRST)).map((it) => (
              <ForYouCard key={it.catalog_id} it={it} onOpen={onOpen} />
            ))}
      </ul>
      {more > 0 && (
        <Button variant="ghost" size="sm" aria-expanded={all} onClick={() => setAll((v) => !v)}>
          {all ? "Show fewer" : `Show ${more} more`}
        </Button>
      )}
    </div>
  );
}

/** ONE card per new mode: the mode, why, and its best candidates in the
 *  server's order (the same order the notices use). */
export function NewModeCard({ entry, onOpen }: { entry: NewModeEntry; onOpen: (id: AbilityId) => void }) {
  const titleId = `for-you-card-mode-${entry.mode}`;
  const rest = entry.candidate_count - entry.best.length;
  return (
    <li
      aria-labelledby={titleId}
      className="min-w-0 space-y-3 rounded-md border border-border-subtle bg-surface-elevated p-4"
    >
      <div className="space-y-1">
        <p id={titleId} className="text-base font-semibold text-fg">{entry.headline}</p>
        {entry.reasons.slice(0, 2).map((r) => (
          <p key={r} className="text-sm text-fg-muted">{r}</p>
        ))}
        <p className="text-xs text-fg-subtle">{entry.summary}</p>
      </div>
      <ol className="space-y-2" aria-label={`Ways to get ${entry.label}`}>
        {entry.best.map((it, i) => (
          <CandidateRow key={it.catalog_id} it={it} rank={i} mode={entry.mode} onOpen={onOpen} />
        ))}
      </ol>
      {rest > 0 && (
        <p className="text-xs text-fg-subtle">
          {rest} more could do this — these are the best {entry.best.length}.
        </p>
      )}
    </li>
  );
}

const RANK = ["Best choice", "Second choice", "Third choice"];

/** One candidate inside a new-mode card: no model name on its face (the name
 *  is in its Details), its licence, size and its own actions; its Try asks
 *  for THIS card's mode. */
function CandidateRow({ it, rank, mode, onOpen }: {
  it: ForYouItem; rank: number; mode: string; onOpen: (id: AbilityId) => void;
}) {
  const d = useDecision(it, mode);
  const size = sizeLine(it);
  return (
    <li
      aria-label={RANK[rank] ?? `Choice ${rank + 1}`}
      className="min-w-0 space-y-2 rounded-md border border-border-subtle bg-surface-subtle p-3"
    >
      <p className="text-sm font-medium text-fg">{RANK[rank] ?? `Choice ${rank + 1}`}</p>
      <div className="space-y-1">
        <LicenceSummary lic={it.licence} />
        {size && <p className="text-xs text-fg-subtle">{size}</p>}
      </div>
      <Actions it={it} d={d} onOpen={onOpen} />
      <ItemDetails it={it} />
    </li>
  );
}

type Decision = ReturnType<typeof useDecision>;

/** The three answers on one row, optimistic with rollback. Try opens the
 *  licence confirm first (every time); a 409 opens it too. `mode`: a Try
 *  from a new-mode card asks for that mode. */
function useDecision(it: ForYouItem, mode?: string) {
  const qc = useQueryClient();
  const [licence, setLicence] = useState<LicenceView | null>(null);
  const confirmRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (licence) confirmRef.current?.focus();
  }, [licence]);

  const decide = useMutation({
    mutationFn: ({ decision, accept, allowGb }: {
      decision: DiscoveryDecision; accept?: boolean; allowGb?: number | null;
    }) => {
      const call = (headers?: StartHeaders) =>
        modelsApi.decideDiscovery(it.catalog_id, decision, !!accept,
                                  decision === "try" ? mode : undefined, headers,
                                  decision === "try" ? allowGb : undefined);
      // An unconfirmed Try answers 409 — a question, not a start.
      if (decision !== "try" || !accept) return call();
      // "Starting task…" at the click; the consumer's task_started (start id
      // = this request's id) turns the same toast into "Task started".
      return startTask(`Onboard ${it.display_name ?? it.name}`, call, {
        link: (r) => ({
          taskId: r.request?.task_id,
          startIds: [r.request?.id],
          alreadyRunning: !!r.request && r.request.status !== "queued",
        }),
        isNotAStart: (e) => needsLicence(e) !== null,
      });
    },
    onMutate: async ({ decision, accept }) => {
      await qc.cancelQueries({ queryKey: FOR_YOU_KEY });
      const before = qc.getQueryData<ForYouResponse>(FOR_YOU_KEY);
      // An unconfirmed Try answers 409: no "Queued" flash before the confirm.
      if (decision === "try" && !accept) return { before };
      qc.setQueryData<ForYouResponse | undefined>(FOR_YOU_KEY, (d) => applyDecision(d, it.catalog_id, decision));
      return { before };
    },
    onError: (e, { decision }, ctx) => {
      qc.setQueryData(FOR_YOU_KEY, ctx?.before);
      const gate = needsLicence(e);
      if (gate) {
        setLicence(gate);
        return;
      }
      // A failed Try already turned its "Starting task…" toast into the error.
      if (decision === "try") return;
      toastError("Nothing changed", e);
    },
    onSuccess: (_r, { decision }) => {
      setLicence(null);
      if (decision === "try") void qc.invalidateQueries({ queryKey: REQUESTS_KEY });
    },
    // The server's list is the truth: refetch it (and the set-aside list).
    onSettled: () => void qc.invalidateQueries({ queryKey: FOR_YOU_KEY }),
  });
  return { decide, licence, setLicence, confirmRef };
}

function Actions({ it, d, onOpen }: { it: ForYouItem; d: Decision; onOpen: (id: AbilityId) => void }) {
  const { decide, licence, setLicence } = d;
  const decided = it.last_decision?.decision;
  const ab = abilityOf(it);
  const t3 = it.primary_trigger === "T3" && ab;
  if (decided === "try") {
    return <p role="status" className="text-sm text-fg">Queued — okuro will prepare it</p>;
  }
  if (licence) {
    return <LicenceConfirm lic={licence} d={d} sizeGb={it.budget?.download_gb ?? null} />;
  }
  return (
    <div className="flex flex-wrap gap-2">
      <Button size="sm" disabled={decide.isPending} onClick={() => setLicence(it.licence)}>
        Try
      </Button>
      {decided !== "later" && (
        <Button size="sm" variant="outline" disabled={decide.isPending}
          onClick={() => decide.mutate({ decision: "later" })}>
          Not now
        </Button>
      )}
      <Button size="sm" variant="ghost" disabled={decide.isPending}
        onClick={() => decide.mutate({ decision: "dismiss" })}>
        Not for me
      </Button>
      {t3 && (
        <Button size="sm" variant="ghost" onClick={() => onOpen(ab as AbilityId)}>
          Compare with {ABILITY_NAME[ab]}
        </Button>
      )}
    </div>
  );
}

/** The confirm EVERY Try passes (owner decision 776c7b47): each licence with
 *  its tag, okuro's reading and the link to the original text, the
 *  disclaimer, and "I have checked the licence myself". */
function LicenceConfirm({ lic, d, sizeGb }: {
  lic: LicenceView; d: Decision; sizeGb: number | null;
}) {
  const { decide, setLicence, confirmRef } = d;
  return (
    <LicenceConfirmPanel
      lic={lic}
      pending={decide.isPending}
      focusRef={confirmRef}
      sizeGb={sizeGb}
      onConfirm={(allowGb) => decide.mutate({ decision: "try", accept: true, allowGb })}
      onCancel={() => setLicence(null)}
    />
  );
}

/** The confirm panel itself — shared by "New for you" and the discovery
 *  page (components/produce/try-questions). Next to the licence tick, the
 *  owner's advance permission (owner decisions P1 = A, P2 = A): "Download
 *  allowed up to N GB without asking", off by default, N prefilled with
 *  the model's size rounded up. `onConfirm(gb)`: the GB allowed, or null.
 *  `askPermission={false}`: the licence only — the discovery page's Try asks
 *  the permission as its own question after the quality (try-questions). */
export function LicenceConfirmPanel({ lic, pending, focusRef, sizeGb, onConfirm, onCancel,
                                     askPermission = true }: {
  lic: LicenceView;
  pending: boolean;
  focusRef?: Ref<HTMLDivElement>;
  /** The model's download size (GB) — the permission's starting value. */
  sizeGb?: number | null;
  onConfirm: (allowGb: number | null) => void;
  onCancel: () => void;
  askPermission?: boolean;
}) {
  const notHere = lic.state === "not_here";
  const entries = licencesOf(lic);
  const noLink = entries.every((e) => e.links.length === 0);
  const [allow, setAllow] = useState(false);
  const [gbText, setGbText] = useState(sizeGb ? String(Math.ceil(sizeGb)) : "");
  // CO-PRESENCE: the confirm every Try passes — a step of okuro's guide.
  const { ref: coConfirmRef } = useCopresenceTarget("ui:produce.try-licence", "I have checked the licence myself");
  const gb = Number(gbText);
  const gbOk = gbText.trim() !== "" && Number.isFinite(gb) && gb > 0;
  return (
    <div
      ref={focusRef}
      tabIndex={-1}
      role="group"
      aria-label="Licence"
      className="space-y-2 rounded-md border border-warning bg-surface-subtle p-3 focus:outline-none focus-visible:ring-1 focus-visible:ring-border"
    >
      <p className="text-sm font-medium text-fg">Check the licence yourself first</p>
      {lic.derivative && (
        <p className="text-sm text-fg-muted">It builds on another model — both licences apply, the stricter one first.</p>
      )}
      <LicenceSummary lic={lic} withReason />
      <p className="text-sm text-fg-muted">
        {notHere
          ? "okuro reads this licence as not covering your country."
          : `${lic.reason ? "" : "okuro could not read its terms. "}${noLink ? "okuro has no link to the licence text — find it at the source. " : ""}Try it only after you have read the licence.`}
      </p>
      {!notHere && askPermission && (
        <div className="space-y-1 rounded-md border border-border-subtle p-2">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-fg">
            <input
              id={`allow-${lic.confirm_label ?? "try"}`}
              type="checkbox"
              checked={allow}
              onChange={(e) => setAllow(e.target.checked)}
              aria-label={`Download allowed up to ${gbOk ? gbText : "N"} GB without asking`}
              className="size-4 accent-current"
            />
            <span>Download allowed up to</span>
            <input
              type="number"
              min={1}
              step={1}
              inputMode="numeric"
              value={gbText}
              onChange={(e) => setGbText(e.target.value)}
              aria-label="Allowed download in GB"
              className="w-16 rounded border border-border bg-transparent px-1.5 py-0.5 text-fg"
            />
            <span>GB</span>
            <span>without asking</span>
          </div>
          <p className="text-xs text-fg-muted">
            Covers the download and the draft Module okuro makes for it. Going live always asks you after the test.
          </p>
          {!sizeGb && (
            <p className="text-xs text-fg-muted">
              okuro does not know its size yet — a download of unknown size always asks you.
            </p>
          )}
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        <Button ref={coConfirmRef} size="sm" disabled={pending || notHere || (allow && !gbOk)}
          onClick={() => onConfirm(allow && gbOk ? gb : null)}>
          {pending ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
          {lic.confirm_label ?? CONFIRM_LABEL}
        </Button>
        <Button size="sm" variant="outline" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

/** The expert fold: the only place a model name, source or evidence shows. */
function ItemDetails({ it }: { it: ForYouItem }) {
  return (
    <details className="rounded-md border border-border-subtle bg-surface-subtle p-3">
      <summary className="cursor-pointer text-sm text-fg">
        Details <span className="text-fg-subtle">(for experts)</span>
      </summary>
      <dl className="mt-3 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs">
        <dt className="text-fg-subtle">Model</dt>
        <dd className="break-words text-fg">{it.display_name ?? it.name}</dd>
        {it.source_url && (
          <>
            <dt className="text-fg-subtle">Source</dt>
            <dd className="min-w-0">
              <a href={it.source_url} target="_blank" rel="noreferrer"
                className="break-all text-accent underline-offset-2 hover:underline">
                {it.source_url}
              </a>
            </dd>
          </>
        )}
        {it.modes.length > 0 && (
          <>
            <dt className="text-fg-subtle">Makes</dt>
            <dd className="text-fg-muted">{it.modes.map((m) => m.label).join(" · ")}</dd>
          </>
        )}
        {licencesOf(it.licence).map((e) => (
          <div key={e.role} className="contents">
            <dt className="text-fg-subtle">{e.role === "base" ? "Base licence" : "Licence"}</dt>
            <dd className="text-fg-muted">
              {[e.tag, e.reading || "no reading"].join(" · ")}
              {e.links.map((ln) => (
                <a key={ln.url} href={ln.url} target="_blank" rel="noreferrer"
                  className="ml-2 break-all text-accent underline-offset-2 hover:underline">
                  {ln.label}
                </a>
              ))}
            </dd>
          </div>
        ))}
        <dt className="text-fg-subtle">Goes to</dt>
        <dd className="text-fg-muted">{it.target.label}</dd>
        {it.chains.length > 0 && (
          <>
            <dt className="text-fg-subtle">Combinations</dt>
            <dd className="text-fg-muted">
              {it.chains.map((c) => `${c.label}${c.new ? " (new)" : ""}`).join(" · ")}
            </dd>
          </>
        )}
        {(it.fit.placement || it.fit.gpu) && (
          <>
            <dt className="text-fg-subtle">Fits</dt>
            <dd className="text-fg-muted">
              {[it.fit.runs_via === "smaller version" ? `smaller version${it.fit.quant?.quant ? ` (${it.fit.quant.quant})` : ""}` : null,
                it.fit.placement, it.fit.gpu, it.fit.est_vram_gb ? `${it.fit.est_vram_gb} GB` : null]
                .filter(Boolean).join(" · ")}
            </dd>
          </>
        )}
        {it.details.length > 0 && (
          <>
            <dt className="text-fg-subtle">Evidence</dt>
            <dd className="text-fg-muted">
              <ul className="space-y-0.5">
                {it.details.map((r) => <li key={r}>{r}</li>)}
              </ul>
            </dd>
          </>
        )}
        <dt className="text-fg-subtle">Size basis</dt>
        <dd className="text-fg-muted">{it.budget.basis}</dd>
      </dl>
    </details>
  );
}

export function ForYouCard({ it, onOpen }: { it: ForYouItem; onOpen: (id: AbilityId) => void }) {
  const d = useDecision(it);
  const size = sizeLine(it);
  const titleId = `for-you-card-${it.catalog_id}`;
  return (
    <li
      aria-labelledby={titleId}
      className="min-w-0 space-y-3 rounded-md border border-border-subtle bg-surface-elevated p-4"
    >
      <div className="space-y-1">
        <p id={titleId} className="text-base font-semibold text-fg">{it.headline}</p>
        {it.reasons.slice(0, 2).map((r) => (
          <p key={r} className="text-sm text-fg-muted">{r}</p>
        ))}
      </div>
      <div className="space-y-1">
        <LicenceSummary lic={it.licence} />
        {size && <p className="text-xs text-fg-subtle">{size}</p>}
      </div>
      <Actions it={it} d={d} onOpen={onOpen} />
      <ItemDetails it={it} />
    </li>
  );
}

function requestTitle(r: OnboardingRequest): string {
  const label = r.target_label ?? "";
  if (r.target_kind === "new") return `New: ${label.replace(/^new Module suggestion:?\s*/i, "") || "a new kind of result"}`;
  return label ? label.charAt(0).toUpperCase() + label.slice(1) : "Something new";
}

const REQUEST_STATUS: Record<string, string> = {
  queued: "Waiting to be prepared",
  running: "Being prepared",
  researching: "Being researched",
  testing: "Being tested",
  waiting: "Waiting for your decision",
  done: "Ready",
  failed: "Could not be prepared",
  cancelled: "Cancelled",
};

/** "Being prepared" — the requests a Try created (package D6 works them). */
export function BeingPrepared() {
  const q = useQuery({ queryKey: REQUESTS_KEY, queryFn: () => modelsApi.onboardingRequests() });
  // CO-PRESENCE: "where are my model onboarding requests?" (okuro's manual,
  // web/ui_manual.json). Absent while nothing is open — okuro then lands on
  // the page's title instead (copresence.ts REACH).
  const { ref: coRef } = useCopresenceTarget("ui:produce.being-prepared", "Being prepared");
  const open = (q.data?.requests ?? []).filter((r) => !["done", "cancelled"].includes(r.status));
  if (!open.length) return null;
  return (
    // data-dock-element: dims while the Abilities Dock is at a model (component.dock)
    <div ref={coRef} className="space-y-2" role="group" aria-labelledby="for-you-prepared" data-dock-element="">
      <h3 id="for-you-prepared" className="text-sm font-semibold text-fg">Being prepared</h3>
      <ul className="space-y-2">
        {open.map((r) => {
          const gb = r.budget?.download_gb;
          const min = r.budget?.est_download_minutes;
          return (
            <li key={r.id}
              className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-md border border-border-subtle bg-surface-subtle px-3 py-2">
              <p className="min-w-0 flex-1 text-sm text-fg">{requestTitle(r)}</p>
              <p className="text-xs text-fg-muted">
                {[REQUEST_STATUS[r.status] ?? r.status,
                  gb ? `${gb < 10 ? gb.toFixed(1) : Math.round(gb)} GB` : null,
                  min ? `about ${minutesText(min)} to download` : null]
                  .filter(Boolean).join(" · ")}
              </p>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
