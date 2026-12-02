// <!-- AGENT_HEADER
// role: code
// purpose: The model shelf in Make (okuro-produce plan 4697741f M4; owner
//   decisions a53b0c2e, 53352c1a, d4d2e134, 1c3348c3). KindChip in the chip row:
//   "kind: <the kind you set | okuro's guess | unsure>" — a press opens
//   KindPicker, the Module's CONFIRMED kinds plus "okuro guesses"; an unsure
//   kind never blocks a make. ModelDrawer ("Models" in the chip row): the
//   Module's whole shelf in one read (modelShelfApi.shelf) — the favourite
//   NUDGE (accept / dismiss are the calls the server hands over; okuro never
//   switches a favourite itself), the kinds with the editor, and one
//   ModelCard per installed model: good at (lines quoted from its research
//   report, each with its section link; "not researched yet" only without a
//   report) and the GoodAtPicker (the report's sentences, one-click keep or
//   edit — model shelf M4a), weaknesses, your ratings and wins per kind,
//   speed with the server's basis words, what your judging says (judged-facts:
//   strengths, weaknesses, arena rank), last results, benched / favourite
//   marks. Actions — the Dock's at the card's head (element mode, owner
//   2026-11-27; the card carries no buttons): use only this one (= the chips'
//   pin), Compare (tick several = the chips that are on; "Make with N models"
//   asks first through the chips' card), Favourite for ▸ the kinds
//   (owner-only: the server's refusal is shown as it says it), Good at ▸
//   (quote or change the report's lines; remove them, with Undo), bench /
//   unbench for this Module. The favourite nudge is an element too: Not now ·
//   Make it the favourite. ModelCard is also the Models page's card
//   (models-tab). Names and labels are the server's.
// index: KindChip | KindPicker | SafetyBadge
//   | ModelDrawer | NudgeBanner | ModelCard | GoodAt | GoodAtPicker | LastResults
// AGENT_HEADER_END -->
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Armchair, Check, Columns2, Crosshair, Eraser, Loader2, Quote, ShieldAlert, ShieldCheck, ShieldX, Star, X,
} from "lucide-react";
import type { DockItem, DockLevel } from "@/components/ui/dock";
import { Button } from "@/components/ui/button";
import { Segmented } from "@/components/ui/segmented";
import { cn } from "@/lib/utils";
import {
  madeApi, modelShelfApi, type GoodAt as GoodAtFacts, type GoodAtLine, type MakeModel, type ModelFacts,
  type ModelSafety, type ModelShelf, type ModuleKinds, type Nudge, type ShelfKind,
} from "@/lib/make-api";
import {
  KIND_UNSURE, candidatesOf, cardMarks, goodAtLines, kindChipText, lineHref, ratingLine, speedLine,
  weaknessLines, winLine,
} from "@/lib/model-shelf";
import { MadeThumb } from "./made-thumb";
import { KindsEditor } from "./kinds-editor";
import { useDockElement, useHeldBack } from "./produce-dock";
import { JudgedFacts } from "./judged-facts";
import { shelfKey, useShelf, useShelfWrite } from "./shelf-hooks";

/** The kind chip: what kind this make is, and who said so. */
export function KindChip({
  chosen,
  guessed,
  asking,
  open,
  onToggle,
}: {
  /** the kind the user set (one of the confirmed kinds) */
  chosen: ShelfKind | null;
  /** okuro's guess from the words: the kind's name; null = unsure */
  guessed: string | null;
  asking: boolean;
  open: boolean;
  onToggle: () => void;
}) {
  const text = kindChipText({ chosen, guessed, asking });
  const title = chosen
    ? "You set this kind. Your favourite for it runs, else okuro's suggestion."
    : guessed
      ? "okuro's guess from your words. Press to set the kind yourself."
      : "okuro has no kind for these words. The make still runs on okuro's suggestion for the Module.";
  return (
    <Button type="button" size="xs" variant={chosen ? "default" : "outline"} aria-expanded={open}
      aria-busy={asking || undefined} title={title} data-slot="kind-chip" onClick={onToggle}>
      {text}
    </Button>
  );
}

