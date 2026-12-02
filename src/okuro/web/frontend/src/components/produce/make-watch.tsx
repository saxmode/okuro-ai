// <!-- AGENT_HEADER
// role: code
// purpose: "You can leave; a notice arrives when it is done" (p3 M11). Make
//   hands every request it starts to this app-wide watcher, which follows it
//   while the user is anywhere in okuro and raises one notice when it
//   finishes, with a way straight to Made. Mounted once, inside the router.
// index: trackMakeJob | useTrackedJobs | MakeWatcher
// AGENT_HEADER_END -->
import { useEffect, useSyncExternalStore } from "react";
import { useNavigate } from "react-router";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "@/components/ui/toast";
import { makeApi, type MakeJob } from "@/lib/make-api";

const NOUN: Record<string, string> = {
  draw: "picture", film: "clip", speak: "voice", write: "text",
  compose: "piece", shape: "3D object", see: "answer", listen: "text",
};

const tracked = new Map<string, MakeJob | null>();
const listeners = new Set<() => void>();
let version = 0;

function emit() {
  version += 1;
  listeners.forEach((l) => l());
}

/** Follow one request until it ends; a notice is raised when it does. */
export function trackMakeJob(job: MakeJob): void {
  tracked.set(job.id, job);
  emit();
}

/** The requests this browser is following, newest first. */
export function useTrackedJobs(): MakeJob[] {
  useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => version,
  );
  return [...tracked.values()].filter((j): j is MakeJob => !!j).reverse();
}

const ACTIVE = new Set(["waiting", "running"]);
const POLL_MS = 2500;

export function MakeWatcher() {
  const navigate = useNavigate();
  const qc = useQueryClient();
  useEffect(() => {
    let stop = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    // A reload forgets what this tab was following; the server does not. Pick
    // up every request still in line so its notice still arrives.
    void makeApi
      .jobs()
      .then(({ jobs }) => {
        for (const j of jobs) if (ACTIVE.has(j.state) && !tracked.has(j.id)) tracked.set(j.id, j);
        emit();
      })
      .catch(() => {});
    const tick = async () => {
      const following = [...tracked.values()].some((j) => j && ACTIVE.has(j.state));
      if (following) {
        try {
          const { jobs } = await makeApi.jobs();
          for (const j of jobs) {
            const before = tracked.get(j.id);
            if (!before) continue;
            tracked.set(j.id, j);
            if (ACTIVE.has(before.state) && !ACTIVE.has(j.state)) {
              // Made and Make's line read the new result without a reload.
              void qc.invalidateQueries({ queryKey: ["made"] });
              void qc.invalidateQueries({ queryKey: ["make", "state"] });
              const noun = NOUN[j.ability] ?? "result";
              if (j.state === "done") {
                toast.success(`Your ${noun} is ready`, {
                  description: j.words.length > 60 ? `${j.words.slice(0, 60)}…` : j.words,
                  action: {
                    label: "Open in Made",
                    onClick: () => navigate("/deliver/produce?view=made"),
                  },
                });
              } else if (j.state === "failed") {
                toast.error(`Your ${noun} could not be made`, { description: j.error ?? undefined });
              }
            }
          }
          emit();
        } catch {
          /* offline for a moment — the next tick tries again */
        }
      }
      if (!stop) timer = setTimeout(tick, POLL_MS);
    };
    timer = setTimeout(tick, POLL_MS);
    return () => {
      stop = true;
      if (timer) clearTimeout(timer);
    };
  }, [navigate, qc]);
  return null;
}
