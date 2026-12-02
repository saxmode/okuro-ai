// <!-- AGENT_HEADER
// role: code
// purpose: okuro flow's DOCK — /flow's instance of okuro's one Dock (component.dock,
//   the okuro-action-bar M3, plan e4390f7c §2.7; owner 51fc801b, K2B, 09111745).
//   HOME, canvas-level only: Multi-select · Undo · Redo | Zoom · Minimap, and New
//   node last (the one primary); on a narrow canvas the tools and the view fold into
//   ⋯ Tools. A PICK sends the whole bar to it holding only its functions:
//   one node — Settings · Duplicate · Ports (add an input, add an output, rotate) ·
//   Port side (a long-pressed port: its four sides) · Text alignment (horizontal |
//   vertical, three each) · Hand over · Delete; several — Settings · Duplicate · Ports
//   · Hand over · Delete; a connection — Delete. Ports, Text alignment and Hand over
//   are the least used: on a narrow canvas they fold into the line's ⋯. Duplicate and
//   Delete say so in a toast with Undo (useDockToast, as Studio). Where the bar is
//   comes from the shared graph/editor useGraphDock. Zoom is the Dock's one zoom tool
//   (no canvas-corner controls). The co-presence ids stay literals here, at the call site.
// index: FlowDockActions | FlowDockProps | FlowDock
// AGENT_HEADER_END -->
import {
  AlignCenter,
  AlignLeft,
  AlignRight,
  AlignVerticalJustifyCenter,
  AlignVerticalJustifyEnd,
  AlignVerticalJustifyStart,
  ArrowDownToLine,
  ArrowLeftToLine,
  ArrowRightFromLine,
  ArrowRightToLine,
  ArrowUpToLine,
  Cable,
  CopyPlus,
  Map as MapIcon,
  Plus,
  Redo2,
  RotateCw,
  Settings2,
  Share2,
  SquareDashedMousePointer,
  Trash2,
  Undo2,
  type LucideIcon,
} from "lucide-react";
import React from "react";

import { useCanvasZoom } from "@/components/graph/canvas";
import { useGraphDock } from "@/components/graph/editor";
import { Dock, dockZoomItem, useDockToast, type DockGroup, type DockItem, type DockLevel } from "@/components/ui/dock";
import { useCopresenceTarget } from "@/shell/chat/copresence";

export type PortSide = "left" | "top" | "bottom" | "right";
export type AlignH = "left" | "center" | "right";
export type AlignV = "top" | "center" | "bottom";

export interface FlowDockActions {
  newNode(): void;
  /** the picked nodes copied and picked (quietly: the Dock says it, with Undo) */
  duplicate(): void;
  /** the picked nodes, else the picked connection, deleted (quietly, as duplicate) */
  remove(): void;
  addInput(): void;
  addOutput(): void;
  rotate(): void;
  handover(): void;
  undo(): void;
  redo(): void;
}

export interface FlowDockProps {
  /** the canvas surface (`.fd-canvas`): the Dock centres in it and clamps to it */
  containerRef: React.RefObject<HTMLElement | null>;
  actions: FlowDockActions;
  canUndo: boolean;
  canRedo: boolean;
  /** the picked nodes (React Flow's node.selected) */
  picked: readonly string[];
  /** a node's title, for what the toast says */
  titleOf(id: string): string;
  /** the one picked connection */
  edge: string | null;
  /** the long-pressed port and the side it is drawn on */
  port: { nodeId: string; side: PortSide | null } | null;
  onPlacePort(side: PortSide): void;
  /** the one picked node's text alignment (null: several, a group, or none) */
  align: { h: AlignH; v: AlignV } | null;
  onAlign(h: AlignH, v: AlignV): void;
  settingsOpen: boolean;
  onToggleSettings(): void;
  multiSelect: boolean;
  onToggleMultiSelect(): void;
  minimap: { on: boolean; toggle(): void } | null;
  /** go home: deselect every node, the connection and the port */
  onDeselect(how: string): void;
  /** this pane is the one on screen (Esc deselects only then) */
  armed: boolean;
}

