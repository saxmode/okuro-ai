// SPDX-License-Identifier: Apache-2.0
/**
 * THE CHAT SIDE PANEL — okuro's chat beside every page, first slice.
 *
 * OWNER RULINGS (2026-10-13, memory d6c51d0a), each one a line below:
 *   D1  the trigger sits IN the bottom-right plate (Corner.tsx, via
 *       CornerActions); opening slides the window content LEFT and the panel
 *       takes the freed space — one token, `--sh-right-edge` (panel-state.ts).
 *       Cmd/Ctrl+J toggles. Width is per viewer.
 *   D2  the session bootstraps with the FULL packet (the server's chat spawn
 *       tells it to); the COST CARD is shown before the first message spawns.
 *   D3  ONE session per window, alive while the window lives (sessionStorage);
 *       slash commands from ONE registry (`shell/chat/slash.ts`); typing `/`
 *       opens the menu of all of them (ruling 2026-10-14), `/model ` lists
 *       the models, `/tools ` the sections.
 *   D4  default model Sonnet when claude is offered, else what the bridge has;
 *       the picker is the chat page's own option list (`/api/chat/models`).
 *   D5  the view packet is pushed on every route/view change and rides each
 *       turn; the server injects it once per change, outside user_echo.
 *
 * PHASE 2 (owner rulings 2026-10-13, memory 03fba544):
 *   R2  the session's TOOL SCOPE is the page it was opened on (core + that
 *       section), shown in the header (`12 tools · Knowledge`); `/tools all`
 *       widens it, `/tools <section>` re-scopes — both re-attach.
 *   R4  ACT IN CONTEXT: the session's own events drive the ACTION ROUTER
 *       (`shell/chat/action-router.ts`) — it moves the UI to what the chat is
 *       doing and feeds `ui_stream` content to the page. Armed by a send.
 *   R6  the PHONE frame hosts it too, as a full-screen sheet opened from the
 *       panel sheet's toolbar (PhoneShell) — no squeeze, no shortcut. With
 *       co-presence on, the sheet lowers to a PEEK while okuro is out on the
 *       page and rises when it is home (ChatPeek, shell/chat/peek.ts).
 *
 * THE CALM HEADER (option A, owner pick 2026-11-04): mark · title · ⋯ · ×.
 *   The mark carries the 5-hour budget as a thin ring (grey until 80 %, the
 *   warning colour from 80 %, exact numbers on hover/focus) and the session's
 *   state as its one dot. ⋯ holds the model (in plain words — "Fast · Claude",
 *   `shell/chat/models.ts` modelWords), the tool set (/tools), new session,
 *   reconnect okuro and stop. Pieces: ChatPanelHeader.tsx.
 *
 * TWO SETTINGS ON TOP (owner 2026-11-04), one row under the header:
 *   All okuro tools  on = the session is unscoped (`/tools all`); off = the
 *                    page's section + core. A change re-attaches (the CLI
 *                    lists tools once, at MCP connect).
 *   Auto-approve     every call that would ASK runs without a card — okuro's
 *                    writes and deletes, outside servers, Bash/Edit/Write.
 *                    Decided in the ONE approval gate (migration 245); holds
 *                    from the next call, and switching it on approves the
 *                    cards already waiting. A refused tool stays refused.
 *   The running session's row is the truth; the viewer's last choice
 *   (localStorage) is what the NEXT session starts with.
 *
 * CO-PRESENCE SPIKE (owner pick 2026-11-04): a third switch, "okuro on the
 * page", sends the session's tool events to shell/chat/copresence.ts, which
 * moves the okuro blob (CopresenceLayer) to the note a tool touches.
 *
 * HOSTED IN `Frame.tsx`, OUTSIDE `.app`, so it survives every route change and
 * the signed-off `App.tsx` learns nothing about it. The transcript is the SAME
 * `InlineSessionView` the chat leaf uses — the streaming client is not forked;
 * the panel only adds four optional seams to it.
 */
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { useLocation, useNavigate } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronUp, Loader2, X } from "lucide-react";
import { InlineSessionView } from "@/components/inline/inline-session-view";
import { CalmHeader, sessionTitle, type SessionHeaderContext } from "@/components/inline/session-header";
import { MessageInput } from "@/components/inline/message-input";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { chatApi, optionKey, type ChatModelOption } from "@/lib/chat-api";
import { cancelSession, postView, reattachSession, sendInput } from "@/lib/inline-api";
import { errorParts } from "@/lib/error-toast";
import { quotaApi } from "@/lib/quota-api";
import {
  applyRightEdge,
  clampPanelWidth,
  isPanelShortcut,
  loadAllTools,
  loadAutoApprove,
  loadCopresence,
  loadModel,
  loadOpen,
  loadSessionId,
  loadWidth,
  saveAllTools,
  saveAutoApprove,
  saveCopresence,
  saveModel,
  saveOpen,
  saveSessionId,
  saveWidth,
  type ModelChoice,
} from "../chat/panel-state";
import { matchModel, modelWords, pickDefaultModel } from "../chat/models";
import { fiveHourBudget } from "../chat/budget";
import { ChatPanelContext, type AskOptions } from "../chat/panel-context";
import { parseSlash, SLASH_HELP, slashMenu, type SlashArgOptions } from "../chat/slash";
import { buildViewPacket, packetItems, packetKey, useViewContextVersion, type ViewPacket } from "../chat/view-context";
import { pageItems } from "../chat/watch";
import { createActionRouter, type ActionRouter, type RouterEvent } from "../chat/action-router";
import { copresence, listPoints, useCopresenceTarget, type CoEvent } from "../chat/copresence";
import { guide, guidePacket } from "../chat/guide";
import { stageWords } from "../chat/stage-words";
import { phonePeek, usePhonePeek } from "../chat/peek";
import { guardStage } from "../chat/stage-guard";
import { CopresenceLayer } from "./CopresenceLayer";
import { OkuroMark, PanelMenu, type MarkState } from "./ChatPanelHeader";
import { OkuroAnnouncer } from "./OkuroAnnouncer";
import { TourCard } from "./TourCard";
import { useTour } from "../tour/player";

