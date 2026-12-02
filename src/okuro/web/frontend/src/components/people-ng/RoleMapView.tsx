/**
 * MAP — the ecomap (PLAN v2 §5): the owner at the centre, the owner's hats on
 * ring 1, persons on ring 2. One edge per CHANNEL, hat → person, labelled with
 * the channel's paired label ("role ↔ role"); RELATIONS are thin dashed edges
 * between persons, labelled when one of their ends is selected.
 *
 * "ACT AS" picks one hat and dims every channel and hat that is not it — the
 * map from where that hat stands. A person flagged dual-hat (they hold hats at
 * two companies, one of them the acting hat's) carries a badge.
 *
 * Same engine and conventions as the old PEOPLE graph (`components/people/
 * PeopleGraph.tsx`, read not reused — its nodes are the old model's): xyflow
 * for pan/zoom/hit-testing, centred invisible handles, edges trimmed to the
 * node outline, colour mode from `useGraphColorMode`. Geometry is the pure
 * `map-layout.ts`; positions dragged by hand hold for the session only.
 *
 * ROLES · PEOPLE (PEOPLE-PORT W4, R4 §4). The top-left panel switches the SAME
 * canvas (one <ReactFlow> mount: graph-module-boundary.test pins seven) to
 * the People view: the owner at the centre, persons on one ring, relations as
 * the edges, and — owner level — the owner's CIRCLES (target groups with
 * geometry), each person's "N adapted" badge and the saved arrangement
 * (`use-arrangement.ts`, keyed by bare person ids; `people-map.ts`). Roles
 * stays the default. Built nodes reach the canvas only through
 * `mergeNodes`: a dragged node is left to its drag, and no frame loop or
 * timer ever sets nodes.
 *
 * THE DOCK (component.dock, plan e4390f7c §2.7 "People map · ≥ 2 picked:
 * Make a circle", owner D6 + K2B): the map's one instrument. Home holds its
 * view tools (Zoom — never canvas-corner controls) and, in the owner's People
 * view, Pick several (tools): while it is on (accent ring) a tap adds or
 * removes a person instead of opening them — the touch way to a pick;
 * Shift-click does the same on a keyboard. Two or more persons picked send the
 * whole bar to the box the picked nodes share, holding Make a circle (the
 * count as its badge) — placed by the graph editors' one hook, useGraphDock,
 * so the pan rule is every canvas's: a pan keeps the pick and the bar follows
 * it, home only while the picked people are out of sight. An empty tap, Esc or
 * Make a circle sends it home (Esc and Make a circle also end Pick several).
 * One picked person is no element of this Dock: no outline, no camera move, and
 * the unpicked are never dimmed (D7). Pick several is the map's own: React
 * Flow's select changes are not applied while it is on, onNodeClick toggles the
 * tapped person through setNodes (D12). On a NARROW map (< 720 px) the top-left
 * view panel is the Dock's Map options tool — Roles or People, Act as, Place an
 * existing audience, Unlock as levels in the line — a picked circle holds
 * Rename and Remove in the Dock, and a failed save says so in a toast; so the
 * first fit has the map's whole height (D11). The first fit and a view switch
 * frame the map inside the part the Dock and the shell leave free.
 */

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";
import {
  ReactFlow,
  Background,
  Handle,
  Panel,
  Position,
  ReactFlowProvider,
  applyNodeChanges,
  type Edge,
  type EdgeProps,
  type Node,
  type NodeChange,
  type NodeProps,
  type OnSelectionChangeParams,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { CheckCheck, CircleDashed, Lock, Network, Orbit, Pencil, SlidersHorizontal, Trash2, UserCog, Users, UsersRound } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { useCanvasZoom, useFirstFitInsideChrome, useInsetView } from "@/components/graph/canvas";
import { useGraphDock } from "@/components/graph/editor";
import { Button } from "@/components/ui/button";
import { Dock, dockZoomItem, useDockToast, type DockAnchor, type DockGroup, type DockItem, type DockLevel, type DockSelection } from "@/components/ui/dock";
import { EmptyState } from "@/components/ui/empty-state";
import { StatusBadge } from "@/components/ui/status-badge";
import { useGraphColorMode } from "@/lib/graph-theme";
import { targetGroupsApi } from "@/lib/handover-api";
import { usePaneKeyboardArmed } from "@/lib/pane-active";
import { cn } from "@/lib/utils";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { bowedPath, layoutRoleMap, orderHats, parallelOffsets } from "./map-layout";
import { Choice, ErrorBox, Loading } from "./parts";
import type { MapCore } from "@/lib/people-ng-api";
import type { MapActivity } from "@/lib/people-ng-owner-api";
import type { SaveState } from "./arrangement-save";
import { requestUnlock, useOwnerSession } from "./owner/session";
import {
  PERSON_R,
  bareId,
  centerOfTopLeft,
  circleNodeId,
  dropPersons,
  finishDrag,
  keyboardMoves,
  makeCircle,
  mergeNodes,
  moveCircle,
  newCircleId,
  personCenters,
  personNodeId,
  placeAudience,
  removeCircle,
  renameCircle,
  topLeftOf,
  trackDragging,
  withMemberDeltas,
  type Arrangement,
  type Circle,
  type CircleNodeData,
} from "./people-map";
import { CHIP_CLASS, CircleNode, MapViewSwitch, PeoplePanel } from "./people-map-parts";
import { useRoleMap } from "./queries";
import { useArrangement } from "./use-arrangement";
import { MAP_WORDS, TERMS, activityText, hatText, labelNamesCompany, ownerHatText, pairLabel, type MapView } from "./words";

const OWNER_R = 56; // h-28 w-28
/** Narrower than this, the map's view panel is the Dock's Map options tool (D11). */
const NARROW_MAP = 720;
const HAT_W = 152;
const HAT_H = 52;
const HAT_R = 30; // trim for a 152×52 pill — close enough to its outline on every angle that matters

const centredHandle = {
  top: "50%",
  left: "50%",
  transform: "translate(-50%, -50%)",
  width: 1,
  height: 1,
  minWidth: 1,
  minHeight: 1,
  border: "none",
  background: "transparent",
  opacity: 0,
  pointerEvents: "none" as const,
};

function Handles() {
  return (
    <>
      <Handle id="s" type="source" position={Position.Top} style={centredHandle} />
      <Handle id="t" type="target" position={Position.Top} style={centredHandle} />
    </>
  );
}

// ── Nodes ────────────────────────────────────────────────────────────────

type OwnerData = { name: string; acting: string | null };
type HatData = { label: string; company: string | null; isDefault: boolean; past: boolean; dim: boolean; acting: boolean };
type PersonData = {
  name: string;
  hat: string;
  dual: boolean;
  selected: boolean;
  /** People view, owner only: "N adapted · last <date>". */
  badge?: string | null;
  /** People view: a picked circle lights its members and dims the rest. */
  lit?: boolean;
  dim?: boolean;
};

function OwnerNode({ data }: NodeProps<Node<OwnerData>>) {
  return (
    <div
      className="flex h-28 w-28 flex-col items-center justify-center rounded-full border-2 border-accent bg-accent-subtle"
      title="You — click to stop acting as one hat"
    >
      <span className="case-label text-3xs font-medium tracking-wider text-accent">You</span>
      <span className="mt-1 max-w-24 truncate px-2 text-center text-sm font-semibold text-fg">{data.name}</span>
      {data.acting && (
        <span className="mt-0.5 max-w-24 truncate px-2 text-center text-3xs text-fg-subtle">as {data.acting}</span>
      )}
      <Handles />
    </div>
  );
}

function HatNode({ data }: NodeProps<Node<HatData>>) {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center rounded-full border px-3 text-center transition-opacity",
        data.acting ? "border-accent bg-accent-subtle" : "border-border bg-surface-elevated",
        data.dim && "opacity-35",
      )}
      style={{ width: HAT_W, height: HAT_H }}
      title={`${TERMS.ownerHat}: ${data.label}${data.company ? ` · ${data.company}` : ""} — click to act as this hat`}
    >
      <span className="flex max-w-full items-center gap-1 truncate text-xs font-semibold text-fg">
        {data.isDefault && <span className="text-accent" aria-label="Default hat">★</span>}
        <span className="truncate">{data.label}</span>
      </span>
      {(data.company || data.past) && (
        <span className="max-w-full truncate text-3xs text-fg-subtle">
          {[data.company, data.past ? "retired" : null].filter(Boolean).join(" · ")}
        </span>
      )}
      <Handles />
    </div>
  );
}

