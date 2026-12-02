// SPDX-License-Identifier: Apache-2.0
/**
 * THE INFORMATION ARCHITECTURE, verbatim from Figma r21uoRRsv3ycN3QdNYI1Nk.
 *
 * Extracted 2026-09-13 via the Figma REST API — not from screenshots and not
 * from a prior session's claims. `OKURO-NAV-ELEMENT` exposes exactly
 * `nav-child-1..8`, and DELIVER uses all eight, so this IA sits at its hard
 * ceiling: a ninth item under any topic is a COMPONENT change, not a data edit.
 *
 * FOUR LIVE LEAVES HAD NO FIGMA HOME and the owner placed them 2026-09-14:
 * PROJECTS under WORK (projects are run work), LESSONS and CORPORA under KNOW
 * (both are knowledge), DESIGN under SYSTEM (system setup). That takes SYSTEM
 * to 8/8 — a SECOND topic at the hard ceiling alongside DELIVER.
 *
 * CHAT WAS THE FIFTH, placed by the owner 2026-09-24. `/chat` shipped as a
 * full-page route declared in `app.tsx` above the splat, with no leaf, because
 * homing it is an IA ruling rather than a routing detail. That made it
 * UNREACHABLE IN THE DESKTOP APP, which is a pywebview window (then
 * WebKitGTK, Qt/Chromium since 2026-10-13) and has no address bar — an unlisted route can only be typed, and there is nowhere to
 * type it. The owner ruled WORK and accepted the consequence: chat now renders
 * inside the shell frame rather than full-page.
 *
 * KNOW sits at 7/8 and WORK now at 7/8. SYSTEM took its eighth with GPU
 * (2026-10-03), so the whole IA has three free slots, none under SYSTEM.
 *
 * EACH WAS APPENDED, NOT INSERTED. Order is the direction law and `pathFor`
 * addresses a leaf by INDEX, so inserting would silently repoint every
 * remembered index and every existing bookmark below the insertion point.
 * Appending leaves all existing indices untouched. Position WITHIN a topic was
 * not ruled on; a different left-to-right order is a deliberate edit here plus
 * a redirect for anything that moved.
 */

import { PREVIEW, SURFACE_MATURITY, surfaceVisible, type Maturity } from "./views/sections";

export type TopicId = "start" | "know" | "work" | "deliver" | "system";

export interface Topic {
  readonly id: TopicId;
  /** The bar label. Rendered at weight 900, tracking .14em. */
  readonly label: string;
  /**
   * The topic TAGLINE — DATA ONLY AS OF R1, NOT RENDERED ANYWHERE.
   *
   * It used to be the content container's title. The owner ruled R1 on
   * 2026-09-14: *"Title should be the leaf title. Right now settings say 'Setup
   * your personal okuro' which stays the same everywhere and just wastes
   * space."* So `.c-title` renders `titles[sub]` below, and this string is read
   * by nothing — `TopicBar` was its only reader, measured before the change
   * (one hit, `TopicBar.tsx:256`), and the whole frontend has no other.
   *
   * KEPT RATHER THAN DELETED because it is the only place the five topics'
   * one-line descriptions are written down, and a later shell-level pattern
   * (a topic overview, a tooltip on the rail, a document title) is the obvious
   * consumer. Deleting it would throw away authored copy to save five strings.
   * If nothing claims it by p5, delete it at the cutover.
   */
  readonly title: string;
  /**
   * Sub-items, in physical left-to-right order. Order IS the direction law.
   *
   * THESE ARE THE RAIL'S LABELS and they are authored UPPERCASE because that
   * is the rail's own typography. They are NOT the document title — see
   * `titles`.
   */
  readonly kids: readonly string[];
  /**
   * THE LEAF TITLES — one per `kids` entry, same order, and the string the
   * content container renders as the document's one `<h1>` (R1, `86b8f1f0`).
   *
   * WHY A SECOND ARRAY RATHER THAN `kids[i]` DIRECTLY. The owner's own example is
   * *"'Scheduled' for example"* — title case, not `SCHEDULED`. Case is steered
   * by the design system and never hardcoded (Q6, `0d37d05e`): the kit's
   * `--type-display-transform` decides whether the rendered glyphs are upper or
   * lower, so the AUTHORED string has to be the neutral one. Under the active
   * `standard` kit that transform is `uppercase` and this paints SCHEDULED;
   * under `okuro-ds` it paints Scheduled. Reusing the rail's uppercase label as
   * the title would have hardcoded the case into the data, where no kit can
   * reach it.
   *
   * AND WHY NOT DERIVED AT RENDER TIME. All 31 leaves happen to be single
   * words, so `kid[0] + kid.slice(1).toLowerCase()` is correct for every one of
   * them today — and silently wrong for the first two-word leaf. Authored, with
   * `sections.test.ts` asserting `titles[i].toUpperCase() === kids[i]` and
   * equal lengths, the pair cannot drift and a two-word leaf is a deliberate
   * edit rather than a rendering accident.
   */
  readonly titles: readonly string[];
}

