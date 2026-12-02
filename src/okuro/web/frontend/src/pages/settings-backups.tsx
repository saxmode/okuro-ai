import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import { ArrowLeft, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { onboardingApi, type BackupDirSet, type BackupLocation } from "@/lib/api";
import { BackupDirPicker, useBackupDirChoice } from "@/components/backup/backup-dir-picker";

/**
 * /system/settings?view=backups — change where okuro writes its backups.
 *
 * Same picker as the onboarding step. Saving writes `backup.dir` to
 * config.yaml; full backups, pre-migration snapshots and table snapshots all
 * follow it from the next write on. With "move", the backups okuro already
 * wrote go along (across volumes that is a copy, so it can take minutes).
 */
export function SettingsBackupsPage() {
  const q = useQuery({ queryKey: ["backup", "location"], queryFn: onboardingApi.backup });

  if (q.isLoading) {
    return (
      <div className="flex h-full items-center justify-center text-fg-tertiary text-sm">
        <Loader2 size={14} className="animate-spin mr-2" />
        Checking free space per volume…
      </div>
    );
  }
  if (q.error || !q.data) {
    return <div className="p-6 text-sm text-error">Failed to load the backup location.</div>;
  }
  // keyed on the current dir: after a save the picker starts from the new state
  return <BackupsForm key={q.data.current} info={q.data} />;
}

function BackupsForm({ info }: { info: BackupLocation }) {
  const qc = useQueryClient();
  // CO-PRESENCE: Save is the user's — with "Move" ticked it also moves the existing backups.
  const { ref: coSaveRef } = useCopresenceTarget("ui:settings.backup-save", "Save");
  const choice = useBackupDirChoice(info);
  const [result, setResult] = useState<BackupDirSet | null>(null);
  const save = useMutation({
    mutationFn: choice.save,
    onSuccess: (res) => {
      setResult(res);
      void qc.invalidateQueries({ queryKey: ["backup", "location"] });
    },
  });

  return (
    <div className="flex flex-col gap-6 p-6">
      <div className="flex items-start justify-between gap-3">
        <p className="type-small min-w-0 flex-1 text-fg-muted">
          Where okuro writes its backups. Every update and migration copies the whole
          database — several GB each — so a large data drive beats the home folder.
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

      <BackupDirPicker choice={choice} />

      <div className="flex items-center gap-3">
        <Button
          ref={coSaveRef}
          onClick={() => save.mutate()}
          disabled={!choice.ok || !choice.changed || save.isPending}
        >
          {save.isPending && <Loader2 size={14} className="animate-spin mr-2" />}
          {save.isPending && choice.canMove && choice.move ? "Moving backups…" : "Save"}
        </Button>
        {!choice.changed && !save.isPending && (
          <span className="text-xs text-fg-tertiary">Pick another folder to change it.</span>
        )}
        {save.error && (
          <span className="text-xs text-error">
            {save.error instanceof Error ? save.error.message : "Save failed"}
          </span>
        )}
      </div>

      {result && (
        <div className="text-xs text-fg-secondary">
          Backups now go to <span className="font-mono">{result.dir}</span>
          {result.moved.length > 0 && ` · moved ${result.moved.length} backup(s)`}
          {result.left_behind.length > 0 &&
            ` · ${result.left_behind.length} older backup(s) stay in ${result.previous} and are not listed from here`}
          {result.env_override && (
            <div className="text-warning mt-1">
              OKURO_BACKUP_DIR={result.env_override} is set and wins over this setting.
            </div>
          )}
        </div>
      )}
    </div>
  );
}
