// <!-- AGENT_HEADER
// role: code
// purpose: LoadMore — the end of a list that grows a page at a time. Owner rule
//   (2026-11-04): loading more NEVER jumps the page back to the top. The class
//   behind it: a next page that swaps the list for a loading state (a growing
//   limit in a query key, a full-list "Loading…") unmounts what is shown, the
//   page height collapses and the scroll lands at the top. So the list above
//   stays mounted and THIS is the only loading UI a next page gets: a small
//   button at the end ("Show more" / "Loading…"), an inline error with a retry,
//   and a sentinel that asks for the next page as the end comes near
//   (hooks/use-in-view; at most once per loaded count, so a page that brings
//   nothing new never loops). Pair it with appended pages (useInfiniteQuery, or
//   state that appends) — never with a query whose key grows.
// index: LoadMore
// AGENT_HEADER_END -->
import { useEffect, useRef } from "react";
import { Button } from "@/components/ui/button";
import { useInView } from "@/hooks/use-in-view";
import { cn } from "@/lib/utils";

export function LoadMore({
  hasMore,
  loading,
  onMore,
  count,
  error,
  label = "Show more",
  loadingLabel = "Loading…",
  auto = true,
  root = null,
  rootMargin = "800px",
  variant = "outline",
  size = "sm",
  className,
}: {
  /** there is a next page */
  hasMore: boolean;
  /** the next page is on its way */
  loading: boolean;
  onMore: () => void;
  /** how many are loaded — the sentinel asks once per count */
  count: number;
  /** the last next page failed: said inline, the button tries again */
  error?: string | null;
  label?: string;
  loadingLabel?: string;
  /** ask by itself as the end comes near (infinite scroll) */
  auto?: boolean;
  /** the scrolling box, when it is not the viewport (hooks/use-in-view) */
  root?: Element | null;
  rootMargin?: string;
  variant?: "outline" | "ghost";
  size?: "default" | "sm" | "xs";
  className?: string;
}) {
  const [ref, near] = useInView<HTMLDivElement>({ rootMargin, root });
  const asked = useRef<number | null>(null);
  useEffect(() => {
    if (!auto || !near || !hasMore || loading || error || asked.current === count) return;
    asked.current = count;
    onMore();
  }, [auto, near, hasMore, loading, error, count, onMore]);
  if (!hasMore && !error) return null;
  return (
    <div ref={ref} className={cn("flex flex-col items-center gap-1", className)} data-slot="load-more">
      {error && <p className="text-xs text-warning" role="alert">{error}</p>}
      <Button variant={variant} size={size} disabled={loading} aria-busy={loading || undefined}
        onClick={onMore}>
        {loading ? loadingLabel : error ? "Try again" : label}
      </Button>
    </div>
  );
}
