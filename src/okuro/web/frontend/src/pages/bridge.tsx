import { useMemo, useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2, Play, RefreshCw, Zap } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { SectionLabel } from "@/components/ui/section-label";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { EmptyState } from "@/components/ui/empty-state";
import { StatusBadge } from "@/components/ui/status-badge";
import { FieldLabel } from "@/components/ui/form-primitives";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { toast } from "@/components/ui/toast";
import { toastError } from "@/lib/error-toast";
import { fetchFeatures, setFeature } from "@/lib/features-api";
import { usePaneInterval } from "@/lib/pane-active";
import { cn } from "@/lib/utils";
import { useSectionTitle } from "@/shell/components/PageTitle";
import {
  bridgeApi,
  type ProviderStatus,
  type InvokeResponse,
} from "@/lib/bridge-api";
import { quotaApi } from "@/lib/quota-api";
import { BudgetPanel } from "@/components/bridge/budget-panel";

/**
 * /bridge — surfaces the okuro.bridge subsystem.
 *
 * Three zones:
 *  1) Provider status grid — one card per CLI (claude/cursor/codex/gemini/local)
 *  2) Capability routing table — which capability goes to which provider
 *  3) Try-it-out — send a short prompt, see which provider handled it
 *
 * Every LLM-dependent feature in okuro routes through bridge_invoke.
 * A green dot here means the CLI is installed + on PATH. Red means the
 * binary isn't resolvable — the feature will surface the error inline
 * in this page's try-it-out rather than silently breaking elsewhere.
 */

const ANY_VALUE = "__any__";

