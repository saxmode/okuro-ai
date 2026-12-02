/**
 * THE TYPEFACE PICKER — the owner's option 2 of 2026-11-25, approved on a
 * clickable mockup built from this machine's real font list.
 *
 * WHY NOT A <select>. Measured on this machine: 266 families, 210 of them
 * system fonts for other scripts (Noto Arabic, Thai, Lao…) that cannot set
 * German, in one A→Z list where uppercase sorted before lowercase. A builder
 * scrolled past two hundred names he can never use, and a font he installed
 * himself (`spinwerad`) sat 264th.
 *
 * WHAT IT DOES INSTEAD
 *   - groups the list the way `font_inventory` groups it: Your fonts · System
 *     (can set German) · Other scripts, the last folded until asked or searched;
 *   - draws each name in its own face, with its number of weights — the main
 *     typeface fills four weight slots, so that number is a decision input;
 *   - searches anywhere in the name, ignoring case ("Spin" finds `spinwerad`),
 *     and a search reaches folded fonts too.
 *
 * INLINE, NOT FLOATING: the open list sits in the rail and pushes the fields
 * below down. A narrow rail has no room for a floating layer, and nothing here
 * needs a portal. It closes on a pick, on Esc, and when focus leaves it.
 *
 * BUILT ON cmdk, which the app already ships for its command palette — so this
 * adds no dependency, and keyboard handling (arrows, Enter) is cmdk's.
 */
import { useEffect, useMemo, useState } from "react";
import { Command } from "cmdk";
import { ChevronDown } from "lucide-react";

import type { FontFamily } from "@/components/design-engine/types";
import { ensurePreviewFaces, previewFamily } from "@/lib/font-previews";
import type { useCopresenceTarget } from "@/shell/chat/copresence";

type TargetRef = ReturnType<typeof useCopresenceTarget>["ref"];

type Group = "yours" | "system" | "other";

const GROUPS: { key: Group; label: string }[] = [
  { key: "yours", label: "Your fonts" },
  { key: "system", label: "System" },
  { key: "other", label: "Other scripts" },
];

const NONE = "__none__";
const MORE = "__more__";

/** A family from a server that predates the groups reads as a system font. */
const groupOf = (family: FontFamily): Group => family.group ?? "system";

const weightsOf = (family: FontFamily) => {
  const n = Object.keys(family.faces).length;
  return n === 1 ? "1 weight" : `${n} weights`;
};

/** The family drawn in itself: the SERVER's face first (its preview name, from
 *  the preview sheet — todo 523a90ac), then the family by its own name, then
 *  the page's face. */
const faceStyle = (name: string) => ({
  fontFamily: `"${previewFamily(name)}", "${name.replace(/["\\]/g, "")}", var(--font-family-base)`,
});

export interface FontPickerProps {
  /** The current family name, or null for "none" (second typeface only). */
  value: string | null;
  families: FontFamily[];
  onChange: (family: FontFamily | null) => void;
  /** Accessible name of the trigger, e.g. "Typeface". */
  label: string;
  /** Offer "None — main everywhere" as the first entry. */
  allowNone?: boolean;
  /** Co-presence registration for the trigger (the caller owns the target). */
  coRef?: TargetRef;
}

export function FontPicker({ value, families, onChange, label, allowNone = false, coRef }: FontPickerProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [showOthers, setShowOthers] = useState(false);

  // The server's faces for the previews, linked the first time a list opens.
  useEffect(() => {
    if (open) void ensurePreviewFaces();
  }, [open]);

  const current = value ? families.find((f) => f.family.toLowerCase() === value.toLowerCase()) ?? null : null;
  const q = query.trim().toLowerCase();

  const groups = useMemo(
    () =>
      GROUPS.map(({ key, label: heading }) => {
        const all = families.filter((f) => groupOf(f) === key);
        const hits = q ? all.filter((f) => f.family.toLowerCase().includes(q)) : all;
        return { key, heading, total: all.length, hits };
      }),
    [families, q],
  );
  const browsable = groups.filter((g) => g.key !== "other").reduce((n, g) => n + g.total, 0);
  const others = groups.find((g) => g.key === "other")!;

  const close = () => {
    setOpen(false);
    setQuery("");
  };
  const pick = (name: string) => {
    if (name === MORE) {
      setShowOthers(true);
      return;
    }
    onChange(name === NONE ? null : families.find((f) => f.family === name) ?? null);
    close();
  };

  return (
    <div
      className="dsc-font-picker"
      data-open={open || undefined}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) close();
      }}
    >
      <button
        type="button"
        ref={coRef}
        className="dsc-font-picker-trigger"
        aria-label={label}
        aria-haspopup="listbox"
        aria-expanded={open}
        onClick={() => (open ? close() : setOpen(true))}
      >
        {current || value ? (
          <span className="dsc-font-picker-name ds-n6 ds-paragraphs" style={faceStyle(current?.family ?? value ?? "")}>
            {current?.family ?? value}
          </span>
        ) : (
          <span className="dsc-font-picker-name ds-n7 ds-paragraphs">None — main everywhere</span>
        )}
        <span className="dsc-font-picker-meta ds-n8 ds-paragraphs">
          {current ? weightsOf(current) : value ? "not installed" : ""}
          <ChevronDown aria-hidden />
        </span>
      </button>
      {open && (
        <Command
          className="dsc-font-picker-panel"
          shouldFilter={false}
          label={`${label} — typefaces`}
          onKeyDown={(event) => {
            if (event.key === "Escape") {
              event.preventDefault();
              close();
            }
          }}
        >
          <Command.Input
            autoFocus
            className="dsc-font-picker-search ds-n7 ds-paragraphs"
            value={query}
            onValueChange={setQuery}
            placeholder={`Search ${browsable} typefaces (+${others.total} other scripts)`}
          />
          <Command.List className="dsc-font-picker-list">
            {allowNone && !q && (
              <Command.Item value={NONE} onSelect={pick} className="dsc-font-picker-option" data-selected-value={!value || undefined}>
                <span className="dsc-font-picker-name ds-n7 ds-paragraphs">None — main everywhere</span>
              </Command.Item>
            )}
            {groups.map((g) => {
              if (g.key === "other" && !q && !showOthers) {
                return g.total ? (
                  <Command.Item key={g.key} value={MORE} onSelect={pick} className="dsc-font-picker-more ds-n8 ds-paragraphs">
                    Show {g.total} fonts for other scripts
                  </Command.Item>
                ) : null;
              }
              if (!g.hits.length) return null;
              return (
                <Command.Group
                  key={g.key}
                  heading={
                    <span className="dsc-font-picker-head ds-n8 ds-leads">
                      <span>{g.heading}</span>
                      <span>{q ? g.hits.length : g.total}</span>
                    </span>
                  }
                >
                  {g.hits.map((f) => (
                    <Command.Item
                      key={f.family}
                      value={f.family}
                      onSelect={pick}
                      className="dsc-font-picker-option"
                      data-selected-value={f.family === current?.family || undefined}
                    >
                      <span className="dsc-font-picker-name ds-n6 ds-paragraphs" style={faceStyle(f.family)}>
                        {f.family}
                      </span>
                      <span className="dsc-font-picker-meta ds-n8 ds-paragraphs">{weightsOf(f)}</span>
                    </Command.Item>
                  ))}
                </Command.Group>
              );
            })}
            <Command.Empty className="dsc-font-picker-empty ds-n7 ds-paragraphs">
              No typeface matches “{query}”.
            </Command.Empty>
          </Command.List>
        </Command>
      )}
    </div>
  );
}
