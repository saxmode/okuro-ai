// <!-- AGENT_HEADER
// role: code
// purpose: The Lens node's HERO — a step's medium drawn as itself, for all
//   seven kinds of result okuro makes (node system 02e3f82e): a PICTURE (its
//   small preview, never the original), a CLIP (plays muted on loop; its
//   timeline above the words of the open lens scrubs it — a drag on the node
//   moves the node), a SOUND (its length and a play button; scrubbed on the
//   same timeline), WORDS (the words themselves: at rest the whole lines that
//   fit, ending in "…"; open, read in full in the step's face — OpenText, with
//   Read all past the node's cap), 3D (the picture it was built from), a
//   MASK (the cut-out on a checkerboard) and DEPTH (the depth map) — the last
//   two with a split line that follows the pointer: the source on the left.
//   Also each node's medium for the input rail of the steps it feeds
//   (SourceThumb), and the aspect ratio a medium gives its node at rest.
// index: LensMedium | mediumOf | ratioOf | MediumView | OpenText | firstSentence | useNodeMedium | SourceThumb | MEDIUM_ICON
// AGENT_HEADER_END -->
import { forwardRef, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { UNSAFE_NavigationContext } from "react-router";
import { madeHref } from "@/lib/studio-film-join-api";
import { useQuery } from "@tanstack/react-query";
import { AudioLines, BookOpen, Box, Film, Image as ImageIcon, Layers, Pause, Play, ScanLine, Type } from "lucide-react";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { LensIconButton, useMore } from "./studio-lens";
import { madeApi, type MadeItem } from "@/lib/make-api";
import { outputOf, type Media, type PaletteEntry, type StudioNode } from "@/lib/studio-graph";
import { madeTakes, type NodeView } from "@/lib/studio-runs-api";

/** The seven media a Lens draws. */
export type LensMedium = "picture" | "clip" | "sound" | "words" | "3d" | "mask" | "depth";

const BY_MEDIA: Record<string, LensMedium> = {
  image: "picture", video: "clip", audio: "sound", text: "words", "3d": "3d", mask: "mask", depth: "depth",
};
const BY_KIND: Record<string, LensMedium> = {
  picture: "picture", clip: "clip", voice: "sound", music: "sound", text: "words", "3d": "3d",
};

/** What a node's medium is: a mask or depth step says so by what it makes;
 *  else the item's own kind. Null = nothing yet. */
export function mediumOf(item: Pick<MadeItem, "kind" | "media"> | null | undefined, out: Media | null): LensMedium | null {
  if (out === "mask" || out === "depth") return out as LensMedium;
  if (item) return BY_KIND[item.kind] ?? (item.media ? BY_MEDIA[item.media] : undefined) ?? "picture";
  return null;
}

/** The medium an empty node will show (its placeholder), from what it makes. */
export function mediumOfOutput(out: Media | null): LensMedium | null {
  return out ? BY_MEDIA[out] ?? null : null;
}

/** Width / height of a node at rest: the medium's own shape (a picture's or
 *  a clip's pixels), else the medium's usual one. Nothing yet: square — the
 *  recipe needs the room. */
export function ratioOf(item: Pick<MadeItem, "width" | "height"> | null | undefined, medium: LensMedium | null): number {
  if (item?.width && item.height) return fitRatio(item.width / item.height);
  if (medium === "clip") return 16 / 9;
  if (medium === "sound") return 1.6;
  return 1;
}

/** A medium's own shape, kept as it is (only a degenerate one is bounded): the frame
 *  must never crop or letterbox it — a tall one makes the node narrower instead. */
export function fitRatio(r: number): number {
  return Number.isFinite(r) && r > 0 ? Math.max(0.2, Math.min(5, r)) : 1;
}

export const MEDIUM_ICON: Record<LensMedium, ReactNode> = {
  picture: <ImageIcon />, clip: <Film />, sound: <AudioLines />, words: <Type />, "3d": <Box />, mask: <Layers />, depth: <ScanLine />,
};

/** The answer of a reasoning model: what follows its last "</think>" (See leaks its
 *  draft into the saved file — okuro-produce todo; this only keeps it off the node). */
export function answerOf(text: string): string {
  const at = text.lastIndexOf("</think>");
  return at < 0 ? text : text.slice(at + "</think>".length).trim();
}

/** The first sentence of some words (at most 200 characters): what a clamp keeps in its
 *  title, so the content is never lost to a reader of the title or to assistive tech. */
export function firstSentence(words: string): string {
  const first = words.trim().split(/(?<=[.!?])\s+|\n/)[0] ?? "";
  return first.length > 200 ? `${first.slice(0, 199)}…` : first;
}

/** Words as a medium (a See answer, a Write result): at rest the whole lines that fit,
 *  ending in "…" when there is more (useMore, studio-lens.css); its title carries the
 *  first sentence. Open, the step's face reads them in full (OpenText). */
function WordsMedium({ name, words }: { name: string; words: string }) {
  const [more, setMore] = useState(false);
  const ref = useMore<HTMLDivElement>(words, setMore);
  return (
    <div ref={ref} className="lens-words-medium type-body" aria-label={name}
      title={more ? firstSentence(words) : undefined}>{words}</div>
  );
}

type Nav = { push: (to: string) => void };

/** OPEN, A TEXT MEDIUM IS READ IN FULL (owner, 2026-11-22, A: whole lines and "…" at rest,
 *  the full text when the node is opened). In the open face, under the step's state: all
 *  of its words, and the node grows to them — opening is deliberate and temporary. Past
 *  the node's cap (never taller than the canvas) it shows the whole lines that fit,
 *  ending in "…", and Read all: Made, with this item's card open on the whole text. No
 *  native scroll bar. */
export function OpenText({ item, name }: { item: MadeItem; name: string }) {
  const words = answerOf(item.text ?? item.words ?? item.name);
  const [over, setOver] = useState(false);
  const ref = useMore<HTMLDivElement>(words, setOver);
  const nav = (useContext(UNSAFE_NavigationContext) as { navigator?: Nav } | null)?.navigator;
  const { ref: coReadRef } = useCopresenceTarget("ui:studio.step-read-all", "Read all");
  return (
    <div className="lens-read">
      <div ref={ref} className="lens-read-text type-body" title={over ? firstSentence(words) : undefined}>{words}</div>
      {over && (
        <span className="lens-read-all">
          <LensIconButton ref={coReadRef} label={`Read all of what ${name} made, in Made`} onClick={() => nav?.push(madeHref(item.id))}>
            <BookOpen aria-hidden="true" />
          </LensIconButton>
        </span>
      )}
    </div>
  );
}

function len(s: number | null | undefined): string | null {
  if (!s) return null;
  const r = Math.round(s);
  return `${Math.floor(r / 60)}:${String(r % 60).padStart(2, "0")}`;
}

/** A picture's small preview (the server's 256 / 512 / 1024 px steps): the
 *  smallest that is sharp at the node's width. */
function Preview({ item, alt, onRatio }: { item: Pick<MadeItem, "url">; alt: string; onRatio?: (r: number) => void }) {
  const at = (w: number) => madeApi.thumbUrl(item, w);
  return (
    <img src={at(512)} srcSet={`${at(256)} 256w, ${at(512)} 512w, ${at(1024)} 1024w`} sizes="(max-width: 600px) 240px, 360px"
      alt={alt} draggable={false} decoding="async" className="lens-fill"
      onLoad={onRatio ? (e) => {
        const i = e.currentTarget;
        if (i.naturalWidth && i.naturalHeight) onRatio(fitRatio(i.naturalWidth / i.naturalHeight));
      } : undefined} />
  );
}

/** One medium, drawn as itself. `media` = the clip's or sound's element (scrub, timeline). */
export const MediumView = forwardRef<HTMLMediaElement, {
  item: MadeItem; medium: LensMedium;
  /** the medium's REAL shape once its pixels are known (a picture, a clip's frame, a
   *  3D poster, a mask, a depth map): the node's frame takes it */
  onRatio?: (r: number) => void;
}>(function MediumView({ item, medium, onRatio }, media) {
  const src = madeApi.fileUrl(item);
  const from = item.made_from && item.made_from.kind === "picture" ? item.made_from : null;
  switch (medium) {
    case "clip":
      return (
        <video ref={media as React.Ref<HTMLVideoElement>} className="lens-fill" src={src}
          poster={madeApi.thumbUrl(item, 512)} muted loop playsInline autoPlay preload="metadata"
          aria-label={item.name}
          onLoadedMetadata={onRatio ? (e) => {
            const v = e.currentTarget;
            if (v.videoWidth && v.videoHeight) onRatio(fitRatio(v.videoWidth / v.videoHeight));
          } : undefined} />
      );
    case "sound":
      return (
        <div className="lens-sound" style={{ ["--lens-c" as string]: "var(--category-4)" }}>
          <Wave src={src} />
          <audio ref={media as React.Ref<HTMLAudioElement>} src={src} preload="metadata" />
          <PlayButton name={item.name} />
          {len(item.duration_s) && <span className="lens-len lens-pill lens-glass lens-ink ds-blur-background ds-elevated-blurred type-label">{len(item.duration_s)}</span>}
        </div>
      );
    case "words":
      return <WordsMedium name={item.name} words={answerOf(item.text ?? item.words ?? item.name)} />;
    case "3d":
      return from
        ? <Preview item={from} alt={item.name} onRatio={onRatio} />
        : <div className="lens-placeholder" style={{ opacity: 1 }} aria-label={item.name}><Box /></div>;
    case "mask":
      return (
        <>
          <div className="lens-check"><Preview item={item} alt={item.name} onRatio={onRatio} /></div>
          {from && <div className="lens-split" aria-hidden="true"><Preview item={from} alt="" /></div>}
        </>
      );
    case "depth":
      return (
        <>
          <Preview item={item} alt={item.name} onRatio={onRatio} />
          {from && <div className="lens-split" aria-hidden="true"><Preview item={from} alt="" /></div>}
        </>
      );
    default:
      return <Preview item={item} alt={item.name} onRatio={onRatio} />;
  }
});

/** Each sound's peaks, decoded once per file in this page (the file is the item's own). */
const PEAKS = new Map<string, Promise<number[] | null>>();
const BARS = 48;

function peaksOf(src: string): Promise<number[] | null> {
  let p = PEAKS.get(src);
  if (!p) {
    p = (async () => {
      const Ctx = (globalThis as { AudioContext?: typeof AudioContext }).AudioContext;
      if (!Ctx) return null;
      const buf = await (await fetch(src)).arrayBuffer();
      const ctx = new Ctx();
      try {
        const audio = await ctx.decodeAudioData(buf);
        const data = audio.getChannelData(0);
        const step = Math.max(1, Math.floor(data.length / BARS));
        const out: number[] = [];
        for (let i = 0; i < BARS; i++) {
          let m = 0;
          for (let j = i * step; j < Math.min(data.length, (i + 1) * step); j += 16) m = Math.max(m, Math.abs(data[j]!));
          out.push(m);
        }
        const top = Math.max(...out, 1e-6);
        return out.map((v) => v / top);
      } finally {
        void ctx.close();
      }
    })().catch(() => null);
    PEAKS.set(src, p);
  }
  return p;
}

/** A sound's waveform: its real peaks; the bars it has played light up. No peaks
 *  (no audio decoding here): its icon. */
function Wave({ src }: { src: string }) {
  const [peaks, setPeaks] = useState<number[] | null>(null);
  const svg = useRef<SVGSVGElement>(null);
  useEffect(() => {
    let live = true;
    void peaksOf(src).then((p) => {
      if (live) setPeaks(p);
    });
    return () => {
      live = false;
    };
  }, [src]);
  useEffect(() => {
    if (!peaks) return;
    let raf = 0;
    const tick = () => {
      const a = svg.current?.parentElement?.querySelector("audio");
      if (a && a.duration && svg.current) {
        const f = a.currentTime / a.duration;
        svg.current.querySelectorAll("rect").forEach((r, i) => r.toggleAttribute("data-on", i / BARS <= f && f > 0));
      }
      raf = window.requestAnimationFrame(tick);
    };
    raf = window.requestAnimationFrame(tick);
    return () => window.cancelAnimationFrame(raf);
  }, [peaks]);
  if (!peaks) return <AudioLines aria-hidden="true" />;
  const bw = 100 / peaks.length;
  return (
    <svg ref={svg} viewBox="0 0 100 40" preserveAspectRatio="none" aria-hidden="true">
      {peaks.map((v, i) => {
        const h = Math.max(1.2, v * 38);
        return <rect key={i} x={i * bw + bw * 0.2} y={20 - h / 2} width={bw * 0.6} height={h} rx={0.4} />;
      })}
    </svg>
  );
}

/** ▶ in the middle of a sound: plays it (and pauses it) without opening the lens. */
function PlayButton({ name }: { name: string }) {
  const [on, setOn] = useState(false);
  const { ref: coPlayRef } = useCopresenceTarget("ui:studio.lens-play", "Play");
  return (
    <button ref={coPlayRef} type="button" className="lens-play lens-glass lens-ink ds-blur-background ds-elevated-blurred"
      aria-label={`${on ? "Pause" : "Play"} ${name}`} aria-pressed={on}
      onClick={(e) => {
        const a = e.currentTarget.parentElement?.querySelector("audio");
        if (!a) return;
        if (a.paused) {
          void a.play().then(() => setOn(true), () => setOn(false));
          a.onended = () => setOn(false);
        } else {
          a.pause();
          setOn(false);
        }
      }}>
      {on ? <Pause aria-hidden="true" /> : <Play aria-hidden="true" />}
    </button>
  );
}

/** The frame's shape for the item a node shows: the item's stored pixels until its
 *  own pixels are measured (onRatio), then those — keyed by the item, so a new take
 *  starts from its own stored shape. */
export function useFrame(item: MadeItem | null | undefined, medium: LensMedium | null) {
  const [seen, setSeen] = useState<{ id: string; r: number } | null>(null);
  const id = item?.id ?? null;
  const ratio = !item ? 1 : seen && seen.id === id ? seen.r : ratioOf(item, medium);
  const onRatio = useCallback((r: number) => {
    if (id) setSeen((cur) => (cur && cur.id === id && Math.abs(cur.r - r) < 1e-3 ? cur : { id, r }));
  }, [id]);
  return { ratio, onRatio };
}

/** A Made item by id — the same cache entry every Studio node reads. */
export function useItem(id: string | null | undefined) {
  return useQuery({
    queryKey: ["made", "item", id],
    queryFn: () => madeApi.get(id!),
    enabled: !!id,
    retry: false,
  });
}

/** The asset a node shows now: a step's chosen take (its first result), an
 *  input's item, a Thing's picture — null for words. */
export function assetOf(node: StudioNode, view: NodeView | undefined): string | null {
  if (node.kind === "input") return node.asset?.id ?? null;
  if (node.kind === "thing") return node.thing?.asset?.id ?? null;
  if (node.kind === "module") {
    const chosen = madeTakes(view).find((t) => t.id === view?.chosen);
    return chosen?.asset_ids[0] ?? node.result?.asset ?? null;
  }
  return null;
}

/** What a node shows now, for the rail of a step it feeds. */
export function useNodeMedium(node: StudioNode | undefined, view: NodeView | undefined, palette: readonly PaletteEntry[]) {
  const id = node ? assetOf(node, view) : null;
  const item = useItem(id);
  const words = node?.kind === "prompt" ? node.text ?? "" : node?.kind === "thing" && !node.thing?.asset ? node.thing?.text ?? "" : null;
  const medium = words !== null ? "words" : mediumOf(item.data, node ? outputOf(palette, node) : null);
  return { item: item.data ?? null, words, medium };
}

/** A rail thumbnail: what the wired node shows now (a picture, a clip's frame, "Aa" for words). */
export function SourceThumb({ item, words, medium }: { item: MadeItem | null; words: string | null; medium: LensMedium | null }) {
  if (words !== null) return <span className="type-label">Aa</span>;
  if (!item || !medium) return null;
  if (medium === "picture" || medium === "clip" || medium === "mask" || medium === "depth") {
    return <img src={madeApi.thumbUrl(item, 256)} alt="" draggable={false} />;
  }
  if (medium === "3d" && item.made_from?.kind === "picture") return <img src={madeApi.thumbUrl(item.made_from, 256)} alt="" draggable={false} />;
  return <>{MEDIUM_ICON[medium]}</>;
}
