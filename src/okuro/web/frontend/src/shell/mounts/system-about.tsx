// SPDX-License-Identifier: Apache-2.0
/**
 * SYSTEM/ABOUT — three sections behind one leaf.
 *
 *   /system/about               pages/about.tsx        what okuro is
 *   /system/about?view=tiers    pages/about-tiers.tsx  which tier, and what each does
 *   /system/about?view=terms    pages/about-terms.tsx  the terms of use, and their acceptance
 *
 * `/system/about/tiers` (and `/about/tiers`) land on the second through
 * `routes.ts` LEGACY_VIEWS. Resolved
 * by slug lookup, not index, for the same reason as `system-settings.tsx`.
 *
 * THE SWITCH IS PUBLISHED INTO THE TITLE PLATE, like `deliver-produce.tsx`. The
 * shell draws no section tabs of its own on desktop, so a leaf whose mount does
 * not publish one leaves every section after the first reachable by URL only
 * (measured 2026-10-03: TIERS was invisible). `test_section_switch_present.py`
 * holds every multi-section leaf to that.
 */

import { lazy, useMemo } from "react";
import { retryOnce } from "@/lib/lazy-with-retry";
import { useSectionTitle } from "../components/PageTitle";
import { SectionSwitch } from "../components/SectionSwitch";
import type { LeafViewProps } from "../views/registry";
import { sectionSlugs } from "../views/sections";

const AboutPage = lazy(
  retryOnce(() => import("@/pages/about").then((m) => ({ default: m.AboutPage }))),
);
const AboutTiersPage = lazy(
  retryOnce(() => import("@/pages/about-tiers").then((m) => ({ default: m.AboutTiersPage }))),
);
const AboutTermsPage = lazy(
  retryOnce(() => import("@/pages/about-terms").then((m) => ({ default: m.AboutTermsPage }))),
);

const SLUGS = sectionSlugs("system", "about");
const TIERS = SLUGS.indexOf("tiers");
const TERMS = SLUGS.indexOf("terms");

export default function SystemAbout({ view = 0, onSelectView }: Partial<LeafViewProps> = {}) {
  const header = useMemo(
    () => ({
      actions: (
        <SectionSwitch
          topic="system"
          leaf="about"
          view={view}
          onSelectView={onSelectView}
          ariaLabel="About"
        />
      ),
    }),
    [view, onSelectView],
  );
  useSectionTitle(header);

  if (TIERS >= 0 && view === TIERS) return <AboutTiersPage />;
  if (TERMS >= 0 && view === TERMS) return <AboutTermsPage />;
  return <AboutPage />;
}
