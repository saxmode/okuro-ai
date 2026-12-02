// SPDX-License-Identifier: Apache-2.0
/**
 * SYSTEM/SETTINGS — two live routes behind one leaf.
 *
 *   /system/settings              pages/settings.tsx        the settings page
 *   /system/settings?view=embed   pages/settings-embed.tsx  ruled, routes.ts:276
 *   /system/settings?view=backups pages/settings-backups.tsx ruled 2026-10-10
 *   /system/settings?view=models  pages/settings-models.tsx  Onboarding v2 M3
 *   /system/settings?view=notifications  pages/settings-notifications.tsx  2026-11-03
 *
 * STT and TTS MOVED OUT (okuro-ai-abilities B12): voice set-up is part of
 * PRODUCE · Abilities · Speak / Listen now, and `?view=stt|tts` redirect there
 * (`routes.ts` legacyRedirect).
 *
 * THE SECTION SLUGS ARE LOAD-BEARING and `views/sections.ts:175-178` already
 * says so: `LEGACY_VIEWS` maps the three live paths onto `?view=` with exactly
 * these spellings, so a rename there sends three live bookmarks back to GENERAL.
 * Resolved here by slug lookup for the same reason — an index pinned as `1`
 * would keep type-checking and start rendering the wrong page the moment a
 * section is inserted above it.
 *
 * `pages/settings.tsx` CARRIES FIFTEEN MORE SUB-VIEWS OF ITS OWN, on `?tab=`
 * via `hooks/use-url-tab.ts`. They keep working untouched: the shell's grammar
 * claims `?view=` and nothing else, so `?tab=identity` passes straight through
 * to the page. Whether those fifteen become `?view=` sections is the SETTINGS
 * leaf pass in p3, not a p2 edit.
 */

import { lazy, useMemo } from "react";
import { retryOnce } from "@/lib/lazy-with-retry";
import { useSectionTitle } from "../components/PageTitle";
import { SectionSwitch } from "../components/SectionSwitch";
import type { LeafViewProps } from "../views/registry";
import { sectionSlugs } from "../views/sections";
import { LEAF_SCOPES, usePublishViewContext } from "../chat/view-context";
import { useCopresenceTarget } from "../chat/copresence";

const SettingsPage = lazy(
  retryOnce(() => import("@/pages/settings").then((m) => ({ default: m.SettingsPage }))),
);
const SettingsEmbedPage = lazy(
  retryOnce(() =>
    import("@/pages/settings-embed").then((m) => ({ default: m.SettingsEmbedPage })),
  ),
);

const SettingsBackupsPage = lazy(
  retryOnce(() =>
    import("@/pages/settings-backups").then((m) => ({ default: m.SettingsBackupsPage })),
  ),
);

const SettingsModelsPage = lazy(
  retryOnce(() =>
    import("@/pages/settings-models").then((m) => ({ default: m.SettingsModelsPage })),
  ),
);

const SettingsNotificationsPage = lazy(
  retryOnce(() =>
    import("@/pages/settings-notifications").then((m) => ({
      default: m.SettingsNotificationsPage,
    })),
  ),
);

const SLUGS = sectionSlugs("system", "settings");
const EMBED = SLUGS.indexOf("embed");
const BACKUPS = SLUGS.indexOf("backups");
const MODELS = SLUGS.indexOf("models");
const NOTIFICATIONS = SLUGS.indexOf("notifications");

export default function SystemSettings({ view = 0, onSelectView }: Partial<LeafViewProps> = {}) {
  // CO-PRESENCE: the section switch is a control okuro can SHOW (ui_point).
  const { ref: coSectionsRef } = useCopresenceTarget("ui:settings.sections", "Models, backups and more");
  const header = useMemo(
    () => ({
      actions: (
        <SectionSwitch
          topic="system"
          leaf="settings"
          view={view}
          onSelectView={onSelectView}
          ariaLabel="Settings"
          rootRef={coSectionsRef}
        />
      ),
    }),
    [view, onSelectView, coSectionsRef],
  );
  useSectionTitle(header);
  // THE CHAT'S VIEW (packet v2): which settings section is open.
  usePublishViewContext(LEAF_SCOPES.settings, {
    settings: { section: sectionSlugs("system", "settings")[view] ?? "general" },
  });

  if (EMBED >= 0 && view === EMBED) return <SettingsEmbedPage />;
  if (BACKUPS >= 0 && view === BACKUPS) return <SettingsBackupsPage />;
  if (MODELS >= 0 && view === MODELS) return <SettingsModelsPage />;
  if (NOTIFICATIONS >= 0 && view === NOTIFICATIONS) return <SettingsNotificationsPage />;
  return <SettingsPage />;
}
