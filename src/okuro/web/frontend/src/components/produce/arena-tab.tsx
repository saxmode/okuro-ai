// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · Arena — the BLIND ARENA (owner 2026-11-04, paraphrased: judge the models,
//   in normal okuro and inside an isolation, to understand their strengths and
//   weaknesses). The page: per Made kind how many pairs wait (results of the
//   same words from two models — compares, list runs, the same words made
//   again) and the ranking the picks built (Bradley-Terry, the server's;
//   "not enough judged yet (n)" under its rule), overall and per criterion
//   tapped. A kind's row is an element of the Arena's Dock (element mode, owner
//   2026-11-27): a click picks it and the Dock at it holds "Judge <kind>" — the
//   row carries no button. Judge opens the one lightbox (compare-lightbox) with the
//   two results side by side as A and B — names hidden, sides shuffled by the
//   server, nothing that names a model fetched before the pick. Pick: A is
//   better · Tie · Both bad · B is better, and optionally what decided it
//   (the kind's criteria, the server's data). After the pick the names show
//   on the two sides (A · <name>, "your pick"); Next pair · Undo. Skip passes a pair without a vote. Inside an isolation every
//   read and write is the isolation's store (PRODUCE paths), so it shows
//   that isolation's results only.
// index: ArenaTab | KindLine | RankingTable | ArenaSession | ArenaFooter
// AGENT_HEADER_END -->
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Gavel, Loader2, Undo2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { toastError } from "@/lib/error-toast";
import {
  ARENA_KEY, JUDGE_KEY, arenaApi, type ArenaOutcome, type ArenaPair, type ArenaRanking,
  type ArenaRow, type ArenaVote, type JudgeCriterion,
} from "@/lib/judge-api";
import type { MadeKind } from "@/lib/make-api";
import { CompareLightbox, LightboxCell, pictureItem } from "./compare-lightbox";
import { useJudgeCriteria } from "./judge-sheet";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { ProduceDock, useDockElement, useDockPick } from "./produce-dock";
import { DOCK_LIST } from "@/components/ui/dock";

export function ArenaTab() {
  const q = useQuery({ queryKey: [...ARENA_KEY, "page"], queryFn: arenaApi.page, retry: false });
  const names = useJudgeCriteria().data?.kind_names ?? {};
  const [judging, setJudging] = useState<MadeKind | null>(null);
  // CO-PRESENCE: the kinds to judge are a step of okuro's guide (each row picked = Judge in the Dock).
  const { ref: coKindsRef } = useCopresenceTarget("ui:produce.arena-kinds", "What there is to judge");
  const { ref: coDockRef } = useCopresenceTarget("ui:produce.arena-dock", "Arena tools");
  const kinds = q.data?.kinds ?? [];
  const ranked = Object.values(q.data?.rankings ?? {}).filter((r): r is ArenaRanking => !!r && r.votes > 0);
  return (
    <ProduceDock id="arena" label="Arena tools" rootRef={coDockRef} className="page-shell space-y-6" data-slot="arena-page">
      <p className="text-sm text-fg-muted">
        Two results of the same words from two models, side by side. Their names stay hidden until
        you pick; then they show.
      </p>
      {q.isError ? (
        <p className="text-sm text-warning" role="alert">Could not read the arena — {q.error.message}</p>
      ) : q.isLoading ? (
        <div className="h-24 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" />
      ) : kinds.length === 0 ? (
        <p className="text-sm text-fg-muted">
          No words were made by two models yet. Try other models on a result, or run a list on
          several models, and the pairs show here.
        </p>
      ) : (
        <ul ref={coKindsRef} data-okuro-members="[data-dock-key]" className="divide-y divide-border-subtle"
          {...DOCK_LIST("What there is to judge")}>
          {kinds.map((k) => (
            <KindLine key={k.kind} name={names[k.kind] ?? k.kind} pairs={k.pairs} models={k.models} voted={k.voted}
              onJudge={() => setJudging(k.kind)} />
          ))}
        </ul>
      )}
      {ranked.map((r) => (
        <RankingTable key={r.kind} ranking={r} kindName={names[r.kind] ?? r.kind} />
      ))}
      {judging && (
        <ArenaSession kind={judging} kindName={names[judging] ?? judging} onClose={() => setJudging(null)} />
      )}
    </ProduceDock>
  );
}

/** One kind to judge: its pairs waiting — an element of the Arena's Dock, whose line at it is Judge. */
function KindLine({ name, pairs, models, voted, onJudge }: {
  name: string; pairs: number; models: number; voted: number; onJudge: () => void;
}) {
  const pick = useDockPick();
  const waiting = `${pairs} ${pairs === 1 ? "pair" : "pairs"} waiting`;
  const el = useDockElement(`kind:${name}`, { items: [
    { id: "el:judge", icon: Gavel, primary: true, disabled: pairs === 0, detail: waiting,
      label: `Judge ${name.toLowerCase()}`, onSelect: () => { pick?.clear("Judge"); onJudge(); } },
  ] }, { shape: "option" });
  return (
    <li {...el} data-okuro-value={`Judge ${name.toLowerCase()}`} data-okuro-detail={waiting}
      className="flex flex-wrap items-center gap-3 rounded-sm py-1.5">
      <p className="min-w-0 flex-1 text-sm text-fg">
        {name}
        <span className="ml-2 text-xs text-fg-muted">{waiting} · {models} models · {voted} judged</span>
      </p>
    </li>
  );
}

