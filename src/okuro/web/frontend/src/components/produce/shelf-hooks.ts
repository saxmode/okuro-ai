// <!-- AGENT_HEADER
// role: code
// purpose: The model shelf's reads and writes as hooks (model shelf M4):
//   every read keys under `shelfKey`, so ONE invalidation after a write
//   refreshes the drawer, the kinds, the Models page and the pick line; a
//   write keeps the server's refusal as it says it (owner-only routes refuse
//   any caller but the owner's web UI session) and refreshes Make's chips
//   (the bench marks them).
// index: shelfKey | useModuleKinds | useShelf | useShelfWrite
// AGENT_HEADER_END -->
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { modelShelfApi } from "@/lib/make-api";
import { refusal } from "@/lib/model-shelf";

/** Every model-shelf read starts with this key: one invalidation refreshes
 *  the shelf, the kinds, the Models page and the pick line. */
export const shelfKey = ["model-shelf"] as const;

export function useModuleKinds(module: string | null | undefined, enabled = true) {
  return useQuery({
    queryKey: [...shelfKey, "kinds", module ?? ""],
    queryFn: () => modelShelfApi.kinds(module!),
    enabled: !!module && enabled,
    retry: false,
    staleTime: 30_000,
  });
}

export function useShelf(module: string | null | undefined, enabled = true) {
  return useQuery({
    queryKey: [...shelfKey, "shelf", module ?? ""],
    queryFn: () => modelShelfApi.shelf(module!),
    enabled: !!module && enabled,
    retry: false,
  });
}

/** A write to the shelf: busy while it runs, the server's refusal kept as
 *  it says it, every shelf read (and Make's chips: the bench) refreshed after. */
export function useShelfWrite() {
  const qc = useQueryClient();
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  async function run(key: string, fn: () => Promise<unknown>): Promise<boolean> {
    setBusy(key);
    setError(null);
    try {
      await fn();
      return true;
    } catch (e) {
      setError(refusal(e));
      return false;
    } finally {
      setBusy(null);
      await Promise.all([
        qc.invalidateQueries({ queryKey: shelfKey }),
        qc.invalidateQueries({ queryKey: ["make", "state"] }),
      ]);
    }
  }
  return { busy, error, run, clear: () => setError(null) };
}
