// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · Abilities (wireframe 5.3 + flow 4). One card per ability:
//   state dot, status line ("Ready · Quick and Best"), "Used by …" or its
//   plain line ("Talk instead of typing"), progress while Getting ready. Under
//   the grid the Space bar, split by ability on the disk downloads land on
//   ("Film 160 GB · Write 90 GB · … · other · 130 GB free") and "Free up space":
//   the ranked "what can go" list (unused engines first, never things you
//   made), each line with what it frees, what it costs and who uses it, one
//   Remove each (confirmed), and the optional 90-day setting (default off).
//   "<Ability> can get better" (p6) shows as a badge with one plain reason.
//   No model name is rendered here — engines are named by what they do.
//   "New for you" — the discovery page, capability first (./discovery, redesign
//   P3) — sits on top of the grid. Under the grid, "Not on Make yet"
//   (./draft-modules, owner 2026-11-04): draft Modules with a tested Recipe
//   version and the owner's confirmed "Make live". A card that is not ready
//   says the ONE readiness words (its status line) and offers its one fix
//   under the card (./readiness); a ready card with a model tested here
//   since says so in one soft line with Make it live… (readiness news).
// index: AbilitiesTab | AbilityCard | SpaceBar | FreeUpSpace | RemoveDialog
// AGENT_HEADER_END -->
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { SectionLabel } from "@/components/ui/section-label";
import { Switch } from "@/components/ui/switch";
import { toast } from "@/components/ui/toast";
import { toastError } from "@/lib/error-toast";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  abilitiesApi,
  dayLabel,
  engineLabel,
  gbText,
  lastUsedLabel,
  spaceLine,
  type AbilitiesOverview,
  type AbilityRow,
  type CleanupItem,
  type SpaceDisk,
  type UnusedModel,
} from "@/lib/abilities-api";
import type { AbilityId } from "@/lib/make-api";
import { TONE_DOT } from "@/lib/color-class";
import { roleOf } from "@/lib/status-vocabulary";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { Discovery } from "./discovery";
import { DraftModules } from "./draft-modules";
import { ReadinessFix, ReadinessNews } from "./readiness";
import { newsOf } from "@/lib/readiness";

/** Dot colour per state — status tokens, never inline colours. */
const DOT: Record<string, string> = {
  ready: "bg-success",
  getting_ready: "bg-warning",
  can_add: "bg-fg-subtle",
  not_here: "bg-error",
};

/** A card's dot: not ready = its readiness word through the ONE status
 *  vocabulary (tested and waiting for your go is a call to you, not a fault). */
function dotOf(a: AbilityRow): string {
  const r = a.readiness;
  if (r && r.state !== "ready") return TONE_DOT[roleOf(r.state)];
  return DOT[a.state] ?? "bg-fg-subtle";
}

/** Space bar segment shades (by rank, largest first), design tokens only. */
const SHADES = ["bg-fg", "bg-fg-secondary", "bg-fg-muted", "bg-fg-subtle", "bg-fg-faint", "bg-border-hover"];

export function useAbilitiesOverview() {
  return useQuery({
    queryKey: ["abilities", "overview"],
    queryFn: abilitiesApi.overview,
    refetchInterval: (q) =>
      (q.state.data?.abilities ?? []).some((a) => a.state === "getting_ready") ? 4000 : false,
  });
}

export function AbilitiesTab({ onOpen }: { onOpen: (id: AbilityId) => void }) {
  const q = useAbilitiesOverview();
  const [cleanup, setCleanup] = useState(false);
  // CO-PRESENCE: the button that opens "What can go" is a step of okuro's guide.
  const { ref: coFreeUpRef } = useCopresenceTarget("ui:produce.free-up", "Free up space");
  const data = q.data;

  if (q.isLoading || !data) {
    return (
      <div className="page-shell">
        <div className="h-40 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" />
      </div>
    );
  }
  const main = data.space.disks[0];
  return (
    <div className="page-shell space-y-8">
      <Discovery onOpen={onOpen} />
      {/* data-dock-element: dims while the Abilities Dock is at a model (component.dock) */}
      <section className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3" aria-label="Abilities" data-dock-element="">
        {data.abilities.map((a) => (
          <AbilityCard key={a.id} a={a} onOpen={() => onOpen(a.id)} />
        ))}
      </section>
      <DraftModules />

      {main && (
        <section className="space-y-3" aria-label="Space" data-dock-element="">
          <SectionLabel>Space</SectionLabel>
          <SpaceBar disk={main} />
          <div className="flex flex-wrap items-center gap-2">
            <SpaceLegend disk={main} />
            <span className="flex-1" />
            <Button ref={coFreeUpRef} variant="outline" size="sm" onClick={() => setCleanup((v) => !v)}>
              Free up space
            </Button>
          </div>
          {data.space.disks.slice(1).map((d) => (
            <OtherDisk key={d.mount} disk={d} />
          ))}
        </section>
      )}

      {cleanup && <FreeUpSpace data={data} />}
      <div aria-hidden="true" className="h-24" />
    </div>
  );
}

