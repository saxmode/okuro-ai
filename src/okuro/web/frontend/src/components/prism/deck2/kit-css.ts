// <!-- AGENT_HEADER
// role: code
// purpose: okuro·prism deck v2 — pure CSS text transforms for the deck shadow
//   root, kept apart from kit-assets.ts so they are testable without the @kit
//   raw imports. rootToHost moves the kit's document-root selectors onto the
//   shadow host; deckThemeCss turns a deck's baked kit theme into the host
//   block that paints its content.
// index: rootToHost | deckThemeCss
// AGENT_HEADER_END -->

/**
 * Rewrite `:root` / `body` / `html` selectors to `:host` so the kit's token and
 * theme cascade (authored for the light DOM document root) applies inside a
 * shadow root. Deterministic, load-time only — the kit files on disk are never
 * edited.
 *
 * `:root[data-x="y"]` becomes `:host([data-x="y"])`. The argument of `:host()`
 * is a compound SELECTOR, so the attribute brackets stay. Dropping them (the
 * form this used to emit, `:host(data-x="y")`) is an invalid selector: the
 * browser discards the whole rule, and every themed block in the kit silently
 * fell back to the bare `:host` default.
 */
export function rootToHost(css: string): string {
  return css
    .replace(/:root((?:\[[^\]]+\])+)/g, ":host($1)")
    .replace(/:root\b/g, ":host")
    .replace(/^\s*body\s*\{/gm, ":host {")
    .replace(/^\s*html\s*\{/gm, ":host {");
}

const TOKEN_NAME = /^--[a-z0-9-]+$/;
/** A value may not close the block it sits in or open markup. */
const UNSAFE_VALUE = /[{};<]/;

/**
 * A deck's baked kit theme (DeckDoc.theme, resolved server-side by
 * prism/theme.py `deck_paint`) as ONE `:host{}` block. Placed after the kit
 * sheets, it wins over the default `theme.css` by source order — the same
 * position the measure browser gives it, so the deck is shown in the paint it
 * was measured in. A deck with no theme gets "" and renders the default sheet.
 *
 * Names and values are checked rather than trusted: the DeckDoc is stored
 * JSON, and a value carrying `}` would end the block and write rules of its
 * own into the shadow root.
 */
export function deckThemeCss(theme: Record<string, string> | undefined): string {
  if (!theme) return "";
  const decls = Object.entries(theme)
    .filter(([name, value]) => TOKEN_NAME.test(name) && typeof value === "string" && !UNSAFE_VALUE.test(value))
    .map(([name, value]) => `${name}: ${value};`);
  return decls.length ? `:host { ${decls.join(" ")} }` : "";
}
