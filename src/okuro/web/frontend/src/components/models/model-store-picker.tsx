import { useEffect, useState } from "react";
import { HardDrive } from "lucide-react";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { PathPicker } from "@/components/ui/path-picker";
import { Progress } from "@/components/ui/progress";
import { onboardingApi, type ModelStoreCheck, type ModelStoreLocation } from "@/lib/api";

/**
 * Where NEW models land — the ONE picker, shared by the onboarding step and
 * System · Settings · Models so the two cannot drift (the backup picker's
 * pattern). One row per declared model store with its path and free space,
 * plus another folder, checked as you type. okuro's own models (its bundle
 * store) follow the store; with Move ticked (the default, as for backups) the
 * ones it already has go along, with the model folders okuro downloaded into
 * the store being left — as a background job when there is something to
 * carry. Files okuro did not download stay where they are.
 */

const CUSTOM = "__custom__";

export function formatGb(bytes: number | null | undefined): string {
  return bytes == null ? "?" : `${(bytes / 1e9).toFixed(0)} GB`;
}

function usedPct(free: number | null, total: number | null): number | null {
  return free == null || !total ? null : Math.round((1 - free / total) * 100);
}

export interface ModelStoreChoice {
  info: ModelStoreLocation;
  selected: string;
  setSelected: (v: string) => void;
  custom: string;
  setCustom: (v: string) => void;
  customCheck: ModelStoreCheck | null;
  move: boolean;
  setMove: (v: boolean) => void;
  /** A store name or an absolute folder — what would be saved. */
  target: string;
  ok: boolean;
  changed: boolean;
  /** True when okuro's existing models would stay behind without a move. */
  canMove: boolean;
  save: () => ReturnType<typeof onboardingApi.setModelStore>;
}

export function useModelStoreChoice(info: ModelStoreLocation): ModelStoreChoice {
  // No store declared yet (a fresh install): the first suggested folder is the
  // pick, as the backup picker's default is — saving it declares it the store.
  const [selected, setSelected] = useState(
    info.current?.name ?? info.candidates[0]?.name ?? info.suggestions?.[0]?.path ?? CUSTOM,
  );
  const [custom, setCustom] = useState("");
  const [customCheck, setCustomCheck] = useState<ModelStoreCheck | null>(null);
  const [move, setMove] = useState(true);

  useEffect(() => {
    if (selected !== CUSTOM || !custom.trim()) {
      setCustomCheck(null);
      return;
    }
    const t = setTimeout(() => {
      void onboardingApi
        .checkModelStore(custom.trim())
        .then(setCustomCheck)
        .catch(() => setCustomCheck(null));
    }, 300);
    return () => clearTimeout(t);
  }, [selected, custom]);

  const target = selected === CUSTOM ? custom.trim() : selected;
  const ok = selected === CUSTOM ? !!customCheck && !customCheck.error : !!target;
  // an unchosen default is still worth saving: it becomes the owner's choice
  const changed = target !== info.current?.name || !info.chosen;
  // okuro's models already live in this store's okuro folder: nothing to carry
  const sameHome = target === info.current?.name && info.chosen && info.bundles.follows_store;
  const canMove = info.bundles.items > 0 && !info.bundles.pinned && changed && !sameHome;

  return {
    info, selected, setSelected, custom, setCustom, customCheck, move, setMove,
    target, ok, changed, canMove,
    save: () => onboardingApi.setModelStore(target, canMove && move),
  };
}

function Usage({ free, total }: { free: number | null; total: number | null }) {
  const pct = usedPct(free, total);
  return (
    <div className="flex items-center gap-2 text-xs text-fg-tertiary">
      {pct != null && (
        <Progress value={pct} className="h-1.5 w-24 shrink-0" aria-label={`${pct}% used`} />
      )}
      <span>
        {formatGb(free)} free{total ? ` of ${formatGb(total)}` : ""}
        {pct != null && ` · ${pct}% used`}
      </span>
    </div>
  );
}

