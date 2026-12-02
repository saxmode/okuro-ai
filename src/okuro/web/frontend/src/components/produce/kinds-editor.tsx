// <!-- AGENT_HEADER
// role: code
// purpose: The KINDS EDITOR of one Module (model shelf M4; owner decision
//   53352c1a: kinds are data per Module, editable, never in code). The list
//   in order — name and a short description per kind — edited in place:
//   add, remove, move up / down. "Save as a draft" is PUT …/kinds; "Propose
//   from the Module's facts" is POST …/kinds/propose (one language-model
//   call on the server, never padded; a confirmed list is replaced only after
//   a second yes, `force`); "Confirm this list" is POST …/kinds/confirm with
//   the owner's own action and his edits. The server's rule is said plainly
//   where the list is edited: ANY change to the list clears its confirmation,
//   and until it is confirmed again okuro guesses no kind (every make is
//   "kind: unsure", never blocked). Refusals are the server's own words.
// index: KindsEditor | KindsForm
// AGENT_HEADER_END -->
import { useState } from "react";
import { ArrowDown, ArrowUp, Check, Loader2, Plus, Sparkles, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { modelShelfApi, type ModuleKinds } from "@/lib/make-api";
import { KINDS_RULE, draftBody, draftChanged, draftKey, draftOf, moveDraft, type DraftKind } from "@/lib/model-shelf";
import { useShelfWrite } from "./shelf-hooks";

/** The editor, started again from the stored list whenever the server's list changes. */
export function KindsEditor({ module, moduleName, kinds }: { module: string; moduleName: string; kinds: ModuleKinds }) {
  const stored = JSON.stringify([kinds.confirmed, kinds.kinds.map((k) => [k.id, k.name, k.description])]);
  return <KindsForm key={stored} module={module} moduleName={moduleName} kinds={kinds} />;
}

function KindsForm({ module, moduleName, kinds }: { module: string; moduleName: string; kinds: ModuleKinds }) {
  const [rows, setRows] = useState<DraftKind[]>(() => draftOf(kinds.kinds));
  const [replacing, setReplacing] = useState(false);
  const w = useShelfWrite();
  const changed = draftChanged(rows, kinds.kinds);
  const empty = rows.length === 0 || rows.some((r) => !r.name.trim());
  const set = (i: number, patch: Partial<DraftKind>) =>
    setRows((rs) => rs.map((r, j) => (j === i ? { ...r, ...patch } : r)));

  function propose() {
    if (kinds.confirmed && !replacing) {
      setReplacing(true);
      return;
    }
    setReplacing(false);
    void w.run("propose", () => modelShelfApi.proposeKinds(module, kinds.confirmed));
  }

  return (
    <section className="space-y-2 rounded-md border border-border-subtle bg-surface-elevated p-3"
      aria-label={`Kinds of ${moduleName}`} data-slot="kinds-editor">
      <p className="text-xs text-fg" role="status">
        {kinds.kinds.length === 0
          ? `${moduleName} has no kinds yet.`
          : kinds.confirmed
            ? "Confirmed: okuro guesses each make's kind from this list."
            : "Not confirmed: okuro guesses no kind until you confirm, so every make is kind: unsure."}
      </p>
      <p className="text-xs text-fg-muted">{KINDS_RULE}</p>
      <ol className="space-y-1.5" aria-label="The kinds, in order">
        {rows.map((r, i) => (
          <li key={r.key} className="flex flex-wrap items-center gap-1.5">
            <Input value={r.name} onChange={(e) => set(i, { name: e.target.value })} maxLength={40}
              aria-label={`Kind ${i + 1}: name`} placeholder="name" className="h-7 w-full sm:w-36 md:text-xs" />
            <Input value={r.description} onChange={(e) => set(i, { description: e.target.value })} maxLength={200}
              aria-label={`Kind ${i + 1}: what it is`} placeholder="what it is, in a few words"
              className="h-7 min-w-0 flex-1 basis-48 md:text-xs" />
            <div className="flex gap-0.5">
              <Button variant="ghost" size="icon-xs" aria-label={`Move ${r.name || `kind ${i + 1}`} up`}
                disabled={i === 0} onClick={() => setRows((rs) => moveDraft(rs, i, -1))}>
                <ArrowUp aria-hidden="true" />
              </Button>
              <Button variant="ghost" size="icon-xs" aria-label={`Move ${r.name || `kind ${i + 1}`} down`}
                disabled={i === rows.length - 1} onClick={() => setRows((rs) => moveDraft(rs, i, 1))}>
                <ArrowDown aria-hidden="true" />
              </Button>
              <Button variant="ghost" size="icon-xs" aria-label={`Remove ${r.name || `kind ${i + 1}`}`}
                onClick={() => setRows((rs) => rs.filter((_, j) => j !== i))}>
                <X aria-hidden="true" />
              </Button>
            </div>
          </li>
        ))}
      </ol>
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" size="xs"
          onClick={() => setRows((rs) => [...rs, { key: draftKey(), name: "", description: "" }])}>
          <Plus aria-hidden="true" /> Add a kind
        </Button>
        <Button variant="outline" size="xs" disabled={!changed || empty || !!w.busy}
          title={changed ? "Keeps the list unconfirmed" : "Nothing changed"}
          onClick={() => void w.run("save", () => modelShelfApi.putKinds(module, draftBody(rows)))}>
          {w.busy === "save" ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
          Save as a draft
        </Button>
        <Button variant="outline" size="xs" disabled={!!w.busy} onClick={propose}>
          {w.busy === "propose" ? <Loader2 className="animate-spin" aria-hidden="true" /> : <Sparkles aria-hidden="true" />}
          Propose from {moduleName}'s facts
        </Button>
        <Button size="xs" disabled={empty || !!w.busy || (kinds.confirmed && !changed)}
          title={kinds.confirmed && !changed ? "This list is confirmed" : "Your confirm: okuro guesses kinds from this list"}
          onClick={() => void w.run("confirm", () => modelShelfApi.confirmKinds(module, changed ? draftBody(rows) : undefined))}>
          {w.busy === "confirm" ? <Loader2 className="animate-spin" aria-hidden="true" /> : <Check aria-hidden="true" />}
          Confirm this list
        </Button>
      </div>
      {replacing && (
        <div className="flex flex-wrap items-center gap-2 rounded-md border border-accent p-2" role="alert">
          <p className="min-w-0 text-xs text-fg">
            You confirmed this list. A proposal replaces it with a new draft, and okuro guesses no kind until you confirm again.
          </p>
          <Button size="xs" onClick={propose}>Propose a new list</Button>
          <Button variant="ghost" size="xs" onClick={() => setReplacing(false)}>Keep this list</Button>
        </div>
      )}
      {w.error && <p className="text-xs text-warning" role="alert">{w.error}</p>}
    </section>
  );
}
