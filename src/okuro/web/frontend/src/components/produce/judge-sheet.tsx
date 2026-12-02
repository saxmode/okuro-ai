// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · the JUDGE SHEET on one Made result (owner 2026-11-04, paraphrased: judge
//   the models, in normal okuro and inside an isolation). Overall = the thumbs, as they are
//   (better.Thumbs: they already teach Auto and a Recipe's verdicts); then one
//   row per criterion of the result's kind — the server's data file, never a
//   list here — with three quick taps (good / ok / poor; a second tap on the
//   same step clears it; every row skippable); free tags with autocomplete
//   from the tags already used; the existing note (better.NoteBox). Each tap
//   is one write on the server (POST /api/made/{id}/judge), so a thumb or a
//   note given in between is never lost. Mount it with one line:
//   `<JudgeSheet item={item} />` — or, where the thumbs and the note already
//   show (the Made lightbox's footer), `<JudgeButton item={item} />`: a
//   "Judge" toggle that opens the criteria and tags in one compact row and
//   stays open while the lightbox walks to the next result.
//   A kind the data file has no criteria for shows Overall and the note only.
//   useJudgeToggle is the same toggle for a host whose button is the Dock's (the Made
//   lightbox: "Judge" in its Dock line, the sheet below the picture).
// index: JudgeSheet | JudgeButton | useJudgeToggle | CriterionRow | TagsBox | useJudgeCriteria
// AGENT_HEADER_END -->
import { useId, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Scale, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { toastError } from "@/lib/error-toast";
import {
  JUDGE_KEY, judgeApi, type JudgeCriterion, type JudgeState, type JudgeStep,
} from "@/lib/judge-api";
import type { MadeItem } from "@/lib/make-api";
import { cn } from "@/lib/utils";
import { NoteBox, Thumbs } from "./better";

/** The criteria per kind and the tags used — one read, shared by every sheet. */
export function useJudgeCriteria() {
  return useQuery({ queryKey: [...JUDGE_KEY, "criteria"], queryFn: judgeApi.criteria, staleTime: 60_000 });
}

/** The sheet. `overall` / `note`: show the thumbs and the note (off where the
 *  host already shows them); `inline`: the rows side by side, for a footer. */
export function JudgeSheet({ item, note = true, overall = true, inline = false }: {
  item: MadeItem; note?: boolean; overall?: boolean; inline?: boolean;
}) {
  const qc = useQueryClient();
  const cq = useJudgeCriteria();
  const [state, setState] = useState<JudgeState>(item.judge ?? {});
  const [seen, setSeen] = useState(item.judge);
  // a fresh read of the item (another tab, the server's answer) wins
  if (seen !== item.judge) {
    setSeen(item.judge);
    setState(item.judge ?? {});
  }
  // taps in flight: only the last answer replaces what the sheet shows, so
  // an earlier answer arriving late never undoes a later tap
  const inFlight = useRef(0);
  const save = useMutation({
    mutationFn: (body: { criteria?: Record<string, JudgeStep | null>; tags?: string[] }) => {
      inFlight.current += 1;
      return judgeApi.judge(item.id, body);
    },
    onSettled: () => { inFlight.current -= 1; },
    onSuccess: (r) => {
      if (inFlight.current <= 1) setState(r.judge ?? {});
      void qc.invalidateQueries({ queryKey: ["made", "item", item.id] });
      void qc.invalidateQueries({ queryKey: JUDGE_KEY });
    },
    onError: (e: unknown) => {
      setState(item.judge ?? {});
      toastError("Not saved", e);
    },
  });
  const criteria = cq.data?.kinds?.[item.kind] ?? [];
  const steps = cq.data?.scale ?? [];
  const tap = (c: string, step: JudgeStep) => {
    const next = state.criteria?.[c] === step ? null : step;
    const crit = { ...(state.criteria ?? {}) };
    if (next) crit[c] = next;
    else delete crit[c];
    setState({ ...state, criteria: crit });
    save.mutate({ criteria: { [c]: next } });
  };
  const setTags = (tags: string[]) => {
    setState({ ...state, tags });
    save.mutate({ tags });
  };
  return (
    <section className={inline ? "flex min-w-0 flex-wrap items-center gap-x-5 gap-y-1" : "min-w-0 space-y-1.5"}
      aria-label="Judge this one" data-slot="judge-sheet">
      {overall && item.can_rate && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <span className="w-36 shrink-0 text-xs text-fg-muted" title={cq.data?.overall?.hint ?? undefined}>
            {cq.data?.overall?.name ?? "Overall"}
          </span>
          <Thumbs item={item} />
        </div>
      )}
      {cq.isError ? (
        <p className="text-xs text-warning" role="alert">Could not read the criteria — {cq.error.message}</p>
      ) : (
        criteria.map((c) => (
          <CriterionRow key={c.id} criterion={c} steps={steps} value={state.criteria?.[c.id] ?? null}
            inline={inline} onTap={(s) => tap(c.id, s)} />
        ))
      )}
      <TagsBox tags={state.tags ?? []} used={cq.data?.tags ?? []} inline={inline} onChange={setTags} />
      {note && <NoteBox key={item.id} id={item.id} initial={item.comment} compact />}
    </section>
  );
}

