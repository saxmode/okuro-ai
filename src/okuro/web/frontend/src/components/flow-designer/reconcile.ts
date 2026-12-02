// <!-- AGENT_HEADER
// role: code
// purpose: okuro-flow <-> report RECONCILE — the toast's words (what changed
//   since the pair last agreed) and the exact request the okuro chat gets
//   when the user asks okuro to bring the two in step. Pure: no React, no API.
// index: toastTitle | summaryLines | reconcilePrompt
// AGENT_HEADER_END -->
import type { SyncPair } from "@/lib/api";

const plural = (n: number, one: string, many = one + "s") => `${n} ${n === 1 ? one : many}`;
const quote = (s: string) => `“${s.length > 48 ? s.slice(0, 47) + "…" : s}”`;

/** The toast's question for a pair that moved. */
export function toastTitle(pair: SyncPair): string {
  if (pair.state === "flow-changed") return "Flow changed — update the report?";
  if (pair.state === "report-changed") return "Report changed — update the flow?";
  if (pair.state === "both") return "Flow and report both changed — bring them in step?";
  if (pair.state === "anchors-broken") return "Nodes point at sections that are gone — re-anchor them?";
  return "";
}

/** What changed, in at most four short lines. */
export function summaryLines(pair: SyncPair): string[] {
  const out: string[] = [];
  const f = pair.flow;
  if (f) {
    const parts: string[] = [];
    if (f.edited.length) parts.push(`${plural(f.edited.length, "node")} edited (${f.edited.slice(0, 2).map((e) => quote(e.title || e.id)).join(", ")}${f.edited.length > 2 ? ", …" : ""})`);
    if (f.added.length) parts.push(`${plural(f.added.length, "node")} added`);
    if (f.removed.length) parts.push(`${plural(f.removed.length, "node")} removed`);
    if (f.edges_added || f.edges_removed) parts.push(`${plural(f.edges_added + f.edges_removed, "connection")} changed`);
    if (parts.length) out.push("Flow: " + parts.join(" · "));
  }
  const r = pair.report;
  if (r) {
    const parts: string[] = [];
    if (r.edited.length) parts.push(`${plural(r.edited.length, "section")} edited (${r.edited.slice(0, 2).map((e) => quote(e.text)).join(", ")}${r.edited.length > 2 ? ", …" : ""})`);
    if (r.added.length) parts.push(`${plural(r.added.length, "section")} added`);
    if (r.removed.length) parts.push(`${plural(r.removed.length, "section")} removed`);
    if (parts.length) out.push("Report: " + parts.join(" · "));
    if (pair.artifact_version && pair.artifact_version !== pair.artifact_id) out.push("The report has a newer version.");
  }
  const gone = pair.anchors_broken || [];
  if (gone.length)
    out.unshift(
      `Section gone for ${plural(gone.length, "node")}: ${gone.slice(0, 2).map((b) => `${quote(b.title || b.node_id)} → #${b.slug}`).join(", ")}${gone.length > 2 ? ", …" : ""}`,
    );
  return out.slice(0, 4);
}

export interface ReconcileContext {
  flowId: string;
  flowName: string;
  pair: SyncPair;
  reportTitle: string;
  reportKind: string;
  reportProject: string | null;
  /** node id -> its section slug, for the nodes that name one */
  anchors: Record<string, string>;
}

/**
 * THE REQUEST okuro gets. Precise on purpose: the ids it needs, the sync point,
 * the difference, the order of work, the tools by name (the model may use
 * them, the user never sees them named in the answer), the co-presence moves
 * that make the work visible, and the one call that closes the loop.
 */
