// <!-- AGENT_HEADER
// role: code
// purpose: okuro tells the owner, unasked, when it is not running as it should
//   (owner rule ee2c0132, 2026-10-05). Two surfaces, one source
//   (lib/system-health.ts <- GET /api/health/alerts):
//     BELL   a notification glyph in the frame's bottom-right action plate
//            (desktop `.genact`, phone panel actions); a severity-coloured
//            count while anything is degraded; click -> each cause, its count
//            and the one action that fixes it
//     TRIAGE each cause: Hide (with a reason) · Snooze · Fix (a todo) · Ask an
//            agent (the orchestrator on that todo) — okuro.system.health_triage.
//            ELEMENT MODE (owner 2026-11-27): a cause carries no buttons; a
//            click picks it and the panel's Dock comes under or over it with
//            its line (Copy fix · Hide · Snooze · Fix · Ask an agent · Open …).
//            Hidden and snoozed causes leave the count and are
//            listed under the panel's Hidden tab, each with its undo.
//     INFO   a cause that is worth knowing but not wrong (stale agent
//            sessions): listed under Active in the info colour, never counted.
//     LINK   `?health=open` on any address opens the panel once — where a
//            phone notice about a health cause lands (okuro.notify, phase 2).
// index: SystemHealth | useHealthDeepLink | HealthBell | HealthCount |
//   healthPanel | HealthPanel | AlertRow | TriageStatus | TriageControls
// AGENT_HEADER_END -->
/**
 * HEALTHY IS QUIET: the bell stays, with no count. A cause clears itself — the
 * server recomputes from scratch every poll, so the count drops the poll after
 * the fix lands, and nothing here remembers a cause that is gone.
 *
 * THE COUNT IS THE ONLY SIGNAL — NO TOASTS. The owner, 2026-10-05 ~23:30
 * (memory 5aa7ef6f): health toasts were too aggressive; checking the bell is
 * his responsibility. Not at launch, not for a new cause, not on a change.
 * The phone push (okuro.system.health_push) is the out-of-browser channel.
 *
 * WHY THE BOTTOM-RIGHT PLATE AND NOT THE TOP ROW. The owner, 2026-10-05
 * (memory 285dabf2): health belongs in a notification icon in the bottom-right
 * toolbar, not as a pill in the title row. That toolbar is `shell/components/
 * Corner.tsx` (`.genact`); on the phone its actions ride the panel sheet.
 *
 * ONE PANEL, TWO TRIGGERS. The panel's open state is a module store, not a
 * bell's own state, because the desktop bell and the phone bell (inside a Radix
 * sheet) live in different trees. `SystemHealth` is mounted once, in `app.tsx`,
 * and paints the panel; bells only toggle the store.
 */
import { useCallback, useEffect, useId, useRef, useState, useSyncExternalStore } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useLocation, useNavigate } from "react-router";
import {
  AlarmClockOff, ArrowUpRight, Bell, Bot, Check, Copy, EyeOff, Inbox, ListChecks, RotateCcw, Wrench, X,
} from "lucide-react";
import { DOCK, Dock, dockRow, useDockSelection, useDockToast, type DockItem, type DockSelection } from "@/components/ui/dock";
import { SessionDockContext, useSessionDockItems, useSessionDockRegistry } from "@/components/inline/session-dock";
import { TONE_BORDER, TONE_TEXT } from "@/lib/color-class";
import { cn } from "@/lib/utils";
import { useSystemHealth } from "@/lib/use-system-health";
import {
  activeAlerts,
  agentRunning,
  countedAlerts,
  mutedAlerts,
  triageAlert,
  worstSeverity,
  type HealthAgent,
  type HealthAlert,
  type TriageAction,
  type TriageBody,
} from "@/lib/system-health";
import { taskHref } from "@/lib/task-started";
import { FRAME_OVERLAY_MOUNT, FrameOverlay } from "@/shell/components/PageTitle";
import { usePhoneShell } from "@/shell/phone/usePhoneShell";
import { useCopresenceTarget } from "@/shell/chat/copresence";

const PANEL_ID = "system-health-panel";

// ---------------------------------------------------------------- the store
type Listener = () => void;
const listeners = new Set<Listener>();
let panelOpen = false;
/** The control that opened the panel, so Escape can hand focus back to it. */
let opener: HTMLElement | null = null;

