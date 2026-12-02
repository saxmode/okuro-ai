// SPDX-License-Identifier: Apache-2.0
/**
 * The camera control of a CLIP: the shot library (26 starter shots, plain
 * names) with a LOOPED wireframe preview on every card, speed and amount.
 *
 * Every preview is drawn from `poseAt(shot, move, t)` — the same pure function
 * the pose track of a check comes from — through the same projector as the
 * camera room (room.ts). "Zoom" and "Move closer" look alike in words and are
 * not alike on screen (novices confuse them; a loop of each lifted accuracy in
 * CameraBench), so a card never shows without its loop. A clip starts from its
 * picture: the framing is the picture's, the shot is the move.
 */
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { useLoop } from "./use-loop";
import type { CameraReadback, CameraVocab, MoveDraft } from "./camera-state";
import { FOV0, START_Z, poseAt, type Move, type Pose, type Shot } from "./pose";
import { project, viewer, type V3 } from "./room";

const field = "h-8 rounded-md border border-border bg-transparent px-2 text-sm text-fg";
const BADGE_WORD: Record<string, string> = { exact: "exact", close: "close", words: "by words", none: "none" };

const PW = 132;
const PH = 78;
/** plan view of the camera and the subject: drawn from above with the room's projector */
const plan = viewer([0, 9, 0.01], [0, 0, 0], 36, 52, PH / 2);

/** The looped wireframe of one shot at clip time t — pose from `poseAt`, nothing else. */
export function ShotPreview({ shot, move, t }: { shot: Shot; move: Move; t: number }) {
  const p: Pose = poseAt(shot, move, t);
  const cam: V3 = [p.x + p.shake_x, 0, p.z + p.shake_y];
  const subj: V3 = [0, 0, p.subject_z];
  const c = project(plan, cam);
  const s = project(plan, subj);
  // the camera faces -z; yaw > 0 looks left (screen -x in the plan from above)
  const heading = ((p.yaw + 0) * Math.PI) / 180;
  const look = project(plan, [cam[0] - Math.sin(heading) * 1.2, 0, cam[2] - Math.cos(heading) * 1.2]);
  // the little viewfinder: the subject box where the camera sees it
  const dx = subj[0] - cam[0];
  const dz = cam[2] - subj[2];
  const apparent = Math.max(0.05, (START_Z / Math.max(0.4, dz)) * (FOV0 / p.fov));
  const bearing = Math.atan2(-dx, Math.max(0.1, dz)) * (180 / Math.PI) - p.yaw;
  const fx = 104 + Math.max(-1, Math.min(1, bearing / (p.fov * 0.9))) * 22;
  const fy = PH / 2 + Math.max(-1, Math.min(1, (p.pitch / 40) + (p.y / 2))) * -8;
  const w = Math.min(34, 9 * apparent);
  return (
    <svg viewBox={`0 0 ${PW} ${PH}`} className="w-full" role="img" aria-hidden="true" data-slot="shot-preview"
      data-pose={`${p.x.toFixed(2)},${p.z.toFixed(2)},${p.yaw.toFixed(1)},${p.fov.toFixed(1)}`}>
      <g className="text-border" stroke="currentColor" strokeWidth={0.5} fill="none">
        {[-2, -1, 0, 1, 2].map((i) => {
          const a = project(plan, [i, 0, -4]); const b = project(plan, [i, 0, 4]);
          return <line key={i} x1={a.x} y1={a.y} x2={b.x} y2={b.y} />;
        })}
      </g>
      <rect className="stroke-fg fill-transparent" strokeWidth={1} x={s.x - 5} y={s.y - 5} width={10} height={10} />
      <g className="text-accent" stroke="currentColor" strokeWidth={1.2} fill="none" transform={`rotate(${-p.roll} ${c.x} ${c.y})`}>
        <line x1={c.x} y1={c.y} x2={look.x} y2={look.y} />
        <circle cx={c.x} cy={c.y} r={3.5} fill="currentColor" />
      </g>
      <rect className="stroke-border fill-transparent" strokeWidth={0.8} x={80} y={PH / 2 - 17} width={48} height={34} rx={2} />
      <rect className="stroke-accent fill-accent/20" strokeWidth={1} x={fx - w / 2} y={fy - w * 0.8} width={w} height={w * 1.6}
        transform={`rotate(${p.roll} 104 ${PH / 2})`} />
    </svg>
  );
}

