// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · Abilities · the discovery page, capability first
//   (redesign P3, plan ba0b1151, owner "all recommended" 2026-10-06).
//   Level 1 — what okuro COULD add, one capability per row of the index
//   ("Turn a picture into a video"), grouped by what it makes, with how many
//   options and what this machine already has. Level 2 — the selected
//   capability's EVERY option (no top-3 cut), the suggested one first with
//   the server's reasons; each option: name, publisher, licence (compact,
//   Q1: chip + uploader's tag + link + disclaimer on every option — the
//   reading's sentence moves to level 3 and to the confirm every Try passes),
//   one variant's download, speed here, a base model it still needs,
//   Try · Not now · Not for me. Try asks one question at a time
//   (try-questions): the licence, which quality, may okuro download it
//   without asking — then one decision. Level 3 — closed per model: what it does
//   well · its limits · okuro's view; unknown is said as unknown (the
//   model-card digest, P2, fills it later).
//   Owner, 2026-10-15: a simple CATEGORY bar on top (Text · Code · Vision ·
//   Pictures · Video · Voice · Music & sound · 3D, ?cat=), the category's
//   capabilities as chips (?cap=), then the chosen capability's options.
//   Everything lives in the URL: ?cat= ?cap= ?lic= ?max= ?speed= ?base= ?abl=
//   ?lora= ?pick= ?hid= ?name= ?sort=.
//   The SERVER owns every fact (GET /api/models/discoveries/capabilities);
//   this file lays them out and filters / sorts what was sent.
//   Owner, 2026-10-28 ("hardly usable … a bland list of texts"; then "I need
//   a description for the model and the technical details smaller in a
//   table shape … layout, spacing, structure, information hierarchy"):
//   categories are underline TABS, a category's capabilities PILLS under
//   them; a capability's head (title · what · where okuro stands · count)
//   over an "Only" toolbar whose counts are one-click facet filters (?lora=
//   too); each model a CARD — name + badges, publisher · when found, its
//   DESCRIPTION in its card's own words (describe.py), a four-cell SPEC
//   TABLE (type · download with the base it still needs · speed here with
//   VRAM · licence with its tag), Try / ✕ top right; "Details" opens a
//   key/value table, the licence summary, the card notes and Not now. Two
//   card columns on a wide container. The disclaimer is said once under the
//   list and in every licence summary.
//   Design W12 (report d7f54219 §7, owner go 2026-11-01): the page is ONE
//   RANKED QUEUE — a line per candidate (name · marks · what it is for · why:
//   okuro's reason for the suggested one, else its own description ·
//   download · Try / ✕), each capability's suggested option first; a line
//   opens that model's card in place (description, spec table, details,
//   licence, Not now). What it makes and the capability moved from tabs and
//   a menu (the tabs scrolled sideways) into the header Filter (?cat= ?cap=);
//   no text under 12 px (the 10 px labels are text-xs).
//   THE DOCK (component.dock, okuro-action-bar M7, plan e4390f7c §2.6–2.7; owner
//   09111745 + A1A–A7A): the page's ONE instrument replaces the header bar's
//   Filter (DiscoveryFilter / BandFilter, gone from this page). AbilitiesSurface
//   (mounted by shell/mounts/deliver-produce.tsx) bounds the section to what is
//   visible, scrolls the page inside it and holds the Dock: go = the place (the
//   current category's icon → 8 categories with counts → a category's
//   capabilities as chips with counts) · find = search by name (?name=; "also in
//   N other capabilities" in the list head) · filter (7 groups strongest first →
//   Any + values counted without the group's own choice; single-select; the
//   chosen one again = Any; open until ✓) · reset right of the filter while
//   filters or the search are set — never the place or the order (A7A) · view =
//   order (folds into ⋯ Tools when narrow) · act = Add by link, the one primary,
//   rightmost (owner D1 A, 2026-11-27): a field in the line, ✓ / Enter adds, the
//   server's words in a toast; the body field is gone. ?show= (new / newer) is
//   gone from the filter: the capability's property, a "New" tag on its chip in
//   the place (DockValue.tag) and its head's words (F6A). A row selected = the bar
//   at it with Details · Not now · Not for me · Compare side by side (where okuro
//   already does it with a Module) · Try; a card set aside for later is an
//   element too (Details · Not for me · Try). Elements carry no buttons of their
//   own. Not now / Not for me leave at once with Undo; the server has no undo, so
//   the answer is sent when the toast ends (useDockToast onGone "ended") or when
//   the page goes. On the phone the page flows and the Dock keeps to the
//   surface's visible part by itself (component.dock); every other block of the
//   page dims while it is at a model (data-dock-element).
//   Try sheet B1 (owner go 2026-11-06): ADD BY LINK — one field (now the Dock's
//   primary, see THE DOCK) takes a Hugging Face link (or <org>/<repo>); the server
//   makes it a normal row (POST /api/models/discoveries/add) and the page
//   moves to the capability that lists it.
//   F0 (todo 150c4333, proposed rule.filters-never-move-the-place): a filter
//   NEVER moves the place. The category and the capability come from the
//   address alone (placeIn — filters are not even an input); when the filters
//   leave nothing there the page stays, says "None of the N options match",
//   names each filter that empties it with the count without it, and offers
//   to remove it (NoMatch). It used to fall back to the first capability with
//   results — another one, even another category — while the URL kept the old.
// index: Discovery | AbilitiesSurface | DiscoveryDock | useFilters | passes |
//   sortOptions | Facet | facetsOf | nameMatches | passing | narrowed | placeIn |
//   NoMatch | SEARCH_PAUSE_MS | RowFns | useDockRow | sendDecision | withoutGone |
//   categoriesOf | whereOf | CandidateQueue | QueueRow | SpecTable |
//   Description | ModelCard | DetailsTable | OptionFacts | ModelFold |
//   useDiscoveryDecision | SetAsideList | worstLicence | sizeText |
//   placeOf
// AGENT_HEADER_END -->
import {
  createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState,
  type ReactNode, type RefObject,
} from "react";
import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import {
  ArrowDownUp, Box, Clapperboard, Clock, Code, Columns2, Eye, EyeOff, Filter, FlaskConical, Gauge,
  HardDriveDownload, Image as ImageIcon, Info, Layers, Link as LinkIcon, Mic, Music, Puzzle, Scale, Search,
  ShieldOff, Sparkles, ThumbsDown, Type, type LucideIcon,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DOCK, Dock, useDockSelection, useDockToast, type DockGroup, type DockLevel, type DockSelection,
} from "@/components/ui/dock";
import { SectionLabel } from "@/components/ui/section-label";
import { LicenceSummary, licencesOf } from "@/components/models/licence-summary";
import { errorParts, toastError } from "@/lib/error-toast";
import { ApiError } from "@/lib/api";
import { startTask, type StartHeaders } from "@/lib/task-start";
import {
  modelsApi,
  type CapabilitiesResponse,
  type Capability,
  type CapabilityCategory,
  type CapabilityKind,
  type CapabilityModel,
  type CapabilityOption,
  type DiscoveryDecision,
  type LicenceState,
  type LicenceView,
  type TryQualityId,
} from "@/lib/models-api";
import type { AbilityId } from "@/lib/make-api";
import { TONE_DOT } from "@/lib/color-class";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import type { ColorClass } from "@/types/api";
import { BeingPrepared, REQUESTS_KEY, minutesText, needsLicence } from "./new-for-you";
import { TryQuestions } from "./try-questions";
import { useExtensionsUi } from "./extensions";

export const CAPABILITIES_KEY = ["produce", "capabilities"] as const;
export const CAPABILITIES_LATER_KEY = ["produce", "capabilities", "later"] as const;

/** Rows shown before "Show all N" — every option stays one click away. A row
 *  is ~70 px (a card was ~450), so a screen holds a dozen. */
const FIRST_OPTIONS = 25;

/** The category bar, in its order (capabilities.CATEGORIES). */
export const CATEGORY: Record<CapabilityCategory, string> = {
  text: "Text", code: "Code", vision: "Vision", picture: "Pictures", video: "Video",
  voice: "Voice", sound: "Music & sound", "3d": "3D",
};
const CATEGORY_ORDER = Object.keys(CATEGORY) as CapabilityCategory[];

/** An older server sends no category: what the capability makes decides. */
const KIND_CATEGORY: Record<CapabilityKind, CapabilityCategory> = {
  video: "video", picture: "picture", sound: "sound", text: "text", "3d": "3d", other: "text",
};
export const categoryOf = (c: Capability): CapabilityCategory =>
  c.category ?? KIND_CATEGORY[c.kind] ?? "text";
export const keyOf = (c: Capability): string => c.key ?? c.mode;

/** The variant words the abliterated filter matches: the safety training removed. */
const ABLITERATED = ["abliterated", "uncensored"];
export const isAbliterated = (m: CapabilityModel): boolean =>
  (m.variants ?? []).some((v) => ABLITERATED.includes(v));

const LIC_WORDS: Record<LicenceState, string> = {
  commercial: "Likely commercial", conditional: "Conditions", unknown: "Unknown",
  non_commercial: "Not commercial", not_here: "Not usable here",
};
const LIC_RANK: Record<LicenceState, number> = {
  commercial: 0, conditional: 1, unknown: 2, non_commercial: 3, not_here: 4,
};

const SPEED: Record<string, string> = {
  fast: "Runs at full speed here", usable: "Runs at usable speed here", slow: "Runs slowly here",
};

// --- filters and sort, in the URL ---------------------------------------------------

export type Filters = {
  lic: LicenceState | "any";
  max: "any" | "5" | "25" | "100";
  speed: boolean;
  base: "all" | "hide" | "only";
  abl: "all" | "hide" | "only";
  /** rows okuro hides elsewhere, where an extension lists them (m.hidden) */
  hid: "all" | "hide" | "only";
  /** the judge's "worth a look" (m.interesting): all that run here, or only those */
  pick: "all" | "only";
  /** LoRAs — add-ons that need a base model (m.artifact.kind) */
  lora: "all" | "hide" | "only";
  /** the name search (the Dock's search field): name or publisher contains it */
  name: string;
  sort: "suggested" | "newest" | "smallest" | "fastest";
};

