import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent, type FormEvent, type ReactNode } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";
import { knowCorporaScope, usePublishViewContext } from "@/shell/chat/view-context";
import { coTargetRef, useCopresenceTarget } from "@/shell/chat/copresence";
import { CoMark } from "@/shell/components/CoMark";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight,
  Check,
  Download,
  ExternalLink,
  File as FileIcon,
  FileArchive,
  FileAudio,
  FileImage,
  FileText,
  FileType,
  FileVideo,
  Folder,
  History,
  Loader2,
  MoreHorizontal,
  Pencil,
  Plus,
  Presentation,
  Search,
  Sparkles,
  Upload,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dock, DOCK_LIST, dockRow, useDockSelection, type DockItem, type DockSelection } from "@/components/ui/dock";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { EmptyState } from "@/components/ui/empty-state";
import { FieldLabel } from "@/components/ui/form-primitives";
import { Input } from "@/components/ui/input";
import { PathPicker } from "@/components/ui/path-picker";
import { Progress } from "@/components/ui/progress";
import { MasterDetail } from "@/components/ui/master-detail";
import { StackedRow } from "@/components/ui/row";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { StatusBadge } from "@/components/ui/status-badge";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { toast } from "@/components/ui/toast";
import { DetailDrawer } from "@/components/knowledge/detail-drawer";
import { FileShelves } from "@/components/roles/file-shelves";
import {
  CaptionLine,
  CaptionModeControl,
  CorpusOrigin,
} from "@/components/corpora/corpus-media";
import { captionParam, type CaptionEstimate, type CaptionMode } from "@/lib/corpus-media";
import {
  diffLineKind,
  FILE_KINDS,
  fileDetailPath,
  filesApi,
  formatEstimate,
  groupByParent,
  isContainer,
  isNotAvailable,
  metaFacts,
  sourceFact,
  versionNote,
  type ClaimTriple,
  type DiffUnit,
  type FileKind,
  type FileRow,
  type FileStatus,
  type IngestedFile,
  type IngestResponse,
} from "@/lib/files-api";
import { formatAge, formatBytes } from "@/lib/format";
import { bylineOf, displayName, groupBySource } from "@/lib/file-display";
import { RowGroups } from "@/components/ui/row-groups";
import { JobProgress } from "@/components/jobs/job-progress";
import { useJob } from "@/hooks/use-job";
import { useNodeDetail } from "@/hooks/use-knowledge";
import { FileReader } from "@/components/files/file-reader";
import {
  LOCATOR_PARAM,
  resolveLocator,
  UNIT_PARAM,
  unitFromParam,
  unitNoun,
  unitParam,
} from "@/lib/file-reader";
import { isSettled, jobFile, splitJob, succeeded, type Job, type JobHandle } from "@/lib/jobs-api";
import { projectsApi } from "@/lib/projects-api";
import { cn } from "@/lib/utils";
import type { ColorClass } from "@/types/api";
import { useDetailTitle, useSectionTitle } from "@/shell/components/PageTitle";

/**
 * KNOW/CORPORA · FILES — upload a file into the brain and see what was read
 * from it. Mounted by `shell/mounts/know-corpora.tsx`.
 *
 * Backend: /api/files (src/okuro/web/app.py → okuro.files.store). The original
 * is kept in the blob store whatever happens; a failed extraction is a row with
 * status=failed and its error, never a lost upload.
 */

const LIST_PATH = "/know/corpora?view=files";
const detailPath = fileDetailPath;
/** The detail of `id` opened at a search hit's locator (resolved by the reader). */
const hitPath = (id: string, locator: string | null) =>
  locator ? `${detailPath(id)}&${LOCATOR_PARAM}=${encodeURIComponent(locator)}` : detailPath(id);
/** The detail of `id` with "what changed since `against`" open. */
const diffPath = (id: string, against: string) => `${detailPath(id)}&diff=${encodeURIComponent(against)}`;

/** Radix Select cannot hold "" as a value. */
const NONE = "__none__";

const KIND_ICON: Record<FileKind, typeof FileIcon> = {
  text: FileText,
  document: FileType,
  slides: Presentation,
  image: FileImage,
  audio: FileAudio,
  video: FileVideo,
  archive: FileArchive,
  folder: Folder,
};

/** File status → the shared role vocabulary (lib/status-vocabulary.ts). */
function statusTone(status: FileStatus): ColorClass {
  if (status === "ok") return "success";
  if (status === "failed") return "error";
  return "neutral";
}

function KindIcon({ kind }: { kind: FileKind }) {
  const Icon = KIND_ICON[kind] ?? FileIcon;
  return <Icon className="size-4 shrink-0 text-fg-muted" aria-label={kind} />;
}

function FileStatusBadge({ status }: { status: FileStatus }) {
  return <StatusBadge tone={statusTone(status)} label={status} showDot />;
}

/**
 * Is the file findable by semantic search? Ready once every unit has a vector;
 * until then the daemon's backfill is still embedding it. A container is never
 * searched itself, a file with no units has nothing to embed.
 */
function searchState(f: FileRow): "ready" | "embedding" | null {
  if (isContainer(f.kind) || (f.unit_count ?? 0) === 0) return null;
  if (f.search_ready === undefined) return null; // older backend: unknown
  return f.search_ready ? "ready" : "embedding";
}

/** A STATUS SHOWS ONLY WHEN IT NEEDS YOU (owner, 2026-11-21, Files option A):
 *  "searchable" sat on 200 of 200 rows and said nothing. The list's lead line
 *  says the whole set is searchable; a row speaks only while it is not. */
function SearchReadyBadge({ file }: { file: FileRow }) {
  return searchState(file) === "embedding" ? <StatusBadge tone="warning" label="embedding…" /> : null;
}

function useProjectSlugs(): string[] {
  const { data } = useQuery({
    queryKey: ["projects", "slugs"],
    queryFn: () => projectsApi.list(),
    staleTime: 60_000,
  });
  return useMemo(
    () => (data?.projects ?? []).map((p) => p.slug).sort((a, b) => a.localeCompare(b)),
    [data],
  );
}

