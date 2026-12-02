/**
 * MAP › People — the pieces the People view draws INSIDE the one MAP canvas
 * (PEOPLE-PORT W4). No canvas of its own: RoleMapView mounts the only
 * ReactFlow (graph-module-boundary.test pins 7 mounts), and renders these as
 * a node type and as panels.
 *
 *   MapViewSwitch   Roles · People, in the top-left panel (Roles stays the default)
 *   CircleNode      a circle: its dashed outline (click-through) and its name
 *                   chip, which is the drag handle and the click target
 *   PeoplePanel     the owner's circle tools, or the locked view's "Unlock to
 *                   see your circles"; the save state ("Not saved", L4)
 *
 * "Make a circle" (2+ persons picked) is no bar of its own any more: it is the
 * map's Dock at the picked persons (RoleMapView, component.dock).
 *
 * Every control is a co-presence point (ui_manual.json, deliver.people.map).
 */

import { useEffect, useRef, useState } from "react";
import type { Node, NodeProps } from "@xyflow/react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Segmented } from "@/components/ui/segmented";
import { StatusBadge } from "@/components/ui/status-badge";
import { targetGroupsApi } from "@/lib/handover-api";
import { cn } from "@/lib/utils";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import type { SaveState } from "./arrangement-save";
import { requestUnlock } from "./owner/session";
import { Choice } from "./parts";
import type { Circle, CircleNodeData } from "./people-map";
import { MAP_WORDS, type MapView } from "./words";

/** The chip's class: a circle node is dragged by its chip only (xyflow `dragHandle`). */
export const CHIP_CLASS = "people-map-chip";

export function MapViewSwitch({ value, onChange }: { value: MapView; onChange: (v: MapView) => void }) {
  const { ref } = useCopresenceTarget("ui:people.map-view", "Roles or People");
  return (
    <div data-testid="people-ng-map-view">
      <Segmented<MapView>
        rootRef={ref}
        ariaLabel={MAP_WORDS.viewSwitch}
        value={value}
        onChange={onChange}
        options={[
          { value: "roles", label: MAP_WORDS.view.roles },
          { value: "people", label: MAP_WORDS.view.people },
        ]}
      />
    </div>
  );
}

export function CircleNode({ data }: NodeProps<Node<CircleNodeData>>) {
  const d = data.radius * 2;
  return (
    // The outline is click-through: persons inside it stay clickable and draggable.
    <div className="relative" style={{ width: d, height: d, pointerEvents: "none" }}>
      <div
        className={cn(
          "absolute inset-0 rounded-full border-2 border-dashed transition-colors",
          data.lit ? "border-accent" : "border-border",
        )}
      />
      <div
        className={cn(
          CHIP_CLASS,
          "absolute top-1/2 left-1/2 flex -translate-x-1/2 -translate-y-1/2 cursor-grab items-center gap-1 rounded-full border px-2.5 py-1 text-2xs font-semibold whitespace-nowrap active:cursor-grabbing",
          data.lit ? "border-accent bg-accent-subtle text-fg" : "border-border bg-surface text-fg",
        )}
        style={{ pointerEvents: "auto" }}
        data-testid="people-ng-circle"
        title={data.derived ? `${MAP_WORDS.circleTitle(data.name)}. ${MAP_WORDS.derivedWhy}` : MAP_WORDS.circleTitle(data.name)}
      >
        <span className="max-w-40 truncate">{data.name}</span>
        <span className="text-fg-subtle">· {data.count}</span>
        {data.derived && <span className="text-fg-subtle">· {MAP_WORDS.derived}</span>}
      </div>
    </div>
  );
}

function SaveLine({ state }: { state: SaveState }) {
  if (state === "not-saved") {
    return (
      <span title={MAP_WORDS.notSavedWhy} role="status">
        <StatusBadge tone="warning" label={MAP_WORDS.notSaved} showDot />
      </span>
    );
  }
  if (state === "reloaded") {
    return (
      <span title={MAP_WORDS.reloadedWhy} role="status">
        <StatusBadge tone="info" label={MAP_WORDS.reloaded} showDot />
      </span>
    );
  }
  if (state === "saving" || state === "pending") {
    return (
      <span className="text-3xs text-fg-subtle" role="status">
        {MAP_WORDS.saving}
      </span>
    );
  }
  return null;
}