function PersonNode({ data, selected: picked }: NodeProps<Node<PersonData>>) {
  return (
    <div className={cn("relative transition-opacity", data.dim && "opacity-35")}>
      <div
        className={cn(
          "flex h-22 w-22 flex-col items-center justify-center rounded-full border bg-surface-elevated transition-colors hover:border-accent",
          data.selected || data.lit ? "border-2 border-accent" : "border-border",
          // xyflow's own selection (Shift-click, People view): picked for "Make a circle".
          picked && "ring-2 ring-accent ring-offset-2 ring-offset-surface",
        )}
        title={`${data.name}${data.hat ? ` — ${data.hat}` : ""}`}
      >
        <span className="max-w-20 truncate px-1.5 text-center text-xs font-semibold text-fg">{data.name}</span>
        {data.hat && (
          <span className="max-w-20 truncate px-1.5 text-center text-3xs text-fg-subtle">{data.hat}</span>
        )}
      </div>
      {data.dual && (
        <span
          className="absolute -top-1 left-1/2 -translate-x-1/2 rounded-full border border-border bg-surface px-1.5 whitespace-nowrap"
          title="Dual hat: holds hats at two companies, one of them yours"
        >
          <StatusBadge tone="warning" label="Dual hat" />
        </span>
      )}
      {data.badge && (
        <span
          className="absolute -bottom-2.5 left-1/2 -translate-x-1/2 rounded-full border border-border bg-surface px-1.5 text-3xs whitespace-nowrap text-fg-muted"
          title={MAP_WORDS.badgeTitle}
          data-testid="people-ng-activity"
        >
          {data.badge}
        </span>
      )}
      <Handles />
    </div>
  );
}

// ── Edges ────────────────────────────────────────────────────────────────

function trim(sx: number, sy: number, tx: number, ty: number, rs: number, rt: number) {
  const d = Math.hypot(tx - sx, ty - sy) || 1;
  const ux = (tx - sx) / d;
  const uy = (ty - sy) / d;
  return { sx: sx + ux * rs, sy: sy + uy * rs, tx: tx - ux * rt, ty: ty - uy * rt };
}

function Chip({ x, y, children, title, muted }: { x: number; y: number; children: ReactNode; title?: string; muted?: boolean }) {
  const w = 320;
  return (
    <foreignObject x={x - w / 2} y={y - 11} width={w} height={22} style={{ overflow: "visible", pointerEvents: "none" }}>
      <div className="flex h-[22px] items-center justify-center" style={{ width: w }}>
        <span
          className={cn(
            "rounded-full border bg-surface px-2 py-0.5 text-3xs font-medium whitespace-nowrap",
            muted ? "border-border text-fg-muted" : "border-accent text-fg",
          )}
          title={title}
        >
          {children}
        </span>
      </div>
    </foreignObject>
  );
}

function SpokeEdge({ sourceX, sourceY, targetX, targetY, data }: EdgeProps<Edge<{ dim: boolean }>>) {
  const p = trim(sourceX, sourceY, targetX, targetY, OWNER_R, HAT_R);
  return (
    <path
      d={`M ${p.sx},${p.sy} L ${p.tx},${p.ty}`}
      fill="none"
      stroke="var(--color-border)"
      strokeWidth={1.5}
      opacity={data?.dim ? 0.35 : 1}
    />
  );
}

type ChannelEdgeData = { label: string; offset: number; dim: boolean; archived: boolean; showLabel: boolean };

/**
 * Up to this many channels every edge carries its label. Past it the labels
 * crowd (measured on live: 18 channels, labels stacked around the default hat),
 * so only the acting hat's and the selected person's channels are labelled and
 * any other shows its label while hovered.
 */
export const LABEL_ALL_MAX = 8;

