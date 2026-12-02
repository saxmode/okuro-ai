// <!-- AGENT_HEADER
// role: code
// purpose: The PRODUCE sections that are a page of their own beside Make ·
//   Made · Abilities — one row per section slug, read by
//   mounts/deliver-produce.tsx. Lists is the first (Prompt Sets P6), Models
//   the second (model shelf M4: every installed model and its facts, and —
//   since 2026-11-28 — the blind arena as a view inside it, models-tab.tsx),
//   Studio the third (okuro-studio: the node flow of the live Modules). A
//   sibling is one more row here plus its label in views/sections.ts; the
//   mount does not change. A row whose slug the leaf does not declare (or
//   hides) renders nothing.
//   A CANVAS section (CANVAS_SECTIONS: Studio) pans instead of scrolling: the
//   leaf gives it the rest of its height (the shell's canvas-leaf function,
//   `data-fills-frame` and the phone's `h-full` height chain, globals.css,
//   shell.css, phone.css) — the tabs, the header actions and the banner stay
//   the leaf's, as on every section.
// index: SectionPageProps | CANVAS_SECTIONS | SECTION_PAGES
// AGENT_HEADER_END -->
import type { ReactNode } from "react";
import { ListsTab } from "@/components/produce/lists-tab";
import { ModelsTab } from "@/components/produce/models-tab";
// PRODUCE · Studio, rebuilt on design v2 (owner 2026-11-24, Q4 A). The old
// components/produce/studio/ stays in the tree until the owner says to remove it.
import { StudioPage } from "@/components/studio/studio-page";

/** What a section page of its own gets from the leaf. */
export interface SectionPageProps {
  /** open one Prompt Set run's group in Made */
  openGroup: (run: string) => void;
}

/** The sections that are a canvas: the leaf's root is a canvas leaf and the section
 *  takes what its tabs and banner leave (deliver-produce). */
export const CANVAS_SECTIONS: ReadonlySet<string> = new Set(["studio"]);

export const SECTION_PAGES: Readonly<Record<string, (p: SectionPageProps) => ReactNode>> = {
  lists: ({ openGroup }) => <ListsTab onOpenGroup={openGroup} />,
  models: () => <ModelsTab />,
  studio: () => <StudioPage />,
};
