// SPDX-License-Identifier: Apache-2.0
import { useState, type CSSProperties, type ReactNode } from "react";
import { Link } from "react-router";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2, Moon, Sparkles } from "lucide-react";
import { useChatPanel } from "@/shell/chat/panel-context";
import { KIND_ICON } from "@/components/gpu/kind-icons";
import { PlanTimeline } from "@/components/gpu/plan-timeline";
import { GpuStatsPanel } from "@/components/gpu/gpu-stats";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { toast } from "@/components/ui/toast";
import { toastError } from "@/lib/error-toast";
import { gpuApi } from "@/lib/gpu-api";
import { makeApi } from "@/lib/make-api";
import {
  clock,
  mins,
  slotPaint,
  timeWords,
  type CategorySlot,
  type PlainAction,
  type PlainActivity,
  type PlainCard,
  type PlainFailure,
  type PlainView,
  type PlainWaiting,
} from "@/lib/gpu-plain-api";

/**
 * SYSTEM › GPU for a first-time user (owner, 2026-11-05): "a user needs to see
 * within one second what is using the GPU(s)". Level 1 answers only WHAT
 * (a plain verb), HOW LONG and WHAT IS NEXT; everything else — the prompt,
 * why it runs, memory, the program — is one tap down, on the sheet.
 *
 * Colour = the KIND of work, from the design system's standard category set
 * (`--category-N`), the same on the sentence, the tile, the memory bar and the
 * timeline. Everything else is ink and surface tokens. No hex here.
 */

const ICON = KIND_ICON;

function KindIcon({ kind, slot, size = "md" }: { kind: string; slot: CategorySlot | null; size?: "md" | "lg" }) {
  const Icon = ICON[kind] ?? Sparkles;
  const p = slotPaint(slot);
  const box = size === "lg" ? "size-12" : "size-10";
  return (
    <span className={`grid ${box} shrink-0 place-items-center rounded-md`} style={{ background: p.tint, color: slot ? p.bg : undefined }}>
      <Icon className={size === "lg" ? "size-6" : "size-5"} aria-hidden />
    </span>
  );
}

/** The plain view of one `/api/gpu/plain` answer (the page polls it). */
export function GpuPlainView({ v }: { v: PlainView }) {
  const [open, setOpen] = useState<string | null>(null);
  // CO-PRESENCE: the cards are a part of the page okuro's guide reads out.
  const { ref: coCardsRef } = useCopresenceTarget("ui:gpu.cards", "The graphics cards");
  return (
    <div className="@container space-y-10" data-testid="gpu-plain">
      <Hero v={v} />
      <section ref={coCardsRef} aria-label="Graphics cards" className="grid grid-cols-1 gap-4 @min-[760px]:grid-cols-2">
        {v.cards.map((c) => (
          <Tile key={c.index} c={c} v={v} onOpen={setOpen} />
        ))}
      </section>
      <PlanTimeline v={v} onOpen={setOpen} />
      {v.waiting.length > 0 && <WaitingList v={v} onOpen={setOpen} />}
      {v.failures.length > 0 && <Failures v={v} />}
      <GpuStatsPanel />
      <Also v={v} onOpen={setOpen} />
      <DetailSheet v={v} id={open} onClose={() => setOpen(null)} />
    </div>
  );
}

// ── level 1 ───────────────────────────────────────────────────────────

function Hero({ v }: { v: PlainView }) {
  return (
    <div>
      <p className="max-w-[46ch] text-2xl font-medium leading-snug text-fg" data-testid="gpu-sentence">
        {v.sentence.map((p, i) =>
          p.slot ? (
            <span key={i} style={{ color: slotPaint(p.slot).bg }}>
              {p.text}
            </span>
          ) : p.kind === "rest" ? (
            <span key={i} className="text-fg-muted">
              {p.text}
            </span>
          ) : (
            <span key={i}>{p.text}</span>
          ),
        )}
      </p>
      <p className="mt-1 text-xs text-fg-subtle">Live · {clock(v.at)} · tap anything for details</p>
    </div>
  );
}

/**
 * FAILURES, BELOW THE OVERVIEW AND FOLDED (owner 2026-11-05: "the errors take
 * up too much space"). One line per group ("2 test videos timed out"), its
 * error one fold further, and "Investigate" — okuro's chat panel opens with
 * the group's request (`ask`): a class-level error, or this job?
 */
