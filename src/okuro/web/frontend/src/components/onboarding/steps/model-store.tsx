import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { onboardingApi, type ModelStoreLocation } from "@/lib/api";
import { ModelStorePicker, useModelStoreChoice } from "@/components/models/model-store-picker";
import { OnboardingPage } from "../page";

/**
 * Onboarding step — where new models land (the model store).
 *
 * Picture and video models are tens of GB each; the hot drive fills. The
 * picker is shared with System · Settings · Models, where the choice can be
 * changed later. On Next, POST /api/onboarding/model-store writes
 * `conventions.ai_models.pull_store`. No file moves. A fresh install declares
 * no store (`configured: false`): the picker still shows, and the folder
 * picked is declared as the model store — the backup step's way.
 */
export function ModelStoreStep() {
  const [info, setInfo] = useState<ModelStoreLocation | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    void onboardingApi
      .modelStore()
      .then(setInfo)
      .catch((e) => setErr(e instanceof Error ? e.message : "Could not read the model stores"));
  }, []);

  if (!info && !err) {
    return (
      <OnboardingPage question="Looking at your model drives…" canAdvance={false}>
        <div className="flex items-center gap-3 text-sm text-fg-tertiary">
          <Loader2 size={14} className="animate-spin" />
          Checking free space per model store.
        </div>
      </OnboardingPage>
    );
  }

  if (err || !info) {
    return (
      <OnboardingPage
        question="Model store"
        subtitle={err ?? undefined}
        canAdvance={true}
      >
        <div className="text-xs text-fg-tertiary">
          Set this any time under Settings · Models.
        </div>
      </OnboardingPage>
    );
  }

  return <Picker info={info} />;
}

function Picker({ info }: { info: ModelStoreLocation }) {
  const choice = useModelStoreChoice(info);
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
      question="Where should new models go?"
      subtitle="Picture and video models are often 10–40 GB each. Pick a drive with room. You can change this later under Settings · Models."
      canAdvance={!saving && choice.ok}
      onAdvance={save}
    >
      <ModelStorePicker choice={choice} />
    </OnboardingPage>
  );
}
