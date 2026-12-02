// SPDX-License-Identifier: Apache-2.0
/**
 * HOW A FILE IS NAMED AND GROUPED ON THE FILES LIST (owner, 2026-11-21,
 * Corpora · Files option A "grouped by source").
 *
 * FROM THE ROW'S FIELDS, NEVER FROM ITS TITLE. Corpus ingest used to store
 * `<source>/<folder> — <filename>` as the title, and this module cut it back
 * apart (a path prefix, a project prefix, a tag, an extension, a year_author
 * filename) to show something readable — a guess at a title, repeated on
 * every render (todo a82de6e2). The title is now named at ingest from what the
 * file carries (okuro.files.extract.document_title), so the list shows it as
 * stored; rows ingested before that are listed by `python -m okuro.files.retitle`
 * for the owner to apply.
 *
 *   group  — the corpus page or folder it came from (`corpus.title`), else its project
 *   name   — `title`
 *   byline — the discovered source's first author and year, else the
 *            `<year>_<author>_…` filename convention of the owner's corpora
 */
import type { FileRow } from "@/lib/files-api";

const EXTENSION = /\.[A-Za-z0-9]{1,5}$/;
/** `2026_narayandas_…` / `2026-09_arxiv_…` — a year and an author or venue. */
const YEAR_AUTHOR = /^(\d{4}(?:-\d{2})?)_([A-Za-z]+)_(.+)$/;

const projectName = (f: Pick<FileRow, "project">) => (f.project ?? "").replace(/^default__/, "");

/** The group a file belongs to: the corpus page or folder it came from, its project, or "no project". */
export function sourceOf(f: Pick<FileRow, "project" | "corpus">): string {
  return f.corpus?.title || projectName(f) || "no project";
}

/** The row title — the file's own, as stored. */
export function displayName(f: Pick<FileRow, "title">): string {
  return f.title;
}

const capital = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

/** `Narayandas 2026` / `arXiv 2026-09` when the source or the filename names them, else null. */
export function bylineOf(f: Pick<FileRow, "filename" | "file_source">): string | null {
  const src = f.file_source;
  const first = src?.authors?.[0]?.trim();
  if (first && src?.year) return `${first.split(/\s+/).pop()} ${src.year}`;
  const m = YEAR_AUTHOR.exec((f.filename ?? "").replace(EXTENSION, ""));
  const [, year, author] = m ?? [];
  if (!year || !author) return null;
  return `${author.toLowerCase() === "arxiv" ? "arXiv" : capital(author)} ${year}`;
}

export interface SourceGroup {
  source: string;
  files: FileRow[];
}

/** Files by source, the source with the newest file first; order inside kept. */
export function groupBySource(files: FileRow[]): SourceGroup[] {
  const groups = new Map<string, FileRow[]>();
  for (const f of files) {
    const key = sourceOf(f);
    const list = groups.get(key);
    if (list) list.push(f);
    else groups.set(key, [f]);
  }
  const newest = (g: FileRow[]) => g.reduce((a, f) => (f.created_at > a ? f.created_at : a), "");
  return [...groups.entries()]
    .map(([source, fs]) => ({ source, files: fs }))
    .sort((a, b) => newest(b.files).localeCompare(newest(a.files)));
}
