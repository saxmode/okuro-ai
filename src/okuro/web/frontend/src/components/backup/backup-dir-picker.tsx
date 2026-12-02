import { useEffect, useState } from "react";
import { HardDrive } from "lucide-react";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { PathPicker } from "@/components/ui/path-picker";
import { onboardingApi, type BackupDirCheck, type BackupLocation } from "@/lib/api";

/**
 * Where okuro writes its backups — the ONE picker, shared by the onboarding
 * step and System · Settings · Backups so the two cannot drift.
 *
 * One candidate per writable volume (most free space first, as the backend
 * sorts them), plus a custom path validated as you type. Validation never
 * creates anything; the directory is made on save.
 */

const CUSTOM = "__custom__";

export function formatFree(bytes: number | null | undefined): string {
  return bytes == null ? "?" : `${(bytes / 1024 ** 3).toFixed(0)} GB free`;
}

export interface BackupDirChoice {
  info: BackupLocation;
  selected: string;
  setSelected: (v: string) => void;
  custom: string;
  setCustom: (v: string) => void;
  customCheck: BackupDirCheck | null;
  move: boolean;
  setMove: (v: boolean) => void;
  /** The directory that would be saved. */
  target: string;
  /** True when target is a usable directory. */
  ok: boolean;
  /** True when target differs from where backups go now. */
  changed: boolean;
  /** True when okuro's existing backups would be left behind without a move. */
  canMove: boolean;
  save: () => ReturnType<typeof onboardingApi.setBackupDir>;
}

export function useBackupDirChoice(info: BackupLocation): BackupDirChoice {
  // a choice already made stays selected; otherwise the most-free volume
  const [selected, setSelected] = useState(
    info.chosen ? info.current : (info.candidates[0]?.path ?? info.default),
  );
  const [custom, setCustom] = useState("");
  const [customCheck, setCustomCheck] = useState<BackupDirCheck | null>(null);
  const [move, setMove] = useState(true);

  useEffect(() => {
    if (selected !== CUSTOM || !custom.trim()) {
      setCustomCheck(null);
      return;
    }
    const t = setTimeout(() => {
      void onboardingApi
        .checkBackupDir(custom.trim())
        .then(setCustomCheck)
        .catch(() => setCustomCheck(null));
    }, 300);
    return () => clearTimeout(t);
  }, [selected, custom]);

  const target = selected === CUSTOM ? custom.trim() : selected;
  const ok = selected === CUSTOM ? !!customCheck && !customCheck.error : !!target;
  const changed = target !== info.current;
  const canMove = info.existing_items > 0 && changed;

  return {
    info, selected, setSelected, custom, setCustom, customCheck, move, setMove,
    target, ok, changed, canMove,
    save: () => onboardingApi.setBackupDir(target, canMove && move),
  };
}

export function BackupDirPicker({ choice }: { choice: BackupDirChoice }) {
  const { info, selected, setSelected, custom, setCustom, customCheck, move, setMove } = choice;
  // CO-PRESENCE: where backups go — a pick of okuro's guide (the radios are its members).
  const { ref: coPickRef } = useCopresenceTarget("ui:settings.backup-dir", "Where backups go");
  const card =
    "flex items-start gap-3 cursor-pointer rounded border border-border p-3 hover:bg-surface-elevated";

  return (
    <div ref={coPickRef} className="flex flex-col gap-2">
      {info.candidates.map((c) => (
        <label key={c.path} className={card}>
          <input
            type="radio"
            name="backup-dir"
            data-okuro-value={c.home_volume ? "Home folder" : `Drive ${c.mountpoint || "(other)"}`}
            checked={selected === c.path}
            onChange={() => setSelected(c.path)}
            className="mt-1"
          />
          <HardDrive size={14} className="mt-1 text-fg-tertiary" />
          <div className="flex-1 min-w-0">
            <div className="flex items-center gap-2 text-sm text-fg-primary">
              {c.home_volume ? "Home folder" : `Drive ${c.mountpoint || "(other)"}`}
              {c.is_default && <span className="text-xs text-fg-tertiary">default</span>}
              {c.in_use && (
                <span className="rounded border border-accent px-1.5 text-xs text-accent">
                  In use · {c.items ?? 0} backup(s)
                </span>
              )}
            </div>
            <div className="font-mono text-xs text-fg-tertiary truncate">{c.path}</div>
            <div className="text-xs text-fg-tertiary">
              {formatFree(c.free_bytes)}
              {!c.exists && " · folder will be created"}
              {!c.in_use && (c.items ?? 0) > 0 && ` · ${c.items} older backup(s) here`}
            </div>
          </div>
        </label>
      ))}

      <label className={card}>
        <input
          type="radio"
          name="backup-dir"
          data-okuro-value="Other folder"
          checked={selected === CUSTOM}
          onChange={() => setSelected(CUSTOM)}
          className="mt-1"
        />
        <div className="flex-1 flex flex-col gap-2">
          <div className="text-sm text-fg-primary">Other folder</div>
          {selected === CUSTOM && (
            <>
              {/* A folder that does not exist yet stays valid as typed text
                  (it is made on save); Browse picks an existing parent. */}
              <PathPicker
                mode="directory"
                value={custom}
                onChange={setCustom}
                placeholder="/absolute/path/okuro-backups"
                aria-label="Backup folder"
              />
              {customCheck && (
                <div className={`text-xs ${customCheck.error ? "text-error" : "text-fg-tertiary"}`}>
                  {customCheck.error ??
                    `${formatFree(customCheck.free_bytes)}${customCheck.exists ? "" : " · will be created"}`}
                </div>
              )}
            </>
          )}
        </div>
      </label>

      {choice.canMove && (
        <label className="flex items-center gap-2 pt-2 text-sm text-fg-secondary cursor-pointer">
          <input type="checkbox" checked={move} onChange={(e) => setMove(e.target.checked)} />
          Move the {info.existing_items} existing backup(s) from{" "}
          <span className="font-mono text-xs">{info.current}</span> there
        </label>
      )}
    </div>
  );
}
