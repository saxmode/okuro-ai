// SPDX-License-Identifier: Apache-2.0
/**
 * `poseAt` — the browser twin of `okuro.inference.camera_shots.pose_at`.
 *
 * ONE pure function turns a shot of the library into the camera's pose at clip
 * time t (0..1). The looped wireframe preview of every shot draws from it, and
 * nothing else; the same arithmetic runs in Python (the pose track a check
 * compares against). `pose.test.ts` holds this file to `pose-golden.json`,
 * which the Python tests also hold their side to, so a preview cannot drift.
 *
 * World frame (subject-box widths): the subject at the origin, the camera at
 * (0, 0, START_Z) looking down -z. x = screen right, y = up. yaw > 0 looks
 * left, pitch > 0 looks up, roll > 0 tilts the horizon clockwise.
 */
export interface Atom { move: string; dir: number; w: number; speed?: string }
export interface Shot {
  id: string;
  name: string;
  says: string;
  class: string;
  verb: string;
  atoms: Atom[];
  amount: number;
  speed: string;
  feels: string;
  pitfall: string;
  start: string;
  duration_s: number;
}
/** What a request carries for a clip: a shot id, and what the person changed. */
export interface Move { name: string; amount?: number | null; speed?: string | null; ease?: string | null }
export interface Pose {
  x: number; y: number; z: number; yaw: number; pitch: number; roll: number;
  fov: number; subject_z: number; shake_x: number; shake_y: number;
}

export const START_Z = 3.0;
export const FOV0 = 50.0;
const DOLLY_MAX = 2.0;
const TRUCK_MAX = 1.5;
const PEDESTAL_MAX = 1.0;
const PAN_MAX = 40.0;
const TILT_MAX = 30.0;
const ARC_MAX = 360.0;
const ROLL_MAX = 45.0;
const ZOOM_OCTAVES = 1.5;
const FOLLOW_MAX = 2.0;
const FLY_MAX = 3.0;
const SHAKE_MAX = 0.06;

/** speed word -> [share of the clip the move takes, the ease it runs with] */
const SPEEDS: Record<string, [number, string]> = {
  slow: [1.0, "smooth"], steady: [1.0, "linear"], fast: [0.5, "smooth"], snap: [0.2, "out"],
};
const EASES = ["smooth", "linear", "out"];

export const NEUTRAL: Pose = {
  x: 0, y: 0, z: START_Z, yaw: 0, pitch: 0, roll: 0, fov: FOV0, subject_z: 0, shake_x: 0, shake_y: 0,
};

const clamp01 = (v: number) => Math.max(0, Math.min(1, v));
const round6 = (v: number) => Math.round(v * 1e6) / 1e6;

function progress(u: number, speed: string, ease?: string | null): number {
  const [span, own] = SPEEDS[speed] ?? ([1.0, "linear"] as [number, string]);
  const x = clamp01(u / span);
  const kind = ease && EASES.includes(ease) ? ease : own;
  if (kind === "smooth") return x * x * (3 - 2 * x);
  if (kind === "out") return 1 - (1 - x) ** 3;
  return x;
}

export function poseAt(shot: Shot, move: Move, t: number): Pose {
  const u = clamp01(t);
  const amount = clamp01(move.amount == null ? shot.amount : move.amount);
  const p: Pose = { ...NEUTRAL };
  for (const atom of shot.atoms) {
    const d = atom.dir;
    const a = clamp01(amount * atom.w);
    const speed = move.speed == null ? atom.speed : move.speed;
    const k = a * progress(u, speed || shot.speed, move.ease);
    switch (atom.move) {
      case "shake":
        p.shake_x += a * SHAKE_MAX * Math.sin(2 * Math.PI * 7 * u) + a * SHAKE_MAX * 0.5 * Math.sin(2 * Math.PI * 13 * u);
        p.shake_y += a * SHAKE_MAX * Math.sin(2 * Math.PI * 9 * u);
        break;
      case "dolly": p.z -= d * k * DOLLY_MAX; break;
      case "truck": p.x += d * k * TRUCK_MAX; break;
      case "pedestal": p.y += d * k * PEDESTAL_MAX; break;
      case "pan": p.yaw += d * k * PAN_MAX; break;
      case "tilt": p.pitch += d * k * TILT_MAX; break;
      case "arc": {
        const th = (d * k * ARC_MAX * Math.PI) / 180;
        p.x += START_Z * Math.sin(th);
        p.z += START_Z * Math.cos(th) - START_Z;
        p.yaw += (th * 180) / Math.PI;
        break;
      }
      case "zoom": p.fov *= 2 ** (-d * k * ZOOM_OCTAVES); break;
      case "roll": p.roll += d * k * ROLL_MAX; break;
      case "follow": p.z -= k * FOLLOW_MAX; p.subject_z -= k * FOLLOW_MAX; break;
      case "fly":
        p.z -= k * FLY_MAX;
        p.yaw += 6.0 * a * Math.sin(2 * Math.PI * 1.5 * u);
        p.y += 0.15 * a * Math.sin(2 * Math.PI * 2.0 * u);
        break;
      default: break;     // hold
    }
  }
  (Object.keys(p) as (keyof Pose)[]).forEach((key) => { p[key] = round6(p[key]); });
  return p;
}