function ChannelEdge({ sourceX, sourceY, targetX, targetY, data }: EdgeProps<Edge<ChannelEdgeData>>) {
  const p = trim(sourceX, sourceY, targetX, targetY, HAT_R, PERSON_R);
  const { d, labelX, labelY } = bowedPath(p.sx, p.sy, p.tx, p.ty, data?.offset ?? 0);
  const dim = !!data?.dim;
  const [hover, setHover] = useState(false);
  return (
    <g opacity={dim ? 0.18 : 1}>
      <path
        d={d}
        fill="none"
        stroke="var(--color-accent)"
        strokeWidth={dim ? 1 : 1.75}
        strokeDasharray={data?.archived ? "3 4" : undefined}
      >
        <title>{`${TERMS.channel}: ${data?.label ?? ""}`}</title>
      </path>
      <path
        d={d}
        fill="none"
        stroke="transparent"
        strokeWidth={16}
        style={{ pointerEvents: "stroke" }}
        onMouseEnter={() => setHover(true)}
        onMouseLeave={() => setHover(false)}
      />
      {!dim && (data?.showLabel || hover) && (
        <Chip x={labelX} y={labelY} muted={data?.archived} title={data?.archived ? "Archived channel" : TERMS.channel}>
          {data?.label}
        </Chip>
      )}
    </g>
  );
}

type RelationEdgeData = { label: string; reveal: boolean; primary?: boolean; dim?: boolean };

function RelationEdge({ sourceX, sourceY, targetX, targetY, data }: EdgeProps<Edge<RelationEdgeData>>) {
  const p = trim(sourceX, sourceY, targetX, targetY, PERSON_R, PERSON_R);
  const { d, labelX, labelY } = bowedPath(p.sx, p.sy, p.tx, p.ty, 18);
  return (
    <g opacity={data?.dim ? 0.25 : 1}>
      <path
        d={d}
        fill="none"
        stroke={data?.reveal ? "var(--color-fg-muted)" : "var(--color-fg-subtle)"}
        // The People view's primary edges: one weight up from the Roles view's.
        strokeWidth={data?.primary ? 1.5 : 1}
        strokeDasharray="2 4"
      >
        <title>{`${TERMS.relation}: ${data?.label ?? ""}`}</title>
      </path>
      <path d={d} fill="none" stroke="transparent" strokeWidth={12} />
      {data?.reveal && (
        <Chip x={labelX} y={labelY} muted title={TERMS.relation}>
          {data.label}
        </Chip>
      )}
    </g>
  );
}

const nodeTypes = { owner: OwnerNode, hat: HatNode, person: PersonNode, circle: CircleNode };
const edgeTypes = { spoke: SpokeEdge, channel: ChannelEdge, relation: RelationEdge };

// ── Graph ────────────────────────────────────────────────────────────────

/** Nodes and edges for one RoleMap. Pure apart from the inputs; exported for tests. */
export function buildGraph(map: MapCore, opts: { actAs: string | null; selectedPersonId: string | null }) {
  const { actAs, selectedPersonId } = opts;
  const layout = layoutRoleMap(map);
  const hats = orderHats(map.hats);
  const hatPos = new Map(layout.hats.map((h) => [h.id, h]));
  const personPos = new Map(layout.persons.map((p) => [p.id, p]));
  const dual = new Set(map.flags.filter((f) => f.kind === "dual_hat").map((f) => f.person_id));
  const acting = actAs ? hats.find((h) => h.id === actAs) ?? null : null;

  const nodes: Node[] = [
    {
      id: "owner",
      type: "owner",
      position: { x: -OWNER_R, y: -OWNER_R },
      data: { name: map.owner.display_name, acting: acting?.label ?? null } satisfies OwnerData,
    },
    ...hats.map((h): Node => {
      const p = hatPos.get(h.id)!;
      return {
        id: `hat:${h.id}`,
        type: "hat",
        position: { x: p.x - HAT_W / 2, y: p.y - HAT_H / 2 },
        data: {
          label: h.label,
          // Not printed twice when the label already names it ("CAIO · Northwind").
          company: labelNamesCompany(h.label, h.company_name) ? null : h.company_name,
          isDefault: h.is_default,
          past: h.status === "past",
          dim: !!actAs && h.id !== actAs,
          acting: h.id === actAs,
        } satisfies HatData,
      };
    }),
    ...map.persons.map((person): Node => {
      const p = personPos.get(person.id)!;
      return {
        id: `person:${person.id}`,
        type: "person",
        position: { x: p.x - PERSON_R, y: p.y - PERSON_R },
        data: {
          name: person.display_name,
          hat: hatText(person.hats[0]),
          dual: dual.has(person.id),
          selected: person.id === selectedPersonId,
        } satisfies PersonData,
      };
    }),
  ];

  const offsets = parallelOffsets(map.channels);
  const labelAll = map.channels.length <= LABEL_ALL_MAX;
  const edges: Edge[] = [
    ...hats.map(
      (h): Edge => ({
        id: `spoke:${h.id}`,
        source: "owner",
        target: `hat:${h.id}`,
        sourceHandle: "s",
        targetHandle: "t",
        type: "spoke",
        data: { dim: !!actAs && h.id !== actAs },
        selectable: false,
      }),
    ),
    ...map.channels
      .filter((c) => hatPos.has(c.owner_hat_id) && personPos.has(c.person_id))
      .map(
        (c): Edge => ({
          id: `channel:${c.id}`,
          source: `hat:${c.owner_hat_id}`,
          target: `person:${c.person_id}`,
          sourceHandle: "s",
          targetHandle: "t",
          type: "channel",
          data: {
            label: c.label,
            offset: offsets.get(c.id) ?? 0,
            dim: !!actAs && c.owner_hat_id !== actAs,
            archived: c.status === "archived",
            showLabel: labelAll || c.owner_hat_id === actAs || c.person_id === selectedPersonId,
          } satisfies ChannelEdgeData,
          selectable: false,
        }),
      ),
    ...map.relations
      .filter((r) => personPos.has(r.person_a) && personPos.has(r.person_b))
      .map(
        (r): Edge => ({
          id: `relation:${r.id}`,
          source: `person:${r.person_a}`,
          target: `person:${r.person_b}`,
          sourceHandle: "s",
          targetHandle: "t",
          type: "relation",
          data: {
            label: pairLabel(r.label_a, r.label_b),
            reveal: selectedPersonId === r.person_a || selectedPersonId === r.person_b,
          } satisfies RelationEdgeData,
          selectable: false,
        }),
      ),
  ];

  return { nodes, edges };
}

