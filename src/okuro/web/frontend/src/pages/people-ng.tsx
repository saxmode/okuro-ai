/**
 * DELIVER › PEOPLE — owner hats, relations and channels (okuro-people-ng
 * PLAN v2 §5; the leaf was PEOPLE-NG until W5, and this file keeps that
 * name). Five sections, one leaf:
 *
 *   /deliver/people                     MAP        the ecomap; a person opens their 360
 *   /deliver/people?view=directory      DIRECTORY  search + Person 360
 *   /deliver/people?view=channels       CHANNELS   by owner hat; resolution + translate
 *   /deliver/people?view=hats           HATS       the owner's own roles
 *   /deliver/people?view=compose        COMPOSE    one text, many recipients (profile v2)
 *   /deliver/people/{person_id}         the person page (R1-D1 = C: panels peek, the page reads),
 *                                       always under DIRECTORY (ruling B)
 *
 * Every `/deliver/people-ng…` address of before W5 redirects here with its
 * tail and query (`shell/routes.ts::LEAF_RENAMES`). The slug is
 * `person/model.ts::PEOPLE_LEAF`, the one constant this leaf's code reads.
 *
 * THE OWNER LOCK IS THE LEAF'S: the badge sits in the title row of every
 * section, the one unlock dialog is mounted here, and so is the watch that
 * turns any 403 `owner_session_required` into the locked state.
 *
 * SECTIONS RESOLVE BY SLUG, NEVER BY A PINNED INDEX (memory 3417a932): the
 * page asks `sectionSlugs` which index a slug is, so reordering `sections.ts`
 * moves both halves at once. The switch is the shell's `SectionSwitch`,
 * published into the plate (`test_section_switch_present.py`).
 *
 * THE SELECTION IS THE PAGE'S, NOT A SECTION'S: the person open on MAP is the
 * person open in DIRECTORY, and "Resolve" on a person's channel lands on that
 * channel in CHANNELS. Three small pieces of state, lifted here once — and a
 * fourth beside the person: "you" (the MAP centre opens the owner's You peek,
 * PEOPLE-PORT W3). One side panel at a time: opening one closes the other.
 *
 * The old PEOPLE leaf (`pages/people.tsx`) is gone (N7); this leaf has its own
 * API (`lib/people-ng-api.ts`) and its own components (`components/people-ng/`).
 *
 * `?capture=new-names` — the weekly todo "N new people okuro saw — add any?"
 * (and the one-time "Pick the projects…") opens the New people dialog on any
 * section, then leaves the address; the dialog asks for the unlock itself.
 */

import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router";
import { SidePanel } from "@/components/ui/side-panel";
import { NEW_NAMES_CAPTURE, NewNamesDialog } from "@/components/people-ng/capture/NewNamesDialog";
import { ChannelsView } from "@/components/people-ng/ChannelsView";
import { ComposeView } from "@/components/people-ng/compose/ComposeView";
import { DirectoryView } from "@/components/people-ng/DirectoryView";
import { HatsView } from "@/components/people-ng/HatsView";
import { OwnerBadge, UnlockDialogHost } from "@/components/people-ng/owner/OwnerLock";
import { useOwnerSessionWatch } from "@/components/people-ng/owner/session";
import { PEOPLE_LEAF } from "@/components/people-ng/person/model";
import { PersonPage, PersonPeek } from "@/components/people-ng/person/PersonPage";
import { RoleMapView } from "@/components/people-ng/RoleMapView";
import type { MapView } from "@/components/people-ng/words";
import { YouCard } from "@/components/people-ng/you/YouCard";
import { YOU_WORDS } from "@/components/people-ng/you/words";
import { useSectionTitle } from "@/shell/components/PageTitle";
import { SectionSwitch } from "@/shell/components/SectionSwitch";
import type { LeafViewProps } from "@/shell/views/registry";
import { detailSectionIndex, sectionSlugs } from "@/shell/views/sections";

const SLUGS = sectionSlugs("deliver", PEOPLE_LEAF);
const indexOf = (slug: string) => Math.max(0, SLUGS.indexOf(slug));
const PERSON_SECTION = detailSectionIndex("deliver", PEOPLE_LEAF);