function setPanel(next: boolean) {
  if (next === panelOpen) return;
  panelOpen = next;
  listeners.forEach((l) => l());
}

export const healthPanel = {
  open(from?: HTMLElement | null) {
    opener = from ?? null;
    setPanel(true);
  },
  close() {
    setPanel(false);
  },
  toggle(from?: HTMLElement | null) {
    if (panelOpen) setPanel(false);
    else healthPanel.open(from);
  },
  subscribe(l: Listener) {
    listeners.add(l);
    return () => void listeners.delete(l);
  },
  get: () => panelOpen,
};

function usePanelOpen() {
  return useSyncExternalStore(healthPanel.subscribe, healthPanel.get, () => false);
}

// ----------------------------------------------------------------- the panel
/**
 * THE PANEL RENDERS IN THE FRAME'S OVERLAY LAYER (`FrameOverlay`), not on
 * <body>. This component is mounted at the app root, outside the frame's React
 * tree — but the panel only exists once a bell was clicked, and a bell lives in
 * the frame, so by then the frame's `#sh-overlay` mount is in the DOM. In that
 * layer the panel inherits the frame's overlay edges (`--sh-overlay-top`,
 * `--sh-overlay-bottom`) and places itself by them (shell.css, phone.css)
 * instead of restating the corner plate's height by hand. On <body> it could
 * not: the phone panel ran 102px under the footer (measured at 390x844).
 *
 * The layer also stamps the ground from its probe, which sits where this
 * component sits — the app root, the ground of the frame chrome the bells live
 * in. `key={frame}`: a desktop <-> phone switch replaces the frame and its
 * mount, so the overlay remounts and finds the new one.
 */
export function SystemHealth() {
  useHealthDeepLink();
  const { alerts } = useSystemHealth();
  const open = usePanelOpen();
  const phone = usePhoneShell();
  const frame = phone ? "phone" : "desktop";
  return open ? (
    <FrameOverlay key={frame}>
      <HealthPanel alerts={alerts} frame={frame} />
    </FrameOverlay>
  ) : null;
}

// ------------------------------------------------------------- the deep link
/** The query parameter that opens the panel: `/system/health?health=open`. */
export const HEALTH_PARAM = "health";
/** How long to wait for the frame's overlay layer before opening anyway. */
const MOUNT_WAIT_FRAMES = 300;

/**
 * A PHONE NOTICE OPENS THE PANEL. okuro's own notifications (okuro.notify)
 * link a health cause to `/system/health?health=open`; the tap lands here.
 * The panel opens ONCE, when the frame's overlay layer exists (it portals
 * there — on <body> it sat under the phone footer), and the parameter then
 * leaves the address so Back or a reload does not reopen it.
 *
 * Opening a panel the owner asked for is not a toast: the bell's count stays
 * the only unasked signal (memory 5aa7ef6f).
 */
function useHealthDeepLink() {
  const location = useLocation();
  const navigate = useNavigate();
  const latest = useRef(location);
  useEffect(() => {
    latest.current = location;
  });
  const asked = new URLSearchParams(location.search).has(HEALTH_PARAM);
  useEffect(() => {
    if (!asked) return;
    let frame = 0;
    let tries = 0;
    const open = () => {
      if (!document.getElementById(FRAME_OVERLAY_MOUNT) && tries++ < MOUNT_WAIT_FRAMES) {
        frame = requestAnimationFrame(open);
        return;
      }
      healthPanel.open();
      const now = latest.current;
      const params = new URLSearchParams(now.search);
      params.delete(HEALTH_PARAM);
      const search = params.toString();
      navigate(
        { pathname: now.pathname, search: search ? `?${search}` : "", hash: now.hash },
        { replace: true, state: now.state },
      );
    };
    open();
    return () => cancelAnimationFrame(frame);
  }, [asked, navigate]);
}

// ------------------------------------------------------------------ the bell
/**
 * One glyph of a bottom-right action row. The class names are the row's own
 * (`hit sh-ctl`), so the plate's sizing, hit target and focus ring apply
 * unchanged — the bell is a seventh glyph, not a new kind of control.
 *
 * `onActivate(open)` decides WHEN the panel opens. The phone passes its sheet's
 * `closeThen`: the sheet is a modal Radix dialog, which makes everything outside
 * it inert until its exit animation has ended, so the panel opens only once the
 * sheet has really gone. The same contract as `FeedbackButton`'s.
 */
