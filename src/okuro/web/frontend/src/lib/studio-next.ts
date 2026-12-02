// <!-- AGENT_HEADER
// role: code
// purpose: STUDIO'S "NEXT" LINE (package G, the owner-approved prototype
//   2026-11-19: "a first-time user does not know the next move"). Pure logic,
//   no React: the ONE thing to do now, in plain words, from what the page has
//   loaded — the open flow (read-only?), the steps that wait for your choice
//   (the canvas's run and every film's), the canvas run, its nodes (an empty
//   Words box, a "Picture or sound" with no file, a step that is not ready, a
//   Maker that cannot run, a part not given a use), the Things okuro reads,
//   what Step makes next, and — once everything is made — what you keep and
//   the films. First rule that fits wins; one sentence, never two lines' worth
//   of words. It says only what the page shows: never a guess, never a model.
// index: NextWaiting | NextInput | nextLine
// AGENT_HEADER_END -->
import type { FlowRun, NodeView } from "./studio-runs-api";
import { isOpen, holdWords, needsResume } from "./studio-runs-api";
import { MEDIA_WORD, isHandleEdge, runOrder, type PaletteEntry, type StudioDoc, type StudioNode } from "./studio-graph";

/** A step that waits for your choice: on the canvas (its node) or in a film. */
export interface NextWaiting {
  where: "canvas" | "film";
  /** the canvas node it waits on (null: the run waits as a whole) */
  node: string | null;
  /** the film's name, for a film's step */
  film: string | null;
  says: string;
}

export interface NextInput {
  /** the open flow is read-only: normal okuro's (inside an isolation) or a film's */
  readOnly: "normal" | "film" | null;
  doc: StudioDoc;
  palette: readonly PaletteEntry[];
  /** what waits for your choice, the canvas first */
  waiting: readonly NextWaiting[];
  /** the canvas's run (open or ended), or none */
  run: FlowRun | null;
  /** each Module node's takes (undefined: not read yet) */
  views: Readonly<Record<string, NodeView | undefined>>;
  /** the node Step makes next (null: nothing left · undefined: not known yet) */
  next: string | null | undefined;
  /** each Thing node's reading: being read, read, or failed (absent: nothing to read yet) */
  readings: Readonly<Record<string, "reading" | "read" | "failed" | undefined>>;
  /** each Maker that cannot run, and why (its compile's own words) */
  blocked: Readonly<Record<string, string | undefined>>;
  /** names of the films a run is making now */
  filmsMaking: readonly string[];
  /** how many people, places and looks are kept */
  cast: number;
  /** how many films there are */
  films: number;
  /** the Shots panel is open (a film's step that waits is right there) */
  shotsOpen?: boolean;
}

const stepName = (palette: readonly PaletteEntry[], n: StudioNode | undefined) =>
  palette.find((p) => p.module === n?.module)?.name ?? "A step";

function thingName(n: StudioNode): string {
  const name = n.thing?.asset?.name?.trim();
  return name ? `“${name}”` : "the words";
}

const media = (m: string) => MEDIA_WORD[m] ?? m;

/** Words as the middle of a sentence: no end stop of their own. */
const bare = (s: string) => s.trim().replace(/[.!]+$/, "");

