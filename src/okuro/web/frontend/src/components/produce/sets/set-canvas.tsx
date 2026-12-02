// <!-- AGENT_HEADER
// role: code
// purpose: The canvas view of the ONE stored Prompt, inside Make (owner
//   decision a143b4fd: a "Canvas" toggle on the Make box when it has sets;
//   plan 98062cf7 Screen 2, P7). The 4th consumer of the shared canvas
//   (components/graph FlowCanvas + FlowNode) with its own NodeViewConfig
//   (set-node-view). Lists -> the Prompt's "data" set ports -> the model ->
//   the Made group once a run exists. Drawn from lib/prompt-sets-graph
//   promptToGraph and written back through graphToPrompt / lib/prompt-sets —
//   the field and the canvas edit one Prompt and cannot drift. Edits here:
//   move a node (Prompt.layout.nodes, view state), wire a list onto a set's
//   port (bindList, as a list dropped on a chip), put a list on the canvas or
//   take a placed one off, and a set's port opens THE panel a chip opens
//   (SetPanel: the list, the RuleEditor). The model node keeps the model
//   shelf's slot: the model chips on in the Make box, by name, read-only
//   (each row runs on each of them); with none on, one read-only line —
//   okuro's pick for this Module from GET /api/model-shelf/pick with no
//   words (the ladder alone — the engine a run of these sets pins; nothing
//   guessed, nothing remembered). A list that was DELETED (owner 2026-10-19
//   "B: Prompts never block") says so on its node. THE CANVAS'S DOCK (the one
//   Dock, component.dock; owner K2B): home = Zoom (no corner controls); a
//   picked node (useGraphDock, as /flow and Studio) sends the bar to it with
//   its functions — the nodes carry no buttons: an AI list not checked yet:
//   Looks right; a deleted list: pick another list (the drawer, bound to that
//   set) · remove the set, one pair per set reading it — both handed to the
//   Make box; the run's Made node: Open in Made. Narrow
//   screens: pan and zoom only, editing in the words. The canvas runs
//   nothing; it never chains Modules. Nothing here names a Module, a model or
//   a list.
// index: SetCanvasProps | SetCanvasHandle | SetCanvas | NodeBody | SetCanvasDock
// AGENT_HEADER_END -->
import "@xyflow/react/dist/style.css";
import "@/components/graph/graph.css";
import {
  forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState,
  type Ref,
} from "react";
import {
  ReactFlowProvider, applyNodeChanges,
  type Connection, type EdgeTypes, type Node, type NodeChange, type NodeProps,
} from "@xyflow/react";
import { useQuery } from "@tanstack/react-query";
import { FlowCanvas, useCanvasZoom } from "@/components/graph/canvas";
import { useGraphDock } from "@/components/graph/editor";
import { Dock, dockZoomItem, type DockItem } from "@/components/ui/dock";
import { usePaneKeyboardArmed } from "@/lib/pane-active";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { CheckCheck, FolderOpen, ListRestart, Unlink } from "lucide-react";
import { BridgeContext, FlowNode, LabeledEdge, NOOP_BRIDGE, NodeViewContext } from "@/components/graph/nodes";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { ApiError } from "@/lib/api";
import { modelShelfApi, type PromptListRecord, type PromptModel } from "@/lib/make-api";
import { LIST_DELETED, moreRows } from "@/lib/make-words";
import { appendSet, bindList } from "@/lib/prompt-sets";
import { graphToPrompt, promptToGraph, type XY } from "@/lib/prompt-sets-graph";
import { AskedGot } from "./ai-list-card";
import { useLooksRight } from "./lists-query";
import { SetPanel, fieldLists, type SetsState } from "./prompt-field";
import {
  MADE_NODE, READ_ONLY_TEXT, canvasLists, graphOfFlow, listInfo, moveNodes, originWords, placeAt,
  placeList, removeList, setNodeView, settle, toFlow, unplug, wireOf, type CanvasNodeData,
} from "./set-node-view";

