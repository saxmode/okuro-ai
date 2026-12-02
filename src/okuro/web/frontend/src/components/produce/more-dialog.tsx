// <!-- AGENT_HEADER
// role: code
// purpose: "More of this" opens the Make dialog (owner 2026-11-03) — the same
//   dialog in normal okuro and inside an isolation (its scope rides on the page's
//   requests), prefilled from the Made item by the server (GET /api/make/
//   from/{id}/more): the person's original words, the model and Recipe
//   version that made it, its settings, lever values and kind, the notes it
//   carries. The person may add a note ("Change it" semantics: the Recipe's
//   translator works it in) and say how many (1–32): each result its own
//   job, Made item and prompt. No note and one = the same request. The
//   research chip (research-chip) of its words rides along: terms stored or
//   new, ticks in an isolation, "research again" for a stored one. Prompts:
//   Reuse (default — the same words and take get their remembered prompt) or
//   New prompts (a new set; the earlier one stays remembered).
//   The pictures a result was made from beside its start picture (an edit's
//   reference pictures) are shown as pictures with their roles in plain words,
//   read from the Module's ports (data), never as a raw setting.
// index: MoreDialog | settingsLine | filePorts | referencePictures | RefThumb
// AGENT_HEADER_END -->
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Segmented } from "@/components/ui/segmented";
import { toast } from "@/components/ui/toast";
import { toastError } from "@/lib/error-toast";
import { madeApi, makeApi, type MakeAbility, type MorePrefill } from "@/lib/make-api";
import { MadeThumb } from "./made-thumb";
import { trackMakeJob } from "./make-watch";
import { ResearchChip, researchChoice, useResearchPick } from "./research-chip";

type Ports = MakeAbility["ports"];

/** Every port of a Module that carries a FILE (a picture, a sound, a clip) —
 *  data from its row; the words port aside. */
export function filePorts(ports: Ports): Set<string> {
  return new Set(Object.entries(ports ?? {}).filter(([, p]) => p?.media && p.media !== "text").map(([k]) => k));
}

/** The item's settings in one line ("seconds 2 · shape portrait"), the
 *  inputs (a picture, a sound — every file port of its Module) left out:
 *  the dialog names them. */
export function settingsLine(settings: MorePrefill["settings"], ports?: Ports): string {
  const files = filePorts(ports);
  return Object.entries(settings)
    .filter(([k, v]) => v !== null && v !== "" && !files.has(k) && !["image", "audio", "end_image"].includes(k))
    .map(([k, v]) => `${k} ${v}`)
    .join(" · ");
}

/** A role id in plain words ("end_frame" -> "end frame"). */
function roleWord(role: string): string {
  return role.replace(/_/g, " ");
}

/** "person, outfit or place" */
function either(words: string[]): string {
  return words.length < 2 ? (words[0] ?? "") : `${words.slice(0, -1).join(", ")} or ${words.at(-1)}`;
}

/** The pictures a result was made from through a Module's ROLE ports (an
 *  edit's reference pictures): ``{port, asset, n, says}`` in port order —
 *  ``n`` its number among the item's pictures (the start picture is 1),
 *  ``says`` the roles it may play in plain words. Read from the ports (data). */
export function referencePictures(settings: MorePrefill["settings"], ports: Ports):
  { port: string; asset: string; n: number; says: string }[] {
  const files = Object.entries(ports ?? {}).filter(([k, p]) => p?.media === "image"
    && typeof settings[k] === "string" && settings[k]);
  return files.flatMap(([k, p], i) => {
    const roles = [...(p.role ? [p.role] : []), ...(p.roles ?? [])];
    return roles.length ? [{ port: k, asset: String(settings[k]), n: i + 1, says: either(roles.map(roleWord)) }] : [];
  });
}

/** One reference picture: its thumbnail when Made still has it, else its number. */
function RefThumb({ asset, n, says }: { asset: string; n: number; says: string }) {
  const item = useQuery({ queryKey: ["made", "item", asset], queryFn: () => madeApi.get(asset), retry: false });
  return (
    <li className="w-20 space-y-1">
      {item.data ? <MadeThumb item={item.data} px={96} /> : <div className="aspect-square w-full rounded-md border border-border-subtle bg-surface-subtle" />}
      <p className="text-fg-muted">picture {n} · {says}</p>
    </li>
  );
}

