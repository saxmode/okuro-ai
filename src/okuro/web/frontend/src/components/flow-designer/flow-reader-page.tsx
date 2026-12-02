// <!-- AGENT_HEADER
// role: code
// purpose: The okuro-flow reader ON ITS OWN — /work/flow/<id>?reader=1
//   [&artifact=<id>][&at=<heading slug>]: the flow's linked artifacts, full
//   width, shareable, no canvas. A MODE of the flow address (like ?embed=1).
// index: FlowReaderPage
// AGENT_HEADER_END -->
import React from "react";

import { flowDesignerApi, type FlowDesignerDetail } from "@/lib/api";

import { parseAnchor } from "./artifact-headings";
import { ArtifactReader } from "./artifact-reader";

export function FlowReaderPage({ flowId, artifact, at }: { flowId: string; artifact?: string | null; at?: string | null }) {
  const [flow, setFlow] = React.useState<FlowDesignerDetail | null>(null);
  const [err, setErr] = React.useState<string | null>(null);
  React.useEffect(() => {
    let live = true;
    flowDesignerApi
      .get(flowId)
      .then((d) => live && setFlow(d))
      .catch((e: unknown) => live && setErr(String((e as Error)?.message || e)));
    return () => {
      live = false;
    };
  }, [flowId]);

  const artifactIds = flow?.graph.artifacts ?? [];
  const anchors = React.useMemo(
    () =>
      ((flow?.graph.nodes ?? []) as { id: string; data?: { anchor?: unknown } }[]).flatMap((n) => {
        const a = parseAnchor(n.data?.anchor);
        return a ? [{ nodeId: n.id, artifact: a.artifact, slug: a.slug }] : [];
      }),
    [flow],
  );
  const start = artifact && artifactIds.includes(artifact) ? artifact : (artifactIds[0] ?? null);
  const focus = React.useMemo(() => (start && at ? { artifact: start, slug: at } : null), [start, at]);

  if (err) return <div className="art-reader art-error" role="alert">This flow could not be loaded ({err}).</div>;
  if (!flow) return <div className="art-reader art-loading">Loading…</div>;
  return (
    <div className="flex h-full w-full flex-col" data-testid="flow-reader-page">
      <div className="art-pagebar">
        <a href={`/work/flow/${encodeURIComponent(flow.id)}`}>← {flow.name}</a>
        <span>reader</span>
      </div>
      <div className="min-h-0 flex-1">
        <ArtifactReader artifactIds={artifactIds} anchors={anchors} focus={focus} flowId={flow.id} standalone initialArtifact={start} />
      </div>
    </div>
  );
}
