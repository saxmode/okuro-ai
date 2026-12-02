// <!-- AGENT_HEADER
// role: code
// purpose: One Made item as a tile — the picture, a clip's first frame, or a
//   plain label for voice, music, text and 3D — used by Made's grid and by
//   Make's "Recently made" strip. Media resolves by asset id through the store.
//   A 3D object shows the picture it was built from on its tile and turns in
//   its preview; an answer or a transcript shows what it was made from (p7).
//   MadePreview `fill`: in a lightbox or a full-screen view a clip or a 3D
//   object takes the host's whole box, not its inline size (owner, 2026-10-29).
//   Thumbs load lazily (Made runs, owner 2026-11-04): a picture by the
//   browser's own loading="lazy", a clip's first frame only once its tile
//   comes near the viewport (hooks/use-in-view) — a long run of clips never
//   asks for every file at once.
//   Tiles show SMALL PREVIEWS, never the original (owner 2026-11-04,
//   measured: 40 tiles pulled 54.7 MB of 1024 px PNGs): a picture through
//   assets/thumbs at 256 / 512 / 1024 px (srcset; `px` = the tile's width
//   hint, so the browser takes the smallest that is sharp at its pixel
//   ratio), a clip as its first frame from the same route — the clip itself
//   only where okuro has no frame (no ffmpeg: the route says 404).
// index: MadeThumb | PreviewImg | LazyClip | MadePreview | fillsArea | MadeFrom
// AGENT_HEADER_END -->
import { useState } from "react";
import { AudioLines, Box, FileText, Music } from "lucide-react";
import { cn } from "@/lib/utils";
import { madeApi, type MadeItem } from "@/lib/make-api";
import { tokenizeApiSrc } from "@/lib/slides-api";
import { useInView } from "@/hooks/use-in-view";
import { ShapeView } from "./shape-view";

const LABEL: Record<string, string> = {
  voice: "voice", music: "music", text: "text", "3d": "3D",
};

function fmtLen(s: number | null): string | null {
  if (!s) return null;
  const r = Math.round(s);
  return `${Math.floor(r / 60)}:${String(r % 60).padStart(2, "0")}`;
}

/** The preview widths the server makes (assets/thumbs.WIDTHS). */
const STEPS = [256, 512, 1024] as const;

/** A small preview of a file (`url`: its /file URL): the smallest step that
 *  is sharp at `px` wide on this screen; `fallback` when okuro has none. */
function PreviewImg({ url, alt, px, className, fallback }: {
  url: string;
  alt: string;
  px: number;
  className: string;
  fallback: () => React.ReactNode;
}) {
  const [none, setNone] = useState(false);
  if (none) return <>{fallback()}</>;
  const at = (w: number) => madeApi.thumbUrl({ url }, w);
  return (
    <img src={at(STEPS[0])} srcSet={STEPS.map((w) => `${at(w)} ${w}w`).join(", ")}
      sizes={`${Math.max(1, Math.round(px))}px`} alt={alt} loading="lazy" decoding="async"
      onError={() => setNone(true)} className={className} />
  );
}

/** A square tile. Pictures and clips show themselves; the rest show what
 *  they are. `px` = about how wide the tile is (the preview's size hint). */
