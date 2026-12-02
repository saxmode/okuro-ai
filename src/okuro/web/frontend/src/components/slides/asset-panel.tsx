import { useCallback, useEffect, useRef, useState } from "react";
import { Trash2 } from "lucide-react";
import { dockRow } from "@/components/ui/dock";
import { useDeferredRemove } from "@/hooks/use-deferred-remove";
import { useDockFunctions } from "@/hooks/dock-functions";
import { brandAssetsApi, tokenizeApiSrc, type BrandAsset } from "@/lib/slides-api";

/**
 * AssetPanel — the brand asset library inside the slides editor.
 *
 * Upload logos / images / portraits / signatures / backgrounds for a brand,
 * see them in a grid, click one to insert it as an image element on the current
 * slide. Backed by /api/brand-assets (a general subsystem reused by okuro-video
 * later), so the same library is available wherever brand artifacts are built.
 *
 * ELEMENT MODE (owner 2026-11-27): a tile carries no delete of its own. A click
 * still inserts it and picks it; the slides page's one Dock comes to the tile with
 * Delete, which takes it off at once and sends the delete when the Undo toast ends.
 */

const KINDS = ["logo", "image", "portrait", "signature", "background"] as const;

export function AssetPanel({
  brandId,
  onInsert,
}: {
  brandId: string;
  onInsert: (asset: BrandAsset) => void;
}) {
  const [assets, setAssets] = useState<BrandAsset[]>([]);
  const [kind, setKind] = useState<(typeof KINDS)[number]>("logo");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const refresh = useCallback(async () => {
    try {
      setAssets((await brandAssetsApi.list(brandId)).assets);
    } catch (e) {
      setErr((e as Error).message);
    }
  }, [brandId]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const onFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setBusy(true);
    setErr(null);
    try {
      await brandAssetsApi.upload(brandId, kind, file);
      await refresh();
    } catch (ex) {
      setErr((ex as Error).message);
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  const gone = useDeferredRemove(async (ids) => {
    for (const id of ids) await brandAssetsApi.remove(id);
    await refresh();
  }, "The asset could not be deleted — it is back");
  const shown = assets.filter((a) => !gone.hidden.has(a.id));
  // the tile's functions, answered for the slides page's Dock
  const host = useDockFunctions((key) => {
    const a = key.startsWith("asset:") ? shown.find((x) => `asset:${x.id}` === key) : undefined;
    return a ? [
      { id: "el:delete", icon: Trash2, label: "Delete asset — Undo in the toast", primary: true, member: "ui:slides.asset-actions",
        onSelect: () => { host?.clear("Delete"); gone.remove([a.id], `Deleted ${a.kind} “${a.name}”`); } },
    ] : null;
  });

  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border p-3">
      <div className="flex items-center gap-2">
        <span className="text-xs case-label tracking-wide text-tertiary">brand assets</span>
        <select
          value={kind}
          onChange={(e) => setKind(e.target.value as (typeof KINDS)[number])}
          className="rounded border border-border bg-transparent px-2 py-1 text-sm text-fg"
        >
          {KINDS.map((k) => (
            <option key={k} value={k} className="bg-background text-fg">{k}</option>
          ))}
        </select>
        <input ref={fileRef} type="file" accept="image/*,video/*" onChange={onFile} className="hidden" id="asset-file" />
        <label
          htmlFor="asset-file"
          className="cursor-pointer rounded-md border border-border px-3 py-1.5 text-sm text-fg hover:border-accent hover:text-accent"
        >
          {busy ? "uploading…" : `+ Upload ${kind}`}
        </label>
        <span className="text-xs text-tertiary">{brandId}</span>
        {err && <span className="text-xs text-error">{err}</span>}
      </div>

      {shown.length === 0 ? (
        <p className="py-2 text-center text-xs text-tertiary">No assets yet — upload a logo, portrait, image…</p>
      ) : (
        <div className="grid grid-cols-6 gap-2">
          {shown.map((a) => (
            <div key={a.id} className="relative">
              <button
                {...dockRow(`asset:${a.id}`, { onOpen: () => onInsert(a), shape: "native" })}
                title={`${a.kind} · ${a.name} — click to insert`}
                className="flex h-16 w-full items-center justify-center overflow-hidden rounded border border-border bg-surface-elevated hover:border-accent"
              >
                <img src={tokenizeApiSrc(a.url)} alt={a.name} className="h-full w-full object-contain" />
              </button>
              <span className="mt-0.5 block truncate text-[10px] text-tertiary">{a.kind}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