export function HealthBell({
  onActivate,
}: { onActivate?: (open: () => void) => void } = {}) {
  const { alerts: all } = useSystemHealth();
  const alerts = activeAlerts(all);
  const open = usePanelOpen();
  const n = countedAlerts(all).length;
  const notes = alerts.length - n;
  // CO-PRESENCE: "this bell lists what is not running as it should" — okuro
  // points here (okuro's manual, web/ui_manual.json: ui:corner.health).
  const { ref: coHealthRef } = useCopresenceTarget("ui:corner.health", "okuro health");
  const label = n
    ? `okuro health: ${n} problem${n === 1 ? "" : "s"}`
    : notes
      ? `okuro health: everything running, ${notes} note${notes === 1 ? "" : "s"}`
      : "okuro health: everything running";
  return (
    <button
      ref={coHealthRef}
      type="button"
      className="hit sh-ctl sh-health-bell"
      data-health-bell=""
      aria-label={label}
      title={label}
      aria-expanded={open}
      aria-controls={PANEL_ID}
      {...(open ? { "data-on": "" } : {})}
      onClick={(e) => {
        // Inside a clickable plate: without this the click also reaches it.
        e.stopPropagation();
        const from = e.currentTarget;
        if (open || !onActivate) healthPanel.toggle(from);
        else onActivate(() => healthPanel.open(from));
      }}
    >
      <Bell aria-hidden="true" />
      <HealthCount alerts={alerts} />
    </button>
  );
}

/**
 * THE COUNT — severity-coloured, only while something is wrong. Exported for
 * the phone's blob tab, which is the one bottom glyph a closed phone frame
 * shows. Hidden from assistive tech: the bell's own label carries the count.
 */
export function HealthCount({ alerts }: { alerts?: HealthAlert[] }) {
  const own = useSystemHealth();
  const list = countedAlerts(alerts ?? own.alerts);
  const sev = worstSeverity(list);
  if (!sev) return null;
  return (
    <span className="sh-alert-count" data-tone={sev} aria-hidden="true">
      {list.length > 9 ? "9+" : list.length}
    </span>
  );
}

// ----------------------------------------------------------------- the panel
type Tab = "active" | "hidden";

