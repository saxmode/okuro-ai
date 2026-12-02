// SPDX-License-Identifier: Apache-2.0
/**
 * SYSTEM · DESIGN · RULES — the owner's design rulebook, edited where he edits
 * his kits (decision A, 2026-11-20).
 *
 * PAGE PLAN (the BUILD protocol of okuro-ui-designer, written first):
 *   question   which design rules does okuro follow, and how do I change one?
 *   template   collection, with side nav (kinds) and inspector (one rule)
 *   sections   KITS · RULES (`sections.ts`), SectionSwitch in the band
 *   band       sections only — nothing else needs a control
 *   regions    lead · coverage · body (rule rows) · side nav · inspector · history
 *   roles      lead = type-body fg-muted · group head = type-label fg-muted ·
 *              row title = type-lead · row second line / meta = type-small
 *              fg-muted · field label = type-label · inspector title =
 *              type-lead · history heading = type-subtitle
 *   states     loading skeleton · error with what still works · empty kind
 *
 * ONE SOURCE: everything shown here is GET /api/design-engine/rulebook; a save
 * is PUT with a REQUIRED reason, a revert is DELETE. The server re-checks the
 * whole book, so a refusal (a binding to a missing role) is shown as the
 * server's own sentence.
 */
import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { LoadingSkeleton } from "@/components/ui/loading-skeleton";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import {
  KIND_LABEL,
  RULE_GROUPS,
  rulebookApi,
  ruleName,
  summarise,
  type Rule,
  type RuleKind,
  type RuleValue,
} from "@/lib/rulebook-api";
import { useSectionTitle } from "@/shell/components/PageTitle";
import { SectionSwitch } from "@/shell/components/SectionSwitch";
import { useCopresenceTarget } from "@/shell/chat/copresence";

const APP_ROLES = ["display", "title", "subtitle", "lead", "body", "small", "label"];
const INKS = ["fg", "fg-muted"];
const LONG = new Set(["use", "note", "when", "never", "tune", "text", "question", "where"]);
const LOCKED = new Set(["element", "name"]);

