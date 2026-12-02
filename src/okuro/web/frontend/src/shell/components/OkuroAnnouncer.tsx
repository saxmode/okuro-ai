// SPDX-License-Identifier: Apache-2.0
/**
 * OKURO'S VOICE FOR SCREEN READERS. The blob is aria-hidden; this polite live
 * region says what okuro does on the page, in plain words, once per trip:
 *
 *   read                  okuro is reading “Q4 plan”
 *   read, a walk of hits  okuro is looking through your notes   (ONE line per walk)
 *   write                 okuro is writing “Q4 plan”
 *   write, created        okuro made “Q4 plan”
 *   ask                   okuro needs your answer about “Q4 plan”
 *   show                  okuro is showing you New note
 *   show, words in a note okuro is showing you these lines in “Q4 plan”
 *
 * Never protocol text: no keys, ids or tool names — without a readable title
 * the kind word stands in ("okuro is reading a note"). Coming home, listening
 * and answering are not announced: the transcript is already read out.
 *
 * THROTTLE (`Voice`). A walk is the steps whose mark is "seen" (a list or a
 * search okuro goes through, up to six hits ~1 s apart): one GROUP per kind,
 * spoken once per outing (until okuro is home again). Besides that, at most
 * one line per `ANNOUNCE_GAP_MS`; a line that comes sooner waits for the gap
 * and the newest waiting line wins.
 *
 * Reads only the store's public face (copresence.get/subscribe, targetElement,
 * controlTitle). The mark a step left is derived: a step that carries a mark
 * says the step's mark and walk outright (CoSnapshot.mark / .walk).
 */
import { useEffect, useState } from "react";
import { controlTitle, copresence, targetElement, type CoSnapshot } from "../chat/copresence";

/** The least time between two lines — a screen reader needs it to finish one. */
export const ANNOUNCE_GAP_MS = 1500;
/** A title longer than this is cut at a word. */
const TITLE_MAX = 60;

export interface Line {
  text: string;
  /** Lines of one group are said once per outing (a walk). */
  group: string;
}

const WORDS: Record<string, { one: string; many: string }> = {
  note: { one: "a note", many: "notes" },
  flow: { one: "a flow", many: "flows" },
  task: { one: "a task", many: "tasks" },
  person: { one: "a person", many: "people" },
  // what okuro watches on Services (shell/chat/watch.ts)
  service: { one: "a service", many: "services" },
  // the parts of the page's own item, one by one (shell/chat/parts.ts)
  part: { one: "a part", many: "page, part by part" },
};
const words = (kind: string) => WORDS[kind] ?? { one: "something", many: "items" };

function clip(text: string): string | null {
  const t = text.replace(/\s+/g, " ").trim();
  if (!t) return null;
  if (t.length <= TITLE_MAX) return t;
  const cut = t.slice(0, TITLE_MAX);
  const space = cut.lastIndexOf(" ");
  return `${(space > TITLE_MAX / 2 ? cut.slice(0, space) : cut).trimEnd()}…`;
}

/**
 * What a target is called, read from the page: its aria-label, else the shared
 * row's title (`[data-srow-title]`), else its first truncated line (the note
 * and person rows), else its first text that is not okuro's own mark pill.
 */
export function titleOf(key: string): string | null {
  const el = targetElement(key);
  if (!el) return null;
  const aria = el.getAttribute("aria-label");
  if (aria && clip(aria)) return clip(aria);
  for (const sel of ["[data-srow-title]", ".truncate"]) {
    const t = el.querySelector(sel)?.textContent;
    if (t && clip(t)) return clip(t);
  }
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT, {
    acceptNode: (n) =>
      n.parentElement?.closest(".co-mark") || !n.textContent?.trim()
        ? NodeFilter.FILTER_REJECT
        : NodeFilter.FILTER_ACCEPT,
  });
  const first = walker.nextNode();
  return first?.textContent ? clip(first.textContent) : null;
}

const quoted = (t: string) => `“${t}”`;