export function BridgePage() {
  // CO-PRESENCE: the sections okuro's guide reads out, one by one.
  const { ref: coBudgetRef } = useCopresenceTarget("ui:bridge.budget", "Budget");
  const { ref: coProvidersRef } = useCopresenceTarget("ui:bridge.providers", "Providers");
  const { ref: coRoutingRef } = useCopresenceTarget("ui:bridge.routing", "Routing");
  const {
    data: status,
    refetch: refetchStatus,
    isLoading,
    isFetching,
  } = useQuery({
    queryKey: ["bridge", "status"],
    queryFn: () => bridgeApi.status(),
    // The shell keeps ONE leaf per topic mounted — five panes counted live on
    // this route — so a bare interval polls while the pane is off screen.
    refetchInterval: usePaneInterval(15_000),
  });

  const { data: routing } = useQuery({
    queryKey: ["bridge", "providers"],
    queryFn: () => bridgeApi.providers(),
  });

  const { data: usage } = useQuery({
    queryKey: ["bridge", "usage", "week"],
    queryFn: () => bridgeApi.usage("week"),
  });

  // The daemon polls the providers every 5 min; the page re-reads that
  // store, it never polls the providers itself.
  const { data: quota } = useQuery({
    queryKey: ["quota", "now"],
    queryFn: () => quotaApi.now(),
    refetchInterval: usePaneInterval(60_000),
  });
  const { data: quotaHistory } = useQuery({
    queryKey: ["quota", "history"],
    queryFn: () => quotaApi.history(168),
    refetchInterval: usePaneInterval(300_000),
  });

  /* REFRESH IS THE LEAF'S ONE CHROME ACTION, so it goes to the plate. */
  const header = useMemo(
    () => ({
      actions: (
        <Button
          variant="ghost"
          size="sm"
          onClick={() => refetchStatus()}
          disabled={isFetching}
          aria-label="Refresh bridge status"
        >
          <RefreshCw className={cn(isFetching && "animate-spin")} aria-hidden="true" />
        </Button>
      ),
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [isFetching, refetchStatus],
  );
  useSectionTitle(header);

  return (
    <div className="page-shell space-y-10">
      {/* R1 (86b8f1f0) — THE LEAF TITLE IS THE SHELL'S. `TopicBar` renders
          `<h1 class="c-title">Bridge</h1>` above this pane, so the page's own
          PageHeader h1 is gone; it was a 28px title stacked 88px under the
          shell's 32px one, the same rank twice before any content. The
          subtitle survives as the first content line — this page is a router
          diagnostic and the sentence is the only place it says so — and
          Refresh keeps the trailing edge of the same row, where the header had
          it. The shape SERVICES, MODELS and STUDIO landed. `text-fg-muted`
          rather than `PageHeader`'s `text-tertiary` (kit todo c581c9b2). */}
      {/* REFRESH IS ON THE PLATE NOW — see the memo above — so the row that
          held it beside the sentence is gone with it. */}
      <p className="type-small text-fg-muted">
        LLM router — which provider handles each type of request.
      </p>

      <section ref={coBudgetRef} className="space-y-3" aria-label="Subscription budget">
        <div className="flex items-center justify-between">
          <SectionLabel>Budget</SectionLabel>
          <span className="text-2xs text-tertiary">plan windows · used and reset</span>
        </div>
        {quota && (
          <BudgetPanel
            providers={quota.providers}
            series={quotaHistory?.series ?? []}
            now={quota.at}
          />
        )}
      </section>

      <section ref={coProvidersRef} className="space-y-3">
        <div className="flex items-center justify-between">
          <SectionLabel>Providers</SectionLabel>
          <span className="text-2xs text-tertiary">
            {status
              ? `${status.available}/${status.total} available`
              : isLoading
                ? "loading…"
                : "—"}
          </span>
        </div>
        {!status && isLoading ? (
          <div className="grid grid-cols-1 gap-3 @2xl:grid-cols-2 @4xl:grid-cols-4">
            {[0, 1, 2, 3].map((i) => (
              <div
                key={i}
                className="h-28 animate-pulse rounded-md border border-border-subtle bg-surface-elevated"
              />
            ))}
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 @2xl:grid-cols-2 @4xl:grid-cols-4">
            {(status?.providers ?? []).map((p) => (
              <ProviderCard
                key={p.id}
                provider={p}
                invocations={usage?.by_provider?.[p.id]?.count}
              />
            ))}
          </div>
        )}
      </section>

      <section ref={coRoutingRef} className="space-y-3">
        <SectionLabel>Routing</SectionLabel>
        {routing && Object.keys(routing.routing).length > 0 ? (
          <div className="overflow-hidden rounded-md border border-border-subtle">
            <table className="w-full text-sm">
              <thead className="bg-surface-subtle text-2xs case-label tracking-wider text-tertiary">
                <tr>
                  <th className="px-3 py-2 text-left">Capability</th>
                  <th className="px-3 py-2 text-left">Provider</th>
                  <th className="px-3 py-2 text-left">Status</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(routing.routing).map(([cap, prov]) => {
                  const provider = routing.providers.find((p) => p.id === prov);
                  return (
                    <tr
                      key={cap}
                      className="border-t border-border-subtle"
                    >
                      <td className="px-3 py-2 font-medium text-fg">{cap}</td>
                      <td className="px-3 py-2 text-fg-muted">{prov}</td>
                      <td className="px-3 py-2">
                        {provider ? (
                          <StatusBadge
                            tone={provider.available ? "success" : "error"}
                            label={provider.available ? "AVAILABLE" : "UNAVAILABLE"}
                            showDot
                          />
                        ) : (
                          <span className="text-2xs text-tertiary">—</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState title="No routing configured" description="Add entries to ~/.okuro/config.yaml inference.routing" />
        )}
      </section>

      <section className="space-y-3">
        <SectionLabel>Try it out</SectionLabel>
        <TryItOut providers={status?.providers ?? []} routing={routing?.routing ?? {}} />
      </section>
    </div>
  );
}

function ProviderCard({
  provider,
  invocations,
}: {
  provider: ProviderStatus;
  invocations?: number;
}) {
  // "off" = installed and switched off on purpose (antigravity — Google's
  // terms): a choice, not a failure, so it is neither red nor DOWN.
  const off = !provider.available && provider.state === "off";
  const tone = provider.available ? "success" : off ? "neutral" : "error";
  const modelCount = Object.keys(provider.models ?? {}).length;
  return (
    <div
      className={cn(
        "flex flex-col gap-2 rounded-md border bg-surface-elevated p-3",
        provider.available || off
          ? "border-border-subtle"
          : "border-error/30 bg-error/5",
      )}
    >
      {/* `min-w-0 truncate` because the name is a fixed identifier and the
          badge beside it is not shrinkable: without a floor the longest
          provider id spilled 4px past the card at the narrow pane (146 in a
          142 box, measured at 1366 with the grid at four columns). The grid
          now gives it 2 columns there, and this keeps a longer id honest
          rather than letting it escape. */}
      <div className="flex items-center justify-between gap-2">
        <span className="min-w-0 truncate text-sm font-bold text-fg" title={provider.id}>
          {provider.id}
        </span>
        <StatusBadge
          tone={tone}
          label={provider.available ? "UP" : off ? "OFF" : "DOWN"}
          showDot
        />
      </div>
      <div className="text-2xs case-label tracking-wider text-tertiary">
        {provider.type}
      </div>
      <div className="text-xs text-fg-muted">
        {modelCount} model{modelCount === 1 ? "" : "s"}
        {provider.capabilities.length > 0 && (
          <>
            {" · "}
            {provider.capabilities.slice(0, 2).join(", ")}
            {provider.capabilities.length > 2 && ` +${provider.capabilities.length - 2}`}
          </>
        )}
      </div>
      <div className="text-3xs text-tertiary">
        timeout {provider.default_timeout}s
        {typeof invocations === "number" && invocations > 0 && (
          <> · {invocations} calls/7d</>
        )}
      </div>
      {provider.switch && <ProviderSwitch provider={provider} feature={provider.switch} />}
    </div>
  );
}

/**
 * The install-wide switch of a provider okuro ships OFF (antigravity — Google's
 * terms forbid using it "in connection with products not provided by us").
 * Turning it ON shows the server's own warning and needs "Turn it on";
 * turning it OFF never asks. The choice is recorded server-side with who and
 * when (okuro.features.set_feature); the same switch is
 * `okuro features enable|disable <name>` in a terminal.
 */
export function ProviderSwitch({ provider, feature }: { provider: ProviderStatus; feature: string }) {
  const { ref: coSwitchRef } = useCopresenceTarget("ui:bridge.provider-switch", "Switch on or off");
  const qc = useQueryClient();
  const [asking, setAsking] = useState(false);
  // Same key as the shell's FeaturesProvider, so this reads its cache.
  const { data: features } = useQuery({ queryKey: ["features"], queryFn: fetchFeatures });
  const info = features?.features?.[feature];
  const on = Boolean(provider.switched_on);

  const flip = useMutation({
    mutationFn: (v: { enabled: boolean; confirm: boolean }) => setFeature(feature, v.enabled, v.confirm),
    onSuccess: (r) => {
      setAsking(false);
      void qc.invalidateQueries({ queryKey: ["bridge"] });
      void qc.invalidateQueries({ queryKey: ["features"] });
      toast.success(r.enabled ? `${provider.id} is on` : `${provider.id} is off`);
    },
    onError: (e: unknown) => toastError(`${provider.id} was not switched`, e),
  });

  const since = info?.choice?.at ? info.choice.at.slice(0, 10) : null;
  return (
    <div className="flex items-center justify-between gap-2 border-t border-border-subtle pt-2">
      <span className="type-small min-w-0 text-tertiary">
        {on ? (since ? `switched on ${since}` : "switched on") : (provider.detail ?? "switched off")}
      </span>
      <Button
        ref={coSwitchRef}
        variant="outline"
        size="sm"
        disabled={flip.isPending}
        onClick={() => (on ? flip.mutate({ enabled: false, confirm: false }) : setAsking(true))}
      >
        {on ? "Turn off" : "Turn on…"}
      </Button>
      {asking && (
        <SwitchWarningDialog
          provider={provider.id}
          warning={info?.warning}
          pending={flip.isPending}
          onConfirm={() => flip.mutate({ enabled: true, confirm: true })}
          onClose={() => setAsking(false)}
        />
      )}
    </div>
  );
}

function SwitchWarningDialog({
  provider,
  warning,
  pending,
  onConfirm,
  onClose,
}: {
  provider: string;
  warning?: string;
  pending: boolean;
  onConfirm: () => void;
  onClose: () => void;
}) {
  const { ref: coConfirmRef } = useCopresenceTarget("ui:bridge.provider-switch-confirm", "Turn it on");
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Turn on {provider}?</DialogTitle>
          <DialogDescription>Read this first: it is why {provider} ships switched off.</DialogDescription>
        </DialogHeader>
        <p className="type-body whitespace-pre-wrap text-fg-muted">{warning ?? "Loading the warning…"}</p>
        <DialogFooter>
          <Button data-okuro-skip variant="outline" onClick={onClose}>Keep it off</Button>
          {/* Disabled until the server's warning is on screen: the yes is to those words. */}
          <Button ref={coConfirmRef} onClick={onConfirm} disabled={!warning || pending}>
            {pending ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
            Turn it on
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function TryItOut({
  providers,
  routing,
}: {
  providers: ProviderStatus[];
  routing: Record<string, string>;
}) {
  const capabilities = useMemo(() => {
    const keys = new Set<string>(Object.keys(routing));
    // routing can be empty on first paint — always offer "default"
    keys.add("default");
    return Array.from(keys).sort();
  }, [routing]);

  // CO-PRESENCE: the prompt and Send are steps of okuro's guide — Send asks a real provider, the user presses it.
  const { ref: coPromptRef } = useCopresenceTarget("ui:bridge.prompt", "Prompt");
  const { ref: coSendRef } = useCopresenceTarget("ui:bridge.send", "Send");
  const [prompt, setPrompt] = useState("say hi in 3 words");
  const [capability, setCapability] = useState<string>(ANY_VALUE);
  const [provider, setProvider] = useState<string>(ANY_VALUE);
  const [lastResult, setLastResult] = useState<InvokeResponse | null>(null);

  const mutation = useMutation({
    mutationFn: () =>
      bridgeApi.invoke({
        prompt: prompt.trim(),
        capability: capability === ANY_VALUE ? undefined : capability,
        provider: provider === ANY_VALUE ? undefined : provider,
      }),
    onSuccess: (r) => {
      setLastResult(r);
      if (!r.success) {
        toast.error(r.error || "Invoke failed", {
          description: `${r.provider}/${r.model} · ${r.latency_ms}ms`,
        });
      } else {
        toast.success(`${r.provider}/${r.model}`, {
          description: `${r.latency_ms}ms`,
        });
      }
    },
    onError: (e: Error) => {
      toast.error(e.message);
    },
  });

  const canSubmit = prompt.trim().length > 0 && !mutation.isPending;

  return (
    <div className="space-y-3 rounded-md border border-border-subtle bg-surface-elevated p-4">
      <div className="grid gap-3 @4xl:grid-cols-[1fr_auto_auto]">
        <div>
          <FieldLabel>Prompt</FieldLabel>
          <Input
            ref={coPromptRef}
            id="bridge-prompt"
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            placeholder="Ask the bridge anything short..."
            onKeyDown={(e) => {
              if (e.key === "Enter" && canSubmit) mutation.mutate();
            }}
          />
        </div>
        <div className="min-w-field-xs">
          <FieldLabel>Capability</FieldLabel>
          <Select value={capability} onValueChange={setCapability}>
            <SelectTrigger id="bridge-capability">
              <SelectValue placeholder="Auto" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ANY_VALUE}>Auto</SelectItem>
              {capabilities.map((c) => (
                <SelectItem key={c} value={c}>
                  {c}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="min-w-field-xs">
          <FieldLabel>Provider</FieldLabel>
          <Select value={provider} onValueChange={setProvider}>
            <SelectTrigger id="bridge-provider">
              <SelectValue placeholder="Auto" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ANY_VALUE}>Auto</SelectItem>
              {providers.map((p) => (
                <SelectItem key={p.id} value={p.id} disabled={!p.available}>
                  {p.id}
                  {!p.available && (p.state === "off" ? " (off)" : " (down)")}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>
      <div className="flex items-center gap-2">
        <Button ref={coSendRef} onClick={() => mutation.mutate()} disabled={!canSubmit}>
          {mutation.isPending ? (
            <Loader2 className="mr-1 h-4 w-4 animate-spin" aria-hidden="true" />
          ) : (
            <Play className="mr-1 h-4 w-4" aria-hidden="true" />
          )}
          Send
        </Button>
        <span className="text-2xs text-tertiary">
          Timeout capped at 60s. Localhost-only.
        </span>
      </div>

      {lastResult && (
        <div
          className={cn(
            "space-y-2 rounded-md border p-3",
            lastResult.success
              ? "border-success/30 bg-success/5"
              : "border-error/30 bg-error/5",
          )}
        >
          <div className="flex items-center gap-3 text-2xs case-label tracking-wider">
            <StatusBadge
              tone={lastResult.success ? "success" : "error"}
              label={lastResult.success ? "OK" : "ERROR"}
              showDot
            />
            <Badge variant="outline" className="font-mono text-2xs">
              {lastResult.provider}/{lastResult.model || "?"}
            </Badge>
            <span className="inline-flex items-center gap-1 text-tertiary">
              <Zap className="h-3 w-3" aria-hidden="true" />
              {lastResult.latency_ms}ms
            </span>
          </div>
          {lastResult.error && (
            <pre className="max-h-40 overflow-auto whitespace-pre-wrap rounded bg-surface-subtle p-2 text-xs text-error">
              {lastResult.error}
            </pre>
          )}
          {lastResult.output && (
            <pre className="max-h-80 overflow-auto whitespace-pre-wrap rounded bg-surface-subtle p-2 text-xs text-fg-muted">
              {lastResult.output}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}
