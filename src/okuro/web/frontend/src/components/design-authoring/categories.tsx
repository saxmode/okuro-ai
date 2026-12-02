/**
 * THE STANDARD CATEGORIES AND THE CHART BASE — the authoring half of the
 * owner's ruling of 2026-10-05 (option C).
 *
 * "Add flow-designer node colors to the standard set (all design systems should
 * have those for charts, node colors, graph palettes). Default for charts is
 * shades of either the foreground or the accent color."
 *
 * The engine has carried both since `feat/ds-categories` (schema.Categories,
 * schema.ChartSettings); this file is the control a kit author reaches them
 * through. Same shape as `additional-colours.tsx`: the swatch renders the PAIR
 * — the colour with the engine's own ink on it — and the EMITTED name sits
 * beside it, because the emitted names are positional and the colour name is
 * for the eye.
 *
 * NOTHING HERE COMPUTES A FOREGROUND OR TYPES A COLOUR. `resolved[i].foreground`
 * is the engine's ink and `resolved[i].standard` the value every kit inherits
 * (`schema.Brand.category_colours`). "Standard" writes that value back, which
 * is the same brand as authoring nothing.
 */

import type { AuthoringVocabulary } from "./vocabulary";
import type { BrandJson, CategoryColour } from "@/components/design-engine/types";

type Categories = BrandJson["categories"];
type CategoryName = keyof Categories;
export type ChartBase = BrandJson["charts"]["base"];

export function CategoryColours({
  entries,
  resolved,
  vocabulary: v,
  onChange,
}: {
  /** The kit's authored set — every key present, the schema fills defaults. */
  entries: Categories;
  /** The engine's answer per category, in emitted order. */
  resolved: CategoryColour[];
  vocabulary: AuthoringVocabulary;
  onChange: (next: Categories) => void;
}) {
  const patch = (name: CategoryName, value: string) => onChange({ ...entries, [name]: value });

  return (
    <div className={v.stack} data-section="categories">
      {resolved.map((row) => {
        const name = row.label as CategoryName;
        const value = entries[name] ?? row.value;
        const standard = value.toLowerCase() === row.standard.toLowerCase();
        return (
          <div
            key={row.name}
            className={v.stackTight}
            data-category={row.name}
            data-standard={standard || undefined}
          >
            <div className={v.row}>
              <span
                aria-hidden
                data-swatch={row.name}
                className={v.swatch}
                style={{ background: value, color: row.foreground }}
              >
                Aa
              </span>
              <span className={v.label} style={{ flex: 1, minWidth: 0 }}>
                {row.label}
              </span>
              <input
                type="color"
                aria-label={`${row.label} colour`}
                value={value}
                onChange={(e) => patch(name, e.target.value)}
                className={v.control}
              />
              <input
                aria-label={`${row.label} hex`}
                value={value}
                onChange={(e) => patch(name, e.target.value)}
                className={v.control}
                style={{ width: "11ch", fontFamily: "var(--font-mono)" }}
              />
              {/* ONLY ON A RETUNED ENTRY — five inert "Standard" buttons on an
                  untouched kit read as five things to do. The read-back line
                  below says "standard" either way. */}
              {!standard && (
                <button
                  type="button"
                  className={v.quiet}
                  data-action="category-standard"
                  aria-label={`reset ${row.label} to standard`}
                  onClick={() => patch(name, row.standard)}
                >
                  Standard
                </button>
              )}
            </div>
            <span className={`${v.micro} ${v.dim}`} style={{ fontFamily: "var(--font-mono)" }}>
              --{row.name} · ink {row.foreground}
              {standard ? " · standard" : ` · standard ${row.standard}`}
            </span>
          </div>
        );
      })}
    </div>
  );
}

const CHART_BASES: { value: ChartBase; label: string }[] = [
  { value: "foreground", label: "Foreground" },
  { value: "accent", label: "Accent" },
];

/**
 * WHICH INK A CHART'S SHADES ARE OF. A radio pair, so it publishes
 * `aria-checked` — the host's chip rule answers both states (gotcha 4d031098)
 * — and `data-selected` so a gate never reads a colour.
 */
export function ChartBaseChoice({
  value,
  additionalCount,
  vocabulary: v,
  onChange,
}: {
  value: ChartBase;
  /** Authored additional colours win over the base when a kit has any. */
  additionalCount: number;
  vocabulary: AuthoringVocabulary;
  onChange: (next: ChartBase) => void;
}) {
  return (
    <div className={v.stackTight} data-section="charts">
      <div className={v.row} role="radiogroup" aria-label="chart base" data-chart-base={value}>
        {CHART_BASES.map((option) => {
          const selected = option.value === value;
          return (
            <button
              key={option.value}
              type="button"
              role="radio"
              className={v.chip}
              aria-checked={selected}
              data-base={option.value}
              data-selected={selected || undefined}
              onClick={() => onChange(option.value)}
            >
              {option.label}
            </button>
          );
        })}
      </div>
      <span className={`${v.micro} ${v.dim}`}>
        {additionalCount > 0
          ? `This kit authors ${additionalCount} additional colour${additionalCount === 1 ? "" : "s"}; charts use those first.`
          : `Charts paint in shades of the ${value} on every ground.`}
      </span>
    </div>
  );
}
