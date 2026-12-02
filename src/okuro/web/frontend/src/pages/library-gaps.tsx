import { useMemo, useState } from "react";
import { knowCorporaScope, usePublishViewContext } from "@/shell/chat/view-context";
import { Link } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileText, Loader2, Map as MapIcon, Play } from "lucide-react";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { FieldLabel } from "@/components/ui/form-primitives";
import { MetricCard } from "@/components/ui/metric-card";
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
import { TH, THEAD_ROW } from "@/components/schedule/cells";
import { DetailDrawer } from "@/components/knowledge/detail-drawer";
import {
  countsOf,
  estimateLine,
  evidenceLabel,
  GAP_CLASSES,
  libraryApi,
  rowsOf,
  type GapClass,
  type GapCoverage,
  type GapRun,
} from "@/lib/library-api";
import { formatAge } from "@/lib/format";
import { projectsApi } from "@/lib/projects-api";
import type { ColorClass } from "@/types/api";

/**
 * KNOW/CORPORA · GAPS — what a project asks about that no ingested file
 * covers. Mounted by `shell/mounts/know-corpora.tsx`.
 *
 * Backend: /api/library/gaps (src/okuro/web/app.py → okuro.library.gaps).
 * The estimate is read before the click so the cost is visible; a run is one
 * LLM call unless the saved needs are reused.
 */

const fileDetailPath = (id: string) => `/know/corpora/${encodeURIComponent(id)}?view=files`;

const CLASS_LABEL: Record<GapClass, string> = {
  missing: "Missing",
  thin: "Thin",
  covered: "Covered",
  unscored: "Not scored",
};

const CLASS_HINT: Record<GapClass, string> = {
  missing: "No ingested document answers this.",
  thin: "One document, or only a weak match.",
  covered: "Two or more documents answer this.",
  unscored: "The embed service was down. Nothing was checked.",
};

/** Gap class → the shared role vocabulary (lib/status-vocabulary.ts). */
const CLASS_TONE: Record<GapClass, ColorClass> = {
  missing: "error",
  thin: "warning",
  covered: "success",
  unscored: "neutral",
};

const RUN_TONE: Record<GapRun["status"], ColorClass> = {
  ok: "success",
  partial: "warning",
  failed: "error",
};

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

