// <!-- AGENT_HEADER
// role: code
// purpose: THE OWNER'S GO-LIVE CONFIRM — one dialog for every place a tested
//   Recipe version can become what Make uses: "Not on Make yet" (a draft
//   Module, ./draft-modules), "Use version N" (a Module's Recipe versions,
//   ./recipe-compare) and a Module that waits for the owner's go (the
//   readiness action, ./readiness). The button that opens it is never the
//   yes: the dialog says what goes live — the Module and the version NAMED BY
//   ITS TEST ("Tested 16 Nov · 6 test runs passed · 66 results", the server's
//   words: ai_models/readiness proof_says; owner, Studio prototype 2026-11-19:
//   no model name visible to a user) — and with several the owner picks one.
//   The model and Recipe ids sit behind a "Details" fold for experts only. A
//   choice that came without its test name (a Recipe row) asks GET
//   /api/recipes/{id}/proof for it. For a ready Module's news
//   (from "news") it also says what the choice changes: a newer version
//   replaces the one in use, a new model is added beside them. Only its confirm calls the
//   existing owner route POST /api/recipes/{id}/live {version, owner_action},
//   which takes only the master token (the owner's web UI session); any other
//   credential gets 403 and the dialog stays open with the server's reason.
//   An agent never presses it.
// index: GoLiveDialog | changeLine
// AGENT_HEADER_END -->
import { useState } from "react";
import { useMutation, useQueries, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { toast } from "@/components/ui/toast";
import { toastError } from "@/lib/error-toast";
import { choiceSays, type GoLiveChoice } from "@/lib/readiness";
import { recipesApi } from "@/lib/recipes-api";
import { useCopresenceTarget } from "@/shell/chat/copresence";

/** What the Module is now, said in the dialog's Module line: a draft, not
 *  ready and waiting, a version switch in use, or ready with news (a model
 *  tested here since). */
export type GoLiveFrom = "draft" | "waiting" | "live" | "news";

const NOW: Record<GoLiveFrom, string> = {
  draft: "a draft now, live after this",
  waiting: "waiting for your go",
  live: "in use now",
  news: "ready now",
};

/** What this choice changes in the Module (a choice that knows its live version). */
export function changeLine(c: GoLiveChoice, from: GoLiveFrom, moduleLabel: string): string | null {
  if (c.live_version != null) return `Replaces version ${c.live_version}, in use now`;
  return from === "news" ? `Adds it to ${moduleLabel}, beside the models in use` : null;
}

/** Everything a go-live changes is read again: the Module lists, the Recipes, the pages' rows. */
const READ_AGAIN = [["modules"], ["recipes"], ["abilities"], ["make", "state"]];

export function GoLiveDialog({
  moduleLabel,
  choices,
  from,
  onClose,
}: {
  moduleLabel: string;
  /** the tested versions to choose from (one: nothing to choose) */
  choices: readonly GoLiveChoice[];
  /** "live": the Module runs another version now — this switches what Make uses */
  from: GoLiveFrom;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const [picked, setPicked] = useState(0);
  // a choice that came without its test name (a Recipe row: Not on Make yet,
  // Use version N) asks the server for it — the same words on every surface
  const named = useQueries({
    queries: choices.map((x) => ({
      queryKey: ["recipes", "proof", x.recipe, x.version],
      queryFn: () => recipesApi.proof(x.recipe, x.version),
      enabled: !x.says,
      retry: false,
    })),
  });
  const choicesNamed: GoLiveChoice[] = choices.map((x, i) => {
    const got = named[i]?.data;
    return x.says || !got?.says ? x : { ...x, says: got.says, proof: got.proof };
  });
  // CO-PRESENCE: the confirm (the choice, Not now, the yes) is a step of okuro's guide.
  const { ref: coGoLiveRef } = useCopresenceTarget("ui:produce.go-live-confirm", "Make it live");
  const c = choicesNamed[picked] ?? choicesNamed[0];
  const switching = from === "live";
  const live = useMutation({
    mutationFn: () => recipesApi.setLive(c!.recipe, c!.version),
    onSuccess: () => {
      toast.success(switching ? `Make uses version ${c!.version} now` : `${moduleLabel} is live`,
        { description: `Make offers it now, with version ${c!.version}.` });
      for (const key of READ_AGAIN) void qc.invalidateQueries({ queryKey: key });
      onClose();
    },
    onError: (e: unknown) => toastError(switching ? `Could not use version ${c!.version}` : "Not made live", e),
  });
  if (!c) return null;
  const change = changeLine(c, from, moduleLabel);
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent ref={coGoLiveRef} data-okuro-members="button, input">
        <DialogHeader>
          <DialogTitle>
            {switching ? `Make uses version ${c.version} from now on?`
              : from === "news" ? `Make a tested model live in ${moduleLabel}?` : `Make ${moduleLabel} live?`}
          </DialogTitle>
          <DialogDescription>
            {switching
              ? "What Make uses changes for every run after this. Only you can do this."
              : from === "news"
                ? `Make offers it in ${moduleLabel} from now on, running this Recipe version. Only you can do this.`
                : `Make will offer ${moduleLabel} from now on, running this Recipe version. Only you can do this.`}
          </DialogDescription>
        </DialogHeader>
        {choicesNamed.length > 1 && (
          <fieldset className="space-y-1">
            <legend className="text-sm text-fg">Which tested version?</legend>
            {choicesNamed.map((x, i) => (
              <label key={`${x.recipe}:${x.version}`}
                className="flex cursor-pointer items-center gap-2 text-sm text-fg">
                <input type="radio" name="go-live-choice" checked={i === picked}
                  onChange={() => setPicked(i)} />
                {choiceSays(x)}
              </label>
            ))}
          </fieldset>
        )}
        <div className="space-y-2" data-slot="goes-live">
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
            <dt className="text-fg-muted">Module</dt>
            <dd className="text-fg">{moduleLabel} · {NOW[from]}</dd>
            <dt className="text-fg-muted">Its test</dt>
            <dd className="text-fg" data-slot="go-live-test">{choiceSays(c)}</dd>
            {change && (
              <>
                <dt className="text-fg-muted">Changes</dt>
                <dd className="text-fg">{change}</dd>
              </>
            )}
          </dl>
          {/* for experts only: which model and Recipe version this is (owner:
              no model name in the main text) */}
          <details className="rounded-md border border-border-subtle px-2 py-1 text-sm" data-slot="go-live-details">
            <summary className="cursor-pointer text-fg-muted">Details</summary>
            <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
              <dt className="text-fg-muted">Model</dt>
              <dd className="break-all text-fg">{c.name || c.model || "—"}</dd>
              <dt className="text-fg-muted">Recipe</dt>
              <dd className="break-all text-fg">{c.recipe}</dd>
              <dt className="text-fg-muted">Version</dt>
              <dd className="text-fg">{c.version} · tested</dd>
            </dl>
          </details>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Not now</Button>
          <Button onClick={() => live.mutate()} disabled={live.isPending}>
            {live.isPending ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
            {switching ? "Use it" : "Make live"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
