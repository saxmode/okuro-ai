import "@testing-library/jest-dom/vitest";
import { afterEach, vi } from "vitest";
import { cleanup, configure } from "@testing-library/react";

// A WAIT IN A TEST WAITS FOR ITS CONDITION, NOT FOR A CLOCK (todo e0a0bd10,
// 2026-11-22). Testing Library's waitFor / findBy* give up after 1 s by default;
// on a loaded host a render, a mocked fetch and a re-render took longer, and the
// suite went red with "Unable to find …" while every test passed alone (S3: 11
// timeouts in 8 files; measured here under a second full vitest in parallel:
// waits of 1.5–4.8 s). A wait still ends the moment its condition holds, so a
// passing test is exactly as fast as before; only a failing one takes longer to
// say so. No test waits for a wait to run OUT (no `.rejects` on findBy/waitFor
// in src). Per-wait budgets at or under this were removed: one value, here; the
// test's own budget is testTimeout in vitest.config.ts.
configure({ asyncUtilTimeout: 10_000 });

// Vitest does not auto-cleanup React Testing Library renders the way
// Jest+RTL does, so we wire it manually. Without this every render
// stacks and queries find ghosts from prior tests.
//
// …AND WHAT UNMOUNTING SCHEDULES RUNS BEFORE THE ENVIRONMENT GOES (todo
// 37655356). Unmounting a Radix Dialog schedules FocusScope's "autofocus on
// unmount" with setTimeout(0). Left alone, under load that timer fired after
// the file's jsdom was torn down — inside the next file's environment — and
// jsdom threw "dispatchEvent … parameter 1 is not of type 'Event'": every
// test passed and vitest still exited 1. One zero-delay turn after cleanup
// runs the timers it scheduled (same delay, run in order) while this file's
// environment still exists; under fake timers, the clock advances by 0 — the
// same zero-delay class, never a test's longer timers (delta review 0c20f33d).
// Pinned by shell/tests/teardown-timers.test.tsx (real and fake timers).
//
// …AND NO STUDIO FLOW SAVER OUTLIVES ITS TEST (2026-11-22). A Studio page
// keeps its FlowSaver after it unmounts. That covers the final flush on
// unmount and a failed save's retry, which waits 2–30 s
// (lib/studio-flow-saver.ts send()). This afterEach runs after the test
// file's own afterEach ("stack" order), and that one has already unstubbed
// the fake fetch. So the flush failed, armed its retry, and the retry wrote
// into the NEXT test's fake server.
// Measured under load:
// - "a new step never lands on another step" received a PUT of the previous
//   test's doc, carrying a Module it never added. That made its "flow-a"
//   version 2, so its own save met a version conflict: red 9 of 10, green
//   alone.
// - The Lens chip test read a foreign flow as its flows[0] (main 5 of 10).
// The Studio files now unmount before they unstub (ba75648c5), so the last
// save reaches its own test. What can still outlive a test is a save that
// keeps failing, whose retry re-arms itself. So every FlowSaver is noted when
// it is made and stopped here once its test ends. A stopped saver sends
// nothing more, retries included. Pinned by
// lib/studio-flow-saver-teardown.test.ts.
const savers = vi.hoisted(() => new Set<{ stop(): void }>());
vi.mock("@/lib/studio-flow-saver", async (importOriginal) => {
  const real = await importOriginal<typeof import("@/lib/studio-flow-saver")>();
  class TestScopedSaver extends real.FlowSaver {
    constructor(...args: ConstructorParameters<typeof real.FlowSaver>) {
      super(...args);
      savers.add(this);
    }
  }
  return { ...real, FlowSaver: TestScopedSaver };
});
afterEach(async () => {
  cleanup();
  for (const saver of savers) saver.stop();
  savers.clear();
  if (vi.isFakeTimers()) vi.advanceTimersByTime(0);
  else await new Promise<void>((resolve) => setTimeout(resolve, 0));
});

