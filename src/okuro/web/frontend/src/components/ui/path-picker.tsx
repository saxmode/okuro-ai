/**
 * PathPicker — the ONE field for a path on the okuro host.
 *
 * Every form that asks for a folder or file on this machine uses it: a text
 * field that still takes a typed or pasted path (fastest for someone who knows
 * it) plus a Browse button that opens a read-only browser over
 * GET /api/fs/browse (lib/fs-api). The browser never writes anything.
 *
 * Modes:
 *   directory — folders are entered; "Use this folder" picks the open one.
 *               Files are shown for orientation but cannot be picked.
 *   file      — folders are entered; a file is picked by clicking it.
 *               With `ext`, only matching files can be picked (highlighted).
 *   any       — both: click a file, or "Use this folder".
 *
 * Keyboard inside the list: ↑/↓/Home/End move, Enter opens a folder or picks a
 * file, Backspace goes to the parent folder, Escape closes the browser.
 *
 * A path that does not exist yet stays valid as typed text; Browse then opens
 * at its nearest existing parent, so "create it here" flows pick the parent.
 */
import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type ComponentProps,
  type KeyboardEvent,
} from "react";
import { useQuery } from "@tanstack/react-query";
import { ArrowUp, ChevronRight, File, Folder, FolderOpen, HardDrive, Lock } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { FieldLabel } from "@/components/ui/form-primitives";
import { Input } from "@/components/ui/input";
import { Row } from "@/components/ui/row";
import { Switch } from "@/components/ui/switch";
import {
  fsApi,
  matchesExt,
  parentOf,
  pathSegments,
  type FsEntry,
  type FsListing,
  type FsRoot,
} from "@/lib/fs-api";
import { cn, formatBytes } from "@/lib/utils";

export type PathPickerMode = "directory" | "file" | "any";

export interface PathPickerProps
  extends Omit<ComponentProps<"input">, "value" | "onChange" | "type" | "size"> {
  value: string;
  onChange: (path: string) => void;
  mode: PathPickerMode;
  /** File extensions that may be picked in file/any mode, e.g. [".pdf", ".md"]. */
  ext?: string[];
  /** Shown above the field and used as the field's accessible name. */
  label?: string;
  /** Classes for the text field (the wrapper takes `className`). */
  inputClassName?: string;
  /** Browse button size — match the field's height in compact forms. */
  size?: "default" | "sm" | "xs";
}

const DEFAULT_PLACEHOLDER: Record<PathPickerMode, string> = {
  directory: "/path/to/folder",
  file: "/path/to/file",
  any: "/path/to/file-or-folder",
};

const TITLE: Record<PathPickerMode, string> = {
  directory: "Choose a folder",
  file: "Choose a file",
  any: "Choose a file or folder",
};

export function PathPicker({
  value,
  onChange,
  mode,
  ext,
  label,
  placeholder,
  className,
  inputClassName,
  size = "default",
  disabled,
  ...inputProps
}: PathPickerProps) {
  const [open, setOpen] = useState(false);
  return (
    <div className={cn("flex min-w-0 flex-col", className)} data-slot="path-picker">
      {label && <FieldLabel>{label}</FieldLabel>}
      <div className="flex min-w-0 items-center gap-2">
        <Input
          {...inputProps}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          placeholder={placeholder ?? DEFAULT_PLACEHOLDER[mode]}
          aria-label={inputProps["aria-label"] ?? label}
          disabled={disabled}
          spellCheck={false}
          autoComplete="off"
          className={cn("font-mono", inputClassName)}
        />
        <Button
          type="button"
          variant="outline"
          size={size}
          disabled={disabled}
          onClick={() => setOpen(true)}
          className="shrink-0"
          aria-label={label ? `Browse for ${label.toLowerCase()}` : "Browse"}
        >
          <FolderOpen /> Browse
        </Button>
      </div>
      {open && (
        <PathBrowserDialog
          mode={mode}
          ext={ext}
          title={label ?? TITLE[mode]}
          start={value}
          onClose={() => setOpen(false)}
          onPick={(path) => {
            onChange(path);
            setOpen(false);
          }}
        />
      )}
    </div>
  );
}

/** Where Browse opens: the typed path, then its parents, then home. */
function startCandidates(value: string): string[] {
  const out: string[] = [];
  let cur: string | null = value.trim();
  if (cur && (cur.startsWith("/") || cur.startsWith("~"))) {
    while (cur && out.length < 32) {
      out.push(cur);
      cur = parentOf(cur);
    }
  }
  out.push("~");
  return [...new Set(out)];
}

function plainError(e: unknown): string {
  const msg = e instanceof Error && e.message ? e.message : "not readable";
  return msg.charAt(0).toUpperCase() + msg.slice(1);
}

