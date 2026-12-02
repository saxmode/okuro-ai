// <!-- AGENT_HEADER
// role: code
// purpose: The picture-in rule as Make shows it (owner 2026-11-04: "If I choose
//   an image as input, then the i2i models need to be shown"). Pure: once a
//   file is chosen, which Modules take it — in rows by what they do with a
//   picture, read from the server (`takes`, `picture_group`, `picture_groups`;
//   media/picture_in derives them from the mode registry) — which models take
//   it, and the plain lines for the ones that can't. The server refuses the same
//   request with the same reason; nothing here drops the file.
// index: Medium | mediumOf | NOUN | takesFile | knowsFiles | modelsFor | moduleRows
//   | portKnobs | cantLine | modelsCantLine | noModelLine | refusedLine | picksAmongLine
// AGENT_HEADER_END -->
import type { AbilityId, MakeAbility, MakeInput, MakeModel, PictureGroup, UserParam } from "./make-api";

/** A file's medium, in the server's words (the mode registry's inputs). */
export type Medium = "image" | "audio";

export function mediumOf(input: Pick<MakeInput, "kind"> | null | undefined): Medium | null {
  if (!input) return null;
  return input.kind === "picture" ? "image" : "audio";
}

export const NOUN: Record<Medium, string> = { image: "a picture", audio: "a sound" };

/** Does the server say what this Module takes (an older one does not)? */
export function knowsFiles(a: MakeAbility | undefined): boolean {
  return Array.isArray(a?.takes);
}

/** Does the Module take this file? A server that does not say is asked (it refuses). */
export function takesFile(a: MakeAbility | undefined, medium: Medium | null): boolean {
  if (!a || !medium || !knowsFiles(a)) return true;
  return a.takes!.includes(medium);
}

/** The models that take the file (`able`) and the ones that can't — never offered. */
export function modelsFor(models: readonly MakeModel[], medium: Medium | null):
  { able: MakeModel[]; unable: MakeModel[] } {
  if (!medium) return { able: [...models], unable: [] };
  const able = models.filter((m) => !m.takes || m.takes.includes(medium));
  return { able, unable: models.filter((m) => !able.includes(m)) };
}

export interface ModuleChoice {
  id: AbilityId;
  name: string;
  disabled: boolean;
  reason?: string;
}

export interface ModuleRow {
  id: string;
  /** what the row's Modules do with the file; null = one row of its own */
  label: string | null;
  modules: ModuleChoice[];
}

function makeOrder(list: readonly MakeAbility[]): MakeAbility[] {
  return list.filter((a) => a.placement)
    .sort((a, b) => (a.placement === b.placement ? 0 : a.placement === "main" ? -1 : 1)
      || (a.position ?? 0) - (b.position ?? 0));
}

/**
 * Once a file is chosen: the Modules that take it, in rows — a picture by the
 * server's groups in its order, a sound in one row — and the names of the
 * Modules on Make that can't. A Module that takes the file but none of whose
 * Ready models can is shown, off, saying so.
 */
export function moduleRows(abilities: readonly MakeAbility[], groups: readonly PictureGroup[],
  medium: Medium): { rows: ModuleRow[]; cannot: string[] } {
  const listed = makeOrder(abilities);
  const choice = (a: MakeAbility): ModuleChoice => {
    const models = a.runnable ? a.models ?? [] : [];
    const none = models.length > 0 && modelsFor(models, medium).able.length === 0;
    return { id: a.id, name: a.name, disabled: none, ...(none ? { reason: noModelLine(a.name, medium) } : {}) };
  };
  const takers = listed.filter((a) => knowsFiles(a) && takesFile(a, medium));
  const cannot = listed.filter((a) => knowsFiles(a) && !takesFile(a, medium)).map((a) => a.name);
  if (medium !== "image") {
    return { rows: takers.length ? [{ id: medium, label: null, modules: takers.map(choice) }] : [], cannot };
  }
  const rows: ModuleRow[] = [];
  for (const g of groups) {
    const mods = takers.filter((a) => a.picture_group?.id === g.id);
    if (mods.length) rows.push({ id: g.id, label: g.label, modules: mods.map(choice) });
  }
  const rest = takers.filter((a) => !groups.some((g) => g.id === a.picture_group?.id));
  if (rest.length) rows.push({ id: "other", label: null, modules: rest.map(choice) });
  return { rows, cannot };
}

/** A Module's knobs that belong to a port whose file the request fills
 *  (Draw's strength of its start picture): `[name, param]`. */
export function portKnobs(a: MakeAbility | undefined, filled: Record<string, unknown>):
  [string, UserParam][] {
  return Object.entries(a?.user_params ?? {}).filter(([, p]) =>
    !!p.port && filled[p.port] != null && (p.kind === "range" || p.kind === "choice"));
}

function list(names: readonly string[]): string {
  return names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

/** "Write, Speak and Compose can't use a picture." */
export function cantLine(names: readonly string[], medium: Medium): string {
  return `${list(names)} can't use ${NOUN[medium]}.`;
}

/** "2 models of Film can't use a picture, so they aren't offered." */
export function modelsCantLine(moduleName: string, n: number, medium: Medium): string {
  return n === 1
    ? `1 model of ${moduleName} can't use ${NOUN[medium]}, so it isn't offered.`
    : `${n} models of ${moduleName} can't use ${NOUN[medium]}, so they aren't offered.`;
}

/** "None of Draw's models can use a picture yet." */
export function noModelLine(moduleName: string, medium: Medium): string {
  return `None of ${moduleName}'s models can use ${NOUN[medium]} yet.`;
}

/** The chosen Module can't take the file: what the person can do. */
export function refusedLine(moduleName: string, medium: Medium): string {
  return `${moduleName} can't use ${NOUN[medium]}. Choose what to do with it above, or remove it.`;
}

/** No chip on, some models filtered out: okuro picks among the ones that can. */
export function picksAmongLine(n: number, medium: Medium): string {
  return n === 1
    ? `okuro picks the one model that can use ${NOUN[medium]}.`
    : `okuro picks one of the ${n} models that can use ${NOUN[medium]}.`;
}
