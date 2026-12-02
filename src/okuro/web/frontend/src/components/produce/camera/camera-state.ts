// SPDX-License-Identifier: Apache-2.0
/**
 * Camera v1 on the page: the draft the controls edit, the request it becomes,
 * and the shapes the server answers with. The VOCABULARY (sizes, steps, shots,
 * badge words) comes from GET /api/make/camera — the page carries none of its
 * own, so the server's words and the page's cannot differ.
 */
import type { Shot } from "./pose";

export type Badge = "exact" | "close" | "words" | "none";

export interface CameraVocab {
  v: number;
  sizes: { id: string; name: string; phrase: string }[];
  side: { steps: number[]; min: number; max: number; names: Record<string, string>; frame: string };
  height: { steps: number[]; min: number; max: number; names: Record<string, string> };
  lens: { steps: number[]; min: number; max: number };
  focus: string[];
  speeds: string[];
  badges: Record<Badge, string>;
  shots: Shot[];
}

export interface ReadAttr {
  attr: string;
  requested: unknown;
  sent: unknown;
  badge: Badge;
  note: string;
  text: string | null;
}
export interface CameraReadback {
  sentence: string;
  attrs: ReadAttr[];
  for: string | null;
  has_block: boolean;
}

/** What the person has set on a PICTURE; an absent key is "Auto" (the translator's call). */
export interface CameraDraft {
  size?: string;
  side?: number;
  height?: number;
  lens?: number;
  /** no control of its own yet; kept so a camera set through the API survives Open in Make */
  roll?: number;
  subject?: [number, number];
  focus?: string;
}

/** The video control: a shot of the library and what the person changed about it. */
export interface MoveDraft {
  name: string;
  amount?: number;
  speed?: string;
}

export type CameraRequest =
  | { v: 1; shot: Record<string, unknown>; set: string[] }
  | { v: 1; move: { name: string; amount?: number; speed?: string }; set: string[] };

const ORDER = ["size", "side", "height", "lens", "roll", "subject_at", "focus"] as const;

/** The request a picture draft makes — null while nothing is set (no camera, a request as before). */
export function toShotRequest(d: CameraDraft): CameraRequest | null {
  const shot: Record<string, unknown> = {};
  if (d.size != null) shot.size = d.size;
  if (d.side != null) shot.side = d.side;
  if (d.height != null) shot.height = d.height;
  if (d.lens != null) shot.lens = d.lens;
  if (d.roll != null) shot.roll = d.roll;
  if (d.subject != null) shot.subject_at = d.subject;
  if (d.focus != null) shot.focus = d.focus;
  const set = ORDER.filter((k) => shot[k] !== undefined);
  return set.length ? { v: 1, shot, set: [...set] } : null;
}

export function toMoveRequest(m: MoveDraft | null): CameraRequest | null {
  if (!m) return null;
  return {
    v: 1,
    move: { name: m.name, ...(m.amount != null ? { amount: m.amount } : {}), ...(m.speed != null ? { speed: m.speed } : {}) },
    set: ["move", ...(m.speed != null ? ["speed"] : []), ...(m.amount != null ? ["amount"] : [])],
  };
}

/** The nine places the subject can stand in the frame, with the point each one means. */
export const REGIONS: { id: string; label: string; xy: [number, number] }[] = [
  { id: "left-upper", label: "Upper left", xy: [0.2, 0.2] },
  { id: "centre-upper", label: "Upper centre", xy: [0.5, 0.2] },
  { id: "right-upper", label: "Upper right", xy: [0.8, 0.2] },
  { id: "left-middle", label: "Left third", xy: [0.2, 0.5] },
  { id: "centre-middle", label: "Centred", xy: [0.5, 0.5] },
  { id: "right-middle", label: "Right third", xy: [0.8, 0.5] },
  { id: "left-lower", label: "Lower left", xy: [0.2, 0.8] },
  { id: "centre-lower", label: "Lower centre", xy: [0.5, 0.8] },
  { id: "right-lower", label: "Lower right", xy: [0.8, 0.8] },
];

/** The same split the server uses to say where the subject stands (inference/camera._region). */
export function regionOf(xy: [number, number]): string {
  const col = xy[0] < 0.4 ? "left" : xy[0] > 0.6 ? "right" : "centre";
  const row = xy[1] < 0.4 ? "upper" : xy[1] > 0.6 ? "lower" : "middle";
  return `${col}-${row}`;
}

/** Frame aspect (w / h) of Make's `shape`; anything unknown draws square. */
export function aspectOf(shape?: string): number {
  const s = (shape ?? "").toLowerCase();
  if (/wide|landscape|16/.test(s)) return 16 / 9;
  if (/tall|portrait|9:16|vertical/.test(s)) return 9 / 16;
  return 1;
}

/** What the Camera row of Make holds: the picture draft and the clip's move (the page uses the one that fits). */
export type CameraValue = { draft: CameraDraft; move: MoveDraft | null };
export const NO_CAMERA: CameraValue = { draft: {}, move: null };

/** Which camera control an ability gets: the room for a picture Module, the shot library for ANY
 *  Module whose output is a clip (Film and the first-last-picture Module alike) — decided by what
 *  the Module makes, never by its name. Nothing for a cloud route (it sends only the words) or
 *  an ability that cannot run now. */
export function cameraMediumOf(
  a: { id: string; output?: string | null; runnable?: boolean; cloud?: boolean } | null | undefined,
): "image" | "video" | null {
  if (!a || !a.runnable || a.cloud) return null;
  if (a.id === "draw") return "image";
  return a.id === "film" || a.output === "video" ? "video" : null;
}

/** The control's state for a camera REQUEST: what Open in Make restores from a Made result's prefill
 *  (the inverse of toShotRequest / toMoveRequest). null / absent = the empty camera. */
export function cameraValueOf(req: CameraRequest | null | undefined): CameraValue {
  if (!req) return NO_CAMERA;
  if ("move" in req) {
    const m = req.move;
    return { draft: {}, move: { name: m.name, ...(m.amount != null ? { amount: m.amount } : {}), ...(m.speed != null ? { speed: m.speed } : {}) } };
  }
  const s = req.shot as Record<string, unknown>;
  const num = (k: string) => (typeof s[k] === "number" ? (s[k] as number) : undefined);
  const at = s.subject_at;
  return {
    draft: {
      ...(typeof s.size === "string" ? { size: s.size } : {}),
      ...(num("side") !== undefined ? { side: num("side") } : {}),
      ...(num("height") !== undefined ? { height: num("height") } : {}),
      ...(num("lens") !== undefined ? { lens: num("lens") } : {}),
      ...(num("roll") !== undefined ? { roll: num("roll") } : {}),
      ...(Array.isArray(at) && at.length === 2 ? { subject: [Number(at[0]), Number(at[1])] as [number, number] } : {}),
      ...(typeof s.focus === "string" ? { focus: s.focus } : {}),
    },
    move: null,
  };
}
