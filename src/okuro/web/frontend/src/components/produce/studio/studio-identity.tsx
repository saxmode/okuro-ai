// <!-- AGENT_HEADER
// role: code
// purpose: THE SAME-PERSON CHECK on the page (Character I). After a step made a
//   picture or clip of a kept person, okuro's local vision model compares it
//   with the person's kept pictures. One that may not show the same person
//   waits for you — "This may not be the same person: Mia — a rounder face" —
//   with two verbs: Make again (a new take of that step, a new seed; the take
//   it made stays) and Keep it anyway (recorded on the take; the run goes on).
//   Unsure is never a wait: it is said under the result, as is kept anyway /
//   made again / not checked. It says plainly what the check can get wrong.
//   IdentityHold draws the wait on a canvas step (inside StudioContext);
//   ShotIdentityHold on a shot's Keyframe / Clip in the Shots panel (outside
//   it: it reads the step's takes and talks to the run itself); IdentityNote
//   the quiet line; SamePersonCheck the "Check same person" action on a kept
//   person's view (Cast and places); ViewSamePerson the answer under each
//   finished view in the Make views strip (the server checked it when the
//   view was made — media/views.on_view — this follows that check). Each
//   registers its own pointable controls (co-presence targets, ui_manual.json).
// index: IdentityBody | IdentityHold (canvas) | ShotIdentityHold (Shots panel) | IdentityNote |
//   SamePersonCheck (a kept person's view) | ViewSamePerson (a Make views tile)
// AGENT_HEADER_END -->
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw, ScanFace, UserX } from "lucide-react";
import { Button } from "@/components/ui/button";
import { castApi, samePersonWords, type SamePerson } from "@/lib/studio-cast-api";
import {
  identityNote, identityWaiting, identityWaitingIn, runRefusal, studioRunsApi,
  type IdentityCheck, type NodeView,
} from "@/lib/studio-runs-api";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { useStudio } from "./studio-context";

const MEMBERS = "button";
type TargetRef = ReturnType<typeof useCopresenceTarget>["ref"];
/** What the check can get wrong, in one line (media/studio_identity: a local
 *  vision model, calibrated on neutral face pictures — never a face-recognition score). */
const CAN_BE_WRONG = "okuro's local vision model compares the faces; it can be wrong, mostly on lookalikes and on faces it cannot see well.";
const OFFLINE = "okuro could not be reached. Try again in a moment.";

function IdentityBody({ identity, busy, why, onAgain, onKeep, againRef, keepRef }: {
  identity: IdentityCheck;
  busy: boolean;
  why: string | null;
  onAgain: () => void;
  onKeep: () => void;
  againRef: TargetRef;
  keepRef: TargetRef;
}) {
  const people = (identity.checks ?? []).filter((c) => c.same === "no");
  const byWords = identity.by_words ?? [];
  return (
    <div className="space-y-1 rounded-sm border border-warning p-2" role="group"
      aria-label="This may not be the same person" data-okuro-members={MEMBERS}>
      <p className="text-base text-warning">
        <UserX className="mr-1 inline size-4" />
        {identity.says || "This may not be the same person."}
      </p>
      {people.length > 1 && (
        <ul className="space-y-0.5 text-base text-fg" aria-label="People">
          {people.map((c) => (
            <li key={c.cast}>{c.name ?? "The kept person"}{c.reasons?.length ? ` — ${c.reasons.join("; ")}` : ""}</li>
          ))}
        </ul>
      )}
      {byWords.length > 0 && (
        <p className="text-base text-fg-muted">
          This step gets {byWords.join(" and ")} only as words — the model never saw {byWords.length > 1 ? "their" : "the"} picture.
        </p>
      )}
      <div className="flex flex-wrap gap-1">
        <Button ref={againRef} type="button" variant="outline" size="sm" className="text-base" disabled={busy} onClick={onAgain}>
          <RefreshCw /> Make again
        </Button>
        <Button ref={keepRef} type="button" variant="outline" size="sm" className="text-base" disabled={busy} onClick={onKeep}>
          Keep it anyway
        </Button>
      </div>
      <p className="text-base text-fg-subtle">{CAN_BE_WRONG}</p>
      {why && <p className="text-base text-warning" role="alert">{why}</p>}
    </div>
  );
}

/** The step on the canvas whose picture may not show the kept person: Make again, Keep it anyway. */
export function IdentityHold({ node }: { node: { id: string } }) {
  const { run, busy, actions } = useStudio();
  const { ref: againRef } = useCopresenceTarget("ui:studio.identity-again", "Make again");
  const { ref: keepRef } = useCopresenceTarget("ui:studio.identity-keep", "Keep it anyway");
  const waits = identityWaiting(run, node.id);
  if (!waits) {
    const note = identityNote(run?.nodes?.[node.id]?.identity);
    return note ? <IdentityNote text={note} /> : null;
  }
  return (
    <IdentityBody identity={waits} busy={busy && run?.state !== "parked"} why={null}
      onAgain={() => actions.again()} onKeep={() => actions.keep()} againRef={againRef} keepRef={keepRef} />
  );
}

