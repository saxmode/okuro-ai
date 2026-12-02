/**
 * YOU — the owner's own card (PEOPLE-PORT W3, R3 §3, owner decision 87f6c559).
 *
 *   read-only   a digest (you/words.ts youDigest): name, role, Presentation in
 *               a person's words (the shared PresentationItem), communication
 *               essentials. Never raw cognitive_style or a health-adjacent field.
 *   edit        "Edit in Settings" → Settings › Communication. One edit home.
 *   mounts      the top of HATS (block) and the MAP-centre peek (peek)
 *
 * TWO SUBSYSTEMS, TWO BLOCKS. This card reads the owner's yu profile
 * (GET /api/onboarding/profile, bearer); the hats below it are the people
 * module's owner_hats (owner session). The card writes nothing, so the two
 * write models never meet on this page.
 */

import { Link } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { Pencil } from "lucide-react";
import { ONBOARDING_PROFILE_KEY, onboardingApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import { ErrorBox, Loading } from "../parts";
import { PresentationItem } from "../profile/PresentationItem";
import { useProfileMeta } from "../profile/queries";
import { YOU_WORDS, youDigest } from "./words";

function Row({ label, values }: { label: string; values: string | readonly string[] | null }) {
  const shown = Array.isArray(values) ? values.join(", ") : values;
  return (
    <>
      <dt className="text-fg-muted">{label}</dt>
      <dd className={cn("min-w-0 break-words", shown ? "text-fg" : "text-fg-subtle")}>{shown || YOU_WORDS.notSet}</dd>
    </>
  );
}

export function YouCard({ variant = "block" }: { variant?: "block" | "peek" }) {
  const q = useQuery({ queryKey: ONBOARDING_PROFILE_KEY, queryFn: onboardingApi.profile, staleTime: 10_000 });
  const meta = useProfileMeta();
  const frame =
    variant === "block"
      ? "flex flex-col gap-3 rounded-md border border-border bg-surface px-3 py-2.5"
      : "flex flex-col gap-3 p-4";

  if (q.isLoading) return <Loading label="Loading your profile…" />;
  if (q.isError || !q.data) {
    return <ErrorBox what={YOU_WORDS.loadWhat} error={q.error} onRetry={() => q.refetch()} />;
  }
  const d = youDigest(q.data);
  return (
    <section className={frame} aria-label={YOU_WORDS.title} data-testid="you-card">
      <div className="flex flex-wrap items-start gap-2">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-semibold text-fg">{d.name}</span>
            <span className="rounded-full border border-border px-1.5 py-0.5 text-3xs case-label tracking-wider text-fg-subtle">
              {YOU_WORDS.chip}
            </span>
          </div>
          {d.role && <p className="mt-0.5 text-2xs text-fg-muted">{d.role}</p>}
        </div>
        <Link
          to={YOU_WORDS.settingsHref}
          title={YOU_WORDS.editTitle}
          className="inline-flex items-center gap-1 text-2xs text-fg-muted underline-offset-2 hover:text-fg hover:underline"
        >
          <Pencil className="h-3 w-3" />
          {YOU_WORDS.edit}
        </Link>
      </div>

      <div className="flex flex-col gap-1">
        <h4 className="text-2xs font-semibold text-fg-muted">{YOU_WORDS.presentation}</h4>
        <PresentationItem mode="read" value={d.presentation} meta={meta.data} />
      </div>

      <div className="flex flex-col gap-1">
        <h4 className="text-2xs font-semibold text-fg-muted">{YOU_WORDS.communication}</h4>
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs" aria-label={YOU_WORDS.communication}>
          <Row label={YOU_WORDS.length} values={d.length} />
          <Row label={YOU_WORDS.preferred} values={d.preferred} />
          <Row label={YOU_WORDS.avoided} values={d.avoided} />
        </dl>
      </div>
    </section>
  );
}
