// <!-- AGENT_HEADER
// role: code
// purpose: What an installed okuro extension adds to PRODUCE (okuro.extensions):
//   its header switches (turning one on may ask for a password, sent once),
//   a banner above every section while it says so, and actions on Made
//   results (each asks first): on one card, on a selection, or on what is
//   dropped on the action in Made's folder tree (made-folders) — a folder,
//   a run. All words come from the extension
//   (GET /api/extensions/ui); with none installed nothing renders. A switch
//   changes what the server answers PRODUCE with, so turning it on or off
//   reads everything again — the page keeps no state of its own. The answer's
//   `scope` feeds lib/isolation-scope: a change remounts PRODUCE.
//   On many results a call that names `{id}` runs once per result, one that
//   names only `{model}` once per model, any other call once. A whole folder
//   on an action with `folder_path` is one call (subfolders, empty ones too)
//   in place of the `{id}` calls.
//   While an action runs the dialog SHOWS its progress (owner 2026-11-05: "on
//   drop popup arrives. spins: no visible progress" — measured: 7 results
//   moved into the isolation in 7 s, after ~25-50 s in which the first waited
//   for the isolation's picture check model to load, and the dialog showed only a spinner): a
//   bar, "result n of N · k done", and the seconds the one in hand has taken,
//   ticking each second — a slow first step reads as work, not as a hang.
// index: useExtensionsUi | ExtensionSwitches | ExtensionBanner | ExtensionItemActions
//   | ActionTarget | runItemAction | ItemActionDialog
// AGENT_HEADER_END -->
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2, Lock, LockOpen } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { toast } from "@/components/ui/toast";
import { toastError } from "@/lib/error-toast";
import { extensionsApi, fillPath, type ExtItemAction, type ExtSwitch } from "@/lib/extensions-api";
import { noteScope } from "@/lib/isolation-scope";
import type { MadeItem } from "@/lib/make-api";

export function useExtensionsUi() {
  return useQuery({
    queryKey: ["extensions", "ui"],
    // the scope the page's requests run in: a change resets PRODUCE (lib/isolation-scope)
    queryFn: async () => {
      const ui = await extensionsApi.ui();
      noteScope(ui?.scope);
      return ui;
    },
    refetchInterval: 60_000,
    staleTime: 10_000,
  });
}

export function ExtensionSwitches() {
  const q = useExtensionsUi();
  const switches = q.data?.switches ?? [];
  if (!switches.length) return null;
  return (
    <>
      {switches.map((s) => <ExtensionSwitch key={s.id} sw={s} />)}
    </>
  );
}