function AbilityCard({ a, onOpen }: { a: AbilityRow; onOpen: () => void }) {
  const second = a.used_by_line ?? a.tagline;
  // Speak and Listen keep their invitation even when something uses them (5.3).
  const hint = (a.id === "speak" || a.id === "listen") && a.used_by_line ? a.tagline : null;
  // the ONE readiness truth: the status line already says it (the server's
  // words); its one fix sits under the card — a button never nests in a button
  const fix = a.readiness && a.readiness.state !== "ready" && a.readiness.action ? a.readiness : null;
  return (
    <div className="min-w-0 rounded-md border border-border-subtle bg-surface-elevated transition-colors hover:border-border">
      <button
        type="button"
        onClick={onOpen}
        aria-label={`${a.name} — ${a.status_line}`}
        className="w-full min-w-0 space-y-2 rounded-md p-4 text-left"
      >
        <p className="text-base font-semibold text-fg">{a.name}</p>
        <p className="flex items-center gap-2 text-sm text-fg">
          <span aria-hidden="true" className={`size-2 shrink-0 rounded-full ${dotOf(a)}`} />
          <span className="min-w-0">{a.status_line}</span>
        </p>
        {a.state === "getting_ready" && a.progress != null && (
          <Progress value={Math.round(a.progress * 100)} className="h-1" />
        )}
        {!a.readiness && a.state === "not_here" && a.message && <p className="text-sm text-fg-muted">{a.message}</p>}
        {second && <p className="text-sm text-fg-muted">{second}</p>}
        {hint && <p className="text-sm text-accent">{hint}</p>}
        {a.better && (
          // "<Ability> can get better" (p6, B1): one plain reason, no model name.
          <div className="space-y-0.5">
            <span className="inline-flex rounded-sm border border-accent px-1.5 py-0.5 text-xs font-medium text-accent">
              {a.name} can get better
            </span>
            <p className="text-xs text-fg-muted">{a.better.reason}</p>
          </div>
        )}
      </button>
      {fix && (
        <div className="px-4 pb-4">
          <ReadinessFix readiness={fix} name={a.name} size="xs" />
        </div>
      )}
      {newsOf(a.readiness) && (
        // ready, and a model tested here since waits for your go
        <ReadinessNews readiness={a.readiness} name={a.name} size="xs" className="px-4 pb-4" />
      )}
    </div>
  );
}

function SpaceBar({ disk }: { disk: SpaceDisk }) {
  const total = disk.total_gb ?? 0;
  if (!total) return null;
  const segs = [...disk.abilities].filter((a) => a.gb >= 0.05).sort((x, y) => y.gb - x.gb);
  return (
    <div
      className="flex h-3 w-full overflow-hidden rounded-sm bg-surface-subtle"
      role="img"
      aria-label={`${spaceLine(disk).parts.join(", ")}, ${spaceLine(disk).free}`}
    >
      {segs.map((s, i) => (
        <span
          key={s.id}
          title={`${s.name} ${gbText(s.gb)}`}
          className={SHADES[Math.min(i, SHADES.length - 1)]}
          style={{ width: `${(s.gb / total) * 100}%` }}
        />
      ))}
      {disk.other_tools_gb != null ? (
        <>
          <span title={`other tools ${gbText(disk.other_tools_gb)}`} className="bg-border"
                style={{ width: `${(disk.other_tools_gb / total) * 100}%` }} />
          <span title={`no known use ${gbText(disk.unused_gb ?? 0)}`} className="bg-warning"
                style={{ width: `${((disk.unused_gb ?? 0) / total) * 100}%` }} />
          <span title={`in recycle bin ${gbText(disk.recycle_gb ?? 0)} — not free until emptied`}
                className="bg-error"
                style={{ width: `${((disk.recycle_gb ?? 0) / total) * 100}%` }} />
          <span title={`other files ${gbText(disk.other_files_gb ?? 0)}`} className="bg-border-subtle"
                style={{ width: `${((disk.other_files_gb ?? 0) / total) * 100}%` }} />
        </>
      ) : disk.other_gb != null && (
        <span
          title={`other ${gbText(disk.other_gb)}`}
          className="bg-border"
          style={{ width: `${(disk.other_gb / total) * 100}%` }}
        />
      )}
    </div>
  );
}

