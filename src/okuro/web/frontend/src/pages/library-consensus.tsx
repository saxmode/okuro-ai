import { useEffect, useMemo, useState, type FormEvent } from "react";
import { knowCorporaScope, usePublishViewContext } from "@/shell/chat/view-context";
import { Link } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { GitCompare, Loader2, Play } from "lucide-react";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { FieldLabel } from "@/components/ui/form-primitives";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { StatusBadge } from "@/components/ui/status-badge";
import { Switch } from "@/components/ui/switch";
import { toast } from "@/components/ui/toast";
import {
  citationLabel,
  consensusApi,
  contradictionRows,
  formatConsensusEstimate,
  type ConsensusCitation,
  type ConsensusFile,
  type ConsensusRun,
  type ConsensusStatus,
} from "@/lib/consensus-api";
import { formatAge } from "@/lib/format";
import { projectsApi } from "@/lib/projects-api";
import type { ColorClass } from "@/types/api";

/**
 * KNOW/CORPORA · COMPARE — what the uploaded files say about one topic: the
 * points they agree on, the points they contradict, what none of them
 * answers, each cited by page / slide / timestamp. Mounted by
 * `shell/mounts/know-corpora.tsx`.
 *
 * Backend: /api/library/consensus (src/okuro/web/app.py →
 * okuro.library.consensus). One LLM call per run; the estimate makes none.
 */

const fileDetailPath = (id: string) => `/know/corpora/${encodeURIComponent(id)}?view=files`;

/** Radix Select cannot hold "" as a value. */
const ALL = "__all__";

const H2 = "text-xs font-medium case-label tracking-wider text-fg-muted";

function statusTone(s: ConsensusStatus): ColorClass {
  if (s === "ok") return "success";
  if (s === "partial") return "warning";
  return "error";
}

function useProjectSlugs(): string[] {
  const { data } = useQuery({
    queryKey: ["projects", "slugs"],
    queryFn: () => projectsApi.list(),
    staleTime: 60_000,
  });
  return useMemo(
    () => (data?.projects ?? []).map((p) => p.slug).sort((a, b) => a.localeCompare(b)),
    [data],
  );
}

/** The value after it has stopped changing for `ms`. */
function useSettled<T>(value: T, ms: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return settled;
}