const DEFAULTS: Filters = {
  lic: "any", max: "any", speed: false, base: "all", abl: "all", hid: "all", pick: "all",
  lora: "all", name: "", sort: "suggested",
};

function pick<T extends string>(v: string | null, allowed: readonly T[], d: T): T {
  return v && (allowed as readonly string[]).includes(v) ? (v as T) : d;
}

/** The filters as an address holds them. */
function filtersIn(params: URLSearchParams): Filters {
  return {
    lic: pick(params.get("lic"), ["any", "commercial", "conditional", "unknown",
                                  "non_commercial", "not_here"] as const, "any"),
    max: pick(params.get("max"), ["any", "5", "25", "100"] as const, "any"),
    speed: params.get("speed") === "1",
    base: pick(params.get("base"), ["all", "hide", "only"] as const, "all"),
    abl: pick(params.get("abl"), ["all", "hide", "only"] as const, "all"),
    hid: pick(params.get("hid"), ["all", "hide", "only"] as const, "all"),
    pick: pick(params.get("pick"), ["all", "only"] as const, "all"),
    lora: pick(params.get("lora"), ["all", "hide", "only"] as const, "all"),
    name: params.get("name") ?? "",
    sort: pick(params.get("sort"), ["suggested", "newest", "smallest", "fastest"] as const,
               "suggested"),
  };
}

/** The filters as the address bar holds them; the shell's ?view= is kept. A change is
 *  merged into the address as it is THEN (never this render's copy), so a late write —
 *  the search's, after its pause — cannot undo a filter set meanwhile. */
export function useFilters(): [Filters, (patch: Partial<Filters>) => void] {
  const [params, setParams] = useSearchParams();
  const f = filtersIn(params);
  const set = (patch: Partial<Filters>) =>
    setParams((prev) => {
      const next = new URLSearchParams(prev);
      for (const [k, v] of Object.entries({ ...filtersIn(prev), ...patch })) {
        const d = DEFAULTS[k as keyof Filters];
        const s = typeof v === "boolean" ? (v ? "1" : "") : String(v);
        if (v === d || s === "") next.delete(k);
        else next.set(k, s);
      }
      return next;
    }, { replace: true });
  return [f, set];
}

export function worstLicence(m: CapabilityModel): LicenceState {
  const states = licencesOf(m.licence).map((e) => e.state);
  return states.reduce((w, s) => (LIC_RANK[s] > LIC_RANK[w] ? s : w), states[0] ?? "unknown");
}

/** One variant's download, the number every size words and filters use. */
export function variantGb(m: CapabilityModel): number | null {
  if (m.budget.collection) return null;
  return m.budget.one_variant_gb ?? m.budget.download_gb ?? null;
}

const missingBase = (m: CapabilityModel) => !!m.needs_base && m.needs_base.present !== true;
export const isLora = (m: CapabilityModel): boolean => m.artifact?.kind === "lora";

export function passes(m: CapabilityModel, f: Filters): boolean {
  if (f.lic !== "any" && worstLicence(m) !== f.lic) return false;
  if (f.max !== "any") {
    const gb = variantGb(m);
    if (gb == null || gb > Number(f.max)) return false;
  }
  if (f.speed && (m.fit.speed !== "fast" || missingBase(m))) return false;
  if (f.base === "hide" && missingBase(m)) return false;
  if (f.base === "only" && !missingBase(m)) return false;
  if (f.abl === "hide" && isAbliterated(m)) return false;
  if (f.abl === "only" && !isAbliterated(m)) return false;
  if (f.hid === "hide" && m.hidden) return false;
  if (f.hid === "only" && !m.hidden) return false;
  if (f.pick === "only" && m.interesting === false) return false;
  if (f.lora === "hide" && isLora(m)) return false;
  if (f.lora === "only" && !isLora(m)) return false;
  return true;
}

// --- the facets: each filter group in words (the filter and the zero state read one table) ---

type FacetKey = "lic" | "max" | "abl" | "pick" | "lora" | "base" | "speed" | "hid";

/** One filter group: its values (the first is the one that filters nothing), how it
 *  reads and writes the address's filters, and a set value in words. */
export interface Facet {
  key: FacetKey;
  label: string;
  def: string;
  values: readonly (readonly [string, string])[];
  get(f: Filters): string;
  set(v: string): Partial<Filters>;
  word(v: string): string;
}

const THREE = [["all", "Show all"], ["hide", "Hide those"], ["only", "Only those"]] as const;
const direct = (key: Exclude<FacetKey, "speed">) => ({
  get: (f: Filters) => String(f[key]),
  set: (v: string) => ({ [key]: v }) as Partial<Filters>,
});

/** The filter groups, strongest first (plan 085f42d1: what splits the list most);
 *  an extension's hidden rows only while it names them. */
export function facetsOf(hiddenLabel: string | null): Facet[] {
  const out: Facet[] = [
    { key: "lic", label: "Licence — okuro's reading", def: "any", ...direct("lic"),
      values: [["any", "Any"], ...(["commercial", "conditional", "unknown", "non_commercial"] as const)
        .map((s) => [s, LIC_WORDS[s]] as const)],
      word: (v) => LIC_WORDS[v as LicenceState] ?? v },
    { key: "max", label: "Download", def: "any", ...direct("max"),
      values: [["any", "Any size"], ["5", "Up to 5 GB"], ["25", "Up to 25 GB"], ["100", "Up to 100 GB"]],
      word: (v) => `Up to ${v} GB` },
    { key: "abl", label: "Abliterated or uncensored", def: "all", ...direct("abl"), values: THREE,
      word: (v) => (v === "hide" ? "No abliterated" : "Only abliterated") },
    { key: "pick", label: "okuro's verdict", def: "all", ...direct("pick"),
      values: [["all", "All that run here"], ["only", "Worth a look only"]], word: () => "Worth a look only" },
    { key: "lora", label: "LoRAs — add-ons that need a base model", def: "all", ...direct("lora"), values: THREE,
      word: (v) => (v === "hide" ? "No LoRAs" : "Only LoRAs") },
    { key: "base", label: "Needs a base model that is not here", def: "all", ...direct("base"), values: THREE,
      word: (v) => (v === "hide" ? "No missing base model" : "Needs a missing base model") },
    { key: "speed", label: "Speed here", def: "any", values: [["any", "Any"], ["fast", "Full speed only"]],
      get: (f) => (f.speed ? "fast" : "any"), set: (v) => ({ speed: v === "fast" }), word: () => "Full speed here" },
  ];
  if (hiddenLabel) {
    out.push({ key: "hid", label: hiddenLabel, def: "all", ...direct("hid"), values: THREE,
               word: (v) => (v === "only" ? `Only ${hiddenLabel}` : `No ${hiddenLabel}`) });
  }
  return out;
}

/** The name search: the model's name or its publisher holds the words. */
export function nameMatches(m: CapabilityModel, q: string): boolean {
  const s = q.trim().toLowerCase();
  if (!s) return true;
  return [m.display_name, m.name, m.publisher].some((x) => (x ?? "").toLowerCase().includes(s));
}

/** A capability's options the filters and the name search let through. */
export function passing(data: CapabilitiesResponse, c: Capability, f: Filters): CapabilityOption[] {
  return c.options.filter((o) => {
    const m = data.models[o.catalog_id];
    return !!m && passes(m, f) && nameMatches(m, f.name);
  });
}

/** Filters or the name search narrow the list (the place and the order never count). */
export function narrowed(f: Filters): boolean {
  return (Object.keys(DEFAULTS) as (keyof Filters)[]).some((k) => k !== "sort" && f[k] !== DEFAULTS[k]);
}

export function sortOptions(opts: CapabilityOption[], models: Record<string, CapabilityModel>,
                            sort: Filters["sort"]): CapabilityOption[] {
  if (sort === "suggested") return opts;            // the server's order
  const m = (o: CapabilityOption) => models[o.catalog_id]!;
  const by: Record<string, (a: CapabilityOption, b: CapabilityOption) => number> = {
    newest: (a, b) => String(m(b).first_seen_at ?? "").localeCompare(String(m(a).first_seen_at ?? "")),
    smallest: (a, b) => (variantGb(m(a)) ?? Infinity) - (variantGb(m(b)) ?? Infinity),
    fastest: (a, b) =>
      ((m(a).fit.speed === "fast" ? 0 : 1) - (m(b).fit.speed === "fast" ? 0 : 1)) ||
      ((m(a).fit.est_vram_gb ?? Infinity) - (m(b).fit.est_vram_gb ?? Infinity)),
  };
  return [...opts].sort(by[sort]);
}

export function sizeText(m: CapabilityModel): string {
  if (m.budget.collection) return "A collection of models — the download depends on which one";
  const gb = variantGb(m);
  if (gb == null) return "Download size unknown";
  const size = gb < 1 ? `${Math.max(0.01, gb).toFixed(2)} GB` : gb < 10 ? `${gb.toFixed(1)} GB` : `${Math.round(gb)} GB`;
  const min = m.budget.one_variant_minutes ?? m.budget.est_download_minutes;
  return `About ${size}${min ? ` · ${minutesText(min)} to download` : ""}`;
}

// --- the page --------------------------------------------------------------------------

type Place = { cat: string | null; cap: string | null };

/** The category and the capability, in the URL. Not filters: Clear keeps them. */
function usePlace(): [Place, (patch: Partial<Place>) => void] {
  const [params, setParams] = useSearchParams();
  const set = (patch: Partial<Place>) =>
    setParams((prev) => {
      const next = new URLSearchParams(prev);
      for (const [k, v] of Object.entries(patch)) {
        if (v) next.set(k, v);
        else next.delete(k);
      }
      return next;
    }, { replace: true });
  return [{ cat: params.get("cat"), cap: params.get("cap") }, set];
}

export function Discovery({ onOpen }: { onOpen: (id: AbilityId) => void }) {
  const q = useQuery({ queryKey: CAPABILITIES_KEY, queryFn: () => modelsApi.capabilities() });
  const [raw] = useFilters();
  // the hidden-rows filter applies only while an extension names them: a
  // leftover ?hid= after its mode is off would hide every row with no control
  const hiddenLabel = useExtensionsUi().data?.hidden_label ?? null;
  const f = hiddenLabel ? raw : { ...raw, hid: "all" as const };
  const [place] = usePlace();

  if (q.isLoading) {
    return (
      <section className="space-y-3" aria-label="New for you" aria-busy="true">
        <SectionLabel>New for you</SectionLabel>
        <div className="h-32 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" />
      </section>
    );
  }
  // An install without the capabilities API (or an answer of another shape):
  // the Abilities view works as before, without this section.
  if (q.isError || !Array.isArray(q.data?.capabilities)) return null;
  return <DiscoveryBody data={q.data!} f={f} place={place} onOpen={onOpen} />;
}

