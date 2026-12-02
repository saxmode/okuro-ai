/**
 * NEW PEOPLE OKURO SAW — the dialog behind the weekly todo "N new people
 * okuro saw — add any?" (`/deliver/people?capture=new-names`; plan 42004a51
 * §9, owner decisions 87d531b2 / 5064ac04).
 *
 * TWO STEPS, ONE DIALOG.
 *   1. Once: the project list. okuro reads a memory for names only in a
 *      project the owner TICKED (default deny — a new project is never read
 *      until he ticks it). "personal" and the people projects come pre-ticked;
 *      nothing is read before he saves. "Change" reopens it later.
 *   2. The names. One card per name (owner UX rule 9443a492): STATUS first —
 *      the name and "seen in 4 memories, 3 sessions"; then the OPTIONS as
 *      cards, one tap each — Add to People · Not a person · Never ask; the
 *      rest is small description (first / last seen, the forget day, "Could
 *      be …", the memories by project and date).
 *      Add asks one more thing on the same card: Work · Friend · Family (a
 *      family name must not become a work contact with a survey todo).
 *
 * ONE TAP, NEVER TWO (memory 41f55f09): a tap holds every option of the
 * dialog while its write runs, and for SAVED_MS after anything new appears
 * under the finger — the Work · Friend · Family swap, the next card moving
 * up, the list after Save, and the dialog itself when a tap opened it (the
 * inbox's Open on the digest todo, todo 07f2ca0a: `armOnOpen`, from its
 * first frame). The ref guard stops a second tap in the same frame.
 *
 * NOTHING LEAVES FOR THE CHAT: the dialog publishes no view context, and its
 * controls register with FIXED labels only (`ui:people.new-names-*`, so okuro
 * can point at them) — the chat panel's packet carries the route and those
 * labels, never a name (critique m6). A card's Back is a member of ONE group
 * the list registers, with no `data-okuro-value`: the value would be a name.
 * Writes go through useCaptureMutation, reads spread OWNER_READ, all under
 * OwnerGate: a lock unmounts the names with the cards.
 */

import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import {
  NAME_ADD_RELATIONS,
  captureApi,
  type NameAddRelation,
  type NameCandidate,
  type NameCandidates,
  type NameDismissReason,
  type NameProjects,
} from "@/lib/people-ng-capture-api";
import { errorDetail } from "@/lib/people-ng-owner-api";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { OwnerGate } from "../owner/OwnerLock";
import { ArmButton, ErrorBox, Loading, errorText } from "../parts";
import { sentenceDate } from "../person/dates";
import { personPath } from "../person/model";
import { captureKeys, useCaptureMutation, useNameCandidates, useNameProjects } from "./queries";
import { SAVED_MS } from "./SurveyDialog";
import { ChoiceCard } from "./SurveyItem";
import {
  NAMES_WORDS as W,
  candidateDetail,
  noProjectText,
  pickedText,
  projectMemories,
  scanLine,
  nameSeenText,
} from "./words";

/** The `?capture=` value of the deep link (people_triggers.name_digest / name_candidates.DIALOG_PATH). */
export const NEW_NAMES_CAPTURE = "new-names";
/** The project list shows this many first; the rest behind "Show all". */
export const PROJECTS_FIRST = 8;

/**
 * THE HOLD — one per dialog: `hold()` in the tap itself, `arm()` when something
 * new appears. `armedFromStart`: held from the first frame, released SAVED_MS
 * after the mount.
 */
