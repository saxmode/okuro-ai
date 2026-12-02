/// <reference types="vitest" />
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import path from "path";

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  // THE BACKEND'S OWN SOURCE IS A TEST FIXTURE, and Vite refuses to serve it
  // by default: anything outside the project root is a "Denied ID".
  //
  // WHY THAT MATTERS RATHER THAN BEING A NUISANCE. The defect class these
  // tests exist for is a CLIENT ENUM THAT DUPLICATES A SERVER VOCABULARY with
  // nothing asserting the two agree — measured live on 2026-09-14, when
  // `InboxKind` listed eight of the backend's nine kinds and ten of fifty rows
  // rendered a badge with no text. A test that hardcodes the nine names is a
  // third copy of the same list and gates nothing; a test that READS
  // `sense/inbox/scorer.py` fails the moment kind ten is added there.
  //
  // Scoped to `src/okuro/sense` and to the TEST runner only: `vite.config.ts`
  // is untouched, so the dev server's fs allowlist is exactly what it was.
  server: {
    // `db/migrations` for corpus-media-vocabulary.test.ts (CHECK constraints).
    fs: {
      allow: [
        path.resolve(__dirname),
        path.resolve(__dirname, "../../sense"),
        path.resolve(__dirname, "../../db/migrations"),
        // the Prompt Sets study's three examples as stored Prompts (P1's golden
        // file, written by the study's own JS) for the Q4 round-trip test
        path.resolve(__dirname, "../../../../tests/media/prompt_sets/fixtures"),
        // the Studio planner's shared fixture (okuro-studio v2 S1-b): one flow,
        // asserted by studio-graph.parity.test.ts AND the server's pytest twin
        path.resolve(__dirname, "../../../../tests/fixtures/studio"),
        // okuro's manual of its own app — one file read by the MCP server and
        // the page (shell/chat/manual.ts), checked by shell/tests/ui-manual.test.ts
        path.resolve(__dirname, "../ui_manual.json"),
        // shared request/response pins, each read by a vitest here AND its pytest
        // twin (people_imports_delete.json: tests/peer/test_person_imports.py)
        path.resolve(__dirname, "../../../../tests/contracts"),
      ],
    },
  },
  test: {
    environment: "jsdom",
    globals: false,
    include: ["src/**/*.{test,spec}.{ts,tsx}"],
    setupFiles: ["./vitest.setup.ts"],
    // A STUBBED GLOBAL LIVES UNTIL THE NEXT TEST STARTS (todo 2cb1b8eb). Vitest
    // runs afterEach hooks in "stack" order, so a file's own
    // afterEach(vi.unstubAllGlobals) ran BEFORE vitest.setup.ts's cleanup: a
    // component that flushes on unmount met the real fetch, failed, and retried
    // into the NEXT test's mock (Studio's saver wrote foreign flows, 3 of 6
    // loaded runs). This restores every vi.stubGlobal before each test instead
    // (vitest's onBeforeTryTask), after every hook of the test before it.
    // No test file unstubs on its own; src/__tests__/correctness/
    // stub-lifetime.test.ts fails on one that does.
    unstubGlobals: true,
    // LOAD-TOLERANT BUDGETS, ONE PLACE (todo e0a0bd10, 2026-11-22). A test's own
    // time is not what these bound; a host under load is. Measured under a second
    // full vitest in parallel on this 4-core host: tests that pass alone in 1–3 s
    // ran 5–12 s, and every "timed out" there was a budget, never a defect. A
    // passing test still ends as soon as it is done; only a hung one waits this
    // long. Per-test budgets below these were removed: one value, here. The waits
    // inside a test (waitFor / findBy*) have theirs in vitest.setup.ts.
    testTimeout: 30_000,
    hookTimeout: 30_000,
  },
});