export const FULL_IA: readonly Topic[] = [
  {
    id: "start",
    label: "START",
    title: "Start with okuro now",
    kids: ["INBOX", "NOW"],
    titles: ["Inbox", "Now"],
  },
  {
    id: "know",
    label: "KNOW",
    title: "Everything you and your agents know inside okuro",
    // SOURCES APPENDED 2026-10-04 (feat/sources): follow creators / links /
    // collections. Appended, not inserted, so no existing index moves. KNOW is
    // now 8/8, the nav-child ceiling.
    kids: ["REPOS", "CORTEX", "NOTES", "KNOWLEDGE", "BRAIN", "LESSONS", "CORPORA", "SOURCES"],
    titles: ["Repos", "Cortex", "Notes", "Knowledge", "Brain", "Lessons", "Corpora", "Sources"],
  },
  {
    id: "work",
    label: "WORK",
    title: "Run the work",
    kids: ["BRIDGE", "WORKFLOWS", "FLOW", "AGENTS", "TASKS", "PROJECTS", "CHAT"],
    titles: ["Bridge", "Workflows", "Flow", "Agents", "Tasks", "Projects", "Chat"],
  },
  {
    id: "deliver",
    label: "DELIVER",
    title: "Ship it to the right shape",
    // PRODUCE REPLACES STUDIO IN ITS SLOT, AND MEDIA FOLDS INTO PRODUCE'S MADE
    // (okuro-ai-abilities D4, ruled 2026-09-25): one place for all local AI —
    // Make · Made · Abilities. DELIVER drops to 7/8, freeing a slot. The
    // removal shifts the leaves right of MEDIA by one INDEX; their SLUGS (the
    // addresses people bookmark) do not move, and the old `/deliver/studio` and
    // `/deliver/media` addresses redirect (`routes.ts` LEGACY).
    // PEOPLE-NG APPENDED 2026-10-29 (okuro-people-ng PLAN v2 §5): owner hats,
    // relations and channels beside the old PEOPLE leaf.
    // PEOPLE RETIRED 2026-11-04 (owner decision N7, contract r2): its reads
    // went to the agent level with G1, so it could only show blanks. Removing
    // it shifts PRISM and PEOPLE-NG one INDEX left; their SLUGS do not move,
    // and `/deliver/people` + `/people` redirect to PEOPLE-NG (`routes.ts`
    // LEGACY). DELIVER is 7/8.
    // PEOPLE-NG RENAMED PEOPLE 2026-11-19 (owner, PEOPLE-PORT W5): the old
    // PEOPLE is fully ported, so the leaf takes its name back. Same INDEX, new
    // SLUG (`people-ng` -> `people`): `/deliver/people-ng`, `/people-ng` and
    // `/people` redirect with their tail and whole query (`routes.ts`
    // LEAF_RENAMES). The leaf's own address lives once, in
    // `components/people-ng/person/model.ts::PEOPLE_LEAF`.
    kids: ["RESONANCE", "ASSETS", "PODCAST", "PRODUCE", "SLIDES", "PRISM", "PEOPLE"],
    titles: ["Resonance", "Assets", "Podcast", "Produce", "Slides", "Prism", "People"],
  },
  {
    id: "system",
    label: "SYSTEM",
    title: "Setup your personal okuro",
    // MODELS RETIRED (okuro-ai-abilities B12, p4): one place for all local AI is
    // PRODUCE · Abilities; `/system/models` and `/models` redirect there
    // (`routes.ts` LEGACY_VIEWS). SYSTEM drops to 7/8. Experts keep the CLI
    // (`okuro models …`) and each ability's folded Details.
    // GPU APPENDED 2026-10-03 (P6, owner ruling 418c2287): live usage, who
    // holds each GPU and what allowed it, and the history. SYSTEM is now 8/8,
    // the nav-child ceiling. It is EDITION-GATED — see `GATED_LEAVES` below —
    // and it is the LAST leaf on purpose: dropping it on air moves no index.
    kids: ["ABOUT", "SETTINGS", "STACKS", "SCHEDULED", "HEALTH", "SERVICES", "DESIGN", "GPU"],
    titles: ["About", "Settings", "Stacks", "Scheduled", "Health", "Services", "Design", "GPU"],
  },
] as const;