function HealthPanel({ alerts, frame }: { alerts: HealthAlert[]; frame: "desktop" | "phone" }) {
  const ref = useRef<HTMLDivElement>(null);
  const [tab, setTab] = useState<Tab>("active");
  const [said, setSaid] = useState("");
  const live = activeAlerts(alerts);
  const muted = mutedAlerts(alerts);
  const tabsId = useId();
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // a picked cause's Esc is the Dock's: its bar goes home first, the next Esc closes the panel
      // (both listen on the document; this one was added first, so it asks the page, not the event)
      if (e.key !== "Escape" || e.defaultPrevented) return;
      if (ref.current?.querySelector("[data-dock-selected]")) return;
      healthPanel.close();
      opener?.focus();
    };
    const onDown = (e: PointerEvent) => {
      const t = e.target as Element | null;
      // A bell toggles on its own click; closing here first would reopen it.
      if (t?.closest?.("[data-health-bell]")) return;
      if (ref.current && !ref.current.contains(t as Node)) healthPanel.close();
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onDown);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onDown);
    };
  }, []);
  const tabs: { id: Tab; label: string; n: number }[] = [
    { id: "active", label: "Active", n: live.length },
    { id: "hidden", label: "Hidden", n: muted.length },
  ];
  const shown = tab === "active" ? live : muted;
  // ======== THE DOCK (element mode, owner 2026-11-27): the panel's one bar ========
  // A cause carries no buttons: a click picks it and the bar comes under or over it with its line.
  // Each cause offers its own line (the registry of components/inline/session-dock.ts).
  const boxRef = useRef<HTMLDivElement | null>(null);
  const sel = useDockSelection(boxRef, ref);
  const { registry, lineOf } = useSessionDockRegistry([sel.selected?.key]);
  const line = sel.selected ? lineOf(sel.selected.key) : [];
  const selection: DockSelection | null = sel.selected && line.length
    ? { key: sel.selected.key, element: sel.selected.element, items: line, onClear: (how) => sel.clear(how) }
    : null;
  const { ref: coActions } = useCopresenceTarget("ui:health.alert-actions", "What to do about it");
  // Roving tabs (WAI-ARIA tabs pattern): arrows move between the two.
  const onTabKey = (e: React.KeyboardEvent) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    const next: Tab = tab === "active" ? "hidden" : "active";
    setTab(next);
    document.getElementById(`${tabsId}-${next}`)?.focus();
  };
  return (
    <div
      ref={ref}
      id={PANEL_ID}
      role="region"
      aria-label="okuro health"
      className="sh-health-host"
      data-frame={frame}
      data-testid="system-health"
    >
      <SessionDockContext.Provider value={registry}>
      <div ref={boxRef} className="relative rounded-md border border-border bg-surface-elevated p-3 shadow-lg">
        {alerts.length ? (
          <>
            <div role="tablist" aria-label="Health causes" className="mb-2 flex gap-4" onKeyDown={onTabKey}>
              {tabs.map((t) => (
                <button
                  key={t.id}
                  id={`${tabsId}-${t.id}`}
                  type="button"
                  role="tab"
                  aria-selected={tab === t.id}
                  aria-controls={`${tabsId}-panel`}
                  tabIndex={tab === t.id ? 0 : -1}
                  onClick={() => setTab(t.id)}
                  className={cn(
                    "case-label text-3xs font-bold tracking-wider",
                    tab === t.id ? "text-fg underline underline-offset-4" : "text-fg-muted hover:text-fg",
                  )}
                >
                  {t.label} {t.n}
                </button>
              ))}
            </div>
            <div id={`${tabsId}-panel`} role="tabpanel" aria-labelledby={`${tabsId}-${tab}`}>
              {shown.length ? (
                <ul className="m-0 list-none space-y-3 p-0">
                  {shown.map((a) => (
                    <AlertRow key={a.key} alert={a} onSaid={setSaid} />
                  ))}
                </ul>
              ) : (
                <p className="m-0 text-sm text-fg-muted">
                  {tab === "active" ? "Nothing else needs you. Hidden causes are under Hidden." : "Nothing is hidden or snoozed."}
                </p>
              )}
            </div>
          </>
        ) : (
          <p className="m-0 text-sm text-fg-muted">Everything is running as it should.</p>
        )}
        <p role="status" aria-live="polite" className="sr-only">
          {said}
        </p>
        {/* while a cause is picked the panel keeps room under its last cause for the bar (it sits right
            over the corner plate: without it the bar had no place under or over a cause). A child,
            not padding: the Dock reads its surface's CONTENT box (ResizeObserver) */}
        {selection ? <div aria-hidden="true" data-dock-room="" style={{ height: DOCK.BAR + DOCK.NEAR + DOCK.EDGE }} /> : null}
        <Dock id="health" label="Health tools" containerRef={boxRef} groups={[]} selection={selection}
          rootRef={selection ? coActions : undefined} />
      </div>
      </SessionDockContext.Provider>
    </div>
  );
}

