// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · Abilities · one ability, opened (wireframe 5.4). Name,
//   "Good at: … Weak at: …", the user's best results, "Make a picture" (the
//   ability's own verb), the one-time "We kept the old one" notice, and — folded
//   by default, for experts — Details: Engine, Good at, Speed here, Size,
//   Added, Last used. An engine's row is an element of the page's Dock
//   (element mode, owner 2026-11-27): a click picks it and the Dock at it holds
//   Remove (it goes when its Undo message ends, never a confirm) or Add again;
//   the row carries no button. Model names appear ONLY inside that fold (B4).
//   Voice set-up lives here now (B12): Speak shows the voices ("Try a voice"),
//   Listen keeps its speech-to-text choice inside Details. "Can get better"
//   (p6, B3): the upgrade card and side by side (components/produce/better).
//   Recipe versions (R5, inside Details): try 2–3 versions of a model's Recipe
//   side by side (components/produce/recipe-compare). Write's Details also
//   register the local prompt assistant (./prompt-assistant).
// index: AbilityDetail | DetailsTable | EngineLine
// AGENT_HEADER_END -->
import { lazy, Suspense, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Download, Loader2, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { SectionLabel } from "@/components/ui/section-label";
import { toast } from "@/components/ui/toast";
import { toastError } from "@/lib/error-toast";
import { retryOnce } from "@/lib/lazy-with-retry";
import {
  abilitiesApi,
  dayLabel,
  engineLabel,
  gbText,
  lastUsedLabel,
  type AbilityRow,
  type EngineRow,
} from "@/lib/abilities-api";
import type { AbilityId } from "@/lib/make-api";
import { MadeThumb } from "./made-thumb";
import { useAbilitiesOverview } from "./abilities-tab";
import { UpgradeCard } from "./better";
import { PromptAssistantSection, wantsAssistant } from "./prompt-assistant";
import { engineWords } from "@/lib/readiness";
import { RecipeVersions } from "./recipe-compare";
import { ProduceDock, useDockElement, useHeldBack } from "./produce-dock";
import { DOCK_GRID } from "@/components/ui/dock";
import { useCopresenceTarget } from "@/shell/chat/copresence";

const SettingsTtsPage = lazy(
  retryOnce(() => import("@/pages/settings-tts").then((m) => ({ default: m.SettingsTtsPage }))),
);
const SettingsSttPage = lazy(
  retryOnce(() => import("@/pages/settings-stt").then((m) => ({ default: m.SettingsSttPage }))),
);

/** The ability's own verb for its Make button. */
const MAKE_VERB: Partial<Record<AbilityId, string>> = {
  write: "Write something",
  draw: "Make a picture",
  film: "Make a clip",
  speak: "Read something aloud",
};

export function AbilityDetail({
  id,
  onBack,
  onMake,
  onOpenMade,
}: {
  id: AbilityId;
  onBack: () => void;
  onMake: (id: AbilityId) => void;
  onOpenMade: () => void;
}) {
  const q = useAbilitiesOverview();
  const a = q.data?.abilities.find((x) => x.id === id);
  // the page's Dock (element mode): an engine's row or a Recipe version's row picked = its functions
  const { ref: coDockRef } = useCopresenceTarget("ui:produce.ability-dock", "Ability tools");
  const { ref: coActionsRef } = useCopresenceTarget("ui:produce.ability-actions", "An engine's or a version's functions");
  if (q.isLoading) {
    return (
      <div className="page-shell">
        <div className="h-40 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" />
      </div>
    );
  }
  if (!a) {
    return (
      <div className="page-shell space-y-3">
        <BackLink onBack={onBack} />
        <p className="text-sm text-fg-muted">There is no ability called “{id}”.</p>
      </div>
    );
  }
  const verb = MAKE_VERB[a.id];
  const best = a.best_results?.items ?? [];
  return (
    <ProduceDock id="ability" label="Ability tools" rootRef={coDockRef} actionsRef={coActionsRef} className="page-shell space-y-8">
      <BackLink onBack={onBack} />
      <section className="space-y-3">
        <h2 className="text-2xl font-semibold text-fg">{a.name}</h2>
        <p className="text-sm text-fg-muted">{a.status_line}{a.message ? ` · ${a.message}` : ""}</p>
        <GoodWeak a={a} />
        {a.used_by_line && <p className="text-sm text-fg-muted">{a.used_by_line}</p>}
        {a.notice && <p className="text-sm text-warning">{a.notice.text}</p>}
      </section>

      {a.better && <UpgradeCard ability={a.id} abilityName={a.name} offer={a.better} />}

      {best.length > 0 && (
        <section className="space-y-2" aria-label={a.best_results?.label ?? "Results"}>
          <SectionLabel>{a.best_results?.label}</SectionLabel>
          <div className="grid max-w-xl grid-cols-3 gap-2">
            {best.map((it) => (
              <button
                key={it.id}
                type="button"
                onClick={onOpenMade}
                aria-label={`Open ${it.name} in Made`}
                className="min-w-0 space-y-1 overflow-hidden rounded-md text-left transition-opacity hover:opacity-80"
              >
                <MadeThumb item={it} />
                <span className="block truncate text-xs text-fg-muted">{it.name}</span>
              </button>
            ))}
          </div>
        </section>
      )}

      {verb && a.state === "ready" && (
        <div>
          <Button onClick={() => onMake(a.id)}>{verb}</Button>
        </div>
      )}

      {a.id === "speak" && (
        <section className="space-y-3" aria-label="Voices">
          <SectionLabel>Try a voice</SectionLabel>
          <Suspense fallback={<Loader2 className="animate-spin" aria-hidden="true" />}>
            <SettingsTtsPage embedded />
          </Suspense>
        </section>
      )}
      {a.id === "listen" && (
        <p className="text-sm text-fg-muted">Talk instead of typing: press the microphone in Chat or in Notes.</p>
      )}

      {/* the link from Make's switch lands on the assistant's section, inside the fold */}
      <details className="group rounded-md border border-border-subtle bg-surface-subtle p-3"
        open={(a.id === "write" && wantsAssistant()) || undefined}>
        <summary className="cursor-pointer text-sm font-medium text-fg">
          Details <span className="font-normal text-fg-subtle">(for experts)</span>
        </summary>
        <div className="mt-3 space-y-4">
          <DetailsTable a={a} />
          {a.id === "write" && <PromptAssistantSection />}
          <RecipeVersions module={a.id} moduleLabel={a.name} />
          {a.id === "listen" && (
            <Suspense fallback={<Loader2 className="animate-spin" aria-hidden="true" />}>
              <SettingsSttPage embedded />
            </Suspense>
          )}
        </div>
      </details>
      <div aria-hidden="true" className="h-24" />
    </ProduceDock>
  );
}

function BackLink({ onBack }: { onBack: () => void }) {
  return (
    <button
      type="button"
      onClick={onBack}
      className="inline-flex items-center gap-1 text-xs text-fg-muted hover:text-fg"
    >
      <ArrowLeft size={12} aria-hidden="true" /> Abilities
    </button>
  );
}

function GoodWeak({ a }: { a: AbilityRow }) {
  const bits: string[] = [];
  if (a.good_at.length) bits.push(`Good at: ${a.good_at.join(", ")}.`);
  if (a.weak_at.length) bits.push(`Weak at: ${a.weak_at.join(", ")}.`);
  if (!bits.length) return null;
  return <p className="text-sm text-fg">{bits.join(" ")}</p>;
}

function DetailsTable({ a }: { a: AbilityRow }) {
  const engines = a.details.engines;
  if (!engines.length) return <p className="text-sm text-fg-muted">No engine on this computer yet.</p>;
  return (
    <div className="overflow-x-auto">
      <table {...DOCK_GRID("Engines")} className="w-full min-w-[640px] text-left text-sm">
        <thead className="text-xs text-fg-subtle">
          <tr>
            <th className="py-1 pr-3 font-normal">Engine</th>
            <th className="py-1 pr-3 font-normal">Good at</th>
            <th className="py-1 pr-3 font-normal">Speed here</th>
            <th className="py-1 pr-3 font-normal">Size</th>
            <th className="py-1 pr-3 font-normal">Added</th>
            <th className="py-1 pr-3 font-normal">Last used</th>
          </tr>
        </thead>
        <tbody>
          {engines.map((e) => <EngineLine key={e.id} e={e} abilityName={a.name} />)}
        </tbody>
      </table>
      <p className="mt-2 text-xs text-fg-subtle">
        Speed here is measured by okuro’s own test on this computer. Removing an engine whose
        files were on this computer before okuro used it keeps those files.
      </p>
    </div>
  );
}

/** One engine of the ability: an element of the page's Dock — Remove (with Undo) or Add again. */
function EngineLine({ e, abilityName }: { e: EngineRow; abilityName: string }) {
  const qc = useQueryClient();
  const holdBack = useHeldBack();
  const [leaving, setLeaving] = useState(false);
  const download = e.comes_back !== "linked";
  const again = useMutation({
    mutationFn: () => abilitiesApi.addAgain(e.id, true),
    onSuccess: () => {
      toast.success("Adding it again", { description: "It is tested before it is used." });
      void qc.invalidateQueries({ queryKey: ["abilities"] });
    },
    onError: (err: unknown) => toastError("Could not add it again", err),
  });
  // Remove: never a confirm — what it frees and what uses it in the message, Undo there, sent when it ends
  const remove = () => holdBack(`engine:${e.id}`,
    [`Removes ${engineLabel(abilityName, e.good_at)} when this message goes — frees ${gbText(e.frees_gb ?? 0)}.`,
      e.cost, e.uses_line].filter(Boolean).join(" "), {
      hide: () => setLeaving(true),
      show: () => setLeaving(false),
      send: async () => {
        try {
          const r = await abilitiesApi.remove(e.id);
          toast.success(`Removed · frees ${gbText(r.frees_gb)}`, { description: "It stays listed, so you can add it again." });
          await qc.invalidateQueries({ queryKey: ["abilities"] });
          void qc.invalidateQueries({ queryKey: ["make", "state"] });
        } catch (err) {
          toastError("Not removed", err);
        } finally {
          setLeaving(false);
        }
      },
    });
  const member = "ui:produce.ability-actions";
  const el = useDockElement(`engine:${e.id}`, e.status === "removed" ? { items: [
    { id: "el:add-again", icon: Download, member, primary: true, busy: again.isPending,
      label: download && e.size_gb ? `Add again · ${gbText(e.size_gb)} — it downloads, then is tested` : "Add again",
      onSelect: () => again.mutate() },
  ] } : e.removable && !e.in_use && !leaving ? { items: [
    { id: "el:remove", icon: Trash2, member, primary: true, detail: `frees ${gbText(e.frees_gb ?? 0)}`,
      label: `Remove ${e.name} — frees ${gbText(e.frees_gb ?? 0)}; it stays listed to add again`, onSelect: remove },
  ] } : null, { shape: "row" });
  return (
    <tr {...el} className="border-t border-border-subtle align-top" data-leaving={leaving || undefined}>
      <td className="py-1.5 pr-3 text-fg">
        {e.name}
        {e.in_use && <span className="text-fg-subtle"> (in use)</span>}
        {leaving && <span className="text-fg-subtle"> (removing)</span>}
        {e.status !== "ready" && e.status !== "removed" && (
          <span className="block text-xs text-fg-subtle">{engineWords(e.status)}</span>
        )}
      </td>
      <td className="py-1.5 pr-3 text-fg-muted">{e.good_at.join(", ") || "—"}</td>
      <td className="py-1.5 pr-3 text-fg-muted">{e.speed_text ?? "—"}</td>
      <td className="py-1.5 pr-3 text-fg-muted">{e.size_gb ? gbText(e.size_gb) : "—"}</td>
      <td className="py-1.5 pr-3 text-fg-muted">{dayLabel(e.added_on)}</td>
      <td className="py-1.5 pr-3 text-fg-muted">
        {e.status === "removed" ? "—" : lastUsedLabel(e.last_used)}
      </td>
    </tr>
  );
}
