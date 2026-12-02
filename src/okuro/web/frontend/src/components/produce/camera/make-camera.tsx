// SPDX-License-Identifier: Apache-2.0
/**
 * The Camera row of Make: one button that opens the camera control of what is
 * being made — the 3D room for a picture, the shot library for a clip — with
 * the server's vocabulary and read-back (sentence + per-setting badge for the
 * model that runs). Nothing set = nothing sent = a request as before.
 */
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { makeApi, type AbilityId } from "@/lib/make-api";
import { CameraControl } from "./camera-control";
import { aspectOf, type CameraRequest, type CameraValue } from "./camera-state";
import { ShotLibrary } from "./shot-library";

export function MakeCamera({
  ability, medium, engine, shape, request, value, onChange,
}: {
  ability: AbilityId;
  medium: "image" | "video";
  /** the model that runs (a pinned chip); absent = plain English for any model */
  engine?: string;
  shape?: string;
  /** what the value makes (null while nothing is set) */
  request: CameraRequest | null;
  value: CameraValue;
  onChange: (next: CameraValue) => void;
}) {
  // a camera that arrives with the control (Open in Make) is shown, not hidden behind the button
  const [open, setOpen] = useState(request !== null);
  const { ref: coToggle } = useCopresenceTarget("ui:produce.camera.toggle", "Camera");
  const vocab = useQuery({ queryKey: ["make", "camera", "vocab"], queryFn: () => makeApi.cameraVocab(), staleTime: Infinity, enabled: open });
  const key = JSON.stringify([ability, engine ?? null, request]);
  const read = useQuery({
    queryKey: ["make", "camera", "read", key],
    queryFn: () => makeApi.cameraRead({ ability, ...(engine ? { engine } : {}), camera: request! }),
    enabled: open && !!request,
    retry: false,
  });
  const set = request ? request.set.length : 0;
  return (
    <div className="space-y-3" data-slot="make-camera">
      <div className="flex items-center gap-2">
        <Button ref={coToggle} variant="outline" size="sm" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
          Camera{set ? ` (${set} set)` : ""}
        </Button>
        <span className="text-xs text-fg-subtle">
          {medium === "image" ? "Where the camera stands. Anything on Auto is left to the writer." : "How the camera moves in the clip."}
        </span>
      </div>
      {open && vocab.data && (medium === "image"
        ? <CameraControl vocab={vocab.data} draft={value.draft} aspect={aspectOf(shape)}
            readback={request ? read.data : null} onChange={(draft) => onChange({ ...value, draft })} />
        : <ShotLibrary vocab={vocab.data} value={value.move} readback={request ? read.data : null}
            onChange={(move) => onChange({ ...value, move })} />)}
      {open && read.error ? <p className="text-xs text-warning">{String((read.error as Error).message)}</p> : null}
    </div>
  );
}
