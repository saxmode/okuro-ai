// <!-- AGENT_HEADER
// role: code
// purpose: THE research chip (owner 2026-11-03, decision 02e95ee6 (3)) — the
//   same component in the Make box, the "More of this" dialog and a list
//   run's ask-first card. Research before writing: okuro looks up what the
//   terms of the words LOOK like before the Recipe's translator writes. The
//   chip shows each term: stored (its latest round is reused) or new (to look
//   up). Normal mode looks new terms up on its own (the chip still shows
//   them); an isolation (red) looks a new term up only once the owner ticks
//   it. A term or list researched already asks "Research again for more
//   detail?" — default Reuse; yes adds a deeper round, never replaces one.
//   Only the term leaves the computer, never the words.
// index: ResearchChip | useResearchPick | researchChoice | listResearchChoice
// AGENT_HEADER_END -->
import { useState } from "react";
import { Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Segmented } from "@/components/ui/segmented";
import type { ResearchChoice, ResearchTerm } from "@/lib/make-api";

/** What the chip reads: the terms, auto (normal) or ticked (isolation), the question. */
export interface ChipView {
  terms: ResearchTerm[];
  auto: boolean;
  where: string;
  ask: string | null;
}

/** The owner's picks on the chip: the new terms ticked, research again. */
export interface ResearchPick {
  ticked: string[];
  again: boolean;
}

export function useResearchPick() {
  const [pick, setPick] = useState<ResearchPick>({ ticked: [], again: false });
  return { pick, setPick, reset: () => setPick({ ticked: [], again: false }) };
}

/** A make's choice from the chip: every term; new ones looked up (normal: all
 *  of them, isolation: the ticked ones); stored ones researched again on yes. */
export function researchChoice(view: ChipView, pick: ResearchPick): ResearchChoice {
  const fresh = view.terms.filter((t) => t.state === "new").map((t) => t.term);
  return {
    terms: view.terms.map((t) => t.term),
    search: view.auto ? fresh : fresh.filter((t) => pick.ticked.includes(t)),
    deepen: pick.again ? view.terms.filter((t) => t.state === "stored").map((t) => t.term) : [],
  };
}

/** A list run's choice: the phrases ticked (normal: every new one) and research again. */
export function listResearchChoice(view: ChipView, pick: ResearchPick): { search: string[]; deepen: boolean } {
  const fresh = view.terms.filter((t) => t.state === "new").map((t) => t.term);
  return { search: view.auto ? fresh : fresh.filter((t) => pick.ticked.includes(t)), deepen: pick.again };
}

export function ResearchChip({ view, pick, onPick }: {
  view: ChipView;
  pick: ResearchPick;
  onPick: (pick: ResearchPick) => void;
}) {
  const [open, setOpen] = useState(false);
  if (!view.terms.length) return null;
  const stored = view.terms.filter((t) => t.state === "stored").length;
  const fresh = view.terms.length - stored;
  const label = [
    `Research · ${view.terms.length} term${view.terms.length === 1 ? "" : "s"}`,
    stored ? `${stored} stored` : "",
    fresh ? `${fresh} new` : "",
  ].filter(Boolean).join(" · ");
  const tick = (term: string, on: boolean) =>
    onPick({ ...pick, ticked: on ? [...pick.ticked, term] : pick.ticked.filter((t) => t !== term) });
  return (
    <div className="space-y-2" role="group" aria-label="Research before writing">
      <Button variant="outline" size="xs" aria-expanded={open} onClick={() => setOpen(!open)}>
        <Search aria-hidden="true" />
        {label}
      </Button>
      {open && (
        <div className="space-y-2 rounded-md border border-border-subtle p-2 text-xs">
          {!view.auto && fresh > 0 && (
            <Button variant="outline" size="xs"
              onClick={() => onPick({ ...pick, ticked: view.terms.filter((t) => t.state === "new").map((t) => t.term) })}>
              Tick all new
            </Button>
          )}
          <ul className="space-y-1" aria-label="Terms looked up before writing">
            {view.terms.map((t) => (
              <li key={t.key} className="flex flex-wrap items-baseline gap-x-2">
                {t.state === "new" && !view.auto ? (
                  <label className="inline-flex items-center gap-1 text-fg">
                    <input type="checkbox" checked={pick.ticked.includes(t.term)}
                      onChange={(e) => tick(t.term, e.target.checked)}
                      aria-label={`Look up “${t.term}”`} />
                    {t.term}
                  </label>
                ) : (
                  <span className="text-fg">{t.term}</span>
                )}
                <span className="text-fg-muted">
                  {t.state === "stored"
                    ? `stored${t.round && t.round > 1 ? ` · round ${t.round}` : ""} — reused`
                    : view.auto ? "new — looked up first" : "new — looked up only when ticked"}
                </span>
                {t.brief && <span className="w-full text-fg-subtle">{t.brief}</span>}
              </li>
            ))}
          </ul>
          {view.ask && (
            <div className="flex flex-wrap items-center gap-2">
              <span id="research-again-label" className="text-fg-muted">{view.ask}</span>
              <Segmented ariaLabelledBy="research-again-label" value={pick.again ? "again" : "reuse"}
                onChange={(v) => onPick({ ...pick, again: v === "again" })}
                options={[{ label: "Reuse", value: "reuse" }, { label: "Research again", value: "again" }]} />
            </div>
          )}
          <p className="text-fg-subtle">Only the term is looked up, never your words — via {view.where.replace(/ — only the term leaves this computer$/, "")}.</p>
        </div>
      )}
    </div>
  );
}
