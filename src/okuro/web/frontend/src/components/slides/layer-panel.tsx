import { useState } from "react";
import { ArrowDownToLine, ArrowUpToLine } from "lucide-react";
import { dockRow } from "@/components/ui/dock";
import { useDockFunctions } from "@/hooks/dock-functions";
import type { Deck, SlideElement } from "./scene";
import { reorderZ } from "./scene-ops";

/**
 * LayerPanel — a compact, collapsible list of the current slide's top-level
 * elements. Click selects (shift-click multi-selects). Selection stays in sync
 * with the canvas via the shared `selectedIds`. ELEMENT MODE (owner 2026-11-27):
 * a top-level row carries no ↑/↓ of its own — its click also picks it, and the
 * slides page's one Dock comes to it with Bring forward · Send backward.
 *
 * Rows render TOP-of-stack first (highest effective z) to match how layers read.
 */
const ICONS: Record<SlideElement["kind"], string> = {
  text: "T",
  box: "▭",
  image: "▣",
  video: "▶",
  frame: "⬚",
  flow: "⚙",
  list: "☰",
  kpi: "#",
  quote: "❝",
  divider: "─",
  chart: "📊",
  table: "▦",
};

function labelFor(el: SlideElement): string {
  if (el.kind === "text") {
    const t = (el.text ?? "").replace(/\s+/g, " ").trim();
    return t ? (t.length > 22 ? `${t.slice(0, 22)}…` : t) : "text";
  }
  if (el.kind === "flow") return el.flowId ? `flow · ${el.flowId}` : "flow";
  if (el.kind === "list") {
    const n = el.items?.length ?? 0;
    return `list · ${n} item${n === 1 ? "" : "s"}`;
  }
  if (el.kind === "kpi") return el.value ? `kpi · ${el.value}` : "kpi";
  if (el.kind === "quote") {
    const t = (el.text ?? "").replace(/\s+/g, " ").trim();
    return t ? `quote · ${t.length > 16 ? `${t.slice(0, 16)}…` : t}` : "quote";
  }
  if (el.kind === "chart") {
    const n = el.series?.length ?? 0;
    return `chart · ${el.chartType ?? "bar"}${n ? ` · ${n} series` : ""}`;
  }
  if (el.kind === "table") {
    const r = el.rows?.length ?? 0;
    const c = el.columns?.length ?? el.rows?.[0]?.length ?? 0;
    return `table · ${c}×${r}`;
  }
  return el.kind;
}

export function LayerPanel({
  deck,
  slideIndex,
  selectedIds,
  onSelect,
  onChange,
}: {
  deck: Deck;
  slideIndex: number;
  selectedIds: string[];
  onSelect: (ids: string[]) => void;
  onChange: (deck: Deck) => void;
}) {
  const [open, setOpen] = useState(true);
  const slide = deck.slides[slideIndex];
  const slideId = slide?.id ?? "";
  const els = slide?.elements ?? [];
  // Top-of-stack first.
  const ordered = [...els]
    .map((e, i) => ({ e, i }))
    .sort((a, b) => ((b.e.z ?? 0) - (a.e.z ?? 0)) || (b.i - a.i))
    .map((o) => o.e);

  const sel = new Set(selectedIds);
  const click = (id: string, shift: boolean) => {
    if (shift) onSelect(sel.has(id) ? selectedIds.filter((i) => i !== id) : [...selectedIds, id]);
    else onSelect([id]);
  };

  // a top-level row's z functions, answered for the slides page's Dock (children follow their frame)
  useDockFunctions((key) => {
    const el = key.startsWith("layer:") ? els.find((e) => `layer:${e.id}` === key) : undefined;
    return el ? [
      { id: "el:forward", icon: ArrowUpToLine, label: "Bring forward", member: "ui:slides.layer-actions",
        onSelect: () => onChange(reorderZ(deck, slideId, el.id, "up")) },
      { id: "el:backward", icon: ArrowDownToLine, label: "Send backward", member: "ui:slides.layer-actions",
        onSelect: () => onChange(reorderZ(deck, slideId, el.id, "down")) },
    ] : null;
  });

  // A row for one element + (recursively) its frame children, indented. Frame
  // children hold all generated text, so surfacing them makes that content
  // selectable from the layer tree (their canvas selection is by id too). z
  // reorder is a top-level concern (children are ordered by the frame's
  // auto-layout), so only a depth-0 row is a Dock element (Bring forward · Send backward).
  const renderRow = (el: SlideElement, depth: number): React.ReactNode => {
    const selected = sel.has(el.id);
    const kids = el.kind === "frame" ? el.children ?? [] : [];
    return (
      <div key={el.id}>
        <div
          {...(depth === 0 ? dockRow(`layer:${el.id}`, { shape: "tile" }) : {})}
          onClick={(e) => click(el.id, e.shiftKey)}
          className={`flex cursor-pointer items-center gap-2 rounded py-1 pr-2 text-xs ${selected ? "bg-accent/15 text-accent" : "text-fg hover:bg-accent/5"}`}
          style={{ paddingLeft: 8 + depth * 14 }}
        >
          <span className="w-4 shrink-0 text-center text-tertiary">{ICONS[el.kind]}</span>
          <span className="min-w-0 flex-1 truncate">{labelFor(el)}</span>
        </div>
        {kids.map((c) => renderRow(c, depth + 1))}
      </div>
    );
  };

  return (
    <div className="border-b border-border">
      <button
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center justify-between px-3 py-2 text-xs case-label tracking-wide text-tertiary hover:text-accent"
      >
        <span>layers</span>
        <span>{open ? "▾" : "▸"}</span>
      </button>
      {open && (
        <div className="max-h-48 overflow-y-auto px-2 pb-2">
          {ordered.length === 0 ? (
            <div className="px-1 py-1 text-[11px] text-tertiary">empty slide</div>
          ) : (
            ordered.map((el) => renderRow(el, 0))
          )}
        </div>
      )}
    </div>
  );
}