export function MadeThumb({ item, className, px = 240 }: { item: MadeItem; className?: string; px?: number }) {
  const src = madeApi.fileUrl(item);
  const frame = "aspect-square w-full rounded-md border border-border-subtle bg-surface-subtle";
  if (item.kind === "picture") {
    return (
      <PreviewImg url={item.url} alt={item.name} px={px} className={cn(frame, "object-cover", className)}
        fallback={() => <img src={src} alt={item.name} loading="lazy"
          className={cn(frame, "object-cover", className)} />} />
    );
  }
  if (item.kind === "clip") {
    return (
      <div className={cn("relative", className)}>
        <PreviewImg url={item.url} alt={item.name} px={px} className={cn(frame, "object-cover")}
          fallback={() => <LazyClip src={src} className={cn(frame, "object-cover")} />} />
        {item.duration_s ? (
          <span className="absolute bottom-1 right-1 rounded-sm bg-surface-elevated px-1 text-xs tabular-nums text-fg">
            {fmtLen(item.duration_s)}
          </span>
        ) : null}
      </div>
    );
  }
  const from = item.made_from;
  if (item.kind === "3d" && from?.kind === "picture") {
    return (
      <div className={cn("relative", className)}>
        <PreviewImg url={from.url} alt={item.name} px={px} className={cn(frame, "object-cover")}
          fallback={() => <img src={tokenizeApiSrc(from.url) ?? from.url} alt={item.name}
            loading="lazy" className={cn(frame, "object-cover")} />} />
        <span className="absolute bottom-1 right-1 flex items-center gap-1 rounded-sm bg-surface-elevated px-1 text-xs text-fg">
          <Box className="size-3" aria-hidden="true" />3D
        </span>
      </div>
    );
  }
  const Icon = item.kind === "music" ? Music : item.kind === "text" ? FileText : item.kind === "3d" ? Box : AudioLines;
  const len = fmtLen(item.duration_s);
  return (
    <div className={cn(frame, "flex flex-col items-center justify-center gap-1 text-fg-muted", className)}>
      <Icon className="size-6" aria-hidden="true" />
      <span className="text-xs">
        {LABEL[item.kind] ?? item.kind}
        {len ? ` ${len}` : ""}
      </span>
    </div>
  );
}

/** A clip's first frame, asked for only once its tile comes near the viewport. */
function LazyClip({ src, className }: { src: string; className: string }) {
  const [ref, near] = useInView<HTMLVideoElement>({ once: true, rootMargin: "600px" });
  return <video ref={ref} src={near ? src : undefined} muted preload="metadata" playsInline className={className} />;
}

/** The kinds whose viewer can take a whole box: a clip and a 3D object. */
export function fillsArea(kind: string): boolean {
  return kind === "clip" || kind === "3d";
}

/** The item itself, full size: plays a clip or a voice, shows a picture, reads a text.
 *  `fill`: the host gives it a box (a lightbox cell, a full-screen view) and a
 *  clip or a 3D object takes all of it; without a set height it stays square. */
export function MadePreview({ item, fill = false }: { item: MadeItem; fill?: boolean }) {
  const src = madeApi.fileUrl(item);
  if (item.kind === "picture") {
    return <img src={src} alt={item.name} className="max-h-96 w-full rounded-md object-contain" />;
  }
  if (item.kind === "clip") {
    return <video src={src} controls playsInline
      className={fill ? "h-full w-full rounded-md object-contain" : "max-h-96 w-full rounded-md"} />;
  }
  if (item.kind === "voice" || item.kind === "music") {
    return <audio src={src} controls className="w-full" />;
  }
  if (item.kind === "text") {
    return (
      <div className="space-y-2">
        {item.made_from && <MadeFrom from={item.made_from} />}
        <p className="max-h-64 overflow-y-auto whitespace-pre-wrap text-sm text-fg">
          {item.text ?? ""}
        </p>
      </div>
    );
  }
  if (item.kind === "3d") {
    return (
      <div className={fill ? "flex h-full min-h-0 flex-col gap-2" : "space-y-2"}>
        {fill ? (
          <ShapeView url={src} label={item.name} fill className="min-h-0 flex-auto" />
        ) : (
          <div className="mx-auto max-w-sm">
            <ShapeView url={src} label={item.name} />
          </div>
        )}
        <a href={src} download={`${item.name}.glb`} className="shrink-0 text-sm text-fg underline underline-offset-2">
          Download the 3D file
        </a>
        {item.made_from && <div className="shrink-0"><MadeFrom from={item.made_from} /></div>}
      </div>
    );
  }
  return null;
}

/** What an item was made from: the picture looked at / built from, or the recording. */
export function MadeFrom({ from }: { from: NonNullable<MadeItem["made_from"]> }) {
  const src = tokenizeApiSrc(from.url) ?? from.url;
  return (
    <div className="flex items-center gap-3 text-xs text-fg-muted">
      <span className="shrink-0">Made from</span>
      {from.kind === "picture" ? (
        <img src={src} alt={from.name} className="size-12 rounded-sm object-cover" />
      ) : from.kind === "sound" ? (
        <audio src={src} controls className="h-8 min-w-0 flex-1" />
      ) : from.kind === "clip" ? (
        <video src={src} controls playsInline className="h-16 rounded-sm" />
      ) : null}
      <span className="min-w-0 truncate">{from.name}</span>
    </div>
  );
}