export interface SetCanvasProps {
  /** the Make box's Prompt and its draft lists — the same state the field edits */
  sets: SetsState;
  onSets: (s: SetsState) => void;
  library: PromptListRecord[];
  /** the chosen Module: its id and the name the Module list gives it; null while Auto has no guess */
  module: { id: string; name: string } | null;
  /** the quality a run of it uses */
  quality: string | null;
  /** the server's exact count, in the result's noun ("30 pictures") */
  count: string | null;
  /** a run said yes to from this box */
  runId: string | null;
  onOpenMade: (runId: string) => void;
  /** a narrow screen: pan and zoom only — editing happens in the words */
  readOnly: boolean;
  /** back to the words (one tap) */
  onWords: () => void;
  /** model chips on in the Make box, by name (none = okuro picks) */
  models?: string[];
  /** ids of lists that were deleted */
  gone?: ReadonlySet<string>;
  /** "pick another list" for a set whose list was deleted */
  onPickList?: (setId: string) => void;
  /** "remove the set": back to plain words */
  onRemoveSet?: (setId: string) => void;
}

export interface SetCanvasHandle {
  /** "Use" on a list card: the list goes on the canvas, wired to nothing yet */
  place: (listId: string) => void;
}

const lr = (p: NodeProps) => <FlowNode {...p} mode="lr" />;
const NODE_TYPES = { list: lr, "ai-list": lr, prompt: lr, model: lr, made: lr };
// LabeledEdge is the shared edge (/flow's): source -> target colour from each
// node's paint. Its file is untyped (@ts-nocheck, tracked debt), so it is typed here.
const EDGE_TYPES = { set: LabeledEdge } as unknown as EdgeTypes;


/** The canvas node's body, per kind. A list shows a few items, never all. */
export function NodeBody({ data: d }: { data: CanvasNodeData }) {
  if (d.kind === "list" || d.kind === "ai-list") return <ListBody d={d} />;
  if (d.kind === "prompt") {
    return (
      <p className="text-sm leading-snug text-fg">
        {(d.words ?? []).map((w, i) => (w.slot
          ? <span key={i} className="font-medium" style={{ color: `var(--${w.slot})` }}>[{w.text}]</span>
          : <span key={i}>{w.text}</span>))}
      </p>
    );
  }
  if (d.kind === "model") {
    // a fixed width: the count and the pick line arrive after the canvas fits
    // its view, and a node that grew then would hang off the edge
    return (
      <div className="w-60 space-y-1">
        <p>{[d.quality, d.count].filter(Boolean).join(" · ")}</p>
        {/* THE MODEL SHELF'S SLOT. The model chips on in the Make box, read
            only; with none on, okuro's pick for this Module (POST
            /api/model-shelf/pick). The kind chip and the favourite are M4's
            and join this slot. */}
        <div data-slot="model-shelf" aria-label="Which model">
          {d.models?.length ? (
            <ul aria-label="Your models" className="space-y-0.5">
              {d.models.map((m) => <li key={m} className="truncate text-fg">{m}</li>)}
            </ul>
          ) : (
            d.pick && <p className={d.pick.muted ? "text-fg-subtle" : "text-fg"}>{d.pick.text}</p>
          )}
        </div>
      </div>
    );
  }
  if (d.kind === "made" && d.runId) return <MadeBody />;
  return null;
}

function ListBody({ d }: { d: CanvasNodeData }) {
  const check = useLooksRight();
  const ai = d.kind === "ai-list";
  const size = d.size ?? 0;
  if (d.lost) return <LostBody lost={d.lost} />;
  return (
    <div className="space-y-1">
      {ai && d.request && <p className="text-fg">“{d.request}”</p>}
      {ai && <AskedGot asked={d.asked ?? null} got={d.got ?? null} />}
      <p>{size} {size === 1 ? "item" : "items"} · {originWords(d.origin)}</p>
      {(d.preview ?? []).length > 0 && (
        <ul className="space-y-0.5" aria-label={`First items of ${d.title}`}>
          {(d.preview ?? []).map((it, i) => <li key={i} className="truncate text-fg">{it}</li>)}
        </ul>
      )}
      {(d.more ?? 0) > 0 && <p>{moreRows(d.more ?? 0)}</p>}
      {ai && !d.checked && (
        <>
          <p className="text-warning">Nothing runs with it until you say it looks right.</p>
          {check.error && <p className="text-error">{check.error.message}</p>}
        </>
      )}
    </div>
  );
}

/** A list that was deleted: said plainly, per set reading it (named, when more than one does);
 *  the two ways out are the Dock's at the node. */
function LostBody({ lost }: { lost: { id: string; name: string }[] }) {
  return (
    <div className="max-w-60 space-y-1">
      {lost.map((s) => (
        <p key={s.id} className="text-warning">{lost.length > 1 ? `${s.name}: ` : ""}{LIST_DELETED}</p>
      ))}
    </div>
  );
}

