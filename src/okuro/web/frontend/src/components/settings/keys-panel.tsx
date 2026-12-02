import { useState } from "react";
import { Link } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ExternalLink,
  FlaskConical,
  Loader2,
  Lock,
  Trash2,
  Unlock,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { EmptyState } from "@/components/ui/empty-state";
import { StatusBadge } from "@/components/ui/status-badge";
import { Switch } from "@/components/ui/switch";
import { toast } from "@/components/ui/toast";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { formatAge } from "@/lib/format";
import { keyringApi } from "@/lib/keyring-api";
import {
  keysApi,
  type KeyCategory,
  type KeyRow,
  type KeysResponse,
  type KeyTest,
} from "@/lib/keys-api";
import { websearchApi, type SearxngStatus } from "@/lib/websearch-api";
import { SearxngRow } from "./searxng-row";

/**
 * KeysPanel — the SEMANTIC key interface (Settings › Keys, onboarding › Keys).
 *
 * Everything shown comes from GET /api/keys, i.e. from the backend key
 * catalog: groups, labels, what each key unlocks, where to get it, which
 * keys matter on this edition. This component declares no provider list.
 *
 * The raw Keyring tab stays the technical view (any name, reveal, edit).
 * This one writes only catalog keys, under their canonical names, and never
 * receives a value back.
 *
 * variant="settings"   — header, edition line, "not relevant" toggle
 * variant="onboarding" — relevant keys only, no chrome (the wizard page
 *                        supplies the question + Skip)
 */

type Variant = "settings" | "onboarding";

export const KEYS_QUERY_KEY = ["keys"] as const;
export const SEARXNG_QUERY_KEY = ["websearch", "searxng"] as const;

/** The one category whose keyless fallback is a service okuro can install. */
const WEB_SEARCH = "web_search";

type Tone = "success" | "warning" | "error" | "neutral" | "accent";

function stateBadge(row: KeyRow, edition: string): { tone: Tone; label: string } {
  switch (row.state) {
    case "set":
      return { tone: "success", label: "set" };
    case "invalid":
      return { tone: "error", label: "invalid" };
    case "not_relevant":
      return { tone: "neutral", label: `not used on ${edition}` };
    default:
      return row.necessity === "required"
        ? { tone: "warning", label: "missing" }
        : { tone: "neutral", label: "missing" };
  }
}

function testTone(t: KeyTest): string {
  if (t.status === "valid") return "text-success";
  if (t.status === "invalid") return "text-error";
  if (t.status === "error") return "text-warning";
  return "text-tertiary";
}

function errText(e: unknown): string {
  return e instanceof Error ? e.message : "unknown error";
}

// ── Keyring gate ─────────────────────────────────────────────────────

function KeyringGate({
  keyring,
  variant,
  onUnlocked,
}: {
  keyring: KeysResponse["keyring"];
  variant: Variant;
  onUnlocked: () => void;
}) {
  const [password, setPassword] = useState("");
  const unlock = useMutation({
    mutationFn: () => keyringApi.unlock(password),
    onSuccess: () => {
      setPassword("");
      toast.success("Keyring unlocked");
      onUnlocked();
    },
    onError: (e) => toast.error("Unlock failed", { description: errText(e) }),
  });

  if (!keyring.initialized) {
    return (
      <div className="rounded border border-border bg-warning-subtle p-3 text-2xs text-warning">
        The keyring vault does not exist yet.{" "}
        {variant === "settings" ? (
          <Link to="/system/settings?tab=keyring" className="underline">
            Create it in Settings › Keyring
          </Link>
        ) : (
          "Go back one step to create it, or skip for now."
        )}
      </div>
    );
  }
  if (keyring.unlocked) return null;
  return (
    <div
      data-testid="keys-unlock"
      className="flex flex-wrap items-center gap-3 rounded border border-border bg-surface-elevated p-3"
    >
      <Lock className="h-3.5 w-3.5 text-tertiary" />
      <span className="text-2xs text-fg-muted">
        Unlock the keyring to add, test or remove keys.
      </span>
      <Input
        type="password"
        value={password}
        onChange={(e) => setPassword(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && password && !unlock.isPending) unlock.mutate();
        }}
        placeholder="Master password"
        autoComplete="current-password"
        aria-label="Master password"
        className="max-w-56"
      />
      <Button size="sm" onClick={() => unlock.mutate()} disabled={!password || unlock.isPending}>
        {unlock.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Unlock className="h-3.5 w-3.5" />}
        Unlock
      </Button>
    </div>
  );
}

// ── One key ──────────────────────────────────────────────────────────