interface PathBrowserDialogProps {
  mode: PathPickerMode;
  ext?: string[];
  title: string;
  start: string;
  onClose: () => void;
  onPick: (path: string) => void;
}

function PathBrowserDialog({ mode, ext, title, start, onClose, onPick }: PathBrowserDialogProps) {
  const listId = useId();
  const listRef = useRef<HTMLDivElement>(null);
  // The dialog mounts per open, so the typed value at open time is where it
  // starts; navigation replaces the candidate list with one path.
  const [target, setTarget] = useState<string[]>(() => startCandidates(start));
  const [showHidden, setShowHidden] = useState(false);
  // The active row belongs to the listing it was chosen in; a new listing
  // starts at its first row without an effect resetting it.
  const [activeFor, setActiveFor] = useState<{ path: string; index: number } | null>(null);

  const browse = useQuery({
    queryKey: ["fs", "browse", target, showHidden],
    // Open the first candidate that lists; the last failure is the one shown.
    queryFn: async (): Promise<FsListing> => {
      let lastError: unknown = null;
      for (const p of target) {
        try {
          return await fsApi.browse(p, { showHidden });
        } catch (e) {
          lastError = e;
        }
      }
      throw lastError;
    },
    retry: false,
    staleTime: 5_000,
  });
  const rootsQuery = useQuery({
    queryKey: ["fs", "roots"],
    queryFn: fsApi.roots,
    retry: false,
    staleTime: 60_000,
  });

  const listing = browse.isFetching ? null : (browse.data ?? null);
  const loading = browse.isFetching;
  const error = !loading && browse.isError ? plainError(browse.error) : null;
  const roots: FsRoot[] = rootsQuery.data?.roots ?? [];
  const entries = listing?.entries ?? [];
  const current = listing?.path ?? target[0] ?? "";
  const active =
    listing && activeFor?.path === listing.path ? activeFor.index : entries.length ? 0 : -1;
  const setActive = (next: number | ((i: number) => number)) => {
    if (!listing) return;
    setActiveFor({ path: listing.path, index: typeof next === "function" ? next(active) : next });
  };

  const go = useCallback((path: string) => setTarget([path]), []);

  useEffect(() => {
    if (listing) listRef.current?.focus();
  }, [listing]);

  useEffect(() => {
    if (active < 0) return;
    document.getElementById(`${listId}-${active}`)?.scrollIntoView?.({ block: "nearest" });
  }, [active, listId]);

  const canUseFolder = mode !== "file";

  const actionOf = (e: FsEntry): "enter" | "pick" | null => {
    if (e.kind === "dir") return e.locked ? null : "enter";
    return mode !== "directory" && matchesExt(e.name, ext) ? "pick" : null;
  };

  const activate = (e: FsEntry | undefined) => {
    if (!e) return;
    const action = actionOf(e);
    if (action === "enter") go(e.path);
    else if (action === "pick") onPick(e.path);
  };

  const onListKey = (ev: KeyboardEvent<HTMLDivElement>) => {
    const last = entries.length - 1;
    if (ev.key === "ArrowDown") {
      ev.preventDefault();
      setActive((i) => Math.min(last, i + 1));
    } else if (ev.key === "ArrowUp") {
      ev.preventDefault();
      setActive((i) => Math.max(0, i - 1));
    } else if (ev.key === "Home") {
      ev.preventDefault();
      setActive(entries.length ? 0 : -1);
    } else if (ev.key === "End") {
      ev.preventDefault();
      setActive(last);
    } else if (ev.key === "Enter") {
      ev.preventDefault();
      activate(entries[active]);
    } else if (ev.key === "Backspace") {
      ev.preventDefault();
      const up = listing?.parent ?? parentOf(current);
      if (up) go(up);
    }
  };

  const activeRoot = roots
    .filter((r) => current === r.path || current.startsWith(r.path === "/" ? "/" : `${r.path}/`))
    .sort((a, b) => b.path.length - a.path.length)[0];
  const parent = listing?.parent ?? parentOf(current);

  const hint =
    mode === "directory"
      ? "Open a folder, then choose Use this folder."
      : mode === "file"
        ? "Open folders and click a file to pick it."
        : "Click a file, or open a folder and choose Use this folder.";
  const extHint = ext?.length && mode !== "directory" ? ` Only ${ext.join(", ")} files can be picked.` : "";

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent
        className="max-w-2xl gap-3"
        onOpenAutoFocus={(e) => {
          e.preventDefault();
          listRef.current?.focus();
        }}
      >
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>
            {hint}
            {extHint}
          </DialogDescription>
        </DialogHeader>

        {roots.length > 0 && (
          <div className="flex flex-wrap gap-1.5" role="group" aria-label="Starting points">
            {roots.map((r) => (
              <Button
                key={r.path}
                type="button"
                size="xs"
                variant={activeRoot?.path === r.path ? "secondary" : "outline"}
                aria-pressed={activeRoot?.path === r.path}
                onClick={() => go(r.path)}
                title={r.path}
              >
                <HardDrive /> {r.label}
              </Button>
            ))}
          </div>
        )}

        <div className="flex min-w-0 items-center gap-1">
          <Button
            type="button"
            size="icon-xs"
            variant="ghost"
            aria-label="Parent folder"
            disabled={!parent}
            onClick={() => parent && go(parent)}
          >
            <ArrowUp />
          </Button>
          <nav aria-label="Current folder" className="min-w-0 flex-1">
            <ol className="flex flex-wrap items-center gap-0.5 font-mono text-xs">
              {pathSegments(current.startsWith("/") ? current : "/").map((seg, i, all) => (
                <li key={seg.path} className="flex items-center">
                  {i > 1 && <ChevronRight className="size-3 text-fg-muted" aria-hidden />}
                  <Button
                    type="button"
                    size="xs"
                    variant="ghost"
                    aria-current={i === all.length - 1 ? "location" : undefined}
                    onClick={() => go(seg.path)}
                  >
                    {seg.label}
                  </Button>
                </li>
              ))}
            </ol>
          </nav>
          <label className="flex shrink-0 items-center gap-2 text-xs text-fg-muted">
            <Switch
              size="sm"
              checked={showHidden}
              onCheckedChange={(v) => {
                setShowHidden(v);
                setTarget([current || "~"]);
              }}
            />
            Show hidden
          </label>
        </div>

        <div
          ref={listRef}
          id={listId}
          role="listbox"
          tabIndex={0}
          aria-label={`Contents of ${current || "folder"}`}
          aria-busy={loading}
          aria-activedescendant={active >= 0 ? `${listId}-${active}` : undefined}
          onKeyDown={onListKey}
          className="min-h-40 max-h-80 overflow-y-auto rounded-md border border-border outline-none"
        >
          {loading ? (
            <p className="p-4 text-sm text-fg-muted">Loading…</p>
          ) : error ? (
            <p className="p-4 text-sm text-error" role="alert">
              {error}
            </p>
          ) : entries.length === 0 ? (
            <p className="p-4 text-sm text-fg-muted">This folder is empty.</p>
          ) : (
            entries.map((e, i) => {
              const action = actionOf(e);
              const extMatch = e.kind === "file" && !!ext?.length && matchesExt(e.name, ext);
              return (
                <Row
                  key={e.path}
                  id={`${listId}-${i}`}
                  role="option"
                  aria-selected={i === active}
                  aria-disabled={action === null}
                  density="dense"
                  divider={false}
                  onClick={
                    action
                      ? () => {
                          setActive(i);
                          activate(e);
                        }
                      : undefined
                  }
                  title={e.locked ? "Secrets store — okuro does not list it" : e.path}
                  className={cn(
                    i === active && "bg-accent-subtle text-fg ring-1 ring-inset ring-accent",
                    action === null && "cursor-default text-fg-muted",
                  )}
                >
                  {e.locked ? (
                    <Lock className="size-4 shrink-0 text-fg-muted" aria-hidden />
                  ) : e.kind === "dir" ? (
                    <Folder className="size-4 shrink-0 text-fg-secondary" aria-hidden />
                  ) : (
                    <File className={cn("size-4 shrink-0", extMatch ? "text-accent" : "text-fg-muted")} aria-hidden />
                  )}
                  <span className={cn("min-w-0 flex-1 truncate", extMatch && "font-medium text-accent")}>
                    {e.name}
                  </span>
                  <span className="shrink-0 text-xs text-fg-muted">
                    {e.locked ? "locked" : e.kind === "file" && e.size != null ? formatBytes(e.size) : ""}
                  </span>
                </Row>
              );
            })
          )}
        </div>
        {listing?.truncated && (
          <p className="text-xs text-fg-muted">
            Showing the first {entries.length} entries. Type the rest of the path to go further.
          </p>
        )}

        <DialogFooter className="items-center">
          <span className="mr-auto min-w-0 truncate font-mono text-xs text-fg-muted" title={current}>
            {current}
          </span>
          <Button type="button" variant="outline" onClick={onClose}>
            Cancel
          </Button>
          {canUseFolder && (
            <Button type="button" disabled={!listing} onClick={() => listing && onPick(listing.path)}>
              Use this folder
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
