/**
 * "Mentioned in okuro memory" (contract r2 U-P2a; r1 FINAL §4 gate; B1's
 * deterministic matcher, frozen shapes §5.7). Owner level only.
 *
 *   closed by default   no titles and no counts until the owner opens it, and
 *                       no request either (screen-shares; gate step 5)
 *   links               matched by full name, or first name + company / hat
 *   possibly about      a first name shared by ≥2 people: shown, never linked
 *   held back           private context (denylist + keyword screen) — a count,
 *                       revealed only on a deliberate click
 *   not allowed         memories from projects not allowed for this person —
 *                       a count, and "Allow a project" (one project, added
 *                       server side — B1's PATCH)
 *   held meanwhile      a link dismissed or no longer allowed since the list
 *                       was read: refused 409 `held_*`, said in words by code
 *   pin a quote         a verbatim selection of the passage (≤300 chars,
 *                       checked on the server) becomes a pinned line in In short
 *   not about           the link is dismissed for this person; this
 *                       session's dismissals stay listed with an Undo while
 *                       the section is open
 *
 * Nothing here is model-written: the titles and passages are stored rows,
 * shown verbatim.
 */

import { useEffect, useRef, useState } from "react";
import { ProvenanceBadge } from "@/components/provenance/provenance-badge";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, Pin, Undo2, UserX } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DOCK_LIST, dockRow } from "@/components/ui/dock";
import { useDockFunctions } from "@/hooks/dock-functions";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { toast } from "@/components/ui/toast";
import {
  ownerApi,
  ownerErrorCode,
  type MemoryLink,
} from "@/lib/people-ng-owner-api";
import { OWNER_READ, ownerKey, ownerRetry, useOwnerMutation } from "../owner/session";
import { ErrorBox, Loading, errorText, useInvalidateNg } from "../parts";
import { useProjects } from "../queries";
import { listDate } from "./dates";

const QUOTE_MAX = 300;

/**
 * A link held since the list was read (409 `held_dismissed` /
 * `held_not_allowed_project`, B1 n-2): why, by code. Retrying will not help;
 * the list is read again instead.
 */
function heldSentence(code: string | null, name: string): string | null {
  if (code === "held_dismissed") return `This link was marked as not about ${name} meanwhile. Undo that first to read it.`;
  if (code === "held_not_allowed_project") return `This link is from a project not allowed for ${name}. Allow the project first.`;
  return null;
}

const PIN_ERROR: Record<string, string> = {
  quote_not_substring: "That text is not in the stored passage, so it cannot be pinned.",
  quote_too_long: `A pinned quote holds at most ${QUOTE_MAX} characters.`,
  held_requires_reveal: "Reveal the held-back items first, then pin.",
};

function Passage({
  personId,
  name,
  link,
  revealed,
  onChanged,
}: {
  personId: string;
  name: string;
  link: MemoryLink;
  revealed: boolean;
  onChanged: () => void;
}) {
  const box = useRef<HTMLTextAreaElement>(null);
  const [sel, setSel] = useState("");
  const q = useQuery({
    ...OWNER_READ,
    queryKey: ownerKey("memory-snippet", personId, link.ref, revealed),
    queryFn: () => ownerApi.memorySnippet(personId, link.ref, revealed),
    retry: (n, e) => heldSentence(ownerErrorCode(e), name) === null && ownerRetry(n, e),
  });
  const pin = useOwnerMutation({
    mutationFn: (quote: string) => ownerApi.pinQuote(personId, { ref: link.ref, quote, reveal_ack: revealed || undefined }),
    onSuccess: () => {
      toast.success("Pinned to In short");
      onChanged();
    },
    onError: (e) => {
      const code = ownerErrorCode(e);
      const held = heldSentence(code, name);
      toast.error(held ?? PIN_ERROR[code ?? ""] ?? errorText(e));
      if (held) onChanged();
    },
  });
  const held = q.isError ? heldSentence(ownerErrorCode(q.error), name) : null;
  // The list was read before the link was held: read it again, once.
  useEffect(() => {
    if (held) onChanged();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per held answer, not per parent render
  }, [held]);
  if (q.isLoading) return <Loading label="Loading the passage…" className="py-2" />;
  if (held) {
    return (
      <p role="status" className="pl-5 text-xs text-fg-muted">
        {held}
      </p>
    );
  }
  if (q.isError || !q.data) return <ErrorBox what="the passage" error={q.error} onRetry={() => q.refetch()} />;
  const readSel = () => {
    const el = box.current;
    setSel(el ? el.value.slice(el.selectionStart, el.selectionEnd).trim() : "");
  };
  const quote = sel || q.data.snippet;
  return (
    <div className="flex flex-col gap-1.5 pl-5">
      <textarea
        ref={box}
        readOnly
        value={q.data.snippet}
        onSelect={readSel}
        aria-label={`Passage from ${link.title}`}
        rows={4}
        className="w-full resize-none rounded-md border border-border bg-surface px-2 py-1.5 text-xs text-fg"
      />
      <div className="flex flex-wrap items-center gap-2">
        <Button size="xs" variant="outline" disabled={pin.isPending || quote.length > QUOTE_MAX} onClick={() => pin.mutate(quote)}>
          <Pin />
          {sel ? "Pin the selection" : "Pin the whole passage"}
        </Button>
        <span className="text-xs text-fg-muted">
          {quote.length}/{QUOTE_MAX} · select words in the passage to pin only those
        </span>
      </div>
    </div>
  );
}

