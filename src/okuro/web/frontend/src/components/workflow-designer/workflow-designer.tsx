// <!-- AGENT_HEADER
// role: code
// purpose: The drawn-workflow editor — shared FlowCanvas + workflow node types,
//   backend autosave with the clobber guard, and the Compile affordance that
//   turns the compiler's refusals into something an author can act on.
// AGENT_HEADER_END -->
import {
  addEdge,
  applyEdgeChanges,
  applyNodeChanges,
  useReactFlow,
  type Connection,
  type Edge,
  type EdgeChange,
  type EdgeTypes,
  type Node,
  type NodeChange,
  type NodeProps,
} from "@xyflow/react";
import React from "react";
import { useNavigate } from "react-router";

import { STEPS_LOWER } from "@/lib/nouns";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { FlowCanvas, useCanvasZoom, useInsetView } from "@/components/graph/canvas";
import { alignPositions, dagreLayout, reconcileEdgePorts } from "@/components/graph/nodes";
import { NodeViewContext } from "@/components/graph/nodes";
import { CopyPlus, Plus, Redo2, Settings2, SquareDashedMousePointer, StickyNote, Trash2, Undo2 } from "lucide-react";
import { Dock, dockZoomItem, useDockToast, type DockGroup, type DockItem } from "@/components/ui/dock";

import {
  useEditorSidePanel,
  useGraphClipboard,
  useGraphDock,
  useGraphEditor,
  useGraphHistory,
  useGraphKeyboard,
  useGraphSelection,
} from "@/components/graph/editor";
import { usePaneKeyboardArmed } from "@/lib/pane-active";
import { BridgeContext, FlowNode, LabeledEdge, NOOP_BRIDGE } from "@/components/graph/nodes";
import {
  roleApi,
  workflowApi,
  type AutoApproveRisk,
  type CompileResult,
  type WorkflowDetail,
  type WorkflowRunPolicyView,
} from "@/lib/api";
import type { RoleInfo } from "@/types/api";

import {
  carriedGraphKeys,
  graphIssues,
  isSubtask,
  newSubtaskData,
  normalizeSubtaskData,
  phaseNameOf,
  phasesOf,
  type NodeData,
} from "./contract";
import { WorkflowInspector } from "./workflow-inspector";
import { startTask } from "@/lib/task-start";
import { RUN_POLICY_LABEL, RUN_POLICY_SOURCE, WorkflowRunDialog } from "./workflow-run-dialog";
import { useWorkflowNodeView } from "./workflow-node-view";
import { useCopresenceTarget } from "@/shell/chat/copresence";

/** Both node types render through the SAME component /flow uses. What makes a
 *  subtask look and behave like a subtask is the view config, not a second
 *  implementation — see workflow-node-view.tsx. */
const WF_NODE_TYPES = {
  subtask: (props: NodeProps) => <FlowNode {...props} mode="quad" />,
  note: (props: NodeProps) => <FlowNode {...props} mode="quad" />,
};

/** Where the ports sit. A workflow reads as a vertical stack, so "tb" is the
 *  default; "lr" exists because a wide fan-out is easier to follow sideways.
 *  Graph-level, like /flow's own portMode. */
export type PortLayout = "tb" | "lr";

const NEW_NAME = "Untitled workflow";
/** Vertical distance between stacked subtasks. Comfortably clears a node at its
 *  tallest (a fan-out node with a prompt and chips runs ~250px) so a fresh
 *  subtask never lands on top of the one above it. */
const STACK_GAP = 260;
const ORIGIN = "web-workflow-designer";
const ACCENT = "var(--color-accent)";

// Edges draw through the SAME component /flow uses (owner ruling 2026-10-11:
// one edge language): a gradient from the source node's colour to the
// target's, the arrowhead in the target's colour. The colours come from this
// view's colorOf, so a dependency reads risk → risk.
//
// What stays /flow's alone is the edge VOCABULARY. An edge here is a
// dependency and nothing else, so it carries no label and no path style —
// serialize() stores only id/source/target, and the type below is applied on
// load, never saved.
// nodes.tsx is untyped (its @ts-nocheck header), so the cast sits here, at the
// one boundary where a typed file meets it.
const EDGE_TYPES: EdgeTypes = { labeled: LabeledEdge as EdgeTypes[string] };
const DEFAULT_EDGE = { type: "labeled" };
/** A part is an element of the Dock's surface: the others dim while one is picked (ui/dock.css). */
const DOCK_ELEMENT = { "data-dock-element": "" } as Node["domAttributes"];

/** True when a dimensions change came from a NodeResizer drag rather than from
 *  ReactFlow measuring a node it just mounted. Only the former is an edit worth
 *  saving; treating both alike either loses every resize or writes a revision
 *  on every page load. Exported so the distinction is pinned by a test. */
export function isResize(change: NodeChange): boolean {
  if (change.type !== "dimensions") return false;
  return !!change.setAttributes || change.resizing === true;
}

interface Props {
  workflowId: string | null;
  /** Put `id` into the address THROUGH THE ROUTER, never through `history`.
   *  See useGraphEditor's `syncId` doc for the measurement behind that. */
  syncId?: (id: string | null) => void;
}

/** A mount with no router around it (a test) still works; the address is a
 *  convenience, and reaching for `history` instead is the defect. */
const NOOP_SYNC_ID = () => {};

