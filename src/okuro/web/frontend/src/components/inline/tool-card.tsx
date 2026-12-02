// SPDX-License-Identifier: Apache-2.0
/**
 * ONE tool-call card — args, result, tier, the outside-server badge, and the
 * approve / deny / edit-args controls when a call waits at the gate.
 *
 * EXTRACTED so it has exactly ONE home. It used to live inside
 * ``tool-card-stack.tsx`` as ``ToolCardRow``; the chat and the Solve slide-over
 * now render these cards INLINE in the transcript (``transcript.tsx``) rather
 * than in a side drawer, so the card and the drawer are no longer the same
 * component's private parts. The stack (``tool-card-stack.tsx``) still exists
 * and still renders THIS card — the two callers share the logic instead of
 * copying it.
 *
 * IT DOES NOT CHOOSE ITS OWN WIDTH. Inline it is one item in the transcript's
 * reading column; in the stack it is one row in a list. Either host owns the
 * box; the card fills it.
 */
import { lazy, Suspense, useMemo, useState } from "react";
import {
  Check,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  Loader2,
  Pencil,
  Server,
  Wrench,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { StatusBadge } from "@/components/ui/status-badge";
import { cn } from "@/lib/utils";
import { extractToolImages } from "@/lib/tool-result-media";
import { MadeResultBlock, parseMadeResult } from "@/components/chat/made-result";
import { liveArgsTail } from "@/lib/live-args";
import { outsideServerOf, useApproval, type Approval } from "@/components/inline/tool-call-state";

// The ONE lightbox, loaded on the first click (owner rule 0299d57f).
const PictureSetLightbox = lazy(() =>
  import("@/components/produce/compare-lightbox").then((m) => ({ default: m.PictureSetLightbox })),
);
import {
  extractFetchedPage,
  extractSearchAnswer,
  hostOf,
} from "@/lib/tool-result-search";
import type { ApprovalDecision, ToolCard, ToolCardState } from "@/types/inline";
import { roleOf } from "@/lib/status-vocabulary";


export const STATE_LABEL: Record<ToolCardState, string> = {
  "pending-approval": "Awaiting approval",
  running: "Running",
  done: "Done",
  denied: "Denied",
  error: "Error",
};

export interface ToolCallCardProps {
  card: ToolCard;
  onDecide: (
    call_id: string,
    decision: ApprovalDecision,
    edited_args?: Record<string, unknown>,
  ) => Promise<void>;
  /** Start folded — a done card the host has decided is old enough to tuck away. */
  defaultCollapsed: boolean;
  ref?: React.Ref<HTMLDivElement>;
}

export function ToolCallCard({
  card,
  onDecide,
  defaultCollapsed,
  ref,
}: ToolCallCardProps) {
  const [collapsed, setCollapsed] = useState(defaultCollapsed);
  const approval = useApproval(card, onDecide);
  const argsPreview = useMemo(() => previewArgs(card.args), [card.args]);
  // What an ability call made (the `make` tool): shown whether or not the
  // card is folded — the result IS the answer, the rest is the receipt.
  const made = useMemo(() => parseMadeResult(card.result), [card.result]);
  const outside = outsideServerOf(card);

  return (
    <div
      ref={ref}
      data-testid="tool-card"
      data-call-id={card.call_id}
      data-state={card.state}
      className={cn(
        "rounded-md border bg-surface-elevated",
        card.state === "pending-approval"
          ? "border-warning/50 shadow-[0_0_0_1px_rgba(255,167,38,0.2)]"
          : card.state === "denied" || card.state === "error"
            ? "border-error/40"
            : "border-border-subtle",
      )}
    >
      <header
        className="flex cursor-pointer items-center gap-2 px-3 py-2"
        onClick={() => setCollapsed((c) => !c)}
      >
        <button
          type="button"
          aria-label={collapsed ? "Expand" : "Collapse"}
          className="text-tertiary hover:text-fg"
          onClick={(e) => {
            e.stopPropagation();
            setCollapsed((c) => !c);
          }}
        >
          {collapsed ? (
            <ChevronRight className="h-3.5 w-3.5" aria-hidden />
          ) : (
            <ChevronDown className="h-3.5 w-3.5" aria-hidden />
          )}
        </button>
        <Wrench className="h-3.5 w-3.5 text-tertiary" aria-hidden />
        <span className="flex-1 truncate text-xs text-fg font-medium">
          {shortToolName(card.tool_name)}
        </span>
        {/* A tool from somebody else's server looks exactly like okuro's
            without this. It is named, always, before the state badge. */}
        {outside && <OutsideServerBadge server={outside} />}
        <StatusBadge tone={roleOf(card.state)} label={STATE_LABEL[card.state]} />
      </header>

      {/* THE ARGUMENTS AS THEY ARE WRITTEN — every tool, not only the ones a
          page renders: the user sees work happening from the first fragment
          (tool_input_delta). The tail stays in view; the call's start
          replaces this with the parsed args. */}
      {card.args_text !== undefined && (
        <div className="border-t border-border-subtle px-3 py-2">
          <LiveArgs card={card} />
        </div>
      )}

      {made && (
        <div className="border-t border-border-subtle px-3 py-3">
          <MadeResultBlock result={made} args={card.args} />
        </div>
      )}

      {!collapsed && (
        <div className="space-y-2 border-t border-border-subtle px-3 py-3">
          <Meta label="Tier" value={card.tier} />
          {card.duration_ms != null && (
            <Meta label="Duration" value={`${card.duration_ms} ms`} />
          )}

          {approval.editing ? (
            <ApprovalEditor approval={approval} />
          ) : card.args_text !== undefined ? null : (
            <details className="text-xs">
              <summary className="cursor-pointer text-tertiary hover:text-fg">
                Args ({argsPreview})
              </summary>
              <pre className="mt-2 max-h-64 overflow-auto rounded bg-surface px-2 py-1.5 font-mono text-3xs text-fg-muted">
                {JSON.stringify(card.args, null, 2)}
              </pre>
            </details>
          )}

          <ToolResultBody card={card} />

          {card.state === "pending-approval" && !approval.editing && (
            <ApprovalButtons approval={approval} className="pt-1" />
          )}
        </div>
      )}
    </div>
  );
}

/** The arguments still being written, newest end in view. */
export function LiveArgs({ card, className }: { card: ToolCard; className?: string }) {
  return (
    <pre
      data-testid="tool-card-args-live"
      className={cn(
        "max-h-20 overflow-hidden whitespace-pre-wrap break-all font-mono text-3xs text-fg-muted",
        className,
      )}
    >
      {card.args_gap ? "writing…" : liveArgsTail(card.args_text ?? "") || "…"}
    </pre>
  );
}

/** "this did not run on okuro" — named, always, wherever the call is drawn. */
export function OutsideServerBadge({ server }: { server: string }) {
  return (
    <span
      className="inline-flex shrink-0 items-center gap-1 rounded border border-warning/40 bg-warning/10 px-1.5 py-0.5 text-3xs text-warning"
      title={`from the external MCP server "${server}" — not okuro`}
      data-testid="tool-card-server"
      data-server={server}
    >
      <Server className="h-3 w-3" aria-hidden />
      {server}
    </span>
  );
}


/**
 * WHAT A CALL RETURNED — pictures, a search's sources, a fetched page's
 * identity, the raw text one fold away, the error. ONE home for every host:
 * the full card above and the compact transcript line (`tool-line.tsx`).
 */
export function ToolResultBody({ card }: { card: ToolCard }) {
  const images = useMemo(
    () => extractToolImages(card.result, card.tool_name),
    [card.result, card.tool_name],
  );
  const [shown, setShown] = useState<number | null>(null);
  const search = useMemo(() => extractSearchAnswer(card.result), [card.result]);
  const page = useMemo(() => extractFetchedPage(card.result), [card.result]);
  const resultText = useMemo(() => previewResult(card.result), [card.result]);
  return (
    <>
      {images.length > 0 && (
        <div
          className="grid gap-2"
          data-testid="tool-result-images"
          style={{
            gridTemplateColumns:
              images.length > 1 ? "repeat(2, minmax(0, 1fr))" : "1fr",
          }}
        >
          {images.map((img, i) => (
            <ToolResultImage key={img.src} src={img.src} alt={img.alt} onOpen={() => setShown(i)} />
          ))}
        </div>
      )}
      {shown != null && (
        <Suspense fallback={null}>
          <PictureSetLightbox start={shown} onClose={() => setShown(null)}
            pictures={images.map((img) => ({ src: img.src, name: img.alt }))} />
        </Suspense>
      )}

      {search && <SearchAnswerBlock answer={search} />}
      {page && <FetchedPageBlock page={page} />}

      {resultText && (
        <details className="text-xs">
          <summary className="cursor-pointer text-tertiary hover:text-fg">
            {search || page ? "Raw result" : "Result"}
          </summary>
          <pre className="mt-2 max-h-64 overflow-auto rounded bg-surface px-2 py-1.5 font-mono text-3xs text-fg-muted whitespace-pre-wrap break-words">
            {resultText}
          </pre>
        </details>
      )}

      {card.error && (
        <p className="rounded bg-error/10 px-2 py-1 text-3xs text-error">
          {card.error}
        </p>
      )}
    </>
  );
}

export function ApprovalEditor({ approval }: { approval: Approval }) {
  const { editValue, setEditValue, editError, submitEdit, cancelEdit } = approval;
  return (
    <div className="space-y-2">
      <textarea
        data-slot="textarea"
        value={editValue}
        onChange={(e) => setEditValue(e.target.value)}
        rows={Math.min(16, Math.max(4, editValue.split("\n").length))}
        className="w-full rounded-md border border-border bg-surface px-2 py-1.5 font-mono text-xs"
        spellCheck={false}
        aria-label="Edited arguments (JSON)"
      />
      {editError && (
        <p className="text-3xs text-error">{editError}</p>
      )}
      <div className="flex gap-2">
        <Button size="xs" variant="default" onClick={submitEdit}>
          Submit edit
        </Button>
        <Button size="xs" variant="ghost" onClick={cancelEdit}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

/** Approve / Deny / Edit args. `keys` prints the card's keyboard letters. */
export function ApprovalButtons({
  approval,
  className,
  keys = false,
}: {
  approval: Approval;
  className?: string;
  keys?: boolean;
}) {
  const { busy, fire, startEdit, editError } = approval;
  return (
    <>
      {editError && !approval.editing && (
        <p className="text-3xs text-error">{editError}</p>
      )}
      <div className={cn("flex flex-wrap items-center gap-2", className)}>
        <Button
          size="xs"
          variant="default"
          onClick={() => fire("approve")}
          disabled={busy !== null}
          aria-keyshortcuts={keys ? "A" : undefined}
        >
          {busy === "approve" ? (
            <Loader2 className="h-3 w-3 animate-spin" aria-hidden />
          ) : (
            <Check className="h-3 w-3" aria-hidden />
          )}
          Approve
          {keys ? <Kbd>A</Kbd> : null}
        </Button>
        <Button
          size="xs"
          variant="destructive"
          onClick={() => fire("deny")}
          disabled={busy !== null}
          aria-keyshortcuts={keys ? "D" : undefined}
        >
          {busy === "deny" ? (
            <Loader2 className="h-3 w-3 animate-spin" aria-hidden />
          ) : (
            <X className="h-3 w-3" aria-hidden />
          )}
          Deny
          {keys ? <Kbd>D</Kbd> : null}
        </Button>
        <Button
          size="xs"
          variant="outline"
          onClick={startEdit}
          disabled={busy !== null}
          aria-keyshortcuts={keys ? "E" : undefined}
        >
          <Pencil className="h-3 w-3" aria-hidden />
          Edit args
          {keys ? <Kbd>E</Kbd> : null}
        </Button>
      </div>
    </>
  );
}

function Kbd({ children }: { children: string }) {
  return (
    <kbd aria-hidden className="font-mono text-3xs opacity-70">
      {children}
    </kbd>
  );
}

/**
 * A web-search answer as sources and links.
 *
 * The result okuro's ``web_search`` returns is a normalised envelope, so this
 * renders the same for a cloud CLI session and for a local model — the chain
 * (Brave → Tavily → Exa → bundled SearXNG) is behind the tool, not in front
 * of it. What the user needs from a search card is which sources answered and
 * where to click; the JSON stays one fold away.
 *
 * EVERY LINK IS UNTRUSTED THIRD-PARTY TEXT. Opened in a new tab with
 * ``rel="noreferrer"``, rendered as text, never as markup.
 */
function SearchAnswerBlock({
  answer,
}: {
  answer: ReturnType<typeof extractSearchAnswer> & object;
}) {
  return (
    <div className="space-y-2" data-testid="tool-result-search">
      <div className="flex items-baseline gap-2 text-3xs text-tertiary">
        <span className="uppercase tracking-widest">Web</span>
        <span className="truncate font-mono text-fg-muted">{answer.query}</span>
        {answer.provider && (
          <span className="ml-auto shrink-0" data-testid="tool-result-search-provider">
            via {answer.provider}
          </span>
        )}
      </div>

      {answer.hits.length === 0 ? (
        <p className="rounded bg-surface px-2 py-1.5 text-3xs text-tertiary">
          {answer.message ||
            "No results. " +
              answer.attempts
                .map((a) => `${a.provider}: ${a.status}`)
                .join(" · ")}
        </p>
      ) : (
        <ol className="space-y-1.5">
          {answer.hits.map((hit, i) => (
            <li
              key={`${hit.url}-${i}`}
              className="rounded border border-border-subtle bg-surface px-2 py-1.5"
              data-testid="tool-result-search-hit"
            >
              <a
                href={hit.url}
                target="_blank"
                rel="noreferrer noopener"
                className="flex items-start gap-1.5 text-xs text-accent hover:underline"
              >
                <ExternalLink className="mt-0.5 h-3 w-3 shrink-0" aria-hidden />
                <span className="min-w-0 break-words">{hit.title}</span>
              </a>
              <p className="mt-0.5 truncate text-3xs text-tertiary">
                {hostOf(hit.url)}
                {hit.source ? ` · ${hit.source}` : ""}
                {hit.published ? ` · ${hit.published}` : ""}
              </p>
              {hit.snippet && (
                <p className="mt-1 line-clamp-3 text-3xs text-fg-muted">
                  {hit.snippet}
                </p>
              )}
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

/** A fetched page's identity. The body stays in the raw fold — it is long. */
function FetchedPageBlock({
  page,
}: {
  page: ReturnType<typeof extractFetchedPage> & object;
}) {
  return (
    <div
      className="rounded border border-border-subtle bg-surface px-2 py-1.5"
      data-testid="tool-result-page"
    >
      <a
        href={page.final_url || page.url}
        target="_blank"
        rel="noreferrer noopener"
        className="flex items-start gap-1.5 text-xs text-accent hover:underline"
      >
        <ExternalLink className="mt-0.5 h-3 w-3 shrink-0" aria-hidden />
        <span className="min-w-0 break-words">{page.title}</span>
      </a>
      <p className="mt-0.5 truncate text-3xs text-tertiary">
        {hostOf(page.final_url || page.url)}
        {page.status ? ` · HTTP ${page.status}` : ""}
        {page.chars != null ? ` · ${page.chars.toLocaleString()} chars` : ""}
        {page.truncated ? " · truncated" : ""}
      </p>
    </div>
  );
}


/**
 * What the header prints. A proxied external tool arrives as
 * ``ext__<server>__<tool>``; the server is already its own badge, so the name
 * would otherwise carry it twice.
 */
function shortToolName(name: string): string {
  if (!name.startsWith("ext__")) return name;
  const rest = name.slice("ext__".length);
  const cut = rest.indexOf("__");
  // Mirrors okuro.mcp.external_servers.split_qualified: the FIRST `__` after
  // the prefix ends the server name, everything after it is the tool's own.
  return cut > 0 && cut + 2 < rest.length ? rest.slice(cut + 2) : name;
}

function Meta({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-baseline gap-2">
      <span className="text-3xs uppercase tracking-widest text-tertiary">
        {label}
      </span>
      <span className="font-mono text-3xs text-fg-muted">{value}</span>
    </div>
  );
}

/**
 * An image a tool produced, rendered where the path string used to be.
 *
 * Hides itself on a load error rather than leaving a broken-image box: the
 * three sources this resolves (asset store, data URI, generation output
 * dir) each have a legitimate miss — an asset pruned, a file already swept —
 * and none of them is worth a visual defect on the card.
 */
function ToolResultImage({ src, alt, onOpen }: { src: string; alt: string; onOpen?: () => void }) {
  const [failed, setFailed] = useState(false);
  if (failed) return null;
  const img = (
    <img
      src={src}
      alt={alt}
      loading="lazy"
      onError={() => setFailed(true)}
      data-testid="tool-result-image"
      className="w-full rounded-md border border-border-subtle bg-surface object-contain"
    />
  );
  if (!onOpen) return img;
  // A click opens every picture of this result in the lightbox (0299d57f).
  return (
    <button type="button" onClick={onOpen} aria-label={`Open ${alt || "the picture"} full size`}
      className="block w-full cursor-zoom-in rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">
      {img}
    </button>
  );
}

/** A readable body for a tool result, capped so one card can't own the column. */
function previewResult(result: unknown): string | null {
  if (result == null) return null;
  const text =
    typeof result === "string" ? result : JSON.stringify(result, null, 2);
  if (!text || !text.trim()) return null;
  return text.length > 4000 ? `${text.slice(0, 4000)}\n…truncated` : text;
}

function previewArgs(args: Record<string, unknown>): string {
  const keys = Object.keys(args);
  if (keys.length === 0) return "no args";
  if (keys.length <= 3) return keys.join(", ");
  return `${keys.slice(0, 3).join(", ")} +${keys.length - 3}`;
}
