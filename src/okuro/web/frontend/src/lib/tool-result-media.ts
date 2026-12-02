// SPDX-License-Identifier: Apache-2.0
/**
 * Pull renderable images out of a tool result.
 *
 * WHY THIS EXISTS. okuro's own tools make pictures — ``illustrate`` composes
 * an on-brand SVG or raster, Studio generation renders through ComfyUI — and
 * a tool card that prints `{"asset_id": "3f2a…"}` has told the user nothing.
 * The bytes are already reachable over routes the app uses elsewhere; all
 * that was missing was recognising an image when one comes back.
 *
 * THREE SHAPES, THREE ROUTES, AND NO NEW SERVER SURFACE — which is the point.
 * Nothing here can reach a file the browser could not already ask for:
 *
 *   1. ``asset_id``            → /api/assets/media/{id}/file   (the asset store)
 *   2. a ``data:image/…`` URI  → rendered inline, no fetch at all
 *   3. an absolute image PATH  → /api/studio/image/{basename}
 *   4. …the same path MENTIONED IN PROSE — Studio generation answers in
 *      markdown, so its images were invisible until (3) learned to read a
 *      sentence as well as a field.
 *
 * (3) is the one worth being explicit about. The BASENAME is sent, never the
 * path, and that route resolves it inside the generation output dir and 404s
 * on anything else (`studio.py::image`, which strips directory components for
 * exactly this reason). So a path outside that dir renders nothing rather
 * than becoming a way to read arbitrary files through the API.
 *
 * Pure and synchronous: given a result value, return the images. The <img>
 * tag is the caller's.
 */
import { tokenizeApiSrc } from "@/lib/slides-api";

export interface ToolImage {
  /** Ready for `<img src>` — tokenised when it points at /api/. */
  src: string;
  alt: string;
  /** What produced it, for the caption line. */
  origin: "asset" | "data-uri" | "output-dir";
}

const IMAGE_EXT = /\.(png|jpe?g|webp|gif|svg|avif)$/i;
const DATA_URI = /^data:image\/[a-z0-9.+-]+;base64,/i;
/**
 * Absolute image paths MENTIONED INSIDE a text result.
 *
 * ``comfy_generate`` — okuro's Studio generation — answers in markdown, one
 * ``- /path/to/0001.png`` line per image, not in JSON. So the whole result is
 * a single string that is neither a data URI nor a path, and the extractor
 * below found nothing: a generation reported success and showed no picture.
 * Measured against the tool's own handler (sense/mcp_tools.py, the
 * ``comfy_generate`` branch), which builds those lines by hand.
 *
 * Scanning prose is safe here BECAUSE of how (3) resolves: only the basename
 * is ever sent, and that route serves the generation output dir and 404s on
 * anything else. A path from somewhere else renders nothing, exactly as a
 * pruned asset does.
 */
const PATH_IN_TEXT = /(?:^|[\s"'(<[])(\/[^\s"'()<>[\]]+\.(?:png|jpe?g|webp|gif|svg|avif))/gi;
/** Cap what one card can render — a batch generation can return dozens. */
const MAX_IMAGES = 6;

function parseMaybeJson(value: unknown): unknown {
  if (typeof value !== "string") return value;
  const trimmed = value.trim();
  if (!trimmed.startsWith("{") && !trimmed.startsWith("[")) return value;
  try {
    return JSON.parse(trimmed);
  } catch {
    return value;
  }
}

function assetSrc(id: string): string | undefined {
  return tokenizeApiSrc(`/api/assets/media/${encodeURIComponent(id)}/file`);
}

function outputDirSrc(path: string): string | undefined {
  // Basename only. The route rejects anything not in the output dir, so a
  // path from somewhere else resolves to a 404 and the <img> stays hidden.
  const base = path.split("/").pop();
  if (!base) return undefined;
  return tokenizeApiSrc(`/api/studio/image/${encodeURIComponent(base)}`);
}

/**
 * Images a tool result carries, in the order they were found.
 *
 * ``result`` is whatever the adapter put on ``tool_call_done`` — a JSON
 * string from an MCP text block, an already-parsed object, or a list.
 */
export function extractToolImages(
  result: unknown,
  toolName?: string,
): ToolImage[] {
  const out: ToolImage[] = [];
  const seen = new Set<string>();
  const label = toolName ? `${toolName} result` : "tool result";

  const push = (src: string | undefined, origin: ToolImage["origin"]) => {
    if (!src || seen.has(src) || out.length >= MAX_IMAGES) return;
    seen.add(src);
    out.push({ src, alt: label, origin });
  };

  const walk = (node: unknown, depth: number) => {
    if (out.length >= MAX_IMAGES || depth > 6) return;
    const value = parseMaybeJson(node);

    if (typeof value === "string") {
      if (DATA_URI.test(value)) {
        push(value, "data-uri");
        return;
      }
      if (value.startsWith("/") && IMAGE_EXT.test(value)) {
        push(outputDirSrc(value), "output-dir");
        return;
      }
      // A result that is PROSE may still name the files it made — Studio
      // generation's is a markdown list of them.
      PATH_IN_TEXT.lastIndex = 0;
      for (
        let m = PATH_IN_TEXT.exec(value);
        m !== null && out.length < MAX_IMAGES;
        m = PATH_IN_TEXT.exec(value)
      ) {
        if (m[1]) push(outputDirSrc(m[1]), "output-dir");
      }
      return;
    }
    if (Array.isArray(value)) {
      for (const item of value) walk(item, depth + 1);
      return;
    }
    if (value && typeof value === "object") {
      const obj = value as Record<string, unknown>;
      // An error envelope is not a picture, whatever else it carries.
      if (typeof obj.error === "string" && obj.error) return;

      // The asset id is the durable handle okuro's media tools return
      // instead of ~100KB of base64 on the tool channel, so it goes first.
      const mime = typeof obj.mime === "string" ? obj.mime : "";
      const kind = typeof obj.kind === "string" ? obj.kind : "";
      const isImageish =
        mime.startsWith("image/") ||
        kind === "image" ||
        obj.fmt === "svg" ||
        obj.fmt === "png";
      if (typeof obj.asset_id === "string" && obj.asset_id && isImageish) {
        push(assetSrc(obj.asset_id), "asset");
      }
      for (const [key, v] of Object.entries(obj)) {
        if (key === "args" || key === "input") continue; // arguments, not output
        walk(v, depth + 1);
      }
    }
  };

  walk(result, 0);
  return out;
}
