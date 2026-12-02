// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · try Recipe versions side by side (okuro-produce R5). In an
//   ability's folded Details (experts): the Recipe versions of each model — each
//   model's row an element of the page's Dock (element mode, owner 2026-11-27):
//   a click picks it and the Dock at it holds Try side by side · Use version N,
//   the row carries no buttons. "Try versions side by side" — 2–3 versions on the same words, the same start
//   picture and the SAME seed per row, without changing what Make uses. The
//   view: columns = versions, rows = words; under each result thumbs + a note
//   (the verdict, saved on the result) and a folded Details with the settings
//   that actually ran (meta.run.executed). Plain words outside Details.
//   Starting a test is the owner's (POST /api/recipes/{id}/compare needs the
//   master token the web UI session holds). "Use version N" on a tested
//   version is the owner's own go-live (POST /api/recipes/{id}/live,
//   owner_action) — a version built outside a Try has no other way to live;
//   it asks in the ONE owner confirm every go-live shares (./go-live).
//   What a row starts from is read from the compared Recipe's MODULE PORTS
//   (data, GET /api/modules/{id}; owner 2026-11-19): every file port gets a
//   picker (From Made or a file), shared by every row and version; a required
//   one must be filled before Run, an optional one may stay empty (it drops
//   out, as a run does); a Module that takes no words runs one row of files.
//   Only what EVERY picked version can read is offered (GET /api/recipes/{id}/
//   takes): a port only some versions read says "only version N can use this"
//   and keeps Run off while it holds a file; the ticks re-check it.
// index: RecipeVersions | VersionLine | UseVersion | RecipeCompare | CompareSetup | portWords |
//   PortInput | CompareGrid | VersionCell | settingsLines | versionLabel
// AGENT_HEADER_END -->
import { useMemo, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { BadgeCheck, Columns3, Loader2, XIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { toastError } from "@/lib/error-toast";
import { cn } from "@/lib/utils";
import { madeApi, makeApi, type MakeInput } from "@/lib/make-api";
import { madeToInput } from "@/lib/made-input";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { useDockElement, useDockPick } from "./produce-dock";
import { AttachButton, InputChip, MadePicker, uploadInput } from "./make-input";
import { CompareRowsLightbox, type CompareRow } from "./compare-lightbox";
import {
  modulesApi,
  recipesApi,
  type CompareJob,
  type ModulePort,
  type RecipeCompareRun,
  type RecipeRow,
  type RecipeStatus,
  type Verdict,
} from "@/lib/recipes-api";
import { NoteBox, Thumbs } from "./better";
import { GoLiveDialog } from "./go-live";

/** Words a person reads for a version's state. */
const STATUS_WORDS: Record<RecipeStatus, string> = {
  draft: "not tested yet",
  tested: "tested",
  live: "in use now",
  retired: "no longer used",
};

export function versionLabel(version: number, status?: RecipeStatus): string {
  return status ? `Version ${version} · ${STATUS_WORDS[status]}` : `Version ${version}`;
}

/** The settings that ran, as plain label/value pairs (only those present). */
export function settingsLines(ex: Record<string, unknown>, seed?: number | null): [string, string][] {
  const out: [string, string][] = [];
  const v = (k: string) => ex[k];
  const has = (k: string) => v(k) !== undefined && v(k) !== null && v(k) !== "";
  if (has("steps")) out.push(["Steps", String(v("steps"))]);
  if (has("cfg")) out.push(["Guidance (CFG)", String(v("cfg"))]);
  if (has("guidance")) out.push(["Guidance", String(v("guidance"))]);
  if (has("sampler")) out.push(["Sampler", String(v("sampler"))]);
  if (has("scheduler")) out.push(["Scheduler", String(v("scheduler"))]);
  if (has("shift")) out.push(["Shift", String(v("shift"))]);
  if (has("width") && has("height")) out.push(["Size", `${v("width")} × ${v("height")}`]);
  if (has("frames")) out.push(["Frames", String(v("frames"))]);
  if (has("fps")) out.push(["Frames per second", String(v("fps"))]);
  if (has("seconds")) out.push(["Seconds", String(v("seconds"))]);
  if (typeof v("negative_sent") === "string") {
    out.push(["Negative prompt", (v("negative_sent") as string) || "none"]);
  }
  if (seed != null) out.push(["Seed", String(seed)]);
  return out;
}

const USABLE: RecipeStatus[] = ["draft", "tested", "live"];

/** Details fold: each model's Recipe versions, and the button to try them. */
export function RecipeVersions({ module, moduleLabel }: { module: string; moduleLabel?: string }) {
  const q = useQuery({
    queryKey: ["recipes", "list", module],
    queryFn: () => recipesApi.list({ module }),
  });
  const groups = useMemo(() => {
    const by = new Map<string, RecipeRow[]>();
    for (const r of q.data?.recipes ?? []) {
      if (!USABLE.includes(r.status)) continue;
      by.set(r.id, [...(by.get(r.id) ?? []), r]);
    }
    return [...by.entries()].filter(([, rows]) => rows.length >= 2);
  }, [q.data]);
  if (!groups.length) return null;
  return (
    <section className="space-y-2" aria-label="Recipe versions">
      <p className="text-sm font-medium text-fg">Recipe versions</p>
      {groups.map(([id, rows]) => (
        <VersionLine key={id} id={id} rows={rows} module={module} moduleLabel={moduleLabel ?? module} />
      ))}
    </section>
  );
}

/** One model's Recipe versions: an element of the page's Dock — Try side by side · Use version N
 *  (each tested one; the owner's go-live asks in its one confirm). */
function VersionLine({ id, rows, module, moduleLabel }: {
  id: string; rows: RecipeRow[]; module: string; moduleLabel: string;
}) {
  const [open, setOpen] = useState(false);
  const [asking, setAsking] = useState<number | null>(null);
  const pick = useDockPick();
  const member = "ui:produce.ability-actions";
  const tested = rows.filter((r) => r.status === "tested");
  const el = useDockElement(`recipe:${id}`, { items: [
    { id: "el:try-versions", icon: Columns3, member, primary: !tested.length, label: "Try versions side by side",
      onSelect: () => { pick?.clear("Try side by side"); setOpen(true); } },
    ...tested.map((r, i) => ({ id: `el:use-v${r.version}`, icon: BadgeCheck, member, primary: i === tested.length - 1,
      label: `Use version ${r.version} — what Make uses (asks first)`,
      onSelect: () => { pick?.clear("Use version"); setAsking(r.version); } })),
    // a named group: it holds the side-by-side and go-live dialogs it opens
  ] }, { shape: "group", label: id });
  return (
    <div {...el} className="flex flex-wrap items-center gap-2 rounded-sm">
      <span className="min-w-0 truncate text-xs text-fg-muted">{id}</span>
      <span className="text-xs text-fg-subtle">
        {rows.map((r) => `v${r.version} ${STATUS_WORDS[r.status]}`).join(" · ")}
      </span>
      {open && <RecipeCompare recipeId={id} module={module} versions={rows} onClose={() => setOpen(false)} />}
      {asking != null && (
        <GoLiveDialog moduleLabel={moduleLabel} from="live"
          choices={[{ recipe: id, version: asking }]} onClose={() => setAsking(null)} />
      )}
    </div>
  );
}

/** The owner's own switch: a tested version becomes the one Make uses. Asked
 *  once more in the shared owner confirm (./go-live) — what Make uses changes
 *  for every run after it. */
export function UseVersion({ recipeId, version, moduleLabel }: {
  recipeId: string; version: number; moduleLabel: string;
}) {
  const [asking, setAsking] = useState(false);
  return (
    <>
      <Button variant="outline" size="xs" onClick={() => setAsking(true)}>
        Use version {version}
      </Button>
      {asking && (
        <GoLiveDialog moduleLabel={moduleLabel} from="live"
          choices={[{ recipe: recipeId, version }]} onClose={() => setAsking(false)} />
      )}
    </>
  );
}

/** The dialog: what to run, then the grid of results. */
export function RecipeCompare({
  recipeId,
  module,
  versions,
  onClose,
  initialRun = null,
}: {
  recipeId: string;
  /** the Recipe's Module (its ports say what a row starts from); default: the id's first part */
  module?: string;
  versions: Pick<RecipeRow, "version" | "status">[];
  onClose: () => void;
  initialRun?: RecipeCompareRun | null;
}) {
  const [run, setRun] = useState<RecipeCompareRun | null>(initialRun);
  const statusOf = useMemo(
    () => Object.fromEntries(versions.map((v) => [v.version, v.status])) as Record<number, RecipeStatus>,
    [versions],
  );
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent
        showCloseButton={false}
        className="flex h-[calc(100dvh-1rem)] max-h-none w-[calc(100vw-1rem)] max-w-none flex-col gap-3 overflow-y-auto p-3"
      >
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0 space-y-0.5">
            <DialogTitle className="text-sm font-semibold text-fg">Recipe versions side by side</DialogTitle>
            <DialogDescription className="text-xs text-fg-muted">
              Same words and the same seed in every row. What Make uses does not change.
            </DialogDescription>
          </div>
          <Button variant="ghost" size="icon-sm" aria-label="Close" onClick={onClose}>
            <XIcon aria-hidden="true" />
          </Button>
        </div>
        {run ? (
          <>
            <CompareGrid run={run} statusOf={statusOf} />
            <div>
              <Button variant="outline" size="sm" onClick={() => setRun(null)}>Try other words</Button>
            </div>
          </>
        ) : (
          <CompareSetup recipeId={recipeId} module={module} versions={versions} onRun={setRun} />
        )}
      </DialogContent>
    </Dialog>
  );
}

/** A role id in plain words ("end_frame" -> "end frame"). */
const roleWord = (r: string) => r.replace(/_/g, " ");
const NOUN: Record<string, string> = { image: "picture", mask: "mask", audio: "sound", video: "clip" };

/** What one file port is, in plain words — read from the port (data): the
 *  mode's own input ("the picture it starts from"), a one-role port ("end
 *  frame picture"), a reference port ("reference picture — person, outfit or
 *  place"). */
export function portWords(port: string, spec: ModulePort): string {
  const noun = NOUN[spec.media] ?? spec.media;
  const roles = spec.roles ?? [];
  if (roles.length) {
    const words = roles.map(roleWord);
    const either = words.length < 2 ? words[0] : `${words.slice(0, -1).join(", ")} or ${words.at(-1)}`;
    return `Reference ${noun} — ${either}`;
  }
  if (spec.role) return `${roleWord(spec.role)[0]!.toUpperCase()}${roleWord(spec.role).slice(1)} ${noun}`;
  if (port === spec.media) return `The ${noun} it starts from`;
  return `${port.replace(/_/g, " ")} (${noun})`;
}

/** One file port's input: From Made or a file; the chosen one as a chip. */
export function PortInput({ port, spec, value, onChange, note }: {
  port: string;
  spec: ModulePort;
  value: MakeInput | undefined;
  onChange: (v: MakeInput | undefined) => void;
  /** which picked versions can use it, when not all of them can */
  note?: string | null;
}) {
  const [picking, setPicking] = useState(false);
  const [busy, setBusy] = useState(false);
  const label = `${portWords(port, spec)}${spec.required ? "" : " · optional"}`;
  const picture = spec.media === "image" || spec.media === "mask";
  const accept = picture ? "image/*" : spec.media === "audio" ? "audio/*" : spec.media === "video" ? "video/*" : undefined;
  return (
    <div className="space-y-1" data-port={port} data-okuro-members="button, input">
      {value ? (
        <InputChip input={value} label={`${label}: ${value.name}`} onClear={() => onChange(undefined)} />
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs text-fg">{label}</span>
          <Button type="button" variant="ghost" size="xs" aria-expanded={picking}
            aria-label={`${portWords(port, spec)}: from Made`} onClick={() => setPicking(!picking)}>
            From Made
          </Button>
          <AttachButton busy={busy} label="From a file" inputLabel={`${portWords(port, spec)}: from a file`}
            {...(accept ? { accept } : {})}
            onFile={(f) => {
              setBusy(true);
              uploadInput(f).then((inp) => onChange(inp))
                .catch((e: unknown) => toastError("Could not add the file", e))
                .finally(() => setBusy(false));
            }} />
        </div>
      )}
      {note && <p className="text-xs text-warning" data-port-note={port}>{note}</p>}
      {picking && !value && (
        <MadePicker {...(picture ? { only: "pictures" as const } : {})} verb={`Use as ${portWords(port, spec).toLowerCase()}:`}
          onPick={(it) => {
            const inp = madeToInput(it);
            if (inp) onChange(inp);
            setPicking(false);
          }} />
      )}
    </div>
  );
}

/** Pick 2–3 versions, what every row starts from (the Module's file ports),
 *  words (one row per line), Quick or Best. */
export function CompareSetup({
  recipeId,
  module,
  versions,
  onRun,
}: {
  recipeId: string;
  module?: string;
  versions: Pick<RecipeRow, "version" | "status">[];
  onRun: (r: RecipeCompareRun) => void;
}) {
  const usable = versions.filter((v) => USABLE.includes(v.status));
  const [picked, setPicked] = useState<number[]>(usable.slice(-3).map((v) => v.version));
  const [text, setText] = useState("");
  const [quality, setQuality] = useState<"quick" | "best">("quick");
  const [inputs, setInputs] = useState<Record<string, MakeInput>>({});
  const { ref: coInputsRef } = useCopresenceTarget("ui:produce.compare-inputs", "What every row starts from");
  // what a row takes is the Module's own ports (data); unreadable: words only, as before
  const moduleId = module ?? recipeId.split("/")[0] ?? "";
  const modQ = useQuery({
    queryKey: ["modules", "row", moduleId],
    queryFn: () => modulesApi.get(moduleId),
    enabled: !!moduleId,
    retry: false,
    staleTime: 30_000,
  });
  const ports = modQ.data?.ports ?? {};
  // what each version can read (its graph's slots per mode): offer only what
  // EVERY picked version can use; unreadable: every port, the server refuses
  const takesQ = useQuery({
    queryKey: ["recipes", "takes", recipeId],
    queryFn: () => recipesApi.takes(recipeId),
    retry: false,
    staleTime: 30_000,
  });
  const readsOf = new Map((takesQ.data?.versions ?? []).map((v) => [v.version, new Set(v.reads)]));
  const fitKnown = takesQ.isSuccess && (takesQ.data?.versions?.length ?? 0) > 0;
  const readers = (port: string) => picked.filter((v) => readsOf.get(v)?.has(port)).sort((a, b) => a - b);
  const fitsAll = (port: string) => !fitKnown || readers(port).length === picked.length;
  const noteOf = (port: string): string | null => {
    if (fitsAll(port)) return null;
    const r = readers(port);
    if (!r.length) return "None of the picked versions can use this.";
    const list = r.length === 1 ? `version ${r[0]}` : `versions ${r.slice(0, -1).join(", ")} and ${r.at(-1)}`;
    return `Only ${list} can use this.`;
  };
  const files = Object.entries(ports).filter(([k, p]) => p.media !== "text"
    && (!fitKnown || p.required || readers(k).length > 0 || !!inputs[k]));
  // a row that declares no ports (or none readable) takes words, as before
  const known = modQ.isSuccess && Object.keys(ports).length > 0;
  const wordsPort = known ? Object.values(ports).find((p) => p.media === "text") : { media: "text", required: true };
  const needsWords = !!wordsPort && wordsPort.required !== false;
  const missing = files.filter(([k, p]) => p.required && !inputs[k]).map(([k, p]) => portWords(k, p));
  const lines = wordsPort ? text.split("\n").map((l) => l.trim()).filter(Boolean).slice(0, 6) : [];
  const given = Object.fromEntries(Object.entries(inputs).map(([k, v]) => [k, v.id]));
  const rows = lines.length || (!needsWords && Object.keys(given).length ? 1 : 0);
  const start = useMutation({
    mutationFn: () =>
      recipesApi.compare(recipeId, {
        versions: [...picked].sort((a, b) => a - b),
        prompts: lines.map((words) => ({ words })),
        ...(Object.keys(given).length ? { inputs: given } : {}),
        quality,
      }),
    onSuccess: onRun,
    onError: (e: unknown) => toastError("Could not start this", e),
  });
  const toggle = (v: number) =>
    setPicked((p) => (p.includes(v) ? p.filter((x) => x !== v) : p.length >= 3 ? p : [...p, v]));
  // a file given for a port not every picked version can use: Run stays off
  const unfit = Object.keys(inputs).filter((k) => !fitsAll(k));
  const ok = picked.length >= 2 && picked.length <= 3 && !modQ.isLoading && !takesQ.isLoading
    && missing.length === 0 && unfit.length === 0 && rows > 0 && (!needsWords || lines.length > 0);
  return (
    <form className="max-w-xl space-y-3" onSubmit={(e) => { e.preventDefault(); if (ok) start.mutate(); }}>
      <fieldset className="space-y-1">
        <legend className="text-sm text-fg">Which versions? (two or three)</legend>
        <div className="flex flex-wrap gap-2">
          {usable.map((v) => (
            <label key={v.version}
              className={cn("flex cursor-pointer items-center gap-2 rounded-md border px-2 py-1 text-xs",
                picked.includes(v.version) ? "border-accent text-fg" : "border-border-subtle text-fg-muted")}>
              <input type="checkbox" checked={picked.includes(v.version)} onChange={() => toggle(v.version)} />
              {versionLabel(v.version, v.status)}
            </label>
          ))}
        </div>
      </fieldset>
      {files.length > 0 && (
        <fieldset ref={coInputsRef} className="space-y-2" data-okuro-members="button, input"
          aria-label="What every row starts from">
          <legend className="text-sm text-fg">What every row starts from — the same for every version</legend>
          {files.map(([port, spec]) => (
            <PortInput key={port} port={port} spec={spec} value={inputs[port]} note={noteOf(port)}
              onChange={(v) => setInputs((cur) => {
                const next = { ...cur };
                if (v) next[port] = v;
                else delete next[port];
                return next;
              })} />
          ))}
          {missing.length > 0 && (
            <p className="text-xs text-fg-muted">Still needed: {missing.join(", ")}.</p>
          )}
          {unfit.length > 0 && (
            <p className="text-xs text-warning" role="status">
              Take away what not every picked version can use, or pick versions that can.
            </p>
          )}
        </fieldset>
      )}
      {wordsPort && (
        <label className="block space-y-1">
          <span className="text-sm text-fg">
            Words to try — one per line, up to six{needsWords ? "" : " (optional)"}
          </span>
          <textarea value={text} onChange={(e) => setText(e.target.value)} rows={3}
            placeholder={"a red fox in snow\na lighthouse at dusk"}
            className="w-full rounded-md border border-border-subtle bg-surface-elevated px-3 py-2 text-sm text-fg placeholder:text-fg-subtle focus:outline-none focus:ring-1 focus:ring-border" />
        </label>
      )}
      <div className="flex flex-wrap items-center gap-2" role="radiogroup" aria-label="Quick or Best">
        {(["quick", "best"] as const).map((qv) => (
          <Button key={qv} type="button" size="sm" variant={quality === qv ? "default" : "outline"}
            role="radio" aria-checked={quality === qv} onClick={() => setQuality(qv)}>
            {qv === "quick" ? "Quick" : "Best"}
          </Button>
        ))}
        <Button type="submit" size="sm" disabled={!ok || start.isPending}>
          {start.isPending ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
          Run {rows > 1 ? `${rows} rows` : "it"}
        </Button>
      </div>
    </form>
  );
}

/** Columns = versions, rows = words; every cell under the same row has the same seed. */
export function CompareGrid({
  run,
  statusOf = {},
}: {
  run: RecipeCompareRun;
  statusOf?: Record<number, RecipeStatus>;
}) {
  const expected = run.rows.reduce((n, r) => n + r.jobs.length, 0);
  const vq = useQuery({
    queryKey: ["recipes", "verdicts", run.recipe_id, run.group],
    queryFn: () => recipesApi.verdicts(run.recipe_id, { batch: run.group }),
    refetchInterval: (q) => ((q.state.data?.verdicts.length ?? 0) >= expected ? false : 2500),
  });
  const byAsset = useMemo(
    () => Object.fromEntries((vq.data?.verdicts ?? []).map((v) => [v.asset_id, v])) as Record<string, Verdict>,
    [vq.data],
  );
  const versions = run.versions;
  // owner rule 0299d57f: a click on a result opens its row's versions side by
  // side in the lightbox; ←/→ go to the next words.
  const [openRow, setOpenRow] = useState<number | null>(null);
  const lightRows: CompareRow[] = run.rows.map((row) => ({
    label: `“${row.words}”`,
    cells: versions.flatMap((v) => {
      const job = row.jobs.find((j) => j.version === v);
      return job ? [{ label: versionLabel(v, statusOf[v] ?? job.status), jobId: job.job_id }] : [];
    }),
  }));
  // ONE GRID, ROWS AS SUBGRIDS, AND A WORDS TRACK SIZED BY ITS WORDS. Each row
  // used to be its own grid with a `14rem` words track: written for a 16px rem,
  // but the shell's root is 50%, so 14rem is 112px and a prompt wrapped to 6-10
  // lines beside 392px pictures (measured, 1366x900). `fit-content(25%)`
  // follows the words up to a quarter of the table; the subgrid keeps every
  // row's pictures in the same columns, which a per-row content track would not.
  const cols = versions.length === 3 ? "md:grid-cols-[fit-content(25%)_repeat(3,minmax(0,1fr))]"
    : "md:grid-cols-[fit-content(25%)_repeat(2,minmax(0,1fr))]";
  const row = "md:col-span-full md:grid-cols-subgrid";
  return (
    <div role="table" aria-label="Versions side by side"
      className={cn("space-y-3 md:grid md:gap-3 md:space-y-0", cols)}>
      <div role="row" className={cn("hidden md:grid", row)}>
        <span role="columnheader" className="text-xs text-fg-subtle">Words</span>
        {versions.map((v) => (
          <span key={v} role="columnheader" className="text-xs font-medium text-fg">
            {versionLabel(v, statusOf[v] ?? run.rows[0]?.jobs.find((j) => j.version === v)?.status)}
          </span>
        ))}
      </div>
      {run.rows.map((row, ri) => (
        <div key={`${ri}-${row.words}`} role="row"
          className={cn("grid grid-cols-1 gap-3 border-t border-border-subtle pt-3", row)}>
          <div role="rowheader" className="space-y-0.5">
            <p className="text-sm text-fg">“{row.words}”</p>
            {row.image ? <p className="text-xs text-fg-muted">Starts from your picture</p> : null}
            <p className="text-xs text-fg-subtle">Same seed for every version</p>
          </div>
          {versions.map((v) => {
            const job = row.jobs.find((j) => j.version === v);
            return job ? (
              <VersionCell key={v} job={job} label={versionLabel(v, statusOf[v] ?? job.status)}
                byAsset={byAsset} seed={row.seed} onOpen={() => setOpenRow(ri)} />
            ) : (
              <div key={v} role="cell" />
            );
          })}
        </div>
      ))}
      {openRow != null && (
        <CompareRowsLightbox rows={lightRows} start={openRow} noun="Words"
          title="Recipe versions side by side" description="Same words and the same seed in every row."
          onClose={() => setOpenRow(null)} />
      )}
    </div>
  );
}

/** One version's result in one row: picture, thumbs + note, the settings that ran. */
function VersionCell({
  job,
  label,
  byAsset,
  seed,
  onOpen,
}: {
  job: CompareJob;
  label: string;
  byAsset: Record<string, Verdict>;
  seed: number;
  /** open this row side by side in the lightbox */
  onOpen?: () => void;
}) {
  const jq = useQuery({
    queryKey: ["make", "job", job.job_id],
    queryFn: () => makeApi.job(job.job_id),
    refetchInterval: (q) => {
      const st = q.state.data?.state;
      return st === "done" || st === "failed" || st === "cancelled" ? false : 2000;
    },
  });
  const j = jq.data;
  const assetId = j?.asset_ids?.[0];
  const verdict = assetId ? byAsset[assetId] : undefined;
  const itemQ = useQuery({
    queryKey: ["made", "item", assetId],
    queryFn: () => madeApi.get(assetId as string),
    enabled: !!assetId,
  });
  const item = itemQ.data;
  const lines = verdict ? settingsLines(verdict.executed, verdict.seed ?? seed) : [];
  return (
    <div role="cell" aria-label={label} className="min-w-0 space-y-2">
      <p className="text-xs font-medium text-fg md:hidden">{label}</p>
      {j?.state === "failed" ? (
        <p className="text-sm text-fg-muted">Could not finish this one</p>
      ) : !verdict ? (
        <div className="flex aspect-square w-full items-center justify-center rounded-md bg-surface-elevated text-xs text-fg-muted md:max-h-[34vh]">
          <Loader2 className="mr-2 size-4 animate-spin" aria-hidden="true" />
          {j?.state === "running" ? j.message : j?.ahead ? `Waits · ${j.ahead} ahead` : "Waits in line"}
        </div>
      ) : verdict.kind === "video" ? (
        <div className="space-y-1">
          <video src={madeApi.fileUrl(verdict)} controls loop muted
            className="aspect-video w-full rounded-md bg-surface-elevated object-contain md:max-h-[34vh]" />
          {onOpen ? (
            <Button variant="ghost" size="xs" onClick={onOpen}>See side by side</Button>
          ) : null}
        </div>
      ) : (
        <button type="button" onClick={onOpen} disabled={!onOpen}
          aria-label={`See ${label} side by side`}
          className="block w-full cursor-zoom-in rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">
          <img src={madeApi.fileUrl(verdict)} alt={`${label}: ${verdict.words ?? ""}`}
            className="aspect-square w-full rounded-md bg-surface-elevated object-contain md:max-h-[34vh]" />
        </button>
      )}
      {verdict && (
        <div className="space-y-1">
          {verdict.format_label ? (
            <p className="text-xs text-fg-muted" data-slot="asked-for">{verdict.format_label}</p>
          ) : null}
          <div className="flex items-center gap-1">
            {item ? <Thumbs item={item} /> : null}
            <NoteBox key={verdict.asset_id} id={verdict.asset_id} initial={verdict.comment} compact />
          </div>
          <details className="rounded-md border border-border-subtle bg-surface-subtle px-2 py-1">
            <summary className="cursor-pointer text-xs text-fg-muted">Details</summary>
            <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs">
              {lines.map(([k, val]) => (
                <div key={k} className="contents">
                  <dt className="text-fg-subtle">{k}</dt>
                  <dd className="min-w-0 truncate text-fg" title={val}>{val}</dd>
                </div>
              ))}
              {verdict.mismatch.length > 0 && (
                <>
                  <dt className="text-warning">Differs</dt>
                  <dd className="text-warning">{verdict.mismatch.join("; ")}</dd>
                </>
              )}
            </dl>
          </details>
        </div>
      )}
    </div>
  );
}
