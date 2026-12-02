// SPDX-License-Identifier: Apache-2.0
/**
 * WHAT SECTIONS EACH LEAF HAS — the table `?view=` resolves against.
 *
 * WHY THIS IS NOT IN THE VIEW FILE, which is the obvious place for it. The
 * router has to know a leaf's sections to turn `?view=gantt` into an index, and
 * the router lives in the ENTRY bundle. If `routes.ts` imported the view module
 * to read a `sections` export, Rollup would pull that view — and then all 31 —
 * into the entry chunk, and the per-leaf code splitting the registry exists for
 * would silently stop happening. Labels are a few bytes; a view is not.
 *
 * WHY NOT IN `ia.ts` EITHER. That file is verbatim from Figma and says so.
 * Sections are NOT in Figma — `Frame 173`/`174` are empty placeholders — so
 * putting them there would put interpretation inside the one file whose value
 * is that it contains none.
 *
 * SO A LEAF IS REGISTERED IN TWO NEIGHBOURING FILES: its module in
 * `registry.ts`, its sections here. The view imports its own row from here
 * rather than re-typing the labels, so there is still exactly one declaration.
 *
 * THE KEY IS `"<topic>/<leaf>"`, identical to `MODULES`. Leaf slugs are only
 * unique WITHIN a topic.
 */

import type { TopicId } from "../ia";

/**
 * The stand-in every un-ported leaf still wears. Four nonsense words on purpose
 * — they are unmistakably not a product vocabulary, so no one mistakes a
 * placeholder for a decision. A leaf loses them by declaring real sections
 * below, not by editing this.
 */
export const PLACEHOLDER_SECTIONS = ["ATOM", "BETOM", "CETOM", "DETOM"] as const;

/**
 * `"<topic>/<leaf>"` -> its section labels, in physical left-to-right order.
 * Order IS the direction law: a section to the right arrives from the right.
 *
 * WHAT p2 CHANGED HERE, AND WHAT IT DELIBERATELY LEFT ALONE.
 *
 * These lists were written in Phase 4 against the 31 SKETCH views, which are now
 * deleted and replaced by okuro's real pages. A section is therefore no longer a
 * visible strip at all: the one component that ever drew one, `SectionPlane`,
 * went with `views/placeholder.tsx` on 2026-09-17. `PLACEHOLDER_SECTIONS` below
 * outlived them both — `routes.ts` re-exports it as the slug set an unresolved
 * address falls back to, so it is routing data now, not a sketch.
 * For a mounted page a section list does exactly one thing — it tells the router
 * which index a `?view=` slug means. That index is read only where a mount
 * dispatches on it (`../mounts/`).
 *
 * CHANGED: the three leaves whose mounts dispatch — `work/tasks` (GANTT),
 * `deliver/prism` (DECK, REDLINE) and `system/settings`, which already declared
 * the three ruled slugs.
 *
 * LEFT ALONE: everything else. `know/brain` still declares SESSIONS, THOUGHTS,
 * MEMORY, PROGRESS — which are the real page's four `?tab=` values, not its
 * `?view=` values — so `?view=thoughts` resolves to index 1 and the page renders
 * at whatever `?tab=` says, exactly as it does today. That is dead vocabulary
 * rather than a defect, and converting `?tab=` to `?view=` is precisely the
 * per-leaf pass p3 exists for (31 URL-bound `?tab=` sub-views plus 11 that are
 * not addressable at all — inventory 7c43ed26 §6.5). Rewriting all 31 lists here
 * on a p2 agent's judgement would be that pass, done without the analysis and
 * without the owner.
 */
