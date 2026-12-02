// <!-- AGENT_HEADER
// role: test
// purpose: Model shelf M4 — payloads shaped like the server's M3 / M5 routes
//   (shelf_facts.module_facts, model_shelf.kinds_of, shelf_facts.nudges,
//   make.formats_of) and the M4a contract the screens are built against
//   while it lands (GET …/shelf, …/good-at/candidates, per-value format
//   labels). Invented model and kind names only.
// index: KINDS | kinds | facts | shelfOf | nudge | candidates | formats | stubShelf
// AGENT_HEADER_END -->
import { vi } from "vitest";
import type {
  FormatsAnswer, GoodAtLine, ModelFacts, ModelShelf, ModuleKinds, ModuleNudges, Nudge,
} from "@/lib/make-api";
import { MODELS, compareAnswer, makeState, manyEstimate } from "./model-chips-fixtures";

export const KINDS = [
  { id: "poster", name: "poster", description: "flat shapes, big type" },
  { id: "night-photo", name: "night photo", description: "a photo after dark" },
];

export function kinds(o: Partial<ModuleKinds> = {}, favourite: Record<string, string> = {}): ModuleKinds {
  return {
    module: "draw",
    kinds: KINDS.map((k, i) => ({ ...k, position: i, confirmed: o.confirmed ?? true, favourite: favourite[k.id] ?? null })),
    confirmed: true,
    ...o,
  };
}

const SPEED = {
  quick: { seconds: 12, source: "model", runs: 3, basis: "from your last 3 runs of this model" },
  best: { seconds: null, source: null, runs: 0, basis: "time unknown — never measured here" },
};

/** Facts of one model: the first is researched with two lines, the second not. */
export function facts(i: number, o: Partial<ModelFacts> = {}): ModelFacts {
  const m = MODELS[i]!;
  return {
    model: m.id, name: m.name, status: "ready", own: m.own,
    recipe: { id: `draw/${m.id}`, version: 2, status: "live" },
    good_at: i === 0
      ? { lines: [{ text: "Clean poster layouts", section: "Strengths", anchor: "strengths" }, "Readable short type"],
          report: "rep-1", title: "Onboarding research: Fast Draw 1", href: "/reports/rep-1", linked_at: "2026-10-19",
          says: null, found: [] }
      : { lines: [], report: null, title: null, linked_at: null, says: "not researched yet", found: [] },
    // the Recipe's stored shape (measured on the real store): {text, evidence}
    weaknesses: i === 0 ? [{ text: "hands at small sizes", evidence: "https://example.test/card (Limitations)" }] : [],
    ratings_by_kind: i === 0 ? [{ kind: "poster", name: "poster", up: 2, down: 1 }] : [],
    speed: SPEED,
    last_results: i === 0 ? ["r1", "r2"] : [],
    benched: m.benched,
    favourite_for: i === 0 ? ["poster"] : [],
    wins_by_kind: i === 0 ? [{ kind: "poster", name: "poster", wins: 3, thumbs: 1, compares: 2 }] : [],
    ...o,
  };
}

export function nudge(o: Partial<Nudge> = {}): Nudge {
  const m = MODELS[1]!;
  return {
    module: "draw", kind: "night-photo", kind_name: "night photo", model: m.id, name: m.name,
    favourite: MODELS[0]!.id, wins: 3, of: 4, groups: ["g1", "g2", "g3"],
    says: `${m.name} won 3 of 4 compares for night photo — make it your favourite?`,
    accept: { method: "PUT", path: "/api/model-shelf/modules/draw/favourites/night-photo", body: { engine: m.id } },
    dismiss: { method: "POST", path: "/api/model-shelf/modules/draw/nudges/dismiss",
      body: { kind: "night-photo", model: m.id } },
    ...o,
  };
}

export function nudges(list: Nudge[] = []): ModuleNudges {
  return { module: "draw", rule: { wins: 3, of: 4, dismiss_days: 30 }, nudges: list };
}

/** The Module's shelf in one read: models 0 and 1 (Ready chips) plus a trial one. */
export function shelfOf(o: Partial<ModelShelf> = {}): ModelShelf {
  return {
    module: "draw", name: "Draw",
    kinds: kinds({}, { poster: MODELS[0]!.id }),
    models: [facts(0), facts(1), facts(2, { model: "image.trial-one", name: "Trial One", status: "trial", own: false, benched: false })],
    nudges: nudges(),
    ...o,
  };
}

export const CANDIDATES: GoodAtLine[] = [
  { text: "Clean poster layouts", section: "Strengths", anchor: "strengths" },
  { text: "Strong at bold flat colour", section: "Strengths", anchor: "strengths" },
  { text: "Struggles with fine hands", section: "Weaknesses", anchor: "weaknesses" },
];

/** GET /api/make/from/{id}/formats for a picture made square. */
export function formats(o: Partial<FormatsAnswer> = {}, labelled = false): FormatsAnswer {
  return {
    module: "draw",
    formats: [{
      param: "shape", kind: "choice",
      values: labelled
        ? [{ value: "square", label: "square" }, { value: "portrait", label: "tall portrait" }]
        : ["square", "portrait", "landscape"],
      default: "square", current: "square",
    }],
    current: { shape: "square" },
    remake: { action: "change", says: "Re-make in another format: a new picture from the same words and the same seed." },
    why: null,
    extend_available: false,
    ...o,
  };
}

export type Call = { url: string; method: string; body: string | undefined };

