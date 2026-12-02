// <!-- AGENT_HEADER
// role: code
// purpose: Node inspector for the workflow designer — every field of the
//   compiler's node contract, editable, with role constrained to the live
//   catalogue so an invalid role cannot be authored.
// AGENT_HEADER_END -->
import React from "react";
import { STEP, STEP_LOWER } from "@/lib/nouns";

import { Switch } from "@/components/ui/switch";
import type { RoleInfo } from "@/types/api";

import {
  COMPLEXITIES,
  DEFAULT_COMPLEXITY,
  DEFAULT_RISK,
  JOB_LABEL_MAX,
  JOB_ROLE,
  RISKS,
  jobArgsSummary,
  jobOf,
  jobRunsAgent,
  nodeIssues,
  type Complexity,
  type DecisionGateData,
  type NodeData,
  type Risk,
} from "./contract";

interface Props {
  nodeId: string;
  data: NodeData;
  roles: RoleInfo[];
  /** Phases already on the canvas — offered as choices so an author reuses a
   *  phase instead of inventing 7 of them by accident. */
  knownPhases: number[];
  onChange: (patch: NodeData) => void;
}

const roleIds = (roles: RoleInfo[]) => roles.map((r) => r.id);

/** Every field the compiler reads, in the order an author fills them: WHEN it
 *  runs (phase), WHO runs it (role), WHAT they do (prompt), what counts as done
 *  (acceptance criteria), then the dials.
 *
 *  ``role`` is a picker over the live catalogue and never a text input. The
 *  compiler REFUSES an unknown role, and a free-text field would let an author
 *  save a workflow that can only fail at Compile — a mistake that is trivially
 *  preventable at the point of authoring.
 */
