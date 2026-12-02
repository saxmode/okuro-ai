/**
 * PEOPLE-NG — the owner lock on screen (contract r2 UL):
 *
 *   OwnerBadge        always visible in the leaf's title row: "Owner view
 *                     unlocked" + a one-click Lock, or a "Locked" Unlock, or —
 *                     while a Lock the server never confirmed holds — "Server
 *                     lock failed" + Retry lock (an alert that stays until it works)
 *   LockedBlock       the locked state wherever owner data would show — one
 *                     line and an Unlock button; no counts, no titles
 *   OwnerGate         renders its children only while unlocked (their
 *                     queries never mount otherwise), else a LockedBlock
 *   UnlockDialogHost  the one unlock dialog, mounted once by the leaf
 *
 * NEITHER "LOCKED" NOR "UNLOCKED" BEFORE THE STATUS ANSWERS. On a fresh load
 * `unlocked` is false until the status read returns; saying "Locked" then
 * would flash a wrong state at a valid session (B4's headless walk). The badge
 * and every locked line render nothing until the status has answered.
 *
 * The dialog prints the server's claim and its three residuals verbatim
 * (frozen shapes §5.2): the lock is an honest claim, not a promise that owner
 * views never reach a model.
 */

import { useId, useState, type ReactNode } from "react";
import { Link } from "react-router";
import { Loader2, Lock, LockOpen } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { TONE_DOT } from "@/lib/color-class";
import {
  KEYRING_NOT_INITIALIZED,
  OWNER_UNLOCK_REFUSED,
  ownerErrorCode,
  retryAfter,
} from "@/lib/people-ng-owner-api";
import { cn } from "@/lib/utils";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { errorText } from "../parts";
import { useOwnerSession, useUnlock, useUnlockDialog } from "./session";

export function OwnerBadge() {
  const { unlocked, lock, locking, lockFailed, requestUnlock, statusLoading } = useOwnerSession();
  if (statusLoading) return null;
  if (lockFailed) {
    // The page is locked; the server session may not be. Say so until a retry works.
    return (
      // Wraps: on a phone the title row leaves ~200 px beside the section switch (B3 walk, 390 px).
      <span className="flex flex-wrap items-center gap-x-1.5 gap-y-1" data-testid="owner-badge" data-state="locked" data-lock-failed="">
        <span role="alert" className="whitespace-nowrap text-xs font-semibold text-error">
          Server lock failed
          <span className="sr-only">: this page is locked, but the owner session may still be open on the server.</span>
        </span>
        <Button size="xs" variant="outline" onClick={lock} disabled={locking}>
          {locking ? <Loader2 className="animate-spin" /> : <Lock />}
          Retry lock
        </Button>
      </span>
    );
  }
  if (unlocked) {
    return (
      <span className="flex items-center gap-1.5" data-testid="owner-badge" data-state="unlocked">
        {/* Not StatusBadge: its 10 px label measured 4.07:1 on the dark profile (needs 4.5).
            The state is the words in the foreground ink; the warning dot only repeats it. */}
        <span className="case-label inline-flex items-center gap-1.5 text-xs font-semibold tracking-wide text-fg">
          <span aria-hidden className={cn("h-2 w-2 shrink-0 rounded-full", TONE_DOT.warning)} />
          Owner view unlocked
        </span>
        <Button size="xs" variant="outline" onClick={lock} disabled={locking}>
          <Lock />
          Lock
        </Button>
      </span>
    );
  }
  return (
    <Button size="xs" variant="ghost" onClick={requestUnlock} data-testid="owner-badge" data-state="locked">
      <Lock />
      Locked · Unlock
    </Button>
  );
}

/** One line + Unlock. `what` names what unlocking shows, in plain words. */
export function LockedBlock({ what, className }: { what: string; className?: string }) {
  const { requestUnlock, statusLoading } = useOwnerSession();
  if (statusLoading) return null;
  return (
    <div
      data-testid="locked-block"
      className={cn(
        "flex flex-wrap items-center gap-2 rounded-md border border-dashed border-border px-3 py-2",
        className,
      )}
    >
      <Lock className="h-3.5 w-3.5 shrink-0 text-fg-subtle" aria-hidden />
      <span className="min-w-0 flex-1 text-xs text-fg-muted">Unlock the owner view to see {what}.</span>
      <Button size="xs" variant="outline" onClick={requestUnlock}>
        <LockOpen />
        Unlock
      </Button>
    </div>
  );
}

