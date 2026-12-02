// SPDX-License-Identifier: Apache-2.0
/**
 * THE LINT GATE, DECLARED AT LAST — `package.json` has carried `"lint": "eslint ."`
 * for months with eslint in no dependency block and no config anywhere, so the
 * command could not run and nothing was ever linted. Found 2026-09-12, fixed
 * 2026-10-01. The class is an UNDECLARED TOOLCHAIN: a script that names a tool
 * the project does not install reads as a gate and is a comment.
 *
 * WHAT THIS CATCHES THAT `tsc -b` DOES NOT, AND IT IS THE REASON THIS EXISTS.
 * `tsc -b` is INCREMENTAL: a file nobody touches is not re-checked, so its
 * errors sit latent until some unrelated edit invalidates the build info. That
 * is exactly how five dead imports in `shell/components/Sidebar.tsx` survived
 * from the Corner move until 2026-10-01, with the deploy hook logging
 * "frontend build FAILED (non-fatal)" and shipping the previous `dist` twice.
 * `eslint .` walks every file on every run and has no cache to go stale.
 *
 * NOT TYPE-AWARE, DELIBERATELY, AND THIS IS THE FIRST STEP NOT THE LAST.
 * `typescript-eslint`'s type-checked presets need a TS program per run and cost
 * roughly a `tsc` on every lint. The syntactic preset already covers the class
 * that bit us. Turning on `recommendedTypeChecked` is a separate decision with
 * its own runtime bill, to be taken once this one has been green for a while.
 */

import js from "@eslint/js";
import globals from "globals";
import tseslint from "typescript-eslint";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";