/**
 * The People view (PEOPLE-PORT W4): the owner at the centre, every person on
 * one ring — or where the owner placed them — and person↔person RELATIONS as
 * the edges (labelled when an end is open, or both ends are in the picked
 * circle). Owner level adds the circles and the activity badges; the locked
 * view (no arrangement) is the ring and the relations only. No hat node, no
 * channel edge. Pure apart from the inputs; exported for tests.
 */
export function buildPeopleGraph(
  map: MapCore,
  opts: {
    selectedPersonId: string | null;
    /** null: locked, or the arrangement is not read — ring only, no circles. */
    arrangement: Arrangement | null;
    activity?: Record<string, MapActivity> | null;
    /** The picked circle. */
    picked?: string | null;
    now?: Date;
  },
) {
  const { selectedPersonId, arrangement, activity, picked = null, now } = opts;
  const owner = arrangement !== null;
  const ids = map.persons.map((p) => p.id);
  const centers = personCenters(ids, arrangement?.positions ?? {});
  const circles: Circle[] = owner ? arrangement.groups.filter((g) => g.center) : [];
  const pickedCircle = circles.find((g) => g.id === picked) ?? null;
  const lit = new Set(pickedCircle?.memberIds ?? []);
  const dual = new Set(map.flags.filter((f) => f.kind === "dual_hat").map((f) => f.person_id));

  const nodes: Node[] = [
    // Circles first: drawn under the persons they hold.
    ...circles.map((g): Node => {
      const r = g.radius ?? 200;
      return {
        id: circleNodeId(g.id),
        type: "circle",
        position: { x: g.center!.x - r, y: g.center!.y - r },
        data: {
          circleId: g.id,
          name: g.name,
          radius: r,
          count: g.memberIds.length,
          lit: g.id === picked,
          derived: !!g.membersDerived,
        } satisfies CircleNodeData,
        dragHandle: `.${CHIP_CLASS}`,
        selectable: false,
        draggable: true,
        style: { pointerEvents: "none" },
      };
    }),
    {
      id: "owner",
      type: "owner",
      position: { x: -OWNER_R, y: -OWNER_R },
      data: { name: map.owner.display_name, acting: null } satisfies OwnerData,
      draggable: false,
      selectable: false,
    },
    ...map.persons.map((person): Node => {
      const a = owner ? activity?.[person.id] : undefined;
      return {
        id: personNodeId(person.id),
        type: "person",
        position: topLeftOf(centers.get(person.id)!),
        data: {
          name: person.display_name,
          hat: hatText(person.hats[0]),
          dual: dual.has(person.id),
          selected: person.id === selectedPersonId,
          badge: a ? activityText(a, now) : null,
          lit: lit.has(person.id),
          dim: !!pickedCircle && !lit.has(person.id),
        } satisfies PersonData,
        draggable: owner,
        selectable: owner,
      };
    }),
  ];

  const onMap = new Set(ids);
  const edges: Edge[] = map.relations
    .filter((r) => onMap.has(r.person_a) && onMap.has(r.person_b))
    .map(
      (r): Edge => ({
        id: `relation:${r.id}`,
        source: personNodeId(r.person_a),
        target: personNodeId(r.person_b),
        sourceHandle: "s",
        targetHandle: "t",
        type: "relation",
        data: {
          label: pairLabel(r.label_a, r.label_b),
          reveal:
            selectedPersonId === r.person_a ||
            selectedPersonId === r.person_b ||
            (lit.has(r.person_a) && lit.has(r.person_b)),
          primary: true,
          dim: !!pickedCircle && !(lit.has(r.person_a) && lit.has(r.person_b)),
        } satisfies RelationEdgeData,
        selectable: false,
      }),
    );

  return { nodes, edges, centers, circles };
}

type NodeClickHandlers = {
  actAs: string | null;
  setActAs: (id: string | null) => void;
  onSelectPerson: (id: string | null) => void;
  onSelectYou: () => void;
  /** People view: a circle's chip picks (or un-picks) it. */
  onSelectCircle?: (id: string) => void;
};

/**
 * What a click on a map node does. A person opens their peek; a hat toggles
 * "act as"; the centre (you) clears act-as AND opens the You peek — one
 * gesture, one predictable result (PEOPLE-PORT W3, R3 §3); a circle's chip
 * picks the circle (W4). Exported for its test: xyflow does not lay nodes
 * out in jsdom.
 */
export function mapNodeClick(node: Pick<Node, "id" | "type">, h: NodeClickHandlers): void {
  if (node.type === "person") h.onSelectPerson(node.id.slice("person:".length));
  else if (node.type === "hat") {
    const id = node.id.slice("hat:".length);
    h.setActAs(h.actAs === id ? null : id);
  } else if (node.type === "owner") {
    h.setActAs(null);
    h.onSelectYou();
  } else if (node.type === "circle") h.onSelectCircle?.(bareId(node.id));
}

/** The People view's state, from RoleMapView: null in the Roles view. */
type PeopleState = {
  /** Unlocked: circles, badges and the saved arrangement. */
  owner: boolean;
  arrangement: Arrangement | null;
  activity: Record<string, MapActivity> | null;
  edit: (doc: Arrangement) => void;
  saveState: SaveState;
};