function SpaceLegend({ disk }: { disk: SpaceDisk }) {
  const { parts, free } = spaceLine(disk);
  return (
    <div className="space-y-1">
      <p className="text-sm text-fg-muted">
        {parts.join(" · ")} · <b className="font-semibold text-fg">{free}</b>
      </p>
      {!!disk.recycle_gb && (
        <p className="text-xs text-warning">
          The {gbText(disk.recycle_gb)} in the recycle bin are not free yet — they are freed when the
          bin is emptied.
        </p>
      )}
    </div>
  );
}

function OtherDisk({ disk }: { disk: SpaceDisk }) {
  const { parts, free } = spaceLine({ ...disk, other_gb: null, other_tools_gb: undefined });
  if (!parts.length) return null;
  return (
    <p className="text-xs text-fg-subtle">
      Also on {disk.mount}: {parts.join(" · ")} · {free}
    </p>
  );
}

function FreeUpSpace({ data }: { data: AbilitiesOverview }) {
  const qc = useQueryClient();
  const [confirm, setConfirm] = useState<CleanupItem | null>(null);
  const goods = new Map<string, string[]>();
  for (const a of data.abilities) for (const e of a.details.engines) goods.set(e.id, e.good_at);
  const setting = useMutation({
    mutationFn: abilitiesApi.setAutoRemove,
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["abilities"] }),
    onError: (e: unknown) => toastError("Could not save this", e),
  });
  // CO-PRESENCE: the list, and its Remove buttons as a group (never pressed by okuro).
  const { ref: coCanGoRef } = useCopresenceTarget("ui:produce.what-can-go", "What can go");
  const { ref: coRemoveRef } = useCopresenceTarget("ui:produce.remove", "Remove a model");
  return (
    <section ref={coCanGoRef} className="space-y-3" aria-label="What can go" data-dock-element="">
      <SectionLabel>What can go</SectionLabel>
      {data.cleanup.items.length === 0 ? (
        <p className="text-sm text-fg-muted">Nothing okuro added can go without a cost right now.</p>
      ) : (
        <ul ref={coRemoveRef} data-okuro-members="button" className="space-y-2">
          {data.cleanup.items.map((r) => (
            <li
              key={r.engine}
              className="flex flex-wrap items-center gap-3 rounded-md border border-border-subtle bg-surface-subtle px-3 py-2"
            >
              <div className="min-w-0 flex-1 space-y-0.5">
                <p className="text-sm text-fg">
                  {engineLabel(r.ability_name, goods.get(r.engine))} · frees {gbText(r.frees_gb)}
                </p>
                <p className="text-xs text-fg-muted">
                  {r.last_used ? `Last used ${lastUsedLabel(r.last_used)}` : "No use recorded"} · {r.cost}
                </p>
                {r.uses && <p className="text-xs text-warning">{r.uses}</p>}
              </div>
              <Button variant="outline" size="sm" onClick={() => setConfirm(r)}
                data-okuro-value={engineLabel(r.ability_name, goods.get(r.engine))}
                data-okuro-detail={`frees ${gbText(r.frees_gb)}`}>
                Remove
              </Button>
            </li>
          ))}
        </ul>
      )}
      {data.cleanup.kept_gb > 0 && (
        <p className="text-xs text-fg-subtle">
          {gbText(data.cleanup.kept_gb)} were on this computer before okuro used them. okuro never
          deletes those, and never anything you made.
        </p>
      )}
      <OtherTools disk={data.space.disks[0]} />
      <NotUsed disk={data.space.disks[0]} />
      <RecycleBinSection />
      <label className="flex items-center gap-3 text-sm text-fg">
        <Switch
          checked={data.settings.auto_remove}
          onCheckedChange={(v: boolean) => setting.mutate(v)}
          aria-label={data.settings.auto_remove_text}
        />
        <span>{data.settings.auto_remove_text}</span>
      </label>
      {confirm && (
        <RemoveDialog
          title={engineLabel(confirm.ability_name, goods.get(confirm.engine))}
          engine={confirm.engine}
          frees={confirm.frees_gb}
          cost={confirm.cost}
          uses={confirm.uses}
          onClose={() => setConfirm(null)}
        />
      )}
    </section>
  );
}