export default tseslint.config(
  /* NOT A `.eslintignore` — flat config has none. An ignores-only object is
     the documented replacement and it is GLOBAL, unlike `ignores` next to
     `files` in a normal block. `dist*` covers the four build outputs the
     package's scripts emit (`dist`, `dist-overlay`, `export-dist`, plus
     whatever a future `vite.*.config.ts` adds) — linting generated code
     reports on the generator, which is not a finding anyone can act on. */
  {
    ignores: [
      "node_modules/**",
      "dist/**",
      "dist-*/**",
      "*-dist/**",
      "public/**",
      "coverage/**",
    ],
  },

  js.configs.recommended,
  tseslint.configs.recommended,

  {
    files: ["**/*.{ts,tsx}"],
    languageOptions: {
      ecmaVersion: 2023,
      globals: globals.browser,
    },
    plugins: {
      "react-hooks": reactHooks,
      "react-refresh": reactRefresh,
    },
    rules: {
      ...reactHooks.configs.recommended.rules,
      /* The shell exports constants and types beside its components on purpose
         (`geometry.ts`, `ia.ts`, `routes.ts`), so a bare "only components"
         error would fire on files that are not components at all. Warn-level
         with the constant exemption is the setting that keeps the signal. */
      "react-refresh/only-export-components": [
        "warn",
        { allowConstantExport: true },
      ],
      /* THE ONE RULE THIS GATE EXISTS FOR, AND IT STAYS AT `error`. Five dead
         imports of exactly this shape survived a month because `tsc -b` had no
         reason to re-check the file they were in.

         `_` IS THE OPT-OUT for a deliberately unused binding, which the TS
         handbook and this codebase already use. Without the pattern the rule
         fires on every destructured-but-ignored argument and the file learns
         to ignore the rule instead.

         `caughtErrors: "none"` IS A JUDGEMENT, NOT AN OVERSIGHT. ESLint 9
         began reporting the binding in a `catch (e)` whose body ignores it,
         which is 22 of the 49 findings in this repo — every one a deliberate
         swallow, none of them dead code. Renaming 22 catches to `_e` buys
         nothing a reader did not already know. The tidier form is the optional
         catch binding (`catch {`), and converting them is a separate, purely
         mechanical pass; until someone does it, this setting keeps the rule's
         signal about VARIABLES rather than about punctuation. */
      "@typescript-eslint/no-unused-vars": [
        "error",
        {
          argsIgnorePattern: "^_",
          varsIgnorePattern: "^_",
          caughtErrors: "none",
        },
      ],

      /* ============ STAGED AT `warn`, AND HERE IS WHY ============
         `eslint-plugin-react-hooks` 7 ships the React-Compiler-era rules, and
         on this codebase they report 263 problems across 158 files: refs 100,
         set-state-in-effect 85, rules-of-hooks 57, plus purity, immutability,
         static-components and set-state-in-render. Every one may be a real
         finding. None of them is what this gate was dug out to catch, and a
         gate that fails 263 times on its first run is not a gate — it is a
         wall, and the next person deletes the script again.

         SO THEY COUNT, LOUDLY, WITHOUT BLOCKING. `warn` keeps them in every
         run's output and in `--max-warnings` reach for whoever takes the
         backlog on; it does not pretend they are fine. Raising any one of them
         to `error` is a one-word edit once its findings are cleared.

         `no-explicit-any` is here for the same reason at 54 findings: how
         strictly this app types its boundaries is a decision about the app,
         not something a newly-installed linter gets to make on its own. */
      "react-hooks/refs": "warn",
      "react-hooks/set-state-in-effect": "warn",
      "react-hooks/set-state-in-render": "warn",
      "react-hooks/rules-of-hooks": "warn",
      "react-hooks/purity": "warn",
      "react-hooks/immutability": "warn",
      "react-hooks/static-components": "warn",
      /* `preserve-manual-memoization` IS A MEMBER OF THAT FAMILY, and leaving
         it at `error` while its 262 siblings warn would have been a rule-by-
         rule decision dressed up as a policy. Its three findings say the
         React Compiler declined to optimise a component because it could not
         reconcile a hand-written dependency array — a statement about the
         compiler's confidence, not a defect report. They belong in the same
         backlog as the rest of the family and move out of it together. */
      "react-hooks/preserve-manual-memoization": "warn",
      "@typescript-eslint/no-explicit-any": "warn",

      /* ============ A BLANKET `@ts-nocheck` MUST SAY WHY ============
         Six files carry `// @ts-nocheck` on line 1 and were BORN with it —
         git shows it in each one's creating commit, never added later. The
         compiler has therefore never looked at them. Measured 2026-10-01 by
         removing all six and running `tsc -b --force`: 951 errors, mostly
         TS7006/TS7031 implicit-any, i.e. the files were written untyped.

         THAT IS THE CLASS BEHIND MOST OF THIS GATE'S FINDINGS. Of the 51
         errors left after the first triage, 40 sit inside those six files —
         unused variables, empty blocks, discarded expressions. They are not
         forty defects, they are one hole with forty shadows, and deleting a
         variable in there fixes none of it.

         SO THE SILENCE STAYS BUT STOPS BEING INVISIBLE. `allow-with-description`
         means a file may opt out of type checking only by saying why, in the
         line that does it. The gate then counts six declared exceptions rather
         than nothing at all, and the day someone types one of those files the
         line disappears with the debt. Removing the six outright is a 951-error
         project with its own todo, not a lint fix. */
      "@typescript-eslint/ban-ts-comment": [
        "error",
        {
          "ts-nocheck": "allow-with-description",
          "ts-expect-error": "allow-with-description",
          "ts-ignore": true,
          minimumDescriptionLength: 12,
        },
      ],

      /* THE ODD CHARACTERS ARE DELIBERATE AND MUST SURVIVE. Both findings are a
         ZERO-WIDTH SPACE (U+200B) wedged inside a literal `*` + `/` so that an
         example of a closing comment marker, quoted INSIDE a block comment,
         does not close it. Strip the character to satisfy the rule and the
         comment ends early and the file stops parsing — which is exactly the
         trap this config hit while being written. `skipComments` keeps the rule
         where it belongs: invisible characters in CODE are a real defect,
         invisible characters in a comment are an escape. */
    },
  },

  /* THE ODD CHARACTERS ARE DELIBERATE AND MUST SURVIVE — and this block has no
     `files`, so the setting reaches the `.mjs` build scripts too. Both findings
     are a ZERO-WIDTH SPACE (U+200B) wedged inside a literal `*` + `/` so that
     an example of a closing comment marker, QUOTED INSIDE a block comment, does
     not close it. Strip the character to satisfy the rule and the comment ends
     early and the file stops parsing — exactly the trap this config hit while
     being written. Invisible characters in CODE are a real defect; invisible
     characters in a comment are an escape. */
  { rules: { "no-irregular-whitespace": ["error", { skipComments: true }] } },

  /* ============ THE FIVE UNCHECKED FILES, DECLARED ONCE ============
     `flow-designer.tsx`, `flow-toolbar.tsx`, `flow-to-mermaid.ts`, `graph.ts`
     and `nodes.tsx` each carry `@ts-nocheck` on line 1 and were BORN with it.
     Measured 2026-10-01: remove all five and `tsc -b --force` reports 951
     errors, almost all implicit-any.

     THIRTY OF THIS GATE'S FINDINGS LIVE IN THOSE FIVE FILES — unused variables,
     empty blocks, discarded expressions. They are not thirty defects. They are
     one hole seen thirty times, and every one of them would be answered by the
     typing pass that removes the `@ts-nocheck`. Deleting a variable in there
     fixes a symptom and leaves the cause, and it also edits code the compiler
     is not watching, which is the worst place to make a quiet change.

     SO THEY COUNT AS WARNINGS HERE AND NOWHERE ELSE. The exception is written
     in one place, names its files, and dies with the debt: type those five and
     this block has nothing left to match. What stays at `error` even here is
     everything that is a bug rather than a shadow — the rules below are the
     only three the hole manufactures. */
  {
    files: [
      // flow-toolbar.tsx and flow-to-mermaid.ts were typed (todo 16d4f63f): they left this block
      "src/components/flow-designer/flow-designer.tsx",
      "src/components/graph/nodes/graph.ts",
      "src/components/graph/nodes/nodes.tsx",
    ],
    rules: {
      "@typescript-eslint/no-unused-vars": "warn",
      "@typescript-eslint/no-unused-expressions": "warn",
      "no-empty": "warn",
      "prefer-const": "warn",
    },
  },

  /* THE BUILD AND TEST SCAFFOLDING RUNS IN NODE, NOT THE BROWSER. Twelve
     `vite.*.config.ts`, `vitest.*.ts` and everything under `scripts/` reach for
     `process`, `__dirname` and `URL` — browser globals alone would report each
     of those as undefined and bury the real findings. */
  {
    files: ["*.{ts,mts,js,mjs}", "scripts/**/*.{ts,mts,js,mjs}"],
    languageOptions: { globals: globals.node },
  },
);
