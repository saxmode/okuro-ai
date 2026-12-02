// <!-- AGENT_HEADER
// role: code
// purpose: A Made result as Make's input (owner 2026-10-31: "choose sources
//   from Made"): which results a request can start from, and as what.
// index: madeToInput
// AGENT_HEADER_END -->
import type { MadeItem, MakeInput } from "./make-api";

/** A Made result as Make's input: a picture as a picture; a voice, a piece of
 *  music or a clip as a sound (Listen writes a clip's words down). Text and
 *  3D objects start nothing here: null. */
export function madeToInput(it: Pick<MadeItem, "id" | "kind" | "name" | "url">): MakeInput | null {
  const kind = it.kind === "picture" ? "picture"
    : it.kind === "voice" || it.kind === "music" || it.kind === "clip" ? "sound" : null;
  return kind ? { id: it.id, kind, name: it.name, url: it.url } : null;
}
