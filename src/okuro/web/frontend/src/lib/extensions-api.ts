// <!-- AGENT_HEADER
// role: code
// purpose: API client for okuro extensions' PRODUCE contributions
//   (GET /api/extensions/ui, okuro.extensions.web): header switches, a
//   banner, Made card actions, panels (a side panel showing a view the
//   extension serves: headings, text, forms, tables, buttons) and links
//   under a failure reason that matches an extension's pattern. Generic
//   data — every word comes from the installed extension; with none
//   installed every list is empty and the page shows nothing extra.
// index: ExtSwitch | ExtBanner | ExtItemAction | ExtPanel | ExtReasonLink | ExtView
//   | ExtBlock | ExtField | ExtColumn | ExtRow | ExtButton | ExtensionsUi | extensionsApi
//   | fillPath | reasonValues | withParam
// AGENT_HEADER_END -->
import { api } from "./api";

export interface ExtSwitch {
  id: string;
  label: string;
  on: boolean;
  /** what the switch says while on (default: label) */
  on_label?: string;
  /** turning it on asks for a password (sent once to `unlock`) */
  needs_password?: boolean;
  /** shown instead of the password field when nothing can unlock yet */
  not_set_hint?: string | null;
  title?: string;
  description?: string;
  unlock: string;
  lock: string;
}

export interface ExtBanner {
  text: string;
}

export interface ExtCall {
  path: string;
  body?: unknown;
}

export interface ExtItemAction {
  id: string;
  label: string;
  title: string;
  description?: string;
  /** one button each in the confirm dialog; each runs its calls in order */
  choices: { label: string; calls: ExtCall[]; needs_model?: boolean }[];
  /** a whole Made folder dropped on the action: this call (`{folder}` = its
   *  id) moves it, its subfolders and its results at once, in place of the
   *  per-result `{id}` calls; a choice's `{model}` calls still run per model */
  folder_path?: string;
}

/** A header button that opens a side panel showing the view at GET `path`. */
export interface ExtPanel {
  id: string;
  label: string;
  title?: string;
  path: string;
}

/** Under a failure reason whose text matches `match` (its first group is the
 *  value): a link opening panel `panel` with `?{param}=` the values of the
 *  reasons it stands under. `label_many` may say `{n}`. */
export interface ExtReasonLink {
  id: string;
  match: string;
  label: string;
  label_many?: string;
  panel: string;
  param?: string;
}

/** A button in a panel: POSTs `body` to `path` (asking `confirm` first), or
 *  shows the view at `open` instead. The panel then reads its view again. */
export interface ExtButton {
  label: string;
  path?: string;
  open?: string;
  body?: unknown;
  confirm?: string;
  variant?: "default" | "outline";
}

export interface ExtField {
  name: string;
  label: string;
  type: "text" | "textarea" | "number" | "select";
  value?: string | number | null;
  options?: { value: string; label: string }[];
  placeholder?: string;
  min?: number;
  max?: number;
  step?: number;
}

export interface ExtColumn {
  key: string;
  label: string;
  numeric?: boolean;
}

export type ExtTone = "good" | "bad" | "muted";

export interface ExtRow {
  id: string;
  cells: Record<string, string | number | null | undefined>;
  tones?: Record<string, ExtTone>;
  buttons?: ExtButton[];
}

export type ExtBlock =
  | { kind: "heading"; text: string }
  | { kind: "text"; text: string; tone?: "muted" | "warning" }
  /** submit POSTs `{...submit.body, ...the field values}` to `submit.path` */
  | { kind: "form"; id: string; fields: ExtField[]; submit: ExtButton }
  | { kind: "table"; columns: ExtColumn[]; rows: ExtRow[]; empty?: string }
  | { kind: "buttons"; buttons: ExtButton[] };

/** What a panel shows: read again every `refresh_s` seconds while set. */
export interface ExtView {
  title?: string;
  blocks: ExtBlock[];
  refresh_s?: number | null;
}

export interface ExtensionsUi {
  switches: ExtSwitch[];
  banner: ExtBanner | null;
  item_actions: ExtItemAction[];
  panels?: ExtPanel[];
  reason_links?: ExtReasonLink[];
  /** the word for rows okuro hides elsewhere, where they are listed (else null) */
  hidden_label?: string | null;
  /** the isolated scope this request ran in ("none" = normal okuro) — lib/isolation-scope */
  scope?: string | null;
}

/** `{id}` / `{model}` / `{folder}` in an action's path, URL-encoded. */
export function fillPath(
  path: string, vals: { id: string; model?: string | null; folder?: string | null },
): string {
  return path
    .replace("{id}", encodeURIComponent(vals.id))
    .replace("{model}", encodeURIComponent(vals.model ?? ""))
    .replace("{folder}", encodeURIComponent(vals.folder ?? ""));
}

/** The values `link` finds in `texts` (each text's first match), each once,
 *  in order. A pattern that does not compile finds nothing. */
export function reasonValues(link: ExtReasonLink, texts: readonly (string | null | undefined)[]): string[] {
  let rx: RegExp;
  try {
    rx = new RegExp(link.match);
  } catch {
    return [];
  }
  const out: string[] = [];
  for (const t of texts) {
    const m = t ? rx.exec(t) : null;
    const v = m?.[1] ?? null;
    if (v && !out.includes(v)) out.push(v);
  }
  return out;
}

/** `path` with `?{param}=` the values (comma-joined, URL-encoded) added. */
export function withParam(path: string, param: string | undefined, values: readonly string[]): string {
  if (!values.length) return path;
  const sep = path.includes("?") ? "&" : "?";
  return `${path}${sep}${encodeURIComponent(param || "ids")}=${values.map(encodeURIComponent).join(",")}`;
}

export const extensionsApi = {
  ui: () => api<ExtensionsUi>("/api/extensions/ui"),
  view: (path: string) => api<ExtView>(path),
  post: (path: string, body?: unknown) =>
    api<unknown>(path, { method: "POST", ...(body !== undefined ? { body: JSON.stringify(body) } : {}) }),
};