function Failures({ v }: { v: PlainView }) {
  const n = v.failures.reduce((k, f) => k + f.count, 0);
  return (
    <details className="group border border-border border-l-2 border-l-error bg-surface-subtle" data-testid="gpu-failures">
      <summary className="flex cursor-pointer list-none items-center gap-3 px-4 py-2.5 text-sm text-fg">
        <span className="text-fg-subtle transition-transform group-open:rotate-90" aria-hidden>
          ▸
        </span>
        <span>
          {n === 1 ? "1 job failed" : `${n} jobs failed`} in the last hour
          <span className="text-fg-subtle"> · {v.failures.map((f) => f.title.toLowerCase()).slice(0, 2).join(" · ")}</span>
        </span>
      </summary>
      <ul className="divide-y divide-border-subtle border-t border-border-subtle">
        {v.failures.map((f) => (
          <FailureRow key={f.id} f={f} />
        ))}
      </ul>
    </details>
  );
}

function FailureRow({ f }: { f: PlainFailure }) {
  const chat = useChatPanel();
  const when =
    f.first_at && f.last_at && clock(f.first_at) !== clock(f.last_at)
      ? `${clock(f.first_at)} – ${clock(f.last_at)}`
      : clock(f.last_at);
  return (
    <li className="grid grid-cols-[40px_1fr] gap-x-3 gap-y-1 px-4 py-3 @min-[640px]:grid-cols-[40px_1fr_auto]" data-testid={`gpu-failure-${f.id}`}>
      <KindIcon kind={f.kind} slot={f.slot} />
      <div className="min-w-0">
        <p className="text-base font-medium text-fg">{f.title}</p>
        <p className="text-sm text-fg-muted">
          {[f.items, f.subject, f.cards.length ? `on ${f.cards.join(", ")}` : "", when].filter(Boolean).join(" · ")}
        </p>
        {f.errors.length > 0 && (
        <details className="mt-1">
          <summary className="cursor-pointer text-xs text-fg-subtle hover:text-fg">The error</summary>
          <div className="mt-1 space-y-1">
            {f.errors.map((e, i) => (
              <p key={i} className="break-words text-xs text-fg-muted">
                {e}
              </p>
            ))}
          </div>
        </details>
        )}
      </div>
      {/* a private (red) failure carries no question: red never reaches the chat */}
      {f.ask ? (
      <div className="col-start-2 @min-[640px]:col-start-3 @min-[640px]:self-start">
        <Button
          variant="outline"
          size="sm"
          disabled={!chat}
          title={chat ? "okuro opens the chat and finds out: a class-level error, or this job?" : "The chat panel is not available here"}
          onClick={() => chat?.ask(f.ask)}
        >
          Investigate
        </Button>
      </div>
      ) : null}
    </li>
  );
}

/** THREE TONES, ONE MEANING EACH (owner 2026-11-05: "89 % full" on an idle card
 *  read as a mistake, the hatch meant nothing to him). In use = solid (the
 *  work's category colour, grey for what is loaded but idle); kept, still
 *  empty = a pale wash; free = the surface. The words under the bar name all
 *  three — no tone has to be decoded. */
const GROUP_PAINT: Record<"use" | "kept" | "free", string> = {
  use: "var(--color-fg-tertiary)",
  kept: "color-mix(in oklab, var(--color-fg-faint) 60%, transparent)",
  free: "var(--color-surface-elevated)",
};

function segPaint(m: { slot: CategorySlot | null; group?: "use" | "kept" | "free" }): CSSProperties {
  if (m.slot && m.group !== "kept") return { background: slotPaint(m.slot).bg };
  return { background: GROUP_PAINT[m.group ?? "use"] };
}

function gb(x: number | null | undefined): string {
  return x == null ? "?" : x < 10 ? x.toFixed(1) : x.toFixed(0);
}