export const LEAF_SECTIONS: Record<string, readonly string[]> = {
  // TWO SECTIONS, RULED (START summary S2, 2026-09-15). The Inbox/Staging
  // toggle is the one sub-state on this leaf that is a PARTITION — a different
  // set of rows, which is the shape `?view=` is for. `kind` and `project` are
  // facets OVER one set and stay their own query params. The old single
  // `["INBOX"]` made `?view=` a no-op and left the partition unaddressable, so
  // a staged item could not be linked to at all.
  // BOARD APPENDED 2026-10-29 (okuro-kanban b6, owner ruling: the board is
  // a SECTION of START · INBOX, not a new leaf). Appended, so `?view=surfaced`
  // and `?view=staging` keep their indices. It is not a partition of rows like
  // the other two but a regrouping of the same open work by project and lane.
  "start/inbox": ["SURFACED", "STAGING", "BOARD"],
  "start/now": ["NOW"],
  "know/repos": ["REPOS"],
  // THE THREE MODES PLUS THE ROOTS PANEL, RULED (KNOW summary Q7 / Q-C1).
  // The old `["INDEX","ROOTS"]` named nothing the page has: the modes lived in
  // `useState`, so a code search could not be linked and a reload lost the
  // mode AND the query, while `?view=roots` resolved to index 1 and silently
  // did nothing. `INDEX` is retired — it was never a view. SEMANTIC is first
  // because it is the page's default, so no address moves.
  "know/cortex": ["SEMANTIC", "CODE", "ROUTE", "ROOTS"],
  // THE THREE EDITOR SURFACES PLUS THE GRAPH — and ARCHIVED IS RETIRED
  // BECAUSE IT DOES NOT EXIST. `notesApi.list` takes an `archived` flag
  // (`lib/api.ts:1353`) and `notes.tsx` never passes it, so `archived=false`
  // always and `?view=archived` addressed a view with no implementation.
  // LIVE is first because it is the page's own default (`useState("wysiwyg")`),
  // so the bare `/know/notes` opens what it always opened.
  "know/notes": ["LIVE", "SOURCE", "SPLIT", "GRAPH"],
  // FOUR LENSES, RULED (KNOW summary Q7, 2026-09-15). GALLERY · TABLE · GRAPH
  // · TIMELINE are four geometries over ONE node set, and the page held them in
  // `useState` — so no lens could be linked, bookmarked or reloaded. The old
  // single `["GRAPH"]` named the lens that is NOT the default, so `?view=graph`
  // resolved to index 0 and landed on GALLERY: dead vocabulary that pointed the
  // wrong way. GALLERY is first because it is the page's own default, so no
  // existing address moves.
  "know/knowledge": ["GALLERY", "TABLE", "GRAPH", "TIMELINE"],
  "know/brain": ["SESSIONS", "THOUGHTS", "MEMORY", "PROGRESS"],
  "know/lessons": ["CANDIDATE", "ACTIVE", "RETIRED"],
  // FILES IS A SECTION, NOT A LEAF (feat/file-ingest, 2026-10-12): KNOW is at
  // the 8/8 nav-child ceiling, and an uploaded file is the same idea as a
  // corpus — documents made searchable. The mount dispatches on it
  // (`../mounts/know-corpora.tsx`); `/files` redirects here (`routes.ts`).
  // GAPS (feat/library-gaps) reads the same library from the other side: what
  // a project asks about that no ingested file covers. COMPARE
  // (feat/library-consensus): what the uploaded files say about one topic —
  // agreements, contradictions, open questions, with locators. DISCOVER
  // (feat/library-discover-ui): open-licence books, papers and standards that
  // match the project, to ingest, plus scheduled watches.
  "know/corpora": ["CORPORA", "FILES", "GAPS", "COMPARE", "DISCOVER"],
  "know/sources": ["SOURCES"],
  "work/bridge": ["PROVIDERS"],
  // TWO SECTIONS, ruled jointly with FLOW (spec Q1 option A). The single
  // `["WORKFLOWS"]` addressed nothing — it was the leaf's own name, so
  // `?view=workflows` resolved to index 0 and rendered the gallery you were
  // already on. The blank canvas had `?new=1`, a parameter outside the shell's
  // grammar, and the document id had `?id=`; both are now the shell's own:
  // `/work/workflows/{id}` for a document, `?view=new` for a blank one.
  "work/workflows": ["GALLERY", "NEW"],
  // TWO SECTIONS, and the second one is new. `DIAGRAMS` addressed NOTHING:
  // there is no diagrams mode — Mermaid is a toggle inside the editor — so
  // `?view=diagrams` resolved to index 1 and rendered the identical gallery.
  // Dead IA vocabulary, and the kind that reads as a working page.
  //
  // The blank canvas had `?new=1`, a parameter outside the shell's grammar,
  // and a document had `?id=`. Ruled jointly with WORKFLOWS (FLOW spec Q1
  // option A): `/work/flow/{id}` for a document, `?view=new` for a blank one.
  // `?embed=1` STAYS a query — it is a MODE, not a section, and PRISM embeds
  // it cross-leaf.
  "work/flow": ["FLOWS", "NEW"],
  "work/agents": ["LIVE", "ROLES", "TOOLS"],
  // GANTT REPLACED SCHEDULES IN p2, and both halves of that were measured.
  // GANTT is a ruled address — `LEGACY_VIEWS` sends `/work/gantt` here
  // (`routes.ts:274`) and `mounts/work-tasks.tsx` now dispatches on it, which is
  // the "no change to the route table" that table's comment promised.
  // SCHEDULES went because it addressed nothing: it was a section of the Phase 4
  // sketch, and the real page renders its recurring definitions INLINE
  // (`pages/tasks.tsx:116-141`) rather than as a second view. It was never a
  // live URL either — live sub-views are `?tab=`, not `?view=` — so no bookmark
  // moves. The real scheduled-things leaf is SYSTEM/SCHEDULED.
  // SCHEDULES IS BACK, AND THIS TIME IT ADDRESSES SOMETHING — ruled (TASKS
  // spec Q3, 2026-09-15). p2 REMOVED a SCHEDULES section precisely because it
  // addressed nothing; the recurring definitions render inline below the run
  // list, which measures 8,238px tall, so nobody scrolls to them. AGENTS
  // already links here expecting to land on them (`?focus=<defId>`), which is
  // the use case that makes the label real rather than aspirational.
  //
  // It is NOT the same thing as SYSTEM/SCHEDULED: these are recurring TASK
  // DEFINITIONS, that leaf holds the daemon's timers. The distinction is named
  // in the UI rather than left to be inferred.
  "work/tasks": ["RUNS", "GANTT", "SCHEDULES"],
  // THE TIME WINDOW IS THE SECTION — ruled (WORK/PROJECTS spec Q3, 2026-09-15).
  // The two labels this replaces, REGISTERED and PROVISIONAL, addressed
  // NOTHING: the page has no registered-vs-provisional view and `provisional`
  // is a chip on a card (`projects.tsx:196`), so `?view=provisional` rendered
  // the identical page. Dead vocabulary in the IA.
  //
  // The window is the filter you actually change, and "what moved in 14 days"
  // is the address worth pasting. It lived in `useState`, so no view of the
  // board could be linked and a reload always returned to 14 days.
  "work/projects": ["TOUCHED", "QUARTER", "ALL"],
  // ONE SECTION, AND IT IS HONEST RATHER THAN ASPIRATIONAL. The chat page's
  // sub-state is WHICH CONVERSATION, and that is a detail segment —
  // `/work/chat/{sessionId}` — not a partition over one set. Declaring a second
  // label here would put a `?view=` slug in the grammar that the page has no
  // dispatch for, which is the dead vocabulary the p2 pass spent itself
  // removing. A real section arrives if the page grows one.
  "work/chat": ["CHAT"],
  // THE TWO MODES ARE THE TWO SECTIONS — Q-L5, ruled. `["SESSIONS"]` named a
  // surface the SHELL could not address: the two modes the page has — a guided
  // interview and the four-step manual flow — sat in `useState`, so the manual
  // flow (ingest, analyze, research, render) had no address at all and
  // `?view=sessions` resolved to index 0, the guided view. GUIDED is first
  // because it is the page's own default, so no address moves.
  //
  // ONE CORRECTION TO THE p3 SPEC, READ FROM SOURCE AND THEN MEASURED. The
  // spec says "the declared section SESSIONS renders nothing — no code lists
  // sessions and `/api/resonance/sessions` has no caller". Both halves are
  // wrong: `components/resonance/interview-session.tsx` calls `sessionList`
  // and renders a "Resume a session" list of each session's goal, status and
  // completeness inside the GUIDED view. Measured on this box:
  // `GET /api/resonance/sessions` answers 200 with `{sessions: []}`, so the
  // list is BUILT AND EMPTY — which is why it looks absent.
  //
  // SESSIONS is therefore retired because it is not a SECTION — it is a list
  // inside one — and not because the feature is missing. Q-L5's option B
  // ("build the session list when RESONANCE gets a feature pass") is already
  // done, which is worth knowing before anyone schedules it again.
  "deliver/resonance": ["GUIDED", "MANUAL"],
  "deliver/assets": ["ICONS"],
  "deliver/podcast": ["EPISODES"],
  // PRODUCE'S TABS ARE ITS SECTIONS (okuro-ai-abilities D4 + p0 Q2, approved):
  // Make · Made · Lists · Models · Abilities. MAKE first — it is the front
  // door. LISTS is the Prompt Sets list library (owner decision 119d44b4 Q1,
  // P6). MODELS is every installed model across the Modules with its facts
  // (model shelf M4, owner decision a53b0c2e (1)). A sibling page section goes
  // next to them: its label here, its page as one row of SECTION_PAGES in
  // mounts/produce-sections.tsx — nothing else.
  // STUDIO is okuro-studio's node flow (owner, 2026-10-31): words -> picture
  // -> clip …, one node per live Module, beside Make and Made.
  // ARENA, the blind arena (owner 2026-11-04, paraphrased: judge the models, in
  // normal okuro and inside an isolation: same words, two models, names hidden), is a
  // VIEW INSIDE MODELS since 2026-11-28 (owner, batch 1 item 3 B: seven sections were
  // over the shell's SectionSwitch range): `?view=models&arena=1`, opened from Models'
  // band (`ArenaSwitch`, components/produce/models-tab.tsx). Every old `?view=arena`
  // address redirects there (`routes.ts::legacyRedirect`).
  // An ability opened is `/deliver/produce/{ability}?view=abilities` (p4).
  "deliver/produce": ["MAKE", "MADE", "STUDIO", "LISTS", "MODELS", "ABILITIES"],
  // THREE ADDRESSES, ruled onto the grammar FLOW and WORKFLOWS already took
  // (p3 SLIDES spec section 4). The leaf used to declare ONE section and open
  // `decks[0]` on arrival, so a deck could not be linked -- on the leaf whose
  // whole purpose is sending a deck to somebody. DECKS is the gallery at the
  // bare address, EDIT and PLAY are the two things you do to a deck that the
  // path names.
  "deliver/slides": ["DECKS", "EDIT", "PLAY"],
  // DELIVER/PEOPLE (GRAPH · DIRECTORY) RETIRED 2026-11-04 (owner decision N7)
  // and PEOPLE-NG took its name back on 2026-11-19 (W5): `?view=directory`
  // keeps its slug; `?view=graph` means MAP — the same picture, owner at the
  // centre (`SECTION_ALIASES`).
  // TWO SECTIONS ADDED IN p2, BOTH RULED, AND ONE DELIBERATELY NOT ADDED.
  // DECK is `LEGACY_VIEWS`'s `/prism/deck` (`routes.ts:275`); REDLINE is
  // the owner's ruling of 2026-09-14 (memory 0e3cfeaa, "redline lives at
  // /deliver/prism?view=redline"). `mounts/deliver-prism.tsx` dispatches both.
  // GALLERY IS ABSENT ON PURPOSE — `prism-gallery` has no ruling ("I don't know.
  // Prism is work in progress"), so it stays at its legacy path and is named in
  // `routes.ts::UNHOMED` instead of being given a section nobody chose.
  "deliver/prism": ["DOCUMENTS", "DECK", "REDLINE"],
  // PEOPLE — PEOPLE-NG until W5 (okuro-people-ng PLAN v2 §5). MAP first: the
  // ecomap is the page's front door. A person's 360 opens as a panel from MAP
  // and DIRECTORY, a channel's resolution from CHANNELS; HATS are the owner's
  // own roles. COMPOSE (profile v2, contract cc075887): one text to many
  // recipients. The slugs are load-bearing: the 3.3.0 tour cues
  // `page:deliver.people.hats` and `.compose` (tours.json fu-40).
  "deliver/people": ["MAP", "DIRECTORY", "CHANNELS", "HATS", "COMPOSE"],
  // TIERS: which tier this host is on and what each does (`/system/about/tiers`, `/about/tiers`).
  // TERMS: the terms of use in full and the user's recorded acceptance
  // (owner decision 2026-10-12: accepted at install, shown in About).
  "system/about": ["ABOUT", "TIERS", "TERMS"],
  // The slugs `embed`, `stt` and `tts` are load-bearing: LEGACY_VIEWS maps
  // /settings/embed|stt|tts onto ?view= with exactly these spellings, so a
  // rename here silently sends three live bookmarks back to section 0.
  // STT and TTS MOVED OUT (okuro-ai-abilities B12, p4): voice set-up lives in
  // PRODUCE · Abilities · Speak (voices) and Listen (its Details). The old
  // `?view=stt|tts` and `/settings/stt|tts` addresses redirect there
  // (`routes.ts` legacyRedirect / LEGACY_VIEWS).
  // BACKUPS: owner's ruling 2026-10-10 — the backup directory (config.yaml
  // `backup.dir`) is changeable after onboarding, beside EMBED.
  // MODELS: Onboarding v2 M3 — where NEW models land (the model store,
  // `conventions.ai_models.pull_store`), the backup-location pattern.
  // NOTIFICATIONS: okuro's own notifications on this device (owner ruling
  // 2026-11-03, replacing ntfy) — the switch and the test button. LAST, so no
  // earlier section's index moves; the test notification's tap lands here.
  "system/settings": ["GENERAL", "EMBED", "BACKUPS", "MODELS", "NOTIFICATIONS"],
  // FOUR SECTIONS, RULED (Q-L1 option A, "the page's own tab order"). The old
  // `["PROFILES","BRANDS"]` was wrong three ways at once, all measured:
  // `?view=profiles` and `?view=entries` BOTH left the page on Brands; the two
  // declared slugs were in the opposite order from the rendered strip, which
  // under the direction law is a contradiction; and ENTRIES and REVIEW had no
  // section at all, so two of four sub-views were unaddressable.
  // BRANDS is first because it is the page's own default, so no address moves.
  "system/stacks": ["BRANDS", "PROFILES", "ENTRIES", "REVIEW"],
  // ONE SECTION, BECAUSE THE PAGE HAS ONE VIEW. The three slugs that stood
  // here — DAEMON, TIMERS, RECURRING — were Phase-4 sketch vocabulary and
  // addressed nothing: measured, `/system/scheduled?view=timers` left the URL
  // and the pane identical with all three panels still stacked, because the
  // page has no sub-view mechanism at all (no `useUrlTab`, no Radix Tabs, no
  // `useState` mode). They were also in a DIFFERENT ORDER from the rendered
  // panels (Recurring, Daemon, Timers), which under the direction law is a
  // contradiction rather than a label.
  //
  // NOT SPLIT INTO THREE REAL SECTIONS, which was p3's Q1 option A. Ruled B:
  // "One place for everything that runs on a clock, across three layers" is a
  // product decision recorded in the page's own header comment, and the column
  // collapse that made splitting attractive has its own one-line fix (the
  // identity-column floor in `components/schedule/cells.tsx`). Splitting the
  // IA to relieve a layout bug would be fixing the symptom one layer up.
  //
  // `["SCHEDULED"]` RATHER THAN `[]`, AND THAT IS NOT A PREFERENCE. Q-L1's
  // proposal column says `[]` for this leaf, and `[]` is REFUSED by this
  // module's own invariant — `shell/tests/sections.test.ts`, "gives every
  // declared leaf at least one section", `expect(sections.length)
  // .toBeGreaterThan(0)`. One section named for the leaf is also what every
  // other no-sub-view leaf declares (`system/services: ["SERVICES"]`,
  // `start/now: ["NOW"]`), and section 0 is the bare address, so nothing emits
  // a `?view=` for it and no URL changes meaning.
  "system/scheduled": ["SCHEDULED"],
  // THE FIVE DECLARED SECTIONS ARE NOW REAL — Q-L1, ruled. The list is
  // unchanged: it was already five-for-five in the page's own rendered order,
  // and the only thing missing was a mechanism. What it cost before, measured:
  // `?view=storage` and `?view=machine` both left the page on Services.
  //
  // TWO SPELLINGS DIVERGE FROM THE PAGE'S OLD `?tab=` VALUES AND BOTH ARE THE
  // BETTER NAMES: CHECKS rather than `services`, because SYSTEM has a SERVICES
  // *leaf* two labels along this rail and the tab is doctor checks; MACHINE
  // rather than `system`, because the topic is already SYSTEM. The two old
  // spellings keep resolving through `SECTION_ALIASES` above, so a live
  // `?tab=system` bookmark lands on MACHINE rather than silently on CHECKS.
  "system/health": ["CHECKS", "MACHINE", "STORAGE", "SCHEDULES", "CORTEX"],
  "system/services": ["SERVICES"],
  // RULES APPENDED 2026-11-20 (owner decision A): the design rulebook — the
  // one editable, versioned source for usage rules (type roles, binding,
  // templates, collapse widths, thresholds, component guidance). A section,
  // not a leaf: SYSTEM is 8/8, and the rules are edited where the kits are.
  "system/design": ["KITS", "RULES"],
  // ONE PAGE, NO SECTIONS: usage, holders and history read top to bottom.
  "system/gpu": ["GPU"],
};

