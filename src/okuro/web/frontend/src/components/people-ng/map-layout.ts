/**
 * MAP layout — the ecomap's geometry, pure math, no React.
 *
 * Three rings around the origin (PLAN v2 §5):
 *   0  the owner, at (0, 0)
 *   1  the owner's hats, evenly spaced from the top (−π/2), default hat first
 *   2  the persons, on evenly spaced slots. A person reached by channels takes
 *      the FREE SLOT NEAREST the mean angle of those hats, so they sit behind
 *      the hat they are reached through and channel edges stay short instead
 *      of crossing the map (measured: plain order-by-angle packed every reached
 *      person at the top and drew the Advisor's edges across the owner).
 *      Persons with no channel fill the remaining slots clockwise, by name.
 *
 * Deterministic: the same map always yields the same picture, which is what
 * `map-layout.test.ts` holds and what makes the screenshot reproducible.
 */

import type { AgentOwnerHat, MapChannel, MapPerson, OwnerHat } from "@/lib/people-ng-api";

export type Placed = { id: string; x: number; y: number; angle: number };

export type MapLayout = {
  hats: Placed[];
  persons: Placed[];
  hatRadius: number;
  personRadius: number;
};

const TOP = -Math.PI / 2;
const TAU = 2 * Math.PI;

/** Default hat first, then by label — the order ring 1 and every hat list share. */
export function orderHats<T extends Pick<OwnerHat, "is_default" | "label">>(hats: readonly T[]): T[] {
  return [...hats].sort(
    (a, b) => Number(b.is_default) - Number(a.is_default) || a.label.localeCompare(b.label),
  );
}

export function hatRadiusFor(n: number): number {
  return 170 + Math.max(0, n - 6) * 14;
}

export function personRadiusFor(n: number, hatRadius: number): number {
  return Math.min(1100, Math.max(hatRadius + 230, 300 + Math.max(0, n - 8) * 24));
}

/** Angle normalised into [TOP, TOP + 2π) so "from the top, clockwise" sorts. */
function fromTop(a: number): number {
  let x = a;
  while (x < TOP) x += TAU;
  while (x >= TOP + TAU) x -= TAU;
  return x;
}

/** Circular mean of angles; null for an empty list. */
export function meanAngle(angles: readonly number[]): number | null {
  if (angles.length === 0) return null;
  let sx = 0;
  let sy = 0;
  for (const a of angles) {
    sx += Math.cos(a);
    sy += Math.sin(a);
  }
  if (Math.abs(sx) < 1e-9 && Math.abs(sy) < 1e-9) return angles[0] ?? null;
  return Math.atan2(sy, sx);
}

export function layoutRoleMap(input: {
  hats: readonly AgentOwnerHat[];
  persons: readonly MapPerson[];
  channels: readonly MapChannel[];
}): MapLayout {
  const hats = orderHats(input.hats);
  const hatRadius = hatRadiusFor(hats.length);
  const placedHats: Placed[] = hats.map((h, i) => {
    const angle = TOP + (TAU * i) / Math.max(1, hats.length);
    return { id: h.id, angle, x: Math.cos(angle) * hatRadius, y: Math.sin(angle) * hatRadius };
  });
  const hatAngle = new Map(placedHats.map((h) => [h.id, h.angle]));

  const preferred = new Map<string, number | null>();
  for (const p of input.persons) {
    const angles = input.channels
      .filter((c) => c.person_id === p.id && hatAngle.has(c.owner_hat_id))
      .map((c) => hatAngle.get(c.owner_hat_id)!);
    const m = meanAngle(angles);
    preferred.set(p.id, m == null ? null : fromTop(m));
  }

  const n = input.persons.length;
  const personRadius = personRadiusFor(n, hatRadius);
  const slotAngle = (i: number) => TOP + (TAU * i) / Math.max(1, n);
  const free = new Set(Array.from({ length: n }, (_, i) => i));
  const slotOf = new Map<string, number>();

  // Reached persons claim slots in order of their preferred angle (ties by name).
  const reached = input.persons
    .filter((p) => preferred.get(p.id) != null)
    .sort((a, b) => preferred.get(a.id)! - preferred.get(b.id)! || a.display_name.localeCompare(b.display_name));
  for (const p of reached) {
    const want = preferred.get(p.id)!;
    let best = -1;
    let bestDist = Infinity;
    for (const i of free) {
      const d = Math.abs(Math.atan2(Math.sin(slotAngle(i) - want), Math.cos(slotAngle(i) - want)));
      if (d < bestDist - 1e-9 || (Math.abs(d - bestDist) <= 1e-9 && i < best)) {
        best = i;
        bestDist = d;
      }
    }
    free.delete(best);
    slotOf.set(p.id, best);
  }
  // The rest fill what is left, clockwise from the top, by name.
  const rest = input.persons
    .filter((p) => !slotOf.has(p.id))
    .sort((a, b) => a.display_name.localeCompare(b.display_name));
  const left = [...free].sort((a, b) => a - b);
  rest.forEach((p, k) => slotOf.set(p.id, left[k]!));

  const placedPersons: Placed[] = input.persons
    .map((p) => {
      const angle = slotAngle(slotOf.get(p.id)!);
      return { id: p.id, angle, x: Math.cos(angle) * personRadius, y: Math.sin(angle) * personRadius };
    })
    .sort((a, b) => a.angle - b.angle);

  return { hats: placedHats, persons: placedPersons, hatRadius, personRadius };
}

/**
 * Two channels between the same hat and person (different purpose or project)
 * would draw on top of each other. Each gets a perpendicular offset, centred
 * on the straight line: 1 channel → 0; 2 → −g/2, +g/2; 3 → −g, 0, +g.
 */
export function parallelOffsets(
  channels: readonly Pick<MapChannel, "id" | "owner_hat_id" | "person_id">[],
  gap = 40,
): Map<string, number> {
  const groups = new Map<string, string[]>();
  for (const c of channels) {
    const key = `${c.owner_hat_id}→${c.person_id}`;
    const list = groups.get(key) ?? [];
    list.push(c.id);
    groups.set(key, list);
  }
  const out = new Map<string, number>();
  for (const ids of groups.values()) {
    ids.forEach((id, i) => out.set(id, (i - (ids.length - 1) / 2) * gap));
  }
  return out;
}

/**
 * A quadratic curve from s to t bowed by `offset` px perpendicular to the
 * chord, plus the point ON the curve at t = ½ where its label sits.
 */
export function bowedPath(
  sx: number,
  sy: number,
  tx: number,
  ty: number,
  offset: number,
): { d: string; labelX: number; labelY: number } {
  const mx = (sx + tx) / 2;
  const my = (sy + ty) / 2;
  const len = Math.hypot(tx - sx, ty - sy) || 1;
  const nx = -(ty - sy) / len;
  const ny = (tx - sx) / len;
  // The control point sits at 2× the offset so the curve's midpoint lands at 1×.
  const cx = mx + nx * offset * 2;
  const cy = my + ny * offset * 2;
  return {
    d: `M ${sx},${sy} Q ${cx},${cy} ${tx},${ty}`,
    labelX: 0.25 * sx + 0.5 * cx + 0.25 * tx,
    labelY: 0.25 * sy + 0.5 * cy + 0.25 * ty,
  };
}
