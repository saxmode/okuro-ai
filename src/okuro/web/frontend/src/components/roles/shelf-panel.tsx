import { useMemo, useState } from "react";
import { Link } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2, Plus, Search, Sparkles, Trash2, X } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { toast } from "@/components/ui/toast";
import { filesApi, isContainer } from "@/lib/files-api";
import { formatAge } from "@/lib/format";
import {
  formatLearnEstimate,
  shelfApi,
  type LearnEstimate,
  type ShelfFile,
} from "@/lib/shelf-api";

const fileHref = (id: string) => `/know/corpora/${encodeURIComponent(id)}?view=files`;

const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

const errText = (e: unknown, fallback: string) => (e instanceof Error ? e.message : fallback);

interface ShelfPanelProps {
  roleId: string;
}

/**
 * SHELF — the documents this role reads from (okuro.roles.shelf).
 *
 * Each row is a reference to an ingested file; roles_get cites the shelf's
 * passages when the role is adopted. Learn is opt-in and two-step: the first
 * click fetches the cost (units, tokens, LLM calls), the second runs it.
 */
export function ShelfPanel({ roleId }: ShelfPanelProps) {
  const qc = useQueryClient();
  const [picking, setPicking] = useState(false);

  const { data, isLoading, error } = useQuery({
    queryKey: ["role-shelf", roleId],
    queryFn: () => shelfApi.list(roleId),
    staleTime: 10_000,
  });
  const files = data?.files ?? [];

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["role-shelf", roleId] });
    qc.invalidateQueries({ queryKey: ["file-shelves"] });
  };

  const removeMutation = useMutation({
    mutationFn: (fileId: string) => shelfApi.remove(roleId, fileId),
    onSuccess: invalidate,
    onError: (e) => toast.error(errText(e, "could not remove from the shelf")),
  });

  return (
    <div className="flex h-full flex-col gap-4 overflow-y-auto" data-testid="role-shelf">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-fg-muted">
          Shelf — the documents this role reads from
          {files.length > 0 ? ` · ${count(files.length, "document", "documents")}` : ""}
        </p>
        <Button size="sm" variant="outline" onClick={() => setPicking((v) => !v)} aria-pressed={picking}>
          {picking ? <X /> : <Plus />} {picking ? "Close" : "Add document"}
        </Button>
      </div>

      {picking && (
        <AddDocumentPicker
          roleId={roleId}
          onShelf={new Set(files.map((f) => f.id))}
          onAdded={invalidate}
        />
      )}

      {isLoading ? (
        <p className="text-sm text-tertiary">Loading shelf…</p>
      ) : error ? (
        <p className="text-sm text-error">{errText(error, "could not load the shelf")}</p>
      ) : files.length === 0 ? (
        <p className="text-sm text-fg-muted">
          No documents yet. Add an uploaded file and this role cites it when adopted.
        </p>
      ) : (
        <ul className="flex flex-col rounded-lg border border-border">
          {files.map((f) => (
            <ShelfRow
              key={f.id}
              roleId={roleId}
              file={f}
              removing={removeMutation.isPending && removeMutation.variables === f.id}
              onRemove={() => removeMutation.mutate(f.id)}
              onLearned={invalidate}
            />
          ))}
        </ul>
      )}

      {files.length > 0 && <ShelfSearch roleId={roleId} />}
    </div>
  );
}

function ShelfRow({
  roleId,
  file: f,
  removing,
  onRemove,
  onLearned,
}: {
  roleId: string;
  file: ShelfFile;
  removing: boolean;
  onRemove: () => void;
  onLearned: () => void;
}) {
  const [estimate, setEstimate] = useState<LearnEstimate | null>(null);
  const [busy, setBusy] = useState<"estimate" | "learn" | null>(null);

  const askEstimate = async () => {
    setBusy("estimate");
    try {
      setEstimate(await shelfApi.estimate(roleId, f.id));
    } catch (e) {
      toast.error(errText(e, "could not estimate"));
    } finally {
      setBusy(null);
    }
  };

  const learn = async () => {
    setBusy("learn");
    try {
      const res = await shelfApi.learn(roleId, f.id);
      toast.success(
        res.claims_new > 0
          ? `${count(res.claims_new, "claim", "claims")} added to the knowledge graph from ${f.title}`
          : `No new claims from ${f.title} — the graph already holds what the extractor found`,
      );
      setEstimate(null);
      onLearned();
    } catch (e) {
      toast.error(errText(e, "claim extraction failed"));
    } finally {
      setBusy(null);
    }
  };

  const facts = [
    f.kind,
    count(f.unit_count, "unit", "units"),
    count(f.claim_count, "claim", "claims"),
    f.learned_at ? `learned ${formatAge(f.learned_at)}` : null,
  ].filter(Boolean);

  return (
    <li className="flex flex-col gap-2 border-b border-border-subtle px-4 py-3 last:border-b-0">
      <div className="flex flex-wrap items-center gap-3">
        <div className="min-w-0 flex-1">
          <Link to={fileHref(f.id)} className="text-sm text-fg hover:text-accent hover:underline">
            {f.title}
          </Link>
          <p className="text-xs text-fg-muted">{facts.join(" · ")}</p>
          {f.note && <p className="text-xs text-tertiary">{f.note}</p>}
        </div>
        {estimate === null ? (
          <Button
            size="xs"
            variant="outline"
            disabled={busy !== null || !f.artifact_id || f.unit_count === 0}
            onClick={() => void askEstimate()}
            title="Extract claims from this document into the knowledge graph — shows the cost first"
          >
            {busy === "estimate" ? <Loader2 className="animate-spin" /> : <Sparkles />} Learn
          </Button>
        ) : null}
        <Button
          size="xs"
          variant="ghost"
          disabled={removing || busy === "learn"}
          onClick={onRemove}
          aria-label={`Remove ${f.title} from the shelf`}
          title="Remove from the shelf — the file itself is kept"
        >
          {removing ? <Loader2 className="animate-spin" /> : <Trash2 />} Remove
        </Button>
      </div>
      {estimate && (
        <div className="flex flex-wrap items-center gap-2 rounded border border-border px-3 py-2 text-xs">
          <span className="min-w-0 flex-1 text-fg-muted">Learn costs: {formatLearnEstimate(estimate)}</span>
          <Button size="xs" disabled={busy !== null} onClick={() => void learn()}>
            {busy === "learn" ? <Loader2 className="animate-spin" /> : <Sparkles />} Run
          </Button>
          <Button size="xs" variant="ghost" disabled={busy !== null} onClick={() => setEstimate(null)}>
            Cancel
          </Button>
        </div>
      )}
    </li>
  );
}

