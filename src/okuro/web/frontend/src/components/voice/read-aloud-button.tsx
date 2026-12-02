// SPDX-License-Identifier: Apache-2.0
/**
 * Bottom-right corner Read Aloud action (`Corner.tsx` / `PhoneShell.tsx`).
 *
 * Flow requested by owner (2026-11-09):
 *   1. Click the speaker glyph inside the bottom-right `.genact` floating bar
 *   2. Click any container on the screen to select what should be read
 *   3. Follow-up popover asks: "Summary" or "Full article"
 *   4. Runs the tier-resolved narrator TTS pipeline (`POST /api/voice/tts/read`)
 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import {
  BookOpen,
  Crosshair,
  Loader2,
  Sparkles,
  Square,
  Volume2,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { ApiError, ttsApi } from "@/lib/api";
import { FrameOverlay } from "@/shell/components/PageTitle";
import { useCopresenceTarget } from "@/shell/chat/copresence";

export interface PickedContainer {
  label: string;
  text: string;
  wordCount: number;
}

type ReadMode = "summary" | "full";

interface ReadAloudContextApi {
  open: boolean;
  picking: boolean;
  pendingMode: ReadMode | null;
  speakingMode: ReadMode | null;
  triggerGlyph: () => void;
  startPicking: () => void;
  close: () => void;
  stop: () => void;
}

const ReadAloudContext = createContext<ReadAloudContextApi | null>(null);

const CONTAINER_SELECTOR = [
  "[data-read-container]",
  "article",
  "section",
  '[role="dialog"]',
  '[role="region"]',
  "aside",
  "main",
].join(",");

function cleanText(el: Element): string {
  const htmlEl = el as HTMLElement;
  const raw =
    typeof htmlEl.innerText === "string" && htmlEl.innerText.trim()
      ? htmlEl.innerText
      : el.textContent ?? "";
  return raw.replace(/\s+\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
}

function inferContainerLabel(el: Element, text: string): string {
  const explicit = el.getAttribute("data-read-container") || el.getAttribute("aria-label");
  if (explicit?.trim()) return explicit.trim();
  const heading = el.querySelector("h1, h2, h3, h4");
  if (heading?.textContent?.trim()) return heading.textContent.trim().slice(0, 80);
  const firstLine = text.split("\n").find((l) => l.trim().length > 0) ?? "Selected container";
  return firstLine.trim().slice(0, 80);
}

/**
 * Walk up from the clicked DOM node to the nearest meaningful readable container.
 */
export function resolveReadableContainer(target: Element | null): {
  element: HTMLElement | null;
  picked: PickedContainer | null;
} {
  if (!target) return { element: null, picked: null };

  let cur: Element | null = target;
  let candidate: HTMLElement | null = null;

  while (cur && cur !== document.body && cur !== document.documentElement) {
    if (cur.hasAttribute("data-read-ignore") || cur.closest(".genact, .winctl")) {
      return { element: null, picked: null };
    }
    const text = cleanText(cur);
    if (text.length >= 20) {
      if (cur.matches(CONTAINER_SELECTOR)) {
        candidate = cur as HTMLElement;
        break;
      }
      if (!candidate) {
        candidate = cur as HTMLElement;
      }
    }
    cur = cur.parentElement;
  }

  const chosen = candidate ?? (target as HTMLElement);
  const text = cleanText(chosen);
  if (!text) return { element: null, picked: null };
  const words = text.split(/\s+/).filter(Boolean).length;
  return {
    element: chosen,
    picked: {
      label: inferContainerLabel(chosen, text),
      text,
      wordCount: words,
    },
  };
}

