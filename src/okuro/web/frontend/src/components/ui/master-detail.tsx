import type { ReactNode } from "react";
import { ArrowLeft } from "lucide-react";
import { cn } from "@/lib/utils";

interface MasterDetailProps {
  /** The list: a tab rail, a folder tree, a conversation list. */
  master: ReactNode;
  /** The selected item. */
  detail: ReactNode;
  /** An item is picked. A narrow container shows the detail when this is true
   *  and the list when it is false. Own it in the URL (`useDrillStep`) so
   *  Back undoes the pick. */
  open: boolean;
  /** Leave the detail, back to the list. Narrow containers only. */
  onBack: () => void;
  /** Label of the way back, e.g. "All settings". */
  backLabel: string;
  /** Open the item that is ALREADY selected. A tab list fires no change when
   *  its current tab is tapped, so on a narrow container, where the list shows
   *  a selected-but-closed default (Settings shows Identity), that tap would do
   *  nothing. Called for a tap on the selected entry while nothing is open. */
  onReselect?: () => void;
  className?: string;
}

/**
 * List and detail side by side on a wide container, ONE AT A TIME on a narrow
 * one (class C3 of the phone audit, 2026-09-27). Measured before it: on
 * /system/settings at 390px the 18-entry rail kept its 192px and the form got
 * the remaining 166px, so every input ran off the right edge.
 *
 * It keys to the CONTAINER (`.mdl*` in globals.css, 720px), not the viewport,
 * so a narrow desktop pane collapses the same way. Both panes stay mounted; a
 * collapsed pane is `display:none`, so form state survives the switch.
 */
export function MasterDetail({
  master,
  detail,
  open,
  onBack,
  backLabel,
  onReselect,
  className,
}: MasterDetailProps) {
  return (
    <div className={cn("mdl", className)} data-open={open || undefined}>
      <div className="mdl-in">
        <div
          className="mdl-master"
          onClick={(e) => {
            if (open || !onReselect) return;
            const hit = (e.target as HTMLElement).closest('[aria-selected="true"],[aria-current]');
            if (hit && e.currentTarget.contains(hit)) onReselect();
          }}
        >
          {master}
        </div>
        <div className="mdl-detail">
          <button type="button" className="mdl-back" onClick={onBack}>
            <ArrowLeft aria-hidden="true" />
            {backLabel}
          </button>
          {detail}
        </div>
      </div>
    </div>
  );
}