export function PeopleNgPage({ view, onSelectView, id }: Partial<LeafViewProps> = {}) {
  useOwnerSessionWatch();
  /* `onSelectView` is absent outside the shell (`?embed=1`, tests) and for a
     pane on its way out, so the section keeps a local fallback — the same
     reason the old PEOPLE page has one. */
  const [localView, setLocalView] = useState(0);
  // A person page belongs to DIRECTORY (ruling B). The shell already says so for
  // a detail address (`DETAIL_SECTIONS`); this covers a mount outside the shell.
  const current = id ? (PERSON_SECTION ?? (view ?? localView)) : (view ?? localView);
  const select = onSelectView ?? setLocalView;
  const slug = SLUGS[current] ?? "map";

  const [personId, setPersonId] = useState<string | null>(null);
  const [youOpen, setYouOpen] = useState(false);
  const [channelId, setChannelId] = useState<string | null>(null);
  const [actAs, setActAs] = useState<string | null>(null);
  // MAP's Roles · People view, beside actAs: it outlives a visit to another section.
  const [mapView, setMapView] = useState<MapView>("roles");
  // The New people dialog: opened by its deep link, which then leaves the address.
  const [namesOpen, setNamesOpen] = useState(false);
  const [params, setParams] = useSearchParams();
  const capture = params.get("capture");
  useEffect(() => {
    if (capture !== NEW_NAMES_CAPTURE) return;
    setNamesOpen(true);
    const next = new URLSearchParams(params);
    next.delete("capture");
    setParams(next, { replace: true });
  }, [capture]); // eslint-disable-line react-hooks/exhaustive-deps

  const header = useMemo(
    () => ({
      actions: (
        <div className="flex items-center gap-2">
          <OwnerBadge />
          <SectionSwitch
            topic="deliver"
            leaf={PEOPLE_LEAF}
            view={current}
            onSelectView={onSelectView ?? setLocalView}
            ariaLabel="People sections"
          />
        </div>
      ),
    }),
    [current, onSelectView],
  );
  useSectionTitle(header);

  const goTo = (s: string) => select(indexOf(s));
  /** Every person selection closes the You peek: one side panel at a time. */
  const selectPerson = (id: string | null) => {
    setPersonId(id);
    setYouOpen(false);
  };
  const openChannel = (id: string) => {
    setChannelId(id);
    goTo("channels");
  };
  const openPerson = (id: string) => {
    selectPerson(id);
    goTo("directory");
  };

  const body = (() => {
    if (id) return <PersonPage personId={id} onOpenChannel={openChannel} />;
    if (slug === "directory") {
      return <DirectoryView selectedId={personId} onSelect={selectPerson} />;
    }
    if (slug === "channels") {
      return (
        <ChannelsView
          selectedId={channelId}
          onSelect={setChannelId}
          onOpenPerson={openPerson}
          onGoToHats={() => goTo("hats")}
          onGoToDirectory={() => goTo("directory")}
        />
      );
    }
    if (slug === "hats") return <HatsView />;
    if (slug === "compose") return <ComposeView />;

    return (
      <RoleMapView
        view={mapView}
        onViewChange={setMapView}
        actAs={actAs}
        setActAs={setActAs}
        selectedPersonId={personId}
        onSelectPerson={selectPerson}
        onSelectYou={() => {
          setPersonId(null);
          setYouOpen(true);
        }}
        onGoToHats={() => goTo("hats")}
        onGoToDirectory={() => goTo("directory")}
        side={
          personId ? (
            <SidePanel
              side="right"
              desktopClassName="flex w-112 max-w-[50%] shrink-0 flex-col overflow-hidden border-l border-border bg-surface"
              contentClassName="p-0"
              sheetClassName="w-[min(560px,94vw)]"
              open
              onOpenChange={(open) => !open && setPersonId(null)}
              title="Person"
            >
              <PersonPeek personId={personId} onClose={() => setPersonId(null)} />
            </SidePanel>
          ) : youOpen ? (
            <SidePanel
              side="right"
              desktopClassName="flex w-112 max-w-[50%] shrink-0 flex-col overflow-hidden border-l border-border bg-surface"
              contentClassName="p-0"
              sheetClassName="w-[min(560px,94vw)]"
              open
              onOpenChange={(open) => !open && setYouOpen(false)}
              title={YOU_WORDS.title}
            >
              <YouCard variant="peek" />
            </SidePanel>
          ) : null
        }
      />
    );
  })();

  return (
    <>
      <UnlockDialogHost />
      {/* Only its deep link opens it — a tap on the inbox's Open, mostly: held from its first frame. */}
      <NewNamesDialog open={namesOpen} onOpenChange={setNamesOpen} armOnOpen />
      {body}
    </>
  );
}