export function ReadAloudHost({
  children,
  frame,
}: {
  children?: ReactNode;
  frame?: string;
}) {
  const [open, setOpen] = useState(false);
  const [picking, setPicking] = useState(false);
  const [picked, setPicked] = useState<PickedContainer | null>(null);
  const [pendingMode, setPendingMode] = useState<ReadMode | null>(null);
  const [speakingMode, setSpeakingMode] = useState<ReadMode | null>(null);
  const [readyMode, setReadyMode] = useState<ReadMode | null>(null);
  const [error, setError] = useState<string | null>(null);

  const panelRef = useRef<HTMLDivElement>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const urlRef = useRef<string | null>(null);
  const tokenRef = useRef(0);
  const hoveredRef = useRef<HTMLElement | null>(null);

  const clearHoverHighlight = useCallback(() => {
    if (hoveredRef.current) {
      hoveredRef.current.removeAttribute("data-read-hover");
      hoveredRef.current.style.removeProperty("outline");
      hoveredRef.current.style.removeProperty("outline-offset");
      hoveredRef.current = null;
    }
  }, []);

  const releaseUrl = useCallback(() => {
    if (urlRef.current) {
      URL.revokeObjectURL(urlRef.current);
      urlRef.current = null;
    }
  }, []);

  const stop = useCallback(() => {
    tokenRef.current += 1;
    const el = audioRef.current;
    if (el) {
      try {
        el.pause();
        el.removeAttribute("src");
      } catch {
        /* ignore detached media element */
      }
    }
    releaseUrl();
    setPendingMode(null);
    setSpeakingMode(null);
    setReadyMode(null);
  }, [releaseUrl]);

  useEffect(() => {
    return () => {
      clearHoverHighlight();
      tokenRef.current += 1;
      try {
        audioRef.current?.pause();
      } catch {
        /* ignore */
      }
      if (urlRef.current) URL.revokeObjectURL(urlRef.current);
      urlRef.current = null;
    };
  }, [clearHoverHighlight]);

  const startPicking = useCallback(() => {
    setError(null);
    setOpen(false);
    setPicking(true);
  }, []);

  const close = useCallback(() => {
    setOpen(false);
    setPicking(false);
    clearHoverHighlight();
  }, [clearHoverHighlight]);

  const triggerGlyph = useCallback(() => {
    if (picking) {
      setPicking(false);
      clearHoverHighlight();
      return;
    }
    if (open) {
      setOpen(false);
      return;
    }
    if (speakingMode || pendingMode) {
      setOpen(true);
      return;
    }
    startPicking();
  }, [picking, open, speakingMode, pendingMode, startPicking, clearHoverHighlight]);

  // Pick mode: highlight hovered container, click selects it and opens follow-up question.
  useEffect(() => {
    if (!picking) {
      clearHoverHighlight();
      return;
    }

    const onMove = (e: PointerEvent) => {
      const target = e.target as Element | null;
      if (!target || panelRef.current?.contains(target as Node)) return;
      const { element } = resolveReadableContainer(target);
      if (element === hoveredRef.current) return;
      clearHoverHighlight();
      if (element) {
        hoveredRef.current = element;
        element.setAttribute("data-read-hover", "");
        element.style.outline = "2px solid var(--color-accent)";
        element.style.outlineOffset = "2px";
      }
    };

    const onClick = (e: MouseEvent) => {
      const target = e.target as Element | null;
      if (
        !target ||
        panelRef.current?.contains(target as Node) ||
        target.closest("[data-read-ignore]")
      ) {
        return;
      }
      e.preventDefault();
      e.stopPropagation();
      const { picked: nextPicked } = resolveReadableContainer(target);
      clearHoverHighlight();
      setPicking(false);
      if (nextPicked) {
        setPicked(nextPicked);
        setError(null);
        setOpen(true);
      }
    };

    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        clearHoverHighlight();
        setPicking(false);
      }
    };

    document.addEventListener("pointermove", onMove, true);
    document.addEventListener("click", onClick, true);
    document.addEventListener("keydown", onKey);
    return () => {
      clearHoverHighlight();
      document.removeEventListener("pointermove", onMove, true);
      document.removeEventListener("click", onClick, true);
      document.removeEventListener("keydown", onKey);
    };
  }, [picking, clearHoverHighlight]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open]);

  const runRead = useCallback(
    async (mode: ReadMode) => {
      if (!picked?.text.trim()) return;
      stop();
      setError(null);
      const token = (tokenRef.current += 1);
      setPendingMode(mode);
      // Create/prime the single HTMLAudioElement synchronously inside the user
      // click handler so long GPU-queue waits do not lose gesture activation.
      let el = audioRef.current;
      if (!el) {
        el = new Audio();
        audioRef.current = el;
      }
      el.preload = "auto";
      try {
        const clip = await ttsApi.readContainer(picked.text, mode);
        if (tokenRef.current !== token) {
          URL.revokeObjectURL(clip.url);
          return;
        }
        el.onended = () => {
          if (tokenRef.current === token) {
            setSpeakingMode(null);
            setReadyMode(null);
          }
        };
        el.onerror = () => {
          if (tokenRef.current === token) {
            setSpeakingMode(null);
            setReadyMode(null);
            setError("The rendered audio could not be played.");
          }
        };
        releaseUrl();
        urlRef.current = clip.url;
        el.src = clip.url;
        setPendingMode(null);
        setSpeakingMode(mode);
        try {
          await el.play();
        } catch {
          // Browser blocked delayed autoplay after a long GPU queue wait;
          // keep the clip loaded and surface a 1-click Play button.
          setSpeakingMode(null);
          setReadyMode(mode);
          setOpen(true);
        }
      } catch (e) {
        if (tokenRef.current !== token) return;
        setPendingMode(null);
        setSpeakingMode(null);
        setReadyMode(null);
        const msg =
          e instanceof ApiError
            ? e.message
            : e instanceof Error
              ? e.message
              : "read aloud failed";
        setError(msg);
      }
    },
    [picked, stop, releaseUrl],
  );

  const playReady = useCallback(async () => {
    const el = audioRef.current;
    if (!el || !urlRef.current || !readyMode) return;
    setError(null);
    const mode = readyMode;
    setReadyMode(null);
    setSpeakingMode(mode);
    try {
      await el.play();
    } catch (e) {
      setSpeakingMode(null);
      setError(e instanceof Error ? e.message : "Could not play audio");
    }
  }, [readyMode]);

  const api = useMemo<ReadAloudContextApi>(
    () => ({
      open,
      picking,
      pendingMode,
      speakingMode,
      triggerGlyph,
      startPicking,
      close,
      stop,
    }),
    [open, picking, pendingMode, speakingMode, triggerGlyph, startPicking, close, stop],
  );

  // CO-PRESENCE: the read-aloud panel (summary / full article, pick a container, stop)
  const { ref: coReadAloudRef } = useCopresenceTarget("ui:voice.read-aloud", "Read aloud");
  const panel = (
    <div
      ref={(el) => {
        panelRef.current = el;
        coReadAloudRef(el);
      }}
      data-okuro-members="button"
      data-testid="read-aloud-panel"
      className="w-80 rounded border border-border bg-surface-elevated p-3 shadow-lg"
    >
      <div className="mb-2 flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="text-3xs uppercase tracking-wider text-tertiary">
            Read container aloud
          </div>
          <div
            className="truncate font-mono text-xs text-fg"
            title={picked?.label ?? "No container selected"}
          >
            {picked?.label ?? "No container selected"}
          </div>
          {picked ? (
            <div className="font-mono text-3xs text-tertiary">
              {picked.wordCount.toLocaleString()} words
            </div>
          ) : null}
        </div>
        <button
          type="button"
          aria-label="Close read aloud"
          onClick={() => setOpen(false)}
          className="text-tertiary hover:text-fg"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      {error ? (
        <div
          data-testid="read-aloud-error"
          className="mb-2 rounded border border-warning/40 bg-warning/5 p-1.5 text-3xs text-warning"
        >
          {error}
        </div>
      ) : null}

      {pendingMode ? (
        <div
          data-testid="read-aloud-pending"
          className="mb-2 flex items-center gap-2 rounded border border-border-subtle bg-surface p-2 text-3xs text-fg-muted"
        >
          <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-accent" />
          <span>Queued on GPU broker / rendering audio…</span>
        </div>
      ) : null}

      {readyMode ? (
        <div className="mb-2">
          <Button
            size="sm"
            data-testid="read-aloud-play-ready"
            onClick={() => void playReady()}
            className="w-full"
          >
            <Volume2 className="mr-1.5 h-3.5 w-3.5" />
            Audio ready — click to play
          </Button>
        </div>
      ) : null}

      <div className="mb-2 text-xs text-fg-muted">
        How should okuro read this?
      </div>

      <div className="mb-2 grid grid-cols-2 gap-2">
        <Button
          size="sm"
          variant={speakingMode === "summary" || pendingMode === "summary" ? "default" : "outline"}
          disabled={!picked || pendingMode !== null}
          data-testid="read-aloud-mode-summary"
          onClick={() => void runRead("summary")}
          className="flex items-center justify-center gap-1.5"
        >
          {pendingMode === "summary" ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <Sparkles className="h-3.5 w-3.5" />
          )}
          <span>Summary</span>
        </Button>

        <Button
          size="sm"
          variant={speakingMode === "full" || pendingMode === "full" ? "default" : "outline"}
          disabled={!picked || pendingMode !== null}
          data-testid="read-aloud-mode-full"
          onClick={() => void runRead("full")}
          className="flex items-center justify-center gap-1.5"
        >
          {pendingMode === "full" ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <BookOpen className="h-3.5 w-3.5" />
          )}
          <span>Full article</span>
        </Button>
      </div>

      <div className="flex items-center justify-between gap-2">
        <Button
          size="sm"
          variant="ghost"
          data-testid="read-aloud-pick"
          onClick={startPicking}
        >
          <Crosshair className="mr-1 h-3 w-3" />
          Pick container
        </Button>

        {(speakingMode || pendingMode) && (
          <Button
            size="sm"
            variant="ghost"
            data-testid="read-aloud-stop"
            onClick={stop}
            className="text-accent"
          >
            <Square className="mr-1 h-3 w-3" />
            Stop
          </Button>
        )}
      </div>
    </div>
  );

  const catcher = picking ? (
    <FrameOverlay key={frame} takeFocus={false}>
      <div
        data-read-ignore
        data-testid="read-aloud-picker"
        className="pointer-events-none fixed inset-0 z-[100] bg-accent/5"
      >
        <div className="pointer-events-auto fixed bottom-4 right-4 flex items-center gap-2 rounded border border-accent bg-surface-elevated px-3 py-2 text-3xs text-fg shadow-lg">
          <span>Click a container to read aloud · Esc to cancel</span>
          <button
          // only while picking a container; Escape does the same — nothing for
          // okuro to walk anyone to
          data-okuro-skip
            type="button"
            onClick={() => setPicking(false)}
            className="text-tertiary hover:text-fg"
            aria-label="Cancel container selection"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>
    </FrameOverlay>
  ) : null;

  return (
    <ReadAloudContext.Provider value={api}>
      {children}
      {catcher}
      {open && !picking && (
        <FrameOverlay key={frame}>
          <div data-read-ignore className="fb-panel-host">
            {panel}
          </div>
        </FrameOverlay>
      )}
    </ReadAloudContext.Provider>
  );
}