function AlertRow({ alert: a, onSaid }: { alert: HealthAlert; onSaid: (s: string) => void }) {
  const navigate = useNavigate();
  const toast = useDockToast();
  const triage = useTriage(a, onSaid);
  const key = `alert:${a.key}`;
  const member = "ui:health.alert-actions";
  const go = (to: string) => {
    healthPanel.close();
    navigate(to);
  };
  const copy = () => {
    void navigator.clipboard?.writeText(a.fix).then(
      () => toast(`Copied the fix for ${a.title}`),
      () => toast("The fix could not be copied"),
    );
  };
  const state = a.triage?.state ?? "open";
  const busy = triage.busy;
  const items: DockItem[] = [];
  items.push({ id: "alert:copy", icon: Copy, label: `Copy fix for ${a.title}`, member, fold: true, onSelect: copy });
  if (a.triage && (state === "hidden" || state === "snoozed")) {
    if (a.href) items.push({ id: "alert:open", icon: ArrowUpRight, label: "Open", member, onSelect: () => go(a.href!) });
    items.push({ id: "alert:restore", icon: RotateCcw, primary: true, member, disabled: busy,
      label: `${state === "hidden" ? "Show again" : "Wake now"}: ${a.title}`, onSelect: () => triage.run("restore") });
  } else if (a.triage) {
    const agentOn = agentRunning(a);
    const gate = a.triage.agent?.gate;
    if (state !== "fixing") {
      items.push({ id: "alert:hide", icon: EyeOff, label: "Hide", member, disabled: busy,
        open: () => ({ kind: "search", value: triage.reason, placeholder: "Why hide it?", label: "Why hide it?",
          onChange: triage.setReason, onSubmit: (v) => { if (v.trim()) triage.run("hide", { reason: v.trim() }); } }) });
      items.push({ id: "alert:snooze", icon: AlarmClockOff, label: "Snooze", member, disabled: busy,
        open: () => ({ kind: "values", closeOnAnswer: true, values: SNOOZES.map((z) => ({ id: z.id, label: z.label })),
          onPick: (id) => triage.run("snooze", { snooze: id as NonNullable<TriageBody["snooze"]> }) }) });
    }
    if (a.triage.todo) items.push({ id: "alert:inbox", icon: Inbox, label: "Inbox — the todo okuro made for it", member, fold: true,
      onSelect: () => go("/start/inbox?kind=task") });
    if (a.triage.agent) {
      const agent = a.triage.agent;
      items.push({ id: "alert:task", icon: ListChecks, label: "Open task — the agent's run", member, fold: true,
        onSelect: () => go(taskHref(agent.task_id)) });
    }
    items.push({ id: "alert:agent", icon: Bot, member, disabled: busy || agentOn,
      label: gate ? "Agent waiting for you" : agentOn ? "Agent working" : a.triage.agent ? "Ask an agent again" : "Ask an agent",
      onSelect: () => triage.run("agent") });
    if (gate) items.push({ id: "alert:reject", icon: X, label: "Reject plan", member, disabled: busy,
      onSelect: () => triage.run("plan", { decision: "reject" }) });
    if (a.href) items.push({ id: "alert:open", icon: ArrowUpRight, label: "Open", member, onSelect: () => go(a.href!) });
    if (state !== "fixing") items.push({ id: "alert:fix", icon: Wrench, label: "Fix", member, disabled: busy,
      onSelect: () => triage.run("fix") });
    if (gate) items.push({ id: "alert:approve", icon: Check, label: "Approve plan", member, disabled: busy,
      onSelect: () => triage.run("plan", { decision: "approve" }) });
  } else if (a.href) {
    items.push({ id: "alert:open", icon: ArrowUpRight, label: "Open", member, onSelect: () => go(a.href!) });
  }
  // the one primary, rightmost: the plan's answer, else where to act, else the todo that fixes it
  if (!items.some((i) => i.primary)) {
    const pri = items.find((i) => i.id === "alert:approve") ?? items.find((i) => i.id === "alert:open")
      ?? items.find((i) => i.id === "alert:fix") ?? items.find((i) => i.id === "alert:agent") ?? items[items.length - 1];
    if (pri) {
      pri.primary = true;
      items.splice(items.indexOf(pri), 1);
      items.push(pri);
    }
  }
  useSessionDockItems(key, items);
  return (
    // the Dock element is the row's inner group, never the <li>: it holds its own <details> (the
    // affected list), which an option would swallow, and a list holds listitems
    <li>
    <div className={cn("border-l-2 pl-3", TONE_BORDER[a.severity])} data-alert-key={a.key} {...dockRow(key, { shape: "group", label: a.title })}>
      <div className="flex items-baseline gap-2">
        <span className={cn("case-label text-3xs font-bold tracking-wider", TONE_TEXT[a.severity])}>
          {a.severity}
        </span>
        <span className="text-sm text-fg">{a.title}</span>
      </div>
      {a.detail ? <p className="m-0 mt-1 text-xs text-fg-muted">{a.detail}</p> : null}
      <code className="mt-1 block whitespace-pre-wrap break-words font-mono text-xs text-fg">{a.fix}</code>
      {a.items.length ? (
        <details className="mt-1">
          <summary className="cursor-pointer text-3xs text-fg-muted">
            {a.items.length} affected
          </summary>
          <ul className="m-0 mt-1 list-none p-0 font-mono text-3xs text-fg-muted">
            {a.items.map((it) => (
              <li key={it}>{it}</li>
            ))}
          </ul>
        </details>
      ) : null}
      {a.triage ? <TriageStatus alert={a} /> : null}
      {triage.error ? (
        <p role="alert" className="m-0 mt-1 text-xs text-error">
          {triage.error}
        </p>
      ) : null}
    </div>
    </li>
  );
}