/**
 * A SLUG A LEAF USED TO ANSWER TO, AND THE SECTION IT MEANS NOW.
 *
 * Every leaf pass so far could convert `?tab=` to `?view=` without touching a
 * spelling, because the page's tab values and the declared section names were
 * the same words (BRAIN: sessions/memory/progress/thoughts). HEALTH is the
 * first leaf where the spelling itself changes, and it changes for a reason
 * the shell can see: the page called its doctor-check tab `services` while
 * SYSTEM has a SERVICES *leaf* two labels along the same rail, and it called
 * its hardware tab `system` inside `/system/…`. Both new names are better.
 *
 * WITHOUT THIS TABLE A LIVE BOOKMARK DOES NOT ERROR, IT LIES. `viewIndexFrom`
 * resolves an unknown slug to 0, so `?tab=system` — the hardware tab — would
 * land silently on CHECKS and look like the page simply opened on its default.
 * That is the failure mode this project has now met three times: a wrong
 * answer that is indistinguishable from a right one.
 *
 * ONE DIRECTION ONLY. Nothing ever WRITES an alias — `pathWithView` emits the
 * canonical slug — so an alias can only ever be read off an incoming URL.
 */
export const SECTION_ALIASES: Record<string, Readonly<Record<string, string>>> = {
  "system/health": { services: "checks", system: "machine" },
  // The old PEOPLE leaf's GRAPH (N7) is MAP. Before W5 a special case in
  // `routes.ts::legacyRedirect` consumed `?view=graph`; `/deliver/people` is
  // canonical again, so the old section spelling is read here like any other.
  "deliver/people": { graph: "map" },
};