export function WorkflowInspector({ nodeId, data, roles, knownPhases, onChange }: Props) {
  const issues = nodeIssues(data, roleIds(roles));
  const set = (patch: NodeData) => onChange({ ...data, ...patch });

  const criteria = data.acceptance_criteria ?? [];
  const outputs = data.outputs ?? [];
  const fanOn = !!data.fan_out;
  const gate = data.decision_gate as DecisionGateData | undefined;

  // Grouped by domain so a 90-role catalogue is navigable; ids stay the values
  // because the id is what the compiler matches against.
  const byDomain = React.useMemo(() => {
    const groups = new Map<string, RoleInfo[]>();
    for (const r of [...roles].sort((a, b) => a.id.localeCompare(b.id))) {
      const key = r.domain || "other";
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key)!.push(r);
    }
    return [...groups.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  }, [roles]);

  // A role that is set but absent from the catalogue (hand-edited graph, or a
  // role deleted since) must stay selectable, or opening the inspector would
  // silently rewrite it to the first role in the list.
  const roleMissing = !!data.role && roles.length > 0 && !roleIds(roles).includes(String(data.role));

  // F2 — a job node. Its role field depends on whether the job runs an agent.
  const job = jobOf(data);
  const agentJob = jobRunsAgent(job);
  const drawnRole = String(data.role ?? "").trim();
  const argsRole = String(job?.args?.role ?? "").trim();

  return (
    <div data-testid="wf-inspector" data-node-id={nodeId}>
      {issues.length > 0 && (
        <div className="wf-issues" role="alert" data-testid="wf-issues">
          <ul>
            {issues.map((m) => (
              <li key={m}>{m}</li>
            ))}
          </ul>
        </div>
      )}

      <div className="wf-field">
        <label className="wf-label" htmlFor="wf-phase">
          {STEP}
        </label>
        <div className="wf-row">
          <input
            id="wf-phase"
            className={"wf-input" + (Number(data.phase) >= 1 ? "" : " invalid")}
            type="number"
            min={1}
            step={1}
            value={data.phase ?? ""}
            onChange={(e) =>
              set({ phase: e.target.value === "" ? undefined : Number(e.target.value) })
            }
          />
          <input
            className="wf-input"
            placeholder="step name (optional)"
            aria-label="Step name"
            value={String(data.phase_name ?? "")}
            onChange={(e) => set({ phase_name: e.target.value })}
          />
        </div>
        <div className="wf-hint">
          Steps run in order; nodes in the same step run together. The step is
          explicit — drawing an edge does not move a node into a later step.
          {knownPhases.length > 1 ? ` On this canvas: ${knownPhases.join(", ")}.` : ""}
        </div>
      </div>

      {job && (
        <div className="wf-field" data-testid="wf-job">
          <div className="wf-label">Job</div>
          <div>
            <span className="wf-chip">{String(job.kind)}</span>
          </div>
          <div className="wf-hint">{jobArgsSummary(job)}</div>
          <input
            className="wf-input"
            aria-label="Label"
            placeholder="label — e.g. text encoder"
            maxLength={JOB_LABEL_MAX}
            value={String(job.label ?? "")}
            onChange={(e) => set({ job: { ...job, label: e.target.value } })}
          />
          <div className="wf-hint">
            What you read in the activity log: “Downloading the {String(job.label ?? "").trim() || "…"}”.
            Empty: the file name.
          </div>
          <pre className="wf-job-args" aria-label="Job arguments">
            {JSON.stringify(job.args ?? {}, null, 2)}
          </pre>
          <div className="wf-hint">
            An engine job step, not an agent: okuro runs it as a durable job.
            {job.args_file ? ` More arguments come from ${String(job.args_file)} when it starts.` : ""}{" "}
            Read-only here — authored in the graph, kept on every save.
          </div>
        </div>
      )}

      {job && !agentJob ? (
        <div className="wf-field" data-testid="wf-no-role">
          <div className="wf-label">Role</div>
          <div className="wf-hint">
            None — a {String(job.kind)} job runs no agent, so a role would have no effect.
          </div>
          {drawnRole && drawnRole !== JOB_ROLE && (
            <button type="button" className="fd-btn" onClick={() => set({ role: "" })}>
              Clear role '{drawnRole}'
            </button>
          )}
        </div>
      ) : (
      <div className="wf-field">
        <label className="wf-label" htmlFor="wf-role">
          {agentJob ? "Agent role" : "Role"}
        </label>
        <select
          id="wf-role"
          className={"wf-select" + (data.role || job ? "" : " invalid")}
          value={String(data.role ?? "")}
          onChange={(e) => set({ role: e.target.value })}
        >
          <option value="">
            {agentJob ? `— from the job: ${argsRole || "researcher (default)"} —` : "— pick a role —"}
          </option>
          {roleMissing && (
            <option value={String(data.role)}>{String(data.role)} (not in catalogue)</option>
          )}
          {byDomain.map(([domain, list]) => (
            <optgroup key={domain} label={domain}>
              {list.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.id}
                </option>
              ))}
            </optgroup>
          ))}
        </select>
        {roles.length === 0 && (
          <div className="wf-hint">Role catalogue unavailable — Compile will check it.</div>
        )}
        {agentJob && (
          <div className="wf-hint" data-testid="wf-agent-role-hint">
            The {String(job?.kind)} job runs an agent as this role — it becomes the job's{" "}
            <code>args.role</code>
            {drawnRole && argsRole && drawnRole !== argsRole ? ` (replacing ${argsRole})` : ""}.
          </div>
        )}
      </div>
      )}

      <div className="wf-field">
        <label className="wf-label" htmlFor="wf-prompt">
          Prompt
        </label>
        <textarea
          id="wf-prompt"
          className="wf-textarea"
          placeholder="The brief this subagent receives…"
          value={String(data.prompt ?? "")}
          onChange={(e) => set({ prompt: e.target.value })}
        />
        <div className="wf-hint">
          {"{placeholders}"} are filled at compile time. A fan-out node also gets{" "}
          {"{item.field}"} from each item.
        </div>
      </div>

      <div className="wf-field">
        <span className="wf-label">Acceptance criteria</span>
        <ListEditor
          value={criteria}
          placeholder="what must be true when this is done"
          emptyLabel="No criteria — the reviewer has nothing specific to check."
          addLabel="+ criterion"
          onChange={(v) => set({ acceptance_criteria: v })}
        />
      </div>

      <div className="wf-field">
        <div className="wf-toggle">
          <label className="wf-label" htmlFor="wf-fanout">
            Fan out
          </label>
          <Switch
            id="wf-fanout"
            checked={fanOn}
            onCheckedChange={(on) => set({ fan_out: on ? { over: String(data.fan_out?.over ?? "") } : undefined })}
          />
        </div>
        {fanOn && (
          <>
            <input
              className={"wf-input" + (String(data.fan_out?.over ?? "").trim() ? "" : " invalid")}
              placeholder="list name, e.g. topics"
              aria-label="Fan out over"
              value={String(data.fan_out?.over ?? "")}
              onChange={(e) => set({ fan_out: { ...data.fan_out, over: e.target.value } })}
            />
            <div className="wf-hint" data-testid="wf-fanout-hint">
              ONE PART PER ITEM. This node becomes N parts at runtime — one
              for every item in{" "}
              <strong>{String(data.fan_out?.over ?? "the list").trim() || "the list"}</strong> —
              and everything downstream waits for all of them.
            </div>
          </>
        )}
      </div>

      {gate && (
        <div className="wf-field" data-testid="wf-gate">
          <div className="wf-label">Decision gate</div>
          <div>
            {gate.id && <span className="wf-chip">{String(gate.id)}</span>}{" "}
            {(gate.options ?? []).map((o, i) => (
              <span key={String(o.id ?? i)} className="wf-chip">
                {String(o.label ?? o.id ?? "")}
              </span>
            ))}
          </div>
          {gate.prompt && <div className="wf-hint">{String(gate.prompt)}</div>}
          <div className="wf-hint">
            Read-only here — authored in the graph, kept on every save.
            {gate.subject_from_phase !== undefined &&
              ` Asked after ${STEP_LOWER} ${String(gate.subject_from_phase)}.`}
          </div>
        </div>
      )}

      <div className="wf-field">
        <div className="wf-row">
          <div>
            <label className="wf-label" htmlFor="wf-risk">
              Risk
            </label>
            <select
              id="wf-risk"
              className="wf-select"
              value={String(data.risk ?? DEFAULT_RISK)}
              onChange={(e) => set({ risk: e.target.value as Risk })}
            >
              {RISKS.map((r) => (
                <option key={r} value={r}>
                  {r}
                </option>
              ))}
            </select>
          </div>
          <div>
            {/* This field IS the model tier — `complexity` is the plan's name
                for it, and its values are the canonical tier vocabulary
                (config.CANONICAL_TIERS). Labelled "Tier" because that is what
                choosing it actually does: config.resolve_unit_tier reads it to
                pick the model this node runs on. */}
            <label className="wf-label" htmlFor="wf-complexity">
              Tier <span className="wf-hint-inline">(model)</span>
            </label>
            <select
              id="wf-complexity"
              className="wf-select"
              value={String(data.complexity ?? DEFAULT_COMPLEXITY)}
              onChange={(e) => set({ complexity: e.target.value as Complexity })}
            >
              {COMPLEXITIES.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </div>
        </div>
      </div>

      <div className="wf-field">
        <label className="wf-label" htmlFor="wf-artifact">
          Artifact name
        </label>
        <input
          id="wf-artifact"
          className="wf-input"
          placeholder="optional — names the deliverable"
          value={String(data.artifact_name ?? "")}
          onChange={(e) => set({ artifact_name: e.target.value })}
        />
      </div>

      <div className="wf-field">
        <span className="wf-label">Outputs</span>
        <ListEditor
          value={outputs}
          placeholder="file this part writes"
          emptyLabel="No declared outputs."
          addLabel="+ output"
          onChange={(v) => set({ outputs: v })}
        />
      </div>

      <div className="wf-field">
        <div className="wf-toggle">
          <label className="wf-label" htmlFor="wf-serialize">
            Serialize step
          </label>
          <Switch
            id="wf-serialize"
            checked={!!data.serialize}
            onCheckedChange={(on) => set({ serialize: on || undefined })}
          />
        </div>
        <div className="wf-hint">
          Step-level, not node-level: any node setting this makes the WHOLE
          step run one part at a time.
        </div>
      </div>
    </div>
  );
}

interface ListEditorProps {
  value: string[];
  placeholder: string;
  emptyLabel: string;
  addLabel: string;
  onChange: (next: string[]) => void;
}

/** A list of short strings. Rows are kept even while blank — trimming happens on
 *  save (``normalizeSubtaskData``), so typing does not fight the editor. */
function ListEditor({ value, placeholder, emptyLabel, addLabel, onChange }: ListEditorProps) {
  return (
    <div>
      {value.length === 0 && <div className="wf-list-empty">{emptyLabel}</div>}
      {value.map((item, i) => (
        <div className="wf-list-row" key={i}>
          <input
            className="wf-input"
            placeholder={placeholder}
            aria-label={`${addLabel.replace("+ ", "")} ${i + 1}`}
            value={item}
            onChange={(e) => onChange(value.map((v, j) => (j === i ? e.target.value : v)))}
          />
          <button
            type="button"
            className="wf-list-del"
            aria-label={`Remove ${addLabel.replace("+ ", "")} ${i + 1}`}
            onClick={() => onChange(value.filter((_, j) => j !== i))}
          >
            ×
          </button>
        </div>
      ))}
      <button type="button" className="fd-btn" onClick={() => onChange([...value, ""])}>
        {addLabel}
      </button>
    </div>
  );
}
