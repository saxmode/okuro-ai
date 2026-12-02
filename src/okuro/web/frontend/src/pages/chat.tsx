// SPDX-License-Identifier: Apache-2.0
/**
 * ``/work/chat`` and ``/work/chat/:sessionId`` — okuro's own chat.
 *
 * WHAT THIS PAGE IS NOT: a second chat engine. It renders the SAME
 * ``InlineSessionView`` a todo's Solve button opens — same SSE hook, same
 * transcript, same tool cards, same approval flow — and adds the two things
 * a chat surface needs that a Solve popout never did: a conversation LIST,
 * and a way to start one that belongs to no todo.
 *
 * THE BEARER DANCE, ONCE, BECAUSE IT IS THE PART THAT LOOKS ODD. Every
 * ``/api/sessions/{id}/*`` route is authenticated by a PER-SESSION bearer,
 * not the global API token — that is how a spawned agent's own tool calls
 * are scoped to its session. The page therefore mints one per conversation
 * (``POST /api/chat/sessions/{id}/bearer``, global-token auth) and hands it
 * to the view as a prop. It is never put in the URL: the legacy
 * ``/inline/:sessionId?t=`` form exists for share links and leaks the token
 * into browser history, which is precisely why this page does not use it.
 *
 * A FINISHED CONVERSATION IS STILL OPENABLE, read-only. The bearer route
 * mints for a terminal session too and reports ``live: false``; the view
 * then replays the transcript and the composer is disabled. Continuing a
 * finished conversation means starting a new one — the adapter that held
 * the context is gone from the server process and nothing can revive it.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate, useParams, useSearchParams } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  Check,
  Loader2,
  MessageSquarePlus,
  Pencil,
  Trash2,
  X,
  Zap,
} from "lucide-react";
import { Dock, DOCK_LIST, dockRow, useDockSelection, useDockToast, type DockItem, type DockSelection } from "@/components/ui/dock";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { StatusBadge } from "@/components/ui/status-badge";
import { toast } from "@/components/ui/toast";
import { InlineSessionView } from "@/components/inline/inline-session-view";
import { ToolSurfacesControl } from "@/components/chat/tool-surfaces";
import {
  chatApi,
  optionKey,
  type ChatModelOption,
  type ChatSessionSummary,
} from "@/lib/chat-api";
import { formatAge } from "@/lib/format";
import { groupByWhere, modelWords } from "@/shell/chat/models";
import { madeApi } from "@/lib/make-api";
import { MadeThumb } from "@/components/produce/made-thumb";
import { cn } from "@/lib/utils";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { useDrillStep } from "@/hooks/use-drill-step";

const LIST_KEY = ["chat-sessions"];

function statusTone(s: ChatSessionSummary) {
  if (s.status === "running" || s.status === "paused")
    return s.live ? "accent" : "warning";
  if (s.status === "error") return "error";
  return "neutral";
}

function statusLabel(s: ChatSessionSummary) {
  if (s.status === "running" && !s.live) return "detached";
  return s.status;
}

export function ChatPage() {
  const { sessionId } = useParams<{ sessionId?: string }>();
  const navigate = useNavigate();
  const [search, setSearch] = useSearchParams();
  const queryClient = useQueryClient();

  const list = useQuery({
    queryKey: LIST_KEY,
    queryFn: () => chatApi.list(),
    refetchInterval: 15_000,
  });

  const refreshList = useCallback(
    () => queryClient.invalidateQueries({ queryKey: LIST_KEY }),
    [queryClient],
  );

  // TWO HAND-OVER CHANNELS, AND THE DIFFERENCE MATTERS.
  //
  // In-app (PulseChat's "continue in chat", Studio Text's) passes router
  // LOCATION STATE: the seed can be several turns of a conversation, and
  // location state never enters the URL, the address bar or browser history.
  //
  // ``?prompt=`` is the DEEP-LINK form — a short seed somebody can type or
  // paste. It is stripped from the URL on mount so a reload does not re-seed
  // a prompt the user has already sent.
  //
  // THE SEED IS CAPTURED ONCE PER ARRIVAL, and read back from STATE thereafter.
  // Location state does not survive the next navigation — and this component
  // navigates (stripping the query below, opening a conversation, and
  // ``useDrillStep.open`` which overwrites state with its own ``{drill}``) — so
  // reading ``location.state`` on every render silently loses the hand-over
  // on the second one. That cost the provider and model while keeping the
  // prompt, because the prompt was already in a useState and the model was
  // not: the page would have quietly answered on the default model instead
  // of the one the user was testing.
  //
  // IT IS STATE, NOT A REF, AND THAT IS NOT A STYLE CHOICE. The seed decides
  // what this render returns — the panel's ``key`` and its four ``initial*``
  // props, and via ``seeded`` which of the two columns is on screen at all. A
  // ref holds a value React is allowed not to re-render for, so a value that
  // drives output read out of one is the defect ``react-hooks/refs`` reports
  // (eleven times here, all this one ref). React's own answer for "adjust
  // state when the thing it was derived from changes" is a guarded set during
  // render: React throws this pass away and re-renders with the new seed
  // before anything paints, so the panel still mounts once, with the seed.
  const location = useLocation();
  const locationState = location.state as
    | { prompt?: string; provider?: string; model?: string; attach?: string[] }
    | null;
  const [seed, setSeed] = useState(() => ({
    key: location.key,
    prompt: locationState?.prompt ?? search.get("prompt") ?? "",
    provider: locationState?.provider ?? search.get("provider") ?? undefined,
    model: locationState?.model ?? search.get("model") ?? undefined,
    // Made's "Use in chat" (p5, C6): the items this conversation starts with.
    attach: locationState?.attach ?? ([] as string[]),
  }));
  // THE SHELL KEEPS THIS PAGE MOUNTED between visits, so "once, on mount" is
  // not once per hand-over: a second arrival (Made's "Use in chat" after
  // the chat was already open) carries new state under a NEW location key.
  // Take it then — still captured once per arrival, never re-read.
  // A replace-navigation keeps the same state under a new key; only a
  // DIFFERENT hand-over counts as a new arrival (else the panel would reset
  // under the user's typing). The ``same`` guard is also what stops the set
  // below from looping: once taken, ``seed.key`` IS ``location.key``.
  const same = (a: { prompt?: string; provider?: string; model?: string; attach?: string[] }) =>
    (a.prompt ?? "") === seed.prompt &&
    a.provider === seed.provider &&
    a.model === seed.model &&
    JSON.stringify(a.attach ?? []) === JSON.stringify(seed.attach);
  if (locationState && location.key !== seed.key && !same(locationState) &&
      (locationState.attach?.length || locationState.prompt || locationState.provider)) {
    setSeed({
      key: location.key,
      prompt: locationState.prompt ?? "",
      provider: locationState.provider,
      model: locationState.model,
      attach: locationState.attach ?? [],
    });
  }

  // BELOW @2xl THE LIST AND THE NEW-CHAT PANEL ARE TWO SCREENS (phone audit
  // C3, 2026-09-27: at 390px the 224px list left the panel ~100px). "New" is a
  // drill step (`?compose`), so Back returns to the list; a hand-over that
  // arrives with a prompt, a model or attachments opens the panel by itself.
  const compose = useDrillStep("compose");
  const [seedDismissed, setSeedDismissed] = useState(false);
  const seeded = Boolean(seed.prompt || seed.provider || seed.attach.length);
  const composing = compose.value != null || (seeded && !seedDismissed);
  const leaveCompose = () => (compose.value != null ? compose.back() : setSeedDismissed(true));

  useEffect(() => {
    // Only the QUERY form needs stripping — location state is already
    // invisible to the URL, and calling setSearch for it would navigate and
    // throw the state away.
    const hadQuerySeed =
      search.has("prompt") || search.has("provider") || search.has("model");
    if (!hadQuerySeed) return;
    const next = new URLSearchParams(search);
    next.delete("prompt");
    next.delete("provider");
    next.delete("model");
    setSearch(next, { replace: true });
    // Intentionally once, on mount.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    // `h-full`, NOT `h-dvh` — this page lives inside the shell frame now. A
    // viewport-tall box under a topic bar and a title plate is taller than the
    // slot it sits in, which gives the frame a second scrollbar and pushes the
    // composer off the bottom. The pane it renders in is a stretched grid item
    // with a definite height, so `100%` is the slot and the two columns scroll
    // inside it exactly as they did full-page.
    //
    // `@container/chat` — EVERY WIDTH BELOW IS KEYED TO THIS BOX, NEVER THE
    // WINDOW. That is the shell's R3 rule (`shell.css`, `.c-panes > .pane`):
    // the pane moves by 252px when the side panel opens while every window
    // query stays true, so a page keyed to the window cannot tell a 758px slot
    // from a 1010px one. The container scale in `globals.css` is already root-
    // compensated, so `@2xl` IS 672px and `@5xl` IS 1024px.
    <div className="@container/chat flex h-full min-h-0 bg-surface text-fg" data-testid="chat-page">
      <ConversationList
        sessions={list.data?.sessions ?? []}
        loading={list.isLoading}
        conversationOpen={Boolean(sessionId) || composing}
        activeId={sessionId}
        onOpen={(id) => navigate(`/work/chat/${id}`)}
        onLeave={() => navigate("/work/chat")}
        onNew={() => (sessionId ? navigate("/work/chat?compose=1") : compose.open("1"))}
        onChanged={refreshList}
      />
      <div
        className={cn(
          "min-w-0 flex-1 flex-col",
          sessionId || composing ? "flex" : "hidden @2xl/chat:flex",
        )}
      >
        {sessionId ? (
          <ConversationView
            key={sessionId}
            sessionId={sessionId}
            onBack={() => navigate("/work/chat")}
          />
        ) : (
          <NewChatPanel
            key={seed.key}
            initialPrompt={seed.prompt}
            initialProvider={seed.provider}
            initialModel={seed.model}
            initialAttach={seed.attach}
            onBack={leaveCompose}
            onStarted={(id) => {
              refreshList();
              navigate(`/work/chat/${id}`);
            }}
          />
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Left rail — the conversation list
// ---------------------------------------------------------------------------

function ConversationList({
  sessions,
  loading,
  activeId,
  onOpen,
  onNew,
  onChanged,
  onLeave,
  conversationOpen,
}: {
  sessions: ChatSessionSummary[];
  loading: boolean;
  activeId?: string;
  onOpen: (id: string) => void;
  onNew: () => void;
  onChanged: () => void;
  /** the open conversation was deleted: back to the list */
  onLeave: () => void;
  conversationOpen: boolean;
}) {
  // CO-PRESENCE: the list of conversations is a step of okuro's guide (a conversation is what the user opens).
  const { ref: coListRef } = useCopresenceTarget("ui:conversations.list", "Conversations");
  const { ref: coActions } = useCopresenceTarget("ui:conversations.actions", "Conversation functions");

  // ======== THE DOCK (element mode, owner 2026-11-27): a row carries no icons of its own ========
  // A click on a conversation still opens it AND picks its row; right-click / long-press picks it
  // without opening. The bar then sits under (or over) the row with Rename · Delete. Delete leaves
  // the list at once with Undo; the DELETE is sent when the toast is gone.
  const asideRef = useRef<HTMLElement | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  // one pick per page (the Dock): a pick in the conversation lets go of this one
  const sel = useDockSelection(asideRef, scrollRef);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [hidden, setHidden] = useState<Set<string>>(() => new Set());
  const toast = useDockToast();
  const pending = useRef(new Map<string, string>());
  const seq = useRef(0);
  const unhide = useCallback((id: string) => setHidden((h) => {
    const next = new Set(h);
    next.delete(id);
    return next;
  }), []);
  const commit = useCallback((tid: string) => {
    const id = pending.current.get(tid);
    if (!id) return;
    pending.current.delete(tid);
    void chatApi.remove(id).then(
      () => { onChanged(); unhide(id); },
      (e: unknown) => {
        unhide(id);
        toast(`The conversation could not be deleted — ${e instanceof Error ? e.message : "unknown error"}`);
      },
    );
  }, [onChanged, unhide, toast]);
  const remove = (s: ChatSessionSummary) => {
    if (s.id === activeId) onLeave();
    setHidden((h) => new Set([...h, s.id]));
    const tid = `chat-delete-${++seq.current}`;
    pending.current.set(tid, s.id);
    toast(`Deleted “${s.title}”`, {
      action: { label: "Undo", onClick: () => unhide(s.id) },
      onGone: (how) => {
        if (how === "ended") commit(tid);
        else pending.current.delete(tid);
      },
    });
  };
  // the page leaving (or the tab closing): what waits is deleted now — never left half-done
  useEffect(() => {
    const waiting = pending.current;
    const flush = () => { for (const tid of [...waiting.keys()]) commit(tid); };
    window.addEventListener("pagehide", flush);
    return () => {
      window.removeEventListener("pagehide", flush);
      flush();
    };
  }, [commit]);

  const shown = sessions.filter((s) => !hidden.has(s.id));
  const pickedId = sel.selected?.key.startsWith("chat:") ? sel.selected.key.slice("chat:".length) : null;
  const picked = pickedId ? shown.find((s) => s.id === pickedId) : undefined;
  const items: DockItem[] = picked ? [
    { id: "el:rename", icon: Pencil, label: "Rename — the title becomes editable on the row", member: "ui:conversations.actions",
      onSelect: () => { sel.clear("Rename"); setRenamingId(picked.id); } },
    { id: "el:delete", icon: Trash2, label: "Delete — Undo in the message", member: "ui:conversations.actions",
      onSelect: () => { sel.clear("Delete"); remove(picked); } },
  ] : [];
  const selection: DockSelection | null = sel.selected && picked
    ? { key: sel.selected.key, element: sel.selected.element, items, onClear: (how) => sel.clear(how) }
    : null;
  const hasPick = !!picked;
  const dockRoot = useCallback((el: HTMLElement | null) => {
    const off = hasPick ? coActions(el) : undefined;
    return () => { if (typeof off === "function") off(); };
  }, [coActions, hasPick]);

  return (
    // `w-56`, `w-64` from @5xl — NUMERIC SPACING, not a rem literal. This was
    // `w-[22rem]`, written against a 16px root: under okuro's 8px root it
    // rendered 176px and clipped every title at 132px. Numeric utilities
    // multiply `--spacing`, which the KIT drives, so the list follows the
    // kit's density like every other spaced thing on the page: 56 steps is
    // 224px at the base rung and 258px under `standard`'s XL (x1.15, measured).
    // An arbitrary `[..rem]` bypasses the kit AND the root, and halves.
    //
    // BELOW @2xl (672px) AN OPEN CONVERSATION TAKES THE WHOLE WIDTH. Two
    // columns there leave the transcript under ~400px, which is where the
    // tool drawer and the composer's four controls start to collide. The
    // list comes back with the session bar's back button.
    <aside
      ref={asideRef}
      className={cn(
        "relative h-full w-full shrink-0 flex-col border-border-subtle bg-surface-subtle @2xl/chat:w-56 @2xl/chat:border-r @5xl/chat:w-64",
        conversationOpen ? "hidden @2xl/chat:flex" : "flex",
      )}
      data-testid="chat-conversation-list"
    >
      <div className="flex items-center gap-2 border-b border-border-subtle px-4 py-3">
        <span className="flex-1 text-3xs uppercase tracking-widest text-tertiary">
          Conversations · {shown.length}
        </span>
        <Button size="xs" variant="default" onClick={onNew} data-testid="chat-new">
          <MessageSquarePlus className="h-3 w-3" aria-hidden />
          New
        </Button>
      </div>
      <div ref={scrollRef} className="flex-1 overflow-y-auto px-2 py-2">
        {loading ? (
          <p className="px-2 py-6 text-center text-xs text-tertiary">Loading…</p>
        ) : shown.length === 0 ? (
          <p className="px-2 py-6 text-center text-xs text-tertiary">
            No conversations yet. Start one — it needs no todo.
          </p>
        ) : (
          <ul ref={coListRef} {...DOCK_LIST("Conversations")} data-okuro-members="[data-testid=chat-conversation-row]" className="space-y-1">
            {shown.map((s) => (
              <ConversationRow
                key={s.id}
                session={s}
                active={s.id === activeId}
                renaming={renamingId === s.id}
                onRenamed={() => setRenamingId(null)}
                onOpen={() => onOpen(s.id)}
                onChanged={onChanged}
              />
            ))}
          </ul>
        )}
      </div>
      {/* THE DOCK — the list's one bar: at a picked row it holds Rename · Delete */}
      <Dock id="chat-list" label="Conversation tools" containerRef={asideRef} groups={[]} selection={selection} rootRef={dockRoot} />
    </aside>
  );
}

