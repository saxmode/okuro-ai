// SPDX-License-Identifier: Apache-2.0
/**
 * The camera control of a PICTURE: a 3D room with drag handles, a viewfinder for
 * where the subject stands, and a real labelled input for every handle — the
 * two are ONE state (`draft`), so a drag moves the inputs and an input moves
 * the room. "Auto" (an absent value) is the translator's call; only what the
 * person touches is sent (camera v1 `set`). Under the controls: the sentence
 * okuro will say, and per attribute a badge (exact / close / by words / none)
 * read from the picked model's Recipe, so nothing is dropped silently.
 *
 * Pure and controlled: the Make page owns the draft and the read-back query.
 */
import { useRef, type PointerEvent as RPointerEvent } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import type { CameraDraft, CameraReadback, CameraVocab } from "./camera-state";
import { REGIONS, regionOf } from "./camera-state";
import {
  AIM_Y, SIZE_IDS, SIZE_RADIUS, cameraPos, radiusOf, groundOf, heightFromPoint, project, rayPlane, roomViewer,
  sideFromGround, sizeFromRadius, type V3,
} from "./room";

const W = 360;
const H = 250;
const BADGE_WORD: Record<string, string> = { exact: "exact", close: "close", words: "by words", none: "none" };
/** how big the subject looks in the viewfinder, by shot size (share of the frame's short side) */
const SIZE_SCALE: Record<string, number> = { ews: 0.12, ws: 0.2, fs: 0.3, ms: 0.4, mcu: 0.52, cu: 0.64, ecu: 0.8 };
const field = "h-8 rounded-md border border-border bg-transparent px-2 text-sm text-fg";

const BOX: V3[] = [[-0.35, 0, -0.25], [0.35, 0, -0.25], [0.35, 0, 0.25], [-0.35, 0, 0.25],
  [-0.35, 1.6, -0.25], [0.35, 1.6, -0.25], [0.35, 1.6, 0.25], [-0.35, 1.6, 0.25]];
const EDGES: [number, number][] = [[0, 1], [1, 2], [2, 3], [3, 0], [4, 5], [5, 6], [6, 7], [7, 4], [0, 4], [1, 5], [2, 6], [3, 7]];

function ringPoints(v: ReturnType<typeof roomViewer>, r: number): string {
  return Array.from({ length: 49 }, (_, i) => {
    const a = (i / 48) * Math.PI * 2;
    const p = project(v, [r * Math.sin(a), 0, r * Math.cos(a)]);
    return `${p.x.toFixed(1)},${p.y.toFixed(1)}`;
  }).join(" ");
}

