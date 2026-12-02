/**
 * MAP › People — the People view's geometry and its saved arrangement, pure
 * (no React, no timers). PEOPLE-PORT W4 (R4 §4): the v1 People graph's ring
 * and circles, ported into the ONE MAP canvas.
 *
 * GEOMETRY. The owner at (0, 0); persons on ONE ring, evenly spaced from the
 * top (−π/2), its radius growing mildly with N — v1's `layoutRadial`. A person
 * the owner placed sits where they were placed.
 *
 * KEYS. The arrangement is keyed by BARE person ids, and a position is the
 * top-left of a 96-px node, both exactly as the v1 page stored them, so an
 * arrangement v1 saved comes back (memory 92806b4a, R4 Q1). The node ids on
 * the canvas are `person:<id>`; this module is the only place that converts.
 *
 * CIRCLES are target groups with geometry: a STORED centre and radius, never
 * derived from where the members happen to be (memory: deriving them broke
 * drift, clicks and drop zones). A person sits in one circle at most.
 *
 * DRAG SAFETY (R4 §4, binding). `mergeNodes` is the ONE way built nodes reach
 * the canvas: a node being dragged is left alone, an unchanged node keeps its
 * object, and xyflow's own `selected` is carried over — selection never
 * round-trips through this module. Nothing here runs on a timer or a frame.
 */

import type { Node, NodeChange } from "@xyflow/react";
import type { LayoutCircle, LayoutPoint, PeopleLayoutWrite } from "@/lib/people-ng-owner-api";

export type Point = LayoutPoint;
export type Circle = LayoutCircle;
export type Arrangement = PeopleLayoutWrite;

/** A person node on the NG canvas is 88 px (h-22 w-22). */
export const PERSON_R = 44;
/** v1 stored the top-left of its 96-px person node: centre = stored + 48. */
export const STORED_HALF = 48;
/** v1's DEFAULT_GROUP_RADIUS: a new circle's radius, also its drop zone. */
export const CIRCLE_R = 200;
/** Where members sit around a circle's centre when okuro places them (v1's ORBIT_RADIUS). */
export const ORBIT_R = 95;
/** Centre-to-centre room one member needs on the orbit: an 88-px node and a gap. */
const MEMBER_GAP = 2 * PERSON_R + 12;
/** v1's GROUP_GEOM_VERSION: centres are CENTRE coordinates. */
export const GEOM_VERSION = 3;

const TOP = -Math.PI / 2;
const TAU = 2 * Math.PI;

export const personNodeId = (id: string) => `person:${id}`;
export const circleNodeId = (id: string) => `circle:${id}`;
export const bareId = (nodeId: string) => nodeId.slice(nodeId.indexOf(":") + 1);

// ── the ring ────────────────────────────────────────────────────────────

/** v1 `layoutRadial`: 160 for one person, 220 + 18 per person past four, at most 420. */
export function ringRadius(n: number): number {
  return n <= 1 ? 160 : Math.min(420, 220 + Math.max(0, n - 4) * 18);
}

/** Every person's ring slot (a CENTRE), in the order given, from the top, clockwise. */
export function ringCenters(ids: readonly string[]): Map<string, Point> {
  const r = ringRadius(ids.length);
  const out = new Map<string, Point>();
  ids.forEach((id, i) => {
    const a = TOP + (TAU * i) / Math.max(1, ids.length);
    out.set(id, { x: Math.cos(a) * r, y: Math.sin(a) * r });
  });
  return out;
}

export const centerOfStored = (p: Point): Point => ({ x: p.x + STORED_HALF, y: p.y + STORED_HALF });
export const storedOfCenter = (c: Point): Point => ({ x: c.x - STORED_HALF, y: c.y - STORED_HALF });
/** xyflow's position for a person node is its top-left. */
export const topLeftOf = (c: Point): Point => ({ x: c.x - PERSON_R, y: c.y - PERSON_R });
export const centerOfTopLeft = (p: Point): Point => ({ x: p.x + PERSON_R, y: p.y + PERSON_R });

