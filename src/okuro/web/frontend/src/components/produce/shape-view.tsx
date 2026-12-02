// <!-- AGENT_HEADER
// role: code
// purpose: Shape's preview (okuro-ai-abilities p7) — a made 3D object, shown
//   turning slowly, in plain WebGL (no 3D library: the GLB Shape saves is one
//   mesh of points and triangles). Drag turns it; the wheel or a pinch zooms
//   toward the pointer; right- or shift-drag moves it; a double click puts it
//   back (owner, 2026-10-29: "hard to recognize quality if i don't have the
//   ability to zoom"). `fill` takes the host's whole box instead of a square.
//   Falls back to a line with the triangle count when the browser has no WebGL.
// index: parseGlb | ShapeView
// AGENT_HEADER_END -->
import { useEffect, useRef, useState } from "react";
import { cn } from "@/lib/utils";
import { errorParts } from "@/lib/error-toast";

export interface Mesh {
  positions: Float32Array;
  indices: Uint32Array | null;
}

const COMPONENT_BYTES: Record<number, number> = { 5121: 1, 5123: 2, 5125: 4, 5126: 4 };

/** The first triangle mesh in a GLB (glTF 2.0 binary): its points and triangles. */
export function parseGlb(buf: ArrayBuffer): Mesh | null {
  const dv = new DataView(buf);
  if (buf.byteLength < 20 || dv.getUint32(0, true) !== 0x46546c67) return null; // "glTF"
  const jsonLen = dv.getUint32(12, true);
  const doc = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 20, jsonLen)));
  const binStart = 20 + jsonLen + 8; // after the BIN chunk header
  const prim = doc.meshes?.[0]?.primitives?.[0];
  if (!prim || prim.attributes?.POSITION === undefined) return null;
  const read = (ai: number) => {
    const acc = doc.accessors[ai];
    const view = doc.bufferViews[acc.bufferView];
    const off = binStart + (view.byteOffset ?? 0) + (acc.byteOffset ?? 0);
    const comps = acc.type === "VEC3" ? 3 : 1;
    const n = acc.count * comps;
    const bytes = COMPONENT_BYTES[acc.componentType] ?? 4;
    const src = buf.slice(off, off + n * bytes);
    if (acc.componentType === 5126) return new Float32Array(src);
    if (acc.componentType === 5125) return new Uint32Array(src);
    if (acc.componentType === 5123) return Uint32Array.from(new Uint16Array(src));
    return Uint32Array.from(new Uint8Array(src));
  };
  const positions = read(prim.attributes.POSITION) as Float32Array;
  const indices = prim.indices !== undefined ? (read(prim.indices) as Uint32Array) : null;
  return { positions, indices };
}

/** Flat-shaded triangles, centred and scaled to a ball of radius 0.9 — so no
 *  side of the object ever leaves the view, however it is turned. */
function flatten(mesh: Mesh): { pos: Float32Array; nrm: Float32Array; triangles: number } {
  const p = mesh.positions;
  const idx = mesh.indices ?? Uint32Array.from({ length: p.length / 3 }, (_, i) => i);
  let x0 = Infinity, y0 = Infinity, z0 = Infinity, x1 = -Infinity, y1 = -Infinity, z1 = -Infinity;
  for (let i = 0; i + 2 < p.length; i += 3) {
    const x = p[i]!, y = p[i + 1]!, z = p[i + 2]!;
    x0 = Math.min(x0, x); y0 = Math.min(y0, y); z0 = Math.min(z0, z);
    x1 = Math.max(x1, x); y1 = Math.max(y1, y); z1 = Math.max(z1, z);
  }
  const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2, cz = (z0 + z1) / 2;
  let r2 = 0;
  for (let i = 0; i + 2 < p.length; i += 3) {
    const dx = p[i]! - cx, dy = p[i + 1]! - cy, dz = p[i + 2]! - cz;
    r2 = Math.max(r2, dx * dx + dy * dy + dz * dz);
  }
  const s = 0.9 / Math.max(Math.sqrt(r2), 1e-6);
  const tris = Math.floor(idx.length / 3);
  const pos = new Float32Array(tris * 9);
  const nrm = new Float32Array(tris * 9);
  const v = new Float32Array(9);
  for (let t = 0; t < tris; t++) {
    for (let j = 0; j < 3; j++) {
      const b = idx[t * 3 + j]! * 3;
      v[j * 3] = (p[b]! - cx) * s;
      v[j * 3 + 1] = (p[b + 1]! - cy) * s;
      v[j * 3 + 2] = (p[b + 2]! - cz) * s;
    }
    const ux = v[3]! - v[0]!, uy = v[4]! - v[1]!, uz = v[5]! - v[2]!;
    const wx = v[6]! - v[0]!, wy = v[7]! - v[1]!, wz = v[8]! - v[2]!;
    let nx = uy * wz - uz * wy, ny = uz * wx - ux * wz, nz = ux * wy - uy * wx;
    const len = Math.hypot(nx, ny, nz) || 1;
    nx /= len; ny /= len; nz /= len;
    pos.set(v, t * 9);
    for (let j = 0; j < 3; j++) nrm.set([nx, ny, nz], t * 9 + j * 3);
  }
  return { pos, nrm, triangles: tris };
}

