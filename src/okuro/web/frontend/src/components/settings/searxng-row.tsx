import { useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Download, ExternalLink, FlaskConical, Loader2, Play, Square } from "lucide-react";
import { StatusBadge } from "@/components/ui/status-badge";
import { toast } from "@/components/ui/toast";
import { Dock, dockRow, type DockItem, type DockSelection } from "@/components/ui/dock";
import { InSurface, useListSelection } from "@/components/ui/dock-surface";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import {
  websearchApi,
  type SearxngStatus,
  type SearxngTestResult,
} from "@/lib/websearch-api";

/**
 * SearxngRow — the keyless fallback at the end of the web-search chain
 * (Settings › Keys › Web search, and the onboarding Keys step).
 *
 * States: not installed → Install · installing → progress · stopped →
 * Start / Test · running → Test / Stop. Install is always the user's click:
 * web_search never installs SearXNG, it only starts an installed one.
 *
 * ELEMENT MODE (owner 2026-11-27): the row carries no buttons; a click (or a
 * right-click / long-press) picks it and the Dock comes to it with the
 * functions its state allows — Install (or Update) · Start · Stop · Test,
 * Test the primary once installed. The Dock's surface is the page around the
 * row (Settings marks one; components/ui/dock-surface).
 *
 * The licence line is load-bearing, not decoration: SearXNG is AGPL-3.0 and
 * okuro ships it unmodified as a separate process, so the upstream source
 * (at the exact pinned commit) is linked wherever it is offered.
 */

function mb(bytes: number | null | undefined): string | null {
  if (bytes == null) return null;
  return `${Math.round(bytes / 1_000_000)} MB`;
}

function errText(e: unknown): string {
  return e instanceof Error ? e.message : "unknown error";
}

type Tone = "success" | "warning" | "error" | "neutral" | "accent";

function badge(s: SearxngStatus): { tone: Tone; label: string } {
  if (s.job.state === "running") return { tone: "accent", label: "installing" };
  if (s.running) return { tone: "success", label: "running" };
  if (s.installed) return { tone: "neutral", label: "stopped" };
  return { tone: "neutral", label: "not installed" };
}