const SIDES: readonly PortSide[] = ["left", "top", "bottom", "right"];
const SIDE_ICON: Record<PortSide, LucideIcon> = { left: ArrowLeftToLine, top: ArrowUpToLine, bottom: ArrowDownToLine, right: ArrowRightToLine };
const HS: readonly AlignH[] = ["left", "center", "right"];
const VS: readonly AlignV[] = ["top", "center", "bottom"];
const H_ICON: Record<AlignH, LucideIcon> = { left: AlignLeft, center: AlignCenter, right: AlignRight };
const V_ICON: Record<AlignV, LucideIcon> = { top: AlignVerticalJustifyStart, center: AlignVerticalJustifyCenter, bottom: AlignVerticalJustifyEnd };
const H_WORD: Record<AlignH, string> = { left: "left", center: "centre", right: "right" };
const V_WORD: Record<AlignV, string> = { top: "top", center: "middle", bottom: "bottom" };

export function FlowDock({
  containerRef, actions, canUndo, canRedo, picked, titleOf, edge, port, onPlacePort, align, onAlign,
  settingsOpen, onToggleSettings, multiSelect, onToggleMultiSelect, minimap, onDeselect, armed,
}: FlowDockProps) {
  // CO-PRESENCE: the editor's tools okuro can SHOW (ui_point targets)
  const { ref: coBar } = useCopresenceTarget("ui:flow.toolbar", "The flow tools");
  const { ref: coNew } = useCopresenceTarget("ui:flow.add-node", "Add a node");
  const { ref: coSettings } = useCopresenceTarget("ui:flow.node-settings", "Settings of the selected node");
  const { ref: coMulti } = useCopresenceTarget("ui:flow.multi-select", "Select several nodes");
  const { ref: coUndo } = useCopresenceTarget("ui:flow.undo", "Undo the last change");
  const { ref: coZoom } = useCopresenceTarget("ui:flow.zoom", "Zoom");
  const { ref: coActions } = useCopresenceTarget("ui:flow.node-actions", "Node actions");
  const zoom = useCanvasZoom();

  // ---- home: canvas-level only (go · find · act · tools · view; the primary rightmost)
  const groups: DockGroup[] = [
    { id: "act", items: [
      { id: "new", icon: Plus, label: "New node", primary: true, memberRef: coNew, onSelect: actions.newNode },
    ] },
    { id: "tools", fold: true, items: [
      { id: "multi", icon: SquareDashedMousePointer, memberRef: coMulti, active: multiSelect,
        label: multiSelect ? "Multi-select: on (drag = box-select)" : "Multi-select: off (drag = pan)", onSelect: onToggleMultiSelect },
      { id: "undo", icon: Undo2, label: "Undo (Ctrl+Z)", memberRef: coUndo, disabled: !canUndo, onSelect: actions.undo },
      { id: "redo", icon: Redo2, label: "Redo (Ctrl+Shift+Z)", disabled: !canRedo, onSelect: actions.redo },
    ] },
    { id: "view", fold: true, items: [
      dockZoomItem({ ...zoom, memberRef: coZoom }),
      ...(minimap ? [{ id: "minimap", icon: MapIcon, label: minimap.on ? "Minimap: on" : "Minimap: off",
        active: minimap.on, onSelect: minimap.toggle } satisfies DockItem] : []),
    ] },
  ];

  // ---- element mode: the pick (a long-pressed port picks its node)
  const pickNodes = picked.length ? picked : port ? [port.nodeId] : [];
  const target = useGraphDock(containerRef, { nodes: pickNodes, edge }, { onClear: onDeselect, armed });
  const member = "ui:flow.node-actions";
  const settings: DockItem = { id: "el:settings", icon: Settings2, memberRef: coSettings, active: settingsOpen,
    label: settingsOpen ? "Close node settings" : "Node settings", onSelect: onToggleSettings };
  const ports: DockItem = { id: "el:ports", icon: Cable, member, fold: true, label: "Ports — add an input or an output, rotate them",
    open: (): DockLevel => ({ kind: "items", items: [
      { id: "port:in", icon: ArrowRightToLine, label: "Add input", onSelect: actions.addInput },
      { id: "port:out", icon: ArrowRightFromLine, label: "Add output", onSelect: actions.addOutput },
      { id: "port:rotate", icon: RotateCw, label: "Rotate ports (clockwise)", onSelect: actions.rotate },
    ] }) };
  // a long-pressed port: its side, the icon IS the state; one answer closes it
  const portSide: DockItem | null = port ? { id: "el:port-side", icon: SIDE_ICON[port.side ?? "right"], member,
    label: `Port side — ${port.side ?? "not set"}`,
    open: (): DockLevel => ({ kind: "items", items: SIDES.map((s) => ({ id: `side:${s}`, icon: SIDE_ICON[s],
      label: `Move port to ${s}`, active: port.side === s, closeOnAnswer: true, onSelect: () => onPlacePort(s) })) }) } : null;
  // the 3 × 3 grid as two groups (A1A: groups first, then one group's values); open until ✓
  const openAlign = (level: string | null): DockLevel => {
    const a = align ?? { h: "left", v: "top" };
    if (level === "align:h") return { kind: "items", items: HS.map((h) => ({ id: `halign:${h}`, icon: H_ICON[h],
      label: `Align text ${H_WORD[h]}`, active: a.h === h, onSelect: () => onAlign(h, a.v) })) };
    if (level === "align:v") return { kind: "items", items: VS.map((v) => ({ id: `valign:${v}`, icon: V_ICON[v],
      label: `Align text to the ${V_WORD[v]}`, active: a.v === v, onSelect: () => onAlign(a.h, v) })) };
    return { kind: "items", items: [
      { id: "align:h", icon: H_ICON[a.h], label: `Horizontal — ${H_WORD[a.h]}`, open: openAlign },
      { id: "align:v", icon: V_ICON[a.v], label: `Vertical — ${V_WORD[a.v]}`, open: openAlign },
    ] };
  };
  const alignItem: DockItem | null = align ? { id: "el:align", icon: H_ICON[align.h], member, fold: true,
    label: `Text alignment — ${V_WORD[align.v]} ${H_WORD[align.h]}`, open: openAlign } : null;
  // Duplicate / Delete say what they did, with Undo (component.toast, as Studio's)
  const say = useDockToast();
  const named = (verb: string) => (picked.length === 1 ? `${verb} ${titleOf(picked[0]!)}` : `${verb} ${picked.length} nodes`);
  const undoable = (text: string) => say(text, { action: { label: "Undo", onClick: actions.undo } });
  const duplicate: DockItem = { id: "el:duplicate", icon: CopyPlus, label: "Duplicate", member,
    onSelect: () => { const text = named("Duplicated"); actions.duplicate(); undoable(text); } };
  const handover: DockItem = { id: "el:handover", icon: Share2, label: "Hand over selection", member, fold: true, onSelect: actions.handover };
  const remove: DockItem = { id: "el:delete", icon: Trash2, label: "Delete", member,
    onSelect: () => { const text = picked.length ? named("Deleted") : "Deleted the connection"; actions.remove(); undoable(text); } };

  const items: DockItem[] = !target ? []
    : target.kind === "edge" ? [{ ...remove, label: "Delete connection" }]
      : target.kind === "nodes" ? [settings, duplicate, ports, handover, remove]
        : [settings, duplicate, ports, ...(portSide ? [portSide] : []), ...(alignItem ? [alignItem] : []), handover, remove];

  const at = !!target;
  const dockRoot = React.useCallback((el: HTMLElement | null) => {
    const a = coBar(el);
    const b = at ? coActions(el) : undefined;
    return () => { if (typeof a === "function") a(); if (typeof b === "function") b(); };
  }, [coBar, coActions, at]);

  return (
    <Dock id="flow" label="Flow tools" containerRef={containerRef} groups={groups} rootRef={dockRoot} canvasOverlay
      selection={target ? { key: target.key, element: target.element, items, onClear: onDeselect } : null} />
  );
}
