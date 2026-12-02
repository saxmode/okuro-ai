// SPDX-License-Identifier: Apache-2.0
/**
 * DELIVER/PRODUCE — Make · Made · Lists · Models · Abilities, one leaf
 * (okuro-ai-abilities D4, ruled 2026-09-25: the STUDIO leaf becomes PRODUCE and
 * MEDIA folds into Made; Lists = the Prompt Sets list library, owner decision
 * 119d44b4 Q1, P6; Models = every installed model, model shelf M4).
 *
 *   /deliver/produce                        Make   — say it, pick Quick or Best, Make
 *   /deliver/produce?view=made              Made   — every result, every kind
 *   /deliver/produce?view=made&group={run}  one Prompt Set run's group in Made (P5)
 *   /deliver/produce?view=lists             Lists  — your lists: edit, tag, where used
 *   /deliver/produce?view=models            Models — every installed model, its facts
 *   /deliver/produce?view=models&arena=1    Models' blind arena (was ?view=arena,
 *                                           which redirects here; owner 2026-11-28)
 *   /deliver/produce?view=abilities         Abilities — the models okuro could add,
 *                                           by category; cards, Space, what can go
 *                                           (first run instead, while it is due)
 *   /deliver/produce/{ability}?view=abilities  one ability, opened (5.4)
 *   /deliver/produce?ability=film           Make with that ability chosen
 *
 * THE SECTIONS ARE TABS ON TOP (owner, 2026-11-19: the Studio prototype,
 * "looks good to me. go") — they replace the vertical rail on the left of
 * 2026-10-15. The tabs ARE the leaf's `?view=` (a pick calls the shell's
 * `onSelectView`). Measured at rung XL (2026-11-19): the rail cost 134 px of
 * the 832 px pane at a 1440 window (section 698 px), and under 720 px of pane
 * (a 1100 window: 492 px; a phone: 356 px) MasterDetail showed the rail ALONE
 * first — Make's form one tap away. On top, every section gets the whole pane
 * at every width. The tabs WRAP on a narrow pane instead of the kit's hidden
 * sideways scroll: at 356 px that scroll hid the last two tabs with no cue.
 *
 * THE HEADER BAR CARRIES THE FILTER (owner, same day: "the Filter needs to be
 * on the header bar") — except on Abilities, whose filter, place, search and
 * order are its DOCK now (component.dock, okuro-action-bar M7, plan e4390f7c):
 * the section is a bounded leaf like a canvas (`data-fills-frame`), the page
 * scrolls inside `AbilitiesSurface` and the Dock sits at its bottom centre.
 * Made's grid keeps the bar (Made B, owner ruling 76d9ad75):
 * its search, its one Filter item (the kind) and "Write down a recording" sit
 * on the bar (`MadeBand`, `?kind=` / `?q=`) while the grid shows — not over a
 * run's or a compare's group, which has no kind to filter. Models' Module is
 * its Filter item too, beside the Arena switch (`ModelsBand`, `?module=` /
 * `?arena=1`), and Lists' view and tag
 * (`ListsFilter`, `?shown=` / `?tag=`).
 *
 * OKURO EXTENSIONS (okuro.extensions): an installed extension's switches and
 * panel buttons sit on the header bar, and its banner above each section while
 * it says so. The
 * sections are keyed by the isolated scope's epoch (lib/isolation-scope).
 */

import { useMemo } from "react";
import { useLocation, useNavigate } from "react-router";
import { useQueryClient } from "@tanstack/react-query";
import { MakeTab } from "@/components/produce/make-tab";
import { MadeRecord, MadeTab } from "@/components/produce/made-tab";
import { MadeBand } from "@/components/produce/made-facets";
import { AbilitiesTab, useAbilitiesOverview } from "@/components/produce/abilities-tab";
import { AbilityDetail } from "@/components/produce/ability-detail";
import { AbilitiesSurface } from "@/components/produce/discovery";
import { ModelsBand } from "@/components/produce/models-tab";
import { ListsFilter } from "@/components/produce/lists-tab";
import { FirstRun } from "@/components/produce/first-run";
import { ExtensionBanner, ExtensionSwitches } from "@/components/produce/extensions";
import { ExtensionPanels } from "@/components/produce/extension-panel";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { abilitiesApi } from "@/lib/abilities-api";
import { useScopeEpoch } from "@/lib/isolation-scope";
import type { AbilityId } from "@/lib/make-api";
import { useSectionTitle } from "../components/PageTitle";
import type { LeafViewProps } from "../views/registry";
import { sectionLabel, sectionsFor } from "../views/sections";
import { CANVAS_SECTIONS, SECTION_PAGES } from "./produce-sections";

const SECTIONS = sectionsFor("deliver", "produce");
const SLUGS = SECTIONS.map((s) => s.toLowerCase());
const MAKE = Math.max(0, SLUGS.indexOf("make"));
const MADE = Math.max(0, SLUGS.indexOf("made"));

const ABILITIES = Math.max(0, SLUGS.indexOf("abilities"));

const MODELS = SLUGS.indexOf("models");

const LISTS = SLUGS.indexOf("lists");

/** The sections wrap on a narrow pane rather than scroll sideways out of view. */
const TOP_TABS = "data-[orientation=horizontal]:flex-wrap data-[orientation=horizontal]:overflow-x-visible";

