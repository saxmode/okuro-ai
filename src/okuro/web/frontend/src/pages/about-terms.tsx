import { useQuery } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";

import { fetchTerms, formatAcceptedAt, isTerms, type TermsResponse } from "@/lib/terms-api";

/**
 * /system/about?view=terms — the terms of use in full, and what this user
 * accepted: which version, when, under which account, through which path.
 *
 * READ-ONLY BY DESIGN. Acceptance is asked where it can stop something —
 * install, update, first start (`okuro terms`). A button here would record
 * consent from a page that gates nothing. When the shipped version is newer
 * than the accepted one, the page says so and names the command.
 *
 * ALL CONTENT IS FETCHED from `GET /api/terms`; the wording lives in
 * `src/okuro/legal/terms.txt` only.
 */

function SectionLabel({ children }: { children: React.ReactNode }) {
  return <h2 className="case-label text-2xs tracking-widest text-fg-muted">{children}</h2>;
}

/**
 * The text file is hard-wrapped at ~72 columns for terminals. On a page that
 * wrap would fight the column width, so blocks are reflowed: blank lines
 * separate blocks, single newlines inside a block become spaces. The header
 * block (title, Version, Effective) keeps its lines; "N. Title" blocks are
 * section headings.
 */
function TermsText({ text }: { text: string }) {
  const blocks = text.trim().split(/\n\s*\n/).map((b) => b.trim()).filter(Boolean);
  return (
    <div className="max-w-[72ch] space-y-4 text-sm leading-relaxed text-fg-muted">
      {blocks.map((block, i) => {
        if (i === 0) {
          return (
            <p key={i} className="whitespace-pre-line text-fg">
              {block}
            </p>
          );
        }
        if (/^\d+\.\s/.test(block) && !block.includes("\n")) {
          return (
            <h3 key={i} className="pt-2 text-sm font-medium text-fg">
              {block}
            </h3>
          );
        }
        return <p key={i}>{block.replace(/\s*\n\s*/g, " ")}</p>;
      })}
    </div>
  );
}

/** One label/value pair. The `<dl>` is the grid, so labels share one column
 *  sized to the longest label rather than a fixed width (the engine's 8px
 *  root makes any rem width half of what it reads as). */
function Row({ label, value, testId }: { label: string; value: React.ReactNode; testId?: string }) {
  return (
    <>
      <dt className="text-fg-muted">{label}</dt>
      <dd className="min-w-0 break-words text-fg" data-testid={testId}>
        {value}
      </dd>
    </>
  );
}

function Status({ data }: { data: TermsResponse }) {
  const rec = data.accepted;
  return (
    <section className="space-y-2" data-testid="terms-status">
      <SectionLabel>Your acceptance</SectionLabel>
      <dl className="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-6 gap-y-2 text-sm">
        <Row label="Version" value={`${data.version} · effective ${data.effective}`} testId="terms-shipped" />
        {rec ? (
          <>
            <Row label="Accepted" value={`version ${rec.version}`} testId="terms-accepted-version" />
            <Row label="On" value={formatAcceptedAt(rec.accepted_at)} testId="terms-accepted-at" />
            <Row label="By" value={<span className="font-mono">{rec.by}</span>} />
            <Row label="Through" value={rec.via} />
          </>
        ) : (
          <Row label="Accepted" value="Not accepted on this machine" testId="terms-accepted-version" />
        )}
      </dl>
      {!data.current && (
        <p className="type-small text-fg" data-testid="terms-outdated" role="status">
          {rec
            ? `You accepted version ${rec.version}. This okuro ships version ${data.version}; it asks again at the next start or update. `
            : "okuro asks for acceptance at the next start or update. "}
          To accept now, run <span className="font-mono">okuro terms accept</span> in a terminal.
        </p>
      )}
    </section>
  );
}

export function AboutTermsPage() {
  const { data, isLoading, isError } = useQuery({
    queryKey: ["terms"],
    queryFn: fetchTerms,
    staleTime: 60_000,
  });

  if (isLoading) {
    return (
      <div className="page-shell flex items-center gap-2 text-sm text-fg-muted">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> Loading the terms of use…
      </div>
    );
  }
  if (isError || !isTerms(data)) {
    return (
      <div className="page-shell space-y-2 text-sm text-fg-muted" data-testid="terms-error">
        <p>The terms of use could not be loaded.</p>
        <p>
          In a terminal: <span className="font-mono">okuro terms show</span>
        </p>
      </div>
    );
  }

  return (
    <div className="page-shell space-y-10">
      <p className="type-small text-fg-muted">The terms you accept to install and run okuro</p>
      <div className="grid grid-cols-1 gap-10 @2xl:grid-cols-[minmax(0,1fr)_minmax(0,320px)]">
        <article className="min-w-0 space-y-2" aria-label="Terms of use" data-testid="terms-text">
          <SectionLabel>Full text</SectionLabel>
          <TermsText text={data.text} />
        </article>
        <aside className="@2xl:order-last order-first">
          <Status data={data} />
        </aside>
      </div>
    </div>
  );
}
