// SPDX-License-Identifier: Apache-2.0
/**
 * THE VIEW PACKET — what the user is looking at, for the chat side panel.
 *
 * Owner ruling D5 (2026-10-13): PUSH + PULL. The panel posts a versioned packet
 * on every route/view change; the server stores it on the session and prepends
 * it ONCE, as a separate block, to the next user turn when it changed
 * (`okuro/web/view_context.py`). The agent can also pull it (`ui_context()`).
 *
 * TWO LAYERS, ONE PACKET.
 *   - ROUTE (free, every page): `resolveEntry` already knows topic, leaf,
 *     section and the detail id, and the IA knows their labels.
 *   - PAGE (opt-in): a page calls `usePublishViewContext(scope, contribution)`
 *     with ids and titles only — the focused record, a selection, the search
 *     and filters. Never bodies, never secrets: the server re-filters anyway.
 *
 * WHY A SCOPE. The shell keeps all five bars mounted (Law 4), so a page under
 * an INACTIVE bar is still rendered and would still publish. A contribution
 * therefore names the topic/leaf/section it belongs to, and the builder merges
 * only the ones that match the route the user is actually on.
 */
import { useEffect, useSyncExternalStore } from "react";
import { IA, leafTitle, type TopicId } from "../ia";
import { leafSlugs, resolveEntry } from "../routes";
import { loadLastLocation, loadRemembered } from "../state";
import { sectionsFor } from "../views/sections";

export const VIEW_PACKET_VERSION = 2;

export interface ViewEntity {
  kind: string;
  id: string;
  title?: string;
  /** selected | listed | open | diff … */
  rel?: string;
}

export interface ViewQuery {
  search?: string;
  filters?: Record<string, string | number | boolean | null>;
}

export interface ViewRoute {
  path: string;
  topic?: string;
  leaf?: string;
  view?: string;
  id?: string;
}

/** An id and a title — the only shape a section detail carries (v2). */
export interface Ref {
  id: string;
  title?: string;
}

/**
 * PACKET v2 — ONE TYPED DETAIL PER SECTION (owner ruling 3, 2026-10-13).
 * Ids, titles and counts only; the server (`web/view_context.py`) is the
 * filter of record and drops anything else.
 */
export interface SectionDetails {
  notes?: { note?: Ref; folder?: Ref; selection_chars?: number };
  flow?: { diagram?: Ref; selected?: string[] };
  tasks?: { task?: Ref; subtask?: Ref; phase?: string };
  people?: { person?: Ref };
  settings?: { section?: string };
  sources?: { source?: Ref; kind?: string };
  assets?: { asset?: Ref; library?: string };
  design?: { section?: string; component?: Ref };
}

export const SECTION_KEYS = [
  "notes",
  "flow",
  "tasks",
  "people",
  "settings",
  "sources",
  "assets",
  "design",
] as const satisfies readonly (keyof SectionDetails)[];

/** One item the page shows: what it is called; its kind and id where a page
 *  registered it (`service okuro-embed`, `note n1`). */
export interface ViewItem {
  title: string;
  kind?: string;
  id?: string;
}

export interface ViewPacket extends SectionDetails {
  v: typeof VIEW_PACKET_VERSION;
  route: ViewRoute;
  title?: string;
  mode?: string;
  project?: string;
  focus?: ViewEntity;
  entities?: ViewEntity[];
  query?: ViewQuery;
  /** What the page shows right now (added at send time, `packetItems`). */
  items?: ViewItem[];
}

/** What a page may add. `null` publishes nothing (and withdraws). */
export interface ViewContribution extends SectionDetails {
  title?: string;
  mode?: string;
  project?: string;
  focus?: ViewEntity | null;
  entities?: ViewEntity[];
  query?: ViewQuery;
}

/** The section of the shell a contribution belongs to. `view` is the lower-
 *  case section slug (`files`, `gaps` …); omitted = any section of the leaf. */
export interface ViewScope {
  topic: TopicId | string;
  leaf: string;
  view?: string;
}