export function LibraryConsensusPage() {
  const qc = useQueryClient();
  const slugs = useProjectSlugs();

  const [topic, setTopic] = useState("");
  const [project, setProject] = useState("");
  const [writeKg, setWriteKg] = useState(false);
  const [openRunId, setOpenRunId] = useState<string | null>(null);
  usePublishViewContext(knowCorporaScope("compare"), {
    mode: "librarian",
    project: project || undefined,
    query: topic ? { search: topic } : undefined,
    focus: openRunId ? { kind: "consensus_run", id: openRunId } : null,
  });

  const settledTopic = useSettled(topic.trim(), 500);
  const estimate = useQuery({
    queryKey: ["library-consensus", "estimate", settledTopic, project],
    queryFn: () => consensusApi.estimate(settledTopic, project || undefined),
    enabled: settledTopic.length >= 3,
  });

  const runs = useQuery({
    queryKey: ["library-consensus", "runs", project],
    queryFn: () => consensusApi.list(project || undefined),
  });

  const run = useMutation({
    mutationFn: () =>
      consensusApi.run({ topic: topic.trim(), project: project || undefined, write_kg: writeKg }),
    onSuccess: ({ run: r }) => {
      qc.setQueryData(["library-consensus", "run", r.id], { run: r });
      void qc.invalidateQueries({ queryKey: ["library-consensus", "runs"] });
      setOpenRunId(r.id);
      if (r.status === "failed") toast.error(r.error ?? "The comparison failed.");
    },
    onError: (e: Error) => toast.error(e.message),
  });

  const opened = useQuery({
    queryKey: ["library-consensus", "run", openRunId],
    queryFn: () => consensusApi.get(openRunId!),
    enabled: openRunId !== null,
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (topic.trim().length >= 3 && !run.isPending) run.mutate();
  };

  const past = runs.data?.runs ?? [];

  return (
    <div className="flex w-full flex-col gap-6">
      <form className="flex flex-col gap-3" onSubmit={submit}>
        <div className="flex flex-wrap items-end gap-4">
          <div className="min-w-field-xs flex-1">
            <FieldLabel>Topic</FieldLabel>
            <Input
              value={topic}
              onChange={(e) => setTopic(e.target.value)}
              placeholder="e.g. how long onboarding should take"
              aria-label="Topic"
            />
          </div>
          <div className="min-w-field-xs">
            <FieldLabel>Project</FieldLabel>
            <Select value={project || ALL} onValueChange={(v) => setProject(v === ALL ? "" : v)}>
              <SelectTrigger id="consensus-project">
                <SelectValue placeholder="All projects" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ALL}>All projects</SelectItem>
                {slugs.map((s) => (
                  <SelectItem key={s} value={s}>
                    {s}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <label className="flex items-center gap-2 pb-2 text-sm">
            <Switch checked={writeKg} onCheckedChange={setWriteKg} />
            <span>Also write to knowledge graph</span>
          </label>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <Button type="submit" className="gap-2" disabled={topic.trim().length < 3 || run.isPending}>
            {run.isPending ? <Loader2 className="animate-spin" /> : <Play />} Run
          </Button>
          <span className="text-sm text-fg-muted" aria-live="polite">
            {settledTopic.length < 3
              ? "Type a topic of 3 or more characters."
              : estimate.isFetching
                ? "Counting sources…"
                : estimate.data
                  ? formatConsensusEstimate(estimate.data)
                  : ""}
          </span>
        </div>
      </form>

      {run.isPending ? (
        <div className="flex items-center gap-2 py-6 text-sm text-fg-muted">
          <Loader2 className="size-4 animate-spin" /> Reading the sources and comparing them…
        </div>
      ) : openRunId === null ? (
        past.length === 0 && (
          <EmptyState
            icon={<GitCompare className="size-6" />}
            title="Compare sources"
            description="Name a topic and okuro reads what your uploaded files say about it. You get where they agree, where they contradict each other, and what none of them answers, each with a page, slide or time reference."
          />
        )
      ) : opened.isLoading ? (
        <div className="flex justify-center py-10 text-fg-muted">
          <Loader2 className="size-5 animate-spin" />
        </div>
      ) : opened.data ? (
        <RunResult run={opened.data.run} />
      ) : null}

      {past.length > 0 && (
        <section className="flex flex-col gap-3">
          <h2 className={H2}>Previous runs</h2>
          <ul className="flex flex-col rounded-lg border border-border">
            {past.map((r) => (
              <li key={r.id} className="border-b border-border-subtle last:border-b-0">
                <button
                  type="button"
                  onClick={() => setOpenRunId(r.id)}
                  aria-current={r.id === openRunId ? "true" : undefined}
                  className="flex w-full items-center gap-3 px-4 py-3 text-left text-sm hover:bg-surface-elevated aria-[current]:bg-surface-elevated"
                >
                  <span className="w-16 shrink-0">
                    <StatusBadge tone={statusTone(r.status)} label={r.status} showDot />
                  </span>
                  <span className="min-w-0 flex-1 truncate text-fg">{r.topic}</span>
                  <span className="text-xs tabular-nums text-fg-subtle">
                    {r.file_count} sources · {r.agreement_count} agree · {r.contradiction_count} contradict
                  </span>
                  {r.project && <span className="font-mono text-xs text-fg-muted">{r.project}</span>}
                  <span className="text-xs text-fg-subtle">{formatAge(r.created_at)}</span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

// ── One run ──────────────────────────────────────────────────────────

function CitationChip({ c, files }: { c: ConsensusCitation; files: ConsensusFile[] }) {
  const label = citationLabel(c, files);
  return (
    <Link
      to={fileDetailPath(c.file_id)}
      title={c.verified ? undefined : "This locator was not among the excerpts read"}
      className="inline-flex items-center rounded-full border border-border px-2 py-0.5 font-mono text-xs text-fg-muted hover:border-accent hover:text-fg"
    >
      {label}
      {!c.verified && " ?"}
    </Link>
  );
}

function RunResult({ run }: { run: ConsensusRun }) {
  const files = run.files ?? [];
  const agreements = run.result.agreements ?? [];
  const rows = (run.result.contradictions ?? []).flatMap(contradictionRows);
  const open = run.result.open ?? [];

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-center gap-3">
        <StatusBadge tone={statusTone(run.status)} label={run.status} showDot />
        <span className="text-sm text-fg">{run.topic}</span>
        {run.kg_written > 0 && (
          <span className="text-xs text-fg-subtle">{run.kg_written} written to knowledge graph</span>
        )}
        {run.error && <span className="text-xs text-fg-muted">{run.error}</span>}
      </div>

      <section className="flex flex-col gap-3">
        <h2 className={H2}>Sources</h2>
        {files.length === 0 ? (
          <p className="text-sm text-fg-muted">No uploaded file matched this topic.</p>
        ) : (
          <div className="overflow-hidden rounded-md border border-border-subtle">
            <table className="w-full text-sm">
              <thead className="bg-surface-subtle text-2xs case-label tracking-wider text-tertiary">
                <tr>
                  <th className="px-3 py-2 text-left">#</th>
                  <th className="px-3 py-2 text-left">Source</th>
                  <th className="px-3 py-2 text-left">Locators</th>
                  <th className="px-3 py-2 text-right">Match</th>
                </tr>
              </thead>
              <tbody>
                {files.map((f) => (
                  <tr key={f.file_id} className="border-t border-border-subtle">
                    <td className="px-3 py-2 font-mono text-xs text-fg-muted">{f.label}</td>
                    <td className="px-3 py-2">
                      <Link to={fileDetailPath(f.file_id)} className="text-fg hover:underline">
                        {f.title}
                      </Link>
                    </td>
                    <td className="px-3 py-2 font-mono text-xs text-fg-muted">
                      {[...new Set(f.locators.map((l) => l ?? "text"))].join(", ")}
                    </td>
                    <td className="px-3 py-2 text-right text-xs tabular-nums text-fg-subtle">
                      {f.best_similarity === null ? "—" : f.best_similarity.toFixed(2)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {run.status !== "failed" && (
        <>
          <section className="flex flex-col gap-3">
            <h2 className={H2}>Agreements</h2>
            {agreements.length === 0 ? (
              <p className="text-sm text-fg-muted">No claim is made by two or more sources.</p>
            ) : (
              <ul className="flex flex-col gap-2">
                {agreements.map((a, i) => (
                  <li key={i} className="flex flex-wrap items-center gap-2 text-sm text-fg">
                    <span>{a.claim}</span>
                    {a.sources.map((c, j) => (
                      <CitationChip key={j} c={c} files={files} />
                    ))}
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="flex flex-col gap-3">
            <h2 className={H2}>Contradictions</h2>
            {rows.length === 0 ? (
              <p className="text-sm text-fg-muted">No contradiction between sources found.</p>
            ) : (
              <div className="overflow-hidden rounded-md border border-border-subtle">
                <table className="w-full table-fixed text-sm">
                  <thead className="bg-surface-subtle text-2xs case-label tracking-wider text-tertiary">
                    <tr>
                      <th className="w-1/5 px-3 py-2 text-left">Point</th>
                      <th className="px-3 py-2 text-left">Source A says</th>
                      <th className="px-3 py-2 text-left">Source B says</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((r, i) => (
                      <tr key={i} className="border-t border-border-subtle align-top">
                        <td className="px-3 py-2 text-fg-muted">{r.point}</td>
                        <td className="px-3 py-2">
                          <span className="flex flex-col items-start gap-1">
                            <span className="text-fg">{r.a.position}</span>
                            <CitationChip c={r.a} files={files} />
                          </span>
                        </td>
                        <td className="px-3 py-2">
                          <span className="flex flex-col items-start gap-1">
                            <span className="text-fg">{r.b.position}</span>
                            <CitationChip c={r.b} files={files} />
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="flex flex-col gap-3">
            <h2 className={H2}>Open questions</h2>
            {open.length === 0 ? (
              <p className="text-sm text-fg-muted">None named.</p>
            ) : (
              <ul className="flex list-disc flex-col gap-1 pl-5 text-sm text-fg">
                {open.map((q, i) => (
                  <li key={i}>{q}</li>
                ))}
              </ul>
            )}
          </section>
        </>
      )}
    </div>
  );
}
