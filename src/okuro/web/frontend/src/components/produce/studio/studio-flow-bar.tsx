// <!-- AGENT_HEADER
// role: code
// purpose: okuro-studio's flow controls (S1-c), in two places since package
//   L (2026-11-19): StudioFlowPicker — which of your flows is open (the flows
//   of the isolation scope the page runs in, from the server store) and the
//   save line — first in the flow's band, on the top line (workspace S1,
//   2026-11-21: the picker has one width, and the save line, last, shortens
//   itself, so a late save word never moves anything); StudioFlowTools — its name
//   (renamed in place), New flow, Clear canvas, Delete flow — in the
//   Library. Delete and Clear canvas ask first — Clear canvas is the
//   one action that may save an empty canvas over a flow that has nodes.
//   Presentational: studio-tab owns the flows and the saver. Kit components
//   and tokens only; no text below the body size.
//   LeaveDialog is the one question every way out of a flow asks when the
//   user's changes are not saved (studio-tab leave()).
//   Inside an isolation normal okuro's flows are listed "· from normal"; one
//   open is read-only: no rename, no Clear canvas, no Delete, and the save
//   line says it is read here.
// index: StudioFlowPicker | StudioFlowTools | LeaveDialog
// AGENT_HEADER_END -->
import { useState } from "react";
import { Eraser, Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import type { FlowSummary } from "@/lib/studio-flows-api";
import { savedWords, type SaveState } from "@/lib/studio-flow-saver";
import { GLASS } from "./studio-desk";

export interface StudioFlowPickerProps {
  flows: readonly FlowSummary[];
  /** the open flow; null = a draft nothing is stored for yet */
  openId: string | null;
  save: { state: SaveState; message?: string };
  /** a New flow or Delete is under way */
  working: boolean;
  /** the open flow is normal okuro's, read inside an isolation: nothing here changes it */
  readOnly?: boolean;
  /** what the save line says of a read-only flow (default: it is normal okuro's) */
  readOnlyWords?: string;
  onOpen: (id: string) => void;
}

/** Which flow is open, and its save line — first on the flow's band. */
export function StudioFlowPicker(p: StudioFlowPickerProps) {
  const words = p.readOnly ? (p.readOnlyWords ?? "Read-only · from normal okuro") : savedWords(p.save.state, p.save.message);
  return (
    <div className={`sws-pill type-small ${GLASS}`} role="group" aria-label="Your flows">
      <label className="sws-verb text-fg-secondary">
        <span className="sws-label">Flow</span>
        <select
          aria-label="Open a flow"
          className="sws-field sws-flow-pick type-small"
          value={p.openId ?? ""}
          disabled={p.working}
          onChange={(e) => {
            const id = e.currentTarget.value;
            if (id && id !== p.openId) p.onOpen(id);
          }}
        >
          {p.openId === null && <option value="">New flow (not saved yet)</option>}
          {p.flows.map((f) => (
            <option key={f.id} value={f.id}>{f.read_only ? `${f.name} · from normal` : f.from_film ? `${f.name} · from Shots` : f.name}</option>
          ))}
        </select>
      </label>
      <p className="sws-save" role="status" aria-live="polite" aria-label="Save" title={words}>{words}</p>
    </div>
  );
}

export interface StudioFlowToolsProps {
  /** the open flow; null = a draft nothing is stored for yet */
  openId: string | null;
  name: string;
  /** a New flow or Delete is under way */
  working: boolean;
  /** the open flow is normal okuro's, read inside an isolation: nothing here changes it */
  readOnly?: boolean;
  onNew: () => void;
  onRename: (name: string) => void;
  onClear: () => void;
  onDelete: () => void;
}

/** The open flow's own tools — its name, New flow, Clear canvas, Delete flow —
 *  in the Library (studio-desk). Delete and Clear canvas ask first. */
export function StudioFlowTools(p: StudioFlowToolsProps) {
  const [ask, setAsk] = useState<"clear" | "delete" | null>(null);
  const shown = p.name || "this flow";
  return (
    // ONE ROW at the Library's foot (S4): the name, then New · Clear · Delete as icons that
    // keep their names (title, accessible name) — the list above keeps the panel's height
    <div className="sws-flowtools" role="group" aria-label="This flow">
      <input
        key={`${p.openId ?? "draft"}:${p.name}`}
        aria-label="Flow name"
        placeholder="Name this flow"
        className="sws-field sws-flow-name type-small"
        defaultValue={p.name}
        readOnly={p.readOnly}
        onBlur={(e) => {
          const next = e.currentTarget.value.trim();
          if (next && next !== p.name) p.onRename(next);
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") e.currentTarget.blur();
        }}
      />
      <Button variant="outline" size="icon-sm" aria-label="New flow" title="New flow" disabled={p.working} onClick={p.onNew}>
        <Plus />
      </Button>
      <Button variant="outline" size="icon-sm" aria-label="Clear canvas" title="Clear canvas" disabled={p.readOnly}
        onClick={() => setAsk("clear")}>
        <Eraser />
      </Button>
      <Button variant="outline" size="icon-sm" aria-label="Delete flow" title="Delete flow"
        disabled={p.working || p.openId === null || p.readOnly}
        onClick={() => setAsk("delete")}>
        <Trash2 />
      </Button>
      <Dialog open={ask !== null} onOpenChange={(o) => !o && setAsk(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {ask === "delete" ? `Delete “${shown}”?` : `Clear the canvas of “${shown}”?`}
            </DialogTitle>
            <DialogDescription className="text-base">
              {ask === "delete"
                ? "It goes from your flows. What it made stays in Made."
                : "Every node and wire goes, and the empty canvas is saved. What it made stays in Made."}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" className="text-base" onClick={() => setAsk(null)}>Keep it</Button>
            <Button
              variant={ask === "delete" ? "destructive" : "default"}
              className="text-base"
              onClick={() => {
                const what = ask;
                setAsk(null);
                if (what === "delete") p.onDelete();
                else p.onClear();
              }}
            >
              {ask === "delete" ? "Delete flow" : "Clear canvas"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

/** Asked before the page leaves a flow whose changes are not saved: keep them,
 *  drop them, or stay. The keep button says what it does — "Save mine over
 *  it", or "Keep it empty" when keeping them empties the saved flow. Kit
 *  Dialog, never window.confirm. */
export function LeaveDialog({ open, name, why, keepLabel, working, onKeep, onDiscard, onStay }: {
  open: boolean;
  name: string;
  /** what is not saved, in plain words */
  why: string;
  /** the keep button: "Save mine over it" · "Keep it empty" */
  keepLabel: string;
  working: boolean;
  onKeep: () => void;
  onDiscard: () => void;
  onStay: () => void;
}) {
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onStay()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Your changes to “{name || "this flow"}” are not saved</DialogTitle>
          <DialogDescription className="text-base">{why}</DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" className="text-base" onClick={onStay}>Stay here</Button>
          <Button variant="outline" className="text-base" disabled={working} onClick={onDiscard}>Discard my changes</Button>
          <Button className="text-base" disabled={working} onClick={onKeep}>{keepLabel}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
