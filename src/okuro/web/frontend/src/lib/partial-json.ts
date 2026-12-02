// SPDX-License-Identifier: Apache-2.0
/**
 * A TOLERANT READER FOR JSON THAT IS STILL BEING WRITTEN.
 *
 * A tool call's arguments reach the browser as fragments while the model
 * writes them (`tool_input_delta`, server `bridge/streaming/claude.py`). The
 * accumulated text is a PREFIX of a JSON document: `{"title": "Probe", "body":
 * "Rivers carry f`. This reads such a prefix into the best value it can stand
 * behind:
 *
 *   - a string still being written is KEPT as far as it goes — a note's body
 *     grows character by character; an escape cut in half (`\`, `\u00`) and a
 *     lone high surrogate are held back until the rest arrives;
 *   - an object still being written is kept with the members it has; a key
 *     whose value has not started is left out;
 *   - an ARRAY keeps COMPLETE elements only — a flow's `nodes[]` grows one
 *     whole node at a time, never a half-written one;
 *   - a number or literal cut mid-token (`12`, `tru`) is left out: `12` may
 *     become `1234`.
 *
 * `openPath` names the value still being written (`["body"]`, `["nodes"]`),
 * so a caller can tell a finished `name` from one that is still growing.
 * Never throws: text that is not JSON yields what came before the fault.
 */

export type JsonPath = (string | number)[];

export interface PartialJson {
  /** The best value of the prefix; undefined when nothing is readable yet. */
  value: unknown;
  /** True when the text is one complete JSON value. */
  complete: boolean;
  /** Path of the value still being written; null when complete. */
  openPath: JsonPath | null;
}

interface Step {
  value: unknown;
  /** False when the text ran out (or broke) inside this value. */
  done: boolean;
  /** Present when the value was cut off: the deepest open path inside it. */
  open?: JsonPath;
}

const WS = new Set([" ", "\t", "\n", "\r"]);

export function parsePartialJson(text: string): PartialJson {
  let i = 0;

  const skip = () => {
    while (i < text.length && WS.has(text[i]!)) i += 1;
  };

  const parseString = (): Step => {
    // text[i] === '"'
    i += 1;
    let out = "";
    while (i < text.length) {
      const ch = text[i]!;
      if (ch === '"') {
        i += 1;
        return { value: out, done: true };
      }
      if (ch === "\\") {
        const next = text[i + 1];
        if (next === undefined) break; // escape cut in half
        if (next === "u") {
          const hex = text.slice(i + 2, i + 6);
          if (hex.length < 4) break;
          if (!/^[0-9a-fA-F]{4}$/.test(hex)) return { value: out, done: false };
          const code = parseInt(hex, 16);
          // A high surrogate waits for its pair: half an emoji is garbage.
          if (code >= 0xd800 && code <= 0xdbff) {
            const low = text.slice(i + 6, i + 12);
            if (low.length < 6) break;
            const m = /^\\u([0-9a-fA-F]{4})$/.exec(low);
            if (m) {
              out += String.fromCharCode(code, parseInt(m[1]!, 16));
              i += 12;
              continue;
            }
          }
          out += String.fromCharCode(code);
          i += 6;
          continue;
        }
        const map: Record<string, string> = {
          '"': '"', "\\": "\\", "/": "/", b: "\b", f: "\f", n: "\n", r: "\r", t: "\t",
        };
        out += map[next] ?? next;
        i += 2;
        continue;
      }
      out += ch;
      i += 1;
    }
    // Ran out inside the string. A raw high surrogate at the very end is the
    // first half of a pair that has not arrived.
    const last = out.charCodeAt(out.length - 1);
    if (last >= 0xd800 && last <= 0xdbff) out = out.slice(0, -1);
    return { value: out, done: false, open: [] };
  };

  const parseLiteral = (): Step => {
    const start = i;
    while (i < text.length && /[-+0-9.eEa-z]/.test(text[i]!)) i += 1;
    const token = text.slice(start, i);
    if (i >= text.length) return { value: undefined, done: false, open: [] };
    if (token === "true") return { value: true, done: true };
    if (token === "false") return { value: false, done: true };
    if (token === "null") return { value: null, done: true };
    const n = Number(token);
    if (token !== "" && Number.isFinite(n)) return { value: n, done: true };
    return { value: undefined, done: false };
  };

  const parseArray = (): Step => {
    i += 1; // [
    const out: unknown[] = [];
    for (;;) {
      skip();
      if (i >= text.length) return { value: out, done: false, open: [] };
      if (text[i] === "]") {
        i += 1;
        return { value: out, done: true };
      }
      const el = parseValue();
      if (!el.done) {
        // Half an element is no element: the array shows whole items only.
        return { value: out, done: false, open: [] };
      }
      out.push(el.value);
      skip();
      if (i >= text.length) return { value: out, done: false, open: [] };
      if (text[i] === ",") {
        i += 1;
        continue;
      }
      if (text[i] === "]") {
        i += 1;
        return { value: out, done: true };
      }
      return { value: out, done: false }; // malformed
    }
  };

  const parseObject = (): Step => {
    i += 1; // {
    const out: Record<string, unknown> = {};
    for (;;) {
      skip();
      if (i >= text.length) return { value: out, done: false, open: [] };
      if (text[i] === "}") {
        i += 1;
        return { value: out, done: true };
      }
      if (text[i] !== '"') return { value: out, done: false };
      const key = parseString();
      if (!key.done) return { value: out, done: false, open: [] };
      skip();
      if (i >= text.length) return { value: out, done: false, open: [] };
      if (text[i] !== ":") return { value: out, done: false };
      i += 1;
      skip();
      if (i >= text.length) return { value: out, done: false, open: [] };
      const k = key.value as string;
      const val = parseValue();
      if (!val.done) {
        // A string, object or array in progress shows what it has so far.
        if (val.value !== undefined) out[k] = val.value;
        return { value: out, done: false, open: val.open ? [k, ...val.open] : undefined };
      }
      out[k] = val.value;
      skip();
      if (i >= text.length) return { value: out, done: false, open: [] };
      if (text[i] === ",") {
        i += 1;
        continue;
      }
      if (text[i] === "}") {
        i += 1;
        return { value: out, done: true };
      }
      return { value: out, done: false }; // malformed
    }
  };

  function parseValue(): Step {
    skip();
    if (i >= text.length) return { value: undefined, done: false, open: [] };
    const ch = text[i];
    if (ch === "{") return parseObject();
    if (ch === "[") return parseArray();
    if (ch === '"') return parseString();
    return parseLiteral();
  }

  try {
    const top = parseValue();
    skip();
    const complete = top.done && i === text.length;
    return {
      value: top.value,
      complete,
      openPath: complete ? null : (top.open ?? []),
    };
  } catch {
    return { value: undefined, complete: false, openPath: [] };
  }
}

/** True when the value at `path` is finished (present and not being written). */
export function isSettled(parsed: PartialJson, ...path: JsonPath): boolean {
  let v: unknown = parsed.value;
  for (const k of path) {
    if (!v || typeof v !== "object") return false;
    v = (v as Record<string | number, unknown>)[k];
  }
  if (v === undefined) return false;
  const open = parsed.openPath;
  if (!open) return true;
  // Still open when the open path runs through (or into) this value.
  return !path.every((k, idx) => open[idx] === k);
}