// m places a point (zoom, aspect, turn, look-at point); r only turns, so the
// light on a face stays right however far it is zoomed.
const VS = `attribute vec3 p; attribute vec3 n; uniform mat4 m; uniform mat4 r; uniform float a;
varying float l; void main(){ vec4 q = m * vec4(p,1.0); vec3 nn = normalize((r*vec4(n,0.0)).xyz);
l = a + (1.0-a)*abs(dot(nn, normalize(vec3(0.4,0.6,0.7)))); gl_Position = vec4(q.xy, -q.z*0.4, 1.0); }`;
const FS = `precision mediump float; varying float l; uniform vec3 col; void main(){ gl_FragColor = vec4(col*l,1.0); }`;

function rot(yaw: number, pitch: number): Float32Array {
  const cy = Math.cos(yaw), sy = Math.sin(yaw), cp = Math.cos(pitch), sp = Math.sin(pitch);
  // pitch (x) after yaw (y); column-major
  return new Float32Array([
    cy, sp * sy, -cp * sy, 0,
    0, cp, sp, 0,
    sy, -sp * cy, cp * cy, 0,
    0, 0, 0, 1,
  ]);
}

/** How the camera looks: turned by yaw/pitch, zoomed, centred on the look-at point t. */
interface View { yaw: number; pitch: number; zoom: number; t: [number, number, number]; spin: boolean }
const HOME = { yaw: 0.6, pitch: -0.35, zoom: 1 };
const ZOOM_MIN = 0.5;
const ZOOM_MAX = 50;

/** Per-axis scale that keeps the object round on a wide or a tall canvas. */
function aspectScale(w: number, h: number): [number, number] {
  const a = w / Math.max(1, h);
  return a > 1 ? [1 / a, 1] : [1, a];
}

/** scale(zoom · aspect) · turn · translate(−t), column-major. */
function placeMatrix(v: View, r: Float32Array, ax: number, ay: number): Float32Array {
  const s = [v.zoom * ax, v.zoom * ay, 1];
  const m = new Float32Array(16);
  for (let row = 0; row < 3; row++) {
    let rt = 0;
    for (let col = 0; col < 3; col++) {
      m[col * 4 + row] = s[row]! * r[col * 4 + row]!;
      rt += r[col * 4 + row]! * v.t[col]!;
    }
    m[12 + row] = -s[row]! * rt;
  }
  m[15] = 1;
  return m;
}

/** A shift in the view plane, as a shift in the object's own space (the turn's transpose). */
function unturn(r: Float32Array, dx: number, dy: number): [number, number, number] {
  return [r[0]! * dx + r[1]! * dy, r[4]! * dx + r[5]! * dy, r[8]! * dx + r[9]! * dy];
}

function inkColor(el: HTMLElement): [number, number, number] {
  const m = getComputedStyle(el).color.match(/[\d.]+/g);
  return m && m.length >= 3 ? [+m[0]! / 255, +m[1]! / 255, +m[2]! / 255] : [0.8, 0.8, 0.8];
}

/** A 3D object from its GLB url, turning until touched. Drag turns it, the
 *  wheel or a pinch zooms toward the pointer, right- or shift-drag moves it,
 *  a double click puts it back. `fill`: take the host's box, not a square. */
