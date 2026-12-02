// SPDX-License-Identifier: Apache-2.0
/**
 * Hand a conversation over from a tool-less surface into a real chat session.
 *
 * okuro has two chat boxes that cannot call a tool: the PulseChat sidebar
 * overlay (``/api/chat`` — memory-grounded, deliberately "you have no tools")
 * and Studio Text (``/api/studio/text/chat`` — a local-model test box). Both
 * used to be dead ends: the moment the answer needed a tool, the user retyped
 * everything somewhere else.
 *
 * This builds the seed those surfaces pass to ``/work/chat`` in router location
 * state. It does NOT change what either surface does on its own — each keeps
 * its own behaviour and its own speed; the hand-over is an extra door.
 *
 * THE SEED IS A PROMPT, NOT A TRANSCRIPT IMPORT. The new session is a fresh
 * agent with its own context; pasting an unbounded history into its first
 * message would spend that context on something the user can restate in a
 * line. So: the recent turns, capped, ending in the question to answer.
 */

export interface HandoverTurn {
  role: "user" | "assistant";
  text: string;
}

export interface ChatHandover {
  prompt: string;
  provider?: string;
  model?: string;
}

/** Turns to carry over — enough for the thread to make sense, not a log. */
const MAX_TURNS = 6;
/** Hard cap on the seed. A first message is a question, not a corpus. */
const MAX_CHARS = 2000;

function clean(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

export function buildChatHandover(
  turns: HandoverTurn[],
  opts: { provider?: string; model?: string; source?: string } = {},
): ChatHandover {
  const recent = turns.filter((t) => clean(t.text)).slice(-MAX_TURNS);
  const lastUser = [...recent].reverse().find((t) => t.role === "user");

  if (recent.length === 0) {
    return { prompt: "", provider: opts.provider, model: opts.model };
  }

  const where = opts.source ? ` in ${opts.source}` : "";
  const lines = [
    `Continuing a conversation${where}. What was said so far:`,
    "",
    ...recent.map((t) => `${t.role === "user" ? "Me" : "okuro"}: ${clean(t.text)}`),
    "",
    lastUser
      ? `Pick it up from there — you have your tools here, so answer it properly: ${clean(lastUser.text)}`
      : "Pick it up from there — you have your tools here.",
  ];

  let prompt = lines.join("\n");
  if (prompt.length > MAX_CHARS) {
    // Trim from the OLD end: the newest turns are the ones being continued.
    const head = lines[0] + "\n\n…earlier turns omitted…\n";
    const tail = lines.slice(1).join("\n").slice(-(MAX_CHARS - head.length));
    prompt = head + tail;
  }

  return { prompt, provider: opts.provider, model: opts.model };
}
