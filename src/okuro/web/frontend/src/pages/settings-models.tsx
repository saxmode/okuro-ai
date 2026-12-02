import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import { ArrowLeft, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { onboardingApi, type ModelStoreLocation, type ModelStoreSet } from "@/lib/api";
import { ModelStorePicker, useModelStoreChoice } from "@/components/models/model-store-picker";
import { ParkedModels } from "@/components/models/parked-models";
import { DOCK_SURFACE } from "@/components/ui/dock-surface";
import { useJob } from "@/hooks/use-job";
import { isJobHandle, isSettled, succeeded } from "@/lib/jobs-api";

/**
 * /system/settings?view=models — where NEW models land (the model store).
 *
 * Same picker as the onboarding step. Saving writes
 * `conventions.ai_models.pull_store` to config.yaml; every pull from then on
 * (Discover, an onboarding run, `okuro models pull`) lands there. okuro's own
 * models follow; with Move ticked they — and the model folders okuro
 * downloaded — move there as a `model_store_move` job (often GB: no request
 * stays open), followed here until it settles, also after a reload.
 *
 * No store declared yet (a fresh install, `configured: false`) is no reason to
 * hide the picker: like the backup folder, a suggested folder or another one
 * is saved and the server declares it as the model store.
 *
 * Below it, PARKED: models moved to the archive disk, each with a "Bring back"
 * button — the inbox's model item links here as `?unit=<its path>`.
 */
export function SettingsModelsPage() {
  const q = useQuery({ queryKey: ["models", "store"], queryFn: onboardingApi.modelStore });
  // above the keyed form: a Save that changes the store remounts it
  const [outcome, setOutcome] = useState<Outcome | null>(null);

  if (q.isLoading) {
    return (
      <div className="flex h-full items-center justify-center text-fg-tertiary text-sm">
        <Loader2 size={14} className="animate-spin mr-2" />
        Checking free space per model store…
      </div>
    );
  }
  if (q.error || !q.data) {
    return <div className="p-6 text-sm text-error">Failed to load the model store.</div>;
  }
  return (
    <ModelsForm
      key={`${q.data.current?.name}-${q.data.chosen}`}
      info={q.data}
      outcome={outcome ?? (q.data.move_job ? { jobId: q.data.move_job.id } : null)}
      setOutcome={setOutcome}
    />
  );
}

/** What the last Save did: its result at once, or the move job it started. */
interface Outcome {
  result?: ModelStoreSet;
  jobId?: string;
}

function ModelsForm({ info, outcome, setOutcome }: {
  info: ModelStoreLocation;
  outcome: Outcome | null;
  setOutcome: (o: Outcome) => void;
}) {
  const qc = useQueryClient();
  // CO-PRESENCE: Save is the user's — it changes where the NEXT download goes (and moves, if ticked).
  const { ref: coSaveRef } = useCopresenceTarget("ui:settings.model-save", "Save");
  const choice = useModelStoreChoice(info);
  const result = outcome?.result ?? null;
  const save = useMutation({
    mutationFn: choice.save,
    onSuccess: (res) => {
      setOutcome(isJobHandle(res) ? { jobId: res.job_id } : { result: res });
      void qc.invalidateQueries({ queryKey: ["models", "store"] });
    },
  });
  // Model folders an earlier move left behind (in use then): a move to the
  // CURRENT store carries them — the engine's own count, never a guess here.
  const left = info.bundles.leftovers ?? [];
  const moving = !!outcome?.jobId && !outcome.result;
  // CO-PRESENCE: "Move them" — the leftovers of an earlier move.
  const { ref: coLeftRef } = useCopresenceTarget("ui:settings.model-leftovers", "Move them");
  const moveLeft = useMutation({
    mutationFn: () => onboardingApi.setModelStore(info.current?.name ?? "", true),
    onSuccess: (res) => {
      setOutcome(isJobHandle(res) ? { jobId: res.job_id } : { result: res });
      void qc.invalidateQueries({ queryKey: ["models", "store"] });
    },
  });

  return (
    // the Dock surface of the page's lists (a parked model; components/ui/dock-surface)
    <div className="relative flex flex-col gap-6 p-6" {...DOCK_SURFACE}>
      <div className="flex items-start justify-between gap-3">
        <p className="type-small min-w-0 flex-1 text-fg-muted">
          Where new models are downloaded to. A picture or video model is often 10–40 GB, so
          pick a drive with room.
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

      <ModelStorePicker choice={choice} />

      <div className="flex flex-wrap items-center gap-3">
        <Button ref={coSaveRef} onClick={() => save.mutate()} disabled={!choice.ok || !choice.changed || save.isPending}>
          {save.isPending && <Loader2 size={14} className="animate-spin mr-2" />}
          Save
        </Button>
        {!choice.changed && !save.isPending && (
          <span className="text-xs text-fg-tertiary">Pick another store to change it.</span>
        )}
        {save.error && (
          <span className="text-xs text-error">
            {save.error instanceof Error ? save.error.message : "Save failed"}
          </span>
        )}
      </div>

      {left.length > 0 && !moving && info.current && (
        <div className="type-small flex flex-wrap items-center gap-3 text-fg-secondary">
          <span>
            {left.length} model(s) still in the old store (
            {[...new Set(left.map((r) => r.store))].join(", ")}) — they were in use when it moved.
          </span>
          <Button
            ref={coLeftRef}
            variant="secondary"
            size="sm"
            onClick={() => moveLeft.mutate()}
            disabled={moveLeft.isPending}
          >
            {moveLeft.isPending && <Loader2 size={14} className="animate-spin mr-2" />}
            Move them
          </Button>
          {moveLeft.error && (
            <span className="text-error">
              {moveLeft.error instanceof Error ? moveLeft.error.message : "Move failed"}
            </span>
          )}
        </div>
      )}

      {outcome?.jobId && !result && (
        <MoveJobLine
          jobId={outcome.jobId}
          onSettled={(r) => {
            setOutcome({ jobId: outcome.jobId, result: r ?? undefined });
            void qc.invalidateQueries({ queryKey: ["models", "store"] });
          }}
        />
      )}

      {result && result.ok === false && (
        <div role="alert" className="type-small text-error">
          Nothing moved and the store is unchanged: {result.error}
        </div>
      )}

      {result && result.ok !== false && (
        <div className="text-xs text-fg-secondary">
          New models now land in <span className="font-mono">{result.path}</span>
          {result.declared && ` · declared as store ${result.declared.name}`}
          {result.moved.length > 0 && ` · moved ${result.moved.length} okuro model item(s)`}
          {(result.moved_files ?? []).length > 0 &&
            ` · moved ${(result.moved_files ?? []).length} downloaded model folder(s)`}
          {result.left_behind.length > 0 &&
            ` · ${result.left_behind.length} okuro model item(s) stay in ${result.previous_bundles_root} and are not used from here`}
          {result.not_moved.map((n) => (
            <div key={n.name} className="text-warning mt-1">
              Not moved {n.name}: {n.why}
            </div>
          ))}
          {result.bundles_pinned && (
            <div className="text-warning mt-1">
              {result.bundles_pinned} keeps okuro&apos;s own models in {result.bundles_root}.
            </div>
          )}
          {result.env_override && (
            <div className="text-warning mt-1">
              OKURO_PULL_STORE={result.env_override} is set and wins over this setting.
            </div>
          )}
        </div>
      )}

      <ParkedModels />
    </div>
  );
}

/** The running move, in plain words, until it settles. */
function MoveJobLine({ jobId, onSettled }: {
  jobId: string;
  onSettled: (result: ModelStoreSet | null) => void;
}) {
  const job = useJob(jobId);
  const settled = isSettled(job.data);
  useEffect(() => {
    if (!settled || !job.data) return;
    const r = job.data.result as unknown as ModelStoreSet | undefined;
    onSettled(r && "bundles_root" in r ? r : null);
    // settles once; the caller swaps this line for the result
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settled]);
  if (!job.data) {
    return <p className="type-small text-fg-tertiary">Starting the move…</p>;
  }
  if (!settled) {
    const p = job.data.progress;
    const pct = p && p.total ? Math.floor((100 * p.done) / p.total) : null;
    return (
      <p role="status" className="type-small flex items-center text-fg-secondary">
        <Loader2 size={12} className="animate-spin mr-2" aria-hidden="true" />
        Moving okuro&apos;s models{pct != null ? ` — ${pct} %` : "…"} (copy, then every byte
        checked; nothing changes until all of it is there)
      </p>
    );
  }
  if (!succeeded(job.data)) {
    return (
      <p role="alert" className="type-small text-error">
        Nothing moved and the store is unchanged: {job.data.error || job.data.summary || "it stopped"}
      </p>
    );
  }
  return null;
}