/**
 * Owns open/width, the layout token and the shortcut. On the PHONE frame
 * (`phone`) the panel is a full-screen sheet: nothing to squeeze, so the token
 * stays 0 and Cmd/Ctrl+J does nothing; it opens from the panel sheet's toolbar.
 * `enabled={false}` hosts no panel at all.
 *
 * `hidden` — the desktop corner is collapsed (owner 2026-11-04): the panel is
 * not shown, but its own open memory is untouched, so reopening the corner
 * brings the chat back as it was. Cmd/Ctrl+J is an explicit ask and wins: it
 * calls `onReveal` (the host reopens the corner) and opens the chat. Without
 * `onReveal` it does nothing while hidden — an invisible toggle would only
 * change what reappears later.
 */
export function ChatPanelProvider({
  enabled,
  phone = false,
  hidden = false,
  onReveal,
  children,
}: {
  enabled: boolean;
  phone?: boolean;
  hidden?: boolean;
  onReveal?: () => void;
  children: ReactNode;
}) {
  // A phone starts closed: a full-screen sheet restored over the page on a
  // reload would hide the page the user came back to.
  const [open, setOpenState] = useState(() => enabled && !phone && loadOpen());
  const [width, setWidth] = useState(() => loadWidth(window.innerWidth));
  // FOCUS ON OPEN, FOCUS BACK ON CLOSE (lib/composer-focus.ts). Opening is an
  // explicit ask, so the composer takes focus (bumped nonce -> ChatPanel's
  // effect, after the commit that lifts `inert`). Closing with the caret in
  // the panel hands focus back to where it was before the open — `inert`
  // would otherwise drop it on <body>.
  const [openNonce, setOpenNonce] = useState(0);
  const returnTo = useRef<HTMLElement | null>(null);

  const setOpen = useCallback((next: boolean) => {
    const panel = document.querySelector('[data-testid="chat-panel"]');
    const active = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const inside = !!panel && !!active && panel.contains(active);
    if (next && !inside) returnTo.current = active && active !== document.body ? active : null;
    setOpenState(next);
    saveOpen(next);
    if (next) setOpenNonce((n) => n + 1);
    else if (inside) {
      const target = returnTo.current;
      requestAnimationFrame(() => {
        if (target?.isConnected) target.focus({ preventScroll: true });
        else active?.blur();
      });
    }
  }, []);
  const toggle = useCallback(() => setOpen(!open), [open, setOpen]);
  // A PAGE'S REQUEST (ChatPanelState.ask): open — revealing a collapsed corner
  // first — and hand the text to the panel, which sends or holds it.
  const [asked, setAsked] = useState<{ text: string; n: number; opts?: AskOptions } | null>(null);
  const ask = useCallback(
    (text: string, opts?: AskOptions) => {
      if (hiddenRef.current && revealRef.current) revealRef.current();
      setOpen(true);
      setAsked({ text, n: Date.now(), opts });
    },
    [setOpen],
  );
  // The co-presence switch is per viewer, on both frames (the phone's form is
  // the peek: ChatPeek below, shell/chat/peek.ts).
  useEffect(() => {
    copresence.setEnabled(enabled && loadCopresence());
  }, [enabled]);

  const shown = enabled && open && !hidden;
  // okuro lives in the chat while the panel is open: the blob moves in and out with it.
  useEffect(() => {
    copresence.setOpen(shown);
  }, [shown]);
  const openRef = useRef(open);
  useEffect(() => {
    openRef.current = open;
  }, [open]);
  const hiddenRef = useRef(hidden);
  const revealRef = useRef(onReveal);
  useEffect(() => {
    hiddenRef.current = hidden;
    revealRef.current = onReveal;
  }, [hidden, onReveal]);
  useEffect(() => {
    applyRightEdge(shown && !phone, width);
  }, [shown, width, phone]);
  useEffect(() => () => applyRightEdge(false, width), []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!enabled || phone) return undefined;
    const onKey = (e: KeyboardEvent) => {
      if (!isPanelShortcut(e)) return;
      e.preventDefault();
      if (hiddenRef.current) {
        // Hidden by a collapsed corner: reveal it and open the chat, or do
        // nothing when the host cannot reveal (see the doc comment above).
        if (!revealRef.current) return;
        revealRef.current();
        setOpen(true);
        return;
      }
      setOpen(!openRef.current);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [enabled, phone, setOpen]);

  const value = useMemo(
    () => (enabled ? { open: shown, toggle, setOpen, ask } : null),
    [enabled, shown, toggle, setOpen, ask],
  );
  return (
    <ChatPanelContext.Provider value={value}>
      {children}
      {enabled ? (
        <ChatPanel
          open={shown}
          openNonce={openNonce}
          asked={asked}
          phone={phone}
          width={width}
          onResize={(px) => {
            const w = clampPanelWidth(px, window.innerWidth);
            setWidth(w);
            saveWidth(w);
          }}
          onClose={() => setOpen(false)}
        />
      ) : null}
      {enabled && phone ? <ChatPeek onClose={() => setOpen(false)} /> : null}
      {enabled ? <CopresenceLayer phone={phone} /> : null}
      {enabled ? <OkuroAnnouncer /> : null}
    </ChatPanelContext.Provider>
  );
}

// ── okuro's stage (co-presence spike) ────────────────────────────────

const setCoDecider = (fn: Parameters<typeof copresence.setDecider>[0]) => copresence.setDecider(fn);

/** The upper third of the chat: okuro's home. The blob itself is drawn by
 *  CopresenceLayer over this box, so one element can fly in and out of it. */
