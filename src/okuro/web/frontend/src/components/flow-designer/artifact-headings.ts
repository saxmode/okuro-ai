// <!-- AGENT_HEADER
// role: code
// purpose: The heading-slug rule of the okuro-flow reader — the same rule as
//   flow_designer/links.py parse_headings (anchors are resolved there), pinned
//   by heading-slug-cases.json which both test suites read. Plus the remark
//   plugin that stamps the ids, and a node's anchor parsed into its parts.
// index: slugifyHeading | remarkHeadingIds | remarkBlockIds | sameTitle
//   | remarkDropLeadingTitle | parseAnchor | sections
// AGENT_HEADER_END -->

/** One heading's base slug (before de-duplication). */
export function slugifyHeading(text: string): string {
  const s = (text || "")
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9\s-]/g, "")
    .replace(/\s+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-+|-+$/g, "");
  return s || "section";
}

interface MdNode {
  type: string;
  value?: string;
  alt?: string | null;
  depth?: number;
  children?: MdNode[];
  data?: { hProperties?: Record<string, unknown> };
  position?: { start: { line: number } };
}

/** The text a heading renders as: text and inline code, an image's alt;
 *  inline HTML tags are not text (links.py strips them the same way). */
function mdText(node: MdNode): string {
  if (node.type === "text" || node.type === "inlineCode") return node.value ?? "";
  if (node.type === "image") return node.alt ?? "";
  if (node.type === "html") return "";
  return (node.children ?? []).map(mdText).join("");
}

function walk(node: MdNode, visit: (n: MdNode) => void): void {
  visit(node);
  for (const c of node.children ?? []) walk(c, visit);
}

/**
 * remark plugin: every heading gets `data-slug` (and an `id` prefixed per
 * document, so two readers on one page cannot collide), de-duplicated in
 * document order — `-1`, `-2` … like GitHub. Pure per run: the counter lives
 * in the transformer call, so a re-render (or StrictMode's double render)
 * produces the same ids.
 */
export function remarkHeadingIds(options: { prefix?: string } = {}) {
  const prefix = options.prefix ?? "";
  return (tree: MdNode) => {
    const seen = new Map<string, number>();
    walk(tree, (n) => {
      if (n.type !== "heading") return;
      const base = slugifyHeading(mdText(n));
      const k = seen.get(base) ?? 0;
      seen.set(base, k + 1);
      const slug = k === 0 ? base : `${base}-${k}`;
      n.data = n.data ?? {};
      n.data.hProperties = { ...(n.data.hProperties ?? {}), id: prefix + slug, "data-slug": slug };
    });
  };
}

const BLOCK_NODE: Record<string, string> = { row: "tableRow", item: "listItem", p: "paragraph" };

/**
 * remark plugin: every anchorable block (table row, list item, paragraph) the
 * BACKEND listed gets `data-block` = its ref ("<slug>/row:p07") and an id. The
 * backend is the one parser (links.py parse_blocks): a block is found here by
 * the markdown node of its kind that STARTS on its line, so the reader can
 * never key a row differently from the anchor resolver.
 */
export function remarkBlockIds(options: { blocks?: readonly { ref: string; kind: string; line: number }[]; prefix?: string } = {}) {
  const prefix = options.prefix ?? "";
  const at = new Map<string, string>();
  for (const b of options.blocks ?? []) at.set(`${BLOCK_NODE[b.kind] ?? b.kind}@${b.line + 1}`, b.ref);
  return (tree: MdNode) => {
    if (!at.size) return;
    walk(tree, (n) => {
      const line = n.position?.start.line;
      if (line === undefined) return;
      const ref = at.get(`${n.type}@${line}`);
      if (!ref) return;
      n.data = n.data ?? {};
      n.data.hProperties = { ...(n.data.hProperties ?? {}), id: `${prefix}b-${ref}`, "data-block": ref };
    });
  };
}

/** Letters and digits only, case-folded — how two titles are compared. */
function titleKey(s: string): string {
  return (s || "").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");
}

/** True when a heading says what the title says: the same words, or one of
 *  the two is the other plus a suffix (the title's "(2026-11-12)"). */
export function sameTitle(heading: string, title: string): boolean {
  const a = titleKey(heading);
  const t = titleKey(title);
  if (a.length < 6 || t.length < 6) return a === t && a.length > 0;
  return a === t || t.startsWith(a) || a.startsWith(t);
}

/**
 * remark plugin: a document whose FIRST block is an H1 saying the artifact's
 * title (already shown in the reader's masthead) does not draw it twice. The
 * heading stays in the tree as an empty marker (`data-title-dup`), so its id
 * and slug — and any node anchored to it — still resolve. Run after
 * remarkHeadingIds so the slug is the one the backend computes.
 */
export function remarkDropLeadingTitle(options: { title?: string } = {}) {
  const title = options.title ?? "";
  return (tree: MdNode) => {
    if (!title) return;
    const first = (tree.children ?? []).find((n) => n.type !== "html" || (n.value ?? "").trim() !== "");
    if (!first || first.type !== "heading" || first.depth !== 1 || !sameTitle(mdText(first), title)) return;
    first.data = first.data ?? {};
    first.data.hProperties = { ...(first.data.hProperties ?? {}), "data-title-dup": "" };
  };
}

/** A node's anchor split, or null when absent/malformed:
 *  `<artifact id>#<slug>` or `<artifact id>#<slug>/<row|item|p>:<key>` (a block). */
export function parseAnchor(anchor: unknown): { artifact: string; slug: string; block?: string } | null {
  if (typeof anchor !== "string") return null;
  const m = /^([0-9a-f-]{36})#([a-z0-9-]+)(?:\/((?:row|item|p):[a-z0-9][a-z0-9.-]*))?$/.exec(anchor);
  if (!m) return null;
  return m[3] ? { artifact: m[1]!, slug: m[2]!, block: m[3] } : { artifact: m[1]!, slug: m[2]! };
}

/** "<slug>/<block>" — a block's ref, the key the reader stamps. */
export const blockRef = (slug: string, block: string) => `${slug}/${block}`;

export interface HeadingRef {
  level: number;
  text: string;
  slug: string;
}

/** For each heading, the slugs of its whole SECTION (itself and every heading
 *  below it until one of the same or a higher level). A heading highlights the
 *  nodes anchored anywhere inside its section. */
export function sections(headings: readonly HeadingRef[]): Map<string, string[]> {
  const out = new Map<string, string[]>();
  headings.forEach((h, i) => {
    const slugs = [h.slug];
    for (let j = i + 1; j < headings.length && headings[j]!.level > h.level; j += 1) slugs.push(headings[j]!.slug);
    out.set(h.slug, slugs);
  });
  return out;
}
