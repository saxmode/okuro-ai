// SPDX-License-Identifier: Apache-2.0
import type { MadeItem } from "@/lib/make-api";

/** What the check made of the camera, in words (checked.outcome). */
const CAMERA_OUTCOME: Record<string, string> = {
  passed: "The writer said it.",
  retried: "The writer said it on the second try.",
  forced: "The writer missed it twice, so okuro put it into the prompt.",
  placed: "okuro put it into the prompt.",
  ignored: "This model ignores every setting you made; nothing was sent.",
  conflict: "Your words and the camera disagree.",
};
const BADGE_WORD: Record<string, string> = { exact: "exact", close: "close", words: "by words", none: "not sent" };

/** The camera next to the words: what you asked, what the model got per setting (and how
 *  exactly), and what the check said — a conflict is shown, never left in the record. */
export function TheCamera({ item }: { item: MadeItem }) {
  const cam = item.camera;
  if (!cam) return null;
  const outcome = cam.checked?.outcome;
  const rows: [string, string][] = [
    ["Your camera", cam.sentence || "—"],
    ["The model got", (cam.sent ?? []).map((a) => (a.text ? `${a.text} (${BADGE_WORD[a.badge] ?? a.badge})` : `${a.attr}: ${BADGE_WORD[a.badge] ?? a.badge}`)).join("\n") || "—"],
    ["Checked", outcome ? (CAMERA_OUTCOME[outcome] ?? outcome) : "Not recorded for this item."],
  ];
  return (
    <div className="space-y-1" data-slot="made-camera" data-outcome={outcome ?? ""}>
      <dl role="group" aria-label="The camera" className="grid gap-x-4 gap-y-1 text-xs md:grid-cols-3">
        {rows.map(([label, text]) => (
          <div key={label} className="min-w-0">
            <dt className="font-medium text-fg-muted">{label}</dt>
            <dd className="max-h-16 overflow-y-auto whitespace-pre-wrap break-words text-fg">{text}</dd>
          </div>
        ))}
      </dl>
      {cam.checked?.notice ? <p className="text-xs text-warning" role="status">{cam.checked.notice}</p> : null}
    </div>
  );
}