function OkuroStage() {
  const words = useSyncExternalStore(copresence.subscribe, () => stageWords(copresence.get()));
  return (
    <div className="co-stage" data-okuro-stage data-testid="okuro-stage">
      {/* The glass okuro sits in (chat-panel.css); an element, so the click
          guard can measure it (chat/stage-guard.ts). */}
      <span className="co-lens" data-okuro-lens aria-hidden="true" />
      <span className="co-stage-caption" data-testid="okuro-stage-caption">{words}</span>
    </div>
  );
}

/**
 * THE PEEK — the phone's form of the stage while okuro is out on the page
 * (shell/chat/peek.ts has the machine and the rulings). A slim bar at the
 * bottom: okuro's spot (`[data-okuro-peek]`, where CopresenceLayer lands the
 * blob), the stage's caption, and a close. The whole bar raises the sheet.
 *
 * It feeds the machine from the store (out / home), from the page (a pointer
 * down anywhere but the peek, the layer's tag and the chat itself is "the user
 * touched the page") and from the panel (close). Phone frame only.
 */
function ChatPeek({ onClose }: { onClose(): void }) {
  const peek = usePhonePeek();
  const live = useSyncExternalStore(copresence.subscribe, () => copresence.get().enabled && copresence.get().open);
  const out = useSyncExternalStore(copresence.subscribe, () => copresence.get().at !== null);
  const words = useSyncExternalStore(copresence.subscribe, () => stageWords(copresence.get()));
  const raiseRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    phonePeek.send(live ? { type: out ? "out" : "home" } : { type: "close" });
  }, [live, out]);
  useEffect(() => () => phonePeek.send({ type: "close" }), []);

  // THE USER TOUCHED THE PAGE: the sheet stays at the peek when okuro is home.
  useEffect(() => {
    if (!peek.lowered) return undefined;
    const onDown = (e: PointerEvent) => {
      const t = e.target instanceof Element ? e.target : null;
      if (t?.closest(".chat-peek, .co-tagbox, [data-testid='chat-panel']")) return;
      phonePeek.send({ type: "touch" });
    };
    document.addEventListener("pointerdown", onDown, { capture: true });
    return () => document.removeEventListener("pointerdown", onDown, { capture: true });
  }, [peek.lowered]);

  // THE KEYBOARD GOES DOWN WITH THE SHEET. The sheet turns inert as it lowers;
  // a caret left in its composer would keep the keyboard over the page okuro is
  // working on, so focus moves to the peek (a button: no keyboard).
  useLayoutEffect(() => {
    if (!peek.lowered) return;
    const panel = document.querySelector('[data-testid="chat-panel"]');
    const active = document.activeElement;
    if (panel && active instanceof HTMLElement && panel.contains(active)) raiseRef.current?.focus({ preventScroll: true });
  }, [peek.lowered]);

  return (
    <div
      className="chat-peek"
      data-testid="chat-peek"
      data-shown={peek.lowered ? "" : undefined}
      inert={!peek.lowered}
    >
      <button
        ref={raiseRef}
        type="button"
        className="chat-peek-raise"
        aria-label={`Show the chat — ${words}`}
        data-testid="chat-peek-raise"
        onClick={() => phonePeek.send({ type: "tap", out: copresence.get().at !== null })}
      >
        <span className="chat-peek-spot" data-okuro-peek aria-hidden="true" />
        <span className="chat-peek-caption" data-testid="chat-peek-caption">{words}</span>
        <ChevronUp className="chat-peek-up" aria-hidden="true" />
      </button>
      <button type="button" className="chat-peek-close" aria-label="Close chat" data-testid="chat-peek-close" onClick={onClose}>
        <X aria-hidden="true" />
      </button>
    </div>
  );
}

/** The view packet plus what is on the page right now: its items (rows,
 *  cards — shell/chat/watch.ts), and with okuro on the page the controls it
 *  may show (ui_point). */
function withPoints<T extends object>(packet: T): T {
  const items = packetItems(pageItems(), packet as Partial<ViewPacket>);
  let out = items.length ? ({ ...packet, items } as T) : packet;
  // The guide the user is following: where they are, what each step got
  // (shell/chat/guide.ts) — the next turn knows without a model call per step.
  const g = guidePacket();
  if (g) out = { ...out, guide: g } as T;
  if (!copresence.get().enabled) return out;
  const points = listPoints();
  return points.length ? ({ ...out, points } as T) : out;
}

/** Where the guide is, as a key: a finished step changes it (the packet is re-posted). */
function guideKey(): string {
  const g = guide.get();
  return g.plan ? `${g.plan.id}:${g.status}:${g.index}:${g.results.length}` : "";
}

// ── the panel ─────────────────────────────────────────────────────────

interface Session {
  id: string;
  bearer: string;
  provider: string;
  model: string | null;
  live: boolean;
  /** The session row's Auto-approve switch. */
  autoApprove: boolean;
  /** A title someone gave it (a rename on the chat page); else derived. */
  title?: string | null;
}