function ConversationRow({
  session,
  active,
  renaming,
  onRenamed,
  onOpen,
  onChanged,
}: {
  session: ChatSessionSummary;
  active: boolean;
  /** the Dock's Rename named this row: its title box is open */
  renaming: boolean;
  onRenamed: () => void;
  onOpen: () => void;
  onChanged: () => void;
}) {
  const [draft, setDraft] = useState(session.title);
  useEffect(() => {
    if (renaming) setDraft(session.title);
  }, [renaming, session.title]);

  const rename = useMutation({
    mutationFn: (title: string) => chatApi.rename(session.id, title),
    onSuccess: () => {
      onRenamed();
      onChanged();
    },
    onError: (e: unknown) =>
      toast.error("Rename failed", {
        description: e instanceof Error ? e.message : "unknown error",
      }),
  });

  // ONE CHOICE, ONE NAME (shell/chat/models.ts modelWords): the row says what
  // the conversation runs on in the picker's words ("Fast · Claude"), never
  // "claude · haiku"; a local one says where, not which engine.
  const models = useQuery({ queryKey: ["chat-models"], queryFn: () => chatApi.models(), staleTime: 30_000 });
  const local = session.provider === "local";
  const subtitle = [
    local ? "this computer" : modelWords({ provider: session.provider, model: session.model ?? null }, models.data?.options ?? []).line,
    session.last_event_at ? formatAge(session.last_event_at) : null,
  ]
    .filter(Boolean)
    .join(" · ");

  return (
    <li
      className={cn(
        "rounded-md border px-2.5 py-2",
        active
          ? "border-accent/50 bg-surface-elevated"
          : "border-transparent hover:border-border-subtle hover:bg-surface-elevated",
      )}
      data-testid="chat-conversation-row"
      data-session-id={session.id}
      // the list's Dock: this row is an element it comes to — a click (or Enter) still opens the
      // conversation and picks the row; while its title box is open it is a form, not an element
      {...(renaming ? {} : dockRow(`chat:${session.id}`, { onOpen, shape: "option" }))}
    >
      {renaming ? (
        <div className="flex items-center gap-1.5">
          <Input
            autoFocus
            value={draft}
            aria-label="Conversation title"
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && draft.trim()) rename.mutate(draft.trim());
              if (e.key === "Escape") {
                e.stopPropagation();
                onRenamed();
                setDraft(session.title);
              }
            }}
            className="h-7 text-xs"
          />
          <Button
            size="xs"
            variant="default"
            aria-label="Save title"
            disabled={!draft.trim() || rename.isPending}
            onClick={() => rename.mutate(draft.trim())}
          >
            <Check className="h-3 w-3" aria-hidden />
          </Button>
        </div>
      ) : (
        // the row opens the conversation (dockRow onOpen): the title is words, not a second control
        <div
          className="block w-full cursor-pointer text-left"
          data-testid="chat-open-conversation"
          aria-label={`Open ${session.title}`}
        >
          {/* TWO LINES, NOT ONE. A title here is the user's own first
              prompt, and the first few words of three prompts that start
              "search okuro memory for…" are the same few words — one
              truncated line made them indistinguishable. `title` carries the
              whole string for the rest. */}
          <span
            className="line-clamp-2 break-words text-xs font-medium text-fg"
            title={session.title}
          >
            {session.title}
          </span>
          <span className="mt-0.5 block truncate text-3xs text-tertiary" title={subtitle}>
            {subtitle}
          </span>
        </div>
      )}

      <div className="mt-1.5 flex items-center gap-1.5">
        <StatusBadge
          tone={statusTone(session)}
          label={statusLabel(session)}
          showDot
        />
        {session.kind === "todo" && (
          <StatusBadge tone="info" label="todo" />
        )}
      </div>
    </li>
  );
}

