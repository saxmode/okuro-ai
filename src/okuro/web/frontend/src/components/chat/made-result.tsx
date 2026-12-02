// <!-- AGENT_HEADER
// role: code
// purpose: What an ability call made, shown INLINE in a chat (okuro-ai-abilities
//   p5, C4-C6): the picture / clip / voice / text itself; or — when the ability
//   is not set up — the words of Make's one set-up card. ELEMENT MODE (owner
//   2026-11-27): neither carries a button of its own. A click picks it (a picture
//   still opens the lightbox) and the session's Dock comes to it with its line
//   (session-dock.ts): a result — Change · Use again · Open in Made; the set-up
//   card — Not now · (Free up space) · Set up, which runs the same set-up and then
//   queues the request on Make's line. Change opens the result's one "Change"
//   entry under it (Change it / Edit this, owner decision C) and a started change
//   opens Before · After.
// index: parseMadeResult | MadeResultBlock | MadeResultItemView | SetupElement
// AGENT_HEADER_END -->
import { useId, useState } from "react";
import { useNavigate } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { Check, ExternalLink, HardDrive, Repeat2, WandSparkles, X } from "lucide-react";
import { toast } from "@/components/ui/toast";
import { dockRow, type DockItem } from "@/components/ui/dock";
import { MadePreview } from "@/components/produce/made-thumb";
import { CompareLightbox, LightboxCell } from "@/components/produce/compare-lightbox";
import {
  BeforeAfterLightbox,
  ChangeEntry,
  type StartedChange,
} from "@/components/produce/change-entry";
import { ReadinessNote } from "@/components/produce/readiness";
import { mergeOffer, useSetupLookup } from "@/components/produce/setup-lookup";
import { trackMakeJob } from "@/components/produce/make-watch";
import { useSessionDockItems } from "@/components/inline/session-dock";
import { madeApi, makeApi, type AbilityId, type MadeItem, type NotReadyDetail } from "@/lib/make-api";
import { madeToInput } from "@/lib/made-input";
import { setupLine } from "@/lib/make-words";
import { formatOptions } from "@/lib/model-shelf";
import { readinessOf } from "@/lib/readiness";
import { addAgainAbility, setUpAbility } from "@/lib/setup-and-make";

export interface MadeResultItem {
  made_id: string;
  kind: MadeItem["kind"];
  name: string;
  url: string;
  mime?: string | null;
  made_url: string;
  text?: string;
}

export type MadeResult =
  | { type: "made"; ability: string; items: MadeResultItem[]; cloud: boolean }
  | { type: "setup"; card: NotReadyDetail }
  | { type: "pending"; message: string };

function parse(value: unknown): Record<string, unknown> | null {
  if (value && typeof value === "object" && !Array.isArray(value))
    return value as Record<string, unknown>;
  if (typeof value !== "string") return null;
  const t = value.trim();
  if (!t.startsWith("{")) return null;
  try {
    const v = JSON.parse(t);
    return v && typeof v === "object" && !Array.isArray(v) ? v : null;
  } catch {
    return null;
  }
}

/**
 * Recognise the ``make`` tool's answer by its SHAPE — a local model reaches
 * the tool directly or through ``okuro_tool_call``, a cloud assistant by its
 * MCP name; the payload is the same in every case.
 */
export function parseMadeResult(result: unknown): MadeResult | null {
  const r = parse(result);
  if (!r) return null;
  if (Array.isArray(r.made) && r.made.length > 0) {
    const items = (r.made as MadeResultItem[]).filter((it) => it && it.made_id && it.url);
    if (!items.length) return null;
    return { type: "made", ability: String(r.ability ?? ""), items, cloud: r.cloud === true };
  }
  if (r.needs_setup === true && typeof r.ability === "string") {
    return {
      type: "setup",
      card: {
        state: r.state as NotReadyDetail["state"],
        label: String(r.label ?? ""),
        message: (r.message as string | null) ?? null,
        ability: r.ability as AbilityId,
        name: String(r.name ?? r.ability),
        setup: (r.setup as NotReadyDetail["setup"]) ?? null,
      },
    };
  }
  if ((r.state === "waiting" || r.state === "running") && typeof r.ability === "string") {
    return { type: "pending", message: String(r.message ?? "Still working.") };
  }
  return null;
}

