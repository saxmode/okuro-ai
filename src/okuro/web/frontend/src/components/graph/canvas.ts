// <!-- AGENT_HEADER
// role: code
// purpose: ENTRY POINT · the React Flow wrapper and the gantt time scale —
//   the only part of the graph module a read-only or time-axis consumer needs.
//   Importing this must NOT make node semantics reachable.
// AGENT_HEADER_END -->
//
// WHY THIS IS ITS OWN ENTRY, and the measurement is the argument. TASKS'
// gantt imports the canvas and the time scale and NOTHING ELSE — no nodes, no
// graph geometry, no save coordinator. Its real slice of this module is 247
// lines out of 2,004, and only an entry point can hold that line. A single
// barrel would let a gantt change reach node semantics by accident, which is
// how `components/flow-designer/` came to serve three leaves in the first
// place (R6 / IA ruling 1A: ONE module, ported once, mounted many).
export { FlowCanvas } from "./canvas/flow-canvas";
// the canvas's floating chrome as insets: every fit / centre / pan frames the free part (N8)
export { NO_INSETS, insetPadding, insetsOf, measureInsets, overlayRects, useCanvasZoom, useFirstFitInsideChrome, useInsetView, visibleCentre, type Insets } from "./canvas/canvas-insets";
// co-presence on any React Flow mount: pan-to-reach, node keys, okuro's camera.
export { CanvasCopresence, bringIntoSight, canvasStill, followNodes, userViewport, type CanvasScope } from "./canvas/canvas-copresence";
// a wire into a node that is making something flows (owner 2026-11-25 "B"; look in graph.css)
export { FLOWING_WIRE, flowingWires } from "./canvas/wire-state";
// The whole time scale, not a hand-picked subset: a partial re-export is a
// boundary that lies, and every name in `gantt-scale.ts` is time-axis maths
// that `flow-canvas.tsx:25` already depends on.
export * from "./canvas/gantt-scale";