/** "Used by other tools" — named by tool, never offered for removal. */
function OtherTools({ disk }: { disk: SpaceDisk | undefined }) {
  const tools = (disk?.tools ?? []).filter((t) => t.gb >= 0.05);
  if (!tools.length) return null;
  return (
    <div className="space-y-1" aria-label="Used by other tools">
      <p className="text-sm text-fg">Used by other tools · {gbText(disk?.other_tools_gb ?? 0)}</p>
      <p className="text-xs text-fg-muted">
        {tools.map((t) => `${t.name} ${gbText(t.gb)}`).join(" · ")}
      </p>
      <p className="text-xs text-fg-subtle">okuro never deletes what other tools use.</p>
    </div>
  );
}

/** "No known use found" — largest first; each can go to the recycle bin (one confirmation). */
function NotUsed({ disk }: { disk: SpaceDisk | undefined }) {
  const [confirm, setConfirm] = useState<UnusedModel | null>(null);
  const items = disk?.unused ?? [];
  if (disk?.unused_gb == null) return null;
  return (
    <div className="space-y-2" aria-label="No known use found">
      <p className="text-sm text-fg">No known use found · {gbText(disk.unused_gb)}</p>
      <p className="text-xs text-fg-subtle">
        No tool on this computer names these, okuro does not use them, and no program read them in
        the last 30 days. A program can still find a file on its own, so nothing is deleted here:
        a model you move goes to the recycle bin, and you can put it back for 30 days.
      </p>
      {items.length === 0 ? (
        <p className="text-sm text-fg-muted">Nothing here.</p>
      ) : (
        // File names live in a fold, like engine names (B4/X1): they are the
        // files themselves, and only an expert needs to read them.
        <details className="rounded-md border border-border-subtle bg-surface-subtle p-3">
        <summary className="cursor-pointer text-sm text-fg">
          Show the {items.length} {items.length === 1 ? "file" : "files"} <span className="text-fg-subtle">(for experts)</span>
        </summary>
        <ul className="mt-3 space-y-2">
          {items.slice(0, 50).map((u) => (
            <li key={u.unit_id}
                className="flex flex-wrap items-center gap-3 rounded-md border border-border-subtle bg-surface-subtle px-3 py-2">
              <div className="min-w-0 flex-1 space-y-0.5">
                <p className="truncate text-sm text-fg" title={u.path}>{u.name} · {gbText(u.gb)}</p>
                <p className="truncate text-xs text-fg-muted" title={u.path}>{u.path}</p>
              </div>
              <Button variant="outline" size="sm" onClick={() => setConfirm(u)}>
                Move to recycle bin
              </Button>
            </li>
          ))}
        </ul>
        </details>
      )}
      {confirm && <MoveToBinDialog item={confirm} onClose={() => setConfirm(null)} />}
    </div>
  );
}