/** The kinds a make can take: "okuro guesses" and the Module's confirmed kinds. */
export function KindPicker({
  moduleName,
  kinds,
  loading,
  error,
  value,
  onChange,
  onOpenModels,
}: {
  moduleName: string;
  kinds: ModuleKinds | null;
  loading: boolean;
  error: string | null;
  /** the user's kind id; "" = okuro guesses */
  value: string;
  onChange: (kind: string) => void;
  /** the kinds are edited and confirmed in the model drawer */
  onOpenModels: () => void;
}) {
  const confirmed = !!kinds?.confirmed && kinds.kinds.length > 0;
  return (
    <section className="space-y-2 rounded-md border border-border-subtle bg-surface-subtle p-3" aria-label="Kind">
      {error ? (
        <p className="text-xs text-warning" role="alert">Could not read the kinds of {moduleName} — {error}</p>
      ) : loading ? (
        <p className="text-xs text-fg-subtle">Reading the kinds of {moduleName}…</p>
      ) : confirmed ? (
        <>
          <Segmented variant="ghost" ariaLabel="Kind of this make" value={value}
            onChange={onChange}
            options={[{ label: "okuro guesses", value: "" },
              ...kinds!.kinds.map((k) => ({ label: k.name, value: k.id }))]} />
          <p className="text-xs text-fg-muted">
            {value
              ? "Your favourite for this kind runs, else okuro's suggestion for it."
              : `okuro guesses the kind from your words; when it cannot, the kind is ${KIND_UNSURE} and the make still runs.`}
          </p>
        </>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <p className="min-w-0 text-xs text-fg-muted">
            {moduleName} has no confirmed kinds yet, so every make is kind: {KIND_UNSURE} and still runs.
          </p>
          <Button variant="outline" size="xs" onClick={onOpenModels}>Edit the kinds</Button>
        </div>
      )}
    </section>
  );
}

/** A level's colour and icon — the design-system tones used across the shelf. */
const SAFETY_TONE: Record<ModelSafety["level"], string> = {
  clean: "border-success bg-success/15 text-success",
  flagged: "border-warning bg-warning/15 text-warning",
  quarantined: "border-destructive bg-destructive/15 text-destructive",
};
const SAFETY_ICON = { clean: ShieldCheck, flagged: ShieldAlert, quarantined: ShieldX } as const;
/** The word on the badge — the owner's plain reading of the level. */
const SAFETY_WORD: Record<ModelSafety["level"], string> = {
  clean: "code-safe", flagged: "flagged", quarantined: "quarantined",
};

/** The code-safety badge: okuro's pre-adopt scan of a model's files (clean /
 *  flagged / quarantined), its reasons and the honest caveat on expand.
 *  Nothing is shown for a model not scanned yet (pulled before the scan). The
 *  verdict is HONEST: it names the scanner and that a clean scan is necessary,
 *  not sufficient. */
export function SafetyBadge({ safety }: { safety: ModelSafety | null | undefined }) {
  if (!safety || !SAFETY_TONE[safety.level]) return null;
  const Icon = SAFETY_ICON[safety.level];
  const scanner = safety.scanner ?? "no scanner available";
  return (
    <details className="group min-w-0" data-testid="model-safety" data-safety-level={safety.level}>
      <summary
        className={cn("inline-flex w-fit cursor-pointer list-none items-center gap-1 rounded border px-1.5 py-0.5 text-2xs",
          SAFETY_TONE[safety.level])}
        title="okuro's code-safety scan of this model's files. A clean scan is necessary, not sufficient."
      >
        <Icon className="size-3 shrink-0" aria-hidden="true" />
        <span>{SAFETY_WORD[safety.level]}</span>
      </summary>
      <div className="mt-1 space-y-1 text-2xs text-fg-muted">
        {safety.reasons.length > 0 && (
          <ul className="list-disc space-y-0.5 pl-4">
            {safety.reasons.map((r) => <li key={r} className="break-words">{r}</li>)}
          </ul>
        )}
        {safety.pickle_files.length > 0 && (
          <p className="break-all"><span className="text-fg-subtle">Pickle files: </span>
            {safety.pickle_files.join(", ")}</p>
        )}
        <p className="text-fg-subtle">
          Scanned by {scanner}. A clean scan is necessary, not sufficient — it catches
          known-bad imports, not novel payloads or poisoned weights.
        </p>
      </div>
    </details>
  );
}

