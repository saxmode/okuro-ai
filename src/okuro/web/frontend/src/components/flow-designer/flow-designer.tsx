// @ts-nocheck  — born untyped (see its creating commit); typing it is tracked debt, not a silence anyone chose here. Measured 2026-10-01: the five files carrying this line produce 951 tsc errors between them, almost all implicit-any. Remove this line only together with that work.
// <!-- AGENT_HEADER
// role: code
// purpose: okuro-flow — the canvas App. Ported from tools/flow-designer; localStorage
//   + file persistence replaced by backend autosave + SSE live-sync. parentNode -> parentId (v12).
// AGENT_HEADER_END -->
import {
  MarkerType,
  addEdge,
  useEdgesState,
  useNodesState,
  useReactFlow,
  useStoreApi,
  useUpdateNodeInternals,
} from "@xyflow/react";
import React from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import { usePaneKeyboardArmed } from "@/lib/pane-active";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { ApiError, flowDesignerApi, flowDesignerEventsUrl } from "@/lib/api";
import { useChrome } from "@/lib/chrome-context";
import { registerSnapshotContext } from "@/lib/handover-context";
import { drawStream, takeStreamDraw } from "@/lib/flow-stream";
import { clearLiveStream, useLiveStream } from "@/shell/chat/live-stream";
import { LEAF_SCOPES, usePublishViewContext } from "@/shell/chat/view-context";
import { useCopresenceEditor, useCopresenceTarget } from "@/shell/chat/copresence";
import { CoMark } from "@/shell/components/CoMark";

import {
  CAT,
  EDGE_STYLES,
  N,
  ORIENTS,
  SIDES,
  TPLN,
  TYPES,
  assemble,
  cleanNode,
  dagreLayout,
  fitContainers,
  foldEdge,
  mergePorts,
  mh,
  migrateGroupEdges,
  migrateNode,
  migrateNodePorts,
  reconcileEdgePorts,
  mw,
  portDir,
  portSide,
  portsOf,
  alignPositions,
  unfoldEdge,
  withRel,
  inkFor,
  BridgeContext,
  EDGE_OPACITY,
  EDGE_WIDTH,
  FlowNode,
  GroupNode,
  LabeledEdge,
  NOOP_BRIDGE,
  PortSelContext,
  vDefault,
} from "@/components/graph/nodes";
import { paintOf, resolvePaint, slotOf, usePaletteSlots } from "@/lib/palette";
import { FlowCanvas, canvasStill, followNodes, userViewport, useInsetView } from "@/components/graph/canvas";
import {
  useEditorSidePanel,
  useGraphClipboard,
  useGraphEditor,
  useGraphHistory,
  useGraphKeyboard,
  useGraphSelection,
} from "@/components/graph/editor";
import { DOCK } from "@/components/ui/dock";
import { FlowDock } from "./flow-toolbar";
import { flowToMermaid } from "./flow-to-mermaid";
import { NodeMediaInspector } from "./node-media-inspector";
// The READER: okuro artifacts linked to the flow, beside the canvas
// (graph.artifacts + node.data.anchor — flow_designer/links.py).
import { ArtifactReader } from "./artifact-reader";
import { parseAnchor } from "./artifact-headings";
import { ArtifactLinks, NodeAnchorField } from "./reader-inspector";
// flow <-> report sync point: the toast, and the request okuro gets
import { SyncToast } from "./sync-toast";
import { reconcilePrompt } from "./reconcile";
import { forgetArtifacts, loadArtifact } from "./reader-data";
import { useChatPanel } from "@/shell/chat/panel-context";
import { HandoverDialog } from "@/components/handover/handover-dialog";
import { MermaidViewer } from "@/components/mermaid/mermaid-viewer";

const NEW_NAME = "Untitled flow";
// How an edge looks with NOTHING selected. Focus mode derives its dimmed and
// highlighted variants from these at render time; save and load reset to them,
// so one viewer's selection is never written into the document. The values
// belong to the shared edge, so /workflows draws the same line.
const BASE_EDGE_OPACITY = EDGE_OPACITY;
const BASE_EDGE_WIDTH = EDGE_WIDTH;
// what the nodes and edges OUTSIDE a section in focus fade to
const SECTION_DIM = 0.35;
// what a node NOT wired to the picked one fades to: the Dock's dim (component.dock: "rest of
// the page 0.42 while an element is selected", ui/dock.css) — its wired neighbours stay at 1,
// /flow's view of the wiring
const DOCK_DIM = 0.42;
// a node title is legible on screen from this size up (zoom-follow's floor)
const READABLE_TITLE_PX = 12;
// zoom-follow waits this long after the reader stops scrolling
const FOLLOW_SETTLE_MS = 300;
// after a node click scrolled the reader: read-led sync stays quiet this long
// (the reader's smooth scroll runs ~0.5 s; its own guard is 1.2 s)
const CLICK_QUIET_MS = 1500;
const rid = () => Math.random().toString(36).slice(2, 10);
// Clockwise port rotation: each bullet advances one quarter-turn. Unset sides
// resolve through the node's orient first (see graph.ts::portSide) then step.
const ROT_SIDE = { right: "bottom", bottom: "left", left: "top", top: "right" };

// Thin delegate — the shared MermaidViewer (zoom/pan + scratch source editor,
// still lazy-loading mermaid into its own chunk) now backs the Mermaid tab.
function MermaidView({ code, accent }: { code: string; accent?: string }) {
  return <MermaidViewer code={code} accent={accent} />;
}

// thin wrapper: render an okuro Select from a value + [value,label] options.
// value="" / undefined shows the placeholder (radix forbids empty-string items).
function FSelect({ value, onValueChange, options, placeholder, className, title }) {
  return (
    <Select value={value || undefined} onValueChange={onValueChange}>
      <SelectTrigger size="sm" className={className || "w-full"} title={title}>
        <SelectValue placeholder={placeholder} />
      </SelectTrigger>
      <SelectContent>
        {options.map((o) => {
          const [v, l] = Array.isArray(o) ? o : [o, o];
          return (
            <SelectItem key={v} value={v}>
              {l}
            </SelectItem>
          );
        })}
      </SelectContent>
    </Select>
  );
}

/**
 * Default for a mount with no router around it — the read-only embed, a test.
 * The address is a convenience: a designer that cannot write it still works,
 * and that beats reaching for `history` when no router is listening.
 */
const NOOP_SYNC_ID = () => {};

/**
 * WHAT THE DOCUMENT IS — the projection "did something change?" is asked of.
 *
 * `serialize()` writes more than the author wrote. Three things in it are
 * somebody else's, and each settles at a time the load window cannot predict:
 *
 *   `measured`        the canvas measuring a node (a markdown note reflows after
 *                     its body renders)
 *   edge `stroke` and `markerEnd.color`
 *                     a pure function of the SOURCE NODE's colour and the live
 *                     palette — there is no per-edge picker. Legacy flows carry
 *                     `#rrggbb` here; the colour-sync effect rewrites it to
 *                     `var(--category-N)`, and WHICH N depends on whether the
 *                     engine sheet is readable at that instant
 *                     (`nearestCategory` answers category-1 for every hex while
 *                     it is not)
 *   viewport          the camera
 *
 * All three stay IN THE PAYLOAD — a real edit carries whatever they are by then
 * — and stay OUT of the comparison, so none of them can be the reason for a
 * write however late it settles. Anything the author can change reaches the
 * comparison through something else: recolouring a node changes `data.color`,
 * rewiring changes source/target, labelling changes `data.label`.
 *
 * Measured 2026-11-08: with these in the comparison, a second apply of an
 * untouched legacy flow (dev double-boot; an SSE reload in production) whose
 * render landed after the 60 ms load window wrote a revision whose only
 * difference from the stored graph was this paint.
 */
const unpaintEdge = (e) => {
  if (!e) return e;
  const { style, markerEnd, ...rest } = e;
  const { stroke, ...st } = style || {};
  const out = { ...rest, style: st };
  if (markerEnd) {
    const { color, ...me } = markerEnd;
    out.markerEnd = me;
  }
  return out;
};
const authoredGraph = (g) => ({
  nodes: (g.nodes || []).map((n) => {
    if (!n || n.measured === undefined) return n;
    const { measured, ...rest } = n;
    return rest;
  }),
  edges: (g.edges || []).map(unpaintEdge),
  settings: g.settings,
});

/** flow id -> the linked artifact okuro is bringing in step with it (see `reconciling`). */
const RECONCILING = new Map();