function MemoryRow({ c, onOpen }: { c: PlainCard; onOpen: (id: string) => void }) {
  return (
    <button type="button" className="block w-full text-left" onClick={() => onOpen(`card:${c.index}`)} data-testid={`gpu-memory-${c.index}`}>
      <span className="mb-1 block text-2xs tracking-widest text-fg-subtle">MEMORY · {gb(c.total_gb)} GB</span>
      <span className="flex h-2.5 w-full gap-0.5 overflow-hidden rounded-sm" aria-hidden>
        {c.memory.map((m, i) => (
          <i key={i} className="block h-full" style={{ flex: Math.max(m.gb, 0.01), ...segPaint(m) }} />
        ))}
      </span>
      <span className="mt-1.5 flex flex-wrap gap-x-4 gap-y-0.5 text-xs text-fg-muted">
        <span className="inline-flex items-center gap-1.5">
          <i className="inline-block size-2.5 rounded-sm" style={{ background: GROUP_PAINT.use }} />
          <b className="font-medium text-fg">{gb(c.used_gb)} GB</b> in use
        </span>
        {c.kept_gb ? (
          <span className="inline-flex items-center gap-1.5">
            <i className="inline-block size-2.5 rounded-sm" style={{ background: GROUP_PAINT.kept }} />
            {gb(c.kept_gb)} GB kept, still empty
          </span>
        ) : null}
        <span className="inline-flex items-center gap-1.5">
          <i className="inline-block size-2.5 rounded-sm border border-border" style={{ background: GROUP_PAINT.free }} />
          {gb(c.free_gb)} GB free
        </span>
      </span>
    </button>
  );
}

/** A card with nothing working RESTS (owner 2026-11-05/06): icon and words
 *  centred like an empty page — never a box, which reads as an occupant. */
function Resting({ c }: { c: PlainCard }) {
  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-2 py-6 text-center" data-testid={`gpu-resting-${c.index}`}>
      <span className="grid size-12 place-items-center rounded-full bg-surface-elevated text-fg-subtle">
        <Moon className="size-6" aria-hidden />
      </span>
      <span className="text-lg font-medium text-fg">Resting</span>
      <span className="text-sm text-fg-muted">{c.rest_note ?? "nothing to do"}</span>
    </div>
  );
}

function Tile({ c, v, onOpen }: { c: PlainCard; v: PlainView; onOpen: (id: string) => void }) {
  const acts = c.activities.map((id) => v.activities[id]).filter((a): a is PlainActivity => !!a);
  const working = acts.filter((a) => a.state === "working");
  const idle = acts.filter((a) => a.state !== "working");
  const waits = v.waiting.filter((w) => c.waiting.includes(w.id));
  // CO-PRESENCE: the card is a thing okuro can look at — by its name, and by
  // the names tools use for it: "GPU0", its model, the models it has loaded
  // (shell/chat/watch.ts).
  const { ref: coRef } = useCopresenceTarget(`gpu:${c.index}`, c.card, [
    `GPU${c.index}`,
    c.model ?? "",
    ...acts.filter((a) => ["text", "pictures", "listen", "speak"].includes(a.kind)).map((a) => a.subject ?? ""),
  ]);
  return (
    <article ref={coRef} className="flex min-w-0 flex-col gap-3 border border-border bg-surface-subtle p-4" data-testid={`gpu-tile-${c.index}`}>
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-lg font-bold tracking-wide text-fg">
          {c.card}
          <span className="ml-2 text-xs font-normal tracking-normal text-fg-subtle">{c.size} graphics card</span>
        </h2>
        <BusyMini c={c} />
      </header>

      {working.length === 0 ? (
        <Resting c={c} />
      ) : (
        working.map((a) => <ActivityButton key={a.id} a={a} onOpen={onOpen} />)
      )}

      {idle.length > 0 && <IdleList items={idle} onOpen={onOpen} />}

      {waits.length > 0 && (
        <button
          type="button"
          className="flex w-full items-center gap-3 border border-dashed border-border-hover px-3 py-2 text-left text-sm text-fg-muted"
          onClick={() => onOpen(waits.length === 1 && waits[0] ? waits[0].id : `waiting:${c.card}`)}
        >
          <span className="min-w-16 text-2xs tracking-widest text-fg-subtle">WAITING</span>
          <span>
            {waits.length === 1 ? "1 job needs more space than is free: " : `${waits.length} jobs need more space than is free: `}
            {waits.map((w, i) => (
              <span key={w.id}>
                {i > 0 && " · "}
                <span style={{ color: slotPaint(w.slot).bg }}>{w.verb.toLowerCase()}</span>
              </span>
            ))}
          </span>
        </button>
      )}

      {c.next && (
        <p className="flex gap-3 border-t border-border-subtle pt-2 text-sm text-fg-muted">
          <span className="min-w-16 text-2xs tracking-widest text-fg-subtle">NEXT</span>
          <span>
            <span className="text-fg">{c.next.verb}</span> · {c.next.item} · ≈ {clock(c.next.start)} – {clock(c.next.end)}
          </span>
        </p>
      )}

      <div className="mt-auto border-t border-border-subtle pt-3">
        <MemoryRow c={c} onOpen={onOpen} />
      </div>
    </article>
  );
}

