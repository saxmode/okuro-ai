// <!-- AGENT_HEADER
// role: code
// purpose: "Recent prompts" in the Make box (Prompt persistence, owner decision
//   2026-10-19 12:20). Opened from the "Recent" button in the chip row, the
//   same family as Lists. The name of the box's Prompt (editable; Recent shows
//   the first words while it has none), "New prompt", and the last
//   RECENT_SHOWN stored Prompts by when they changed — name or first words,
//   Module, how many sets, when; one click reopens one (it becomes this
//   device's current Prompt). The list is the server's, so it is the same on
//   every device; which one is current is this device's own.
// index: RecentPrompts
// AGENT_HEADER_END -->
import { Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { StoredPrompt } from "@/lib/make-api";
import { recentLine } from "@/lib/prompt-persist";

export function RecentPrompts({
  current,
  name,
  onName,
  prompts,
  loading,
  error,
  moduleName,
  onOpen,
  onNew,
}: {
  /** the box's stored Prompt (null = nothing stored yet) */
  current: string | null;
  name: string;
  onName: (name: string) => void;
  prompts: StoredPrompt[];
  loading?: boolean;
  /** the list could not be read: said, never shown as "no prompts" */
  error?: string | null;
  moduleName: (id: string) => string;
  onOpen: (id: string) => void;
  onNew: () => void;
}) {
  return (
    <section className="space-y-2 rounded-md border border-border-subtle bg-surface-subtle p-3" aria-label="Recent prompts">
      <div className="flex flex-wrap items-center gap-2">
        <Input value={name} onChange={(e) => onName(e.target.value)} className="max-w-64"
          aria-label="Name of this prompt" placeholder="Name this prompt" />
        <Button variant="outline" size="xs" onClick={onNew}>
          <Plus aria-hidden="true" /> New prompt
        </Button>
      </div>
      {prompts.length > 0 && (
        <ul className="divide-y divide-border-subtle" aria-label="Your recent prompts">
          {prompts.map((p) => {
            const line = recentLine(p, moduleName);
            const here = p.id === current;
            return (
              <li key={p.id}>
                <button
                  type="button"
                  onClick={() => onOpen(p.id)}
                  aria-current={here ? "true" : undefined}
                  className="flex w-full min-w-0 flex-wrap items-baseline justify-between gap-x-3 rounded-sm px-1 py-1.5 text-left transition-colors hover:bg-surface-elevated"
                >
                  <span className={`min-w-0 truncate text-sm ${here ? "font-medium text-fg" : "text-fg"}`}>{line.title}</span>
                  <span className="shrink-0 text-xs text-fg-muted">
                    {here ? "open now · " : ""}{line.module} · {line.sets} · {line.when}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {error && <p className="text-xs text-warning">Could not read your prompts — {error}</p>}
      {!loading && !error && prompts.length === 0 && (
        <p className="text-xs text-fg-subtle">Nothing kept yet. What you write here is kept as you go.</p>
      )}
    </section>
  );
}