// A UI EVENT NAMES ITS WINDOW. In a browser every mouse, pointer, touch,
// keyboard and focus event carries `view` = the window it happened in. Here it
// is null: jsdom's constructors default it to null, and under vitest no object
// passes jsdom's own type check for a view ("member view is not of type
// Window" — the global window is vitest's copy); user-event then pins it to
// null on every event it makes (an own getter, `init.view ?? null`). A library
// that reads `event.view` on a real press throws inside jsdom only: React
// Flow's node drag (d3-drag) calls nodrag(event.view) → view.document on every
// press that may start a drag — measured 2026-11-22 after Studio D1 let a press
// on a node's words reach it: 23 "Unhandled Errors" (d3-drag nodrag.js:5
// "Cannot read properties of null (reading 'document')") in studio-tab and
// studio-maker, every test green and vitest exiting 1. The real-browser gate
// proves the press itself is right (tests/web/test_studio_canvas_drag_live.py
// words-take-a-press). So, in this one place, an event's missing view is the window: set on
// each event Testing Library constructs, and in place of user-event's null.
{
  const global = globalThis as unknown as Record<string, unknown>;
  const UIEventBase = global.UIEvent as typeof UIEvent | undefined;
  if (typeof UIEventBase === "function") {
    const define = Object.defineProperty;
    Object.defineProperty = function defineProperty<T>(obj: T, key: PropertyKey, desc: PropertyDescriptor & ThisType<unknown>): T {
      if (key === "view" && obj instanceof UIEventBase && typeof desc?.get === "function" && desc.get() == null) {
        return define(obj, key, { ...desc, get: () => globalThis });
      }
      return define(obj, key, desc);
    } as typeof Object.defineProperty;
    for (const name of ["UIEvent", "MouseEvent", "PointerEvent", "WheelEvent", "DragEvent", "TouchEvent",
      "FocusEvent", "KeyboardEvent", "InputEvent", "CompositionEvent"]) {
      const Base = global[name] as (new (type: string, init?: UIEventInit) => UIEvent) | undefined;
      if (typeof Base !== "function") continue;
      const WithView = class extends Base {
        constructor(type: string, init?: UIEventInit) {
          super(type, init);
          if (this.view === null && !(init && "view" in init)) define(this, "view", { value: globalThis, configurable: true });
        }
      };
      define(WithView, "name", { value: name });
      global[name] = WithView;
    }
  }
}

// jsdom does not implement ResizeObserver. Components such as the
// connection-graph SVG inside PipelineView mount one to size their
// canvas. The C10 tests render PipelineView in jsdom — provide a
// no-op polyfill so the constructor doesn't throw.
if (typeof globalThis.ResizeObserver === "undefined") {
  class ResizeObserverStub {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  (globalThis as unknown as { ResizeObserver: typeof ResizeObserverStub }).ResizeObserver =
    ResizeObserverStub;
}

// jsdom implements no scrolling at all, so Element.prototype.scrollIntoView
// does not exist. Two shipped components call it in an effect on mount: the
// nav bar pulls an opened accordion group to the track's left edge, and cmdk
// keeps the selected command-palette item in view. Both throw in jsdom, which
// made rendering either of them in a test impossible for a reason that has
// nothing to do with what was being tested. Same class of gap as the two
// observers above, same remedy.
if (typeof Element !== "undefined" && !Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = function scrollIntoViewStub() {};
}

// jsdom does not implement IntersectionObserver either. The codex page's
// section nav constructs one as soon as the resolved model puts its sections in
// the DOM — which, before the fix of 2026-09-11, it never got far enough to do.
// Without this stub the constructor throws inside an effect, React retries the
// commit, and every effect in that tree runs twice: the sheet-swap gate saw two
// announcements for one swap and read as a product defect.
if (typeof globalThis.IntersectionObserver === "undefined") {
  class IntersectionObserverStub {
    observe() {}
    unobserve() {}
    disconnect() {}
    takeRecords() { return []; }
    readonly root = null;
    readonly rootMargin = "";
    readonly thresholds: number[] = [];
  }
  (globalThis as unknown as { IntersectionObserver: typeof IntersectionObserverStub })
    .IntersectionObserver = IntersectionObserverStub;
}