/** The request the call carried: direct ``make`` args, or wrapped in ``okuro_tool_call``. */
function requestOf(args: Record<string, unknown>): { words: string; quality: "quick" | "best" } {
  const inner = (args?.arguments as Record<string, unknown> | undefined) ?? args ?? {};
  return {
    words: String(inner.words ?? ""),
    quality: inner.quality === "best" ? "best" : "quick",
  };
}

export function MadeResultBlock({
  result,
  args,
}: {
  result: MadeResult;
  args: Record<string, unknown>;
}) {
  const [dismissed, setDismissed] = useState(false);
  const [queued, setQueued] = useState(false);
  const [shown, setShown] = useState(false);

  if (result.type === "pending") {
    return (
      <p className="text-sm text-fg-muted" data-testid="made-result-pending">
        {result.message}
      </p>
    );
  }

  if (result.type === "setup") {
    if (dismissed) return null;
    if (queued) {
      return (
        <p className="text-sm text-fg-muted" data-testid="made-result-queued">
          Your request waits in line. You get a notice when the piece is done.
        </p>
      );
    }
    return <SetupElement card={result.card} args={args} onNotNow={() => setDismissed(true)} onQueued={() => setQueued(true)} />;
  }

  const made = result.items.map((it) => ({ ...(it as unknown as MadeItem), id: it.made_id, text: it.text }));
  return (
    <div className="space-y-3" data-testid="made-result">
      {result.items.map((it, i) => (
        <MadeResultItemView key={it.made_id} it={it} item={made[i]!} cloud={result.cloud} onShow={() => setShown(true)} />
      ))}
      {shown && (
        <CompareLightbox open onOpenChange={(o) => !o && setShown(false)}
          title={made.length > 1 ? `${made.length} results side by side` : (made[0]?.name ?? "Result")}
          count={made.length}>
          {made.map((it, i) => (
            <LightboxCell key={it.id} index={i} label={it.name || `Result ${i + 1}`} item={it} />
          ))}
        </CompareLightbox>
      )}
    </div>
  );
}

/** One made result: the piece and its name; its functions are the session Dock's line at it. */
function MadeResultItemView({ it, item, cloud, onShow }: {
  it: MadeResultItem; item: MadeItem; cloud: boolean; onShow: () => void;
}) {
  const navigate = useNavigate();
  const key = `made:${it.made_id}`;
  // what Change offers is read from Made (the same item its card shows)
  const itemQ = useQuery({ queryKey: ["made", "item", it.made_id], queryFn: () => madeApi.get(it.made_id) });
  const full = itemQ.data;
  // the Module's own formats — the same read (and cache) as the Change entry's
  const formatsQ = useQuery({
    queryKey: ["make", "formats", it.made_id],
    queryFn: () => makeApi.formats(it.made_id),
    enabled: !!full?.has_recipe && !!full?.ability,
    retry: false,
  });
  const canChange = !!full && ((full.change_ways?.length ?? 0) > 0
    || (formatsQ.data?.formats ?? []).some((f) => formatOptions(f).length > 0));
  const [changing, setChanging] = useState(false);
  const [started, setStarted] = useState<StartedChange | null>(null);
  const input = madeToInput({ id: it.made_id, kind: it.kind, name: it.name, url: it.url });
  const member = "ui:chat.made-actions";
  const items: DockItem[] = [
    ...(canChange ? [{ id: "made:change", icon: WandSparkles, label: changing ? "Change — close the box" : "Change — say what should change",
      active: changing, member, onSelect: () => setChanging((c) => !c) }] : []),
    ...(input ? [{ id: "made:again", icon: Repeat2, label: "Use again — a new request in Make starts from it", member,
      onSelect: () => navigate(`/deliver/produce?view=make&use=${encodeURIComponent(it.made_id)}`) }] : []),
    { id: "made:open", icon: ExternalLink, label: "Open in Made", primary: true, member, onSelect: () => navigate(it.made_url) },
  ];
  const hosted = useSessionDockItems(key, items);
  return (
    // a named group: a picture keeps its own See-full-size button, which a widget role would swallow
    <div className="space-y-1.5" data-testid="made-result-item" data-made-id={it.made_id} {...(hosted ? dockRow(key, { shape: "group", label: it.name }) : {})}>
      {item.kind === "picture" ? (
        // A picture opens the run's results side by side in the lightbox (0299d57f) — and is picked.
        <button type="button" onClick={onShow} aria-label={`See ${it.name} full size`}
          className="block w-full cursor-zoom-in rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">
          <MadePreview item={item} />
        </button>
      ) : (
        <MadePreview item={item} />
      )}
      <p className="truncate text-xs text-fg-muted" title={it.name}>
        {it.name}
        {cloud ? " · made by your cloud assistant" : ""}
      </p>
      {changing && full && (
        <ChangeEntry item={full} startOpen onClose={() => setChanging(false)} onStarted={setStarted} />
      )}
      {started && full && (
        <BeforeAfterLightbox item={full} started={started} onClose={() => setStarted(null)} />
      )}
    </div>
  );
}