function LinkRow({
  personId,
  name,
  link,
  revealed,
  linked,
  onChanged,
  onDismissed,
}: {
  personId: string;
  name: string;
  link: MemoryLink;
  revealed: boolean;
  linked: boolean;
  onChanged: () => void;
  onDismissed: (link: MemoryLink) => void;
}) {
  const [open, setOpen] = useState(false);
  const dismiss = useOwnerMutation({
    mutationFn: () => ownerApi.dismissLink(personId, link.ref),
    onSuccess: () => {
      toast.success(`Marked as not about ${name}`);
      onDismissed(link);
      onChanged();
    },
    onError: (e) => toast.error(errorText(e)),
  });
  // ELEMENT MODE under the person page's Dock (alone, the row keeps its buttons): a linked
  // mention → Passage (opens the words in place) · Not about {name}
  const key = `mention:${link.ref}`;
  const host = useDockFunctions((k) => (k === key && linked ? [
    { id: "el:passage", icon: open ? ChevronDown : ChevronRight, label: open ? "Passage — close it" : "Passage — show the words",
      active: open, primary: true, member: "ui:people.row-actions", onSelect: () => setOpen((o) => !o) },
    { id: "el:not-about", icon: UserX, label: `Not about ${name}`, member: "ui:people.row-actions",
      disabled: dismiss.isPending, onSelect: () => { host?.clear("Not about"); dismiss.mutate(); } },
  ] : null));
  return (
    // the Dock element is the row's inner group, never the <li>: its list mixes linked mentions (Dock
    // rows) with possible ones, and an opened Passage holds controls an option would swallow
    <li data-testid="memory-link" data-ref={link.ref}>
    <div {...(host && linked ? dockRow(key, { shape: "group", label: link.title }) : {})} className="flex flex-col gap-1 py-1.5">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <span className="text-xs text-fg-muted">
          {listDate(link.date)}
          {link.project ? ` · ${link.project}` : ""}
        </span>
        <span className="min-w-0 flex-1 text-sm text-fg">{link.title}</span>
        <ProvenanceBadge authority={link.authority} ownerQuote={link.owner_quote} quoteStatus={link.quote_status} />
        {linked ? (host ? null : (
          <>
            <Button size="xs" variant="ghost" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
              {open ? <ChevronDown /> : <ChevronRight />}
              Passage
            </Button>
            <Button size="xs" variant="ghost" disabled={dismiss.isPending} onClick={() => dismiss.mutate()}>
              Not about {name}
            </Button>
          </>
        )) : (
          <span className="text-xs text-fg-muted">
            possibly about {name}
            {link.shared_by ? ` (${link.shared_by} people share this name)` : ""}
          </span>
        )}
      </div>
      {open && linked && <Passage personId={personId} name={name} link={link} revealed={revealed} onChanged={onChanged} />}
    </div>
    </li>
  );
}

