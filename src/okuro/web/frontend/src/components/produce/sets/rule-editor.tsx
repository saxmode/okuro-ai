// <!-- AGENT_HEADER
// role: code
// purpose: THE rule editor of one set (okuro-produce plan 98062cf7 §1 "the
//   rule editor is one component in both views"): the rule (every · random —
//   one, or N each its own · N together in one prompt · fixed), a weight per
//   item, and "never X with Y" exclusions against the other sets (owner Q5:
//   on the Prompt, next to the rule). A plain Prompt and a set id in, a
//   changed Prompt out — no view state — so the chip (P4) and the canvas port
//   (P7) open the same editor. Nothing here names a Module, a model or a list.
// index: RuleEditor | ruleChange
// AGENT_HEADER_END -->
import { useId, useState, type ComponentProps } from "react";
import { X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Segmented } from "@/components/ui/segmented";
import type { PromptModel, PromptSetSpec, SetRule } from "@/lib/make-api";
import { addExclusion, changeSet, removeExclusion, setOrder } from "@/lib/prompt-sets";

type Kind = "every" | "random" | "together" | "fixed";

/** The change a rule pick makes, kept inside what the list can give. */
export function ruleChange(set: PromptSetSpec, rule: SetRule, items: readonly string[]): Partial<PromptSetSpec> {
  const size = items.length;
  if (rule === "every") return { rule };
  if (rule === "fixed") {
    return { rule, fixed: set.fixed !== null && items.includes(set.fixed) ? set.fixed : items[0] ?? set.fixed };
  }
  const floor = rule === "together" ? Math.min(2, Math.max(1, size)) : 1;
  return { rule, n: Math.max(floor, Math.min(set.n, Math.max(size, 1))) };
}

const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v));

/** The compact number field the produce screens use (new-for-you.tsx). */
const NUMBER = "w-16 rounded border border-border bg-transparent px-1.5 py-0.5 text-sm text-fg";
const PICK = "max-w-48 rounded border border-border bg-transparent px-1.5 py-0.5 text-sm text-fg";

/** A number field that may be empty while typing: a number is applied as it
 *  is typed; on leaving, the field shows what the Prompt holds. */
function NumberInput({
  value,
  onValue,
  ...rest
}: { value: number; onValue: (v: number) => void } & Omit<ComponentProps<"input">, "value" | "onChange">) {
  const [text, setText] = useState(String(value));
  const [held, setHeld] = useState(value);
  if (held !== value) {
    // the Prompt changed from elsewhere: show it, unless the typed text already says it
    setHeld(value);
    if (Number(text) !== value) setText(String(value));
  }
  return (
    <input
      type="number"
      inputMode="decimal"
      className={NUMBER}
      {...rest}
      value={text}
      onChange={(e) => {
        setText(e.target.value);
        const v = Number(e.target.value);
        if (e.target.value.trim() !== "" && Number.isFinite(v)) onValue(v);
      }}
      onBlur={() => setText(String(value))}
    />
  );
}