export function ShapeView({ url, className, label, fill = false }: {
  url: string; className?: string; label: string; fill?: boolean;
}) {
  const canvas = useRef<HTMLCanvasElement | null>(null);
  const [info, setInfo] = useState<{ triangles: number } | null>(null);
  const [failed, setFailed] = useState<string | null>(null);

  useEffect(() => {
    const el = canvas.current;
    if (!el) return;
    let stop = false;
    let raf = 0;
    const gl = el.getContext("webgl", { antialias: true, alpha: true });
    const still = typeof window.matchMedia === "function"
      && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const view: View = { ...HOME, t: [0, 0, 0], spin: !still };
    // Pointers down on the canvas, by id: one turns or moves, two pinch.
    const pts = new Map<number, { x: number; y: number }>();
    let moving = false;
    fetch(url)
      .then((r) => (r.ok ? r.arrayBuffer() : Promise.reject(new Error(String(r.status)))))
      .then((buf) => {
        if (stop) return;
        const mesh = parseGlb(buf);
        if (!mesh) throw new Error("not a 3D object file");
        const flat = flatten(mesh);
        setInfo({ triangles: flat.triangles });
        if (!gl) {
          setFailed("no-webgl");
          return;
        }
        const sh = (type: number, src: string) => {
          const s = gl.createShader(type)!;
          gl.shaderSource(s, src);
          gl.compileShader(s);
          return s;
        };
        const prog = gl.createProgram()!;
        gl.attachShader(prog, sh(gl.VERTEX_SHADER, VS));
        gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, FS));
        gl.linkProgram(prog);
        gl.useProgram(prog);
        const bind = (name: string, data: Float32Array) => {
          const b = gl.createBuffer();
          gl.bindBuffer(gl.ARRAY_BUFFER, b);
          gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
          const loc = gl.getAttribLocation(prog, name);
          gl.enableVertexAttribArray(loc);
          gl.vertexAttribPointer(loc, 3, gl.FLOAT, false, 0, 0);
        };
        bind("p", flat.pos);
        bind("n", flat.nrm);
        gl.enable(gl.DEPTH_TEST);
        gl.uniform3fv(gl.getUniformLocation(prog, "col"), inkColor(el));
        gl.uniform1f(gl.getUniformLocation(prog, "a"), 0.25);
        const um = gl.getUniformLocation(prog, "m");
        const ur = gl.getUniformLocation(prog, "r");
        const draw = () => {
          if (stop) return;
          const dpr = window.devicePixelRatio || 1;
          const w = Math.round(el.clientWidth * dpr), h = Math.round(el.clientHeight * dpr);
          if (el.width !== w || el.height !== h) { el.width = w; el.height = h; }
          gl.viewport(0, 0, el.width, el.height);
          gl.clearColor(0, 0, 0, 0);
          gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
          const r = rot(view.yaw, view.pitch);
          const [ax, ay] = aspectScale(el.width, el.height);
          gl.uniformMatrix4fv(um, false, placeMatrix(view, r, ax, ay));
          gl.uniformMatrix4fv(ur, false, r);
          gl.drawArrays(gl.TRIANGLES, 0, flat.triangles * 3);
          if (view.spin) view.yaw += 0.006;
          raf = requestAnimationFrame(draw);
        };
        draw();
      })
      .catch((e) => !stop && setFailed(errorParts(e).details || "failed"));

    /** A screen point in view units: −1..1 across, −1..1 up. */
    const ndc = (x: number, y: number): [number, number] => {
      const b = el.getBoundingClientRect();
      return [((x - b.left) / Math.max(1, b.width)) * 2 - 1, 1 - ((y - b.top) / Math.max(1, b.height)) * 2];
    };
    /** Moves the look-at point by d (object space), never farther than the object reaches. */
    const shift = (d: [number, number, number]) => {
      const t: [number, number, number] = [view.t[0] + d[0], view.t[1] + d[1], view.t[2] + d[2]];
      const len = Math.hypot(...t);
      view.t = len > 1 ? [t[0] / len, t[1] / len, t[2] / len] : t;
    };
    /** Drags the picture by (dx, dy) view units: the point under the pointer follows it. */
    const pan = (dx: number, dy: number) => {
      const [ax, ay] = aspectScale(el.clientWidth, el.clientHeight);
      shift(unturn(rot(view.yaw, view.pitch), -dx / (view.zoom * ax), -dy / (view.zoom * ay)));
    };
    /** Zooms by f around the view point (cx, cy): the point under it stays put. */
    const zoomAt = (cx: number, cy: number, f: number) => {
      const z = view.zoom;
      const z2 = Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, z * f));
      if (z2 === z) return;
      const [ax, ay] = aspectScale(el.clientWidth, el.clientHeight);
      const k = 1 / z - 1 / z2;
      view.zoom = z2;
      shift(unturn(rot(view.yaw, view.pitch), (cx / ax) * k, (cy / ay) * k));
    };

    const down = (e: PointerEvent) => {
      el.setPointerCapture?.(e.pointerId);
      pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
      view.spin = false;
      moving = e.button === 1 || e.button === 2 || e.shiftKey;
    };
    const move = (e: PointerEvent) => {
      const was = pts.get(e.pointerId);
      if (!was) return;
      const now = { x: e.clientX, y: e.clientY };
      if (pts.size >= 2) {
        // Two fingers: the midpoint's travel moves, the change in their distance zooms.
        const before = [...pts.values()].slice(0, 2);
        pts.set(e.pointerId, now);
        const after = [...pts.values()].slice(0, 2);
        const mid = (q: { x: number; y: number }[]) => ndc((q[0]!.x + q[1]!.x) / 2, (q[0]!.y + q[1]!.y) / 2);
        const dist = (q: { x: number; y: number }[]) => Math.hypot(q[0]!.x - q[1]!.x, q[0]!.y - q[1]!.y);
        const [m0x, m0y] = mid(before);
        const [m1x, m1y] = mid(after);
        pan(m1x - m0x, m1y - m0y);
        const d0 = dist(before);
        if (d0 > 0) zoomAt(m1x, m1y, dist(after) / d0);
        return;
      }
      pts.set(e.pointerId, now);
      if (moving) {
        pan(((now.x - was.x) * 2) / Math.max(1, el.clientWidth), (-(now.y - was.y) * 2) / Math.max(1, el.clientHeight));
      } else {
        view.yaw += (now.x - was.x) * 0.01;
        view.pitch = Math.max(-1.4, Math.min(1.4, view.pitch + (now.y - was.y) * 0.01));
      }
    };
    const up = (e: PointerEvent) => {
      pts.delete(e.pointerId);
      if (pts.size === 0) moving = false;
    };
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      view.spin = false;
      const [cx, cy] = ndc(e.clientX, e.clientY);
      // A trackpad pinch arrives as a ctrl-wheel with small steps; a mouse notch is ~100 px.
      const dy = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;
      zoomAt(cx, cy, Math.exp(-dy * (e.ctrlKey ? 0.01 : 0.0015)));
    };
    const reset = () => { Object.assign(view, HOME, { t: [0, 0, 0], spin: !still }); };
    const noMenu = (e: Event) => e.preventDefault();
    el.addEventListener("pointerdown", down);
    el.addEventListener("pointermove", move);
    el.addEventListener("pointerup", up);
    el.addEventListener("pointercancel", up);
    el.addEventListener("wheel", wheel, { passive: false });
    el.addEventListener("dblclick", reset);
    el.addEventListener("contextmenu", noMenu);
    return () => {
      stop = true;
      cancelAnimationFrame(raf);
      el.removeEventListener("pointerdown", down);
      el.removeEventListener("pointermove", move);
      el.removeEventListener("pointerup", up);
      el.removeEventListener("pointercancel", up);
      el.removeEventListener("wheel", wheel);
      el.removeEventListener("dblclick", reset);
      el.removeEventListener("contextmenu", noMenu);
    };
  }, [url]);

  return (
    <div className={cn(fill ? "flex min-h-0 flex-col gap-1" : "space-y-1", className)}>
      <canvas
        ref={canvas}
        role="img"
        aria-label={`${label}, a 3D object you can turn and zoom`}
        // A lightbox reads a one-finger swipe as "next": the gestures here are the object's.
        onTouchStart={(e) => e.stopPropagation()}
        onTouchEnd={(e) => e.stopPropagation()}
        className={cn("aspect-square w-full touch-none cursor-grab rounded-md border border-border-subtle bg-surface-subtle text-fg-muted active:cursor-grabbing",
          fill && "min-h-0 flex-auto",
          failed === "no-webgl" && "hidden")}
      />
      {info && (
        <p className="shrink-0 text-xs text-fg-muted">
          3D object · {info.triangles.toLocaleString("en-US")} triangles
          {failed === "no-webgl" ? "" : " · drag to turn · scroll or pinch to zoom · right-drag to move · double-click to reset"}
        </p>
      )}
      {failed && failed !== "no-webgl" && <p className="text-xs text-fg-muted">This 3D object could not be shown.</p>}
    </div>
  );
}