export function WorkflowDesigner({ workflowId, syncId = NOOP_SYNC_ID }: Props) {
  const navigate = useNavigate();
  const rf = useReactFlow();
  // fits frame the part the Dock's home slot leaves free (graph/canvas useInsetView, N8)
  const insetView = useInsetView();
  // CO-PRESENCE: Compile and Run are steps of okuro's guide (it never presses Run); the tools
  // are WorkflowDock's.
  const { ref: coCompile } = useCopresenceTarget("ui:workflows.compile", "Compile");
  const { ref: coRun } = useCopresenceTarget("ui:workflows.run", "Run");

  const [nodes, setNodes] = React.useState<Node[]>([]);
  const [edges, setEdges] = React.useState<Edge[]>([]);
  const [name, setName] = React.useState(NEW_NAME);
  const [description, setDescription] = React.useState("");
  // Stored connections whose endpoint node is gone. Nothing can attach them,
  // so the only honest treatment is to say so rather than drop them silently.
  const [undrawable, setUndrawable] = React.useState({ dangling: 0, portless: 0 });
  // Graph-level, exactly like okuro-flow persists its own `portMode`: how a
  // diagram is READ is a property of the diagram, not of any one node.
  const [portLayout, setPortLayout] = React.useState<PortLayout>("tb");
  // F5 — graph-level too: the run policy THIS workflow declares (null = it
  // declares none, so a run gets the shipped or default one — `effective`).
  const [runPolicy, setRunPolicy] = React.useState<AutoApproveRisk | null>(null);
  const [effectivePolicy, setEffectivePolicy] = React.useState<WorkflowRunPolicyView | undefined>();
  const [runOpen, setRunOpen] = React.useState(false);
  const [runParams, setRunParams] = React.useState<string[]>([]);
  // ONE selection source: the canvas's own node.selected (click, shift-drag
  // box, ctrl/cmd-click). The inspector edits the single selected part.
  const selection = useGraphSelection(nodes);
  const selected = selection.single;
  const selectedId = selected ? selected.id : null;
  // The shared editor shell (option A, step 4). "pinned": this panel also
  // holds the workflow's own settings, so on desktop it stays open; on a
  // phone it is a drawer behind the frame's opener, closed by default — it
  // used to have no closed state and covered the whole canvas.
  const side = useEditorSidePanel({ selCount: selection.count, policy: "pinned", openerLabel: "settings" });
  // Phone header: the controls behind ⋯ (owner ruling W6). Inert on desktop.
  const [topMore, setTopMore] = React.useState(false);
  // Tablet box-select mode: one-finger drag draws a selection box.
  const [multiSelect, setMultiSelect] = React.useState(false);
  const [roles, setRoles] = React.useState<RoleInfo[]>([]);
  const [compiled, setCompiled] = React.useState<CompileResult | null>(null);
  const [compiling, setCompiling] = React.useState(false);
  const [msg, setMsg] = React.useState("");

  // Live state, reachable from callbacks that must stay IDENTITY-STABLE. A
  // `serialize` or an `addSubtask` that changed identity on every node mutation
  // would re-render the canvas mid-gesture, and React Flow reads a re-render
  // during a pointer interaction as a drag — the click is then dropped and
  // onNodeClick never fires. So these callbacks read state through a mirror
  // instead of listing it as a dependency.
  //
  // The mirrors are written in ONE layout effect below, never during render.
  const nodesRef = React.useRef(nodes);
  const edgesRef = React.useRef(edges);
  const nameRef = React.useRef(name);
  const descRef = React.useRef(description);
  const portLayoutRef = React.useRef(portLayout);
  const runPolicyRef = React.useRef(runPolicy);
  // The loaded graph's keys this editor does not edit (B9, C04) — written back
  // verbatim by serialize(). Set only by adoptDoc, so it is not render state.
  const carriedRef = React.useRef(carriedGraphKeys(null));

  // an act the Dock reports itself (a toast with Undo) runs QUIETLY: no second message here
  const quiet = React.useRef(false);
  const quietly = (fn: () => void) => () => {
    quiet.current = true;
    try {
      fn();
    } finally {
      quiet.current = false;
    }
  };
  const flash = (text: string) => {
    if (quiet.current) return;
    setMsg(text);
    setTimeout(() => setMsg(""), 2200);
  };

  // `serialize` and `adoptDoc` are defined BELOW the coordinator (adoptDoc needs
  // the coordinator's own bookkeeping), so they reach it late-bound through
  // refs. The alternative — hoisting them above — would just move the cycle.
  const serializeRef = React.useRef<() => { nodes?: unknown[] } & Record<string, unknown>>(() => ({
    nodes: [],
    edges: [],
  }));
  const adoptRef = React.useRef<(d: WorkflowDetail) => void>(() => {});

  // The write coordinator — the same one /flow uses. Debounce, one save in
  // flight, the empty-canvas clobber guard and 409 adoption all live there;
  // what makes THIS editor dirty stays here, in markDirty's call sites.
  const editor = useGraphEditor<WorkflowDetail>({
    api: {
      create: (body) => workflowApi.create(body as Parameters<typeof workflowApi.create>[0]),
      upsert: (id, body) => workflowApi.upsert(id, body as Parameters<typeof workflowApi.upsert>[1]),
    },
    origin: ORIGIN,
    defaultName: NEW_NAME,
    initialId: workflowId,
    syncId,
    initiallyLoading: true,
    serialize: () => serializeRef.current(),
    getName: () => nameRef.current,
    getDescription: () => descRef.current,
    getNodeCount: () => nodesRef.current.length,
    adopt: (d) => adoptRef.current(d),
    flash,
    conflictMessage: "reloaded — this workflow was changed elsewhere",
  });
  // 409 adoption, base_rev and the save badge are the coordinator's business
  // now — this editor only says WHEN something changed.
  // currentIdRef / dirtyRef / loadingRef are plain useRef objects created once
  // inside the coordinator, so their identity never changes. They are listed in
  // the dependency arrays below anyway: a ref that arrives through a custom
  // hook cannot be PROVEN stable at this call site, and listing a value that
  // never changes costs nothing while an omission is indistinguishable from the
  // omission that matters. (/flow once autosaved a blank graph over a real one
  // because a dependency array left out a function that closed over state.)
  const { saveState, markDirty, doSave, adoptMeta, currentIdRef, dirtyRef, loadingRef } = editor;

  const roleIds = React.useMemo(() => roles.map((r) => r.id), [roles]);

  // ---- role catalogue ----
  // Fetched once. A failure is non-fatal on purpose: the picker degrades to the
  // roles already on the canvas, and Compile still enforces the real catalogue.
  React.useEffect(() => {
    let live = true;
    roleApi
      .list()
      .then((r: { roles: RoleInfo[] }) => live && setRoles(r.roles))
      .catch(() => live && setRoles([]));
    return () => {
      live = false;
    };
  }, []);

  // ---- undo / redo ----
  // The shared graph/editor history (option A). A step is the GRAPH as
  // serialize() writes it — no selection, no measurement — so a click or a
  // re-measure is never a step; settings stay out, as in /flow.
  const { undo, redo, reset: resetHistory, canUndo, canRedo } = useGraphHistory({
    snapshot: () => {
      const g = serialize();
      return JSON.stringify({ nodes: g.nodes, edges: g.edges });
    },
    apply: (str) => {
      const g = JSON.parse(str) as { nodes: Node[]; edges: Edge[] };
      setNodes(g.nodes);
      setEdges(g.edges.map((e) => ({ ...e, ...DEFAULT_EDGE })));
      markDirty();
    },
    watch: [nodes, edges],
    onFlash: flash,
  });

  // ---- copy / paste / align / keyboard ----
  // The shared graph/editor behaviours, as /flow has them: ⌘Z / ⌘⇧Z / ⌘Y,
  // ⌘C / ⌘V, the WASD align chord and the Space-pan guard — armed only while
  // this pane is the one on screen.
  const freshId = (prefix: string) =>
    `${prefix}${Date.now().toString(36)}${Math.floor(Math.random() * 1e6).toString(36)}`;
  const { copy, paste, duplicate } = useGraphClipboard<Node, Edge>({
    getNodes: () => nodesRef.current,
    getEdges: () => edgesRef.current,
    setNodes,
    setEdges,
    newId: (_base, kind) => freshId(kind === "edge" ? "e" : "n"),
    afterPaste: () => markDirty(),
    onFlash: flash,
    noun: "part",
  });
  const align = (dir: "left" | "right" | "top" | "bottom") => {
    const pos = alignPositions(nodesRef.current.filter((n) => n.selected), dir) as Record<
      string,
      { x: number; y: number }
    > | null;
    if (!pos) return false;
    setNodes((ns) => ns.map((n) => (pos[n.id] ? { ...n, position: pos[n.id]! } : n)));
    markDirty();
    flash("aligned " + dir);
    return true;
  };
  const deleteSelected = () => {
    const ids = new Set(nodesRef.current.filter((n) => n.selected).map((n) => n.id));
    if (!ids.size) return;
    setEdges((es) => es.filter((e) => !ids.has(e.source) && !ids.has(e.target)));
    setNodes((ns) => ns.filter((n) => !ids.has(n.id)));
    markDirty();
    flash("deleted " + ids.size + " part" + (ids.size > 1 ? "s" : ""));
  };
  const kbdArmed = usePaneKeyboardArmed();
  useGraphKeyboard({
    armed: kbdArmed,
    actions: () => ({ undo, redo, copy, paste, align }),
    rootSelector: ".wf-root",
  });

  // ---- load / adopt ----
  const adoptDoc = React.useCallback((d: WorkflowDetail) => {
    loadingRef.current = true;
    // Identity + rev + the clobber guard's baseline, and it cancels anything the
    // previous document had in flight.
    adoptMeta(d as WorkflowDetail & { graph?: { nodes?: unknown[] } });
    const g = d.graph || { nodes: [], edges: [] };
    const ns = ((g.nodes as Node[]) || []).map((n) => ({
      ...n,
      type: n.type || (isSubtask(n.data as NodeData) ? "subtask" : "note"),
    }));
    const es = ((g.edges as Edge[]) || []).map((e) => ({ ...e, ...DEFAULT_EDGE }));
    // The same reconciliation /flow does, from the same module: React Flow
    // refuses an edge whose handle the node does not declare and silently
    // does not draw it. This store holds two documents today, so the audit
    // that found 40 such edges in 1,306 was all /flow's — but the editors
    // share the canvas, the ports and this failure mode, so they share the
    // fix rather than waiting for the first workflow to lose a connection.
    const rec = reconcileEdgePorts(ns, es) as {
      nodes: Node[];
      dangling: Edge[];
      portless: Edge[];
    };
    setNodes(rec.nodes);
    setEdges(es);
    setUndrawable({ dangling: rec.dangling.length, portless: rec.portless.length });
    setName(d.name || NEW_NAME);
    setDescription(d.description || "");
    const st = (g as { settings?: { portLayout?: string } }).settings;
    setPortLayout(st?.portLayout === "lr" ? "lr" : "tb");
    carriedRef.current = carriedGraphKeys(g as unknown as Record<string, unknown>);
    const rp = g.run_policy?.auto_approve_risk;
    setRunPolicy(rp === "none" || rp === "medium" || rp === "high" ? rp : null);
    setEffectivePolicy(d.run_policy);
    // A different document: its history starts here.
    resetHistory();
    setTimeout(() => (loadingRef.current = false), 60);
  }, [adoptMeta, loadingRef, resetHistory]);

  React.useEffect(() => {
    if (!workflowId) {
      loadingRef.current = false;
      return;
    }
    let live = true;
    workflowApi
      .get(workflowId)
      .then((d) => live && adoptDoc(d))
      .catch(() => {
        loadingRef.current = false;
        flash("failed to load workflow");
      });
    return () => {
      live = false;
    };
  }, [workflowId, adoptDoc, loadingRef]);

  // ---- serialize + autosave ----
  const serialize = React.useCallback(
    () => ({
      // First, so nothing carried can shadow a key this editor owns.
      ...carriedRef.current.keys,
      nodes: nodesRef.current.map((n) => ({
        id: n.id,
        type: n.type,
        position: n.position,
        width: n.width,
        height: n.height,
        data: isSubtask(n.data as NodeData)
          ? normalizeSubtaskData(n.data as NodeData)
          : (n.data as NodeData),
      })),
      edges: edgesRef.current.map((e) => ({ id: e.id, source: e.source, target: e.target })),
      settings: { ...carriedRef.current.settings, portLayout: portLayoutRef.current },
      // F5 — written only when declared, so an undeclared workflow keeps
      // inheriting the shipped/default policy instead of pinning "none".
      ...(runPolicyRef.current ? { run_policy: { auto_approve_risk: runPolicyRef.current } } : {}),
    }),
    [],
  );

  // ---- the ONE place every ref above is written ----
  // A ref write during render is invisible to React: the value changes without
  // a re-render, so anything that DOES render from it silently shows the old
  // one. Keeping all seven writes here keeps the mirrors a side effect, which
  // is what they are.
  //
  // useLayoutEffect, not useEffect: the autosave debounce is a pending
  // setTimeout, and a passive effect can be preempted by a timer that has
  // already come due — the save would then serialize a stale mirror. A layout
  // effect flushes inside the commit, before the browser can run any timer.
  React.useLayoutEffect(() => {
    nodesRef.current = nodes;
    edgesRef.current = edges;
    nameRef.current = name;
    descRef.current = description;
    portLayoutRef.current = portLayout;
    runPolicyRef.current = runPolicy;
    // The late-bind the coordinator was built for — see serializeRef above.
    serializeRef.current = serialize;
    adoptRef.current = adoptDoc;
  }, [nodes, edges, name, description, portLayout, runPolicy, serialize, adoptDoc]);

  // ---- graph editing ----
  const onNodesChange = React.useCallback(
    (changes: NodeChange[]) => {
      setNodes((ns) => applyNodeChanges(changes, ns));
      // Selection and MEASUREMENT are viewport noise, not workflow edits —
      // autosaving on them would write a row every time a node is clicked or
      // the canvas re-measures on mount.
      //
      // A NodeResizer drag is NOT noise: it arrives as a dimensions change too,
      // but carries `setAttributes` (which is what writes node.width/height) or
      // `resizing`. Measurement changes carry neither, so this tells a deliberate
      // resize apart from the canvas measuring itself — without it, a resize
      // would look right until reload and then be gone.
      if (changes.some((c) => c.type !== "select" && (c.type !== "dimensions" || isResize(c))))
        markDirty();
    },
    [markDirty],
  );

  const onEdgesChange = React.useCallback(
    (changes: EdgeChange[]) => {
      setEdges((es) => applyEdgeChanges(changes, es));
      if (changes.some((c) => c.type !== "select")) markDirty();
    },
    [markDirty],
  );

  const onConnect = React.useCallback(
    (conn: Connection) => {
      setEdges((es) => addEdge({ ...conn, ...DEFAULT_EDGE }, es));
      markDirty();
    },
    [markDirty],
  );

  const addSubtask = React.useCallback(() => {
    const id = `n${Date.now().toString(36)}${Math.floor(Math.random() * 1e4).toString(36)}`;
    // New nodes land in the phase the author is currently working in, so
    // building a phase does not mean retyping the phase number every time.
    const sel = nodesRef.current.find((n) => n.selected);
    const phase = Number((sel?.data as NodeData | undefined)?.phase) || 1;
    const centre = rf.screenToFlowPosition
      ? rf.screenToFlowPosition({ x: window.innerWidth / 2, y: window.innerHeight / 2 })
      : { x: 120, y: 120 };
    setNodes((ns) => {
      // Extend the STACK rather than dropping the node wherever the viewport
      // happens to be: a workflow reads top-to-bottom, so a new subtask belongs
      // under the lowest one, in the same column. Cascading it diagonally (the
      // old behaviour) fought the direction the ports now point.
      const last = ns.reduce<{ x: number; y: number } | null>(
        (lo, n) => (!lo || n.position.y > lo.y ? { x: n.position.x, y: n.position.y } : lo),
        null,
      );
      const position = last
        ? { x: last.x, y: last.y + STACK_GAP }
        : { x: centre.x, y: centre.y };
      return [
        ...ns.map((n) => ({ ...n, selected: false })),
        {
          id,
          type: "subtask",
          position,
          data: newSubtaskData(phase) as unknown as Record<string, unknown>,
          selected: true,
        },
      ];
    });
    markDirty();
  }, [markDirty, rf]);

  const addNote = React.useCallback(() => {
    const id = `note${Date.now().toString(36)}`;
    setNodes((ns) => [
      ...ns,
      {
        id,
        type: "note",
        position: { x: 60, y: 60 + ns.length * 20 },
        data: { kind: "note", title: "note" },
      },
    ]);
    markDirty();
  }, [markDirty]);

  const autoLayout = React.useCallback(() => {
    // "TB": a workflow is a vertical stack, phase 1 at the top and dependencies
    // flowing down, which is also where the node ports are. /flow keeps the
    // default "LR" — same helper, different reading direction.
    setNodes((ns) =>
      dagreLayout(ns, edgesRef.current, portLayoutRef.current === "lr" ? "LR" : "TB"),
    );
    markDirty();
    setTimeout(() => insetView.fit({ duration: 220, padding: 0.18 }), 40);
  }, [markDirty, rf]);

  const updateSelected = React.useCallback(
    (patch: NodeData) => {
      if (!selectedId) return;
      setNodes((ns) =>
        ns.map((n) =>
          n.id === selectedId ? { ...n, data: patch as unknown as Record<string, unknown> } : n,
        ),
      );
      markDirty();
    },
    [markDirty, selectedId],
  );

  /** Inline edit from a node (double-click on its title or prompt). Addressed by
   *  id rather than by selection, because double-clicking a field is not the
   *  same gesture as selecting the node and must not depend on it. Merges into
   *  the node's existing data so an inline edit can never drop a field the
   *  inspector owns. */
  const patchNode = React.useCallback(
    (nodeId: string, patch: NodeData) => {
      setNodes((ns) =>
        ns.map((n) =>
          n.id === nodeId
            ? { ...n, data: { ...(n.data as NodeData), ...patch } as unknown as Record<string, unknown> }
            : n,
        ),
      );
      markDirty();
    },
    [markDirty],
  );

  /** /workflows' half of the shared node: what it may edit, where its colour
   *  comes from, its ports and badges. Business logic as DATA — there is no
   *  workflow node COMPONENT any more. */
  const nodeView = useWorkflowNodeView(roleIds, portLayout);

  /** The shared node writes edits back through BridgeContext. Only the two
   *  free-text slots are wired: RENAME is the title, SETSUB is the prompt.
   *  Everything else in the bridge stays a no-op, which is exactly what makes
   *  /flow's port and edge affordances inert here without a single conditional
   *  — the node offers them, this view simply declines to answer. */
  const nodeBridge = React.useMemo(
    () => ({
      ...NOOP_BRIDGE,
      RENAME: (nodeId: string, v: string) => patchNode(nodeId, { title: v }),
      SETSUB: (nodeId: string, v: string) => patchNode(nodeId, { prompt: v }),
    }),
    [patchNode],
  );

  /**
   * R5 (372ccdb2), PERMANENT BRANCH — A MODAL, NOT AN ARM, and the weight was
   * read from the store rather than assumed.
   *
   * The p3 spec records "no confirm on delete — nothing". There WAS one, a
   * `window.confirm`, which is the single surface okuro-ds can never style and
   * the exact thing R5 removes. So this was the WRONG KIND of confirm, not a
   * missing one — the third file in this pass where that turned out to be the
   * case.
   *
   * And it really is permanent. `graphdoc/store.py:274::delete_doc` runs
   * `DELETE FROM docs` AND `DELETE FROM history` in ONE transaction, with the
   * comment "History dies with its document" — because ids are name slugs, so
   * leaving snapshots behind would let a later document of the same name
   * inherit a stranger's history. There is nothing to restore, which is why
   * R5 gives this the modal and gives the reversible acts the arm.
   */
  const [pendingDelete, setPendingDelete] = React.useState(false);
  const deleteWorkflow = React.useCallback(async () => {
    const id = currentIdRef.current;
    if (!id) return;
    setPendingDelete(false);
    try {
      await workflowApi.remove(id, ORIGIN);
      navigate("/work/workflows");
    } catch {
      flash("failed to delete");
    }
  }, [navigate, currentIdRef]);

  // ---- compile ----
  const compile = React.useCallback(async () => {
    const id = currentIdRef.current;
    if (!id) {
      flash("nothing saved to compile yet");
      return;
    }
    setCompiling(true);
    try {
      // Flush pending edits first — compiling the previous revision and showing
      // its errors against the current drawing is worse than not compiling.
      if (dirtyRef.current) await doSave();
      setCompiled(await workflowApi.compile(id));
    } catch (e) {
      setCompiled({ ok: false, error: e instanceof Error ? e.message : String(e) });
    } finally {
      setCompiling(false);
    }
  }, [doSave, currentIdRef, dirtyRef]);

  // ---- run (F5) ----
  // Flush, then read the SAVED workflow's declared params and effective
  // policy: the form asks for exactly what the start will check.
  const openRun = React.useCallback(async () => {
    const id = currentIdRef.current;
    if (!id) {
      flash("nothing saved to run yet");
      return;
    }
    try {
      if (dirtyRef.current) await doSave();
      const d = await workflowApi.get(id);
      setRunParams(d.declared_params ?? []);
      setEffectivePolicy(d.run_policy);
      setRunOpen(true);
    } catch {
      flash("failed to prepare the run");
    }
  }, [doSave, currentIdRef, dirtyRef]);

  // ---- derived ----
  const selectedIsSubtask = !!selected && isSubtask(selected.data as NodeData);
  const knownPhases = React.useMemo(
    () => phasesOf(nodes as Array<{ id: string; data?: NodeData }>),
    [nodes],
  );
  const issues = React.useMemo(
    () => graphIssues(nodes as Array<{ id: string; data?: NodeData }>, edges, roleIds),
    [nodes, edges, roleIds],
  );

  const saveBadge =
    saveState === "saving" ? "saving…" : saveState === "saved" ? "saved" : saveState === "error" ? "save failed" : "";

  // ---- THE DOCK (component.dock, the okuro-action-bar M3) is WorkflowDock below; the editor
  // hands it the canvas, its acts and the pick. Its own component, so a zoom re-renders the
  // Dock, never the whole editor mid-gesture.
  const canvasRef = React.useRef<HTMLDivElement | null>(null);
  const picked = React.useMemo(() => selection.nodes.map((n) => n.id), [selection]);
  const deselect = React.useCallback(() => {
    setNodes((ns) => (ns.some((n) => n.selected) ? ns.map((n) => (n.selected ? { ...n, selected: false } : n)) : ns));
  }, []);
  // the other parts dim while one is picked (component.dock: rest of the surface 0.42) — a
  // projection only: serialize() writes none of it
  // (one copy per node object, so a node React Flow already has keeps its identity)
  const shown = React.useRef(new WeakMap<Node, Node>());
  const shownNodes = React.useMemo(() => nodes.map((n) => {
    let m = shown.current.get(n);
    if (!m) { m = { ...n, domAttributes: DOCK_ELEMENT }; shown.current.set(n, m); }
    return m;
  }), [nodes]);

  return (
    <NodeViewContext.Provider value={nodeView}>
    <BridgeContext.Provider value={nodeBridge}>
      <div className="fd-root wf-root">
        {/* PHONE: back + name + ⋯ (owner ruling W6, as /flow). Every `fd-x`
            folds behind ⋯ below md; graph.css holds the rule. Part actions
            live in the tool bar on the canvas, not here. */}
        <div className="fd-topbar" data-more={topMore || undefined}>
          <button className="fd-tbtn" onClick={() => navigate("/work/workflows")}>
            ‹ Workflows
          </button>
          <input
            className="fd-nameinput"
            value={name}
            aria-label="Workflow name"
            onChange={(e) => {
              setName(e.target.value);
              markDirty();
            }}
          />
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
          <button className="fd-tbtn fd-x" onClick={autoLayout} disabled={nodes.length === 0}>
            Auto-layout
          </button>
          <button
            ref={coCompile}
            className="fd-tbtn fd-x"
            onClick={compile}
            disabled={compiling}
            data-testid="wf-compile"
          >
            {compiling ? "Compiling…" : "Compile"}
          </button>
          <button ref={coRun} className="fd-tbtn fd-x" onClick={openRun} data-testid="wf-run">
            Run
          </button>
          <span className="fd-x" style={{ flex: 1 }} />
          {msg && <span className="fd-savebadge">{msg}</span>}
          <button className="fd-tbtn danger fd-x" onClick={() => setPendingDelete(true)}>
            Delete
          </button>
        </div>

        {/* `ui/dialog` steers `open` through `usePaneModalOpen`, so this cannot
            survive a topic change and leave the app unclickable (the class fix
            from commit 164647757). */}
        <Dialog open={pendingDelete} onOpenChange={(o) => !o && setPendingDelete(false)}>
          <DialogContent className="max-w-md">
            <DialogHeader>
              <DialogTitle>Delete “{name}”?</DialogTitle>
              <DialogDescription>
                This removes the workflow AND its version history in one
                transaction — the store deletes both together on purpose, so a
                later workflow of the same name cannot inherit these snapshots.
                There is nothing to restore afterwards. The drawing, its{" "}
                {STEPS_LOWER}, its roles and its acceptance criteria are gone.
              </DialogDescription>
            </DialogHeader>
            <div className="flex justify-end gap-2">
              <Button variant="outline" size="sm" onClick={() => setPendingDelete(false)}>
                Keep it
              </Button>
              <Button variant="destructive" size="sm" onClick={deleteWorkflow}>
                Delete permanently
              </Button>
            </div>
          </DialogContent>
        </Dialog>

        <WorkflowRunDialog
          open={runOpen}
          onOpenChange={setRunOpen}
          workflowName={name}
          params={runParams}
          policy={effectivePolicy}
          onRun={(params, title) =>
            startTask(
              title || `Workflow run: ${name}`,
              (headers) =>
                workflowApi.run(
                  currentIdRef.current as string,
                  { params, source: "designer", ...(title ? { title } : {}) },
                  headers,
                ),
              { link: (res) => ({ taskId: res.task_id }) },
            )
          }
          onStarted={(res) => navigate(res.url)}
        />

        {undrawable.dangling + undrawable.portless > 0 && (
          <div className="fd-undrawable" role="status">
            {undrawable.dangling + undrawable.portless} stored{" "}
            {undrawable.dangling + undrawable.portless === 1 ? "connection" : "connections"} could
            not be drawn
            {undrawable.dangling > 0 && ` — ${undrawable.dangling} with no node to attach to`}
            {undrawable.portless > 0 && ` — ${undrawable.portless} on a title or note node`}
          </div>
        )}

        <div className="fd-wrap">
          <div ref={canvasRef} className="fd-canvas">
            <FlowCanvas
              nodes={shownNodes}
              edges={edges}
              nodeTypes={WF_NODE_TYPES}
              edgeTypes={EDGE_TYPES}
              accent={ACCENT}
              onNodesChange={onNodesChange}
              onEdgesChange={onEdgesChange}
              onConnect={onConnect}
              onNodesDelete={() => markDirty()}
              onNodeDragStop={() => markDirty()}
              // Selection is the canvas's own (useGraphSelection) — clicks
              // need no handler of their own here.
              onNodeClick={() => {}}
              onPaneClick={() => {}}
              // Double-click on an edge does nothing here. It used to DELETE the
              // edge, with no undo, on the gesture /flow uses to edit an edge's
              // label. Select the edge and press Backspace/Delete instead.
              onEdgeDoubleClick={() => {}}
              onNodeDoubleClick={() => {}}
              multiSelect={multiSelect}
              copresence={{ view: "workflow", doc: workflowId }}
              // zoom is a tool in the Dock (owner K2B): no zoom controls in the canvas corner
              controls={false}
            />
            <WorkflowDock containerRef={canvasRef} armed={kbdArmed} picked={picked} onDeselect={deselect}
              acts={{ addNote, addSubtask, duplicate: quietly(duplicate), remove: quietly(deleteSelected), undo, redo }}
              titleOf={(nodeId) => String((nodes.find((n) => n.id === nodeId)?.data as NodeData | undefined)?.title || "the part")}
              canUndo={canUndo} canRedo={canRedo}
              multiSelect={multiSelect} onToggleMultiSelect={() => setMultiSelect((v) => !v)}
              settingsOpen={!side.collapsed} onToggleSettings={() => side.setCollapsed((v) => !v)} />
            {compiled && <PlanPanel result={compiled} onClose={() => setCompiled(null)} />}
          </div>

          <div
            className={"fd-side" + (side.collapsed ? " fd-side-collapsed" : "")}
            style={side.collapsed ? { width: 0 } : undefined}
          >
            <button
              type="button"
              className="fd-inspector-close"
              title="Close settings"
              aria-label="Close settings"
              onClick={() => side.setCollapsed(true)}
            >
              ✕
            </button>
            {selection.count > 1 ? (
              <div className="fd-inspector-head">
                <h2>{selection.count} selected</h2>
                <div className="fd-sub">
                  Drag to move them together, Backspace to delete. Select one
                  part to edit it.
                </div>
              </div>
            ) : selectedIsSubtask && selected ? (
              <>
                <div className="fd-inspector-head">
                  <h2>Part</h2>
                  <div className="fd-sub">
                    {phaseNameOf(
                      nodes as Array<{ id: string; data?: NodeData }>,
                      Number((selected.data as NodeData).phase),
                    )}
                  </div>
                </div>
                <WorkflowInspector
                  nodeId={selected.id}
                  data={selected.data as NodeData}
                  roles={roles}
                  knownPhases={knownPhases}
                  onChange={updateSelected}
                />
              </>
            ) : (
              <>
                <div className="fd-inspector-head">
                  <h2>Workflow</h2>
                  <div className="fd-sub">
                    Drawn, not decomposed — every node is a part brief, every
                    edge a dependency.
                  </div>
                </div>

                <h2>Description</h2>
                <input
                  className="fd-descinput"
                  value={description}
                  aria-label="Workflow description"
                  placeholder="what this workflow is for"
                  onChange={(e) => {
                    setDescription(e.target.value);
                    markDirty();
                  }}
                />

                <h2>Port layout</h2>
                <select
                  className="wf-select"
                  aria-label="Port layout"
                  value={portLayout}
                  onChange={(e) => {
                    setPortLayout(e.target.value === "lr" ? "lr" : "tb");
                    markDirty();
                  }}
                >
                  <option value="tb">Top / bottom — vertical stack</option>
                  <option value="lr">Left / right — horizontal</option>
                </select>
                <div className="wf-hint">
                  A workflow reads top-down by default: step 1 first,
                  dependencies flowing down. Auto-layout follows this setting.
                </div>

                <h2>Run policy</h2>
                <select
                  className="wf-select"
                  aria-label="Run policy"
                  data-testid="wf-run-policy-select"
                  value={runPolicy ?? ""}
                  onChange={(e) => {
                    const v = e.target.value;
                    setRunPolicy(v === "none" || v === "medium" || v === "high" ? v : null);
                    markDirty();
                  }}
                >
                  <option value="">
                    {effectivePolicy?.source && effectivePolicy.source !== "declared"
                      ? `Not set — ${RUN_POLICY_LABEL[effectivePolicy.auto_approve_risk ?? "none"].toLowerCase()} (${RUN_POLICY_SOURCE[effectivePolicy.source]})`
                      : "Not set — the shipped or default policy"}
                  </option>
                  <option value="none">{RUN_POLICY_LABEL.none}</option>
                  <option value="medium">{RUN_POLICY_LABEL.medium}</option>
                  <option value="high">{RUN_POLICY_LABEL.high}</option>
                </select>
                <div className="wf-hint">
                  Every start of this workflow gets this policy — Run here, the
                  API, MCP, a schedule. Decision gates always stop for you.
                </div>

                <h2>Steps</h2>
                {knownPhases.length === 0 ? (
                  <div className="fd-placeholder">
                    No parts yet. Add one — it needs a step and a role before
                    it can compile.
                  </div>
                ) : (
                  <div className="wf-rail">
                    {knownPhases.map((p) => {
                      const count = nodes.filter(
                        (n) =>
                          isSubtask(n.data as NodeData) && Number((n.data as NodeData).phase) === p,
                      ).length;
                      return (
                        <span className="wf-rail-item active" key={p}>
                          P{p} · {count}
                        </span>
                      );
                    })}
                  </div>
                )}

                <h2>Validity</h2>
                {issues.length === 0 ? (
                  <div className="fd-sub">
                    No authoring mistakes found. Compile to check against the
                    live role catalogue.
                  </div>
                ) : (
                  <div className="wf-issues" data-testid="wf-graph-issues">
                    <ul>
                      {issues.slice(0, 7).map((i, idx) => (
                        <li key={idx}>{i.message}</li>
                      ))}
                    </ul>
                    {issues.length > 7 && (
                      <div>…and {issues.length - 7} more</div>
                    )}
                  </div>
                )}

                <h2>Select a node</h2>
                <div className="fd-placeholder">
                  Click a part to edit its role, step, prompt and acceptance
                  criteria.
                </div>
              </>
            )}
          </div>
        </div>
      </div>
    </BridgeContext.Provider>
    </NodeViewContext.Provider>
  );
}

