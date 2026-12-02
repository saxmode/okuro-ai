import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { onboardingApi, type BackupLocation } from "@/lib/api";
import { BackupDirPicker, useBackupDirChoice } from "@/components/backup/backup-dir-picker";
import { OnboardingPage } from "../page";

/**
 * Onboarding step — where okuro writes its backups.
 *
 * Every update and every migration takes a whole copy of okuro.db, which
 * grows to several GB. Left at the default (~/.okuro/backups) those copies
 * fill the home volume. The picker is shared with System · Settings ·
 * Backups, where the choice can be changed later.
 *
 * On Next, POST /api/onboarding/backup writes `backup.dir` to config.yaml.
 */
export function BackupLocationStep() {
  const [info, setInfo] = useState<BackupLocation | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    void onboardingApi
      .backup()
      .then(setInfo)
      .catch((e) => setErr(e instanceof Error ? e.message : "Could not read volumes"));
  }, []);

  if (!info && !err) {
    return (
      <OnboardingPage question="Looking at your drives…" canAdvance={false}>
        <div className="flex items-center gap-3 text-sm text-fg-tertiary">
          <Loader2 size={14} className="animate-spin" />
          Checking free space per volume.
        </div>
      </OnboardingPage>
    );
  }

  if (err || !info) {
    return (
      <OnboardingPage question="Backup location" subtitle={err ?? undefined} canAdvance={true}>
        <div className="text-xs text-fg-tertiary">
          Backups stay in your okuro folder for now. Change it any time under
          Settings · Backups.
        </div>
      </OnboardingPage>
    );
  }

  return <Picker info={info} />;
}

function Picker({ info }: { info: BackupLocation }) {
  const choice = useBackupDirChoice(info);
  const [saving, setSaving] = useState(false);

  const save = async () => {
    setSaving(true);
    try {
      await choice.save();
    } finally {
      setSaving(false);
    }
  };

  return (
    <OnboardingPage
      question="Where should backups go?"
      subtitle="Before every update and migration okuro copies its whole database — several GB each. A large data drive is better than your home folder. You can change this later under Settings · Backups."
      canAdvance={!saving && choice.ok}
      onAdvance={save}
    >
      <BackupDirPicker choice={choice} />
    </OnboardingPage>
  );
}