export function OwnerGate({ what, children, className }: { what: string; children: ReactNode; className?: string }) {
  const { unlocked } = useOwnerSession();
  return unlocked ? <>{children}</> : <LockedBlock what={what} className={className} />;
}

function unlockError(e: unknown): ReactNode {
  const wait = retryAfter(e);
  if (wait != null) return `Too many tries. Try again in ${Math.ceil(wait)} seconds.`;
  const code = ownerErrorCode(e);
  if (code === OWNER_UNLOCK_REFUSED) return "That master password or unlock code is not right.";
  if (code === KEYRING_NOT_INITIALIZED) {
    return (
      <>
        The keyring vault does not exist yet.{" "}
        <Link to="/system/settings?tab=keyring" className="underline">
          Create it in Settings › Keyring
        </Link>
        .
      </>
    );
  }
  return errorText(e);
}

export function UnlockDialogHost() {
  const [open, setOpen] = useUnlockDialog();
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      {/* The body unmounts with the dialog, so a closed dialog keeps no secret and no stale error. */}
      {open && <UnlockBody onDone={() => setOpen(false)} />}
    </Dialog>
  );
}

function UnlockBody({ onDone }: { onDone: () => void }) {
  const { session } = useOwnerSession();
  const unlock = useUnlock();
  const [secret, setSecret] = useState("");
  const errorId = useId();
  // CO-PRESENCE: a step of okuro's guide when adding a person needs the
  // owner view. The guide waits for the form to be SENT and never reads it.
  const { ref: coSecretRef } = useCopresenceTarget("ui:people.unlock", "Master password or unlock code");

  const submit = () => {
    if (!secret || unlock.isPending) return;
    unlock.mutate(secret, {
      onSuccess: (s) => {
        setSecret("");
        if (s.unlocked) onDone();
      },
    });
  };

  const residuals = session?.residuals ?? [];
  return (
    <DialogContent className="sm:max-w-md" data-testid="unlock-dialog">
      <DialogHeader>
        <DialogTitle>Unlock the owner view</DialogTitle>
        <DialogDescription>
          Shows what you keep about people — notes, working style, how you know them — on this screen. It locks
          again {Math.round((session?.ttl_seconds ?? 900) / 60)} minutes after your last action.
        </DialogDescription>
      </DialogHeader>
      <form
        className="flex flex-col gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <Input
          ref={coSecretRef}
          type="password"
          value={secret}
          onChange={(e) => setSecret(e.target.value)}
          placeholder="Master password or unlock code"
          aria-label="Master password or unlock code"
          // Not "current-password": a browser that saved and auto-filled it
          // would unlock for anything driving this browser (residual ii).
          autoComplete="off"
          autoFocus
          aria-invalid={unlock.isError || undefined}
          aria-describedby={unlock.isError ? errorId : undefined}
        />
        {unlock.isError && (
          <p id={errorId} role="alert" className="text-xs text-error">
            {unlockError(unlock.error)}
          </p>
        )}
      </form>
      {(session?.claim || residuals.length > 0) && (
        <div className="flex flex-col gap-1 rounded-md border border-border px-3 py-2" data-testid="unlock-residuals">
          {session?.claim && <p className="text-xs text-fg">What this promises: {session.claim}.</p>}
          {residuals.length > 0 && (
            <>
              <p className="text-xs text-fg-muted">What it does not cover:</p>
              <ul className="list-disc pl-4 text-xs text-fg-muted">
                {residuals.map((r) => (
                  <li key={r}>{r}</li>
                ))}
              </ul>
            </>
          )}
        </div>
      )}
      <DialogFooter>
        <Button variant="ghost" size="sm" onClick={onDone}>
          Cancel
        </Button>
        <Button size="sm" onClick={submit} disabled={!secret || unlock.isPending}>
          {unlock.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <LockOpen className="h-3.5 w-3.5" />}
          Unlock
        </Button>
      </DialogFooter>
    </DialogContent>
  );
}