/** Searchable list over the current files — title + kind; containers excluded. */
function AddDocumentPicker({
  roleId,
  onShelf,
  onAdded,
}: {
  roleId: string;
  onShelf: Set<string>;
  onAdded: () => void;
}) {
  const [filter, setFilter] = useState("");
  const [adding, setAdding] = useState<string | null>(null);
  const { data, isLoading } = useQuery({
    queryKey: ["files", "list", "shelf-picker"],
    queryFn: () => filesApi.list({ limit: 500 }),
    staleTime: 30_000,
  });

  const options = useMemo(() => {
    const q = filter.trim().toLowerCase();
    return (data?.files ?? [])
      .filter((f) => !isContainer(f.kind) && !onShelf.has(f.id))
      .filter((f) => !q || f.title.toLowerCase().includes(q) || f.filename.toLowerCase().includes(q))
      .slice(0, 50);
  }, [data, filter, onShelf]);

  const add = async (fileId: string, title: string) => {
    setAdding(fileId);
    try {
      await shelfApi.add(roleId, fileId);
      toast.success(`${title} is on the shelf`);
      onAdded();
    } catch (e) {
      toast.error(errText(e, "could not add to the shelf"));
    } finally {
      setAdding(null);
    }
  };

  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border p-3">
      <div className="relative">
        <Search className="absolute left-2.5 top-2.5 h-3.5 w-3.5 text-tertiary" />
        <Input
          autoFocus
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          placeholder="Filter uploaded files by title…"
          className="pl-8 text-sm"
          aria-label="Filter files"
        />
      </div>
      {isLoading ? (
        <p className="text-xs text-tertiary">Loading files…</p>
      ) : options.length === 0 ? (
        <p className="text-xs text-fg-muted">
          {filter ? "No file matches." : "No files to add — upload one under Know · Files."}
        </p>
      ) : (
        <ul className="flex max-h-64 flex-col overflow-y-auto">
          {options.map((f) => (
            <li key={f.id}>
              <button
                type="button"
                disabled={adding !== null}
                onClick={() => void add(f.id, f.title)}
                className="flex w-full items-center gap-3 rounded px-2 py-1.5 text-left text-sm hover:bg-accent/10 disabled:opacity-50"
              >
                <span className="min-w-0 flex-1 truncate text-fg">{f.title}</span>
                <span className="shrink-0 text-xs text-fg-muted">{f.kind}</span>
                {adding === f.id ? (
                  <Loader2 className="size-3.5 animate-spin" />
                ) : (
                  <Plus className="size-3.5 text-tertiary" />
                )}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Ask the shelf a question — the same search roles_get uses for its block. */
function ShelfSearch({ roleId }: { roleId: string }) {
  const [draft, setDraft] = useState("");
  const [q, setQ] = useState("");
  const { data, isFetching } = useQuery({
    queryKey: ["role-shelf-search", roleId, q],
    queryFn: () => shelfApi.search(roleId, q),
    enabled: q.length > 0,
  });
  const hits = data?.hits ?? [];

  return (
    <section className="flex flex-col gap-2">
      <form
        className="relative"
        onSubmit={(e) => {
          e.preventDefault();
          setQ(draft.trim());
        }}
      >
        <Search className="absolute left-2.5 top-2.5 h-3.5 w-3.5 text-tertiary" />
        <Input
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="Search this shelf — Enter"
          className="pl-8 text-sm"
          aria-label="Search this shelf"
        />
      </form>
      {isFetching && <p className="text-xs text-tertiary">Searching…</p>}
      {q && !isFetching && hits.length === 0 && (
        <p className="text-xs text-fg-muted">Nothing on the shelf matches.</p>
      )}
      {hits.length > 0 && (
        <ol className="flex flex-col rounded-lg border border-border">
          {hits.map((h, i) => (
            <li key={`${h.file_id}-${i}`} className="flex flex-col gap-1 border-b border-border-subtle px-4 py-2 last:border-b-0">
              <span className="font-mono text-xs text-fg-muted">
                {h.title}
                {h.locator ? ` · ${h.locator}` : ""}
                {h.similarity !== null ? ` · ${h.similarity.toFixed(2)}` : ""}
              </span>
              <p className="line-clamp-3 whitespace-pre-wrap break-words text-sm text-fg">{h.text}</p>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
