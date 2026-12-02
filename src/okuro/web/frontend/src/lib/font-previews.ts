/**
 * THE TYPEFACE PICKER'S PREVIEW FACES (todo 523a90ac).
 *
 * The picker draws every family name in its own face. The server only served
 * the faces a KIT names (`/engine.css`), so on a phone or a laptop every other
 * preview fell back to whatever the client had installed — a preview of the
 * client's fonts, not the server's.
 *
 * `/api/design-engine/fonts.css` declares every listed family's served faces
 * under a name of its own (`okuro-preview:<family>`, design_engine/emit.py
 * `preview_family`), so it can never change how the rest of the app resolves a
 * family. A browser downloads a face only for text drawn in it: opening the
 * picker fetches the families it shows, one file each.
 *
 * The sheet enumerates the machine's fonts, so it is bearer-gated like
 * `/fonts`; a `<link>` cannot send a header, so the bearer rides as `?token=`
 * (the pattern every EventSource here uses).
 */
import { getToken } from "@/lib/api";

/** Mirrors `PREVIEW_FAMILY_PREFIX` in design_engine/emit.py. */
export const PREVIEW_FAMILY_PREFIX = "okuro-preview:";

const LINK_ID = "okuro-font-previews";

/** A family's preview name — quotes and backslashes dropped, as the server does. */
export function previewFamily(family: string): string {
  return PREVIEW_FAMILY_PREFIX + family.replace(/["\\]/g, "");
}

/** Link the preview sheet once per document. Never throws: without it the
 *  previews fall back to the plain family, which is what they did before. */
export async function ensurePreviewFaces(): Promise<void> {
  if (typeof document === "undefined" || document.getElementById(LINK_ID)) return;
  let token: string;
  try {
    token = await getToken();
  } catch {
    return;
  }
  if (document.getElementById(LINK_ID)) return;
  const link = document.createElement("link");
  link.id = LINK_ID;
  link.rel = "stylesheet";
  link.href = `/api/design-engine/fonts.css?token=${encodeURIComponent(token)}`;
  document.head.appendChild(link);
}
