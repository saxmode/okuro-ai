// <!-- AGENT_HEADER
// role: code
// purpose: An installed okuro extension's PANELS in PRODUCE (okuro.extensions
//   `panels`): a header button each that opens a side panel showing the view
//   the extension serves at its path — headings, text, forms, tables with
//   per-row buttons, buttons. okuro only renders: every word, column and
//   action comes from the extension. A button or a form POSTs to the
//   extension's own route (asking first when it says `confirm`), then the
//   panel reads its view again; `open` shows another of its views; a view
//   with `refresh_s` is read again on that clock. And its REASON LINKS
//   (`reason_links`): under a failure reason whose text matches an
//   extension's pattern, a link that opens one of its panels with the
//   values the pattern found (lib/extensions-api reasonValues). With no
//   extension installed nothing renders.
// index: openExtensionPanel | closeExtensionPanel | ExtensionPanels | PanelView
//   | ExtensionReasonLinks
// AGENT_HEADER_END -->
import { useState, useSyncExternalStore } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Loader2, PanelRight } from "lucide-react";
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
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Textarea } from "@/components/ui/textarea";
import { toastError } from "@/lib/error-toast";
import {
  extensionsApi,
  reasonValues,
  withParam,
  type ExtBlock,
  type ExtButton,
  type ExtField,
  type ExtPanel,
  type ExtTone,
} from "@/lib/extensions-api";
import { cn } from "@/lib/utils";
import { useExtensionsUi } from "./extensions";

// --- which panel is open (one at a time, opened from the header or a reason link) ------

type Opened = { id: string; path?: string } | null;
let opened: Opened = null;
const subscribers = new Set<() => void>();

/** Open panel `id` (at `path`, else its own path). */
export function openExtensionPanel(id: string, path?: string): void {
  opened = { id, path };
  subscribers.forEach((f) => f());
}

export function closeExtensionPanel(): void {
  opened = null;
  subscribers.forEach((f) => f());
}

function useOpened(): Opened {
  return useSyncExternalStore(
    (f) => {
      subscribers.add(f);
      return () => subscribers.delete(f);
    },
    () => opened,
  );
}

/** The header buttons of every panel, and the one open panel. */
export function ExtensionPanels() {
  const panels = useExtensionsUi().data?.panels ?? [];
  const open = useOpened();
  // a panel its extension no longer offers (it was locked) closes
  const panel = open ? panels.find((p) => p.id === open.id) : undefined;
  if (!panels.length) return null;
  return (
    <>
      {panels.map((p) => (
        <Button key={p.id} variant="ghost" size="sm" onClick={() => openExtensionPanel(p.id)}>
          <PanelRight aria-hidden="true" />
          {p.label}
        </Button>
      ))}
      <Sheet open={!!panel} onOpenChange={(o) => { if (!o) closeExtensionPanel(); }}>
        {panel ? (
          <SheetContent side="right" className="w-[min(1200px,100vw)] overflow-y-auto">
            <PanelView key={`${panel.id}\n${open?.path ?? ""}`} panel={panel} start={open?.path ?? panel.path} />
          </SheetContent>
        ) : null}
      </Sheet>
    </>
  );
}

const TONE: Record<ExtTone, string> = {
  good: "text-success",
  bad: "text-destructive",
  muted: "text-fg-muted",
};

/** One panel's view: read from the extension, drawn block by block. */
export function PanelView({ panel, start }: { panel: ExtPanel; start: string }) {
  const [path, setPath] = useState(start);
  const [asking, setAsking] = useState<ExtButton | null>(null);
  const view = useQuery({
    queryKey: ["extensions", "panel", path],
    queryFn: () => extensionsApi.view(path),
    refetchInterval: (q) => (q.state.data?.refresh_s ? q.state.data.refresh_s * 1000 : false),
  });
  const act = useMutation({
    mutationFn: ({ b, values }: { b: ExtButton; values?: Record<string, unknown> }) =>
      extensionsApi.post(b.path!, values
        ? { ...((b.body as Record<string, unknown> | undefined) ?? {}), ...values }
        : b.body),
    onSettled: () => void view.refetch(),
    onError: (e, { b }) => toastError(`${b.label} did not go through`, e),
  });
  const press = (b: ExtButton, values?: Record<string, unknown>) => {
    if (b.open) {
      setPath(b.open);
      return;
    }
    if (!b.path) return;
    if (b.confirm && !values) {
      setAsking(b);
      return;
    }
    act.mutate({ b, values });
  };
  const busy = act.isPending;
  return (
    <div className="flex flex-col gap-4 p-4">
      <SheetHeader>
        <SheetTitle>{view.data?.title ?? panel.title ?? panel.label}</SheetTitle>
        <SheetDescription className="sr-only">{panel.label}</SheetDescription>
      </SheetHeader>
      {view.isPending ? <Loader2 className="animate-spin" aria-label="Loading" /> : null}
      {view.isError ? (
        <p className="type-small text-warning">{(view.error as Error)?.message ?? "Could not read this panel."}</p>
      ) : null}
      {(view.data?.blocks ?? []).map((b, i) => (
        <Block key={i} block={b} busy={busy} press={press} />
      ))}
      {asking ? (
        <Dialog open onOpenChange={(o) => { if (!o) setAsking(null); }}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{asking.label}</DialogTitle>
              <DialogDescription>{asking.confirm}</DialogDescription>
            </DialogHeader>
            <DialogFooter>
              <Button variant="outline" onClick={() => setAsking(null)}>Cancel</Button>
              <Button onClick={() => { act.mutate({ b: asking }); setAsking(null); }}>{asking.label}</Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      ) : null}
    </div>
  );
}

type Press = (b: ExtButton, values?: Record<string, unknown>) => void;