function useHold(armedFromStart = false) {
  const [held, setHeld] = useState(armedFromStart);
  const busy = useRef(armedFromStart);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  const hold = () => {
    busy.current = true;
    clearTimeout(timer.current);
    setHeld(true);
  };
  const arm = () => {
    busy.current = true;
    setHeld(true);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      busy.current = false;
      setHeld(false);
    }, SAVED_MS);
  };
  /** True when a tap must be ignored (in flight, or new under the finger). */
  const blocked = () => busy.current;
  useEffect(() => {
    if (armedFromStart) arm();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  return { held, hold, arm, blocked };
}
type Hold = ReturnType<typeof useHold>;

export function NewNamesDialog({
  open,
  onOpenChange,
  armOnOpen = false,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** A tap opened it (its deep link): every option is held SAVED_MS from the first frame. */
  armOnOpen?: boolean;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="sm:max-w-2xl"
        data-testid="new-names-dialog"
        // Focus the dialog, not the first card: a ring on a card reads as "chosen".
        onOpenAutoFocus={(e) => {
          e.preventDefault();
          (e.target as HTMLElement | null)?.focus?.();
        }}
      >
        <DialogHeader>
          <DialogTitle>{W.title}</DialogTitle>
          <DialogDescription>{W.intro}</DialogDescription>
        </DialogHeader>
        <OwnerGate what="the new names okuro saw">
          {open && <NewNames armOnOpen={armOnOpen} onClose={() => onOpenChange(false)} />}
        </OwnerGate>
      </DialogContent>
    </Dialog>
  );
}

function NewNames({ armOnOpen, onClose }: { armOnOpen: boolean; onClose: () => void }) {
  const projectsQ = useNameProjects();
  const namesQ = useNameCandidates();
  const [picking, setPicking] = useState(false);
  const hold = useHold(armOnOpen);
  if (projectsQ.isLoading || namesQ.isLoading) return <Loading label="Loading…" />;
  if (projectsQ.isError || !projectsQ.data) {
    return <ErrorBox what="the project list" error={projectsQ.error} onRetry={() => projectsQ.refetch()} />;
  }
  if (namesQ.isError || !namesQ.data) {
    return <ErrorBox what="the new names" error={namesQ.error} onRetry={() => namesQ.refetch()} />;
  }
  const first = !projectsQ.data.confirmed_at;
  if (first || picking) {
    return (
      <ProjectPicker
        data={projectsQ.data}
        first={first}
        hold={hold}
        onSaved={() => {
          setPicking(false);
          hold.arm(); // the names appear where the Save button was
        }}
        onCancel={first ? undefined : () => setPicking(false)}
      />
    );
  }
  return (
    <NameList
      data={namesQ.data}
      projects={projectsQ.data}
      hold={hold}
      onChangeProjects={() => {
        setPicking(true);
        hold.arm();
      }}
      onClose={onClose}
    />
  );
}

// ── step 1: the project list ───────────────────────────────────────────────

function ProjectPicker({
  data,
  first,
  hold,
  onSaved,
  onCancel,
}: {
  data: NameProjects;
  first: boolean;
  hold: Hold;
  onSaved: () => void;
  onCancel?: () => void;
}) {
  const qc = useQueryClient();
  const [ticked, setTicked] = useState<Set<string>>(
    () => new Set(data.projects.filter((p) => (first ? p.suggested : p.read)).map((p) => p.slug)),
  );
  const [all, setAll] = useState(false);
  const save = useCaptureMutation("name-projects", {
    mutationFn: (read: string[]) => captureApi.nameProjectsPut(read),
    onSuccess: async (out) => {
      qc.setQueryData(captureKeys.nameProjects, out);
      await qc.invalidateQueries({ queryKey: captureKeys.names });
      onSaved();
    },
    onError: () => hold.arm(),
  });
  const { ref: coShowAllRef } = useCopresenceTarget("ui:people.new-names-show-all", "Show all projects");
  const { ref: coSaveRef } = useCopresenceTarget("ui:people.new-names-save", "Save");
  const { ref: coBackRef } = useCopresenceTarget("ui:people.new-names-back", "Back");
  const shown = all ? data.projects : data.projects.slice(0, PROJECTS_FIRST);
  const toggle = (slug: string) =>
    setTicked((t) => {
      const next = new Set(t);
      if (next.has(slug)) next.delete(slug);
      else next.add(slug);
      return next;
    });
  const disabled = save.isPending || hold.held;
  return (
    <div className="flex flex-col gap-4" data-testid="name-projects">
      <div className="flex flex-col gap-1">
        <p className="type-lead text-fg" role="status">
          {pickedText(ticked.size)}
        </p>
        <p className="type-small text-fg-muted">{W.pickTitle}</p>
      </div>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        {shown.map((p) => (
          <ChoiceCard
            key={p.slug}
            title={p.name}
            description={projectMemories(p.memories) + (p.suggested ? ` · ${W.suggested}` : "")}
            pressed={ticked.has(p.slug)}
            disabled={disabled}
            onClick={() => toggle(p.slug)}
          />
        ))}
      </div>
      {!all && data.projects.length > PROJECTS_FIRST && (
        <Button ref={coShowAllRef} type="button" size="xs" variant="ghost" className="self-start" onClick={() => setAll(true)}>
          Show all {data.projects.length} projects
        </Button>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Button
          ref={coSaveRef}
          type="button"
          size="sm"
          disabled={disabled}
          onClick={() => {
            if (hold.blocked()) return;
            hold.hold();
            save.mutate([...ticked].sort());
          }}
        >
          {first ? W.save : W.saveChange}
        </Button>
        {onCancel && (
          <Button ref={coBackRef} type="button" size="sm" variant="ghost" disabled={disabled} onClick={onCancel}>
            {W.back}
          </Button>
        )}
      </div>
      {save.isError && <p className="type-small text-error">{errorText(save.error)}</p>}
      <div className="flex flex-col gap-1 type-small text-fg-muted">
        <p>{W.pickHint}</p>
        {data.no_project_memories > 0 && <p>{noProjectText(data.no_project_memories)}</p>}
      </div>
    </div>
  );
}

// ── step 2: the names ──────────────────────────────────────────────────────

type Done = { id: string; name: string; what: "added" | NameDismissReason; personId?: string };

function NameList({
  data,
  projects,
  hold,
  onChangeProjects,
  onClose,
}: {
  data: NameCandidates;
  projects: NameProjects;
  hold: Hold;
  onChangeProjects: () => void;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const [done, setDone] = useState<Done[]>([]);
  const gone = new Set(done.map((d) => d.id));
  const open = data.candidates.filter((c) => !gone.has(c.id));
  const refresh = () => qc.invalidateQueries({ queryKey: captureKeys.names });
  const settled = (d: Done) => {
    setDone((x) => [...x, d]);
    hold.arm(); // the next card moves up under the finger
    void refresh();
  };
  const forget = useCaptureMutation("names-forget", {
    mutationFn: () => captureApi.namesForgetAll(),
    onSuccess: () => {
      hold.arm();
      void refresh();
    },
    onError: () => hold.arm(),
  });
  const read = projects.projects.filter((p) => p.read).length;
  const { ref: coChangeRef } = useCopresenceTarget("ui:people.new-names-change", "Change");
  // Every card's Back (Work · Friend · Family open) is a member of this one group: cards never fight over one id.
  const { ref: coAddBackRef } = useCopresenceTarget("ui:people.new-names-add-back", "Back");
  return (
    <div className="flex flex-col gap-4" data-testid="name-list">
      <p className="type-lead text-fg" role="status">
        {open.length === 0 ? W.empty : `${open.length} ${open.length === 1 ? "name" : "names"} to decide`}
      </p>
      {done.length > 0 && (
        <ul className="flex flex-col gap-1 type-small text-fg-muted" aria-label="Decided">
          {done.map((d) => (
            <li key={d.id}>
              {d.name} —{" "}
              {d.what === "added" ? (
                <>
                  {W.added} ·{" "}
                  <Link className="underline" to={personPath(d.personId ?? "")} onClick={onClose}>
                    {W.openPerson}
                  </Link>
                </>
              ) : d.what === "not_person" ? (
                W.notPerson
              ) : (
                W.neverAsk
              )}
            </li>
          ))}
        </ul>
      )}
      {open.length > 0 && (
        <div ref={coAddBackRef} className="flex flex-col gap-4">
          {open.map((c) => (
            <NameCard key={c.id} candidate={c} hold={hold} onSettled={settled} />
          ))}
        </div>
      )}
      {open.length === 0 && <p className="type-small text-fg-muted">{W.emptyHint}</p>}
      <div className="flex flex-col gap-1 border-t border-border pt-3 type-small text-fg-muted">
        <p>{scanLine(data.scan)}</p>
        <p>
          {W.projects}: {read}{" "}
          <Button ref={coChangeRef} type="button" size="xs" variant="ghost" disabled={hold.held} onClick={onChangeProjects}>
            {W.change}
          </Button>
        </p>
        <p>{W.fingerprint}</p>
        {open.length > 0 && (
          <div>
            <ArmButton
              label={W.forgetAll}
              armedLabel={`${W.forgetAll}? ${W.forgetAllHint}`}
              pending={forget.isPending}
              onConfirm={() => {
                if (hold.blocked()) return;
                hold.hold();
                forget.mutate();
              }}
            />
          </div>
        )}
      </div>
    </div>
  );
}

function NameCard({
  candidate: c,
  hold,
  onSettled,
}: {
  candidate: NameCandidate;
  hold: Hold;
  onSettled: (d: Done) => void;
}) {
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const fail = (e: unknown) => {
    const d = errorDetail(e);
    setError(typeof d.message === "string" ? d.message : errorText(e));
    hold.arm();
  };
  const add = useCaptureMutation("name-add", {
    mutationFn: (relation: NameAddRelation) => captureApi.nameAdd(c.id, relation),
    onSuccess: (out) => onSettled({ id: c.id, name: c.name, what: "added", personId: out.person_id }),
    onError: fail,
  });
  const dismiss = useCaptureMutation("name-dismiss", {
    mutationFn: (reason: NameDismissReason) => captureApi.nameDismiss(c.id, reason),
    onSuccess: (out) => onSettled({ id: c.id, name: c.name, what: out.reason }),
    onError: fail,
  });
  const pending = add.isPending || dismiss.isPending;
  const disabled = pending || hold.held;
  const tap = (fn: () => void) => () => {
    if (hold.blocked()) return;
    setError(null);
    fn();
  };
  return (
    <section
      className="flex flex-col gap-3 rounded-md border border-border p-3"
      aria-label={c.name}
      data-testid="name-card"
    >
      <div className="flex flex-col gap-0.5">
        <h3 className="type-lead text-fg">{asking ? W.addAs(c.name) : c.name}</h3>
        <p className="type-body text-fg-muted">{nameSeenText(c.memories, c.sessions)}</p>
      </div>
      {asking ? (
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-3" role="group" aria-label={W.addAs(c.name)}>
          {NAME_ADD_RELATIONS.map((r) => (
            <ChoiceCard
              key={r}
              title={W.relation[r]}
              description={W.relationHint[r]}
              disabled={disabled}
              onClick={tap(() => {
                hold.hold();
                add.mutate(r);
              })}
            />
          ))}
          <Button
            data-okuro-member="ui:people.new-names-add-back"
            type="button"
            size="xs"
            variant="ghost"
            className="self-start"
            disabled={disabled}
            onClick={tap(() => {
              setAsking(false);
              hold.arm();
            })}
          >
            {W.back}
          </Button>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-3" role="group" aria-label={c.name}>
          <ChoiceCard
            title={W.add}
            description={W.addHint}
            disabled={disabled}
            onClick={tap(() => {
              setAsking(true);
              hold.arm(); // Work · Friend · Family appear under the finger
            })}
          />
          <ChoiceCard
            title={W.notPerson}
            description={W.notPersonHint}
            disabled={disabled}
            onClick={tap(() => {
              hold.hold();
              dismiss.mutate("not_person");
            })}
          />
          <ChoiceCard
            title={W.neverAsk}
            description={W.neverAskHint}
            disabled={disabled}
            onClick={tap(() => {
              hold.hold();
              dismiss.mutate("never_ask");
            })}
          />
        </div>
      )}
      {error && <p className="type-small text-error">{error}</p>}
      <div className="flex flex-col gap-0.5 type-small text-fg-muted">
        {candidateDetail(c).map((line) => (
          <p key={line}>{line}</p>
        ))}
        {c.evidence.length > 0 && (
          <p>
            {c.evidence.map((e, i) => (
              <span key={e.ref}>
                {i > 0 && " · "}
                {e.project} {sentenceDate(e.date)}
              </span>
            ))}
          </p>
        )}
      </div>
    </section>
  );
}