/** The model drawer: one Module's shelf. */
export function ModelDrawer({
  module,
  moduleName,
  chips,
  on,
  onPin,
  onTick,
  onMakeMany,
  canMake,
  editKinds,
}: {
  module: string;
  moduleName: string;
  /** the Module's READY models (Make's chips): only these can be picked or ticked */
  chips: readonly MakeModel[];
  /** the chips that are on */
  on: readonly string[];
  /** "Use only this one": this model alone, for this make (the chips' pin) */
  onPin: (id: string) => void;
  /** tick / untick: the chip goes on / off */
  onTick: (id: string) => void;
  /** "Make with N models": the chips' ask-first card */
  onMakeMany: () => void;
  /** the box can make now (words, a Module that runs) */
  canMake: boolean;
  /** open the kinds editor at once (the kind chip's "Edit the kinds") */
  editKinds?: boolean;
}) {
  const q = useShelf(module);
  const [editing, setEditing] = useState(!!editKinds);
  const shelf = q.data;
  const ticked = on.length;
  return (
    <section className="space-y-3 rounded-md border border-border-subtle bg-surface-subtle p-3"
      aria-label={`Models of ${moduleName}`} data-slot="model-drawer">
      {q.isError ? (
        <p className="text-xs text-warning" role="alert">Could not read the models of {moduleName} — {q.error.message}</p>
      ) : !shelf ? (
        <p className="text-xs text-fg-subtle"><Loader2 className="inline size-3 animate-spin" aria-hidden="true" /> Reading the models of {moduleName}…</p>
      ) : (
        <>
          {shelf.nudges.nudges.map((n) => <NudgeBanner key={`${n.kind}:${n.model}`} nudge={n} />)}
          <KindsLine shelf={shelf} editing={editing} onEdit={() => setEditing((v) => !v)} />
          {editing && <KindsEditor module={module} moduleName={moduleName} kinds={shelf.kinds} />}
          {ticked > 1 && (
            <div className="flex flex-wrap items-center gap-2">
              <Button size="sm" onClick={onMakeMany} disabled={!canMake}
                title={canMake ? undefined : "Say what you want to make first"}>
                Make with {ticked} models
              </Button>
              <span className="text-xs text-fg-muted">okuro asks first: the count and the time.</span>
            </div>
          )}
          {shelf.models.length === 0 ? (
            <p className="text-xs text-fg-subtle">No model of {moduleName} is installed here.</p>
          ) : (
            <ul className="grid grid-cols-[repeat(auto-fill,minmax(260px,1fr))] gap-2" aria-label={`Each model of ${moduleName}`}>
              {shelf.models.map((f) => {
                const chip = chips.find((c) => c.id === f.model);
                return (
                  <li key={f.model} className="min-w-0">
                    <ModelCard module={module} moduleName={moduleName} facts={f} kinds={shelf.kinds.kinds}
                      pick={chip ? {
                        on: on.includes(f.model),
                        only: on.length === 1 && on[0] === f.model,
                        onPin: () => onPin(f.model),
                        onTick: () => onTick(f.model),
                      } : undefined} />
                  </li>
                );
              })}
            </ul>
          )}
        </>
      )}
    </section>
  );
}