/** One kind's ranking: overall, then each criterion the picks tapped. */
function RankingTable({ ranking, kindName }: { ranking: ArenaRanking; kindName: string }) {
  const [crit, setCrit] = useState<string | null>(null);
  const shown = crit ? ranking.criteria.find((c) => c.criterion === crit) : null;
  const rows = shown ? shown.models : ranking.models;
  return (
    <section className="space-y-2" aria-label={`Ranking of ${kindName}`}>
      <h2 className="flex flex-wrap items-baseline gap-3 border-b border-border-subtle pb-1">
        <span className="text-sm text-fg">Ranking · {kindName}</span>
        <span className="text-xs text-fg-muted">{ranking.votes} {ranking.votes === 1 ? "pick" : "picks"}</span>
      </h2>
      {ranking.criteria.length > 0 && (
        <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Rank by">
          <Button size="xs" variant={crit == null ? "default" : "ghost"} aria-pressed={crit == null}
            onClick={() => setCrit(null)}>Overall</Button>
          {ranking.criteria.map((c) => (
            <Button key={c.criterion} size="xs" variant={crit === c.criterion ? "default" : "ghost"}
              aria-pressed={crit === c.criterion} onClick={() => setCrit(c.criterion)}>
              {c.name} · {c.votes}
            </Button>
          ))}
        </div>
      )}
      <table className="w-full text-xs">
        <thead>
          <tr className="text-left text-fg-muted">
            <th className="py-0.5 pr-3 font-normal">Rank</th>
            <th className="py-0.5 pr-3 font-normal">Model</th>
            <th className="py-0.5 pr-3 text-right font-normal">Rating</th>
            <th className="py-0.5 pr-3 text-right font-normal">Picks</th>
            <th className="whitespace-nowrap py-0.5 font-normal">Won · lost · even · both bad</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-subtle">
          {rows.map((m) => <RankRow key={m.model} m={m} />)}
        </tbody>
      </table>
    </section>
  );
}

function RankRow({ m }: { m: ArenaRow }) {
  return (
    <tr className={m.enough ? "text-fg" : "text-fg-muted"}>
      <td className="py-0.5 pr-3 tabular-nums">{m.rank ?? "–"}</td>
      <td className="py-0.5 pr-3 break-words">
        {m.name}
        {m.says ? <span className="ml-2 text-fg-subtle">{m.says}</span> : null}
      </td>
      <td className="py-0.5 pr-3 text-right tabular-nums">{m.enough ? m.rating : "–"}</td>
      <td className="py-0.5 pr-3 text-right tabular-nums">{m.votes}</td>
      <td className="py-0.5 tabular-nums">{m.won} · {m.lost} · {m.even} · {m.both_bad}</td>
    </tr>
  );
}

