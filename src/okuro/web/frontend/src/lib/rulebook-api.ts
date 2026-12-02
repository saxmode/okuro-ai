// SPDX-License-Identifier: Apache-2.0
/**
 * The owner's DESIGN RULEBOOK (okuro.design_engine.rulebook) — one editable,
 * versioned source for the usage rules every page, role and agent reads:
 * type roles, element binding, templates, collapse widths, thresholds, page
 * rules and component guidance. Each change carries a reason and lands in an
 * append-only history; a rule he never touched reads the shipped default.
 */
import { api } from "@/lib/api";

export type RuleKind =
  | "role"
  | "binding"
  | "pair"
  | "template"
  | "collapse"
  | "threshold"
  | "rule"
  | "component";

export type RuleValue = Record<string, unknown> | number | null;

export interface Rule {
  id: string;
  kind: RuleKind;
  value: RuleValue;
  default: RuleValue;
  overridden: boolean;
  reason: string | null;
  ruled_by: string | null;
  ruled_at: string | null;
}

export interface RuleChange {
  at: string;
  action: "set" | "add" | "retire" | "revert";
  id: string;
  old: RuleValue;
  new: RuleValue;
  reason: string;
  ruled_by: string;
}

const BASE = "/api/design-engine/rulebook";

export const rulebookApi = {
  list: () => api<{ rules: Rule[]; kinds: RuleKind[]; history: RuleChange[] }>(BASE),
  set: (id: string, value: RuleValue, reason: string) =>
    api<Rule>(`${BASE}/${encodeURIComponent(id)}`, {
      method: "PUT",
      body: JSON.stringify({ value, reason, ruled_by: "owner" }),
    }),
  revert: (id: string, reason: string) =>
    api<Rule | { id: string; removed: true }>(
      `${BASE}/${encodeURIComponent(id)}?${new URLSearchParams({ reason, ruled_by: "owner" })}`,
      { method: "DELETE" },
    ),
};

/** The three groups the side nav shows — kinds folded so no level exceeds 7. */
export const RULE_GROUPS: ReadonlyArray<{ label: string; kinds: readonly RuleKind[] }> = [
  { label: "Type", kinds: ["role", "binding", "pair", "threshold"] },
  { label: "Layout", kinds: ["template", "collapse"] },
  { label: "Guidance", kinds: ["rule", "component"] },
];

export const KIND_LABEL: Record<RuleKind, string> = {
  role: "Type roles",
  binding: "Element binding",
  pair: "Touching pairs",
  threshold: "Thresholds",
  template: "Templates",
  collapse: "Collapse widths",
  rule: "Page rules",
  component: "Components",
};

/** One line that says what a rule currently is — for the row's second line. */
export function summarise(rule: Pick<Rule, "kind" | "value">): string {
  const v = rule.value;
  if (v === null) return "retired";
  if (typeof v === "number") return String(v);
  const o = v as Record<string, unknown>;
  switch (rule.kind) {
    case "role":
      return `${o.app_role} · ${o.ink} — ${o.use}`;
    case "binding":
      return `${o.role}${o.ink ? ` · ${o.ink}` : ""}${o.note ? ` — ${o.note}` : ""}`;
    case "pair":
      return `${o.a} ↔ ${o.b} — ${o.where}`;
    case "template":
      return String(o.question);
    case "collapse":
      return `${o.rule} below ${o.below_px}px`;
    case "rule":
      return String(o.text);
    case "component":
      return String(o.when);
    default:
      return JSON.stringify(v);
  }
}

/** A human name for a rule id: 'binding.row-title' -> 'row title'. */
export function ruleName(rule: Pick<Rule, "id" | "kind" | "value">): string {
  const v = rule.value as Record<string, unknown> | null;
  if (rule.kind === "binding" && v && typeof v.element === "string") return v.element;
  if (rule.kind === "component" && v && typeof v.name === "string") return v.name;
  return rule.id.split(".").slice(1).join(".").replace(/[-_]/g, " ");
}