/**
 * fetch for the real Make tab and the shelf routes. `shelf: null` = the
 * server has no GET …/shelf yet (404): the client composes facts + kinds +
 * nudges. `refuse` = paths whose writes the server refuses (403, its words).
 * `guess` = the kind the pick preview guesses from words (null = unsure).
 */
export function stubShelf(o: {
  kinds?: ModuleKinds;
  shelf?: ModelShelf | null;
  refuse?: string[];
  guess?: { id: string; name: string } | null;
  made?: Record<string, unknown>;
  extra?: (url: string, method: string, body: string | undefined) => Response | null;
} = {}): Call[] {
  const calls: Call[] = [];
  const k = o.kinds ?? kinds();
  const shelf = o.shelf === undefined ? shelfOf() : o.shelf;
  let stored: Record<string, unknown> | null = null;
  // the words a POST pick guessed: a GET of them reads the remembered guess
  const guessed = new Set<string>();
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const method = (init?.method ?? "GET").toUpperCase();
    const body = typeof init?.body === "string" ? init.body : undefined;
    calls.push({ url, method, body });
    const json = (v: unknown, status = 200) =>
      new Response(JSON.stringify(v), { status, headers: { "content-type": "application/json" } });
    const extra = o.extra?.(url, method, body);
    if (extra) return extra;
    if (url === "/api/auth/token") return json({ token: "t" });
    if (method !== "GET" && (o.refuse ?? []).some((p) => url.startsWith(p))) {
      return json({ detail: "owner_action needs the owner's web UI session or the master API token" }, 403);
    }
    if (url.split("?")[0] === "/api/model-shelf/pick") {
      // the POST may guess (typed words); the GET reads a REMEMBERED guess — this fixture's guess
      // counts as remembered only once a POST asked for it (class A11: a read never guesses)
      const read = method === "GET";
      const sent = (read ? Object.fromEntries(new URL(url, "http://x").searchParams) : JSON.parse(body ?? "{}")) as
        { words?: string; kind?: string };
      if (!read && sent.words && o.guess) guessed.add(sent.words);
      const chosen = sent.kind ? k.kinds.find((x) => x.id === sent.kind) : null;
      const g = !chosen && sent.words && (!read || guessed.has(sent.words)) ? o.guess ?? null : null;
      return json({ ability: "draw", quality: "quick", pick: {
        model: MODELS[0]!.id, name: MODELS[0]!.name,
        kind: chosen?.id ?? g?.id ?? null, kind_name: chosen?.name ?? g?.name ?? null,
        kind_by: chosen ? "user" : g ? "guess" : "unsure",
        rule: chosen ? "favourite" : "module",
        says: chosen ? `${MODELS[0]!.name} — your favourite for ${chosen.name}.` : `${MODELS[0]!.name} — the suggestion for Draw.` } });
    }
    if (url === "/api/model-shelf/modules/draw/kinds" && method === "GET") return json(k);
    if (url === "/api/model-shelf/modules/draw/shelf") return shelf ? json(shelf) : json({ detail: "Not Found" }, 404);
    if (url === "/api/model-shelf/modules/draw/facts") {
      const s = shelfOf();
      return json({ module: "draw", name: "Draw", kinds: s.kinds.kinds, models: s.models });
    }
    if (url === "/api/model-shelf/modules/draw/nudges") return json(shelfOf().nudges);
    if (url.startsWith("/api/model-shelf/modules/draw/good-at/candidates")) {
      return json({ module: "draw", model: MODELS[0]!.id, report: "rep-1", title: "Onboarding research: Fast Draw 1",
        href: "/reports/rep-1", candidates: CANDIDATES, says: null });
    }
    if (url.startsWith("/api/model-shelf/") && method !== "GET") return json({ ok: true });
    if (url === "/api/make/estimate" && method === "POST") return json(manyEstimate(false));
    if (url.startsWith("/api/make/estimate")) {
      return json({ seconds: 7, basis: "test", start_seconds: null, settings: { width: 1024, height: 1024 } });
    }
    if (url.startsWith("/api/make/jobs")) return json({ jobs: [] });
    if (url === "/api/make" && method === "GET") return json(makeState([]));
    if (url === "/api/make" && method === "POST") {
      const sent = JSON.parse(body!) as { engines?: string[]; engine?: string };
      if (sent.engines) return json(compareAnswer(MODELS.filter((m) => sent.engines!.includes(m.id))), 202);
      return json(compareAnswer([MODELS.find((m) => m.id === sent.engine) ?? MODELS[0]!]).jobs[0], 202);
    }
    const one = url.match(/^\/api\/made\/([^/?]+)$/);
    if (one && o.made?.[one[1]!]) return json(o.made[one[1]!]);
    if (url.startsWith("/api/made")) return json({ items: [], total: 0, counts: {}, filters: [] });
    // the box's stored Prompt (Prompt persistence), one row: a reload reads it back
    const now = { id: "p-1", created_at: "2026-10-20T08:00:00", updated_at: "2026-10-20T08:00:00" };
    if (url === "/api/prompt-sets" && method === "POST") return json(stored = { ...JSON.parse(body!), ...now }, 201);
    if (url === "/api/prompt-sets/p-1" && method === "PUT") return json(stored = { ...JSON.parse(body!), ...now });
    if (url === "/api/prompt-sets/p-1") return stored ? json(stored) : json({ detail: "no such prompt" }, 404);
    if (url.startsWith("/api/prompt-sets/lists")) return json({ lists: [] });
    if (url.startsWith("/api/prompt-sets?") || url === "/api/prompt-sets") return json({ prompts: stored ? [stored] : [] });
    return json({});
  }));
  return calls;
}
