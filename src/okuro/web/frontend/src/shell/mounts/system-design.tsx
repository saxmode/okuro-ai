// SPDX-License-Identifier: Apache-2.0
/**
 * SYSTEM · DESIGN — two sections (owner decision A, 2026-11-20):
 *
 *   /system/design              KITS   the design-system workbench (ds-engine-codex)
 *   /system/design?view=rules   RULES  the owner's design rulebook — the one
 *                                      editable source for usage rules
 *
 * Both pages publish their own band; each renders the SectionSwitch inside it,
 * so the switch and the page's controls share one slot instead of fighting for
 * it (one publisher per leaf — `PageTitle.tsx`).
 */
import { lazy } from "react";
import { retryOnce } from "@/lib/lazy-with-retry";
import type { LeafViewProps } from "../views/registry";
import { sectionSlugs } from "../views/sections";

const DsEngineCodexPage = lazy(
  retryOnce(() => import("@/pages/ds-engine-codex").then((m) => ({ default: m.DsEngineCodexPage }))),
);
const DesignRulebookPage = lazy(
  retryOnce(() => import("@/pages/design-rulebook").then((m) => ({ default: m.DesignRulebookPage }))),
);

const RULES = sectionSlugs("system", "design").indexOf("rules");

export default function SystemDesign({ view = 0, onSelectView }: Partial<LeafViewProps> = {}) {
  if (RULES >= 0 && view === RULES) return <DesignRulebookPage view={view} onSelectView={onSelectView} />;
  return <DsEngineCodexPage view={view} onSelectView={onSelectView} />;
}