/** The Know › Corpora sections (`shell/mounts/know-corpora.tsx`). */
export function knowCorporaScope(view: "corpora" | "files" | "gaps" | "compare" | "discover"): ViewScope {
  return { topic: "know", leaf: "corpora", view };
}

/** Every other leaf that publishes (packet v2). One place, so a page never
 *  spells its own topic/leaf pair. */
export const LEAF_SCOPES = {
  notes: { topic: "know", leaf: "notes" },
  sources: { topic: "know", leaf: "sources" },
  flow: { topic: "work", leaf: "flow" },
  tasks: { topic: "work", leaf: "tasks" },
  people: { topic: "deliver", leaf: "people" },
  assets: { topic: "deliver", leaf: "assets" },
  settings: { topic: "system", leaf: "settings" },
  design: { topic: "system", leaf: "design" },
} as const satisfies Record<string, ViewScope>;

// ── the store ──────────────────────────────────────────────────────────

interface Entry {
  scope: ViewScope;
  contribution: ViewContribution;
}

const entries = new Map<symbol, Entry>();
const listeners = new Set<() => void>();
let version = 0;

function emit(): void {
  version += 1;
  for (const l of listeners) l();
}

function subscribe(l: () => void): () => void {
  listeners.add(l);
  return () => listeners.delete(l);
}

/** For tests and for the panel: the live contributions. */
export function contributions(): Entry[] {
  return [...entries.values()];
}

/** Test seam. */
export function resetViewContextStore(): void {
  entries.clear();
  emit();
}

/** A version number that moves whenever any page changes what it publishes. */
export function useViewContextVersion(): number {
  return useSyncExternalStore(subscribe, () => version, () => version);
}

/**
 * Publish this page's share of the view packet while it is mounted.
 *
 * Pass a MEMOISED-BY-VALUE contribution or not — the hook keys on its JSON, so
 * a fresh object with the same content does not re-publish. `null` withdraws.
 */
export function usePublishViewContext(scope: ViewScope, contribution: ViewContribution | null): void {
  const key = contribution ? JSON.stringify([scope, contribution]) : null;
  useEffect(() => {
    if (!key) return undefined;
    const [s, c] = JSON.parse(key) as [ViewScope, ViewContribution];
    const token = Symbol("view-context");
    entries.set(token, { scope: s, contribution: c });
    emit();
    return () => {
      entries.delete(token);
      emit();
    };
  }, [key]);
}

// ── the builder ────────────────────────────────────────────────────────

const MAX_ENTITIES = 25;
const MAX_TITLE = 120;

function cap(text: string | undefined, n = MAX_TITLE): string | undefined {
  if (text == null) return undefined;
  const t = String(text).replace(/\s+/g, " ").trim();
  return t.length <= n ? t : `${t.slice(0, n - 1)}…`;
}

function scopeMatches(scope: ViewScope, route: ViewRoute): boolean {
  if (scope.topic !== route.topic || scope.leaf !== route.leaf) return false;
  return scope.view == null || scope.view === route.view;
}

/** The route half — derived from the address alone, valid on every page. */
export function routePacket(pathname: string, search: string): ViewPacket {
  const r = resolveEntry(pathname, loadRemembered(), search, loadLastLocation());
  const t = IA.find((x) => x.id === r.topic);
  const leaf = leafSlugs(r.topic)[r.leafIndex];
  const sections = leaf ? sectionsFor(r.topic, leaf) : [];
  const section = sections.length > 1 ? sections[r.viewIndex] : undefined;
  const route: ViewRoute = {
    path: pathname,
    topic: r.topic,
    ...(leaf ? { leaf } : {}),
    ...(section ? { view: section.toLowerCase() } : {}),
    ...(r.id ? { id: r.id } : {}),
  };
  const parts = [t?.label, t ? leafTitle(t, r.leafIndex) : undefined, section];
  return {
    v: VIEW_PACKET_VERSION,
    route,
    title: cap(parts.filter(Boolean).join(" › ")),
  };
}