export function RuleEditor({
  prompt,
  setId,
  lists,
  onChange,
}: {
  prompt: PromptModel;
  setId: string;
  /** list id -> its items (this set's list and the other sets' lists) */
  lists: Record<string, readonly string[]>;
  onChange: (next: PromptModel) => void;
}) {
  const uid = useId();
  const set = prompt.sets.find((s) => s.id === setId);
  const others = setOrder(prompt).filter((s) => s.id !== setId);
  const [never, setNever] = useState<{ item: string; other: string }>({ item: "", other: "" });
  // the name as typed; a blank name is never applied (a set always has one)
  const [name, setName] = useState(set?.name ?? "");
  if (!set) return null;
  const items = lists[set.list] ?? [];
  const size = items.length;
  const apply = (change: Partial<PromptSetSpec>) => onChange(changeSet(prompt, set.id, change));

  const weight = (it: string) => set.weights[it] ?? 1;
  const setWeight = (it: string, w: number) => {
    const weights = { ...set.weights };
    if (!Number.isFinite(w) || w <= 0 || w === 1) delete weights[it];
    else weights[it] = w;
    apply({ weights });
  };

  const mine = prompt.exclusions.filter((e) => e.set === set.id || e.with_set === set.id)
    .map((e) => (e.set === set.id ? e : { set: e.with_set, item: e.with_item, with_set: e.set, with_item: e.item }));
  const otherName = (id: string) => prompt.sets.find((s) => s.id === id)?.name ?? id;
  const otherOptions = others.flatMap((s) => (lists[s.list] ?? []).map((it) => ({ value: `${s.id}\u0000${it}`, set: s, item: it })));
  const neverItem = never.item || items[0] || "";
  const neverOther = never.other || otherOptions[0]?.value || "";

  return (
    <div className="space-y-4" role="group" aria-label={`Rule of ${set.name}`}>
      <div className="flex flex-wrap items-center gap-2">
        <label htmlFor={`${uid}-name`} className="text-xs text-fg-muted">Name</label>
        <Input
          id={`${uid}-name`}
          className="max-w-56"
          value={name}
          onChange={(e) => {
            setName(e.target.value);
            if (e.target.value.trim()) apply({ name: e.target.value.trim() });
          }}
        />
      </div>

      <div className="space-y-2">
        <Segmented<Kind>
          ariaLabel="Rule"
          value={set.rule}
          onChange={(r) => apply(ruleChange(set, r, items))}
          options={[
            { label: "Every", value: "every" },
            { label: "Random", value: "random", ...(size === 0 ? { disabled: true, reason: "the list is empty" } : {}) },
            { label: "Together", value: "together", ...(size < 2 ? { disabled: true, reason: "needs two items or more" } : {}) },
            { label: "Fixed", value: "fixed", ...(size === 0 ? { disabled: true, reason: "the list is empty" } : {}) },
          ]}
        />
        <p className="text-xs text-fg-muted">
          {set.rule === "every" && `every item of the list — ${size} ${size === 1 ? "prompt" : "prompts"} from this set`}
          {set.rule === "fixed" && "always the one item picked below"}
          {set.rule === "random" && (set.n === 1
            ? "one random item, drawn once per combination of the every-sets"
            : `${set.n} different random items, each its own prompt`)}
          {set.rule === "together" && `${set.n} different random items, together in one prompt`}
        </p>
        {(set.rule === "random" || set.rule === "together") && (
          <div className="flex items-center gap-2">
            <label htmlFor={`${uid}-n`} className="text-xs text-fg-muted">How many</label>
            <NumberInput
              id={`${uid}-n`}
              min={set.rule === "together" ? 2 : 1}
              max={Math.max(size, 1)}
              value={set.n}
              onValue={(v) => apply({
                n: clamp(Math.round(v), set.rule === "together" ? Math.min(2, size) : 1, Math.max(size, 1)),
              })}
            />
            <span className="text-xs text-fg-subtle">of {size}</span>
          </div>
        )}
      </div>

      <div className="space-y-1">
        <p className="text-xs text-fg-muted">
          Items{set.rule === "random" || set.rule === "together" ? " · a weight of 3 is picked three times as often" : ""}
        </p>
        {size === 0 ? (
          <p className="text-sm text-fg-subtle">The list is empty — an empty list runs nothing.</p>
        ) : (
          <ul className="max-h-56 space-y-1 overflow-auto" aria-label={`Items of ${set.name}`}>
            {items.map((it) => (
              <li key={it} className="flex flex-wrap items-center gap-2 text-sm">
                {set.rule === "fixed" ? (
                  <label className="flex min-w-0 flex-1 items-center gap-2">
                    <input
                      type="radio"
                      name={`${uid}-fixed`}
                      checked={set.fixed === it}
                      onChange={() => apply({ fixed: it })}
                      aria-label={`Always ${it}`}
                    />
                    <span className="truncate text-fg">{it}</span>
                  </label>
                ) : (
                  <span className="min-w-0 flex-1 truncate text-fg">{it}</span>
                )}
                {(set.rule === "random" || set.rule === "together") && (
                  <NumberInput
                    min={0.1}
                    step={1}
                    value={weight(it)}
                    aria-label={`Weight of ${it}`}
                    onValue={(v) => setWeight(it, v)}
                  />
                )}
              </li>
            ))}
          </ul>
        )}
      </div>

      {others.length > 0 && size > 0 && (
        <div className="space-y-2">
          <p className="text-xs text-fg-muted">Never together</p>
          {mine.length > 0 && (
            <ul className="space-y-1" aria-label={`Exclusions of ${set.name}`}>
              {mine.map((e) => (
                <li key={`${e.item}\u0000${e.with_set}\u0000${e.with_item}`} className="flex items-center gap-2 text-sm">
                  <span className="min-w-0 flex-1 truncate text-fg">
                    never {e.item} with {e.with_item} <span className="text-fg-subtle">({otherName(e.with_set)})</span>
                  </span>
                  <Button variant="ghost" size="icon-xs" aria-label={`Allow ${e.item} with ${e.with_item}`}
                    onClick={() => onChange(removeExclusion(prompt, e))}>
                    <X aria-hidden="true" />
                  </Button>
                </li>
              ))}
            </ul>
          )}
          {otherOptions.length > 0 && (
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <span className="text-fg-muted">never</span>
              <select
                className={PICK}
                aria-label="Never this item"
                value={neverItem}
                onChange={(e) => setNever((n) => ({ ...n, item: e.target.value }))}
              >
                {items.map((it) => <option key={it} value={it}>{it}</option>)}
              </select>
              <span className="text-fg-muted">with</span>
              <select
                className={PICK}
                aria-label="With this item"
                value={neverOther}
                onChange={(e) => setNever((n) => ({ ...n, other: e.target.value }))}
              >
                {others.map((s) => (
                  <optgroup key={s.id} label={s.name}>
                    {(lists[s.list] ?? []).map((it) => (
                      <option key={it} value={`${s.id}\u0000${it}`}>{it}</option>
                    ))}
                  </optgroup>
                ))}
              </select>
              <Button
                variant="outline"
                size="xs"
                onClick={() => {
                  const [withSet, withItem] = neverOther.split("\u0000");
                  if (!neverItem || !withSet || withItem === undefined) return;
                  onChange(addExclusion(prompt, { set: set.id, item: neverItem, with_set: withSet, with_item: withItem }));
                }}
              >
                Add
              </Button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
