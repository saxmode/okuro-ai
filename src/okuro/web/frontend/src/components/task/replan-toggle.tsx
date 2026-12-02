/**
 * Re-plan primitive — the task's apply-vs-ask switch, in the header beside
 * MAX/STD and styled the same way. AUTO: a valid plan change is applied on
 * its own (your mandatory questions — downloads, going live — are kept in
 * every plan). ASK: every plan change waits for you.
 */
export function ReplanToggle({
  autoReplan,
  onToggle,
  disabled,
}: {
  autoReplan: boolean;
  onToggle: () => void;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onToggle}
      disabled={disabled}
      data-testid="replan-toggle"
      aria-pressed={autoReplan}
      title={
        autoReplan
          ? "Plan changes are applied on their own; your mandatory questions stay. Click to be asked first."
          : "Every plan change waits for your answer. Click to let valid changes apply on their own."
      }
      className={`rounded px-2 py-0.5 text-3xs font-bold ${
        autoReplan ? "text-disabled hover:text-fg-muted" : "bg-accent text-inverse"
      }`}
    >
      {autoReplan ? "Plan changes: automatic" : "Plan changes: ask me"}
    </button>
  );
}
