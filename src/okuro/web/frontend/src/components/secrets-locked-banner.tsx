import { useEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";

/**
 * While the OS keyring is locked the orchestrator has no bearer token and
 * answers every /api/* call with 503 — except /api/health, which carries
 * `secrets: {locked, state, hint}`. When the keyring opens again the server
 * picks the token up by itself (no restart), and this refetches everything
 * the app had queued meanwhile.
 *
 * THE BANNER THAT LIVED HERE IS NOW ONE CAUSE AMONG SEVERAL in the system
 * health bell (`components/system-health.tsx`), which reads the same
 * /api/health field. This file keeps the half that was not a banner.
 */
export function useRefetchOnUnlock(locked: boolean): void {
  const qc = useQueryClient();
  const wasLocked = useRef(false);
  useEffect(() => {
    if (wasLocked.current && !locked) void qc.invalidateQueries();
    wasLocked.current = locked;
  }, [locked, qc]);
}
