// <!-- AGENT_HEADER
// role: code
// purpose: okuro-flow inspector controls for a node's icon (search picker over
//   okuro's icon library) and screenshots (upload, paste, drop, caption,
//   remove). Writes node.data.icon / node.data.images — refs only; the bytes go
//   to okuro's image store through POST /api/flow-designer/images.
// index: IconPicker | ShotList | NodeMediaInspector
// AGENT_HEADER_END -->
import { ImagePlus, Search, X } from "lucide-react";
import React from "react";

import { NodeIcon, imageSrc, nodeIcon, nodeImages, primeIcon, type NodeImageRef } from "@/components/graph/nodes";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { flowDesignerApi } from "@/lib/api";
import { iconsApi, type IconResult } from "@/lib/assets-api";
import { useCopresenceTarget } from "@/shell/chat/copresence";

const MAX_IMAGES = 12; // flow_designer/media.py MAX_IMAGES_PER_NODE

function IconPicker({ color, onPick, onClose }: { color: string; onPick: (id: string) => void; onClose: () => void }) {
  const [q, setQ] = React.useState("");
  // the answer is keyed by the term it answers, so a stale one never shows
  const [res, setRes] = React.useState<{ term: string; hits: IconResult[]; error: string } | null>(null);
  const term = q.trim();
  const answered = res && res.term === term ? res : null;
  const hits = term && answered ? answered.hits : [];
  const state: "idle" | "busy" | "error" = !term ? "idle" : !answered ? "busy" : answered.error ? "error" : "idle";
  const msg = answered?.error || "";

  React.useEffect(() => {
    if (!term) return;
    let live = true;
    const t = setTimeout(() => {
      iconsApi
        .search(term, { limit: 48, includeSvg: true })
        .then((r) => {
          if (!live) return;
          for (const h of r.results) primeIcon(h.id, h.svg);
          setRes({ term, hits: r.results, error: r.error || "" });
        })
        .catch((e: unknown) => {
          if (live) setRes({ term, hits: [], error: String((e as Error)?.message || e) || "icon search failed" });
        });
    }, 220);
    return () => {
      live = false;
      clearTimeout(t);
    };
  }, [term]);

  return (
    <div className="fd-iconpick" data-testid="fd-iconpick" data-okuro-member="ui:flow.node-icon">
      <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
        <Search size={13} aria-hidden />
        <Input
          autoFocus
          className="h-8 flex-1"
          placeholder="search icons — e.g. camera, lucide rocket"
          aria-label="search icons"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => e.key === "Escape" && onClose()}
        />
        <Button variant="ghost" size="icon-xs" aria-label="close icon search" onClick={onClose}>
          <X size={13} />
        </Button>
      </div>
      {state === "busy" && <div className="fd-none">searching…</div>}
      {state === "error" && <div className="fd-none">{msg || "icon search failed"}</div>}
      {state === "idle" && term && !hits.length && <div className="fd-none">no icons match</div>}
      {hits.length > 0 && (
        <div className="fd-icongrid">
          {hits.map((h) => (
            <button
              key={h.id}
              type="button"
              title={`${h.name} · ${h.sets.join(", ")}`}
              aria-label={`${h.kebab_name} (${h.sets.join(", ")})`}
              onClick={() => onPick(h.id)}
            >
              <NodeIcon id={h.id} color={color} size={18} title={h.kebab_name} />
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function ShotList({
  images,
  flowId,
  onChange,
}: {
  images: NodeImageRef[];
  flowId: string | null;
  onChange: (next: NodeImageRef[]) => void;
}) {
  const [busy, setBusy] = React.useState(0);
  const [err, setErr] = React.useState("");
  const fileRef = React.useRef<HTMLInputElement>(null);
  // the latest list, so uploads finishing one after another all land
  const cur = React.useRef(images);
  React.useEffect(() => {
    cur.current = images;
  }, [images]);

  const add = async (files: Blob[]) => {
    const room = MAX_IMAGES - cur.current.length;
    const take = files.filter((f) => f.type.startsWith("image/")).slice(0, Math.max(0, room));
    if (!take.length) {
      setErr(room <= 0 ? `at most ${MAX_IMAGES} screenshots per node` : "not an image");
      return;
    }
    setErr("");
    setBusy((n) => n + take.length);
    for (const f of take) {
      try {
        const r = await flowDesignerApi.uploadImage(f, flowId);
        onChange([...cur.current, { id: r.id }]);
        cur.current = [...cur.current, { id: r.id }];
      } catch (e) {
        setErr(String((e as Error)?.message || e));
      } finally {
        setBusy((n) => n - 1);
      }
    }
  };

  const setCaption = (i: number, caption: string) =>
    onChange(images.map((im, k) => (k === i ? (caption ? { ...im, caption } : { id: im.id }) : im)));
  const remove = (i: number) => onChange(images.filter((_, k) => k !== i));

  return (
    <div className="fd-shotlist" data-okuro-member="ui:flow.node-screenshots">
      {images.map((im, i) => (
        <div className="fd-shotrow" key={im.id + "-" + i}>
          <img src={imageSrc(im.id)} alt="" />
          <Input
            className="h-7 flex-1 text-xs"
            placeholder="caption"
            aria-label={`caption of screenshot ${i + 1}`}
            value={im.caption || ""}
            onChange={(e) => setCaption(i, e.target.value)}
          />
          <Button
            variant="ghost"
            size="icon-xs"
            className="text-destructive"
            aria-label={`remove screenshot ${i + 1}`}
            onClick={() => remove(i)}
          >
            <X size={13} />
          </Button>
        </div>
      ))}
      <div
        className="fd-shotdrop"
        tabIndex={0}
        role="button"
        aria-label="attach a screenshot: click to choose a file, or paste / drop an image here"
        onClick={() => fileRef.current?.click()}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            fileRef.current?.click();
          }
          // Keys here belong to this box, not the canvas: ⌘V must reach the
          // native paste below (the canvas would paste copied NODES and
          // swallow it), Backspace must not delete the selected node.
          if (e.key !== "Tab") e.stopPropagation();
        }}
        onPaste={(e) => {
          const files = Array.from(e.clipboardData.items)
            .filter((it) => it.kind === "file")
            .map((it) => it.getAsFile())
            .filter((f): f is File => !!f);
          if (files.length) {
            e.preventDefault();
            e.stopPropagation();
            void add(files);
          }
        }}
        onDragOver={(e) => e.preventDefault()}
        onDrop={(e) => {
          e.preventDefault();
          void add(Array.from(e.dataTransfer.files));
        }}
      >
        <ImagePlus size={14} aria-hidden />
        <span>{busy ? `uploading ${busy}…` : "attach · paste (⌘V) · drop"}</span>
      </div>
      <input
        ref={fileRef}
        type="file"
        accept="image/png,image/jpeg,image/gif,image/webp"
        multiple
        hidden
        onChange={(e) => {
          void add(Array.from(e.target.files || []));
          e.target.value = "";
        }}
      />
      {err && <div className="fd-none" role="alert">{err}</div>}
    </div>
  );
}

/** Icon + screenshots for one node. `withShots` false for cards that do not
 *  show screenshots (mdnote, title). */
export function NodeMediaInspector({
  data,
  color,
  flowId,
  withShots,
  onIcon,
  onImages,
}: {
  data: Record<string, unknown>;
  color: string;
  flowId: string | null;
  withShots: boolean;
  onIcon: (id: string | undefined) => void;
  onImages: (next: NodeImageRef[] | undefined) => void;
}) {
  const icon = nodeIcon(data);
  const [picking, setPicking] = React.useState(false);
  // okuro's guide can point at both sections (ui_manual.json); the controls
  // inside are their members
  const { ref: coIconRef } = useCopresenceTarget("ui:flow.node-icon", "Icon of the selected node");
  const { ref: coShotsRef } = useCopresenceTarget("ui:flow.node-screenshots", "Screenshots of the selected node");
  return (
    <>
      <div ref={coIconRef} data-okuro-members="button, input">
      <div className="k" style={{ marginTop: 6 }}>
        icon
      </div>
      {picking ? (
        <IconPicker
          color={color}
          onClose={() => setPicking(false)}
          onPick={(id) => {
            onIcon(id);
            setPicking(false);
          }}
        />
      ) : (
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          {icon ? <NodeIcon id={icon} color={color} size={18} /> : <span className="fd-none">none</span>}
          <Button variant="link" size="xs" className="h-auto px-0" onClick={() => setPicking(true)}>
            {icon ? "change" : "+ choose icon"}
          </Button>
          {icon && (
            <Button variant="link" size="xs" className="h-auto px-0 text-destructive" onClick={() => onIcon(undefined)}>
              remove
            </Button>
          )}
        </div>
      )}
      </div>
      {withShots && (
        <div ref={coShotsRef} data-okuro-members="button, input, [role=button]">
          <div className="k" style={{ marginTop: 6 }}>
            screenshots
          </div>
          <ShotList
            images={nodeImages(data)}
            flowId={flowId}
            onChange={(next) => onImages(next.length ? next : undefined)}
          />
        </div>
      )}
    </>
  );
}
