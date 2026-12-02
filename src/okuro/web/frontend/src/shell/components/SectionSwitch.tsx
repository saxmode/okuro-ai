// SPDX-License-Identifier: Apache-2.0
/**
 * A LEAF'S SECTION SWITCH — the one control that makes `?view=` reachable.
 *
 * The desktop shell draws no section tabs of its own, so a leaf with more than
 * one section publishes this into its title plate (`useSectionTitle`), next to
 * whatever else its band holds. Without it every section after the first is
 * reachable by typing the URL only — measured 2026-10-03 on ABOUT and SETTINGS,
 * and held for every leaf by `tests/web/test_section_switch_present.py`.
 *
 * THE OPTIONS ARE `sectionsFor`, NEVER A RETYPED LIST. That is what makes the
 * switch honour `SURFACE_MATURITY`: a dev section is absent from the router's
 * slugs and from this control by the same call, so the two cannot disagree. The
 * label is the section name in title case — the plate's kit decides the
 * rendered case, as it does for leaf titles (`ia.ts::titles`).
 *
 * A leaf with one visible section gets nothing: a switch with one position is
 * not a switch.
 */

import type { Ref } from "react";
import { Segmented } from "@/components/ui/segmented";
import type { TopicId } from "../ia";
import { sectionLabel, sectionsFor } from "../views/sections";

export interface SectionSwitchProps {
  topic: TopicId;
  leaf: string;
  /** The resolved `?view=` index. */
  view: number;
  /** Absent on a departing pane — the control then renders but does nothing. */
  onSelectView?: (viewIndex: number) => void;
  ariaLabel: string;
  /** The switch's element — co-presence registers it as a control okuro can show. */
  rootRef?: Ref<HTMLDivElement>;
}

export function SectionSwitch({ topic, leaf, view, onSelectView, ariaLabel, rootRef }: SectionSwitchProps) {
  const sections = sectionsFor(topic, leaf);
  if (sections.length < 2) return null;
  return (
    <Segmented
      ariaLabel={ariaLabel}
      rootRef={rootRef}
      value={String(view)}
      onChange={(v) => onSelectView?.(Number(v))}
      options={sections.map((s, i) => ({ label: sectionLabel(s), value: String(i) }))}
    />
  );
}