function MapCanvas({
  surfaceRef,
  map,
  view,
  setView,
  people,
  actAs,
  setActAs,
  selectedPersonId,
  onSelectPerson,
  onSelectYou,
}: {
  /** The map's box: the Dock centres in it and clamps to it. */
  surfaceRef: RefObject<HTMLDivElement | null>;
  map: MapCore;
  view: MapView;
  setView: (v: MapView) => void;
  people: PeopleState | null;
  actAs: string | null;
  setActAs: (id: string | null) => void;
  selectedPersonId: string | null;
  onSelectPerson: (id: string | null) => void;
  onSelectYou: () => void;
}) {
  const colorMode = useGraphColorMode();
  // every frame of this map is taken inside the part the Dock and the shell leave free
  const camera = useInsetView();
  const [picked, setPicked] = useState<string | null>(null);
  /** A circle just made: its name field takes the focus, ready to be named. */
  const [fresh, setFresh] = useState<string | null>(null);
  /** xyflow's selection, read out for the "Make a circle" bar only — never fed back into nodes. */
  const [chosen, setChosen] = useState<string[]>([]);
  /** Pick several (the Dock's tools): a tap adds or removes a person instead of opening them. */
  const [pickMode, setPickMode] = useState(false);

  const peopleView = view === "people" && people !== null;
  const owner = peopleView && people.owner && people.arrangement !== null;
  const activity = people?.activity ?? null;
  const built = useMemo(
    () =>
      peopleView
        ? buildPeopleGraph(map, {
            selectedPersonId,
            arrangement: owner ? people.arrangement : null,
            activity,
            picked,
          })
        : { ...buildGraph(map, { actAs, selectedPersonId }), centers: null, circles: [] as Circle[] },
    [peopleView, owner, people?.arrangement, activity, map, actAs, selectedPersonId, picked],
  );

  // Roles view: a node dragged by hand holds its place for the session.
  const dragged = useRef(new Map<string, { x: number; y: number }>());
  /** The node ids a drag owns right now (people-map.trackDragging). */
  const dragging = useRef(new Set<string>());
  const circles = useRef<Circle[]>(built.circles);
  circles.current = built.circles;

  const [nodes, setNodes] = useState<Node[]>(built.nodes);
  // THE ONE way built nodes reach the canvas (R4 §4): mergeNodes.
  useEffect(() => {
    const target =
      view === "roles"
        ? built.nodes.map((n) => (dragged.current.has(n.id) ? { ...n, position: dragged.current.get(n.id)! } : n))
        : built.nodes;
    setNodes((prev) => mergeNodes(prev, target, dragging.current));
  }, [built.nodes, view]);

  // A new view is a new picture: fit it once the switch has landed.
  const firstView = useRef(view);
  useEffect(() => {
    if (firstView.current === view) return;
    firstView.current = view;
    setPicked(null);
    void camera.fit({ padding: 0.15, maxZoom: 1.1 });
  }, [view, camera]);

  // ONE write for every move the owner makes — a drop, a chip drag, an arrow
  // key (W4 review m1) — read through a ref so the handlers stay stable.
  const writeMoved = (moved: readonly Pick<Node, "id" | "type" | "position" | "data">[]) => {
    if (!peopleView) {
      for (const n of moved) dragged.current.set(n.id, n.position);
      return;
    }
    if (!owner || !built.centers) return;
    let next: Arrangement = people.arrangement!;
    for (const n of moved) {
      if (n.type !== "circle") continue;
      const d = n.data as CircleNodeData;
      next = moveCircle(next, d.circleId, { x: n.position.x + d.radius, y: n.position.y + d.radius }, built.centers);
    }
    const persons = moved.filter((n) => n.type === "person");
    if (persons.length) {
      next = dropPersons(next, built.centers, new Map(persons.map((n) => [bareId(n.id), centerOfTopLeft(n.position)])));
    }
    people.edit(next);
  };
  const write = useRef(writeMoved);
  write.current = writeMoved;

  /** Pick several is on: read by the stable change handler. */
  const pickModeRef = useRef(pickMode);
  pickModeRef.current = pickMode;
  const onNodesChange = useCallback((all: NodeChange[]) => {
    // Pick several (D12): the pick is the map's own — onNodeClick toggles the tapped person — so React
    // Flow's own select changes (a tap replacing the selection) are not applied while it is on. React
    // Flow already flipped its own copy of those nodes (getSelectionChanges mutates it, measured: the
    // first person dropped out of the canvas while the map still held both): those nodes get fresh
    // objects carrying the map's selection, so React Flow reads them again
    const dropped = pickModeRef.current ? all.filter((c) => c.type === "select") : [];
    const changes = dropped.length ? all.filter((c) => c.type !== "select") : all;
    if (dropped.length) {
      const touched = new Set(dropped.map((c) => (c.type === "select" ? c.id : "")));
      setNodes((ns) => ns.map((n) => (touched.has(n.id) ? { ...n } : n)));
    }
    if (!changes.length) return;
    // An arrow-key move is a position change no drag owns: it is saved like a drop.
    const keyed = keyboardMoves(changes, dragging.current);
    trackDragging(dragging.current, changes, circles.current);
    // A circle's chip carries its members along, in this same batch.
    setNodes((ns) => applyNodeChanges(withMemberDeltas(changes, ns, circles.current), ns));
    if (keyed.length) {
      write.current(keyed.map((k) => ({ id: k.id, type: k.id.slice(0, k.id.indexOf(":")), position: k.position, data: {} })));
    }
  }, []);

  // A new drag owns only its own nodes: one that died without a stop (a
  // second finger, a node removed mid-drag) lets go here (W4 review m4).
  const onDragStart = useCallback(() => dragging.current.clear(), []);

  // The drag's end (a node, or the selection box): the arrangement is written
  // first, then the drag lets go of its nodes (people-map.finishDrag, D1).
  // xyflow may call both stop handlers for one selection drag; the second
  // write is the same document, which the saver's fingerprint guard drops.
  const onDragStop = useCallback((moved: Node[]) => {
    finishDrag(dragging.current, moved, circles.current, () => write.current(moved));
  }, []);

  const onSelectionChange = useCallback(({ nodes: sel }: OnSelectionChangeParams) => {
    const next = sel.filter((n) => n.type === "person").map((n) => bareId(n.id));
    setChosen((prev) => (prev.length === next.length && prev.every((x, i) => x === next[i]) ? prev : next));
  }, []);


  const makeFromChosen = () => {
    if (!owner || !built.centers || chosen.length < 2) return;
    const id = newCircleId();
    people.edit(makeCircle(people.arrangement!, chosen, built.centers, MAP_WORDS.newCircle, id));
    // An event handler, not a frame or a timer: the picked persons are let go.
    setNodes((ns) => ns.map((n) => (n.selected ? { ...n, selected: false } : n)));
    setPicked(id);
    setFresh(id);
    setPickMode(false);
  };

  const hats = orderHats(map.hats);
  const pickedCircle = built.circles.find((g) => g.id === picked) ?? null;

  // ======== THE DOCK (component.dock; plan e4390f7c §2.7, owner D6 + K2B) ========
  const canvasZoom = useCanvasZoom();
  // the first frame: inside the chrome (React Flow's own fitView knows nothing of the Dock)
  useFirstFitInsideChrome(0.15, { maxZoom: 1.1 });
  const { ref: coDock } = useCopresenceTarget("ui:people.map-dock", "Map tools");
  const { ref: coZoom } = useCopresenceTarget("ui:people.map-zoom", "Zoom");
  const { ref: coPick } = useCopresenceTarget("ui:people.map-pick", "Pick several");
  const { ref: coMakeCircle } = useCopresenceTarget("ui:people.make-circle", "Make a circle");
  // PICK SEVERAL (the touch way to a pick, D12): the map's own — see onNodesChange and onNodeClick
  useEffect(() => { if (!owner) setPickMode(false); }, [owner]);
  /** A tap in Pick several: the person goes into the pick or out of it (documented API: setNodes). */
  const togglePick = useCallback(
    (id: string) => setNodes((ns) => ns.map((n) => (n.id === id ? { ...n, selected: !n.selected } : n))),
    [],
  );
  const pickItem: DockItem = {
    id: "pick", icon: CheckCheck, active: pickMode, memberRef: coPick,
    label: pickMode ? "Pick several — on: a tap adds or removes a person; tap here to stop"
      : "Pick several — a tap adds or removes a person instead of opening them",
    onSelect: () => setPickMode((on) => !on),
  };
  // ---- D11: on a narrow map the view panel is the Dock's Map options tool (its choices open in the
  // line), so the first fit has the map's whole height — never a panel over a third of it
  const [narrow, setNarrow] = useState(false);
  useEffect(() => {
    const el = surfaceRef.current;
    if (!el) return undefined;
    const put = () => setNarrow(el.clientWidth > 0 && el.clientWidth < NARROW_MAP);
    put();
    if (typeof ResizeObserver === "undefined") return undefined;
    const ro = new ResizeObserver(put);
    ro.observe(el);
    return () => ro.disconnect();
  }, [surfaceRef]);
  const { ref: coMap } = useCopresenceTarget("ui:people.map-options", "Map options");
  const { ref: coView } = useCopresenceTarget("ui:people.map-view", "Roles or People");
  const { ref: coPlace } = useCopresenceTarget("ui:people.place-audience", "Place an existing audience");
  const { ref: coUnlock } = useCopresenceTarget("ui:people.map-unlock", "Unlock to see your circles");
  const { ref: coCircleName } = useCopresenceTarget("ui:people.circle-name", "Circle name");
  const { ref: coCircleRemove } = useCopresenceTarget("ui:people.circle-remove", "Remove from the map");
  // the audiences okuro knows that are not on the map yet (the panel's PlaceAudience reads the same)
  const placeQ = useQuery({ queryKey: ["target-groups", "placeable"], queryFn: () => targetGroupsApi.list(), staleTime: 30_000,
    enabled: narrow && owner });
  const onMap = new Set(built.circles.map((c) => c.id));
  const placeable = (placeQ.data?.groups ?? []).filter((g) => !onMap.has(g.id));
  const acting = hats.find((h) => h.id === actAs) ?? null;
  const roleWords = `solid: ${TERMS.channel.toLowerCase()} · dotted: ${TERMS.relation.toLowerCase()} · click a hat to act as it`;
  const ALL = "all-hats";
  const mapOpen = (level: string | null): DockLevel => {
    if (level === "map:view") {
      return { kind: "values", closeOnAnswer: true, onPick: (v) => setView(v as MapView), values: [
        { id: "roles", label: MAP_WORDS.view.roles, selected: view === "roles" },
        { id: "people", label: MAP_WORDS.view.people, selected: view === "people" },
      ] };
    }
    if (level === "map:actas") {
      return { kind: "values", closeOnAnswer: true, onPick: (v) => setActAs(v === ALL ? null : v), values: [
        { id: ALL, label: "All my hats", selected: !actAs },
        ...hats.map((h) => ({ id: h.id, label: ownerHatText(h), selected: actAs === h.id })),
      ] };
    }
    if (level === "map:audience") {
      return { kind: "values", closeOnAnswer: true,
        values: placeable.map((g) => ({ id: g.id, label: g.name, count: g.member_count })),
        onPick: (id) => {
          const g = placeable.find((x) => x.id === id);
          if (!g || !people?.arrangement || !built.centers) return;
          people.edit(placeAudience(people.arrangement, { id: g.id, name: g.name, member_ids: g.member_ids ?? [] }, built.centers));
          setPicked(g.id);
        } };
    }
    return { kind: "items", items: [
      { id: "map:view", icon: view === "people" ? Users : Network, memberRef: coView, open: mapOpen,
        label: `Roles or People — ${view === "people" ? MAP_WORDS.view.people : MAP_WORDS.view.roles}` },
      ...(!peopleView ? [{ id: "map:actas", icon: UserCog, active: !!actAs, open: mapOpen,
        label: `Act as — ${acting ? ownerHatText(acting) : "all my hats"}` }] : []),
      ...(owner ? [{ id: "map:audience", icon: UsersRound, memberRef: coPlace, open: mapOpen, disabled: !placeable.length,
        label: placeable.length ? MAP_WORDS.placeAudience : MAP_WORDS.placeAudienceNone }] : []),
      ...(peopleView && !owner ? [{ id: "map:unlock", icon: Lock, memberRef: coUnlock, closeOnAnswer: true, onSelect: requestUnlock,
        label: `${MAP_WORDS.unlockForCircles} — ${MAP_WORDS.unlockForCirclesWhy}` }] : []),
    ] };
  };
  const mapItem: DockItem = { id: "map", icon: SlidersHorizontal, memberRef: coMap, open: mapOpen,
    label: `Map options — ${peopleView ? MAP_WORDS.peopleLegend : roleWords}` };
  // a failed save, said where the panel would have said it
  const dockToast = useDockToast();
  const saveState = people?.saveState;
  useEffect(() => {
    if (!narrow) return;
    if (saveState === "not-saved") dockToast(`${MAP_WORDS.notSaved} — ${MAP_WORDS.notSavedWhy}`);
    else if (saveState === "reloaded") dockToast(`${MAP_WORDS.reloaded} — ${MAP_WORDS.reloadedWhy}`);
  }, [narrow, saveState, dockToast]);

  // home: Pick several (the owner's People view), then the view tools — Map options on a narrow map,
  // zoom (a tool in the Dock, owner K2B, never the canvas corner)
  const groups: DockGroup[] = [
    ...(owner ? [{ id: "tools" as const, items: [pickItem] }] : []),
    { id: "view", items: [...(narrow ? [mapItem] : []), dockZoomItem({ ...canvasZoom, memberRef: coZoom })] },
  ];
  /** Let the picked persons go (an event handler: never a frame or a timer). */
  const letGo = useCallback(
    () => setNodes((ns) => (ns.some((n) => n.selected) ? ns.map((n) => (n.selected ? { ...n, selected: false } : n)) : ns)),
    [],
  );
  /** Esc: the pick goes and Pick several ends. */
  const leave = useCallback(() => { letGo(); setPickMode(false); }, [letGo]);
  // two or more persons picked: the whole bar at the box they share, holding Make a circle — placed by
  // the graph editors' one hook, so a pan keeps the pick and the bar follows it, home only while the
  // picked people are out of sight, Esc deselects. Only two or more are handed over: one picked person
  // is no element of this Dock (no outline, no camera move; D7 — nobody is dimmed)
  const kbdArmed = usePaneKeyboardArmed();
  const pickIds = useMemo(() => (owner && chosen.length >= 2 ? chosen.map(personNodeId) : []), [owner, chosen]);
  const target = useGraphDock(surfaceRef, { nodes: pickIds }, { onClear: leave, armed: kbdArmed });
  // Esc with Pick several on and fewer than two picked ends the mode, and lets a circle the Dock holds go
  // (two or more people: useGraphDock's Esc); a field keeps its own Esc
  const circleAtDock = narrow && !!pickedCircle;
  useEffect(() => {
    if (!kbdArmed || pickIds.length || !(pickMode || circleAtDock)) return undefined;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      const t = e.target as HTMLElement | null;
      if (t?.closest?.("input, textarea, select, [contenteditable='true']")) return;
      leave();
      setPicked(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [pickMode, circleAtDock, pickIds.length, kbdArmed, leave]);
  // a picked circle on a narrow map: the Dock at its name chip, holding Rename and Remove (the panel's tools)
  const [circleDraft, setCircleDraft] = useState("");
  const circleId = circleAtDock ? pickedCircle!.id : null;
  const circleAnchor = useMemo<DockAnchor | null>(() => (circleId ? {
    getBoundingClientRect: () => {
      const node = [...(surfaceRef.current?.querySelectorAll<HTMLElement>(".react-flow__node") ?? [])]
        .find((n) => n.dataset.id === circleNodeId(circleId));
      return node?.querySelector<HTMLElement>(`.${CHIP_CLASS}`)?.getBoundingClientRect() ?? new DOMRect();
    },
  } : null), [circleId, surfaceRef]);
  const circleSelection: DockSelection | null = circleAnchor && pickedCircle && people?.arrangement ? {
    key: `circle:${pickedCircle.id}`, element: circleAnchor, onClear: () => setPicked(null),
    items: [
      { id: "circle:rename", icon: Pencil, memberRef: coCircleName, label: `${MAP_WORDS.circleName} — ${pickedCircle.name}`,
        onSelect: () => setCircleDraft(pickedCircle.name),
        open: () => ({ kind: "search", value: circleDraft, placeholder: pickedCircle.name, label: MAP_WORDS.circleName,
          onChange: setCircleDraft,
          onSubmit: (v) => {
            const clean = v.trim();
            if (clean && clean !== pickedCircle.name && people.arrangement) people.edit(renameCircle(people.arrangement, pickedCircle.id, clean));
          } }) },
      { id: "circle:remove", icon: Trash2, memberRef: coCircleRemove, label: `${MAP_WORDS.removeCircle} — ${MAP_WORDS.removeCircleWhy}`,
        onSelect: () => {
          if (people.arrangement) people.edit(removeCircle(people.arrangement, pickedCircle.id));
          setPicked(null);
        } },
    ],
  } : null;
  const selection: DockSelection | null = target?.kind === "nodes"
    ? {
        key: target.key,
        element: target.element,
        onClear: letGo,
        items: [{
          id: "make-circle", icon: CircleDashed, primary: true, badge: chosen.length, memberRef: coMakeCircle,
          label: `${MAP_WORDS.makeCircle} — ${MAP_WORDS.selected(chosen.length)}`, onSelect: makeFromChosen,
        }],
      }
    : circleSelection;

  return (
    <>
    <ReactFlow
      colorMode={colorMode}
      nodes={nodes}
      edges={built.edges}
      nodeTypes={nodeTypes}
      edgeTypes={edgeTypes}
      onNodesChange={onNodesChange}
      onNodeDragStart={onDragStart}
      onSelectionDragStart={onDragStart}
      onNodeDragStop={(_, node, moved) => onDragStop(moved.length ? moved : [node])}
      onSelectionDragStop={(_, moved) => onDragStop(moved)}
      // xyflow's Backspace would take picked persons off the canvas with no save (W4 review m1).
      deleteKeyCode={null}
      onSelectionChange={onSelectionChange}
      onNodeClick={(_, node) => {
        // Pick several: the tap puts the person into the pick or takes them out; no peek
        if (pickMode && node.type === "person") {
          togglePick(node.id);
          return;
        }
        mapNodeClick(node, {
          actAs,
          setActAs,
          onSelectPerson,
          onSelectYou,
          onSelectCircle: (id) => {
            setPicked((p) => (p === id ? null : id));
            setFresh(null);
          },
        });
      }}
      onPaneClick={() => {
        onSelectPerson(null);
        setPicked(null);
        // Pick several: React Flow's own reset is not applied (onNodesChange), so the empty tap lets go here
        if (pickMode) letGo();
      }}
      // no fitView here: the first fit is useFirstFitInsideChrome's, inside the chrome — on a phone with
      // the whole height, since the view panel is the Dock's Map options there (D11)
      minZoom={0.25}
      maxZoom={1.8}
      nodesConnectable={false}
      // Selection exists for one thing: picking persons for a circle (People view, owner).
      elementsSelectable={owner}
      multiSelectionKeyCode="Shift"
      proOptions={{ hideAttribution: true }}
    >
      <Background gap={28} size={1} color="var(--color-border)" />
      {!narrow && (
      <Panel position="top-left" className="!m-2">
        <div className="flex w-64 flex-col gap-1.5 rounded-md border border-border bg-surface p-2 shadow-sm">
          <MapViewSwitch value={view} onChange={setView} />
          {peopleView ? (
            <PeoplePanel
              owner={owner}
              circles={built.circles}
              picked={pickedCircle}
              focusName={!!pickedCircle && pickedCircle.id === fresh}
              saveState={people.saveState}
              onRename={(id, name) => people.arrangement && people.edit(renameCircle(people.arrangement, id, name))}
              onRemove={(id) => {
                if (people.arrangement) people.edit(removeCircle(people.arrangement, id));
                setPicked(null);
              }}
              onPlace={(audience) => {
                if (!people.arrangement || !built.centers) return;
                people.edit(placeAudience(people.arrangement, audience, built.centers));
                setPicked(audience.id);
              }}
            />
          ) : (
            <>
              <span className="text-2xs font-medium text-fg-muted">Act as</span>
              <Choice
                value={actAs ?? ""}
                onChange={(v) => setActAs(v || null)}
                options={hats.map((h) => ({ value: h.id, label: ownerHatText(h) }))}
                noneLabel="All my hats"
                ariaLabel="Act as hat"
              />
              <span className="text-3xs text-fg-subtle">
                Solid: {TERMS.channel.toLowerCase()} · dotted: {TERMS.relation.toLowerCase()} · click a hat to act as it
                {map.channels.length > LABEL_ALL_MAX && " · labels show for the acting hat, the selected person, or on hover"}
              </span>
            </>
          )}
        </div>
      </Panel>
      )}
      {!peopleView && map.hats.length === 0 && (
        <Panel position="top-center" className="!mt-2">
          <div className="rounded-md border border-border bg-surface px-3 py-2 text-2xs text-fg-muted shadow-sm">
            No owner hats yet — add your roles in HATS to draw channels.
          </div>
        </Panel>
      )}
    </ReactFlow>
    {/* the Dock lives beside the canvas in the map's box (a sibling of React Flow's element,
        so its home slot is the canvas inset every Fit keeps clear) */}
    <Dock id="people-map" label="Map tools" containerRef={surfaceRef} groups={groups} selection={selection}
      rootRef={coDock} canvasOverlay />
    </>
  );
}

export function RoleMapView({
  view: viewProp,
  onViewChange,
  actAs,
  setActAs,
  selectedPersonId,
  onSelectPerson,
  onSelectYou,
  onGoToHats,
  onGoToDirectory,
  side,
}: {
  /** Roles · People — the page holds it beside actAs; absent, MAP holds its own. */
  view?: MapView;
  onViewChange?: (v: MapView) => void;
  actAs: string | null;
  setActAs: (id: string | null) => void;
  selectedPersonId: string | null;
  onSelectPerson: (id: string | null) => void;
  /** The centre node: open the owner's You peek (the page owns the selection). */
  onSelectYou: () => void;
  onGoToHats: () => void;
  onGoToDirectory: () => void;
  /** The Person 360 panel, rendered beside the canvas by the page. */
  side?: ReactNode;
}) {
  const q = useRoleMap(actAs);
  // Roles stays the default (R4 Q5); which view is open is not stored anywhere.
  const [localView, setLocalView] = useState<MapView>("roles");
  const view = viewProp ?? localView;
  const setView = onViewChange ?? setLocalView;
  const { unlocked } = useOwnerSession();
  // Read whenever MAP is open and unlocked, so the People view mounts hydrated.
  const arrangement = useArrangement(true);
  const ownerMap = q.data && q.data.level === "owner" ? q.data : null;
  const mapRef = useRef<HTMLDivElement | null>(null);

  const people: PeopleState | null =
    view === "people"
      ? {
          owner: unlocked,
          arrangement: unlocked ? (arrangement.layout ?? null) : null,
          activity: ownerMap?.activity ?? null,
          edit: arrangement.edit,
          saveState: arrangement.saveState,
        }
      : null;

  let body: ReactNode;
  if (q.isLoading) body = <Loading label="Drawing your map…" className="h-full" />;
  else if (q.isError || !q.data) {
    body = (
      <div className="p-4">
        <ErrorBox what="the map" error={q.error} onRetry={() => q.refetch()} />
      </div>
    );
  } else if (q.data.hats.length === 0 && q.data.persons.length === 0) {
    body = (
      <div className="flex h-full items-center justify-center p-6">
        <EmptyState
          icon={<Orbit className="h-10 w-10" />}
          title="Your map is empty"
          description="Start with your own roles in HATS, then give people channels from DIRECTORY. The map draws itself from both."
          action={
            <div className="flex gap-2">
              <Button size="sm" onClick={onGoToHats}>
                Go to HATS
              </Button>
              <Button size="sm" variant="outline" onClick={onGoToDirectory}>
                Go to DIRECTORY
              </Button>
            </div>
          }
        />
      </div>
    );
  } else if (view === "people" && unlocked && arrangement.query.isLoading) {
    // Hydrate before mount (R4 §5): the People view never draws a ring it then rearranges.
    body = <Loading label={MAP_WORDS.loading} className="h-full" />;
  } else if (view === "people" && unlocked && arrangement.query.isError) {
    body = (
      <div className="p-4">
        <ErrorBox what={MAP_WORDS.yourCircles} error={arrangement.query.error} onRetry={() => arrangement.query.refetch()} />
      </div>
    );
  } else {
    body = (
      <ReactFlowProvider>
        <MapCanvas
          surfaceRef={mapRef}
          map={q.data}
          view={view}
          setView={setView}
          people={people}
          actAs={actAs}
          setActAs={setActAs}
          selectedPersonId={selectedPersonId}
          onSelectPerson={onSelectPerson}
          onSelectYou={onSelectYou}
        />
      </ReactFlowProvider>
    );
  }

  return (
    // `.sh-bounded` = the frame's leaf box (globals.css). `h-full` resolves to
    // CONTENT height inside `.c-panes` (an auto grid row), so an open 360 grew
    // the leaf past the window (measured 1091px in a 784px box). On a phone the
    // box flows, so the canvas keeps a height of its own.
    // a canvas: it fills the frame to the window's bottom (shell.css)
    <div className="@container sh-bounded flex min-h-0 overflow-hidden" data-fills-frame="">
      <div
        ref={mapRef}
        className="relative min-h-[calc(var(--sh-leaf-height,100dvh)*0.8)] min-w-0 flex-1"
        data-testid="people-ng-map"
      >
        {body}
      </div>
      {side}
    </div>
  );
}
