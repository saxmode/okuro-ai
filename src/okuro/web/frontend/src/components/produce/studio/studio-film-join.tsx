// <!-- AGENT_HEADER
// role: code
// purpose: "Join into one film" in Studio's Shots panel (Film plan A4): the
//   film's locked clips, in shot order, become ONE clip in Made. Enabled only
//   when the cut is complete (every shot has a locked clip) and not joined yet;
//   otherwise it says why in the server's plain words (which shots have no
//   locked clip, a join under way, "this cut is joined already: version N").
//   While the join runs it shows its progress (clips ready, then "putting the
//   clips together" — never "steps", J's word for a Studio node) from the one job surface
//   (GET /api/jobs/{id}, hooks/use-job) — or when it waits (the quiet hours);
//   a failed join says why. Then every joined version links to its Made item,
//   newest first, and names the one that matches the cut NOW: a changed lock
//   makes Join produce a new version and the older one stays. The server
//   decides everything (lib/studio-film-join-api); nothing is kept here.
//   Rendered inside the Shots panel (outside StudioContext and, in tests,
//   outside a router: the Made link is a plain link there).
// index: JoinFilm | MadeLink
// AGENT_HEADER_END -->
import { useEffect, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Film } from "lucide-react";
import { Link, useInRouterContext } from "react-router";
import { Button } from "@/components/ui/button";
import { useJob } from "@/hooks/use-job";
import { isSettled, succeeded, waitsUntil } from "@/lib/jobs-api";
import { joinApi, joinKey, joinRefusal, madeHref } from "@/lib/studio-film-join-api";
import type { FilmView } from "@/lib/studio-films-api";
import { plainReason } from "@/lib/studio-flows-api";
import { useCopresenceTarget } from "@/shell/chat/copresence";

const MEMBERS = "button, a";

function MadeLink({ asset, children }: { asset: string; children: ReactNode }) {
  const routed = useInRouterContext();
  const cls = "text-accent underline-offset-2 hover:underline";
  return routed
    ? <Link to={madeHref(asset)} className={cls}>{children}</Link>
    : <a href={madeHref(asset)} className={cls}>{children}</a>;
}

/** The join of one film: the button, its progress, the joined versions. */
export function JoinFilm({ film, scope }: { film: FilmView; scope: string }) {
  const qc = useQueryClient();
  const { ref: coJoinRef } = useCopresenceTarget("ui:studio.shots-join", "Join into one film");
  const { ref: coJoinedRef } = useCopresenceTarget("ui:studio.shots-joined", "Joined film");
  // the cut's takes are part of the key: a changed lock reads the join again
  const cut = film.cut.shots.map((s) => s.take ?? "-").join(",");
  const view = useQuery({
    queryKey: [...joinKey(scope, film.id), cut],
    queryFn: () => joinApi.get(film.id),
    retry: false,
  });
  const [started, setStarted] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const data = view.data;
  const following = started ?? (data?.joining ? data.job?.id ?? null : null);
  const job = useJob(following);
  const settled = isSettled(job.data);
  useEffect(() => {
    if (following && settled) void qc.invalidateQueries({ queryKey: joinKey(scope, film.id) });
  }, [following, settled, qc, scope, film.id]);
  const start = useMutation({
    mutationFn: () => joinApi.start(film.id),
    onMutate: () => setProblem(null),
    onSuccess: (h) => {
      setStarted(h.job_id);
      void qc.invalidateQueries({ queryKey: joinKey(scope, film.id) });
    },
    onError: (e) => {
      const r = joinRefusal(e);
      if (r?.code === "busy" && r.jobId) setStarted(r.jobId);
      else setProblem(r?.message ?? plainReason(e, "The film was not joined."));
      void qc.invalidateQueries({ queryKey: joinKey(scope, film.id) });
    },
  });
  const running = !!following && !settled;
  const failed = !!job.data && settled && !succeeded(job.data);
  const p = job.data?.progress;
  // clips made alike, then the parts put together (never "steps": a step is a Studio node)
  const doing = job.data?.status === "requeued"
    ? `The join ${waitsUntil(job.data.not_before)}.`
    : p && p.total && p.done >= p.total ? "Joining… putting the clips together"
      : p && p.total ? `Joining… ${p.done} of ${p.total} clips ready` : "Joining…";
  const versions = data?.versions ?? [];
  return (
    <section className="space-y-2 rounded-sm border border-border-subtle p-2" aria-label="Join into one film"
      data-okuro-members={MEMBERS}>
      <div className="flex flex-wrap items-center gap-2">
        <Button ref={coJoinRef} type="button" size="sm" className="text-base"
          disabled={!data?.can_join || running || start.isPending} onClick={() => start.mutate()}>
          <Film /> Join into one film
        </Button>
        {running && <span className="text-fg-muted" role="status">{doing}</span>}
      </div>
      {view.isError && <p className="text-fg-muted">okuro could not read this film's joins.</p>}
      {!running && data?.says && <p className="text-fg-muted">{data.says}</p>}
      {failed && (
        <p className="text-warning" role="alert">
          The join did not finish: {job.data?.error || job.data?.reason || "it stopped"}
        </p>
      )}
      {problem && <p className="text-warning" role="alert">{problem}</p>}
      {versions.length > 0 && (
        <ul ref={coJoinedRef} className="space-y-1" aria-label="Joined versions" data-okuro-members={MEMBERS}>
          {versions.map((v) => (
            <li key={v.asset} className={v.matches ? "text-fg" : "text-fg-muted"}>
              <MadeLink asset={v.asset}>Version {v.version} in Made</MadeLink>
              {v.matches ? " · this cut" : " · an earlier cut"}
              {v.duration_s ? ` · ${Math.round(v.duration_s)} s` : ""}
              {` · ${v.shots} shot${v.shots === 1 ? "" : "s"}`}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
