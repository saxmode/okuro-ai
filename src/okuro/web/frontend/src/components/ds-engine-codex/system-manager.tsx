import { useRef } from "react";
import { Check } from "lucide-react";

import { Button } from "@/components/ui/button";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import type { KitRow } from "@/components/design-engine/types";

/**
 * THE ONE PLACE A DESIGN SYSTEM IS PICKED, MADE, COPIED, REMOVED AND PUT LIVE.
 *
 * The owner, 2026-09-25: "Selecting, adjusting, duplicating, activating,
 * remove, etc. needs to be done at one place. not on multiple sites. save,
 * save and use should be the activation buttons." Before this the same
 * lifecycle lived in four places — New/Scan in a page header, Open/Duplicate/
 * Delete on each library row 900px from the controls, Set-as-active and Save
 * in two different bands of the rail, and a second Duplicate at the rail's
 * very bottom that existed only for protected kits.
 *
 * It sits at the top of the rail, beside the controls it governs, so picking a
 * system and editing it never leaves one column.
 *
 * EVERY ACTION IS ABOUT THE OPENED SYSTEM except picking one. That is why the
 * rows carry no buttons: a row only opens, and the bar below it acts on what is
 * open — one set of controls, never one per row.
 *
 * The published attributes are the ones every gate already addresses:
 * `data-kit-row`/`data-selected` on the open control, `data-action` +
 * `data-kit` on the lifecycle controls, `data-testid="save-kit"` on Save and
 * `data-set-active` on Save & use.
 */
export interface SystemManagerProps {
  kits: KitRow[];
  /** The kit on screen. */
  opened: string;
  /** The kit `/engine.css` paints okuro with — the server's answer, read. */
  active: string | null;
  /** Whether the opened kit can be written; shipped kits cannot. */
  editable: boolean;
  dirty: boolean;
  /** A write is in flight — save, activation, or a lifecycle sheet. */
  busy: boolean;
  /** The id awaiting its second delete press, or null. */
  armedDelete: string | null;
  onOpen: (id: string) => void;
  onCreate: () => void;
  onScan: () => void;
  onDuplicate: () => void;
  /** Download the opened system, as on screen, as a file. */
  onExport: () => void;
  /** A file the reader picked to import. */
  onImport: (file: File) => void;
  onArmDelete: (id: string | null) => void;
  onDelete: (id: string) => void;
  onRevert: () => void;
  onSave: () => void;
  onSaveAndUse: () => void;
}

