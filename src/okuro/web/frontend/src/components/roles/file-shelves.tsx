import { useState } from "react";
import { Link } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2, Plus, X } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { toast } from "@/components/ui/toast";
import { roleApi } from "@/lib/api";
import { shelfApi } from "@/lib/shelf-api";

const roleHref = (id: string) => `/work/agents/${encodeURIComponent(id)}`;

/**
 * "On shelves: <role chips>" on a file's detail, plus "Add to shelf".
 * A shelf is the set of documents a role reads from (okuro.roles.shelf);
 * removing a chip takes the file off that shelf and keeps the file.
 */
export function FileShelves({ fileId, fileTitle }: { fileId: string; fileTitle: string }) {
  const qc = useQueryClient();
  const [picking, setPicking] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);

  const { data } = useQuery({
    queryKey: ["file-shelves", fileId],
    queryFn: () => shelfApi.forFile(fileId),
    staleTime: 10_000,
  });
  const held = data?.roles ?? [];

  const { data: roles } = useQuery({
    queryKey: ["roles"],
    queryFn: () => roleApi.list(),
    staleTime: 30_000,
    enabled: picking,
  });
  const heldIds = new Set(held.map((r) => r.role_id));
  const options = (roles?.roles ?? []).filter((r) => !heldIds.has(r.id));

  const refresh = (roleId: string) => {
    qc.invalidateQueries({ queryKey: ["file-shelves", fileId] });
    qc.invalidateQueries({ queryKey: ["role-shelf", roleId] });
  };

  const add = async (roleId: string) => {
    setBusy(roleId);
    try {
      await shelfApi.add(roleId, fileId);
      toast.success(`${fileTitle} is on the shelf of ${roleId}`);
      refresh(roleId);
      setPicking(false);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "could not add to the shelf");
    } finally {
      setBusy(null);
    }
  };

  const remove = async (roleId: string) => {
    setBusy(roleId);
    try {
      await shelfApi.remove(roleId, fileId);
      refresh(roleId);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "could not remove from the shelf");
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="flex flex-wrap items-center gap-2 text-sm" data-testid="file-shelves">
      <span className="w-24 shrink-0 text-fg-muted">On shelves</span>
      {held.length === 0 && !picking && <span className="text-fg-muted">none</span>}
      {held.map((r) => (
        <span
          key={r.role_id}
          className="inline-flex h-6 items-center gap-1 rounded-full bg-surface-elevated px-2.5 text-xs text-fg"
        >
          <Link to={roleHref(r.role_id)} className="hover:text-accent hover:underline">
            {r.role_id}
          </Link>
          <button
            type="button"
            onClick={() => void remove(r.role_id)}
            disabled={busy !== null}
            aria-label={`Remove from the shelf of ${r.role_id}`}
            title="Take off this shelf — the file is kept"
            className="text-tertiary hover:text-fg"
          >
            {busy === r.role_id ? <Loader2 className="size-3 animate-spin" /> : <X className="size-3" />}
          </button>
        </span>
      ))}
      {picking ? (
        <>
          <Select onValueChange={(v) => void add(v)} disabled={busy !== null}>
            <SelectTrigger className="h-7 w-56 text-xs" aria-label="Role">
              <SelectValue placeholder={roles ? "Pick a role" : "Loading roles…"} />
            </SelectTrigger>
            <SelectContent>
              {options.map((r) => (
                <SelectItem key={r.id} value={r.id} className="text-xs">
                  {r.id} · {r.domain}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button size="xs" variant="ghost" onClick={() => setPicking(false)}>
            Cancel
          </Button>
        </>
      ) : (
        <Button size="xs" variant="outline" onClick={() => setPicking(true)}>
          <Plus /> Add to shelf
        </Button>
      )}
    </div>
  );
}
