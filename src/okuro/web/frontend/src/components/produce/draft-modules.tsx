// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · Abilities — "Not on Make yet" (owner decision 2026-11-04):
//   every DRAFT Module that has a TESTED Recipe version, with the OWNER's
//   "Make live". A draft Module is no ability, so Make never shows it and the
//   ability page's "Use version N" never reaches it: this is its one go-live.
//   The button is never the yes: a dialog first shows what goes live (the
//   Module, the Recipe and its version), and only its "Make live" calls the
//   existing owner route POST /api/recipes/{id}/live {version, owner_action}.
//   That route takes only the master token (the owner's web UI session); any
//   other credential gets 403. Making the Module's first Recipe live also makes
//   the Module live, in the same transaction (recipes.set_live). An agent never
//   presses it. Model names stay off the tab; the dialog names the Recipe.
//   The dialog is the ONE owner confirm every go-live shares (./go-live).
// index: DraftModules | testedVersions
// AGENT_HEADER_END -->
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { SectionLabel } from "@/components/ui/section-label";
import { modulesApi, recipesApi, type ModuleRow, type RecipeRow } from "@/lib/recipes-api";
import { GoLiveDialog } from "./go-live";

/** The newest TESTED version of each Recipe of one Module, in Recipe order. */
export function testedVersions(rows: readonly RecipeRow[], moduleId: string): RecipeRow[] {
  const newest = new Map<string, RecipeRow>();
  for (const r of rows) {
    if (r.module !== moduleId || r.status !== "tested") continue;
    const had = newest.get(r.id);
    if (!had || r.version > had.version) newest.set(r.id, r);
  }
  return [...newest.values()].sort((a, b) => a.id.localeCompare(b.id));
}

interface Ask {
  module: ModuleRow;
  recipe: RecipeRow;
}

export function DraftModules() {
  const modulesQ = useQuery({ queryKey: ["modules", "draft"], queryFn: () => modulesApi.list("draft") });
  const drafts = modulesQ.data?.modules ?? [];
  const recipesQ = useQuery({
    queryKey: ["recipes", "tested"],
    queryFn: () => recipesApi.list({ status: "tested" }),
    enabled: drafts.length > 0,
  });
  const [ask, setAsk] = useState<Ask | null>(null);
  const rows = recipesQ.data?.recipes ?? [];
  const ready = drafts.map((m) => ({ module: m, versions: testedVersions(rows, m.id) }))
    .filter((d) => d.versions.length > 0);
  if (ready.length === 0) return null;
  return (
    // data-dock-element: dims while the Abilities Dock is at a model (component.dock)
    <section className="space-y-3" aria-label="Not on Make yet" data-dock-element="">
      <SectionLabel>Not on Make yet</SectionLabel>
      <p className="text-sm text-fg-muted">
        Tested and waiting for you. Make offers one of these only after you make it live.
      </p>
      <ul className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {ready.map(({ module, versions }) => (
          <li key={module.id} data-slot="draft-module"
            className="min-w-0 space-y-2 rounded-md border border-border-subtle bg-surface-elevated p-4">
            <p className="text-base font-semibold text-fg">{module.label}</p>
            <p className="text-sm text-fg-muted">Not on Make yet · {versions.length === 1
              ? "1 tested version" : `${versions.length} tested versions`}</p>
            <div className="flex flex-wrap gap-2">
              {versions.map((v) => (
                <Button key={`${v.id}:${v.version}`} size="sm" variant="outline"
                  onClick={() => setAsk({ module, recipe: v })}>
                  {versions.length === 1 ? "Make live…" : `Make version ${v.version} live…`}
                </Button>
              ))}
            </div>
          </li>
        ))}
      </ul>
      {ask && (
        <GoLiveDialog moduleLabel={ask.module.label} from="draft" onClose={() => setAsk(null)}
          choices={[{ recipe: ask.recipe.id, version: ask.recipe.version, model: ask.recipe.model_ref }]} />
      )}
    </section>
  );
}