function ChatPanel({
  open,
  openNonce,
  asked = null,
  phone = false,
  width,
  onResize,
  onClose,
}: {
  open: boolean;
  openNonce: number;
  /** a page's request (ChatPanelState.ask): sent, or held behind the cost line */
  asked?: { text: string; n: number; opts?: AskOptions } | null;
  phone?: boolean;
  width: number;
  onResize(px: number): void;
  onClose(): void;
}) {
  const { pathname, search } = useLocation();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const asideRef = useRef<HTMLElement>(null);
  const peek = usePhonePeek();
  const lowered = phone && open && peek.lowered;
  // The composer takes focus on every open (desktop; on a phone the keyboard
  // would cover the sheet the user opened to read).
  useEffect(() => {
    if (!openNonce || phone) return;
    asideRef.current
      ?.querySelector<HTMLTextAreaElement>('[data-testid="composer"] textarea')
      ?.focus({ preventScroll: true });
  }, [openNonce, phone]);
  // ONE ROUTER PER PANEL, kept across re-attach remounts so its seq cursor
  // keeps a replay from acting twice (action-router.ts). Armed by a send.
  const routerRef = useRef<ActionRouter | null>(null);
  if (routerRef.current == null) {
    routerRef.current = createActionRouter({
      navigate: (to) => navigate(to),
      here: () => window.location.pathname + window.location.search,
      invalidate: (key) => void qc.invalidateQueries({ queryKey: [...key] }),
    });
  }
  // Co-presence opens an item's page through the same router.
  useEffect(() => {
    copresence.setNavigator((to) => navigate(to));
    return () => copresence.setNavigator(null);
  }, [navigate]);
  const onStreamEvent = useCallback((e: unknown) => {
    routerRef.current?.handle(e as RouterEvent);
    copresence.handle(e as CoEvent);
  }, []);
  const viewVersion = useViewContextVersion();
  // A step of a guide finished: the packet carries it (re-posted below).
  const guideRev = useSyncExternalStore(guide.subscribe, guideKey);
  const [session, setSession] = useState<Session | null>(null);
  // okuro follows THIS session's turn (copresence.ts setSession: its own seq line).
  useEffect(() => copresence.setSession(session?.id ?? null), [session?.id]);
  const [mountKey, setMountKey] = useState(0);
  const [notice, setNotice] = useState<{ title: string; body?: string } | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [picked, setChoice] = useState<ModelChoice | null>(null);
  // THE TWO SETTINGS' defaults for the next session (see the header).
  const [allToolsPref, setAllToolsPref] = useState(loadAllTools);
  const [autoPref, setAutoPref] = useState(loadAutoApprove);
  const [settingBusy, setSettingBusy] = useState<"tools" | "approve" | null>(null);
  const [coOn, setCoOn] = useState(loadCopresence);
  // THE GUIDED TOUR plays here once it has flown okuro into the chat (its
  // `chat` stage, shell/tour/player.ts — it starts home in the side panel):
  // okuro's stage shows, whatever the "okuro on the page" switch says, and
  // its card (TourCard) holds the step's words and controls.
  const tourView = useTour();
  const touring = (tourView.phase === "starting" || tourView.phase === "playing") && tourView.stage === "chat";
  const stageOn = coOn || touring;
  // The stage takes no pointer (a wheel or a finger on it scrolls the chat under
  // it); nothing hidden under it takes a click (chat/stage-guard.ts).
  useEffect(() => (stageOn && asideRef.current ? guardStage(asideRef.current) : undefined), [stageOn]);

  const models = useQuery({ queryKey: ["chat-models"], queryFn: chatApi.models, enabled: open, staleTime: 60_000 });
  const options = useMemo(() => models.data?.options ?? [], [models.data]);
  // The user's pick, else the D4 default — derived, never copied into state.
  const choice = useMemo<ModelChoice | null>(() => {
    if (picked) return picked;
    if (!models.data) return null;
    return pickDefaultModel(options, loadModel(), {
      provider: models.data.default_provider,
      model: models.data.default_model,
    });
  }, [picked, models.data, options]);

  // Reattach to this window's session after a reload (D3).
  useEffect(() => {
    const id = loadSessionId();
    if (!id || session) return;
    chatApi
      .bearer(id)
      .then((b) =>
        chatApi.get(id).then((s) =>
          setSession({
            id,
            bearer: b.bearer,
            provider: s.provider,
            model: s.model ?? null,
            live: b.live,
            autoApprove: !!s.auto_approve,
            title: s.titled ? s.title : null,
          }),
        ),
      )
      .catch(() => saveSessionId(null));
  }, [session]);

  const packet = useMemo(
    () => buildViewPacket(pathname, search),
    // viewVersion: a page changed what it publishes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [pathname, search, viewVersion],
  );
  const packetRef = useRef(packet);
  useEffect(() => {
    packetRef.current = packet;
  }, [packet]);

  // PUSH on every route/view change (D5), debounced; the server stores it and
  // decides whether it changed. Never written to the agent from here.
  const lastPosted = useRef<string | null>(null);
  useEffect(() => {
    if (!session) return undefined;
    const key = `${packetKey(packet)}|${guideRev}`;
    if (key === lastPosted.current) return undefined;
    const t = window.setTimeout(() => {
      lastPosted.current = key;
      postView(session.id, session.bearer, withPoints(packet) as unknown as Record<string, unknown>).catch(() => {
        lastPosted.current = null;
      });
    }, 300);
    return () => window.clearTimeout(t);
  }, [packet, session, guideRev]);

  // THE GUIDE'S ONE TURN (shell/chat/guide.ts): when the user is done (or
  // stopped, or a step never showed) the page wakes okuro ONCE with a short
  // note — origin "guide", so the chat shows it as okuro's, not as theirs.
  useEffect(() => {
    if (!session) {
      guide.setReporter(null);
      return undefined;
    }
    guide.setReporter((note) => {
      routerRef.current?.arm();
      copresence.arm();
      void sendInput(session.id, session.bearer, note, undefined, {
        view: withPoints(packetRef.current),
        origin: "guide",
      }).catch(() => undefined);
    });
    return () => guide.setReporter(null);
  }, [session]);

  const estimate = useQuery({
    queryKey: ["chat-panel-estimate", choice?.provider, choice?.model],
    queryFn: () => chatApi.panelEstimate(choice!.provider, choice!.model),
    enabled: open && !session && !!choice,
  });
  // R2 — the session's tool scope, for the header.
  const scope = useQuery({
    queryKey: ["chat-panel-scope", session?.id],
    queryFn: () => chatApi.scope(session!.id),
    enabled: open && !!session,
    staleTime: 30_000,
  });

  const endSession = useCallback(async () => {
    if (session) {
      await cancelSession(session.id, session.bearer).catch(() => undefined);
    }
    saveSessionId(null);
    lastPosted.current = null;
    setSession(null);
  }, [session]);

  const reconnect = useCallback(
    async (model?: string) => {
      if (!session) {
        setNotice({ title: "No session yet — the next message starts one." });
        return;
      }
      const said = (m: string | null | undefined) => modelWords({ provider: session.provider, model: m ?? null }, options).line;
      setNotice({ title: model ? `Switching to ${said(model)}…` : "Reconnecting okuro…" });
      try {
        const r = await reattachSession(session.id, session.bearer, model);
        setSession({ ...session, model: r.model, live: true });
        setMountKey((k) => k + 1);
        setNotice({
          title: r.respawned
            ? `Reconnected: fresh agent and okuro tools (${said(r.model)}).`
            : `${said(r.model)}: ${r.detail ?? "already connects every turn"}.`,
          body: r.history === "not_carried" ? "This provider could not carry the conversation over." : undefined,
        });
      } catch (e) {
        const { message, details } = errorParts(e);
        setNotice({ title: `Reconnect failed — ${message}`, body: details || undefined });
      }
    },
    [session, options],
  );

  /** Returns true when the text was a command (never sent to the model). */
  const runSlash = useCallback(
    async (text: string): Promise<boolean> => {
      const cmd = parseSlash(text);
      switch (cmd.kind) {
        case "none":
          return false;
        case "help":
          setNotice({ title: cmd.reason, body: SLASH_HELP });
          return true;
        case "context":
          setNotice({ title: "View packet (what the next message carries when it changed)", body: JSON.stringify(packetRef.current, null, 2) });
          return true;
        case "new":
          await endSession();
          setNotice({ title: "Session ended. The next message starts a fresh one." });
          return true;
        case "mcp-reconnect":
          await reconnect();
          return true;
        case "tools": {
          if (!session) {
            setNotice({ title: "No session yet — the first message starts one, scoped to this page." });
            return true;
          }
          if (!cmd.section) {
            const s = scope.data ?? (await chatApi.scope(session.id));
            setNotice({
              title: s.all ? `All ${s.count} okuro tools.` : `${s.count} tools · ${s.label}`,
              body: [
                s.all ? "" : s.tools.join(", "),
                `Sections: ${s.sections.map((x) => x.section).join(" · ")}  (/tools <section>, /tools all)`,
              ].filter(Boolean).join("\n\n"),
            });
            return true;
          }
          try {
            const next = await chatApi.setScope(session.id, cmd.section);
            qc.setQueryData(["chat-panel-scope", session.id], next);
            await reconnect();
            setNotice({ title: next.all ? `Widened: all ${next.count} okuro tools.` : `Scoped: ${next.count} tools · ${next.label}.` });
          } catch (e) {
            const { message, details } = errorParts(e);
            setNotice({ title: `Could not change the tool scope — ${message}`, body: details || undefined });
          }
          return true;
        }
        case "model": {
          const hit = matchModel(options, cmd.name);
          if (!hit) {
            setNotice({
              title: `No available model matches "${cmd.name}".`,
              body: options
                .filter((o) => o.available && o.provider !== "auto")
                .map((o) => modelWords(o, options).line)
                .join(" · "),
            });
            return true;
          }
          const next = { provider: hit.provider, model: hit.model };
          const words = modelWords(hit, options);
          setChoice(next);
          saveModel(next);
          if (session && session.provider === hit.provider) {
            await reconnect(hit.model ?? undefined);
          } else if (session) {
            await endSession();
            setNotice({ title: `${words.line}: another assistant, so the next message starts a new session.` });
          } else {
            setNotice({ title: `Model: ${words.line}${words.model ? ` (${words.model})` : ""}` });
          }
          return true;
        }
      }
      return false;
    },
    [endSession, options, reconnect, session, scope.data, qc],
  );

  // THE SLASH MENU's second-level lists: what `/model ` and `/tools ` can
  // take. Both come from data the panel already holds — no extra request.
  const slashArgs = useMemo<SlashArgOptions>(
    () => ({
      model: options
        .filter((o) => o.provider !== "auto")
        .map((o) => {
          const w = modelWords(o, options);
          const hint = w.model ?? w.title;
          return {
            value: o.model ?? o.provider,
            label: w.line,
            hint: o.available ? hint : `${hint} · not available`,
            disabled: !o.available,
          };
        }),
      "tools-section": [
        { value: "all", hint: "every okuro tool" },
        ...(scope.data?.sections ?? []).map((x) => ({ value: x.section, hint: x.label })),
      ],
    }),
    [options, scope.data],
  );
  const suggest = useCallback((text: string) => slashMenu(text, slashArgs), [slashArgs]);
  const suggestFooter = "Enter or Tab completes · Esc closes · // sends a literal /";

  /** The panel's composer hook: commands stay in the panel; a real message
   *  arms the action router (act in context) before it is sent. */
  const beforeSubmit = useCallback(
    async (text: string): Promise<boolean> => {
      if (await runSlash(text)) return true;
      routerRef.current?.arm();
      copresence.arm();
      return false;
    },
    [runSlash],
  );

  // A PAGE'S REQUEST, handled once per ask: into the running session as the
  // next message (armed like a typed one), else held as the pending first
  // message — the cost line shows it and its confirm sends it (D2).
  const handledAsk = useRef(0);
  // A REQUEST THAT WANTS TO SHOW ITS WORK ON THE PAGE while "okuro on the
  // page" is off waits here for the user's word (AskOptions.copresence):
  // Allow turns co-presence on for this request's turn only; "Send without"
  // sends it with co-presence left off. Never silently.
  const [coConsent, setCoConsent] = useState<{ text: string; title?: string } | null>(null);
  // co-presence switched on for ONE turn: switched off again when it ends
  const tempCo = useRef<{ seenWork: boolean } | null>(null);
  useEffect(
    () =>
      copresence.subscribe(() => {
        const t = tempCo.current;
        if (!t) return;
        const st = copresence.get().state;
        if (st !== "idle") t.seenWork = true;
        else if (t.seenWork) {
          tempCo.current = null;
          setCoOn(loadCopresence());
          copresence.setEnabled(loadCopresence());
        }
      }),
    [],
  );
  const sendAsked = useCallback(
    (text: string) => {
      if (session?.live) {
        routerRef.current?.arm();
        copresence.arm();
        sendInput(session.id, session.bearer, text, undefined, { view: withPoints(packetRef.current) }).catch((e) => {
          const { message, details } = errorParts(e);
          setNotice({ title: `Could not send the request — ${message}`, body: details || undefined });
        });
      } else {
        setPending(text);
      }
    },
    [session],
  );
  useEffect(() => {
    if (!asked || asked.n === handledAsk.current) return;
    handledAsk.current = asked.n;
    if (asked.opts?.copresence && !loadCopresence()) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- a page's request is consumed once
      setCoConsent({ text: asked.text, title: asked.opts.title });
      return;
    }
    if (session?.live) {
      routerRef.current?.arm();
      copresence.arm();
      sendInput(session.id, session.bearer, asked.text, undefined, { view: withPoints(packetRef.current) }).catch(
        (e) => {
          const { message, details } = errorParts(e);
          setNotice({ title: `Could not send the request — ${message}`, body: details || undefined });
        },
      );
    } else {
      setPending(asked.text);
    }
  }, [asked, session]);

  // A START BEFORE THE MODEL LIST HAS COME (measured 2026-11-06: a click on
  // "Start session and send" ~1 s after the cost card appeared did nothing —
  // `choice` was still null and `start` returned silently). The click is kept
  // and runs the moment the list is there; a list that fails says so.
  const [startWanted, setStartWanted] = useState<string | null>(null);
  const start = useCallback(
    async (text: string) => {
      if (!choice) {
        setStartWanted(text);
        return;
      }
      setStarting(true);
      try {
        const route = packetRef.current.route;
        const created = await chatApi.create({
          provider: choice.provider,
          model: choice.model,
          panel: true,
          route: { topic: route.topic, leaf: route.leaf },
          ...(allToolsPref ? { scope: "all" } : {}),
          auto_approve: autoPref,
        });
        routerRef.current?.arm();
        copresence.arm();
        // THE SESSION SHOWS BEFORE THE FIRST SEND. For spawn-per-turn adapters
        // (codex, antigravity) /input returns only when the whole turn has
        // ended (measured 2026-11-05) — awaiting it first left turn 1 with no
        // view and no stream: no blob trips, no footnotes, and an approval
        // waiting unseen. Claude and local return at once either way.
        saveSessionId(created.session_id);
        setSession({
          id: created.session_id,
          bearer: created.bearer,
          provider: created.provider,
          model: created.model ?? null,
          live: true,
          autoApprove: autoPref,
        });
        setPending(null);
        setNotice(null);
        lastPosted.current = `${packetKey(packetRef.current)}|${guideKey()}`;
        await sendInput(created.session_id, created.bearer, text, undefined, {
          view: withPoints(packetRef.current),
        });
      } catch (e) {
        const { message, details } = errorParts(e);
        setNotice({ title: `Could not start the session — ${message}`, body: details || undefined });
      } finally {
        setStarting(false);
      }
    },
    [choice, allToolsPref, autoPref],
  );
  useEffect(() => {
    if (startWanted === null) return;
    if (choice) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- a kept click is consumed once
      setStartWanted(null);
      void start(startWanted);
    } else if (models.isError) {
      setStartWanted(null);
      const { message } = errorParts(models.error);
      setNotice({ title: `Could not load the models — ${message}` });
    }
  }, [startWanted, choice, models.isError, models.error, start]);

  // What the picker SHOWS: the running session's model once there is one
  // (measured before: a haiku session under a picker reading "sonnet", the
  // viewer's stored pick), the pick or the D4 default before that.
  const shownChoice = useMemo<ModelChoice | null>(
    () => (session?.model ? { provider: session.provider, model: session.model } : choice),
    [session, choice],
  );

  // THE 5-HOUR BUDGET — the ring around the mark and the cost line's
  // numbers. Read for the assistant the panel SHOWS; none on this computer.
  const shownCloud = !!shownChoice && shownChoice.provider !== "local" && shownChoice.provider !== "auto";
  const quota = useQuery({
    queryKey: ["quota-now"],
    queryFn: () => quotaApi.now(),
    enabled: open && shownCloud,
    staleTime: 60_000,
    refetchInterval: open && shownCloud ? 60_000 : false,
  });
  const budget = useMemo(
    () => (shownCloud ? fiveHourBudget(quota.data, shownChoice?.provider) : null),
    [shownCloud, quota.data, shownChoice?.provider],
  );
  const quotaLine = useMemo(() => {
    const r = quota.data?.providers.find((p) => p.provider === choice?.provider);
    if (!r || r.state !== "ok") return null;
    return r.windows.map((w) => `${w.label} ${Math.round(w.used_pct)}%`).join(" · ");
  }, [quota.data, choice?.provider]);
  const shownWords = useMemo(() => modelWords(shownChoice, options), [shownChoice, options]);

  // The scope badge is gone from the calm header: the "All okuro tools"
  // switch says it, and /tools lists the set.

  // THE TWO SETTINGS. A running session shows its own state; before one
  // exists the switches set what the first message starts with.
  const allToolsOn = session ? (scope.data?.all ?? allToolsPref) : allToolsPref;
  const autoOn = session ? session.autoApprove : autoPref;

  const setAllTools = useCallback(
    async (on: boolean) => {
      setAllToolsPref(on);
      saveAllTools(on);
      if (!session) return;
      setSettingBusy("tools");
      try {
        const route = packetRef.current.route;
        const next = await chatApi.setScope(
          session.id,
          on ? "all" : { route: { topic: route.topic, leaf: route.leaf } },
        );
        qc.setQueryData(["chat-panel-scope", session.id], next);
        await reconnect();
        setNotice({ title: next.all ? `All ${next.count} okuro tools.` : `Scoped: ${next.count} tools · ${next.label}.` });
      } catch (e) {
        const { message, details } = errorParts(e);
        setNotice({ title: `Could not change the tool scope — ${message}`, body: details || undefined });
      } finally {
        setSettingBusy(null);
      }
    },
    [session, qc, reconnect],
  );

  const setAutoApprove = useCallback(
    async (on: boolean) => {
      setAutoPref(on);
      saveAutoApprove(on);
      if (!session) return;
      setSettingBusy("approve");
      setSession({ ...session, autoApprove: on });
      try {
        const r = await chatApi.setAutoApprove(session.id, on);
        if (r.released) {
          setNotice({ title: `Approved ${r.released} waiting call${r.released === 1 ? "" : "s"}.` });
        }
      } catch (e) {
        setSession({ ...session, autoApprove: !on });
        const { message, details } = errorParts(e);
        setNotice({ title: `Could not change auto-approve — ${message}`, body: details || undefined });
      } finally {
        setSettingBusy(null);
      }
    },
    [session],
  );

  // CO-PRESENCE: the panel's own switches are steps of okuro's guide (the user flips them).
  const { ref: coAllToolsRef } = useCopresenceTarget("ui:chat.all-tools", "All okuro tools");
  const { ref: coOnPageRef } = useCopresenceTarget("ui:chat.on-the-page", "okuro on the page");
  const { ref: coConsentRef } = useCopresenceTarget("ui:chat.show-on-page", "Show okuro's work on the page");
  // The message box, with a session or before one (the guided tour v2.1 cues it).
  const { ref: coComposerRef } = useCopresenceTarget("ui:chat.composer", "Message box");
  const settings = (
    <div className="chat-panel-settings" data-testid="chat-panel-settings">
      <label
        ref={coAllToolsRef}
        className="chat-panel-setting"
        title={
          allToolsOn
            ? "Every okuro tool is listed to this chat. Off: this page's tools only. A change reconnects the agent."
            : "This page's tools only (core + the section). On: every okuro tool. A change reconnects the agent."
        }
      >
        <Switch
          size="sm"
          checked={allToolsOn}
          disabled={settingBusy === "tools"}
          onCheckedChange={(v) => void setAllTools(v)}
          data-testid="chat-panel-all-tools"
        />
        <span>All okuro tools</span>
      </label>
      <label
        className="chat-panel-setting"
        data-warn={autoOn ? "" : undefined}
        title="Calls that would ask — okuro writes and deletes, Bash, Edit, Write — run without asking. Refused tools stay refused."
      >
        <Switch
          size="sm"
          checked={autoOn}
          disabled={settingBusy === "approve"}
          onCheckedChange={(v) => void setAutoApprove(v)}
          data-testid="chat-panel-auto-approve"
        />
        <span>Auto-approve</span>
      </label>
      <label
        ref={coOnPageRef}
        className="chat-panel-setting"
        title="Spike: okuro's blob comes to the note it reads, writes or asks about (Notes page only)."
      >
        <Switch
          size="sm"
          checked={coOn}
          onCheckedChange={(v) => {
            setCoOn(v);
            saveCopresence(v);
            copresence.setEnabled(v);
          }}
          data-testid="chat-panel-copresence"
        />
        <span>okuro on the page</span>
      </label>
    </div>
  );

  // THE CALM HEADER (option A): mark · title · ⋯ · ×. One builder for both
  // states — before a session (no `h`) and inside InlineSessionView — so the
  // first message does not make the header jump.
  const toolsLabel = scope.data
    ? scope.data.all
      ? `All ${scope.data.count} okuro tools`
      : `${scope.data.count} tools · ${scope.data.label}`
    : null;
  const headerFor = (h?: SessionHeaderContext) => {
    const terminal = !!h && ["done", "cancelled", "error"].includes(h.view.state);
    const markState: MarkState = !h
      ? "idle"
      : !terminal && !h.view.connected
        ? "reconnecting"
        : h.view.state;
    const noBudget = !shownChoice
      ? "Choosing a model…"
      : !shownCloud
        ? `${shownWords.where} — no cloud budget`
        : quota.isLoading
          ? "Reading the 5-hour budget…"
          : `No 5-hour budget reported for ${shownWords.where}`;
    return (
      <CalmHeader
        mark={<OkuroMark budget={budget} state={markState} noBudget={noBudget} />}
        title={(h && (session?.title || sessionTitle(h.status, h.view))) || "okuro"}
        error={h?.view.last_error}
        menu={
          <PanelMenu
            options={options}
            shown={{ ...shownWords, key: shownChoice ? optionKey(shownChoice) : null }}
            onPickModel={(o: ChatModelOption) => void runSlash(`/model ${o.model ?? o.provider}`)}
            tools={toolsLabel}
            onTools={() => void runSlash("/tools")}
            onNew={() => void runSlash("/new")}
            onReconnect={() => void runSlash("/mcp reconnect okuro")}
            budget={budget}
            usage={h?.view.usage}
            onStop={h && !terminal ? () => void h.onCancel() : undefined}
          />
        }
        close={
          <Button
            size="icon-xs"
            variant="ghost"
            className="text-tertiary"
            title="Close panel — Cmd/Ctrl+J (the session keeps running)"
            aria-label="Close chat panel"
            onClick={onClose}
          >
            <X aria-hidden />
          </Button>
        }
      />
    );
  };

  const coConsentBox = coConsent ? (
    <div
      ref={coConsentRef}
      className="chat-panel-card"
      role="group"
      aria-label="Show the work on the page?"
      data-testid="chat-panel-co-consent"
      data-okuro-members="button"
    >
      {coConsent.title ? <p className="text-fg">{coConsent.title}</p> : null}
      <p className="text-fg-muted">
        okuro will show you on the page what it reads and changes while it does this — for this request only.
      </p>
      <div className="flex items-center gap-2">
        <Button
          size="xs"
          data-testid="chat-panel-co-allow"
          onClick={() => {
            const text = coConsent.text;
            setCoConsent(null);
            tempCo.current = { seenWork: false };
            setCoOn(true);
            copresence.setEnabled(true);
            sendAsked(text);
          }}
        >
          Allow and send
        </Button>
        <Button
          size="xs"
          variant="ghost"
          onClick={() => {
            const text = coConsent.text;
            setCoConsent(null);
            sendAsked(text);
          }}
        >
          Send without
        </Button>
        <Button size="xs" variant="ghost" onClick={() => setCoConsent(null)}>
          Not now
        </Button>
      </div>
    </div>
  ) : null;

  const noticeBox = notice ? (
    <div className="chat-panel-notice" role="status" data-testid="chat-panel-notice">
      <div className="flex items-start justify-between gap-2">
        <span>{notice.title}</span>
        <button type="button" className="chat-panel-notice-x" aria-label="Dismiss" onClick={() => setNotice(null)}>
          <X className="h-3 w-3" aria-hidden />
        </button>
      </div>
      {notice.body ? <pre className="chat-panel-notice-body">{notice.body}</pre> : null}
    </div>
  ) : null;

  return (
    <aside
      ref={asideRef}
      className="chat-panel"
      aria-label="okuro chat"
      data-open={open ? "" : undefined}
      data-frame={phone ? "phone" : undefined}
      // The phone's sheet is down at the peek while okuro is on the page (ChatPeek).
      data-peek={lowered ? "" : undefined}
      inert={!open || lowered}
      data-testid="chat-panel"
    >
      <div
        className="chat-panel-resize"
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize chat panel"
        onPointerDown={(e) => {
          e.preventDefault();
          const el = e.currentTarget;
          el.setPointerCapture(e.pointerId);
          const move = (ev: PointerEvent) => onResize(window.innerWidth - ev.clientX);
          const up = () => {
            el.removeEventListener("pointermove", move);
            el.removeEventListener("pointerup", up);
          };
          el.addEventListener("pointermove", move);
          el.addEventListener("pointerup", up);
        }}
      />
      <div className="chat-panel-inner" style={phone ? undefined : { width }}>
        {session ? (
          <>
            {!session.live ? (
              <div className="chat-panel-notice" role="status">
                This session's agent stopped (okuro restarted).{" "}
                <button type="button" className="underline" onClick={() => void reconnect()}>
                  Reconnect
                </button>{" "}
                or type /mcp reconnect okuro.
              </div>
            ) : null}
            <InlineSessionView
              key={`${session.id}:${mountKey}`}
              sessionId={session.id}
              bearer={session.bearer}
              header={headerFor}
              subheader={<>{settings}{stageOn ? <OkuroStage /> : null}</>}
              calm
              onDecider={setCoDecider}
              notice={coConsentBox || noticeBox || touring ? <>{touring ? <TourCard /> : null}{coConsentBox}{noticeBox}</> : null}
              onBeforeSubmit={beforeSubmit}
              inputExtras={() => ({ view: withPoints(packetRef.current) })}
              onEvent={onStreamEvent}
              keepComposer
              composerSuggest={suggest}
              composerSuggestFooter={suggestFooter}
              coComposerRef={coComposerRef}
            />
          </>
        ) : (
          <div className="flex h-full min-h-0 flex-col">
            {headerFor()}
            {settings}
            {stageOn ? <OkuroStage /> : null}
            {/* `co-under`: the stage floats over this scroller (chat-panel.css). */}
            <div className="co-under flex-1 overflow-y-auto px-3 py-3">
              {/* THE COST CARD (D2), compact: what starts, what it costs, the
                  quota now, the page that travels — the basis one fold away. */}
              {/* THE COST LINE (D2, calm since 2026-11-05): what the first message
                  starts and what it costs, in one quiet line — the basis one fold
                  away. The confirm step below is unchanged. */}
              {/* While the tour plays, its card (below) is what the panel says. */}
              {touring ? null : (
              <div className="chat-panel-card" data-testid="chat-panel-cost" data-calm="">
                <p className="text-fg-muted" title={shownWords.title}>
                  Your first message starts okuro on {shownWords.line}
                  {estimate.data
                    ? ` · ≈ ${Math.round(estimate.data.first_turn_tokens / 1000)}k tokens${
                        estimate.data.cloud ? (quotaLine ? ` · ${quotaLine}` : "") : " · no cloud budget"
                      }`
                    : " · estimating…"}
                </p>
                {estimate.data ? (
                  <details>
                    <summary className="cursor-pointer text-tertiary hover:text-fg">How this is estimated</summary>
                    <ul>
                      {estimate.data.basis.map((b) => (
                        <li key={b}>{b}</li>
                      ))}
                    </ul>
                  </details>
                ) : null}
                {pending ? (
                  <p className="line-clamp-4 whitespace-pre-line text-fg" data-testid="chat-panel-pending">
                    {pending}
                  </p>
                ) : null}
                {pending ? (
                  <div className="flex items-center gap-2">
                    <Button
                      size="xs"
                      disabled={starting || startWanted !== null}
                      onClick={() => void start(pending)}
                      data-testid="chat-panel-start"
                    >
                      {starting || startWanted !== null ? <Loader2 className="animate-spin" aria-hidden /> : null}
                      {startWanted !== null ? "Starting…" : "Start session and send"}
                    </Button>
                    <Button size="xs" variant="ghost" disabled={starting || startWanted !== null} onClick={() => setPending(null)}>
                      Not now
                    </Button>
                  </div>
                ) : null}
              </div>
              )}
            </div>
            {touring ? <TourCard /> : null}
            {coConsentBox}
            {noticeBox}
            <MessageInput
              coRef={coComposerRef}
              busy={starting}
              focusOnMount
              hint={pending ? "Confirm the cost above to send." : undefined}
              suggest={suggest}
              suggestFooter={suggestFooter}
              onSubmit={async (text) => {
                if (await runSlash(text)) return;
                setPending(text);
              }}
            />
          </div>
        )}
      </div>
    </aside>
  );
}