function MoveToBinDialog({ item, onClose }: { item: UnusedModel; onClose: () => void }) {
  const qc = useQueryClient();
  const move = useMutation({
    mutationFn: () => abilitiesApi.removeUnused(item.unit_id),
    onSuccess: (r) => {
      toast.success(`Moved to the recycle bin · ${gbText(r.in_bin_gb)}`, {
        description: "Put it back within 30 days if something needs it.",
      });
      void qc.invalidateQueries({ queryKey: ["abilities"] });
      onClose();
    },
    onError: (e: unknown) => toastError("Not moved", e),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Move {item.name} to the recycle bin?</DialogTitle>
          <DialogDescription>
            Nothing is deleted now. You can put it back to the same place for 30 days; after that
            okuro deletes it. Its {gbText(item.gb)} become free only when the bin is emptied.
          </DialogDescription>
        </DialogHeader>
        <p className="break-all text-xs text-fg-muted">{item.path}</p>
        <p className="text-sm text-fg-muted">
          okuro checks again right before it moves it: if any tool uses it by then, nothing is moved.
        </p>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Keep it here</Button>
          <Button onClick={() => move.mutate()} disabled={move.isPending}>
            {move.isPending ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
            Move to recycle bin
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** okuro's recycle bin: Put back (exact place) · Empty now (its own confirmation). */
function RecycleBinSection() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["abilities", "recycle"], queryFn: abilitiesApi.recycle });
  const [emptying, setEmptying] = useState(false);
  const back = useMutation({
    mutationFn: (id: string) => abilitiesApi.putBack(id),
    onSuccess: (r) => {
      toast.success("Put back", { description: r.path });
      void qc.invalidateQueries({ queryKey: ["abilities"] });
    },
    onError: (e: unknown) => toastError("Not put back", e),
  });
  const empty = useMutation({
    mutationFn: abilitiesApi.emptyBin,
    onSuccess: (r) => {
      toast.success(`Recycle bin emptied · ${gbText(r.freed_gb)} free now`);
      void qc.invalidateQueries({ queryKey: ["abilities"] });
      setEmptying(false);
    },
    onError: (e: unknown) => toastError("Not emptied", e),
  });
  const bin = q.data;
  if (!bin || bin.items.length === 0) return null;
  return (
    <div className="space-y-2" aria-label="Recycle bin">
      <p className="text-sm text-fg">In the recycle bin · {gbText(bin.gb)}</p>
      <p className="text-xs text-warning">
        These files still take up space. It becomes free when the bin is emptied — by you, or
        automatically {bin.keep_days} days after each was moved.
      </p>
      <ul className="space-y-2">
        {bin.items.map((e) => (
          <li key={e.id}
              className="flex flex-wrap items-center gap-3 rounded-md border border-border-subtle bg-surface-subtle px-3 py-2">
            <div className="min-w-0 flex-1 space-y-0.5">
              <p className="truncate text-sm text-fg">{e.name} · {gbText(e.gb)}</p>
              <p className="text-xs text-fg-muted">Deleted for good on {dayLabel(new Date(e.expires_at * 1000).toISOString())}</p>
            </div>
            <Button variant="outline" size="sm" disabled={back.isPending} onClick={() => back.mutate(e.id)}>
              Put back
            </Button>
          </li>
        ))}
      </ul>
      <Button variant="outline" size="sm" onClick={() => setEmptying(true)}>Empty now</Button>
      {emptying && (
        <Dialog open onOpenChange={(o) => !o && setEmptying(false)}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>Empty the recycle bin?</DialogTitle>
              <DialogDescription>
                This deletes {bin.items.length} {bin.items.length === 1 ? "model" : "models"} for good
                and frees {gbText(bin.gb)}. They cannot be put back afterwards.
              </DialogDescription>
            </DialogHeader>
            <DialogFooter>
              <Button variant="outline" onClick={() => setEmptying(false)}>Keep them</Button>
              <Button onClick={() => empty.mutate()} disabled={empty.isPending}>
                {empty.isPending ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
                Delete for good
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </div>
  );
}

/** The one confirmation a removal needs: what it frees, what it costs, who notices. */
export function RemoveDialog({
  title,
  engine,
  frees,
  cost,
  uses,
  onClose,
}: {
  title: string;
  engine: string;
  frees: number | undefined;
  cost: string | null;
  uses: string | null;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  // CO-PRESENCE: the confirm is the user's — the guide only points at it.
  const { ref: coConfirmRef } = useCopresenceTarget("ui:produce.remove-confirm", "Remove");
  const remove = useMutation({
    mutationFn: () => abilitiesApi.remove(engine),
    onSuccess: (r) => {
      toast.success(`Removed · frees ${gbText(r.frees_gb)}`, {
        description: "It stays listed, so you can add it again.",
      });
      void qc.invalidateQueries({ queryKey: ["abilities"] });
      void qc.invalidateQueries({ queryKey: ["make", "state"] });
      onClose();
    },
    onError: (e: unknown) => toastError("Not removed", e),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Remove {title}?</DialogTitle>
          <DialogDescription>
            Frees {gbText(frees ?? 0)}. {cost}
          </DialogDescription>
        </DialogHeader>
        {uses && <p className="text-sm text-warning">{uses}</p>}
        <p className="text-sm text-fg-muted">It stays listed as “Can add again”. Nothing you made is touched.</p>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Keep it
          </Button>
          <Button ref={coConfirmRef} onClick={() => remove.mutate()} disabled={remove.isPending}>
            {remove.isPending ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
            Remove
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
