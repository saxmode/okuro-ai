// <!-- AGENT_HEADER
// role: code
// purpose: THE FACT CHECK on the page (Film plan A3). A step that takes a kept
//   person, place or look parks when its FINAL words (after its translator)
//   lose or change one of their facts. The parked step says what — "The words
//   lost: sunglasses on the nose" — and offers two verbs: Edit the words (the
//   words that feed it get the focus; Resume checks them again) and Make
//   anyway (recorded on the step's take on the server; the run goes on with
//   those words). It also says plainly what the check cannot see. FactsHold
//   draws it on a canvas step (inside StudioContext); ShotFactsHold on a
//   shot's Keyframe / Clip in the Shots panel (outside it: it reads the step's
//   takes and talks to the run itself). Both share FactsBody; each registers
//   its own pointable controls (co-presence targets, ui_manual.json).
// index: FactsBody | FactsHold (canvas) | ShotFactsHold (Shots panel)
// AGENT_HEADER_END -->
import { useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useReactFlow } from "@xyflow/react";
import { PenLine, TriangleAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import { wires, type StudioNode } from "@/lib/studio-graph";
import {
  factsWaiting, factsWaitingIn, runRefusal, studioRunsApi, type FactsCheck, type NodeView,
} from "@/lib/studio-runs-api";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { useStudio } from "./studio-context";

const MEMBERS = "button";
type TargetRef = ReturnType<typeof useCopresenceTarget>["ref"];
/** What the check cannot see, in one line (media/studio_facts.CANNOT_SEE). */
const CANNOT_SEE = "okuro compares words only: a synonym, a paraphrase or a shade it cannot see — and never the picture the model makes.";

function FactsBody({ facts, busy, why, onEdit, onAnyway, editRef, anywayRef }: {
  facts: FactsCheck;
  busy: boolean;
  why: string | null;
  onEdit: () => void;
  onAnyway: () => void;
  editRef: TargetRef;
  anywayRef: TargetRef;
}) {
  const lost = facts.lost ?? [];
  const changed = facts.changed ?? [];
  return (
    <div className="space-y-1 rounded-sm border border-warning p-2" role="group"
      aria-label="The words lost a fact you keep" data-okuro-members={MEMBERS}>
      <p className="text-base text-warning">
        <TriangleAlert className="mr-1 inline size-4" />
        {facts.says || "The words lost a fact of what you keep."}
      </p>
      {(lost.length > 0 || changed.length > 0) && (
        <ul className="space-y-0.5 text-base text-fg" aria-label="Facts">
          {lost.map((f, i) => (
            <li key={`l${i}`}>{f.name ? `${f.name}: ` : ""}{f.fact}{f.before ? " — lost in its words" : " — not in its words"}</li>
          ))}
          {changed.map((c, i) => (
            <li key={`c${i}`}>{c.name ? `${c.name}: ` : ""}{c.fact} — the words say {c.now}, not {c.was}</li>
          ))}
        </ul>
      )}
      {facts.sent && (
        <p className="nowheel max-h-24 overflow-y-auto text-base text-fg-muted">The model would get: {facts.sent}</p>
      )}
      <div className="flex flex-wrap gap-1">
        <Button ref={editRef} type="button" variant="outline" size="sm" className="text-base" disabled={busy} onClick={onEdit}>
          <PenLine /> Edit the words
        </Button>
        <Button ref={anywayRef} type="button" variant="outline" size="sm" className="text-base" disabled={busy} onClick={onAnyway}>
          Make anyway
        </Button>
      </div>
      <p className="text-base text-fg-subtle">Edit the words, then press Resume: they are checked again. {CANNOT_SEE}</p>
      {why && <p className="text-base text-warning" role="alert">{why}</p>}
    </div>
  );
}

/** The parked step on the canvas: its lost facts, Edit the words, Make anyway. */
export function FactsHold({ node }: { node: StudioNode }) {
  const { run, doc, busy, actions } = useStudio();
  const flow = useReactFlow();
  const { ref: editRef } = useCopresenceTarget("ui:studio.facts-edit", "Edit the words");
  const { ref: anywayRef } = useCopresenceTarget("ui:studio.facts-anyway", "Make anyway");
  const facts = factsWaiting(run, node.id);
  if (!facts) return null;
  const edit = () => {
    // the Words that feed this step, else its own words (a step with roles)
    const from = wires(doc).find((e) => e.to === node.id && doc.nodes.find((n) => n.id === e.from)?.kind === "prompt")?.from;
    const target = from ?? node.id;
    try {
      void Promise.resolve(flow.fitView({ nodes: [{ id: target }], maxZoom: 1, duration: 200 })).catch(() => undefined);
    } catch {
      // no view to move yet: the focus below still takes the person there
    }
    window.setTimeout(() => {
      const box = document.querySelector<HTMLTextAreaElement>(`.react-flow__node[data-id="${CSS.escape(target)}"] textarea`);
      box?.focus();
    }, 0);
  };
  return (
    <FactsBody facts={facts} busy={busy && run?.state !== "parked"} why={null} onEdit={edit}
      onAnyway={() => actions.anyway()} editRef={editRef} anywayRef={anywayRef} />
  );
}

/** A shot's step in the Shots panel that waits on lost facts (read from its takes). */
export function ShotFactsHold({ view, flowId, disabled }: {
  view: NodeView | undefined;
  flowId: string | null | undefined;
  disabled: boolean;
}) {
  const qc = useQueryClient();
  const here = useRef<HTMLDivElement>(null);
  const [why, setWhy] = useState<string | null>(null);
  const { ref: editRef } = useCopresenceTarget("ui:studio.shots-facts-edit", "Edit the words");
  const { ref: anywayRef } = useCopresenceTarget("ui:studio.shots-facts-anyway", "Make anyway");
  const waits = factsWaitingIn(view);
  const anyway = useMutation({
    mutationFn: () => studioRunsApi.control(flowId!, waits!.run, "anyway"),
    onMutate: () => setWhy(null),
    onError: (e) => setWhy(runRefusal(e)?.message ?? "okuro could not be reached. Try again in a moment."),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ["studio", "film"] });
      void qc.invalidateQueries({ queryKey: ["studio", "film-run"] });
    },
  });
  if (!waits || !flowId) return null;
  // the shot's words: its "What changes" field, in the same shot card
  const edit = () => here.current?.closest("li")?.querySelector<HTMLTextAreaElement>("textarea")?.focus();
  return (
    <div ref={here}>
      <FactsBody facts={waits.facts} busy={disabled || anyway.isPending} why={why} onEdit={edit}
        onAnyway={() => anyway.mutate()} editRef={editRef} anywayRef={anywayRef} />
    </div>
  );
}