type Shown = { c: Capability; opts: CapabilityOption[] };
type CategoryRow = { id: CapabilityCategory; items: Shown[]; count: number; fresh: boolean };

/** A category's capabilities: its own one leads (Text opens on writing, not on
 *  search by meaning); the rest keep the server's order. */
function capsIn(caps: readonly Capability[], k: CapabilityCategory): Capability[] {
  return caps.filter((c) => categoryOf(c) === k)
    .sort((a, b) => Number(keyOf(b) === k) - Number(keyOf(a) === k));
}

/** Every category the server sent, each with EVERY capability (none dropped for
 *  having no match) and the options the filters let through. */
function categoriesOf(data: CapabilitiesResponse | undefined, f: Filters): CategoryRow[] {
  if (!data || !Array.isArray(data.capabilities)) return [];
  return CATEGORY_ORDER
    .filter((k) => data.capabilities.some((c) => categoryOf(c) === k))
    .map((k) => {
      const items = capsIn(data.capabilities, k).map((c) => ({ c, opts: passing(data, c, f) }));
      return { id: k, items, count: items.reduce((n, x) => n + x.opts.length, 0),
               fresh: items.some((x) => x.c.status === "new") };
    });
}

/** WHERE THE PAGE IS — the address's alone (F0, rule.filters-never-move-the-place):
 *  the category it names (else the category of the capability it names, else
 *  the first), and the capability it names in that category (else the
 *  category's lead one). Every capability the server sent counts: a filter or
 *  a search narrows the list, never the place — they are not even an input. */
export function placeIn(data: CapabilitiesResponse, place: Place):
  { cat: CapabilityCategory | null; cap: Capability | null } {
  const caps = data.capabilities;
  const has = (k: string) => caps.some((c) => categoryOf(c) === k);
  const named = place.cap ? caps.find((c) => keyOf(c) === place.cap) : undefined;
  const cat = (place.cat && has(place.cat) ? (place.cat as CapabilityCategory) : undefined)
    ?? (named ? categoryOf(named) : undefined)
    ?? CATEGORY_ORDER.find(has) ?? null;
  if (!cat) return { cat: null, cap: null };
  return { cat, cap: named && categoryOf(named) === cat ? named : capsIn(caps, cat)[0] ?? null };
}

/** The place's rows: its category and its capability with the options that pass. */
function whereOf(cats: CategoryRow[], at: ReturnType<typeof placeIn>): { cat: CategoryRow | null; cap: Shown | null } {
  const cat = cats.find((k) => k.id === at.cat) ?? null;
  return { cat, cap: cat?.items.find((x) => x.c === at.cap) ?? null };
}

/** The capability (and its category) that lists a model — the first one, in
 *  the server's order; a model listed as another's same model counts too. */
export function placeOf(data: CapabilitiesResponse, catalogId: string): Place | null {
  const id = catalogId.toLowerCase();
  const c = data.capabilities.find((x) => x.options.some((o) =>
    o.catalog_id.toLowerCase() === id || (o.same_model ?? []).some((s) => s.toLowerCase() === id)));
  return c ? { cat: categoryOf(c), cap: keyOf(c) } : null;
}

function DiscoveryBody({ data: sent, f, place, onOpen }: {
  data: CapabilitiesResponse; f: Filters; place: Place; onOpen: (id: AbilityId) => void;
}) {
  // on the Abilities surface: the Dock shows while this list does, and a model set
  // aside here is off the list while its Undo waits
  const s = useContext(SurfaceContext);
  const live = s?.live;
  useEffect(() => {
    live?.(true);
    return () => live?.(false);
  }, [live]);
  const gone = s?.gone;
  const data = useMemo(() => (gone?.size ? withoutGone(sent, gone) : sent), [sent, gone]);
  const cats = useMemo(() => categoriesOf(data, f), [data, f]);
  const { cat, cap } = whereOf(cats, placeIn(data, place));
  // CO-PRESENCE: where okuro points for "add a model" (okuro's manual,
  // web/ui_manual.json — ui:produce.new-for-you).
  const { ref: coNewRef } = useCopresenceTarget("ui:produce.new-for-you", "New for you");
  return (
    <section className="@container space-y-6" aria-label="New for you">
      <div ref={coNewRef} data-dock-element="" className="flex flex-wrap items-end justify-between gap-x-6 gap-y-1">
        <div className="space-y-1">
          <SectionLabel>New for you</SectionLabel>
          <p className="text-sm text-fg-muted">
            What okuro could add, and the models that could do it. okuro looks every day.
          </p>
        </div>
        {data.total > 0 && (
          <p className="text-xs text-fg-muted">
            {data.total} models run here · {data.capabilities.length} capabilities
          </p>
        )}
      </div>
      {data.capabilities.length === 0 ? (
        <p className="text-sm text-fg-muted">
          Nothing new for you right now. okuro looks every day and shows here what would run on
          this machine and add something you do not have yet.
        </p>
      ) : !cat || !cap ? null : (
        <CandidateQueue key={keyOf(cap.c)} cap={cap} data={data} f={f} onOpen={onOpen} />
      )}
      {data.set_aside > 0 && <SetAsideList count={data.set_aside} />}
      <BeingPrepared />
    </section>
  );
}

const SORT_WORDS: Record<Filters["sort"], string> = {
  suggested: "Suggested first", newest: "Newest first", smallest: "Smallest first",
  fastest: "Fastest first",
};
const SORTS = Object.keys(SORT_WORDS) as Filters["sort"][];

// --- THE DOCK (component.dock; plan e4390f7c §2.6 / §2.7 / §4 M7): Abilities' one instrument ------

/** The current category's icon is the place's (plan §2.6). */
const CAT_ICON: Record<CapabilityCategory, LucideIcon> = {
  text: Type, code: Code, vision: Eye, picture: ImageIcon, video: Clapperboard, voice: Mic,
  sound: Music, "3d": Box,
};
/** Each filter group's icon (plan §2.6, strongest first; an extension's hidden rows last). */
const FACET_ICON: Record<FacetKey, LucideIcon> = {
  lic: Scale, max: HardDriveDownload, abl: ShieldOff, pick: Sparkles, lora: Puzzle, base: Layers,
  speed: Gauge, hid: EyeOff,
};

/** The pause after the last key before the search reaches the address (and the list). */
export const SEARCH_PAUSE_MS = 150;

/** What a model element tells the Dock while it is selected: a row of the list (QueueRow)
 *  or a card set aside for later (ModelCard). */
interface RowFns {
  catalogId: string;
  name: string;
  /** one variant's download in words, for okuro's guide (data-okuro-detail) */
  size?: string;
  open: boolean;
  decided: DiscoveryDecision | undefined;
  /** Not now is offered (a row of the list; a card set aside already is) */
  later: boolean;
  toggle(): void;
  tryIt(): void;
  /** Compare side by side: okuro already does this capability with a Module (T3) */
  compare?: () => void;
}

/** One model element of the surface: what the Dock holds while it is selected. */
function useDockRow(key: string | null, fns: RowFns) {
  const rows = useContext(SurfaceContext)?.rows;
  useLayoutEffect(() => {
    const reg = rows?.current;
    if (!reg || !key) return undefined;
    reg.set(key, fns);
    return () => { reg.delete(key); };
  });
}

/** The Abilities surface the Dock lives on: the rows, the selection, the answers not sent yet. */
interface Surface {
  rows: RefObject<Map<string, RowFns>>;
  /** models set aside on this page whose answer waits out its Undo */
  gone: ReadonlyMap<string, DiscoveryDecision>;
  setAside(catalogId: string, decision: "later" | "dismiss"): void;
  /** its toast ended: the answer goes */
  send(catalogId: string): void;
  /** false: too late, the answer was sent */
  undo(catalogId: string): boolean;
  live(on: boolean): void;
  sel: ReturnType<typeof useDockSelection>;
}
const SurfaceContext = createContext<Surface | null>(null);

/** The answer sent: off every capability at once, the server's copy after. */
async function sendDecision(qc: QueryClient, id: string, decision: "later" | "dismiss") {
  await qc.cancelQueries({ queryKey: CAPABILITIES_KEY });
  const before = qc.getQueryData<CapabilitiesResponse>(CAPABILITIES_KEY);
  qc.setQueryData<CapabilitiesResponse | undefined>(CAPABILITIES_KEY, (d) => applyDecision(d, id, decision));
  try {
    await modelsApi.decideDiscovery(id, decision, false);
  } catch (e) {
    qc.setQueryData(CAPABILITIES_KEY, before);
    toastError("Nothing changed", e);
  } finally {
    void qc.invalidateQueries({ queryKey: CAPABILITIES_KEY });
  }
}

/** The capabilities as this page shows them: the models set aside here are off already. */
function withoutGone(d: CapabilitiesResponse, gone: ReadonlyMap<string, DiscoveryDecision>): CapabilitiesResponse {
  let out = d;
  for (const [id, decision] of gone) out = applyDecision(out, id, decision) ?? out;
  return out;
}

/** The box that scrolls `el` on a page that flows: its nearest ancestor that scrolls. */
function scrollParent(el: HTMLElement): HTMLElement | null {
  for (let p = el.parentElement; p; p = p.parentElement) {
    const y = getComputedStyle(p).overflowY;
    if ((y === "auto" || y === "scroll") && p.scrollHeight > p.clientHeight + 1) return p;
  }
  return (document.scrollingElement as HTMLElement | null) ?? null;
}

/** THE ABILITIES SURFACE: the page and its Dock. On the desktop plane the leaf is bounded
 *  (deliver-produce): this box is the visible height and the page scrolls inside it. On the
 *  phone the page FLOWS (the frame keeps one scroller, phone.css "ONE SCROLLER"): this box is
 *  as tall as the page and the Dock keeps to its visible part by itself (component.dock).
 *  The selection follows whichever box scrolls the rows. Not now / Not for me wait out their
 *  Undo here (the server has no undo): the element leaves at once, the answer goes when its
 *  toast ends (useDockToast onGone "ended"), or when the page goes. */