export function DesignRulebookPage({
  view = 0,
  onSelectView,
}: {
  view?: number;
  onSelectView?: (i: number) => void;
}) {
  const header = useMemo(
    () => ({
      actions: (
        <SectionSwitch topic="system" leaf="design" view={view} onSelectView={onSelectView} ariaLabel="Design" />
      ),
    }),
    [view, onSelectView],
  );
  useSectionTitle(header);

  const [params, setParams] = useSearchParams();
  const kind = (params.get("kind") as RuleKind | null) ?? "binding";
  const selectedId = params.get("rule");
  const setParam = (key: string, value: string | null) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    if (key === "kind") next.delete("rule");
    setParams(next, { replace: true });
  };

  // CO-PRESENCE: what okuro can point at on this page (ui_manual.json).
  const { ref: coKindsRef } = useCopresenceTarget("ui:design-rulebook.kind", "Rule kinds");
  const { ref: coRulesRef } = useCopresenceTarget("ui:design-rulebook.rule", "A rule");
  const { ref: coRetryRef } = useCopresenceTarget("ui:design-rulebook.retry", "Retry");

  const q = useQuery({ queryKey: ["design-rulebook"], queryFn: rulebookApi.list });
  const rules = q.data?.rules ?? [];
  const counts = useMemo(() => {
    const c: Partial<Record<RuleKind, number>> = {};
    for (const r of rules) c[r.kind] = (c[r.kind] ?? 0) + 1;
    return c;
  }, [rules]);
  const shown = rules.filter((r) => r.kind === kind);
  const selected = rules.find((r) => r.id === selectedId) ?? null;
  const edited = rules.filter((r) => r.overridden).length;

  if (q.isLoading) return <LoadingSkeleton lines={8} />;
  if (q.isError) {
    return (
      <EmptyState
        title="The rulebook could not be read"
        description="The design engine did not answer. Kits and pages keep rendering with the rules they already have."
        action={<Button ref={coRetryRef} variant="secondary" onClick={() => q.refetch()}>Retry</Button>}
      />
    );
  }

  return (
    <div className="@container flex flex-col gap-6 pb-12">
      <p className="type-body text-fg-muted max-w-[var(--prose-max)]">
        The rules every okuro page, role and agent follows. Change one here: it reaches every reader at once, and
        the reason you give stays in the history.
      </p>
      <p className="type-small text-fg-muted" data-testid="rulebook-coverage">
        {rules.length} rules · {edited} changed by you · the rest read okuro&apos;s shipped default
      </p>

      <div className="grid gap-8 @[90rem]:grid-cols-[30rem_minmax(0,1fr)] @[137.5rem]:grid-cols-[30rem_minmax(0,1fr)_45rem]">
        <nav ref={coKindsRef} aria-label="Rule kinds" className="flex flex-col gap-4">
          {RULE_GROUPS.map((g) => (
            <div key={g.label} className="flex flex-col gap-1">
              <span className="type-label text-fg-muted">{g.label}</span>
              {g.kinds.map((k) => (
                <button
                  key={k}
                  type="button"
                  aria-current={k === kind ? "true" : undefined}
                  data-okuro-member="ui:design-rulebook.kind"
                  data-okuro-value={KIND_LABEL[k]}
                  onClick={() => setParam("kind", k)}
                  className="type-body flex items-baseline justify-between gap-3 border-l-2 border-transparent py-1 pl-3 text-left text-fg-muted hover:text-fg aria-[current=true]:border-accent aria-[current=true]:text-fg"
                >
                  <span>{KIND_LABEL[k]}</span>
                  <span className="type-small text-fg-muted tabular-nums">{counts[k] ?? 0}</span>
                </button>
              ))}
            </div>
          ))}
        </nav>

        <section aria-label={KIND_LABEL[kind]} className="flex min-w-0 flex-col">
          {shown.length === 0 ? (
            <EmptyState bare title={`No ${KIND_LABEL[kind].toLowerCase()}`} description="Every rule of this kind is retired." />
          ) : (
            <ul ref={coRulesRef} className="flex flex-col">
              {shown.map((r) => (
                <li key={r.id}>
                  <button
                    type="button"
                    onClick={() => setParam("rule", r.id)}
                    aria-current={r.id === selectedId ? "true" : undefined}
                    data-okuro-member="ui:design-rulebook.rule"
                    data-okuro-value={ruleName(r)}
                    className="flex w-full items-center gap-4 border-b border-border-subtle px-2 py-3 text-left hover:bg-fg/5 aria-[current=true]:bg-fg/5"
                  >
                    <span className="flex min-w-0 flex-1 flex-col">
                      <span className="type-lead truncate">{ruleName(r)}</span>
                      <span className="type-small truncate text-fg-muted">{summarise(r)}</span>
                    </span>
                    {r.overridden ? <Badge variant="outline">edited</Badge> : null}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>

        {selected ? (
          <RuleInspector key={selected.id} rule={selected} roles={rules.filter((r) => r.kind === "role")} onClose={() => setParam("rule", null)} />
        ) : (
          <p className="type-small text-fg-muted @[90rem]:col-start-2 @[137.5rem]:col-start-3">
            Pick a rule to see why it is what it is, and to change it.
          </p>
        )}
      </div>

      <History changes={q.data?.history ?? []} />
    </div>
  );
}

function RuleInspector({ rule, roles, onClose }: { rule: Rule; roles: Rule[]; onClose: () => void }) {
  const qc = useQueryClient();
  const { ref: coCloseRef } = useCopresenceTarget("ui:design-rulebook.close", "Close");
  const { ref: coReasonRef } = useCopresenceTarget("ui:design-rulebook.reason", "Why (required)");
  const { ref: coSaveRef } = useCopresenceTarget("ui:design-rulebook.save", "Save");
  const { ref: coRevertRef } = useCopresenceTarget("ui:design-rulebook.revert", "Back to okuro's default");
  const { ref: coRetireRef } = useCopresenceTarget("ui:design-rulebook.retire", "Retire");
  const [draft, setDraft] = useState<RuleValue>(rule.value);
  const [reason, setReason] = useState("");
  const [armed, setArmed] = useState(false);
  const roleNames = roles.map((r) => r.id.split(".")[1] ?? r.id);
  const done = () => {
    setReason("");
    setArmed(false);
    void qc.invalidateQueries({ queryKey: ["design-rulebook"] });
  };
  const save = useMutation({ mutationFn: (v: RuleValue) => rulebookApi.set(rule.id, v, reason), onSuccess: done });
  const revert = useMutation({ mutationFn: () => rulebookApi.revert(rule.id, reason), onSuccess: done });
  const error = (save.error ?? revert.error) as Error | null;
  const noReason = reason.trim() === "";

  return (
    <aside aria-label={`Rule ${ruleName(rule)}`} className="flex flex-col gap-4 border-l border-border-subtle pl-6 @[90rem]:col-start-2 @[137.5rem]:col-start-3">
      <div className="flex items-baseline gap-3">
        <h2 className="type-lead flex-1">{ruleName(rule)}</h2>
        <Button ref={coCloseRef} variant="ghost" size="sm" onClick={onClose}>Close</Button>
      </div>
      <p className="type-small text-fg-muted">
        {rule.id} · {rule.overridden ? `changed by ${rule.ruled_by ?? "you"}${rule.ruled_at ? ` on ${rule.ruled_at.slice(0, 10)}` : ""}` : "okuro's shipped default"}
        {rule.reason ? ` — ${rule.reason}` : ""}
      </p>

      {/* The fields are generated from the rule's own shape, so their labels are
          data, not copy okuro can name in a manual: okuro points at the rule row
          and at Why / Save instead. */}
      <div>
        <ValueEditor kind={rule.kind} value={draft} onChange={setDraft} roleNames={roleNames} />
      </div>

      <label className="flex flex-col gap-1">
        <span className="type-label">Why (required)</span>
        <Textarea ref={coReasonRef} value={reason} onChange={(e) => setReason(e.target.value)} rows={2} placeholder="What changed your mind?" />
      </label>

      {error ? <p className="type-small text-fg" role="alert">⚠ {error.message}</p> : null}

      <div className="flex flex-wrap gap-2">
        <Button ref={coSaveRef} disabled={noReason || save.isPending} onClick={() => save.mutate(draft)}>Save</Button>
        {rule.overridden ? (
          <Button ref={coRevertRef} variant="secondary" disabled={noReason || revert.isPending} onClick={() => revert.mutate()}>
            Back to okuro&apos;s default
          </Button>
        ) : null}
        <Button
          ref={coRetireRef}
          variant={armed ? "destructive" : "ghost"}
          disabled={noReason || save.isPending}
          onClick={() => (armed ? save.mutate(null) : setArmed(true))}
        >
          {armed ? "Confirm: retire this rule" : "Retire"}
        </Button>
      </div>
    </aside>
  );
}

function ValueEditor({
  kind,
  value,
  onChange,
  roleNames,
}: {
  kind: RuleKind;
  value: RuleValue;
  onChange: (v: RuleValue) => void;
  roleNames: string[];
}) {
  if (value === null) return <p className="type-small text-fg-muted">This rule is retired. Save a value to bring it back.</p>;
  if (typeof value === "number") {
    return (
      <label className="flex flex-col gap-1">
        <span className="type-label">Value</span>
        <Input data-okuro-skip type="number" step="0.05" className="w-field-xs" value={value} onChange={(e) => onChange(Number(e.target.value))} />
      </label>
    );
  }
  const set = (k: string, v: unknown) => onChange({ ...value, [k]: v });
  return (
    <div className="flex flex-col gap-4">
      {Object.entries(value).map(([k, v]) => {
        const label = k.replace(/_/g, " ");
        if (LOCKED.has(k)) {
          return (
            <div key={k} className="flex flex-col gap-1">
              <span className="type-label text-fg-muted">{label}</span>
              <span className="type-body">{String(v)}</span>
            </div>
          );
        }
        const choices =
          k === "app_role" ? APP_ROLES : k === "ink" ? INKS : k === "role" || k === "a" || k === "b" ? roleNames : null;
        if (choices) {
          const NONE = "__inherit__";
          return (
            <label key={k} className="flex flex-col gap-1">
              <span className="type-label">{label}</span>
              <Select value={v == null ? NONE : String(v)} onValueChange={(x) => set(k, x === NONE ? null : x)}>
                <SelectTrigger data-okuro-skip className="w-field-sm">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {kind === "binding" && k === "ink" ? <SelectItem value={NONE}>the role&apos;s own ink</SelectItem> : null}
                  {choices.map((c) => (
                    <SelectItem key={c} value={c}>{c}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </label>
          );
        }
        if (Array.isArray(v)) {
          return (
            <label key={k} className="flex flex-col gap-1">
              <span className="type-label">{label} (one per line)</span>
              <Textarea data-okuro-skip rows={Math.max(3, v.length)} value={v.join("\n")} onChange={(e) => set(k, e.target.value.split("\n").filter((x) => x.trim()))} />
            </label>
          );
        }
        if (typeof v === "boolean") {
          return (
            <label key={k} className="flex items-center gap-2">
              <input data-okuro-skip type="checkbox" checked={v} onChange={(e) => set(k, e.target.checked)} />
              <span className="type-label">{label}</span>
            </label>
          );
        }
        if (typeof v === "number") {
          return (
            <label key={k} className="flex flex-col gap-1">
              <span className="type-label">{label}</span>
              <Input data-okuro-skip type="number" className="w-field-xs" value={v} onChange={(e) => set(k, Number(e.target.value))} />
            </label>
          );
        }
        return (
          <label key={k} className="flex flex-col gap-1">
            <span className="type-label">{label}</span>
            {LONG.has(k) ? (
              <Textarea data-okuro-skip rows={2} value={String(v ?? "")} onChange={(e) => set(k, e.target.value)} />
            ) : (
              <Input data-okuro-skip className="w-field-md" value={String(v ?? "")} onChange={(e) => set(k, e.target.value)} />
            )}
          </label>
        );
      })}
    </div>
  );
}

function History({ changes }: { changes: { at: string; action: string; id: string; reason: string; ruled_by: string }[] }) {
  return (
    <section aria-label="History" className="flex flex-col gap-2">
      <h2 className="type-subtitle">History</h2>
      {changes.length === 0 ? (
        <p className="type-small text-fg-muted">No changes yet — every rule reads okuro&apos;s shipped default.</p>
      ) : (
        <ul className="flex flex-col">
          {changes.map((c, i) => (
            <li key={`${c.at}-${i}`} className="flex flex-wrap items-baseline gap-3 border-b border-border-subtle py-2">
              <span className="type-small text-fg-muted tabular-nums">{c.at.slice(0, 16).replace("T", " ")}</span>
              <span className="type-label text-fg-muted">{c.action}</span>
              <span className="type-body">{c.id}</span>
              <span className="type-small text-fg-muted">— {c.reason} ({c.ruled_by})</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
