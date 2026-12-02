// <!-- AGENT_HEADER
// role: code
// purpose: What a request starts from (okuro-ai-abilities p7; owner 2026-10-31
//   "choose sources from Made"): a picture See answers about, Shape builds
//   from or a clip starts from, a recording or video Listen writes down — a
//   FILE (dropped, or picked with "From a file") or one of the user's own
//   results from MADE (picked with "From Made", or a Made tile dragged onto
//   the box). A file is kept as an input (never listed in Made); a Made item
//   is used as it is. Either way one input, shown as a chip. Made here is the
//   Made the page is in: under an isolation its own results. The picker's
//   "Show more" appends the next page under the ones shown (owner rule
//   2026-11-04: loading more never jumps to the top — components/ui/load-more).
// index: ACCEPT | isAcceptable | uploadInput | useDropInput | useDropFile
//   | AttachButton | MadePicker | AddSource | InputChip
// AGENT_HEADER_END -->
import { useMemo, useRef, useState, type DragEvent } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { AudioLines, Images, Loader2, Paperclip, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { LoadMore } from "@/components/ui/load-more";
import { Segmented } from "@/components/ui/segmented";
import { madeApi, makeApi, type MadeFilter, type MadeItem, type MakeInput } from "@/lib/make-api";
import { madeToInput } from "@/lib/made-input";
import { tokenizeApiSrc } from "@/lib/slides-api";
import { MadeThumb } from "./made-thumb";
import { MADE_DND, dragData, readDrag } from "./made-folders";

/** What Make takes: pictures, sounds, videos. */
export const ACCEPT = "image/*,audio/*,video/*";

export function isAcceptable(file: File): boolean {
  return /^(image|audio|video)\//.test(file.type) ||
    /\.(png|jpe?g|webp|gif|mp3|wav|m4a|flac|ogg|webm|mp4|mov)$/i.test(file.name);
}

/** Upload one file; resolves to the kept input. */
export function uploadInput(file: File): Promise<MakeInput> {
  return makeApi.input(file);
}

/** Drop handlers for the box: a FILE from the computer, or a MADE tile (its
 *  first item id), plus whether something droppable is over it. */
export function useDropInput({ onFile, onMade }: {
  onFile: (f: File) => void;
  onMade?: (id: string) => void;
}) {
  const [over, setOver] = useState(false);
  const has = (e: DragEvent) => {
    const types = Array.from(e.dataTransfer?.types ?? []);
    return types.includes("Files") || (!!onMade && types.includes(MADE_DND));
  };
  return {
    over,
    handlers: {
      onDragOver: (e: DragEvent) => {
        if (!has(e)) return;
        e.preventDefault();
        e.dataTransfer.dropEffect = "copy";
        setOver(true);
      },
      onDragLeave: () => setOver(false),
      onDrop: (e: DragEvent) => {
        if (!has(e)) return;
        e.preventDefault();
        setOver(false);
        const f = e.dataTransfer.files?.[0];
        if (f) return onFile(f);
        const d = readDrag(e);
        const id = d && "items" in d ? d.items[0]?.id : undefined;
        if (id && onMade) onMade(id);
      },
    },
  };
}

/** Drag-and-drop of a FILE only (Made's own drop of a recording). */
export function useDropFile(onFile: (f: File) => void) {
  return useDropInput({ onFile });
}

/** "Add a picture or sound" — opens the file picker. */
export function AttachButton({
  onFile,
  busy,
  label = "Add a picture or sound",
  inputLabel,
  accept = ACCEPT,
}: {
  onFile: (f: File) => void;
  busy?: boolean;
  label?: string;
  /** the file field's own name, when the button's words are shorter */
  inputLabel?: string;
  accept?: string;
}) {
  const input = useRef<HTMLInputElement | null>(null);
  return (
    <>
      <input
        ref={input}
        type="file"
        accept={accept}
        className="hidden"
        aria-label={inputLabel ?? label}
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) onFile(f);
          e.target.value = "";
        }}
      />
      <Button variant="ghost" size="xs" onClick={() => input.current?.click()} disabled={busy}>
        {busy ? <Loader2 className="animate-spin" aria-hidden="true" /> : <Paperclip aria-hidden="true" />}
        {label}
      </Button>
    </>
  );
}

const PAGE = 24;

/** The user's own results to start from: pictures or sounds, newest first,
 *  each a choice and a drag source. "Show more" APPENDS the next page (its
 *  offset is what is loaded so far): the tiles shown stay where they are. */
