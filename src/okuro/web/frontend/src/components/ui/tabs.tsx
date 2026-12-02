import * as TabsPrimitive from "@radix-ui/react-tabs";
import { cn } from "@/lib/utils";

/**
 * Radix Tabs — keyboard-navigable (arrow keys, home/end) out of the box.
 * Horizontal by default; pass `orientation="vertical"` to Tabs for a
 * left-rail layout (used by Settings, where 14+ tabs overflow the
 * horizontal bar into a 2-row wrap).
 */
export const Tabs = TabsPrimitive.Root;

export const TabsList = ({
  className,
  ...props
}: React.ComponentPropsWithoutRef<typeof TabsPrimitive.List>) => (
  <TabsPrimitive.List
    className={cn(
      // Shape changes based on orientation data attribute that Radix
      // stamps on the list root.
      "inline-flex gap-1",
      // Horizontal: fill the row and scroll when triggers overflow the width
      // (scrollbar hidden — swipe/scroll still works) instead of wrapping.
      "data-[orientation=horizontal]:flex data-[orientation=horizontal]:w-full data-[orientation=horizontal]:max-w-full data-[orientation=horizontal]:flex-row data-[orientation=horizontal]:flex-nowrap data-[orientation=horizontal]:overflow-x-auto data-[orientation=horizontal]:border-b data-[orientation=horizontal]:border-border",
      "data-[orientation=horizontal]:[scrollbar-width:none] data-[orientation=horizontal]:[&::-webkit-scrollbar]:hidden",
      // Vertical: as wide as its longest label — a rail is chrome, so no
      // width on the content scale (`w-48` was 221 px at rung XL); the gap
      // to the section is MasterDetail's shell-scale one (globals.css .mdl-in).
      "data-[orientation=vertical]:w-max data-[orientation=vertical]:flex-col data-[orientation=vertical]:gap-0.5 data-[orientation=vertical]:border-r data-[orientation=vertical]:border-border data-[orientation=vertical]:pr-2",
      // A vertical rail STAYS IN VIEW while its section scrolls — a rule for
      // the whole app (owner 2026-11-04): it pins under the plate (the
      // shell's --sh-leaf-top) and, taller than the leaf, scrolls on its own.
      // self-start: a flex parent would stretch it and leave sticky no room.
      // On a phone the rail is the list itself (globals.css .mdl-master).
      "data-[orientation=vertical]:sticky data-[orientation=vertical]:top-[var(--sh-leaf-top,0px)] data-[orientation=vertical]:self-start data-[orientation=vertical]:max-h-[var(--sh-leaf-height,100dvh)] data-[orientation=vertical]:overflow-y-auto data-[orientation=vertical]:pb-[var(--sh-leaf-foot,0px)]",
      className,
    )}
    {...props}
  />
);

export const TabsTrigger = ({
  className,
  ...props
}: React.ComponentProps<typeof TabsPrimitive.Trigger>) => (
  <TabsPrimitive.Trigger
    className={cn(
      // inline-flex keeps leading icons (lucide SVGs are display:block
      // under Tailwind preflight) aligned on the same line as the label.
      "inline-flex items-center text-xs font-medium text-fg-subtle transition-fast",
      // Horizontal: underline on active
      "data-[orientation=horizontal]:shrink-0 data-[orientation=horizontal]:whitespace-nowrap data-[orientation=horizontal]:px-3 data-[orientation=horizontal]:py-1.5 data-[orientation=horizontal]:uppercase data-[orientation=horizontal]:tracking-wider",
      "data-[orientation=horizontal]:hover:text-fg-muted",
      "data-[orientation=horizontal]:data-[state=active]:text-fg data-[orientation=horizontal]:data-[state=active]:border-b-2 data-[orientation=horizontal]:data-[state=active]:border-accent data-[orientation=horizontal]:data-[state=active]:-mb-px",
      // Vertical: left-rail pill, accent strip on active
      "data-[orientation=vertical]:h-9 data-[orientation=vertical]:justify-start data-[orientation=vertical]:rounded-md data-[orientation=vertical]:px-3 data-[orientation=vertical]:text-left data-[orientation=vertical]:normal-case",
      "data-[orientation=vertical]:hover:bg-surface-elevated data-[orientation=vertical]:hover:text-fg",
      "data-[orientation=vertical]:data-[state=active]:bg-accent-subtle data-[orientation=vertical]:data-[state=active]:text-accent",
      className,
    )}
    {...props}
  />
);

export const TabsContent = ({
  className,
  ...props
}: React.ComponentPropsWithoutRef<typeof TabsPrimitive.Content>) => (
  <TabsPrimitive.Content
    className={cn(
      // Horizontal: top margin. Vertical: none — the rail's gap is the inset.
      "data-[orientation=horizontal]:mt-6",
      className,
    )}
    {...props}
  />
);

/**
 * Section divider inside a vertical tab rail. Not interactive — purely a
 * visual grouping cue so a long rail reads as a few clusters (Settings,
 * Sources).
 */
export function TabsRailLabel({ children }: { children: React.ReactNode }) {
  return (
    <span
      aria-hidden="true"
      className="mt-4 mb-1 px-3 text-3xs font-semibold case-label tracking-wider text-fg-subtle first:mt-0"
    >
      {children}
    </span>
  );
}
