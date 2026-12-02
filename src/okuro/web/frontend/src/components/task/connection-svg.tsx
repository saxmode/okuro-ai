import { useEffect, useRef, useCallback, useMemo } from "react";
import type { ColorClass } from "@/types/api";
import { TONE_VAR } from "@/lib/color-class";
import { roleOf } from "@/lib/status-vocabulary";
import { connectorPath, type Box } from "@/lib/connection-geometry";

export interface Connection {
  id: string;
  fromId: string;
  toId: string;
  /** Drives the dash and the moving dot ("running" animates). */
  status: string;
  /** The colour ROLE — the target node's own `color_class`, so an edge and
   *  the node it enters can never disagree. Absent → `roleOf(status)`. */
  role?: ColorClass;
}

const STATUS_DASH: Record<string, string | undefined> = {
  done: undefined,
  running: "8 4",
  active: "8 4",
  pending: "4 8",
  waiting_approval: "8 4",
  failed: undefined,
  skipped: "4 8",
  approved: "8 4",
};

/**
 * SVG bezier connection overlay.
 *
 * Draws once per connections change / container resize. The animation rAF
 * loop only runs when at least one connection is `running`, and updates
 * just the moving dot's `cx`/`cy` instead of rebuilding the SVG every
 * frame. Idle tasks burn zero per-frame work.
 */
export function ConnectionSVG({
  connections,
  containerRef,
}: {
  connections: Connection[];
  containerRef: React.RefObject<HTMLDivElement | null>;
}) {
  const svgRef = useRef<SVGSVGElement>(null);
  const animRef = useRef<number>(0);
  const progressRef = useRef<Map<string, number>>(new Map());
  const pathsRef = useRef<Map<string, SVGPathElement>>(new Map());
  const dotsRef = useRef<Map<string, SVGCircleElement>>(new Map());

  const hasRunning = useMemo(
    () => connections.some((c) => c.status === "running"),
    [connections],
  );

  const drawPaths = useCallback(() => {
    const svg = svgRef.current;
    const container = containerRef.current;
    if (!svg || !container) return;

    const rect = container.getBoundingClientRect();
    svg.setAttribute("width", String(rect.width));
    svg.setAttribute("height", String(rect.height));
    svg.setAttribute("viewBox", `0 0 ${rect.width} ${rect.height}`);

    while (svg.firstChild) svg.removeChild(svg.firstChild);
    pathsRef.current.clear();
    dotsRef.current.clear();

    const rowOf = (el: Element): Box | null => {
      const row = el.closest('[data-testid^="step-row-"]');
      return row ? row.getBoundingClientRect() : null;
    };
    // Lines into parts scrolled out of a row all end at the same edge point;
    // draw each distinct line once.
    const drawn = new Set<string>();

    for (const conn of connections) {
      const fromEl = container.querySelector(`[data-subtask-id="${conn.fromId}"]`);
      const toEl = container.querySelector(`[data-subtask-id="${conn.toId}"]`);
      if (!fromEl || !toEl) continue;

      const geo = connectorPath(
        fromEl.getBoundingClientRect(),
        toEl.getBoundingClientRect(),
        rect,
        rowOf(fromEl),
        rowOf(toEl),
      );
      if (!geo) continue;
      const key = `${Math.round(geo.start.x)},${Math.round(geo.start.y)}>${Math.round(geo.end.x)},${Math.round(geo.end.y)}`;
      if (drawn.has(key)) continue;
      drawn.add(key);
      const d = geo.d;

      const color = TONE_VAR[conn.role ?? roleOf(conn.status)];
      const dash = STATUS_DASH[conn.status];

      const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("d", d);
      path.setAttribute("fill", "none");
      path.setAttribute("stroke", color);
      path.setAttribute("stroke-width", "1.5");
      if (dash) path.setAttribute("stroke-dasharray", dash);
      // Ends at a row edge (its part is scrolled out of view): fainter, so it
      // reads as "continues there".
      if (geo.clamped) path.setAttribute("stroke-opacity", "0.5");
      svg.appendChild(path);
      pathsRef.current.set(conn.id, path);

      if (conn.status === "running") {
        const circle = document.createElementNS(
          "http://www.w3.org/2000/svg",
          "circle",
        );
        circle.setAttribute("r", "3");
        circle.setAttribute("fill", color);
        svg.appendChild(circle);
        dotsRef.current.set(conn.id, circle);
      }
    }
  }, [connections, containerRef]);

  // Redraw on connections change.
  useEffect(() => {
    drawPaths();
  }, [drawPaths]);

  // Redraw on layout changes (container resize, window resize). The pipeline
  // column is user-resizable, so card positions move without `connections`
  // changing identity.
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    const ro = new ResizeObserver(() => drawPaths());
    ro.observe(container);
    window.addEventListener("resize", drawPaths);
    // A step row scrolled sideways (L-2) moves its cards without a resize;
    // scroll does not bubble, so listen in the capture phase.
    container.addEventListener("scroll", drawPaths, true);
    return () => {
      ro.disconnect();
      window.removeEventListener("resize", drawPaths);
      container.removeEventListener("scroll", drawPaths, true);
    };
  }, [drawPaths, containerRef]);

  // Animate the moving dot only when something is actually running. Updates
  // `cx`/`cy` in place — paths and other DOM are untouched per frame.
  useEffect(() => {
    if (!hasRunning) return;
    // MR7 — reduced motion stops the JS loop too, not only CSS animations.
    if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return;
    let stopped = false;

    const tick = () => {
      if (stopped) return;
      for (const conn of connections) {
        if (conn.status !== "running") continue;
        const path = pathsRef.current.get(conn.id);
        const dot = dotsRef.current.get(conn.id);
        if (!path || !dot) continue;
        const prog = progressRef.current.get(conn.id) ?? 0;
        const next = (prog + 0.005) % 1;
        progressRef.current.set(conn.id, next);
        const pathLen = path.getTotalLength();
        const pt = path.getPointAtLength(pathLen * next);
        dot.setAttribute("cx", String(pt.x));
        dot.setAttribute("cy", String(pt.y));
      }
      animRef.current = requestAnimationFrame(tick);
    };

    animRef.current = requestAnimationFrame(tick);
    return () => {
      stopped = true;
      cancelAnimationFrame(animRef.current);
    };
  }, [hasRunning, connections]);

  return (
    <svg
      ref={svgRef}
      className="pointer-events-none absolute inset-0"
      // Lines into parts scrolled out of a row (L-2) end at the Pipeline's
      // edge instead of running over the side panel.
      style={{ zIndex: 0, overflow: "hidden" }}
    />
  );
}