interface WorkflowDockProps {
  containerRef: React.RefObject<HTMLElement | null>;
  armed: boolean;
  picked: readonly string[];
  /** a part's title, for what the toast says */
  titleOf(id: string): string;
  onDeselect(how: string): void;
  /** duplicate / remove run quietly: the Dock says what they did, with Undo */
  acts: { addNote(): void; addSubtask(): void; duplicate(): void; remove(): void; undo(): void; redo(): void };
  canUndo: boolean;
  canRedo: boolean;
  multiSelect: boolean;
  onToggleMultiSelect(): void;
  settingsOpen: boolean;
  onToggleSettings(): void;
}

/** /workflows' instance of the one Dock (component.dock, the okuro-action-bar M3). HOME,
 *  canvas-level only: New note | Multi-select · Undo · Redo | Settings · Zoom, and New part
 *  last (the one primary); narrow: the tools and the view fold into ⋯ Tools. A PICK (one part,
 *  or several — graph/editor useGraphDock) sends the whole bar to it: Settings · Duplicate ·
 *  Delete; Duplicate and Delete say so in a toast with Undo (useDockToast, as Studio). Zoom is
 *  the Dock's one zoom tool (no canvas-corner controls). */
function WorkflowDock({ containerRef, armed, picked, titleOf, onDeselect, acts, canUndo, canRedo, multiSelect,
  onToggleMultiSelect, settingsOpen, onToggleSettings }: WorkflowDockProps) {
  // CO-PRESENCE: the tools are a step of okuro's guide
  const { ref: coTools } = useCopresenceTarget("ui:workflows.tools", "The workflow tools");
  const { ref: coZoom } = useCopresenceTarget("ui:workflows.zoom", "Zoom");
  const { ref: coPart } = useCopresenceTarget("ui:workflows.part-actions", "Part actions");
  const zoom = useCanvasZoom();
  const settingsLabel = settingsOpen ? "Hide settings" : "Show settings";
  const groups: DockGroup[] = [
    { id: "act", items: [
      { id: "note", icon: StickyNote, label: "New note", onSelect: acts.addNote },
      { id: "new", icon: Plus, label: "New part", primary: true, onSelect: acts.addSubtask },
    ] },
    { id: "tools", fold: true, items: [
      { id: "multi", icon: SquareDashedMousePointer, active: multiSelect,
        label: multiSelect ? "Multi-select: on (drag = box-select)" : "Multi-select: off (drag = pan)",
        onSelect: onToggleMultiSelect },
      { id: "undo", icon: Undo2, label: "Undo (Ctrl+Z)", disabled: !canUndo, onSelect: acts.undo },
      { id: "redo", icon: Redo2, label: "Redo (Ctrl+Shift+Z)", disabled: !canRedo, onSelect: acts.redo },
    ] },
    { id: "view", fold: true, items: [
      { id: "settings", icon: Settings2, label: settingsLabel, active: settingsOpen, onSelect: onToggleSettings },
      dockZoomItem({ ...zoom, memberRef: coZoom }),
    ] },
  ];
  // ---- element mode: the picked part(s) (React Flow owns the selection, its clicks and the pan)
  const target = useGraphDock(containerRef, { nodes: picked }, { onClear: onDeselect, armed });
  const member = "ui:workflows.part-actions";
  // Duplicate / Delete say what they did, with Undo (component.toast, as Studio's)
  const say = useDockToast();
  const named = (verb: string) => (picked.length === 1 ? `${verb} ${titleOf(picked[0]!)}` : `${verb} ${picked.length} parts`);
  const undoable = (verb: string, act: () => void) => () => {
    const text = named(verb);
    act();
    say(text, { action: { label: "Undo", onClick: acts.undo } });
  };
  const items: DockItem[] = target ? [
    { id: "el:settings", icon: Settings2, label: settingsLabel, active: settingsOpen, member, onSelect: onToggleSettings },
    { id: "el:duplicate", icon: CopyPlus, label: "Duplicate", member, onSelect: undoable("Duplicated", acts.duplicate) },
    { id: "el:delete", icon: Trash2, label: "Delete", member, onSelect: undoable("Deleted", acts.remove) },
  ] : [];
  const at = !!target;
  const dockRoot = React.useCallback((el: HTMLElement | null) => {
    const a = coTools(el);
    const b = at ? coPart(el) : undefined;
    return () => { if (typeof a === "function") a(); if (typeof b === "function") b(); };
  }, [coTools, coPart, at]);
  return (
    <Dock id="workflows" label="Workflow tools" containerRef={containerRef} groups={groups} rootRef={dockRoot} canvasOverlay
      selection={target ? { key: target.key, element: target.element, items, onClear: onDeselect } : null} />
  );
}