/**
 * Allow ONE project: B1's PATCH adds it server side, so the deny list and the
 * dismissals are never sent back from here (review M3, class fix). The stored
 * lists only fill the "allowed" line and the picker; the server's answer is
 * the next one shown.
 */
function AllowProject({ personId, onChanged }: { personId: string; onChanged: () => void }) {
  const qc = useQueryClient();
  const projects = useProjects();
  const prefsKey = ownerKey("memory-prefs", personId);
  const prefs = useQuery({ ...OWNER_READ, queryKey: prefsKey, queryFn: () => ownerApi.memoryPrefs(personId) });
  const [pick, setPick] = useState("");
  const allow = useOwnerMutation({
    mutationFn: (project: string) => ownerApi.allowMemoryProject(personId, project),
    onSuccess: (stored) => {
      qc.setQueryData(prefsKey, stored);
      setPick("");
      onChanged();
    },
    onError: (e) => toast.error(errorText(e)),
  });
  const allowed = prefs.data?.allow_projects ?? [];
  const options = projects.filter((p) => !allowed.includes(p.value));
  return (
    <div className="flex flex-wrap items-center gap-2" data-testid="allow-project">
      {allowed.length > 0 && <span className="text-xs text-fg-muted">Allowed for this person: {allowed.join(", ")}</span>}
      {prefs.isError && (
        <span className="flex flex-wrap items-center gap-2 text-xs text-fg-muted">
          Could not read the allowed projects.
          <Button size="xs" variant="ghost" onClick={() => void prefs.refetch()}>
            Retry
          </Button>
        </span>
      )}
      <Select value={pick} onValueChange={setPick}>
        <SelectTrigger className="h-7 w-48 text-xs" aria-label="Project to allow">
          <SelectValue placeholder="Allow a project…" />
        </SelectTrigger>
        <SelectContent>
          {options.map((p) => (
            <SelectItem key={p.value} value={p.value}>
              {p.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <Button size="xs" variant="outline" disabled={!pick || allow.isPending} onClick={() => allow.mutate(pick)}>
        Allow
      </Button>
    </div>
  );
}

/** This session's "Not about" links, each with its Undo (review m11). */
function Dismissed({
  personId,
  name,
  links,
  onUndone,
}: {
  personId: string;
  name: string;
  links: readonly MemoryLink[];
  onUndone: (ref: string) => void;
}) {
  const undo = useOwnerMutation({
    mutationFn: (ref: string) => ownerApi.undismissLink(personId, ref),
    onSuccess: (_prefs, ref) => onUndone(ref),
    onError: (e) => toast.error(errorText(e)),
  });
  // a dismissed mention → Undo (it is about {name} after all), in the person page's Dock
  const host = useDockFunctions((k) => {
    const l = k.startsWith("dismissed:") ? links.find((x) => `dismissed:${x.ref}` === k) : undefined;
    return l ? [
      { id: "el:undo", icon: Undo2, label: `Undo — ${l.title} is about ${name}`, primary: true, member: "ui:people.row-actions",
        disabled: undo.isPending, onSelect: () => { host?.clear("Undo"); undo.mutate(l.ref); } },
    ] : null;
  });
  if (links.length === 0) return null;
  return (
    <ul {...(host ? DOCK_LIST(`Marked as not about ${name}`) : {})} className="flex flex-col gap-1" data-testid="memory-dismissed">
      {links.map((l) => (
        <li key={l.ref} {...(host ? dockRow(`dismissed:${l.ref}`, { shape: "option" }) : {})} className="flex flex-wrap items-baseline gap-2 text-xs text-fg-muted">
          <span className="min-w-0 flex-1">
            Marked as not about {name}: <span className="text-fg">{l.title}</span>
          </span>
          {!host && <Button
            size="xs"
            variant="ghost"
            aria-label={`Undo: ${l.title} is about ${name}`}
            disabled={undo.isPending && undo.variables === l.ref}
            onClick={() => undo.mutate(l.ref)}
          >
            Undo
          </Button>}
        </li>
      ))}
    </ul>
  );
}

export function MemorySection({ personId, name }: { personId: string; name: string }) {
  const [open, setOpen] = useState(false);
  const [reveal, setReveal] = useState(false);
  const [dismissed, setDismissed] = useState<MemoryLink[]>([]);
  const invalidate = useInvalidateNg();
  // No request until the owner opens the section (closed by default, gate step 5).
  const q = useQuery({
    ...OWNER_READ,
    queryKey: ownerKey("memory-links", personId, reveal),
    queryFn: () => ownerApi.memoryLinks(personId, reveal),
    enabled: open,
  });
  const refresh = () => {
    void q.refetch();
    invalidate();
  };
  const onDismissed = (l: MemoryLink) => setDismissed((d) => [...d.filter((x) => x.ref !== l.ref), l]);
  const onUndone = (ref: string) => {
    setDismissed((d) => d.filter((x) => x.ref !== ref));
    refresh();
  };

  if (!open) {
    return (
      <div className="flex flex-wrap items-center gap-2" data-testid="memory-closed">
        {/* Short visible label: the long one ran 545 px wide and was cut at 390 px (B3 walk). */}
        <Button
          size="sm"
          variant="outline"
          aria-expanded={false}
          aria-label={`Show where okuro memory mentions ${name}`}
          onClick={() => setOpen(true)}
        >
          <ChevronRight className="h-3.5 w-3.5" />
          Show memory mentions
        </Button>
        <span className="text-xs text-fg-muted">Closed by default — nothing is loaded until you open it.</span>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-2" data-testid="memory-open">
      <div>
        <Button size="xs" variant="ghost" aria-expanded onClick={() => setOpen(false)}>
          <ChevronDown />
          Close
        </Button>
      </div>
      {q.isLoading ? (
        <Loading label="Looking through okuro memory…" className="py-3" />
      ) : q.isError || !q.data ? (
        <ErrorBox what="the memory links" error={q.error} onRetry={() => q.refetch()} />
      ) : q.data.section === "private_scope" ? (
        <p className="text-xs text-fg-muted">okuro memory is not shown for private contacts.</p>
      ) : (
        <>
          {q.data.links.length === 0 && q.data.possible.length === 0 && (
            <p className="text-xs text-fg-muted">No memory names {name} in an allowed project.</p>
          )}
          <ul className="flex flex-col divide-y divide-border">
            {q.data.links.map((l) => (
              <LinkRow key={l.ref} personId={personId} name={name} link={l} revealed={false} linked onChanged={refresh} onDismissed={onDismissed} />
            ))}
            {q.data.possible.map((l) => (
              <LinkRow key={l.ref} personId={personId} name={name} link={l} revealed={false} linked={false} onChanged={refresh} onDismissed={onDismissed} />
            ))}
            {reveal &&
              q.data.revealed.map((l) => (
                <LinkRow key={l.ref} personId={personId} name={name} link={l} revealed linked onChanged={refresh} onDismissed={onDismissed} />
              ))}
          </ul>
          <Dismissed personId={personId} name={name} links={dismissed} onUndone={onUndone} />
          <div className="flex flex-col gap-1.5 text-xs text-fg-muted">
            {q.data.held.private_context > 0 && (
              <p className="flex flex-wrap items-center gap-2">
                {q.data.held.private_context} held back: private context.
                {!reveal && (
                  <Button size="xs" variant="ghost" onClick={() => setReveal(true)}>
                    Reveal
                  </Button>
                )}
              </p>
            )}
            {q.data.held.not_allowed_project > 0 && (
              <p>
                {q.data.held.not_allowed_project} from projects not allowed for {name}.
              </p>
            )}
            {q.data.held.dismissed > 0 && <p>{q.data.held.dismissed} marked as not about {name}.</p>}
            <AllowProject personId={personId} onChanged={refresh} />
            <p className="text-fg-muted">
              Linked by full name, or first name with company or hat. Erasing {name} does not erase okuro&rsquo;s own memories
              that mention them.
            </p>
          </div>
        </>
      )}
    </div>
  );
}
