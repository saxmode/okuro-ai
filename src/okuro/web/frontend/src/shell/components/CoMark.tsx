// SPDX-License-Identifier: Apache-2.0
/**
 * CO-PRESENCE (spike) — the small pill a row wears for what okuro did there
 * (seen · read · new · asks). One component for every page, so the words and
 * the `co-mark` styling (shell/styles/chat-panel.css) cannot drift apart.
 * Renders nothing until okuro has left a mark on that entity.
 */
import { CO_MARK_LABEL, useCoMark } from "../chat/copresence";

export function CoMark({ entity }: { entity: string }) {
  const mark = useCoMark(entity);
  if (!mark) return null;
  return (
    <span className="co-mark" data-mark={mark} data-testid="co-mark">
      {CO_MARK_LABEL[mark]}
    </span>
  );
}
