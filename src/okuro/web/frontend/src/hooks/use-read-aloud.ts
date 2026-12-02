import { useCallback, useEffect, useRef, useState } from "react";
import { ttsApi, ApiError } from "@/lib/api";

/**
 * Read-aloud for a conversation: one voice, one clip, one owner.
 *
 * ONE AUDIO ELEMENT PER CONVERSATION, held in a ref. Two overlapping clips is
 * not a degraded experience, it is an unusable one — so starting anything stops
 * whatever was speaking, and so does sending a new message or leaving the page.
 *
 * NOTHING BLOCKS. The synth request is awaited off the render path; the
 * transcript stays scrollable and the composer stays typeable while a long
 * reply renders. The only thing that changes is which control shows a spinner.
 *
 * UNAVAILABLE IS A STATE, NOT AN EXCEPTION. An install with no speech engine
 * answers 503 with a sentence; the hook keeps it in ``unavailable`` so the
 * control can say it. Failing silently is the exact behaviour this replaces.
 */
export interface ReadAloud {
  /** Message id currently being spoken, or null. */
  speakingId: string | null;
  /** Message id whose audio is being rendered right now, or null. */
  pendingId: string | null;
  /** Why this machine cannot speak, when it said so. Null while it can. */
  unavailable: string | null;
  /** Speak this message. Calling it for the message already speaking stops it. */
  speak: (messageId: string, text: string) => Promise<void>;
  /** Stop whatever is speaking. Safe to call when nothing is. */
  stop: () => void;
}

export function useReadAloud(): ReadAloud {
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const urlRef = useRef<string | null>(null);
  // Which request is current. A slow render for message A must not start
  // playing after the user has already asked for B — this is the token that
  // lets the stale one notice and drop its clip.
  const tokenRef = useRef(0);
  const [speakingId, setSpeakingId] = useState<string | null>(null);
  const [pendingId, setPendingId] = useState<string | null>(null);
  const [unavailable, setUnavailable] = useState<string | null>(null);

  const release = useCallback(() => {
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
        /* a detached element is already stopped */
      }
    }
    release();
    setSpeakingId(null);
    setPendingId(null);
  }, [release]);

  useEffect(() => {
    return () => {
      // Leaving the conversation must not leave a voice talking to an empty room.
      tokenRef.current += 1;
      try {
        audioRef.current?.pause();
      } catch {
        /* ignore */
      }
      if (urlRef.current) URL.revokeObjectURL(urlRef.current);
      urlRef.current = null;
    };
  }, []);

  const speak = useCallback(
    async (messageId: string, text: string) => {
      const body = (text ?? "").trim();
      if (!body) return;
      // A second press on the message that is speaking means "stop", not
      // "render it again" — the control is one button, so it has to be both.
      if (speakingId === messageId || pendingId === messageId) {
        stop();
        return;
      }
      stop();
      const token = (tokenRef.current += 1);
      setPendingId(messageId);
      try {
        const clip = await ttsApi.speak(body);
        if (tokenRef.current !== token) {
          URL.revokeObjectURL(clip.url);
          return;
        }
        setUnavailable(null);
        let el = audioRef.current;
        if (!el) {
          el = new Audio();
          audioRef.current = el;
        }
        el.onended = () => {
          if (tokenRef.current === token) setSpeakingId(null);
        };
        el.onerror = () => {
          if (tokenRef.current === token) {
            setSpeakingId(null);
            setUnavailable("The rendered audio could not be played.");
          }
        };
        release();
        urlRef.current = clip.url;
        el.src = clip.url;
        setPendingId(null);
        setSpeakingId(messageId);
        await el.play();
      } catch (e) {
        if (tokenRef.current !== token) return;
        setPendingId(null);
        setSpeakingId(null);
        const msg =
          e instanceof ApiError
            ? e.message
            : e instanceof Error
              ? e.message
              : "read aloud failed";
        setUnavailable(msg);
      }
    },
    [speakingId, pendingId, stop, release],
  );

  return { speakingId, pendingId, unavailable, speak, stop };
}

/**
 * "Read replies aloud", remembered PER CONVERSATION.
 *
 * Stored as the set of conversations where it is ON, not a flag per
 * conversation: a chat you never switched it on for writes nothing, and
 * switching it off deletes the entry rather than leaving a `false` behind. The
 * store stays the size of the answer instead of the size of the history.
 *
 * localStorage, not the server: this is which device is allowed to make noise,
 * and the honest answer differs between the workstation and a phone on the LAN.
 */
export const AUTO_READ_KEY = "okuro.chat.readAloud";

function loadAutoRead(): string[] {
  try {
    const raw = window.localStorage.getItem(AUTO_READ_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.filter((x) => typeof x === "string") : [];
  } catch {
    return [];
  }
}

export function useAutoRead(
  sessionId: string,
): [boolean, (next: boolean) => void] {
  const [on, setOn] = useState<boolean>(() => loadAutoRead().includes(sessionId));

  useEffect(() => {
    setOn(loadAutoRead().includes(sessionId));
  }, [sessionId]);

  const set = useCallback(
    (next: boolean) => {
      setOn(next);
      try {
        const ids = new Set(loadAutoRead());
        if (next) ids.add(sessionId);
        else ids.delete(sessionId);
        window.localStorage.setItem(AUTO_READ_KEY, JSON.stringify([...ids]));
      } catch {
        /* private mode — the preference degrades to this tab, not to broken */
      }
    },
    [sessionId],
  );

  return [on, set];
}
