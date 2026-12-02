// SPDX-License-Identifier: Apache-2.0
/**
 * THE COMPOSER'S SUGGESTION MENU — a compact list above the field (the chat
 * panel's slash commands, owner ruling 2026-10-14). Presentational only: the
 * host decides what to suggest (`MessageInput`'s `suggest`), the composer owns
 * the keys (arrows move, Enter/Tab complete, Esc closes) and keeps focus in
 * the field — the list is `aria-activedescendant`-driven, never focused.
 */
import { cn } from "@/lib/utils";

export interface ComposerSuggestion {
  key: string;
  /** Left column: what is typed (`/model <name>`, or a value). */
  label: string;
  /** Right column: one line of what it does. */
  hint: string;
  /** The composer's whole text once this row is completed. */
  completion: string;
  disabled?: boolean;
}

export function ComposerMenu({
  id,
  items,
  active,
  onPick,
  onHover,
  footer,
}: {
  id: string;
  items: readonly ComposerSuggestion[];
  active: number;
  onPick(item: ComposerSuggestion): void;
  onHover(index: number): void;
  footer?: string;
}) {
  return (
    <div
      className="absolute inset-x-0 bottom-full z-50 mb-1 overflow-hidden rounded-md border bg-popover text-popover-foreground shadow-md"
      data-testid="composer-menu"
    >
      <ul id={id} role="listbox" aria-label="Commands" className="max-h-56 overflow-y-auto p-1">
        {items.length === 0 ? (
          <li className="px-2 py-1 text-xs text-tertiary" role="presentation">
            No match
          </li>
        ) : (
          items.map((item, i) => (
            <li
              key={item.key}
              id={`${id}-${i}`}
              role="option"
              aria-selected={i === active}
              aria-disabled={item.disabled || undefined}
              data-testid="composer-menu-item"
              // mousedown, not click: the field must not lose focus first.
              onMouseDown={(e) => {
                e.preventDefault();
                if (!item.disabled) onPick(item);
              }}
              onMouseEnter={() => onHover(i)}
              className={cn(
                "flex min-w-0 cursor-default items-baseline gap-2 rounded-sm px-2 py-1 text-xs",
                i === active && "bg-accent text-accent-foreground",
                item.disabled && "opacity-50",
              )}
            >
              <span className="shrink-0 font-mono">{item.label}</span>
              <span
                className={cn("min-w-0 flex-1 truncate", i === active ? "opacity-80" : "text-tertiary")}
                title={item.hint}
              >
                {item.hint}
              </span>
            </li>
          ))
        )}
      </ul>
      {footer ? <p className="border-t border-border-subtle px-2 py-1 text-3xs text-tertiary">{footer}</p> : null}
    </div>
  );
}
