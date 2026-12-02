// <!-- AGENT_HEADER
// role: code
// purpose: "WHAT DO YOU WANT TO MAKE?" — okuro-studio's goal-first start (owner
//   2026-11-18: "I don't understand what to hook where, what is active, what
//   can be used. A dummy user needs to be able to do this."). Pure logic, no
//   React. The cards are GENERATED from the live palette (owner generality
//   rule 2026-11-07), never written per model or Module: for each medium a
//   user can bring (START_MEDIA — words typed into a Words node; a picture, a
//   sound or a clip in a "Picture or sound" node, make-input's ACCEPT) and each
//   medium a Module makes, the shortest chain of Modules from one to the
//   other. A step takes a medium on a port by the canvas's own rule (studio-
//   graph `feeds`, the twin of studio_plan.feeds that wire_rules.json holds to
//   the same cases), and every flow a card builds passes the canvas's
//   `wireRule` once its start holds its medium (studio-goals.test.ts).
//   The search is studio_readable.path_to_words' (the reader's shortest way:
//   breadth first, at most MAX_STEPS, no medium visited twice, ties by palette
//   order) with three differences a person's flow needs:
//   (1) a step's other required WORDS ports are filled by a Words node the
//       user types into (the reader cannot type, a person can) — any other
//       required port the chain does not feed rules the step out;
//   (2) a step that is not ready still counts: a chain of ready steps always
//       wins, else the shortest one shows, and each step that is not ready
//       carries its readiness (lib/readiness: its words and its one fix);
//   (3) no frame step: a flow has no node that takes a frame out of a clip.
//   Which cards (at most MAX_CARDS): one per medium okuro makes, its best way
//   (ready, then fewest steps, then fewest words to add), AND one per medium
//   the user can bring that has a way at all (owner option B, 2026-11-18: a
//   sound shows "Words from a sound" even when no step for it is ready — with
//   its fix). Over the cap, the start shown most often gives up its card for
//   the medium okuro lists last (never a start's only card); a place left over
//   goes to another start's way to a medium already shown (a start not shown
//   yet first). Shown ready first. A same-medium way (a picture from a
//   picture) is never a card: the canvas's "Add a step…" has those Modules.
//   OTHER WAYS (package G, 2026-11-19): each card also carries the best way
//   from every other start to the same result that is not a card itself
//   (`others`), so the cap and one card per start hold and nothing repeats.
//   moduleWords is a Module as a sentence ("makes a picture from words") —
//   the palette menu and a Module node's subtitle say it the same way.
// index: START_MEDIA | MAX_CARDS | MAX_STEPS | GoalStep | GoalCard | nounOf
//   | goalTitle | moduleWords | stepOf | wayKey | waysFrom | wayThrough | chainSays
//   | noChainSays | notReadySays | chainLine | goalWays | goalCards | wayWords | goalDoc
//   draw-first (2026-11-19): stepOf reads what a Module's MODES run (`runs`),
//   not only its ports, and wayThrough / chainLine give Make's chain — the
//   server's studio_readable.way_through / make.chain_plan twin, one fixture
//   (tests/fixtures/studio/chain_ways.json) for both.
// AGENT_HEADER_END -->
import type { Readiness } from "./readiness";
import {
  MEDIA_WORD, feeds, nodeId, wire, type Media, type PaletteEntry, type StudioDoc, type StudioNode,
} from "./studio-graph";

/** What a user can bring to the canvas, in the order it is offered: words (a
 *  Words node) and the files a "Picture or sound" node takes (make-input's
 *  ACCEPT: image/*, audio/*, video/*). */
export const START_MEDIA: readonly Media[] = ["text", "image", "audio", "video"];

/** The most cards the picker shows. */
export const MAX_CARDS = 7;

/** The longest chain a card builds (studio_readable.MAX_STEPS: the reader's longest way). */
export const MAX_STEPS = 3;

/** One step of a chain: a Module, fed `from` on `port`, making `to`. */
export interface GoalStep {
  module: string;
  name: string;
  /** the port the chain feeds */
  port: string;
  from: Media;
  to: Media;
  /** its other required words ports: a Words node the user types into goes there */
  words: string[];
  /** the palette's own bit (as studio_readable reads it) */
  ready: boolean;
  /** the ONE readiness truth: its words and its one fix */
  readiness: Readiness;
}

