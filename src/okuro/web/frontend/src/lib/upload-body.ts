/**
 * EVERY FILE OKURO UPLOADS LEAVES AS BYTES IN MEMORY, NEVER AS A DISK-BACKED
 * `File` (2026-11-15, Make image upload 422).
 *
 * WebKit (Safari 26.5–26.7 on macOS / iOS / iPadOS, and every iPad/iPhone
 * browser — they are all WebKit) sends a multipart POST whose `File` entries
 * are disk-backed with `Content-Length: 0` and no body at all: WebKit bugs
 * 319985 / 319396 / 320904, fixed upstream 2026-10-10. The server then sees an
 * empty form and FastAPI answers "file: Field required" (422). The reports'
 * own workaround: hand the network a copy of the bytes (`arrayBuffer()`), or a
 * `slice()` — a new Blob, not the picker's file.
 *
 * `detachFiles(form)` is that copy, for a whole FormData: every File / Blob
 * entry becomes a fresh in-memory File with the same name and type; text
 * entries are kept as they are. Above `IN_MEMORY_MAX` (a phone video) the
 * entry is a `slice()` instead, so a 2 GB upload never sits in memory twice.
 *
 * ONE SEAM: `api()` and `uploadForm()` call it for every FormData body, and
 * the few senders that build their own request (taskApi create / continue,
 * speech-to-text, the LinkedIn import) call it before they send.
 * tests: src/lib/upload-body.test.ts pins both the copy and that no FormData
 * in src/ reaches the network without it.
 */

/** Largest entry copied into memory; above it the entry is a slice. */
export const IN_MEMORY_MAX = 256 * 1024 * 1024;

function nameOf(v: Blob): string {
  return typeof File !== "undefined" && v instanceof File ? v.name : "blob";
}

/** One File / Blob as an in-memory File (a slice above IN_MEMORY_MAX). */
export async function detachFile(v: Blob): Promise<File> {
  const name = nameOf(v);
  const type = v.type;
  const lastModified =
    typeof File !== "undefined" && v instanceof File ? v.lastModified : Date.now();
  const part: BlobPart = v.size <= IN_MEMORY_MAX ? await v.arrayBuffer() : v.slice(0, v.size, type);
  return new File([part], name, { type, lastModified });
}

/** A FormData whose File / Blob entries are in-memory copies (see above). */
export async function detachFiles(form: FormData): Promise<FormData> {
  const out = new FormData();
  for (const [key, value] of form.entries()) {
    if (typeof value === "string") out.append(key, value);
    else {
      const f = await detachFile(value);
      out.append(key, f, f.name);
    }
  }
  return out;
}
