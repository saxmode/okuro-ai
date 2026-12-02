// <!-- AGENT_HEADER
// role: code
// purpose: okuro-flow reader data — one cached load per linked artifact per
//   page (the reader, the inspector's anchor picker and the reader page share
//   it) and the reader's own address.
// index: loadArtifact | forgetArtifacts | readerHref
// AGENT_HEADER_END -->
import { flowDesignerApi, type ReaderArtifact } from "@/lib/api";

const PAYLOADS = new Map<string, Promise<ReaderArtifact>>();

/** The reader payload of one artifact, fetched once per page. */
export function loadArtifact(id: string): Promise<ReaderArtifact> {
  let p = PAYLOADS.get(id);
  if (!p) {
    p = flowDesignerApi.readerArtifact(id);
    p.catch(() => PAYLOADS.delete(id));
    PAYLOADS.set(id, p);
  }
  return p;
}

/** Drop what this page loaded (a report got a new version): the next read fetches again. */
export function forgetArtifacts(): void {
  PAYLOADS.clear();
}

/** The reader on its own, shareable: /work/flow/<id>?reader=1[&artifact=…][&at=…] */
export function readerHref(flowId: string, artifactId?: string | null, slug?: string | null): string {
  const q = new URLSearchParams({ reader: "1" });
  if (artifactId) q.set("artifact", artifactId);
  if (slug) q.set("at", slug);
  return `/work/flow/${encodeURIComponent(flowId)}?${q.toString()}`;
}