/**
 * WHAT IS STILL IN DEVELOPMENT — the one declaration of the release switch for
 * shell surfaces. Absent means `live`; only `dev` is ever written here.
 *
 *   "<topic>/<leaf>"            the whole leaf (slug spelling, as `LEAF_SECTIONS`)
 *   "<topic>/<leaf>/<section>"  one section (its `?view=` slug)
 *
 * A `dev` surface is visible on an install that switched the
 * {@link PREVIEW_FEATURE} feature on, and absent everywhere else — the rail,
 * the phone shell, the section switches and the router all read it through
 * `sectionsFor` and `ia.ts::iaFor`, the same way `GATED_LEAVES` drops GPU on
 * air. Addressed directly on release, a dev section resolves like an unknown
 * slug (section 0) and a dev leaf like an unknown leaf.
 *
 * WHY THE FEATURE REGISTER AND NOT A NEW FLAG. okuro already knows "release vs
 * the developer's box": `okuro.features` declares a feature `default=False`,
 * the release ships it off, and an install opts in via `features:` in
 * `~/.okuro/config.yaml`. The server stamps every enabled feature into
 * index.html as `<meta name="okuro-features">` (`web/app.py::_index_html`), so
 * this is read SYNCHRONOUSLY at module load and a dev surface is never painted
 * for one frame — the async `/api/features` route gate could not promise that.
 *
 * TWO RULES, both held by `shell/tests/sections.test.ts`: a section 0 is never
 * dev (it is the bare address), and a dev leaf is its topic's LAST (`pathFor`
 * addresses by index and the glyph table is parallel to the full list).
 *
 * Marked 2026-10-05: nothing. Every declared section and leaf renders a real
 * page today; the table is the switch, ready for the next unfinished one.
 */
