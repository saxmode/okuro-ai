// SPDX-License-Identifier: Apache-2.0
/**
 * The small perspective math ONE projector serves: the camera room (image
 * control) and the shot previews (video library) both draw through `project`,
 * and the room's drags go back through `rayPlane`. No library: a fixed viewer
 * looking at the room from the front, a few vector products.
 *
 * Room frame: the subject at the origin FACING +z (toward the viewer), y up.
 * The subject's own right is therefore -x (a person facing you has their right
 * on your left); side 90 = the camera stands there. That is the one convention
 * of `okuro.inference.camera`: subject-relative, 0 = in front of the face.
 */
export type V3 = [number, number, number];

const sub = (a: V3, b: V3): V3 => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const dot = (a: V3, b: V3) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross = (a: V3, b: V3): V3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const norm = (a: V3): V3 => { const l = Math.hypot(...a) || 1; return [a[0] / l, a[1] / l, a[2] / l]; };

export interface Viewer { eye: V3; fwd: V3; right: V3; up: V3; f: number; cx: number; cy: number }

/** A viewer at `eye` looking at `target`; `f` = focal length in px, (cx, cy) the screen centre. */
export function viewer(eye: V3, target: V3, f: number, cx: number, cy: number): Viewer {
  const fwd = norm(sub(target, eye));
  const right = norm(cross(fwd, [0, 1, 0]));
  const up = cross(right, fwd);
  return { eye, fwd, right, up, f, cx, cy };
}

/** World point -> screen px, and its depth (> 0 = in front of the viewer). */
export function project(v: Viewer, p: V3): { x: number; y: number; depth: number } {
  const d = sub(p, v.eye);
  const depth = dot(d, v.fwd);
  const k = v.f / (depth || 1e-6);
  return { x: v.cx + dot(d, v.right) * k, y: v.cy - dot(d, v.up) * k, depth };
}

/** The point where the ray through screen (sx, sy) meets the plane (point p0, normal n); null if parallel/behind. */
export function rayPlane(v: Viewer, sx: number, sy: number, p0: V3, n: V3): V3 | null {
  const a = (sx - v.cx) / v.f;
  const b = -(sy - v.cy) / v.f;
  const dir: V3 = [
    v.fwd[0] + a * v.right[0] + b * v.up[0],
    v.fwd[1] + a * v.right[1] + b * v.up[1],
    v.fwd[2] + a * v.right[2] + b * v.up[2],
  ];
  const den = dot(dir, n);
  if (Math.abs(den) < 1e-9) return null;
  const t = dot(sub(p0, v.eye), n) / den;
  if (t <= 0) return null;
  return [v.eye[0] + dir[0] * t, v.eye[1] + dir[1] * t, v.eye[2] + dir[2] * t];
}

// --- the camera's place in the room, from the three things a person sets -----------------

/** Shot-size ladder, far to close, and the distance it stands at in room units (the room is +-4). */
export const SIZE_IDS = ["ews", "ws", "fs", "ms", "mcu", "cu", "ecu"] as const;
export const SIZE_RADIUS: Record<(typeof SIZE_IDS)[number], number> = { ews: 3.9, ws: 3.3, fs: 2.8, ms: 2.3, mcu: 1.9, cu: 1.5, ecu: 1.1 };
/** The distance of any size id the server names (the middle rung for one this page does not know). */
export const radiusOf = (id: string): number => (SIZE_RADIUS as Record<string, number>)[id] ?? SIZE_RADIUS.ms;
const rad = (deg: number) => (deg * Math.PI) / 180;
const deg = (r: number) => (r * 180) / Math.PI;
export const AIM_Y = 0.8;           // the camera looks at the subject's chest

/** Camera position for side (deg), height (deg of elevation), distance (room units). */
export function cameraPos(side: number, height: number, radius: number): V3 {
  const h = radius * Math.cos(rad(height));
  // side 90 = the subject's own right = -x, as the subject faces +z
  return [-h * Math.sin(rad(side)), AIM_Y + radius * Math.sin(rad(height)), h * Math.cos(rad(side))];
}

/** The ground point under the camera. */
export function groundOf(p: V3): V3 { return [p[0], 0, p[2]]; }

/** side (0..359) from a ground point. */
export function sideFromGround(g: V3): number {
  return ((Math.round(deg(Math.atan2(-g[0], g[2]))) % 360) + 360) % 360;
}

/** The nearest rung of the size ladder for a distance from the subject. */
export function sizeFromRadius(r: number): string {
  return SIZE_IDS.reduce<string>((best, id) => (Math.abs(SIZE_RADIUS[id] - r) < Math.abs(radiusOf(best) - r) ? id : best), SIZE_IDS[3]);
}

/** Elevation (deg, clamped -30..90) of a point seen from the subject's aim. */
export function heightFromPoint(p: V3): number {
  const h = Math.hypot(p[0], p[2]);
  return Math.max(-30, Math.min(90, Math.round(deg(Math.atan2(p[1] - AIM_Y, h)))));
}

/** The default viewer of the room: front, a little right, above. */
export function roomViewer(width: number, height: number): Viewer {
  return viewer([2.6, 3.4, 8.2], [0, 0.6, 0], Math.min(width, height) * 1.55, width / 2, height * 0.56);
}
