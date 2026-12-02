// SPDX-License-Identifier: Apache-2.0
/**
 * THE CALM HEADER'S TWO PIECES (option A, owner pick 2026-11-04): okuro's
 * mark with the 5-hour budget as a thin ring, and the ⋯ menu that holds
 * everything about the machine. `ChatPanel.tsx` composes them into
 * `CalmHeader` (components/inline/session-header.tsx): mark · title · ⋯ · ×.
 *
 *   OkuroMark  the ring is the budget — grey until 80 %, the warning colour
 *              from 80 % (`shell/chat/budget.ts`); the centre dot is the
 *              session's state (the one calm dot: it breathes while running,
 *              motion-safe). Exact numbers on hover and focus.
 *   PanelMenu  model (in plain words, `shell/chat/models.ts`), the tool set
 *              (`/tools`), new session, reconnect okuro, stop, and the
 *              numbers — the budget and this chat's tokens. Every slash
 *              command still works in the composer; the menu says so.
 */
import { useState } from "react";
import { Bot, MoreHorizontal, Plus, RefreshCw, Square, Wrench } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { compact } from "@/components/inline/session-header";
import { TONE_DOT, TONE_VAR } from "@/lib/color-class";
import { roleOf } from "@/lib/status-vocabulary";
import { optionKey, type ChatModelOption } from "@/lib/chat-api";
import { cn } from "@/lib/utils";
import type { SessionState } from "@/types/inline";
import { budgetText, type Budget } from "../chat/budget";
import { useCopresenceTarget } from "../chat/copresence";
import { groupByWhere, modelWords, type ModelWords } from "../chat/models";

// ── the mark ──────────────────────────────────────────────────────────

/** The option A mark's geometry, in its own 22-unit box (the signed-off
 *  mock: ring r=9, stroke 2). Drawn at the header's icon size. */
const BOX = 22;
const R = 9;
const STROKE = 2;
const C = 2 * Math.PI * R;

/** No session yet (`idle`), a session's state, or its stream reconnecting. */
export type MarkState = "idle" | "reconnecting" | SessionState;

const STATE_WORDS: Record<MarkState, string> = {
  idle: "ready",
  reconnecting: "reconnecting",
  running: "running",
  paused: "paused",
  done: "done",
  cancelled: "cancelled",
  error: "stopped on an error",
};