/** The Module's kinds in one line, and the way to edit them. */
function KindsLine({ shelf, editing, onEdit }: { shelf: ModelShelf; editing: boolean; onEdit: () => void }) {
  const k = shelf.kinds;
  const names = k.kinds.map((x) => x.name).join(", ");
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <span className="min-w-0 text-fg-muted">
        {k.kinds.length === 0
          ? `${shelf.name} has no kinds yet.`
          : `Kinds of ${shelf.name}: ${names} · ${k.confirmed ? "confirmed" : "not confirmed — every make is kind: unsure"}`}
      </span>
      <Button variant="ghost" size="xs" aria-expanded={editing} onClick={onEdit}>
        {editing ? "Close the kinds" : "Edit the kinds"}
      </Button>
    </div>
  );
}

/** okuro suggests a favourite — one click accepts, "Not now" keeps it away
 *  for the rule's days. Both are the server's own calls. */
export function NudgeBanner({ nudge }: { nudge: Nudge }) {
  const w = useShelfWrite();
  // a triage answer is the Dock's line at the suggestion (Q1 A): Not now · Make it the favourite
  const member = "ui:produce.make-actions";
  const el = useDockElement(`nudge:${nudge.kind}:${nudge.model}`, { items: [
    { id: "el:not-now", icon: X, member, disabled: !!w.busy, busy: w.busy === "dismiss", label: "Not now",
      onSelect: () => void w.run("dismiss", () => modelShelfApi.call(nudge.dismiss)) },
    { id: "el:accept", icon: Star, member, primary: true, disabled: !!w.busy, busy: w.busy === "accept",
      label: `Make ${nudge.name} the favourite for ${nudge.kind_name}`,
      onSelect: () => void w.run("accept", () => modelShelfApi.call(nudge.accept)) },
  ] }, { shape: "group", label: "okuro suggests a favourite" });
  return (
    // a region alone; under a Dock surface the element's named group (its props come after)
    <div role="region" aria-label="okuro suggests a favourite" {...el}
      className="space-y-2 rounded-md border border-accent bg-surface-elevated p-3" data-slot="nudge">
      <p className="text-sm text-fg">{nudge.says}</p>
      {w.error && <p className="text-xs text-warning" role="alert">{w.error}</p>}
    </div>
  );
}

/**
 * One installed model of one Module: what okuro knows about it, from records
 * only. `pick` = Make's actions for a READY model (absent on the Models page
 * and for a model that cannot run now).
 */