/** The run's Made group (Open in Made is the Dock's at the node). */
function MadeBody() {
  return <p>The results of this run</p>;
}

/** THE CANVAS'S DOCK: home = Zoom; a picked node = its functions (none: the bar stays home). */
function SetCanvasDock({ containerRef, nodes, readOnly, onDeselect, onOpenMade, onPickList, onRemoveSet }: {
  containerRef: React.RefObject<HTMLDivElement | null>;
  nodes: readonly Node<CanvasNodeData>[];
  readOnly: boolean;
  onDeselect: () => void;
  onOpenMade: (runId: string) => void;
  onPickList?: (setId: string) => void;
  onRemoveSet?: (setId: string) => void;
}) {
  const zoom = useCanvasZoom();
  const armed = usePaneKeyboardArmed();
  const check = useLooksRight();
  const { ref: coDock } = useCopresenceTarget("ui:produce.canvas-dock", "Canvas tools");
  const { ref: coZoom } = useCopresenceTarget("ui:produce.canvas-zoom", "Zoom");
  const { ref: coActions } = useCopresenceTarget("ui:produce.canvas-node-actions", "A node's functions");
  const picked = nodes.filter((n) => n.selected).map((n) => n.id);
  const target = useGraphDock(containerRef, { nodes: picked.length === 1 ? picked : [] }, { onClear: onDeselect, armed });
  const node = target?.kind === "node" ? nodes.find((n) => n.id === target.id) : undefined;
  const d = node?.data;
  const member = "ui:produce.canvas-node-actions";
  const items: DockItem[] = !d || readOnly ? [] : [
    ...((d.kind === "ai-list" && !d.checked && d.listId && !d.lost) ? [{ id: "el:looks-right", icon: CheckCheck, member,
      primary: true, disabled: check.isPending, label: `${d.title} looks right — it can run`,
      onSelect: () => check.mutate(d.listId!) }] : []),
    ...(d.lost ?? []).flatMap((set) => [
      ...(onPickList ? [{ id: `el:pick-list:${set.id}`, icon: ListRestart, member,
        label: `Pick another list for ${set.name}`, onSelect: () => { onDeselect(); onPickList(set.id); } }] : []),
      ...(onRemoveSet ? [{ id: `el:remove-set:${set.id}`, icon: Unlink, member,
        label: `Remove the set ${set.name} — back to plain words`, onSelect: () => { onDeselect(); onRemoveSet(set.id); } }] : []),
    ]),
    ...(d.kind === "made" && d.runId ? [{ id: "el:open-in-made", icon: FolderOpen, member, primary: true,
      label: "Open in Made — this run's group", onSelect: () => onOpenMade(d.runId!) }] : []),
  ];
  const at = !!(target && items.length);
  const dockRoot = useCallback((el: HTMLElement | null) => {
    const a = coDock(el);
    const b = at ? coActions(el) : undefined;
    return () => { if (typeof a === "function") a(); if (typeof b === "function") b(); };
  }, [coDock, coActions, at]);
  return (
    <Dock id="prompt-canvas" label="Canvas tools" containerRef={containerRef} rootRef={dockRoot} canvasOverlay
      groups={[{ id: "view", items: [dockZoomItem({ ...zoom, memberRef: coZoom })] }]}
      selection={target && items.length ? { key: target.key, element: target.element, items, onClear: onDeselect } : null} />
  );
}

/** The pick line's words when the server could not pick (409: the Module cannot run now). */
function pickRefusal(e: unknown): string {
  if (e instanceof ApiError) {
    const d = (e.details as { detail?: { message?: string | null } } | undefined)?.detail;
    if (d && typeof d === "object" && d.message) return d.message;
  }
  return "okuro has no model to pick for this now";
}

/** A canvas node as the person holds it now: its measured size, selection
 *  and — while dragging — its position, over what the Prompt draws. */
function withLocal(next: Node<CanvasNodeData>[], local: readonly Node[]): Node<CanvasNodeData>[] {
  const by = new Map(local.map((n) => [n.id, n]));
  return next.map((n) => {
    const c = by.get(n.id);
    if (!c) return n;
    return {
      ...n,
      position: c.dragging ? c.position : n.position,
      ...(c.measured ? { measured: c.measured } : {}),
      ...(c.width != null ? { width: c.width } : {}),
      ...(c.height != null ? { height: c.height } : {}),
      selected: c.selected,
      dragging: c.dragging,
    };
  });
}