function KeyRowView({
  row,
  edition,
  unlocked,
  onChanged,
  onRemoveRequest,
}: {
  row: KeyRow;
  edition: string;
  unlocked: boolean;
  onChanged: () => void;
  onRemoveRequest: (row: KeyRow) => void;
}) {
  const [value, setValue] = useState("");
  const badge = stateBadge(row, edition);

  const save = useMutation({
    mutationFn: () => keysApi.save(row.id, value),
    onSuccess: () => {
      setValue("");
      toast.success(`${row.label} saved`);
      onChanged();
    },
    onError: (e) => toast.error("Save failed", { description: errText(e) }),
  });

  const test = useMutation({
    mutationFn: () => keysApi.test(row.id),
    onSuccess: (res) => {
      const r = res.result;
      if (r.status === "valid") toast.success(`${row.label}: key works`);
      else toast.error(`${row.label}: ${r.detail}`);
      onChanged();
    },
    onError: (e) => toast.error("Test failed", { description: errText(e) }),
  });

  return (
    <li
      data-testid={`key-${row.id}`}
      data-state={row.state}
      className="space-y-2 border-b border-border py-3 last:border-b-0"
    >
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="text-sm font-medium text-fg">{row.label}</span>
        <StatusBadge tone={badge.tone} label={badge.label} showDot />
        <StatusBadge
          tone={row.necessity === "required" ? "accent" : "neutral"}
          label={row.necessity}
        />
        {row.source_kind === "alias" && (
          <span className="text-2xs text-tertiary">
            read from legacy name <span className="font-mono">{row.source}</span>
          </span>
        )}
      </div>

      <p className="text-2xs text-fg-muted">{row.unlocks}</p>

      {/* Links are text-fg + underline, not text-accent: the accent token is a
          FILL colour in some kits (measured #000000 on a near-black surface
          in the active kit, 2026-09-22), so accent-coloured text can vanish. */}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-2xs">
        {row.get_url && (
          <a
            href={row.get_url}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 text-fg underline underline-offset-2 hover:text-fg-muted"
          >
            Get a key
            <ExternalLink className="h-3 w-3" />
          </a>
        )}
        {row.docs_url && row.docs_url !== row.get_url && (
          <a
            href={row.docs_url}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 text-tertiary hover:text-fg"
          >
            Docs
            <ExternalLink className="h-3 w-3" />
          </a>
        )}
        {row.cost && <span className="text-tertiary">{row.cost}</span>}
      </div>

      {row.get_hint && <p className="text-2xs text-tertiary">{row.get_hint}</p>}

      {row.test && row.test.status !== "missing" && (
        <p className={`text-2xs ${testTone(row.test)}`}>
          Tested {formatAge(row.test.tested_at)} — {row.test.detail}
        </p>
      )}

      {row.managed_by ? (
        <Link
          to={row.managed_by.route}
          className="inline-block text-2xs text-fg underline underline-offset-2 hover:text-fg-muted"
        >
          Manage in {row.managed_by.label}
        </Link>
      ) : unlocked ? (
        <div className="flex flex-wrap items-center gap-2">
          <Input
            type="password"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && value.trim() && !save.isPending) save.mutate();
            }}
            placeholder={row.set ? "Paste a new key to replace" : "Paste key"}
            aria-label={`${row.label} key`}
            autoComplete="off"
            className="max-w-80 font-mono"
          />
          <Button size="sm" onClick={() => save.mutate()} disabled={!value.trim() || save.isPending}>
            {save.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
            Save
          </Button>
          {row.probe && row.set && (
            <Button
              size="sm"
              variant="outline"
              onClick={() => test.mutate()}
              disabled={test.isPending}
              title={row.probe.billable ?? "Free check against the provider"}
            >
              {test.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <FlaskConical className="h-3.5 w-3.5" />
              )}
              Test
            </Button>
          )}
          {row.set && (
            <Button
              size="sm"
              variant="ghost"
              onClick={() => onRemoveRequest(row)}
              aria-label={`Remove ${row.label}`}
            >
              <Trash2 className="h-3.5 w-3.5" />
              Remove
            </Button>
          )}
          {row.probe?.billable && row.set && (
            <span className="text-2xs text-tertiary">Test: {row.probe.billable}</span>
          )}
        </div>
      ) : null}
    </li>
  );
}

// ── One category ─────────────────────────────────────────────────────

function CategoryGroup({
  category,
  rows,
  byId,
  fallbackReady = true,
  children,
}: {
  category: KeyCategory;
  rows: KeyRow[];
  byId: Map<string, KeyRow>;
  /** false = the fallback is not installed, so nothing answers yet. */
  fallbackReady?: boolean;
  children: React.ReactNode;
}) {
  const active = category.active ? byId.get(category.active) : undefined;
  const chain = rows.length > 1 && category.fallback;
  const using = active
    ? `Using ${active.label}.`
    : fallbackReady
      ? `Using ${category.fallback}.`
      : `Nothing set up yet — add a key, or install ${category.fallback} below.`;
  return (
    <section
      data-testid={`key-group-${category.id}`}
      className="rounded border border-border bg-surface-elevated px-4 pt-3"
    >
      <header className="space-y-1 pb-1">
        <h3 className="text-sm font-semibold text-fg">{category.label}</h3>
        {category.description && (
          <p className="text-2xs text-tertiary">{category.description}</p>
        )}
        {chain && (
          <p className="text-2xs text-fg-muted">
            Order: {rows.map((r) => r.label).join(" → ")} → {category.fallback}.{" "}
            {using}
          </p>
        )}
      </header>
      <ul>{children}</ul>
    </section>
  );
}

