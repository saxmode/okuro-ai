// SPDX-License-Identifier: Apache-2.0
/**
 * "What can this chat reach?" — the tool-surface control.
 *
 * A chat session's tools are not one list. okuro's own tools are always
 * there; on top of them an install may allowlist MCP servers that are NOT
 * okuro's (``external_mcp`` in ~/.okuro/config.yaml, off by default). A user
 * who cannot see that distinction cannot reason about a tool card that says
 * somebody else's server ran it — so the surfaces are named here, and each
 * outside one can be taken out of THIS conversation without touching config
 * or any other session.
 *
 * NARROWING ONLY, and the UI says so. okuro's own row has no switch: a chat
 * with no tools at all is a different product, not a setting. An outside
 * server that config has not enabled never appears, so this control can only
 * ever remove reach the install already granted.
 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, Loader2, Server, Wrench } from "lucide-react";
import { toast } from "@/components/ui/toast";
import { cn } from "@/lib/utils";
import { chatApi, type ChatToolSurface } from "@/lib/chat-api";

export function toolSurfacesKey(sessionId: string) {
  return ["chat-tool-surfaces", sessionId];
}

export function ToolSurfacesControl({ sessionId }: { sessionId: string }) {
  const [open, setOpen] = useState(false);
  const queryClient = useQueryClient();

  const surfaces = useQuery({
    queryKey: toolSurfacesKey(sessionId),
    queryFn: () => chatApi.tools(sessionId),
    staleTime: 30_000,
  });

  const toggle = useMutation({
    mutationFn: ({ server, enabled }: { server: string; enabled: boolean }) =>
      chatApi.setTool(sessionId, server, enabled),
    onSuccess: (data) => {
      queryClient.setQueryData(toolSurfacesKey(sessionId), data);
    },
    onError: (e: unknown) =>
      toast.error("Could not change the tool surface", {
        description: e instanceof Error ? e.message : "unknown error",
      }),
  });

  // A SESSION ALWAYS HAS okuro's TOOLS, so the control must never read
  // "Tools · 0". It does when the route is absent — an orchestrator running an
  // older build, a transient error — and "this chat has no tools" is a
  // materially wrong thing to tell someone about a session that is calling
  // them. Measured live on 2026-09-23 against a deployed build without the
  // route. The fallback states what is certain and nothing more.
  const rows: ChatToolSurface[] = surfaces.data?.surfaces ?? [
    {
      name: "okuro",
      label: "okuro",
      kind: "builtin",
      enabled: true,
      can_disable: false,
      tools: null,
      detail: surfaces.isError
        ? "This build does not report tool surfaces; okuro's own tools are always on."
        : null,
    },
  ];
  const external = rows.filter((s) => s.kind === "external");
  const off = external.filter((s) => !s.enabled).length;

  return (
    <div className="relative" data-testid="tool-surfaces">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        data-testid="tool-surfaces-toggle"
        className={cn(
          "flex items-center gap-1.5 rounded-md border px-2 py-1 text-3xs transition-colors",
          open
            ? "border-accent/50 bg-surface-elevated text-fg"
            : "border-border-subtle text-tertiary hover:bg-surface-elevated hover:text-fg",
        )}
      >
        <Wrench className="h-3 w-3" aria-hidden />
        Tools · {rows.filter((s) => s.enabled).length}
        {off > 0 && <span className="text-warning">({off} off)</span>}
        <ChevronDown
          className={cn("h-3 w-3 transition-transform", open && "rotate-180")}
          aria-hidden
        />
      </button>

      {open && (
        <div
          className="absolute right-0 z-30 mt-1 w-80 max-w-[calc(100cqw-2rem)] rounded-md border border-border-subtle bg-surface-elevated p-2 shadow-lg"
          data-testid="tool-surfaces-panel"
        >
          {surfaces.isLoading ? (
            <p className="px-2 py-3 text-center text-3xs text-tertiary">Loading…</p>
          ) : (
            <ul className="space-y-1">
              {rows.map((s) => (
                <li
                  key={s.name}
                  className="rounded border border-border-subtle px-2 py-1.5"
                  data-testid="tool-surface-row"
                  data-surface={s.name}
                  data-enabled={s.enabled ? "true" : "false"}
                >
                  <div className="flex items-center gap-2">
                    {s.kind === "external" ? (
                      <Server className="h-3 w-3 shrink-0 text-warning" aria-hidden />
                    ) : (
                      <Wrench className="h-3 w-3 shrink-0 text-tertiary" aria-hidden />
                    )}
                    <span className="min-w-0 flex-1 truncate text-xs text-fg">
                      {s.label}
                    </span>
                    {s.can_disable ? (
                      <button
                        type="button"
                        role="switch"
                        aria-checked={s.enabled}
                        aria-label={`${s.label} tools`}
                        disabled={toggle.isPending}
                        data-testid="tool-surface-switch"
                        onClick={() =>
                          toggle.mutate({ server: s.name, enabled: !s.enabled })
                        }
                        className={cn(
                          "inline-flex h-4 w-8 shrink-0 items-center rounded-full border transition-colors",
                          s.enabled
                            ? "border-accent/60 bg-accent/30"
                            : "border-border bg-surface",
                        )}
                      >
                        <span
                          className={cn(
                            "h-3 w-3 rounded-full bg-fg-muted transition-transform",
                            s.enabled ? "translate-x-4" : "translate-x-0.5",
                          )}
                        />
                      </button>
                    ) : (
                      <span className="shrink-0 text-3xs text-tertiary">always on</span>
                    )}
                    {toggle.isPending && (
                      <Loader2 className="h-3 w-3 animate-spin text-tertiary" aria-hidden />
                    )}
                  </div>
                  {s.detail && (
                    <p className="mt-0.5 pl-5 text-3xs text-tertiary">{s.detail}</p>
                  )}
                  {s.tools && s.tools.length > 0 && (
                    <p className="mt-0.5 truncate pl-5 font-mono text-3xs text-fg-subtle">
                      {s.tools.join(", ")}
                    </p>
                  )}
                </li>
              ))}
            </ul>
          )}
          {external.length === 0 && !surfaces.isLoading && (
            <p className="px-2 pt-2 text-3xs text-tertiary">
              No outside MCP servers are configured. Add one under{" "}
              <span className="font-mono">external_mcp</span> in okuro's config
              to offer it here.
            </p>
          )}
        </div>
      )}
    </div>
  );
}

export default ToolSurfacesControl;
