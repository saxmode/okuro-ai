// SPDX-License-Identifier: Apache-2.0
/**
 * THE STAGE TAKES NO POINTER, AND NOTHING YOU CANNOT READ UNDER IT TAKES A CLICK.
 *
 * The stage floats over the top of the conversation (chat-panel.css,
 * `.co-stage`), so the chat visibly scrolls behind it — and a wheel or a
 * finger on it has to scroll that chat. It does, natively, because the stage
 * is `pointer-events:none`: the browser's own scrolling (momentum, touch
 * slop, the scrollbar under it) instead of a forwarded imitation.
 *
 * THE COST OF THAT, MEASURED (2026-11-06, headless, 1440x900 and phone): a
 * click on the stage then lands on whatever lies under it — a click over a
 * hidden read-aloud button sent `POST /api/voice/tts/speak`, on both frames.
 * A control you cannot read is not one you meant. So the panel swallows
 * ACTIVATION — `click` and `auxclick` (a middle click on a link), in the
 * capture phase, before the target or React sees them — where the chat is not
 * legible (since 2026-11-07, the lens + depth look):
 *   - ON THE LENS: the disc of glass okuro sits in blurs what is under it.
 *     Read from the element itself (`[data-okuro-lens]`), as a circle.
 *   - ON A BLOCK THAT HAS STEPPED BACK PAST HALF: the depth animation dims a
 *     block to .2 as it nears the top; below `LEGIBLE` (.6, halfway) it is
 *     too dim and soft to be what the user aimed at. Read from the opacity the
 *     animation gives the block NOW — what is on screen, not a formula
 *     repeated here — so an engine without scroll-driven animations (no
 *     depth, crisp text) swallows nothing outside the lens.
 * A link at the stage's foot, where the chat has barely stepped back, takes
 * its click: it looks like any other link.
 *
 * WHAT IS LEFT ALONE, on purpose:
 *   - `pointerdown`. okuro's "a click anywhere sends it home"
 *     (CopresenceLayer, SHOWING) is a document-capture pointerdown and must
 *     keep firing here; so must the transcript's own gesture mark (unpinning).
 *   - `mousedown`. A press on the scrollbar track under the stage pages and
 *     drags the conversation; preventing it would take that away.
 *   - A click with `detail === 0` — Enter or Space on a focused control: the
 *     keyboard chose that control, the pointer did not land on it.
 *
 * AND THE KEYBOARD'S HALF: a control FOCUSED while it lies under the stage is
 * brought out from under it. Focus does not consult `scroll-padding` —
 * measured: `focus()` on a read-aloud button under the stage left it there
 * (top 212 under a stage ending at 392) — but `scrollIntoView({block:
 * "nearest"})` does: it lands the control right below the stage and its fade
 * (416 = scroller top 152 + scroll-padding 264). KEYBOARD focus only
 * (`:focus-visible`): a mouse press on the stage also focuses the link or
 * button under it, and revealing THAT scrolled the chat away mid-click
 * (measured: the click then landed on something else).
 */

/** Below this opacity a block has stepped back past half (chat-panel.css
 *  `co-depth`: 1 at the band's foot, .2 at its top) and takes no click. */
export const LEGIBLE = 0.6;

function keyboardFocus(el: Element): boolean {
  try {
    return el.matches(":focus-visible");
  } catch {
    return false; // an engine without the selector: never move the chat
  }
}

/** The scrollers the stage floats over (chat-panel.css, the inset rule). */
const COVERED = ".transcript-scroll, .co-under";

/** Is (x, y) inside the stage's box in `root`? */
export function insideStage(root: ParentNode, x: number, y: number): boolean {
  const stage = root.querySelector("[data-okuro-stage]");
  if (!stage) return false;
  const r = stage.getBoundingClientRect();
  return x >= r.left && x < r.right && y >= r.top && y < r.bottom;
}

/** Is (x, y) on okuro's lens — the disc of glass that blurs what is under it? */
export function onLens(root: ParentNode, x: number, y: number): boolean {
  const lens = root.querySelector("[data-okuro-lens]");
  if (!lens) return false;
  const r = lens.getBoundingClientRect();
  const rad = r.width / 2;
  if (!rad) return false;
  return (x - (r.left + rad)) ** 2 + (y - (r.top + r.height / 2)) ** 2 <= rad ** 2;
}

/** The opacity the depth animation gives the block `el` is in, right now
 *  (1 when no depth runs there). */
export function depthOpacity(el: Element | null): number {
  for (let e = el; e && !e.matches(COVERED); e = e.parentElement) {
    const stepping =
      typeof e.getAnimations === "function" &&
      e.getAnimations().some((a) => ((a as CSSAnimation).animationName ?? "").startsWith("co-depth"));
    if (stepping) {
      const o = parseFloat(getComputedStyle(e).opacity);
      return Number.isFinite(o) ? o : 1;
    }
  }
  return 1;
}

/** Install the guard on the panel; returns its removal. */
export function guardStage(panel: HTMLElement): () => void {
  const swallow = (e: MouseEvent) => {
    if (e.detail === 0 || !insideStage(panel, e.clientX, e.clientY)) return;
    const target = e.target instanceof Element ? e.target : null;
    if (!onLens(panel, e.clientX, e.clientY) && depthOpacity(target) >= LEGIBLE) return;
    e.preventDefault();
    e.stopPropagation();
  };
  const reveal = (e: FocusEvent) => {
    const el = e.target instanceof Element ? e.target : null;
    if (!el?.closest(COVERED) || !keyboardFocus(el)) return;
    const stage = panel.querySelector("[data-okuro-stage]")?.getBoundingClientRect();
    const r = el.getBoundingClientRect();
    if (!stage || r.top >= stage.bottom || r.bottom <= stage.top) return;
    el.scrollIntoView({ block: "nearest" });
  };
  panel.addEventListener("click", swallow, true);
  panel.addEventListener("auxclick", swallow, true);
  panel.addEventListener("focusin", reveal);
  return () => {
    panel.removeEventListener("click", swallow, true);
    panel.removeEventListener("auxclick", swallow, true);
    panel.removeEventListener("focusin", reveal);
  };
}
