// <!-- AGENT_HEADER
// role: code
// purpose: The Try flow on the discovery page, ONE question at a time (owner,
//   2026-10-15: "asks the user after clicking 'try' what quality should be
//   used and if downloads should be auto-approved"). 1 · the licence confirm
//   every Try passes (owner decision 776c7b47; LicenceConfirmPanel without
//   its old permission row). 2 · Which quality: up to three choices from the
//   model's real files, one recommended (skipped when the model comes in one
//   version; with no recommendation — a release whose models tie — nothing
//   is picked for him). 3 · May okuro download without asking, up to the chosen
//   quality's size (recommended) — or ask me before every download. Start
//   sends accept_licence + quality + download_allowed_gb (the existing Try
//   permission) in one decision. The SERVER owns every word and number
//   (GET /api/models/discoveries/{id}/try-choices); this file lays them out.
// index: TryQuestions | QualityStep | DownloadStep | OptionCard | Step
// AGENT_HEADER_END -->
import { useEffect, useState, type ReactNode, type Ref } from "react";
import { useQuery } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  modelsApi,
  type LicenceView,
  type TryChoices,
  type TryQualityId,
  type TryQualityOption,
} from "@/lib/models-api";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { LicenceConfirmPanel } from "./new-for-you";

export const tryChoicesKey = (catalogId: string) => ["produce", "try-choices", catalogId] as const;

export type TryAnswers = { quality: TryQualityId | null; allowGb: number | null };

type StepId = "licence" | "quality" | "download";

/** The whole Try, one question at a time. `lic`: the licence to confirm
 *  (a new object — a 409 from the server — opens the licence again). */
export function TryQuestions({ catalogId, lic, pending, focusRef, onStart, onCancel }: {
  catalogId: string;
  lic: LicenceView;
  pending: boolean;
  focusRef?: Ref<HTMLDivElement>;
  onStart: (a: TryAnswers) => void;
  onCancel: () => void;
}) {
  const [step, setStep] = useState<StepId>("licence");
  const [quality, setQuality] = useState<TryQualityId | null>(null);
  useEffect(() => setStep("licence"), [lic]);
  const q = useQuery({ queryKey: tryChoicesKey(catalogId), queryFn: () => modelsApi.tryChoices(catalogId),
                       staleTime: 60_000 });
  const c = q.data;
  const options = c?.quality.options ?? [];
  // no recommendation (a release whose models tie, try_choices): nothing is
  // picked for the owner — he chooses
  const fallback = c?.ask_quality && !options.some((o) => o.recommended) ? null
    : options.find((o) => o.recommended) ?? options[0] ?? null;
  const picked = options.find((o) => o.id === quality) ?? fallback;
  const total = c?.ask_quality ? 2 : 1;

  if (step === "licence") {
    return (
      <LicenceConfirmPanel lic={lic} pending={false} focusRef={focusRef} askPermission={false}
        onConfirm={() => setStep("quality")}
        onCancel={onCancel} />
    );
  }
  if (q.isLoading) {
    return (
      <Step label="Try" counter="" question="Reading the model's files…">
        <div className="h-24 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" aria-busy="true" />
      </Step>
    );
  }
  if (step === "quality" && c?.ask_quality) {
    return (
      <QualityStep c={c} selected={picked?.id ?? null} onSelect={setQuality}
        onNext={() => setStep("download")} onBack={() => setStep("licence")} onCancel={onCancel} />
    );
  }
  return (
    <DownloadStep c={c ?? null} option={picked} counter={total > 1 ? `Question ${total} of ${total}` : ""}
      failed={q.isError} pending={pending}
      onStart={(allow) => onStart({
        quality: picked?.id ?? null,
        allowGb: allow && picked ? picked.allow_gb : null,
      })}
      onBack={() => setStep(c?.ask_quality ? "quality" : "licence")} onCancel={onCancel} />
  );
}

function QualityStep({ c, selected, onSelect, onNext, onBack, onCancel }: {
  c: TryChoices; selected: TryQualityId | null; onSelect: (id: TryQualityId) => void;
  onNext: () => void; onBack: () => void; onCancel: () => void;
}) {
  // CO-PRESENCE: the question and its Next are steps of okuro's guide.
  const { ref: coPickRef } = useCopresenceTarget("ui:produce.try-quality", "Which quality to download");
  const { ref: coNextRef } = useCopresenceTarget("ui:produce.try-next", "Next");
  return (
    <Step label="Quality" counter="Question 1 of 2" question={c.quality.question}
      foot={<p className="text-xs text-fg-subtle">{c.quality.basis}</p>}
      actions={
        <>
          <Button ref={coNextRef} size="sm" disabled={!selected} onClick={onNext}>Next</Button>
          <Button size="sm" variant="outline" onClick={onBack}>Back</Button>
          <Button size="sm" variant="ghost" onClick={onCancel}>Cancel</Button>
        </>
      }>
      <div ref={coPickRef} role="radiogroup" aria-label={c.quality.question} className="space-y-1.5">
        {c.quality.options.map((o) => (
          <OptionCard key={o.id} checked={selected === o.id} onSelect={() => onSelect(o.id)}
            label={o.label} recommended={o.recommended}
            face={`${o.size_text} · ${o.speed_text}`} detail={o.detail} warn={o.speed === "no"} />
        ))}
      </div>
    </Step>
  );
}