/** The card's head bar: how busy its COMPUTE is (owner 2026-11-06: "GPU usage,
 *  not memory" — memory has its own row at the bottom). Each part is who
 *  computes: working jobs in their kind's colour, the rest grey, idle empty. */
function BusyMini({ c }: { c: PlainCard }) {
  const busy = c.busy.filter((b) => b.group === "busy").reduce((k, b) => k + b.pct, 0);
  const title = c.busy.map((b) => `${b.label} ${b.pct} %`).join(" · ");
  return (
    <span className="flex items-center gap-2 text-xs text-fg-muted" title={title} data-testid={`gpu-busy-${c.index}`}>
      <span className="flex h-2.5 w-28 gap-0.5 overflow-hidden rounded-sm bg-surface-elevated" aria-hidden>
        {c.busy.map((b, i) =>
          b.group === "idle" ? (
            <i key={i} className="block h-full" style={{ flex: b.pct }} />
          ) : (
            <i key={i} className="block h-full" style={{ flex: b.pct, background: b.slot ? slotPaint(b.slot).bg : "var(--color-fg-tertiary)" }} />
          ),
        )}
      </span>
      {c.busy.length ? `${busy} % busy` : "busy unknown"}
    </span>
  );
}

/** Loaded, nobody asking: IDLE. One quiet line each — dimmed icon, no box —
 *  so it never reads as work. */
