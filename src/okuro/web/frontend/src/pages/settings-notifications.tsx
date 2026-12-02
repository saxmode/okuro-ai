import { Link } from "react-router";
import { ArrowLeft } from "lucide-react";
import { PushSettings } from "@/components/settings/push-settings";

/**
 * /system/settings?view=notifications — okuro's own notifications on this
 * device (owner ruling 2026-11-03: they replace the ntfy pushes). The switch
 * and the test button are `components/settings/push-settings.tsx`; the server
 * half is `/api/push` (okuro/orchestrator/api/push_api.py).
 *
 * A notification's tap opens okuro at the page the notice names, so this page
 * is also where the test notification lands.
 */
export function SettingsNotificationsPage() {
  return (
    <div className="flex flex-col gap-6 p-6">
      <div className="flex items-start justify-between gap-3">
        <p className="min-w-0 flex-1 text-sm text-fg-muted">
          Phone and desktop notifications from okuro itself.
        </p>
        <div className="shrink-0">
          <Link
            to="/system/settings"
            className="flex items-center gap-1 text-xs text-fg-tertiary hover:text-fg-primary"
          >
            <ArrowLeft size={12} />
            Back to Settings
          </Link>
        </div>
      </div>
      <div className="max-w-xl">
        <PushSettings />
      </div>
    </div>
  );
}
