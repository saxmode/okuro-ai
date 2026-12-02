import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { usePaneInterval } from "@/lib/pane-active";

interface BrainData {
  sessions: Array<{
    id: string;
    session_id: string;
    provider: string;
    task_hint: string;
    project: string;
    started_at: string;
    ended_at: string | null;
    compliance_normalized: number | null;
  }>;
  progress: Array<{
    id: string;
    project: string;
    agent: string;
    status: string;
    summary: string;
    updated_at: string;
  }>;
  thoughts: Array<{
    id: string;
    content: string;
    status: string;
    project: string;
    created_at: string;
    /** Whether the owner endorsed it (okuro.sense.provenance). */
    authority?: "owner_decision" | "agent_proposal" | "evidence" | "unverified" | null;
    /** His words when endorsed. */
    owner_quote?: string | null;
    /** Whether his words were found in his own messages (migration 291). */
    quote_status?: "unchecked" | "found" | "not_found" | null;
  }>;
  memory: Array<{
    id: string;
    topic: string;
    content: string;
    project: string;
    confidence: number;
    source_agent: string;
    created_at: string;
    /** Whether the owner endorsed it (okuro.sense.provenance). */
    authority?: "owner_decision" | "agent_proposal" | "evidence" | "unverified" | null;
    /** His words when endorsed. */
    owner_quote?: string | null;
    /** Whether his words were found in his own messages (migration 291). */
    quote_status?: "unchecked" | "found" | "not_found" | null;
  }>;
  tools: Array<{
    id: string;
    tool: string;
    server: string;
    latency_ms: number;
    ok: number;
    called_at: string;
  }>;
  projects: Array<{
    id: string;
    name: string;
    active: number;
    updated_at: string;
  }>;
}

interface TelemetryData {
  heatmap: Record<string, Record<string, number>>;
  providers: string[];
  hours: number[];
}

interface GpuData {
  gpus: Array<{
    id: number;
    name: string;
    model: string;
    vram: {
      total_mb: number;
      used_mb: number;
      free_mb: number;
      utilization_percent: number;
    };
    temperature_c: number;
    utilization_percent: number;
  }>;
  timestamp?: string;
}

interface HostData {
  cpu: {
    count_logical: number;
    count_physical: number | null;
    utilization_percent: number;
    per_core_percent: number[];
    frequency_mhz: number | null;
  };
  memory: {
    total_mb: number;
    used_mb: number;
    available_mb: number;
    utilization_percent: number;
  };
  swap: {
    total_mb: number;
    used_mb: number;
    utilization_percent: number;
  };
  timestamp: string;
}

// ---------------------------------------------------------------------------
// F5 — THE FIRST ADOPTER OF `usePaneInterval`, AND IT IS ONE HOOK FOR TWO LEAVES.
// ---------------------------------------------------------------------------
// Five panes stay mounted under the shell (Law 3), so these five intervals kept
// firing from behind a 48px rail. Measured over 16 seconds with the pathname
// asserted while away: WORK/AGENTS made 7 calls on its own route and 7 more
// after switching to DELIVER — telemetry x2, gpu x2, host x2, dashboard/brain —
// and START/NOW made 15 and 15. These are the two leaves this file feeds.
//
// `usePaneInterval` returns `false` off-screen, which pauses the INTERVAL and
// keeps the cache, so coming back shows fresh data rather than a blank pane.
// Outside the shell it returns the number unchanged — see the default in
// `lib/pane-active.tsx`, which is what keeps `?embed=1` and the six chrome-free
// routes behaving exactly as before.
//
// The other adoptions belong to their own leaf passes; this one is the proof.
export function useDashboardBrain() {
  return useQuery({
    queryKey: ["dashboard", "brain"],
    queryFn: () => api<BrainData>("/api/dashboard/brain"),
    refetchInterval: usePaneInterval(15_000),
  });
}

type BrainPageData = Pick<BrainData, "sessions" | "progress" | "thoughts" | "memory">;

export function useBrain() {
  return useQuery({
    queryKey: ["brain", "full"],
    queryFn: () => api<BrainPageData>("/api/brain"),
    refetchInterval: usePaneInterval(30_000),
  });
}

export function useDashboardTelemetry() {
  return useQuery({
    queryKey: ["dashboard", "telemetry"],
    queryFn: () => api<TelemetryData>("/api/dashboard/telemetry"),
    refetchInterval: usePaneInterval(8_000),
  });
}

// `pollMs` is for the side panel's SYSTEM drawer, which polls the same two
// endpoints at its own pace (`shell/components/SystemOverview.tsx`). Same query
// key, so both observers share one cache and one request per tick.
export function useDashboardGpu(pollMs = 8_000) {
  return useQuery({
    queryKey: ["dashboard", "gpu"],
    queryFn: () => api<GpuData>("/api/gpu"),
    refetchInterval: usePaneInterval(pollMs),
  });
}

export function useHost(pollMs = 8_000) {
  return useQuery({
    queryKey: ["host"],
    queryFn: () => api<HostData>("/api/host"),
    refetchInterval: usePaneInterval(pollMs),
  });
}
