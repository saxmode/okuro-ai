/**
 * Readable errors. A toast or an error line shows ONE plain sentence; the raw
 * error (stack text, exception, HTTP body) is folded under "Details". Never
 * `String(e)` in front of the owner — tests/notify/test_lint.py guards it.
 */
import { ApiError } from "@/lib/api";
import { toast } from "@/components/ui/toast";

export interface ErrorParts {
  /** one plain sentence */
  message: string;
  /** the raw error, folded */
  details: string;
}

const FALLBACK = "Something went wrong.";

/** HTTP status → one plain sentence, when the server sent only raw text. */
const STATUS_WORDS: Record<number, string> = {
  400: "okuro could not use that request.",
  404: "okuro doesn't know that one.",
  409: "It is busy right now — try again in a moment.",
  502: "okuro could not do this right now.",
  503: "okuro could not do this right now.",
};

/** Split any thrown value into a plain message and folded details. */
export function errorParts(e: unknown): ErrorParts {
  if (e instanceof ApiError) {
    const inner = (e.details as { detail?: unknown } | undefined)?.detail;
    if (inner && typeof inner === "object" && typeof (inner as { message?: unknown }).message === "string") {
      const d = inner as { message: string; details?: unknown };
      return { message: d.message, details: typeof d.details === "string" ? d.details : "" };
    }
    // a structured service answer ({why} / {error}) carries the reason as raw text
    const top = e.details as { why?: unknown; error?: unknown } | undefined;
    const raw = typeof top?.why === "string" ? top.why : typeof top?.error === "string" ? top.error : "";
    if (raw) return { message: STATUS_WORDS[e.status] ?? FALLBACK, details: raw };
    const offline = e.status === 0 || e.status >= 500;
    return {
      message: offline ? "okuro could not do this right now." : e.message || FALLBACK,
      details: `HTTP ${e.status}${e.message ? ` — ${e.message}` : ""}`,
    };
  }
  if (e instanceof TypeError && /fetch/i.test(e.message)) {
    return { message: "okuro is not reachable. Is it running?", details: e.message };
  }
  if (e instanceof Error) return { message: FALLBACK, details: e.message };
  return { message: FALLBACK, details: e == null ? "" : String(e) };
}

/** The folded body of an error: the plain sentence, then "Details". */
export function ErrorText({ e }: { e: unknown }) {
  const { message, details } = errorParts(e);
  return (
    <span>
      {message}
      {details && details !== message ? (
        <details className="mt-1">
          <summary className="cursor-pointer text-3xs">Details</summary>
          <pre className="whitespace-pre-wrap break-words text-3xs">{details}</pre>
        </details>
      ) : null}
    </span>
  );
}

/** `toast.error(title, e)` with the plain sentence and folded details. */
export function toastError(title: string, e: unknown): void {
  toast.error(title, { description: <ErrorText e={e} /> });
}
