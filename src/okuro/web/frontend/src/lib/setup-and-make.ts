// <!-- AGENT_HEADER
// role: code
// purpose: The ONE "Set up <Ability> and make this" action, shared by Make
//   (PRODUCE) and chat (okuro-ai-abilities p5, C5): today's consent-gated
//   set-up flow for the ability, then the request the user was making.
// index: setUpAbility | addAgainAbility
// AGENT_HEADER_END -->
import { abilitiesApi } from "./abilities-api";
import { makeApi, type AbilityId, type NotReadyDetail } from "./make-api";
import { studioApi } from "./studio-api";

/**
 * Run the set-up behind the card (pictures today: the Studio's consent-gated
 * set-up — the click on the card IS the consent). Resolves ``true`` when it
 * finished, ``false`` when it could not start or did not finish (``onError``
 * has the reason). ``onMessage`` gets each progress line, then ``null``.
 */
export function setUpAbility(
  card: NotReadyDetail,
  onMessage: (msg: string | null) => void,
  onError: (msg: string) => void,
): Promise<boolean> {
  if (!card.setup?.can_setup) return Promise.resolve(false);
  onMessage("Getting ready…");
  return new Promise((resolve) => {
    studioApi
      .startSetup({ preset: "photo", consent: true })
      .then(({ job_id }) =>
        studioApi.streamSetup(job_id, {
          onProgress: (ev) => onMessage(ev.message),
          onDone: () => {
            onMessage(null);
            resolve(true);
          },
          onError: (err) => {
            onMessage(null);
            onError(`Set-up did not finish: ${err}`);
            resolve(false);
          },
        }),
      )
      .catch((e) => {
        onMessage(null);
        onError(`Set-up did not start: ${String(e)}`);
        resolve(false);
      });
  });
}

/**
 * "Can add again" (p4, accepted 2026-09-28): bring back an engine the user
 * removed — its files still here are linked, else it downloads (the click is
 * the yes) — then wait until the ability can run. Resolves ``true`` when it
 * can; ``onError`` gets the reason otherwise.
 */
export async function addAgainAbility(
  ability: AbilityId,
  engine: string,
  onMessage: (msg: string | null) => void,
  onError: (msg: string) => void,
  { timeoutMs = 20 * 60_000, pollMs = 5000 }: { timeoutMs?: number; pollMs?: number } = {},
): Promise<boolean> {
  onMessage("Getting ready…");
  try {
    await abilitiesApi.addAgain(engine, true);
    const deadline = Date.now() + timeoutMs;
    for (;;) {
      const st = await makeApi.state();
      if (st.abilities.find((x) => x.id === ability)?.runnable) break;
      if (Date.now() > deadline) throw new Error("It is still getting ready. Try again in a moment.");
      await new Promise((r) => setTimeout(r, pollMs));
    }
    onMessage(null);
    return true;
  } catch (e) {
    onMessage(null);
    onError(e instanceof Error ? e.message : String(e));
    return false;
  }
}