export function FlowDesigner({
  flowId,
  embed = false,
  syncId = NOOP_SYNC_ID,
}: {
  flowId: string | null;
  embed?: boolean;
  /** Put `id` into the address THROUGH THE ROUTER. See useGraphEditor's own
   *  `syncId` doc for why this module must not touch `history` itself. */
  syncId?: (id: string | null) => void;
}) {
  // The stream's onDone resolves long after this render, so it reads the
  // callback through a ref rather than closing over one.
  const syncIdRef = React.useRef(syncId);
  syncIdRef.current = syncId;
  // Inline-edit callbacks handed to the nodes through BridgeContext.
  //
  // Two layers on purpose. The SLOTS are filled by plain assignment further
  // down, at each handler's own definition site, so every callback keeps
  // closing over the current render exactly as it did when these lived on a
  // module-level object. The PROVIDED value is a stable set of thunks that read
  // through the ref, so supplying it never re-renders every node. What changed
  // versus the old global is scope alone: this ref belongs to one FlowDesigner
  // instance, so a second editor on the same page can no longer clobber it.
  const bridgeRef = React.useRef({ ...NOOP_BRIDGE });
  const bridge = bridgeRef.current;
  const bridgeValue = React.useMemo(
    () =>
      Object.fromEntries(
        Object.keys(NOOP_BRIDGE).map((k) => [k, (...args) => bridgeRef.current[k](...args)]),
      ),
    [],
  );
  const [nodes, setNodes, onNodesChange] = useNodesState([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState([]);
  const [selId, setSelId] = React.useState(null);
  const [msg, setMsg] = React.useState("");
  // Edges the loaded document stores but that CANNOT be drawn, because their
  // endpoint node does not exist. reconcileEdgePorts repairs every other
  // cause; this one has nothing to attach to, so the only honest treatment is
  // to say so. It was silent before, and one stored flow showed 35 stored
  // edges as 0 drawn connections with no indication at all.
  const [undrawable, setUndrawable] = React.useState({ dangling: 0, portless: 0 });
  const [estyle, setEstyle] = React.useState("default");
  // Tablet multi-select mode: one-finger drag draws a selection box instead of
  // panning the canvas (pinch-zoom + two-finger pan stay active either way).
  const [multiSelect, setMultiSelect] = React.useState(false);
  // Port selected (via long-press) for re-placement: {nodeId, io, portId} | null.
  const [selPort, setSelPort] = React.useState(null);
  const [portMode, setPortMode] = React.useState(() => {
    try {
      return localStorage.getItem("fd-mode") || "quad";
    } catch (e) {
      return "quad";
    }
  });
  // an act the Dock reports itself (a toast with Undo) runs QUIETLY: no second message here
  const quiet = React.useRef(false);
  const quietly = (fn) => () => {
    quiet.current = true;
    try {
      fn();
    } finally {
      quiet.current = false;
    }
  };
  const flash = (m) => {
    if (quiet.current) return;
    setMsg(m);
    setTimeout(() => setMsg(""), 1500);
  };
  // The default node/edge colour is the ENGINE's accent, as a var: SVG strokes
  // and xyflow markers take var() strings, so it follows a kit switch live. The
  // old resolved-hex snapshot (useMemo([])) went stale on every switch.
  // Sinks that truly need a literal (mermaid source) call resolvePaint at the
  // moment they render.
  const ACCENT = "var(--color-accent)";
  const paletteSlots = usePaletteSlots();
  const idc = React.useRef(1);
  const fileRef = React.useRef(null);
  const nodesRef = React.useRef(nodes);
  nodesRef.current = nodes;
  const edgesRef = React.useRef(edges);
  edgesRef.current = edges;

  // L2 snapshot context — hand over the live graph (nodes + edges), not just
  // pixels, so a captured flow snapshot carries the editable structure. Refs are
  // stable; the builder reads the current graph at capture time.
  React.useEffect(() => {
    return registerSnapshotContext(() => ({
      entity: { type: "flow", id: flowId },
      data: { nodes: nodesRef.current, edges: edgesRef.current },
    }));
  }, [flowId]);
  const rf = useReactFlow ? useReactFlow() : null;
  // fits frame the part the Dock's home slot leaves free (graph/canvas useInsetView, N8)
  const insetView = useInsetView();
  // okuro's pans are not the document's viewport (canvas-copresence.tsx).
  const rfStore = useStoreApi();
  // live handler table for the global keydown listener (empty-deps effect) — kept
  // current each render so shortcuts never fire a stale closure. See doSaveRef.
  const actionsRef = React.useRef({});
  // edge stroke is a pure function of its source node's colour (there is no
  // per-edge colour picker) — outgoing connections inherit the source node.
  const nodeColor = React.useCallback(
    (id, list) => paintOf((list || nodesRef.current).find((n) => n.id === id)?.data?.color) || ACCENT,
    [ACCENT],
  );
  // the minimap's paint: each node in its palette slot, muted toward the
  // ground; the nodes in focus (the section ringed, the selection) in the
  // accent. Engine tokens only.
  const minimapPaint = React.useMemo(
    () => ({
      nodeColor: (n) => {
        if (n.selected || String(n.className || "").includes("fd-sec-focus")) return "var(--color-accent)";
        const p = paintOf(n.data && n.data.color);
        return p
          ? `color-mix(in srgb, ${p} 55%, var(--color-surface))`
          : "color-mix(in srgb, var(--color-fg-muted) 40%, var(--color-surface))";
      },
    }),
    [],
  );
  const selection = useGraphSelection(nodes);
  const selCount = selection.count;
  const sel = selection.single;
  const multi = selCount > 1;
  // id of the currently selected edge (canvas edge-click sets data.__sel) — the
  // Dock flies to it with Delete, so a connection is deletable without a keyboard.
  const selEdgeId = React.useMemo(() => edges.find((e) => e.data && e.data.__sel)?.id || null, [edges]);
  // what the Dock is at (FlowDock → graph/editor useGraphDock): the picked nodes' ids
  const pickedIds = React.useMemo(() => selection.nodes.map((n) => n.id), [selection]);
  // the focus (selId: what is lit, what fades) follows the one pick however it was made — a
  // click, a Duplicate, a paste. A Duplicate picks the copy and the Dock flies to it, while the
  // focus stayed on the original and faded the copy the bar was at (round-2 review)
  const onePick = pickedIds.length === 1 ? pickedIds[0] : null;
  React.useEffect(() => {
    if (onePick) setSelId(onePick);
  }, [onePick]);
  // ---- reader: linked artifacts + the split pane ----
  const [linked, setLinked] = React.useState([]);
  const [readerOpen, setReaderOpen] = React.useState(() => {
    try {
      return localStorage.getItem("fd-reader-open") === "1";
    } catch (e) {
      return false;
    }
  });
  const readerOpenRef = React.useRef(readerOpen);
  readerOpenRef.current = readerOpen;
  // the canvas minimap — per browser, default on
  const [minimapOn, setMinimapOn] = React.useState(() => {
    try {
      return localStorage.getItem("fd-minimap") !== "0";
    } catch (e) {
      return true;
    }
  });
  const toggleMinimap = () =>
    setMinimapOn((v) => {
      try {
        localStorage.setItem("fd-minimap", v ? "0" : "1");
      } catch (e) {}
      return !v;
    });
  const [readerW, setReaderW] = React.useState(() => {
    try {
      const v = +localStorage.getItem("fd-reader-w");
      return v >= 280 ? v : 520;
    } catch (e) {
      return 520;
    }
  });
  // the section the reader should show (the selected node's anchor) and the
  // nodes a reader heading asked to highlight — both PROJECTIONS, never saved
  const [readerFocus, setReaderFocus] = React.useState(null);
  // THE SECTION IN FOCUS — one at a time: {artifact, slug, ids, by} where by
  // is "read" (the user is reading it: read-led sync) or "pick" (a reader
  // heading's node chip). Its nodes are ringed and everything else dimmed; the
  // reader marks the section. A selected node outranks it (see readerActive).
  const [section, setSection] = React.useState(null);
  const secIds = React.useMemo(() => (section && section.ids.length ? new Set(section.ids) : null), [section]);
  // the flow <-> report sync point (flow_designer/sync.py) and the toast
  const [syncStatus, setSyncStatus] = React.useState(null);
  const [readerReload, setReaderReload] = React.useState(0);
  // the artifact okuro is reconciling for this flow. Kept per FLOW at module
  // scope: okuro's own save streams onto the canvas and can remount this
  // editor mid-turn (measured live 2026-11-12) — the toast must still say
  // okuro is on it, not offer the same action again.
  const [reconciling, setReconcilingState] = React.useState(() => (flowId && RECONCILING.get(flowId)) || null);
  const setReconciling = (aid) => {
    const id = currentIdRef.current;
    if (id) {
      if (aid) RECONCILING.set(id, aid);
      else RECONCILING.delete(id);
    }
    setReconcilingState(aid);
  };
  const [syncHidden, setSyncHidden] = React.useState({}); // "<aid>|<rev>|<version>" -> true
  const chatPanel = useChatPanel();
  const [sideW, setSideW] = React.useState(() => {
    try {
      const v = +localStorage.getItem("fd-sidew");
      return v >= 240 && v <= 720 ? v : 300;
    } catch (e) {
      return 300;
    }
  });
  // Side panel collapse — the shared graph/editor policy "selection": hidden
  // by default so a fresh canvas is full-width, opens on desktop the moment a
  // node is selected, closes when the selection clears; on a phone it is a
  // drawer behind the frame's config opener. A manual toggle can pin it.
  // TIGHT PANE (owner ruling A, 2026-11-12): with the reader open, would the
  // flow pane — after the inspector took its column — still hold the canvas's
  // own furniture (the Dock, minimap, follow toggle)? Measured,
  // see the effect below. When it would not, a selection does not open the
  // inspector; an explicit request (Inspector button, settings tool,
  // double-click) still does.
  const [paneTight, setPaneTight] = React.useState(false);
  const holdInspector = readerOpen && paneTight;
  const { collapsed: sideCollapsed, setCollapsed: setSideCollapsed } = useEditorSidePanel({
    selCount,
    policy: "selection",
    openerLabel: "inspector",
    holdAutoOpen: holdInspector,
  });
  // Phone header: the controls behind ⋯ (owner ruling W6). Inert on desktop.
  const [topMore, setTopMore] = React.useState(false);
  // Side-panel section collapse — open/closed per section id, persisted so a
  // power user's layout survives reloads. Defaults resolved at render time.
  const [secOpen, setSecOpen] = React.useState(() => {
    try {
      return JSON.parse(localStorage.getItem("fd-sections") || "{}") || {};
    } catch (e) {
      return {};
    }
  });
  const toggleSec = React.useCallback((id, val) => {
    setSecOpen((m) => {
      const next = { ...m, [id]: val };
      try {
        localStorage.setItem("fd-sections", JSON.stringify(next));
      } catch (e) {
        /* ignore */
      }
      return next;
    });
  }, []);
  // App chrome (left pulse panel + top nav) is owned by the shell — hidden via
  // the pulse-sidepanel toggle, not from here. The flow only reads chrome state
  // (Esc restore) and restores it on unmount; the inspector is a separate control.
  const chrome = useChrome();
  // Restore chrome when leaving the flow page so other pages keep their chrome.
  React.useEffect(() => () => chrome.show(), [chrome.show]);
  /**
   * D7 · A `window`-LEVEL LISTENER MUST NOT BE ARMED OFF-SCREEN. The shell
   * keeps ONE leaf per topic mounted — five panes counted live on a single
   * address — so this editor's global keydown stayed armed while the user was
   * reading a different topic, and an Escape there would have exited a
   * full-screen state they could not see.
   *
   * Read ONCE into a const and used as a GUARD, never wrapped around the hook:
   * `armed && useEffect(...)` is a conditional hook, which is how the p4
   * DELIVER pane-gate adoption broke out loud.
   */
  const kbdArmed = usePaneKeyboardArmed();
  // Esc exits full-screen — a safety hatch since the nav is hidden while in it.
  React.useEffect(() => {
    if (!chrome.hidden || !kbdArmed) return;
    const onEsc = (e) => {
      if (e.key === "Escape") chrome.show();
    };
    window.addEventListener("keydown", onEsc);
    return () => window.removeEventListener("keydown", onEsc);
  }, [chrome.hidden, chrome.show, kbdArmed]);
  // Hide all port (connection-dot) labels — declutters the canvas; handles stay live.
  const [hidePortLabels, setHidePortLabels] = React.useState(() => {
    try {
      return localStorage.getItem("fd-hide-plabels") === "1";
    } catch (e) {
      return false;
    }
  });
  // View mode — "flow" (interactive canvas) | "mermaid" (read-only rendered diagram).
  const [view, setView] = React.useState("flow");
  const [mermaidCode, setMermaidCode] = React.useState("");

  // ---- chat-to-draw: prompt okuro's agent to draw/edit the flow ----
  const [chatOpen, setChatOpen] = React.useState(false);
  const [chatPrompt, setChatPrompt] = React.useState("");
  const [chatBusy, setChatBusy] = React.useState(false);
  const [chatLog, setChatLog] = React.useState([]); // {kind, text}[]
  const chatLogRef = React.useRef(null);
  const pushLog = (kind, text) => setChatLog((l) => [...l.slice(-79), { kind, text }]);
  React.useEffect(() => {
    if (chatLogRef.current) chatLogRef.current.scrollTop = chatLogRef.current.scrollHeight;
  }, [chatLog, chatOpen]);

  // ---- okuro-flow: backend state ----
  const origin = React.useRef(rid()).current;
  const [flowList, setFlowList] = React.useState([]);
  const [currentId, setCurrentId] = React.useState(flowId || null);
  const [flowName, setFlowName] = React.useState(NEW_NAME);
  const [streamStatus, setStreamStatus] = React.useState(null); // phase text, or null
  const [streamElapsed, setStreamElapsed] = React.useState(0); // seconds
  const drawCountRef = React.useRef(0);
  const streamTimerRef = React.useRef(null);
  const [flowDesc, setFlowDesc] = React.useState("");
  // Hand-over: Content IR for the shared HandoverDialog, built from the
  // current node/edge selection when "Hand over" is clicked — null closes it.
  const [handoverContent, setHandoverContent] = React.useState(null);
  // Boot gate: autosave is armed 120ms AFTER the first load settles, so nothing
  // the canvas does while mounting looks like a user edit. /flow-specific —
  // this editor marks dirty from an effect over the graph, so it needs a window
  // in which that effect is inert.
  const bootedRef = React.useRef(false);
  // Late-bound for the coordinator: serialize and adoptDoc are defined further
  // down (adoptDoc needs the coordinator's own bookkeeping).
  const serializeRef = React.useRef(() => ({ nodes: [], edges: [] }));
  const adoptRef = React.useRef(() => {});
  // The write coordinator — shared with /workflows. Debounce, one save in
  // flight, the empty-canvas clobber guard, base_rev and 409 adoption.
  const editor = useGraphEditor({
    api: {
      create: (body) => flowDesignerApi.create(body),
      upsert: (id, body) => flowDesignerApi.upsert(id, body),
    },
    origin,
    defaultName: NEW_NAME,
    initialId: flowId || null,
    syncId,
    serialize: () => serializeRef.current(),
    // The no-op guard asks the same question the dirty effect does: has the AUTHORED
    // content moved? Without this it compared the whole payload, so a late paint or a
    // re-measure made an untouched flow look edited the moment anything else raised
    // the dirty flag.
    shapeOf: authoredGraph,
    getName: () => flowNameRef.current,
    getDescription: () => flowDescRef.current,
    getNodeCount: () => nodesRef.current.length,
    adopt: (d) => adoptRef.current(d),
    flash: (m) => flash(m),
    conflictMessage: "reloaded — this flow was changed elsewhere",
    // currentId is also STATE here, because the flow picker renders from it.
    // The ref is authoritative; this keeps the picker honest.
    onSaved: (d) => {
      setCurrentId(d.id);
      refreshList();
    },
  });
  const {
    saveState,
    setSaveState,
    scheduleSave,
    doSave,
    markDirty,
    adoptMeta,
    resetMeta,
    clearTimer,
    currentIdRef,
    loadingRef,
    dirtyRef,
    loadGenRef,
  } = editor;

  React.useEffect(() => {
    setEdges((es) => es.map((e) => ({ ...e, type: "labeled", data: { ...(e.data || {}), pstyle: estyle } })));
  }, [estyle]);
  const edgeTypes = React.useMemo(() => ({ labeled: LabeledEdge }), []);
  const normEdge = (e) => ({
    ...e,
    type: "labeled",
    // opacity/strokeWidth are FORCED to base, not merged from the stored edge:
    // documents written before focus mode became derived carry a previous
    // viewer's dimming, and merging would keep rendering it forever.
    style: {
      ...(e.style || {}),
      stroke: (e.style && e.style.stroke) || ACCENT,
      opacity: BASE_EDGE_OPACITY,
      strokeWidth: BASE_EDGE_WIDTH,
    },
    animated: false,
    zIndex: 0,
    markerEnd: e.markerEnd || { type: MarkerType.ArrowClosed, color: ACCENT },
    data: { ...(e.data || {}), pstyle: (e.data && e.data.pstyle) || (e.type && e.type !== "labeled" ? e.type : estyle), __editing: undefined },
  });
  // The look of an edge with NOTHING selected. Focus mode is derived from these,
  // and both save and load reset to them, so a document never carries one
  // viewer's selection. That includes ReactFlow's own `selected`: selectEdge
  // sets it, and left in, one click on an edge changed what would be written,
  // so the dirty check saved the document (measured 2026-10-11: one edge click
  // → one PUT). Nodes already drop it in cleanNode.
  const stripFocusEdge = ({ selected, ...e }) => ({
    ...e,
    animated: false,
    zIndex: 0,
    style: { ...(e.style || {}), opacity: BASE_EDGE_OPACITY, strokeWidth: BASE_EDGE_WIDTH },
  });
  const stripFocusNode = (n) => {
    if (!n.style || n.style.opacity === undefined) return n;
    const { opacity, ...rest } = n.style;
    return { ...n, style: rest };
  };
  // Drop transient edge-editor flags AND focus decoration on the way out.
  const stripEd = (t) => ({
    nodes: t.nodes.map(stripFocusNode),
    edges: t.edges
      .map((e) => (e.data ? { ...e, data: { ...e.data, __editing: undefined, __sel: undefined } } : e))
      .map(stripFocusEdge),
  });

  // ---- focus mode ----
  //
  // DERIVED, never stored. This used to be an effect that wrote the dimming
  // straight into `nodes` and `edges` state — and those fields are serialized,
  // so merely CLICKING a node changed the document: a full save, a history
  // snapshot, and whatever was selected at the time baked permanently into the
  // stored edge style. Two users clicking one flow could 409 each other without
  // either of them editing anything.
  //
  // Selection is a property of the VIEWER, not of the drawing, so it is applied
  // on the way to the canvas and never on the way to the server. Nothing else
  // changed: the numbers below are the ones the effect used.
  // the section projection wins over the selection's when the section came
  // from a node CLICK with the reader open (that node's section is shown)
  // THE SECTION IS THE ONE TRUTH of the split (owner 2026-11-13: "the scene is
  // always the same", whatever triggered it). A selection used to outrank a
  // read section here and in readerActive — after a click, scrolling moved
  // the camera while the ring and the text mark stayed on the clicked one.
  const sectionLit = !!secIds;
  const focusNodes = React.useMemo(() => {
    if (sectionLit) {
      // the section in focus (read, picked or clicked): its nodes ringed with
      // a halo, the rest dimmed — a projection only, never saved
      return nodes.map((n) =>
        secIds.has(n.id)
          ? { ...n, className: ((n.className || "") + " fd-sec-focus").trim() }
          : { ...n, style: { ...n.style, opacity: SECTION_DIM } },
      );
    }
    if (!selId) return nodes;
    const conn = new Set([selId]);
    edges.forEach((e) => {
      if (e.source === selId) conn.add(e.target);
      if (e.target === selId) conn.add(e.source);
    });
    return nodes.map((n) => ({ ...n, style: { ...n.style, opacity: conn.has(n.id) ? 1 : DOCK_DIM } }));
  }, [nodes, edges, selId, secIds, sectionLit]);

  const focusEdges = React.useMemo(
    () =>
      edges.map((e) => {
        const isc = !sectionLit && !!selId && (e.source === selId || e.target === selId);
        // section focus: an edge between two of its nodes stays at full strength
        const ins = sectionLit && secIds.has(e.source) && secIds.has(e.target);
        return {
          ...e,
          animated: isc,
          zIndex: isc || ins ? 20 : 0,
          style: {
            ...e.style,
            opacity: sectionLit ? (ins ? 1 : SECTION_DIM) : selId ? (isc ? 1 : 0.16) : BASE_EDGE_OPACITY,
            strokeWidth: isc ? 2.6 : ins ? 2.2 : BASE_EDGE_WIDTH,
          },
        };
      }),
    [edges, selId, secIds, sectionLit],
  );

  // keep edge stroke in sync with source-node colour — single source of truth so
  // recolour / load / paste / group-member changes all propagate to outgoing edges.
  React.useEffect(() => {
    setEdges((es) => {
      let changed = false;
      const next = es.map((e) => {
        const col = nodeColor(e.source, nodes);
        if ((e.style && e.style.stroke) === col && e.markerEnd && e.markerEnd.color === col) return e;
        changed = true;
        return {
          ...e,
          style: { ...(e.style || {}), stroke: col },
          markerEnd: { ...(e.markerEnd || { type: MarkerType.ArrowClosed }), color: col },
        };
      });
      return changed ? next : es;
    });
    // `paletteSlots` is the engine sheet's change signal (usePaletteSlots re-reads on
    // `okuro:engine-sheet-changed`). nearestCategory() reads the live sheet, so a palette
    // that arrives after the load changes what a legacy hex maps to — and without this
    // the edges kept whatever the FIRST read gave until some unrelated render re-ran the
    // effect. The result is derived paint, which is not an edit (authoredGraph).
  }, [nodes, nodeColor, paletteSlots]);

  // explicit edge selection (drives the waypoint handles) — does not rely on
  // ReactFlow's internal `selected`, which the okuro canvas doesn't surface.
  const selectEdge = React.useCallback((id) => {
    setSelId(null);
    setEdges((es) => es.map((e) => ({ ...e, selected: e.id === id, data: { ...(e.data || {}), __sel: e.id === id || undefined } })));
  }, []);
  const clearEdgeSel = React.useCallback(() => {
    setEdges((es) =>
      es.some((e) => e.data && e.data.__sel)
        ? es.map((e) => (e.data && e.data.__sel ? { ...e, selected: false, data: { ...e.data, __sel: undefined } } : e))
        : es,
    );
  }, []);
  // the Dock goes home (Esc): nothing picked — no node, no connection, no port
  const deselectAll = React.useCallback(() => {
    setNodes((ns) => (ns.some((n) => n.selected) ? ns.map((n) => (n.selected ? { ...n, selected: false } : n)) : ns));
    setSelId(null);
    setSelPort(null);
    clearEdgeSel();
  }, [clearEdgeSel]);

  const delEdge = (id) => setEdges((es) => es.filter((e) => e.id !== id));
  bridge.EDGE_EDIT = (id) => setEdges((es) => es.map((e) => ({ ...e, data: { ...(e.data || {}), __editing: e.id === id } })));
  bridge.EDGE_SET = (id, v) =>
    setEdges((es) => es.map((e) => (e.id === id ? { ...e, data: { ...(e.data || {}), label: (v || "").trim() || undefined, __editing: false } } : e)));
  // Q2 spike: draggable waypoints. Component owns add/move/remove, persists the
  // final array here. Empty/undefined clears back to the auto-routed path.
  bridge.EDGE_WAYPOINTS = (id, wps) =>
    setEdges((es) =>
      es.map((e) => (e.id === id ? { ...e, data: { ...(e.data || {}), waypoints: wps && wps.length ? wps : undefined } } : e)),
    );
  const nodeTitle = (id) => {
    const n = nodes.find((x) => x.id === id);
    return n ? n.data.title || id : id;
  };
  const updateNodeInternals = useUpdateNodeInternals();
  const refresh = (id) => setTimeout(() => updateNodeInternals(id), 0);
  const fitSoon = () => {
    if (rf)
      setTimeout(() => {
        try {
          insetView.fit({ duration: 300, padding: 0.2 });
        } catch (e) {}
      }, 40);
  };
  const nodeTypes = React.useMemo(
    () => ({
      node: (props) => <FlowNode {...props} mode={portMode} />,
      group: (props) => <GroupNode {...props} mode={portMode} />,
    }),
    [portMode],
  );
  React.useEffect(() => {
    try {
      localStorage.setItem("fd-mode", portMode);
    } catch (e) {}
    const t = setTimeout(() => {
      nodes.forEach((n) => {
        try {
          updateNodeInternals(n.id);
        } catch (e) {}
      });
    }, 60);
    return () => clearTimeout(t);
  }, [portMode]);

  const onConnect = React.useCallback(
    (c) => {
      const col = nodeColor(c.source);
      setEdges((es) =>
        addEdge(
          {
            ...c,
            type: "labeled",
            data: { pstyle: estyle },
            style: { stroke: col, strokeWidth: BASE_EDGE_WIDTH, opacity: BASE_EDGE_OPACITY },
            markerEnd: { type: MarkerType.ArrowClosed, color: col },
          },
          es,
        ),
      );
    },
    [estyle, nodeColor],
  );
  const onNodesDelete = React.useCallback((dels) => {
    const ids = new Set(dels.map((d) => d.id));
    setEdges((es) => es.filter((e) => !ids.has(e.source) && !ids.has(e.target)));
  }, []);

  // ---- copy / paste ----
  // The shared graph/editor clipboard; what is /flow's own is a GROUP: its
  // members, inner edges and member-derived port ids get fresh ids too.
  const { copy: doCopy, paste: doPaste, duplicate: doDuplicate } = useGraphClipboard({
    getNodes: () => nodesRef.current,
    getEdges: () => edgesRef.current,
    setNodes,
    setEdges,
    newId: (base, kind) => (kind === "edge" ? "e" + idc.current++ : base + "-c" + idc.current++),
    prepare: (nn, orig) => {
      if (nn.type !== "group" || !nn.data) return;
      const memMap = {};
      (nn.data.members || []).forEach((m) => {
        memMap[m.id] = m.id + "-c" + idc.current++;
      });
      nn.data.members = (nn.data.members || []).map((m) => ({ ...m, id: memMap[m.id] }));
      nn.data.innerEdges = (nn.data.innerEdges || []).map((e) => ({
        ...e,
        id: "e" + idc.current++,
        source: memMap[e.source] || e.source,
        target: memMap[e.target] || e.target,
      }));
      const pr = {};
      const fix = (p) => {
        const nm = memMap[p.m] || p.m;
        const np = { ...p, m: nm, id: p.id.slice(0, 3) + nm + "__" + p.mh };
        pr[p.id] = np.id;
        return np;
      };
      nn.data.ports = portsOf(nn.data).map(fix);
      delete nn.data.ins;
      delete nn.data.outs;
      return pr;
    },
    afterPaste: (pasted) => {
      pasted.forEach((n) => refresh(n.id));
      setTimeout(() => setNodes((ns) => fitContainers(ns)), 80);
    },
    onFlash: flash,
  });

  // Trash the selected node(s) and any edges touching them — or, when only a
  // connection is selected, delete that edge. Nodes take priority when both a
  // node and an edge somehow carry a selection flag.
  const deleteSel = () => {
    const ids = new Set(nodesRef.current.filter((n) => n.selected).map((n) => n.id));
    if (ids.size) {
      setEdges((es) => es.filter((e) => !ids.has(e.source) && !ids.has(e.target)));
      setNodes((ns) => ns.filter((n) => !ids.has(n.id)));
      setSelId(null);
      flash("deleted " + ids.size + " node" + (ids.size > 1 ? "s" : ""));
      return;
    }
    const eid = edgesRef.current.find((e) => e.data && e.data.__sel)?.id;
    if (eid) {
      delEdge(eid);
      flash("deleted connection");
      return;
    }
    flash("select a node or connection first");
  };

  // Rotate every port on the selected node(s) one quarter-turn clockwise, so a
  // right-side bullet lands on the bottom, then left, then top, then right.
  // Applies to nodes and groups alike (both keep one ordered data.ports list).
  // Each port's CURRENT side is resolved through the node's orient first, so a
  // rotation of a vertical node steps from where it is actually drawn.
  const rotatePorts = () => {
    const ids = new Set(nodesRef.current.filter((n) => n.selected).map((n) => n.id));
    if (!ids.size) {
      flash("select a node first");
      return;
    }
    setNodes((ns) =>
      ns.map((n) =>
        ids.has(n.id)
          ? {
              ...n,
              data: {
                ...n.data,
                ports: portsOf(n.data).map((p) => ({ ...p, side: ROT_SIDE[portSide(p, n.data.orient)] })),
              },
            }
          : n,
      ),
    );
    ids.forEach((id) => refresh(id));
    flash("rotated ports");
  };

  // Flatten selected nodes into a readable markdown outline — mirrors the
  // backend's ContentIR._subgraph_to_md so a flow→notes/prism handover still
  // carries a body even though this path builds the IR client-side.
  const subgraphToMd = (selNodes) => {
    const lines = [];
    for (const n of selNodes) {
      const data = (n && n.data) || {};
      const title = data.title || data.tag || "";
      const sub = data.sub || "";
      const body = data.body || "";
      if ((data.cat === "title" || data.cat === "mdnote") && body) {
        lines.push(body);
        continue;
      }
      if (title) lines.push("- **" + title + "**" + (sub ? " — " + sub : ""));
    }
    return lines.join("\n").trim();
  };

  // "Hand over →": lift the selected nodes + the edges between them into a
  // Content IR and open the shared HandoverDialog (see components/handover).
  const openHandover = () => {
    const selNodes = nodesRef.current.filter((n) => n.selected);
    if (!selNodes.length) {
      flash("select a node first");
      return;
    }
    const ids = new Set(selNodes.map((n) => n.id));
    const selEdges = edgesRef.current.filter((e) => ids.has(e.source) && ids.has(e.target));
    setHandoverContent({
      kind: "subgraph",
      title: flowName || "Flow selection",
      body_md: subgraphToMd(selNodes),
      structured: {
        nodes: selNodes.map((n) => ({ ...n, selected: false })),
        edges: selEdges,
      },
      source: { tool: "flow", id: currentId || undefined, label: flowName || undefined },
    });
  };

  // ---- undo / redo ----
  const cleanState = () => ({
    nodes: nodesRef.current.map((n) => {
      const { selected, ...r } = n;
      return { ...r, style: n.style ? { ...n.style, opacity: undefined } : n.style };
    }),
    edges: edgesRef.current.map((e) => (e.data ? { ...e, data: { ...e.data, __editing: undefined } } : e)),
  });
  // The stack itself is the shared graph/editor history; what an undo step
  // holds (cleanState) and how one is put back stay this editor's.
  const { undo, redo, reset: resetHistory, canUndo, canRedo } = useGraphHistory({
    snapshot: () => JSON.stringify(cleanState()),
    apply: (str) => {
      const s = JSON.parse(str);
      setNodes((s.nodes || []).map((n) => ({ ...n, selected: false })));
      setEdges(s.edges || []);
      setSelId(null);
    },
    watch: [nodes, edges],
    onFlash: flash,
  });

  const onNodeDragStop = React.useCallback(() => setNodes((ns) => fitContainers(ns)), []);

  // The shared graph/editor keyboard: undo/redo, copy/paste, WASD align and
  // the Space-pan guard. What stays /flow's own is passed as `extra`.
  useGraphKeyboard({
    armed: kbdArmed,
    actions: () => {
      const a = actionsRef.current;
      return {
        undo: a.undo,
        redo: a.redo,
        copy: a.doCopy,
        paste: a.doPaste,
        align: a.alignSel,
        extra: (e, k) => {
          if (e.metaKey || e.ctrlKey) {
            if (k === "g") {
              if (e.shiftKey) a.ungroupSel();
              else a.groupSelected();
              return true;
            }
            if (k === "i") {
              a.addPortSel("in");
              return true;
            }
            if (k === "o") {
              a.addPortSel("out");
              return true;
            }
            return false;
          }
          // plain keys: per-node visibility toggles on the selected node(s)
          if (e.altKey) return false;
          if (k === "c") return a.togglePart("hideChip");
          if (k === "t") return a.togglePart("hideTitle");
          if (k === "d") return a.togglePart("hideSub");
          return false;
        },
      };
    },
  });

  const addNode = (k) => {
    const t = TPLN[k];
    const id = k + "_" + idc.current++;
    setNodes((ns) =>
      ns.concat(
        N(id, 120 + Math.random() * 340, 90 + Math.random() * 230, t[0], t[1], t[2], t[3], t[4].map((p) => ({ ...p }))),
      ),
    );
  };

  // Click the + on an empty port → spawn a connected "process" node on that
  // side, wired into a matching port on the OPPOSITE side of the new node.
  // dir "source" (output) → new node gets an input on the opposite side and the
  // edge runs orig→new; dir "target" (input) → new node gets an output and the
  // edge runs new→orig.
  const OPP_SIDE = { left: "right", right: "left", top: "bottom", bottom: "top" };
  const portAdd = (nodeId, portId, dir, side) => {
    const src = nodesRef.current.find((n) => n.id === nodeId);
    if (!src) return;
    const W = mw(src, 230);
    const H = mh(src, 110);
    const GAP = 80;
    const NW = 230;
    const NH = 110;
    const opp = OPP_SIDE[side] || "left";
    let x = src.position.x;
    let y = src.position.y;
    if (side === "right") x += W + GAP;
    else if (side === "left") x -= NW + GAP;
    else if (side === "bottom") y += H + GAP;
    else if (side === "top") y -= NH + GAP;
    const nid = "process_" + idc.current++;
    const pid = "p" + idc.current++;
    const newIsTarget = dir === "source";
    const port = { id: pid, label: newIsTarget ? "in" : "out", t: "flow", dir: newIsTarget ? "in" : "out", side: opp };
    const node = N(nid, x, y, "process", "PROC", "Process", "", [port]);
    const conn = newIsTarget
      ? { source: nodeId, sourceHandle: portId, target: nid, targetHandle: pid }
      : { source: nid, sourceHandle: pid, target: nodeId, targetHandle: portId };
    const col = nodeColor(conn.source);
    setNodes((ns) => ns.map((n) => ({ ...n, selected: false })).concat({ ...node, selected: true }));
    setEdges((es) =>
      addEdge(
        { ...conn, type: "labeled", data: { pstyle: estyle }, style: { stroke: col, strokeWidth: BASE_EDGE_WIDTH, opacity: BASE_EDGE_OPACITY }, markerEnd: { type: MarkerType.ArrowClosed, color: col } },
        es,
      ),
    );
    setSelId(nid);
    refresh(nid);
    flash("added connected node");
  };
  bridge.PORT_ADD = portAdd;
  // long-press a port → select it; the Dock then offers Port side at its node.
  bridge.PORT_SELECT = (nodeId, portId) => {
    setSelPort({ nodeId, portId });
    setSelId(nodeId);
    flash("port selected — pick a side");
  };
  // move the long-press-selected port to another side.
  const placePort = (side) => {
    if (!selPort) return;
    const node = nodesRef.current.find((n) => n.id === selPort.nodeId);
    const i = portsOf(node?.data).findIndex((p) => p.id === selPort.portId);
    if (i < 0) return;
    setSide(selPort.nodeId, i, side);
    flash("moved to " + side);
  };
  // current side of the selected port (to highlight the active placement icon).
  const selPortSide = (() => {
    if (!selPort) return null;
    const node = nodes.find((n) => n.id === selPort.nodeId);
    const p = portsOf(node?.data).find((q) => q.id === selPort.portId);
    return p ? portSide(p, node?.data?.orient) : null;
  })();

  const autoLayout = () => {
    setNodes((ns) => dagreLayout(ns, edges));
    flash("auto-laid out");
    fitSoon();
  };

  // ---- grouping ----
  const groupSelected = () => {
    const memberSet = new Set(nodes.filter((n) => n.selected && !n.parentId).map((n) => n.id));
    if (memberSet.size < 2) {
      flash("select 2+ nodes (shift-drag a box)");
      return;
    }
    const members = nodes.filter((n) => memberSet.has(n.id)).map(cleanNode);
    const inner = edges.filter((e) => memberSet.has(e.source) && memberSet.has(e.target));
    const innerKey = new Set(inner.map((e) => e.id));
    const refIn = new Set(),
      refOut = new Set();
    edges.forEach((e) => {
      const sm = memberSet.has(e.source),
        tm = memberSet.has(e.target);
      if (tm && !sm) refIn.add(e.target + "__" + e.targetHandle);
      if (sm && !tm) refOut.add(e.source + "__" + e.sourceHandle);
    });
    const ports = assemble(members, inner, refIn, refOut);
    const ax = members.reduce((s, m) => s + m.position.x, 0) / members.length;
    const ay = members.reduce((s, m) => s + m.position.y, 0) / members.length;
    const gid = "group_" + idc.current++;
    const gnode = {
      id: gid,
      type: "group",
      position: { x: ax, y: ay },
      data: { title: "Group", tag: "GRP", cat: "group", collapsed: true, ports, members: withRel(members), innerEdges: inner },
    };
    const newEdges = edges.filter((e) => !innerKey.has(e.id)).map((e) => foldEdge(e, gid, memberSet));
    setNodes((ns) => ns.filter((n) => !memberSet.has(n.id)).map((n) => ({ ...n, selected: false })).concat({ ...gnode, selected: true }));
    setEdges(newEdges);
    setSelId(gid);
    refresh(gid);
    flash("grouped " + members.length + " nodes");
  };

  const ungroup = (gid) => {
    const g = nodes.find((n) => n.id === gid);
    if (!g || g.type !== "group") return;
    if (g.data.collapsed === false) {
      collapseGroup(gid);
      return;
    }
    const members = (g.data.members || []).map((m) => {
      const { _rel, ...rest } = m;
      return { ...rest, position: { x: g.position.x + (_rel ? _rel.x : 0), y: g.position.y + (_rel ? _rel.y : 0) }, selected: false };
    });
    const newEdges = edges.map((e) => unfoldEdge(e, gid)).concat(g.data.innerEdges || []);
    setNodes((ns) => ns.filter((n) => n.id !== gid).concat(members));
    setEdges(newEdges);
    setSelId(null);
    members.forEach((m) => refresh(m.id));
    flash("ungrouped");
  };

  const expandGroup = (gid) => {
    const g = nodes.find((n) => n.id === gid);
    if (!g || g.type !== "group" || g.data.collapsed === false) return;
    const M = (g.data.members || []).map((m) => {
      const { _rel, ...r } = m;
      return r;
    });
    if (!M.length) {
      flash("empty group");
      return;
    }
    const pad = 20,
      head = 34,
      NW = 250,
      NH = 150,
      gcol = g.data.color;
    const xs = M.map((m) => (m.position ? m.position.x : 0)),
      ys = M.map((m) => (m.position ? m.position.y : 0));
    const minX = Math.min(...xs),
      minY = Math.min(...ys),
      maxX = Math.max(...xs),
      maxY = Math.max(...ys);
    const cW = maxX - minX + NW,
      cH = maxY - minY + NH;
    const W = Math.max(320, cW + pad * 2),
      H = Math.max(190, cH + pad * 2 + head);
    const offX = pad + Math.max(0, (W - pad * 2 - cW) / 2),
      offY = head + pad + Math.max(0, (H - head - pad * 2 - cH) / 2);
    const children = M.map((m) => ({
      ...m,
      parentId: gid,
      selected: false,
      data: gcol ? { ...m.data, color: gcol } : m.data,
      position: { x: (m.position ? m.position.x : 0) - minX + offX, y: (m.position ? m.position.y : 0) - minY + offY },
    }));
    const cw = g.measured?.width || g.width || 230,
      ch = g.measured?.height || g.height || 110,
      cx = g.position.x + cw / 2,
      cy = g.position.y + ch / 2;
    const container = { ...g, position: { x: cx - W / 2, y: cy - H / 2 }, style: { ...(g.style || {}), width: W, height: H }, data: { ...g.data, collapsed: false } };
    const newEdges = edges.map((e) => unfoldEdge(e, gid)).concat(g.data.innerEdges || []);
    setNodes((ns) => ns.filter((n) => n.id !== gid).map((n) => ({ ...n, selected: false })).concat([{ ...container, selected: true }, ...children]));
    setEdges(newEdges);
    setSelId(gid);
    children.forEach((m) => refresh(m.id));
    flash("expanded " + M.length + " nodes");
  };

  const foldOne = (ns, es, gid) => {
    const cont = ns.find((n) => n.id === gid);
    if (!cont) return { nodes: ns, edges: es };
    const kids = ns.filter((n) => n.parentId === gid);
    const set = new Set(kids.map((k) => k.id));
    const members = kids.map((k) => {
      const { parentId, extent, selected, ...r } = k;
      return cleanNode(r);
    });
    const inner = es.filter((e) => set.has(e.source) && set.has(e.target));
    const ik = new Set(inner.map((e) => e.id));
    const refIn = new Set(),
      refOut = new Set();
    es.forEach((e) => {
      const sm = set.has(e.source),
        tm = set.has(e.target);
      if (tm && !sm) refIn.add(e.target + "__" + e.targetHandle);
      if (sm && !tm) refOut.add(e.source + "__" + e.sourceHandle);
    });
    const ports = mergePorts(assemble(members, inner, refIn, refOut), portsOf(cont.data));
    const cW = (cont.style && cont.style.width) || 320,
      cH = (cont.style && cont.style.height) || 190;
    const cx = cont.position.x + cW / 2,
      cy = cont.position.y + cH / 2;
    const gnode = {
      ...cont,
      position: { x: cx - 115, y: cy - 55 },
      style: { ...(cont.style || {}), width: undefined, height: undefined },
      data: { ...cont.data, collapsed: true, members: withRel(members), innerEdges: inner, ports },
    };
    const nedges = es.filter((e) => !ik.has(e.id)).map((e) => foldEdge(e, gid, set));
    return { nodes: ns.filter((n) => n.parentId !== gid && n.id !== gid).concat(gnode), edges: nedges };
  };
  const collapseGroup = (gid) => {
    const r = foldOne(nodes, edges, gid);
    setNodes(r.nodes.map((n) => ({ ...n, selected: n.id === gid })));
    setEdges(r.edges);
    setSelId(gid);
    refresh(gid);
    flash("collapsed");
  };
  bridge.COLLAPSE = collapseGroup;
  const foldAll = () => {
    // Read from refs, NOT closed-over state: serialize() is called from doSave,
    // a useCallback that captures an early-render closure where `nodes` was still
    // empty. Reading state here would serialize a STALE empty graph and autosave
    // a blank canvas over the real one — the original clobber. Refs are live.
    const curNodes = nodesRef.current;
    let ns = curNodes.map(cleanNode),
      es = edgesRef.current;
    curNodes
      .filter((n) => n.type === "group" && n.data.collapsed === false)
      .forEach((c) => {
        const r = foldOne(ns, es, c.id);
        ns = r.nodes;
        es = r.edges;
      });
    return { nodes: ns, edges: es };
  };

  // ---- serialize / apply graph ----
  const serialize = () => {
    const g = stripEd(foldAll());
    let viewport;
    try {
      // The camera okuro moved to show a node is not the document's: a save
      // keeps the viewport the user (or the load) last set.
      const now = rf ? rf.getViewport() : undefined;
      viewport = now ? userViewport(rfStore, now) ?? now : undefined;
    } catch (e) {}
    return { nodes: g.nodes, edges: g.edges, viewport, settings: { portMode, estyle }, artifacts: linked };
  };
  const applyGraph = (graph) => {
    loadingRef.current = true;
    const g = graph || {};
    setLinked(Array.isArray(g.artifacts) ? g.artifacts : []);
    setSection(null);
    setReaderFocus(null);
    if (g.settings) {
      if (g.settings.portMode) setPortMode(g.settings.portMode);
      if (g.settings.estyle) setEstyle(g.settings.estyle);
    }
    // Two load-time normalisations, both for documents written before/outside
    // this client: legacy data.ins/outs become one ordered data.ports (members
    // included), and — defensively — ReactFlow throws (reading 'x' of undefined)
    // if any node lacks a valid position, so a single bad node from an agent/API
    // write would otherwise crash the whole canvas. Coerce a safe default.
    // Three load-time normalisations now, and the third one is new. After the
    // ins/outs -> ports[] rename, reconcile what the EDGES reference against
    // what the nodes DECLARE: React Flow refuses an edge whose handle is not
    // declared and silently does not draw it. Audited 2026-09-15 over the
    // whole store — 40 of 1,306 edges across 15 of 106 flows, and one flow
    // rendered 0 of its 35.
    const edges0 = migrateGroupEdges(g.edges || []).map(normEdge);
    const rec = reconcileEdgePorts(migrateNodePorts(g.nodes || []), edges0);
    setNodes(
      rec.nodes.map((n) => ({
        ...n,
        position:
          n.position && typeof n.position.x === "number" && typeof n.position.y === "number"
            ? n.position
            : { x: 0, y: 0 },
        selected: false,
      })),
    );
    setEdges(edges0);
    // Two kinds of edge cannot be repaired, only reported: one whose endpoint
    // node is GONE, and one attached to a section title or a prose note, which
    // render no handle by design. Silence was the defect this pass was sent to
    // fix — one stored flow showed 35 stored edges as 0 connections.
    setUndrawable({ dangling: rec.dangling.length, portless: rec.portless.length });
    setSelId(null);
    setTimeout(() => {
      if (g.viewport && rf) {
        try {
          rf.setViewport(g.viewport);
        } catch (e) {}
      } else fitSoon();
      loadingRef.current = false;
    }, 60);
  };

  // ---- backend: list / load / save / delete ----
  const refreshList = React.useCallback(async () => {
    try {
      const r = await flowDesignerApi.list();
      setFlowList(r.flows || []);
    } catch (e) {}
  }, []);

  // Apply an already-fetched doc to the canvas. Used by loadFlow and by the
  // 409-conflict reconciler (adopt the server's authoritative version).
  const adoptDoc = (d) => {
    // Identity, rev and the clobber-guard baseline, plus cancellation of
    // anything the previous flow had in flight.
    adoptMeta(d);
    setCurrentId(d.id);
    setFlowName(d.name || NEW_NAME);
    setFlowDesc(d.description || "");
    applyGraph(d.graph);
    // A different document: its history starts here. An undo must never
    // reach back into the previous flow's graph.
    resetHistory();
    syncId(d.id);
  };

  serializeRef.current = serialize;
  adoptRef.current = adoptDoc;

  const loadFlow = React.useCallback(async (id) => {
    if (!id) return;
    try {
      const d = await flowDesignerApi.get(id);
      adoptDoc(d);
    } catch (e) {
      flash("failed to load flow");
    }
  }, []);


  const flowNameRef = React.useRef(flowName);
  flowNameRef.current = flowName;
  const flowDescRef = React.useRef(flowDesc);
  flowDescRef.current = flowDesc;

  // Send the prompt to the drawing agent. It generates/edits the graph server-side
  // (origin "agent-chat") and we adopt the saved result — covers both fresh draws
  // and edits of the open flow. Live inference activity streams into the chat log.
  const runChat = React.useCallback(async () => {
    const p = chatPrompt.trim();
    if (!p || chatBusy) return;
    setChatBusy(true);
    pushLog("me", p);
    setChatPrompt("");
    try {
      const r = await flowDesignerApi.chat(
        { prompt: p, id: currentIdRef.current, name: flowNameRef.current, graph: serialize() },
        (msg) => pushLog("dim", msg),
      );
      pushLog("ok", `drew ${r.node_count} node${r.node_count === 1 ? "" : "s"} · ${r.edge_count} edge${r.edge_count === 1 ? "" : "s"}`);
      await loadFlow(r.flow.id);
    } catch (e) {
      pushLog("err", (e && e.message) || String(e));
    } finally {
      setChatBusy(false);
    }
  }, [chatPrompt, chatBusy, loadFlow]);

  // The sidebar chat's `draw` action is registered globally (ChatCapabilities)
  // so it works from any view; the in-canvas "✨ Draw with okuro" dock below
  // still handles live-graph edits on the open canvas.

  // Mark dirty when something PERSISTABLE changed — not merely when a state
  // array got a new identity.
  //
  // /workflows reaches the same place by calling markDirty() at its real
  // mutation sites and filtering selection and measurement out. That does not
  // port to this editor: it has ~49 setNodes/setEdges call sites, and a single
  // one left un-marked is an edit that silently never saves — a worse failure
  // than the no-op revisions this replaces. So the rule is enforced ONCE, on
  // the thing that actually matters: what would be written.
  //
  // The comparison is against the previous render's signature, so it needs no
  // knowledge of save state. Selection no longer even reaches here (focus mode
  // is derived now).
  //
  // A MEASUREMENT IS NOT AN EDIT, and the sentence that used to stand here —
  // "ReactFlow's own select/measure changes serialize identically" — is false
  // for any node whose height depends on its rendered content. Measured on
  // 2026-09-15 by recording what actually differed on an in-app gallery click:
  //
  //   measured (note1): {"width":560,"height":593} -> {"width":560,"height":532}
  //   measured (note2): {"width":560,"height":749} -> {"width":560,"height":740}
  //   measured (note3): {"width":560,"height":541} -> {"width":560,"height":635}
  //
  // Three markdown notes reflowing as their bodies render, after applyGraph's
  // 60 ms load window has closed. So OPENING a flow marked it dirty and wrote
  // it straight back — which is why one flow's rev had climbed to 30 with
  // nobody editing it. A cold page load never showed it, because `bootedRef`
  // is still false through the first measurement; it takes an in-app click,
  // which is what every real user does.
  //
  // `measured` stays IN the payload — the canvas wants its sizes persisted —
  // it just does not start the clock. The next real edit carries whatever the
  // current measurements are, which is the behaviour always intended here.
  const dirtySig = (g) => {
    // Viewport is deliberately excluded too: panning is not an edit, and it was
    // not in this effect's dependencies before either. See authoredGraph for the
    // rest of what is left out and why.
    const a = authoredGraph(g);
    return JSON.stringify([a.nodes, a.edges, a.settings, g.artifacts || [], flowName, flowDesc]);
  };
  const prevSigRef = React.useRef(null);
  React.useEffect(() => {
    const g = serialize();
    const sig = dirtySig(g);
    const prev = prevSigRef.current;
    prevSigRef.current = sig;
    if (!bootedRef.current || loadingRef.current) return;
    // THE FIRST OBSERVATION IS A BASELINE, NOT A CHANGE. `prev === null` means
    // this effect has never seen a signature — which cannot be evidence that
    // something changed, and reading it as one is a defect with a measurable
    // cost: clicking a gallery card opened a flow and wrote it straight back
    // with a BYTE-IDENTICAL graph, so one flow's rev had climbed to 30 with
    // nobody editing it. A cold page load never did it (`bootedRef` is still
    // false through the first measurement), so it read as "opening is safe"
    // right up to the first in-app click.
    if (prev === null || sig === prev) return; // nothing persistable changed
    markDirty();
  }, [nodes, edges, flowName, flowDesc, linked]);

  const newFlow = () => {
    // Cancels anything the prior flow had pending and clears identity + rev, so
    // a slow response from it can never land on the blank canvas.
    resetMeta();
    setCurrentId(null);
    setFlowName(NEW_NAME);
    setFlowDesc("");
    setNodes([]);
    setEdges([]);
    setLinked([]);
    setSection(null);
    setSelId(null);
    resetHistory();
    syncId(null);
    setTimeout(() => (loadingRef.current = false), 60);
    flash("new flow");
  };

  /**
   * R5 (372ccdb2), PERMANENT BRANCH — A MODAL, NOT AN ARM, and the weight came
   * from the store rather than from the word "delete".
   *
   * This was the only native browser dialog left in WORK, and a
   * `window.confirm` is the one surface okuro-ds can never style. The spec's
   * Q3 recommended the TASKS two-step; the store says otherwise.
   * `graphdoc/store.py:274::delete_doc` — the SAME store WORKFLOWS uses —
   * runs `DELETE FROM docs` AND `DELETE FROM history` in ONE transaction, with
   * the comment "History dies with its document", because ids are name slugs
   * and leaving snapshots behind would let a later flow of the same name
   * inherit a stranger's history. Nothing survives, so R5 gives it the modal
   * and reserves the arm for acts that can be undone.
   */
  const [pendingDelete, setPendingDelete] = React.useState(false);
  const deleteFlow = async () => {
    const id = currentIdRef.current;
    setPendingDelete(false);
    if (!id) {
      newFlow();
      return;
    }

    try {
      await flowDesignerApi.remove(id, origin);
      newFlow();
      refreshList();
      flash("deleted");
    } catch (e) {
      flash("delete failed");
    }
  };

  // ---- streaming draw: render the agent's flow node-by-node as it writes ----
  const runStreamDraw = React.useCallback(
    async (drawPrompt) => {
      loadingRef.current = true;
      setCurrentId(null);
      setFlowName(NEW_NAME);
      setNodes([]);
      setEdges([]);
      drawCountRef.current = 0;
      setStreamStatus("waking okuro…");
      setStreamElapsed(0);
      const startedAt = Date.now();
      if (streamTimerRef.current) clearInterval(streamTimerRef.current);
      streamTimerRef.current = setInterval(
        () => setStreamElapsed(Math.round((Date.now() - startedAt) / 1000)),
        500,
      );
      try {
        await drawStream(drawPrompt, {
          onActivity: (msg) => {
            // map the backend phase strings to short labels
            const m = /memory/.test(msg)
              ? "reading okuro memory"
              : /agent/.test(msg)
                ? "okuro is thinking"
                : /saving/.test(msg)
                  ? "saving"
                  : msg;
            setStreamStatus(m);
          },
          onMeta: (m) => {
            if (m.name) setFlowName(m.name);
            setStreamStatus(m.name ? `drawing “${m.name}”` : "drawing the graph");
          },
          onNode: (n) => {
            setStreamStatus("drawing the graph");
            // The backend draw pipeline emits ports[] now, but migrateNode is
            // kept on the streamed node: it is a no-op on a canonical node and
            // the safety net for a hand-written or replayed legacy one, which
            // applyGraph never sees on this path.
            setNodes((ns) => ns.concat([migrateNode({ type: "node", selected: false, ...n })]));
            if (rf) setTimeout(() => insetView.fit({ duration: 200, padding: 0.25 }), 30);
          },
          onEdge: (e) => setEdges((es) => es.concat([normEdge(e)])),
          onDone: (r) => {
            setCurrentId(r.flow.id);
            if (r.flow.name) setFlowName(r.flow.name);
            // This wrote `/flow?id=…` — the LEGACY path — while the shell is
            // mounted at /work/flow, so the flow the app had just drawn was
            // not at the address it wrote. Through the router now, which keeps
            // the canonical path and merges the id into the live query.
            syncIdRef.current(r.flow.id);
            if (rf) setTimeout(() => insetView.fit({ duration: 300, padding: 0.2 }), 80);
          },
          onError: (msg) => {
            flash(msg);
            setStreamStatus(null);
          },
        });
      } finally {
        dirtyRef.current = false;
        loadingRef.current = false;
        if (streamTimerRef.current) clearInterval(streamTimerRef.current);
        setStreamStatus(null);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [rf],
  );

  // ---- act in context: the CHAT draws here (ui_stream flow:…, owner ruling 4) ----
  // The chat's JSON lines arrive through the panel's action router into
  // `useLiveStream("flow")` and land on the canvas line by line, exactly like
  // the draw stream above. AUTOSAVE IS OFF while it streams: the chat persists
  // with flow_designer_save (behind its own gate), and an autosave of the
  // half-drawn canvas would be a second, duplicate flow. When that save
  // returns, the router marks the stream SAVED and the canvas loads what was
  // stored (the server lays out what the chat left unplaced).
  const live = useLiveStream("flow");
  const liveSeenRef = React.useRef({ rev: -1, id: "", lines: 0, saved: "" });
  React.useEffect(() => {
    if (!live || embed) return;
    const seen = liveSeenRef.current;
    if (live.rev === seen.rev) return;
    seen.rev = live.rev;
    const fresh = live.id !== seen.id || live.lines.length < seen.lines;
    if (fresh && live.status !== "saved") {
      loadingRef.current = true;
      dirtyRef.current = false;
      if (live.id === "new") {
        setCurrentId(null);
        setFlowName(NEW_NAME);
        setNodes([]);
        setEdges([]);
      }
      seen.lines = 0;
    }
    seen.id = live.id;
    for (const line of live.lines.slice(seen.lines)) {
      const body = (line.node ?? line.edge ?? line) as Record<string, unknown>;
      if (line.type === "meta") {
        if (typeof line.name === "string" && line.name) setFlowName(line.name);
        if (typeof line.description === "string") setFlowDesc(line.description);
      } else if (line.type === "node") {
        const { type: _t, ...node } = body;
        // An agent may leave `position` out (flow_designer_save lays it out on
        // save); React Flow cannot draw a node without one, so a streamed node
        // gets a provisional grid slot until the stored flow replaces it.
        setNodes((ns) => {
          const at = ns.length;
          const position =
            node.position && typeof node.position === "object"
              ? node.position
              : { x: (at % 4) * 260, y: Math.floor(at / 4) * 160 };
          return ns.concat([migrateNode({ type: "node", selected: false, ...node, position })]);
        });
        if (rf) setTimeout(() => insetView.fit({ duration: 200, padding: 0.25 }), 30);
      } else if (line.type === "edge") {
        const { type: _t, ...edge } = body;
        setEdges((es) => es.concat([normEdge(edge)]));
      }
    }
    seen.lines = live.lines.length;
    if (live.status === "streaming") setStreamStatus("okuro is drawing");
    else if (live.status === "ended") setStreamStatus("drawn — saving");
    if (live.status === "saved" && live.savedId && seen.saved !== live.savedId) {
      const id = live.savedId;
      seen.saved = id;
      void (async () => {
        await loadFlow(id);
        setCurrentId(id);
        // NOT syncId: the action router already moved the address to
        // /work/flow/{id}; syncId merges the query it captured BEFORE that
        // move and re-added `?view=new` (measured on the harness 2026-10-14).
        dirtyRef.current = false;
        loadingRef.current = false;
        setStreamStatus(null);
        clearLiveStream("flow");
        if (rf) setTimeout(() => insetView.fit({ duration: 300, padding: 0.2 }), 80);
      })();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [live, embed]);

  // THE CHAT'S VIEW (packet v2): which diagram, which nodes are selected.
  const selectedNodeIds = React.useMemo(
    () => nodes.filter((n) => n.selected).map((n) => String(n.id)).slice(0, 25),
    [nodes],
  );
  usePublishViewContext(
    LEAF_SCOPES.flow,
    embed
      ? null
      : {
          flow: {
            ...(currentId ? { diagram: { id: String(currentId), title: flowName } } : {}),
            ...(selectedNodeIds.length ? { selected: selectedNodeIds } : {}),
          },
          ...(currentId ? { focus: { kind: "flow", id: String(currentId), title: flowName, rel: "open" } } : {}),
        },
  );
  // CO-PRESENCE (spike): the open flow is its name field; "+ New" can be shown.
  const { ref: coFlowRef } = useCopresenceTarget(`flow:${currentId || "new"}`);
  const { ref: coNewRef } = useCopresenceTarget("ui:flow.new", "New flow");
  const { ref: coReaderRef } = useCopresenceTarget("ui:flow.reader", "Reader");
  // The canvas is where okuro WRITES a flow: beside the newest node.
  const coCanvasRef = useCopresenceEditor("flow", `flow:${currentId || "new"}`, (el) => {
    const nodes = el.querySelectorAll(".react-flow__node");
    return nodes.length ? nodes[nodes.length - 1]!.getBoundingClientRect() : null;
  });
  // …and the chart's nodes are ONE group okuro's guide points at ("click the
  // new node"): its members are the drawn nodes, the newest last
  // (data-okuro-members / data-okuro-point, shell/chat/guide.ts).
  const { ref: coNodesRef } = useCopresenceTarget("ui:flow.nodes", "The chart's nodes");
  // the canvas element itself (the tight-pane measurement reads it)
  const canvasElRef = React.useRef(null);
  const canvasAreaRef = React.useCallback(
    (el) => {
      canvasElRef.current = el;
      const a = coCanvasRef(el);
      const b = coNodesRef(el);
      return () => {
        a();
        b();
      };
    },
    [coCanvasRef, coNodesRef],
  );
  // The selected node's title, a step of the guide too.
  const { ref: coTitleRef } = useCopresenceTarget("ui:flow.node-title", "Title of the selected node");

  // ---- boot: list + (stream-draw | load initial flow), then enable autosave ----
  React.useEffect(() => {
    (async () => {
      await refreshList();
      const pending = takeStreamDraw();
      if (pending) await runStreamDraw(pending);
      else if (flowId) await loadFlow(flowId);
      setTimeout(() => (bootedRef.current = true), 120);
    })();
    // Already on /flow when a new draw is requested: no remount → consume here.
    const onDraw = (e) => {
      const p = takeStreamDraw() || e?.detail?.prompt;
      if (p) runStreamDraw(p);
    };
    window.addEventListener("okuro:flow-draw-stream", onDraw);
    return () => window.removeEventListener("okuro:flow-draw-stream", onDraw);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // ---- SSE live-sync: reload current flow when ANOTHER origin saves it ----
  React.useEffect(() => {
    let es;
    let closed = false;
    (async () => {
      const url = await flowDesignerEventsUrl();
      if (closed || !url) return;
      es = new EventSource(url);
      const onEvt = (ev) => {
        let d;
        try {
          d = JSON.parse(ev.data);
        } catch (e) {
          return;
        }
        refreshList();
        // the pair's sync point: any save of THIS flow (ours too — an edit can
        // put the report out of step) and any new version of a linked report
        if (d.flow_id === currentIdRef.current) refreshSync(d.kind === "artifact" ? 0 : 1500);
        if (d.kind === "artifact") return;
        if (d.origin !== origin && d.flow_id === currentIdRef.current && !dirtyRef.current) {
          if (d.kind === "deleted") {
            flash("this flow was deleted elsewhere");
            newFlow();
          } else {
            loadFlow(currentIdRef.current);
            flash("updated by " + (d.origin === "agent" ? "an agent" : "another client"));
          }
        }
      };
      es.addEventListener("saved", onEvt);
      es.addEventListener("artifact", onEvt);
      es.addEventListener("deleted", onEvt);
    })();
    return () => {
      closed = true;
      if (es) es.close();
    };
  }, []);

  // ---- inline node editing ----
  const patch = (id, fn) => setNodes((ns) => ns.map((n) => (n.id === id ? { ...n, data: fn({ ...n.data }) } : n)));
  const setTitle = (id, v) => patch(id, (d) => ({ ...d, title: v }));
  const setTag = (id, v) => patch(id, (d) => ({ ...d, tag: v }));
  const setColor = (id, v) =>
    setNodes((ns) =>
      ns.map((n) => {
        if (n.id === id) {
          const data = { ...n.data, color: v };
          if (n.type === "group" && data.members) data.members = data.members.map((m) => ({ ...m, data: { ...m.data, color: v } }));
          return { ...n, data };
        }
        if (n.parentId === id) return { ...n, data: { ...n.data, color: v } };
        return n;
      }),
    );
  bridge.RENAME = setTitle;
  bridge.SETTAG = setTag;
  const setAlign = (id, h, v) => patch(id, (d) => ({ ...d, align: h, valign: v }));
  const setSub = (id, v) => patch(id, (d) => ({ ...d, sub: v }));
  const setHide = (id, key, v) => patch(id, (d) => ({ ...d, [key]: v }));
  const setBody = (id, v) => patch(id, (d) => ({ ...d, body: v }));
  const setCat = (id, v) => patch(id, (d) => ({ ...d, cat: v }));
  // Node orientation: which sides an UNSET port side resolves to. "v" is the
  // same node turned 90° — ports without an explicit side move with it.
  const setOrient = (id, v) => {
    patch(id, (d) => ({ ...d, orient: v }));
    refresh(id);
  };
  // node style variant: undefined = tinted (default), "solid", "outline".
  const setStyle = (id, v) => patch(id, (d) => ({ ...d, style: v }));
  // node media: icon = icon-library id, images = [{id, caption?}] refs into
  // okuro's image store (node-media.tsx). undefined removes the field.
  const dropKey = (d, key, v) => {
    const out = { ...d, [key]: v };
    if (v === undefined) delete out[key];
    return out;
  };
  const setIcon = (id, v) => patch(id, (d) => dropKey(d, "icon", v));
  const setAnchor = (id, v) => patch(id, (d) => dropKey(d, "anchor", v));
  // Unlinking an artifact drops the anchors that pointed into it, so no node
  // is left naming a document the reader no longer shows.
  const setLinks = (next) => {
    setLinked(next);
    setNodes((ns) =>
      ns.map((n) => {
        const a = parseAnchor(n.data && n.data.anchor);
        return a && !next.includes(a.artifact) ? { ...n, data: dropKey(n.data, "anchor", undefined) } : n;
      }),
    );
  };
  // every node anchor of the flow, for the reader's "N nodes" chips
  const readerAnchors = React.useMemo(
    () =>
      nodes.flatMap((n) => {
        const a = parseAnchor(n.data && n.data.anchor);
        return a ? [{ nodeId: n.id, artifact: a.artifact, slug: a.slug, block: a.block }] : [];
      }),
    [nodes],
  );
  // ---- ZOOM-FOLLOW: the canvas frames what the user reads ----
  // Owner, 2026-11-12 (reverses "pan only, never zoom in" for READING; okuro's
  // own pointing still pans only): fit the section's nodes, never below the
  // zoom at which a node title is READABLE_TITLE_PX on screen; too many to fit
  // there -> readable zoom, centred on the first in reading order. Settles
  // FOLLOW_SETTLE_MS after the reader stops scrolling. A pan or zoom by hand
  // pauses it until "Follow reading" is pressed. View state only (never saved).
  const [follow, setFollow] = React.useState(true);
  const followRef = React.useRef(true);
  followRef.current = follow;
  const sectionRef = React.useRef(null);
  sectionRef.current = section;
  const readableZoom = React.useCallback(() => {
    const el = rfStore.getState().domNode && rfStore.getState().domNode.querySelector(".fd-ndttl");
    const px = el ? parseFloat(getComputedStyle(el).fontSize) : 13;
    return READABLE_TITLE_PX / (px > 0 ? px : 13);
  }, [rfStore]);
  const followNow = React.useCallback(
    (ids, center) => {
      if (!rf || !ids || !ids.length) return;
      // as large as the canvas allows (owner: "zoomed to max of the available
      // space"): no cap below the canvas's own max zoom
      void followNodes(rf, rfStore, ids, { readable: readableZoom(), center, maxZoom: Infinity });
    },
    [rf, rfStore, readableZoom],
  );
  const followTimer = React.useRef(0);
  // until when the reader's scrolling is OURS (a node click scrolled it to the
  // node's section): read-led sync must not take that section over and move
  // the camera to its first node
  const quietReadUntil = React.useRef(0);
  const clickSeq = React.useRef(0);
  const scheduleFollow = React.useCallback(() => {
    window.clearTimeout(followTimer.current);
    followTimer.current = window.setTimeout(() => {
      if (performance.now() < quietReadUntil.current) return;
      const sec = sectionRef.current;
      // a block in focus: its node(s) only, centred on the first
      if (followRef.current && sec && sec.by === "read") followNow(sec.ids, sec.block ? sec.ids[0] : undefined);
    }, FOLLOW_SETTLE_MS);
  }, [followNow]);
  React.useEffect(() => () => window.clearTimeout(followTimer.current), []);
  // the user's own pan / zoom (event set; code moves have none) pauses it
  const onMoveStart = React.useCallback((event) => {
    if (event && readerOpenRef.current && followRef.current) setFollow(false);
  }, []);
  // a reader heading pressed its chip: light its nodes and bring them into view
  const pickSection = (artifactId, ids, slug) => {
    if (!ids.length) return;
    setSelId(null);
    setSection({ artifact: artifactId, slug: slug || null, ids, by: "pick" });
    // the same scene as a click: the text placed beside its nodes
    if (slug) setReaderFocus({ artifact: artifactId, slug, seq: Date.now() });
    followNow(ids);
  };
  // READ-LED SYNC: the user scrolled the reader into a section — its nodes are
  // the section in focus; the camera follows once the scrolling settles. It
  // never touches the selection, so it cannot scroll the reader back (that
  // path is selection -> readerFocus).
  const onReadSection = React.useCallback(
    (artifactId, slug, ids, block) => {
      if (performance.now() < quietReadUntil.current) return;
      // Reading takes over the SCENE (section -> ring, dimming, text mark) but
      // never the SELECTION: the inspector follows the selection count, so
      // deselecting closed it and slid the reader 300 px sideways under the
      // reader's mouse (measured 2026-11-13: pane 952 -> 1252) — the next
      // wheel then scrolled the canvas. The clicked node fades with the rest
      // outside the section (SECTION_DIM), so one highlight remains.
      setSection(ids.length ? { artifact: artifactId, slug, block: block || null, ids, by: "read" } : null);
      scheduleFollow();
    },
    [scheduleFollow],
  );

  // A NODE CLICK with the reader open (owner 2026-11-12): the canvas frames it
  // exactly as read-led follow does — readable zoom, cap, animation, its
  // section ringed and the rest dimmed — but centred on the CLICKED node. It
  // re-engages follow. The reader scrolls to and marks its section as before
  // (selection -> readerFocus); that scroll is ours, so read-led sync stays
  // quiet until it has settled. Reader closed or no anchor: false (as before).
  const clickFollow = (n) => {
    const a = parseAnchor(n && n.data && n.data.anchor);
    if (!readerOpenRef.current || !a) return false;
    const ids = nodes
      .filter((x) => {
        const b = parseAnchor(x.data && x.data.anchor);
        return !!b && b.artifact === a.artifact && b.slug === a.slug && (b.block || null) === (a.block || null);
      })
      .map((x) => x.id);
    setSection({ artifact: a.artifact, slug: a.slug, block: a.block || null, ids, by: "click", node: n.id });
    // every click places the text, even a second click on the same node (the
    // selection does not change then, so the selection effect does not fire)
    setReaderFocus({ ...a, seq: Date.now() });
    setFollow(true);
    window.clearTimeout(followTimer.current);
    quietReadUntil.current = performance.now() + CLICK_QUIET_MS;
    // the click may open the inspector beside the canvas (an animated width):
    // aim once the canvas has its final size, or the node lands off-centre
    const seq = ++clickSeq.current;
    if (rf)
      void canvasStill(rfStore).then(() => {
        if (seq === clickSeq.current)
          return followNodes(rf, rfStore, ids, { readable: readableZoom(), center: n.id, maxZoom: Infinity });
      });
    return true;
  };

  // ---- the sync point: is the report still in step with the flow? ----
  const syncTimer = React.useRef(0);
  const lastVersions = React.useRef("");
  const refreshSync = React.useCallback((delay = 800) => {
    window.clearTimeout(syncTimer.current);
    syncTimer.current = window.setTimeout(async () => {
      const id = currentIdRef.current;
      if (!id) return setSyncStatus(null);
      try {
        const st = await flowDesignerApi.syncStatus(id);
        if (id !== currentIdRef.current) return;
        // a report got a new version (or a reconcile re-pointed the link):
        // the reader reads it again
        const versions = (st.pairs || []).map((p) => `${p.artifact_id}:${p.artifact_version || ""}`).join(",");
        if (lastVersions.current && versions !== lastVersions.current) {
          forgetArtifacts();
          setReaderReload((n) => n + 1);
        }
        lastVersions.current = versions;
        setSyncStatus(st);
      } catch (e) {}
    }, delay);
  }, []);
  React.useEffect(() => {
    lastVersions.current = "";
    refreshSync(linked.length ? 300 : 0);
  }, [currentId, linked.join(","), refreshSync]);
  React.useEffect(() => {
    setReconcilingState((currentId && RECONCILING.get(currentId)) || null);
  }, [currentId]);
  // a reconcile is over once its pair is in step again
  const toastPair = React.useMemo(() => {
    const pairs = (syncStatus && syncStatus.pairs) || [];
    return (
      pairs.find(
        (p) =>
          p.state !== "in-sync" &&
          p.state !== "missing" &&
          !syncHidden[`${p.artifact_id}|${p.flow_rev}|${p.artifact_version}`],
      ) || null
    );
  }, [syncStatus, syncHidden]);
  React.useEffect(() => {
    if (!reconciling) return;
    const p = ((syncStatus && syncStatus.pairs) || []).find((x) => x.artifact_id === reconciling || x.artifact_version === reconciling);
    if (!p || p.state === "in-sync") setReconciling(null);
  }, [syncStatus, reconciling]);
  const startReconcile = async (pair) => {
    if (!chatPanel || !currentId) {
      flash("open okuro's chat to bring them in step");
      return;
    }
    setReaderOpen(true);
    let doc = null;
    try {
      doc = await loadArtifact(pair.artifact_id);
    } catch (e) {}
    const anchors = {};
    nodes.forEach((n) => {
      const a = parseAnchor(n.data && n.data.anchor);
      if (a) anchors[n.id] = a.slug;
    });
    const prompt = reconcilePrompt({
      flowId: currentId,
      flowName,
      pair,
      reportTitle: (doc && doc.artifact.title) || pair.artifact_id,
      reportKind: (doc && doc.artifact.kind) || "report",
      reportProject: (doc && doc.artifact.project) || null,
      anchors,
    });
    setReconciling(pair.artifact_id);
    chatPanel.ask(prompt, {
      copresence: true,
      title:
        pair.state === "flow-changed" ? "Update the report from the flow"
          : pair.state === "report-changed" ? "Update the flow from the report"
            : "Bring the flow and the report in step",
    });
  };
  const markInStep = async (pair) => {
    const gone = pair.anchors_broken || [];
    if (gone.length) {
      // the server refuses too (409): a node would point at nothing
      flash(`not in step yet — ${gone.length === 1 ? "a node points" : `${gone.length} nodes point`} at a section the report no longer has; re-anchor first`);
      return;
    }
    try {
      setSyncStatus(await flowDesignerApi.syncMark(currentId, pair.artifact_id, origin));
    } catch (e) {
      flash("could not record it — " + ((e && e.message) || e));
    }
  };
  const hideSync = (pair) => setSyncHidden((m) => ({ ...m, [`${pair.artifact_id}|${pair.flow_rev}|${pair.artifact_version}`]: true }));
  const syncToast = toastPair ? (
    <SyncToast
      pair={toastPair}
      working={reconciling === toastPair.artifact_id}
      onReconcile={() => void startReconcile(toastPair)}
      onMatch={() => void markInStep(toastPair)}
      onDismiss={() => hideSync(toastPair)}
    />
  ) : null;

  // ---- tight pane: does the canvas keep room for its furniture? ----
  // NEED = the wider of the minimap's corner (measured, plus its margin) and the
  // Dock's home line (its home slot, measured) with the Dock's edge each side —
  // the minimap sits above the Dock's band, and the Dock folds into ⋯ Tools by
  // itself, so its home line now is the honest width. The pane the canvas WOULD
  // get with the inspector open = the row minus the reader minus the inspector.
  // Unmeasurable (no Dock yet): the ~1600 px viewport guide.
  React.useEffect(() => {
    const canvas = canvasElRef.current;
    const row = canvas && canvas.parentElement;
    if (!canvas || !row || typeof ResizeObserver === "undefined") return undefined;
    let raf = 0;
    const measure = () => {
      raf = 0;
      const slot = canvas.querySelector(".dock-home-slot[data-canvas-overlay]");
      const w = (sel) => {
        const el = canvas.querySelector(sel);
        if (!el || getComputedStyle(el).display === "none") return 0;
        return el.getBoundingClientRect().width;
      };
      let need = 0;
      if (slot && slot.getBoundingClientRect().width) {
        const corner = w(".react-flow__minimap") + 15 + 16;
        need = Math.max(corner, slot.getBoundingClientRect().width + 2 * DOCK.EDGE);
      }
      const rowW = row.getBoundingClientRect().width;
      const pane = rowW - (readerOpenRef.current ? readerW : 0) - sideW;
      setPaneTight(need ? pane < need : window.innerWidth < 1600);
      // what was measured, readable in the DOM (a check can see the decision)
      canvas.dataset.paneFit = `${Math.round(pane)}/${Math.round(need)}`;
    };
    const ask = () => {
      if (!raf) raf = requestAnimationFrame(measure);
    };
    const ro = new ResizeObserver(ask);
    ro.observe(row);
    // …and the Dock's home slot: its line folds AFTER the canvas narrowed (the reader just
    // opened), so a measure taken with the row alone read the line before it folded (K5)
    const slotEl = canvas.querySelector(".dock-home-slot[data-canvas-overlay]");
    if (slotEl) ro.observe(slotEl);
    ask();
    return () => {
      ro.disconnect();
      cancelAnimationFrame(raf);
    };
  }, [readerOpen, readerW, sideW, selCount, minimapOn, view]);
  // The reader opens on a tight pane with the inspector open: close it, and
  // give it back when the reader closes (or the pane widens).
  const inspectorParked = React.useRef(false);
  React.useEffect(() => {
    if (holdInspector) {
      if (!sideCollapsed) {
        inspectorParked.current = true;
        setSideCollapsed(true);
      }
    } else if (inspectorParked.current) {
      inspectorParked.current = false;
      setSideCollapsed(false);
    }
    // only the hold switching on/off decides; a later explicit open stays open
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [holdInspector]);

  // selecting an anchored node scrolls the open reader to its section
  const selAnchor = sel && sel.data ? sel.data.anchor : undefined;
  React.useEffect(() => {
    const a = parseAnchor(selAnchor);
    if (a) setReaderFocus({ ...a, seq: Date.now() });
  }, [selId, selAnchor]);
  // THE ONE SECTION the reader marks: the selected node's (canvas-led), else
  // the section in focus (read-led or picked); none otherwise
  const readerActive = React.useMemo(() => {
    if (section && section.slug)
      return section.block
        ? { artifact: section.artifact, slug: section.slug, block: section.block }
        : { artifact: section.artifact, slug: section.slug };
    const a = selId ? parseAnchor(selAnchor) : null;
    if (a) return a.block ? { artifact: a.artifact, slug: a.slug, block: a.block } : { artifact: a.artifact, slug: a.slug };
    return null;
  }, [selId, selAnchor, section]);
  // ring width stays the same on screen at any zoom: the CSS divides by this
  React.useEffect(() => {
    const set = (z) => {
      const el = rfStore.getState().domNode;
      if (el) el.style.setProperty("--fd-zoom", String(z));
    };
    set(rfStore.getState().transform[2]);
    return rfStore.subscribe((st, prev) => {
      if (!prev || st.transform[2] !== prev.transform[2] || st.domNode !== prev.domNode) set(st.transform[2]);
    });
  }, [rfStore]);
  React.useEffect(() => {
    try {
      localStorage.setItem("fd-reader-open", readerOpen ? "1" : "0");
      localStorage.setItem("fd-reader-w", String(readerW));
    } catch (e) {}
  }, [readerOpen, readerW]);
  const startReaderResize = (e) => {
    e.preventDefault();
    const right = (e.currentTarget.parentElement && e.currentTarget.parentElement.getBoundingClientRect().right) || window.innerWidth;
    const move = (ev) => setReaderW(Math.max(280, Math.min(window.innerWidth * 0.75, right - ev.clientX)));
    const up = () => {
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
    };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
  };
  const setImages = (id, v) => patch(id, (d) => dropKey(d, "images", v));
  // ---- ports: ONE ordered list, so every mutation is an edit of data.ports.
  // Index is the position in that list, which is also the handle's position on
  // its side — reordering IS the placement tool, hence movePortTo/movePortBy.
  const setPortAt = (id, i, fn) =>
    patch(id, (d) => {
      const a = portsOf(d).slice();
      if (i < 0 || i >= a.length) return d;
      a[i] = fn(a[i]);
      return { ...d, ports: a };
    });
  const setPort = (id, i, k, v) => setPortAt(id, i, (p) => ({ ...p, [k]: v }));
  const setSide = (id, i, v) => {
    setPort(id, i, "side", v);
    refresh(id);
  };
  // Flipping direction keeps the port where it is in the list. An explicitly
  // chosen side survives; an unset one now resolves to the NEW direction's
  // default for the node's orient, which is the point of the single list.
  const setDir = (id, i, dir) => {
    setPortAt(id, i, (p) => ({ ...p, dir: dir === "in" ? "in" : "out" }));
    refresh(id);
  };
  const newPort = (dir) => ({ id: "p" + idc.current++, label: dir === "in" ? "in" : "out", t: "flow", dir });
  const addPort = (id, dir) => {
    patch(id, (d) => ({ ...d, ports: [...portsOf(d), newPort(dir)] }));
    refresh(id);
  };
  const delPort = (id, i) => {
    patch(id, (d) => {
      const a = portsOf(d).slice();
      a.splice(i, 1);
      return { ...d, ports: a };
    });
    refresh(id);
  };
  const movePortTo = (id, from, to) => {
    if (from === to) return;
    patch(id, (d) => {
      const a = portsOf(d).slice();
      if (from < 0 || from >= a.length) return d;
      const [m] = a.splice(from, 1);
      a.splice(Math.max(0, Math.min(a.length, to)), 0, m);
      return { ...d, ports: a };
    });
    refresh(id);
  };
  // Inspector ↑/↓ — the keyboard/click path to the same reorder as the drag.
  const movePortBy = (id, i, delta) => movePortTo(id, i, i + delta);
  const dragRef = React.useRef(null);

  // side-panel resize
  React.useEffect(() => {
    try {
      localStorage.setItem("fd-sidew", String(sideW));
    } catch (e) {}
  }, [sideW]);
  React.useEffect(() => {
    try {
      localStorage.setItem("fd-side-collapsed", sideCollapsed ? "1" : "0");
    } catch (e) {}
  }, [sideCollapsed]);
  React.useEffect(() => {
    try {
      localStorage.setItem("fd-hide-plabels", hidePortLabels ? "1" : "0");
    } catch (e) {}
  }, [hidePortLabels]);
  const startResize = (e) => {
    e.preventDefault();
    const move = (ev) => {
      let w = window.innerWidth - ev.clientX;
      w = Math.max(240, Math.min(720, w));
      setSideW(w);
    };
    const up = () => {
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
    };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
  };

  // ---- multi-select editing ----
  const refreshSel = () => setTimeout(() => nodesRef.current.filter((n) => n.selected).forEach((n) => updateNodeInternals(n.id)), 0);
  const patchSel = (fn) => setNodes((ns) => ns.map((n) => (n.selected ? { ...n, data: fn({ ...n.data }, n) } : n)));
  const mSetColor = (c) =>
    setNodes((ns) =>
      ns.map((n) => {
        if (n.selected) {
          const data = { ...n.data, color: c };
          if (n.type === "group" && data.members) data.members = data.members.map((m) => ({ ...m, data: { ...m.data, color: c } }));
          return { ...n, data };
        }
        return n;
      }),
    );
  const mSetCat = (v) => patchSel((d, n) => (n.type === "group" ? d : { ...d, cat: v }));
  // Multi-select port editing matches ports across nodes by LABEL, so it still
  // groups its two inspector lists by direction — list order is per node and
  // means nothing across a selection.
  const mAddPort = (dir) => {
    patchSel((d) => ({ ...d, ports: [...portsOf(d), newPort(dir)] }));
    refreshSel();
  };
  const mPatchPorts = (dir, label, fn) =>
    patchSel((d) => ({
      ...d,
      ports: portsOf(d).map((p) => (portDir(p) === dir && p.label === label ? fn(p) : p)),
    }));
  const mRenamePort = (dir, oldL, newL) => mPatchPorts(dir, oldL, (p) => ({ ...p, label: newL }));
  const mSetPortField = (dir, label, k, v) => {
    mPatchPorts(dir, label, (p) => ({ ...p, [k]: v }));
    if (k === "side") refreshSel();
  };
  const mDelPort = (dir, label) => {
    patchSel((d) => ({ ...d, ports: portsOf(d).filter((p) => !(portDir(p) === dir && p.label === label)) }));
    refreshSel();
  };
  // Flip direction in place — same as the single-node path, the port keeps its
  // slot in each node's list.
  const mSetDir = (dir, label, to) => {
    if (dir === to) return;
    mPatchPorts(dir, label, (p) => ({ ...p, dir: to === "in" ? "in" : "out" }));
    refreshSel();
  };
  const aggPorts = (dir) => {
    const map = new Map();
    nodesRef.current
      .filter((n) => n.selected)
      .forEach((n) =>
        portsOf(n.data)
          .filter((p) => portDir(p) === dir)
          .forEach((p) => {
            const sd = portSide(p, n.data.orient);
            const e = map.get(p.label) || { label: p.label, t: p.t, side: sd, count: 0, tMixed: false, sideMixed: false };
            if (e.t !== p.t) e.tMixed = true;
            if (e.side !== sd) e.sideMixed = true;
            e.count++;
            map.set(p.label, e);
          }),
      );
    return [...map.values()];
  };

  // c/t/d visibility toggles — operate on every selected node so single + multi
  // behave identically. Returns true when something was selected (to swallow the key).
  const togglePart = (part) => {
    const selNodes = nodesRef.current.filter((n) => n.selected);
    if (!selNodes.length) return false;
    const next = !selNodes[0].data[part];
    setNodes((ns) => ns.map((n) => (n.selected ? { ...n, data: { ...n.data, [part]: next } } : n)));
    return true;
  };
  // ⌘I / ⌘O — add a port to each selected (non-group) node.
  const addPortSel = (dir) => {
    const ids = new Set(nodesRef.current.filter((n) => n.selected && n.type !== "group").map((n) => n.id));
    if (!ids.size) {
      flash("select a node first");
      return;
    }
    setNodes((ns) =>
      ns.map((n) => (ids.has(n.id) ? { ...n, data: { ...n.data, ports: [...portsOf(n.data), newPort(dir)] } } : n)),
    );
    refreshSel();
    flash("+1 " + (dir === "in" ? "input" : "output"));
  };
  // ⌘⇧G — ungroup the selected group.
  const ungroupSel = () => {
    const g = nodesRef.current.find((n) => n.selected && n.type === "group");
    if (g) ungroup(g.id);
    else flash("select a group to ungroup");
  };
  // Figma WASD align — snap every selected node's edge to the selection extreme.
  // Requires 2+ selected; returns true when it acted (to swallow the key).
  const alignSel = (dir) => {
    const pos = alignPositions(nodesRef.current.filter((n) => n.selected), dir);
    if (!pos) return false;
    setNodes((ns) => ns.map((n) => (pos[n.id] ? { ...n, position: pos[n.id] } : n)));
    setTimeout(() => setNodes((ns) => fitContainers(ns)), 60);
    flash("aligned " + dir);
    return true;
  };
  // refresh the keydown listener's handler table with this render's live closures.
  actionsRef.current = { undo, redo, doCopy, doPaste, groupSelected, ungroupSel, addPortSel, togglePart, alignSel };

  // One row of the single-node port list. `i` is the index in data.ports, which
  // is also the handle's position on its side — hence the ↑/↓ beside the drag
  // grip: ordering the list is how the author aims a connector.
  const portRow = (p, i, n, full) => (
    <div
      className="fd-pcard"
      key={p.id}
      onDragOver={(e) => {
        e.preventDefault();
      }}
      onDrop={() => {
        const d = dragRef.current;
        if (d != null) movePortTo(sel.id, d, i);
        dragRef.current = null;
      }}
    >
      <div className="r1">
        <span className="drag" draggable="true" onDragStart={() => (dragRef.current = i)} title="drag to reorder">
          ⠿
        </span>
        <span className="dot" style={{ background: paintOf(sel.data.color) || ACCENT }}></span>
        {full ? (
          <Input
            className="h-7 flex-1 px-2 text-xs"
            value={p.label}
            onChange={(e) => setPort(sel.id, i, "label", e.target.value)}
          />
        ) : (
          <span className="lblro">{p.label}</span>
        )}
        {full && (
          <>
            <Button
              variant="ghost"
              size="icon-xs"
              title="move earlier"
              disabled={i === 0}
              onClick={() => movePortBy(sel.id, i, -1)}
            >
              ↑
            </Button>
            <Button
              variant="ghost"
              size="icon-xs"
              title="move later"
              disabled={i === n - 1}
              onClick={() => movePortBy(sel.id, i, 1)}
            >
              ↓
            </Button>
            <Button variant="ghost" size="icon-xs" className="text-destructive" onClick={() => delPort(sel.id, i)}>
              ✕
            </Button>
          </>
        )}
      </div>
      <div className="r2">
        {full && (
          <FSelect
            className="h-7 flex-1 text-xs"
            title="direction"
            value={portDir(p)}
            onValueChange={(v) => setDir(sel.id, i, v)}
            options={["in", "out"]}
          />
        )}
        {full && (
          <FSelect
            className="h-7 flex-1 text-xs"
            value={p.t}
            onValueChange={(v) => setPort(sel.id, i, "t", v)}
            options={TYPES}
          />
        )}
        {portMode === "quad" && (
          <FSelect
            className="h-7 flex-1 text-xs"
            title="side"
            value={portSide(p, sel.data.orient)}
            onValueChange={(v) => setSide(sel.id, i, v)}
            options={SIDES}
          />
        )}
      </div>
    </div>
  );
  const mPortRow = (dir, a) => (
    <div className="fd-pcard" key={dir + "_" + a.label}>
      <div className="r1">
        <span className="dot" style={{ background: "var(--color-accent)" }}></span>
        <Input
          className="h-7 flex-1 px-2 text-xs"
          defaultValue={a.label}
          onBlur={(e) => {
            const v = e.target.value;
            if (v !== a.label) mRenamePort(dir, a.label, v);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter") e.currentTarget.blur();
          }}
        />
        <span className="cntb" title="ports across selected nodes">
          {a.count}
        </span>
        <Button variant="ghost" size="icon-xs" className="text-destructive" onClick={() => mDelPort(dir, a.label)}>
          ✕
        </Button>
      </div>
      <div className="r2">
        <FSelect
          className="h-7 flex-1 text-xs"
          title="direction"
          value={dir}
          onValueChange={(v) => mSetDir(dir, a.label, v)}
          options={["in", "out"]}
        />
        <FSelect
          className="h-7 flex-1 text-xs"
          placeholder="mixed"
          value={a.tMixed ? undefined : a.t}
          onValueChange={(v) => mSetPortField(dir, a.label, "t", v)}
          options={TYPES}
        />
        {portMode === "quad" && (
          <FSelect
            className="h-7 flex-1 text-xs"
            title="side"
            placeholder="mixed"
            value={a.sideMixed ? undefined : a.side}
            onValueChange={(v) => mSetPortField(dir, a.label, "side", v)}
            options={SIDES}
          />
        )}
      </div>
    </div>
  );

  const saveBadge =
    saveState === "saving" ? "saving…" : saveState === "saved" ? "saved" : saveState === "error" ? "save failed" : "";

  // Collapsible side-panel section. Open state persists per id (defaultOpen
  // applies until the user toggles). Used to fold the lower-priority Flow /
  // Actions / Shortcuts zones so the inspector stays the panel's focus.
  const Sec = ({ id, title, hint, defaultOpen = false, children }) => {
    const open = secOpen[id] ?? defaultOpen;
    return (
      <div className={"fd-sec" + (open ? " open" : "")}>
        <button type="button" className="fd-sechead" onClick={() => toggleSec(id, !open)} aria-expanded={open}>
          <span className="fd-secarrow">▸</span>
          <span className="fd-sectitle">{title}</span>
          {hint != null && <span className="fd-sechint">{hint}</span>}
        </button>
        {open && <div className="fd-secbody">{children}</div>}
      </div>
    );
  };

  // Embedded (e.g. inside an okuro·slides deck): the fitted graph ONLY — no
  // topbar, side panel, footer, controls or interaction.
  if (embed) {
    return (
      <div className="fd-embed h-full w-full">
        {view === "mermaid" ? (
          <MermaidView code={mermaidCode} accent={ACCENT} />
        ) : (
          <BridgeContext.Provider value={bridgeValue}>
          <FlowCanvas
            mode="flow"
            // The focused PROJECTION, not the stored graph — see focusNodes.
            nodes={focusNodes}
            edges={focusEdges}
            nodeTypes={nodeTypes}
            edgeTypes={edgeTypes}
            accent={ACCENT}
            onNodesChange={onNodesChange}
            onEdgesChange={onEdgesChange}
            onConnect={onConnect}
            onNodesDelete={onNodesDelete}
            onNodeDragStop={onNodeDragStop}
            onNodeClick={() => {}}
            onPaneClick={() => {}}
            onEdgeDoubleClick={() => {}}
            onNodeDoubleClick={() => {}}
            // A slide/deck embed is a PICTURE: neither authorable nor
            // navigable. Both off reproduces exactly what the old single
            // `readOnly` flag did here — this is the one call site that used it.
            editable={false}
            interactive={false}
          />
          </BridgeContext.Provider>
        )}
      </div>
    );
  }

  return (
    <div className={"fd-root" + (hidePortLabels ? " fd-hide-plabels" : "")}>
      {streamStatus && (
        <div
          style={{
            position: "absolute",
            top: "50%",
            left: "50%",
            transform: "translate(-50%, -50%)",
            zIndex: 40,
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            gap: 10,
            padding: "22px 30px",
            borderRadius: 16,
            background: "var(--color-surface-elevated)",
            border: "1px solid var(--color-accent)",
            boxShadow: "0 0 40px var(--color-accent)33",
            fontFamily: "var(--font-mono, 'JetBrains Mono', ui-monospace, 'SF Mono', 'Cascadia Code', 'Roboto Mono', Menlo, Monaco, Consolas, 'Liberation Mono', 'Courier New', monospace)",
            color: "var(--color-accent)",
            pointerEvents: "none",
            textAlign: "center",
            minWidth: 220,
          }}
        >
          <div
            style={{
              width: 14,
              height: 14,
              borderRadius: "50%",
              background: "var(--color-accent)",
              animation: "okuroPulse 1.1s ease-in-out infinite",
            }}
          />
          <div style={{ fontSize: 15, fontWeight: 600 }}>okuro·flow</div>
          <div style={{ fontSize: 13, opacity: 0.95 }}>{streamStatus}…</div>
          <div style={{ fontSize: 12, opacity: 0.6 }}>
            {nodes.length > 0 ? `${nodes.length} node${nodes.length === 1 ? "" : "s"} · ` : ""}
            {streamElapsed}s
          </div>
          <style>{"@keyframes okuroPulse{0%,100%{opacity:1;transform:scale(1)}50%{opacity:.4;transform:scale(.7)}}"}</style>
        </div>
      )}
      {/* PHONE: name + ⋯ (owner ruling W6, 2026-09-29). Everything marked
          `fd-x` folds behind ⋯ below md; graph.css holds the rule. */}
      <div className="fd-topbar" data-more={topMore || undefined}>
        <a className="fd-gallery-back" href="/work/flow" title="back to flow gallery">
          ← Flows
        </a>
        <Select value={currentId || "__new__"} onValueChange={(v) => (v === "__new__" ? newFlow() : loadFlow(v))}>
          <SelectTrigger size="sm" className="fd-x w-[200px]" title="quick switch flow">
            <SelectValue placeholder="select flow" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="__new__">— new flow —</SelectItem>
            {flowList.map((f) => (
              <SelectItem key={f.id} value={f.id}>
                {f.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Input
          ref={coFlowRef}
          className="h-8 max-w-[360px] flex-1 font-semibold"
          value={flowName}
          placeholder="Flow name"
          onChange={(e) => setFlowName(e.target.value)}
        />
        {currentId && <CoMark entity={`flow:${currentId}`} />}
        <Button ref={coNewRef} variant="outline" size="sm" className="fd-x" onClick={newFlow}>
          + New
        </Button>
        <Button variant="outline" size="sm" className="fd-x" onClick={() => doSave()} title="save now">
          Save
        </Button>
        <Button variant="ghost" size="sm" className="fd-x text-destructive hover:text-destructive" onClick={() => setPendingDelete(true)}>
          Delete
        </Button>
        <span className={"fd-savebadge " + saveState}>{saveBadge}</span>
        <button
          type="button"
          className="fd-more"
          aria-expanded={topMore}
          aria-label={topMore ? "Fewer controls" : "More controls"}
          onClick={() => setTopMore((v) => !v)}
        >
          ⋯
        </button>
        <div className="fd-x fd-viewtoggle ml-auto" role="group" aria-label="view mode">
          <Button
            variant={view === "flow" ? "default" : "outline"}
            size="sm"
            onClick={() => setView("flow")}
            title="interactive node canvas"
          >
            Flow
          </Button>
          <Button
            variant={view === "mermaid" ? "default" : "outline"}
            size="sm"
            onClick={() => {
              setMermaidCode(flowToMermaid(serialize(), { accent: resolvePaint(ACCENT) }));
              setView("mermaid");
            }}
            title="rendered Mermaid diagram (read-only)"
          >
            Mermaid
          </Button>
        </div>
        <Button
          ref={coReaderRef}
          variant={readerOpen ? "default" : "outline"}
          size="sm"
          onClick={() => setReaderOpen((v) => !v)}
          className="max-md:hidden"
          aria-pressed={readerOpen}
          title={readerOpen ? "Hide the reader" : linked.length ? `Read the ${linked.length} linked artifact${linked.length === 1 ? "" : "s"} beside the flow` : "Reader — link an artifact in the inspector"}
        >
          {"Reader" + (linked.length ? ` (${linked.length})` : "")}
        </Button>
        <Button
          variant={sideCollapsed ? "outline" : "default"}
          size="sm"
          onClick={() => setSideCollapsed((v) => !v)}
          className="max-md:hidden"
          title={sideCollapsed ? "Show inspector" : "Hide inspector"}
        >
          {sideCollapsed ? "Inspector ‹" : "Inspector ›"}
        </Button>
      </div>
      <div className="fd-wrap">
        <input type="file" accept="application/json,.json" ref={fileRef} style={{ display: "none" }} onChange={onFile} />
        <div
          ref={canvasAreaRef}
          className="fd-canvas"
          data-okuro-members=".react-flow__node"
          data-okuro-point="last"
          data-pane-tight={holdInspector ? "" : undefined}
        >
          {msg && <div className="fd-toast">{msg}</div>}
          {!readerOpen && syncToast}
          {/* `ui/dialog` steers `open` through `usePaneModalOpen`, so this
              cannot survive a topic change and leave the app unclickable (the
              class fix from commit 164647757). */}
          <Dialog open={pendingDelete} onOpenChange={(o) => !o && setPendingDelete(false)}>
            <DialogContent className="max-w-md">
              <DialogTitle>Delete “{flowName}”?</DialogTitle>
              <DialogDescription>
                This removes the flow AND its version history in one
                transaction — the store deletes both together on purpose, so a
                later flow of the same name cannot inherit these snapshots.
                There is nothing to restore afterwards. {nodes.length} nodes and{" "}
                {edges.length} connections go with it.
              </DialogDescription>
              <div className="flex justify-end gap-2">
                <Button variant="outline" size="sm" onClick={() => setPendingDelete(false)}>
                  Keep it
                </Button>
                <Button variant="destructive" size="sm" onClick={deleteFlow}>
                  Delete permanently
                </Button>
              </div>
            </DialogContent>
          </Dialog>

          {undrawable.dangling + undrawable.portless > 0 && (
            <div className="fd-undrawable" role="status">
              {undrawable.dangling + undrawable.portless} stored{" "}
              {undrawable.dangling + undrawable.portless === 1 ? "connection" : "connections"}{" "}
              could not be drawn
              {undrawable.dangling > 0 &&
                ` — ${undrawable.dangling} ${undrawable.dangling === 1 ? "has" : "have"} no node to attach to`}
              {undrawable.portless > 0 &&
                ` — ${undrawable.portless} ${undrawable.portless === 1 ? "ends" : "end"} on a section title or a note, which carry no ports`}
            </div>
          )}
          {view === "mermaid" ? (
            <MermaidView code={mermaidCode} accent={ACCENT} />
          ) : (
          <BridgeContext.Provider value={bridgeValue}>
          <PortSelContext.Provider value={selPort}>
          <FlowCanvas
            mode="flow"
            // The focused PROJECTION, not the stored graph — see focusNodes.
            nodes={focusNodes}
            edges={focusEdges}
            nodeTypes={nodeTypes}
            edgeTypes={edgeTypes}
            accent={ACCENT}
            multiSelect={multiSelect}
            copresence={{ view: "flow", doc: currentId }}
            onNodesChange={onNodesChange}
            onEdgesChange={onEdgesChange}
            onConnect={onConnect}
            onNodesDelete={onNodesDelete}
            onNodeDragStop={onNodeDragStop}
            onNodeClick={(e, n) => {
              setSelId(n.id);
              if (!clickFollow(n)) setSection(null);
              setSelPort(null);
              clearEdgeSel();
            }}
            onPaneClick={() => {
              setSelId(null);
              setSection(null);
              setSelPort(null);
              clearEdgeSel();
            }}
            onEdgeClick={(e, edge) => selectEdge(edge.id)}
            onEdgeDoubleClick={(e, edge) => bridge.EDGE_EDIT(edge.id)}
            onNodeDoubleClick={(e, n) => {
              if (n.type === "group") {
                n.data.collapsed === false ? collapseGroup(n.id) : expandGroup(n.id);
              } else if (sideCollapsed) {
                // an explicit request: opens the inspector even on a tight pane
                setSideCollapsed(false);
              }
            }}
            onMoveStart={onMoveStart}
            minimap={minimapOn ? minimapPaint : null}
            // zoom is a tool in the Dock (owner K2B): no zoom controls in the canvas corner
            controls={false}
          />
          </PortSelContext.Provider>
          </BridgeContext.Provider>
          )}
          {view !== "mermaid" && readerOpen && (
            <button
              type="button"
              className="fd-follow"
              aria-pressed={follow}
              data-testid="fd-follow"
              title={follow ? "The canvas follows what you read — pan or zoom by hand to stop" : "Let the canvas follow what you read again"}
              onClick={() => {
                const on = !follow;
                setFollow(on);
                if (on && section && section.by === "read") followNow(section.ids, section.block ? section.ids[0] : undefined);
              }}
            >
              {follow ? "Following reading" : "Follow reading"}
            </button>
          )}
          {view !== "mermaid" && (
            // THE DOCK (component.dock, the okuro-action-bar M3): /flow's one instrument
            <FlowDock
              containerRef={canvasElRef}
              armed={kbdArmed}
              picked={pickedIds}
              titleOf={nodeTitle}
              edge={selEdgeId}
              port={selPort ? { nodeId: selPort.nodeId, side: selPortSide } : null}
              onDeselect={deselectAll}
              canUndo={canUndo}
              canRedo={canRedo}
              settingsOpen={!sideCollapsed}
              onToggleSettings={() => setSideCollapsed((v) => !v)}
              multiSelect={multiSelect}
              onToggleMultiSelect={() => {
                setMultiSelect((v) => !v);
                flash(!multiSelect ? "multi-select on · drag to box-select" : "multi-select off · drag to pan");
              }}
              onPlacePort={placePort}
              align={sel && sel.type !== "group" ? { h: sel.data.align || "left", v: sel.data.valign || vDefault(sel.data) } : null}
              minimap={{ on: minimapOn, toggle: toggleMinimap }}
              onAlign={(h, v) => sel && setAlign(sel.id, h, v)}
              actions={{
                newNode: () => addNode("process"),
                duplicate: quietly(doDuplicate),
                remove: quietly(deleteSel),
                addInput: () => addPortSel("in"),
                addOutput: () => addPortSel("out"),
                rotate: rotatePorts,
                handover: openHandover,
                undo,
                redo,
              }}
            />
          )}
        </div>
        {readerOpen && (
          <div className="fd-reader-pane" style={{ width: readerW }} onScrollCapture={scheduleFollow}>
            <div
              className="fd-reader-resizer"
              role="separator"
              aria-orientation="vertical"
              aria-label="Resize the reader"
              data-okuro-skip
              onMouseDown={startReaderResize}
            />
            <ArtifactReader
              artifactIds={linked}
              anchors={readerAnchors}
              focus={readerFocus}
              active={readerActive}
              onPickSection={pickSection}
              onReadSection={onReadSection}
              flowId={currentId}
              onClose={() => setReaderOpen(false)}
              notice={syncToast}
              reloadKey={readerReload}
            />
          </div>
        )}
        <HandoverDialog
          open={!!handoverContent}
          onOpenChange={(o) => !o && setHandoverContent(null)}
          content={handoverContent}
        />
        <div className={"fd-side" + (sideCollapsed ? " fd-side-collapsed" : "")} style={{ width: sideCollapsed ? 0 : sideW }}>
          <div className="fd-resizer" onMouseDown={startResize} title="drag to resize"></div>
          <div className="fd-zonehead fd-inspector-head">
            <span className="fd-zone-label">Inspector</span>
            {sel && !multi && <span className="fd-zone-meta">{sel.data.tag || sel.type}</span>}
            {multi && <span className="fd-zone-meta">{selCount} selected</span>}
            <button
              type="button"
              className="fd-inspector-close"
              title="Close settings"
              aria-label="Close settings"
              onClick={() => setSideCollapsed(true)}
            >
              ✕
            </button>
          </div>
          {selCount === 0 && (
            <p className="fd-placeholder">Select a node to edit. Drag = box-select · ⌘-click = multi · Space+drag = pan.</p>
          )}
          {multi && (
            <div className="fd-det">
              <div className="k">{selCount} nodes selected · edits apply to all (matching parts only)</div>
              <div className="k" style={{ marginTop: 8 }}>
                color (all)
              </div>
              <div className="fd-swatches">
                <span className="sw def" title="reset to accent" style={{ background: "var(--color-accent)" }} onClick={() => mSetColor(undefined)}>
                  ∅
                </span>
                {paletteSlots.map((c) => (
                  <span key={c} className="sw" title={c} style={{ background: paintOf(c) }} onClick={() => mSetColor(c)}></span>
                ))}
              </div>
              <div className="k" style={{ marginTop: 6 }}>
                category (all)
              </div>
              <FSelect
                placeholder="— set —"
                value={undefined}
                onValueChange={(v) => mSetCat(v)}
                options={Object.keys(CAT).filter((c) => c !== "group")}
              />
              <div className="k" style={{ marginTop: 8 }}>
                common inputs
              </div>
              {aggPorts("in").map((a) => mPortRow("in", a))}
              {!aggPorts("in").length && <div className="fd-none">none in common</div>}
              <Button variant="link" size="xs" className="h-auto px-0" onClick={() => mAddPort("in")}>
                + add input to all
              </Button>
              <div className="k">common outputs</div>
              {aggPorts("out").map((a) => mPortRow("out", a))}
              {!aggPorts("out").length && <div className="fd-none">none in common</div>}
              <Button variant="link" size="xs" className="h-auto px-0" onClick={() => mAddPort("out")}>
                + add output to all
              </Button>
            </div>
          )}
          {sel && (
            <div className="fd-det">
              <div>
                <span className="dtag" style={{ background: paintOf(sel.data.color) || ACCENT, ...inkFor(paintOf(sel.data.color)) }}>
                  {sel.data.tag || sel.type}
                </span>
                {sel.type === "group" && (
                  <span
                    style={{ float: "right", cursor: "pointer", color: "var(--fd-cat-group)", fontSize: 11 }}
                    onClick={() => (sel.data.collapsed === false ? collapseGroup(sel.id) : expandGroup(sel.id))}
                  >
                    {sel.data.collapsed === false ? "✕ collapse" : "⤢ expand"}
                  </span>
                )}
              </div>
              {(() => {
                const ins = edges.filter((e) => e.target === sel.id);
                const outs = edges.filter((e) => e.source === sel.id);
                return (
                  <div style={{ margin: "8px 0", borderBottom: "1px solid var(--fd-line-2)", paddingBottom: 8 }}>
                    <div className="k">
                      connections ({ins.length} in · {outs.length} out) — ✕ to delete
                    </div>
                    {ins.map((e) => (
                      <div className="fd-pedit" key={e.id}>
                        <span style={{ color: "var(--color-accent)", fontSize: 10 }}>▸in</span>
                        <span style={{ flex: 1, fontSize: 10.5 }} className="text-fg-muted">
                          {nodeTitle(e.source)} → {e.targetHandle}
                        </span>
                        <Button variant="ghost" size="icon-xs" className="text-destructive" onClick={() => delEdge(e.id)}>
                          ✕
                        </Button>
                      </div>
                    ))}
                    {outs.map((e) => (
                      <div className="fd-pedit" key={e.id}>
                        <span style={{ color: "var(--color-accent)", fontSize: 10 }}>out▸</span>
                        <span style={{ flex: 1, fontSize: 10.5 }} className="text-fg-muted">
                          {e.sourceHandle} → {nodeTitle(e.target)}
                        </span>
                        <Button variant="ghost" size="icon-xs" className="text-destructive" onClick={() => delEdge(e.id)}>
                          ✕
                        </Button>
                      </div>
                    ))}
                    {ins.length + outs.length === 0 && <div className="fd-none">no connections</div>}
                  </div>
                );
              })()}
              <div className="k" style={{ marginTop: 8 }}>
                title
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                <Input ref={coTitleRef} className="h-8 flex-1" value={sel.data.title || ""} onChange={(e) => setTitle(sel.id, e.target.value)} />
                <Switch checked={!sel.data.hideTitle} onCheckedChange={(v) => setHide(sel.id, "hideTitle", !v)} title="show title (t)" />
              </div>
              <div className="k" style={{ marginTop: 6 }}>
                subtitle
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                <Input className="h-8 flex-1" value={sel.data.sub || ""} onChange={(e) => setSub(sel.id, e.target.value)} />
                <Switch checked={!sel.data.hideSub} onCheckedChange={(v) => setHide(sel.id, "hideSub", !v)} title="show description (d)" />
              </div>
              {sel.data.cat === "mdnote" && (
                <>
                  <div className="k" style={{ marginTop: 6 }}>
                    body (Markdown)
                  </div>
                  <Textarea
                    className="min-h-24 font-mono text-xs"
                    placeholder="**bold**, _italic_, lists, `code`, [links](…)"
                    value={(sel.data.body ?? sel.data.sub) || ""}
                    onChange={(e) => setBody(sel.id, e.target.value)}
                  />
                </>
              )}
              <div className="k" style={{ marginTop: 6 }}>
                tag (chip)
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                <Input className="h-8 flex-1" value={sel.data.tag || ""} onChange={(e) => setTag(sel.id, e.target.value)} />
                <Switch checked={!sel.data.hideChip} onCheckedChange={(v) => setHide(sel.id, "hideChip", !v)} title="show chip (c)" />
              </div>
              {sel.type === "node" && sel.data.cat !== "title" && (
                <NodeMediaInspector
                  key={sel.id}
                  data={sel.data}
                  color={paintOf(sel.data.color) || ACCENT}
                  flowId={currentId}
                  withShots={sel.data.cat !== "mdnote"}
                  onIcon={(v) => setIcon(sel.id, v)}
                  onImages={(v) => setImages(sel.id, v)}
                />
              )}
              {sel.type === "node" && (
                <NodeAnchorField key={"anchor-" + sel.id} anchor={sel.data.anchor} artifacts={linked} onChange={(v) => setAnchor(sel.id, v)} />
              )}
              <div className="k" style={{ marginTop: 6 }}>
                color
              </div>
              <div className="fd-swatches">
                <span
                  className={"sw def" + (!sel.data.color ? " sel" : "")}
                  title="accent (default)"
                  style={{ background: "var(--color-accent)", ...inkFor(undefined) }}
                  onClick={() => setColor(sel.id, undefined)}
                >
                  {!sel.data.color ? "✓" : "∅"}
                </span>
                {paletteSlots.map((c) => (
                  <span
                    key={c}
                    className={"sw" + (slotOf(sel.data.color) === c ? " sel" : "")}
                    title={c}
                    style={{ background: paintOf(c), ...inkFor(paintOf(c)) }}
                    onClick={() => setColor(sel.id, c)}
                  >
                    {slotOf(sel.data.color) === c ? "✓" : ""}
                  </span>
                ))}
              </div>
              {sel.type !== "group" && sel.data.cat !== "title" && sel.data.cat !== "mdnote" && (
                <>
                  <div className="k" style={{ marginTop: 6 }}>
                    style
                  </div>
                  <div className="fd-stylerow">
                    {[
                      ["tinted", "Tinted"],
                      ["solid", "Solid"],
                      ["outline", "Outline"],
                    ].map(([v, label]) => (
                      <button
                        key={v}
                        type="button"
                        className={"fd-stybtn" + ((sel.data.style || "tinted") === v ? " sel" : "")}
                        title={label + " node style"}
                        onClick={() => setStyle(sel.id, v === "tinted" ? undefined : v)}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </>
              )}
              <div className="k" style={{ marginTop: 6 }}>
                content alignment
              </div>
              <div className="fd-aligngrid" title="align node content">
                {["top", "center", "bottom"].map((v) =>
                  ["left", "center", "right"].map((h) => {
                    const on = (sel.data.align || "left") === h && (sel.data.valign || vDefault(sel.data)) === v;
                    return (
                      <span
                        key={v + "-" + h}
                        className={"ag" + (on ? " sel" : "")}
                        data-h={h}
                        data-v={v}
                        title={v + " " + h}
                        onClick={() => setAlign(sel.id, h, v)}
                      />
                    );
                  }),
                )}
              </div>
              {sel.type === "node" && (
                <>
                  <div className="k" style={{ marginTop: 6 }}>
                    category (colour)
                  </div>
                  <FSelect
                    value={sel.data.cat || "process"}
                    onValueChange={(v) => setCat(sel.id, v)}
                    options={Object.keys(CAT).filter((c) => c !== "group")}
                  />
                  {portMode === "quad" && (
                    <>
                      <div className="k" style={{ marginTop: 6 }}>
                        orientation (where unset sides land)
                      </div>
                      <FSelect
                        value={sel.data.orient || "h"}
                        onValueChange={(v) => setOrient(sel.id, v)}
                        options={ORIENTS}
                      />
                    </>
                  )}
                  <div className="k" style={{ marginTop: 8 }}>
                    ports · label · direction · type · side
                  </div>
                  <div className="fd-none">Order sets the position on a side — drag ⠿ or use ↑↓.</div>
                  {portsOf(sel.data).map((p, i, a) => portRow(p, i, a.length, true))}
                  <div className="fd-bar" style={{ marginTop: 2 }}>
                    <Button variant="link" size="xs" className="h-auto px-0" onClick={() => addPort(sel.id, "in")}>
                      + add input
                    </Button>
                    <Button variant="link" size="xs" className="h-auto px-0" onClick={() => addPort(sel.id, "out")}>
                      + add output
                    </Button>
                  </div>
                </>
              )}
              {sel.type === "group" && (
                <>
                  <div className="k" style={{ marginTop: 8 }}>
                    {(sel.data.members || []).length} nodes inside · 1 merged input · 1 merged output
                  </div>
                  <div style={{ marginTop: 8, color: "var(--fd-mut)", fontSize: 11 }}>
                    A collapsed group is a black box exposing one in / one out. Double-click to expand it in place and see every connection.
                  </div>
                </>
              )}
            </div>
          )}

          <div className="fd-zonehead">
            <span className="fd-zone-label">Add</span>
          </div>
          <div className="fd-addgrid">
            {["process", "input", "output", "decision", "note", "title", "mdnote"].map((k) => (
              <button key={k} type="button" className="fd-addbtn capitalize" onClick={() => addNode(k)} title={"add " + k}>
                + {k}
              </button>
            ))}
          </div>

          <Sec id="reader" title="Reader" hint={linked.length ? String(linked.length) : null} defaultOpen>
            <div className="k">Linked artifacts — shown in the reader, one tab each</div>
            <ArtifactLinks linked={linked} onChange={setLinks} />
          </Sec>

          <Sec id="flow" title="Flow">
            <div className="k">Description</div>
            <Input className="h-8" value={flowDesc} placeholder="optional one-liner" onChange={(e) => setFlowDesc(e.target.value)} />
            <div className="k" style={{ marginTop: 6 }}>
              Port layout
            </div>
            <FSelect
              value={portMode}
              onValueChange={setPortMode}
              options={[
                ["quad", "Ports on all 4 sides (centred)"],
                ["lr", "Left / right only (classic header)"],
              ]}
            />
            <div className="k" style={{ marginTop: 6 }}>
              Connection style
            </div>
            <FSelect value={estyle} onValueChange={setEstyle} options={EDGE_STYLES} />
            <div className="fd-toggle-row" style={{ marginTop: 8 }}>
              <span>Hide port labels</span>
              <Switch checked={hidePortLabels} onCheckedChange={setHidePortLabels} />
            </div>
          </Sec>

          <Sec id="actions" title="Actions">
            <div className="fd-bar">
              <Button variant="outline" size="sm" className="flex-1" onClick={undo}>
                ↶ Undo
              </Button>
              <Button variant="outline" size="sm" className="flex-1" onClick={redo}>
                ↷ Redo
              </Button>
            </div>
            <Button variant="outline" size="sm" className="w-full justify-start" onClick={autoLayout}>
              Auto-layout
            </Button>
            <div className="fd-bar">
              <Button variant="outline" size="sm" className="flex-1" onClick={groupSelected} disabled={selCount < 2}>
                ⧉ Group{selCount > 1 ? " (" + selCount + ")" : ""}
              </Button>
              <Button variant="outline" size="sm" className="flex-1" onClick={() => sel && ungroup(sel.id)} disabled={!sel || sel.type !== "group"}>
                Ungroup
              </Button>
            </div>
            <div className="fd-bar">
              <Button variant="outline" size="sm" className="flex-1" onClick={exportJ}>
                Export ↓
              </Button>
              <Button variant="outline" size="sm" className="flex-1" onClick={importJ}>
                Import ↑
              </Button>
            </div>
          </Sec>

          <Sec id="shortcuts" title="Shortcuts">
            <dl className="fd-keys">
              <div>
                <kbd>Space</kbd>+drag<span>pan</span>
              </div>
              <div>
                <kbd>drag</kbd>
                <span>box-select</span>
              </div>
              <div>
                <kbd>⌘</kbd>+click<span>multi-select</span>
              </div>
              <div>
                <kbd>⌘G</kbd> / <kbd>⌘⇧G</kbd>
                <span>group / ungroup</span>
              </div>
              <div>
                <kbd>⌘Z</kbd> / <kbd>⌘⇧Z</kbd>
                <span>undo / redo</span>
              </div>
              <div>
                <kbd>⌘C</kbd> / <kbd>⌘V</kbd>
                <span>copy / paste</span>
              </div>
              <div>
                <kbd>⌘I</kbd> / <kbd>⌘O</kbd>
                <span>add in / out port</span>
              </div>
              <div>
                <kbd>c</kbd> <kbd>t</kbd> <kbd>d</kbd>
                <span>chip / title / desc</span>
              </div>
              <div>
                <kbd>⌥</kbd>+arrows<span>align (⌥ mac · ctrl win)</span>
              </div>
              <div>
                <kbd>⌫</kbd>
                <span>delete</span>
              </div>
            </dl>
          </Sec>
        </div>
      </div>
    </div>
  );

  // ---- file import/export (kept from the standalone tool) ----
  function exportJ() {
    const b = new Blob([JSON.stringify(stripEd(foldAll()), null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(b);
    a.download = (flowNameRef.current || "flow").replace(/[^a-z0-9]+/gi, "-").toLowerCase() + ".flow.json";
    a.click();
    flash("exported");
  }
  function importJ() {
    fileRef.current && fileRef.current.click();
  }
  function onFile(ev) {
    const f = ev.target.files && ev.target.files[0];
    if (!f) return;
    const rd = new FileReader();
    rd.onload = () => {
      try {
        const d = JSON.parse(rd.result);
        applyGraph(d);
        dirtyRef.current = true;
        scheduleSave();
        flash("imported " + f.name);
      } catch (err) {
        flash("bad JSON file");
      }
    };
    rd.readAsText(f);
    ev.target.value = "";
  }
}
