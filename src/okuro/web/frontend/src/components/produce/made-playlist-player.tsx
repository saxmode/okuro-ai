// <!-- AGENT_HEADER
// role: code
// purpose: The Made PLAYLIST PLAYER — the clips of a playlist full screen, one
//   after another, endlessly (the last is followed by the first). The overlay is
//   portaled to document.body (memory b4df6bf7: a fixed overlay inside the
//   sidebar / leaf subtree is out-bid by its siblings; the overlay-portals gate
//   asks for a portal) and takes the Fullscreen API on its own root: the owner
//   sees the clips and nothing else. Where the viewer refuses full screen (the
//   desktop app's WebEngine may) the overlay still covers the whole window.
//   NO BLACK GAP between clips: two <video> elements alternate. The one on
//   screen plays; the other already holds the NEXT clip (preload="auto", set
//   once the front one is playing, so it never competes with it), and a clip's
//   end swaps them — the old one stays on screen until the new one is playing,
//   so there is never an empty frame. A single clip loops by the attribute.
//   The file asked for is the clip, or its VP9/WebM variant where H.264 does not
//   decode (lib/made-playlist needsWebm / playUrl — the desktop app, per
//   memory b19f6fa5); a clip that will not play as asked for is asked for as WebM
//   once before it is given up (the viewer may say it decodes H.264 and not this
//   clip).
//   A clip that fails is skipped; when every clip has failed in a row the player
//   says so instead of spinning. NO CONTROLS unless the mouse moves (they fade
//   after 2.5 s, the cursor with them). Keys: ← → previous / next, Space
//   pause, M mute, Esc leave (Esc also leaves full screen, which closes the
//   player too: fullscreenchange, as slides/present-mode does).
// index: PlaylistPlayer
// AGENT_HEADER_END -->
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ChevronLeft, ChevronRight, Pause, Play, Volume2, VolumeX, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useFrameStamp } from "@/lib/ground-portal";
import type { MadeItem } from "@/lib/make-api";
import { needsWebm, playUrl, stepIndex } from "@/lib/made-playlist";
import { cn } from "@/lib/utils";
import { useCopresenceTarget } from "@/shell/chat/copresence";

/** How long the controls stay after the mouse last moved. */
const HUD_MS = 2500;

type Slot = 0 | 1;
const other = (s: Slot): Slot => (s === 0 ? 1 : 0);