/**
 * The ability is not set up: the words of Make's one set-up card (wireframe 5.2) — what it adds,
 * its size and time, why not when it cannot — and its answers on the session Dock's line: Not now ·
 * (Free up space) · Set up <Ability> and make this. An ability that is "Not here" has only its
 * reason and Not now, never a set-up answer.
 */
function SetupElement({ card, args, onNotNow, onQueued }: {
  card: NotReadyDetail; args: Record<string, unknown>; onNotNow: () => void; onQueued: () => void;
}) {
  const navigate = useNavigate();
  const [busy, setBusy] = useState<string | null>(null);
  const key = `setup:${card.ability}:${useId()}`;
  const canAdd = card.state === "can_add";
  const looked = useSetupLookup(card.ability, canAdd);
  const offer = mergeOffer(card.setup, looked.data);
  const again = looked.data?.again ?? null;
  const canAgain = !!again && offer?.fits !== false;
  const can = !!offer?.can_setup || canAgain;
  const queue = async () => {
    const req = requestOf(args);
    try {
      const job = await makeApi.submit({ words: req.words, ability: card.ability, quality: req.quality });
      trackMakeJob(job);
      onQueued();
    } catch (e) {
      toast.error("Could not start this", { description: String(e) });
    }
  };
  const onSetup = async () => {
    if (canAgain && again) {
      if (await addAgainAbility(card.ability, again.engine, setBusy,
        (msg) => toast.error("Could not add it again", { description: msg }))) await queue();
      return;
    }
    if (await setUpAbility(card, setBusy, (msg) => toast.error(msg))) await queue();
  };
  const member = "ui:chat.made-actions";
  const items: DockItem[] = [
    { id: "setup:not-now", icon: X, label: "Not now", member, primary: !canAdd, disabled: !!busy, onSelect: onNotNow },
    ...(canAdd && offer?.fits === false ? [{ id: "setup:space", icon: HardDrive, label: "Free up space — what can go", member,
      disabled: !!busy, onSelect: () => navigate("/deliver/produce?view=abilities") }] : []),
    ...(canAdd ? [{ id: "setup:go", icon: Check, label: `Set up ${card.name} and make this`, primary: true, member,
      busy: !!busy, disabled: !can && !busy, detail: can ? undefined : offer?.note ?? undefined, onSelect: () => void onSetup() }] : []),
  ];
  const hosted = useSessionDockItems(key, items);
  return (
    // hosted, a named group (the Dock element); alone, the region it was
    <div data-testid="made-result-setup"
      {...(hosted ? dockRow(key, { shape: "group", label: canAdd ? `${card.name} set-up` : card.name })
        : { role: "region", "aria-label": canAdd ? `${card.name} set-up` : card.name })}
      className={canAdd ? "space-y-2 rounded-md border border-accent bg-surface-elevated p-4" : "space-y-2 rounded-md border border-border-subtle bg-surface-elevated p-4"}>
      {canAdd ? (
        <>
          <p className="type-lead text-fg">{card.name} is not set up on this computer yet.</p>
          {offer && <p className="type-body text-fg-muted">{setupLine(offer)}</p>}
          {busy && <p className="type-body text-fg-muted">{busy}</p>}
          {can ? (
            <p className="type-body text-fg-muted">Your request waits in line. You get a notice when the piece is done.</p>
          ) : (
            offer?.note && <p className="type-body text-fg-subtle">{offer.note}</p>
          )}
        </>
      ) : (
        <>
          <p className="type-lead text-fg">{card.name}</p>
          <ReadinessNote readiness={readinessOf(card)} name={card.name} />
        </>
      )}
    </div>
  );
}