export type Maturity = "live" | "dev";

export const SURFACE_MATURITY: Readonly<Record<string, Maturity>> = {};

/** The `okuro.features` entry that shows dev surfaces. Declared in `features.py`. */
export const PREVIEW_FEATURE = "preview-surfaces";

/** Features the server stamped into index.html as on; empty outside it (vite, tests). */
export function pageFeatures(): ReadonlySet<string> {
  if (typeof document === "undefined") return new Set();
  const raw =
    document.querySelector<HTMLMetaElement>('meta[name="okuro-features"]')?.content ?? "";
  return new Set(raw.split(/\s+/).filter(Boolean));
}

/** Whether dev surfaces show on this page — read once, like the edition. */
export const PREVIEW: boolean = pageFeatures().has(PREVIEW_FEATURE);

/**
 * Is `key` (a leaf or a leaf/section key, see above) visible? `maturity` is a
 * parameter only so the tests can declare a dev surface the product has none of.
 */
export function surfaceVisible(
  key: string,
  preview: boolean = PREVIEW,
  maturity: Readonly<Record<string, Maturity>> = SURFACE_MATURITY,
): boolean {
  return preview || maturity[key] !== "dev";
}

/**
 * A leaf's sections, or the placeholder set while it has none — WITHOUT the
 * dev sections unless `preview`. Every consumer (router, switches, mounts)
 * resolves slugs through here, so a hidden section shifts no meaning.
 */
