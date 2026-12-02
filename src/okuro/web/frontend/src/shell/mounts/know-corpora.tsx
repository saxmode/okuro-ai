// SPDX-License-Identifier: Apache-2.0
/**
 * KNOW/CORPORA — five pages behind one leaf.
 *
 *   /know/corpora                    pages/corpora.tsx       wikis and folders
 *   /know/corpora?view=files         pages/files.tsx         uploaded files
 *   /know/corpora/{id}?view=files    pages/files.tsx         one file, its units
 *   /know/corpora?view=gaps          pages/library-gaps.tsx  what no file covers
 *   /know/corpora?view=compare       pages/library-consensus.tsx
 *                                    what the files say about one topic
 *   /know/corpora?view=discover      pages/library-discover.tsx
 *                                    open-licence works to ingest, and watches
 *
 * FILES IS A SECTION BECAUSE KNOW IS AT ITS 8/8 CEILING (`ia.ts`), and a file
 * upload is the same idea as a corpus: documents made searchable.
 *
 * THE SECTIONS ARE A VERTICAL TAB RAIL, THE SETTINGS PATTERN (owner,
 * 2026-10-13: "vertical stacked tabs (like settings) instead of the segmented
 * control on top"). Same parts as `pages/settings.tsx` and `pages/sources.tsx`:
 * Radix `Tabs orientation="vertical"` inside `MasterDetail`. The difference is
 * the address: Settings keeps its rail on `?tab=` (`useUrlTab`), this rail IS
 * the leaf's `?view=` — a pick calls the shell's `onSelectView`, so deep links,
 * Back and the router's slug table stay the one source of truth. The rail lives
 * HERE, once, rather than as a `SectionSwitch` copy in each page's plate.
 *
 * ON A NARROW CONTAINER the rail and the section are two screens, as in
 * Settings. Section 0 is the bare URL (`routes.ts::pathWithView`), so "a section
 * was picked" cannot be read from `?view=` alone: it starts true when the
 * address names a section or a file, a pick sets it, the way back clears it,
 * and a history step (POP) re-reads it from the address.
 *
 * THE RAIL STEPS ASIDE WHILE A FILE IS OPEN (owner, 2026-10-13, option B). A
 * file is open when the address is `/know/corpora/{id}?view=files` — the
 * path's id, the same deep link every page already uses, so the signal needs
 * nothing from the Files page. Files then holds list | reader side by side
 * and needs the rail's width; closing the file (Back, or the list address)
 * brings the rail back. The rail is HIDDEN, not replaced: the tree keeps its
 * shape, so the Files page and its list state survive opening a file.
 */

import { lazy, Suspense, useState } from "react";
import { useLocation, useNavigationType } from "react-router";
import { Loader2 } from "lucide-react";
import { retryOnce } from "@/lib/lazy-with-retry";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { MasterDetail } from "@/components/ui/master-detail";
import { cn } from "@/lib/utils";
import type { LeafViewProps } from "../views/registry";
import { sectionLabel, sectionsFor } from "../views/sections";

const CorporaPage = lazy(
  retryOnce(() => import("@/pages/corpora").then((m) => ({ default: m.CorporaPage }))),
);
const FilesPage = lazy(
  retryOnce(() => import("@/pages/files").then((m) => ({ default: m.FilesPage }))),
);
const LibraryGapsPage = lazy(
  retryOnce(() => import("@/pages/library-gaps").then((m) => ({ default: m.LibraryGapsPage }))),
);

const LibraryConsensusPage = lazy(
  retryOnce(() =>
    import("@/pages/library-consensus").then((m) => ({ default: m.LibraryConsensusPage })),
  ),
);

const LibraryDiscoverPage = lazy(
  retryOnce(() =>
    import("@/pages/library-discover").then((m) => ({ default: m.LibraryDiscoverPage })),
  ),
);

/** The declared sections, already filtered by `SURFACE_MATURITY`. */
const SECTIONS = sectionsFor("know", "corpora");
const SLUGS = SECTIONS.map((s) => s.toLowerCase());

/** Whether the address itself names a section or a record. */
function addressed(search: string, id: string | undefined): boolean {
  return id != null || new URLSearchParams(search).has("view");
}

export default function KnowCorpora({ id, view = 0, onSelectView }: Partial<LeafViewProps>) {
  const location = useLocation();
  const navType = useNavigationType();
  const [open, setOpen] = useState(() => addressed(location.search, id));

  // Back/forward re-reads "picked" from the address, so Back after a pick
  // lands on the rail exactly as it does in Settings. Adjusted during render
  // on a new history entry (React's "storing information from previous
  // renders"), not in an effect, so no frame renders the stale pane.
  const [seenKey, setSeenKey] = useState(location.key);
  if (seenKey !== location.key) {
    setSeenKey(location.key);
    if (navType === "POP") setOpen(addressed(location.search, id));
  }

  const current = SLUGS[view] ?? SLUGS[0] ?? "corpora";
  const fileOpen = current === "files" && id != null;

  const pick = (slug: string) => {
    setOpen(true);
    const index = SLUGS.indexOf(slug);
    if (index >= 0) onSelectView?.(index);
  };

  return (
    <Tabs value={current} onValueChange={pick} orientation="vertical">
      <MasterDetail
        className={cn(
          fileOpen && "[&>.mdl-in>.mdl-master]:hidden! [&>.mdl-in>.mdl-detail>.mdl-back]:hidden!",
        )}
        open={open}
        onBack={() => setOpen(false)}
        backLabel="All sections"
        onReselect={() => setOpen(true)}
        master={
          fileOpen ? null : (
            <TabsList aria-label="Corpora sections">
              {SECTIONS.map((s, i) => (
                <TabsTrigger key={s} value={SLUGS[i]!}>
                  {sectionLabel(s)}
                </TabsTrigger>
              ))}
            </TabsList>
          )
        }
        detail={
          <div className="min-w-0 flex-1">
            {/* Inner boundary: the leaf's own Suspense falls back to nothing,
                which would blank the rail while a section's chunk loads. */}
            <Suspense
              fallback={
                <div className="flex justify-center py-16 text-fg-muted">
                  <Loader2 className="size-5 animate-spin" />
                </div>
              }
            >
              <TabsContent value="corpora">
                <CorporaPage />
              </TabsContent>
              <TabsContent value="files" className={cn(fileOpen && "data-[orientation=vertical]:pl-0")}>
                <FilesPage fileId={id} />
              </TabsContent>
              <TabsContent value="gaps">
                <LibraryGapsPage />
              </TabsContent>
              <TabsContent value="compare">
                <LibraryConsensusPage />
              </TabsContent>
              <TabsContent value="discover">
                <LibraryDiscoverPage />
              </TabsContent>
            </Suspense>
          </div>
        }
      />
    </Tabs>
  );
}
