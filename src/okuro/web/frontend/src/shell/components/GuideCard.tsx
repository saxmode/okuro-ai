// SPDX-License-Identifier: Apache-2.0
/**
 * THE STEP CARD (owner ruling 2026-11-08, option B of
 * docs/research/okuro-guide-2026-11-07): a small glass card hanging off okuro
 * beside the control — "2 of 4 · what to do", what okuro understood from the
 * user's last input, an off-plan click answered in the same place, Stop. The
 * guide (shell/chat/guide.ts) says WHAT; this file says WHERE.
 *
 * PLACEMENT, every frame while it shows:
 *   - it NEVER covers the control (the point okuro sits beside) or okuro, and
 *     never the BOX the control belongs to (a group's list, the question's
 *     panel, the dialog) while any place beside it fits the page;
 *   - it hangs off okuro: under or over the box, starting at okuro's edge,
 *     else beside the box; a box too big for that keeps only the control free;
 *   - the page is the window minus the chat panel; on the PHONE (the chat is
 *     a bottom sheet lowered to its peek) the card docks above the peek, the
 *     width of the screen, and the control is scrolled clear of it.
 * Reduced motion: no fade. Less transparency: solid (chat-panel.css).
 */
import { useEffect, useRef, type RefObject } from "react";
import { aimAt, locate } from "../chat/copresence";
import { guide, useGuide, type GuideButton, type GuideCardView } from "../chat/guide";

const WORDS: Record<GuideButton, string> = {
  back: "Back", skip: "Skip", next: "Next", stop: "Stop", continue: "Continue", close: "Close",
};

interface Box {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

const GAP = 10;
const EDGE = 8;

const boxOf = (r: DOMRect | Box): Box => ({ left: r.left, top: r.top, right: r.right, bottom: r.bottom });
const grow = (b: Box, d: number): Box => ({ left: b.left - d, top: b.top - d, right: b.right + d, bottom: b.bottom + d });
const hits = (a: Box, b: Box) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), Math.max(lo, hi));

/** The page okuro guides on: the window minus the chat panel (and, on the
 *  phone, minus the lowered sheet's peek). */
function pageArea(phone: boolean): Box {
  const area: Box = { left: 0, top: 0, right: window.innerWidth, bottom: window.innerHeight };
  const panel = document.querySelector<HTMLElement>(".chat-panel")?.getBoundingClientRect();
  if (panel && panel.width && panel.height) {
    if (phone) area.bottom = Math.min(area.bottom, panel.top);
    else if (panel.left > window.innerWidth / 2) area.right = Math.min(area.right, panel.left);
  }
  const peek = document.querySelector<HTMLElement>(".chat-peek")?.getBoundingClientRect();
  if (phone && peek && peek.height) area.bottom = Math.min(area.bottom, peek.top);
  return area;
}

const OWNERS = "[role=group],[role=radiogroup],[role=dialog],[role=menu],[role=listbox],form,li";

/** The box a control (or a group) belongs to: the OUTERMOST question, row,
 *  form or dialog around it that is still a part of the page, not most of it
 *  — a pick's box is its whole question with Next / Start, a field's its
 *  dialog with the confirm button. */
function ownerBox(el: HTMLElement, area: Box): Box | null {
  const page = (area.right - area.left) * (area.bottom - area.top);
  let best: Box | null = null;
  for (let a = el.parentElement?.closest<HTMLElement>(OWNERS); a; a = a.parentElement?.closest<HTMLElement>(OWNERS)) {
    const r = a.getBoundingClientRect();
    if (r.width * r.height >= page * 0.45) break;
    if (r.width && r.height) best = boxOf(r);
  }
  return best;
}

/** Where the card goes (top-left), given its size and what it must keep free. */
export function cardSpot(
  size: { w: number; h: number },
  area: Box,
  blob: Box | null,
  point: Box | null,
  box: Box | null,
): { x: number; y: number } {
  const { w, h } = size;
  const fits = (x: number, y: number) =>
    x >= area.left + EDGE && x + w <= area.right - EDGE && y >= area.top + EDGE && y + h <= area.bottom - EDGE;
  const anchor = box ?? point ?? blob;
  if (!anchor) return { x: area.left + 16, y: area.bottom - h - 16 };
  const free = [point && grow(point, 6), blob && grow(blob, 2)].filter(Boolean) as Box[];
  const ref = blob ?? point ?? anchor;
  const xs = [ref.left - 6, ref.right - w + 6, anchor.left, anchor.right - w];
  const ys = [anchor.bottom + GAP, anchor.top - h - GAP];
  const cands: [number, number][] = [];
  for (const y of ys) for (const x of xs) cands.push([x, y]);
  const midY = (point ?? anchor).top - 8;
  cands.push([anchor.right + GAP + (blob && blob.left >= anchor.right ? blob.right - anchor.right : 0), midY]);
  cands.push([anchor.left - w - GAP - (blob && blob.right <= anchor.left ? anchor.left - blob.left : 0), midY]);
  const clear = (x: number, y: number, keep: Box[]) => {
    const c = { left: x, top: y, right: x + w, bottom: y + h };
    return keep.every((k) => !hits(c, k));
  };
  // 1 · the control, okuro AND the box stay free
  for (const [x, y] of cands) if (fits(x, y) && clear(x, y, box ? [...free, grow(box, 4)] : free)) return { x, y };
  // 2 · a box too big for the page: inside the page, the spot that covers
  //     least — the control and okuro weigh most, then the box.
  const overlap = (c: Box, k: Box | null) =>
    k ? Math.max(0, Math.min(c.right, k.right) - Math.max(c.left, k.left)) * Math.max(0, Math.min(c.bottom, k.bottom) - Math.max(c.top, k.top)) : 0;
  const corners: [number, number][] = [
    [area.left + EDGE, area.top + EDGE], [area.right - w - EDGE, area.top + EDGE],
    [area.left + EDGE, area.bottom - h - EDGE], [area.right - w - EDGE, area.bottom - h - EDGE],
  ];
  let best = { x: area.left + EDGE, y: area.bottom - h - EDGE, cost: Infinity };
  for (const [x0, y0] of [...cands, ...corners]) {
    const x = clamp(x0, area.left + EDGE, area.right - w - EDGE);
    const y = clamp(y0, area.top + EDGE, area.bottom - h - EDGE);
    const c = { left: x, top: y, right: x + w, bottom: y + h };
    const cost = 100 * overlap(c, point && grow(point, 6)) + 100 * overlap(c, blob) + overlap(c, box);
    if (cost < best.cost) best = { x, y, cost };
  }
  return { x: best.x, y: best.y };
}