export function AbilitiesSurface({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const surfaceRef = useRef<HTMLDivElement | null>(null);
  const scrollerRef = useRef<HTMLDivElement | null>(null);
  // what scrolls the rows: this surface's own scroller, or the phone frame's
  const scrolls = useRef<HTMLElement | null>(null);
  // before any passive effect (the selection reads `scrolls` in one)
  useLayoutEffect(() => {
    const el = surfaceRef.current;
    if (!el) return;
    scrolls.current = el.closest(".ph") ? scrollParent(el) : scrollerRef.current;
  }, []);
  const rows = useRef(new Map<string, RowFns>());
  const [isLive, live] = useState(false);
  const [gone, setGone] = useState<ReadonlyMap<string, DiscoveryDecision>>(new Map());
  const pending = useRef(new Map<string, "later" | "dismiss">());
  const drop = useCallback((id: string) => setGone((g) => {
    if (!g.has(id)) return g;
    const next = new Map(g);
    next.delete(id);
    return next;
  }), []);
  const send = useCallback((id: string) => {
    const decision = pending.current.get(id);
    if (!decision) return;
    pending.current.delete(id);
    void sendDecision(qc, id, decision).finally(() => {
      drop(id);
      void qc.invalidateQueries({ queryKey: CAPABILITIES_LATER_KEY });
    });
  }, [qc, drop]);
  const setAside = useCallback((id: string, decision: "later" | "dismiss") => {
    if (pending.current.has(id)) return;
    pending.current.set(id, decision);
    setGone((g) => new Map(g).set(id, decision));
  }, []);
  const undo = useCallback((id: string) => {
    if (!pending.current.delete(id)) return false;
    drop(id);
    return true;
  }, [drop]);
  // the page goes: every answer still waiting is sent
  useEffect(() => {
    const waiting = pending.current;
    return () => {
      for (const [id, decision] of waiting) void sendDecision(qc, id, decision);
      waiting.clear();
    };
  }, [qc]);
  const sel = useDockSelection(surfaceRef, scrolls, {
    // a row's key holds ":" "/" "|": matched by value, never spliced into a selector
    find: (k) => [...(surfaceRef.current?.querySelectorAll<HTMLElement>("[data-dock-key]") ?? [])]
      .find((el) => el.dataset.dockKey === k) ?? null,
  });
  const value = useMemo<Surface>(() => ({ rows, gone, setAside, send, undo, live, sel }),
    [gone, setAside, send, undo, sel]);
  return (
    <SurfaceContext.Provider value={value}>
      <div ref={surfaceRef} className="relative h-full min-h-0 overflow-clip" data-abilities-surface="">
        {/* the end of the page stops above the Dock and the shell's corner actions */}
        <div ref={scrollerRef} className="h-full overflow-y-auto"
          style={{ paddingBottom: `calc(var(--sh-canvas-foot, 0px) + ${DOCK.BAR + DOCK.EDGE}px)` }}>
          {children}
        </div>
        {isLive && <DiscoveryDock containerRef={surfaceRef} />}
      </div>
    </SurfaceContext.Provider>
  );
}

/** ABILITIES' DOCK: go = the place (the current category's icon → 8 categories with a count
 *  under each → a category's capabilities as chips with counts, "New" on those okuro does
 *  not do yet); find = search by name · filter (7 groups, strongest first → Any + the
 *  values, each counted without the group's own choice; single-select, the chosen one again
 *  = Any; open until ✓) · reset right of the filter (and in the open filter and search)
 *  while filters or the search are set (never the place or the order, A7A); view (folds) =
 *  order; act = Add by link, the primary (a field in the line, ✓ / Enter adds). A model
 *  selected: Details · Not now · Not for me · Compare side by side (where it applies) · Try. */
function DiscoveryDock({ containerRef }: { containerRef: RefObject<HTMLDivElement | null> }) {
  const s = useContext(SurfaceContext)!;
  const qc = useQueryClient();
  const q = useQuery({ queryKey: CAPABILITIES_KEY, queryFn: () => modelsApi.capabilities() });
  const [raw, setF] = useFilters();
  const hiddenLabel = useExtensionsUi().data?.hidden_label ?? null;
  const f: Filters = hiddenLabel ? raw : { ...raw, hid: "all" };
  const [place, setPlace] = usePlace();
  const dockToast = useDockToast();
  // THE SEARCH FIELD keeps every key: its words are the field's own and the address
  // follows after a pause (SEARCH_PAUSE_MS). A field read back from the address lost
  // keys — each one re-filters ~2400 options before the next lands (measured live:
  // "qwen" typed at 30 ms a key left ?name=n). A change from elsewhere (reset, a
  // zero state's Remove) comes back into the field.
  const [words, setWords] = useState(f.name);
  const typing = useRef(0);
  useEffect(() => {
    if (!typing.current) setWords(f.name);
  }, [f.name]);
  useEffect(() => () => window.clearTimeout(typing.current), []);
  const type = (v: string) => {
    setWords(v);
    window.clearTimeout(typing.current);
    typing.current = window.setTimeout(() => { typing.current = 0; setF({ name: v }); }, SEARCH_PAUSE_MS);
  };
  // ADD BY LINK (owner D1 A): the Dock's primary — a model the daily scan never brought.
  // The server owns every word (its answer's message, or its refusal's); the page moves to
  // the capability that lists the model. It has no undo: Not for me on its line takes it off.
  const [link, setLink] = useState("");
  const add = useMutation({
    mutationFn: (l: string) => modelsApi.addByLink(l),
    onSuccess: async (r) => {
      setLink("");
      await qc.invalidateQueries({ queryKey: CAPABILITIES_KEY });
      const now = qc.getQueryData<CapabilitiesResponse>(CAPABILITIES_KEY);
      const there = r.shown && now ? placeOf(now, r.catalog_id) : null;
      if (there) setPlace(there);
      dockToast(r.message);
    },
    onError: (e) => {
      const d = e instanceof ApiError ? (e.details as { detail?: { url?: string | null } } | undefined) : undefined;
      const url = d?.detail?.url;
      dockToast(errorParts(e).message, url
        ? { action: { label: "Open it on Hugging Face", onClick: () => { window.open(url, "_blank", "noreferrer"); } } }
        : {});
    },
  });
  // CO-PRESENCE: the bar, each tool, and — while a model is selected — its functions and its Try
  const { ref: coDock } = useCopresenceTarget("ui:produce.dock", "Abilities tools");
  const { ref: coPlace } = useCopresenceTarget("ui:produce.place", "Place");
  const { ref: coSearch } = useCopresenceTarget("ui:produce.search", "Search by name");
  const { ref: coFilter } = useCopresenceTarget("ui:produce.filter", "Filter");
  const { ref: coReset } = useCopresenceTarget("ui:produce.filter-reset", "Reset");
  const { ref: coOrder } = useCopresenceTarget("ui:produce.order", "Order");
  const { ref: coLink } = useCopresenceTarget("ui:produce.add-by-link", "Add a model by its link");
  const { ref: coActions } = useCopresenceTarget("ui:produce.model-actions", "A model's functions");
  const { ref: coTry } = useCopresenceTarget("ui:produce.try", "Try");
  const picked = s.sel.selected;
  const row = picked ? s.rows.current.get(picked.key) : undefined;
  const at = !!(picked && row);
  const dockRoot = useCallback((el: HTMLElement | null) => {
    const offs = [coDock(el), at ? coActions(el) : undefined, at ? coTry(el) : undefined];
    return () => { for (const off of offs) if (typeof off === "function") off(); };
  }, [coDock, coActions, coTry, at]);
  const data = useMemo(() => (q.data && Array.isArray(q.data.capabilities) ? withoutGone(q.data, s.gone) : null),
    [q.data, s.gone]);
  if (!data) return null;

  const caps = data.capabilities;
  const where = placeIn(data, place);
  const c = where.cap;
  const facets = facetsOf(hiddenLabel);
  const on = facets.filter((x) => x.get(f) !== x.def);
  const n = (cap: Capability, ff: Filters) => passing(data, cap, ff).length;
  const cats = CATEGORY_ORDER.filter((k) => caps.some((x) => categoryOf(x) === k));

  // ---- go: the place (A6A) — categories with counts, then a category's capabilities
  const placeOpen = (level: string | null): DockLevel => {
    if (level?.startsWith("cat:")) {
      const k = level.slice(4) as CapabilityCategory;
      return { kind: "values", closeOnAnswer: true,
        values: capsIn(caps, k).map((x) => ({ id: keyOf(x), label: x.name, count: n(x, f), selected: x === c,
                                              tag: x.status === "new" ? "New" : undefined })),
        onPick: (key) => setPlace({ cat: k, cap: key }) };
    }
    return { kind: "items", items: cats.map((k) => ({
      id: `cat:${k}`, icon: CAT_ICON[k], label: CATEGORY[k], active: k === where.cat, open: placeOpen,
      count: capsIn(caps, k).reduce((sum, x) => sum + n(x, f), 0) })) };
  };
  // ---- find: the filter — 7 groups, then one group's values with counts
  const filterOpen = (level: string | null): DockLevel => {
    const g = level ? facets.find((x) => `g:${x.key}` === level) : undefined;
    if (g) {
      const cur = g.get(f);
      return { kind: "values",
        // a value's count: this capability under every OTHER filter and the search, with this value
        values: g.values.map(([v, label]) => ({ id: v, label, selected: cur === v,
                                                count: c ? n(c, { ...f, ...g.set(v) }) : null })),
        onPick: (v) => setF(g.set(cur === v && v !== g.def ? g.def : v)) };
    }
    return { kind: "items", items: facets.map((x) => {
      const set = x.get(f) !== x.def;
      return { id: `g:${x.key}`, icon: FACET_ICON[x.key], active: set, open: filterOpen,
               label: set ? `${x.label} — ${x.word(x.get(f))}` : x.label };
    }) };
  };
  const groups: DockGroup[] = [
    { id: "go", items: [
      { id: "place", icon: where.cat ? CAT_ICON[where.cat] : Type, memberRef: coPlace, open: placeOpen,
        label: `Place — ${where.cat ? CATEGORY[where.cat] : "nothing yet"}${c ? ` › ${c.name}` : ""}` },
    ] },
    { id: "find", items: [
      { id: "search", icon: Search, memberRef: coSearch, active: !!f.name,
        label: f.name ? `Search — “${f.name}”` : "Search by name",
        open: () => ({ kind: "search", value: words, placeholder: "Name, e.g. qwen",
                       label: "Search by name in this capability", onChange: type }) },
      { id: "filter", icon: Filter, memberRef: coFilter, active: on.length > 0, badge: on.length || null, open: filterOpen,
        label: on.length ? `Filter — ${on.length} on: ${on.map((x) => x.word(x.get(f))).join(" · ")}` : "Filter — none on" },
    ] },
    { id: "act", items: [
      { id: "addlink", icon: LinkIcon, primary: true, memberRef: coLink, busy: add.isPending,
        label: add.isPending ? "Adding the model…" : "Add a model by its link — a Hugging Face link or org/repo",
        open: () => ({ kind: "search", value: link, placeholder: "https://huggingface.co/org/model",
                       label: "A model's Hugging Face link (or org/repo)", onChange: setLink,
                       onSubmit: (v) => { const l = v.trim(); if (l) add.mutate(l); } }) },
    ] },
    { id: "view", fold: true, items: [
      { id: "order", icon: ArrowDownUp, memberRef: coOrder, label: `Order — ${SORT_WORDS[f.sort]}`,
        open: () => ({ kind: "values", closeOnAnswer: true,
          values: SORTS.map((x) => ({ id: x, label: SORT_WORDS[x], selected: x === f.sort })),
          onPick: (x) => setF({ sort: x as Filters["sort"] }) }) },
    ] },
  ];
  // ---- reset (A7A): filters and the search — never the place, never the order
  const reset = {
    active: on.length > 0 || !!f.name,
    label: "Reset — filters and search (the place and the order stay)",
    memberRef: coReset,
    onReset: () => {
      // words still on their way to the address go too
      window.clearTimeout(typing.current);
      typing.current = 0;
      setWords("");
      setF({ ...Object.assign({}, ...facets.map((x) => x.set(x.def))), hid: "all", name: "" });
      dockToast("Reset — filters and search cleared");
    },
  };

  // ---- element mode: a model selected = its functions, Try last (plan §2.7)
  let selection: DockSelection | null = null;
  if (picked && row) {
    const member = "ui:produce.model-actions";
    const away = (decision: "later" | "dismiss", words: string, late: string) => () => {
      s.sel.clear(words);
      s.setAside(row.catalogId, decision);
      dockToast(`${row.name} — ${words.toLowerCase()}`, {
        action: { label: "Undo", onClick: () => { if (!s.undo(row.catalogId)) dockToast(late); } },
        // the toast is the Undo's window: when it ends the answer goes
        onGone: (how) => { if (how === "ended") s.send(row.catalogId); },
      });
    };
    const compare = row.compare;
    selection = { key: picked.key, element: picked.element, onClear: (how) => s.sel.clear(how), items: [
      { id: "el:details", icon: Info, member, label: row.open ? "Hide details" : "Details — description, spec, licence",
        onSelect: () => { s.sel.clear("Details"); row.toggle(); } },
      ...(row.later ? [{ id: "el:later", icon: Clock, member, label: "Not now",
        onSelect: away("later", "Not now", "Too late to undo — it is under Set aside for later") }] : []),
      { id: "el:dismiss", icon: ThumbsDown, member, label: "Not for me",
        onSelect: away("dismiss", "Not for me", "Too late to undo — it is off the list") },
      ...(compare ? [{ id: "el:compare", icon: Columns2, member, label: "Compare side by side — with what okuro uses now",
        onSelect: () => { s.sel.clear("Compare"); compare(); } }] : []),
      { id: "el:try", icon: FlaskConical, primary: true, member: "ui:produce.try", detail: row.size,
        disabled: row.decided === "try",
        label: row.decided === "try" ? `${row.name} is queued — okuro prepares it` : `Try ${row.name}`,
        onSelect: () => { s.sel.clear("Try"); row.tryIt(); } },
    ] };
  }
  return <Dock id="abilities" label="Abilities tools" containerRef={containerRef} groups={groups} reset={reset}
    selection={selection} rootRef={dockRoot} />;
}

// --- level 2: one capability's models ---------------------------------------------------

const DAY_MS = 86_400_000;
const seenAt = (m: CapabilityModel) =>
  m.first_seen_at ? Date.parse(m.first_seen_at.replace(" ", "T") + "Z") : NaN;
const isFresh = (m: CapabilityModel) => Date.now() - seenAt(m) < 7 * DAY_MS;

function seenText(m: CapabilityModel): string | null {
  const t = seenAt(m);
  if (Number.isNaN(t)) return null;
  const days = Math.floor((Date.now() - t) / DAY_MS);
  return days < 1 ? "found today" : days === 1 ? "found yesterday"
    : days < 30 ? `found ${days} days ago` : `found ${m.first_seen_at!.slice(0, 10)}`;
}

function shortGb(gb: number): string {
  return gb < 1 ? `${Math.max(0.01, gb).toFixed(2)} GB` : gb < 10 ? `${gb.toFixed(1)} GB`
    : `${Math.round(gb)} GB`;
}

/** The size scale every bar shares: 50 MB … 150 GB, logarithmic. */
function sizePct(gb: number): number {
  const lo = Math.log10(0.05), hi = Math.log10(150);
  return Math.min(100, Math.max(3, ((Math.log10(Math.max(gb, 0.05)) - lo) / (hi - lo)) * 100));
}

const SPEED_WORD: Record<string, [string, ColorClass]> = {
  fast: ["Full speed", "success"], usable: ["Usable", "warning"], slow: ["Slow", "error"],
};

const LIC_TONE: Record<LicenceState, ColorClass> = {
  commercial: "success", conditional: "warning", unknown: "neutral",
  non_commercial: "error", not_here: "error",
};
const LIC_SHORT: Record<LicenceState, string> = {
  commercial: "Commercial", conditional: "Conditions", unknown: "Unknown",
  non_commercial: "Not commercial", not_here: "Not usable here",
};

function Dot({ tone, children }: { tone: ColorClass; children: ReactNode }) {
  return (
    <span className="inline-flex min-w-0 items-center gap-1.5">
      <span aria-hidden="true" className={`size-1.5 shrink-0 rounded-full ${TONE_DOT[tone]}`} />
      <span className="truncate">{children}</span>
    </span>
  );
}

const shortName = (n: string | null | undefined) => (n ? n.split("/").pop()! : null);

/** The four facts a choice turns on, as one small table: what it is, what it
 *  downloads (with the base it still needs), how fast it runs here, licence. */
function SpecTable({ m }: { m: CapabilityModel }) {
  const a = m.artifact;
  const gb = variantGb(m);
  const base = missingBase(m) ? m.needs_base?.download_gb ?? null : null;
  const lic = worstLicence(m);
  const tag = (m.licence.licences ?? []).find((e) => e.role === "model")?.license_id ?? null;
  const [speed, tone] = m.format === "mlx" ? ["Apple only", "error" as ColorClass]
    : missingBase(m) ? ["Needs base", "warning" as ColorClass]
    : (m.fit.speed && SPEED_WORD[m.fit.speed]) || ["Unknown", "neutral" as ColorClass];
  const cells: { label: string; value: ReactNode; sub: ReactNode }[] = [
    { label: "Type", value: a?.label ?? "—",
      sub: a?.of ? `${a.kind === "checkpoint" ? "on" : a.kind === "lora" ? "for" : "of"} ${shortName(a.of)}${a.others ? ` +${a.others}` : ""}`
        : a?.kind === "original" ? "original release" : "not stated" },
    { label: "Download",
      value: m.budget.collection ? "Collection" : gb == null ? "Unknown" : shortGb(gb),
      sub: base ? <span className="text-warning">+ base {shortGb(base)}</span>
        : gb != null ? (
          <span aria-hidden="true" className="mt-1 flex h-1 w-full max-w-[96px] overflow-hidden rounded-full bg-border">
            <span className="h-full rounded-full bg-fg-muted" style={{ width: `${sizePct(gb)}%` }} />
          </span>) : "one variant" },
    m.speed_here ? {
      // how long ONE result takes here (speed_here): an estimate, said as such
      label: "Speed here",
      value: <span title={m.speed_here.from}><Dot tone={tone}>{m.speed_here.text}{m.speed_here.per ? ` / ${m.speed_here.per}` : ""}</Dot></span>,
      sub: <span title={m.speed_here.from}>{m.speed_here.basis === "family" ? "from a run measured here" : "from its card, scaled to this card"}</span>,
    } : { label: "Speed here", value: <Dot tone={tone}>{speed}</Dot>,
      sub: m.fit.est_vram_gb ? `≈ ${Math.round(m.fit.est_vram_gb)} GB VRAM${m.fit.gpu ? ` · ${m.fit.gpu}` : ""}` : "not measured" },
    { label: "Licence", value: <Dot tone={LIC_TONE[lic]}>{LIC_SHORT[lic]}</Dot>,
      sub: tag ?? "no licence tag" },
  ];
  return (
    <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-md border border-border-subtle bg-border-subtle @min-[600px]:grid-cols-4">
      {cells.map((c) => (
        <div key={c.label} className="min-w-0 bg-surface px-3 py-2">
          <dt className="case-label text-xs tracking-wider text-fg-subtle">{c.label}</dt>
          <dd className="mt-0.5 truncate text-sm text-fg">{c.value}</dd>
          <dd className="truncate text-xs text-fg-subtle">{c.sub}</dd>
        </div>
      ))}
    </dl>
  );
}

/** What the model is, in its source's own words — or, said as such, that the
 *  source gives none (then okuro's one line of what it is). */
function Description({ m, clamp = true }: { m: CapabilityModel; clamp?: boolean }) {
  const d = m.description;
  if (d?.text) {
    return (
      <p className={`text-sm leading-relaxed text-fg-muted ${clamp ? "line-clamp-3" : ""}`}>{d.text}</p>
    );
  }
  const a = m.artifact;
  return (
    <p className="text-sm leading-relaxed text-fg-subtle">
      {a ? `${a.label} — ${a.text}. ` : ""}
      <span className="italic">
        {d ? "Its source gives no description." : "Description not read yet."}
      </span>
    </p>
  );
}

function Badge({ tone, children }: { tone: "solid" | "line" | "red" | "accent"; children: ReactNode }) {
  const cls = {
    solid: "bg-fg text-fg-inverse border-fg",
    line: "border-border text-fg-muted",
    red: "border-destructive text-destructive",
    accent: "border-accent/60 text-accent",
  }[tone];
  return (
    <span className={`case-label inline-flex items-center rounded-sm border px-1.5 py-px text-xs font-bold tracking-wider ${cls}`}>
      {children}
    </span>
  );
}

/** A model's card: opened in place from a line of the list (`inRow` — that line is the Dock's
 *  element), or a card set aside for later — then ITS head is the element: selected, the Dock
 *  flies to it with Details · Not for me · Try; the card carries no buttons of its own. */
function ModelCard({ cap, opt, m, suggested, inRow = false }: {
  cap: Capability | null; opt: CapabilityOption | null; m: CapabilityModel; suggested: boolean;
  /** opened from a queue line: that line is the element and holds its functions */
  inRow?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const flow = useDiscoveryDecision(m, cap?.status === "new" ? cap.mode : undefined);
  const titleId = `${inRow ? "card" : "opt"}-${cap ? keyOf(cap) : "aside"}-${m.catalog_id}`;
  const moreId = `${titleId}-more`;
  const hiddenLabel = useExtensionsUi().data?.hidden_label ?? null;
  const decided = m.last_decision?.decision;
  const seen = seenText(m);
  const name = m.display_name ?? m.name;
  // a card set aside for later is a Dock element of its own
  const key = inRow ? null : `aside|${m.catalog_id}`;
  const setLicence = flow.setLicence;
  useDockRow(key, { catalogId: m.catalog_id, name, size: sizeText(m) || undefined, open, decided, later: false,
                    toggle: () => setOpen((v) => !v), tryIt: () => setLicence(m.licence) });
  const element = key ? {
    "data-dock-key": key, "data-dock-element": "", "data-okuro-member": "ui:produce.set-aside",
    "data-okuro-value": name, role: "button", tabIndex: 0,
    "aria-label": `${name} — select it for Details, Not for me and Try`,
  } : {};
  return (
    <li aria-labelledby={titleId}
      className={`@container flex min-w-0 flex-col gap-3 rounded-lg border bg-surface p-4 transition-fast ${
        suggested ? "border-fg/70" : "border-border-subtle hover:border-border"}`}>
      <div {...element} className={`flex items-start justify-between gap-3${key ? " cursor-pointer" : ""}`}>
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <h4 id={titleId} className="min-w-0 break-words text-base font-semibold leading-snug text-fg">
              {m.display_name ?? m.name}
            </h4>
            {suggested && <Badge tone="solid">Suggested</Badge>}
            {m.interesting && <Badge tone="line">Worth a look</Badge>}
            {m.hidden && hiddenLabel && <Badge tone="red">{hiddenLabel}</Badge>}
            {(m.variants ?? []).filter((v) => ABLITERATED.includes(v)).map((v) => (
              <Badge key={v} tone="line">{v === "abliterated" ? "Abliterated" : "Uncensored"}</Badge>
            ))}
            {m.facts?.uncensored && !(m.variants ?? []).some((v) => ABLITERATED.includes(v)) && (
              <Badge tone="line">Uncensored</Badge>
            )}
            {m.facts?.sound && <Badge tone="line">Sound</Badge>}
            {isFresh(m) && <Badge tone="accent">New</Badge>}
          </div>
          <p className="flex flex-wrap gap-x-2 text-xs text-fg-subtle">
            {m.publisher && <span>by {m.publisher}</span>}
            {seen && <span>{m.publisher ? "· " : ""}{seen}</span>}
          </p>
        </div>
        {!inRow && decided === "try" && <span role="status" className="shrink-0 text-xs text-fg">Queued</span>}
      </div>
      <Description m={m} />
      {(m.facts?.strong.length ?? 0) > 0 && (
        <p className="text-sm text-fg">
          <span className="case-label mr-2 text-xs tracking-wider text-fg-subtle">Strong at</span>
          {m.facts!.strong.slice(0, 2).join(" · ")}
        </p>
      )}
      <SpecTable m={m} />
      {suggested && cap && (
        <ul className="space-y-0.5 border-l-2 border-fg/40 pl-3 text-xs text-fg-muted"
          aria-label="Why okuro suggests it">
          {cap.suggested.why.map((w) => <li key={w}>{w}</li>)}
        </ul>
      )}
      {decided === "try" && !inRow && <p className="text-xs text-fg-muted">Queued — okuro will prepare it</p>}
      {flow.licence && decided !== "try" && (
        <TryQuestions catalogId={m.catalog_id} lic={flow.licence} pending={flow.decide.isPending}
          focusRef={flow.confirmRef}
          onStart={({ allowGb, quality }) =>
            flow.decide.mutate({ decision: "try", accept: true, allowGb, quality })}
          onCancel={() => flow.setLicence(null)} />
      )}
      <div className="mt-auto flex items-center justify-between gap-3 border-t border-border-subtle pt-3">
        <button type="button" aria-expanded={open} aria-controls={moreId}
          onClick={() => setOpen((v) => !v)}
          className="inline-flex items-center gap-1.5 text-xs text-fg-muted transition-fast hover:text-fg">
          <span aria-hidden="true" className={`inline-block transition-fast ${open ? "rotate-90" : ""}`}>▸</span>
          {open ? "Hide details" : "Details"}
        </button>
        {m.source_url && (
          <a href={m.source_url} target="_blank" rel="noreferrer"
            className="text-xs text-fg-subtle underline-offset-2 hover:text-fg hover:underline">
            Model page ↗
          </a>
        )}
      </div>
      <div id={moreId} hidden={!open} className="space-y-4">
        <DetailsTable m={m} opt={opt} cap={cap} />
        <LicenceSummary lic={m.licence} compact />
        <ModelFold m={m} opt={opt} cap={cap} suggested={suggested} />
      </div>
    </li>
  );
}

type QueueItem = { cap: Capability; opt: CapabilityOption; suggested: boolean };

function trialIn(c: Capability): string | null {
  const e = (c.on_machine.engines ?? []).find((x) => x.state === "trial");
  return c.on_machine.state === "trial" && e ? e.ability.charAt(0).toUpperCase() + e.ability.slice(1) : null;
}

/** Where okuro stands on a capability, in one line over its name. */
function kicker(c: Capability): string {
  if (c.status === "covered" && c.via_name) return `okuro already does this in ${c.via_name} — newer options`;
  const t = trialIn(c);
  return t ? `okuro does this on trial in ${t} — other options` : "okuro could add";
}

/** THE QUEUE (design d7f54219 §7 W12): one line per candidate of the chosen
 *  capability, ranked — the suggested one first, then the server's order
 *  under "Suggested first", else the Filter's order. A line: name · marks ·
 *  why (okuro's reason for the suggested one, else the model's own
 *  description) · download · Try / ✕; it opens the full card (description,
 *  spec table, details, licence, Not now) in place, one step away. */
function CandidateQueue({ cap, data, f, onOpen }: {
  cap: Shown; data: CapabilitiesResponse; f: Filters; onOpen: (id: AbilityId) => void;
}) {
  const [all, setAll] = useState(false);
  const models = data.models;
  const c = cap.c;
  const items: QueueItem[] = cap.opts.map((o) => ({ cap: c, opt: o, suggested: o.catalog_id === c.suggested.catalog_id }));
  const ordered = f.sort === "suggested"
    ? [...items].sort((a, b) => Number(b.suggested) - Number(a.suggested))
    : sortOptions(items.map((x) => x.opt), models, f.sort).map((o) => items.find((x) => x.opt === o)!);
  const shown = all ? ordered : ordered.slice(0, FIRST_OPTIONS);
  const headId = `cap-${c.mode}`;
  const total = c.options.length;
  // the name search is in this capability; the others it is also in, said in words (F7A)
  const also = f.name ? data.capabilities.filter((x) => x !== c).map((x) => passing(data, x, f).length).filter(Boolean) : [];
  // CO-PRESENCE: the list's rows are ONE group okuro's guide points at ("click the model
  // you want": the Dock flies to it with Try); each row says which model
  // (shell/chat/guide.ts reads data-okuro-value / -detail).
  const { ref: coModels } = useCopresenceTarget("ui:produce.models", "The models of this capability");
  return (
    <div className="min-w-0 space-y-3" role="region" aria-labelledby={headId}>
      <header className="space-y-1" data-dock-element="">
        <p className="text-xs text-fg-muted">
          {CATEGORY[categoryOf(c)]} · {kicker(c)} · {total} {total === 1 ? "option" : "options"}
          {narrowed(f) ? ` · ${cap.opts.length} of ${total} match` : ""}
        </p>
        <h3 id={headId} className="text-base font-semibold text-fg">{c.name}</h3>
        <p className="text-sm text-fg-muted">{c.what}</p>
        <p className="text-xs text-fg-muted">{c.on_machine.text}</p>
        {f.sort === "fastest" && (
          <p className="text-xs text-fg-muted">
            Fastest orders by the graphics memory a model needs when several run at full speed.
          </p>
        )}
        {also.length > 0 && (
          <p className="type-small text-fg-muted">
            “{f.name}” is also in {also.length} other {also.length === 1 ? "capability" : "capabilities"} ({also.reduce((a, b) => a + b, 0)} options)
          </p>
        )}
      </header>
      {cap.opts.length === 0 && c.options.length > 0 && <NoMatch data={data} c={c} f={f} />}
      <ol ref={coModels} data-okuro-members="[data-dock-key]" className="divide-y divide-border-subtle border-y border-border-subtle"
        aria-label={`Options for ${c.name}`}>
        {shown.map((x) => (
          <QueueRow key={x.opt.catalog_id} item={x} m={models[x.opt.catalog_id]!} onOpen={onOpen} />
        ))}
      </ol>
      {ordered.length > FIRST_OPTIONS && (
        <Button variant="outline" size="sm" aria-expanded={all} onClick={() => setAll((v) => !v)}>
          {all ? "Show fewer" : `Show all ${ordered.length} options`}
        </Button>
      )}
      <p className="text-xs text-fg-muted" data-dock-element="">
        Descriptions are the model's own card, word for word. Licence words are okuro's
        AI/metadata reading — not legal advice; every Try asks you to check the licence yourself.
      </p>
    </div>
  );
}

/** THE ZERO STATE (F0): the filters leave nothing in this capability, and the page
 *  STAYS — it says so, names each filter that empties it with how many the list
 *  would hold without it, and offers to remove it. */
function NoMatch({ data, c, f }: { data: CapabilitiesResponse; c: Capability; f: Filters }) {
  const [, setF] = useFilters();
  const hiddenLabel = useExtensionsUi().data?.hidden_label ?? null;
  const { ref: coNoMatch } = useCopresenceTarget("ui:produce.no-match", "None match");
  const on = facetsOf(hiddenLabel).filter((x) => x.get(f) !== x.def);
  return (
    <div ref={coNoMatch} data-okuro-members="button" role="status" aria-label="None match"
      className="space-y-2 rounded-md border border-border-subtle px-3 py-2">
      <p className="type-body text-fg">
        None of the {c.options.length} {c.options.length === 1 ? "option matches" : "options match"}. The page stays here.
      </p>
      <ul className="space-y-1" aria-label="What empties it">
        {on.map((x) => (
          <li key={x.key} className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className="type-small text-fg-muted">
              {x.word(x.get(f))} leaves 0 — without it {passing(data, c, { ...f, ...x.set(x.def) }).length}
            </span>
            <Button size="xs" variant="outline" aria-label={`Remove ${x.word(x.get(f))}`}
              onClick={() => setF(x.set(x.def))}>Remove</Button>
          </li>
        ))}
        {f.name && (
          <li className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className="type-small text-fg-muted">
              name “{f.name}” — without it {passing(data, c, { ...f, name: "" }).length}
            </span>
            <Button size="xs" variant="outline" aria-label="Remove the name search"
              onClick={() => setF({ name: "" })}>Remove</Button>
          </li>
        )}
      </ul>
    </div>
  );
}

/** One candidate on one line — an element of the Dock (plan §2.7): it carries no action
 *  icons; tapped (or Enter), the Dock flies to it with Details · Not now · Not for me ·
 *  Try. Details opens its card in place; Try asks its questions here. */
function QueueRow({ item, m, onOpen }: {
  item: QueueItem; m: CapabilityModel; onOpen: (id: AbilityId) => void;
}) {
  const { cap, opt, suggested } = item;
  const [open, setOpen] = useState(false);
  const flow = useDiscoveryDecision(m, cap.status === "new" ? cap.mode : undefined);
  const hiddenLabel = useExtensionsUi().data?.hidden_label ?? null;
  const decided = m.last_decision?.decision;
  const name = m.display_name ?? m.name;
  const gb = variantGb(m);
  const size = m.budget.collection ? "a collection" : gb != null ? shortGb(gb) : undefined;
  // what the Dock holds while this row is selected; Compare side by side where okuro already
  // does this capability with a Module and the model is a candidate for it (T3)
  const key = `${keyOf(cap)}|${m.catalog_id}`;
  const setLicence = flow.setLicence;
  const ability = cap.status === "covered" && m.primary_trigger === "T3" ? cap.via : null;
  useDockRow(key, { catalogId: m.catalog_id, name, size, open, decided, later: true,
                    toggle: () => setOpen((v) => !v), tryIt: () => setLicence(m.licence),
                    compare: ability ? () => onOpen(ability as AbilityId) : undefined });
  const why = (suggested ? cap.suggested.why[0] : null) ?? m.description?.text
    ?? (m.artifact ? `${m.artifact.label} — ${m.artifact.text}` : "Description not read yet");
  // the card's own words for its badges, as plain text
  const marks = [
    suggested ? "Suggested" : null,
    isFresh(m) ? "New" : null,
    m.interesting ? "Worth a look" : null,
    m.hidden && hiddenLabel ? hiddenLabel : null,
    ...(m.variants ?? []).filter((v) => ABLITERATED.includes(v))
      .map((v) => (v === "abliterated" ? "Abliterated" : "Uncensored")),
  ].filter(Boolean) as string[];
  const cardId = `queue-${keyOf(cap)}-${m.catalog_id}`.replace(/[^\w-]/g, "-");
  return (
    <li className="py-1.5" aria-label={name}>
      <div data-dock-key={key} data-dock-element="" data-okuro-member="ui:produce.models" data-okuro-value={name}
        data-okuro-detail={size} role="button" tabIndex={0} aria-expanded={open} aria-controls={cardId}
        aria-label={`${name} — select it for Details, Not now, Not for me and Try`}
        className="flex cursor-pointer items-center gap-3 rounded-sm px-1 py-0.5">
        <div className="min-w-0 flex-1">
          <p className="flex flex-wrap items-baseline gap-x-2">
            <span id={`opt-${keyOf(cap)}-${m.catalog_id}`} className="break-words text-sm text-fg">{name}</span>
            {marks.map((w) => <span key={w} className="text-xs text-fg-muted">{w}</span>)}
          </p>
          <p className="truncate text-xs text-fg-muted" title={why}>{why}</p>
        </div>
        <span className="shrink-0 text-xs tabular-nums text-fg-muted">
          {size ?? "size unknown"}
        </span>
        {decided === "try" && <span role="status" className="shrink-0 text-xs text-fg">Queued</span>}
      </div>
      {flow.licence && decided !== "try" && (
        <div className="pt-2">
          <TryQuestions catalogId={m.catalog_id} lic={flow.licence} pending={flow.decide.isPending}
            focusRef={flow.confirmRef}
            onStart={({ allowGb, quality }) =>
              flow.decide.mutate({ decision: "try", accept: true, allowGb, quality })}
            onCancel={() => flow.setLicence(null)} />
        </div>
      )}
      {open && (
        <ol id={cardId} className="pt-2">
          <ModelCard cap={cap} opt={opt} m={m} suggested={suggested} inRow />
        </ol>
      )}
    </li>
  );
}

/** Level 3's facts, one per row: the technical detail a choice may need. */
function DetailsTable({ m, opt, cap }: {
  m: CapabilityModel; opt: CapabilityOption | null; cap: Capability | null;
}) {
  const nb = m.needs_base;
  const also = m.modes.filter((x) => x.id !== cap?.mode).map((x) => x.label);
  const rows: [string, ReactNode][] = [];
  // the card shows three lines; the whole paragraph only where it is longer
  if ((m.description?.text?.length ?? 0) > 180) {
    rows.push(["Description", <Description key="d" m={m} clamp={false} />]);
  }
  if (m.artifact) rows.push(["What it is", `${m.artifact.label} — ${m.artifact.text}`]);
  rows.push(["Download", <OptionFacts key="f" m={m} />]);
  if (nb) {
    rows.push(["Base model", `${nb.name ?? "not named"}${nb.download_gb ? ` · about ${Math.round(nb.download_gb)} GB` : ""}${nb.basis ? ` — ${nb.basis}` : ""}`]);
  }
  if (m.fit.est_vram_gb) rows.push(["Graphics memory", `≈ ${m.fit.est_vram_gb.toFixed(1)} GB on ${m.fit.gpu ?? "a GPU here"}${m.fit.placement ? ` (${m.fit.placement})` : ""}`]);
  if (m.format) rows.push(["Format", m.format.toUpperCase()]);
  if (m.pipeline_tag) rows.push(["Task (source)", m.pipeline_tag]);
  if (opt?.main_job != null) rows.push(["Main job", opt.main_job ? "Yes — this is what it was made for" : "No — it can do this, but it was made for something else"]);
  if (also.length) rows.push(["Also makes", also.join(" · ")]);
  if ((m.source_words?.length ?? 0) > 0) rows.push(["Its source says", m.source_words!.join(" · ")]);
  if (m.first_seen_at) rows.push(["Found", m.first_seen_at.slice(0, 16)]);
  if (opt && opt.same_model.length > 0) rows.push(["Same model also at", opt.same_model.join(" · ")]);
  rows.push(["Catalog id", m.catalog_id]);
  return (
    <dl className="divide-y divide-border-subtle overflow-hidden rounded-md border border-border-subtle text-xs">
      {rows.map(([k, v]) => (
        <div key={k} className="grid grid-cols-1 gap-x-4 gap-y-0.5 px-3 py-2 @min-[460px]:grid-cols-[150px_minmax(0,1fr)]">
          <dt className="text-fg-subtle">{k}</dt>
          <dd className="min-w-0 break-words text-fg-muted">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

function OptionFacts({ m }: { m: CapabilityModel }) {
  const nb = m.needs_base;
  return (
    <div className="space-y-0.5">
      <p className="text-fg">{sizeText(m)}</p>
      <p className="text-fg-subtle">{m.budget.one_variant_basis ?? m.budget.basis}</p>
      <p>
        {missingBase(m)
          ? "Runs here once its base model is added."
          : (m.fit.speed && SPEED[m.fit.speed]) ?? "Speed here: unknown"}
      </p>
      {nb && nb.present === true && (
        <p>Needs its base model {nb.name ?? "(not named)"} — already on this machine.</p>
      )}
      {nb && nb.present !== true && (
        <p className="text-warning">
          Needs its base model {nb.name ?? "(the source does not name it)"}
          {nb.on_disk
            ? " — a copy is on this machine, but not in a form okuro can load yet."
            : nb.present === false ? " — not on this machine." : " — okuro does not know whether it is here."}
          {nb.download_gb ? ` About ${Math.round(nb.download_gb)} GB more.` : ""}
        </p>
      )}
      {m.format === "mlx" && (
        <p className="text-warning">Made for Apple computers — it will likely not run here.</p>
      )}
    </div>
  );
}

// --- level 3: per model, closed -------------------------------------------------------------

function ModelFold({ m, opt, cap, suggested }: {
  m: CapabilityModel; opt: CapabilityOption | null; cap: Capability | null; suggested: boolean;
}) {
  const readings = licencesOf(m.licence).filter((e) => e.reading);
  const dg = m.digest ?? null;
  return (
    <details className="group rounded-md border border-border-subtle px-3 py-2">
      <summary className="cursor-pointer text-xs text-fg-muted">
        What it does well · its limits
        <span className="ml-2 text-fg-subtle">
          {dg?.kind === "ai" ? "(okuro's AI summary of its model card)"
            : dg?.kind === "card" ? "(from its model card)" : "(not read yet)"}
        </span>
      </summary>
      {dg?.kind === "card" && dg.sections.length > 0 && (
        <div className="mt-3 space-y-2 text-xs">
          <p className="text-fg-subtle">
            From its model card, word for word{dg.card_url ? " — " : ""}
            {dg.card_url && <a href={dg.card_url} target="_blank" rel="noreferrer"
              className="text-accent underline-offset-2 hover:underline">open the card</a>}
          </p>
          {dg.sections.map((sec) => (
            <div key={sec.title}>
              <p className="text-fg">{sec.title}</p>
              <p className="whitespace-pre-line text-fg-muted">{sec.text}</p>
            </div>
          ))}
        </div>
      )}
      {dg?.kind === "ai" && (
        <p className="mt-3 text-xs text-fg-subtle">
          okuro's AI summary — each line shows the words of the model card it rests on
          {dg.card_url ? " — " : "."}
          {dg.card_url && <a href={dg.card_url} target="_blank" rel="noreferrer"
            className="text-accent underline-offset-2 hover:underline">open the card</a>}
        </p>
      )}
      <div className="mt-3 grid grid-cols-1 gap-4 text-xs @min-[640px]:grid-cols-3">
        <div className="space-y-1">
          <p className="case-label text-xs tracking-wider text-fg-subtle">Does well</p>
          {dg?.kind === "ai" && dg.good.length > 0 ? (
            <DigestLines lines={dg.good} />
          ) : (
            <p className="text-fg-muted">
              {dg ? "Its model card does not say." : "Unknown — okuro has not read this model's card yet."}
            </p>
          )}
        </div>
        <div className="space-y-1">
          <p className="case-label text-xs tracking-wider text-fg-subtle">Limits</p>
          {dg?.kind === "ai" && dg.limits.length > 0 ? (
            <DigestLines lines={dg.limits} />
          ) : (
            <p className="text-fg-muted">
              {dg?.kind === "ai" ? "Its model card names none — unknown until okuro tests it here."
                : "Unknown — not read and not tested here yet."}
            </p>
          )}
          {dg?.licence && (
            <p className="text-fg-muted">
              {CARD_LICENCE[dg.licence.state]} <q className="text-fg-subtle">{dg.licence.quote}</q>
            </p>
          )}
          {readings.map((e) => (
            <p key={e.role} className="text-fg-muted">{e.reading}</p>
          ))}
        </div>
        <div className="space-y-1">
          <p className="case-label text-xs tracking-wider text-fg-subtle">okuro's view</p>
          {suggested && cap ? (
            <p className="text-fg-muted">okuro suggests this one: {cap.suggested.why.join(" ")}</p>
          ) : (
            <p className="text-fg-muted">
              {opt?.main_job === true ? "This is its main job. " : opt?.main_job === false ? "It can do this, but it is not its main job. " : ""}
              Not the suggestion — see the suggested option for why.
            </p>
          )}
        </div>
      </div>
      <CardStates m={m} />
    </details>
  );
}

/** What its card STATES (steps, output, size, times — each quote-checked)
 *  and where the speed here comes from. */
function CardStates({ m }: { m: CapabilityModel }) {
  const f = m.facts;
  const rows: [string, ReactNode][] = [];
  if (m.speed_here) rows.push(["Speed here", `${m.speed_here.text}${m.speed_here.per ? ` per ${m.speed_here.per}` : ""} — ${m.speed_here.from}`]);
  if (f?.steps) rows.push(["Steps", `${f.steps} (as its card recommends)`]);
  if (f?.output) rows.push(["Makes", f.output]);
  if (f?.size_gb) rows.push(["Size", `${f.size_gb} GB (as its card states)`]);
  if (f?.sound != null) rows.push(["Sound", f.sound ? "Yes — video with sound" : "No — its card says silent"]);
  for (const c of f?.card_speed ?? []) {
    rows.push(["Its card timed", <span key={c.quote}>{c.seconds} s on {c.gpu} <q className="block text-fg-subtle">{c.quote}</q></span>]);
  }
  if (!rows.length) return null;
  return (
    <div className="mt-4 space-y-1 text-xs">
      <p className="case-label text-xs tracking-wider text-fg-subtle">
        At a glance{f?.read_by ? ` · its card read by ${f.read_by}` : ""}
      </p>
      <dl className="grid grid-cols-[max-content_1fr] gap-x-3 gap-y-1">
        {rows.map(([k, v], i) => (
          <div key={`${k}-${i}`} className="contents">
            <dt className="text-fg-subtle">{k}</dt>
            <dd className="text-fg-muted">{v}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

const CARD_LICENCE: Record<string, string> = {
  commercial: "Its model card says commercial use is allowed:",
  conditional: "Its model card says it may be used under conditions:",
  non_commercial: "Its model card says it is not for commercial use:",
};

/** okuro's AI summary lines, each with the card's own words under it. */
function DigestLines({ lines }: { lines: { text: string; quote: string }[] }) {
  return (
    <ul className="space-y-1.5">
      {lines.map((l) => (
        <li key={l.text} className="text-fg-muted">
          {l.text}
          <q className="block text-xs text-fg-subtle">{l.quote}</q>
        </li>
      ))}
    </ul>
  );
}

// --- the three answers ----------------------------------------------------------------------

/** The optimistic answer, until the server's refetch: Try marks the model
 *  queued; Not now / Not for me take it off every capability it is in. */
function applyDecision(d: CapabilitiesResponse | undefined, id: string, decision: DiscoveryDecision) {
  if (!d || !d.models[id]) return d;
  if (decision === "try") {
    return { ...d, models: { ...d.models, [id]: { ...d.models[id]!,
      last_decision: { decision, decided_at: new Date().toISOString(), request_id: null } } } };
  }
  const models = { ...d.models };
  delete models[id];
  return {
    ...d, models, total: Math.max(0, d.total - 1),
    set_aside: d.set_aside + (decision === "later" ? 1 : 0),
    capabilities: d.capabilities
      .map((c) => {
        const options = c.options.filter((o) => o.catalog_id !== id);
        return { ...c, options, count: options.length,
                 suggested: c.suggested.catalog_id === id && options[0]
                   ? { catalog_id: options[0].catalog_id, why: [] } : c.suggested };
      })
      .filter((c) => c.options.length > 0),
  };
}

function useDiscoveryDecision(m: CapabilityModel, mode?: string) {
  const qc = useQueryClient();
  const [licence, setLicence] = useState<LicenceView | null>(null);
  const confirmRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (licence) confirmRef.current?.focus();
  }, [licence]);
  const decide = useMutation({
    mutationFn: ({ decision, accept, allowGb, quality }: {
      decision: DiscoveryDecision; accept?: boolean; allowGb?: number | null;
      quality?: TryQualityId | null;
    }) => {
      const call = (headers?: StartHeaders) =>
        modelsApi.decideDiscovery(m.catalog_id, decision, !!accept,
                                  decision === "try" ? mode : undefined, headers,
                                  decision === "try" ? allowGb : undefined,
                                  decision === "try" ? quality : undefined);
      if (decision !== "try" || !accept) return call();
      return startTask(`Onboard ${m.display_name ?? m.name}`, call, {
        link: (r) => ({
          taskId: r.request?.task_id,
          startIds: [r.request?.id],
          alreadyRunning: !!r.request && r.request.status !== "queued",
        }),
        isNotAStart: (e) => needsLicence(e) !== null,
      });
    },
    onMutate: async ({ decision, accept }) => {
      await qc.cancelQueries({ queryKey: CAPABILITIES_KEY });
      const before = qc.getQueryData<CapabilitiesResponse>(CAPABILITIES_KEY);
      if (decision === "try" && !accept) return { before };
      qc.setQueryData<CapabilitiesResponse | undefined>(CAPABILITIES_KEY,
        (d) => applyDecision(d, m.catalog_id, decision));
      return { before };
    },
    onError: (e, { decision }, ctx) => {
      qc.setQueryData(CAPABILITIES_KEY, ctx?.before);
      const gate = needsLicence(e);
      if (gate) {
        setLicence(gate);
        return;
      }
      if (decision === "try") return;
      toastError("Nothing changed", e);
    },
    onSuccess: (_r, { decision }) => {
      setLicence(null);
      if (decision === "try") void qc.invalidateQueries({ queryKey: REQUESTS_KEY });
    },
    onSettled: () => void qc.invalidateQueries({ queryKey: CAPABILITIES_KEY }),
  });
  return { decide, licence, setLicence, confirmRef };
}

/** The models set aside for later, one card each — each card's head a Dock element. */
function SetAsideList({ count }: { count: number }) {
  const [open, setOpen] = useState(false);
  const q = useQuery({ queryKey: CAPABILITIES_LATER_KEY, queryFn: () => modelsApi.capabilities(true),
                       enabled: open });
  // a card answered here (Not for me) is off at once, while its Undo waits
  const gone = useContext(SurfaceContext)?.gone;
  const items = (q.data?.set_aside_items ?? []).filter((m) => !gone?.has(m.catalog_id));
  // CO-PRESENCE: the set-aside cards are one group (each head says which model)
  const { ref: coAside } = useCopresenceTarget("ui:produce.set-aside", "Set aside for later");
  return (
    <div ref={coAside} data-okuro-members="[data-dock-key], button" className="space-y-2">
      <button type="button" data-dock-element="" aria-expanded={open} onClick={() => setOpen((v) => !v)}
        className="text-xs text-fg-muted underline-offset-2 hover:text-fg hover:underline">
        {open ? "Hide" : "Show"} {count} set aside for later
      </button>
      {open && (q.isLoading ? (
        <div className="h-16 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" aria-busy="true" />
      ) : (
        <ul className="grid grid-cols-1 gap-3" aria-label="Set aside for later">
          {items.map((m) => (
            <ModelCard key={m.catalog_id} cap={null} opt={null} m={m} suggested={false} />
          ))}
        </ul>
      ))}
    </div>
  );
}
