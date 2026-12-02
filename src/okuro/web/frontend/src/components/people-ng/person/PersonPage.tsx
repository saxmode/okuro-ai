/**
 * THE PERSON PAGE — `/deliver/people/{id}` (owner decision R1-D1 = C:
 * the side panel is a peek, this page is where a person is read).
 *
 *   header    who · how you know them · how to reach · last touch · actions
 *   Read      the read projection (ReadTab)
 *   Activity  B4's composer + log, then the folded timeline (ActivityTab)
 *   Edit      every editor, owner session only (EditTab)
 *
 * Two reads, one per level: the agent 360 always (it is what a locked page
 * may show), the owner 360 only while unlocked. Nothing is merged across
 * them on the client beyond "owner wins where it has the field".
 *
 * `?capture=note|survey|interview` (B4's follow-up todo deep link, frozen
 * shapes §6; interview: plan c5cd5218 U2) opens the composer, the survey or the
 * interview once the page is unlocked, then leaves the
 * address. `?edit=profile` (To confirm's "Edit it in Profile", W2b review m2)
 * opens Edit › Profile the same way. The tab itself is never put in the URL: the shell reads `?tab=` as
 * a section (`routes.ts` view resolution).
 *
 * ELEMENT MODE (owner 2026-11-27): the page hosts ONE Dock. A relation, a channel, a memory
 * mention, a logged entry, an older source or import, a working-style guess and a proposal carry
 * no buttons of their own here — a click picks the row and the Dock comes to it with its
 * functions (each component answers for its own rows: useDockFunctions). The Edit tab's form
 * rows keep their own controls (Q2). The peek (PersonPeek) hosts no Dock: there the rows keep
 * theirs.
 */

import { useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { ArrowLeft, Maximize2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { OwnerGate } from "../owner/OwnerLock";
import { useOwnerSession } from "../owner/session";
import { ErrorBox, Loading } from "../parts";
import { useAgent360, useOwner360 } from "../queries";
import { ActivityTab } from "./ActivityTab";
import { CAPTURE_SLOTS, type CaptureSlots } from "./capture-slots";
import { EditTab, type EditSubTab } from "./EditTab";
import { peopleSectionPath, personPath } from "./model";
import { PersonHeader } from "./PersonHeader";
import { ReadTab } from "./ReadTab";
import { Dock } from "@/components/ui/dock";
import { DockFunctionsProvider, useElementDock } from "@/hooks/use-element-dock";
import { useCopresenceTarget } from "@/shell/chat/copresence";

type Tab = "read" | "activity" | "edit";

function usePersonReads(personId: string) {
  const agentQ = useAgent360(personId);
  const ownerQ = useOwner360(personId);
  const ownerState = { isLoading: ownerQ.isLoading, error: ownerQ.error, refetch: () => void ownerQ.refetch() };
  return { agentQ, owner: ownerQ.data, ownerState };
}

export function PersonPage({
  personId,
  slots = CAPTURE_SLOTS,
  onOpenChannel,
}: {
  personId: string;
  slots?: CaptureSlots;
  onOpenChannel?: (channelId: string) => void;
}) {
  const { agentQ, owner, ownerState } = usePersonReads(personId);
  const { unlocked, requestUnlock, statusLoading } = useOwnerSession();
  const [params, setParams] = useSearchParams();
  const [tab, setTab] = useState<Tab>("read");
  const [focusKey, setFocusKey] = useState(0);
  const [surveyOpen, setSurveyOpen] = useState(false);
  const [surveyMode, setSurveyMode] = useState<"survey" | "interview">("survey");
  /** The Edit sub-tab a deep link asked for; dropped when the owner picks a tab himself. */
  const [editSub, setEditSub] = useState<EditSubTab | undefined>(undefined);
  // the page's one Dock: every row kind answers for itself under the provider
  const rows = useElementDock(() => null);
  const { ref: coRowActions } = useCopresenceTarget("ui:people.row-actions", "Row functions");

  const addNote = () => {
    setTab("activity");
    setFocusKey((k) => k + 1);
  };
  const survey = () => {
    setSurveyMode("survey");
    setSurveyOpen(true);
  };
  const interview = () => {
    setSurveyMode("interview");
    setSurveyOpen(true);
  };

  // The deep link: act on it once unlocked, then drop it from the address.
  // Not before the status has answered: on a fresh load `unlocked` is false
  // until it does, and a valid session must not see the unlock dialog (B4).
  const capture = params.get("capture");
  useEffect(() => {
    if (capture !== "note" && capture !== "survey" && capture !== "interview") return;
    if (statusLoading) return;
    if (!unlocked) {
      requestUnlock();
      return;
    }
    if (capture === "note") addNote();
    else if (capture === "interview") interview();
    else survey();
    const next = new URLSearchParams(params);
    next.delete("capture");
    setParams(next, { replace: true });
  }, [capture, unlocked, statusLoading]); // eslint-disable-line react-hooks/exhaustive-deps

  // "Edit it in Profile": the Edit tab on its Profile sub-tab, then the address drops it.
  // The Edit tab is owner-gated itself, so a locked page shows its unlock block there.
  const edit = params.get("edit");
  useEffect(() => {
    if (edit !== "profile") return;
    setEditSub("profile");
    setTab("edit");
    const next = new URLSearchParams(params);
    next.delete("edit");
    setParams(next, { replace: true });
  }, [edit]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <DockFunctionsProvider value={rows.host}>
    <div ref={rows.surface} className="@container sh-bounded relative flex min-h-0 flex-col overflow-hidden" data-testid="person-page">
      <div className="border-b border-border px-4 py-2">
        <Button asChild size="xs" variant="ghost">
          <Link to={peopleSectionPath("directory")}>
            <ArrowLeft />
            Directory
          </Link>
        </Button>
      </div>
      <div ref={rows.scroller} className="sh-bounded-scroll min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto flex max-w-3xl flex-col">
          {agentQ.isLoading ? (
            <Loading label="Loading person…" />
          ) : agentQ.isError || !agentQ.data ? (
            <div className="p-4">
              <ErrorBox what="this person" error={agentQ.error} onRetry={() => agentQ.refetch()} />
            </div>
          ) : (
            <>
              <PersonHeader
                person={agentQ.data.person}
                channels={agentQ.data.channels}
                owner={owner}
                actions={{ onAddNote: addNote, onSurvey: survey, onInterview: interview, onEdit: () => setTab("edit") }}
              />
              <Tabs
                value={tab}
                onValueChange={(v) => {
                  setEditSub(undefined);
                  setTab(v as Tab);
                }}
                className="flex flex-col"
              >
                <TabsList className="px-2" aria-label="Person">
                  <TabsTrigger value="read">Read</TabsTrigger>
                  <TabsTrigger value="activity">Activity</TabsTrigger>
                  <TabsTrigger value="edit">Edit</TabsTrigger>
                </TabsList>
                <div className="p-4">
                  <TabsContent value="read">
                    <ReadTab agent={agentQ.data} owner={owner} ownerState={ownerState} slots={slots} />
                  </TabsContent>
                  <TabsContent value="activity">
                    <ActivityTab
                      personId={personId}
                      personName={agentQ.data.person.display_name}
                      owner={owner}
                      ownerState={ownerState}
                      slots={slots}
                      focusKey={focusKey}
                    />
                  </TabsContent>
                  <TabsContent value="edit">
                    <OwnerGate what="the editors for this person">
                      {owner ? (
                        <EditTab owner={owner} onOpenChannel={onOpenChannel} initialSub={editSub} />
                      ) : ownerState.isLoading ? (
                        <Loading />
                      ) : (
                        <ErrorBox what="this person" error={ownerState.error} onRetry={ownerState.refetch} />
                      )}
                    </OwnerGate>
                  </TabsContent>
                </div>
              </Tabs>
              {unlocked &&
                slots.survey?.({
                  personId,
                  personName: agentQ.data.person.display_name,
                  open: surveyOpen,
                  onOpenChange: setSurveyOpen,
                  mode: surveyMode,
                })}
            </>
          )}
        </div>
      </div>
      <Dock id="person" label="Row functions" containerRef={rows.containerRef} groups={[]} selection={rows.selection}
        rootRef={rows.key ? coRowActions : undefined} />
    </div>
    </DockFunctionsProvider>
  );
}

/**
 * THE PEEK — the side panel on MAP and DIRECTORY: the header, In short and
 * How to reach, and the way to the full page.
 */
export function PersonPeek({ personId, onClose }: { personId: string; onClose?: () => void }) {
  const { agentQ, owner, ownerState } = usePersonReads(personId);
  const navigate = useNavigate();
  const page = personPath(personId);
  // The peek has no composer or editors: its actions open the page (B4's deep link).
  const actions = {
    onAddNote: () => navigate(personPath(personId, { capture: "note" })),
    onSurvey: () => navigate(personPath(personId, { capture: "survey" })),
    onInterview: () => navigate(personPath(personId, { capture: "interview" })),
    onEdit: () => navigate(page),
  };
  return (
    <div className="@container flex h-full min-h-0 flex-col overflow-hidden" data-testid="person-peek">
      <div className="flex items-center gap-2 border-b border-border px-3 py-2">
        <Button asChild size="xs" variant="outline">
          <Link to={page}>
            <Maximize2 />
            Open page
          </Link>
        </Button>
        <span className="flex-1" />
        {onClose && (
          <Button size="xs" variant="ghost" onClick={onClose}>
            Close
          </Button>
        )}
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        {agentQ.isLoading ? (
          <Loading label="Loading person…" />
        ) : agentQ.isError || !agentQ.data ? (
          <div className="p-4">
            <ErrorBox what="this person" error={agentQ.error} onRetry={() => agentQ.refetch()} />
          </div>
        ) : (
          <>
            <PersonHeader
              person={agentQ.data.person}
              channels={agentQ.data.channels}
              owner={owner}
              actions={actions}
            />
            <div className="p-4">
              <ReadTab agent={agentQ.data} owner={owner} ownerState={ownerState} slots={{}} only={["in_short", "reach"]} />
            </div>
          </>
        )}
      </div>
    </div>
  );
}
