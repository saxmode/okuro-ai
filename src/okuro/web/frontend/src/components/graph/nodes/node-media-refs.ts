// <!-- AGENT_HEADER
// role: code
// purpose: okuro-flow node media REFS — the pure half of node-media.tsx: read
//   node.data.icon / node.data.images, sign an image URL, fetch + cache an
//   icon as a data: URI. No components (React fast refresh wants them apart).
// index: NodeImageRef | nodeIcon | nodeImages | imageSrc | iconUri | primeIcon | knownIconUri
// AGENT_HEADER_END -->
import { api } from "@/lib/api";
import { tokenizeApiSrc } from "@/lib/slides-api";

export interface NodeImageRef {
  id: string;
  caption?: string;
}

const IMAGE_ID = /^[0-9a-f]{16}$/;

/** The icon id a node carries, or null. */
export function nodeIcon(data: unknown): string | null {
  const v = (data as { icon?: unknown } | null | undefined)?.icon;
  return typeof v === "string" && v ? v : null;
}

/** The screenshot refs a node carries (malformed entries dropped). */
export function nodeImages(data: unknown): NodeImageRef[] {
  const v = (data as { images?: unknown } | null | undefined)?.images;
  if (!Array.isArray(v)) return [];
  return v.filter(
    (i): i is NodeImageRef => !!i && typeof i === "object" && typeof (i as NodeImageRef).id === "string" && IMAGE_ID.test((i as NodeImageRef).id),
  );
}

/** <img src> for an image ref — bearer-tokenised, since an <img> cannot send a header. */
export function imageSrc(id: string): string {
  const raw = `/api/artifact-images/${encodeURIComponent(id)}`;
  return tokenizeApiSrc(raw) ?? raw;
}

// ---- icons: id -> data: URI, fetched once per page ----
const ICONS = new Map<string, Promise<string | null>>();
const RESOLVED = new Map<string, string | null>();

function svgDataUri(svg: string): string {
  return `data:image/svg+xml;utf8,${encodeURIComponent(svg)}`;
}

/** Seed the cache from an SVG already in hand (the picker's search results). */
export function primeIcon(id: string, svg: string | null | undefined): void {
  if (!svg || RESOLVED.has(id)) return;
  const uri = svgDataUri(svg);
  RESOLVED.set(id, uri);
  ICONS.set(id, Promise.resolve(uri));
}

/** The icon as a data: URI (null when the library has no such id). */
/** The icon's data: URI if this page already has it (undefined = not yet). */
export function knownIconUri(id: string): string | null | undefined {
  return RESOLVED.get(id);
}

export function iconUri(id: string): Promise<string | null> {
  let p = ICONS.get(id);
  if (!p) {
    p = api<{ data_uri?: string; error?: string }>(`/api/assets/icons/${encodeURIComponent(id)}?format=base64`)
      .then((r) => r.data_uri || null)
      .catch(() => null)
      .then((uri) => {
        RESOLVED.set(id, uri);
        return uri;
      });
    ICONS.set(id, p);
  }
  return p;
}
