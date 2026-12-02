// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · Made — a picked RUN's details, above its results (owner
//   2026-11-17: "in the run details, it should have the details about the
//   models. Also the prompts that have been used, I need to be able to reuse
//   them"). Its neutral name (media/run_names — the list never shows a model),
//   what it was and when; its MODELS — the only place Made's list of runs
//   names them — with how many each made, at which quality and Recipe
//   version; its PROMPTS, the person's own words (never what a model got),
//   each an element of Made's Dock (element mode, owner 2026-11-27): a click
//   picks it and the Dock at it holds "Copy" · "Open in Make" (the Make box
//   filled from the first result of that prompt — words, model, settings;
//   ?open=); the line carries no buttons. Long prompt lists show PROMPTS_SHOWN
//   until "Show all".
// index: PROMPTS_SHOWN | RunDetails | PromptLine
// AGENT_HEADER_END -->
import { useState } from "react";
import { useNavigate } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { Copy, Sparkles, SquarePen } from "lucide-react";
import { toast } from "@/components/ui/toast";
import { toastError } from "@/lib/error-toast";
import { madeApi } from "@/lib/make-api";
import { runDay } from "@/lib/made-view";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { useDockElement, useDockPick } from "./produce-dock";
import { DOCK_LIST } from "@/components/ui/dock";

/** Prompts shown until "Show all". */
export const PROMPTS_SHOWN = 5;

const qualityLine = (q: Record<string, number>) =>
  Object.entries(q).map(([k, n]) => `${k} ${n}`).join(" · ");

export function RunDetails({ runKey }: { runKey: string }) {
  const [all, setAll] = useState(false);
  // CO-PRESENCE: the details are one target; their buttons (Show all, Copy,
  // Open in Make) are its members
  const { ref: coRunRef } = useCopresenceTarget("ui:produce.run-details", "Run details");
  const q = useQuery({ queryKey: ["made", "run-details", runKey], queryFn: () => madeApi.runDetails(runKey) });
  if (q.isLoading) {
    return <div className="h-24 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" />;
  }
  if (q.isError || !q.data) {
    return (
      <p className="text-sm text-warning" role="alert">
        Could not read this run{q.error ? ` — ${q.error.message}` : ""}
      </p>
    );
  }
  const d = q.data;
  const day = runDay(d.made_at);
  const prompts = all ? d.prompts : d.prompts.slice(0, PROMPTS_SHOWN);

  return (
    <section ref={coRunRef} data-okuro-members="button" aria-label={`Run ${d.name}`} className="space-y-3 rounded-md border border-border-subtle p-3">
      <header className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="flex items-center gap-1 text-sm text-fg">
          <Sparkles className="size-3.5 shrink-0" aria-hidden="true" />
          {d.name}
        </span>
        <span className="text-xs text-fg-muted">
          {d.kind_words} · {d.count} {d.count === 1 ? "result" : "results"}{day ? ` · ${day}` : ""}
        </span>
      </header>

      <div className="space-y-1">
        <h3 className="text-xs text-fg-muted">{d.models.length === 1 ? "Model" : `Models · ${d.models.length}`}</h3>
        <ul className="space-y-0.5">
          {d.models.map((m) => (
            <li key={m.id ?? "none"} className="flex flex-wrap items-baseline gap-x-3 text-xs">
              <span className="text-fg">{m.name}</span>
              <span className="text-fg-muted">
                {m.count} {m.count === 1 ? "result" : "results"}
                {Object.keys(m.quality).length ? ` · ${qualityLine(m.quality)}` : ""}
                {m.versions.length ? ` · Recipe v${m.versions.join(", v")}` : ""}
                {m.cloud ? " · cloud" : ""}
              </span>
            </li>
          ))}
        </ul>
      </div>

      <div className="space-y-1">
        <h3 className="flex items-baseline gap-2 text-xs text-fg-muted">
          {d.prompts.length === 1 ? "Prompt" : `Prompts · ${d.prompts.length}`}
          {d.prompts.length > PROMPTS_SHOWN && (
            <button type="button" className="text-tertiary hover:text-fg" onClick={() => setAll((a) => !a)}>
              {all ? `Show ${PROMPTS_SHOWN}` : `Show all ${d.prompts.length}`}
            </button>
          )}
        </h3>
        {d.prompts.length === 0 ? (
          <p className="text-xs text-fg-muted">This run kept no prompt.</p>
        ) : (
          <ul {...DOCK_LIST("Prompts")} className="space-y-1">
            {prompts.map((p) => <PromptLine key={p.words} words={p.words} count={p.count} from={p.from} />)}
          </ul>
        )}
      </div>
    </section>
  );
}

/** One prompt of the run, in the person's own words: an element of Made's Dock — Copy · Open in Make. */
function PromptLine({ words, count, from }: { words: string; count: number; from: string }) {
  const navigate = useNavigate();
  const pick = useDockPick();
  const member = "ui:produce.made-actions";
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(words);
      toast("Prompt copied");
    } catch (e) {
      toastError("Could not copy the prompt", e);
    }
  };
  const el = useDockElement(`prompt:${from}`, { items: [
    { id: "el:copy", icon: Copy, member, label: "Copy the prompt", onSelect: () => void copy() },
    { id: "el:open-in-make", icon: SquarePen, member, primary: true,
      label: "Open in Make — this prompt, its model and settings in the Make box; edit, then Run",
      onSelect: () => { pick?.clear("Open in Make"); navigate(`/deliver/produce?view=make&open=${encodeURIComponent(from)}`); } },
  ] }, { shape: "option" });
  return (
    <li {...el} className="flex items-start gap-2 rounded-sm bg-surface-elevated px-2 py-1">
      <span className="min-w-0 flex-1 whitespace-pre-wrap break-words text-xs text-fg">{words}</span>
      {count > 1 && <span className="shrink-0 text-xs text-fg-muted" title={`${count} results`}>×{count}</span>}
    </li>
  );
}