function ProjectSelect({
  id,
  value,
  onChange,
  slugs,
  noneLabel,
}: {
  id: string;
  value: string;
  onChange: (v: string) => void;
  slugs: string[];
  noneLabel: string;
}) {
  return (
    <Select value={value || NONE} onValueChange={(v) => onChange(v === NONE ? "" : v)}>
      <SelectTrigger id={id}>
        <SelectValue placeholder={noneLabel} />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={NONE}>{noneLabel}</SelectItem>
        {slugs.map((s) => (
          <SelectItem key={s} value={s}>
            {s}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/** The section rail that switches to GAPS, COMPARE … is the mount's
 *  (`shell/mounts/know-corpora.tsx`), not this page's plate. */
export function FilesPage({ fileId }: { fileId?: string }) {
  const navigate = useNavigate();
  const open = !!fileId;
  /* LIST AND READER SIDE BY SIDE — the same MasterDetail the section rail
     uses. Opening a file keeps the list (its filters, search and scroll) on
     screen; below MasterDetail's container threshold the two are one screen
     at a time with a way back, as before. With no file open the list takes
     the whole width and the reader pane is not drawn. */
  return (
    <MasterDetail
      open={open}
      onBack={() => navigate(LIST_PATH)}
      backLabel="All files"
      className={cn(
        open
          ? "[&>.mdl-in>.mdl-master]:w-80 [&>.mdl-in>.mdl-master]:shrink-0!"
          : "[&>.mdl-in>.mdl-master]:min-w-0 [&>.mdl-in>.mdl-master]:flex-1! [&>.mdl-in>.mdl-detail]:hidden!",
      )}
      master={<FilesList openId={fileId} />}
      detail={fileId ? <FileDetail id={fileId} /> : null}
    />
  );
}

// ── List: upload · search · ingested files ───────────────────────────

type UploadJob = {
  key: string;
  name: string;
  /** `unavailable` = the backend has no route for this yet (folder ingest);
   *  `job` = the backend answered 202 and the ingest runs as a durable job */
  phase: "uploading" | "reading" | "job" | "done" | "error" | "unavailable";
  percent: number;
  /** the file_ingest job (202) — the row follows it with JobProgress */
  job?: JobHandle;
  result?: IngestResponse;
  error?: string;
  /** the owner's answer to the result's version_candidate */
  candidate?: "replacing" | "replaced" | "kept";
  /** the durable job has settled (done, failed, cancelled) */
  settled?: boolean;
};

const countLabel = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

const claimsToast = (added: number) =>
  added > 0
    ? `${countLabel(added, "claim", "claims")} added to the knowledge graph`
    : "No new claims — the extractor found nothing it had not seen";

/* PAGE PLAN — Files on the COLLECTION template (owner, 2026-11-21, option A;
 * rulebook `template.collection`: "What is in this set, and what needs me?").
 *   band     sections (the Corpora rail) · Add files (one primary)
 *   lead     what the set is and what needs you          type-body fg-muted
 *   coverage how much is shown · kinds · older versions   type-small fg-muted
 *   filters  project · kind · search inside files
 *   body     groups by source: head = SectionLabel (label role) + count
 *            line (type-small); rows = StackedRow, name type-lead, facts
 *            type-small; three rows per group until "+ N more"
 *   states   loading spinner · empty with what to do · a status only when
 *            it needs you
 * Before/after: the owner's research page okuro-corpora-files-2026-11-21. */
const GROUP_PREVIEW = 3;

function FilesList({ openId }: { openId?: string }) {
  const qc = useQueryClient();
  const narrow = !!openId;
  const navigate = useNavigate();
  const slugs = useProjectSlugs();
  const [addOpen, setAddOpen] = useState(false);

  // filters shared by the list and the search
  const [project, setProject] = useState("");
  const [kind, setKind] = useState<FileKind | "all">("all");
  const [showOld, setShowOld] = useState(false);

  const { data, isLoading } = useQuery({
    queryKey: ["files", "list", project, kind, showOld],
    queryFn: () =>
      filesApi.list({
        project: project || undefined,
        kind: kind === "all" ? undefined : kind,
        limit: 200,
        includeVersions: showOld,
      }),
  });
  const files = data?.files ?? [];
  const groups = useMemo(() => groupBySource(files), [files]);
  const needsYou = files.filter((f) => f.status !== "ok" || searchState(f) === "embedding").length;
  const sources = new Set(files.map((f) => f.project ?? "")).size;
  const kindCounts = FILE_KINDS.map((k) => [k, files.filter((f) => f.kind === k).length] as const)
    .filter(([, n]) => n > 0)
    .sort((a, b) => b[1] - a[1]);
  // Chat side panel (D5): what this list shows — filters and the first rows.
  usePublishViewContext(knowCorporaScope("files"), {
    mode: "librarian",
    query: { filters: { project: project || null, kind, older_versions: showOld } },
    entities: files.slice(0, 10).map((f) => ({ kind: "file", id: f.id, title: f.title, rel: "listed" })),
  });

  /* THE UPLOAD QUEUE LIVES HERE, NOT IN THE DIALOG. Radix unmounts a closed
     dialog's content, so a queue held inside it would stop following its jobs
     the moment the dialog closes. The list outlives the dialog. */
  const onUploaded = useCallback(() => qc.invalidateQueries({ queryKey: ["files"] }), [qc]);
  const queue = useUploadQueue(onUploaded);
  const openFile = useCallback(
    (id: string) => {
      setAddOpen(false);
      navigate(detailPath(id));
    },
    [navigate],
  );

  // CO-PRESENCE: the controls okuro can SHOW here (ui_point targets).
  const { ref: coAddRef } = useCopresenceTarget("ui:files.add", "Add files");
  const { ref: coFiltersRef } = useCopresenceTarget("ui:files.filters", "Filter by project or kind");
  const { ref: coSearchRef } = useCopresenceTarget("ui:files.search", "Search inside files");
  const { ref: coOlderRef } = useCopresenceTarget("ui:files.older", "Older versions");
  const { ref: coGroupsRef } = useCopresenceTarget("ui:files.groups", "Files by source");

  /* ELEMENT MODE (owner 2026-11-27): a file row carries no icons of its own. A click still opens
     the file (its link) AND picks the row: while the list stays on screen beside the reader the
     page's Dock comes under (or over) it with Source ↗ · Open; right-click picks without opening.
     The list has no home line (Add files is the plate's), so the Dock is drawn only at a pick. */
  const listRef = useRef<HTMLDivElement | null>(null);
  const surfaceRef = useRef<HTMLElement | null>(null);
  const sel = useDockSelection(surfaceRef, listRef);
  const { ref: coFileActions } = useCopresenceTarget("ui:files.file-actions", "File functions");
  const pickedFile = sel.selected?.key.startsWith("file:")
    ? files.find((f) => `file:${f.id}` === sel.selected!.key)
    : undefined;
  const fileItems = (f: FileRow): DockItem[] => {
    const m = "ui:files.file-actions";
    const url = f.corpus?.url;
    const isOpen = f.id === openId;
    return [
      ...(url ? [{ id: "el:source", icon: ExternalLink, member: m,
        label: `Open ${f.corpus?.title ?? "the page"} at the source ↗`,
        onSelect: () => { sel.clear("Source"); window.open(url, "_blank", "noreferrer"); } }] : []),
      { id: "el:open", icon: ArrowRight, primary: true, member: m, disabled: isOpen,
        label: isOpen ? "Open — it is open beside the list" : `Open ${displayName(f)}`,
        onSelect: () => navigate(detailPath(f.id)) },
    ];
  };
  const dockSelection: DockSelection | null = sel.selected && pickedFile
    ? { key: sel.selected.key, element: sel.selected.element, items: fileItems(pickedFile), onClear: (how) => sel.clear(how) }
    : null;
  // the line's co-presence target only while a line shows (at home the bar is empty and inert)
  const showing = !!dockSelection;
  const dockRoot = useCallback((el: HTMLElement | null) => (showing ? coFileActions(el) : undefined), [coFileActions, showing]);

  /* ONE ACTION ON THE PLATE: ingest is something you do, the library is the page. */
  const header = useMemo(
    () => ({
      actions: (
        <Button ref={coAddRef} onClick={() => setAddOpen(true)} className="gap-2">
          <Plus /> Add files
        </Button>
      ),
    }),
    [coAddRef],
  );
  useSectionTitle(header);

  return (
    <div
      ref={listRef}
      className={cn(
        "flex w-full min-w-0 flex-col gap-6",
        /* beside the reader the list keeps its own scroll, so reading never
           scrolls the library away — sized by the shell's leaf box, the one
           name every sticky panel reads (globals.css "BOUNDED PAGE") */
        narrow &&
          "sticky top-[var(--sh-leaf-top,0px)] max-h-[var(--sh-leaf-height,100dvh)] overflow-y-auto pr-1 pb-[var(--sh-leaf-foot,0px)]",
      )}
      data-testid="files-list"
    >
      <AddFilesDialog
        open={addOpen}
        onOpenChange={setAddOpen}
        slugs={slugs}
        queue={queue}
        onOpen={openFile}
      />
      <UploadsLine queue={queue} onShow={() => setAddOpen(true)} />

      {/* the Dock's surface: inside the list's own scroller, so the bar is placed in its coordinates */}
      <section ref={surfaceRef} className="relative flex flex-col gap-3">
        {files.length > 0 && (
          <div className="flex flex-col gap-1">
            <p className="type-body text-fg-muted max-w-[var(--prose-max)]" data-testid="files-lead">
              {countLabel(files.length, "file", "files")} in {countLabel(groups.length, "folder", "folders")} from{" "}
              {countLabel(sources, "source", "sources")}.{" "}
              {needsYou === 0
                ? "All of them are searchable — nothing needs you."
                : `${countLabel(needsYou, "file needs", "files need")} you: failed, empty or not yet searchable.`}
            </p>
            <p className="type-small text-fg-muted" data-testid="files-coverage">
              {files.length >= 200 ? "Newest 200 shown (the list stops at 200)" : `All ${files.length} shown`}
              {kindCounts.map(([k, n]) => ` · ${n} ${n === 1 || /s$|text|audio|video/.test(k) ? k : `${k}s`}`).join("")} ·{" "}
              <button
                ref={coOlderRef}
                type="button"
                onClick={() => setShowOld((v) => !v)}
                className="text-accent hover:underline"
                aria-pressed={showOld}
              >
                {showOld ? "hide older versions" : "show older versions"}
              </button>
            </p>
          </div>
        )}
        <div ref={coFiltersRef} className="flex flex-wrap items-end gap-3">
          <div className="min-w-field-xs">
            <FieldLabel>Project</FieldLabel>
            <ProjectSelect
              id="files-filter-project"
              value={project}
              onChange={setProject}
              slugs={slugs}
              noneLabel="All projects"
            />
          </div>
          {/* a Select, not a 9-option segmented control: it has to fit the
              320 px list column beside the reader */}
          <div className="min-w-field-xs">
            <FieldLabel>Kind</FieldLabel>
            <Select value={kind} onValueChange={(v) => setKind(v as FileKind | "all")}>
              <SelectTrigger id="files-filter-kind" aria-label="Kind">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All kinds</SelectItem>
                {FILE_KINDS.map((k) => (
                  <SelectItem key={k} value={k}>
                    {k}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>

        <div ref={coSearchRef}>
          <FileSearch project={project} onOpen={(id, locator) => navigate(hitPath(id, locator))} />
        </div>

        {isLoading ? (
          <div className="flex justify-center py-16 text-fg-muted">
            <Loader2 className="size-5 animate-spin" />
          </div>
        ) : files.length === 0 ? (
          <EmptyState
            icon={<Upload className="size-6" />}
            title="No files yet"
            description={
              project || kind !== "all"
                ? "No file matches these filters."
                : "Upload a document, deck, recording or video. The original is kept; its text is split into pages, slides or time ranges that agents can search."
            }
            action={
              project || kind !== "all" ? undefined : (
                <Button onClick={() => setAddOpen(true)} className="gap-2">
                  <Plus className="size-4" /> Add files
                </Button>
              )
            }
          />
        ) : (
          <div ref={coGroupsRef} data-okuro-members={'button[data-okuro-member="ui:files.groups"]'}>
            {/* The "+ more" controls RowGroups draws are this group's members. */}
            <RowGroups
              testId="files-groups"
              memberKey="ui:files.groups"
              groups={groups.map(({ source, files: inGroup }) => {
                const all = groupByParent(inGroup);
                return {
                  key: source,
                  label: source,
                  meta: `${countLabel(inGroup.length, "file", "files")} · newest ${formatAge(inGroup[0]!.created_at)}`,
                  items: all,
                  preview: GROUP_PREVIEW,
                  forceOpen: all.some((g) => g.row.id === openId),
                  moreNoun: "in this folder",
                };
              })}
              renderItem={({ row, children }) => (
                <div key={row.id}>
                  <FileListRow
                    file={row}
                    childCount={isContainer(row.kind) ? children.length : undefined}
                    selected={row.id === openId}
                  />
                  {children.map((c) => (
                    <FileListRow key={c.id} file={c} nested selected={c.id === openId} />
                  ))}
                </div>
              )}
            />
          </div>
        )}
        {/* THE LIST'S DOCK — at the picked file only */}
                  <Dock id="files" label="File functions" containerRef={surfaceRef} groups={[]}
            selection={dockSelection} rootRef={dockRoot} />
      </section>
    </div>
  );
}

function FileListRow({
  file: f,
  nested = false,
  childCount,
  selected = false,
}: {
  file: FileRow;
  /** a file inside an archive or folder, drawn under its container */
  nested?: boolean;
  /** set on a container: how many of its files are in this list */
  childCount?: number;
  /** the file open in the reader beside the list */
  selected?: boolean;
}) {
  const note = versionNote(f);
  const replaced = f.is_current === false;
  /* CO-PRESENCE: okuro's blob can come to this file. The file open in the
     reader is reached THERE (FileDetail) — one element per key, and on a
     narrow pane the list is not on screen while a file is open. */
  const coKey = selected ? null : `file:${f.id}`;
  const coRef = useMemo(() => (coKey ? coTargetRef(coKey) : undefined), [coKey]);
  /* WHAT A ROW SAYS: kind, title, then version · size of the read · search
     readiness · claims · age. Reader, project, corpus page and byte size are
     the file's About tab — a 320 px column beside the reader cannot hold 9
     facts a row. A status shows only when it is not ok. */
  return (
    // an element of the list's Dock (Source ↗ · Open). THE ROW'S LINK IS THE ELEMENT (todo 2afb4931,
    // option B): the row is that one link, so the link is what a click opens AND picks, the one tab
    // stop, and what a screen reader hears — a link, never a focusable group around it. Enter follows
    // it and keeps it picked (useDockSelection). The wrapper carries the row's divider (the row is
    // always its only child, so its own `last:` drops it).
    <div className="border-b border-border-subtle last:border-b-0">
    <StackedRow
      ref={coRef}
      layout="two-line"
      to={detailPath(f.id)}
      linkProps={dockRow(`file:${f.id}`, { shape: "native" })}
      className={cn(nested && "pl-8", replaced && "opacity-60", selected && "bg-accent-subtle")}
      lead={
        <span className="flex items-center gap-2">
          <KindIcon kind={f.kind} />
          {f.status !== "ok" && <FileStatusBadge status={f.status} />}
        </span>
      }
      title={displayName(f)}
      titleText={`${f.title} — ${f.filename}`}
      titleClassName={cn("type-lead", selected ? "text-accent" : "text-fg")}
      meta={
        <>
          {note && <span className="type-small tabular-nums text-fg-muted">{note}</span>}
          <span className="type-small tabular-nums text-fg-muted">
            {childCount !== undefined
              ? countLabel(childCount, "file", "files")
              : countLabel(f.unit_count ?? 0, unitNoun(f.kind), `${unitNoun(f.kind)}s`)}
          </span>
          {bylineOf(f) && <span className="type-small text-fg-muted">{bylineOf(f)}</span>}
          <SearchReadyBadge file={f} />
          {(f.claim_count ?? 0) > 0 && (
            <span className="type-small tabular-nums text-fg-muted">{countLabel(f.claim_count!, "claim", "claims")}</span>
          )}
          <span className="type-small text-fg-muted" title={`${f.created_at} UTC`}>
            {formatAge(f.created_at)}
          </span>
          <CoMark entity={`file:${f.id}`} />
        </>
      }
    />
    </div>
  );
}

type UploadQueue = ReturnType<typeof useUploadQueue>;

/** What the dialog's form hands an upload or a folder ingest. */
interface UploadChoices {
  project: string;
  title: string;
  claims: boolean;
  captions: CaptionMode;
}

/**
 * Every upload and folder ingest this visit started, newest first, and the
 * calls that move them on. Owned by the list (see FilesList) so a closed
 * dialog keeps following its jobs: `UploadsLine` watches each job and settles
 * it here, the dialog only draws the rows.
 */
function useUploadQueue(onUploaded: () => void) {
  const [jobs, setJobs] = useState<UploadJob[]>([]);
  const busy = jobs.some((j) => j.phase === "uploading" || j.phase === "reading");

  const patch = useCallback(
    (key: string, p: Partial<UploadJob>) => setJobs((cur) => cur.map((j) => (j.key === key ? { ...j, ...p } : j))),
    [],
  );

  /** A file_ingest job settled: the row keeps the job's outcome line and gets
   *  the file it names (Open, version offer); the list is refreshed. */
  const jobSettled = useCallback(
    (key: string, settled: Job) => {
      const file = jobFile<IngestedFile>(settled);
      patch(key, { settled: true, ...(file ? { result: { file } } : {}) });
      onUploaded();
    },
    [onUploaded, patch],
  );

  const upload = useCallback(
    async (picked: File[], choices: UploadChoices) => {
      if (picked.length === 0) return;
      // A title names ONE file; with several it would rename them all alike.
      const useTitle = picked.length === 1 ? choices.title.trim() || undefined : undefined;
      const batch = picked.map((f, i) => ({
        file: f,
        job: {
          key: `${Date.now()}-${i}-${f.name}`,
          name: f.name,
          phase: "uploading" as const,
          percent: 0,
        },
      }));
      setJobs((cur) => [...batch.map((b) => b.job), ...cur]);
      for (const { file, job } of batch) {
        try {
          const res = await filesApi.upload(
            file,
            {
              project: choices.project || undefined,
              title: useTitle,
              claims: choices.claims,
              captionImages: captionParam(choices.captions),
            },
            (loaded, total) => {
              const percent = total > 0 ? Math.round((loaded / total) * 100) : 0;
              patch(job.key, { percent, phase: loaded >= total ? "reading" : "uploading" });
            },
          );
          const started = splitJob(res);
          if (started.job) {
            patch(job.key, { phase: "job", percent: 100, job: started.job });
          } else {
            patch(job.key, { phase: "done", percent: 100, result: started.body });
            onUploaded();
          }
        } catch (e) {
          patch(job.key, { phase: "error", error: e instanceof Error ? e.message : "upload failed" });
          toast.error(`${file.name}: ${e instanceof Error ? e.message : "upload failed"}`);
        }
      }
    },
    [onUploaded, patch],
  );

  const ingestFolder = useCallback(
    async (path: string, opts: { project: string; recursive: boolean; captions: CaptionMode }) => {
      const key = `${Date.now()}-folder-${path}`;
      setJobs((cur) => [{ key, name: path, phase: "reading", percent: 0 }, ...cur]);
      try {
        const res = await filesApi.ingestFolder(path, {
          project: opts.project || undefined,
          recursive: opts.recursive,
          captionImages: captionParam(opts.captions),
        });
        const started = splitJob(res);
        if (started.job) {
          patch(key, { phase: "job", percent: 100, job: started.job });
        } else {
          patch(key, { phase: "done", percent: 100, result: started.body });
          onUploaded();
        }
        return true;
      } catch (e) {
        if (isNotAvailable(e)) {
          patch(key, { phase: "unavailable" });
        } else {
          patch(key, { phase: "error", error: e instanceof Error ? e.message : "folder ingest failed" });
          toast.error(`${path}: ${e instanceof Error ? e.message : "folder ingest failed"}`);
        }
        return false;
      }
    },
    [onUploaded, patch],
  );

  /** "Looks like a new version" → Replace: link the upload to the older file. */
  const replace = useCallback(
    async (job: UploadJob) => {
      const r = job.result?.file;
      const cand = r?.version_candidate;
      if (!r || !cand) return;
      patch(job.key, { candidate: "replacing" });
      try {
        const { file } = await filesApi.linkVersion(r.id, cand.id);
        patch(job.key, { candidate: "replaced", result: { ...job.result!, file: { ...r, ...file } } });
        toast.success(`Saved as v${file.version ?? cand.version + 1} of ${cand.title}`);
        onUploaded();
      } catch (e) {
        patch(job.key, { candidate: undefined });
        toast.error(e instanceof Error ? e.message : "could not replace");
      }
    },
    [onUploaded, patch],
  );

  const keep = useCallback((job: UploadJob) => patch(job.key, { candidate: "kept" }), [patch]);

  return { jobs, busy, upload, ingestFolder, replace, keep, jobSettled };
}

/** Still moving: uploading, being read, or a durable job not settled yet. */
const running = (j: UploadJob) =>
  j.phase === "uploading" || j.phase === "reading" || (j.phase === "job" && !j.settled);

/**
 * ONE LINE above the list while this visit has uploads: how many still run,
 * and the way back into the dialog that shows them. It also WATCHES every
 * job, so a job settles (file named, list refreshed) whether or not the
 * dialog is open.
 */
function UploadsLine({ queue, onShow }: { queue: UploadQueue; onShow: () => void }) {
  const { jobs, jobSettled } = queue;
  if (jobs.length === 0) return null;
  const moving = jobs.filter(running).length;
  const failed = jobs.filter((j) => j.phase === "error").length;
  const parts = [countLabel(jobs.length, "upload", "uploads")];
  if (moving > 0) parts.push(`${moving} running`);
  if (failed > 0) parts.push(`${failed} failed`);
  return (
    <div
      className="flex items-center gap-3 rounded-lg border border-border px-4 py-2 text-sm"
      data-testid="uploads-line"
    >
      {moving > 0 ? (
        <Loader2 className="size-4 shrink-0 animate-spin text-fg-muted" />
      ) : (
        <Upload className="size-4 shrink-0 text-fg-muted" />
      )}
      <span className="min-w-0 flex-1 truncate tabular-nums text-fg-muted">{parts.join(" · ")}</span>
      <Button variant="ghost" size="sm" onClick={onShow}>
        Show
      </Button>
      {jobs.map((j) =>
        j.job ? <JobWatch key={j.key} jobKey={j.key} jobId={j.job.job_id} onSettled={jobSettled} /> : null,
      )}
    </div>
  );
}

/** Follows one job and settles it once — draws nothing. */
function JobWatch({
  jobKey,
  jobId,
  onSettled,
}: {
  jobKey: string;
  jobId: string;
  onSettled: (key: string, job: Job) => void;
}) {
  const { data: job } = useJob(jobId);
  const fired = useRef<string | null>(null);
  const settled = isSettled(job);
  useEffect(() => {
    if (job && settled && fired.current !== job.id) {
      fired.current = job.id;
      onSettled(jobKey, job);
    }
  }, [job, settled, jobKey, onSettled]);
  return null;
}

/**
 * ADD FILES — the upload form and the folder ingest, behind the plate's one
 * action. The caption choice, the folder's caption estimate and every job row
 * stay in here; the rows come from the list's queue, so reopening the dialog
 * shows the same uploads.
 */
function AddFilesDialog({
  open,
  onOpenChange,
  slugs,
  queue,
  onOpen,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  slugs: string[];
  queue: UploadQueue;
  onOpen: (id: string) => void;
}) {
  /* THE DIALOG HOSTS ITS OWN DOCK (Q4 A): an upload's row carries no buttons — a click picks it and
     the dialog's Dock comes under (or over) it with Open (and, for a likely new version, Replace ·
     Keep separate). Esc with a pick sends the bar away first, the next Esc closes the dialog, and the
     Undo toast never closes it (all three the Dock's and the dialog's own, components/ui). */
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>Add files</DialogTitle>
          <DialogDescription>
            Upload a document, deck, recording or video. The original is kept; its text is split into pages,
            slides or time ranges that agents can search.
          </DialogDescription>
        </DialogHeader>
        <UploadPanel slugs={slugs} queue={queue} onOpen={onOpen} />
      </DialogContent>
    </Dialog>
  );
}

type DockSel = ReturnType<typeof useDockSelection>;

/** What a picked upload (or one of its files) can do in the dialog's Dock. */
function uploadItems(
  key: string,
  jobs: UploadJob[],
  sel: DockSel,
  onOpen: (id: string) => void,
  onReplace: (job: UploadJob) => void,
  onKeep: (job: UploadJob) => void,
): DockItem[] {
  const m = "ui:files.upload-actions";
  if (key.startsWith("child:")) {
    const id = key.slice("child:".length);
    const c = jobs.flatMap((j) => j.result?.children ?? []).find((x) => x.id === id);
    return c ? [{ id: "el:open", icon: ArrowRight, primary: true, member: m, label: `Open ${c.title}`,
      onSelect: () => { sel.clear("Open"); onOpen(c.id); } }] : [];
  }
  const j = jobs.find((x) => `upload:${x.key}` === key);
  const r = j?.result?.file;
  if (!j || !r) return [];
  const cand = r.version_candidate && !r.existed && j.candidate !== "kept" && j.candidate !== "replaced"
    ? r.version_candidate : null;
  const replacing = j.candidate === "replacing";
  return [
    ...(cand ? [
      { id: "el:keep", icon: X, member: m, disabled: replacing, label: `Keep separate from ${cand.title}`,
        onSelect: () => { sel.clear("Keep separate"); onKeep(j); } },
      { id: "el:replace", icon: History, member: m, busy: replacing,
        label: `Replace — save as the new version of ${cand.title} (v${cand.version}); the old one is kept`,
        onSelect: () => onReplace(j) },
    ] : []),
    { id: "el:open", icon: ArrowRight, primary: true, member: m, disabled: replacing, label: `Open ${r.title}`,
      onSelect: () => { sel.clear("Open"); onOpen(r.id); } },
  ];
}

function UploadPanel({
  slugs,
  queue,
  onOpen,
}: {
  slugs: string[];
  queue: UploadQueue;
  onOpen: (id: string) => void;
}) {
  // the dialog's Dock: this panel is its surface
  const surfaceRef = useRef<HTMLElement | null>(null);
  const sel = useDockSelection(surfaceRef);
  const inputRef = useRef<HTMLInputElement>(null);
  const [project, setProject] = useState("");
  const [title, setTitle] = useState("");
  const [claims, setClaims] = useState(false);
  const [captions, setCaptions] = useState<CaptionMode>("local");
  const [dragging, setDragging] = useState(false);
  const { jobs, busy } = queue;

  const run = useCallback(
    async (picked: File[]) => {
      if (picked.length === 0) return;
      const useTitle = picked.length === 1 && !!title.trim();
      await queue.upload(picked, { project, title, claims, captions });
      if (useTitle) setTitle("");
    },
    [queue, project, title, claims, captions],
  );

  const [folder, setFolder] = useState("");
  const [recursive, setRecursive] = useState(true);
  /** The caption dry run for the folder as typed; any change makes it stale. */
  const [folderEstimate, setFolderEstimate] = useState<CaptionEstimate | null>(null);
  const [estimating, setEstimating] = useState(false);
  const staleEstimate = <T,>(set: (v: T) => void) => (v: T) => {
    set(v);
    setFolderEstimate(null);
  };
  const runFolder = useCallback(async () => {
    const path = folder.trim();
    if (!path) return;
    setFolderEstimate(null);
    if (await queue.ingestFolder(path, { project, recursive, captions })) setFolder("");
  }, [queue, folder, project, recursive, captions]);

  /* THE CAPTION ESTIMATE COMES FIRST. A folder with images shows what would be
     captioned, where and at what cost, and waits for "Ingest"; a folder with
     none has nothing to decide and runs straight away. */
  const ingestFolder = useCallback(async () => {
    const path = folder.trim();
    if (!path) return;
    setEstimating(true);
    try {
      const { estimate } = await filesApi.estimateFolderCaptions(path, {
        recursive,
        captionImages: captionParam(captions),
      });
      if (captions === "off" || estimate.images === 0) return void runFolder();
      setFolderEstimate(estimate);
    } catch (e) {
      if (isNotAvailable(e)) return void runFolder();
      toast.error(`${path}: ${e instanceof Error ? e.message : "caption estimate failed"}`);
    } finally {
      setEstimating(false);
    }
  }, [folder, recursive, captions, runFolder]);

  const onDrop = (e: DragEvent<HTMLElement>) => {
    e.preventDefault();
    setDragging(false);
    if (!busy) void run([...e.dataTransfer.files]);
  };

  const { ref: coUploadActions } = useCopresenceTarget("ui:files.upload-actions", "Upload functions");
  const items = sel.selected
    ? uploadItems(sel.selected.key, jobs, sel, onOpen, (job) => void queue.replace(job), queue.keep)
    : [];
  const dockSelection: DockSelection | null = sel.selected && items.length
    ? { key: sel.selected.key, element: sel.selected.element, items, onClear: (how) => sel.clear(how) }
    : null;
  // the line's co-presence target only while a line shows (at home the bar is empty and inert)
  const showing = !!dockSelection;
  const dockRoot = useCallback((el: HTMLElement | null) => (showing ? coUploadActions(el) : undefined), [coUploadActions, showing]);

  return (
    <section ref={surfaceRef} className="relative flex min-w-0 flex-col gap-3">
      <button
        type="button"
        disabled={busy}
        onClick={() => inputRef.current?.click()}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        className={
          "flex flex-col items-center justify-center gap-2 rounded-lg border border-dashed px-4 py-8 text-sm transition-fast " +
          (dragging ? "border-accent bg-surface-elevated" : "border-border hover:bg-surface-elevated") +
          (busy ? " cursor-wait opacity-60" : " cursor-pointer")
        }
      >
        {busy ? <Loader2 className="size-5 animate-spin text-fg-muted" /> : <Upload className="size-5 text-fg-muted" />}
        <span className="text-fg">{busy ? "Uploading…" : "Drop files here or choose files"}</span>
        <span className="text-xs text-fg-muted">
          PDF, Word, PowerPoint, OpenDocument, text, images, audio, video, zip · several at once · up to 2 GB each
        </span>
      </button>
      <input
        ref={inputRef}
        type="file"
        multiple
        className="hidden"
        onChange={(e) => {
          const picked = [...(e.target.files ?? [])];
          e.target.value = "";
          void run(picked);
        }}
      />

      <div className="flex flex-wrap items-end gap-4">
        <div className="min-w-field-xs">
          <FieldLabel>Project</FieldLabel>
          <ProjectSelect
            id="files-upload-project"
            value={project}
            onChange={setProject}
            slugs={slugs}
            noneLabel="No project"
          />
        </div>
        <div className="min-w-field-xs flex-1">
          <FieldLabel>Title (optional, one file only)</FieldLabel>
          <Input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="defaults to the file name"
          />
        </div>
        <label className="flex items-center gap-2 pb-2 text-sm">
          <Switch checked={claims} onCheckedChange={setClaims} />
          <span>
            Extract claims <span className="text-fg-muted">(slow on long recordings)</span>
          </span>
        </label>
        <div>
          <FieldLabel>Image captions</FieldLabel>
          <CaptionModeControl value={captions} onChange={staleEstimate(setCaptions)} />
        </div>
      </div>
      {captions === "cloud" && (
        <p className="text-xs text-fg-muted">
          Allow cloud: images may be sent off this machine when no local engine can caption them.
        </p>
      )}

      <form
        className="flex flex-wrap items-end gap-4"
        onSubmit={(e) => {
          e.preventDefault();
          void ingestFolder();
        }}
      >
        {/* the path gets its own row: beside the switch and the button it was
            squeezed to one character in the dialog */}
        <div className="min-w-0 basis-full">
          <FieldLabel>Ingest a folder on this machine</FieldLabel>
          <PathPicker
            mode="directory"
            value={folder}
            onChange={staleEstimate(setFolder)}
            placeholder="/home/you/documents"
            aria-label="Folder path on this machine"
          />
        </div>
        <label className="flex items-center gap-2 pb-2 text-sm">
          <Switch checked={recursive} onCheckedChange={staleEstimate(setRecursive)} />
          <span>Include subfolders</span>
        </label>
        <Button
          type="submit"
          variant="outline"
          disabled={!folder.trim() || busy || estimating || !!folderEstimate}
          className="gap-2"
        >
          {estimating ? <Loader2 className="animate-spin" /> : <Folder />} Ingest folder
        </Button>
      </form>
      {folderEstimate && (
        <div className="flex flex-col gap-2 rounded-lg border border-border px-4 py-3" data-testid="folder-estimate">
          <span className="text-xs font-medium case-label tracking-wider text-fg-muted">Before you ingest</span>
          <CaptionLine estimate={folderEstimate} />
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" size="sm" onClick={() => setFolderEstimate(null)}>
              Cancel
            </Button>
            <Button type="button" size="sm" disabled={busy} className="gap-2" onClick={() => void runFolder()}>
              <Folder /> Ingest
            </Button>
          </div>
        </div>
      )}

      {jobs.length > 0 && (
        <div className="rounded-lg border border-border">
          {jobs.map((j) => (
            <UploadJobRow key={j.key} job={j} />
          ))}
        </div>
      )}
      {/* THE DIALOG'S DOCK — at the picked upload only */}
              <Dock id="files-upload" label="Upload functions" containerRef={surfaceRef} groups={[]}
          selection={dockSelection} rootRef={dockRoot} />
    </section>
  );
}

/** One upload in the dialog: an element of the dialog's Dock once it names a file (Open, and the
 *  version answers) — the row itself carries no buttons. */
function UploadJobRow({ job: j }: { job: UploadJob }) {
  const res = j.result;
  const r = res?.file;
  const children = res?.children ?? [];
  const estimate = res ? formatEstimate(res) : null;
  // the upload (not the files inside it) is one element; its files are elements of their own, never
  // nested in it — the Dock dims every element but the picked one, and a nested pick would dim with it
  return (
    <div className="flex flex-col gap-2 border-b border-border-subtle px-4 py-3 text-sm last:border-b-0">
      <div {...(r ? dockRow(`upload:${j.key}`, { shape: "tile" }) : {})} className="flex flex-col gap-2 rounded-md">
        <div className="flex items-center gap-3">
          {r ? <KindIcon kind={r.kind} /> : <FileIcon className="size-4 shrink-0 text-fg-muted" />}
          <span className="min-w-0 flex-1 truncate" title={j.name}>
            {r?.title ?? j.name}
          </span>
          {j.phase === "uploading" && <span className="text-xs tabular-nums text-fg-muted">{j.percent}%</span>}
          {j.phase === "reading" && (
            <span className="inline-flex items-center gap-1 text-xs text-fg-muted">
              <Loader2 className="size-3 animate-spin" /> reading
            </span>
          )}
          {r && <FileStatusBadge status={r.status} />}
          {j.phase === "error" && <StatusBadge tone="error" label="not stored" showDot />}
          {j.phase === "unavailable" && <StatusBadge tone="neutral" label="not available yet" showDot />}
        </div>
        {j.phase === "uploading" && <Progress value={j.percent} />}
        {/* settled by the list's UploadsLine, which outlives this dialog */}
        {j.job && <JobProgress jobId={j.job.job_id} label={j.job.label} />}
        {/* a job's result names the file only; its counts are the job's summary line */}
        {r && !j.job && (
          <div className="flex flex-wrap gap-3 text-xs text-fg-muted">
            {r.existed && <span>already ingested — this is the existing file</span>}
            {isContainer(r.kind) ? (
              <ContainerSummary children={children} />
            ) : (
              <span className="tabular-nums">
                {/* a deduplicated answer is the stored row: unit_count, no fresh vectors */}
                {countLabel(r.units ?? r.unit_count ?? 0, "unit", "units")}
                {r.vectors !== undefined && ` · ${countLabel(r.vectors, "vector", "vectors")}`}
              </span>
            )}
            {(r.claims_added ?? 0) > 0 && <span className="tabular-nums">{r.claims_added} claims</span>}
            {r.project && <span className="font-mono">{r.project}</span>}
            {estimate && <span className="tabular-nums">estimated cloud cost {estimate}</span>}
          </div>
        )}
        {r && <ReadOutcome file={r} />}
        {r?.captions && <CaptionLine result={r.captions} />}
        {r?.version_candidate && !r.existed && <CandidateOffer job={j} />}
        {j.phase === "error" && j.error && <p className="text-xs text-error">{j.error}</p>}
        {j.phase === "unavailable" && (
          <p className="text-xs text-fg-muted">Folder ingest is not available yet on this okuro.</p>
        )}
      </div>
      {children.length > 0 && (
        <ul {...DOCK_LIST(`Files read from ${r?.title ?? j.name}`)} className="ml-6 flex flex-col border-l border-border-subtle">
          {children.map((c) => (
            // a file inside the upload: its own element of the dialog's Dock (Open)
            <li key={c.id} {...dockRow(`child:${c.id}`, { shape: "option" })} className="flex flex-col gap-1 py-1.5 pl-3">
              <span className="flex items-center gap-2">
                <KindIcon kind={c.kind} />
                <span className="min-w-0 flex-1 truncate" title={c.filename}>
                  {c.title}
                </span>
                <span className="text-xs tabular-nums text-fg-muted">
                  {countLabel(c.units ?? c.unit_count ?? 0, "unit", "units")}
                </span>
                <FileStatusBadge status={c.status} />
              </span>
              <ReadOutcome file={c} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** "Looks like a new version of <title> — replace it?" under an upload. Its answers (Replace ·
 *  Keep separate) are the row's line in the dialog's Dock (Q1 A: a triage answer is the Dock's). */
function CandidateOffer({ job }: { job: UploadJob }) {
  const cand = job.result!.file.version_candidate!;
  if (job.candidate === "kept") return null;
  if (job.candidate === "replaced") {
    return (
      <p className="text-xs text-fg-muted">
        Saved as a new version of {cand.title}. The old version is kept.
      </p>
    );
  }
  return (
    <div className="flex flex-wrap items-center gap-2 rounded-md border border-border px-3 py-2 text-sm">
      {job.candidate === "replacing" ? (
        <Loader2 className="size-4 shrink-0 animate-spin text-fg-muted" />
      ) : (
        <History className="size-4 shrink-0 text-fg-muted" />
      )}
      <span className="min-w-0 flex-1">
        Looks like a new version of <span className="font-medium">{cand.title}</span> (v{cand.version}) —
        replace it? Pick the row for Replace or Keep separate.
      </span>
    </div>
  );
}

/** "12 files · 10 ok · 1 empty · 1 failed" — the shape of a container's read. */
function ContainerSummary({ children }: { children: IngestedFile[] }) {
  const by = (st: FileStatus) => children.filter((c) => c.status === st).length;
  const parts = [countLabel(children.length, "file", "files")];
  for (const st of ["ok", "empty", "failed"] as const) {
    const n = by(st);
    if (n > 0) parts.push(`${n} ${st}`);
  }
  return <span className="tabular-nums">{parts.join(" · ")}</span>;
}

/** The inline line under a file that did not read cleanly. */
function ReadOutcome({ file }: { file: FileRow }) {
  if (file.status === "failed" && file.error) {
    return (
      <p className="text-xs text-error">
        Reading failed — {file.error}
        <span className="text-fg-muted"> · The original is kept.</span>
      </p>
    );
  }
  if (file.status === "empty") {
    return <p className="text-xs text-fg-muted">No text was found in this file. The original is kept.</p>;
  }
  return null;
}

function FileSearch({
  project,
  onOpen,
}: {
  project: string;
  /** open the hit's file AT the hit: its locator rides along to the reader */
  onOpen: (id: string, locator: string | null) => void;
}) {
  const [q, setQ] = useState("");
  const [submitted, setSubmitted] = useState("");
  usePublishViewContext(knowCorporaScope("files"), submitted ? { query: { search: submitted } } : null);
  const { data, isFetching } = useQuery({
    queryKey: ["files", "search", submitted, project],
    queryFn: () => filesApi.search(submitted, { project: project || undefined, limit: 10 }),
    enabled: submitted.length > 0,
  });
  const hits = data?.hits ?? [];

  return (
    <div className="flex flex-col gap-2">
      <form
        className="flex items-center gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          setSubmitted(q.trim());
        }}
      >
        <Input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search inside files — press Enter"
          aria-label="Search inside files"
        />
        <Button type="submit" variant="outline" size="sm" disabled={!q.trim()} title="Search">
          <Search className="size-4" />
        </Button>
        {submitted && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            title="Clear search"
            onClick={() => {
              setQ("");
              setSubmitted("");
            }}
          >
            <X className="size-4" />
          </Button>
        )}
      </form>
      {submitted &&
        (isFetching ? (
          <div className="flex justify-center py-6 text-fg-muted">
            <Loader2 className="size-5 animate-spin" />
          </div>
        ) : hits.length === 0 ? (
          <p className="py-4 text-sm text-fg-muted">No matches.</p>
        ) : (
          <ul className="flex flex-col rounded-lg border border-border">
            {hits.map((h) => (
              <li key={h.id} className="border-b border-border-subtle last:border-b-0">
                <button
                  type="button"
                  onClick={() => onOpen(h.file_id, h.locator)}
                  className="flex w-full flex-col gap-1 px-4 py-3 text-left hover:bg-surface-elevated"
                >
                  <span className="flex items-center gap-2 text-sm">
                    <KindIcon kind={h.kind} />
                    <span className="min-w-0 flex-1 truncate">{h.title}</span>
                    {h.locator && <span className="font-mono text-xs text-fg-muted">{h.locator}</span>}
                    {h.similarity !== null && (
                      <span className="text-xs tabular-nums text-fg-subtle">{h.similarity.toFixed(2)}</span>
                    )}
                  </span>
                  <span className="line-clamp-3 text-xs text-fg-muted">{h.text}</span>
                </button>
              </li>
            ))}
          </ul>
        ))}
    </div>
  );
}

// ── Detail: what was read from one file ──────────────────────────────

/**
 * WRITE THE DETAIL'S QUERY PARAMS ON TOP OF THE LAST ADDRESS WRITTEN, not on
 * the last one rendered. Measured 2026-10-13 at 1440: the shell takes 450–750
 * ms to re-render after a navigation, and `setSearchParams(prev => …)` builds
 * `prev` from the RENDERED address — so turning a page and then picking a tab
 * inside that window wrote `tab=about` over the old `unit=` and the page
 * jumped back. Every control here (pager, tab, diff, the search-hit hand-over)
 * goes through this one writer, so rapid writes compose.
 */
function useParamWriter() {
  const location = useLocation();
  const navigate = useNavigate();
  const written = useRef(location.search);
  // a newer committed address — ours or anyone's — is the base from now on
  useEffect(() => {
    written.current = location.search;
  }, [location.search]);
  return useCallback(
    (mutate: (q: URLSearchParams) => void, opts: { replace?: boolean } = { replace: true }) => {
      const q = new URLSearchParams(written.current);
      mutate(q);
      const search = q.toString() ? `?${q.toString()}` : "";
      written.current = search;
      navigate(
        { pathname: location.pathname, search },
        opts.replace ? { replace: true, state: location.state } : undefined,
      );
    },
    [navigate, location.pathname, location.state],
  );
}

function FileDetail({ id }: { id: string }) {
  // CO-PRESENCE: the open file is `file:<id>` here, and its Original a point.
  const { ref: coFileRef } = useCopresenceTarget(`file:${id}`);
  const { ref: coOriginalRef } = useCopresenceTarget("ui:files.original", "Download the original");
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [params] = useSearchParams();
  const writeParams = useParamWriter();
  const diffAgainst = params.get("diff");
  const versionInput = useRef<HTMLInputElement>(null);
  const [uploadingVersion, setUploadingVersion] = useState(false);
  const [evidence, setEvidence] = useState<string | null>(null);
  const [downloading, setDownloading] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [extracting, setExtracting] = useState(false);
  /** a claims or new-version job this file started (202) — shown above the facts */
  const [detailJob, setDetailJob] = useState<{ fileId: string; what: "claims" | "version"; job: JobHandle } | null>(
    null,
  );
  const { data, isLoading, error } = useQuery({
    queryKey: ["files", "detail", id],
    queryFn: () => filesApi.get(id),
  });
  const file = data?.file;
  const units = useMemo(() => data?.units ?? [], [data]);
  const container = !!file && isContainer(file.kind);

  /* THE READER'S PLACE IS THE URL: ?unit=N (1-based, reading order). A search
     hit hands over ?loc=<locator> instead, resolved here once the units are
     in and replaced by ?unit=, so Back skips the hand-over. */
  const position = unitFromParam(params.get(UNIT_PARAM), units.length);
  const setPosition = useCallback(
    (p: number) =>
      writeParams((q) => {
        if (p > 0) q.set(UNIT_PARAM, unitParam(p));
        else q.delete(UNIT_PARAM);
      }),
    [writeParams],
  );
  /** prev / next and the arrow keys: relative to the last address WRITTEN, so
   *  three quick presses move three pages even before the shell re-renders */
  const stepPosition = useCallback(
    (delta: number) =>
      writeParams((q) => {
        const p = Math.max(0, Math.min(units.length - 1, unitFromParam(q.get(UNIT_PARAM), units.length) + delta));
        if (p > 0) q.set(UNIT_PARAM, unitParam(p));
        else q.delete(UNIT_PARAM);
      }),
    [writeParams, units.length],
  );
  const handedLocator = params.get(LOCATOR_PARAM);
  useEffect(() => {
    if (!handedLocator || !data) return;
    const at = resolveLocator(units, handedLocator);
    writeParams((q) => {
      q.delete(LOCATOR_PARAM);
      if (at > 0) q.set(UNIT_PARAM, unitParam(at));
      else q.delete(UNIT_PARAM);
    });
  }, [handedLocator, data, units, writeParams]);

  /* THE TAB IS THE URL TOO: ?tab=claims|versions|about (Read is the bare
     address). A ?diff= address opens on Versions, where the diff lives. */
  const tabs = container ? CONTAINER_TABS : FILE_TABS;
  const rawTab = params.get(TAB_PARAM) as DetailTab | null;
  const tab: DetailTab =
    rawTab && tabs.includes(rawTab) ? rawTab : !container && diffAgainst ? "versions" : tabs[0]!;
  const setTab = useCallback(
    (next: string) =>
      writeParams((q) => {
        if (next === tabs[0]) q.delete(TAB_PARAM);
        else q.set(TAB_PARAM, next);
      }),
    [writeParams, tabs],
  );

  const refresh = useCallback(() => qc.invalidateQueries({ queryKey: ["files"] }), [qc]);

  const hasVersions = !!file && !container && (file.version_count ?? 1) > 1;
  const { data: versionData } = useQuery({
    queryKey: ["files", "versions", file?.lineage_id ?? id],
    queryFn: () => filesApi.versions(id),
    enabled: hasVersions,
  });
  const versions = versionData?.versions ?? [];
  const current = versions.find((v) => v.is_current);
  // Chat side panel (D5): the open file, its version, where the reader is
  // (1-based unit of N, the tab), and a diff target. Ids and titles only.
  const note = file ? versionNote(file) : null;
  usePublishViewContext(
    knowCorporaScope("files"),
    file
      ? {
          mode: "librarian",
          project: file.project ?? undefined,
          focus: { kind: "file", id: file.id, title: note ? `${file.title} (${note})` : file.title },
          entities: diffAgainst ? [{ kind: "file", id: diffAgainst, rel: "diff against" }] : [],
          query: { filters: { tab, ...(units.length ? { unit: position + 1, units: units.length } : {}) } },
        }
      : null,
  );

  const setDiff = useCallback(
    (against: string | null) =>
      writeParams(
        (q) => {
          if (against) q.set("diff", against);
          else q.delete("diff");
        },
        { replace: false },
      ),
    [writeParams],
  );

  const uploadVersion = useCallback(
    async (picked: File) => {
      if (!file) return;
      setUploadingVersion(true);
      let asJob = false;
      try {
        const started = splitJob(await filesApi.uploadVersion(file.id, picked));
        if (started.job) {
          asJob = true;
          setDetailJob({ fileId: file.id, what: "version", job: started.job });
          return;
        }
        const res = started.body;
        await refresh();
        if (res.file.existed) {
          toast.info("Same file as this version — nothing changed");
        } else if (res.file.kept_current) {
          // Unreadable: stored as its own row (original kept), this version stays current.
          toast.error(
            `${res.file.version_error ?? "this version could not be read — the current version is kept"}` +
              (res.file.error ? ` (${res.file.error})` : ""),
          );
        } else {
          toast.success(`Saved as v${res.file.version ?? (file.version ?? 1) + 1}`);
          navigate(diffPath(res.file.id, file.id));
        }
      } catch (e) {
        toast.error(e instanceof Error ? e.message : "upload failed");
      } finally {
        if (!asJob) setUploadingVersion(false);
      }
    },
    [file, refresh, navigate],
  );

  const extractClaims = useCallback(async () => {
    if (!file) return;
    setExtracting(true);
    let asJob = false;
    try {
      const started = splitJob(await filesApi.extractClaims(file.id));
      if (started.job) {
        asJob = true;
        setDetailJob({ fileId: file.id, what: "claims", job: started.job });
        return;
      }
      toast.success(claimsToast(started.body.claims_added));
      await refresh();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "claim extraction failed");
    } finally {
      if (!asJob) setExtracting(false);
    }
  }, [file, refresh]);

  /** The claims / new-version job settled: the same answer the synchronous
   *  path gives — a toast for claims, the diff of the new version. */
  const detailJobSettled = useCallback(
    (_what: string, done: Job) => {
      const what = detailJob?.what;
      const from = detailJob?.fileId;
      void refresh();
      if (what === "claims") {
        setExtracting(false);
        if (done.outcome === "ok") toast.success(claimsToast(Number(done.result?.claims_added ?? 0)));
        return;
      }
      setUploadingVersion(false);
      const next = jobFile(done);
      if (succeeded(done) && next && from && next.id !== from) {
        navigate(diffPath(next.id, from));
      }
    },
    [detailJob, refresh, navigate],
  );

  /* A container's files: from the detail response when it carries them,
     otherwise its rows in the list (parent_id). Capped like the list view. */
  const { data: listed } = useQuery({
    queryKey: ["files", "list", "children", id],
    queryFn: () => filesApi.list({ limit: 500 }),
    enabled: container && !data?.children,
  });
  const children = data?.children ?? (listed?.files ?? []).filter((f) => f.parent_id === id);
  const { data: parent } = useQuery({
    queryKey: ["files", "detail", file?.parent_id],
    queryFn: () => filesApi.get(file!.parent_id!),
    enabled: !!file?.parent_id,
  });

  const download = useCallback(async () => {
    if (!file) return;
    setDownloading(true);
    try {
      // Bearer-gated: a plain <a href download> would 401 (memory 9c1a82f9).
      const url = URL.createObjectURL(await filesApi.original(file.id));
      const a = document.createElement("a");
      a.href = url;
      a.download = file.filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "download failed");
    } finally {
      setDownloading(false);
    }
  }, [file]);

  const slot = useMemo(
    () => ({
      title: file?.title ?? "File",
      status: file ? <FileStatusBadge status={file.status} /> : undefined,
      meta: file ? (
        <>
          <span className="font-mono">{file.filename}</span> <CoMark entity={`file:${file.id}`} />
        </>
      ) : undefined,
      /* ONE PRIMARY ACTION (Original) and a More menu. Extract claims and
         Upload new version live in their own tabs, where their results show. */
      actions: file ? (
        <>
          {/* a folder is a pointer to files on disk, not a stored original */}
          {file.kind !== "folder" && (
            <Button ref={coOriginalRef} variant="outline" className="gap-2" disabled={downloading} onClick={() => void download()}>
              {downloading ? <Loader2 className="animate-spin" /> : <Download />} Original
            </Button>
          )}
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="outline" size="icon" aria-label="More actions" title="More actions">
                <MoreHorizontal />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem
                onSelect={() => {
                  setRenaming(true);
                  setTab("about");
                }}
              >
                <Pencil /> Rename
              </DropdownMenuItem>
              {file.artifact_id && (
                <DropdownMenuItem onSelect={() => setEvidence(`art:${file.artifact_id}`)}>
                  <FileText /> Evidence
                </DropdownMenuItem>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        </>
      ) : undefined,
      onBack: () => navigate(LIST_PATH),
    }),
    [file, downloading, download, navigate, setTab, coOriginalRef],
  );
  useDetailTitle(slot);

  if (isLoading) {
    return (
      <div className="flex justify-center py-16 text-fg-muted">
        <Loader2 className="size-5 animate-spin" />
      </div>
    );
  }
  if (error || !file) {
    return (
      <EmptyState
        icon={<FileIcon className="size-6" />}
        title="File not found"
        description={error instanceof Error ? error.message : undefined}
        action={<Button onClick={() => navigate(LIST_PATH)}>Back to files</Button>}
      />
    );
  }

  const facts: [string, string][] = [
    ["Kind", file.kind],
    ["Size", formatBytes(file.byte_size)],
    ["Type", file.mime ?? "—"],
    ["Read by", file.extractor ? `${file.extractor} ${file.extractor_version ?? ""}`.trim() : "—"],
    ["Project", file.project ?? "—"],
    ["Uploaded", `${formatAge(file.created_at)} · ${file.created_at} UTC`],
    ["Content", metaFacts(file.extract_meta).join(" · ") || "—"],
    container
      ? ["Files", String(children.length)]
      : ["Units", String(file.unit_count ?? units.length)],
  ];
  const source = sourceFact(file.file_source);
  if (source) facts.splice(1, 0, ["Source", source]);
  if (!container) {
    const st = searchState(file);
    const vc = file.vector_count ?? 0;
    const uc = file.unit_count ?? units.length;
    facts.push([
      "Search",
      st === "ready"
        ? `ready · ${countLabel(vc, "unit", "units")} embedded`
        : st === "embedding"
          ? `not yet · ${vc} of ${uc} units embedded — the daemon fills this in within minutes`
          : "—",
    ]);
    facts.push([
      "Claims",
      (file.claim_count ?? 0) > 0
        ? `${countLabel(file.claim_count!, "claim", "claims")} in the knowledge graph`
        : "none yet — Extract claims runs the LLM over this file's text",
    ]);
  }

  const version = versionNote(file);
  if (version) facts.push(["Version", version]);

  const job = detailJob && detailJob.fileId === file.id ? detailJob : null;
  const jobLine = (what: "claims" | "version") =>
    job?.what === what ? (
      <JobProgress
        jobId={job.job.job_id}
        label={job.job.label}
        className="rounded-lg border border-border px-4 py-3"
      />
    ) : null;

  return (
    <div ref={coFileRef} className="flex w-full min-w-0 flex-col gap-4">
      <input
        ref={versionInput}
        type="file"
        className="hidden"
        onChange={(e) => {
          const picked = e.target.files?.[0];
          e.target.value = "";
          if (picked) void uploadVersion(picked);
        }}
      />
      {/* followed here, not in its tab: a tab that is not shown is unmounted */}
      {job && <JobWatch jobKey={job.what} jobId={job.job.job_id} onSettled={detailJobSettled} />}

      {/* FILE-LEVEL NOTICES stay above the tabs: they change how every tab reads. */}
      {file.is_current === false && (
        <div className="flex flex-wrap items-center gap-3 rounded-lg border border-border px-4 py-3 text-sm">
          <span className="min-w-0 flex-1 text-fg-muted">
            This is v{file.version}. It was replaced by v{(file.version ?? 1) + 1}. It is kept, but search
            and the file list show the current version.
          </span>
          {current && (
            <>
              <Button size="sm" variant="outline" onClick={() => navigate(diffPath(current.id, file.id))}>
                Compare with current
              </Button>
              <Button size="sm" variant="ghost" onClick={() => navigate(detailPath(current.id))}>
                Open v{current.version}
              </Button>
            </>
          )}
        </div>
      )}
      {file.status === "failed" && (
        <p className="rounded-lg border border-border px-4 py-3 text-sm text-error">
          Reading failed — {file.error ?? "unknown error"}
          <span className="text-fg-muted"> · The original is kept and can be downloaded.</span>
        </p>
      )}
      {file.status === "empty" && (
        <p className="rounded-lg border border-border px-4 py-3 text-sm text-fg-muted">
          No text was found in this file. The original is kept and can be downloaded.
        </p>
      )}

      <Tabs value={tab} onValueChange={setTab}>
        <TabsList aria-label="File">
          {tabs.map((t) => (
            <TabsTrigger key={t} value={t}>
              {TAB_LABEL[t]}
              {t === "claims" && (file.claim_count ?? 0) > 0 && (
                <span className="ml-1.5 tabular-nums text-fg-subtle">{file.claim_count}</span>
              )}
              {t === "versions" && (file.version_count ?? 1) > 1 && (
                <span className="ml-1.5 tabular-nums text-fg-subtle">{file.version_count}</span>
              )}
            </TabsTrigger>
          ))}
        </TabsList>

        {/* READ — the reader, one unit at a time */}
        {!container && (
          <TabsContent value="read" className="flex flex-col gap-3">
            <h2 className="text-xs font-medium case-label tracking-wider text-fg-muted">
              {/* an image is ONE unit: its caption */}
              {file.kind === "image"
                ? "Caption"
                : `What was read · ${units.length} ${units.length === 1 ? unitNoun(file.kind) : `${unitNoun(file.kind)}s`}`}
            </h2>
            {units.length === 0 ? (
              <p className="text-sm text-fg-muted">
                {file.kind === "image"
                  ? "No caption yet — no vision engine captioned this image. The original is kept."
                  : "Nothing was read from this file."}
              </p>
            ) : (
              <FileReader
                units={units}
                kind={file.kind}
                position={position}
                onPosition={setPosition}
                onStep={stepPosition}
              />
            )}
          </TabsContent>
        )}

        {/* CONTENTS — a container's files */}
        {container && (
          <TabsContent value="contents" className="flex flex-col gap-3">
            <h2 className="text-xs font-medium case-label tracking-wider text-fg-muted">
              Contents · {countLabel(children.length, "file", "files")}
            </h2>
            {children.length === 0 ? (
              <p className="text-sm text-fg-muted">No files were read from this {file.kind}.</p>
            ) : (
              <div className="rounded-lg border border-border">
                {children.map((c) => (
                  <FileListRow key={c.id} file={c} />
                ))}
              </div>
            )}
          </TabsContent>
        )}

        {/* CLAIMS — what the knowledge graph holds from this file, and the way to add more */}
        {!container && (
          <TabsContent value="claims" className="flex flex-col gap-4">
            <FileClaims
              file={file}
              extracting={extracting}
              onExtract={() => void extractClaims()}
              onEvidence={setEvidence}
              job={jobLine("claims")}
            />
          </TabsContent>
        )}

        {/* VERSIONS — the lineage, what changed, a new version */}
        {!container && (
          <TabsContent value="versions" className="flex flex-col gap-4">
            {jobLine("version")}
            {hasVersions && versions.length > 1 ? (
              <VersionStrip versions={versions} openId={file.id} onOpen={(v) => navigate(detailPath(v))} />
            ) : (
              <p className="text-sm text-fg-muted">
                One version so far. A new version keeps this one and shows what changed.
              </p>
            )}
            <div className="flex flex-wrap gap-2">
              {file.is_current !== false && (
                <Button
                  variant="outline"
                  size="sm"
                  className="gap-2"
                  disabled={uploadingVersion}
                  onClick={() => versionInput.current?.click()}
                  title="Replace this file with a new version. The old version is kept."
                >
                  {uploadingVersion ? <Loader2 className="animate-spin" /> : <Upload />} Upload new version
                </Button>
              )}
              {!diffAgainst && file.supersedes_id && (
                <Button variant="outline" size="sm" className="gap-2" onClick={() => setDiff(file.supersedes_id!)}>
                  <History /> What changed since v{(file.version ?? 2) - 1}
                </Button>
              )}
            </div>
            {diffAgainst && <DiffView id={file.id} against={diffAgainst} onClose={() => setDiff(null)} />}
          </TabsContent>
        )}

        {/* ABOUT — the facts, where the file came from, shelves, its name */}
        <TabsContent value="about" className="@container flex flex-col gap-4">
          {renaming ? (
            <RenameForm
              current={file.title}
              onDone={() => setRenaming(false)}
              onSave={async (title) => {
                await filesApi.rename(file.id, title);
                await refresh();
                setRenaming(false);
              }}
            />
          ) : (
            <div>
              <Button variant="outline" size="sm" className="gap-2" onClick={() => setRenaming(true)}>
                <Pencil /> Rename
              </Button>
            </div>
          )}
          {file.parent_id && (
            <p className="text-sm text-fg-muted">
              Part of{" "}
              <Link to={detailPath(file.parent_id)} className="text-accent hover:underline">
                {parent?.file.title ?? "its archive or folder"}
              </Link>
            </p>
          )}
          {file.corpus && (
            <p className="text-sm">
              <CorpusOrigin corpus={file.corpus} />
            </p>
          )}
          {/* ONE COLUMN UNTIL THE PANE ITSELF IS WIDE — keyed to this box, not the
              viewport: beside the rail a viewport breakpoint gave 2 columns in
              538 px and broke "application/pdf" mid-word. */}
          <dl className="grid grid-cols-1 gap-x-6 gap-y-2 text-sm @3xl:grid-cols-2">
            {facts.map(([k, v]) => (
              <div key={k} className="flex gap-3">
                <dt className="w-24 shrink-0 text-fg-muted">{k}</dt>
                <dd className="min-w-0 break-words text-fg">{v}</dd>
              </div>
            ))}
          </dl>
          {!container && <FileShelves fileId={file.id} fileTitle={file.title} />}
        </TabsContent>
      </Tabs>

      <DetailDrawer nodeId={evidence} onClose={() => setEvidence(null)} onSelect={setEvidence} />
    </div>
  );
}

const TAB_PARAM = "tab";
type DetailTab = "read" | "contents" | "claims" | "versions" | "about";
const FILE_TABS: DetailTab[] = ["read", "claims", "versions", "about"];
const CONTAINER_TABS: DetailTab[] = ["contents", "about"];
const TAB_LABEL: Record<DetailTab, string> = {
  read: "Read",
  contents: "Contents",
  claims: "Claims",
  versions: "Versions",
  about: "About",
};

/**
 * The claims tab: how many, the extractor, and the claims themselves — the KG
 * triples citing this file's evidence artifact, read from the knowledge
 * graph's node detail (the files API has no claims list). A claim opens its
 * entity in the evidence drawer.
 */
function FileClaims({
  file,
  extracting,
  onExtract,
  onEvidence,
  job,
}: {
  file: FileRow;
  extracting: boolean;
  onExtract: () => void;
  onEvidence: (nodeId: string) => void;
  job: ReactNode;
}) {
  const n = file.claim_count ?? 0;
  // nothing to list when the file has no claims: skip the knowledge-graph read
  const nodeId = file.artifact_id && n > 0 ? `art:${file.artifact_id}` : null;
  const { data, isLoading } = useNodeDetail(nodeId);
  const triples = data?.relations?.kg_triples_out ?? [];
  return (
    <>
      <div className="flex flex-wrap items-center gap-3">
        <span className="min-w-0 flex-1 text-sm text-fg-muted">
          {n > 0
            ? `${countLabel(n, "claim", "claims")} in the knowledge graph`
            : "No claims yet — Extract claims runs the LLM over this file's text."}
        </span>
        {file.artifact_id && (
          <Button
            variant="outline"
            size="sm"
            className="gap-2"
            disabled={extracting}
            onClick={onExtract}
            title="Run the claim extractor over this file's text into the knowledge graph"
          >
            {extracting ? <Loader2 className="animate-spin" /> : <Sparkles />} Extract claims
          </Button>
        )}
      </div>
      {job}
      {nodeId && isLoading ? (
        <div className="flex justify-center py-6 text-fg-muted">
          <Loader2 className="size-5 animate-spin" />
        </div>
      ) : triples.length > 0 ? (
        <ul className="flex flex-col rounded-lg border border-border" aria-label="Claims">
          {triples.map((t, i) => (
            <li key={`${t.node.id}-${i}`} className="border-b border-border-subtle last:border-b-0">
              <button
                type="button"
                onClick={() => onEvidence(t.node.id)}
                className="w-full px-4 py-2 text-left text-sm hover:bg-surface-elevated"
              >
                <span className="text-fg">{t.edge_label}</span>{" "}
                <span className="text-accent">{t.node.label}</span>
              </button>
            </li>
          ))}
        </ul>
      ) : null}
      {n > triples.length && triples.length > 0 && (
        <p className="text-xs text-fg-muted">
          {countLabel(n - triples.length, "more claim", "more claims")} are carried over from an earlier version
          or past the first 200.
        </p>
      )}
    </>
  );
}

// ── Versions: the strip and the diff map ─────────────────────────────

/** v1 → v2 → v3; the current version is highlighted, the open one outlined. */
function VersionStrip({
  versions,
  openId,
  onOpen,
}: {
  versions: FileRow[];
  openId: string;
  onOpen: (id: string) => void;
}) {
  return (
    <nav aria-label="Versions" className="flex flex-wrap items-center gap-1 text-sm">
      <span className="mr-2 text-xs font-medium case-label tracking-wider text-fg-muted">Versions</span>
      {versions.map((v, i) => (
        <span key={v.id} className="flex items-center gap-1">
          {i > 0 && <ArrowRight className="size-3 text-fg-subtle" aria-hidden />}
          <button
            type="button"
            onClick={() => onOpen(v.id)}
            aria-current={v.id === openId ? "page" : undefined}
            title={`${v.filename} · ${v.created_at} UTC${v.is_current ? " · current" : ""}`}
            className={
              "rounded-md border px-2 py-0.5 tabular-nums transition-fast " +
              (v.is_current ? "border-accent text-accent" : "border-border text-fg-muted hover:text-fg") +
              (v.id === openId ? " bg-surface-elevated font-medium" : "")
            }
          >
            v{v.version}
            {v.is_current ? " · current" : ""}
          </button>
        </span>
      ))}
    </nav>
  );
}

function DiffLines({ lines, truncated }: { lines: string[]; truncated: boolean }) {
  const tone = { add: "text-success", remove: "text-error", hunk: "text-fg-subtle", context: "text-fg-muted" };
  return (
    <pre className="overflow-x-auto whitespace-pre-wrap break-words rounded-md bg-surface-elevated px-3 py-2 font-mono text-xs">
      {lines.map((line, i) => (
        <div key={i} className={tone[diffLineKind(line)]}>
          {line}
        </div>
      ))}
      {truncated && <div className="text-fg-subtle">… more changes in this part</div>}
    </pre>
  );
}

function UnitList({ units }: { units: DiffUnit[] }) {
  return (
    <ol className="flex flex-col rounded-lg border border-border">
      {units.map((u) => (
        <li key={u.unit_idx} className="flex flex-col gap-1 border-b border-border-subtle px-4 py-2 last:border-b-0">
          <span className="font-mono text-xs text-fg-muted">{u.locator ?? `#${u.unit_idx + 1}`}</span>
          <p className="line-clamp-4 whitespace-pre-wrap break-words text-sm text-fg">{u.text}</p>
        </li>
      ))}
    </ol>
  );
}

function ClaimList({ claims }: { claims: ClaimTriple[] }) {
  return (
    <ul className="flex flex-col gap-1 text-sm">
      {claims.map((c) => (
        <li key={`${c.subject}|${c.predicate}|${c.object}`} className="text-fg">
          {c.subject} <span className="text-fg-muted">{c.predicate}</span> {c.object}
        </li>
      ))}
    </ul>
  );
}

function DiffGroup({ title, count, children }: { title: string; count: number; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <h3 className="text-xs font-medium case-label tracking-wider text-fg-muted">
        {title} · {count}
      </h3>
      {count === 0 ? <p className="text-sm text-fg-muted">None.</p> : children}
    </section>
  );
}

/** "What changed since vN" — summary, then Added / Removed / Changed, then claims. */
function DiffView({ id, against, onClose }: { id: string; against: string; onClose: () => void }) {
  const { data: d, isLoading, error } = useQuery({
    queryKey: ["files", "diff", id, against],
    queryFn: () => filesApi.diff(id, against),
  });
  if (isLoading) {
    return (
      <div className="flex justify-center py-8 text-fg-muted">
        <Loader2 className="size-5 animate-spin" />
      </div>
    );
  }
  if (error || !d) {
    return (
      <p className="rounded-lg border border-border px-4 py-3 text-sm text-error">
        Could not compare — {error instanceof Error ? error.message : "unknown error"}
      </p>
    );
  }
  const s = d.summary;
  const noClaims = s.claims_old === 0 && s.claims_new === 0;
  const facts: [string, string][] = [
    ["Parts", `${s.units_old} → ${s.units_new}`],
    ["Same", `${s.unchanged}${s.percent_unchanged !== null ? ` (${Math.round(s.percent_unchanged)}% of v${d.old.version})` : ""}`],
    ["Changed", String(s.changed)],
    ["Added", String(s.added)],
    ["Removed", String(s.removed)],
    [
      "Claims",
      noClaims ? "none" : d.claims.note ? "not compared yet" : `+${s.claims_added} · −${s.claims_removed} · ${s.claims_kept} kept`,
    ],
  ];
  return (
    <section className="flex flex-col gap-4 rounded-lg border border-border p-4">
      <div className="flex items-center gap-3">
        <h2 className="min-w-0 flex-1 text-sm font-medium text-fg">
          What changed from v{d.old.version} to v{d.new.version}
        </h2>
        <Button variant="ghost" size="sm" onClick={onClose} title="Close">
          <X className="size-4" />
        </Button>
      </div>
      <dl className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm md:grid-cols-3">
        {facts.map(([k, v]) => (
          <div key={k} className="flex gap-3">
            <dt className="w-20 shrink-0 text-fg-muted">{k}</dt>
            <dd className="tabular-nums text-fg">{v}</dd>
          </div>
        ))}
      </dl>

      <DiffGroup title="Added" count={d.added.length}>
        <UnitList units={d.added} />
      </DiffGroup>
      <DiffGroup title="Removed" count={d.removed.length}>
        <UnitList units={d.removed} />
      </DiffGroup>
      <DiffGroup title="Changed" count={d.changed.length}>
        <ol className="flex flex-col gap-3">
          {d.changed.map((c) => (
            <li key={`${c.old_unit_idx}-${c.new_unit_idx}`} className="flex flex-col gap-1">
              <span className="font-mono text-xs text-fg-muted">
                {c.old_locator === c.new_locator
                  ? (c.new_locator ?? `#${c.new_unit_idx + 1}`)
                  : `${c.old_locator ?? `#${c.old_unit_idx + 1}`} → ${c.new_locator ?? `#${c.new_unit_idx + 1}`}`}
              </span>
              <DiffLines lines={c.diff} truncated={c.diff_truncated} />
            </li>
          ))}
        </ol>
      </DiffGroup>

      {noClaims ? (
        <p className="text-sm text-fg-muted">Neither version has claims yet — Extract claims runs the LLM over a file.</p>
      ) : d.claims.note ? (
        <p className="text-sm text-fg-muted">{d.claims.note}</p>
      ) : (
        <>
          <DiffGroup title="Claims added" count={d.claims.added.length}>
            <ClaimList claims={d.claims.added} />
          </DiffGroup>
          <DiffGroup title="Claims removed" count={d.claims.removed.length}>
            <ClaimList claims={d.claims.removed} />
            <p className="text-xs text-fg-muted">
              These stay in the knowledge graph until you remove them — nothing is deleted automatically.
            </p>
          </DiffGroup>
        </>
      )}
    </section>
  );
}

/** Inline rename — Enter saves, Escape cancels. 3+ characters, like the artifact title. */
function RenameForm({
  current,
  onSave,
  onDone,
}: {
  current: string;
  onSave: (title: string) => Promise<void>;
  onDone: () => void;
}) {
  const [title, setTitle] = useState(current);
  const [saving, setSaving] = useState(false);
  const valid = title.trim().length >= 3 && title.trim() !== current;
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!valid || saving) return;
    setSaving(true);
    try {
      await onSave(title.trim());
      toast.success("Renamed");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "rename failed");
    } finally {
      setSaving(false);
    }
  };
  return (
    <form className="flex flex-wrap items-end gap-3 rounded-lg border border-border p-3" onSubmit={(e) => void submit(e)}>
      <div className="min-w-field-xs flex-1">
        <FieldLabel>New title</FieldLabel>
        <Input
          autoFocus
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Escape") onDone();
          }}
          aria-label="New title"
        />
      </div>
      <Button type="submit" disabled={!valid || saving} className="gap-2">
        {saving ? <Loader2 className="animate-spin" /> : <Check />} Save
      </Button>
      <Button type="button" variant="ghost" onClick={onDone}>
        Cancel
      </Button>
    </form>
  );
}
