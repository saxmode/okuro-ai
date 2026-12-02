// <!-- AGENT_HEADER
// role: code
// purpose: The polling half of system health: the public /api/health probe
//   plus GET /api/health/alerts, merged into one cause list. Read by
//   components/system-health.tsx (the bottom-right bell and its panel).
// index: useSystemHealth
// AGENT_HEADER_END -->
import { useQuery } from "@tanstack/react-query";
import { useRefetchOnUnlock } from "@/components/secrets-locked-banner";
import { fetchHealthAlerts, fetchPublicHealth, mergeAlerts } from "@/lib/system-health";

/** Fast while something is wrong (a fix should show within seconds), calm otherwise. */
const POLL_DEGRADED_MS = 15_000; // = the server-side cache window
const POLL_HEALTHY_MS = 60_000;

export function useSystemHealth() {
  const pub = useQuery({
    queryKey: ["health", "public"],
    queryFn: () => fetchPublicHealth(),
    refetchInterval: (q) =>
      q.state.data && (!q.state.data.reachable || q.state.data.secrets?.locked)
        ? 3_000
        : 30_000,
    refetchOnWindowFocus: true,
    retry: false,
  });
  const locked = pub.data?.secrets?.locked === true;
  const reachable = pub.data?.reachable !== false;
  const body = useQuery({
    queryKey: ["health", "alerts"],
    queryFn: fetchHealthAlerts,
    // While locked every gated route 503s; the public probe carries that case.
    enabled: pub.isSuccess && reachable && !locked,
    refetchInterval: (q) =>
      q.state.data?.alerts.some((a) => a.severity !== "info") ? POLL_DEGRADED_MS : POLL_HEALTHY_MS,
    refetchOnWindowFocus: true,
    retry: false,
  });
  useRefetchOnUnlock(locked);
  const alerts = mergeAlerts(pub.data, body.data);
  return { alerts };
}