/** Where each person is: the saved place, else their ring slot. */
export function personCenters(ids: readonly string[], positions: Arrangement["positions"]): Map<string, Point> {
  const ring = ringCenters(ids);
  const out = new Map<string, Point>();
  for (const id of ids) {
    const saved = positions[id];
    out.set(id, saved ? centerOfStored(saved) : ring.get(id)!);
  }
  return out;
}

/**
 * The STORED radius a circle of `n` members needs (W4 review m2): v1's 200,
 * grown so the orbit ring plus a node and a margin stays inside the outline
 * (from 9 members on). Applied when a circle is made or changed, and only
 * ever grown — never derived at render (the stored identity rule).
 */
export function circleRadiusFor(n: number): number {
  return Math.max(CIRCLE_R, orbitRadius(n) + PERSON_R + 16);
}

/** The orbit ring for `n` members: v1's 95, widened so n nodes never touch. */
export function orbitRadius(n: number): number {
  return Math.max(ORBIT_R, (n * MEMBER_GAP) / TAU);
}

/**
 * Member `i` of `n` around a circle's centre: on the orbit ring from the top,
 * clockwise; a single member sits on the top slot, never ON the chip.
 * Deterministic, so placing an audience twice draws the same picture.
 */
export function orbitSlot(center: Point, i: number, n: number, r: number = orbitRadius(n)): Point {
  const a = TOP + (TAU * i) / Math.max(1, n);
  return { x: center.x + Math.cos(a) * r, y: center.y + Math.sin(a) * r };
}

const SLOT_STEPS = 36;

/**
 * Where a person dropped into a circle sits — the deterministic stand-in for
 * v1's spring (R4 §4, DP09): of 36 slots on the orbit ring, the one nearest
 * the drop point that no other member holds (a member closer than one node
 * plus a gap holds it); a full ring tries the next ring out. Same inputs, same
 * slot.
 */
export function freeOrbitSlot(center: Point, taken: readonly Point[], near: Point): Point {
  const base = orbitRadius(taken.length + 1);
  for (let ring = 0; ring < 8; ring += 1) {
    const r = base + (ring * MEMBER_GAP) / 2;
    let best: Point | null = null;
    let bestD = Infinity;
    for (let i = 0; i < SLOT_STEPS; i += 1) {
      const s = orbitSlot(center, i, SLOT_STEPS, r);
      if (taken.some((t) => Math.hypot(t.x - s.x, t.y - s.y) < MEMBER_GAP * 0.9)) continue;
      const d = Math.hypot(s.x - near.x, s.y - near.y);
      if (d < bestD - 1e-9) {
        best = s;
        bestD = d;
      }
    }
    if (best) return best;
  }
  return near;
}

export function centroid(points: readonly Point[]): Point | null {
  if (points.length === 0) return null;
  return {
    x: points.reduce((s, p) => s + p.x, 0) / points.length,
    y: points.reduce((s, p) => s + p.y, 0) / points.length,
  };
}

/** Drop detection: the circle whose STORED centre and radius contain `point` (first wins). */
export function circleAt(circles: readonly Circle[], point: Point): Circle | null {
  for (const c of circles) {
    if (!c.center) continue;
    if (Math.hypot(point.x - c.center.x, point.y - c.center.y) <= (c.radius ?? CIRCLE_R)) return c;
  }
  return null;
}

