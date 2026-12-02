/**
 * PEOPLE-NG — the small parts every section uses: the loading/error frame, the
 * two-step arm, a label/value grid, and the one invalidation.
 */

import { useEffect, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Loader2, RotateCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { PEOPLE_NG_KEY } from "@/lib/people-ng-api";
import { cn } from "@/lib/utils";
import { NONE } from "./words";

/**
 * Refresh every PEOPLE-NG query — map, 360, channels, hats share one key root —
 * and the CRM reads the leaf shares with the old one (companies, a person's
 * hats, `["crm", …]`), which the same writes change (review n3).
 */
export function useInvalidateNg() {
  const queryClient = useQueryClient();
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: [PEOPLE_NG_KEY] }),
      queryClient.invalidateQueries({ queryKey: ["crm"] }),
    ]);
}

export function errorText(err: unknown): string {
  if (err instanceof Error && err.message) return err.message;
  return "Request failed";
}

export function Loading({ label = "Loading…", className }: { label?: string; className?: string }) {
  return (
    <div
      role="status"
      className={cn("flex items-center justify-center gap-2 py-8 text-xs text-fg-muted", className)}
    >
      <Loader2 className="h-4 w-4 animate-spin" />
      {label}
    </div>
  );
}

/** An error says what failed and offers the retry — never a blank pane. */
export function ErrorBox({
  what,
  error,
  onRetry,
  className,
}: {
  what: string;
  error: unknown;
  onRetry?: () => void;
  className?: string;
}) {
  return (
    <div
      role="alert"
      className={cn(
        "flex flex-col items-center gap-2 rounded-md border border-border px-4 py-6 text-center",
        className,
      )}
    >
      <AlertTriangle className="h-5 w-5 text-error" aria-hidden />
      <p className="text-sm font-medium text-fg">Could not load {what}</p>
      <p className="max-w-sm text-xs text-fg-muted">{errorText(error)}</p>
      {onRetry && (
        <Button size="sm" variant="outline" onClick={onRetry}>
          <RotateCw className="h-3.5 w-3.5" />
          Retry
        </Button>
      )}
    </div>
  );
}

/**
 * THE TWO-STEP ARM — the old PEOPLE page's deactivate shape (R5, 372ccdb2):
 * no modal; the first click arms, the armed label says in words what the
 * second click does. It disarms when focus leaves the button or `resetKey`
 * changes (another record selected) — never on a timer, so reading the armed
 * label is not a race (measured: a 4 s timer disarmed before the confirm).
 */
export function ArmButton({
  label,
  armedLabel,
  title,
  onConfirm,
  pending,
  icon,
  resetKey,
  className,
}: {
  label: string;
  armedLabel: string;
  title?: string;
  onConfirm: () => void;
  pending?: boolean;
  icon?: ReactNode;
  resetKey?: unknown;
  className?: string;
}) {
  const [armed, setArmed] = useState(false);
  useEffect(() => setArmed(false), [resetKey]);
  return (
    <Button
      size="xs"
      variant="ghost"
      className={cn(armed && "text-error", className)}
      aria-label={armed ? armedLabel : label}
      title={title}
      disabled={pending}
      onBlur={() => setArmed(false)}
      onClick={() => {
        if (!armed) {
          setArmed(true);
          return;
        }
        setArmed(false);
        onConfirm();
      }}
    >
      {pending ? <Loader2 className="h-3 w-3 animate-spin" /> : icon}
      {armed ? armedLabel : label}
    </Button>
  );
}

/** A label/value grid — the Resolution card and the overview read as tables. */
export function Facts({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <dl className={cn("grid grid-cols-[minmax(6rem,auto)_1fr] gap-x-4 gap-y-1.5 text-xs", className)}>
      {children}
    </dl>
  );
}

export function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <>
      <dt className="text-fg-subtle">{label}</dt>
      <dd className="min-w-0 break-words text-fg">{children}</dd>
    </>
  );
}

/** A click-to-choose pill (Practical choices, Presentation): accent when chosen. */
export const pill = (on: boolean) =>
  cn(
    "rounded px-2 py-1 text-[11px] font-medium transition-colors disabled:opacity-50",
    on ? "bg-accent text-accent-foreground" : "bg-surface-subtle text-fg-muted hover:bg-surface-elevated",
  );

/** A muted dash for an absent value, so a blank cell never reads as a bug. */
export function Dash() {
  return <span className="text-fg-faint">—</span>;
}

/** One labelled form control; the label is a real <label> for the control. */
export function Field({
  label,
  hint,
  children,
  className,
}: {
  label: string;
  hint?: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <label className={cn("flex min-w-0 flex-col gap-1", className)}>
      <span className="text-2xs font-medium text-fg-muted">
        {label}
        {hint && <span className="ml-1 font-normal text-fg-subtle">— {hint}</span>}
      </span>
      {children}
    </label>
  );
}

export type ChoiceOption = { value: string; label: string };

/**
 * A Select over string values where "" means none. Radix refuses "" as an item
 * value, so `NONE` stands in for it inside and never leaks out.
 */
export function Choice({
  value,
  onChange,
  options,
  noneLabel,
  placeholder,
  ariaLabel,
  disabled,
  className,
}: {
  value: string;
  onChange: (next: string) => void;
  options: readonly ChoiceOption[];
  /** Offer an explicit "none" row with this label. Omit when a value is required. */
  noneLabel?: string;
  placeholder?: string;
  ariaLabel?: string;
  disabled?: boolean;
  className?: string;
}) {
  return (
    <Select
      // "" (not undefined) keeps Radix controlled and shows the placeholder.
      value={value === "" ? (noneLabel ? NONE : "") : value}
      onValueChange={(v) => onChange(v === NONE ? "" : v)}
      disabled={disabled}
    >
      <SelectTrigger size="sm" aria-label={ariaLabel} className={cn("w-full min-w-0", className)}>
        <SelectValue placeholder={placeholder ?? noneLabel ?? "Choose…"} />
      </SelectTrigger>
      <SelectContent>
        {noneLabel && <SelectItem value={NONE}>{noneLabel}</SelectItem>}
        {options.map((o) => (
          <SelectItem key={o.value} value={o.value}>
            {o.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
