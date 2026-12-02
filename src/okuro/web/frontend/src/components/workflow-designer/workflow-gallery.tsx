// <!-- AGENT_HEADER
// role: code
// purpose: /workflows landing — find, open or start a drawn workflow.
// AGENT_HEADER_END -->
import { Plus, Search, Workflow } from "lucide-react";
import React from "react";
import { useNavigate } from "react-router";

import { Button } from "@/components/ui/button";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { workflowApi, type WorkflowSummary } from "@/lib/api";
import { formatAge } from "@/lib/format";

export function WorkflowGallery() {
  const navigate = useNavigate();
  // CO-PRESENCE: New workflow is a step of okuro's guide.
  const { ref: coNew } = useCopresenceTarget("ui:workflows.new", "New workflow");
  const [items, setItems] = React.useState<WorkflowSummary[]>([]);
  const [search, setSearch] = React.useState("");
  const [loading, setLoading] = React.useState(true);

  React.useEffect(() => {
    let live = true;
    workflowApi
      .list()
      .then((r) => live && (setItems(r.workflows), setLoading(false)))
      .catch(() => live && setLoading(false));
    return () => {
      live = false;
    };
  }, []);

  const q = search.trim().toLowerCase();
  const shown = q
    ? items.filter(
        (w) => w.name.toLowerCase().includes(q) || w.description.toLowerCase().includes(q),
      )
    : items;

  return (
    <div className="wf-gallery h-full w-full overflow-y-auto p-6">
      {/* R1 (86b8f1f0) — THE LEAF TITLE IS THE SHELL'S. `TopicBar` renders
          `<h1 class="c-title">Workflows</h1>` above this pane, so the
          gallery's own h1 is gone; it was a 28px title at y 227 under the
          shell's 32px one. The icon and the sentence stay: the sentence is
          what tells you this leaf is NOT /flow. */}
      <div className="mb-5 flex items-center gap-3">
        <Workflow className="h-5 w-5 text-accent" />
        <div className="flex-1">
          <p className="text-xs text-fg-muted">
            Node graphs arranged by hand and compiled to an orchestrator plan —
            no decomposition, no LLM.
          </p>
        </div>
        <div className="relative">
          <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-fg-subtle" />
          <input
            className="wf-input w-field-sm pl-7"
            placeholder="search"
            aria-label="Search workflows"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <Button ref={coNew} onClick={() => navigate("/work/workflows?view=new")}>
          <Plus className="h-4 w-4" />
          New workflow
        </Button>
      </div>

      {loading ? (
        <div className="fd-placeholder">loading…</div>
      ) : shown.length === 0 ? (
        <div className="fd-placeholder">
          {items.length === 0
            ? "No workflows yet. A workflow is a drawing: one node per part, edges for dependencies."
            : "Nothing matches that search."}
        </div>
      ) : (
        <div className="wf-grid">
          {shown.map((w) => (
            <button
              key={w.id}
              className="wf-card"
              onClick={() => navigate(`/work/workflows/${encodeURIComponent(w.id)}`)}
            >
              <span className="wf-card-name">{w.name}</span>
              {w.description && <span className="wf-card-desc">{w.description}</span>}
              <span className="wf-card-meta">
                <span>{w.node_count} nodes</span>
                <span>{w.edge_count} edges</span>
                <span>{formatAge(w.updated_at)}</span>
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
