import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import { ArrowLeft, ArrowRight, Check, Loader2, Plus, RotateCcw, Undo2 } from "lucide-react";
import { onboardingApi } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { OnboardingPage } from "../page";
import { useOnboardingPage } from "../shell";

/**
 * Principles step — ONE PRINCIPLE AT A TIME (owner, 2026-12-01: "not a list
 * with everything at one page. i want to use arrow keys: right: i like, left:
 * i don't like"). Measured before: the one-page grid was 3,067 px tall at
 * 1280×800 and 3,808 px at 390×844.
 *
 *   →  / "I like"        keep it      ←  / "I don't like"   leave it out
 *   Backspace / "Undo"   take back the last answer (the card comes back)
 *
 * When every card is answered a summary shows what you kept; any answer can
 * be changed there, and Next saves. The API is unchanged: the liked ones are
 * `selected`, in the library's order (GET returns it by priority), then the
 * custom ones. "Add your own" still turns a plain-English need into a
 * principle (formulatePrinciple); it is kept at once.
 *
 * KEYS: every wizard page is mounted at once, so ← → act only while this page
 * is the shell's current one (`isCurrent`), never while typing in a field OF
 * THIS PAGE, and a held key answers once (`repeat`). ↑ ↓ Enter stay the
 * shell's. A field on another page does not count: the shell moves pages
 * without moving focus, so the Name / Role / Location inputs (autofocused)
 * still hold it here — measured headless 2026-12-01, every arrow was eaten.
 *
 * FOCUS ON THE CARD (owner feedback 1, 2026-12-01: "on slider: background
 * blurred. Focus on the element."): while a card is being answered, a scrim
 * frosts everything around it — the question, the shell's rail and pulse,
 * "Add your own", Back / Next — and the card with its progress, two answers
 * and Undo sits sharp above it. Engine values only: the page's own surface
 * at 60 % (bg-surface/60, light in light, dark in dark), the engine's
 * --blur-sm (backdrop-blur-sm), its --motion-2 (transition-2); reduced
 * motion is collapsed globally (globals.css). The scrim takes no clicks, so
 * a blurred control is still reachable. OFF on the summary (nothing to focus),
 * while "Add your own" is in use (focused, holding text, or formulating), and
 * whenever this page is not the shell's current one.
 *
 * data-okuro-skip: the wizard renders before the app shell (app.tsx, route
 * "onboarding"), where okuro's chat is not mounted, and the manual has no page
 * for it (tests/web/test_ui_manual.py allows only the chat panel without a
 * route) — so okuro never points here.
 */

type Principle = { id: string; name: string; description: string; custom?: boolean };
type Custom = { id: string; name: string; description: string };
type Answer = "like" | "pass";

interface Answers {
  answers: Record<string, Answer>;
  /** Card answers in the order given — what Undo takes back. */
  history: string[];
}

type Action =
  | { type: "answer"; value: Answer; order: string[] }
  | { type: "undo" }
  | { type: "set"; id: string; value: Answer }
  | { type: "load"; answers: Record<string, Answer> }
  | { type: "reset" };

function reduce(s: Answers, a: Action): Answers {
  switch (a.type) {
    case "answer": {
      const id = a.order.find((x) => !s.answers[x]);
      if (!id) return s;
      return { answers: { ...s.answers, [id]: a.value }, history: [...s.history, id] };
    }
    case "undo": {
      const id = s.history[s.history.length - 1];
      if (!id) return s;
      const answers = { ...s.answers };
      delete answers[id];
      return { answers, history: s.history.slice(0, -1) };
    }
    case "set":
      return { ...s, answers: { ...s.answers, [a.id]: a.value } };
    case "load":
      return { answers: a.answers, history: [] };
    case "reset":
      return { answers: {}, history: [] };
  }
}

/** A short description is the meaning; a long one shows its first sentence, the rest on request. */
const SHORT = 140;
function meaningOf(description: string): { meaning: string; rest: string } {
  if (description.length <= SHORT) return { meaning: description, rest: "" };
  const m = /^(.+?[.!?])\s+(.+)$/s.exec(description);
  return m ? { meaning: m[1]!, rest: m[2]! } : { meaning: description, rest: "" };
}