export function LibraryGapsPage() {
  const qc = useQueryClient();
  const slugs = useProjectSlugs();
  const [project, setProject] = useState("");
  const [refresh, setRefresh] = useState(false);
  const [evidence, setEvidence] = useState<string | null>(null);

  usePublishViewContext(knowCorporaScope("gaps"), { mode: "librarian", project: project || undefined });
  const latest = useQuery({
    queryKey: ["library-gaps", "latest", project],
    queryFn: () => libraryApi.latest(project),
    enabled: !!project,
  });
  const estimate = useQuery({
    queryKey: ["library-gaps", "estimate", project, refresh],
    queryFn: () => libraryApi.estimate(project, refresh),
    enabled: !!project,
  });

  const runMutation = useMutation({
    mutationFn: () => libraryApi.run(project, refresh),
    onSuccess: (res) => {
      qc.setQueryData(["library-gaps", "latest", project], { run: res.run });
      void qc.invalidateQueries({ queryKey: ["library-gaps", "estimate", project] });
      setRefresh(false);
      if (res.run.status === "failed") toast.error("Gap map failed", { description: res.run.error ?? undefined });
    },
    onError: (err: Error) => toast.error("Gap map failed", { description: err.message }),
  });

  const run = latest.data?.run ?? null;
  const est = estimate.data;
  const running = runMutation.isPending;

  return (
    <div className="flex w-full flex-col gap-6">
      <section className="flex flex-wrap items-end gap-3">
        <div className="min-w-field-xs">
          <FieldLabel>Project</FieldLabel>
          <Select value={project} onValueChange={setProject}>
            <SelectTrigger id="gaps-project">
              <SelectValue placeholder="Pick a project" />
            </SelectTrigger>
            <SelectContent>
              {slugs.map((s) => (
                <SelectItem key={s} value={s}>
                  {s}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        {project && est?.cached_needs && (
          <label className="flex items-center gap-2 type-small text-fg-muted">
            <Switch size="sm" checked={refresh} onCheckedChange={setRefresh} aria-label="Re-read sources" />
            Re-read sources
          </label>
        )}
        <Button
          disabled={!project || running || est?.raw_items === 0}
          onClick={() => runMutation.mutate()}
        >
          {running ? <Loader2 className="animate-spin" /> : <Play />} Run
        </Button>
        {project && (
          <span className="type-small text-fg-muted">
            {estimate.isLoading ? "Estimating…" : estimateLine(est)}
          </span>
        )}
      </section>

      {!project ? (
        <EmptyState
          icon={<MapIcon className="size-6" />}
          title="Pick a project"
          description="A gap map lists what a project asks about: its open todos, charter, progress, thoughts and handovers. Each question is searched in the uploaded files, and missing means no file answers it yet."
        />
      ) : latest.isLoading ? (
        <div className="flex justify-center py-16 text-fg-muted">
          <Loader2 className="size-5 animate-spin" />
        </div>
      ) : !run ? (
        <EmptyState
          icon={<MapIcon className="size-6" />}
          title="No gap map yet"
          description={running ? "Running…" : "Run one to see which questions the uploaded files answer."}
        />
      ) : (
        <GapRunView run={run} onOpenReport={(id) => setEvidence(`art:${id}`)} />
      )}

      <DetailDrawer nodeId={evidence} onClose={() => setEvidence(null)} onSelect={setEvidence} />
    </div>
  );
}

function GapRunView({ run, onOpenReport }: { run: GapRun; onOpenReport: (artifactId: string) => void }) {
  const counts = countsOf(run);
  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-center gap-3 type-small text-fg-muted">
        <StatusBadge tone={RUN_TONE[run.status]} label={run.status} showDot />
        <span>{formatAge(run.created_at)}</span>
        <span>
          {run.coverage.length} needs · {run.summary.needs_from === "cache" ? "saved needs" : "freshly read"}
        </span>
        {run.summary.sources_changed && <span>Sources changed since the needs were read.</span>}
        {run.artifact_id && (
          <Button variant="outline" size="sm" onClick={() => onOpenReport(run.artifact_id!)}>
            <FileText /> Report
          </Button>
        )}
      </div>
      {run.error && <p className="type-small text-fg-muted">{run.error}</p>}

      {run.coverage.length > 0 && (
        <div className="grid grid-cols-3 gap-3">
          <MetricCard label="Covered" value={counts.covered} />
          <MetricCard label="Thin" value={counts.thin} />
          <MetricCard label="Missing" value={counts.missing} />
        </div>
      )}

      {GAP_CLASSES.map((cls) => {
        const rows = rowsOf(run, cls);
        return rows.length ? <GapTable key={cls} cls={cls} rows={rows} /> : null;
      })}
    </div>
  );
}

function GapTable({ cls, rows }: { cls: GapClass; rows: GapCoverage[] }) {
  return (
    <section className="flex flex-col gap-2">
      <div className="flex items-center gap-3">
        <StatusBadge tone={CLASS_TONE[cls]} label={`${CLASS_LABEL[cls]} · ${rows.length}`} showDot />
        <span className="type-small text-fg-muted">{CLASS_HINT[cls]}</span>
      </div>
      <div className="overflow-x-auto rounded-lg border border-border">
        <table className="w-full text-xs">
          <thead className="border-b border-border bg-surface">
            <tr className={THEAD_ROW}>
              <th className={TH}>Topic</th>
              <th className={TH}>Question</th>
              <th className={TH}>Why</th>
              <th className={TH}>Evidence</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={`${r.topic}-${r.question}`} className="border-t border-border-subtle">
                <td className="px-3 py-2 align-top font-medium text-fg">{r.topic}</td>
                <td className="px-3 py-2 align-top text-fg">{r.question}</td>
                <td className="px-3 py-2 align-top text-fg-muted">{r.why_it_matters}</td>
                <td className="px-3 py-2 align-top">
                  {r.evidence.length === 0 ? (
                    <span className="text-fg-muted">{cls === "unscored" ? "—" : "none"}</span>
                  ) : (
                    <ul className="flex flex-col gap-1">
                      {r.evidence.map((e) => (
                        <li key={e.file_id}>
                          <Link to={fileDetailPath(e.file_id)} className="text-fg hover:underline">
                            {e.title ?? e.file_id}
                          </Link>{" "}
                          <span className="font-mono text-tertiary">{evidenceLabel(e)}</span>
                          {!e.in_project && (
                            <span className="text-tertiary"> · {e.project ?? "no project"}</span>
                          )}
                        </li>
                      ))}
                    </ul>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