/** What one store change says, or null. Pure apart from `title`. */
export function lineFor(
  snap: CoSnapshot,
  prev: CoSnapshot,
  title: (key: string) => string | null = titleOf,
): Line | null {
  // Why okuro could NOT show something ("That note isn't on this page.") is
  // said too — the stage caption, in its own plain words.
  if (snap.enabled && snap.caption && snap.caption !== prev.caption) {
    return { text: snap.caption, group: `caption:${snap.caption}` };
  }
  if (!snap.enabled || snap.at === null || snap.trip === prev.trip) return null;
  const at = snap.at;
  const kind = at.slice(0, at.indexOf(":"));
  if (snap.state === "show" && snap.quote) {
    // Words inside a note: never the words themselves (the answer in the chat
    // is read out) — the note they are in, by the page's name, else the server's.
    const name = title(snap.quote.of) ?? (snap.quote.title ? clip(snap.quote.title) : null);
    const where = name ? quoted(name) : "a note";
    // Not found: okuro is at the note, and the stage caption says why.
    const text = snap.quote.found ? `okuro is showing you these lines in ${where}` : `okuro is showing you ${where}`;
    return { text, group: `show:${at}:${snap.trip}` };
  }
  if (snap.state === "show") {
    // The page's own name for the thing first ("New note"); the model's free
    // words ("New note is here") are the tag on screen, said only when the
    // page has no name for it.
    const label = controlTitle(at) ?? title(at) ?? snap.label;
    return { text: `okuro is showing you ${label ? clip(label) : "something on the page"}`, group: `show:${at}:${snap.trip}` };
  }
  // The store says the step's mark outright (copresence.ts CoSnapshot.mark).
  const mark = snap.mark;
  const name = title(at);
  const w = words(kind);
  const group = `${snap.state}:${at}:${snap.trip}`;
  switch (snap.state) {
    case "read":
      if (snap.walk || mark === "seen") return { text: `okuro is looking through your ${w.many}`, group: `walk:${kind}` };
      return { text: `okuro is reading ${name ? quoted(name) : w.one}`, group };
    case "write":
      if (mark === "new") return { text: `okuro made ${name ? quoted(name) : `a new ${w.one.replace(/^an? /, "")}`}`, group };
      return { text: `okuro is writing ${name ? quoted(name) : `in ${w.one}`}`, group };
    case "ask":
      return { text: `okuro needs your answer${name ? ` about ${quoted(name)}` : ""}`, group };
    default:
      return null;
  }
}

/** The throttle — see the file header. `say` puts a line in the live region. */
export class Voice {
  private lastAt = -Infinity;
  private said = new Set<string>();
  private waiting: Line | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;

  constructor(
    private readonly say: (text: string) => void,
    private readonly now: () => number = () => Date.now(),
  ) {}

  offer(line: Line): void {
    if (this.said.has(line.group)) return;
    const wait = this.lastAt + ANNOUNCE_GAP_MS - this.now();
    if (wait <= 0 && !this.timer) {
      this.speak(line);
      return;
    }
    // A walk's group is claimed now, so its later hits do not queue behind it.
    if (this.waiting) this.said.delete(this.waiting.group);
    this.waiting = line;
    this.said.add(line.group);
    if (!this.timer) this.timer = setTimeout(() => this.flush(), Math.max(0, wait));
  }

  /** okuro is home: the outing is over, the next walk is news again. */
  home(): void {
    this.said.clear();
    if (this.waiting) this.said.add(this.waiting.group);
  }

  dispose(): void {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    this.waiting = null;
  }

  private flush(): void {
    this.timer = null;
    const line = this.waiting;
    this.waiting = null;
    if (line) this.speak(line);
  }

  private speak(line: Line): void {
    this.said.add(line.group);
    this.lastAt = this.now();
    this.say(line.text);
  }
}

export function OkuroAnnouncer() {
  // `n` re-keys the line, so the same words said twice are announced twice.
  const [said, setSaid] = useState<{ n: number; text: string } | null>(null);
  useEffect(() => {
    const voice = new Voice((text) => setSaid((s) => ({ n: (s?.n ?? 0) + 1, text })));
    let prev = copresence.get();
    const unsubscribe = copresence.subscribe(() => {
      const snap = copresence.get();
      if (snap === prev) return;
      if (snap.at === null && prev.at !== null) voice.home();
      const line = lineFor(snap, prev);
      prev = snap;
      if (line) voice.offer(line);
    });
    return () => {
      unsubscribe();
      voice.dispose();
    };
  }, []);
  return (
    <div role="status" aria-live="polite" aria-atomic="true" className="sr-only" data-testid="okuro-announcer">
      {said ? <span key={said.n}>{said.text}</span> : null}
    </div>
  );
}
