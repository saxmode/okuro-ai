// SPDX-License-Identifier: Apache-2.0
/** The chat's model rules — D4 default, `/model <name>` matching, and the ONE
 *  mapping from a choice to the words people read — over the chat page's own
 *  option list (`/api/chat/models`). */
import { optionKey, type ChatModelOption } from "@/lib/chat-api";
import type { ModelChoice } from "./panel-state";

/** D4: Sonnet when claude offers it, else the bridge's own default. */
export function pickDefaultModel(
  options: ChatModelOption[],
  stored: ModelChoice | null,
  fallback: ModelChoice,
): ModelChoice {
  const usable = options.filter((o) => o.available && o.provider !== "auto");
  if (stored && usable.some((o) => optionKey(o) === optionKey(stored))) return stored;
  const sonnet = usable.find((o) => o.provider === "claude" && /sonnet/i.test(o.model ?? ""));
  if (sonnet) return { provider: sonnet.provider, model: sonnet.model };
  const first = usable.find((o) => optionKey(o) === optionKey(fallback)) ?? usable[0];
  return first ? { provider: first.provider, model: first.model } : fallback;
}

/** `/model <name>` against the picker's options: exact model, provider,
 *  label, then the words people see ("fast", "thorough claude"). */
export function matchModel(options: ChatModelOption[], name: string): ChatModelOption | undefined {
  const n = name.toLowerCase();
  const usable = options.filter((o) => o.available && o.provider !== "auto");
  const said = flat(n);
  return (
    usable.find((o) => (o.model ?? "").toLowerCase() === n) ??
    usable.find((o) => o.provider.toLowerCase() === n) ??
    usable.find((o) => o.label.toLowerCase().includes(n)) ??
    usable.find((o) => flat(modelWords(o, options).line).includes(said))
  );
}

const flat = (s: string) => s.toLowerCase().replace(/·/g, " ").replace(/\s+/g, " ").trim();

// ── what a choice MEANS, in words ────────────────────────────────────

/** The server's tier → the word for what the choice is for. The ONLY table:
 *  never a model name (haiku, opus) — a new model is data, not code. */
const TIER_WORDS: Record<string, string> = {
  fast: "Fast",
  standard: "Balanced",
  quality: "Thorough",
};

/** Where a local choice answers — okuro's own word for it (the server's
 *  group, SessionHeader, the transcript's "Getting this computer ready"),
 *  used only when no option says it. Never an engine's name (X1). */
export const ON_THIS_COMPUTER = "On this computer";

export interface ModelWords {
  /** What it is for: "Fast", "Balanced", "Thorough", "Auto" — or, when the
   *  server gives no tier, its own words ("Account default") or where it runs. */
  name: string;
  /** Where it answers — the picker's group: "On this computer", "Claude". */
  where: string;
  /** The model, secondary (smaller, or the tooltip): "haiku". Null on this
   *  this computer — the engine is never named outside the folded Details. */
  model: string | null;
  /** One line, for the header, the cost line and notices: "Fast · Claude",
   *  "Thorough · on this computer", "Auto". */
  line: string;
  /** The tooltip: the server's label, or provider · model. */
  title: string;
}

const cap = (s: string) => (s ? s[0]!.toUpperCase() + s.slice(1) : s);

/** A cloud provider's name as people read it — "Claude", "Antigravity",
 *  "Codex" — the chat's `where` word, and the Solve dialog's, so one
 *  provider never has two names. */
export const providerWord = (provider: string): string => cap(provider);

/**
 * ONE MAPPING from a choice to the words a person reads — used everywhere a
 * model is shown (the panel's picker, header menu, cost line, `/model`
 * notices, the slash menu, the chat page's picker), so one choice never has
 * two names. Derived from the server's options: `tier` says what it is for,
 * `provider` where it answers, the label's tail is the model.
 *
 * A choice the options do not list (a running local session holds the
 * engine it resolved to; a cloud session a model no longer offered) still
 * gets words: locally it is just "On this computer"; in the cloud, where and
 * the model.
 */
export function modelWords(m: ModelChoice | null, options: ChatModelOption[]): ModelWords {
  if (!m) return { name: "no model", where: "", model: null, line: "no model", title: "no model" };
  const o = options.find((x) => optionKey(x) === optionKey(m));
  const tierWord = o?.tier ? TIER_WORDS[o.tier] : undefined;

  if (m.provider === "auto") {
    const name = o?.label ?? "Auto";
    return { name, where: o?.group ?? name, model: null, line: name, title: o?.detail ?? name };
  }
  if (m.provider === "local") {
    const where = o?.group ?? ON_THIS_COMPUTER;
    // No tier: the server's own words for the row (they never name an
    // engine, X1); no row at all: just where it runs.
    const name = tierWord ?? o?.label ?? where;
    return {
      name,
      where,
      model: null,
      line: tierWord ? `${tierWord} · ${where[0]!.toLowerCase()}${where.slice(1)}` : name,
      title: o?.detail ?? where,
    };
  }
  const where = providerWord(m.provider);
  if (!o) {
    const model = m.model ?? null;
    return { name: where, where, model, line: model ? `${where} · ${model}` : where, title: `${m.provider} · ${model ?? "default"}` };
  }
  // The label is "<provider> · <model words>" for every cloud row.
  const tail = o.label.startsWith(`${o.provider} · `) ? o.label.slice(o.provider.length + 3) : o.model;
  if (tierWord) return { name: tierWord, where, model: tail ?? null, line: `${tierWord} · ${where}`, title: o.label };
  const name = cap(tail ?? where);
  return { name, where, model: null, line: name === where ? where : `${name} · ${where}`, title: o.label };
}

/** The options as the picker shows them: grouped by where they answer, in
 *  the server's order (Auto, this computer, then each cloud assistant). */
export function groupByWhere(options: ChatModelOption[]): [string, ChatModelOption[]][] {
  const out = new Map<string, ChatModelOption[]>();
  for (const o of options) {
    const where = modelWords(o, options).where;
    out.set(where, [...(out.get(where) ?? []), o]);
  }
  return [...out.entries()];
}
