// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · Models (model shelf M4; owner decision a53b0c2e (1): "a
//   Models overview page of every installed model across Modules"). One read,
//   GET /api/model-shelf/models: every installed model with its facts per
//   Module it serves. ROWS GROUPED BY MODULE (design d7f54219 §7 W11 — 55
//   cards were 30 screens tall at 1366): one line per (model, Module) — its
//   full name with its marks (yours · benched · favourite for · not ready),
//   its Quick and Best time (the basis in the title and the card) — and the
//   drawer's own card (model-shelf ModelCard: good at with
//   its report links, weaknesses, ratings and wins, last results, favourite
//   per kind, bench) ONE STEP AWAY: the row opens it in place. The Module to
//   show is the title bar's one Filter item (`?module=`, ModelsFilter, owner
//   2026-10-15 "Filter on the header bar"); one Module shown also opens its
//   kinds (the kinds editor). No pick or tick here: that is a make's, in Make.
//   A Module that is not ready says the ONE readiness words under its name,
//   with its one fix (./readiness), and a ready one its news (a model tested
//   here since waits for your go); a model's own state is said in the same
//   words as a Module's details (lib/readiness ENGINE_WORDS).
//   THE ARENA IS ITS SECOND VIEW (owner 2026-11-28, batch 1 item 3 B: Produce's
//   seven sections became six): `?arena=1`, switched on Models' band
//   (ArenaSwitch, beside the Filter); on, the blind arena (./arena-tab) stands in
//   place of the shelf — one page, one Dock at a time. The old
//   `?view=arena` redirects here (shell/routes.ts ARENA_IN_MODELS).
// index: ModelsTab | ModelsShelf | ModelsBand | ArenaSwitch | useArenaShown | ModelsFilter |
//   useModelsShown | ModelRow | Times
// AGENT_HEADER_END -->
import { useMemo, useState } from "react";
import { useSearchParams } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronRight } from "lucide-react";
import { BandFilter } from "@/components/ui/band-filter";
import { Button } from "@/components/ui/button";
import { Segmented } from "@/components/ui/segmented";
import { makeApi, modelShelfApi, type ModelFacts, type ShelfKind, type ShelfModels } from "@/lib/make-api";
import { aboutTime } from "@/lib/make-words";
import { cardMarks } from "@/lib/model-shelf";
import type { Readiness } from "@/lib/readiness";
import { cn } from "@/lib/utils";
import { ArenaTab } from "./arena-tab";
import { KindsEditor } from "./kinds-editor";
import { ModelCard } from "./model-shelf";
import { ReadinessNews, ReadinessNote } from "./readiness";
import { shelfKey, useModuleKinds } from "./shelf-hooks";
import { ProduceDock } from "./produce-dock";
import { useCopresenceTarget } from "@/shell/chat/copresence";

type Row = { module: string; moduleName: string; facts: ModelFacts };

/** The /models answer as one row per (model, Module), models in the server's order. */
function rowsOf(data: ShelfModels | undefined): Row[] {
  return (data?.models ?? []).flatMap((m) => m.modules.map(({ module, module_name, ...facts }) => ({
    module, moduleName: module_name, facts: { ...facts, model: m.model, name: m.name } as ModelFacts,
  })));
}

/** The Modules on the page, in the order their first model appears. */
function modulesOf(rows: readonly Row[]): { id: string; name: string }[] {
  const seen = new Map<string, string>();
  for (const r of rows) if (!seen.has(r.module)) seen.set(r.module, r.moduleName);
  return [...seen.entries()].map(([id, name]) => ({ id, name }));
}

function useShelfModels() {
  return useQuery({ queryKey: [...shelfKey, "models"], queryFn: modelShelfApi.models, retry: false });
}

/** The Module the page shows (`?module=`; "" = every Module) and its setter. */
export function useModelsShown(): [string, (module: string) => void] {
  const [params, setParams] = useSearchParams();
  const set = (module: string) => setParams((prev) => {
    const next = new URLSearchParams(prev);
    if (module) next.set("module", module);
    else next.delete("module");
    return next;
  }, { replace: true });
  return [params.get("module") ?? "", set];
}

/** Whether Models shows its arena (`?arena=1`) and the switch. A view, not a
 *  facet: it PUSHES, so Back returns to the shelf. */
