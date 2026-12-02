// <!-- AGENT_HEADER
// role: code
// purpose: A Module's readiness where the user is — Make, a Studio node,
//   an Abilities card, the Models list: the server's plain words (`says`,
//   lib/readiness) and its ONE fix as a button. "Make it live…" opens the
//   owner's go-live confirm (./go-live) with the tested versions to choose
//   from; "Find a model…" opens Discoveries on the Module's mode (paste a
//   link, Try — okuro downloads nothing of its own choice); "See its models"
//   opens the Module's page in Abilities. Ready says nothing here: the
//   surfaces show what a ready Module does instead — except its NEWS
//   (ReadinessNews, owner 2026-11-19): a model tested here since, waiting for
//   the owner's go, as one soft line and the same Make it live… confirm.
// index: ReadinessNote | ReadinessFix | ReadinessNews
// AGENT_HEADER_END -->
import { useContext, useState } from "react";
import { UNSAFE_NavigationContext } from "react-router";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { abilityHref, findModelHref, newsOf, type Readiness } from "@/lib/readiness";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { GoLiveDialog } from "./go-live";

/** Text size: the page's own ("base" on Studio's nodes, the kit's body size). */
export type NoteSize = "xs" | "sm" | "base";
const TEXT: Record<NoteSize, string> = { xs: "text-xs", sm: "text-sm", base: "text-base" };

/** The words and the fix of a Module that is not ready (nothing when it is). */
export function ReadinessNote({ readiness, name, className, size = "sm", warn = false }: {
  readiness: Readiness;
  /** the Module's name, as the page shows it */
  name: string;
  className?: string;
  size?: NoteSize;
  /** said as a warning (a node that cannot run), else muted */
  warn?: boolean;
}) {
  if (readiness.state === "ready") return null;
  return (
    <div className={cn("flex flex-wrap items-center gap-2", className)} data-slot="readiness"
      data-readiness={readiness.state}>
      <p className={cn(TEXT[size], warn ? "text-warning" : "text-fg-muted")}>{readiness.says}</p>
      <ReadinessFix readiness={readiness} name={name} size={size} />
    </div>
  );
}

/** The ONE action that fixes it, as a button — none when nothing here can. */
export function ReadinessFix({ readiness, name, size = "sm" }: {
  readiness: Readiness;
  name: string;
  size?: NoteSize;
}) {
  const button = size === "base" ? "sm" : size;
  const text = size === "base" ? "text-base" : undefined;
  // the app's own navigator: a page's leave gate (Studio's unsaved flow) wraps
  // its push, so going to Discoveries asks first like any other way out
  const nav = (useContext(UNSAFE_NavigationContext) as { navigator?: { push: (to: string) => void } } | null)
    ?.navigator;
  const navigate = (to: string) => (nav ? nav.push(to) : window.location.assign(to));
  const [asking, setAsking] = useState(false);
  // CO-PRESENCE: each kind of fix is a step of okuro's guide ("why can't I use …").
  const { ref: coGoRef } = useCopresenceTarget("ui:produce.readiness-go-live", "Make it live…");
  const { ref: coFindRef } = useCopresenceTarget("ui:produce.readiness-find-model", "Find a model…");
  const { ref: coOpenRef } = useCopresenceTarget("ui:produce.readiness-open-ability", "See its models");
  const a = readiness.action;
  if (!a) return null;
  if (a.kind === "go_live") {
    return (
      <>
        <Button ref={coGoRef} size={button} variant="outline" className={text}
          onClick={() => setAsking(true)} aria-label={`${a.label} ${name}`}>
          {a.label}
        </Button>
        {asking && (
          <GoLiveDialog moduleLabel={name} from="waiting" choices={a.choices} onClose={() => setAsking(false)} />
        )}
      </>
    );
  }
  if (a.kind === "find_model") {
    return (
      <Button ref={coFindRef} size={button} variant="outline" className={text}
        onClick={() => navigate(findModelHref(a.mode))} aria-label={`${a.label} for ${name}`}>
        {a.label}
      </Button>
    );
  }
  return (
    <Button ref={coOpenRef} size={button} variant="outline" className={text}
      onClick={() => navigate(abilityHref(a.module))} aria-label={`${a.label}: ${name}`}>
      {a.label}
    </Button>
  );
}

/** A READY Module's news — a model tested here since waits for your go — as one
 *  soft line and its Make it live… (the owner's confirm). Nothing otherwise. */
export function ReadinessNews({ readiness, name, className, size = "sm" }: {
  readiness: Readiness | null | undefined;
  /** the Module's name, as the page shows it */
  name: string;
  className?: string;
  size?: NoteSize;
}) {
  const [asking, setAsking] = useState(false);
  // CO-PRESENCE: "a tested model is waiting" is a step of okuro's guide.
  const { ref: coNewsRef } = useCopresenceTarget("ui:produce.readiness-news", "Make it live…");
  const news = newsOf(readiness);
  if (!news) return null;
  const a = news.action;
  return (
    <div className={cn("flex flex-wrap items-center gap-2", className)} data-slot="readiness-news">
      <p className={cn(TEXT[size], "text-fg-subtle")}>{news.says}</p>
      <Button ref={coNewsRef} size={size === "base" ? "sm" : size} variant="outline"
        className={size === "base" ? "text-base" : undefined}
        onClick={() => setAsking(true)} aria-label={`${a.label} ${name}`}>
        {a.label}
      </Button>
      {asking && (
        <GoLiveDialog moduleLabel={name} from="news" choices={a.choices} onClose={() => setAsking(false)} />
      )}
    </div>
  );
}