/** The compile result, in the two shapes it comes in: the phase/subtask
 *  structure the orchestrator would run, or the compiler's refusal. */
function PlanPanel({ result, onClose }: { result: CompileResult; onClose: () => void }) {
  if (!result.ok) {
    return (
      <div className="wf-plan error" data-testid="wf-plan-error">
        <div className="wf-plan-hd">
          <span className="wf-plan-ttl">Will not compile</span>
          <button className="wf-plan-close" onClick={onClose} aria-label="Close">
            ×
          </button>
        </div>
        <div className="wf-plan-err">{result.error}</div>
      </div>
    );
  }
  return (
    <div className="wf-plan" data-testid="wf-plan">
      <div className="wf-plan-hd">
        <span className="wf-plan-ttl">Compiled plan</span>
        <span className="wf-plan-count">
          {result.plan.phases.length} steps · {result.subtask_count} parts
        </span>
        <button className="wf-plan-close" onClick={onClose} aria-label="Close">
          ×
        </button>
      </div>
      {result.plan.phases.map((p) => (
        <div className="wf-plan-phase" key={p.id}>
          <div className="wf-plan-phase-hd">
            <span className="wf-plan-st-id">P{p.id}</span>
            <span className="wf-plan-phase-name">{p.name}</span>
            {p.serialize && <span className="wf-chip">serial</span>}
          </div>
          {p.subtasks.map((s) => (
            <div className="wf-plan-st" key={s.id}>
              <span className="wf-plan-st-id">{s.id}</span>
              <span className="wf-plan-st-role">{s.role}</span>
              <span className="wf-plan-st-desc">{s.description}</span>
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}