/** Scroll the control clear of a docked card (the phone). */
function clearOfCard(point: HTMLElement, card: Box): void {
  const r = point.getBoundingClientRect();
  if (r.bottom <= card.top - 8) return;
  let s: HTMLElement | null = point.parentElement;
  while (s && s !== document.body) {
    const o = getComputedStyle(s).overflowY;
    if ((o === "auto" || o === "scroll") && s.scrollHeight > s.clientHeight) break;
    s = s.parentElement;
  }
  const by = r.bottom - card.top + 16;
  if (s && s !== document.body) s.scrollBy({ top: by });
  else window.scrollBy({ top: by });
}

export function GuideCard({ phone, blob }: { phone: boolean; blob: RefObject<HTMLElement | null> }) {
  const g = useGuide();
  const card = g.card;
  const ref = useRef<HTMLDivElement>(null);
  const cardRef = useRef<GuideCardView | null>(card);
  useEffect(() => {
    cardRef.current = card;
  }, [card]);

  // Every frame while it shows: keep the control, okuro and the box free.
  const shown = !!card;
  useEffect(() => {
    const el = ref.current;
    if (!shown || !el) return undefined;
    let raf = 0;
    let cleared: string | null = null;
    const frame = () => {
      const c = cardRef.current;
      const area = pageArea(phone);
      const at = c?.at ?? null;
      const point = at ? aimAt(at, "show") : null;
      const target = at ? locate(at, "show") : null;
      const pb = point ? boxOf(point.getBoundingClientRect()) : null;
      // The part the control sits in (its question, its dialog); a group
      // with none around it is its own box.
      const box = !target ? null
        : ownerBox(target, area) ?? (point && target !== point ? boxOf(target.getBoundingClientRect()) : null);
      const b = blob.current?.getBoundingClientRect();
      const bb = at && b && b.width ? boxOf(b) : null;
      if (phone) {
        const w = Math.max(0, area.right - area.left - 2 * EDGE);
        el.style.width = `${w}px`;
        const h = el.offsetHeight;
        const y = area.bottom - h - EDGE;
        el.style.transform = `translate(${area.left + EDGE}px, ${y}px)`;
        // once per step: the control is scrolled up above the docked card
        const key = `${at}|${c?.top}`;
        if (point && cleared !== key) {
          cleared = key;
          clearOfCard(point, { left: 0, top: y, right: w, bottom: y + h });
        }
      } else {
        el.style.width = "";
        const s = cardSpot({ w: el.offsetWidth, h: el.offsetHeight }, area, bb, pb, box);
        el.style.transform = `translate(${Math.round(s.x)}px, ${Math.round(s.y)}px)`;
      }
      raf = requestAnimationFrame(frame);
    };
    frame();
    return () => cancelAnimationFrame(raf);
  }, [shown, phone, blob]);

  if (!card) return null;
  return (
    <div
      ref={ref}
      className="co-guide"
      data-okuro-layer=""
      data-testid="co-guide"
      data-mode={card.mode}
      data-tone={card.tone ?? undefined}
      data-frame={phone ? "phone" : undefined}
      role="status"
      aria-live="polite"
    >
      <div className="co-guide-top">
        <span className="co-guide-where" data-testid="co-guide-where">{card.top}</span>
        {card.dots ? (
          <span className="co-guide-dots" aria-hidden>
            {Array.from({ length: card.dots.count }, (_, i) => (
              <i key={i} data-at={card.dots!.all || i < card.dots!.at ? "done" : i === card.dots!.at ? "now" : undefined} />
            ))}
          </span>
        ) : null}
        <span className="co-guide-sp" />
        {card.buttons.map((b) => (
          <button
            key={b}
            type="button"
            className="co-guide-btn"
            data-primary={b === "continue" || b === "next" ? "" : undefined}
            data-testid={`co-guide-${b}`}
            aria-keyshortcuts={b === "stop" ? "Escape" : undefined}
            onClick={() => guide.press(b)}
          >
            {WORDS[b]}
          </button>
        ))}
      </div>
      {card.ack ? <p className="co-guide-ack" data-testid="co-guide-ack">✓ {card.ack}</p> : null}
      {card.lead ? <p className="co-guide-lead" data-testid="co-guide-lead">{card.lead}</p> : null}
      {card.doing ? <p className="co-guide-do" data-testid="co-guide-do">{card.doing}</p> : null}
      {card.why ? <p className="co-guide-why">{card.why}</p> : null}
    </div>
  );
}