/** Typing in a field of `page`: its keys are the field's, never a card answer. */
function typingIn(page: HTMLElement | null, t: EventTarget | null): boolean {
  if (!(t instanceof HTMLElement) || !page?.contains(t)) return false;
  return t.isContentEditable || t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT";
}

export function PrinciplesStep({ onAfterSave }: { onAfterSave?: () => void }) {
  const { isCurrent } = useOnboardingPage();
  const pageRef = useRef<HTMLDivElement>(null);
  const [library, setLibrary] = useState<Principle[]>([]);
  const [custom, setCustom] = useState<Custom[]>([]);
  /** Saved ids the library no longer has: kept as they were, never dropped silently. */
  const [kept, setKept] = useState<string[]>([]);
  const [{ answers, history }, dispatch] = useReducer(reduce, { answers: {}, history: [] });
  const [customDraft, setCustomDraft] = useState("");
  const [loading, setLoading] = useState(true);
  const [formulating, setFormulating] = useState(false);
  /** Focus is inside "Add your own" (its field or its button). */
  const [fieldFocused, setFieldFocused] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    onboardingApi
      .principles()
      .then((r) => {
        const lib = r.available.map((p) => ({ id: p.id, name: p.name, description: p.description }));
        setLibrary(lib);
        setCustom(r.custom);
        if (r.selected.length) {
          // Chosen before: open on the summary with those answers, not on card 1.
          const ids = [...lib.map((p) => p.id), ...r.custom.map((c) => c.id)];
          const chosen = new Set(r.selected);
          dispatch({ type: "load", answers: Object.fromEntries(ids.map((id) => [id, chosen.has(id) ? "like" : "pass"])) });
          setKept(r.selected.filter((id) => !ids.includes(id)));
        }
      })
      .catch((e) => setErr(e instanceof Error ? e.message : "Load failed"))
      .finally(() => setLoading(false));
  }, []);

  const deck: Principle[] = useMemo(
    () => [...library, ...custom.map((c) => ({ ...c, custom: true }))],
    [library, custom],
  );
  const order = useMemo(() => deck.map((p) => p.id), [deck]);
  const at = deck.findIndex((p) => !answers[p.id]);
  const card = at >= 0 ? deck[at]! : null;
  const fieldInUse = fieldFocused || customDraft.trim() !== "" || formulating;
  const focusMode = isCurrent && card !== null && !fieldInUse;
  const done = !loading && deck.length > 0 && card === null;
  const liked = deck.filter((p) => answers[p.id] === "like");
  const left = deck.filter((p) => answers[p.id] === "pass");
  const selected = [...liked.map((p) => p.id), ...kept];

  const answer = useCallback((value: Answer) => dispatch({ type: "answer", value, order }), [order]);
  const undo = useCallback(() => dispatch({ type: "undo" }), []);

  useEffect(() => {
    if (!isCurrent || loading) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.repeat || e.altKey || e.ctrlKey || e.metaKey || typingIn(pageRef.current, e.target)) return;
      if (e.key === "ArrowRight" && card) {
        e.preventDefault();
        answer("like");
      } else if (e.key === "ArrowLeft" && card) {
        e.preventDefault();
        answer("pass");
      } else if (e.key === "Backspace" && history.length) {
        e.preventDefault();
        undo();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [isCurrent, loading, card, history.length, answer, undo]);

  const formulate = async () => {
    if (!customDraft.trim()) return;
    setFormulating(true); setErr(null);
    try {
      const p = await onboardingApi.formulatePrinciple(customDraft.trim());
      setCustom((prev) => [...prev, p]);
      dispatch({ type: "set", id: p.id, value: "like" });
      setCustomDraft("");
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Formulate failed");
    } finally { setFormulating(false); }
  };

  // Wire save into the shell's onAdvance so clicking Next ALWAYS persists.
  // The save itself is the only thing that gates the advance; the
  // refreshProfile callback (onAfterSave) is fire-and-forget — if the parent's
  // profile fetch fails, the save STILL succeeded and the user should advance.
  const advance = async () => {
    setErr(null);
    try {
      await onboardingApi.savePrinciples(selected, custom);
    } catch (e) {
      // Show the actual error AND log it for browser-console diagnosis. Throw
      // to abort the advance — the selection didn't persist, user must retry.
      // eslint-disable-next-line no-console
      console.error("savePrinciples failed:", e);
      const status = (e as { status?: number })?.status;
      const msg = e instanceof Error ? e.message : "Save failed";
      setErr(status ? `${msg} (HTTP ${status})` : msg);
      throw e;
    }
    try {
      const result = onAfterSave?.();
      if (result && typeof (result as Promise<unknown>).catch === "function") {
        (result as Promise<unknown>).catch((err) => {
          // eslint-disable-next-line no-console
          console.warn("onAfterSave (refresh) failed; advance continues:", err);
        });
      }
    } catch (err) {
      // eslint-disable-next-line no-console
      console.warn("onAfterSave threw synchronously; advance continues:", err);
    }
  };

  const undoButton = (
    <Button data-okuro-skip type="button" variant="ghost" size="sm" onClick={undo} disabled={!history.length} aria-keyshortcuts="Backspace">
      <Undo2 /> Undo
    </Button>
  );

  return (
    <OnboardingPage
      question="What matters to you?"
      subtitle="One principle at a time: keep the ones agents should weigh when they decide for you."
      canAdvance={done && selected.length > 0}
      onAdvance={advance}
      onSkip={onAfterSave}
      moreInfo={
        <p>
          Principles are the durable rules you want agents to respect — short
          phrases like "default to open-source" or "never touch production on
          Fridays". Okuro surfaces them in the agent bootstrap packet so every
          session starts with them in view.
        </p>
      }
    >
      <div ref={pageRef} data-okuro-skip data-focus-mode={focusMode ? "card" : "off"} className="flex flex-col gap-6">
        {/* The scrim comes BEFORE the card in the DOM: at the same z-index the card paints over it. */}
        <div
          aria-hidden
          data-testid="principle-scrim"
          data-state={focusMode ? "on" : "off"}
          className={cn(
            "pointer-events-none fixed inset-0 z-50 bg-surface/60 backdrop-blur-sm transition-opacity transition-2",
            focusMode ? "opacity-100" : "opacity-0",
          )}
        />
        {err && (
          <div role="alert" className="rounded border border-error/40 bg-surface-elevated text-error type-small px-3 py-2">
            {err}
          </div>
        )}

        {loading ? (
          <div className="flex items-center gap-2 type-small text-fg-muted">
            <Loader2 size={14} className="animate-spin" /> Loading principles…
          </div>
        ) : card ? (
          <div className="relative z-50 flex flex-col gap-3" data-testid="principle-focus">
            <p className="type-small text-fg-muted" data-testid="principle-progress">
              {at + 1} of {deck.length}
            </p>
            <PrincipleCard principle={card} />
            <div className="grid grid-cols-2 gap-3">
              <Button
                type="button"
                variant="outline"
                size="lg"
                className="h-auto min-h-10 whitespace-normal py-2"
                onClick={() => answer("pass")}
                aria-keyshortcuts="ArrowLeft"
              >
                <ArrowLeft /> I don't like
              </Button>
              <Button
                type="button"
                variant="outline"
                size="lg"
                className="h-auto min-h-10 whitespace-normal py-2"
                onClick={() => answer("like")}
                aria-keyshortcuts="ArrowRight"
              >
                I like <ArrowRight />
              </Button>
            </div>
            <div className="flex items-center justify-between gap-3">
              <p className="hidden md:block type-small text-fg-muted">← → answer · Backspace undoes</p>
              {undoButton}
            </div>
          </div>
        ) : done ? (
          <div className="flex flex-col gap-3" data-testid="principles-summary">
            <div className="flex items-center justify-between gap-3">
              <p className="type-small text-fg-muted">
                You like {liked.length} of {deck.length}
              </p>
              <div className="flex items-center gap-1">
                {undoButton}
                <Button type="button" variant="ghost" size="sm" onClick={() => dispatch({ type: "reset" })}>
                  <RotateCcw /> Start over
                </Button>
              </div>
            </div>
            {liked.length ? (
              <ul className="flex flex-col gap-2">
                {liked.map((p) => (
                  <li key={p.id}>
                    <SummaryRow principle={p} verb="Remove" kept onClick={() => dispatch({ type: "set", id: p.id, value: "pass" })} />
                  </li>
                ))}
              </ul>
            ) : (
              <p className="type-body text-fg-muted">Nothing kept yet — add one from the list below, or Start over.</p>
            )}
            {left.length > 0 && (
              <details>
                <summary className="cursor-pointer type-label text-fg-muted">Left out · {left.length}</summary>
                <ul className="mt-2 flex flex-col gap-2">
                  {left.map((p) => (
                    <li key={p.id}>
                      <SummaryRow principle={p} verb="Add" onClick={() => dispatch({ type: "set", id: p.id, value: "like" })} />
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </div>
        ) : null}

        {!loading && (
          <div
            className="border-t border-border-subtle pt-4 flex flex-col gap-2"
            onFocus={() => setFieldFocused(true)}
            onBlur={(e) => {
              if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setFieldFocused(false);
            }}
          >
            <label htmlFor="principle-need" className="type-label text-fg">
              Add your own
            </label>
            <div className="flex items-center gap-2">
              <input
                id="principle-need"
                type="text"
                value={customDraft}
                onChange={(e) => setCustomDraft(e.target.value)}
                placeholder="e.g. never ship on Fridays"
                className="flex-1 bg-transparent border-0 border-b border-border-subtle focus:border-accent focus:outline-none type-body text-fg placeholder:text-fg-disabled py-2"
              />
              <button
                type="button"
                onClick={formulate}
                disabled={!customDraft.trim() || formulating}
                aria-label="Turn it into a principle"
                className="rounded border border-accent/40 p-1.5 text-accent hover:bg-accent-subtle disabled:opacity-30 transition-colors"
              >
                {formulating ? <Loader2 size={14} className="animate-spin" /> : <Plus size={14} />}
              </button>
            </div>
            <span className="type-small text-fg-muted">
              Describe a rule in plain English — okuro turns it into a formal principle and keeps it.
            </span>
          </div>
        )}
      </div>
    </OnboardingPage>
  );
}

/** THE CARD: what the principle is (item) and what it means (text); a long meaning keeps its rest behind More. */
function PrincipleCard({ principle }: { principle: Principle }) {
  const { meaning, rest } = meaningOf(principle.description);
  return (
    <article
      aria-live="polite"
      className="rounded-lg border border-border bg-surface-elevated p-6 flex flex-col gap-3"
      data-testid="principle-card"
    >
      <h2 className="type-lead text-fg break-words">{principle.name}</h2>
      <p className="type-body text-fg">{meaning}</p>
      {rest && (
        <details>
          <summary className="cursor-pointer type-small text-fg-muted">More</summary>
          <p className="mt-2 type-small text-fg-muted">{rest}</p>
        </details>
      )}
      {principle.custom && <span className="type-label text-fg-muted">Yours</span>}
    </article>
  );
}

/** One answered principle on the summary: its name, and the verb that changes the answer. */
function SummaryRow({
  principle,
  verb,
  kept = false,
  onClick,
}: {
  principle: Principle;
  verb: "Remove" | "Add";
  kept?: boolean;
  onClick: () => void;
}) {
  return (
    <Button
      data-okuro-skip
      type="button"
      variant={kept ? "outline" : "ghost"}
      className="h-auto w-full justify-start whitespace-normal py-2 text-left"
      aria-label={`${verb} ${principle.name}`}
      onClick={onClick}
    >
      {kept ? <Check /> : <Plus />}
      <span className="min-w-0 flex-1 break-words type-lead">{principle.name}</span>
      <span className="type-small text-fg-muted">{verb}</span>
    </Button>
  );
}