export function useArenaShown(): [boolean, (on: boolean) => void] {
  const [params, setParams] = useSearchParams();
  const set = (on: boolean) => setParams((prev) => {
    const next = new URLSearchParams(prev);
    if (on) next.set("arena", "1");
    else next.delete("arena");
    return next;
  });
  return [params.get("arena") === "1", set];
}

/** Models' band: the Module filter (the shelf's facet) and the Arena switch. */
export function ModelsBand() {
  const [arena] = useArenaShown();
  return (
    <>
      {!arena && <ModelsFilter />}
      <ArenaSwitch />
    </>
  );
}

/** The switch between Models' two views: the shelf and the blind arena. */
export function ArenaSwitch() {
  const [arena, setArena] = useArenaShown();
  const { ref } = useCopresenceTarget("ui:produce.models-arena", "Arena");
  return (
    <Button ref={ref} variant={arena ? "secondary" : "ghost"} size="sm" aria-pressed={arena}
      title={arena ? "Back to every model" : "Judge models blind: the same words from two models, names hidden"}
      onClick={() => setArena(!arena)}>
      Arena
    </Button>
  );
}

/** The title bar's one Filter item while Models is open: which Module. */
export function ModelsFilter() {
  const q = useShelfModels();
  const modules = useMemo(() => modulesOf(rowsOf(q.data)), [q.data]);
  const [shown, setShown] = useModelsShown();
  const name = modules.find((m) => m.id === shown)?.name;
  if (!modules.length) return null;
  return (
    <BandFilter chips={name ? [{ key: "module", label: name }] : []} ariaLabel="Filter the models">
      <Segmented variant="ghost" ariaLabel="Show" value={shown} onChange={setShown}
        options={[{ label: "All", value: "" }, ...modules.map((m) => ({ label: m.name, value: m.id }))]} />
    </BandFilter>
  );
}

/** PRODUCE · Models: the shelf, or — switched on — the blind arena in its place. */
export function ModelsTab() {
  const [arena] = useArenaShown();
  return arena ? <ArenaTab /> : <ModelsShelf />;
}

function ModelsShelf() {
  const q = useShelfModels();
  const rows = useMemo(() => rowsOf(q.data), [q.data]);
  const modules = useMemo(() => modulesOf(rows), [rows]);
  const [show] = useModelsShown();
  const shownModules = show ? modules.filter((m) => m.id === show) : modules;
  const shown = show ? rows.filter((r) => r.module === show) : rows;
  const showName = modules.find((m) => m.id === show)?.name ?? show;
  const models = new Set(rows.map((r) => r.facts.model)).size;
  // each Module's ONE readiness truth — the object Make reads (GET /api/make, same cache)
  const stateQ = useQuery({ queryKey: ["make", "state"], queryFn: makeApi.state, staleTime: 30_000 });
  const readiness = useMemo(() => new Map((stateQ.data?.abilities ?? [])
    .map((a) => [a.id as string, a.readiness ?? null])), [stateQ.data]);
  // the Models page's Dock (element mode): a card's head picked = its functions
  const { ref: coDockRef } = useCopresenceTarget("ui:produce.shelf-dock", "Models tools");
  const { ref: coActionsRef } = useCopresenceTarget("ui:produce.shelf-actions", "A model's functions on the Models page");

  return (
    <ProduceDock id="models" label="Models tools" rootRef={coDockRef} actionsRef={coActionsRef} className="page-shell space-y-4" data-slot="models-page">
      {q.isError ? (
        <p className="text-sm text-warning" role="alert">Could not read the models — {q.error.message}</p>
      ) : q.isLoading ? (
        <div className="h-40 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" />
      ) : rows.length === 0 ? (
        <p className="text-sm text-fg-muted">No model is installed here yet.</p>
      ) : (
        <>
          <p className="text-xs text-fg-muted">
            {show ? `${shown.length} ${shown.length === 1 ? "model" : "models"} of ${showName}`
              : `${models} ${models === 1 ? "model" : "models"} across ${modules.length} ${modules.length === 1 ? "Module" : "Modules"}`}
          </p>
          {show && <ModuleKindsPanel module={show} moduleName={showName} />}
          <div className="space-y-4" aria-label="Every model" role="list">
            {shownModules.map((m) => (
              <ModuleRows key={m.id} module={m.id} moduleName={m.name} readiness={readiness.get(m.id) ?? null}
                rows={shown.filter((r) => r.module === m.id)} />
            ))}
          </div>
        </>
      )}
    </ProduceDock>
  );
}