/**
 * The shot picker: a grid of looped cards (a radio group), plus real labelled
 * inputs — a Shot dropdown, Speed, Amount — for the same state.
 */
export function ShotLibrary({
  vocab, value, onChange, readback,
}: {
  vocab: CameraVocab;
  value: MoveDraft | null;
  onChange: (next: MoveDraft | null) => void;
  readback?: CameraReadback | null;
}) {
  const t = useLoop();
  const { ref: coShot } = useCopresenceTarget("ui:produce.camera.shot", "Camera shot");
  const { ref: coSpeed } = useCopresenceTarget("ui:produce.camera.speed", "Shot speed");
  const { ref: coAmount } = useCopresenceTarget("ui:produce.camera.amount", "Shot amount");
  const shot = vocab.shots.find((s) => s.id === value?.name) ?? null;

  return (
    <div className="space-y-3" data-slot="shot-library">
      <div className="flex flex-wrap items-end gap-x-4 gap-y-2" role="group" aria-label="Camera move">
        <label className="flex flex-col gap-1 text-xs text-fg-muted">
          Camera shot
          <select ref={coShot} aria-label="Camera shot" className={field} value={value?.name ?? ""}
            onChange={(e) => onChange(e.target.value ? { ...(value ?? {}), name: e.target.value } : null)}>
            <option value="">Auto</option>
            {vocab.shots.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs text-fg-muted">
          Speed
          <select ref={coSpeed} aria-label="Shot speed" className={field} disabled={!value}
            value={value?.speed ?? ""}
            onChange={(e) => value && onChange({ ...value, speed: e.target.value || undefined })}>
            <option value="">The shot's own</option>
            {vocab.speeds.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs text-fg-muted">
          Amount ({Math.round((value?.amount ?? shot?.amount ?? 0.5) * 100)} percent)
          <input ref={coAmount} type="range" min={0} max={100} step={5} aria-label="Shot amount" disabled={!value}
            className="h-8 w-40 accent-accent"
            value={Math.round((value?.amount ?? shot?.amount ?? 0.5) * 100)}
            onChange={(e) => value && onChange({ ...value, amount: Number(e.target.value) / 100 })} />
        </label>
      </div>

      <div role="radiogroup" aria-label="Camera shots" data-okuro-members="[data-shot]"
        className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4">
        {vocab.shots.map((s) => {
          const on = value?.name === s.id;
          const move: Move = on ? { ...value } : { name: s.id };
          return (
            <button
              key={s.id}
              type="button"
              role="radio"
              aria-checked={on}
              data-shot={s.id}
              data-okuro-member="shot"
              onClick={() => onChange(on ? null : { name: s.id })}
              className={`rounded-md border p-2 text-left transition-colors ${on ? "border-accent bg-surface-elevated" : "border-border-subtle bg-surface-subtle hover:border-border"}`}
            >
              <ShotPreview shot={s} move={move} t={t} />
              <span className="block text-sm text-fg">{s.name}</span>
              <span className="block text-xs text-fg-muted">{s.says}</span>
            </button>
          );
        })}
      </div>

      {shot && (shot.pitfall || shot.feels) && (
        <p className="text-xs text-fg-muted" data-slot="shot-note">
          {shot.feels ? `Feels: ${shot.feels}. ` : ""}{shot.pitfall}
        </p>
      )}
      <p className="text-sm text-fg" aria-live="polite" data-slot="camera-sentence">{readback?.sentence ?? ""}</p>
      {readback && readback.attrs.length > 0 && (
        <ul className="flex flex-wrap gap-x-3 gap-y-1" data-slot="camera-badges" aria-label="How the model takes each setting">
          {readback.attrs.map((a) => (
            <li key={a.attr} className="text-xs text-fg-muted" data-badge={a.badge} title={`${vocab.badges[a.badge] ?? ""} ${a.note}`}>
              <span className="text-fg">{a.attr}</span> {BADGE_WORD[a.badge] ?? a.badge}
              <span className="text-fg-subtle"> · {a.note}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
