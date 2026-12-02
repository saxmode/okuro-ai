// <!-- AGENT_HEADER
// role: code
// purpose: The LOCAL PROMPT ASSISTANT's two faces (owner 2026-11-08,
//   inference/prompt_assistant). On Make: the switch "Write prompts locally",
//   inactive until a text model is registered — then it says so and links to
//   Abilities › Write, where the model is registered. On Abilities › Write
//   (inside Details, where model names live): the list of text models that
//   can write prompts, one radio each. Inside an isolation the switch is
//   always on and not the person's to move.
// index: PromptWriterSwitch | PromptAssistantSection | ASSISTANT_ANCHOR | wantsAssistant
// AGENT_HEADER_END -->
import { useEffect, useRef } from "react";
import { Link } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { SectionLabel } from "@/components/ui/section-label";
import { Switch } from "@/components/ui/switch";
import { toastError } from "@/lib/error-toast";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { abilitiesApi, gbText, type PromptAssistantOptions } from "@/lib/abilities-api";
import { makeApi, type PromptAssistantState } from "@/lib/make-api";

/** The address's anchor on Abilities › Write: the fold opens and scrolls to it. */
const ASSISTANT_ANCHOR = "prompt-assistant";
const REGISTER_HERE = `/deliver/produce/write?view=abilities#${ASSISTANT_ANCHOR}`;
/** Abilities' discovery page, on the text models. */
const ADD_TEXT_MODEL = "/deliver/produce?view=abilities&cat=text&cap=text";

const STATE_KEY = ["make", "prompt-assistant"] as const;
const OPTIONS_KEY = ["abilities", "prompt-assistant"] as const;

const LINK = "text-xs text-accent underline underline-offset-2 hover:opacity-80";

/** Did the address ask for the assistant's section? */
export function wantsAssistant(): boolean {
  return window.location.hash === `#${ASSISTANT_ANCHOR}`;
}

function statusLine(s: PromptAssistantState): string | null {
  if (s.missing) return "The model registered for this is gone, so prompts cannot be written while this is on.";
  if (s.isolated) return s.model
    ? `Always on in ${s.isolated} mode: ${s.model.name} writes the prompts locally.`
    : `Always on in ${s.isolated} mode: it writes with its default local model.`;
  if (!s.model) return "Needs a text model registered as the local prompt assistant.";
  return s.on ? `${s.model.name} writes the prompts, on this computer.` : `Off: okuro's usual writer. On: ${s.model.name}.`;
}

/** The switch on Make. */
export function PromptWriterSwitch() {
  const qc = useQueryClient();
  const { ref: coSwitchRef } = useCopresenceTarget("ui:produce.write-locally", "Write prompts locally");
  const q = useQuery({ queryKey: STATE_KEY, queryFn: makeApi.promptAssistant });
  const flip = useMutation({
    mutationFn: makeApi.setPromptAssistant,
    onSuccess: (s) => qc.setQueryData(STATE_KEY, s),
    onError: (e: unknown) => toastError("Could not change who writes the prompts", e),
  });
  const s = q.data;
  if (!s) return null;
  // off is always allowed, so a model that went away never traps the switch on
  const canMove = !s.isolated && (!!s.model || s.on);
  const needsRegistering = !!s.missing || (!s.isolated && !s.model);
  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1" data-slot="prompt-writer">
      <Switch ref={coSwitchRef} id="make-local-writer" size="sm" checked={!!s.on} disabled={!canMove || flip.isPending}
        onCheckedChange={(on) => flip.mutate(on)} />
      <label htmlFor="make-local-writer" className="text-sm text-fg">Write prompts locally</label>
      <span className={`text-xs ${s.missing ? "text-warning" : "text-fg-muted"}`} role="status">{statusLine(s)}</span>
      {needsRegistering && (
        <Link to={REGISTER_HERE} className={LINK}>
          {s.missing ? "Register another in Abilities" : "Register one in Abilities"}
        </Link>
      )}
    </div>
  );
}

function detailsOf(m: PromptAssistantOptions["candidates"][number]): string {
  return [m.vram_gb != null ? gbText(m.vram_gb) : null, m.tok_s != null ? `${Math.round(m.tok_s)} tok/s` : null]
    .filter(Boolean).join(" · ");
}

/** Abilities › Write: which text model is the local prompt assistant. */
export function PromptAssistantSection() {
  const qc = useQueryClient();
  const { ref: coModelsRef } = useCopresenceTarget("ui:produce.prompt-assistant", "Local prompt assistant");
  const q = useQuery({ queryKey: OPTIONS_KEY, queryFn: abilitiesApi.promptAssistant });
  const here = useRef<HTMLElement>(null);
  const loaded = q.isSuccess;
  useEffect(() => {
    if (loaded && wantsAssistant()) here.current?.scrollIntoView?.({ block: "center" });
  }, [loaded]);
  const pick = useMutation({
    mutationFn: abilitiesApi.registerPromptAssistant,
    onSuccess: (got) => {
      qc.setQueryData(OPTIONS_KEY, got);
      void qc.invalidateQueries({ queryKey: STATE_KEY });
    },
    onError: (e: unknown) => toastError("Could not register this model", e),
  });
  const o = q.data;
  const models = o?.candidates ?? [];
  return (
    <section ref={here} id={ASSISTANT_ANCHOR} className="space-y-2" aria-label="Local prompt assistant">
      <SectionLabel>Local prompt assistant</SectionLabel>
      <p className="text-sm text-fg-muted">
        {o?.isolated
          ? `Writes Make's prompts locally in ${o.isolated} mode, where the writer is always on.`
          : "Writes Make's prompts on this computer when “Write prompts locally” is on."}
      </p>
      {o && models.length === 0 && (
        <p className="text-sm text-fg-muted">
          No text model that passed its test here can do this yet.{" "}
          <Link to={ADD_TEXT_MODEL} className={LINK}>Add a text model</Link>, then register it here.
        </p>
      )}
      {o && o.missing && (
        <p className="text-sm text-warning" role="status">
          The model registered before cannot write any more. Choose another.
        </p>
      )}
      {models.length > 0 && (
        <div ref={coModelsRef} role="radiogroup" aria-label="Local prompt assistant"
          className="max-h-72 space-y-1 overflow-y-auto rounded-md border border-border-subtle p-2">
          <Row name={o?.isolated ? "Default writer" : "None"}
            hint={o?.isolated ? "Use this mode's default local writer" : "Make keeps its usual writer"}
            checked={!o?.model} busy={pick.isPending}
            onPick={() => pick.mutate(null)} />
          {models.map((m) => (
            <Row key={m.id} name={m.name} hint={detailsOf(m)} checked={o?.model === m.id}
              busy={pick.isPending} onPick={() => pick.mutate(m.id)} />
          ))}
        </div>
      )}
      {o?.min_context != null && (
        <p className="text-xs text-fg-subtle">
          Listed: text models that passed their test here, served with at least{" "}
          {o.min_context.toLocaleString("en-US")} of context. Smaller ones cannot hold a Recipe's instructions.
        </p>
      )}
    </section>
  );
}

function Row({ name, hint, checked, busy, onPick }: {
  name: string; hint: string; checked: boolean; busy: boolean; onPick: () => void;
}) {
  return (
    <label data-okuro-member="ui:produce.prompt-assistant" data-okuro-value={name}
      className="flex items-baseline gap-2 text-sm text-fg">
      <input type="radio" name="prompt-assistant" checked={checked} disabled={busy} onChange={onPick} />
      <span className="min-w-0 break-words">{name}</span>
      {hint && <span className="text-xs text-fg-muted">{hint}</span>}
    </label>
  );
}