function untilText(until: string | undefined): string {
  if (!until) return "";
  if (until === "change") return "until it changes";
  const d = new Date(until);
  return Number.isNaN(d.getTime())
    ? ""
    : `until ${d.toLocaleString(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit" })}`;
}

/** What has been decided about this cause, and what came of it (its ways there are the Dock's). */
function TriageStatus({ alert: a }: { alert: HealthAlert }) {
  const t = a.triage!;
  return (
    <div className="mt-1 space-y-0.5 text-xs text-fg-muted">
      {t.state === "hidden" ? <p className="m-0">Hidden — {t.reason}</p> : null}
      {t.state === "snoozed" ? <p className="m-0">Snoozed {untilText(t.until)}</p> : null}
      {t.todo ? <p className="m-0">Todo ({t.todo.status}) — closes itself when the cause clears.</p> : null}
      {t.agent ? <p className="m-0">Agent: {agentWords(t.agent)}</p> : null}
      {t.agent?.gate && t.agent.plan ? <PlanList plan={t.agent.plan} /> : null}
      {t.note && t.state !== "hidden" && t.state !== "snoozed" ? <p className="m-0">Back: {t.note}</p> : null}
    </div>
  );
}

function agentWords(agent: HealthAgent): string {
  if (agent.gate) return "its plan waits for your approval — nothing has run";
  if (agent.waiting) return "waiting for you — a step needs your approval";
  if (agent.plan_decision === "reject") return "plan rejected";
  return agent.status === "unknown" ? "starting" : agent.status;
}

/** The plan the owner approves: phases, their steps, each step's risk. */
function PlanList({ plan }: { plan: NonNullable<HealthAgent["plan"]> }) {
  return (
    <details open className="mt-1">
      <summary className="cursor-pointer text-3xs text-fg-muted">The plan</summary>
      <ol className="m-0 mt-1 list-decimal space-y-1 pl-4 text-xs text-fg">
        {plan.map((p) => (
          <li key={p.phase}>
            {p.phase}
            <ul className="m-0 list-none p-0 text-fg-muted">
              {p.steps.map((s) => (
                <li key={s.id}>
                  <span className={cn("case-label text-3xs font-bold", s.risk === "HIGH" ? "text-error" : s.risk === "MED" ? "text-warning" : "text-fg-muted")}>
                    {s.risk}
                  </span>{" "}
                  {s.description}
                </li>
              ))}
            </ul>
          </li>
        ))}
      </ol>
    </details>
  );
}

const SNOOZES: { id: NonNullable<TriageBody["snooze"]>; label: string }[] = [
  { id: "1h", label: "1 hour" },
  { id: "1d", label: "1 day" },
  { id: "change", label: "Until it changes" },
];

/** A cause's triage (Hide · Snooze · Fix · Ask an agent · the plan's answer · its undo): the
 *  request, the reason being typed for Hide, and what went wrong. */
function useTriage(a: HealthAlert, onSaid: (s: string) => void) {
  const qc = useQueryClient();
  const [reason, setReason] = useState("");
  const m = useMutation({
    mutationFn: ({ action, body }: { action: TriageAction; body: Omit<TriageBody, "key"> }) =>
      triageAlert(action, { key: a.key, ...body }),
    onSuccess: (_res, { action }) => {
      setReason("");
      const done: Record<TriageAction, string> = {
        hide: "Hidden",
        snooze: "Snoozed",
        restore: "Shown again",
        fix: "Todo created",
        agent: "Agent started — its plan will wait for your approval",
        plan: "Answer sent",
      };
      onSaid(`${done[action]}: ${a.title}`);
      void qc.invalidateQueries({ queryKey: ["health", "alerts"] });
    },
  });
  const { mutate } = m;
  const run = useCallback((action: TriageAction, body: Omit<TriageBody, "key"> = {}) => mutate({ action, body }), [mutate]);
  return { run, reason, setReason, busy: m.isPending, error: m.error ? m.error.message : null };
}