/** One card: an outcome in plain words and the chain that makes it. */
export interface GoalCard {
  /** `${start}>${goal}` */
  id: string;
  start: Media;
  goal: Media;
  /** "A picture from words" */
  title: string;
  steps: GoalStep[];
  /** every step is ready */
  ready: boolean;
  /** "Other ways…" (package G): the best way from each OTHER start to the same
   *  result that is not a card itself — ready first; each can be picked */
  others?: GoalCard[];
}

const COUNT = ["", "one", "two", "three", "four"];

/** A medium as a noun in a sentence: "words", "a picture", "a 3D object" — `n`
 *  of them: "two pictures". */
export function nounOf(media: Media | null | undefined, n = 1): string {
  if (!media) return "nothing";
  if (media === "text") return "words";
  const w = MEDIA_WORD[media] ?? media;
  if (n > 1) return `${COUNT[n] ?? n} ${w}s`;
  return `${/^[aeiou]/i.test(w) ? "an" : "a"} ${w}`;
}

const capital = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

/** "a, b and c" (`last` = "and" | "or") */
function list(xs: readonly string[], last: "and" | "or"): string {
  return xs.length < 2 ? xs.join("") : `${xs.slice(0, -1).join(", ")} ${last} ${xs.at(-1)}`;
}

/** The nouns of some ports, one per medium ("two pictures" for two picture ports). */
function nouns(ports: readonly { media: Media }[]): string[] {
  const counts = new Map<Media, number>();
  for (const p of ports) counts.set(p.media, (counts.get(p.media) ?? 0) + 1);
  return [...counts].map(([m, n]) => nounOf(m, n));
}

/** A card's outcome: "A picture from words", "Words from a sound". */
export function goalTitle(goal: Media, start: Media): string {
  return capital(`${nounOf(goal)} from ${nounOf(start)}`);
}

/** What a Module does, as a sentence from its contract: "makes a picture from
 *  words · can also use a picture"; with no required port: "makes a 3D object
 *  from words or a picture". */
export function moduleWords(entry: Pick<PaletteEntry, "inputs" | "output"> & { runs?: Media[][] | null }): string {
  if (!entry.output) return "makes nothing a step can pass on";
  const out = nounOf(entry.output);
  let reqPorts = entry.inputs.filter((p) => p.required);
  let optPorts = entry.inputs.filter((p) => !p.required);
  if (entry.runs && !entry.runs.some((r) => r.length === 0)) {
    // no mode of it runs words alone (draw-first): what its smallest mode runs is needed —
    // Shape's ports are both optional, its one mode needs a picture
    const need = [...entry.runs].sort((a, b) => a.length - b.length)[0] ?? [];
    const moved = optPorts.filter((p) => need.includes(p.media) && !reqPorts.some((r) => r.media === p.media));
    reqPorts = [...reqPorts, ...moved];
    optPorts = optPorts.filter((p) => !moved.includes(p));
  }
  const req = nouns(reqPorts);
  const opt = nouns(optPorts);
  if (req.length) return `makes ${out} from ${list(req, "and")}${opt.length ? ` · can also use ${list(opt, "and")}` : ""}`;
  if (opt.length) return `makes ${out} from ${list(opt, "or")}`;
  return `makes ${out}`;
}

/** The step a Module is when the chain hands it `media` — or null when it
 *  cannot take it, makes nothing, or needs something else only another file
 *  could give. Fed on a required port first, then in the palette's order. */
export function stepOf(entry: PaletteEntry, media: Media): GoalStep | null {
  if (!entry.output) return null;
  const ordered = [...entry.inputs.filter((p) => p.required), ...entry.inputs.filter((p) => !p.required)];
  const port = ordered.find((p) => feeds(media, p.media));
  if (!port) return null;
  const rest = entry.inputs.filter((p) => p.required && p.port !== port.port);
  if (rest.some((p) => p.media !== "text")) return null;
  // what its MODES run (draw-first, 2026-11-19): words alone for a words port, else
  // the one file the port takes — Shape declares a words port, its one mode needs a picture
  if (entry.runs) {
    const want = port.media === "text" ? "" : String(port.media);
    if (!entry.runs.some((r) => r.join("+") === want)) return null;
  }
  return {
    module: entry.module, name: entry.name, port: port.port, from: media, to: entry.output,
    words: rest.map((p) => p.port), ready: entry.runnable, readiness: entry.readiness,
  };
}