function CanvasInner({ props, handle }: { props: SetCanvasProps; handle: Ref<SetCanvasHandle> }) {
  const { sets, onSets, library, module, quality, count, runId, onOpenMade, readOnly, onWords, gone } = props;
  const models = useMemo(() => props.models ?? [], [props.models]);
  const [openPort, setOpenPort] = useState<string | null>(null);
  const [local, setLocal] = useState<Node[]>([]);
  const wrap = useRef<HTMLDivElement | null>(null);
  const panel = useRef<HTMLDivElement | null>(null);

  const lists = useMemo(() => canvasLists(library, sets.drafts), [library, sets.drafts]);
  const info = useMemo(() => listInfo(lists), [lists]);
  // what a run would send: the box's Prompt with the chosen Module and quality
  const prompt: PromptModel = useMemo(
    () => ({ ...sets.prompt, module: module?.id ?? null, quality: module ? quality : null }),
    [sets.prompt, module, quality],
  );
  const graph = useMemo(() => promptToGraph(prompt, info), [prompt, info]);

  // okuro's pick for this Module: the ladder with no words and no kind — what
  // a run of these sets pins (read-only: nothing is guessed or remembered)
  const pickQ = useQuery({
    queryKey: ["model-shelf", "pick", module?.id ?? "", quality ?? ""],
    queryFn: () => modelShelfApi.pick({ ability: module!.id, words: "", ...(quality ? { quality } : {}) }),
    // chips on: the node lists them, okuro is not asked to pick
    enabled: !!module && !models.length,
    retry: false,
    staleTime: 30_000,
  });
  const pick = useMemo(() => {
    if (!module) return null;
    if (pickQ.data) return { text: pickQ.data.pick.says, muted: false };
    if (pickQ.isError) return { text: pickRefusal(pickQ.error), muted: true };
    return { text: "asking which model…", muted: true };
  }, [module, pickQ.data, pickQ.isError, pickQ.error]);

  const shownPort = readOnly ? null : openPort;
  const flow = useMemo(
    () => toFlow(graph, prompt, { lists, moduleName: module?.name ?? null, count, pick, models, runId, openPort: shownPort, readOnly, gone }),
    [graph, prompt, lists, module, count, pick, models, runId, shownPort, readOnly, gone],
  );
  const nodes = useMemo(() => withLocal(flow.nodes, local), [flow.nodes, local]);

  /** A canvas edit lands on the box's Prompt: its own name, Module and
   *  quality kept (the Make box chooses those), drafts no set reads dropped. */
  function commit(next: PromptModel) {
    onSets(settle({ ...next, name: sets.prompt.name, module: sets.prompt.module, quality: sets.prompt.quality },
      sets.drafts));
  }

  // "Use" on a list card: a NEW set reading the list, at the end of the
  // words, its list on the canvas (placed once, where placeAt puts it) and
  // wired to the new set's port — never a change to a set that is there
  // (owner 2026-11-04: "only two lists per prompt"; a placed, unwired list
  // added no set at all). Pointing an existing set at a list = a wire onto
  // its port, or "Choose another list" in its panel.
  useImperativeHandle(handle, () => ({
    place: (listId) => {
      if (readOnly) return;
      const placed = graphToPrompt(placeList(graph, listId, info[listId] ?? null, placeAt(nodes)));
      commit(appendSet(placed, { name: lists[listId]?.name ?? "list", list: listId }));
    },
  }));

  // a port opened: the panel takes the focus (it sits under the canvas), on
  // the rule's first field — not on Done, where an Enter would close it again
  useEffect(() => {
    if (!shownPort) return;
    const el = panel.current;
    (el?.querySelector<HTMLElement>('[role="group"] input') ?? el?.querySelector<HTMLElement>("input, select, textarea"))
      ?.focus();
  }, [shownPort]);

  const focusPort = (id: string) => requestAnimationFrame(() => {
    const el = [...(wrap.current?.querySelectorAll<HTMLElement>("[data-port]") ?? [])].find((b) => b.dataset.port === id);
    el?.focus();
  });

  const bridge = useMemo(() => ({
    ...NOOP_BRIDGE,
    PORT_OPEN: (_node: string, port: string) => setOpenPort((o) => (o === port ? null : port)),
  }), []);
  const view = useMemo(() => setNodeView({ readOnly, body: (d) => <NodeBody data={d} /> }), [readOnly]);
  const { onPickList, onRemoveSet } = props;
  const canvasRef = useRef<HTMLDivElement | null>(null);
  const deselect = () => setLocal((cur) => withLocal(flow.nodes, cur).map((n) => (n.selected ? { ...n, selected: false } : n)));

  return (
    <section className="space-y-2" aria-label="Canvas">
      {readOnly ? (
        <div className="flex flex-wrap items-center gap-2">
          <p className="text-sm text-fg-muted">{READ_ONLY_TEXT}</p>
          <Button variant="outline" size="xs" onClick={onWords}>Edit in the words</Button>
        </div>
      ) : (
        <div className="space-y-1">
          <p className="text-xs text-fg-subtle">
            A set’s port opens its rule · wire a list onto a port and the set reads that list.
          </p>
          {/* prompt research (owner 2026-11-04): per Prompt, on unless turned off */}
          <label className="flex flex-wrap items-center gap-2 text-xs text-fg">
            <Switch size="sm" checked={sets.prompt.research !== false}
              onCheckedChange={(on) => onSets({ ...sets, prompt: { ...sets.prompt, research: on } })} />
            Research terms first
            <span className="text-fg-muted">— look up what the list values mean before the prompts are written</span>
          </label>
        </div>
      )}
      <div ref={wrap} className="relative h-80 overflow-hidden rounded-md border border-border-subtle md:h-112"
        data-read-only={readOnly ? "true" : undefined}>
        <div className="fd-root">
          <div className="fd-wrap">
            <div ref={canvasRef} className="fd-canvas">
                <NodeViewContext.Provider value={view}>
                  <BridgeContext.Provider value={bridge}>
                    <FlowCanvas
                      nodes={nodes}
                      edges={flow.edges}
                      nodeTypes={NODE_TYPES}
                      edgeTypes={EDGE_TYPES}
                      accent="var(--color-accent)"
                      editable={!readOnly}
                      interactive
                      onNodesChange={(changes: NodeChange[]) =>
                        setLocal((cur) => applyNodeChanges(changes, withLocal(flow.nodes, cur)))}
                      // every wire is the Prompt's: none is changed on its own
                      onEdgesChange={() => {}}
                      onConnect={(c: Connection) => {
                        const w = wireOf(graph, c);
                        if (!w) return;
                        // the list this set read until now stays where it is drawn
                        const kept = graphToPrompt(unplug(graph, nodes, w.set));
                        commit(bindList(kept, w.set, w.list, lists[w.list]?.items ?? []));
                      }}
                      onNodesDelete={(gone: Node[]) => {
                        let g = graph;
                        for (const n of gone) g = removeList(g, n.id);
                        if (g !== graph) commit(graphToPrompt(g));
                      }}
                      onNodeDragStop={(_e, node) => {
                        const to: Record<string, XY> = {};
                        for (const n of nodes) if (n.dragging) to[n.id] = n.position;
                        to[node.id] = node.position;
                        delete to[MADE_NODE];
                        if (Object.keys(to).length) commit(graphToPrompt(moveNodes(graphOfFlow(graph, nodes), to)));
                      }}
                      onNodeClick={() => {}}
                      onPaneClick={() => {}}
                      onEdgeDoubleClick={() => {}}
                      onNodeDoubleClick={() => {}}
                    />
                  </BridgeContext.Provider>
                </NodeViewContext.Provider>
                <SetCanvasDock containerRef={canvasRef} nodes={nodes} readOnly={readOnly} onDeselect={deselect}
                  onOpenMade={onOpenMade} onPickList={onPickList} onRemoveSet={onRemoveSet} />
            </div>
          </div>
        </div>
      </div>
      {shownPort && sets.prompt.sets.some((s) => s.id === shownPort) && (
        <div ref={panel}>
          <SetPanel
            key={shownPort}
            sets={sets}
            setId={shownPort}
            lists={fieldLists(library, sets.drafts)}
            gone={gone}
            onPrompt={(p) => onSets({ ...sets, prompt: p })}
            onSets={onSets}
            onClose={(byKey) => {
              const id = shownPort;
              setOpenPort(null);
              if (byKey) focusPort(id);
            }}
          />
        </div>
      )}
    </section>
  );
}

/** The canvas of the Make box's Prompt. Its own React Flow store, so it
 *  never shares one with another canvas on the page. */
export const SetCanvas = forwardRef<SetCanvasHandle, SetCanvasProps>(function SetCanvas(props, ref) {
  return (
    <ReactFlowProvider>
      <CanvasInner props={props} handle={ref} />
    </ReactFlowProvider>
  );
});