function DownloadStep({ c, option, counter, failed, pending, onStart, onBack, onCancel }: {
  c: TryChoices | null; option: TryQualityOption | null; counter: string; failed: boolean;
  pending: boolean; onStart: (allow: boolean) => void; onBack: () => void; onCancel: () => void;
}) {
  const canAllow = !!option;
  const [choice, setChoice] = useState<"allow" | "ask">(
    canAllow && c?.download.recommended !== "ask" ? "allow" : "ask");
  // CO-PRESENCE: the question and its Start are steps of okuro's guide.
  const { ref: coPickRef } = useCopresenceTarget("ui:produce.try-downloads", "May okuro download without asking");
  const { ref: coStartRef } = useCopresenceTarget("ui:produce.try-start", "Start");
  const unknown = failed
    ? "okuro could not read this model's files — it asks you before every download."
    : c?.download.unknown ?? null;
  return (
    <Step label="Downloads" counter={counter}
      question={c?.download.question ?? "May okuro download it without asking?"}
      actions={
        <>
          <Button ref={coStartRef} size="sm" disabled={pending} onClick={() => onStart(choice === "allow")}>
            {pending ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
            Start
          </Button>
          <Button size="sm" variant="outline" disabled={pending} onClick={onBack}>Back</Button>
          <Button size="sm" variant="ghost" disabled={pending} onClick={onCancel}>Cancel</Button>
        </>
      }>
      <div ref={coPickRef} role="radiogroup" aria-label={c?.download.question ?? "Downloads"} className="space-y-1.5">
        {canAllow && (
          <OptionCard checked={choice === "allow"} onSelect={() => setChoice("allow")}
            label={option.allow_label} recommended={c?.download.recommended === "allow"}
            face={c?.download.covers ?? ""} detail={option.detail} />
        )}
        <OptionCard checked={choice === "ask"} onSelect={() => setChoice("ask")}
          label={c?.download.ask_label ?? "Ask me before every download"}
          recommended={!canAllow || c?.download.recommended === "ask"}
          face={unknown ?? c?.download.ask_note ?? ""} detail="" />
      </div>
    </Step>
  );
}

/** One answer of a question: a radio card, the server's words. */
function OptionCard({ checked, onSelect, label, recommended, face, detail, warn = false }: {
  checked: boolean; onSelect: () => void; label: string; recommended: boolean;
  face: string; detail: string; warn?: boolean;
}) {
  return (
    <button type="button" role="radio" aria-checked={checked} onClick={onSelect}
      data-okuro-value={label} data-okuro-detail={face || undefined}
      className={`w-full min-w-0 rounded-md border p-2.5 text-left transition-colors ${
        checked ? "border-fg bg-surface-elevated" : "border-border-subtle bg-surface hover:border-border"}`}>
      <span className="flex items-start gap-2">
        <span aria-hidden="true"
          className={`mt-1.5 inline-block size-2 shrink-0 rounded-full ${checked ? "bg-fg" : "bg-border"}`} />
        <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          <span className="text-sm font-medium text-fg">{label}</span>
          {recommended && (
            <span className="case-label rounded-inner bg-primary px-1.5 text-3xs font-bold tracking-wider text-primary-foreground">
              Recommended
            </span>
          )}
        </span>
      </span>
      {face && <span className={`mt-1 block text-sm ${warn ? "text-warning" : "text-fg-muted"}`}>{face}</span>}
      {detail && <span className="mt-0.5 block break-words text-xs text-fg-subtle">{detail}</span>}
    </button>
  );
}

/** The frame every question shares: what it is about, which of how many,
 *  the question, its answers, then Next / Start · Back · Cancel. */
function Step({ label, counter, question, children, foot, actions }: {
  label: string; counter: string; question: string; children: ReactNode;
  foot?: ReactNode; actions?: ReactNode;
}) {
  return (
    <div role="group" aria-label={label}
      className="space-y-2 rounded-md border border-border bg-surface-subtle p-3">
      {counter && <p className="case-label text-3xs font-bold tracking-wider text-fg-subtle">{counter}</p>}
      <p className="text-sm font-medium text-fg">{question}</p>
      {children}
      {foot}
      {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
    </div>
  );
}