export function ModelStorePicker({ choice }: { choice: ModelStoreChoice }) {
  const { info, selected, setSelected, custom, setCustom, customCheck, move, setMove } = choice;
  // CO-PRESENCE: where new models land — a pick of okuro's guide (the radios are its members).
  const { ref: coPickRef } = useCopresenceTarget("ui:settings.model-store", "Where new models land");
  // CO-PRESENCE: the move is its own decision — okuro can point at it before Save.
  const { ref: coMoveRef } = useCopresenceTarget("ui:settings.model-move", "Move okuro's models");
  const card =
    "flex items-start gap-3 cursor-pointer rounded border border-border p-3 hover:bg-surface-elevated";

  return (
    <div ref={coPickRef} className="flex flex-col gap-2">
      {info.candidates.map((c) => (
        <label key={c.name} className={card}>
          <input
            type="radio"
            name="model-store"
            data-okuro-value={c.name}
            checked={selected === c.name}
            onChange={() => setSelected(c.name)}
            className="mt-1"
          />
          <HardDrive size={14} className="mt-1 shrink-0 text-fg-tertiary" />
          <div className="flex min-w-0 flex-1 flex-col gap-1">
            <div className="flex flex-wrap items-center gap-2 text-sm text-fg-primary">
              {c.name}
              <span className="text-xs text-fg-tertiary">{c.tier}</span>
              {c.in_use && (
                <span className="rounded border border-accent px-1.5 text-xs text-accent">
                  {info.chosen ? "New models land here" : "Default · new models land here"}
                </span>
              )}
            </div>
            <div className="truncate font-mono text-xs text-fg-tertiary">{c.path}</div>
            <Usage free={c.free_bytes} total={c.total_bytes} />
            <div className="text-xs text-fg-tertiary">
              {c.runtime_dirs > 0
                ? `The picture & video tool reads ${c.runtime_dirs} model folder(s) here`
                : "The picture & video tool reads no model folder here yet"}
            </div>
          </div>
        </label>
      ))}

      {(info.suggestions ?? []).map((v) => (
        <label key={v.path} className={card}>
          <input
            type="radio"
            name="model-store"
            data-okuro-value={v.home_volume ? "Home folder" : `Drive ${v.mountpoint}`}
            checked={selected === v.path}
            onChange={() => setSelected(v.path)}
            className="mt-1"
          />
          <HardDrive size={14} className="mt-1 shrink-0 text-fg-tertiary" />
          <div className="flex min-w-0 flex-1 flex-col gap-1">
            <div className="text-sm text-fg-primary">
              {v.home_volume ? "Home folder" : `Drive ${v.mountpoint}`}
              <span className="ml-2 text-xs text-fg-tertiary">new store</span>
            </div>
            <div className="truncate font-mono text-xs text-fg-tertiary">{v.path}</div>
            <Usage free={v.free_bytes} total={v.total_bytes} />
          </div>
        </label>
      ))}

      <label className={card}>
        <input
          type="radio"
          name="model-store"
          data-okuro-value="Other folder"
          checked={selected === CUSTOM}
          onChange={() => setSelected(CUSTOM)}
          className="mt-1"
        />
        <div className="flex min-w-0 flex-1 flex-col gap-2">
          <div className="text-sm text-fg-primary">Other folder</div>
          {selected === CUSTOM && (
            <>
              <PathPicker
                mode="directory"
                value={custom}
                onChange={setCustom}
                placeholder="/absolute/path/models"
                aria-label="Model folder"
              />
              {customCheck && (
                <div className={`text-xs ${customCheck.error ? "text-error" : "text-fg-tertiary"}`}>
                  {customCheck.error ??
                    `${formatGb(customCheck.free_bytes)} free${
                      customCheck.exists ? "" : " · will be created"
                    } · becomes a new model store`}
                </div>
              )}
            </>
          )}
        </div>
      </label>

      {choice.canMove && (
        <label className="type-small flex cursor-pointer items-center gap-2 pt-2 text-fg-secondary">
          <input
            ref={coMoveRef}
            type="checkbox"
            checked={move}
            onChange={(e) => setMove(e.target.checked)}
          />
          Move okuro&apos;s {info.bundles.items} model item(s) from{" "}
          <span className="font-mono">{info.bundles.root}</span> there, with the model
          folders okuro downloaded
        </label>
      )}

      <p className="pt-1 text-xs text-fg-tertiary">
        {info.bundles.pinned
          ? `okuro's own models stay in ${info.bundles.root} (${info.bundles.pinned}).`
          : "okuro's own models go with the store you pick."}{" "}
        Files okuro did not download stay where they are.
      </p>
    </div>
  );
}