// ---------------------------------------------------------------------------
// Right — a conversation, or the composer that starts one
// ---------------------------------------------------------------------------

function ConversationView({
  sessionId,
  onBack,
}: {
  sessionId: string;
  onBack: () => void;
}) {
  // Minted per conversation, kept out of the URL. `staleTime: Infinity`
  // because re-minting rotates the stored hash — a second mint would
  // invalidate the token the open SSE stream is already using.
  const bearer = useQuery({
    queryKey: ["chat-bearer", sessionId],
    queryFn: () => chatApi.bearer(sessionId),
    staleTime: Infinity,
    gcTime: 5 * 60_000,
    retry: 1,
  });

  if (bearer.isLoading) {
    return (
      <div className="flex h-full items-center justify-center text-sm text-tertiary">
        Opening conversation…
      </div>
    );
  }
  if (bearer.isError || !bearer.data) {
    return (
      <div className="flex h-full items-center justify-center px-8 text-center text-sm text-tertiary">
        Could not open this conversation.
      </div>
    );
  }

  return (
    <>
      <div
        className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-border-subtle bg-surface-subtle px-3 py-2 @2xl/chat:flex-nowrap @2xl/chat:px-6"
        data-testid="chat-session-bar"
      >
        {/* Only where the list is hidden — see ConversationList. */}
        <Button
          size="xs"
          variant="ghost"
          onClick={onBack}
          className="@2xl/chat:hidden"
          aria-label="Back to conversations"
          data-testid="chat-back"
        >
          <ArrowLeft className="h-3 w-3" aria-hidden />
          Conversations
        </Button>
        <span
          // Narrow: the note takes its own line under the back link and the
          // tools control, instead of a 7-line column between them.
          className="order-last basis-full text-3xs text-tertiary @2xl/chat:order-none @2xl/chat:basis-auto @2xl/chat:flex-1"
          data-testid={bearer.data.live ? "chat-live-banner" : "chat-replay-banner"}
        >
          {bearer.data.live
            ? "Live — okuro's tools run behind the approval gate."
            : `Replay only — this conversation is ${bearer.data.status} and its ` +
              "agent is no longer running. Start a new chat to continue the thread."}
        </span>
        <ToolSurfacesControl sessionId={sessionId} />
      </div>
      <InlineSessionView
        sessionId={sessionId}
        bearer={bearer.data.bearer}
        className="min-h-0 flex-1"
        calm
      />
    </>
  );
}

