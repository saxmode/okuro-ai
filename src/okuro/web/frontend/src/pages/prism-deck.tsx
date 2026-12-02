// <!-- AGENT_HEADER
// role: code
// purpose: /prism/deck route — the kit-first 2D deck v2 runtime (A4). Fetches a
//   real DeckDoc from the backend deck2 store by ?id= (compiler → adapter →
//   /api/prism/deck2/{id}); falls back to the committed golden fixture when no id
//   is given or the fetch fails (keeps the route demoable + G1 usable). Edit-mode
//   A/B picks persist optimistically AND POST to /api/prism/deck2/{id}/pick.
//   Static export is retained via the legacy path and is NON-authoritative.
//   ELEMENT MODE (owner 2026-11-27): in edit mode a click on a cell with versions brings this
//   page's one Dock to the cell (an element inside the deck's shadow root) with Versions ▸ —
//   A · B1 … in the line; the cell no longer draws its own A/B switch.
// AGENT_HEADER_END -->
import { useCallback, useEffect, useRef, useState } from "react";
import { Columns2 } from "lucide-react";
import { Dock, type DockSelection } from "@/components/ui/dock";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import type { StagePick } from "@/components/prism/deck2/deck-app";
import demoDeck from "@/components/prism/deck2/fixtures/demo-deck.json";
import type { DeckAppearance, DeckDoc, DeckLevel } from "@/components/prism/deck2/deck-types";
import { DeckShadowHost } from "@/components/prism/deck2/deck-shadow-host";
import { prismDeck2Api } from "@/lib/prism-api";
import { ApiError } from "@/lib/api";
import { engineApi } from "@/components/design-engine/engine-api";
import { redlineApi } from "@/lib/redline-api";

/** Immutably record an A/B pick on a cell (edit-mode swap persistence seam). */
function applyPick(deck: DeckDoc, row: "hero" | DeckLevel, col: number, pick: number): DeckDoc {
  if (row === "hero") return { ...deck, hero: { ...deck.hero, pick } };
  if (row === "L3") return deck;
  return {
    ...deck,
    topics: deck.topics.map((t, i) => {
      if (i !== col) return t;
      const cell = t.levels[row];
      if (!cell) return t;
      return { ...t, levels: { ...t.levels, [row]: { ...cell, pick } } };
    }),
  };
}