/** The picked circle: its name, renamed in place (Enter or leaving the field keeps it, Esc undoes), and its removal. */
function CircleTools({
  circle,
  focusName,
  onRename,
  onRemove,
}: {
  circle: Circle;
  focusName: boolean;
  onRename: (name: string) => void;
  onRemove: () => void;
}) {
  const { ref: coNameRef } = useCopresenceTarget("ui:people.circle-name", "Circle name");
  const { ref: coRemoveRef } = useCopresenceTarget("ui:people.circle-remove", "Remove from the map");
  const [draft, setDraft] = useState(circle.name);
  const input = useRef<HTMLInputElement | null>(null);
  useEffect(() => setDraft(circle.name), [circle.id, circle.name]);
  useEffect(() => {
    if (focusName) input.current?.select();
  }, [focusName, circle.id]);

  const commit = () => {
    const clean = draft.trim();
    if (clean && clean !== circle.name) onRename(clean);
    else setDraft(circle.name);
  };

  return (
    <div className="flex flex-col gap-1">
      <span className="text-2xs font-medium text-fg-muted">{MAP_WORDS.circle}</span>
      <Input
        ref={(el) => {
          input.current = el;
          return coNameRef(el);
        }}
        value={draft}
        aria-label={MAP_WORDS.circleName}
        className="h-7 text-xs"
        maxLength={200}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            commit();
          } else if (e.key === "Escape") {
            setDraft(circle.name);
          }
        }}
      />
      <span className="text-3xs text-fg-subtle" title={circle.membersDerived ? MAP_WORDS.derivedWhy : undefined}>
        {MAP_WORDS.people(circle.memberIds.length)}
        {circle.membersDerived && ` · ${MAP_WORDS.derived}`}
      </span>
      <Button ref={coRemoveRef} size="xs" variant="ghost" title={MAP_WORDS.removeCircleWhy} onClick={onRemove}>
        {MAP_WORDS.removeCircle}
      </Button>
    </div>
  );
}

function PlaceAudience({
  onCanvas,
  onPlace,
}: {
  onCanvas: ReadonlySet<string>;
  onPlace: (a: { id: string; name: string; member_ids: string[] }) => void;
}) {
  const { ref } = useCopresenceTarget("ui:people.place-audience", "Place an existing audience");
  const q = useQuery({ queryKey: ["target-groups", "placeable"], queryFn: () => targetGroupsApi.list(), staleTime: 30_000 });
  const placeable = (q.data?.groups ?? []).filter((g) => !onCanvas.has(g.id));
  return (
    <div ref={ref} className="flex flex-col gap-1">
      <Choice
        value=""
        onChange={(id) => {
          const g = placeable.find((x) => x.id === id);
          if (g) onPlace({ id: g.id, name: g.name, member_ids: g.member_ids ?? [] });
        }}
        options={placeable.map((g) => ({ value: g.id, label: `${g.name} (${g.member_count})` }))}
        placeholder={placeable.length ? MAP_WORDS.placeAudience : MAP_WORDS.placeAudienceNone}
        ariaLabel={MAP_WORDS.placeAudience}
        disabled={!placeable.length}
      />
    </div>
  );
}

/** The owner's People view tools; the locked view's unlock. */
export function PeoplePanel({
  owner,
  circles,
  picked,
  focusName,
  saveState,
  onRename,
  onRemove,
  onPlace,
}: {
  owner: boolean;
  circles: readonly Circle[];
  picked: Circle | null;
  focusName: boolean;
  saveState: SaveState;
  onRename: (id: string, name: string) => void;
  onRemove: (id: string) => void;
  onPlace: (a: { id: string; name: string; member_ids: string[] }) => void;
}) {
  if (!owner) return <LockedCircles saveState={saveState} />;
  return (
    <>
      <span className="text-3xs text-fg-subtle">{MAP_WORDS.peopleLegend}</span>
      {picked ? (
        <CircleTools
          circle={picked}
          focusName={focusName}
          onRename={(name) => onRename(picked.id, name)}
          onRemove={() => onRemove(picked.id)}
        />
      ) : (
        <span className="text-3xs text-fg-subtle">{MAP_WORDS.circlesHint}</span>
      )}
      <PlaceAudience onCanvas={new Set(circles.map((c) => c.id))} onPlace={onPlace} />
      <SaveLine state={saveState} />
    </>
  );
}

function LockedCircles({ saveState }: { saveState: SaveState }) {
  const { ref } = useCopresenceTarget("ui:people.map-unlock", "Unlock to see your circles");
  return (
    <div className="flex flex-col gap-1.5">
      <span className="text-3xs text-fg-subtle">{MAP_WORDS.peopleLegend}</span>
      <span className="text-2xs text-fg-muted" title={MAP_WORDS.unlockForCirclesWhy}>
        {MAP_WORDS.unlockForCircles}
      </span>
      <Button ref={ref} size="xs" variant="outline" onClick={requestUnlock}>
        {MAP_WORDS.unlock}
      </Button>
      {saveState === "not-saved" && <SaveLine state={saveState} />}
    </div>
  );
}
