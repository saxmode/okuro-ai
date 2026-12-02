// SPDX-License-Identifier: Apache-2.0
/**
 * THE CHAT'S WORKING BLOB — the okuro blob, small, inline, endless.
 *
 * THE ENGINE, NOT THE PANEL. ``shell/components/Blob.tsx`` is the sidebar's
 * blob: it is welded to the sidebar's ``.sb-blob`` box (``top:50%`` +
 * ``translateY``, a 230px circle), to the shell's ``PulseData`` socket, and to
 * a wheel-zoom + fullscreen surface. Dropping THAT component into a text row
 * would drag all of it in and break the row's layout. So this reuses the thing
 * that actually draws the blob — ``lib/pulse-engine.ts`` — on its own small
 * canvas, which is exactly the distinction the sidebar Blob's own header draws.
 * No new animation: the same PulseEngine, the same silhouette.
 *
 * IT LOOPS FOREVER while mounted and STOPS the instant it unmounts —
 * ``transcript.tsx`` mounts it only while a turn is in flight with no visible
 * tokens (and between tool calls), and unmounts it the moment tokens stream or
 * the turn goes terminal.
 *
 * ``setActivityOverride`` is what ``BriefIndicator`` uses to make the orb LOOK
 * busy while okuro talks — fed nothing, the engine sits at its floor and barely
 * moves; a forced level reads as "thinking".
 *
 * REDUCED MOTION never mounts the canvas: a still accent dot stands in, the
 * same substitution the sidebar makes.
 */
import { useEffect, useRef, useState } from "react";
import { PulseEngine } from "@/lib/pulse-engine";

const REDUCED = "(prefers-reduced-motion: reduce)";

export function WorkingBlob({ size = 28 }: { size?: number }) {
  const hostRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);

  const [animate, setAnimate] = useState(
    () =>
      typeof window !== "undefined" && typeof window.matchMedia === "function"
        ? !window.matchMedia(REDUCED).matches
        : true,
  );

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function")
      return;
    const mq = window.matchMedia(REDUCED);
    const onChange = () => setAnimate(!mq.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!animate || !canvas) return;
    // The engine sizes its buffer from ``canvas.parentElement`` — the fixed-size
    // host below — and paints transparently so it composites onto the row.
    const engine = new PulseEngine({ canvas, transparent: true });
    engine.sizeImmediate();
    // Forced busy: a working indicator that barely moved would read as stalled.
    engine.setActivityOverride(0.7);
    engine.start();
    return () => engine.destroy();
  }, [animate]);

  if (!animate) {
    return (
      <span
        aria-hidden
        data-testid="working-blob-static"
        className="inline-block shrink-0 rounded-full bg-accent"
        style={{ width: size * 0.55, height: size * 0.55 }}
      />
    );
  }

  return (
    <div
      ref={hostRef}
      data-testid="working-blob"
      className="shrink-0"
      style={{ width: size, height: size }}
    >
      <canvas ref={canvasRef} aria-hidden="true" />
    </div>
  );
}