/** Deck id from the URL: ?id=… (query) or the #id=… hash fragment fallback. */
function deckIdFromUrl(): string | null {
  const q = new URLSearchParams(window.location.search).get("id");
  if (q) return q;
  const h = new URLSearchParams(window.location.hash.replace(/^#/, "")).get("id");
  return h || null;
}

export function PrismDeckPage() {
  const [deck, setDeck] = useState<DeckDoc>(() => demoDeck as unknown as DeckDoc);
  const [deckId, setDeckId] = useState<string | null>(() => deckIdFromUrl());
  // P3.4: a failed fetch used to log and leave the DEMO FIXTURE on screen, so a
  // wrong id showed a plausible deck that is not the reader's. A named deck
  // that cannot be loaded is an error, not a different deck.
  const [loadError, setLoadError] = useState<string | null>(null);
  // Kits the deck can be re-baked in: the design-engine library, minus rows
  // the server could not load. Offering only these is the point — a list
  // written here would name kits that paint nothing.
  const [kits, setKits] = useState<string[]>([]);
  useEffect(() => {
    let alive = true;
    engineApi
      .kits()
      .then((r) => { if (alive) setKits(r.kits.filter((k) => !k.unreadable).map((k) => k.id)); })
      .catch((err) => console.error("design-engine kit list failed:", err));
    return () => { alive = false; };
  }, []);

  useEffect(() => {
    const id = deckIdFromUrl();
    setDeckId(id);
    if (!id) return; // no id → keep the demo fixture
    let alive = true;
    prismDeck2Api
      .get(id)
      .then((d) => {
        if (alive) { setDeck(d); setLoadError(null); }
      })
      .catch((err) => {
        console.error(`prism deck2 fetch failed for id=${id}:`, err);
        if (alive) setLoadError(err?.message || "the deck could not be loaded");
      });
    return () => {
      alive = false;
    };
  }, []);

  const onPickAlt = useCallback(
    (row: "hero" | DeckLevel, col: number, pick: number) => {
      setDeck((prev) => applyPick(prev, row, col, pick));
      if (deckId && row !== "L3") {
        prismDeck2Api
          .pick(deckId, row, col, pick)
          .catch((err) => console.error("prism deck2 pick persist failed:", err));
      }
    },
    [deckId],
  );

  // Kit switch — the server re-bakes the deck's paint (it owns the resolver)
  // and returns the DeckDoc; the new `theme` repaints it. Visuals only; the
  // voice follows the audience (retailor).
  const onKitSwitch = useCallback(
    (kit: string, appearance: DeckAppearance) => {
      if (!deckId) return;
      prismDeck2Api
        .setKit(deckId, kit, appearance)
        .then((d) => setDeck(d))
        .catch((err) => console.error("prism deck2 kit switch failed:", err));
    },
    [deckId],
  );

  const onExport = useCallback(() => {
    if (!deckId) return;
    prismDeck2Api.exportFile(deckId).catch((err) => {
      console.error("prism deck2 export failed:", err);
      window.alert("Export failed — see console.");
    });
  }, [deckId]);

  const onRetailor = useCallback(() => {
    if (!deckId) return;
    const recipient = window.prompt("Re-tailor this deck to which audience? (recipient name)");
    if (!recipient) return;
    prismDeck2Api
      .retailor(deckId, recipient, deck.brand)
      .then((r) => window.alert(`Re-tailoring for “${recipient}” started (job ${r.job_id}).`))
      .catch((err) => {
        // 409 = prism.strict refused it (P1.6: Re-tailor re-ran the retired
        // compiler). The server's message names the path decks take now —
        // that is an answer to show, not a failure to log.
        if (err instanceof ApiError && err.status === 409) {
          window.alert(`Re-tailor is switched off.\n\n${err.message}`);
          return;
        }
        console.error("prism deck2 retailor failed:", err);
        window.alert(`Retailor failed: ${err?.message ?? "see console"}`);
      });
  }, [deckId, deck.brand]);

  const onDelete = useCallback(() => {
    if (!deckId) return;
    prismDeck2Api
      .remove(deckId)
      .then(() => { window.location.href = "/prism"; })
      .catch((err) => { console.error("prism deck2 delete failed:", err); window.alert("Delete failed — see console."); });
  }, [deckId]);

  // "Redline" — open this deck for commenting and go to the split view. The
  // version is the hash of the deck JSON as it reads right now, snapshotted so
  // the version keeps the bytes its comments were placed on; the deck2 store
  // is last-write-wins and would otherwise only ever hold "now".
  const onRedline = useCallback(() => {
    if (!deckId) return;
    redlineApi
      .open("prism", deckId)
      .then((opened) => {
        window.location.href = opened.web;
      })
      .catch((err) => {
        console.error("redline open failed:", err);
        window.alert(`Redline failed: ${err?.message ?? "see console"}`);
      });
  }, [deckId]);

  // ELEMENT MODE — the edit-mode cell DeckApp hands over, and the Dock's line at it
  const surfaceRef = useRef<HTMLDivElement | null>(null);
  const [stagePick, setStagePick] = useState<StagePick | null>(null);
  const { ref: coCellActions } = useCopresenceTarget("ui:prism.deck-cell-actions", "Cell versions");
  const cellSelection: DockSelection | null = stagePick ? {
    key: stagePick.key, element: stagePick.el, onClear: () => setStagePick(null),
    items: [{ id: "el:versions", icon: Columns2, label: `Versions — ${stagePick.options[stagePick.pick] ?? "A"} shown`, primary: true,
      member: "ui:prism.deck-cell-actions",
      open: () => ({ kind: "values", values: stagePick.options.map((o, i) => ({ id: String(i), label: o, selected: i === stagePick.pick })),
        onPick: (id) => { const i = Number(id); stagePick.choose(i); setStagePick({ ...stagePick, pick: i }); } }) }],
  } : null;
  // Esc sends the bar home here too (the deck's own Esc also goes to its cover, which drops the pick)
  useEffect(() => {
    if (!stagePick) return undefined;
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") setStagePick(null); };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [stagePick]);

  if (loadError) {
    return (
      <div className="flex h-full w-full items-center justify-center p-8" data-testid="deck-load-error">
        <div className="max-w-lg border border-border bg-surface p-6 text-sm text-fg">
          <p className="mb-2 font-semibold">This deck could not be opened.</p>
          <p className="mb-4 text-fg-muted">
            <code>{deckId}</code> — {loadError}
          </p>
          <a className="underline" href="/deliver/prism">Back to the deck list</a>
        </div>
      </div>
    );
  }

  return (
    <div ref={surfaceRef} className="relative h-full w-full overflow-hidden">
      {deckId && (
        <button
          type="button"
          onClick={onRedline}
          title="Comment on this deck, anchored to its elements"
          className="absolute right-3 top-3 z-50 border border-border bg-surface px-2 py-1 text-xs text-fg hover:bg-surface-elevated"
        >
          redline
        </button>
      )}
      <DeckShadowHost
        deck={deck}
        onPickAlt={onPickAlt}
        kits={kits}
        onKitSwitch={onKitSwitch}
        onExport={onExport}
        onRetailor={onRetailor}
        onDelete={onDelete}
        canManage={!!deckId}
        onStagePick={setStagePick}
      />
      <Dock id="prism-deck" label="Cell functions" containerRef={surfaceRef} groups={[]} selection={cellSelection}
        rootRef={cellSelection ? coCellActions : undefined} />
    </div>
  );
}
