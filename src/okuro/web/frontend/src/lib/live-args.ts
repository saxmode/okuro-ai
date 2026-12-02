// SPDX-License-Identifier: Apache-2.0
/**
 * A tool card's view of arguments still being written (`tool_input_delta`):
 * the newest end stays in view, the head is cut with an ellipsis.
 */

/** How much of a growing argument text the card keeps in view. */
export const LIVE_ARGS_TAIL = 320;

/** The newest end of the arguments being written, truncated at the front. */
export function liveArgsTail(text: string): string {
  return text.length > LIVE_ARGS_TAIL ? `…${text.slice(-LIVE_ARGS_TAIL)}` : text;
}