export function PlaylistPlayer({ name, items, start = 0, onClose }: {
  name: string;
  /** the clips, in play order */
  items: MadeItem[];
  /** the place to start at */
  start?: number;
  onClose: () => void;
}) {
  const n = items.length;
  const { probe, frameProps } = useFrameStamp();
  const root = useRef<HTMLDivElement>(null);
  // CO-PRESENCE: the player and its controls (previous, play, next, sound, close)
  const { ref: coPlayerRef } = useCopresenceTarget("ui:produce.playlist-player", "Playlist player");
  const video0 = useRef<HTMLVideoElement>(null);
  const video1 = useRef<HTMLVideoElement>(null);
  const el = (s: Slot) => (s === 0 ? video0 : video1);
  // does this viewer need the WebM variant? asked once
  const webm = useMemo(() => needsWebm(), []);
  const [index, setIndex] = useState(() => Math.min(Math.max(start, 0), Math.max(n - 1, 0)));
  /** the element playing now; the other holds the next clip */
  const [front, setFront] = useState<Slot>(0);
  /** the element on screen: a front takes over only once it is PLAYING (none
   *  until the first one is) */
  const [shown, setShown] = useState<Slot | null>(null);
  const [paused, setPaused] = useState(false);
  const [muted, setMuted] = useState(false);
  const [hud, setHud] = useState(true);
  const [broken, setBroken] = useState(false);
  const failures = useRef(0);
  /** clips whose own file would not play: asked for as WebM from then on */
  const forced = useRef(new Set<string>());
  const hudTimer = useRef<number | undefined>(undefined);
  const hudOn = useRef(true);
  const closeRef = useRef(onClose);
  useEffect(() => { closeRef.current = onClose; });

  /** Give an element a clip (nothing when it already holds it, in the same form). */
  const assign = useCallback((slot: Slot, item: MadeItem | undefined) => {
    const v = (slot === 0 ? video0 : video1).current;
    if (!v || !item) return;
    const asWebm = webm || forced.current.has(item.id);
    const key = `${item.id}${asWebm ? "#webm" : ""}`;
    if (v.dataset.clip === key) return;
    v.dataset.clip = key;
    v.src = playUrl(item, asWebm);
  }, [webm]);

  const advance = useCallback(() => {
    if (n <= 1) return;
    setIndex((i) => stepIndex(i, n, 1));
    setFront(other);
  }, [n]);

  /** The clip on screen cannot be played: on to the next, or — when every clip
   *  has failed in a row — say so. */
  const fail = useCallback(() => {
    failures.current += 1;
    if (failures.current >= n) setBroken(true);
    else advance();
  }, [n, advance]);

  // full screen on open (the click on Play is the user gesture); leaving it by
  // any route (Esc, the OS) leaves the player too
  useEffect(() => {
    const node = root.current;
    if (!node?.requestFullscreen || !document.fullscreenEnabled) return undefined;
    let asked = false;
    void node.requestFullscreen().then(() => { asked = true; }, () => { /* refused: the overlay covers the window */ });
    const onChange = () => { if (asked && document.fullscreenElement !== node) closeRef.current(); };
    document.addEventListener("fullscreenchange", onChange);
    return () => {
      document.removeEventListener("fullscreenchange", onChange);
      if (document.fullscreenElement === node) void document.exitFullscreen().catch(() => {});
    };
  }, []);

  // the clip at `index` plays on the front element (a swap finds it loaded)
  useEffect(() => {
    const v = el(front).current;
    const item = items[index];
    if (!v || !item || broken) return;
    assign(front, item);
    el(other(front)).current?.pause();
    if (v.error) { fail(); return; }
    try { v.currentTime = 0; } catch { /* not loaded yet: it starts at 0 anyway */ }
    void v.play().catch((e: unknown) => {
      const why = (e as { name?: string } | null)?.name;
      if (why === "NotAllowedError") {     // sound before any gesture: play it without
        v.muted = true;
        setMuted(true);
        void v.play().catch(() => {});
      } else if (why === "NotSupportedError") {
        fail();
      }                                   // AbortError: another clip took the element
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- a new item list is a new player
  }, [index, front, broken]);

  const go = useCallback((dir: 1 | -1) => {
    setPaused(false);
    if (n <= 1) {
      const v = el(front).current;
      if (v) { v.currentTime = 0; void v.play().catch(() => {}); }
      return;
    }
    if (dir === 1) advance();
    else setIndex((i) => stepIndex(i, n, -1));    // the one before is not loaded: it loads here
  }, [n, advance, front]);

  const togglePause = useCallback(() => {
    const v = el(front).current;
    if (!v) return;
    if (v.paused) { void v.play().catch(() => {}); setPaused(false); }
    else { v.pause(); setPaused(true); }
  }, [front]);

  // the controls: shown on mouse move, gone after HUD_MS
  const wake = useCallback(() => {
    if (!hudOn.current) { hudOn.current = true; setHud(true); }
    window.clearTimeout(hudTimer.current);
    hudTimer.current = window.setTimeout(() => { hudOn.current = false; setHud(false); }, HUD_MS);
  }, []);
  useEffect(() => {
    wake();
    return () => window.clearTimeout(hudTimer.current);
  }, [wake]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const k = e.key;
      if (k === "Escape") { e.preventDefault(); closeRef.current(); }
      else if (k === "ArrowRight") { e.preventDefault(); go(1); wake(); }
      else if (k === "ArrowLeft") { e.preventDefault(); go(-1); wake(); }
      else if (k === " " || k === "k") { e.preventDefault(); togglePause(); wake(); }
      else if (k === "m" || k === "M") { setMuted((m) => !m); wake(); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [go, togglePause, wake]);

  useEffect(() => { root.current?.focus({ preventScroll: true }); }, []);

  // leaving: both elements stop and let go of their files (a detached <video>
  // may keep its download — and its sound — until it is collected)
  useEffect(() => {
    const both = [video0.current, video1.current];
    return () => {
      for (const v of both) {
        if (!v) continue;
        v.pause();
        v.removeAttribute("src");
        v.load();
      }
    };
  }, []);

  /** An element could not play its clip. If it was asked for as it is (the
   *  viewer said it decodes H.264, and does not — or not this one), ask for its
   *  WebM variant once; only then is the clip given up. */
  const onError = (slot: Slot) => {
    const v = el(slot).current;
    const item = items.find((it) => it.id === v?.dataset.clip?.split("#")[0]);
    if (v && item && !webm && !forced.current.has(item.id) && !/webm/i.test(item.mime ?? "")) {
      forced.current.add(item.id);
      assign(slot, item);
      if (slot === front) void v.play().catch(() => {});
      return;
    }
    if (slot === front) fail();
  };

  const onPlaying = (slot: Slot) => {
    if (slot !== front) return;
    failures.current = 0;
    setShown(slot);
  };

  // The front one is on screen and playing: now the next clip loads behind it —
  // after the swap has rendered, so the old element is never emptied while it
  // is still what the owner sees.
  useEffect(() => {
    if (shown !== front || n <= 1 || broken) return;
    assign(other(front), items[stepIndex(index, n, 1)]);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- a new item list is a new player
  }, [shown, front, index, n, broken, assign]);

  const item = items[index];
  const stage = (slot: Slot) => (
    <video
      key={slot}
      ref={el(slot)}
      muted={muted}
      loop={n === 1}
      playsInline
      preload="auto"
      aria-hidden={slot !== shown}
      data-front={slot === front ? "true" : "false"}
      className={cn("absolute inset-0 h-full w-full object-contain", slot === shown ? "opacity-100" : "pointer-events-none opacity-0")}
      onPlaying={() => onPlaying(slot)}
      onEnded={() => { if (slot === front) advance(); }}
      onError={() => onError(slot)}
    />
  );
  const chip = "rounded-full border border-border bg-surface-subtle text-fg hover:border-accent hover:text-accent";

  return (
    <>
      {/* In-tree marker: the ground is read here and stamped on the portalled root. */}
      <span {...probe} />
      {createPortal(
        <div
          {...frameProps}
          ref={(el) => {
            root.current = el;
            coPlayerRef(el);
          }}
          data-okuro-members="button, [role=button], div[aria-label]"
          role="dialog"
          aria-modal="true"
          aria-label={`Playing ${name}`}
          tabIndex={-1}
          data-playing-index={index}
          /* A media stage, not a modal scrim: the clips on black in either
             appearance (the same deliberate local value as assets/media-lightbox). */
          className={cn("fixed inset-0 z-50 select-none overflow-hidden bg-black outline-none", !hud && "cursor-none")}
          onMouseMove={wake}
          onClick={() => { togglePause(); wake(); }}
        >
          {stage(0)}
          {stage(1)}
          {broken && (
            <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 p-6 text-center" role="alert">
              <p className="text-sm text-fg">These clips cannot be played here.</p>
              <Button variant="outline" size="sm" onClick={(e) => { e.stopPropagation(); onClose(); }}>Close</Button>
            </div>
          )}
          <div
            className={cn("pointer-events-none absolute inset-0 flex flex-col justify-between p-4 transition-opacity duration-300", hud ? "opacity-100" : "opacity-0")}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-3">
              <span className={cn("pointer-events-auto max-w-[70%] truncate px-3 py-1 text-xs", chip, "hover:border-border hover:text-fg")}>
                {name}{n > 0 && <span className="tabular-nums"> · {index + 1} / {n}</span>}
                {item && <span className="text-fg-muted"> · {item.name}</span>}
              </span>
              <Button variant="ghost" size="icon" className={cn("pointer-events-auto", chip)} title="Close (Esc)"
                aria-label="Close the player" disabled={!hud} onClick={onClose}>
                <X aria-hidden="true" />
              </Button>
            </div>
            <div className="flex items-center justify-center gap-2">
              <Button variant="ghost" size="icon" className={cn("pointer-events-auto", chip)} title="Previous (←)"
                aria-label="Previous clip" disabled={!hud} onClick={() => { go(-1); wake(); }}>
                <ChevronLeft aria-hidden="true" />
              </Button>
              <Button variant="ghost" size="icon" className={cn("pointer-events-auto", chip)}
                title={paused ? "Play (Space)" : "Pause (Space)"} aria-label={paused ? "Play" : "Pause"}
                disabled={!hud} onClick={() => { togglePause(); wake(); }}>
                {paused ? <Play aria-hidden="true" /> : <Pause aria-hidden="true" />}
              </Button>
              <Button variant="ghost" size="icon" className={cn("pointer-events-auto", chip)} title="Next (→)"
                aria-label="Next clip" disabled={!hud} onClick={() => { go(1); wake(); }}>
                <ChevronRight aria-hidden="true" />
              </Button>
              <Button variant="ghost" size="icon" className={cn("pointer-events-auto", chip)}
                title={muted ? "Sound on (M)" : "Mute (M)"} aria-label={muted ? "Sound on" : "Mute"}
                disabled={!hud} onClick={() => { setMuted((m) => !m); wake(); }}>
                {muted ? <VolumeX aria-hidden="true" /> : <Volume2 aria-hidden="true" />}
              </Button>
            </div>
          </div>
        </div>,
        document.body,
      )}
    </>
  );
}