function IdleList({ items, onOpen }: { items: PlainActivity[]; onOpen: (id: string) => void }) {
  return (
    <div data-testid="gpu-idle-list">
      <p className="mb-1 text-2xs tracking-widest text-fg-subtle">LOADED, IDLE</p>
      <ul className="space-y-0.5">
        {items.map((a) => {
          const Icon = ICON[a.kind] ?? Sparkles;
          return (
            <li key={a.id}>
              <button
                type="button"
                className="flex w-full items-center gap-2 py-1 text-left text-sm text-fg-muted hover:text-fg"
                onClick={() => onOpen(a.id)}
                data-testid={`gpu-idle-${a.id}`}
              >
                <Icon className="size-4 shrink-0 text-fg-subtle" aria-hidden />
                <span className="min-w-0">
                  {a.subject || a.verb}
                  <span className="text-fg-subtle"> · {a.kind === "standby" ? a.item : a.verb.replace(/^Ready to /, "ready to ")}</span>
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function ActivityButton({ a, onOpen }: { a: PlainActivity; onOpen: (id: string) => void }) {
  const t = timeWords(a);
  const p = slotPaint(a.slot);
  const line = [a.item, a.subject].filter(Boolean).join(" · ");
  return (
    <button
      type="button"
      onClick={() => onOpen(a.id)}
      className="grid w-full grid-cols-[40px_1fr] gap-x-3 gap-y-1 border border-border-subtle bg-surface-elevated p-3 text-left hover:border-border-hover"
      data-testid={`gpu-activity-${a.id}`}
    >
      <KindIcon kind={a.kind} slot={a.slot} />
      <span className="min-w-0">
        <span className="block text-lg font-medium leading-tight text-fg">{a.verb}</span>
        <span className="block text-sm text-fg-muted">
          {a.kind === "pictures" || a.kind === "text" || a.kind === "listen" || a.kind === "speak" ? (
            <>
              {a.subject}
              {a.for_unknown ? (
                <> · for <span className="border-b border-dotted border-fg-faint text-fg-subtle">unknown job</span></>
              ) : a.for ? (
                <> · for {a.for}</>
              ) : null}
            </>
          ) : (
            <>
              {line}
              {a.for ? <> · for {a.for}</> : null}
            </>
          )}
        </span>
        {(a.state === "ready" || a.state === "loading") && a.item && (
          <span className="mt-0.5 block text-xs text-fg-subtle">{a.item}</span>
        )}
      </span>
      {a.state === "working" && (
        <span className="col-start-2 mt-1 block">
          <span className="block h-1.5 overflow-hidden rounded-full bg-surface">
            {a.end_known ? (
              <b className="block h-full rounded-full" style={{ width: `${Math.round((a.progress ?? 0) * 100)}%`, background: p.bg }} />
            ) : (
              <b
                className="block h-full rounded-full"
                style={{ width: "100%", background: `repeating-linear-gradient(90deg, ${p.bg} 0 8px, transparent 8px 14px)` }}
              />
            )}
          </span>
          <span className="mt-1 flex flex-wrap justify-between gap-2 text-xs text-fg-muted">
            <span className="font-medium text-fg">{t.big}</span>
            <span>{t.small}</span>
          </span>
        </span>
      )}
    </button>
  );
}

// ── waiting + also ─────────────────────────────────────────────────────

function needWords(w: PlainWaiting): string {
  return Object.entries(w.need)
    .map(([card, gb]) => `${gb.toFixed(0)} GB on ${card}`)
    .join(" or ");
}

function WaitingList({ v, onOpen }: { v: PlainView; onOpen: (id: string) => void }) {
  return (
    <section aria-label="Waiting for space">
      <h2 className="mb-2 text-xs tracking-widest text-fg-subtle">
        WAITING FOR SPACE <span className="tracking-normal text-fg-muted">· {v.waiting.length} job{v.waiting.length === 1 ? "" : "s"}</span>
      </h2>
      <div className="grid gap-2">
        {v.waiting.map((w) => (
          <button
            key={w.id}
            type="button"
            onClick={() => onOpen(w.id)}
            className="grid w-full grid-cols-[40px_1fr] items-center gap-x-3 gap-y-1 border border-dashed border-border-hover bg-surface-subtle p-3 text-left hover:border-fg-subtle @min-[640px]:grid-cols-[40px_1fr_auto]"
          >
            <KindIcon kind={w.kind} slot={w.slot} />
            <span className="min-w-0">
              <span className="block text-base font-medium text-fg">{w.verb}</span>
              <span className="block text-sm text-fg-muted">
                {w.subject}
                {w.batch ? ` · ${w.batch.total - w.batch.done} of ${w.batch.total} left` : ""}
              </span>
            </span>
            <span className="col-start-2 text-xs text-fg-muted @min-[640px]:col-start-3 @min-[640px]:text-right">
              needs <b className="font-medium text-fg">{needWords(w)}</b>
              <br />
              {w.waited_s != null ? `waiting ${mins(w.waited_s)}` : "waiting"}
              {" · "}
              {w.may_start ? (w.may_start.at <= v.at + 60 ? "starting any moment" : `may start ≈ ${clock(w.may_start.at)}`) : "no start time yet"}
            </span>
          </button>
        ))}
      </div>
    </section>
  );
}

function Also({ v, onOpen }: { v: PlainView; onOpen: (id: string) => void }) {
  return (
    <p className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-fg-subtle">
      <span>Also on the cards:</span>
      {v.also.map((a) => (
        <button key={a.id} type="button" className="border-b border-dotted border-fg-faint text-fg-muted" onClick={() => onOpen(a.id)}>
          {a.label}
        </button>
      ))}
      {v.failures.length === 0 && <span>No failures in the last hour.</span>}
    </p>
  );
}

// ── level 2: the sheet ─────────────────────────────────────────────────

function DetailSheet({ v, id, onClose }: { v: PlainView; id: string | null; onClose: () => void }) {
  return (
    <Sheet open={!!id} onOpenChange={(o) => !o && onClose()}>
      <SheetContent side="right" className="w-[min(560px,100vw)] overflow-y-auto">
        {id ? <SheetBody v={v} id={id} onDone={onClose} /> : null}
      </SheetContent>
    </Sheet>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mt-6">
      <h3 className="mb-2 text-2xs tracking-widest text-fg-subtle">{title.toUpperCase()}</h3>
      {children}
    </section>
  );
}

function Kv({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
      {rows.map(([k, val]) => (
        <div key={k} className="contents">
          <dt className="text-fg-subtle">{k}</dt>
          <dd className="text-fg">{val}</dd>
        </div>
      ))}
    </dl>
  );
}

function Path({ steps }: { steps: string[] }) {
  return (
    <ol className="text-sm text-fg-muted">
      {steps.map((s, i) => (
        <li key={i} className="relative border-l-2 border-border py-1.5 pl-4">
          <span
            className={`absolute -left-[7px] top-3 size-3 rounded-full border-2 ${i === steps.length - 1 ? "border-fg-muted bg-fg-muted" : "border-fg-faint bg-surface"}`}
          />
          {s}
        </li>
      ))}
    </ol>
  );
}

function BatchDots({ a }: { a: { batch?: PlainActivity["batch"]; slot: CategorySlot | null } }) {
  const b = a.batch;
  if (!b) return null;
  const p = slotPaint(a.slot);
  return (
    <>
      <div className="flex flex-wrap gap-1">
        {b.states.map((s, i) => (
          <span
            key={i}
            title={s}
            className={`grid size-8 place-items-center text-xs ${s === "done" ? "bg-surface-elevated text-fg-subtle" : s === "running" ? "border-2 font-bold" : s === "waiting" ? "border-2 border-dashed" : "border border-dashed border-border-hover text-fg-muted"}`}
            style={s === "running" || s === "waiting" ? { borderColor: p.bg, color: "var(--color-fg-primary)" } : undefined}
          >
            {s === "done" ? "✓" : i + 1}
          </span>
        ))}
      </div>
      <p className="mt-1.5 text-xs text-fg-subtle">
        {b.done} done · {b.running} running{b.waiting ? ` · ${b.waiting} waiting for space` : ""} · {b.left} to go
        {b.done_at ? ` · all done ≈ ${clock(b.done_at)}` : ""}
      </p>
    </>
  );
}

function SheetBody({ v, id, onDone }: { v: PlainView; id: string; onDone: () => void }) {
  if (id.startsWith("card:")) return <CardSheet v={v} index={Number(id.slice(5))} />;
  if (id.startsWith("waiting:")) {
    const card = id.slice(8);
    const ws = card === "all" ? v.waiting : v.waiting.filter((w) => card in w.need);
    return (
      <>
        <SheetHeader>
          <SheetTitle>Waiting for space{card !== "all" ? ` on ${card}` : ""}</SheetTitle>
          <SheetDescription>{ws.length} job{ws.length === 1 ? "" : "s"} · tap one for details</SheetDescription>
        </SheetHeader>
        <div className="px-4 pb-6">{ws.map((w) => <WaitBody key={w.id} w={w} onDone={onDone} compact />)}</div>
      </>
    );
  }
  if (id === "standby") {
    const members = (v.also.find((a) => a.id === "standby")?.members ?? [])
      .map((m) => v.activities[m])
      .filter((a): a is PlainActivity => !!a);
    return (
      <>
        <SheetHeader>
          <SheetTitle>Image makers on standby</SheetTitle>
          <SheetDescription>{members.length} · ready for the next picture or video, each keeps some memory</SheetDescription>
        </SheetHeader>
        <div className="space-y-4 px-4 pb-6">
          {members.map((a) => (
            <div key={a.id}>
              <Kv rows={[[a.card, `${a.item} · ${(a.memory_gb ?? 0).toFixed(1)} GB in use, ${(a.reserved_gb ?? 0).toFixed(1)} GB kept for it${a.subject ? ` · ${a.subject}` : ""}`]]} />
              <Actions actions={a.actions} onDone={onDone} />
            </div>
          ))}
        </div>
      </>
    );
  }
  const w = v.waiting.find((x) => x.id === id);
  if (w) {
    return (
      <>
        <SheetHeader>
          <div className="flex items-center gap-3">
            <KindIcon kind={w.kind} slot={w.slot} size="lg" />
            <div>
              <SheetTitle>{w.verb}</SheetTitle>
              <SheetDescription>{w.subject} · waiting for space</SheetDescription>
            </div>
          </div>
        </SheetHeader>
        <div className="px-4 pb-6">
          <WaitBody w={w} onDone={onDone} />
        </div>
      </>
    );
  }
  const a = v.activities[id];
  if (!a) return <SheetHeader><SheetTitle>Gone</SheetTitle><SheetDescription>This finished a moment ago.</SheetDescription></SheetHeader>;
  const t = timeWords(a);
  return (
    <>
      <SheetHeader>
        <div className="flex items-center gap-3">
          <KindIcon kind={a.kind} slot={a.slot} size="lg" />
          <div>
            <SheetTitle>{a.verb}</SheetTitle>
            <SheetDescription>{[a.item, a.subject, `on ${a.card}`].filter(Boolean).join(" · ")}</SheetDescription>
          </div>
        </div>
      </SheetHeader>
      <div className="px-4 pb-8">
        {a.state === "working" && (
          <div className="border border-border-subtle bg-surface-elevated p-3">
            <p className="text-xl font-medium text-fg">
              {t.big}
              {a.end_known && a.started_at && a.expected_s ? ` · done ≈ ${clock(a.started_at + a.expected_s)}` : ""}
            </p>
            <p className="mt-1 text-xs text-fg-muted">
              {a.started_at ? `Started ${clock(a.started_at)} · ` : ""}
              {a.basis}
            </p>
          </div>
        )}
        {a.words && (
          <Section title="What it makes">
            <p className="border-l-2 border-border pl-3 text-base text-fg">{a.words}</p>
          </Section>
        )}
        {a.note && <p className="mt-4 text-sm text-fg-muted">{a.note}</p>}
        {a.purpose ? (
          <Section title="Why it runs">
            <Path
              steps={[
                ...a.purpose.path,
                a.batch?.done_at
                  ? `all ${a.batch.total} done ≈ ${clock(a.batch.done_at)}${a.purpose.next_step ? ` · then: ${a.purpose.next_step}` : ""}`
                  : a.purpose.next_step
                    ? `then: ${a.purpose.next_step}`
                    : "",
              ].filter(Boolean)}
            />
          </Section>
        ) : a.for_unknown ? (
          <Section title="Why it runs">
            <p className="text-sm text-fg-muted">
              Not known. The request came through okuro's model gateway, and okuro does not record yet which job or chat sent it.
            </p>
          </Section>
        ) : null}
        {a.batch && (
          <Section title={`The ${a.batch.total} test ${a.kind === "video" ? "videos" : "items"}`}>
            <BatchDots a={a} />
          </Section>
        )}
        {a.programs && (
          <Section title="Programs">
            <Kv rows={a.programs.map((p) => [p.name, `${(p.gb * 1024).toFixed(0)} MB`])} />
          </Section>
        )}
        {a.kind !== "screen" && (
          <Section title="On the card">
            <Kv
              rows={[
                ["Memory", `${(a.memory_gb ?? 0).toFixed(1)} GB${a.reserved_gb ? `, plus ${a.reserved_gb.toFixed(1)} GB set aside` : ""}`],
                ...(a.power_pct != null ? ([["Power", `${a.power_pct} % of ${a.card}`]] as [string, ReactNode][]) : []),
              ]}
            />
          </Section>
        )}
        {a.kind === "helper" && <p className="mt-4 text-sm text-fg-muted">{a.subject}</p>}
        <Actions actions={a.actions} onDone={onDone} />
        {a.tech && a.tech.length > 0 && (
          <details className="mt-6 border-t border-border pt-3">
            <summary className="cursor-pointer text-2xs tracking-widest text-fg-subtle">TECHNICAL DETAILS</summary>
            <div className="mt-2">
              <Kv rows={a.tech.map((x) => [x.k, <span className="break-words text-fg-muted">{x.v}</span>])} />
            </div>
          </details>
        )}
      </div>
    </>
  );
}

function WaitBody({ w, onDone, compact }: { w: PlainWaiting; onDone: () => void; compact?: boolean }) {
  return (
    <div className={compact ? "mt-4 border-t border-border-subtle pt-3" : ""}>
      {compact && <p className="text-base font-medium text-fg">{w.verb} · <span className="text-fg-muted">{w.subject}</span></p>}
      <div className="mt-2 border border-border-subtle bg-surface-elevated p-3">
        <p className="text-lg font-medium text-fg">
          {w.may_start
            ? w.may_start.at <= Date.now() / 1000 + 60
              ? `Starting any moment on ${w.may_start.card}`
              : `May start ≈ ${clock(w.may_start.at)} on ${w.may_start.card}`
            : "No start time yet"}
        </p>
        <p className="mt-1 text-xs text-fg-muted">
          {Object.entries(w.need)
            .map(([card, gb]) => `needs ${gb.toFixed(1)} GB on ${card}, ${w.free[card] != null ? `${(w.free[card] as number).toFixed(1)} GB free` : "free unknown"}`)
            .join(" · ")}
          {w.waited_s != null ? ` · waiting ${mins(w.waited_s)}` : ""}
          {w.tries ? `, asked ${w.tries} times` : ""}
        </p>
      </div>
      {!w.may_start &&
        Object.entries(w.held).map(([card, rows]) =>
          rows.length ? (
            <Section key={card} title={`What keeps the room on ${card}`}>
              <Kv rows={rows.map((r) => [r.label, `${r.gb.toFixed(1)} GB`])} />
            </Section>
          ) : null,
        )}
      {w.words && !compact && (
        <Section title="What it makes">
          <p className="border-l-2 border-border pl-3 text-base text-fg">{w.words}</p>
        </Section>
      )}
      {w.purpose && !compact && (
        <Section title="Why it runs">
          <Path steps={[...w.purpose.path, w.purpose.next_step ? `then: ${w.purpose.next_step}` : ""].filter(Boolean)} />
        </Section>
      )}
      {w.batch && !compact && (
        <Section title={`The ${w.batch.total} test items`}>
          <BatchDots a={{ batch: w.batch, slot: w.slot }} />
        </Section>
      )}
      <Actions actions={w.actions} onDone={onDone} />
    </div>
  );
}

function CardSheet({ v, index }: { v: PlainView; index: number }) {
  const c = v.cards.find((x) => x.index === index);
  if (!c) return null;
  return (
    <>
      <SheetHeader>
        <SheetTitle>{c.card} · what fills it</SheetTitle>
        <SheetDescription>
          {c.size === "big" ? "Big" : "Small"} graphics card · {c.total_gb?.toFixed(0)} GB memory ·{" "}
          {gb(c.used_gb)} GB in use · {gb(c.free_gb)} GB free
        </SheetDescription>
      </SheetHeader>
      <div className="px-4 pb-8">
        {(["use", "kept", "free"] as const).map((grp) => {
          const rows = c.memory.filter((m) => m.group === grp);
          if (!rows.length) return null;
          const title = grp === "use" ? `In use · ${gb(c.used_gb)} GB` : grp === "kept" ? `Kept, still empty · ${gb(c.kept_gb)} GB` : `Free · ${gb(c.free_gb)} GB`;
          return (
            <Section key={grp} title={title}>
              <div className="grid grid-cols-[14px_1fr_auto] gap-x-3 gap-y-1.5 text-sm">
                {rows.map((m, i) => (
                  <div key={i} className="contents">
                    <i className="mt-1 block size-3 rounded-sm" style={segPaint(m)} />
                    <span className="text-fg-muted">{m.label}</span>
                    <span className="text-right text-fg">{m.gb.toFixed(1)} GB</span>
                  </div>
                ))}
              </div>
              {grp === "kept" && (
                <p className="mt-2 text-xs text-fg-subtle">
                  Nothing is in it yet, but no new job can use it: loaded programs keep room to grow into, and okuro
                  keeps a little safety space.
                </p>
              )}
            </Section>
          );
        })}
        <Section title="Card">
          <Kv
            rows={[
              ["Model", c.model ?? "unknown"],
              ["Power", c.power_pct != null ? `${c.power_pct} % in use` : "unknown"],
              ["Heat", c.temp_c != null ? `${c.temp_c} °C` : "unknown"],
            ]}
          />
        </Section>
      </div>
    </>
  );
}

function Actions({ actions, onDone }: { actions: PlainAction[]; onDone: () => void }) {
  const qc = useQueryClient();
  const [confirm, setConfirm] = useState<PlainAction | null>(null);
  const run = useMutation({
    mutationFn: (a: PlainAction): Promise<unknown> =>
      a.kind === "cancel_make"
        ? makeApi.cancel(a.target)
        : a.kind === "runtime_stop"
          ? gpuApi.stopRuntime(a.target)
          : gpuApi.unloadEngine(a.target),
    onSuccess: (_r, a) => {
      toast.success(a.kind === "cancel_make" ? "Stopped" : a.kind === "runtime_stop" ? "Turned off" : "Unloaded");
      setConfirm(null);
      qc.invalidateQueries({ queryKey: ["gpu"] });
      onDone();
    },
    onError: (err, a) => toastError(`Couldn't ${a.label.toLowerCase()}`, err),
  });
  if (!actions.length) return null;
  return (
    <div className="mt-6 flex flex-wrap items-center gap-2">
      {actions.map((a) =>
        a.kind === "open_task" ? (
          <Button key={a.label} variant="outline" size="sm" asChild>
            <Link to={`/work/tasks/${encodeURIComponent(a.target)}`}>{a.label}</Link>
          </Button>
        ) : confirm?.label === a.label ? (
          <span key={a.label} className="inline-flex items-center gap-2 text-sm text-fg">
            {a.label}?
            <Button variant="destructive" size="sm" disabled={run.isPending} onClick={() => run.mutate(a)}>
              {run.isPending && <Loader2 className="mr-1.5 animate-spin" />}Yes
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setConfirm(null)}>
              No
            </Button>
          </span>
        ) : (
          <Button key={a.label} variant="outline" size="sm" onClick={() => setConfirm(a)}>
            {a.label}
          </Button>
        ),
      )}
    </div>
  );
}