export function CameraControl({
  vocab, draft, onChange, readback, aspect = 1,
}: {
  vocab: CameraVocab;
  draft: CameraDraft;
  onChange: (next: CameraDraft) => void;
  readback?: CameraReadback | null;
  /** Make's shape as w / h: the viewfinder is drawn in it */
  aspect?: number;
}) {
  const { ref: coSide } = useCopresenceTarget("ui:produce.camera.side", "Camera side in degrees");
  const { ref: coHeight } = useCopresenceTarget("ui:produce.camera.height", "Camera height");
  const { ref: coSize } = useCopresenceTarget("ui:produce.camera.size", "Shot size");
  const { ref: coLens } = useCopresenceTarget("ui:produce.camera.lens", "Lens");
  const { ref: coSubject } = useCopresenceTarget("ui:produce.camera.subject", "Where the subject stands");
  const { ref: coFocus } = useCopresenceTarget("ui:produce.camera.focus", "Focus");
  const { ref: coClear } = useCopresenceTarget("ui:produce.camera.clear", "Clear the camera");

  const roomRef = useRef<SVGSVGElement>(null);
  const finderRef = useRef<SVGSVGElement>(null);
  const drag = useRef<"ground" | "camera" | "subject" | null>(null);
  const view = roomViewer(W, H);

  const side = draft.side ?? 0;
  const height = draft.height ?? 0;
  const sizeId = draft.size ?? "ms";
  const radius = radiusOf(sizeId);
  const cam = cameraPos(side, height, radius);
  const ground = groundOf(cam);
  const camAt = project(view, cam);
  const groundAt = project(view, ground);
  const aimAt = project(view, [0, AIM_Y, 0]);
  const touched = draft.side != null || draft.height != null || draft.size != null;
  const set = (patch: CameraDraft) => onChange({ ...draft, ...patch });

  /** pointer -> the room's own px (the svg is scaled by CSS) */
  function local(e: RPointerEvent, el: SVGSVGElement | null, w: number, h: number): [number, number] {
    const r = el?.getBoundingClientRect();
    const sx = r && r.width ? w / r.width : 1;
    const sy = r && r.height ? h / r.height : 1;
    return [(e.clientX - (r?.left ?? 0)) * sx, (e.clientY - (r?.top ?? 0)) * sy];
  }

  function onRoomMove(e: RPointerEvent<SVGSVGElement>) {
    if (!drag.current || drag.current === "subject") return;
    const [sx, sy] = local(e, roomRef.current, W, H);
    if (drag.current === "ground") {
      const g = rayPlane(view, sx, sy, [0, 0, 0], [0, 1, 0]);
      if (!g) return;
      const flat = Math.hypot(g[0], g[2]) / Math.max(0.2, Math.cos((height * Math.PI) / 180));
      set({ side: sideFromGround(g), size: sizeFromRadius(flat) });
    } else {
      const a = (side * Math.PI) / 180;
      const p = rayPlane(view, sx, sy, [0, 0, 0], [Math.cos(a), 0, Math.sin(a)]);
      if (p) set({ height: heightFromPoint(p) });
    }
  }

  function grab(which: "ground" | "camera" | "subject", e: RPointerEvent) {
    drag.current = which;
    (e.currentTarget as Element).setPointerCapture?.(e.pointerId);
    e.preventDefault();
  }
  // A drag is continuous, the control has steps: when the camera handle is let go the height
  // snaps to the nearest step of the vocabulary, so what the Height select shows is what is
  // sent ("Auto" must never sit beside a request that carries an off-step height).
  const release = () => {
    const was = drag.current;
    drag.current = null;
    if (was === "camera" && draft.height != null && !vocab.height.steps.includes(draft.height)) {
      const h = draft.height;
      const snapped = vocab.height.steps.reduce((best, st) => (Math.abs(st - h) < Math.abs(best - h) ? st : best), vocab.height.steps[0] ?? 0);
      onChange({ ...draft, height: snapped });
    }
  };

  // --- viewfinder: the frame in Make's shape, thirds, the subject you can drag ---
  const fw = aspect >= 1 ? 190 : 190 * aspect;
  const fh = aspect >= 1 ? 190 / aspect : 190;
  const at = draft.subject ?? [0.5, 0.5];
  const sc = (SIZE_SCALE[sizeId] ?? 0.4) * Math.min(fw, fh);
  function onFinderMove(e: RPointerEvent<SVGSVGElement>) {
    if (drag.current !== "subject") return;
    const [sx, sy] = local(e, finderRef.current, fw, fh);
    set({ subject: [Math.round(Math.max(0, Math.min(1, sx / fw)) * 100) / 100, Math.round(Math.max(0, Math.min(1, sy / fh)) * 100) / 100] });
  }

  const subjectValue = draft.subject ? regionOf(draft.subject) : "";

  return (
    <div className="space-y-3" data-slot="camera-control">
      <div className="flex flex-wrap items-start gap-4">
        <svg
          ref={roomRef}
          viewBox={`0 0 ${W} ${H}`}
          className="w-full max-w-[360px] touch-none select-none rounded-md border border-border-subtle bg-surface-subtle"
          role="img"
          aria-label="Camera room: the subject stands in the middle and faces you. Drag the floor handle to turn and move the camera, the camera handle to raise or lower it."
          data-slot="camera-room"
          data-side={draft.side ?? ""}
          data-height={draft.height ?? ""}
          data-size={draft.size ?? ""}
          onPointerMove={onRoomMove}
          onPointerUp={release}
          onPointerCancel={release}
        >
          <g className="text-border" stroke="currentColor" strokeWidth={0.6} fill="none">
            {Array.from({ length: 9 }, (_, i) => i - 4).flatMap((i) => {
              const a = project(view, [i, 0, -4]); const b = project(view, [i, 0, 4]);
              const c = project(view, [-4, 0, i]); const d = project(view, [4, 0, i]);
              return [
                <line key={`x${i}`} x1={a.x} y1={a.y} x2={b.x} y2={b.y} />,
                <line key={`z${i}`} x1={c.x} y1={c.y} x2={d.x} y2={d.y} />,
              ];
            })}
          </g>
          <g className="text-fg-subtle" stroke="currentColor" strokeWidth={0.7} fill="none" strokeDasharray="2 3">
            {SIZE_IDS.map((id) => <polyline key={id} points={ringPoints(view, SIZE_RADIUS[id])} opacity={id === sizeId ? 0 : 0.7} />)}
          </g>
          <polyline className="text-accent" stroke="currentColor" strokeWidth={1.4} fill="none"
            points={ringPoints(view, radius)} opacity={touched ? 1 : 0.4} />
          <g className="text-fg" stroke="currentColor" strokeWidth={1} fill="none">
            {EDGES.map(([i, j]) => {
              const a = project(view, BOX[i]!); const b = project(view, BOX[j]!);
              return <line key={`${i}-${j}`} x1={a.x} y1={a.y} x2={b.x} y2={b.y} />;
            })}
          </g>
          <g className="text-fg-muted" fill="currentColor" fontSize={9} textAnchor="middle">
            {([["front", [0, 0, 0.75]], ["R", [-0.95, 0, 0]], ["L", [0.95, 0, 0]]] as [string, V3][]).map(([t, p]) => {
              const s = project(view, p);
              return <text key={t} x={s.x} y={s.y + 3}>{t}</text>;
            })}
          </g>
          <g className="text-accent" stroke="currentColor" strokeWidth={1.2} opacity={touched ? 1 : 0.45}>
            <line x1={groundAt.x} y1={groundAt.y} x2={camAt.x} y2={camAt.y} strokeDasharray="3 3" />
            <line x1={camAt.x} y1={camAt.y} x2={aimAt.x} y2={aimAt.y} />
            <rect x={camAt.x - 8} y={camAt.y - 5} width={16} height={10} rx={2} fill="none" />
            <circle cx={camAt.x} cy={camAt.y} r={2.5} fill="currentColor" />
          </g>
          <circle data-okuro-skip data-handle="ground" cx={groundAt.x} cy={groundAt.y} r={8}
            className="cursor-grab fill-accent/30 stroke-accent" strokeWidth={1.5} onPointerDown={(e) => grab("ground", e)} />
          <circle data-okuro-skip data-handle="camera" cx={camAt.x} cy={camAt.y} r={9}
            className="cursor-grab fill-transparent stroke-accent" strokeWidth={1.5} onPointerDown={(e) => grab("camera", e)} />
        </svg>

        <svg
          ref={finderRef}
          viewBox={`0 0 ${fw} ${fh}`}
          width={fw}
          height={fh}
          className="touch-none select-none rounded-md border border-border-subtle bg-surface-subtle"
          role="img"
          aria-label="Viewfinder in the shape of the picture. Drag the subject to where it should stand."
          data-slot="camera-viewfinder"
          onPointerMove={onFinderMove}
          onPointerUp={release}
          onPointerCancel={release}
        >
          <g className="text-border" stroke="currentColor" strokeWidth={0.6}>
            {[1, 2].map((i) => (
              <g key={i}>
                <line x1={(fw * i) / 3} y1={0} x2={(fw * i) / 3} y2={fh} />
                <line x1={0} y1={(fh * i) / 3} x2={fw} y2={(fh * i) / 3} />
              </g>
            ))}
          </g>
          <rect data-okuro-skip data-handle="subject" className="cursor-grab fill-accent/20 stroke-accent"
            strokeWidth={1.4} rx={3} x={at[0] * fw - (sc * 0.55) / 2} y={at[1] * fh - sc / 2}
            width={sc * 0.55} height={sc} opacity={draft.subject || draft.size ? 1 : 0.5}
            onPointerDown={(e) => grab("subject", e)} />
        </svg>
      </div>

      <div className="flex flex-wrap items-end gap-x-4 gap-y-2" role="group" aria-label="Camera settings">
        <label className="flex flex-col gap-1 text-xs text-fg-muted">
          Side (degrees)
          <Input
            ref={coSide}
            type="number"
            min={vocab.side.min}
            max={vocab.side.max}
            step={1}
            inputMode="numeric"
            placeholder="Auto"
            aria-label="Side in degrees"
            className="h-8 w-24"
            value={draft.side ?? ""}
            onChange={(e) => {
              const raw = e.target.value;
              const n = Number(raw);
              if (raw === "") { const { side: _drop, ...rest } = draft; onChange(rest); return; }
              if (Number.isFinite(n)) set({ side: ((Math.round(n) % 360) + 360) % 360 });
            }}
          />
        </label>
        <label className="flex flex-col gap-1 text-xs text-fg-muted">
          Height
          <select ref={coHeight} aria-label="Height" className={field} value={draft.height ?? ""}
            onChange={(e) => {
              if (e.target.value === "") { const { height: _drop, ...rest } = draft; onChange(rest); return; }
              set({ height: Number(e.target.value) });
            }}>
            <option value="">Auto</option>
            {draft.height != null && !vocab.height.steps.includes(draft.height)
              ? <option value={draft.height}>{draft.height}°</option> : null}
            {vocab.height.steps.map((h) => <option key={h} value={h}>{vocab.height.names[String(h)] ?? `${h}`}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs text-fg-muted">
          Shot size
          <select ref={coSize} aria-label="Shot size" className={field} value={draft.size ?? ""}
            onChange={(e) => {
              if (e.target.value === "") { const { size: _drop, ...rest } = draft; onChange(rest); return; }
              set({ size: e.target.value });
            }}>
            <option value="">Auto</option>
            {vocab.sizes.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs text-fg-muted">
          Lens
          <select ref={coLens} aria-label="Lens" className={field} value={draft.lens ?? ""}
            onChange={(e) => {
              if (e.target.value === "") { const { lens: _drop, ...rest } = draft; onChange(rest); return; }
              set({ lens: Number(e.target.value) });
            }}>
            <option value="">Auto</option>
            {vocab.lens.steps.map((l) => <option key={l} value={l}>{l} mm</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs text-fg-muted">
          Subject in the frame
          <select ref={coSubject} aria-label="Subject in the frame" className={field} value={subjectValue}
            onChange={(e) => {
              if (e.target.value === "") { const { subject: _drop, ...rest } = draft; onChange(rest); return; }
              set({ subject: REGIONS.find((r) => r.id === e.target.value)?.xy });
            }}>
            <option value="">Auto</option>
            {REGIONS.map((r) => <option key={r.id} value={r.id}>{r.label}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs text-fg-muted">
          Focus
          <select ref={coFocus} aria-label="Focus" className={field} value={draft.focus ?? ""}
            onChange={(e) => {
              if (e.target.value === "") { const { focus: _drop, ...rest } = draft; onChange(rest); return; }
              set({ focus: e.target.value });
            }}>
            <option value="">Auto</option>
            {vocab.focus.map((f) => <option key={f} value={f}>{f === "all" ? "Everything sharp" : "Subject sharp"}</option>)}
          </select>
        </label>
        <Button ref={coClear} variant="ghost" size="sm" onClick={() => onChange({})}>Clear camera</Button>
      </div>

      <div className="space-y-1">
        <p className="text-sm text-fg" aria-live="polite" data-slot="camera-sentence">
          {readback?.sentence ?? ""}
        </p>
        {readback && readback.attrs.length > 0 && (
          <ul className="flex flex-wrap gap-x-3 gap-y-1" data-slot="camera-badges" aria-label="How the model takes each setting">
            {readback.attrs.map((a) => (
              <li key={a.attr} className="text-xs text-fg-muted" data-badge={a.badge} title={`${vocab.badges[a.badge] ?? ""} ${a.note}`}>
                <span className="text-fg">{a.attr.replace("_at", "")}</span>{" "}
                <span className={a.badge === "none" ? "text-warning" : a.badge === "close" ? "text-accent" : ""}>{BADGE_WORD[a.badge] ?? a.badge}</span>
                <span className="text-fg-subtle"> · {a.note}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