/**
 * LEAVES THAT EXIST ONLY ON SOME EDITIONS — `"<topic>/<KID>"` -> the editions
 * that do NOT have them.
 *
 * GPU management is advanced and pro only; an `air` install has no GPU, and the
 * owner ruled it gets none of it — not shown, not run (418c2287). The server is
 * the one gate (`ai_models.edition`); it writes the answer into index.html as
 * `<meta name="okuro-edition">`, read here SYNCHRONOUSLY at module load, so the
 * leaf is absent from the first frame on and every consumer of `IA` — the rail,
 * the phone shell, the router, pins — agrees without a check of its own. An
 * address to a dropped leaf then resolves like any unknown leaf.
 *
 * A GATED LEAF MUST BE ITS TOPIC'S LAST: `pathFor` addresses by index and the
 * glyph table (`icons.tsx`) is parallel to the FULL list, so removing the tail
 * shifts nothing. `routes.test.ts` holds that.
 */
export const GATED_LEAVES: Readonly<Record<string, readonly string[]>> = {
  "system/GPU": ["air"],
};

/** The edition the server stamped into index.html; "" outside it (dev, tests). */
export function pageEdition(): string {
  if (typeof document === "undefined") return "";
  return (
    document.querySelector<HTMLMetaElement>('meta[name="okuro-edition"]')?.content ?? ""
  ).toLowerCase();
}

/**
 * `ia` without the leaves `edition` does not have, and — unless `preview` —
 * without the leaves `views/sections.ts::SURFACE_MATURITY` marks `dev`. One
 * filter for both gates, so every consumer of `IA` agrees on both. Pure, for
 * the tests; `preview` defaults to true so an edition-only call drops nothing
 * else.
 */
export function iaFor(
  ia: readonly Topic[],
  edition: string,
  preview = true,
  maturity: Readonly<Record<string, Maturity>> = SURFACE_MATURITY,
): readonly Topic[] {
  return ia.map((t) => {
    const drop = t.kids.map(
      (k) =>
        (GATED_LEAVES[`${t.id}/${k}`] ?? []).includes(edition) ||
        !surfaceVisible(`${t.id}/${k.toLowerCase()}`, preview, maturity),
    );
    if (!drop.some(Boolean)) return t;
    return {
      ...t,
      kids: t.kids.filter((_, i) => !drop[i]),
      titles: t.titles.filter((_, i) => !drop[i]),
    };
  });
}

export const IA: readonly Topic[] = iaFor(FULL_IA, pageEdition(), PREVIEW);

/** The `--sh-topics` token must agree with the IA or the content formula is wrong. */
export const TOPIC_COUNT = IA.length;

export function topicIndex(id: TopicId): number {
  return IA.findIndex((t) => t.id === id);
}

export function topic(id: TopicId): Topic {
  const t = IA.find((x) => x.id === id);
  if (!t) throw new Error(`unknown topic: ${id}`);
  return t;
}

/**
 * THE ONE `<h1>` A ROUTE PUTS IN THE FRAME — R1.
 *
 * Clamped rather than checked: `resolveEntry` already guarantees a valid leaf
 * index for every address it resolves, so an out-of-range read here would mean
 * the resolver was bypassed. Falling back to the first leaf keeps the heading
 * present in that case, because a document with no `<h1>` is a worse failure
 * than a document with the wrong one.
 */
export function leafTitle(t: Topic, leafIndex: number): string {
  return t.titles[leafIndex] ?? t.titles[0] ?? t.label;
}