/** Compare two keys, number by number. */
function cmp(a: readonly number[], b: readonly number[]): number {
  for (let i = 0; i < Math.max(a.length, b.length); i += 1) {
    const d = (a[i] ?? -1) - (b[i] ?? -1);
    if (d) return d;
  }
  return 0;
}

const notReady = (steps: readonly GoalStep[]) => steps.filter((s) => !s.ready).length;
const wordsToAdd = (steps: readonly GoalStep[]) => steps.filter((s) => s.words.length).length;

/** How two ways compare (studio_readable.way_key): every step ready first, then
 *  the fewest steps, the fewest not ready, the fewest that need words added,
 *  then the palette's order. */
export function wayKey(steps: readonly GoalStep[], palette: readonly PaletteEntry[]): number[] {
  const at = new Map(palette.map((p, i) => [p.module, i]));
  return [notReady(steps) ? 1 : 0, steps.length, notReady(steps), wordsToAdd(steps),
    ...steps.map((s) => at.get(s.module) ?? palette.length)];
}

/** Every way of Module steps from `start` (ready or not): at most MAX_STEPS, no
 *  medium twice, the start included (studio_readable.ways_from). */
export function waysFrom(palette: readonly PaletteEntry[], start: Media): GoalStep[][] {
  const out: GoalStep[][] = [];
  const walk = (media: Media, steps: GoalStep[], seen: Set<Media>) => {
    if (steps.length >= MAX_STEPS) return;
    for (const entry of palette) {
      const s = stepOf(entry, media);
      if (!s || seen.has(s.to)) continue;
      const way = [...steps, s];
      out.push(way);
      walk(s.to, way, new Set([...seen, s.to]));
    }
  };
  walk(start, [], new Set([start]));
  return out;
}

/** THE chain of a Make (draw-first, owner 2026-11-19): the best way from `start`
 *  whose LAST step is `module` — the twin of studio_readable.way_through, the
 *  server's (tests/fixtures/studio/chain_ways.json holds both to the same
 *  cases). One step = it runs what was given; null = no way here. */
export function wayThrough(palette: readonly PaletteEntry[], start: Media, module: string): GoalStep[] | null {
  const ways = waysFrom(palette, start).filter((w) => w.at(-1)!.module === module);
  if (!ways.length) return null;
  return ways.reduce((a, b) => (cmp(wayKey(b, palette), wayKey(a, palette)) < 0 ? b : a));
}

const the = (media: Media | null | undefined) => `the ${media ? MEDIA_WORD[media] ?? media : "result"}`;
const your = (start: Media) => MEDIA_WORD[start] ?? start;

/** A chain's one plain line (studio_readable.chain_says): "okuro makes a picture
 *  from your words first, then Shape makes the 3D object". */
export function chainSays(start: Media, way: readonly GoalStep[]): string {
  const before = way.slice(0, -1);
  const last = way.at(-1)!;
  return `okuro makes ${nounOf(before[0]!.to)} from your ${your(start)} first`
    + before.slice(1).map((s) => `, then ${nounOf(s.to)}`).join("")
    + `, then ${last.name || last.module} makes ${the(last.to)}`;
}

const needsSays = (needs: readonly Media[]) => needs.map((m) => nounOf(m)).join(" and ") || "something to start from";

/** No way at all from what was given to what the Module needs (studio_readable.no_chain_says). */
export function noChainSays(name: string, needs: readonly Media[], start: Media): string {
  return `${name} needs ${needsSays(needs)}, and nothing here makes ${needs.length === 1 ? "one" : "them"} `
    + `from your ${your(start)} yet.`;
}

