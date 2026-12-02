import { useCallback, useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { ErrorText } from "@/lib/error-toast";
import { browserPushDevice, pushApi, type PushDevice } from "@/lib/push-api";

/**
 * "Notifications on this device" — okuro's own phone notifications (owner
 * ruling 2026-11-03, replacing ntfy). One switch for THIS device, one button
 * that sends a test to every device that has them on.
 *
 * What the switch can be:
 *   unsupported        this browser has no web push            disabled, one sentence
 *   needs-home-screen  iPhone/iPad Safari tab                  disabled, the Home Screen sentence
 *   blocked            the device's settings deny okuro        disabled, where to allow it
 *   unavailable        okuro cannot send (locked keyring …)    disabled, the server's reason
 *   off / on           this device's subscription              the switch works
 *
 * iOS asks for permission only INSIDE a tap, so turning it on calls
 * `requestPermission` as the first await of the switch's own handler — no
 * request may run before it.
 */

export const HOME_SCREEN_SENTENCE =
  "On iPhone, add okuro to the Home Screen first (Share → Add to Home Screen), then turn this on there.";
const UNSUPPORTED_SENTENCE = "This browser can't show okuro's notifications.";
const BLOCKED_SENTENCE =
  "Notifications are blocked for okuro on this device. Allow them in the device's settings, then come back here.";

function friendly(e: unknown): string | null {
  const name = (e as { name?: unknown } | null)?.name;
  if (name === "NotAllowedError") return "okuro was not allowed to show notifications on this device.";
  if (name === "AbortError") return "The push service did not answer. Try again in a minute.";
  return null;
}

export function PushSettings({ device = browserPushDevice }: { device?: PushDevice }) {
  const qc = useQueryClient();
  const support = device.support();
  const [endpoint, setEndpoint] = useState<string | null | undefined>(undefined);
  const [permission, setPermission] = useState<NotificationPermission>(() => device.permission());
  const [busy, setBusy] = useState<"on" | "off" | "test" | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [failure, setFailure] = useState<unknown>(null);

  useEffect(() => {
    let live = true;
    device
      .currentEndpoint()
      .then((ep) => live && setEndpoint(ep))
      .catch(() => live && setEndpoint(null));
    return () => {
      live = false;
    };
  }, [device]);

  const status = useQuery({
    queryKey: ["push", "status", endpoint ?? ""],
    queryFn: () => pushApi.status(endpoint ?? ""),
    enabled: endpoint !== undefined,
  });
  const refresh = useCallback(
    () => qc.invalidateQueries({ queryKey: ["push", "status"] }),
    [qc],
  );

  const on = Boolean(endpoint && status.data?.subscribed);
  const devices = status.data?.devices ?? 0;

  const turnOn = async () => {
    setBusy("on");
    setNote(null);
    setFailure(null);
    try {
      // FIRST await of the tap — iOS shows the prompt only from inside the gesture
      const perm = permission === "granted" ? "granted" : await device.requestPermission();
      setPermission(perm);
      if (perm !== "granted") {
        setNote(perm === "denied" ? BLOCKED_SENTENCE : "Notifications stay off on this device.");
        return;
      }
      const sub = await device.subscribe(status.data?.public_key ?? "");
      await pushApi.subscribe(sub, device.label());
      setEndpoint(sub.endpoint ?? null);
      setNote("Notifications are on for this device.");
      await refresh();
    } catch (e) {
      const plain = friendly(e);
      if (plain) setNote(plain);
      else setFailure(e);
    } finally {
      setBusy(null);
    }
  };

  const turnOff = async () => {
    setBusy("off");
    setNote(null);
    setFailure(null);
    try {
      const ep = (await device.unsubscribe()) ?? endpoint;
      if (ep) await pushApi.unsubscribe(ep);
      setEndpoint(null);
      setNote("Notifications are off for this device.");
      await refresh();
    } catch (e) {
      setFailure(e);
    } finally {
      setBusy(null);
    }
  };

  const sendTest = async () => {
    setBusy("test");
    setNote(null);
    setFailure(null);
    try {
      const r = await pushApi.test();
      setNote(r.message);
      await refresh();
    } catch (e) {
      setFailure(e);
    } finally {
      setBusy(null);
    }
  };

  // CO-PRESENCE: the switch and the test are the user's — turning it on asks THIS device for permission.
  const { ref: coSwitchRef } = useCopresenceTarget("ui:settings.push-switch", "Notifications on this device");
  const { ref: coTestRef } = useCopresenceTarget("ui:settings.push-test", "Send a test");
  let blocker: string | null = null;
  if (support === "needs-home-screen") blocker = HOME_SCREEN_SENTENCE;
  else if (support === "unsupported") blocker = UNSUPPORTED_SENTENCE;
  else if (status.data && !status.data.available)
    blocker = `okuro can't send notifications right now: ${status.data.reason}`;
  else if (permission === "denied" && !on) blocker = BLOCKED_SENTENCE;

  const loading = support === "ready" && (endpoint === undefined || status.isLoading);
  const state = blocker
    ? "blocked"
    : loading
      ? "loading"
      : on
        ? "on"
        : "off";

  return (
    <div className="flex flex-col gap-4" data-testid="push-settings" data-state={state}>
      <div className="flex items-center justify-between gap-3">
        <label htmlFor="push-this-device" className="min-w-0 flex-1 text-sm text-fg">
          Notifications on this device
        </label>
        {busy === "on" || busy === "off" || loading ? (
          <Loader2 size={14} className="animate-spin text-fg-tertiary" aria-hidden />
        ) : null}
        <Switch
          ref={coSwitchRef}
          id="push-this-device"
          checked={on}
          disabled={Boolean(blocker) || loading || busy !== null}
          onCheckedChange={(next) => void (next ? turnOn() : turnOff())}
        />
      </div>

      {blocker ? (
        <p className="text-sm text-fg-muted" data-testid="push-blocker">
          {blocker}
        </p>
      ) : (
        <p className="text-sm text-fg-muted">
          okuro tells you here when something needs you. A tap opens okuro where you can act on it.
        </p>
      )}

      {status.error ? (
        <div className="text-sm text-error">
          <ErrorText e={status.error} />
        </div>
      ) : null}

      <div className="flex flex-wrap items-center gap-3">
        <Button
          ref={coTestRef}
          variant="outline"
          onClick={() => void sendTest()}
          disabled={busy !== null || devices === 0 || Boolean(status.data && !status.data.available)}
        >
          {busy === "test" && <Loader2 size={14} className="animate-spin mr-2" />}
          Send a test
        </Button>
        <span className="text-xs text-fg-tertiary">
          {devices === 0
            ? "No device has notifications on yet."
            : `${devices} device${devices === 1 ? "" : "s"} with notifications on.`}
        </span>
      </div>

      {note ? (
        <p className="text-sm text-fg-secondary" role="status">
          {note}
        </p>
      ) : null}
      {failure ? (
        <div className="text-sm text-error" role="alert">
          <ErrorText e={failure} />
        </div>
      ) : null}
    </div>
  );
}
