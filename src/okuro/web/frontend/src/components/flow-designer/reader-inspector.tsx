// <!-- AGENT_HEADER
// role: code
// purpose: okuro-flow inspector controls for the reader — which okuro
//   artifacts the flow links (search + link, remove) and which section of a
//   linked artifact the selected node is anchored to.
// index: ArtifactLinks | NodeAnchorField
// AGENT_HEADER_END -->
import { Search, X } from "lucide-react";
import React from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { flowDesignerApi, type ArtifactHit, type ReaderArtifact } from "@/lib/api";
import { useCopresenceTarget } from "@/shell/chat/copresence";

import { loadArtifact } from "./reader-data";

function useArtifacts(ids: readonly string[]): Record<string, ReaderArtifact | null> {
  const [got, setGot] = React.useState<Record<string, ReaderArtifact | null>>({});
  const key = ids.join(",");
  React.useEffect(() => {
    let live = true;
    for (const id of key ? key.split(",") : []) {
      loadArtifact(id)
        .then((d) => live && setGot((m) => (m[id] === d ? m : { ...m, [id]: d })))
        .catch(() => live && setGot((m) => ({ ...m, [id]: null })));
    }
    return () => {
      live = false;
    };
  }, [key]);
  return got;
}

/** The flow's linked artifacts: the reader shows them, one tab each. */
export function ArtifactLinks({ linked, onChange }: { linked: readonly string[]; onChange: (next: string[]) => void }) {
  const { ref: coLinksRef } = useCopresenceTarget("ui:flow.reader-links", "Artifacts linked to the flow");
  const docs = useArtifacts(linked);
  const [q, setQ] = React.useState("");
  const [res, setRes] = React.useState<{ term: string; hits: ArtifactHit[]; error: string } | null>(null);
  const [open, setOpen] = React.useState(false);
  const term = q.trim();

  React.useEffect(() => {
    if (!open) return;
    let live = true;
    const t = setTimeout(() => {
      flowDesignerApi
        .searchArtifacts(term, 12)
        .then((r) => live && setRes({ term, hits: r.artifacts, error: "" }))
        .catch((e: unknown) => live && setRes({ term, hits: [], error: String((e as Error)?.message || e) }));
    }, 250);
    return () => {
      live = false;
      clearTimeout(t);
    };
  }, [term, open]);

  const answered = res && res.term === term ? res : null;
  return (
    <div ref={coLinksRef} data-okuro-members="button, input" className="fd-artlinks">
      {linked.length === 0 && <div className="fd-none">no artifact linked</div>}
      {linked.map((id, i) => {
        const d = docs[id];
        return (
          <div className="fd-pedit" key={id}>
            <span style={{ flex: 1, fontSize: 11 }} title={id}>
              {i + 1}. {d ? d.artifact.title || id : d === null ? `missing (${id.slice(0, 8)})` : "…"}
            </span>
            <Button
              variant="ghost"
              size="icon-xs"
              className="text-destructive"
              aria-label={`unlink ${d?.artifact.title || id}`}
              onClick={() => onChange(linked.filter((x) => x !== id))}
            >
              <X size={13} />
            </Button>
          </div>
        );
      })}
      {open ? (
        <div className="fd-artsearch">
          <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <Search size={13} aria-hidden />
            <Input
              autoFocus
              className="h-8 flex-1"
              placeholder="search reports, plans… or paste an id"
              aria-label="search artifacts"
              value={q}
              onChange={(e) => setQ(e.target.value)}
              onKeyDown={(e) => e.key === "Escape" && setOpen(false)}
            />
            <Button variant="ghost" size="icon-xs" aria-label="close artifact search" onClick={() => setOpen(false)}>
              <X size={13} />
            </Button>
          </div>
          {!answered && <div className="fd-none">searching…</div>}
          {answered?.error && <div className="fd-none">{answered.error}</div>}
          {answered && !answered.error && !answered.hits.length && <div className="fd-none">nothing found</div>}
          {answered?.hits.map((h) => {
            const on = linked.includes(h.id);
            return (
              <button
                key={h.id}
                type="button"
                className="fd-arthit"
                disabled={on}
                aria-label={`link ${h.title || h.id}`}
                onClick={() => onChange([...linked, h.id])}
              >
                <span className="fd-arthit-title">{h.title || h.id}</span>
                <span className="fd-arthit-meta">
                  {/* "partial": still being written (artifacts.status) — never linked believing it done */}
                  {[h.kind, h.status === "partial" ? "partial" : null, h.project, (h.created_at || "").slice(0, 10)]
                    .filter(Boolean)
                    .join(" · ")}
                  {on ? " · linked" : ""}
                </span>
              </button>
            );
          })}
        </div>
      ) : (
        <Button variant="link" size="xs" className="h-auto px-0" onClick={() => setOpen(true)}>
          + link an artifact
        </Button>
      )}
    </div>
  );
}

/** An option's words for a block: a row by its text (its first cell leads),
 *  an item by its number, a paragraph by ¶n. */
function blockLabel(b: { kind: string; key: string; text: string }): string {
  const t = b.text.length > 48 ? b.text.slice(0, 47) + "…" : b.text;
  if (b.kind === "item") return `${b.key}. ${t}`;
  if (b.kind === "p") return `¶${b.key} ${t}`;
  return t;
}

/** Which section — or which row / item / paragraph of it — this node stands for. */
export function NodeAnchorField({
  anchor,
  artifacts,
  onChange,
}: {
  anchor: string | undefined;
  artifacts: readonly string[];
  onChange: (next: string | undefined) => void;
}) {
  const { ref: coAnchorRef } = useCopresenceTarget("ui:flow.node-anchor", "Section of the selected node");
  const docs = useArtifacts(artifacts);
  if (!artifacts.length) return null;
  return (
    <div ref={coAnchorRef} data-okuro-members="select">
      <div className="k" style={{ marginTop: 6 }}>
        reader section
      </div>
      <select
        className="fd-anchorsel"
        aria-label="section of the linked artifact this node stands for"
        value={anchor || ""}
        onChange={(e) => onChange(e.target.value || undefined)}
      >
        <option value="">— none —</option>
        {artifacts.map((id) => {
          const d = docs[id];
          return (
            <optgroup key={id} label={d?.artifact.title || id}>
              {(d?.headings ?? []).flatMap((h) => [
                <option key={h.slug} value={`${id}#${h.slug}`}>
                  {"  ".repeat(Math.max(0, h.level - 1)) + h.text}
                </option>,
                // its rows / items / paragraphs: a node can stand for one of them
                ...(d?.blocks ?? [])
                  .filter((b) => b.slug === h.slug)
                  .map((b) => (
                    <option key={b.ref} value={`${id}#${b.ref}`}>
                      {"  ".repeat(Math.max(0, h.level)) + "› " + blockLabel(b)}
                    </option>
                  )),
              ])}
            </optgroup>
          );
        })}
      </select>
    </div>
  );
}