function ButtonRow({ buttons, busy, press }: { buttons: ExtButton[]; busy: boolean; press: Press }) {
  return (
    <div className="flex flex-wrap gap-2">
      {buttons.map((b) => (
        <Button key={b.label} size="sm" variant={b.variant === "outline" ? "outline" : "default"}
          disabled={busy && !b.open} onClick={() => press(b)}>
          {b.label}
        </Button>
      ))}
    </div>
  );
}

function Block({ block, busy, press }: { block: ExtBlock; busy: boolean; press: Press }) {
  switch (block.kind) {
    case "heading":
      return <h3 className="type-subtitle text-fg">{block.text}</h3>;
    case "text":
      return (
        <p className={cn("type-small whitespace-pre-line",
          block.tone === "warning" ? "text-warning" : block.tone === "muted" ? "text-fg-muted" : "text-fg")}>
          {block.text}
        </p>
      );
    case "buttons":
      return <ButtonRow buttons={block.buttons} busy={busy} press={press} />;
    case "form":
      // the server's values re-seed the form; typing is kept between reads
      return <Form key={`${block.id}\n${JSON.stringify(block.fields.map((f) => f.value ?? null))}`}
        block={block} busy={busy} press={press} />;
    case "table":
      return (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="text-xs text-fg-subtle">
              <tr>
                {block.columns.map((c) => (
                  <th key={c.key} className={cn("py-1 pr-3 font-normal", c.numeric && "text-right")}>{c.label}</th>
                ))}
                {block.rows.some((r) => r.buttons?.length) ? <th className="py-1 font-normal" aria-label="Actions" /> : null}
              </tr>
            </thead>
            <tbody>
              {block.rows.map((r) => (
                <tr key={r.id} className="border-t border-border-subtle align-top">
                  {block.columns.map((c) => {
                    const v = r.cells[c.key];
                    return (
                      <td key={c.key} className={cn("py-1.5 pr-3 break-words whitespace-pre-line",
                        c.numeric && "text-right tabular-nums", TONE[r.tones?.[c.key] as ExtTone] ?? "text-fg")}>
                        {v === null || v === undefined || v === "" ? "—" : String(v)}
                      </td>
                    );
                  })}
                  {block.rows.some((x) => x.buttons?.length) ? (
                    <td className="py-1.5">
                      {r.buttons?.length ? <ButtonRow buttons={r.buttons} busy={busy} press={press} /> : null}
                    </td>
                  ) : null}
                </tr>
              ))}
            </tbody>
          </table>
          {!block.rows.length && block.empty ? <p className="type-small text-fg-muted">{block.empty}</p> : null}
        </div>
      );
    default:
      return null;
  }
}

function seed(f: ExtField): string {
  return f.value === null || f.value === undefined ? "" : String(f.value);
}

function Form({ block, busy, press }: { block: Extract<ExtBlock, { kind: "form" }>; busy: boolean; press: Press }) {
  const [values, setValues] = useState<Record<string, string>>(
    () => Object.fromEntries(block.fields.map((f) => [f.name, seed(f)])));
  const set = (name: string, v: string) => setValues((old) => ({ ...old, [name]: v }));
  const submit = () => {
    const out: Record<string, unknown> = {};
    for (const f of block.fields) {
      const v = values[f.name] ?? "";
      out[f.name] = f.type === "number" ? (v === "" ? null : Number(v)) : v;
    }
    press(block.submit, out);
  };
  return (
    <form className="flex flex-col gap-2" onSubmit={(e) => { e.preventDefault(); submit(); }}>
      {block.fields.map((f) => {
        const id = `ext-${block.id}-${f.name}`;
        return (
          <label key={f.name} htmlFor={id} className="flex flex-col gap-1 type-small text-fg-muted">
            {f.label}
            {f.type === "textarea" ? (
              <Textarea id={id} rows={4} value={values[f.name] ?? ""} placeholder={f.placeholder}
                onChange={(e) => set(f.name, e.target.value)} />
            ) : f.type === "select" ? (
              <select id={id} value={values[f.name] ?? ""} onChange={(e) => set(f.name, e.target.value)}
                className="max-w-md rounded-sm border border-border-subtle bg-surface px-2 py-1 text-sm text-fg">
                {(f.options ?? []).map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
            ) : (
              <Input id={id} type={f.type === "number" ? "number" : "text"} className="max-w-xs"
                value={values[f.name] ?? ""} placeholder={f.placeholder}
                min={f.min} max={f.max} step={f.step}
                onChange={(e) => set(f.name, e.target.value)} />
            )}
          </label>
        );
      })}
      <div>
        <Button type="submit" size="sm" disabled={busy}>
          {busy ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
          {block.submit.label}
        </Button>
      </div>
    </form>
  );
}

/** Under one failure reason (the texts of the items it stands for): each
 *  extension link whose pattern finds values in them. */
export function ExtensionReasonLinks({ texts }: { texts: readonly (string | null | undefined)[] }) {
  const ui = useExtensionsUi().data;
  const links = ui?.reason_links ?? [];
  const panels = ui?.panels ?? [];
  const found = links
    .map((l) => ({ l, p: panels.find((p) => p.id === l.panel), values: reasonValues(l, texts) }))
    .filter((x) => x.p && x.values.length);
  if (!found.length) return null;
  return (
    <div className="flex flex-wrap gap-2">
      {found.map(({ l, p, values }) => (
        <Button key={l.id} variant="outline" size="xs"
          onClick={() => openExtensionPanel(p!.id, withParam(p!.path, l.param, values))}>
          {values.length > 1 && l.label_many ? l.label_many.replace("{n}", String(values.length)) : l.label}
        </Button>
      ))}
    </div>
  );
}