function ExtensionSwitch({ sw }: { sw: ExtSwitch }) {
  const qc = useQueryClient();
  const [asking, setAsking] = useState(false);
  const [password, setPassword] = useState("");
  const refetchAll = () => qc.invalidateQueries();
  const close = () => { setAsking(false); setPassword(""); };
  const on = useMutation({
    mutationFn: () => extensionsApi.post(sw.unlock, sw.needs_password ? { password } : undefined),
    onSuccess: async () => { close(); await refetchAll(); },
    onError: (e) => { setPassword(""); toastError(`${sw.label} stays off`, e); },
  });
  const off = useMutation({
    mutationFn: () => extensionsApi.post(sw.lock),
    onSuccess: () => refetchAll(),
    onError: (e) => toastError(`Could not turn ${sw.label} off`, e),
  });

  if (sw.on) {
    return (
      <div className="flex items-center gap-2">
        <Badge variant="destructive">{sw.on_label ?? sw.label}</Badge>
        <Button variant="outline" size="sm" onClick={() => off.mutate()} disabled={off.isPending}>
          <Lock aria-hidden="true" />
          Lock
        </Button>
      </div>
    );
  }
  const blocked = !!sw.not_set_hint;
  return (
    <>
      <Button variant="ghost" size="sm" onClick={() => setAsking(true)}
        aria-label={`Turn on ${sw.label}`}>
        <LockOpen aria-hidden="true" />
        {sw.label}
      </Button>
      {asking && (
        <Dialog open onOpenChange={(o) => { if (!o) close(); }}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{sw.title ?? `Turn on ${sw.label}`}</DialogTitle>
              {sw.description ? <DialogDescription>{sw.description}</DialogDescription> : null}
            </DialogHeader>
            {blocked ? (
              <p className="type-small text-muted-foreground">{sw.not_set_hint}</p>
            ) : sw.needs_password ? (
              <form onSubmit={(e) => { e.preventDefault(); if (password) on.mutate(); }}>
                <Input type="password" autoComplete="off" autoFocus
                  aria-label={`${sw.label} password`} placeholder="Password"
                  value={password} onChange={(e) => setPassword(e.target.value)} />
              </form>
            ) : null}
            <DialogFooter>
              <Button variant="outline" onClick={close}>Cancel</Button>
              <Button onClick={() => on.mutate()}
                disabled={blocked || on.isPending || (!!sw.needs_password && !password)}>
                {on.isPending ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
                Turn on
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </>
  );
}

export function ExtensionBanner() {
  const q = useExtensionsUi();
  const banner = q.data?.banner;
  if (!banner?.text) return null;
  return (
    <div role="status" className="mb-3 rounded-md border border-destructive/50 px-3 py-2 type-small">
      {banner.text}
    </div>
  );
}

/** An extension's actions on one Made card; each asks first. */
export function ExtensionItemActions({ item, onDone }: { item: MadeItem; onDone: () => void }) {
  const q = useExtensionsUi();
  const actions = q.data?.item_actions ?? [];
  return (
    <>
      {actions.map((a) => <ItemAction key={a.id} action={a} item={item} onDone={onDone} />)}
    </>
  );
}

function ItemAction({ action, item, onDone }: { action: ExtItemAction; item: MadeItem; onDone: () => void }) {
  const [asking, setAsking] = useState(false);
  return (
    <>
      <Button variant="ghost" size="sm" onClick={() => setAsking(true)}>{action.label}</Button>
      {asking && (
        <ItemActionDialog action={action} targets={[{ id: item.id, model: item.model?.id ?? null }]}
          onClose={() => setAsking(false)} onDone={onDone} />
      )}
    </>
  );
}

/** One result an action runs on, and the model that made it (when known). */
export interface ActionTarget {
  id: string;
  model?: string | null;
}

/** Run choice `choice` of `action` on every target. A call naming `{id}`
 *  runs per target, one naming only `{model}` once per model (skipped for a
 *  target with none), any other once. Goes on past a failed target; the ids
 *  every call of went through are `done`. With `folder` and the action's
 *  `folder_path`: that one call moves the folder and all its results, then
 *  only the choice's `{model}` calls run (once per model). */
export async function runItemAction(
  action: ExtItemAction,
  choice: number,
  targets: readonly ActionTarget[],
  onStep?: (done: number) => void,
  folder?: string,
): Promise<{ done: string[]; failed: number }> {
  const calls = action.choices[choice]?.calls ?? [];
  if (folder && action.folder_path) {
    await extensionsApi.post(fillPath(action.folder_path, { id: "", folder }));
    const models = [...new Set(targets.flatMap((t) => (t.model ? [t.model] : [])))];
    for (const c of calls.filter((x) => x.path.includes("{model}") && !x.path.includes("{id}"))) {
      for (const model of models) await extensionsApi.post(fillPath(c.path, { id: "", model }), c.body);
    }
    onStep?.(targets.length);
    return { done: targets.map((t) => t.id), failed: 0 };
  }
  const sent = new Set<string>();
  const done: string[] = [];
  let failed = 0;
  for (const t of targets) {
    try {
      for (const c of calls) {
        if (c.path.includes("{model}") && !t.model) continue;
        const path = fillPath(c.path, { id: t.id, model: t.model ?? null });
        const key = `${path}\n${JSON.stringify(c.body ?? null)}`;
        if (!c.path.includes("{id}") && sent.has(key)) continue;
        await extensionsApi.post(path, c.body);
        sent.add(key);
      }
      done.push(t.id);
    } catch {
      failed += 1;
    }
    onStep?.(done.length + failed);
  }
  return { done, failed };
}

/** The confirm dialog of one action on one or more results: the
 *  extension's words, how many results, a button per choice (a choice that
 *  names a model only when a target has one). `onDone(done)` after a run. */
export function ItemActionDialog({
  action,
  targets,
  folder,
  onClose,
  onDone,
}: {
  action: ExtItemAction;
  targets: readonly ActionTarget[];
  /** a whole Made folder was dropped (its results are `targets`) */
  folder?: string;
  onClose: () => void;
  onDone?: (done: string[]) => void | Promise<void>;
}) {
  const qc = useQueryClient();
  const [step, setStep] = useState(0);
  // when the result in hand was started, and a clock that ticks while it runs
  const [since, setSince] = useState(0);
  const [now, setNow] = useState(0);
  const many = targets.length > 1;
  const run = useMutation({
    mutationFn: async (i: number) => {
      setStep(0);
      setSince(Date.now());
      setNow(Date.now());
      const out = await runItemAction(action, i, targets, (n) => {
        setStep(n);
        setSince(Date.now());
      }, folder);
      await onDone?.(out.done);
      return { ...out, label: action.choices[i]!.label };
    },
    onSuccess: async ({ done, failed, label }) => {
      onClose();
      if (failed) {
        toastError(`Could not ${action.label.toLowerCase()} ${failed} of ${targets.length}`,
          new Error(`${done.length} went through`));
      } else {
        toast(many ? `${label} — done (${done.length})` : `${label} — done`);
      }
      await qc.invalidateQueries();
    },
    onError: (e) => toastError(`Could not ${action.label.toLowerCase()}`, e),
  });
  useEffect(() => {
    if (!run.isPending) return;
    const t = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(t);
  }, [run.isPending]);
  const total = targets.length;
  const wholeFolder = !!(folder && action.folder_path);
  const waited = Math.max(0, Math.round((now - since) / 1000));
  const hasModel = targets.some((t) => !!t.model);
  const choices = action.choices
    .map((c, i) => ({ c, i }))
    .filter(({ c }) => !c.needs_model || hasModel);
  return (
    <Dialog open onOpenChange={(o) => !o && !run.isPending && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{action.title}</DialogTitle>
          {many || folder
            ? <p className="type-small font-medium">
                {folder && action.folder_path ? "The folder, its subfolders and " : ""}
                {targets.length} {targets.length === 1 ? "result" : "results"}
              </p>
            : null}
          {action.description ? <DialogDescription>{action.description}</DialogDescription> : null}
        </DialogHeader>
        {run.isPending && (
          <div className="space-y-[var(--sh-s-8)]" role="status" aria-live="polite">
            <Progress value={total ? Math.round((step / total) * 100) : 0}
              aria-label={`${action.label}: ${step} of ${total} done`} />
            <p className="type-small text-fg">
              {wholeFolder ? `${action.label}: the folder and ${total} ${total === 1 ? "result" : "results"}`
                : `${action.label}: result ${Math.min(step + 1, total)} of ${total}`}
              <span className="text-fg-muted"> · {step} done · this one {waited} s</span>
            </p>
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={run.isPending}>Cancel</Button>
          {choices.map(({ c, i }) => (
            <Button key={c.label} onClick={() => run.mutate(i)}
              disabled={run.isPending || (!targets.length && !(folder && action.folder_path))}
              variant={i === 0 ? "default" : "outline"}>
              {run.isPending && run.variables === i
                ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
              {c.label}
              {run.isPending && run.variables === i && many ? ` · ${step}/${total}` : null}
            </Button>
          ))}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
