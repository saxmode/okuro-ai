// SPDX-License-Identifier: Apache-2.0
/**
 * ONE IMPRESSION PER ACTIVATION OF A VISIBLE PANE.
 *
 * Until 2026-11-20 every `GET /api/inbox` logged an impression on the server.
 * Law 3 keeps the START bar mounted, so the NOW page's "Needs you" strip
 * fetched — and "was viewed" — on every app load, whatever leaf was on screen;
 * the inbox page's count query doubled each real open; and the shell gates and
 * agent walks counted too. The readout's first question ("did he open it at
 * all?") was answered by the app starting.
 *
 * Now the pane that SHOWS the items says so: once when it becomes the active
 * pane and its items have arrived, and again only after it has been left and
 * re-entered. A refetch, a filter change or a re-render inside one visit is
 * the same visit. `ids === undefined` means "not loaded yet" — an empty list
 * that HAS loaded is still a view (the owner saw an empty inbox).
 */
import { useEffect, useLayoutEffect, useRef } from "react";

import { inboxApi, type InboxKind, type InboxState } from "@/lib/inbox-api";
import { useIsPaneActive } from "@/lib/pane-active";

export function useInboxImpression(
  surface: "inbox" | "now" | "task",
  ids: readonly string[] | undefined,
  opts: { state?: InboxState; kind?: InboxKind | null; enabled?: boolean } = {},
): void {
  const active = useIsPaneActive();
  const logged = useRef(false);
  const latest = useRef({ ids, opts });
  // Kept current from a layout effect (runs before the effect below), never
  // written during render.
  useLayoutEffect(() => {
    latest.current = { ids, opts };
  });
  const enabled = opts.enabled ?? true;
  const ready = ids !== undefined;

  useEffect(() => {
    if (!active || !enabled) {
      logged.current = false;
      return;
    }
    if (logged.current || !ready) return;
    logged.current = true;
    const { ids: shown, opts: o } = latest.current;
    // Telemetry never breaks a page — neither a rejected request nor a client
    // without the method (a test double that predates it) may throw here.
    try {
      void Promise.resolve(
        inboxApi.impression({ surface, item_ids: [...(shown ?? [])], state: o.state, kind: o.kind ?? null }),
      ).catch(() => {});
    } catch {
      /* ignored on purpose */
    }
  }, [active, enabled, ready, surface]);
}