function NewChatPanel({
  initialPrompt,
  initialProvider,
  initialModel,
  initialAttach,
  onBack,
  onStarted,
}: {
  initialPrompt?: string;
  initialProvider?: string;
  initialModel?: string;
  initialAttach?: string[];
  /** Back to the conversation list — narrow containers only. */
  onBack?: () => void;
  onStarted: (sessionId: string) => void;
}) {
  const [prompt, setPrompt] = useState(initialPrompt ?? "");
  const [attach, setAttach] = useState<string[]>(initialAttach ?? []);
  const [picked, setPicked] = useState<string | null>(
    initialProvider ? `${initialProvider}:${initialModel ?? ""}` : null,
  );

  const models = useQuery({
    queryKey: ["chat-models"],
    queryFn: () => chatApi.models(),
    staleTime: 30_000,
  });

  // A HAND-OVER CAN NAME A MODEL THE PICKER DOES NOT LIST, and dropping it
  // would be the whole point of the hand-over lost. Studio Text passes the
  // BUNDLE ID the user was testing; the picker lists local models by TIER
  // alias, so the two never match by key — and the gateway resolves either
  // (`gateway.resolve_model`: an activated bundle id or a tier alias). So the
  // seeded choice is added as its own row rather than silently replaced by
  // the default.
  //
  // `?? []` LIVES INSIDE THE MEMO, not above it. Held outside, the fallback
  // built a FRESH empty array on every render while the query was loading or
  // errored, so a dependency on it changed every time and this memo — plus
  // `defaultKey` and `groups`, which depend on its result — recomputed on
  // every render. Depending on `models.data?.options` instead is the same
  // value with a stable identity.
  const options = useMemo(() => {
    const serverOptions = models.data?.options ?? [];
    if (!initialProvider) return serverOptions;
    const key = `${initialProvider}:${initialModel ?? ""}`;
    if (serverOptions.some((o) => optionKey(o) === key)) return serverOptions;
    const local = initialProvider === "local";
    const seeded: ChatModelOption = {
      provider: initialProvider,
      model: initialModel ?? null,
      // A local hand-over carries an engine id — never shown outside Details.
      label: local
        ? "On this computer"
        : `${initialProvider}${initialModel ? ` · ${initialModel}` : ""}`,
      group: local ? "On this computer" : "Your cloud assistants",
      details: local && initialModel ? [{ label: "Engine", value: initialModel }] : [],
      available: true,
      detail: "carried over from where you were",
      default: false,
    };
    return [seeded, ...serverOptions];
  }, [models.data?.options, initialProvider, initialModel]);

  const defaultKey = useMemo(() => {
    const flagged = options.find((o) => o.default);
    return flagged ? optionKey(flagged) : null;
  }, [options]);
  const selectedKey = picked ?? defaultKey;
  const selected = options.find((o) => optionKey(o) === selectedKey) ?? null;

  // THE PANEL'S WORDS (shell/chat/models.ts): one choice has one name on
  // every surface — "Fast · Claude", not "claude · haiku" here and "Fast"
  // there. Grouped by where it answers.
  const groups = useMemo(() => groupByWhere(options), [options]);

  const start = useMutation({
    mutationFn: () =>
      chatApi.create({
        provider: selected?.provider ?? models.data?.default_provider ?? "claude",
        model: selected ? selected.model : (models.data?.default_model ?? null),
        message: prompt.trim() || null,
        attach,
      }),
    onSuccess: (res) => {
      // Auto (or a long message) decided where this runs — say so once.
      if (res.choice_reason) toast(res.choice_reason);
      onStarted(res.session_id);
    },
    onError: (e: unknown) =>
      toast.error("Could not start the chat", {
        description: e instanceof Error ? e.message : "unknown error",
      }),
  });

  return (
    // `max-w-3xl` (768px) was `max-w-[52rem]` — 416px under the 8px root, the
    // same halving as the list. `@container/newchat` because the model grid
    // below must key to THIS column, which is the slot minus the list, not to
    // the chat's full width.
    <div className="flex h-full flex-col overflow-y-auto px-4 py-4 @2xl/chat:px-8 @2xl/chat:py-8" data-testid="chat-new-panel">
      <div className="@container/newchat mx-auto w-full max-w-3xl space-y-6">
        {onBack && (
          <Button
            size="xs"
            variant="ghost"
            onClick={onBack}
            className="-ml-2 min-h-11 @2xl/chat:hidden"
            aria-label="Back to conversations"
          >
            <ArrowLeft className="h-3 w-3" aria-hidden />
            Conversations
          </Button>
        )}
        <div>
          {/* `h2`, NOT `h1` — R1: the ONE `<h1>` at this address is the
              shell's plate title ("Chat"), and every other leaf obeys it. Full
              page this was the document's heading; in the frame it is a panel
              inside one, and the live gate measured exactly that: 6 headings at
              `/work/chat` where the plate's five are the whole budget. */}
          <h2 className="text-lg text-fg">New chat</h2>
          <p className="mt-1 text-xs text-tertiary">
            Full okuro tools, the approval gate, and a transcript that
            survives a reload. No todo required.
          </p>
        </div>

        <section className="space-y-2" data-testid="chat-model-picker">
          <h2 className="text-3xs uppercase tracking-widest text-tertiary">
            Who answers
          </h2>
          {models.isLoading ? (
            <p className="text-xs text-tertiary">Loading…</p>
          ) : options.length === 0 ? (
            <p className="text-xs text-tertiary">
              Nothing can answer yet. Set up Write in Produce, or sign in to a cloud assistant.
            </p>
          ) : (
            groups.map(([group, items]) => (
              <div key={group} className="space-y-1">
                <p className="pt-2 text-3xs uppercase tracking-widest text-fg-subtle">
                  {group}
                </p>
                {/* `@xl/newchat` (576px), NOT `sm:`. `sm:` is the WINDOW,
                    and under the 8px root it is true at 384px — so the grid
                    was two columns at every size okuro runs at, ~206px each,
                    and 8 of 11 model names were cut. The three Qwen tiers
                    rendered as the same "Qwen3.8-…". */}
                <ul className="grid gap-1 @xl/newchat:grid-cols-2">
                  {items.map((o) => {
                    const key = optionKey(o);
                    const on = key === selectedKey;
                    const words = modelWords(o, options);
                    return (
                      <li
                        key={key}
                        className={cn(
                          "flex h-full flex-col rounded-md border transition-colors",
                          on
                            ? "border-accent/60 bg-surface-elevated"
                            : "border-border-subtle hover:bg-surface-elevated",
                        )}
                      >
                        <button
                          type="button"
                          role="radio"
                          aria-checked={on}
                          disabled={!o.available}
                          onClick={() => setPicked(key)}
                          data-testid="chat-model-option"
                          data-option-key={key}
                          className={cn(
                            "flex w-full flex-1 items-start gap-2 px-3 py-2 text-left",
                            !o.available && "opacity-40",
                          )}
                        >
                          {/* WRAP, NEVER TRUNCATE. A model name is the
                              one thing this control exists to show, and the
                              ones that matter are the long ones —
                              "Qwen3.8-27B-OBLITERATED (Q4_K_M)". A second
                              line costs 20px; a cut name costs the choice. */}
                          <span className="min-w-0 flex-1">
                            <span className="block break-words text-xs text-fg" title={words.title}>
                              {words.name}
                              {words.model ? (
                                <span className="ml-1.5 text-3xs text-tertiary" data-testid="chat-model-name">
                                  {words.model}
                                </span>
                              ) : null}
                            </span>
                            {o.detail && (
                              <span className="block break-words text-3xs text-tertiary">
                                {o.detail}
                              </span>
                            )}
                            {o.note ? (
                              <span className="block break-words text-3xs text-tertiary" data-testid="chat-model-note">
                                {o.note}
                              </span>
                            ) : !o.available ? (
                              <span className="block text-3xs text-tertiary">
                                not available on this machine
                              </span>
                            ) : null}
                          </span>
                          {o.warm ? (
                            <span
                              className="inline-flex items-center gap-1 text-3xs text-success"
                              title="an engine is already serving this model"
                              data-testid="chat-model-warm"
                            >
                              <Zap className="h-3 w-3" aria-hidden />
                              warm
                            </span>
                          ) : null}
                          {on && <Check className="h-3.5 w-3.5 text-accent" aria-hidden />}
                        </button>
                        {/* The folded Details: the ONLY place an engine name
                            is shown (okuro-ai-abilities X1). */}
                        {o.details && o.details.length > 0 && (
                          <details className="px-3 pb-2 text-3xs text-tertiary" data-testid="chat-model-details">
                            <summary className="cursor-pointer hover:text-fg">Details</summary>
                            <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5">
                              {o.details.map((d) => (
                                <div key={d.label} className="contents">
                                  <dt>{d.label}</dt>
                                  <dd className="break-words text-fg-muted">{d.value}</dd>
                                </div>
                              ))}
                            </dl>
                          </details>
                        )}
                      </li>
                    );
                  })}
                </ul>
              </div>
            ))
          )}
        </section>

        <section className="space-y-2">
          <h2 className="text-3xs uppercase tracking-widest text-tertiary">
            First message
          </h2>
          {attach.length > 0 && (
            <AttachedItems ids={attach} onRemove={(id) => setAttach((a) => a.filter((x) => x !== id))} />
          )}
          <textarea
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            rows={5}
            aria-label="First message"
            placeholder="Ask okuro anything. It can use its own tools."
            className={cn(
              "w-full rounded-md border border-border bg-surface px-3 py-2 text-sm",
              "focus-visible:outline-none focus-visible:border-accent focus-visible:ring-2 focus-visible:ring-accent/30",
            )}
          />
          <div className="flex items-center gap-3">
            <Button
              variant="default"
              disabled={start.isPending || options.length === 0}
              onClick={() => start.mutate()}
              data-testid="chat-start"
            >
              {start.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
              ) : null}
              Start chat
            </Button>
            <span className="text-3xs text-tertiary" title={selected ? modelWords(selected, options).title : undefined}>
              {selected ? modelWords(selected, options).line : "picking a default"}
            </span>
          </div>
        </section>
      </div>
    </div>
  );
}

/** Made items the conversation starts with ("Use in chat"), removable. */
function AttachedItems({ ids, onRemove }: { ids: string[]; onRemove: (id: string) => void }) {
  return (
    <ul className="flex flex-wrap gap-2" data-testid="chat-attached">
      {ids.map((id) => (
        <AttachedItem key={id} id={id} onRemove={() => onRemove(id)} />
      ))}
    </ul>
  );
}

function AttachedItem({ id, onRemove }: { id: string; onRemove: () => void }) {
  const item = useQuery({ queryKey: ["made", "item", id], queryFn: () => madeApi.get(id) });
  return (
    <li className="flex w-44 items-center gap-2 rounded-md border border-border-subtle bg-surface-subtle p-1.5">
      <div className="w-12 shrink-0">{item.data ? <MadeThumb item={item.data} /> : null}</div>
      <span className="min-w-0 flex-1 truncate text-xs text-fg" title={item.data?.name}>
        {item.data?.name ?? "From Made"}
      </span>
      <Button size="xs" variant="ghost" aria-label="Remove" onClick={onRemove}>
        <X className="h-3 w-3" aria-hidden />
      </Button>
    </li>
  );
}

export default ChatPage;
