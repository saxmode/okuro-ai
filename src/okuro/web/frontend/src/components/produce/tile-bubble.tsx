// <!-- AGENT_HEADER
// role: code
// purpose: A square's details RIGHT ON THE TILE (owner 2026-11-06: "on click
//   on the tile, I need to see a popup or a tooltip that shows what the prompt
//   was, when the check has been granted, etc."). The tile itself is the
//   trigger: pointing at it or focusing it shows the bubble; a click keeps it
//   open until a second click, Escape or a press outside — the same rule as
//   the reason bubble (reason-bubble.tsx), on the design system's Tooltip,
//   with its own provider so it works wherever it is placed.
// index: TileBubble
// AGENT_HEADER_END -->
import { useRef, useState, type ReactElement, type ReactNode } from "react";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";

export function TileBubble({ children, content, kept, onKept }: {
  /** the tile: one element that takes a ref (a button) */
  children: ReactElement;
  content: ReactNode;
  /** the tile the owner clicked is kept open (one at a time: the list says which) */
  kept: boolean;
  onKept: (kept: boolean) => void;
}) {
  const [shown, setShown] = useState(false);
  const tile = useRef<HTMLSpanElement>(null);
  const close = () => {
    onKept(false);
    setShown(false);
  };
  return (
    <TooltipProvider delayDuration={300}>
      <Tooltip open={shown || kept} onOpenChange={setShown}>
        <TooltipTrigger asChild
          onClick={(e) => {
            if (kept) {
              close();
              return;
            }
            // keep it open: Tooltip would close it on a click
            e.preventDefault();
            onKept(true);
          }}>
          <span ref={tile} className="inline-flex">{children}</span>
        </TooltipTrigger>
        <TooltipContent side="bottom" className="max-w-sm text-left"
          onEscapeKeyDown={close}
          onPointerDownOutside={(e) => {
            // a press on its own tile is the tile's to decide, not "outside"
            if (tile.current?.contains(e.target as Node)) {
              e.preventDefault();
              return;
            }
            close();
          }}>
          {content}
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}