export function MoreDialog({ itemId, open, onOpenChange, onStarted }: {
  itemId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** the takes were queued (their first job's id, how many) */
  onStarted?: (jobId: string, count: number) => void;
}) {
  const qc = useQueryClient();
  const preQ = useQuery({
    queryKey: ["make", "more", itemId],
    queryFn: () => makeApi.morePrefill(itemId),
    enabled: open,
    retry: false,
  });
  const [note, setNote] = useState("");
  const [count, setCount] = useState(1);
  // "new prompts" (owner 2026-11-04): the same words reuse the prompts they
  // got before unless the owner asks for a new set
  const [fresh, setFresh] = useState(false);
  const [busy, setBusy] = useState(false);
  const research = useResearchPick();
  const pre = preQ.data;
  const chip = Array.isArray(pre?.research?.terms) && pre.research.terms.length ? pre.research : null;
  const counts = pre?.counts.length ? pre.counts : [1];

  async function make() {
    if (!pre) return;
    setBusy(true);
    try {
      const text = note.trim();
      const answer = await makeApi.more(itemId, {
        count, ...(text && pre.can_note ? { note: text } : {}), ...(fresh ? { fresh: true } : {}),
        ...(chip ? { research: researchChoice(chip, research.pick) } : {}),
      });
      (answer.jobs?.length ? answer.jobs : [answer]).forEach(trackMakeJob);
      await qc.invalidateQueries({ queryKey: ["make"] });
      toast(count > 1 ? `Added ${count} to your requests` : "Added to your requests");
      setNote("");
      setCount(1);
      setFresh(false);
      research.reset();
      onOpenChange(false);
      onStarted?.(answer.id, count);
    } catch (e) {
      toastError("Could not make more of this", e);
    } finally {
      setBusy(false);
    }
  }

  // the Module's ports (data): which settings are files and which pictures are references
  const stateQ = useQuery({ queryKey: ["make", "state"], queryFn: makeApi.state, enabled: open, staleTime: 30_000 });
  const ports = stateQ.data?.abilities?.find((a) => a.id === pre?.ability)?.ports;
  const portsRead = stateQ.isSuccess || stateQ.isError;
  const settings = pre && portsRead ? settingsLine(pre.settings, ports) : "";
  const refs = pre ? referencePictures(pre.settings, ports) : [];
  const levers = pre ? Object.entries(pre.levers).map(([k, v]) => `${k} ${v}`).join(" · ") : "";
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>More of this</DialogTitle>
          <DialogDescription>{pre?.says ?? "The same request again — a new result each."}</DialogDescription>
        </DialogHeader>
        {preQ.isLoading && <p className="text-sm text-fg-muted">Loading…</p>}
        {preQ.isError && (
          <p className="text-sm text-warning">
            {preQ.error instanceof Error ? preQ.error.message : "This one kept no recipe."}
          </p>
        )}
        {pre && (
          <div className="space-y-3">
            <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs" aria-label="What it makes again">
              <dt className="text-fg-muted">Your words</dt>
              <dd className="whitespace-pre-wrap break-words text-fg">{pre.words}</dd>
              <dt className="text-fg-muted">Model</dt>
              <dd className="text-fg">
                {pre.model.name}
                {pre.recipe ? <span className="text-fg-muted"> · Recipe v{pre.recipe.version}</span> : null}
              </dd>
              {refs.length > 0 && (
                <><dt className="text-fg-muted">Its pictures</dt>
                  <dd><ul className="flex flex-wrap gap-2" aria-label="Its reference pictures">
                    {refs.map((r) => <RefThumb key={r.port} asset={r.asset} n={r.n} says={r.says} />)}
                  </ul></dd></>
              )}
              {settings && (<><dt className="text-fg-muted">Settings</dt><dd className="text-fg">{settings}</dd></>)}
              {levers && (<><dt className="text-fg-muted">Levers</dt><dd className="text-fg">{levers}</dd></>)}
              {pre.kind && (<><dt className="text-fg-muted">Kind</dt><dd className="text-fg">{pre.kind}</dd></>)}
              {pre.notes.length > 0 && (
                <><dt className="text-fg-muted">Its changes</dt><dd className="text-fg">{pre.notes.join(" · ")}</dd></>
              )}
            </dl>
            {pre.can_note ? (
              <textarea value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000} rows={2}
                placeholder="Change something (optional)" aria-label="Change something (optional)"
                className="w-full resize-y rounded-md border border-border-subtle bg-surface-elevated px-2 py-1 text-xs text-fg placeholder:text-fg-subtle focus:outline-none focus:ring-1 focus:ring-border" />
            ) : (
              pre.note_why && <p className="text-xs text-fg-muted">{pre.note_why}</p>
            )}
            {chip && <ResearchChip view={chip} pick={research.pick} onPick={research.setPick} />}
            <div className="flex flex-wrap items-center gap-2">
              <span id="more-count-label" className="text-xs text-fg-muted">How many</span>
              <Segmented ariaLabelledBy="more-count-label" value={String(count)}
                onChange={(v) => setCount(Number(v))}
                options={counts.map((n) => ({ label: String(n), value: String(n) }))} />
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <span id="more-prompts-label" className="text-xs text-fg-muted">Prompts</span>
              <Segmented ariaLabelledBy="more-prompts-label" value={fresh ? "new" : "reuse"}
                onChange={(v) => setFresh(v === "new")}
                options={[{ label: "Reuse", value: "reuse" }, { label: "New prompts", value: "new" }]} />
            </div>
            <p className="text-xs text-fg-muted">
              {count > 1
                ? `${count} results, one after another — each its own prompt, written first from your words. `
                : ""}
              {fresh
                ? "New prompts: written again from your words; the earlier ones stay for the next time."
                : "Reuse: the same words get the prompts they got before — a new picture each."}
            </p>
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>Not now</Button>
          <Button onClick={() => void make()} disabled={!pre || busy}>
            {busy ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
            {count > 1 ? `Make ${count}` : "Make"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