/** A way exists, but a step of it is not ready (studio_readable.not_ready_says). */
export function notReadySays(name: string, needs: readonly Media[], start: Media, before: readonly GoalStep[]): string {
  const late = before.find((s) => !s.ready)!;
  const why = late.readiness.says ? `: ${late.readiness.says}` : "";
  return `${name} needs ${needsSays(needs)}. okuro would make ${needs.length === 1 ? "it" : "them"} from your `
    + `${your(start)} first, but ${late.name || late.module} is not ready${why}`;
}

/** What a Make of `module` from the request's words does first, in one line —
 *  or null when it runs words alone, or the request brings a file (a file the
 *  Module cannot take is the picture-in rule's: refused, never rerouted). The
 *  page says what the server's make.chain_plan runs or refuses with. */
export function chainLine(palette: readonly PaletteEntry[], module: string, start: Media | null): { says: string; ok: boolean; way: GoalStep[] | null } | null {
  const entry = palette.find((p) => p.module === module);
  if (!entry?.runs || start !== "text") return null;
  if (entry.runs.some((r) => r.length === 0)) return null;
  const way = wayThrough(palette, start, module);
  const needs = [...entry.runs].filter((r) => r.length).sort((a, b) => a.length - b.length)[0] ?? [];
  if (!way) {
    const reach = waysFrom(palette, start).some((w) => needs.some((m) => feeds(w.at(-1)!.to, m)));
    return needs.length && !reach ? { says: noChainSays(entry.name, needs, start), ok: false, way: null } : null;
  }
  if (way.length < 2) return null;
  const portMedia = entry.inputs.find((p) => p.port === way.at(-1)!.port)?.media;
  const need = portMedia ? [portMedia] : needs;
  const before = way.slice(0, -1);
  if (before.some((s) => !s.ready)) return { says: notReadySays(entry.name, need, start, before), ok: false, way };
  return { says: chainSays(start, way), ok: true, way };
}

/** Every start's best way to every medium it can reach: ready ways first,
 *  then the fewest steps, the fewest steps not ready, the fewest words to
 *  add, then the palette's order. Keyed `${start}>${goal}`. */
export function goalWays(palette: readonly PaletteEntry[]): Map<string, GoalCard> {
  const best = new Map<string, GoalStep[]>();
  for (const start of START_MEDIA) {
    for (const way of waysFrom(palette, start)) {
      const id = `${start}>${way.at(-1)!.to}`;
      const had = best.get(id);
      if (!had || cmp(wayKey(way, palette), wayKey(had, palette)) < 0) best.set(id, way);
    }
  }
  const out = new Map<string, GoalCard>();
  for (const [id, steps] of best) {
    const start = steps[0]!.from;
    const goal = steps.at(-1)!.to;
    out.set(id, { id, start, goal, title: goalTitle(goal, start), steps, ready: !notReady(steps) });
  }
  return out;
}