export function MadePicker({ onPick, only, verb = "Use" }: {
  onPick: (it: MadeItem) => void;
  /** pictures only (a clip's starting picture); default: pictures or sounds */
  only?: "pictures";
  verb?: string;
}) {
  const [filter, setFilter] = useState<MadeFilter>("pictures");
  const q = useInfiniteQuery({
    queryKey: ["made", "pick", filter],
    queryFn: ({ pageParam }) => madeApi.list({ filter, limit: PAGE, offset: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last, all) => {
      const loaded = all.reduce((n, p) => n + p.items.length, 0);
      return last.items.length && loaded < last.total ? loaded : undefined;
    },
  });
  // each result once: a result made meanwhile shifts the offsets by one
  const items = useMemo(() => {
    const seen = new Set<string>();
    return (q.data?.pages ?? []).flatMap((p) => p.items)
      .filter((it) => !seen.has(it.id) && !!seen.add(it.id) && madeToInput(it));
  }, [q.data]);
  return (
    <div className="space-y-2" aria-label="Your results to start from">
      {!only && (
        <Segmented
          ariaLabel="Start from"
          value={filter}
          onChange={(v) => setFilter(v as MadeFilter)}
          options={[{ label: "Pictures", value: "pictures" }, { label: "Clips", value: "clips" },
            { label: "Voice", value: "voice" }, { label: "Music", value: "music" }]}
        />
      )}
      {q.isLoading ? (
        <p className="text-sm text-fg-muted">Loading your results…</p>
      ) : items.length === 0 ? (
        <p className="text-sm text-fg-muted">
          {filter === "pictures" ? "No pictures in Made yet. Make one with Draw first." : "Nothing of this kind in Made yet."}
        </p>
      ) : (
        <div className="grid grid-cols-4 gap-2 sm:grid-cols-6" role="listbox" aria-label="Your results">
          {items.map((it) => (
            <button key={it.id} type="button" role="option" aria-selected={false}
              draggable onDragStart={(e) => dragData(e, { items: [{ id: it.id }] })}
              onClick={() => onPick(it)} title={it.name} aria-label={`${verb} ${it.name}`}
              className="min-w-0 overflow-hidden rounded-md transition-opacity hover:opacity-80">
              <MadeThumb item={it} />
            </button>
          ))}
        </div>
      )}
      <LoadMore hasMore={!!q.hasNextPage} loading={q.isFetchingNextPage} auto={false}
        onMore={() => void q.fetchNextPage()} count={items.length} variant="ghost" size="xs"
        className="items-start" error={q.isFetchNextPageError ? "Could not load more" : null} />
    </div>
  );
}

/** "Add a picture or sound": from Made (the picker, :class:`MadePicker`,
 *  opens full width under the chip row) or from a file. A Made tile or a
 *  file can also be dropped on the box. */
export function AddSource({ onFile, busy, picking, onPicking }: {
  onFile: (f: File) => void;
  busy?: boolean;
  picking: boolean;
  onPicking: (open: boolean) => void;
}) {
  return (
    <>
      <Button variant="ghost" size="xs" aria-expanded={picking} onClick={() => onPicking(!picking)}
        title="Use one of your results: a picture, a clip, a voice or music (or drag one onto the box)">
        <Images aria-hidden="true" /> From Made
      </Button>
      <AttachButton onFile={onFile} busy={busy} label="From a file" inputLabel="Add a picture or sound" />
    </>
  );
}

/** The input, shown small with a way to take it away. */
export function InputChip({ input, onClear, label }: {
  input: MakeInput;
  onClear: () => void;
  /** what the input is for, when a Module says (Film: "Starts from …") */
  label?: string;
}) {
  const src = tokenizeApiSrc(input.url) ?? input.url;
  return (
    <div className="flex min-w-0 items-center gap-3 rounded-md border border-border-subtle bg-surface-subtle p-2"
      aria-label={input.kind === "picture" ? "Your picture" : "Your recording"}>
      {input.kind === "picture" ? (
        <img src={src} alt={input.name} className="size-12 shrink-0 rounded-sm object-cover" />
      ) : (
        <AudioLines className="size-6 shrink-0 text-fg-muted" aria-hidden="true" />
      )}
      <p className="min-w-0 flex-1 truncate text-sm text-fg">{label ?? input.name}</p>
      <Button variant="ghost" size="xs" onClick={onClear} aria-label="Remove the file">
        <X aria-hidden="true" />
      </Button>
    </div>
  );
}
