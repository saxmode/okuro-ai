// <!-- AGENT_HEADER
// role: code
// purpose: The info bubble beside "could not be made" (owner ask 2026-11-03:
//   say what exactly went wrong). An (i) button: pointing at it or focusing it
//   shows the bubble; a click or tap keeps it open until a second click,
//   Escape or a press outside — so a long reason can be read on a phone too.
//   Built on the design system's Tooltip; it brings its own provider so it
//   works wherever it is placed. FailureReasons is the bubble's body for one
//   item or a whole job: okuro's recorded reasons, grouped by cause, never
//   reworded (lib/failure-reasons); under a reason an installed extension
//   recognises, its link (extension-panel ExtensionReasonLinks).
// index: ReasonBubble | FailureReasons
// AGENT_HEADER_END -->
import { useRef, useState, type ReactNode } from "react";
import { Info } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { groupReasons, itemList, NO_REASON, type Failed } from "@/lib/failure-reasons";
import { ExtensionReasonLinks } from "./extension-panel";

export function ReasonBubble({ label, children }: {
  /** the button's name, e.g. "Why item 3 could not be made" */
  label: string;
  children: ReactNode;
}) {
  const [shown, setShown] = useState(false);
  const [kept, setKept] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const close = () => {
    setKept(false);
    setShown(false);
  };
  return (
    <TooltipProvider delayDuration={150}>
      <Tooltip open={shown || kept} onOpenChange={setShown}>
        <TooltipTrigger asChild>
          <Button ref={button} variant="ghost" size="icon-xs" aria-label={label} aria-pressed={kept}
            className="text-warning"
            onClick={(e) => {
              if (kept) {
                // Tooltip's own close runs too: it also drops a pending hover-open
                close();
                return;
              }
              // keep it open: Tooltip would close it on a click
              e.preventDefault();
              setKept(true);
            }}>
            <Info aria-hidden="true" />
          </Button>
        </TooltipTrigger>
        <TooltipContent side="top" className="max-w-sm text-left"
          onEscapeKeyDown={close}
          onPointerDownOutside={(e) => {
            // a press on its own (i) is the button's to decide, not "outside"
            if (button.current?.contains(e.target as Node)) {
              e.preventDefault();
              return;
            }
            close();
          }}>
          {children}
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}

/** The bubble's body: why these items could not be made. One item reads as
 *  its reason; several are grouped by cause with the items each one stopped. */
export function FailureReasons({ failed, title }: { failed: readonly Failed[]; title: string }) {
  const groups = groupReasons(failed);
  const one = failed.length === 1;
  return (
    <div className="space-y-2">
      <p className="font-medium">{title}</p>
      <ul className="space-y-2">
        {groups.map((g) => (
          <li key={`${g.items[0]}`} className="space-y-0.5">
            {!one && <p className="opacity-80">{itemList(g.items)}</p>}
            <p className="whitespace-pre-line break-words">{g.text ?? NO_REASON}</p>
            <ExtensionReasonLinks texts={failed.filter((f) => g.items.includes(f.n)).map((f) => f.error)} />
          </li>
        ))}
      </ul>
    </div>
  );
}