/** The one thing to do now (see the header). */
export function nextLine(p: NextInput): string {
  if (p.readOnly === "film") return "This flow is made from a film. Change it in Shots.";
  if (p.readOnly === "normal") return "This flow is from normal okuro. Copy it into this mode to change or run it.";

  const nodes = p.doc.nodes;
  const byId = new Map(nodes.map((n) => [n.id, n]));

  // 1. what waits for your choice — the canvas first
  const w = p.waiting[0];
  if (w) {
    const says = bare(w.says) ? `: ${bare(w.says)}` : "";
    // the action first: a line too long for the pane loses the detail, never what to do
    if (w.where === "film") {
      const what = `the film “${w.film ?? "without a name"}” waits for you${says ? ` —${says.slice(1)}` : ""}.`;
      return p.shotsOpen ? `In Shots, ${what}` : `Open Shots: ${what}`;
    }
    const n = w.node ? byId.get(w.node) : undefined;
    return `${n ? stepName(p.palette, n) : "A step"} waits for you${says}. Choose one of its buttons.`;
  }

  // 2. the canvas's run, while it goes
  if (isOpen(p.run)) {
    const run = p.run!;
    if (needsResume(run)) return "The run is paused. Press Resume to go on.";
    if (run.state === "parked") return `${bare(holdWords(run) ?? "The run waits")}.`;
    const making = Object.entries(run.nodes).find(([, n]) => n.state === "running")?.[0];
    return making ? `okuro is making ${stepName(p.palette, byId.get(making))}…` : "The run is starting…";
  }

  // 3. nothing on the canvas
  if (!nodes.length) return "Pick what you want to make.";

  const order = runOrder(p.doc);
  const inOrder = [...order.map((id) => byId.get(id)!).filter(Boolean), ...nodes.filter((n) => !order.includes(n.id))];
  const modules = inOrder.filter((n) => n.kind === "module");

  // 4. a step that is not ready: its one readiness truth
  const late = modules.find((n) => {
    const e = p.palette.find((x) => x.module === n.module);
    return !e || !e.runnable;
  });
  if (late) {
    const e = p.palette.find((x) => x.module === late.module);
    return e ? `${e.name} is not ready: ${bare(e.readiness.says)}. Use its button on the step.` : "A step is not on this computer now. Remove it or pick another.";
  }

  // 5. what you bring: words to type, a file to add
  if (nodes.some((n) => n.kind === "prompt" && !(n.text ?? "").trim())) return "Type what you want in the Words box.";
  const empty = nodes.find((n) => n.kind === "input" && !n.asset);
  if (empty) return "Add a file to “Picture or sound”, or pick one From Made.";
  if (nodes.some((n) => n.kind === "thing" && !n.thing?.asset && !(n.thing?.text ?? "").trim())) {
    return "Type the words okuro should read.";
  }

  // 6. what okuro reads
  const reading = nodes.find((n) => n.kind === "thing" && p.readings[n.id] === "reading");
  if (reading) return `okuro is reading ${thingName(reading)}…`;
  const failed = nodes.find((n) => n.kind === "thing" && p.readings[n.id] === "failed");
  if (failed) return `okuro could not read ${thingName(failed)}. Press Try again on it.`;

  // 7. a part given to a step that does not know its use yet
  const open = p.doc.edges.filter(isHandleEdge).find((e) => !e.use_as);
  if (open) return `Say what the part is used as, on ${stepName(p.palette, byId.get(open.to.node))}.`;

  // 8. a Maker that cannot run says why
  const stuck = modules.find((n) => p.blocked[n.id]);
  if (stuck) return `${stepName(p.palette, stuck)}: ${bare(p.blocked[stuck.id]!)}.`;

  // 9. no step yet
  if (!modules.length) {
    const read = nodes.some((n) => n.kind === "thing" && p.readings[n.id] === "read");
    return read ? "Add a step, then drag a part okuro listed onto it." : "Add a step with Add a step… — or pick a start below.";
  }

  // 10. a read part nobody uses yet
  const unused = nodes.find((n) => n.kind === "thing" && p.readings[n.id] === "read"
    && !p.doc.edges.filter(isHandleEdge).some((e) => e.from.node === n.id));
  if (unused) return `Drag a part okuro listed in ${thingName(unused)} onto a step to use it there.`;

  // 11. what is left to make
  if (p.next) {
    const made = modules.some((n) => p.views[n.id]?.chosen);
    return made
      ? `Press Step to make ${stepName(p.palette, byId.get(p.next))} next — or Run all.`
      : "Press Run all to make every step.";
  }
  if (p.next === undefined) return "Give each step what it needs, then press Run all.";

  // 12. everything is made
  if (p.filmsMaking[0]) return `okuro is making the film “${p.filmsMaking[0]}”…`;
  const out = p.palette.find((x) => x.module === modules.at(-1)?.module)?.output;
  const what = out ? ` The ${media(out)} is in Made.` : " The results are in Made.";
  if (!p.cast && nodes.some((n) => n.kind === "thing" && p.readings[n.id] === "read")) {
    return `Done.${what} To keep a person for every shot, choose Keep for every shot… on a part.`;
  }
  if (p.cast && !p.films) return `Done.${what} To make a film with what you keep, open Shots.`;
  return `Done.${what} Change something and run again.`;
}