export default function DeliverProduce({ view = 0, id, onSelectView }: Partial<LeafViewProps> = {}) {
  const navigate = useNavigate();
  const location = useLocation();
  // CO-PRESENCE: Make is the first tab on top; a step of okuro's guide while another section shows.
  const { ref: coMakeTabRef } = useCopresenceTarget("ui:produce.make-tab", "Make");
  // isolation-carryover (2026-11-01): a change of isolated scope remounts every section,
  // so nothing typed or read in one scope stays on the page in the other
  const scopeEpoch = useScopeEpoch(useQueryClient());

  const go = (i: number) => {
    if (id) navigate(`/deliver/produce${i ? `?view=${SLUGS[i]}` : ""}`);
    else onSelectView?.(i);
  };
  // Prompt Sets P5: "Open in Made" after a run opens THAT run's group in Made.
  const openGroup = (run: string) => {
    navigate(`/deliver/produce?view=${SLUGS[MADE]}&group=${encodeURIComponent(run)}`);
  };
  // Model chips: "Open in Made" after a make with several models opens its compare group.
  const openCompare = (group: string) => {
    navigate(`/deliver/produce?view=${SLUGS[MADE]}&compare=${encodeURIComponent(group)}`);
  };
  const discovering = view === ABILITIES && !id;
  // Made's grid (not a run's or a compare's group): its controls on the bar
  const q = new URLSearchParams(location.search);
  const madeGrid = view === MADE && !q.has("group") && !q.has("compare");
  // okuro extensions (okuro.extensions): their switches sit on the header bar
  const header = useMemo(
    () => ({
      actions: (
        <div className="flex items-center gap-2">
          {madeGrid ? <MadeBand extra={<MadeRecord onOpenMake={() => go(MAKE)} />} /> : null}
          {view === MODELS ? <ModelsBand /> : null}
          {view === LISTS ? <ListsFilter /> : null}
          <ExtensionPanels />
          <ExtensionSwitches />
        </div>
      ),
    }),
    // `go` reads only these: the address's ability and the shell's view switch
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [discovering, madeGrid, view, id, onSelectView],
  );
  useSectionTitle(header);

  const current = SLUGS[view] ?? SLUGS[0] ?? "make";
  // a canvas section (Studio) pans, never scrolls: the leaf's root is a canvas leaf —
  // the shell's own function (`data-fills-frame`: the frame's leaf box on the desktop
  // plane; `h-full`: the phone frame's height chain) — and the section takes what the
  // tabs and the banner leave
  const canvas = CANVAS_SECTIONS.has(current);
  // Abilities' list scrolls inside its own surface, the Dock at the bottom of what is
  // visible: the leaf is the visible height — `.sh-bounded`, on both frames. A canvas's
  // `h-full` chain is not enough for a list: on the phone `min-height: auto` lets it grow
  // to its content (measured at 390: a 4 800 px surface, the Dock at the page's end)
  const bounded = canvas || discovering;
  return (
    <Tabs value={current} onValueChange={(slug) => go(Math.max(0, SLUGS.indexOf(slug)))}
      className={bounded ? `flex h-full min-h-0 flex-col${discovering ? " sh-bounded" : ""}` : undefined}
      data-fills-frame={bounded ? "" : undefined}>
      <TabsList aria-label="Produce" className={TOP_TABS}>
        {SECTIONS.map((s, i) => (
          <TabsTrigger key={s} value={SLUGS[i]!} ref={i === MAKE ? coMakeTabRef : undefined}>
            {sectionLabel(s)}
          </TabsTrigger>
        ))}
      </TabsList>
      <div key={scopeEpoch} className={bounded ? "flex min-h-0 min-w-0 flex-1 flex-col" : "min-w-0"}>
        <ExtensionBanner />
        <TabsContent value={SLUGS[MAKE]!}>
          <MakeTab onOpenMade={(to) => (to?.group ? openGroup(to.group)
            : to?.compare ? openCompare(to.compare) : go(MADE))}
            onOpenAbilities={() => go(ABILITIES)} />
        </TabsContent>
        <TabsContent value={SLUGS[MADE]!}>
          <MadeTab onOpenMake={() => go(MAKE)} />
        </TabsContent>
        {SLUGS.filter((slug) => SECTION_PAGES[slug]).map((slug) => (
          <TabsContent key={slug} value={slug} className={CANVAS_SECTIONS.has(slug) ? "min-h-0 flex-1" : undefined}>
            {SECTION_PAGES[slug]!({ openGroup })}
          </TabsContent>
        ))}
        <TabsContent value={SLUGS[ABILITIES]!} className={discovering ? "min-h-0 flex-1" : undefined}>
          {id ? (
            <AbilityDetail
              id={id as AbilityId}
              onBack={() => navigate(`/deliver/produce?view=${SLUGS[ABILITIES]}`)}
              onMake={(a) => navigate(`/deliver/produce?ability=${a}`)}
              onOpenMade={() => navigate(`/deliver/produce?view=${SLUGS[MADE]}`)}
            />
          ) : (
            <AbilitiesSurface>
              <AbilitiesView
                onOpen={(a) => navigate(`/deliver/produce/${a}?view=${SLUGS[ABILITIES]}`)}
              />
            </AbilitiesSurface>
          )}
        </TabsContent>
      </div>
    </Tabs>
  );
}

/** Abilities, or — on a computer where nothing is set up yet — first run (5.7). */
function AbilitiesView({ onOpen }: { onOpen: (id: AbilityId) => void }) {
  const qc = useQueryClient();
  const q = useAbilitiesOverview();
  if (q.data?.first_run) {
    return (
      <FirstRun
        onSkip={() =>
          void abilitiesApi.dismissFirstRun().then(() =>
            qc.invalidateQueries({ queryKey: ["abilities"] }),
          )
        }
      />
    );
  }
  return <AbilitiesTab onOpen={onOpen} />;
}