/** The sheet stays open (or closed) while the lightbox walks between results. */
let judgeOpen = false;

/** "Judge": opens the criteria and tags beside the thumbs and the note a host
 *  already shows. In a flex-wrap row the open sheet takes a row of its own. */
/** The Judge toggle without a button of its own: whether the result's kind has criteria,
 *  whether the sheet is open (kept from result to result), how many criteria were tapped. */
export function useJudgeToggle(item: MadeItem | null | undefined) {
  const cq = useJudgeCriteria();
  const [open, setOpen] = useState(judgeOpen);
  const available = !!(item && cq.data?.kinds?.[item.kind]?.length);
  const tapped = Object.keys(item?.judge?.criteria ?? {}).length;
  const toggle = () => { judgeOpen = !open; setOpen(!open); };
  return { available, open: available && open, toggle, tapped };
}

export function JudgeButton({ item }: { item: MadeItem }) {
  const cq = useJudgeCriteria();
  const [open, setOpen] = useState(judgeOpen);
  const tapped = Object.keys(item.judge?.criteria ?? {}).length;
  if (!(cq.data?.kinds?.[item.kind]?.length)) return null;
  return (
    <>
      <Button variant={open ? "default" : "outline"} size="sm" aria-expanded={open}
        title="Judge it on each criterion: good, ok or poor"
        onClick={() => { judgeOpen = !open; setOpen(!open); }}>
        <Scale aria-hidden="true" />
        Judge{tapped ? ` · ${tapped}` : ""}
      </Button>
      {open && (
        <div className="basis-full">
          <JudgeSheet item={item} overall={false} note={false} inline />
        </div>
      )}
    </>
  );
}

/** One criterion: its name (the hint in the title) and the three steps. */
function CriterionRow({ criterion, steps, value, inline, onTap }: {
  criterion: JudgeCriterion;
  steps: readonly { id: JudgeStep; name: string }[];
  value: JudgeStep | null;
  inline?: boolean;
  onTap: (step: JudgeStep) => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1" role="group" aria-label={criterion.name}>
      <span className={cn("shrink-0 text-xs text-fg", !inline && "w-36")} title={criterion.hint ?? undefined}>{criterion.name}</span>
      <div className="flex items-center gap-1">
        {steps.map((s) => (
          <Button key={s.id} size="xs" variant={value === s.id ? "default" : "ghost"}
            aria-pressed={value === s.id}
            title={value === s.id ? `${criterion.name}: ${s.name}. Press again to clear it.` : `${criterion.name}: ${s.name}`}
            onClick={() => onTap(s.id)}>
            {s.name}
          </Button>
        ))}
      </div>
    </div>
  );
}

/** Free tags: chips to remove, a box to add one (Enter), the tags already used offered. */
function TagsBox({ tags, used, inline, onChange }: {
  tags: readonly string[];
  used: readonly { tag: string; n: number }[];
  inline?: boolean;
  onChange: (tags: string[]) => void;
}) {
  const [text, setText] = useState("");
  const listId = useId();
  const add = () => {
    const t = text.trim().replace(/\s+/g, " ").toLowerCase();
    setText("");
    if (t && !tags.includes(t)) onChange([...tags, t]);
  };
  return (
    <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Tags">
      <span className={cn("shrink-0 text-xs text-fg-muted", !inline && "w-36")}>Tags</span>
      {tags.map((t) => (
        <span key={t} className="inline-flex items-center gap-0.5 rounded-md border border-border-subtle bg-surface-subtle pl-1.5 text-xs text-fg">
          {t}
          <Button variant="ghost" size="icon-xs" aria-label={`Remove the tag ${t}`}
            onClick={() => onChange(tags.filter((x) => x !== t))}>
            <X aria-hidden="true" />
          </Button>
        </span>
      ))}
      <form className="min-w-0" onSubmit={(e) => { e.preventDefault(); add(); }}>
        <input value={text} onChange={(e) => setText(e.target.value)} list={listId} maxLength={40}
          placeholder="Add a tag…" aria-label="Add a tag"
          className={cn("w-32 min-w-0 rounded-md border border-border-subtle bg-surface-elevated px-2 py-0.5 text-xs text-fg",
            "placeholder:text-fg-subtle focus:outline-none focus:ring-1 focus:ring-border")} />
        <datalist id={listId}>
          {used.filter((u) => !tags.includes(u.tag)).map((u) => <option key={u.tag} value={u.tag} />)}
        </datalist>
      </form>
    </div>
  );
}
