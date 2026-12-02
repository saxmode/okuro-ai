import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { ChevronLeft, ChevronRight, Copy, Search, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { toast } from "@/components/ui/toast";
import { usePaneKeyboardArmed } from "@/lib/pane-active";
import { findInUnits, locatorLabel, pageStrip, splitOnTerm, unitNoun } from "@/lib/file-reader";
import type { FileKind, FileUnit } from "@/lib/files-api";
import { cn } from "@/lib/utils";

/** Keys typed into these belong to them, not to the pager. */
function ownsArrows(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  if (/^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName)) return true;
  return !!target.closest('[role="tablist"],[role="slider"],[role="listbox"],[role="menu"],[role="dialog"]');
}

/**
 * THE READER — one unit of a file at a time, in reading order, with the way to
 * the next one always in the same place.
 *
 * It replaces the wall of every unit stacked in one list (measured 38,530 px
 * tall for a 17-unit file at 1440). The position is the caller's, kept in the
 * URL (`?unit=`, lib/file-reader.ts), so a search hit, a chat citation and
 * Back all land on the same page. ← and → turn pages while the pane is on
 * screen and focus is not in a field, a tab list or a dialog.
 */
export function FileReader({
  units,
  kind,
  position,
  onPosition,
  onStep,
}: {
  units: FileUnit[];
  kind: FileKind;
  /** 0-based, already clamped into `units` */
  position: number;
  onPosition: (position: number) => void;
  /** move by ±n from the latest address; defaults to an absolute move */
  onStep?: (delta: number) => void;
}) {
  const total = units.length;
  const unit = units[position];
  const noun = unitNoun(kind);
  const armed = usePaneKeyboardArmed();

  const [term, setTerm] = useState("");
  const [find, setFind] = useState("");
  const hits = useMemo(() => findInUnits(units, find), [units, find]);

  const [jump, setJump] = useState("");
  const step = useCallback(
    (delta: number) => {
      if (onStep) onStep(delta);
      else onPosition(Math.max(0, Math.min(total - 1, position + delta)));
    },
    [onStep, onPosition, position, total],
  );

  useEffect(() => {
    if (!armed || total < 2) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      if (ownsArrows(e.target)) return;
      const delta = e.key === "ArrowLeft" ? -1 : 1;
      e.preventDefault();
      step(delta);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [armed, total, step]);

  if (!unit) return null;

  const go = (p: number) => onPosition(Math.max(0, Math.min(total - 1, p)));
  const submitJump = (e: FormEvent) => {
    e.preventDefault();
    const n = Number.parseInt(jump, 10);
    if (Number.isFinite(n)) go(n - 1);
    setJump("");
  };
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(unit.text);
      toast.success(`Copied ${locatorLabel(unit, position)}`);
    } catch {
      toast.error("Could not copy — the browser refused the clipboard");
    }
  };

  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="file-reader">
      {/* Pager: ‹ [n] / total › — always at the top, always in the same place. */}
      <div className="flex flex-wrap items-center gap-2">
        {total > 1 && (
          <>
            <Button
              variant="outline"
              size="sm"
              disabled={position === 0}
              onClick={() => step(-1)}
              aria-label={`Previous ${noun}`}
              title={`Previous ${noun} (←)`}
            >
              <ChevronLeft className="size-4" />
            </Button>
            <form onSubmit={submitJump} className="flex items-center gap-1 text-sm tabular-nums">
              <Input
                inputMode="numeric"
                value={jump}
                onChange={(e) => setJump(e.target.value.replace(/[^0-9]/g, ""))}
                placeholder={String(position + 1)}
                aria-label={`Go to ${noun}`}
                className="h-8 w-14 text-center"
              />
              <span className="text-fg-muted">/ {total}</span>
            </form>
            <Button
              variant="outline"
              size="sm"
              disabled={position >= total - 1}
              onClick={() => step(1)}
              aria-label={`Next ${noun}`}
              title={`Next ${noun} (→)`}
            >
              <ChevronRight className="size-4" />
            </Button>
          </>
        )}
        <span className="min-w-0 flex-1 truncate font-mono text-xs text-fg-muted" data-testid="reader-locator">
          {locatorLabel(unit, position)}
        </span>
        <Button variant="ghost" size="sm" className="gap-2" onClick={() => void copy()} title="Copy this text">
          <Copy className="size-4" /> Copy
        </Button>
      </div>

      {total > 1 && (
        <form
          className="flex items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            setFind(term.trim());
          }}
        >
          <Input
            value={term}
            onChange={(e) => setTerm(e.target.value)}
            placeholder="Find in this file — press Enter"
            aria-label="Find in this file"
            className="h-8"
          />
          <Button type="submit" variant="outline" size="sm" disabled={!term.trim()} title="Find">
            <Search className="size-4" />
          </Button>
          {find && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              title="Clear find"
              onClick={() => {
                setTerm("");
                setFind("");
              }}
            >
              <X className="size-4" />
            </Button>
          )}
        </form>
      )}
      {find && (
        <div className="flex flex-col gap-1" data-testid="find-hits">
          <span className="text-xs text-fg-muted">
            {hits.length === 0
              ? `"${find}" is not in this file`
              : `"${find}" in ${hits.length} ${hits.length === 1 ? noun : `${noun}s`}`}
          </span>
          {hits.length > 0 && (
            <ul className="flex max-h-48 flex-col overflow-y-auto rounded-lg border border-border">
              {hits.map((h) => (
                <li key={h.position} className="border-b border-border-subtle last:border-b-0">
                  <button
                    type="button"
                    onClick={() => go(h.position)}
                    aria-current={h.position === position ? "true" : undefined}
                    className={cn(
                      "flex w-full flex-col gap-0.5 px-3 py-2 text-left hover:bg-surface-elevated",
                      h.position === position && "bg-surface-elevated",
                    )}
                  >
                    <span className="flex items-center gap-2 font-mono text-xs text-fg-muted">
                      <span className="min-w-0 flex-1 truncate">{locatorLabel(units[h.position]!, h.position)}</span>
                      {h.count > 1 && <span className="tabular-nums text-fg-subtle">×{h.count}</span>}
                    </span>
                    <span className="line-clamp-2 text-xs text-fg">{h.snippet}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      <article
        className="max-w-prose whitespace-pre-wrap break-words text-sm leading-relaxed text-fg"
        aria-label={locatorLabel(unit, position)}
        data-testid="reader-text"
      >
        {splitOnTerm(unit.text, find).map((part, i) =>
          part.hit ? (
            <mark key={i} className="rounded-sm bg-accent-subtle text-fg">
              {part.text}
            </mark>
          ) : (
            <span key={i}>{part.text}</span>
          ),
        )}
      </article>

      {total > 1 && (
        <nav aria-label={`${noun[0]!.toUpperCase()}${noun.slice(1)}s`} className="flex flex-wrap items-center gap-1">
          {pageStrip(position, total).map((p, i) =>
            p === "gap" ? (
              <span key={`gap-${i}`} className="px-1 text-xs text-fg-subtle" aria-hidden>
                …
              </span>
            ) : (
              <button
                key={p}
                type="button"
                onClick={() => go(p)}
                aria-current={p === position ? "page" : undefined}
                aria-label={`${noun} ${p + 1}`}
                className={cn(
                  "min-w-8 rounded-md border px-2 py-0.5 text-xs tabular-nums transition-fast",
                  p === position
                    ? "border-accent bg-accent-subtle text-accent"
                    : "border-border text-fg-muted hover:text-fg",
                )}
              >
                {p + 1}
              </button>
            ),
          )}
        </nav>
      )}
    </div>
  );
}