export function OkuroMark({
  budget,
  state,
  noBudget,
}: {
  budget: Budget | null;
  state: MarkState;
  /** What the tooltip says when there is no ring to read ("On this computer — no cloud budget"). */
  noBudget: string;
}) {
  const numbers = budget ? budgetText(budget) : noBudget;
  const said = `okuro, ${STATE_WORDS[state]}. ${numbers}`;
  const dot =
    state === "idle" ? "bg-fg-muted" : state === "reconnecting" ? TONE_DOT.warning : TONE_DOT[roleOf(state)];
  const breathing = state === "running" || state === "reconnecting";
  return (
    <TooltipProvider delayDuration={150}>
      <Tooltip>
        <TooltipTrigger asChild>
          <button
            type="button"
            className="relative grid size-5 shrink-0 place-items-center rounded-full outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
            aria-label={said}
            data-testid="okuro-mark"
            data-state={state}
            data-tone={budget?.tone ?? "none"}
          >
            <svg viewBox={`0 0 ${BOX} ${BOX}`} className="absolute inset-0 size-full" aria-hidden>
              <circle cx={BOX / 2} cy={BOX / 2} r={R} fill="none" stroke="var(--sh-hairline)" strokeWidth={STROKE} />
              {budget && budget.pct > 0 ? (
                <circle
                  cx={BOX / 2}
                  cy={BOX / 2}
                  r={R}
                  fill="none"
                  stroke={budget.tone === "warning" ? TONE_VAR.warning : TONE_VAR.neutral}
                  strokeWidth={STROKE}
                  strokeDasharray={`${(C * budget.pct) / 100} ${C}`}
                  transform={`rotate(-90 ${BOX / 2} ${BOX / 2})`}
                  data-testid="okuro-mark-arc"
                />
              ) : null}
            </svg>
            <span aria-hidden className={cn("size-1.5 rounded-full", dot, breathing && "motion-safe:animate-pulse")} />
          </button>
        </TooltipTrigger>
        <TooltipContent side="bottom" align="start" data-testid="okuro-mark-tip">
          {numbers}
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}

// ── the ⋯ menu ────────────────────────────────────────────────────────

const ITEM = "group text-xs";
const NOTE = "px-2 py-1 text-3xs font-normal text-tertiary";
/** A row's secondary words: quiet, and in the row's own ink while it is
 *  highlighted (tertiary on the accent fill was unreadable — measured). */
const SECOND = "text-3xs text-tertiary group-focus:text-inherit group-data-[state=open]:text-inherit";

export function PanelMenu({
  options,
  shown,
  onPickModel,
  tools,
  onTools,
  onNew,
  onReconnect,
  budget,
  usage,
  onStop,
}: {
  options: ChatModelOption[];
  /** The model the panel shows: the running session's, else the pick. */
  shown: ModelWords & { key: string | null };
  onPickModel(option: ChatModelOption): void;
  /** `12 tools · Knowledge` — null before a session has a scope. */
  tools: string | null;
  onTools(): void;
  onNew(): void;
  onReconnect(): void;
  budget: Budget | null;
  /** This chat's tokens — only once a session exists. */
  usage?: { input_tokens: number; output_tokens: number };
  /** Present only while a session can be stopped. */
  onStop?: () => void;
}) {
  // STOP IS TWO STEPS, like the old header's button: the first pick arms it
  // (the menu stays open), the second stops. Closing the menu disarms.
  const [armed, setArmed] = useState(false);
  // CO-PRESENCE: "where do I change the chat's model?" — okuro points here
  // (okuro's manual, web/ui_manual.json: ui:chat.menu).
  const { ref: coMenuRef } = useCopresenceTarget("ui:chat.menu", "Model, tools, new session");
  const pickable = options.filter((o) => o.provider !== "auto");
  return (
    <DropdownMenu onOpenChange={(o) => !o && setArmed(false)}>
      <DropdownMenuTrigger asChild>
        <Button
          ref={coMenuRef}
          size="icon-xs"
          variant="ghost"
          className="text-tertiary"
          aria-label="Chat menu — model, tools, new session"
          title="Model, tools, new session"
          data-testid="chat-panel-menu"
        >
          <MoreHorizontal aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-64" data-testid="chat-panel-menu-content">
        {budget || usage ? (
          <DropdownMenuLabel className={NOTE} data-testid="chat-panel-menu-numbers">
            {budget ? <span className="block">{budgetText(budget)}</span> : null}
            {usage ? (
              <span
                className="block"
                title={`${usage.input_tokens} input / ${usage.output_tokens} output tokens`}
              >
                This chat · {compact(usage.input_tokens)} in · {compact(usage.output_tokens)} out
              </span>
            ) : null}
          </DropdownMenuLabel>
        ) : null}
        <DropdownMenuSub>
          <DropdownMenuSubTrigger className={ITEM} data-testid="chat-panel-menu-model">
            <Bot aria-hidden />
            <span className="shrink-0">Model</span>
            <span className={cn("ml-auto min-w-0 truncate", SECOND)} title={shown.title}>
              {shown.line}
            </span>
          </DropdownMenuSubTrigger>
          <DropdownMenuSubContent className="w-64" data-testid="chat-panel-model-list">
            <DropdownMenuRadioGroup
              value={shown.key ?? ""}
              onValueChange={(key) => {
                const o = pickable.find((x) => optionKey(x) === key);
                if (o) onPickModel(o);
              }}
            >
              {groupByWhere(pickable).map(([where, items], i) => (
                <div key={where}>
                  {i > 0 ? <DropdownMenuSeparator /> : null}
                  <DropdownMenuLabel className={NOTE}>{where}</DropdownMenuLabel>
                  {items.map((o) => {
                    const w = modelWords(o, options);
                    return (
                      <DropdownMenuRadioItem
                        key={optionKey(o)}
                        value={optionKey(o)}
                        disabled={!o.available}
                        className={ITEM}
                        title={o.available ? w.title : (o.note ?? `${w.title} · not available`)}
                        data-testid="chat-panel-model-option"
                        data-option-key={optionKey(o)}
                      >
                        <span className="min-w-0 truncate">{w.name}</span>
                        {w.model ? <span className={cn("ml-auto shrink-0", SECOND)}>{w.model}</span> : null}
                      </DropdownMenuRadioItem>
                    );
                  })}
                </div>
              ))}
            </DropdownMenuRadioGroup>
          </DropdownMenuSubContent>
        </DropdownMenuSub>
        <DropdownMenuItem className={ITEM} onSelect={onTools} data-testid="chat-panel-menu-tools">
          <Wrench aria-hidden />
          <span className="shrink-0">Tools</span>
          {tools ? <span className={cn("ml-auto min-w-0 truncate", SECOND)}>{tools}</span> : null}
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem className={ITEM} onSelect={onNew} data-testid="chat-panel-menu-new">
          <Plus aria-hidden />
          New session
        </DropdownMenuItem>
        <DropdownMenuItem className={ITEM} onSelect={onReconnect} data-testid="chat-panel-menu-reconnect">
          <RefreshCw aria-hidden />
          Reconnect okuro
        </DropdownMenuItem>
        {onStop ? (
          <DropdownMenuItem
            className={ITEM}
            variant="destructive"
            onSelect={(e) => {
              if (!armed) {
                e.preventDefault();
                setArmed(true);
                return;
              }
              onStop();
            }}
            data-testid="chat-panel-menu-stop"
            data-armed={armed ? "" : undefined}
          >
            <Square aria-hidden />
            {armed ? "Click again to stop" : "Stop the session"}
          </DropdownMenuItem>
        ) : null}
        <DropdownMenuSeparator />
        <p className={NOTE}>Type / in the message box for every command.</p>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