export function ReadAloudButton({
  variant = "glyph",
  onActivate,
}: {
  variant?: "glyph";
  onActivate?: (open: () => void) => void;
} = {}) {
  // CO-PRESENCE: the corner button that opens read aloud. Before the early
  // return (hook order); it registers only when its ref attaches, so the
  // host-less branch below never registers twice.
  const { ref: coButtonRef } = useCopresenceTarget("ui:voice.read-aloud-button", "Read aloud");
  const host = useContext(ReadAloudContext);
  if (!host) {
    return (
      <ReadAloudHost>
        <ReadAloudButton variant={variant} onActivate={onActivate} />
      </ReadAloudHost>
    );
  }
  const { open, picking, pendingMode, speakingMode, triggerGlyph } = host;
  const active = open || picking || pendingMode !== null || speakingMode !== null;

  const handleClick = () => {
    if (onActivate && !open && !picking) onActivate(triggerGlyph);
    else triggerGlyph();
  };

  return (
    <button
      ref={coButtonRef}
      type="button"
      className="hit sh-ctl"
      data-testid="corner-read-aloud"
      aria-label={
        speakingMode
          ? "Read aloud playing — open controls"
          : pendingMode
            ? "Rendering audio — open controls"
            : "Read container aloud"
      }
      aria-expanded={open || picking}
      title="Select a container on screen to summarize or read aloud"
      {...(active ? { "data-on": "" } : {})}
      onClick={(e) => {
        e.stopPropagation();
        handleClick();
      }}
    >
      {pendingMode ? (
        <Loader2 className="animate-spin" aria-hidden="true" />
      ) : speakingMode ? (
        <Square aria-hidden="true" />
      ) : (
        <Volume2 aria-hidden="true" />
      )}
    </button>
  );
}