export function reconcilePrompt(c: ReconcileContext): string {
  const p = c.pair;
  const version = p.artifact_version || p.artifact_id;
  const node = (id: string) => `node:flow.${c.flowId}.${id}`;
  const section = (slug: string) => `section:${version}.${slug}`;
  const lines: string[] = [];
  const gone = p.anchors_broken || [];
  const direction =
    p.state === "flow-changed" ? "Update the REPORT so it matches the flow."
      : p.state === "report-changed" ? "Update the FLOW so it matches the report."
        : p.state === "anchors-broken" ? "Re-anchor the flow nodes whose report section is gone."
          : "Both sides changed: bring them in step — the report takes the flow's node changes, the flow takes the report's section changes.";
  lines.push(`Bring the okuro flow “${c.flowName}” (flow id ${c.flowId}) and its linked report “${c.reportTitle}” (artifact ${version}) back in step. ${direction}`);
  lines.push(`They last agreed at ${p.synced_at ?? "an unknown time"} (flow rev ${p.flow_rev_at_sync ?? "?"}, report version ${p.artifact_version_at_sync ?? p.artifact_id}). Now: flow rev ${p.flow_rev ?? "?"}, report version ${version}.`);
  lines.push("");
  lines.push("What changed since then:");
  const f = p.flow;
  if (f) {
    for (const e of f.edited) {
      const was = e.fields.map((k) => `${k}: ${JSON.stringify(e.was[k] ?? "")} → ${JSON.stringify(e.now[k] ?? "")}`).join("; ");
      const sec = c.anchors[e.id] ? ` — section ${section(c.anchors[e.id]!)}` : "";
      lines.push(`- flow node ${e.id} edited (${was}) — ${node(e.id)}${sec}`);
    }
    for (const a of f.added) lines.push(`- flow node ${a.id} added (“${a.title}”) — ${node(a.id)}`);
    for (const r of f.removed) lines.push(`- flow node ${r.id} removed (“${r.title}”)`);
    if (f.edges_added || f.edges_removed) lines.push(`- ${f.edges_added} connection(s) added, ${f.edges_removed} removed`);
  }
  const r = p.report;
  if (r) {
    for (const s of r.edited) lines.push(`- report section edited: “${s.text}” — ${section(s.slug)}`);
    for (const s of r.added) lines.push(`- report section added: “${s.text}” — ${section(s.slug)}`);
    for (const s of r.removed) lines.push(`- report section removed: “${s.text}”`);
  }
  for (const b of gone)
    lines.push(
      `- flow node ${b.node_id} (“${b.title}”) points at section #${b.slug}, which report version ${b.artifact_id} does not have — ${b.suggest ? `its likely successor is “${b.suggest.text}” (${section(b.suggest.slug)})` : "no heading with the same number; pick the right one or clear the anchor"} — ${node(b.node_id)}`,
    );
  lines.push("");
  lines.push("Do it in this order, and let me SEE it on the page:");
  lines.push(`1. Show me what changed: ui_point with stops at the changed nodes and sections listed above (at most 6).`);
  lines.push(`2. Read both: flow_designer_get id=${c.flowId}; artifact_get ${version}.`);
  const reportStep = p.state !== "report-changed" && p.state !== "anchors-broken";
  const flowStep = p.state !== "flow-changed" || gone.length > 0;
  if (reportStep) {
    lines.push(
      `3. Update the report: write its FULL updated markdown as a new version — artifact_write(kind="${c.reportKind}", title=${JSON.stringify(c.reportTitle)}${c.reportProject ? `, project="${c.reportProject}"` : ""}, body=<the whole report>, supersedes="${version}"). Change only what the flow changes require (the sections of the changed nodes); keep every other line word for word, including images and tables. Before you write, ui_point at the section you are changing.`,
    );
  }
  let step = 3;
  if (flowStep) {
    const reanchor = gone.length
      ? ` Re-anchor the nodes listed above as pointing at a gone section: pass artifacts=["${version}"] and set each one's anchor to the heading of that version that now holds its content (or "" when none does); keep every other anchor.`
      : " Keep anchors.";
    lines.push(
      `${reportStep ? step + 1 : step}. Update the flow: flow_designer_save id=${c.flowId} with the WHOLE graph from flow_designer_get — every node, edge, position and the viewport copied; change only the nodes of the changed sections, keep node ids, colours, icons and images.${reanchor} Before you save, ui_point at the node you are changing.`,
    );
  }
  if (reportStep) step += 1;
  if (flowStep) step += 1;
  lines.push(`${step}. Finish with flow_designer_sync id=${c.flowId} action=mark — it points the flow at the new report version and records that the two agree. It refuses while a node points at a gone section. Without it the change shows up again.`);
  lines.push("");
  lines.push("Then answer in two short sentences: what you changed, on which side.");
  return lines.join("\n");
}
