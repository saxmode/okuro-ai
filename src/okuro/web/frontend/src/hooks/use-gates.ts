import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { gatesApi, type LeverCuration } from "@/lib/api";

export function useGates(taskId: string, enabled = true) {
  return useQuery({
    queryKey: ["gates", taskId],
    queryFn: () => gatesApi.list(taskId),
    enabled: enabled && !!taskId,
    refetchInterval: 3_000,
  });
}

export function useResolveGate() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      taskId,
      gateId,
      selectedOptionId,
      rationale,
      skipped,
      levers,
      amountGb,
      recipeId,
      recipeVersion,
    }: {
      taskId: string;
      gateId: string;
      selectedOptionId?: string;
      rationale?: string;
      skipped?: boolean;
      levers?: LeverCuration;
      amountGb?: number;
      /** Go-live per Recipe — the Recipe this answer is about. */
      recipeId?: string;
      recipeVersion?: number;
    }) =>
      gatesApi.resolve(taskId, gateId, {
        selected_option_id: selectedOptionId,
        rationale,
        skipped,
        ...(levers ? { levers } : {}),
        ...(amountGb != null ? { amount_gb: amountGb } : {}),
        ...(recipeId ? { recipe_id: recipeId, recipe_version: recipeVersion } : {}),
      }),
    onSuccess: (_d, vars) => {
      qc.invalidateQueries({ queryKey: ["gates", vars.taskId] });
      qc.invalidateQueries({ queryKey: ["taskState", vars.taskId] });
      // taskSnapshot is the PRIMARY surface for lifecycle / blocker / phase
      // colour (task-detail.tsx), so omitting it here left the card the user
      // just acted on unchanged until a WS push or the 8 s poll caught up.
      qc.invalidateQueries({ queryKey: ["taskSnapshot", vars.taskId] });
    },
  });
}

/** The owner's rating + comment of one comparison — saved as the owner
 *  rates and types; the projection reads it back on its next refresh. */
export function useQualifyGate() {
  return useMutation({
    mutationFn: (v: { taskId: string; gateId: string; recipeId: string; version: number;
      key: string; rating: string; comment: string }) =>
      gatesApi.qualify(v.taskId, v.gateId, {
        recipe_id: v.recipeId, version: v.version, key: v.key, rating: v.rating,
        comment: v.comment,
      }),
  });
}
