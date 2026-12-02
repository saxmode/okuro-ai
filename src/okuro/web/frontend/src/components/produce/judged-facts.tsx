// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · what the owner's judging says about ONE model, per Made kind
//   — the Models tab card and the model drawer (model-shelf ModelCard mounts it
//   with one line). From GET /api/model-shelf/judged (one read for every
//   model): the strengths and weaknesses in the server's plain words ("Faces:
//   4 of 5 judged good"), each with its example results to open (the one
//   lightbox, ←/→ between them), the tags used most, and the model's place in
//   the blind arena's ranking of that kind. Under the rule the server says
//   "not enough judged yet (n)" — shown as it says it; nothing is invented.
// index: JudgedFacts | useJudged | arenaLine | Examples
// AGENT_HEADER_END -->
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { JUDGE_KEY, judgeApi, type ArenaPlace, type JudgeLine, type JudgedKind } from "@/lib/judge-api";
import { CompareRowsLightbox } from "./compare-lightbox";
import { useJudgeCriteria } from "./judge-sheet";

/** Every model's judged facts — one read the whole page shares. */
export function useJudged() {
  return useQuery({ queryKey: [...JUDGE_KEY, "judged"], queryFn: judgeApi.judged, retry: false, staleTime: 30_000 });
}

/** "2 of 4 in the arena · 1080 · 12 votes: 7 won, 3 lost, 2 even" — or the server's "not enough". */
export function arenaLine(a: ArenaPlace): string {
  const tally = [`${a.won} won`, `${a.lost} lost`, a.even ? `${a.even} even` : null,
    a.both_bad ? `${a.both_bad} both bad` : null].filter(Boolean).join(", ");
  if (!a.enough || a.rank == null) return `${a.says ?? "not enough judged yet"} · ${tally}`;
  return `${a.rank} of ${a.of} · ${a.rating} · ${a.votes} ${a.votes === 1 ? "vote" : "votes"}: ${tally}`;
}

export function JudgedFacts({ model }: { model: string }) {
  const q = useJudged();
  const names = useJudgeCriteria().data?.kind_names ?? {};
  const facts = q.data?.models?.find((m) => m.model === model);
  if (q.isError || !facts || facts.kinds.length === 0) return null;
  return (
    <div className="space-y-1 text-xs" data-slot="judged-facts" aria-label="What your judging says">
      {facts.kinds.map((k) => (
        <JudgedKindBlock key={k.kind} k={k} kindName={names[k.kind] ?? k.kind} model={facts.name} />
      ))}
    </div>
  );
}

function JudgedKindBlock({ k, kindName, model }: { k: JudgedKind; kindName: string; model: string }) {
  return (
    <section className="space-y-0.5" aria-label={`Judged ${kindName}`}>
      <p className="font-medium text-fg-muted">
        Judged · {kindName}
        <span className="font-normal"> · {k.judged} {k.judged === 1 ? "result" : "results"}</span>
      </p>
      {k.says ? <p className="text-fg-subtle">{k.says}</p> : null}
      {(k.strengths.length > 0 || k.weaknesses.length > 0) && (
        <ul className="space-y-0.5 text-fg">
          {k.strengths.map((l) => <LineRow key={`s-${l.criterion}`} line={l} mark="Strong" model={model} />)}
          {k.weaknesses.map((l) => <LineRow key={`w-${l.criterion}`} line={l} mark="Weak" model={model} />)}
        </ul>
      )}
      {k.tags.length > 0 && (
        <p className="break-words text-fg-muted">
          Tags: <span className="text-fg">{k.tags.map((t) => `${t.tag} ×${t.n}`).join(", ")}</span>
        </p>
      )}
      {k.arena && (
        <p className="break-words text-fg-muted">
          Arena: <span className="text-fg">{arenaLine(k.arena)}</span>
        </p>
      )}
    </section>
  );
}

function LineRow({ line, mark, model }: { line: JudgeLine; mark: "Strong" | "Weak"; model: string }) {
  return (
    <li className="flex flex-wrap items-baseline gap-x-2">
      <span className="text-fg-muted">{mark}:</span>
      <span className="min-w-0 break-words">{line.says}</span>
      <Examples ids={line.examples} title={`${model} · ${mark.toLowerCase()} · ${line.name}`} />
    </li>
  );
}

/** "See 3": the example results in the one lightbox, ←/→ between them. */
function Examples({ ids, title }: { ids: readonly string[]; title: string }) {
  const [open, setOpen] = useState(false);
  if (!ids.length) return null;
  return (
    <>
      <Button variant="ghost" size="xs" onClick={() => setOpen(true)}>
        See {ids.length}
      </Button>
      {open && (
        <CompareRowsLightbox title={title} noun="Example" onClose={() => setOpen(false)}
          rows={ids.map((id, i) => ({ label: `${i + 1}`, cells: [{ label: `Example ${i + 1}`, assetId: id }] }))} />
      )}
    </>
  );
}