export function SystemManager(props: SystemManagerProps) {
  const { kits, opened, active, editable, dirty, busy, armedDelete } = props;
  const isActive = opened === active;
  // CO-PRESENCE: the systems (a row only previews one) and Save & use (the one control that writes the profile).
  const { ref: coSystemsRef } = useCopresenceTarget("ui:design.systems", "The design systems");
  const { ref: coUseRef } = useCopresenceTarget("ui:design.use", "Save & use");
  const fileRef = useRef<HTMLInputElement>(null);
  const armed = armedDelete === opened;
  /* SAVE & USE IS REACHABLE WHENEVER IT WOULD CHANGE SOMETHING: unsaved edits
     to write, or a system that is not yet the live one. A protected kit with
     edits cannot be written, so the only honest route is a duplicate — the
     status line says so rather than leaving a dead button unexplained. */
  const blockedByProtection = dirty && !editable;
  const canSaveAndUse = !busy && !blockedByProtection && (dirty || !isActive);

  const status = blockedByProtection
    ? "Protected system. Duplicate it to keep these edits."
    : dirty
      ? "Unsaved changes."
      : isActive
        ? "This system paints okuro."
        : `Previewing. okuro uses ${active ?? "its own system"}.`;

  return (
    <section className="dsc-sm" aria-label="Design systems" data-system-manager>
      <div className="dsc-sm-head">
        <span className="ds-n8 ds-leads">SYSTEMS</span>
        <div className="dsc-sm-make">
          <button type="button" className="dsc-quiet ds-n8 ds-leads" data-action="create" disabled={busy} onClick={props.onCreate}>New</button>
          <button type="button" className="dsc-quiet ds-n8 ds-leads" data-action="import" disabled={busy} onClick={() => fileRef.current?.click()}>Import</button>
          <input
            ref={fileRef}
            type="file"
            accept=".json,application/json"
            hidden
            data-import-file
            onChange={(event) => {
              const file = event.target.files?.[0];
              // Cleared so picking the same file again still fires a change.
              event.target.value = "";
              if (file) props.onImport(file);
            }}
          />
          <button type="button" className="dsc-quiet ds-n8 ds-leads" data-action="scan" disabled={busy} onClick={props.onScan}>From website</button>
        </div>
      </div>

      <div ref={coSystemsRef} data-okuro-members="[data-kit-row]" className="dsc-sm-list" role="list">
        {kits.map((kit) => {
          const selected = kit.id === opened;
          return (
            <div key={kit.id} role="listitem" data-system-row={kit.id} data-origin={kit.origin}>
              <button
                type="button"
                className="dsc-sm-row ds-n7 ds-paragraphs"
                data-kit-row={kit.id}
                data-okuro-value={kit.id}
                data-selected={selected || undefined}
                aria-current={selected || undefined}
                disabled={busy && !selected}
                onClick={() => !selected && props.onOpen(kit.id)}
              >
                <span className="dsc-sm-swatch" style={{ background: kit.colour ?? "var(--dsc-surface-2)" }} />
                <span className="dsc-sm-name"><strong className="ds-n7 ds-headings">{kit.id}</strong><small className="ds-n8 ds-paragraphs">{kit.unreadable ? "Unreadable" : (kit.font ?? "Typeface unavailable")}</small></span>
                <span className="dsc-sm-badge ds-n8 ds-leads" data-live={kit.id === active || undefined}>
                  {kit.id === active ? <><Check /> Live</> : kit.editable ? "" : "Protected"}
                </span>
              </button>
            </div>
          );
        })}
      </div>

      <div className="dsc-sm-opened">
        <button type="button" className="dsc-quiet ds-n8 ds-leads" data-action="fork" data-kit={opened} disabled={busy} onClick={props.onDuplicate}>Duplicate</button>
        {/* AS ON SCREEN, unsaved edits included — the same source Duplicate
            copies, so the two never disagree about what "this system" is. */}
        <button type="button" className="dsc-quiet ds-n8 ds-leads" data-action="export" data-kit={opened} disabled={busy} onClick={props.onExport}>Export</button>
        {/* DELETE EXISTS ONLY WHERE IT CAN SUCCEED — a shipped kit refuses with
            a 409. Two presses on one control, and the label changes with the
            colour, so colour is never the only channel. Never a window.confirm:
            a native dialog blocks the event loop. */}
        {editable && (
          <button
            type="button"
            className="dsc-quiet ds-n8 ds-leads"
            data-action={armed ? "delete-confirm" : "delete"}
            data-kit={opened}
            disabled={busy}
            aria-label={armed ? `Confirm deleting ${opened}` : `Delete ${opened}`}
            onClick={() => {
              if (armed) {
                props.onArmDelete(null);
                props.onDelete(opened);
              } else {
                props.onArmDelete(opened);
              }
            }}
            onBlur={() => props.onArmDelete(null)}
          >
            {armed ? "Really delete?" : "Delete"}
          </button>
        )}
        <button type="button" className="dsc-quiet ds-n8 ds-leads" data-action="revert" disabled={!dirty || busy} onClick={props.onRevert}>Revert</button>
      </div>

      <div className="dsc-sm-commit">
        <p className="ds-n8 ds-paragraphs" data-commit-status>{status}</p>
        <div>
          <Button size="sm" variant="outline" type="button" data-testid="save-kit" data-saving={busy} disabled={!editable || !dirty || busy} onClick={props.onSave}>Save</Button>
          <Button ref={coUseRef} size="sm" type="button" data-set-active disabled={!canSaveAndUse} onClick={props.onSaveAndUse}>Save &amp; use</Button>
        </div>
      </div>
    </section>
  );
}
