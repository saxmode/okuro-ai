// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · first run (wireframe 5.7, flow 1). "Your computer can do a
//   lot on its own." — what works here with real sizes, "Set up the recommended
//   four · 38 GB · about 25 min" (the ONE consented click), "Choose myself",
//   "You can start writing in about 3 minutes. The rest arrives while you
//   work." Write comes first; each ability unlocks the moment it is ready. No
//   graphics card: "okuro uses your cloud assistants for this". A download
//   that would not fit says so first ("Needs 30 GB, you have 12.").
// index: FirstRun
// AGENT_HEADER_END -->
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { toastError } from "@/lib/error-toast";
import {
  abilitiesApi,
  firstRunButton,
  firstRunWriteLine,
  gbText,
  type FirstRunGroup,
} from "@/lib/abilities-api";

export function FirstRun({ onSkip }: { onSkip: () => void }) {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["abilities", "first-run"],
    queryFn: abilitiesApi.firstRun,
    refetchInterval: (s) => (s.state.data?.run.state === "running" ? 3000 : false),
  });
  const [choose, setChoose] = useState(false);
  const [picked, setPicked] = useState<Set<string> | null>(null);
  const start = useMutation({
    mutationFn: (choice: string[]) => abilitiesApi.startFirstRun(choice),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["abilities"] });
    },
    onError: (e: unknown) => toastError("Set-up did not start", e),
  });
  const plan = q.data;
  if (q.isLoading || !plan) {
    return (
      <div className="page-shell">
        <div className="h-60 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" />
      </div>
    );
  }
  const local = plan.groups.filter((g) => g.local);
  const chosen = picked ?? new Set(plan.recommended);
  const running = plan.run.state === "running" || start.isPending;
  const stepState = new Map(plan.run.steps.map((s) => [s.id, s.state]));
  const toggle = (id: string) => {
    const next = new Set(chosen);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setPicked(next);
  };
  const chosenGb = local.filter((g) => chosen.has(g.id)).reduce((n, g) => n + (g.gb ?? 0), 0);

  return (
    <div className="page-shell">
      <section className="mx-auto max-w-2xl space-y-6 rounded-md border border-border-subtle bg-surface-elevated p-6">
        <div className="space-y-2">
          <h2 className="text-2xl font-semibold text-fg">{plan.title}</h2>
          <p className="text-sm text-fg-muted">{plan.intro}</p>
        </div>

        <ul className="space-y-2">
          {plan.groups.map((g) => (
            <GroupRow
              key={g.id}
              g={g}
              choose={choose && g.local}
              checked={chosen.has(g.id)}
              onToggle={() => toggle(g.id)}
              state={stepState.get(g.id)}
            />
          ))}
        </ul>

        {plan.fit.fits === false && plan.fit.text && (
          <p className="text-sm text-warning">{plan.fit.text}</p>
        )}

        {plan.local && plan.run.state !== "done" && (
          <div className="space-y-3">
            <div className="flex flex-wrap gap-2">
              {choose ? (
                <Button
                  disabled={running || chosen.size === 0}
                  onClick={() => start.mutate([...chosen])}
                >
                  {running ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
                  {`Set up ${chosen.size} · ${gbText(chosenGb)}`}
                </Button>
              ) : (
                <Button
                  disabled={running || plan.fit.fits === false}
                  onClick={() => start.mutate(plan.recommended)}
                >
                  {running ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
                  {firstRunButton(plan)}
                </Button>
              )}
              <Button variant="outline" disabled={running} onClick={() => setChoose((v) => !v)}>
                {choose ? "Use the recommended set" : "Choose myself"}
              </Button>
            </div>
            <p className="text-sm text-fg-muted">{firstRunWriteLine(plan.write_minutes)}</p>
          </div>
        )}
        {!running && plan.run.state !== "running" && (
          <button type="button" onClick={onSkip} className="text-xs text-fg-subtle hover:text-fg">
            Not now
          </button>
        )}
      </section>
    </div>
  );
}

function GroupRow({
  g,
  choose,
  checked,
  onToggle,
  state,
}: {
  g: FirstRunGroup;
  choose: boolean;
  checked: boolean;
  onToggle: () => void;
  state: string | undefined;
}) {
  const size = g.local ? (g.gb ? gbText(g.gb) : "size unknown") : null;
  return (
    <li className="flex items-center gap-3 rounded-md border border-border-subtle bg-surface-subtle px-3 py-2">
      {choose ? (
        <input
          type="checkbox"
          checked={checked}
          onChange={onToggle}
          aria-label={g.name}
          className="size-4 accent-current"
        />
      ) : null}
      <span className="text-sm font-medium text-fg">{g.name}</span>
      {size && <span className="text-sm text-fg-muted">· {size}</span>}
      {!g.local && g.text && <span className="text-sm text-fg-muted">· {g.text}</span>}
      <span className="flex-1" />
      {state === "running" && <Loader2 className="size-4 animate-spin text-fg-muted" aria-label="Getting ready" />}
      {state === "done" && <Check className="size-4 text-success" aria-label="Ready" />}
      {state === "failed" && <span className="text-xs text-error">did not finish</span>}
    </li>
  );
}