/** The judging itself: one pair at a time in the one lightbox. */
function ArenaSession({ kind, kindName, onClose }: { kind: MadeKind; kindName: string; onClose: () => void }) {
  const qc = useQueryClient();
  const criteria = useJudgeCriteria().data?.kinds?.[kind] ?? [];
  const [round, setRound] = useState(0);
  const [skip, setSkip] = useState<string[]>([]);
  const [taps, setTaps] = useState<string[]>([]);
  const [voted, setVoted] = useState<ArenaVote | null>(null);
  // the pair never refetches by itself: a refocus must not swap what is being judged
  const pq = useQuery({
    queryKey: [...ARENA_KEY, "pair", kind, round],
    queryFn: () => arenaApi.pair(kind, skip),
    staleTime: Infinity, gcTime: 0, refetchOnWindowFocus: false, retry: false,
  });
  const pair: ArenaPair | undefined = pq.data;
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: [...ARENA_KEY, "page"] });
    void qc.invalidateQueries({ queryKey: JUDGE_KEY });
  };
  const next = (passed?: string) => {
    if (passed) setSkip((s) => [...s, passed]);
    setTaps([]);
    setVoted(null);
    setRound((r) => r + 1);
  };
  const vote = useMutation({
    mutationFn: (outcome: ArenaOutcome) => arenaApi.vote({
      left: pair!.left!.id, right: pair!.right!.id, outcome, criteria: taps }),
    onSuccess: (v) => { setVoted(v); refresh(); },
    onError: (e: unknown) => toastError("Pick not saved", e),
  });
  const undo = useMutation({
    mutationFn: (id: number) => arenaApi.undo(id),
    onSuccess: () => { setVoted(null); refresh(); },
    onError: (e: unknown) => toastError("Not taken back", e),
  });
  const ready = !!pair?.pair && !!pair.left && !!pair.right;
  const label = (side: "A" | "B") => {
    if (!voted) return side;
    const who = side === "A" ? voted.reveal.left : voted.reveal.right;
    const won = (side === "A" && voted.outcome === "left") || (side === "B" && voted.outcome === "right");
    return `${side} · ${who.name}${won ? " · your pick" : ""}`;
  };
  const title = ready ? `Same words: “${pair!.words ?? ""}”` : `Arena · ${kindName}`;
  return (
    <CompareLightbox open onOpenChange={(o) => !o && onClose()} title={title}
      description={ready ? `${kindName} · ${pair!.left_to_judge} left to judge` : undefined}
      count={ready ? 2 : 0}
      top={!ready ? (
        pq.isError ? <p className="text-sm text-warning" role="alert">Could not read a pair — {pq.error.message}</p>
          : pq.isLoading ? <p className="text-sm text-fg-muted"><Loader2 className="mr-2 inline size-4 animate-spin" aria-hidden="true" />Finding a pair…</p>
            : <p className="text-sm text-fg-muted">Every pair of {kindName.toLowerCase()} is judged{skip.length ? ` (${skip.length} skipped)` : ""}.</p>
      ) : undefined}
      footer={ready ? (
        <ArenaFooter criteria={criteria} taps={taps} voted={voted}
          busy={vote.isPending || undo.isPending}
          onTap={(c) => setTaps((t) => (t.includes(c) ? t.filter((x) => x !== c) : [...t, c]))}
          onVote={(o) => vote.mutate(o)}
          onNext={() => next()}
          onSkip={() => next(pair!.pair!)}
          onUndo={() => voted && undo.mutate(voted.id)} />
      ) : undefined}>
      {ready && (
        <>
          <LightboxCell index={0} label={label("A")} item={pictureItem(pair!.left!.url, "A", pair!.left!.kind)} />
          <LightboxCell index={1} label={label("B")} item={pictureItem(pair!.right!.url, "B", pair!.right!.kind)} />
        </>
      )}
    </CompareLightbox>
  );
}

const PICKS: { outcome: ArenaOutcome; label: string }[] = [
  { outcome: "left", label: "A is better" },
  { outcome: "tie", label: "Tie" },
  { outcome: "both_bad", label: "Both bad" },
  { outcome: "right", label: "B is better" },
];

/** Before the pick: the four answers and what decided it. After: Next · Undo. */
function ArenaFooter({ criteria, taps, voted, busy, onTap, onVote, onNext, onSkip, onUndo }: {
  criteria: readonly JudgeCriterion[];
  taps: readonly string[];
  voted: ArenaVote | null;
  busy: boolean;
  onTap: (c: string) => void;
  onVote: (o: ArenaOutcome) => void;
  onNext: () => void;
  onSkip: () => void;
  onUndo: () => void;
}) {
  // CO-PRESENCE: the four picks (the user's vote — the guide never casts it) and, after it, Next pair.
  const { ref: coPicksRef } = useCopresenceTarget("ui:produce.arena-picks", "Which is better");
  const { ref: coNextRef } = useCopresenceTarget("ui:produce.arena-next", "Next pair");
  if (voted) {
    return (
      <div className="flex flex-wrap items-center gap-2">
        <Button ref={coNextRef} size="sm" onClick={onNext} disabled={busy}>Next pair</Button>
        <Button size="sm" variant="ghost" onClick={onUndo} disabled={busy}>
          <Undo2 aria-hidden="true" />Undo
        </Button>
      </div>
    );
  }
  return (
    <div className="space-y-1.5">
      {criteria.length > 0 && (
        <div className="flex flex-wrap items-center gap-1" role="group" aria-label="What decided it">
          <span className="mr-1 text-xs text-fg-muted">What decided it (optional)</span>
          {criteria.map((c) => {
            const on = taps.includes(c.id);
            return (
              <Button key={c.id} size="xs" variant={on ? "default" : "ghost"} aria-pressed={on}
                title={c.hint ?? undefined} onClick={() => onTap(c.id)}>
                {on ? <Check aria-hidden="true" /> : null}{c.name}
              </Button>
            );
          })}
        </div>
      )}
      <div ref={coPicksRef} className="flex flex-wrap items-center gap-2" role="group" aria-label="Which is better">
        {PICKS.map((p) => (
          <Button key={p.outcome} size="sm" variant={p.outcome === "left" || p.outcome === "right" ? "default" : "outline"}
            disabled={busy} onClick={() => onVote(p.outcome)}
            data-okuro-member="ui:produce.arena-picks" data-okuro-value={p.label}>
            {p.label}
          </Button>
        ))}
        <Button size="sm" variant="ghost" disabled={busy} onClick={onSkip}>Skip</Button>
      </div>
    </div>
  );
}
