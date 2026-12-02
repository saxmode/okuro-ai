import { useEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { KeysPanel, KEYS_QUERY_KEY } from "@/components/settings/keys-panel";
import { OnboardingPage } from "../page";
import { useOnboardingPage } from "../shell";

/**
 * Onboarding step after the vault — ask for the API keys that matter on THIS
 * edition (air hides web-search and model-hub keys). Reuses Settings › Keys
 * (KeysPanel variant="onboarding"), so both surfaces render the same backend
 * catalog. Every key is optional: Next and Skip both move on.
 *
 * The wizard mounts every page at once, so this panel first loads BEFORE the
 * vault exists. Refetch when the step scrolls into view — by then the
 * previous step has created the vault and handed its session to keyring-api.
 */
export function KeysSetupStep() {
  const { next } = useOnboardingPage();
  const qc = useQueryClient();
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          qc.invalidateQueries({ queryKey: KEYS_QUERY_KEY });
        }
      },
      { threshold: 0.3 },
    );
    io.observe(el);
    return () => io.disconnect();
  }, [qc]);

  return (
    <OnboardingPage
      question="Your API keys"
      subtitle="Optional. Add the keys you already have — each one says what it unlocks and where to get it. You can change them later in Settings › Keys."
      onSkip={() => void next()}
      moreInfo={
        <div className="space-y-2">
          <p>
            Keys are stored encrypted in the vault you just created and never
            leave this machine. okuro only lists keys that are useful on your
            edition — for example, web-search keys appear only when this
            machine can run local models.
          </p>
          <p>
            Without a web-search key, okuro falls back to a bundled SearXNG
            search, so nothing here is required to finish setup.
          </p>
        </div>
      }
    >
      <div ref={ref}>
        <KeysPanel variant="onboarding" />
      </div>
    </OnboardingPage>
  );
}