/** Route half + the matching page contributions, capped. */
export function buildViewPacket(
  pathname: string,
  search: string,
  live: Entry[] = contributions(),
): ViewPacket {
  const packet = routePacket(pathname, search);
  const entities: ViewEntity[] = [];
  for (const { scope, contribution: c } of live) {
    if (!scopeMatches(scope, packet.route)) continue;
    if (c.title) packet.title = cap(`${packet.title} — ${c.title}`);
    if (c.mode) packet.mode = c.mode;
    if (c.project) packet.project = c.project;
    if (c.focus) packet.focus = { ...c.focus, title: cap(c.focus.title) };
    for (const key of SECTION_KEYS) {
      const detail = c[key];
      if (detail) mergeDetail(packet, key, detail);
    }
    for (const e of c.entities ?? []) entities.push({ ...e, title: cap(e.title) });
    if (c.query) {
      packet.query = {
        ...(packet.query ?? {}),
        ...(c.query.search ? { search: cap(c.query.search) } : {}),
        filters: { ...(packet.query?.filters ?? {}), ...(c.query.filters ?? {}) },
      };
      if (packet.query.filters && Object.keys(packet.query.filters).length === 0) {
        delete packet.query.filters;
      }
    }
  }
  if (entities.length) packet.entities = entities.slice(0, MAX_ENTITIES);
  return packet;
}

const MAX_SELECTED = 25;

function capRef(r: Ref | undefined): Ref | undefined {
  return r && r.id ? { id: String(r.id), ...(r.title ? { title: cap(r.title) } : {}) } : undefined;
}

/** Copy one section detail into the packet: refs capped, lists capped, empty
 *  fields dropped. A later contribution for the same section merges over it. */
function mergeDetail(packet: ViewPacket, key: keyof SectionDetails, detail: object): void {
  const out: Record<string, unknown> = { ...((packet[key] as object | undefined) ?? {}) };
  for (const [k, v] of Object.entries(detail as Record<string, unknown>)) {
    if (v == null || v === "") continue;
    if (Array.isArray(v)) {
      if (v.length) out[k] = v.slice(0, MAX_SELECTED).map(String);
    } else if (typeof v === "object") {
      const r = capRef(v as Ref);
      if (r) out[k] = r;
    } else {
      out[k] = typeof v === "string" ? cap(v) : v;
    }
  }
  if (Object.keys(out).length) (packet as unknown as Record<string, unknown>)[key] = out;
}

/** The server keeps as many (`web/view_context.py` MAX_ITEMS). */
export const MAX_ITEMS = 40;

/**
 * THE PAGE'S ITEMS for the packet (shell/chat/watch.ts `pageItems`), so the
 * agent can say what is on the page without a tool: a row a page registered
 * says its kind and id (`service:okuro-embed`), one the scan found only its
 * label (`item:` keys are the scan's, not ids). Never a control (those are
 * `points`), never what the packet already names, never twice. Capped.
 */
export function packetItems(
  items: readonly { key: string; label: string }[],
  packet?: Pick<ViewPacket, "focus" | "entities">,
): ViewItem[] {
  const named = new Set(
    [packet?.focus, ...(packet?.entities ?? [])].filter((e): e is ViewEntity => !!e).map((e) => `${e.kind}:${e.id}`),
  );
  const out: ViewItem[] = [];
  const seen = new Set<string>();
  for (const { key, label } of items) {
    const at = key.indexOf(":");
    const kind = key.slice(0, at);
    if (kind === "ui" || kind === "editor" || named.has(key)) continue;
    const title = cap(label);
    const id = kind === "item" ? undefined : key.slice(at + 1);
    const dedupe = id ? key : `item:${title}`;
    if (!title || seen.has(dedupe)) continue;
    seen.add(dedupe);
    out.push(id ? { title, kind, id } : { title });
    if (out.length >= MAX_ITEMS) break;
  }
  return out;
}

/** Stable identity for change detection (the server decides again). */
export function packetKey(p: ViewPacket): string {
  return JSON.stringify(p);
}