/** One Module's kinds, editable (the kinds editor). */
function ModuleKindsPanel({ module, moduleName }: { module: string; moduleName: string }) {
  const k = useModuleKinds(module);
  if (k.isError) return <p className="text-xs text-warning" role="alert">Could not read the kinds of {moduleName} — {k.error.message}</p>;
  if (!k.data) return null;
  return <KindsEditor module={module} moduleName={moduleName} kinds={k.data} />;
}

/** One Module's models, one row each; the Module's kinds read once for all of them. */
function ModuleRows({ module, moduleName, rows, readiness }: {
  module: string; moduleName: string; rows: readonly Row[];
  /** the Module's readiness (null: not known) — said under its name when it is not ready */
  readiness: Readiness | null;
}) {
  const k = useModuleKinds(module);
  const kinds = k.data?.kinds ?? [];
  return (
    <section className="space-y-1" aria-label={moduleName} role="listitem">
      <h2 className="flex items-baseline gap-3 border-b border-border-subtle pb-1">
        <span className="text-sm text-fg">{moduleName}</span>
        <span className="text-xs text-fg-muted">{rows.length} {rows.length === 1 ? "model" : "models"}</span>
      </h2>
      {readiness && <ReadinessNote readiness={readiness} name={moduleName} size="xs" />}
      {readiness && <ReadinessNews readiness={readiness} name={moduleName} size="xs" />}
      <ul className="divide-y divide-border-subtle" aria-label={`Models of ${moduleName}`}>
        {rows.map((r) => <ModelRow key={r.facts.model} row={r} kinds={kinds} />)}
      </ul>
    </section>
  );
}

/** A time in the row ("about 14 s"); its basis in the title and on the card. */
function timeCell(s: ModelFacts["speed"]["quick"] | undefined): { text: string; title: string } {
  if (!s) return { text: "time unknown", title: "time unknown" };
  if (s.seconds == null || !Number.isFinite(s.seconds)) return { text: "time unknown", title: s.basis };
  return { text: aboutTime(s.seconds), title: s.basis ? `${aboutTime(s.seconds)} · ${s.basis}` : aboutTime(s.seconds) };
}

/** Quick and Best in as few words as say them: one time when both are the
 *  same (or both unknown), else each named. The basis is in the title. */
function Times({ quick, best }: { quick: { text: string; title: string }; best: { text: string; title: string } }) {
  const title = `Quick: ${quick.title}\nBest: ${best.title}`;
  if (quick.text === best.text) {
    return <p className="shrink-0 text-xs text-fg" title={title}>{quick.text}</p>;
  }
  return (
    <p className="shrink-0 text-xs" title={title}>
      <span className="text-fg-muted">Quick </span><span className="text-fg">{quick.text}</span>
      <span className="text-fg-muted"> · Best </span><span className="text-fg">{best.text}</span>
    </p>
  );
}

/** One model in one Module: name and marks · Quick · Best; it opens the
 *  drawer's card in place (good at, weak at, ratings, last results,
 *  favourites, bench). */
function ModelRow({ row, kinds }: { row: Row; kinds: readonly ShelfKind[] }) {
  const [open, setOpen] = useState(false);
  const f = row.facts;
  const marks = cardMarks(f, kinds);
  const quick = timeCell(f.speed?.quick);
  const best = timeCell(f.speed?.best);
  const id = `model-${row.module}-${f.model}`.replace(/[^\w-]/g, "-");
  return (
    <li aria-label={`${f.name} in ${row.moduleName}`} data-model={f.model}>
      {/* one line where it fits: the row is the overview, the card the detail */}
      <div className="flex items-center gap-3 py-0.5">
        <p className="min-w-0 flex-1 break-words text-sm text-fg">
          {f.name}
          {marks.map((m) => (
            <span key={m} className={cn("ml-2 text-xs text-fg-muted", m === "benched" && "italic")}>· {m}</span>
          ))}
        </p>
        <Times quick={quick} best={best} />
        <Button variant="ghost" size="icon-xs" aria-expanded={open} aria-controls={id}
          onClick={() => setOpen(!open)}
          aria-label={open ? `Close ${f.name}` : `Open ${f.name}: good at, weak at, favourites, bench`}>
          {open ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
        </Button>
      </div>
      {open && (
        <div id={id} className="pb-2">
          <ModelCard module={row.module} moduleName={row.moduleName} facts={f} kinds={kinds} showModule />
        </div>
      )}
    </li>
  );
}
