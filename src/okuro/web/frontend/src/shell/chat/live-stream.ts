// SPDX-License-Identifier: Apache-2.0
/**
 * LIVE STREAMS — what the chat is writing into a page right now (owner ruling
 * 4, act in context). The chat's `ui_stream` events (server:
 * `okuro/web/ui_stream.py`) land here through the action router; the page that
 * owns the target kind reads its stream with `useLiveStream(kind)` and renders
 * it as it grows. The router also marks a stream SAVED when the persisting
 * tool (`note_create`, `flow_designer_save`) finished, so the page can swap
 * the draft for the stored record.
 *
 * ONE ACTIVE STREAM PER KIND. A chat writes one note or one diagram at a time;
 * a new `begin` for the kind replaces the previous stream.
 *
 * Display only. Nothing here is saved — the stored record always comes from
 * the normal tool, behind the normal gate.
 */
import { useSyncExternalStore } from "react";

export type LiveStatus = "streaming" | "ended" | "saved";

export interface LiveStream {
  kind: string;
  /** The target id the chat named (`new` before the first save). */
  id: string;
  status: LiveStatus;
  /** Accumulated text (a note's markdown). */
  text: string;
  /** Accumulated JSON lines (a flow's meta/node/edge objects). */
  lines: Record<string, unknown>[];
  /** The stored record's id once the persisting tool returned. */
  savedId?: string;
  /** Moves on every change — a page can key effects on it. */
  rev: number;
}

export interface UiStreamOp {
  kind: string;
  id: string;
  op: "begin" | "append" | "end";
  payload?: string;
  lines?: Record<string, unknown>[];
}

const streams = new Map<string, LiveStream>();
const listeners = new Set<() => void>();
let rev = 0;

function emit(): void {
  for (const l of listeners) l();
}

function subscribe(l: () => void): () => void {
  listeners.add(l);
  return () => listeners.delete(l);
}

/** Fold one `ui_stream` event into the store. */
export function applyUiStream(op: UiStreamOp): void {
  rev += 1;
  const prev = streams.get(op.kind);
  if (op.op === "begin" || !prev || prev.status === "saved" || prev.id !== op.id) {
    streams.set(op.kind, {
      kind: op.kind,
      id: op.id,
      status: op.op === "end" ? "ended" : "streaming",
      text: op.op === "append" ? (op.payload ?? "") : "",
      lines: op.op === "append" ? [...(op.lines ?? [])] : [],
      rev,
    });
  } else {
    streams.set(op.kind, {
      ...prev,
      status: op.op === "end" ? "ended" : "streaming",
      text: op.op === "append" && op.payload ? prev.text + op.payload : prev.text,
      lines: op.op === "append" && op.lines ? [...prev.lines, ...op.lines] : prev.lines,
      rev,
    });
  }
  emit();
}

/** The persisting tool finished: the record is stored under `savedId`. */
export function markSaved(kind: string, savedId: string): void {
  rev += 1;
  const prev = streams.get(kind);
  streams.set(kind, {
    kind,
    id: prev?.id ?? savedId,
    status: "saved",
    text: prev?.text ?? "",
    lines: prev?.lines ?? [],
    savedId,
    rev,
  });
  emit();
}

/** The page has taken the stored record; the draft can go. */
export function clearLiveStream(kind: string): void {
  if (!streams.delete(kind)) return;
  rev += 1;
  emit();
}

export function getLiveStream(kind: string): LiveStream | null {
  return streams.get(kind) ?? null;
}

/** Test seam. */
export function resetLiveStreams(): void {
  streams.clear();
  rev += 1;
  emit();
}

/** The live stream for one target kind, or null. */
export function useLiveStream(kind: string): LiveStream | null {
  return useSyncExternalStore(
    subscribe,
    () => streams.get(kind) ?? null,
    () => null,
  );
}
