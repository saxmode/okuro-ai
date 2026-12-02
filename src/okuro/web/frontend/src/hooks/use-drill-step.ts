import { useCallback } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router";

/**
 * A DRILL-IN IS A HISTORY STEP — class C5 of the phone audit, 2026-09-27.
 *
 * On a phone a list/detail page shows one pane at a time, so opening an item is
 * a navigation in the reader's head. The system Back gesture has to undo it.
 * Measured before this hook: on /know/notes and /system/settings, opening a
 * note or a section left the URL alone (notes) or REPLACED it (settings), and
 * Back left the page entirely.
 *
 * `open(id)` writes `?{param}=id`. It PUSHES going from the list into an item
 * and REPLACES going from one item to another, so Back always lands on the
 * list, however many items were opened on the way. `back()` pops the entry
 * this hook pushed. When there is none (the page was opened on a deep link), it
 * removes the param in place instead, so Back never leaves the app.
 * Every other query param (`?view=` belongs to the shell) is kept.
 */
export function useDrillStep(param: string) {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const location = useLocation();
  const value = params.get(param);
  const pushedHere = (location.state as { drill?: string } | null)?.drill === param;

  const open = useCallback(
    (id: string) => {
      setParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          next.set(param, id);
          return next;
        },
        // A replace keeps the entry's own state: an item reached by a deep
        // link has no pushed list below it, and must not claim one.
        params.has(param)
          ? { replace: true, state: location.state }
          : { state: { drill: param } },
      );
    },
    [location.state, param, params, setParams],
  );

  const back = useCallback(() => {
    if (pushedHere) {
      navigate(-1);
      return;
    }
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.delete(param);
        return next;
      },
      { replace: true },
    );
  }, [navigate, param, pushedHere, setParams]);

  return { value, open, back };
}