// ── Panel ────────────────────────────────────────────────────────────

export function KeysPanel({ variant = "settings" }: { variant?: Variant }) {
  const qc = useQueryClient();
  const [showAll, setShowAll] = useState(false);
  const [pendingRemove, setPendingRemove] = useState<KeyRow | null>(null);

  const q = useQuery({ queryKey: KEYS_QUERY_KEY, queryFn: keysApi.list });
  // The web-search group ends in the bundled SearXNG row. Its status is only
  // fetched when that group can show (not on editions where it is hidden),
  // and polled while an install job runs.
  const webSearchShown = Boolean(
    q.data?.keys.some(
      (k) => k.category === WEB_SEARCH && (k.relevant || (variant === "settings" && showAll)),
    ),
  );
  const sx = useQuery({
    queryKey: SEARXNG_QUERY_KEY,
    queryFn: websearchApi.status,
    enabled: webSearchShown,
    refetchInterval: (query) =>
      (query.state.data as SearxngStatus | undefined)?.job.state === "running" ? 1500 : false,
  });

  const refresh = () => {
    qc.invalidateQueries({ queryKey: KEYS_QUERY_KEY });
    qc.invalidateQueries({ queryKey: ["keyring"] });
  };
  const refreshSearxng = () => qc.invalidateQueries({ queryKey: SEARXNG_QUERY_KEY });

  const remove = useMutation({
    mutationFn: (id: string) => keysApi.remove(id),
    onSuccess: (res) => {
      toast.success(`Removed ${res.removed.join(", ")}`);
      refresh();
    },
    onError: (e) => toast.error("Remove failed", { description: errText(e) }),
  });

  if (q.isLoading) {
    return (
      <div className="flex items-center gap-2 text-sm text-tertiary">
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
        Loading keys…
      </div>
    );
  }
  if (q.isError || !q.data) {
    return <EmptyState title="Could not load keys" description={errText(q.error)} />;
  }

  const data = q.data;
  const byId = new Map(data.keys.map((k) => [k.id, k]));
  const hidden = data.keys.filter((k) => !k.relevant).length;
  const includeAll = variant === "settings" && showAll;
  const visible = data.keys.filter((k) => k.relevant || includeAll);
  const unlocked = data.keyring.initialized && data.keyring.unlocked;

  const groups = data.categories
    .map((c) => ({
      category: c,
      rows: visible.filter((k) => k.category === c.id).sort((a, b) => a.order - b.order),
    }))
    .filter((g) => g.rows.length > 0);

  return (
    <div className="space-y-4" data-testid="keys-panel">
      {variant === "settings" && (
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <h2 className="text-sm font-semibold text-fg">Keys</h2>
            <p className="mt-1 max-w-xl text-2xs text-tertiary">
              API keys okuro can use on this machine — what each unlocks and
              where to get it. Stored encrypted in the keyring; Settings ›
              Keyring is the raw view.
            </p>
            <p className="mt-1 text-2xs text-fg-muted" data-testid="keys-edition">
              Edition: {data.edition} · local models {data.local_inference ? "on" : "off"}
            </p>
          </div>
          {hidden > 0 && (
            <label className="flex items-center gap-2 text-2xs text-fg-muted">
              <Switch
                size="sm"
                checked={showAll}
                onCheckedChange={setShowAll}
                aria-label="Show keys not used on this edition"
              />
              Show {hidden} not used on {data.edition}
            </label>
          )}
        </div>
      )}

      <KeyringGate keyring={data.keyring} variant={variant} onUnlocked={refresh} />

      {groups.length === 0 ? (
        <EmptyState
          title="No keys to set up"
          description="Nothing in the key catalog applies to this edition."
        />
      ) : (
        groups.map((g) => (
          <CategoryGroup
            key={g.category.id}
            category={g.category}
            rows={g.rows}
            byId={byId}
            fallbackReady={g.category.id !== WEB_SEARCH || !sx.data || sx.data.installed}
          >
            {g.rows.map((row) => (
              <KeyRowView
                key={row.id}
                row={row}
                edition={data.edition}
                unlocked={unlocked}
                onChanged={refresh}
                onRemoveRequest={setPendingRemove}
              />
            ))}
            {g.category.id === WEB_SEARCH && sx.data && (
              <SearxngRow status={sx.data} onChanged={refreshSearxng} />
            )}
          </CategoryGroup>
        ))
      )}

      <Dialog open={pendingRemove !== null} onOpenChange={(v) => !v && setPendingRemove(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Remove {pendingRemove?.label}?</DialogTitle>
            <DialogDescription>
              {pendingRemove ? (
                <>
                  Deletes{" "}
                  <span className="font-mono">
                    {[pendingRemove.source, ...pendingRemove.duplicates].filter(Boolean).join(", ")}
                  </span>{" "}
                  from the keyring. This turns off: {pendingRemove.unlocks}
                </>
              ) : null}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" size="sm" onClick={() => setPendingRemove(null)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              size="sm"
              onClick={() => {
                if (pendingRemove) remove.mutate(pendingRemove.id);
                setPendingRemove(null);
              }}
            >
              Remove
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