/** A shot's step in the Shots panel whose take may not show the kept person (read from its takes). */
export function ShotIdentityHold({ view, flowId, disabled }: {
  view: NodeView | undefined;
  flowId: string | null | undefined;
  disabled: boolean;
}) {
  const qc = useQueryClient();
  const [why, setWhy] = useState<string | null>(null);
  const { ref: againRef } = useCopresenceTarget("ui:studio.shots-identity-again", "Make again");
  const { ref: keepRef } = useCopresenceTarget("ui:studio.shots-identity-keep", "Keep it anyway");
  const waits = identityWaitingIn(view);
  const answer = useMutation({
    mutationFn: (action: "again" | "keep") => studioRunsApi.control(flowId!, waits!.run, action),
    onMutate: () => setWhy(null),
    onError: (e) => setWhy(runRefusal(e)?.message ?? OFFLINE),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ["studio", "film"] });
      void qc.invalidateQueries({ queryKey: ["studio", "film-run"] });
    },
  });
  if (!waits || !flowId) return null;
  return (
    <IdentityBody identity={waits.identity} busy={disabled || answer.isPending} why={why}
      onAgain={() => answer.mutate("again")} onKeep={() => answer.mutate("keep")} againRef={againRef} keepRef={keepRef} />
  );
}

/** The quiet line of a check that does not wait: unsure, kept anyway, made again, not checked. */
export function IdentityNote({ text }: { text: string }) {
  return <p className="text-base text-fg-muted" role="status"><ScanFace className="mr-1 inline size-4" />{text}</p>;
}

const OPEN: ReadonlySet<string> = new Set(["waiting", "checking"]);
/** How often an open check is asked again. */
const POLL_MS = 2000;

/** "Check same person" on a kept person's view: is it still the person of the
 *  other views? The answer follows itself while okuro is still looking. */
export function SamePersonCheck({ castId, asset }: { castId: string; asset: string }) {
  const { ref } = useCopresenceTarget("ui:studio.cast-same-person", "Check same person");
  const [asked, setAsked] = useState(false);
  const [why, setWhy] = useState<string | null>(null);
  const first = useMutation({
    mutationFn: () => castApi.samePerson(castId, asset),
    onMutate: () => setWhy(null),
    onError: (e) => setWhy(runRefusal(e)?.message ?? OFFLINE),
    onSuccess: () => setAsked(true),
  });
  const open = asked && !!first.data && OPEN.has(first.data.state);
  const follow = useQuery({
    queryKey: ["studio", "same-person", castId, asset],
    queryFn: () => castApi.samePersonGet(castId, asset),
    enabled: open,
    refetchInterval: (q) => (q.state.data && !OPEN.has(q.state.data.state) ? false : POLL_MS),
  });
  const got: SamePerson | undefined = (open && follow.data) || first.data;
  const words = samePersonWords(got);
  const busy = first.isPending || (!!got && OPEN.has(got.state));
  return (
    <div className="space-y-0.5">
      <Button ref={ref} type="button" size="sm" variant="ghost" className="h-auto px-1 text-base"
        disabled={busy} onClick={() => first.mutate()} aria-label="Check same person">
        <ScanFace /> {busy ? "Checking…" : "Check same person"}
      </Button>
      {words && (
        <p role="status" className={got?.same === "no" ? "text-warning" : "text-fg-muted"}>{words}</p>
      )}
      {why && <p role="alert" className="text-warning">{why}</p>}
    </div>
  );
}

/** A finished view's same-person answer under its tile in the Make views strip:
 *  the server started the check when the view was made (media/views.on_view);
 *  this follows it — short words for a narrow tile, the whole answer as its title. */
export function ViewSamePerson({ castId, asset }: { castId: string; asset: string }) {
  const got = useQuery({
    queryKey: ["studio", "same-person", castId, asset],
    queryFn: () => castApi.samePersonGet(castId, asset),
    refetchInterval: (q) => (q.state.data && !OPEN.has(q.state.data.state) ? false : POLL_MS),
    retry: false,
  });
  const v = got.data;
  if (!v?.state || v.state === "skipped") return null;
  const short = OPEN.has(v.state) ? "Checking…"
    : v.state !== "done" ? "Not checked"
      : v.same === "yes" ? "Same person" : v.same === "no" ? "Not the same?"
        : v.face === false ? "No clear face" : "Not sure";
  const whole = samePersonWords(v) ?? "Checking it is the same person…";
  return (
    <span role="status" aria-label={whole} title={whole}
      className={`block truncate ${v.same === "no" ? "text-warning" : "text-fg-muted"}`}>
      {short}
    </span>
  );
}