/** The cards the picker shows (see the header): at most `max`, ready first. */
export function goalCards(palette: readonly PaletteEntry[], max = MAX_CARDS): GoalCard[] {
  const ways = [...goalWays(palette).values()];
  const goals = [...new Set(palette.map((p) => p.output).filter((m): m is Media => !!m))];
  const startAt = (m: Media) => START_MEDIA.indexOf(m);
  const goalAt = (m: Media) => goals.indexOf(m);
  const key = (c: GoalCard) => [c.ready ? 0 : 1, c.steps.length, wordsToAdd(c.steps), notReady(c.steps)];
  // 1. one card per medium okuro makes — its best way; a start shown less often wins a tie
  const uses = new Map<Media, number>();
  const each: GoalCard[] = [];
  for (const g of goals) {
    const best = ways.filter((c) => c.goal === g)
      .sort((a, b) => cmp([...key(a), uses.get(a.start) ?? 0, startAt(a.start)], [...key(b), uses.get(b.start) ?? 0, startAt(b.start)]))[0];
    if (!best) continue;
    each.push(best);
    uses.set(best.start, (uses.get(best.start) ?? 0) + 1);
  }
  // 2. one card per start the user can bring that has a way (owner, 2026-11-18: option B) — its
  //    best way, when no card shows that start yet: a start with no ready way still shows, with its fix
  const shown = [...each];
  for (const s of START_MEDIA) {
    if (shown.some((c) => c.start === s)) continue;
    const best = ways.filter((c) => c.start === s).sort((a, b) => cmp([...key(a), goalAt(a.goal)], [...key(b), goalAt(b.goal)]))[0];
    if (best) shown.push(best);
  }
  // 3. over the cap: the start shown most often gives up its card for the medium okuro lists
  //    last (palette order, as every tie here) — never a start's only card
  while (shown.length > max) {
    const count = (m: Media) => shown.filter((c) => c.start === m).length;
    const most = Math.max(...shown.map((c) => count(c.start)));
    const drop = shown.filter((c) => count(c.start) === most)
      .sort((a, b) => cmp([goalAt(b.goal), startAt(b.start)], [goalAt(a.goal), startAt(a.start)]))[0]!;
    shown.splice(shown.indexOf(drop), 1);
  }
  // 4. a place left: another start's way to a medium shown — a start not shown yet first
  const rest = ways.filter((c) => !shown.includes(c));
  while (shown.length < max && rest.length) {
    const count = (m: Media) => shown.filter((c) => c.start === m).length;
    rest.sort((a, b) => cmp(
      [a.ready ? 0 : 1, count(a.start), ...key(a).slice(1), startAt(a.start), goalAt(a.goal)],
      [b.ready ? 0 : 1, count(b.start), ...key(b).slice(1), startAt(b.start), goalAt(b.goal)],
    ));
    shown.push(rest.shift()!);
  }
  // ready first; then in the order okuro lists what it makes; the shorter way, then the start
  const order = (c: GoalCard) => [c.ready ? 0 : 1, goalAt(c.goal), ...key(c).slice(1), startAt(c.start)];
  // "Other ways…" (package G): every other start's best way to the same result that is not a card
  // itself — the cap and the cards stay as they are; a card never lists a card next to it
  const others = (c: GoalCard) => ways
    .filter((w) => w.goal === c.goal && w.start !== c.start && !shown.includes(w))
    .sort((a, b) => cmp([...key(a), startAt(a.start)], [...key(b), startAt(b.start)]));
  return shown.sort((a, b) => cmp(order(a), order(b))).map((c) => {
    const more = others(c);
    return more.length ? { ...c, others: more } : c;
  });
}

/** A card's way in plain words: "You add a picture → Film makes a clip (with words you type)". */
export function wayWords(card: GoalCard): string {
  const first = card.start === "text" ? "You type words" : `You add ${nounOf(card.start)}`;
  return [first, ...card.steps.map((s) => `${s.name} makes ${nounOf(s.to)}${s.words.length ? " (with words you type)" : ""}`)]
    .join(" → ");
}

/** Where a card's nodes go: one column per step, a step's own words below the column before it. */
const COLUMN = 360;
const ROW = 240;

/** The flow a card builds: its start (a Words node, or a "Picture or sound"
 *  node with no file yet) wired into each step's port in turn, and a Words
 *  node into each step's other required words ports. Wired by the canvas's
 *  own `wire`; new node ids (a flow that was cleared keeps none of its old
 *  takes). */
export function goalDoc(card: GoalCard): Pick<StudioDoc, "nodes" | "edges"> {
  const start: StudioNode = card.start === "text"
    ? { id: nodeId("prompt"), kind: "prompt", x: 0, y: 0, text: "" }
    : { id: nodeId("input"), kind: "input", x: 0, y: 0, asset: null };
  let doc: StudioDoc = { v: 1, nodes: [start], edges: [] };
  let prev = start.id;
  card.steps.forEach((s, i) => {
    const node: StudioNode = { id: nodeId("module"), kind: "module", module: s.module, quality: "quick", x: COLUMN * (i + 1), y: 0 };
    doc = wire({ ...doc, nodes: [...doc.nodes, node] }, { from: prev, to: node.id, port: s.port });
    if (s.words.length) {
      const words: StudioNode = { id: nodeId("prompt"), kind: "prompt", x: COLUMN * i, y: ROW, text: "" };
      doc = { ...doc, nodes: [...doc.nodes, words] };
      for (const port of s.words) doc = wire(doc, { from: words.id, to: node.id, port });
    }
    prev = node.id;
  });
  return { nodes: doc.nodes, edges: doc.edges };
}