export function ModelCard({
  module,
  moduleName,
  facts,
  kinds,
  pick,
  showModule = false,
}: {
  module: string;
  moduleName: string;
  facts: ModelFacts;
  /** the Module's kinds (with their favourites) */
  kinds: readonly ShelfKind[];
  pick?: { on: boolean; only: boolean; onPin: () => void; onTick: () => void };
  /** say which Module these facts are of (the Models page) */
  showModule?: boolean;
}) {
  const w = useShelfWrite();
  const marks = cardMarks(facts, kinds);
  const f = facts;
  const weak = weaknessLines(f.weaknesses);
  // GOOD AT's lines: quoted or changed in the picker, removed with Undo (the Dock's Good at ▸)
  const [picking, setPicking] = useState(false);
  const holdBack = useHeldBack();
  const lines = goodAtLines(f.good_at);
  const hasReport = !!f.good_at.report || (f.good_at.found?.length ?? 0) > 0;
  // THE CARD'S FUNCTIONS are the Dock's while its head is picked (Make's Dock, or the Models page's)
  const goodAt: DockItem | null = hasReport ? {
    id: "el:good-at", icon: Quote, label: "Good at — the lines from its research report",
    open: (): DockLevel => ({ kind: "items", items: [
      { id: "good:quote", icon: Quote, label: lines.length ? "Change the lines" : "Quote lines from the report",
        closeOnAnswer: true, onSelect: () => setPicking(true) },
      ...(lines.length ? [{ id: "good:remove", icon: Eraser, label: "Remove the lines", closeOnAnswer: true,
        onSelect: () => holdBack(`good-at:${module}:${f.model}`, `The Good at lines of ${f.name} go when this message goes`, {
          send: () => w.run("remove", () => modelShelfApi.removeGoodAt(module, f.model)),
        }) }] : []),
    ] }),
  } : null;
  const favourite: DockItem | null = kinds.length ? {
    id: "el:favourite", icon: Star, disabled: !!w.busy,
    label: `Favourite of ${f.name} for — ${kinds.filter((k) => k.favourite === f.model).map((k) => k.name).join(", ") || "none"}`,
    open: (): DockLevel => ({ kind: "values", values: kinds.map((k) => ({ id: k.id, label: k.name, selected: k.favourite === f.model })),
      onPick: (id) => {
        const k = kinds.find((x) => x.id === id);
        if (!k) return;
        const fav = k.favourite === f.model;
        void w.run(`fav:${k.id}`, () => (fav
          ? modelShelfApi.clearFavourite(module, k.id)
          : modelShelfApi.setFavourite(module, k.id, f.model)));
      } }),
  } : null;
  const head = useDockElement(`model:${module}:${f.model}`, { items: [
    ...(pick ? [{ id: "el:compare", icon: Columns2, active: pick.on,
      label: pick.on ? `Compare: ${f.name} is on — press to take it off` : `Compare: tick ${f.name} for a make with several models`,
      onSelect: pick.onTick } satisfies DockItem] : []),
    ...(favourite ? [favourite] : []),
    ...(goodAt ? [goodAt] : []),
    { id: "el:bench", icon: Armchair, active: f.benched, disabled: !!w.busy, busy: w.busy === "bench", fold: true,
      label: f.benched
        ? `Unbench — benched for ${moduleName}: okuro does not pick it there; you still can. Press to put it back.`
        : `Bench it for ${moduleName}: okuro stops picking it there; you still can, its files stay.`,
      onSelect: () => void w.run("bench", () => (f.benched
        ? modelShelfApi.unbench(module, f.model)
        : modelShelfApi.bench(module, f.model))) },
    ...(pick ? [{ id: "el:only", icon: Crosshair, primary: true, active: pick.only,
      label: pick.only ? `Used for this make: ${f.name}` : `Use only ${f.name}`, onSelect: pick.onPin } satisfies DockItem] : []),
    // a named group, not a button: the head is a heading and its marks, which a button's name would flatten
  ] }, { shape: "group", label: f.name });
  return (
    <article className="min-w-0 space-y-2 rounded-md border border-border-subtle bg-surface-elevated p-3"
      aria-label={showModule ? `${f.name} in ${moduleName}` : f.name} data-model={f.model}>
      <header {...head} className="min-w-0 space-y-0.5 rounded-sm">
        <h3 className="break-words text-sm font-medium text-fg">
          {f.name}
          {showModule && <span className="font-normal text-fg-muted"> · {moduleName}</span>}
        </h3>
        {marks.length > 0 && (
          <p className="text-xs text-fg-muted">{marks.map((m) => (
            <span key={m} className={cn("mr-1", m === "benched" && "italic")}>· {m}</span>
          ))}</p>
        )}
        <SafetyBadge safety={f.safety} />
      </header>

      <GoodAt module={module} model={f.model} good={f.good_at} picking={picking} onPicked={() => setPicking(false)} />

      {weak.length > 0 && (
        <div className="space-y-0.5">
          <p className="text-xs font-medium text-fg-muted">Weak at</p>
          <ul className="list-disc space-y-0.5 pl-4 text-xs text-fg">
            {weak.map((x) => (
              <li key={x.text} className="break-words">
                {x.text}
                {x.evidence && <span className="block break-all text-fg-subtle">{x.evidence}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}

      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs">
        <dt className="text-fg-muted">Quick</dt>
        <dd className="min-w-0 break-words text-fg">{speedLine(f.speed?.quick)}</dd>
        <dt className="text-fg-muted">Best</dt>
        <dd className="min-w-0 break-words text-fg">{speedLine(f.speed?.best)}</dd>
      </dl>

      {(f.ratings_by_kind.length > 0 || f.wins_by_kind.length > 0) && (
        <div className="space-y-0.5 text-xs">
          <p className="font-medium text-fg-muted">Your ratings</p>
          <ul className="space-y-0.5 text-fg">
            {f.ratings_by_kind.map((r) => <li key={`r-${r.kind ?? ""}`}>{ratingLine(r)}</li>)}
            {f.wins_by_kind.map((x) => <li key={`w-${x.kind ?? ""}`}>{winLine(x)}</li>)}
          </ul>
        </div>
      )}

      <JudgedFacts model={f.model} />

      <LastResults ids={f.last_results} name={f.name} />

      {pick && (pick.only || pick.on) && (
        <p className="type-small flex items-center gap-1 text-fg" data-slot="model-pick">
          <Check className="size-3.5" aria-hidden="true" />
          {pick.only ? "Used for this make" : "On for the compare"}
        </p>
      )}
      {kinds.some((k) => k.favourite === f.model) && (
        <p className="type-small flex items-center gap-1 text-fg" data-slot="model-favourite">
          <Star className="size-3.5" aria-hidden="true" />
          Your favourite for {kinds.filter((k) => k.favourite === f.model).map((k) => k.name).join(", ")}
        </p>
      )}
      {w.error && <p className="text-xs text-warning" role="alert">{w.error}</p>}
    </article>
  );
}

/** "Good at": the lines quoted from the model's research report, each with
 *  its section link — or the server's sentence ("not researched yet"). */
export function GoodAt({ module, model, good, picking = false, onPicked }: {
  module: string; model: string; good: GoodAtFacts;
  /** the picker is open (the card's Dock opened it: Good at ▸ Quote / Change the lines) */
  picking?: boolean;
  onPicked?: () => void;
}) {
  const lines = goodAtLines(good);
  return (
    <div className="space-y-1" data-slot="good-at">
      <p className="text-xs font-medium text-fg-muted">Good at</p>
      {lines.length > 0 ? (
        <ul className="space-y-0.5 text-xs text-fg">
          {lines.map((l) => {
            const href = lineHref(good.href, l.anchor);
            return (
              <li key={l.text} className="break-words">
                {l.text}
                {(l.section || good.title) && (
                  <span className="text-fg-muted"> — {href
                    ? <a href={href} target="_blank" rel="noreferrer" className="underline underline-offset-2 hover:text-fg">
                        {l.section ? `§ ${l.section}` : good.title}
                      </a>
                    : l.section ? `${good.title ? `${good.title}, ` : ""}§ ${l.section}` : good.title}</span>
                )}
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="text-xs text-fg-subtle">{good.says}</p>
      )}
      {picking && <GoodAtPicker module={module} model={model} current={lines} onDone={() => onPicked?.()} />}
    </div>
  );
}

/**
 * The research report's sentences, verbatim, each with its section: tick
 * the ones that say what the model is good at (an edit stays a quote the
 * server checks against the report), then keep them — one click.
 */
export function GoodAtPicker({
  module,
  model,
  current,
  onDone,
}: {
  module: string;
  model: string;
  current: readonly GoodAtLine[];
  onDone: () => void;
}) {
  const q = useQuery({
    queryKey: [...shelfKey, "good-at", module, model],
    queryFn: () => modelShelfApi.goodAtCandidates(module, model),
    retry: false,
  });
  const got = candidatesOf(q.data);
  const [picked, setPicked] = useState<Record<string, string> | null>(null);
  const w = useShelfWrite();
  // the rows: the report's sentences, then a kept line the report's list does
  // not hold as such (kept and ticked — a keep never drops it unseen)
  const rows = [...got.candidates, ...current.filter((l) => !got.candidates.some((c) => c.text === l.text))];
  // what is ticked: text of the row -> the line as it will be kept
  const chosen = picked ?? Object.fromEntries(current.map((l) => [l.text, l.text]));
  const keep = rows.filter((c) => chosen[c.text] !== undefined)
    .map((c) => ({ ...c, text: chosen[c.text]!.trim() || c.text }));
  return (
    <div className="space-y-2 rounded-md border border-border-subtle bg-surface-subtle p-2" role="group"
      aria-label="Lines from the report" data-slot="good-at-picker">
      {q.isError ? (
        <p className="text-xs text-warning" role="alert">Could not read the report — {q.error.message}</p>
      ) : q.isLoading ? (
        <p className="text-xs text-fg-subtle">Reading the report…</p>
      ) : rows.length === 0 ? (
        <p className="text-xs text-fg-subtle">{got.says ?? "The report has no sentence to quote."}</p>
      ) : (
        <>
          {got.title && <p className="text-xs text-fg-muted">From {got.title}</p>}
          {/* a report has many sentences: the list scrolls in its own box */}
          <ul className="max-h-80 space-y-1.5 overflow-y-auto pr-1" aria-label="The report's sentences">
            {rows.map((c) => {
              const on = chosen[c.text] !== undefined;
              return (
                <li key={`${c.anchor ?? ""}:${c.text}`} className="space-y-1">
                  <label className="flex items-start gap-2 text-xs text-fg">
                    <input type="checkbox" checked={on} className="mt-0.5 size-3.5 shrink-0 accent-[var(--color-accent)]"
                      onChange={() => setPicked(() => {
                        const next = { ...chosen };
                        if (on) delete next[c.text];
                        else next[c.text] = c.text;
                        return next;
                      })} />
                    <span className="min-w-0 break-words">
                      {c.text}
                      {c.section && <span className="text-fg-muted"> — § {c.section}</span>}
                    </span>
                  </label>
                  {on && (
                    <input value={chosen[c.text]} aria-label={`Edit: ${c.text}`}
                      onChange={(e) => setPicked({ ...chosen, [c.text]: e.target.value })}
                      className="w-full rounded-md border border-border-subtle bg-surface-elevated px-2 py-1 text-xs text-fg focus:outline-none focus:ring-1 focus:ring-border" />
                  )}
                </li>
              );
            })}
          </ul>
          <p className="text-xs text-fg-subtle">An edited line must still be what the report says; okuro checks it.</p>
        </>
      )}
      <div className="flex flex-wrap gap-2">
        {rows.length > 0 && (
          <Button size="xs" disabled={!!w.busy}
            onClick={() => void w.run("keep", () => modelShelfApi.putGoodAt(module, model, keep)).then((ok) => ok && onDone())}>
            {w.busy === "keep" ? <Loader2 className="animate-spin" aria-hidden="true" /> : <Check aria-hidden="true" />}
            Keep {keep.length} {keep.length === 1 ? "line" : "lines"}
          </Button>
        )}
        <Button variant="ghost" size="xs" onClick={onDone}>Not now</Button>
      </div>
      {w.error && <p className="text-xs text-warning" role="alert">{w.error}</p>}
    </div>
  );
}

/** How many of a model's last results a card shows. */
const THUMBS = 4;

/** The model's last results here, newest first. */
function LastResults({ ids, name }: { ids: readonly string[]; name: string }) {
  if (!ids.length) return <p className="text-xs text-fg-subtle">No result of it in Made yet.</p>;
  return (
    <div className="grid grid-cols-4 gap-1" aria-label={`Last results of ${name}`}>
      {ids.slice(0, THUMBS).map((id) => <Thumb key={id} id={id} />)}
    </div>
  );
}

function Thumb({ id }: { id: string }) {
  const q = useQuery({ queryKey: ["made", "item", id], queryFn: () => madeApi.get(id), retry: false });
  if (!q.data) return <div className="aspect-square rounded-md border border-border-subtle bg-surface-subtle" />;
  return <MadeThumb item={q.data} />;
}
