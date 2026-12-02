// <!-- AGENT_HEADER
// role: code
// purpose: /work/gantt — portfolio gantt. Reads epics from a flow_designer flow
//   (cheap persistence, decision B3a) and renders them as a time-projection over
//   the shared FlowCanvas. Double-click drills: pending -> intake (stub), running/
//   done -> the orchestrator run at /work/{task_id}.
// AGENT_HEADER_END -->
import { paintOf } from "@/lib/palette";
import {
  ReactFlowProvider,
  addEdge,
  applyNodeChanges,
  useEdgesState,
  useNodesState,
  type Connection,
  type Edge,
  type EdgeChange,
  type Node,
  type NodeChange,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import React from "react";
import { useNavigate, useSearchParams } from "react-router";

import { FlowCanvas, useCanvasZoom, useInsetView } from "@/components/graph/canvas";
import { Dock, dockZoomItem, type DockGroup } from "@/components/ui/dock";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { CalendarRange, Plus, Workflow } from "lucide-react";
import { GanttBar, type EpicStatus } from "@/components/task/gantt/gantt-node";
import { TimeRuler } from "@/components/task/gantt/time-axis";
import { isGanttEdit, useGanttAutosave } from "@/components/task/gantt/use-gantt-autosave";
import {
  type GanttZoom,
  BAR_GUTTER,
  BAR_HEIGHT,
  DEP_GAP_DAYS,
  addDays,
  dateToX,
  durationToWidth,
  laneToY,
  startOfDay,
  widthToDuration,
  xToDate,
} from "@/components/graph/canvas";
import { useIsMobile } from "@/hooks/use-is-mobile";
import { cn } from "@/lib/utils";
import "@/components/graph/graph.css";
import { flowDesignerApi, ganttApi, taskApi, transcribeAudio, type FlowDesignerSummary, type SuggestedEpic } from "@/lib/api";
import { startTask, taskLabel } from "@/lib/task-start";
import type { TaskState } from "@/types/api";
import { FrameOverlay } from "@/shell/components/PageTitle";

const ZOOMS: GanttZoom[] = ["day", "week", "month", "quarter", "year"];
const nodeTypes = { ganttBar: GanttBar };
/** none of its own — one object, not a new `{}` per render (React Flow re-reads a new map) */
const edgeTypes = {};

/**
 * ONE SHAPE, NOT THIRTY HOLES. Every `any` this page used to carry described
 * the same thing from a different angle — a gantt bar — so the geometry, the
 * persistence, the constraint solver and both drawers now speak `EpicNode`.
 *
 * `EpicData` is a superset of `GanttBarData` in gantt-node.tsx on purpose:
 * that one is what the NODE renders (title/color/status/fill), this one adds
 * the fields only the PAGE reads — the layout hints a stored epic may carry,
 * the orchestrator task id behind a running bar, and captured intake context.
 * The bar never sees them, so they do not belong in its props.
 */
type EpicData = {
  title?: string;
  /** architecture flows name their nodes `label`; gantts use `title` */
  label?: string;
  color?: string;
  status?: EpicStatus;
  fillPct?: number; // 0..100, live progress
  orchestrator_task_id?: string | null;
  // layout hints an epic may carry; absent -> derived from dependency depth
  durationDays?: number;
  lane?: number;
  start?: string;
  context_notes?: { text: string; source: string }[];
};

/** A bar on the canvas: gantt geometry + the epic payload. */
type EpicNode = Node<EpicData>;

/** An epic before it has geometry — what the LLM suggests, what the store returns. */
type EpicSeed = { id: string; data?: EpicData };

/** The only part of an edge this page reads: who depends on whom. */
type DepEdge = { source: string; target: string };

/**
 * What the results drawer consumes: a real run state, or the degraded
 * placeholder its fetch substitutes when the run is unreachable — which is
 * why `status` widens to string and `progress_percent` is optional.
 */
type ResultView = Pick<TaskState, "artifacts" | "recent_logs"> & {
  status: string;
  progress_percent?: number;
};

// orchestrator TaskStatus -> gantt bar status (pending|running|verified|failed)
const TASK_STATUS_TO_GANTT: Record<string, EpicStatus> = {
  pending: "pending",
  planning: "running",
  active: "running",
  blocked: "running",
  deliberating: "running",
  awaiting_decision: "running",
  waiting_user: "running",
  // A job step's job runs (or waits for the GPU): the task is in flight.
  waiting_job: "running",
  done: "verified",
  failed: "failed",
  halted: "failed",
};

// Longest-path depth (topological level) per node — the fallback "time column".
// Roots (no incoming edge) = 0; each node = max(predecessor depth) + 1.
function computeDepth(nodes: EpicSeed[], edges: DepEdge[]): Map<string, number> {
  const indeg = new Map<string, number>(nodes.map((n) => [n.id, 0]));
  const adj = new Map<string, string[]>(nodes.map((n) => [n.id, []]));
  for (const e of edges) {
    if (adj.has(e.source) && indeg.has(e.target)) {
      adj.get(e.source)!.push(e.target);
      indeg.set(e.target, indeg.get(e.target)! + 1);
    }
  }
  const depth = new Map<string, number>(nodes.map((n) => [n.id, 0]));
  const left = new Map(indeg);
  const q = nodes.filter((n) => indeg.get(n.id) === 0).map((n) => n.id);
  while (q.length) {
    const id = q.shift()!;
    for (const t of adj.get(id) ?? []) {
      depth.set(t, Math.max(depth.get(t)!, depth.get(id)! + 1));
      left.set(t, left.get(t)! - 1);
      if (left.get(t) === 0) q.push(t);
    }
  }
  return depth;
}

// Map an epic flow's stored nodes -> gantt bar nodes on the time axis. Real epics
// carry start/durationDays/lane; until the decompose agent fills those, fall back
// to a layered layout: x = dependency depth (time column), lane = packed row
// within that column. Reads as a proper left-to-right gantt, not a scatter.
function toGanttNodes(raw: EpicSeed[], edges: DepEdge[], origin: Date, zoom: GanttZoom): EpicNode[] {
  const depth = computeDepth(raw, edges);
  const laneAt = new Map<number, number>(); // depth -> next free lane
  return raw.map((n) => {
    const d = n.data || {};
    const durationDays = typeof d.durationDays === "number" ? d.durationDays : 5;
    const lvl = depth.get(n.id) ?? 0;
    const lane = typeof d.lane === "number" ? d.lane : (laneAt.set(lvl, (laneAt.get(lvl) ?? -1) + 1), laneAt.get(lvl)!);
    const start = d.start ? startOfDay(new Date(d.start)) : addDays(origin, lvl * (durationDays + DEP_GAP_DAYS));
    // inset the bar inside its time slot so handles/curves don't hug the boundary
    const x = dateToX(start, origin, zoom) + BAR_GUTTER;
    const width = Math.max(14, durationToWidth(durationDays, zoom) - 2 * BAR_GUTTER);
    return {
      id: n.id,
      type: "ganttBar",
      position: { x, y: laneToY(lane) },
      // node.width (NOT style.width) — style.width pins the CSS width and makes
      // the node un-resizable; node.width is what NodeResizer updates.
      width,
      height: BAR_HEIGHT,
      data: {
        title: d.title ?? d.label ?? n.id,
        // A palette slot (or legacy hex → nearest category), painted as the engine var.
        color: paintOf(d.color),
        status: d.status ?? "pending",
        fillPct: d.fillPct ?? 0,
        orchestrator_task_id: d.orchestrator_task_id ?? null,
      },
    };
  });
}

// LLM-suggested epics -> gantt nodes + finish-to-start edges (depth-laid-out).
function epicsToGraph(epics: SuggestedEpic[], origin: Date, zoom: GanttZoom) {
  const rawNodes: EpicSeed[] = epics.map((e) => ({
    id: e.id,
    data: { title: e.title, durationDays: e.durationDays, status: "pending", fillPct: 0 },
  }));
  const edges: Edge[] = epics.flatMap((e) => (e.depends_on || []).map((dep) => ({ id: `${dep}->${e.id}`, source: dep, target: e.id })));
  return { nodes: toGanttNodes(rawNodes, edges, origin, zoom), edges };
}

// live width: NodeResizer writes the new size to measured/width, NOT style.width
// (style.width is only the initial value), so prefer measured/width for resize.
// style.width is a CSS width, so it is only a usable number when it IS a number.
const widthOf = (n: EpicNode) =>
  n.measured?.width ?? n.width ?? (typeof n.style?.width === "number" ? n.style.width : undefined) ?? 160;

// flatten captured Float32 PCM -> mono 16-bit WAV (Groq Whisper accepts WAV).
function encodeWav(chunks: Float32Array[], sampleRate: number): ArrayBuffer {
  let len = 0;
  for (const c of chunks) len += c.length;
  const pcm = new Int16Array(len);
  let o = 0;
  for (const c of chunks)
    for (let i = 0; i < c.length; i++) {
      const s = Math.max(-1, Math.min(1, c[i] ?? 0));
      pcm[o++] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
  const buf = new ArrayBuffer(44 + pcm.length * 2);
  const dv = new DataView(buf);
  const ws = (off: number, str: string) => {
    for (let i = 0; i < str.length; i++) dv.setUint8(off + i, str.charCodeAt(i));
  };
  ws(0, "RIFF");
  dv.setUint32(4, 36 + pcm.length * 2, true);
  ws(8, "WAVE");
  ws(12, "fmt ");
  dv.setUint32(16, 16, true);
  dv.setUint16(20, 1, true); // PCM
  dv.setUint16(22, 1, true); // mono
  dv.setUint32(24, sampleRate, true);
  dv.setUint32(28, sampleRate * 2, true);
  dv.setUint16(32, 2, true);
  dv.setUint16(34, 16, true);
  ws(36, "data");
  dv.setUint32(40, pcm.length * 2, true);
  new Int16Array(buf, 44).set(pcm);
  return buf;
}

const slugify = (s: string) =>
  s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "untitled";

// serialize gantt bars to a flow_designer graph (cheap persistence) — keep the
// gantt geometry + epic data so reload restores positions, status and task ids.
const serializeNodes = (nodes: EpicNode[]) =>
  nodes.map((n) => ({ id: n.id, type: "ganttBar", position: n.position, width: widthOf(n), height: n.height ?? BAR_HEIGHT, data: n.data }));

// Finish-to-start CONSTRAINT (the house model): for every edge A -> B (B relies
// on A), keep A.end <= B.start. The user-manipulated bar(s) are anchors and stay
// put; the OTHER side yields, only on violation, propagating outward:
//   • downstream — a dependent can't start before its predecessor ends
//     (concrete takes longer  -> paint waits, moves right)
//   • upstream   — a predecessor must finish by its dependent's start
//     (painter starts earlier -> concrete starts earlier, moves left)
// Monotonic per direction (push right / pull left) so it converges.
function enforceConstraints(nodes: EpicNode[], edges: DepEdge[], anchorIds: string[]): EpicNode[] {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const succ = new Map<string, string[]>();
  const pred = new Map<string, string[]>();
  for (const e of edges) {
    (succ.get(e.source) ?? succ.set(e.source, []).get(e.source)!).push(e.target);
    (pred.get(e.target) ?? pred.set(e.target, []).get(e.target)!).push(e.source);
  }
  let mutated = false;
  const queue = [...anchorIds];
  const maxIter = (nodes.length + 1) * (edges.length + 1) + 8;
  let it = 0;
  while (queue.length && it++ < maxIter) {
    const id = queue.shift()!;
    const a = byId.get(id);
    if (!a) continue;
    const aStart = a.position.x;
    const aEnd = a.position.x + widthOf(a);
    for (const tid of succ.get(id) ?? []) {
      const t = byId.get(tid);
      if (t && t.position.x < aEnd) {
        byId.set(tid, { ...t, position: { ...t.position, x: aEnd } });
        mutated = true;
        queue.push(tid);
      }
    }
    for (const pid of pred.get(id) ?? []) {
      const p = byId.get(pid);
      if (p && p.position.x + widthOf(p) > aStart) {
        byId.set(pid, { ...p, position: { ...p.position, x: aStart - widthOf(p) } });
        mutated = true;
        queue.push(pid);
      }
    }
  }
  // every id in `nodes` seeded `byId`, so the fallback is unreachable — it is
  // there so the return type stays EpicNode[] rather than (EpicNode|undefined)[].
  return mutated ? nodes.map((n) => byId.get(n.id) ?? n) : nodes;
}

function Gantt() {
  const [params, setParams] = useSearchParams();

  /**
   * THE GANTT USED TO EVICT ITSELF FROM ITS OWN ADDRESS, and there were FOUR
   * writers doing it rather than the one p2 recorded.
   *
   * `setParams({ … })` with an OBJECT LITERAL replaces the whole query string.
   * `?view=gantt` was not in that object, so it was deleted; `viewIndexFrom`
   * then returned 0 and the mount fell through to the run list. Measured on
   * :3071, sampling every 60 ms:
   *
   *   t= 77 ms  /work/tasks?view=gantt                      the gantt
   *   t=143 ms  /work/tasks?flow=…&zoom=week                the gantt, mid-render
   *   t=212 ms  same url                                    THE RUN LIST
   *
   * The four sites and when each fires:
   *   :247  on mount, as soon as the flow list arrives   <- the eviction
   *   :531  after POST /api/gantt/suggest persists       <- you generate a
   *                                                        gantt and are
   *                                                        thrown to the list
   *   :549  you pick a different flow
   *   :560  you change the zoom
   *
   * Fixing only the first makes the address reachable and then evicts on the
   * first interaction — a bug that presents as a fix. So all four go through
   * ONE merging writer, and `setParams` is not called directly anywhere else
   * in this file. The query belongs to the shell; this page owns two keys of
   * it.
   */
  const setGanttParams = React.useCallback(
    (next: { flow?: string; zoom?: string }) => {
      setParams(
        (prev) => {
          const merged = new URLSearchParams(prev);
          for (const [k, v] of Object.entries(next)) {
            if (v) merged.set(k, v);
            else merged.delete(k);
          }
          return merged;
        },
        { replace: true },
      );
    },
    [setParams],
  );
  const navigate = useNavigate();
  const flowId = params.get("flow");
  const zoom = (params.get("zoom") as GanttZoom) || "week";

  // every camera move of the gantt frames the part of the canvas its chrome leaves free (N8's class)
  const insetView = useInsetView();
  const [flows, setFlows] = React.useState<FlowDesignerSummary[]>([]);
  const [nodes, setNodes] = useNodesState<EpicNode>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([]);
  const [origin] = React.useState(() => startOfDay(new Date()));
  // shared hover link between the gantt bars (top) and the task list (bottom)
  const [hoverId, setHoverId] = React.useState<string | null>(null);
  // describe -> LLM-suggested gantt (P1)
  const [desc, setDesc] = React.useState("");
  const [suggesting, setSuggesting] = React.useState(false);
  const [suggestMsg, setSuggestMsg] = React.useState("");
  // intake drawer (P2): per-epic context capture (text + RAG pre-fill + dictation)
  const [intakeNode, setIntakeNode] = React.useState<EpicNode | null>(null);
  const [intakeText, setIntakeText] = React.useState("");
  const [intakeCtx, setIntakeCtx] = React.useState("");
  const [recording, setRecording] = React.useState(false);
  const captureRef = React.useRef<null | { stop: () => void }>(null);
  // results drawer (P4): a bar with a task shows its run status + artifacts inline
  const [resultNode, setResultNode] = React.useState<EpicNode | null>(null);
  const [resultState, setResultState] = React.useState<ResultView | null>(null);
  const [artifactText, setArtifactText] = React.useState<{ name: string; text: string } | null>(null);

  // THE FLOW LIST AND THE DEFAULTING WERE ONE EFFECT DOING TWO JOBS, and only
  // one of them is mount-only — which is why the deps could not be honest.
  // Fetching the list belongs to mount; choosing a flow when the url names
  // none is a reaction to (flows, flowId), so it is its own effect with its
  // real dependencies. Splitting them removed the lie instead of silencing it.
  React.useEffect(() => {
    flowDesignerApi.list().then((r) => setFlows(r.flows));
  }, []);

  // default to the first flow when none is selected. `first.id` is checked and
  // not just `first`: setGanttParams DELETES a key whose value is falsy, so an
  // empty id would leave flowId null and re-trigger this effect forever — a
  // hazard the mount-only version did not have and this one has to answer for.
  React.useEffect(() => {
    const first = flows[0];
    if (!flowId && first?.id) setGanttParams({ flow: first.id, zoom });
  }, [flows, flowId, zoom, setGanttParams]);

  // The gantt as it is WRITTEN: serializeNodes' spelling of the bars, the edges as
  // they stand, and the marker that makes the store (and this page) treat it as a
  // gantt. Reads the refs below — it runs from the writer's timer, long after the
  // render that scheduled it, and a closed-over `nodes` would be a stale snapshot.
  const nodesRef = React.useRef(nodes);
  const edgesRef = React.useRef(edges);
  const ganttGraph = React.useCallback(
    // Edges are written as id/source/target and nothing else: ReactFlow stamps `selected` (and
    // an edge drawn here carries null handles), and a viewer's selection is not the document's.
    (ns: EpicNode[], es: Edge[]) => ({
      nodes: serializeNodes(ns),
      edges: es.map(({ id, source, target }) => ({ id, source, target })),
      settings: { gantt: true },
    }),
    [],
  );
  const { adopt: adoptGantt, markDirty } = useGanttAutosave({
    persist: (id, body) => flowDesignerApi.upsert(id, body),
    serialize: () => ganttGraph(nodesRef.current, edgesRef.current),
    isBlank: (g) => g.nodes.length === 0,
  });

  // load the selected flow's graph. Persisted gantts (gantt-* / settings.gantt)
  // already store gantt geometry -> use as-is. Architecture flows -> project onto
  // the time axis via the depth layout.
  React.useEffect(() => {
    if (!flowId) return;
    // A response for a flow the user has already left must not land: it would put
    // the old bars on the canvas under the new flow's writer.
    let live = true;
    flowDesignerApi.get(flowId).then((detail) => {
      if (!live) return;
      // THE ONE ASSERTION ON THE STORE'S BYTES. FlowDesignerGraph declares
      // nodes/edges/settings as `unknown`; this page is what wrote them
      // (serializeNodes) and the only reader, so the shape is named here and
      // every consumer below is typed instead of asserting again.
      const raw = (detail.graph?.nodes ?? []) as EpicNode[];
      const settings = detail.graph?.settings as { gantt?: boolean } | undefined;
      // strip editor handle ids — GanttBar has a single default source/target,
      // so the original "out"/"in" handle refs would leave edges unrendered.
      const e: Edge[] = ((detail.graph?.edges ?? []) as Edge[]).map((x) => ({ id: x.id, source: x.source, target: x.target }));
      const isGantt = flowId.startsWith("gantt-") || settings?.gantt;
      setEdges(e);
      setNodes(isGantt ? raw : toGanttNodes(raw, e, origin, zoom));
      // WRITABLE ONLY for gantt-* flows, so an architecture diagram shown on the time
      // axis (a projection) is never flattened into bars. The baseline is what was
      // just loaded, taken here and not 120 ms later: nothing the canvas does to
      // itself after this point can look like the document differing from the store.
      adoptGantt(
        flowId.startsWith("gantt-")
          ? { id: flowId, name: detail.name || flowId, description: detail.description || "okuro gantt" }
          : null,
        ganttGraph(raw, e),
      );
    });
    return () => {
      live = false;
    };
  }, [flowId, zoom, origin, setNodes, setEdges, adoptGantt, ganttGraph]);

  // edges via a ref so the constraint solver always reads the LATEST edges —
  // a stable handler avoids the first-interaction-after-load reading empty edges.
  //
  // The mirror is written in an EFFECT, not during render: a render-phase ref
  // write is what react-hooks/refs forbids, and it buys nothing here. Effects
  // flush before the browser can deliver a pointer event, so the handler still
  // never observes the empty first-render value that this ref exists to avoid.
  React.useEffect(() => {
    edgesRef.current = edges;
  }, [edges]);

  // live status: poll the orchestrator tasks behind running bars and flip their
  // status + fill. Keyed on the running-task SET (not all of `nodes`) so the
  // interval is only re-created when a bar starts/finishes — not every tick.
  // Same mirror, same reason it is an effect and not a render-phase write; the
  // reader here is a 5s interval, which cannot run before the effect has.
  React.useEffect(() => {
    nodesRef.current = nodes;
  }, [nodes]);
  const runningKey = React.useMemo(
    () => nodes.filter((n) => n.data?.orchestrator_task_id && n.data?.status === "running").map((n) => n.data.orchestrator_task_id).sort().join(","),
    [nodes],
  );
  React.useEffect(() => {
    if (!runningKey) return;
    let alive = true;
    const poll = async () => {
      // flatMap, not filter+map: the task id is what the fetch needs and only
      // the guard can prove it is there, so the guard is what hands it over.
      const running = nodesRef.current.flatMap((n) => {
        const taskId = n.data?.orchestrator_task_id;
        return taskId && n.data?.status === "running" ? [{ id: n.id, taskId }] : [];
      });
      const ups = await Promise.all(
        running.map(async ({ id, taskId }) => {
          try {
            const s = await taskApi.getState(taskId);
            return { id, status: TASK_STATUS_TO_GANTT[s.status] || "running", fill: s.progress_percent ?? 0 };
          } catch {
            return null;
          }
        }),
      );
      if (!alive) return;
      const moved = (n: EpicNode, u: { status: EpicStatus; fill: number }) =>
        u.status !== n.data?.status || (u.status === "verified" ? 100 : u.fill) !== n.data?.fillPct;
      // A poll that finds nothing new is not an edit; one that does is the run's outcome
      // arriving, which is stored with the epic so the next open shows it.
      const changed = nodesRef.current.some((n) => {
        const u = ups.find((x) => x && x.id === n.id);
        return !!u && moved(n, u);
      });
      setNodes((cur) =>
        cur.map((n) => {
          const u = ups.find((x) => x && x.id === n.id);
          if (!u) return n;
          const fill = u.status === "verified" ? 100 : u.fill;
          return moved(n, u) ? { ...n, data: { ...n.data, status: u.status, fillPct: fill } } : n;
        }),
      );
      if (changed) markDirty();
    };
    poll();
    const iv = window.setInterval(poll, 5000);
    return () => {
      alive = false;
      window.clearInterval(iv);
    };
  }, [runningKey, setNodes, markDirty]);

  // Apply the change, then repair finish-to-start constraints from the moved
  // bar(s): dependents pushed right / predecessors pulled left, only on overlap.
  const handleNodesChange = React.useCallback(
    (changes: NodeChange[]) => {
      setNodes((prev) => {
        // FlowCanvas types its graph callbacks with the BASE `Node`, so this is
        // where the canvas's one node type is named — once, not per call site.
        const result = applyNodeChanges(changes as NodeChange<EpicNode>[], prev);
        const anchors = [
          ...new Set(changes.flatMap((c) => (c.type === "position" || c.type === "dimensions" ? [c.id] : []))),
        ];
        return anchors.length ? enforceConstraints(result, edgesRef.current, anchors) : result;
      });
      // A move, a resize, an add or a remove is an edit. Selection and the canvas measuring
      // itself are not — and they are what a page load and every click produce.
      if (isGanttEdit(changes)) markDirty();
    },
    [setNodes, markDirty],
  );

  // Removing a dependency is an edit; selecting one is not.
  const handleEdgesChange = React.useCallback(
    (changes: EdgeChange[]) => {
      onEdgesChange(changes);
      if (changes.some((c) => c.type !== "select")) markDirty();
    },
    [onEdgesChange, markDirty],
  );
  const handleConnect = React.useCallback(
    (c: Connection) => {
      setEdges((eds) => addEdge(c, eds));
      markDirty();
    },
    [setEdges, markDirty],
  );

  // THE ACCENT WAS READ TWICE BY TWO MECHANISMS — this memo for the edges, and
  // a mount effect that put the same `--color-accent` into state for the canvas.
  // The effect was the react-hooks/set-state-in-effect finding, and deleting it
  // is the fix rather than a workaround: one reader, computed in render, so the
  // canvas no longer starts on the hard-coded white and repaints after mount.
  // The engine accent as a var — SVG strokes take it, and it follows a kit
  // switch (the old mount-time hex snapshot went stale).
  const accentHex = "var(--color-accent)";
  // Display-only edge styling: red+animated on a finish->start conflict (dependent
  // starts before predecessor ends); accent+animated for edges touching the
  // selected bar (its relations light up with marching ants).
  const styledEdges = React.useMemo(() => {
    const byId = new Map(nodes.map((n) => [n.id, n]));
    return edges.map((e) => {
      const s = byId.get(e.source);
      const t = byId.get(e.target);
      const conflict = s && t && t.position.x < s.position.x + widthOf(s);
      /* An SVG `stroke` takes a CSS variable, so the conflict red is the
         engine's `--color-error` rather than a literal. */
      if (conflict)
        return { ...e, style: { stroke: "var(--color-error)", strokeWidth: 2 }, animated: true };
      if (s?.selected || t?.selected) return { ...e, style: { stroke: accentHex, strokeWidth: 2.5 }, animated: true };
      return e;
    });
  }, [nodes, edges, accentHex]);

  // Add a new epic bar on its own lane at the origin. Connect it to others by
  // dragging from its connector dot (hover a bar). Session-local until persisted.
  const epicSeq = React.useRef(0);
  const addEpic = React.useCallback(() => {
    setNodes((cur) => {
      const lane = cur.length;
      const id = `epic-${++epicSeq.current}`;
      return [
        ...cur,
        {
          id,
          type: "ganttBar",
          position: { x: dateToX(origin, origin, zoom) + BAR_GUTTER, y: laneToY(lane) },
          width: Math.max(14, durationToWidth(5, zoom) - 2 * BAR_GUTTER),
          height: BAR_HEIGHT,
          data: { title: "New epic", status: "pending", fillPct: 0 },
        },
      ];
    });
    markDirty();
  }, [setNodes, origin, zoom, markDirty]);

  // open the intake drawer for an epic; pull RAG context for it (Tier 2)
  const openIntake = React.useCallback(
    (n: EpicNode) => {
      setIntakeNode(n);
      setIntakeText((n.data?.context_notes || []).map((c) => c.text).join("\n"));
      setIntakeCtx("");
      ganttApi
        .context({ query: n.data?.title || n.id, project: flowId || undefined })
        .then((r) => setIntakeCtx(r.context || "(no related memory)"))
        .catch(() => setIntakeCtx("(memory lookup failed)"));
    },
    [flowId],
  );

  // a bar with a task -> show its run status + artifacts inline (P4)
  // the caller has already proved the bar has a run, so it hands the id over
  // rather than making this re-derive (and re-guard) it.
  const openResults = React.useCallback((n: EpicNode, taskId: string) => {
    setResultNode(n);
    setResultState(null);
    setArtifactText(null);
    taskApi
      .getState(taskId)
      .then(setResultState)
      .catch(() => setResultState({ status: "unavailable", artifacts: [], recent_logs: [] }));
  }, []);

  const onNodeDoubleClick = React.useCallback(
    // FlowCanvas's NodeMouseHandler carries the base `Node`; every node on this
    // canvas is a ganttBar, so the narrowing happens here and nowhere else.
    (_e: React.MouseEvent | null, node: Node) => {
      const n = node as EpicNode;
      const taskId = n.data?.orchestrator_task_id;
      if (taskId) {
        openResults(n, taskId); // P4: inline run results
      } else {
        openIntake(n); // P2: capture context before it becomes a run
      }
    },
    [openIntake, openResults],
  );

  // dictation: capture mic via Web Audio (NOT MediaRecorder — WebKitGTK's is a
  // no-op without GStreamer muxers) -> encode WAV in JS -> backend Groq Whisper.
  const toggleRecord = React.useCallback(async () => {
    if (recording) {
      captureRef.current?.stop();
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      // WebKitGTK still ships the prefixed constructor and lib.dom has no type
      // for it, so the widening is on `window`, not on the constructor.
      const w = window as typeof window & { webkitAudioContext?: typeof AudioContext };
      const AC: typeof AudioContext = w.AudioContext || w.webkitAudioContext!;
      const ctx = new AC();
      const source = ctx.createMediaStreamSource(stream);
      const processor = ctx.createScriptProcessor(4096, 1, 1);
      const chunks: Float32Array[] = [];
      processor.onaudioprocess = (e) => chunks.push(new Float32Array(e.inputBuffer.getChannelData(0)));
      source.connect(processor);
      processor.connect(ctx.destination); // keeps the graph running (output stays silent)
      ctx.resume?.().catch(() => {}); // autoplay-policy safety (we're inside a click)

      captureRef.current = {
        stop: () => {
          captureRef.current = null;
          setRecording(false);
          try {
            processor.disconnect();
            source.disconnect();
          } catch {
            /* ignore */
          }
          stream.getTracks().forEach((t) => t.stop());
          const wav = encodeWav(chunks, ctx.sampleRate);
          ctx.close().catch(() => {});
          if (wav.byteLength <= 44) {
            window.alert("No audio captured — speak for a moment before stopping, and check the mic input.");
            return;
          }
          transcribeAudio(new Blob([wav], { type: "audio/wav" }))
            .then((text) => text && setIntakeText((t) => (t ? t + " " : "") + text))
            .catch((e) => window.alert("Dictation failed: " + (e as Error).message));
        },
      };
      setRecording(true);
    } catch (e) {
      window.alert("Mic unavailable: " + (e as Error).message);
    }
  }, [recording]);

  const saveIntake = React.useCallback(() => {
    if (!intakeNode) return;
    const text = intakeText.trim();
    setNodes((cur) => cur.map((n) => (n.id === intakeNode.id ? { ...n, data: { ...n.data, context_notes: text ? [{ text, source: "text" }] : [] } } : n)));
    markDirty();
    setIntakeNode(null);
  }, [intakeNode, intakeText, setNodes, markDirty]);

  // P3: turn the epic + its 3-tier context into a real orchestrator task.
  const [running, setRunning] = React.useState(false);
  const runEpic = React.useCallback(async () => {
    if (!intakeNode || running) return;
    setRunning(true);
    try {
      const title = intakeNode.data?.title || intakeNode.id;
      const ctx = intakeText.trim();
      const bg = intakeCtx && !intakeCtx.startsWith("(") ? intakeCtx : "";
      const description = [title, ctx && `Context:\n${ctx}`, bg && `Background:\n${bg}`].filter(Boolean).join("\n\n");
      const res = await startTask(
        taskLabel(title),
        (headers) => taskApi.create({ description, skip_intake: true }, { headers }),
        { link: (r) => (r.task_id ? { taskId: r.task_id } : { notStarted: true }) },
      );
      if (!res.task_id) {
        window.alert("Task not created: " + res.status);
        return;
      }
      setNodes((cur) =>
        cur.map((n) =>
          n.id === intakeNode.id
            ? { ...n, data: { ...n.data, context_notes: ctx ? [{ text: ctx, source: "text" }] : [], orchestrator_task_id: res.task_id, status: "running" } }
            : n,
        ),
      );
      markDirty();
      setIntakeNode(null);
    } catch (e) {
      window.alert("Run failed: " + (e as Error).message);
    } finally {
      setRunning(false);
    }
  }, [intakeNode, running, intakeText, intakeCtx, setNodes, markDirty]);

  // mark the hovered bar so it highlights in the canvas (synced with the list)
  const displayNodes = React.useMemo(
    () => nodes.map((n) => ({ ...n, className: n.id === hoverId ? "fd-gbar-hl" : undefined })),
    [nodes, hoverId],
  );

  // pan the canvas to centre a bar (list row -> gantt) — in the part its chrome leaves free (N8's class)
  const focusBar = React.useCallback(
    (n: EpicNode) => insetView.centreOn(n.position.x + widthOf(n) / 2, n.position.y + BAR_HEIGHT / 2, { duration: 250 }),
    [insetView],
  );

  // task list = the epics themselves (1 epic = 1 run), ordered by start
  const rows = React.useMemo(() => [...nodes].sort((a, b) => a.position.x - b.position.x), [nodes]);

  // The results drawer only ever opens for a bar that HAS a run (openResults is
  // the only writer of resultNode), so the id is derived once here and the
  // drawer is gated on it — the two fetches inside then need no guard of their own.
  const resultTaskId = resultNode?.data?.orchestrator_task_id ?? null;

  // PHONE: LIST FIRST, TIMELINE ON TAP — owner ruling W6 (2026-09-29). At 390px
  // the chart's bars were ~20px and unreadable while the list, the useful part,
  // started below it. The list leads and carries each bar's dates; the chart
  // opens on demand. Desktop keeps chart-over-list.
  // THE GANTT'S DOCK (component.dock; owner K2B: zoom is a view tool in the Dock, never canvas-corner
  // controls): go = which flow · view = the time scale + zoom · act = + Epic (primary)
  const chartRef = React.useRef<HTMLDivElement>(null);
  const canvasZoom = useCanvasZoom();
  const { ref: coGanttDock } = useCopresenceTarget("ui:gantt.dock", "Gantt tools");
  const { ref: coGanttFlow } = useCopresenceTarget("ui:gantt.flow", "Which gantt");
  const { ref: coGanttScale } = useCopresenceTarget("ui:gantt.scale", "Time scale");
  const { ref: coGanttEpic } = useCopresenceTarget("ui:gantt.add-epic", "Add an epic");
  const currentFlow = flows.find((f) => f.id === flowId);
  const ganttDock: DockGroup[] = [
    { id: "go", items: [{ id: "flow", icon: Workflow, memberRef: coGanttFlow,
      label: `Gantt — ${currentFlow?.name ?? "none yet"}`,
      open: () => ({ kind: "values", closeOnAnswer: true,
        values: flows.map((f) => ({ id: f.id, label: f.name, selected: f.id === flowId })),
        onPick: (id) => setGanttParams({ flow: id, zoom }) }) }] },
    { id: "view", fold: true, items: [
      { id: "scale", icon: CalendarRange, memberRef: coGanttScale, label: `Time scale — ${zoom}`,
        open: () => ({ kind: "values", closeOnAnswer: true,
          values: ZOOMS.map((z) => ({ id: z, label: z, selected: z === zoom })),
          onPick: (z) => setGanttParams({ zoom: z }) }) },
      dockZoomItem({ ...canvasZoom }),
    ] },
    { id: "act", items: [{ id: "epic", icon: Plus, primary: true, memberRef: coGanttEpic, label: "Add an epic", onSelect: addEpic }] },
  ];
  const isMobile = useIsMobile();
  const [timelineOpen, setTimelineOpen] = React.useState(false);
  const showChart = !isMobile || timelineOpen;
  // "Sized to the visible weeks": fitView squeezes every week into the phone's
  // 358px (bars ~20px). On open, land at natural scale on the first bar and
  // let the finger pan to the rest.
  React.useEffect(() => {
    if (!isMobile || !timelineOpen || rows.length === 0) return;
    const first = rows[0]!;
    const t = window.setTimeout(
      () => insetView.centreOn(first.position.x + widthOf(first) / 2, first.position.y + BAR_HEIGHT / 2, { zoom: 1 }),
      350,
    );
    return () => window.clearTimeout(t);
    // Once per open: panning afterwards is the reader's.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isMobile, timelineOpen]);
  const barDates = (n: EpicNode) => {
    const fmt = (d: Date) => `${d.getDate()}.${d.getMonth() + 1}`;
    const start = xToDate(n.position.x - BAR_GUTTER, origin, zoom);
    const days = Math.max(1, Math.round(widthToDuration((n.width ?? 0) + 2 * BAR_GUTTER, zoom)));
    const end = addDays(start, days - 1);
    return days > 1 ? `${fmt(start)}–${fmt(end)}` : fmt(start);
  };

  // describe a project -> LLM suggests a high-level gantt (replaces the canvas)
  const onSuggest = React.useCallback(async () => {
    if (!desc.trim() || suggesting) return;
    setSuggesting(true);
    setSuggestMsg("starting…");
    try {
      const name = desc.trim().slice(0, 60);
      const { epics } = await ganttApi.suggest({ description: desc.trim(), name }, setSuggestMsg);
      const g = epicsToGraph(epics, origin, zoom);
      setEdges(g.edges);
      setNodes(g.nodes);
      // persist immediately so it survives reload + appears in the selector
      const id = "gantt-" + slugify(name);
      // An explicit user action, not autosave: it writes the new gantt whole, then the
      // writer adopts it so the first edit after it is measured against THIS document.
      const description = "okuro gantt";
      await flowDesignerApi.upsert(id, { name, description, graph: ganttGraph(g.nodes, g.edges) });
      adoptGantt({ id, name, description }, ganttGraph(g.nodes, g.edges));
      setGanttParams({ flow: id, zoom });
      flowDesignerApi.list().then((r) => setFlows(r.flows));
      window.setTimeout(() => insetView.fit({ duration: 300, padding: 0.2 }), 120);
    } catch (e) {
      window.alert("Suggest failed: " + (e as Error).message);
    } finally {
      setSuggesting(false);
      setSuggestMsg("");
    }
  }, [desc, suggesting, origin, zoom, setEdges, setNodes, setGanttParams, insetView, ganttGraph, adoptGantt]);

  return (
    <div className="flex h-full w-full flex-col bg-surface">
      {/* WRAP, and the select gets a floor it can shrink to. This row needed
          1,225px and the narrow pane gives 728, so the whole gantt overflowed
          its container by 497px — the one clause R2 cares most about. The flow
          NAMES are long: they are slugs, and the longest in the store runs to
          78 characters, so a `<select>` sized to its widest option is what
          made the row that wide (flow ids are the user's data, so the example
          lives in the pass report rather than here);
          `min-w-0` plus a kit width lets it truncate instead. The gantt's
          geometry could not be measured at all until the four eviction
          writers were fixed, so this is the first reading of it. */}
      <div className="flex flex-wrap items-center gap-3 border-b border-border-subtle px-4 py-2 text-sm">
        <span className="font-semibold">WORK · Gantt</span>
        <span className="ml-auto text-fg-muted">drag a bar's dot to connect · double-click → intake / run</span>
      </div>
      {/* describe a project -> LLM-suggested gantt (P1) */}
      <div className="flex items-center gap-2 border-b border-border-subtle px-4 py-2">
        <input
          className="flex-1 rounded border border-border bg-transparent px-3 py-1.5 text-sm"
          placeholder="Describe a project → okuro suggests a high-level gantt…"
          value={desc}
          onChange={(e) => setDesc(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && onSuggest()}
          disabled={suggesting}
        />
        <button
          className="rounded bg-accent px-3 py-1.5 text-sm font-medium text-fg-inverse disabled:opacity-50"
          onClick={onSuggest}
          disabled={suggesting || !desc.trim()}
        >
          {suggesting ? "Planning…" : "✨ Suggest"}
        </button>
      </div>
      {/* live inference activity toast (streamed from the LLM call) */}
      {suggesting && (
        <div className="fd-suggest-toast">
          <span className="fd-suggest-spin" />
          <span className="truncate">{suggestMsg || "working…"}</span>
        </div>
      )}
      {isMobile && (
        <button
          type="button"
          className="flex min-h-11 items-center gap-2 border-b border-border-subtle px-4 text-left text-sm text-fg-muted"
          aria-expanded={timelineOpen}
          onClick={() => setTimelineOpen((v) => !v)}
        >
          {timelineOpen ? "Hide timeline ▾" : "Show timeline ▸"}
        </button>
      )}
      {/* top: compact gantt (phone: below the list, on demand) */}
      {showChart && (
      <div ref={chartRef} className={cn("relative overflow-hidden border-b border-border-subtle", isMobile ? "h-[60dvh] shrink-0" : "flex-[3]")}>
        <FlowCanvas
          mode="gantt"
          // a gantt draws a flow_designer flow: its bars are that flow's nodes
          copresence={{ view: "flow", doc: flowId }}
          nodes={displayNodes}
          edges={styledEdges}
          nodeTypes={nodeTypes}
          edgeTypes={edgeTypes}
          accent={accentHex}
          ganttZoom={zoom}
          onNodesChange={handleNodesChange}
          onEdgesChange={handleEdgesChange}
          onConnect={handleConnect}
          onNodesDelete={() => {}}
          onNodeDragStop={() => {}}
          onNodeClick={() => {}}
          onPaneClick={() => {}}
          onEdgeDoubleClick={() => {}}
          onNodeDoubleClick={onNodeDoubleClick}
          onNodeMouseEnter={(_e, n) => setHoverId(n.id)}
          onNodeMouseLeave={() => setHoverId(null)}
          controls={false}
        />
        <TimeRuler origin={origin} zoom={zoom} />
        <Dock id="gantt" label="Gantt tools" containerRef={chartRef} groups={ganttDock} rootRef={coGanttDock} canvasOverlay />
      </div>
      )}
      {/* bottom: tasks for this gantt (1 epic = 1 run -> these rows ARE the tasks).
          Hover a row to highlight + centre its bar; hover a bar to highlight its row. */}
      <div className={isMobile ? undefined : "flex-[2] overflow-auto"}>
        <div className="px-4 py-1.5 text-2xs case-label tracking-wider text-fg-subtle">
          Tasks · {rows.length}
        </div>
        {rows.map((n) => (
          <div
            key={n.id}
            className={"fd-tlrow" + (hoverId === n.id ? " hl" : "")}
            onMouseEnter={() => {
              setHoverId(n.id);
              focusBar(n);
            }}
            onMouseLeave={() => setHoverId(null)}
            onClick={() => onNodeDoubleClick(null, n)}
          >
            <span className={"fd-tldot fd-gbar-" + (n.data?.status || "pending")} />
            <span className="fd-tltitle">{n.data?.title || n.id}</span>
            {isMobile && <span className="fd-tlmeta tabular-nums">{barDates(n)}</span>}
            <span className="fd-tlmeta">{n.data?.status || "pending"}</span>
          </div>
        ))}
      </div>

      {/* intake drawer (P2): capture context for an epic before it becomes a run.
          Both drawers render in the frame's overlay layer (FrameOverlay), out of
          the leaf scroller whose transform would capture their fixed position;
          graph.css places them by the frame's overlay edges. */}
      {intakeNode && (
        <FrameOverlay>
          <div className="fd-intake-scrim" onClick={() => setIntakeNode(null)} />
          <div className="fd-intake">
            <div className="fd-intake-hd">
              <span className="font-semibold">{intakeNode.data?.title || intakeNode.id}</span>
              <button className="text-fg-muted" onClick={() => setIntakeNode(null)}>
                ✕
              </button>
            </div>
            <div className="fd-intake-body">
              <div className="fd-intake-sec">From memory (auto)</div>
              <pre className="fd-intake-ctx">{intakeCtx || "loading…"}</pre>
              <div className="fd-intake-sec">Your context</div>
              <textarea
                className="fd-intake-ta"
                placeholder="What matters for this step? Constraints, links, decisions…"
                value={intakeText}
                onChange={(e) => setIntakeText(e.target.value)}
              />
              <div className="flex items-center gap-2">
                <button className={"fd-intake-mic" + (recording ? " rec" : "")} onClick={toggleRecord}>
                  {recording ? "◼ Stop" : "🎙 Dictate"}
                </button>
                <span className="text-2xs text-fg-subtle">{recording ? "recording…" : "speech → text (Groq)"}</span>
              </div>
            </div>
            <div className="fd-intake-ft">
              <button className="fd-intake-mic" onClick={saveIntake}>
                Save
              </button>
              <button className="fd-intake-save" onClick={runEpic} disabled={running}>
                {running ? "Starting…" : "▶ Run"}
              </button>
            </div>
          </div>
        </FrameOverlay>
      )}

      {/* results drawer (P4): a bar with a task -> live status + artifacts inline */}
      {resultNode && resultTaskId && (
        <FrameOverlay>
          <div className="fd-intake-scrim" onClick={() => setResultNode(null)} />
          <div className="fd-intake">
            <div className="fd-intake-hd">
              <span className="font-semibold">{resultNode.data?.title || resultNode.id}</span>
              <button className="text-fg-muted" onClick={() => setResultNode(null)}>
                ✕
              </button>
            </div>
            <div className="fd-intake-body">
              {!resultState ? (
                <div className="text-sm text-fg-muted">loading…</div>
              ) : (
                <>
                  <div className="flex items-center gap-2">
                    <span className={"fd-tldot fd-gbar-" + (resultNode.data?.status || "pending")} />
                    <span className="text-sm">{resultState.status}</span>
                    <span className="ml-auto text-2xs text-fg-subtle">{resultState.progress_percent ?? 0}%</span>
                  </div>
                  <div className="fd-intake-sec">Artifacts</div>
                  {(resultState.artifacts || []).length ? (
                    resultState.artifacts.map((a) => (
                      <button
                        key={a.name}
                        className="fd-art-row"
                        onClick={() =>
                          taskApi
                            .getArtifact(resultTaskId, a.name)
                            .then((text) => setArtifactText({ name: a.name, text }))
                            .catch(() => {})
                        }
                      >
                        <span className="fd-tltitle">{a.title || a.name}</span>
                        <span className="fd-tlmeta">{Math.max(1, Math.round((a.size_bytes || 0) / 1024))}k</span>
                      </button>
                    ))
                  ) : (
                    <div className="text-xs text-fg-subtle">none yet</div>
                  )}
                  {artifactText && (
                    <>
                      <div className="fd-intake-sec">{artifactText.name}</div>
                      <pre className="fd-intake-ctx">{artifactText.text.slice(0, 4000)}</pre>
                    </>
                  )}
                </>
              )}
            </div>
            <div className="fd-intake-ft">
              <button className="fd-intake-mic" onClick={() => navigate(`/work/${resultTaskId}`)}>
                Open full run →
              </button>
            </div>
          </div>
        </FrameOverlay>
      )}
    </div>
  );
}

export function WorkGanttPage() {
  return (
    <ReactFlowProvider>
      <Gantt />
    </ReactFlowProvider>
  );
}