export function SearxngRow({
  status,
  onChanged,
}: {
  status: SearxngStatus;
  onChanged: () => void;
}) {
  const [lastTest, setLastTest] = useState<SearxngTestResult | null>(null);
  const b = badge(status);
  const installing = status.job.state === "running";

  const install = useMutation({
    mutationFn: websearchApi.install,
    onSuccess: () => {
      toast.success("Installing SearXNG…");
      onChanged();
    },
    onError: (e) => toast.error("Install failed", { description: errText(e) }),
  });
  const start = useMutation({
    mutationFn: websearchApi.start,
    onSuccess: () => {
      toast.success("SearXNG is running");
      onChanged();
    },
    onError: (e) => toast.error("Start failed", { description: errText(e) }),
  });
  const stop = useMutation({
    mutationFn: websearchApi.stop,
    onSuccess: () => {
      toast.success("SearXNG stopped");
      onChanged();
    },
    onError: (e) => toast.error("Stop failed", { description: errText(e) }),
  });
  const test = useMutation({
    mutationFn: () => websearchApi.test(),
    onSuccess: (r) => {
      setLastTest(r);
      if (r.ok) toast.success(`SearXNG: ${r.count} results in ${r.elapsed_ms ?? "?"} ms`);
      else toast.error(r.message ?? r.detail ?? "SearXNG did not answer");
      onChanged();
    },
    onError: (e) => toast.error("Test failed", { description: errText(e) }),
  });

  const { ref: coServiceActions } = useCopresenceTarget("ui:settings.searxng-actions", "SearXNG functions");
  const ownRef = useRef<HTMLLIElement | null>(null);
  const { surface, sel } = useListSelection(ownRef);
  const member = "ui:settings.searxng-actions";
  const items: DockItem[] = sel.selected?.key === "service:searxng" ? [
    ...(!status.installed || status.update_available ? [{
      id: "el:install", icon: Download, primary: !status.installed, member,
      label: status.installed ? "Update to the pinned version" : "Install SearXNG (~180 MB, from its upstream repository)",
      busy: installing || install.isPending, onSelect: () => install.mutate() }] : []),
    ...(status.installed && !status.running ? [{
      id: "el:start", icon: Play, label: "Start SearXNG", member, busy: start.isPending, disabled: installing,
      onSelect: () => start.mutate() }] : []),
    ...(status.running ? [{
      id: "el:stop", icon: Square, label: "Stop SearXNG", member, busy: stop.isPending, onSelect: () => stop.mutate() }] : []),
    ...(status.installed ? [{
      id: "el:test", icon: FlaskConical, primary: true, member, label: "Test — runs one real search through SearXNG only",
      busy: test.isPending, disabled: installing, onSelect: () => test.mutate() }] : []),
  ] : [];
  const dockSelection: DockSelection | null = sel.selected && items.length
    ? { key: sel.selected.key, element: sel.selected.element, items, onClear: (how) => sel.clear(how) }
    : null;

  const disk = mb(status.footprint?.disk_bytes);
  const ram = mb(status.footprint?.rss_bytes);
  const shortRef = (status.ref ?? status.pinned_ref).slice(0, 12);

  return (
    <li
      ref={ownRef}
      data-testid="searxng-row"
      data-state={installing ? "installing" : status.state}
      className="border-b border-border py-3 last:border-b-0"
    >
      {/* the Dock element is the row's inner group, never the <li>: it holds the source link, which a
          widget role would swallow, and its list holds listitems */}
      <div {...dockRow("service:searxng", { shape: "group", label: "Bundled SearXNG" })} className="cursor-pointer space-y-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="text-sm font-medium text-fg">Bundled SearXNG</span>
        <StatusBadge tone={b.tone} label={b.label} showDot />
        <StatusBadge tone="neutral" label="no key needed" />
      </div>

      <p className="text-2xs text-fg-muted">
        Keyless web search for local agents, used when no key above is set. okuro runs an
        unmodified SearXNG as a separate process on {status.url} (this machine only).
        {status.installed && status.autostart && !status.running
          ? " It starts on demand the first time an agent searches."
          : ""}
      </p>

      {/* Links are text-fg + underline, not text-accent: the accent token is a
          FILL colour in some kits (measured #000000 on a near-black surface
          in the active kit, 2026-09-22), so accent-coloured text can vanish. */}
      <p className="text-2xs text-tertiary" data-testid="searxng-license">
        {status.license} ·{" "}
        <a
          href={status.source_ref_url}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1 text-fg underline underline-offset-2 hover:text-fg-muted"
        >
          source at {shortRef}
          <ExternalLink className="h-3 w-3" />
        </a>
        {status.installed && disk ? ` · disk ${disk}` : ""}
        {status.running && ram ? ` · RAM ${ram}` : ""}
        {status.update_available ? " · a newer pinned version is available — Install updates it" : ""}
      </p>

      {installing && (
        <p className="flex items-center gap-2 text-2xs text-fg-muted" data-testid="searxng-progress">
          <Loader2 className="h-3 w-3 animate-spin" />
          {status.job.phase ?? "Installing"}…
        </p>
      )}
      {status.job.state === "failed" && status.job.error && (
        <p className="text-2xs text-error" data-testid="searxng-error">
          Install failed — {status.job.error}
        </p>
      )}

      {lastTest && (
        <p
          className={`text-2xs ${lastTest.ok ? "text-success" : "text-warning"}`}
          data-testid="searxng-test"
        >
          {lastTest.ok
            ? `Test: ${lastTest.count} results in ${lastTest.elapsed_ms ?? "?"} ms${
                lastTest.results[0] ? ` — top: ${lastTest.results[0].title}` : ""
              }`
            : `Test failed — ${lastTest.message ?? lastTest.detail ?? "no answer"}`}
        </p>
      )}

      {!status.installed && !installing && (
        <p className="text-2xs text-tertiary">
          Downloads SearXNG from its upstream repository into its own environment (~180 MB).
        </p>
      )}
      </div>
      <InSurface surface={surface}>
          <Dock id="searxng" label="SearXNG functions" containerRef={surface} groups={[]}
            selection={dockSelection} rootRef={coServiceActions} />
        </InSurface>
    </li>
  );
}