export function newCircleId(): string {
  return `g_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
}

// ── the arrangement: one value, one fingerprint ─────────────────────────

/**
 * A key-order-independent identity of the arrangement (v1's guard, R4 §4):
 * the save is skipped when it equals what the server is known to hold, so
 * looking at the map never writes. Membership is a set, so it is sorted.
 */
export function fingerprint(a: Arrangement): string {
  return JSON.stringify({
    positions: Object.keys(a.positions)
      .sort()
      .map((id) => [id, a.positions[id]!.x, a.positions[id]!.y]),
    groups: a.groups.map((g) => [
      g.id,
      g.name,
      [...g.memberIds].sort(),
      g.center ? [g.center.x, g.center.y] : null,
      g.radius ?? null,
      g.geomVersion ?? null,
    ]),
  });
}

/** Every displayed person's place, written as stored; other keys are kept as they are. */
function withCenters(a: Arrangement, centers: ReadonlyMap<string, Point>): Arrangement["positions"] {
  const out = { ...a.positions };
  for (const [id, c] of centers) out[id] = storedOfCenter(c);
  return out;
}

/** Out of every circle the map may change; a derived circle keeps its members (M3). */
function withoutMembers(circles: readonly Circle[], ids: ReadonlySet<string>, keep?: string): Circle[] {
  return circles.map((g) =>
    g.id === keep || g.membersDerived || !g.memberIds.some((m) => ids.has(m))
      ? g
      : { ...g, memberIds: g.memberIds.filter((m) => !ids.has(m)) },
  );
}

/** Just outside a circle's outline, on the ray from its centre through `p`. */
function outsideOf(c: Circle, p: Point): Point {
  const center = c.center!;
  const d = Math.hypot(p.x - center.x, p.y - center.y);
  const [ux, uy] = d < 1e-9 ? [0, -1] : [(p.x - center.x) / d, (p.y - center.y) / d];
  const r = (c.radius ?? CIRCLE_R) + PERSON_R + 16;
  return { x: center.x + ux * r, y: center.y + uy * r };
}

/**
 * Persons dropped at new centres: their circle and their places.
 *
 *   - Dropped inside a circle the map may change (the STORED circle): they
 *     join it (and leave any other such circle), and snap to a free orbit
 *     slot; the circle's stored radius grows to hold them (never shrinks).
 *   - Dropped outside every such circle: they leave the one they were in and
 *     stay where dropped. An emptied circle stays: its centre is its identity
 *     and it is still a drop zone.
 *   - A DERIVED circle (company / role audience, `membersDerived`) neither
 *     takes nor gives members (W4 review M3): a non-member dropped into it
 *     lands just outside its outline; a member keeps its membership wherever
 *     it is dropped, and snaps to a free slot when dropped back inside.
 */
export function dropPersons(a: Arrangement, centers: ReadonlyMap<string, Point>, moved: ReadonlyMap<string, Point>): Arrangement {
  const all = new Map(centers);
  for (const [id, c] of moved) all.set(id, c);
  let groups = a.groups;
  const slotIn = (g: Circle, id: string, c: Point): Point => {
    const taken = g.memberIds
      .filter((m) => m !== id)
      .map((m) => all.get(m))
      .filter((p): p is Point => !!p);
    return freeOrbitSlot(g.center!, taken, c);
  };
  for (const [id, c] of moved) {
    const writable = groups.filter((g) => !g.membersDerived);
    const target = circleAt(writable, c);
    const now = writable.find((g) => g.memberIds.includes(id)) ?? null;
    if ((target?.id ?? null) !== (now?.id ?? null)) {
      groups = groups.map((g) => {
        if (g.id === target?.id) return { ...g, memberIds: [...g.memberIds, id] };
        if (g.id === now?.id) return { ...g, memberIds: g.memberIds.filter((m) => m !== id) };
        return g;
      });
    }
    if (target?.center) {
      const g = groups.find((x) => x.id === target.id)!;
      const slot = slotIn(g, id, c);
      all.set(id, slot);
      const need = Math.max(
        circleRadiusFor(g.memberIds.length),
        Math.hypot(slot.x - g.center!.x, slot.y - g.center!.y) + PERSON_R + 16,
      );
      if ((g.radius ?? CIRCLE_R) < need) groups = groups.map((x) => (x.id === g.id ? { ...x, radius: need } : x));
      continue;
    }
    const fixed = circleAt(groups.filter((g) => g.membersDerived), c);
    if (fixed?.center) all.set(id, fixed.memberIds.includes(id) ? slotIn(fixed, id, c) : outsideOf(fixed, c));
  }
  return { positions: withCenters(a, all), groups };
}

/** A new circle from 2+ persons: centred on them, members on its orbit, out of any other circle. */
export function makeCircle(
  a: Arrangement,
  ids: readonly string[],
  centers: ReadonlyMap<string, Point>,
  name: string,
  id: string,
): Arrangement {
  const members = [...new Set(ids)];
  const center = centroid(members.map((m) => centers.get(m)).filter((p): p is Point => !!p)) ?? { x: 0, y: 0 };
  const placed = new Map(centers);
  members.forEach((m, i) => placed.set(m, orbitSlot(center, i, members.length)));
  return {
    positions: withCenters(a, placed),
    groups: [
      ...withoutMembers(a.groups, new Set(members)),
      { id, name, memberIds: members, center, radius: circleRadiusFor(members.length), geomVersion: GEOM_VERSION },
    ],
  };
}

/** The chip was dragged: the circle's centre moves, and every member by the same delta. */
export function moveCircle(a: Arrangement, circleId: string, to: Point, centers: ReadonlyMap<string, Point>): Arrangement {
  const g = a.groups.find((x) => x.id === circleId);
  if (!g) return a;
  const from = g.center ?? to;
  const dx = to.x - from.x;
  const dy = to.y - from.y;
  const moved = new Map(centers);
  for (const m of g.memberIds) {
    const c = centers.get(m);
    if (c) moved.set(m, { x: c.x + dx, y: c.y + dy });
  }
  return {
    positions: withCenters(a, moved),
    groups: a.groups.map((x) =>
      x.id === circleId ? { ...x, center: to, radius: x.radius ?? CIRCLE_R, geomVersion: GEOM_VERSION } : x,
    ),
  };
}

export function renameCircle(a: Arrangement, circleId: string, name: string): Arrangement {
  const clean = name.trim();
  if (!clean) return a;
  return { ...a, groups: a.groups.map((g) => (g.id === circleId && g.name !== clean ? { ...g, name: clean } : g)) };
}

/** Off the map. The server deletes the audience only when it is nothing but the circle. */
export function removeCircle(a: Arrangement, circleId: string): Arrangement {
  return { ...a, groups: a.groups.filter((g) => g.id !== circleId) };
}

/**
 * An existing audience (a target group without geometry) placed on the map:
 * centred on the members on the map (else the owner's side), members on its
 * orbit, out of any other circle. Members not on the map stay members.
 */
export function placeAudience(
  a: Arrangement,
  audience: { id: string; name: string; member_ids: readonly string[] },
  centers: ReadonlyMap<string, Point>,
): Arrangement {
  const onMap = audience.member_ids.filter((m) => centers.has(m));
  const center =
    centroid(onMap.map((m) => centers.get(m)!)) ?? { x: ringRadius(centers.size) + circleRadiusFor(0) + 80, y: 0 };
  const placed = new Map(centers);
  onMap.forEach((m, i) => placed.set(m, orbitSlot(center, i, onMap.length)));
  return {
    positions: withCenters(a, placed),
    groups: [
      ...withoutMembers(a.groups, new Set(audience.member_ids), audience.id).filter((g) => g.id !== audience.id),
      {
        id: audience.id,
        name: audience.name,
        memberIds: [...audience.member_ids],
        center,
        radius: circleRadiusFor(onMap.length),
        geomVersion: GEOM_VERSION,
      },
    ],
  };
}

// ── a stale save: the owner's change on the fresh document ─────────────

const CIRCLE_FIELDS = ["name", "center", "radius", "geomVersion"] as const;
const same = (x: unknown, y: unknown) => JSON.stringify(x ?? null) === JSON.stringify(y ?? null);
const sameCircle = (x: Circle, y: Circle) =>
  CIRCLE_FIELDS.every((k) => same(x[k], y[k])) && same([...x.memberIds].sort(), [...y.memberIds].sort());

/**
 * A save was refused because the store moved since the page read it (409
 * stale_layout, W4 review M2). Re-apply the owner's change — `mine` against
 * the `base` it was edited from — on the `fresh` document:
 *
 *   positions  a key I changed or added takes my value, one I removed goes;
 *              a key the store lost (an erased or merged person) is not
 *              brought back by a value I did not change;
 *   circles    a field I changed takes my value; membership merges as sets
 *              (fresh + my adds − my removals; a derived circle's members are
 *              always the fresh ones); my new circle is added, my removed one
 *              goes, theirs stays.
 *
 * `conflict` when it cannot be done safely: the same field changed both ways,
 * or a circle I edited was removed elsewhere. The caller then reloads.
 */
export function rebase(base: Arrangement, mine: Arrangement, fresh: Arrangement): { doc: Arrangement; conflict: boolean } {
  let conflict = false;
  const positions = { ...fresh.positions };
  for (const k of new Set([...Object.keys(base.positions), ...Object.keys(mine.positions)])) {
    const b = base.positions[k];
    const m = mine.positions[k];
    if (same(b, m)) continue;
    if (m === undefined) delete positions[k];
    else positions[k] = m;
  }

  const B = new Map(base.groups.map((g) => [g.id, g]));
  const M = new Map(mine.groups.map((g) => [g.id, g]));
  const F = new Set(fresh.groups.map((g) => g.id));
  const groups: Circle[] = [];
  for (const f of fresh.groups) {
    const b = B.get(f.id);
    const m = M.get(f.id);
    if (b && !m) continue; // I removed it
    if (!b || !m) {
      groups.push(m ?? f);
      continue;
    }
    const next: Circle = { ...f };
    for (const k of CIRCLE_FIELDS) {
      if (same(m[k], b[k])) continue;
      if (!same(f[k], b[k]) && !same(f[k], m[k])) conflict = true;
      (next as Record<string, unknown>)[k] = m[k];
    }
    if (!f.membersDerived) {
      const had = new Set(b.memberIds);
      const has = new Set(m.memberIds);
      const added = m.memberIds.filter((x) => !had.has(x));
      const removed = new Set(b.memberIds.filter((x) => !has.has(x)));
      next.memberIds = [...new Set([...f.memberIds, ...added])].filter((x) => !removed.has(x));
    }
    groups.push(next);
  }
  for (const m of mine.groups) {
    if (F.has(m.id)) continue;
    const b = B.get(m.id);
    if (!b) groups.push(m); // my new circle
    else if (!sameCircle(b, m)) conflict = true; // I edited a circle that was removed elsewhere
  }
  return { doc: { positions, groups }, conflict };
}

/**
 * Position changes no drag owns: xyflow's arrow-key moves of selected nodes
 * (W4 review m1). They go through the same write as a drop; a drag's own
 * changes (owned, or `dragging`) do not.
 */
export function keyboardMoves(changes: readonly NodeChange[], dragging: ReadonlySet<string>): { id: string; position: Point }[] {
  return changes.flatMap((ch) =>
    ch.type === "position" && ch.position && !ch.dragging && !dragging.has(ch.id)
      ? [{ id: ch.id, position: ch.position }]
      : [],
  );
}

// ── nodes: the ONE merge, and the chip's delta ──────────────────────────

function sameData(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (!a || !b || typeof a !== "object" || typeof b !== "object") return false;
  const ka = Object.keys(a as object);
  const kb = Object.keys(b as object);
  if (ka.length !== kb.length) return false;
  for (const k of ka) {
    const va = (a as Record<string, unknown>)[k];
    const vb = (b as Record<string, unknown>)[k];
    if (va === vb) continue;
    if (Array.isArray(va) && Array.isArray(vb) && va.length === vb.length && va.every((x, i) => x === vb[i])) continue;
    return false;
  }
  return true;
}

function sameNode(prev: Node, built: Node): boolean {
  return (
    prev.type === built.type &&
    prev.position.x === built.position.x &&
    prev.position.y === built.position.y &&
    prev.draggable === built.draggable &&
    prev.selectable === built.selectable &&
    prev.dragHandle === built.dragHandle &&
    prev.zIndex === built.zIndex &&
    sameData(prev.style, built.style) &&
    sameData(prev.data, built.data)
  );
}

/**
 * THE way built nodes reach the canvas (replaces "setNodes(built)").
 *
 *   - a node being dragged keeps its previous object: the drag owns it;
 *   - a node whose build is unchanged keeps its previous object (identity),
 *     so xyflow re-renders nothing;
 *   - a changed node takes the build, with xyflow's `selected` and
 *     `measured` carried over from the previous object.
 *
 * Returns `prev` itself when nothing changed.
 *
 * WHY A CHANGED NODE TAKES THE BUILT POSITION (and not "prev position for
 * every node"; lead ruling on D1): the position's one home is the
 * arrangement, and `finishDrag` writes a hand placement there BEFORE the drag
 * lets go of the node, so any rebuild sees either a dragging node (skipped)
 * or the written arrangement — never a stale one (people-map.test "D1 pins"
 * (a)–(c)). Keeping prev positions instead would stop okuro's own placements from
 * ever landing: the free orbit slot a drop snaps to, a new circle's members,
 * a placed audience, and the switch between Roles and People.
 */
export function mergeNodes(prev: readonly Node[], built: readonly Node[], dragging: ReadonlySet<string>): Node[] {
  const before = new Map(prev.map((n) => [n.id, n]));
  let changed = prev.length !== built.length;
  const out = built.map((b, i) => {
    const p = before.get(b.id);
    let next: Node;
    if (!p) next = b;
    else if (dragging.has(b.id) || sameNode(p, b)) next = p;
    else {
      next = { ...b };
      if (p.selected !== undefined) next.selected = p.selected;
      if (p.measured !== undefined) next.measured = p.measured;
    }
    if (next !== prev[i]) changed = true;
    return next;
  });
  return changed ? out : (prev as Node[]);
}

export type CircleNodeData = {
  circleId: string;
  name: string;
  radius: number;
  count: number;
  lit: boolean;
  /** A company / role audience: the map cannot change its members (M3). */
  derived: boolean;
};

/**
 * While a circle's chip is dragged, its members move by the same delta in the
 * SAME change batch (R4 §4: the delta inside onNodesChange, no frame loop). A
 * member already in the batch (dragged along with it) is not moved twice.
 */
export function withMemberDeltas(changes: readonly NodeChange[], nodes: readonly Node[], circles: readonly Circle[]): NodeChange[] {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const inBatch = new Set(changes.filter((c) => c.type === "position").map((c) => (c as { id: string }).id));
  const extra: NodeChange[] = [];
  for (const ch of changes) {
    if (ch.type !== "position" || !ch.position) continue;
    const node = byId.get(ch.id);
    if (!node || node.type !== "circle") continue;
    const dx = ch.position.x - node.position.x;
    const dy = ch.position.y - node.position.y;
    if (dx === 0 && dy === 0) continue;
    const circle = circles.find((g) => g.id === (node.data as CircleNodeData).circleId);
    for (const m of circle?.memberIds ?? []) {
      const id = personNodeId(m);
      const member = byId.get(id);
      if (!member || inBatch.has(id)) continue;
      extra.push({
        type: "position",
        id,
        position: { x: member.position.x + dx, y: member.position.y + dy },
        dragging: ch.dragging,
      });
    }
  }
  return extra.length ? [...changes, ...extra] : (changes as NodeChange[]);
}

/** A node and, for a circle, its members: what one drag owns. */
function ownedBy(nodeId: string, circles: readonly Circle[]): string[] {
  const ids = [nodeId];
  if (nodeId.startsWith("circle:")) {
    const g = circles.find((x) => x.id === bareId(nodeId));
    for (const m of g?.memberIds ?? []) ids.push(personNodeId(m));
  }
  return ids;
}

/**
 * Which node ids a drag owns, from one change batch: a position change with
 * `dragging` adds its node (and, for a circle, its members). xyflow's last
 * change (`dragging: false`) does NOT let go — `finishDrag` does, after the
 * arrangement holds the drop (lead ruling on D1).
 */
export function trackDragging(dragging: Set<string>, changes: readonly NodeChange[], circles: readonly Circle[]): void {
  for (const ch of changes) {
    if (ch.type !== "position" || !ch.dragging) continue;
    for (const id of ownedBy(ch.id, circles)) dragging.add(id);
  }
}

/**
 * The end of a drag, in the one order that cannot race (lead ruling on D1):
 * `write` puts the drop into the arrangement FIRST, while the drag still owns
 * its nodes — a rebuild before or during it skips them (mergeNodes) — and only
 * then are they let go, so the first rebuild that may move them already reads
 * the write. They are let go even when the write throws: a node must never
 * stay owned by a dead drag.
 */
export function finishDrag(
  dragging: Set<string>,
  moved: readonly Pick<Node, "id">[],
  circles: readonly Circle[],
  write: () => void,
): void {
  try {
    write();
  } finally {
    for (const n of moved) for (const id of ownedBy(n.id, circles)) dragging.delete(id);
  }
}