export function sectionsFor(
  topic: TopicId | string,
  leaf: string,
  preview: boolean = PREVIEW,
  maturity: Readonly<Record<string, Maturity>> = SURFACE_MATURITY,
): readonly string[] {
  const all = LEAF_SECTIONS[`${topic}/${leaf}`] ?? PLACEHOLDER_SECTIONS;
  if (preview) return all;
  const kept = all.filter((s) =>
    surfaceVisible(`${topic}/${leaf}/${s.toLowerCase()}`, false, maturity),
  );
  return kept.length === all.length ? all : kept;
}

/** The canonical slug an incoming one means, for this leaf. Identity by default. */
export function canonicalSectionSlug(
  topic: TopicId | string,
  leaf: string,
  slug: string,
): string {
  return SECTION_ALIASES[`${topic}/${leaf}`]?.[slug] ?? slug;
}

/** A section's URL spelling. `RUNS` -> `runs`, same rule as a leaf slug. */
/** A section's display label, title case — the plate's kit decides the rendered
 *  case. One spelling for every control that names a section: the segmented
 *  `SectionSwitch` and the vertical rail in `mounts/know-corpora.tsx`. */
export function sectionLabel(section: string): string {
  return section.charAt(0) + section.slice(1).toLowerCase();
}

export function sectionSlugs(
  topic: TopicId | string,
  leaf: string,
  preview: boolean = PREVIEW,
): string[] {
  return sectionsFor(topic, leaf, preview).map((s) => s.toLowerCase());
}

/**
 * A DETAIL ADDRESS BELONGS TO ONE SECTION. `/{topic}/{leaf}/{id}` opens the
 * leaf's item page, and some leaves file that page under a section other than
 * their first: a PEOPLE person page is DIRECTORY's (ruling B), so the bare
 * `/deliver/people/{id}` that todo links and co-presence (`CO_ROUTES`) carry
 * selects DIRECTORY — for the switch, the chat's view context and every other
 * reader of `resolveEntry`, from this one entry. A todo stored before W5
 * carries `/deliver/people-ng/{id}`; `routes.ts::LEAF_RENAMES` respells it.
 */
export const DETAIL_SECTIONS: Readonly<Record<string, string>> = {
  "deliver/people": "directory",
};

/** The section index a leaf's detail address selects, or null when it has none of its own. */
export function detailSectionIndex(topic: TopicId | string, leaf: string): number | null {
  const slug = DETAIL_SECTIONS[`${topic}/${leaf}`];
  if (!slug) return null;
  const i = sectionSlugs(topic, leaf).indexOf(slug);
  return i < 0 ? null : i;
}
