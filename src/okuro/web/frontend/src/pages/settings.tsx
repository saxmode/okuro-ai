import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { usePaneInterval } from "@/lib/pane-active";
import { liveAppearance } from "@/lib/theme";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import { useUrlTab } from "@/hooks/use-url-tab";
import { Dock, DOCK_GRID, DOCK_LIST, dockRow, useDockToast, type DockItem, type DockSelection } from "@/components/ui/dock";
import { DOCK_SURFACE, DockSurfaceProvider, InSurface, useDockSurfaceRoot, useListSelection } from "@/components/ui/dock-surface";
import {
  integrationsApi,
  type Integration,
  type Challenge as IntegrationChallenge,
} from "@/lib/integrations-api";
import {
  Tabs,
  TabsList,
  TabsTrigger,
  TabsContent,
  TabsRailLabel,
} from "@/components/ui/tabs";
import { MasterDetail } from "@/components/ui/master-detail";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { PathPicker } from "@/components/ui/path-picker";
import { Textarea } from "@/components/ui/textarea";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { toast } from "@/components/ui/toast";
import { toastError } from "@/lib/error-toast";
import {
  Loader2,
  Globe,
  Plus,
  X,
  ArrowUp,
  ArrowDown,
  Sparkles,
  Upload,
  Github,
  Link as LinkIcon,
  Palette,
  RefreshCw,
  Lock,
  Unlock,
  Eye,
  EyeOff,
  Pencil,
  Trash2,
  KeyRound,
  Check,
  Ban,
  Unlink,
} from "lucide-react";
import { ONBOARDING_PROFILE_KEY, api, apiText, onboardingApi } from "@/lib/api";
import { flattenRuleList } from "@/lib/rule-list";
import { ConsumersPanel } from "@/components/settings/consumers-panel";
import { KeysPanel } from "@/components/settings/keys-panel";
import {
  applyPulseOutlineOverride,
  clearPulseOutlineOverride,
  PULSE_OUTLINE_DEFAULTS,
  type PulseOutlineOverride,
} from "@/lib/theme";
import { setActiveKit } from "@/lib/active-kit";
import type { Flag, SignalInk } from "@/components/design-engine/types";
import { useAcknowledgedKits } from "@/lib/flags";
import {
  DesignKitFlags,
  KitFlagMark,
  warningsFor,
} from "@/components/settings/design-kit-flags";
import {
  keyringApi,
  setKeyringSession,
  getKeyringSession,
  type KeyringStatus,
  type SecretRef,
} from "@/lib/keyring-api";

/**
 * /settings — edit every onboarding-collected profile section after install.
 *
 * Onboarding is a one-shot flow; once complete, nothing it collected was
 * editable in the web UI. This page closes that hole. Each tab maps to
 * one top-level key on the profile document. Save goes through
 * PATCH /api/onboarding/profile — the backend replaces the entire section,
 * so forms MUST spread the existing section onto the new values.
 *
 * Subagent #1 ships the scaffold + Identity tab.
 * Subagent #2 ships Communication + Work Style.
 * Subagents #3-#7 fill in the remaining tabs (see each EmptyState for ownership).
 */

type Profile = Record<string, unknown>;

type IdentitySection = {
  name?: string;
  handle?: string;
  language?: string;
  timezone?: string;
  role?: string;
  main_goal?: string;
  // Onboarding may have written these; we preserve them on PATCH.
  location?: string;
  profession?: string;
  [key: string]: unknown;
};

// flattenRuleList lives in lib/rule-list.ts: the PEOPLE-NG You card reads the
// same enriched lists (PEOPLE-PORT W3), so the flattening has one home.

type SwearingShape = {
  meaning?: string;
  agent_response?: string;
  [key: string]: unknown;
};

type AngerProtocolShape = {
  trigger?: string;
  response?: string;
  do?: string[];
  never?: string[];
  self_check?: string;
  [key: string]: unknown;
};

type DangerProtocolShape = {
  label?: string;
  format?: string;
  threshold?: string[];
  [key: string]: unknown;
};

type FormatPreferencesShape = {
  avoid?: string[];
  preferred?: string[];
  [key: string]: unknown;
};

type CommunicationSection = {
  patterns?: string[];
  swearing?: SwearingShape;
  pet_peeves?: string[];
  anger_protocol?: AngerProtocolShape;
  danger_protocol?: DangerProtocolShape;
  response_length?: string;
  format_preferences?: FormatPreferencesShape;
  [key: string]: unknown;
};

type HoursShape = {
  active?: string[];
  breaks?: string[];
  [key: string]: unknown;
};

type UiPhilosophyShape = {
  approach?: string;
  agent_autonomy?: string;
  [key: string]: unknown;
};

type WorkStyleSection = {
  hates?: string[];
  loves?: string[];
  hours?: HoursShape;
  rabbit_holes?: string;
  ui_philosophy?: UiPhilosophyShape;
  venv?: string;
  modules?: string;
  secrets?: string;
  database?: string;
  domain?: string;
  cleanup?: string | boolean;
  gpu_allocation?: string;
  process_naming?: string;
  [key: string]: unknown;
};

type DesignSection = {
  kit?: string;                        // ACTIVE design system — a design_engine kit id
  profile?: string;                    // legacy: a v1 design profile id, read only as a fallback
  brand?: string | null;               // active brand — resolves to its design profile, wins over `profile`
  overrides?: Record<string, string>;  // { "--color-accent": "#ff0066", ... }
  scraped_sources?: Array<{ url?: string; name?: string; [k: string]: unknown }>;
  [key: string]: unknown;
};

// The owner profile is read and written through ONE home, lib/api.ts
// `onboardingApi.profile` / `.patchProfile` (bearer, token rotated by `api()`),
// under ONE query key, ONBOARDING_PROFILE_KEY — the PEOPLE-NG You card reads
// the same, so a save here refreshes it (PEOPLE-PORT W3).
const getProfile = onboardingApi.profile;
const patchProfile = onboardingApi.patchProfile;

import { FeedbackTab } from "@/components/settings/feedback-tab";
import { PresentationItem } from "@/components/people-ng/profile/PresentationItem";
import { useProfileMeta } from "@/components/people-ng/profile/queries";
import {
  PRESENTATION_WORDS,
  ownerPresentationPatch,
  readPresentation,
} from "@/components/people-ng/profile/words";
import type { PresentationValue } from "@/lib/profile-v2-api";
import { useCopresenceTarget } from "@/shell/chat/copresence";

export function SettingsPage() {
  // Controlled Tabs so Decision Style can switch to Principles programmatically
  // ("Edit in Principles tab" link from key_principles chips).
  const {
    value: activeTab,
    onValueChange: setActiveTab,
    open: tabPicked,
    back: backToSections,
  } = useUrlTab("identity");
  // CO-PRESENCE: the rail tabs okuro can SHOW (ui_point targets).
  const { ref: coCommRef } = useCopresenceTarget("ui:settings.communication", "How okuro talks to you");
  const { ref: coKeysRef } = useCopresenceTarget("ui:settings.keys", "API keys");
  const { ref: coKeyringRef } = useCopresenceTarget("ui:settings.keyring", "Keyring");
  const { ref: coIntegrationsRef } = useCopresenceTarget("ui:settings.integrations", "Connected services");
  // ONE selection for every list on the page (components/ui/dock-surface: two hooks on one surface fight)
  const dockRoot = useDockSurfaceRoot();
  return (
    // the Dock surface of every tab's lists (a secret, a chat, a service, a consumer, a finding):
    // one pick per page, the bar placed in the page's box (components/ui/dock-surface)
    <DockSurfaceProvider value={dockRoot.value}>
    <div ref={dockRoot.ref} className="page-shell relative space-y-8" {...DOCK_SURFACE}>
      {/* R1 (86b8f1f0) — THE LEAF TITLE IS THE SHELL'S. `TopicBar` renders
          `<h1 class="c-title">Settings</h1>` above this pane, so the page's own
          PageHeader h1 is gone. The sentence survives as content because it is
          the only thing that tells a reader why fifteen unrelated tabs are one
          leaf. `text-fg-muted` rather than `PageHeader`'s `text-tertiary` —
          the standing AA failure, kit todo c581c9b2. */}
      <p className="type-small text-fg-muted">
        Edit every field onboarding collected — identity, communication,
        principles, boundaries, and more.
      </p>

      <Tabs
        value={activeTab}
        onValueChange={setActiveTab}
        orientation="vertical"
      >
        {/* On a phone the rail and the section are two screens (C3). */}
        <MasterDetail
          open={tabPicked}
          onBack={backToSections}
          backLabel="All settings"
          onReselect={() => setActiveTab(activeTab)}
          master={
            <TabsList>
              <TabsRailLabel>You</TabsRailLabel>
              <TabsTrigger value="identity">Identity</TabsTrigger>
              <TabsTrigger value="expertise">Expertise</TabsTrigger>
              <TabsRailLabel>How you work</TabsRailLabel>
              <TabsTrigger value="work_style">Work style</TabsTrigger>
              <TabsTrigger value="cognitive_style">Cognitive style</TabsTrigger>
              <TabsTrigger value="decision_style">Decision style</TabsTrigger>
              <TabsRailLabel>How agents behave</TabsRailLabel>
              <TabsTrigger ref={coCommRef} value="communication">Communication</TabsTrigger>
              <TabsTrigger value="boundaries">Boundaries</TabsTrigger>
              <TabsTrigger value="principles">Principles</TabsTrigger>
              <TabsRailLabel>System</TabsRailLabel>
              <TabsTrigger value="design">Design</TabsTrigger>
              <TabsTrigger value="feedback">Feedback</TabsTrigger>
              <TabsTrigger ref={coKeysRef} value="keys">Keys</TabsTrigger>
              <TabsTrigger ref={coKeyringRef} value="keyring">Keyring</TabsTrigger>
              <TabsTrigger value="consumers">Tools &amp; MCP</TabsTrigger>
              <TabsTrigger ref={coIntegrationsRef} value="integrations">Integrations</TabsTrigger>
            </TabsList>
          }
          detail={
            <div className="min-w-0 flex-1">
              <TabsContent value="identity">
                <IdentityTab />
              </TabsContent>

              <TabsContent value="feedback">
                <FeedbackTab />
              </TabsContent>

              <TabsContent value="communication">
                <CommunicationTab />
              </TabsContent>

              <TabsContent value="work_style">
                <WorkStyleTab />
              </TabsContent>

              <TabsContent value="cognitive_style">
                <CognitiveStyleTab />
              </TabsContent>

              <TabsContent value="principles">
                <PrinciplesTab />
              </TabsContent>

              <TabsContent value="boundaries">
                <BoundariesTab />
              </TabsContent>

              <TabsContent value="decision_style">
                <DecisionStyleTab onGotoPrinciples={() => setActiveTab("principles")} />
              </TabsContent>

              <TabsContent value="expertise">
                <ExpertiseTab />
              </TabsContent>

              <TabsContent value="design">
                <DesignTab />
              </TabsContent>

              <TabsContent value="keys">
                <KeysPanel />
              </TabsContent>

              <TabsContent value="keyring">
                <KeyringTab />
              </TabsContent>

              <TabsContent value="consumers">
                <ConsumersPanel />
              </TabsContent>

              <TabsContent value="integrations">
                <IntegrationsTab />
              </TabsContent>
            </div>
          }
        />
      </Tabs>
    </div>
    </DockSurfaceProvider>
  );
}

// ── Shared primitives ───────────────────────────────────────────────

function detectBrowserTimezone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone ?? "";
  } catch {
    return "";
  }
}

function FieldLabel({ children }: { children: React.ReactNode }) {
  return (
    <label className="mb-1.5 block text-xs font-medium text-fg-muted">
      {children}
    </label>
  );
}

/**
 * Collapsible subsection. Defaults to closed — used for fields that
 * are less frequently edited (e.g. Swearing, Anger protocol) so the
 * common case shows a short scroll instead of a dense wall.
 */
function CollapsibleSubsection({
  title,
  hint,
  defaultOpen = false,
  children,
}: {
  title: string;
  hint?: string;
  defaultOpen?: boolean;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className="space-y-4 border-t border-border-subtle pt-5 first:border-0 first:pt-0">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="group flex w-full items-start gap-2 text-left"
      >
        <span
          aria-hidden="true"
          className="mt-1 text-2xs text-tertiary transition-transform group-hover:text-fg-muted"
          style={{ transform: open ? "rotate(90deg)" : "rotate(0deg)" }}
        >
          ▸
        </span>
        <div className="flex-1">
          <h3 className="text-sm font-semibold text-fg group-hover:text-accent">
            {title}
          </h3>
          {hint ? <p className="mt-1 text-2xs text-tertiary">{hint}</p> : null}
        </div>
      </button>
      {open && <div className="space-y-4 pl-5">{children}</div>}
    </div>
  );
}

function SubsectionHeading({
  title,
  hint,
}: {
  title: string;
  hint?: string;
}) {
  return (
    <div>
      <h3 className="text-lg font-semibold text-fg">{title}</h3>
      {hint ? <p className="mt-1.5 text-xs text-fg-muted">{hint}</p> : null}
    </div>
  );
}

/**
 * Minimal array-of-strings editor. Add/remove/reorder rows.
 * Empty rows are stripped on save (parent handles via .filter(Boolean)).
 */
function StringListEditor({
  value,
  onChange,
  placeholder,
  multiline = false,
}: {
  value: string[];
  onChange: (next: string[]) => void;
  placeholder?: string;
  multiline?: boolean;
}) {
  const update = (idx: number, next: string) => {
    const out = value.slice();
    out[idx] = next;
    onChange(out);
  };
  const remove = (idx: number) => {
    onChange(value.filter((_, i) => i !== idx));
  };
  const move = (idx: number, delta: number) => {
    const target = idx + delta;
    if (target < 0 || target >= value.length) return;
    const out = value.slice();
    const row = out[idx] ?? "";
    out.splice(idx, 1);
    out.splice(target, 0, row);
    onChange(out);
  };
  const add = () => {
    onChange([...value, ""]);
  };

  return (
    <div className="space-y-1.5">
      {value.length === 0 && (
        <p className="text-2xs text-tertiary italic">No items yet.</p>
      )}
      {value.map((row, idx) => (
        <div key={idx} className="flex items-start gap-1.5">
          {multiline ? (
            <Textarea
              value={row}
              onChange={(e) => update(idx, e.target.value)}
              placeholder={placeholder}
              className="min-h-9"
            />
          ) : (
            <Input
              value={row}
              onChange={(e) => update(idx, e.target.value)}
              placeholder={placeholder}
            />
          )}
          <div className="flex shrink-0 items-center">
            <button
              type="button"
              onClick={() => move(idx, -1)}
              disabled={idx === 0}
              className="p-1 text-tertiary hover:text-fg disabled:text-fg-disabled"
              aria-label="Move up"
            >
              <ArrowUp className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => move(idx, 1)}
              disabled={idx === value.length - 1}
              className="p-1 text-tertiary hover:text-fg disabled:text-fg-disabled"
              aria-label="Move down"
            >
              <ArrowDown className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => remove(idx)}
              className="p-1 text-tertiary hover:text-error"
              aria-label="Remove"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      ))}
      <Button
        size="sm"
        variant="outline"
        onClick={add}
        type="button"
        className="mt-1"
      >
        <Plus className="h-3.5 w-3.5" />
        Add row
      </Button>
    </div>
  );
}

function stripEmpty(list: string[]): string[] {
  return list.map((s) => s.trim()).filter((s) => s.length > 0);
}

function LoadingPane() {
  return (
    <div className="flex items-center gap-2 text-sm text-tertiary">
      <Loader2 className="h-3.5 w-3.5 animate-spin" />
      Loading profile…
    </div>
  );
}

function ErrorPane({ error }: { error: unknown }) {
  return (
    <EmptyState
      title="Could not load profile"
      description={error instanceof Error ? error.message : "unknown error"}
    />
  );
}

/**
 * THE `seeded` PROP IS GONE, and the reason is structural rather than cosmetic.
 *
 * It existed to say "the form has not been filled from the server yet, so do
 * not let anyone save an empty one". Every tab now MOUNTS ITS FORM ONLY ONCE
 * THE SECTION IS LOADED (`<XTab>` gates, `<XTabForm>` seeds its `useState` from
 * the prop), so an unseeded form cannot be rendered and the guard had no state
 * left to guard.
 */
function SaveButton({
  pending,
  success,
  onClick,
}: {
  pending: boolean;
  success: boolean;
  onClick: () => void;
}) {
  return (
    <div className="flex items-center gap-3 pt-2">
      <Button size="sm" onClick={onClick} disabled={pending}>
        {pending ? (
          <>
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            Saving…
          </>
        ) : (
          "Save changes"
        )}
      </Button>
      {success && <span className="text-2xs text-success">Saved.</span>}
    </div>
  );
}

// ── Identity tab ────────────────────────────────────────────────────

/**
 * NINE TABS SEEDED THEIR FORMS WITH AN EFFECT, AND THE SPLIT BELOW IS THE FIX
 * FOR ALL NINE. Named here once; the other eight carry a one-line pointer.
 *
 * THE SHAPE THAT WAS WRONG. Each tab declared its fields as `useState("")`,
 * then ran an effect that copied the loaded profile section into them and
 * latched a `seeded` flag so it could never run twice:
 *
 *     const [name, setName] = useState("");
 *     const [seeded, setSeeded] = useState(false);
 *     useEffect(() => {
 *       if (seeded || !profile.data) return;
 *       setName(id.name ?? "");  // …and five to fifteen more
 *       setSeeded(true);
 *     }, [profile.data, seeded]);
 *
 * It is `react-hooks/set-state-in-effect` eleven times over, and the renders it
 * costs are real: the tab paints empty, the effect fires, every setter in it
 * queues, React renders again. But the lint finding is the symptom. THE CAUSE
 * IS THAT ONE COMPONENT OWNED BOTH THE FETCH AND THE FORM — a `useState`
 * initializer runs at mount, when the query has not resolved, so the only place
 * left to put the real value was an effect.
 *
 * THE SHAPE THAT IS RIGHT, and it is React's own answer: give the fetch and the
 * form two components. `XTab` holds the query and renders nothing but a gate;
 * `XTabForm` mounts only once the section EXISTS and seeds each `useState`
 * straight from the prop. No effect, no `seeded`, no empty first paint.
 *
 * SEED-ONCE SURVIVES THE SPLIT, which is the property that mattered: the form
 * element keeps its position and type across the parent's re-renders, so a
 * refetch (every save invalidates this query) re-renders the form with fresh
 * props and does NOT remount it — exactly what the `seeded` latch bought, now a
 * consequence of where the state lives rather than a flag that has to hold.
 *
 * WHAT THE PROP IS FOR AFTERWARDS: the save mutation still has to read the
 * CURRENT server section to spread fields this form does not know about, and it
 * reads it from the prop, which is as fresh as the query.
 *
 * THE GATE ASKS FOR DATA BEFORE IT ASKS ABOUT ERRORS, and the order is the
 * difference between keeping a half-typed form and throwing it away. Every save
 * invalidates this query, and react-query reports a FAILED REFETCH as
 * `isError` while still holding the last good `data`. Checked error-first, that
 * blip unmounts the form and takes the user's unsaved edits with it — which the
 * old single-component version could not do, because an early return hides a
 * component without unmounting it. Data-first keeps the form on screen for any
 * failure that still has something to show, and reaches the error pane only
 * when there is genuinely nothing to render.
 */
function IdentityTab() {
  const profile = useQuery({
    queryKey: ONBOARDING_PROFILE_KEY,
    queryFn: getProfile,
    staleTime: 10_000,
  });
  if (!profile.data) {
    return profile.isError ? <ErrorPane error={profile.error} /> : <LoadingPane />;
  }
  return <IdentityTabForm profile={profile.data} />;
}

function IdentityTabForm({ profile }: { profile: Profile }) {
  const qc = useQueryClient();
  const id = (profile.identity as IdentitySection | undefined) ?? {};

  const [detectedTz] = useState<string>(detectBrowserTimezone());

  // Form state. Uses spec field set — location/profession from onboarding are
  // preserved on save via spread.
  const [name, setName] = useState(id.name ?? "");
  const [handle, setHandle] = useState(id.handle ?? "");
  const [language, setLanguage] = useState(id.language ?? "");
  // Pre-fill with detected browser tz if identity has none.
  const [timezone, setTimezone] = useState(id.timezone ?? detectedTz);
  // Fall back to onboarding's `profession` field until users migrate to `role`.
  const [role, setRole] = useState(id.role ?? id.profession ?? "");
  const [mainGoal, setMainGoal] = useState(id.main_goal ?? "");

  const save = useMutation({
    mutationFn: async () => {
      // Merge: preserve any fields this form doesn't know about (e.g.
      // legacy `location`, `profession`). Backend replaces the whole
      // section, so we must spread.
      const identity: IdentitySection = {
        ...id,
        name: name.trim(),
        handle: handle.trim(),
        language: language.trim(),
        timezone: timezone.trim(),
        role: role.trim(),
        main_goal: mainGoal.trim(),
      };
      return patchProfile({ identity });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ONBOARDING_PROFILE_KEY });
      toast.success("Identity saved");
    },
    onError: (err) => {
      toastError("Save failed", err);
    },
  });

  return (
    <section className="space-y-4 max-w-xl">
      <div>
        <h2 className="text-lg font-semibold text-fg">Who are you?</h2>
        <p className="mt-2 text-xs text-fg-muted">
          Agents read these fields at the top of every bootstrap.
        </p>
      </div>

      <div className="space-y-6">
        <div>
          <FieldLabel>Name</FieldLabel>
          <Input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Zora"
            className="w-field-md"
          />
        </div>

        <div>
          <FieldLabel>Handle</FieldLabel>
          <Input
            value={handle}
            onChange={(e) => setHandle(e.target.value)}
            placeholder="zora"
            className="w-field-sm"
          />
        </div>

        <div>
          <FieldLabel>Role</FieldLabel>
          <Input
            value={role}
            onChange={(e) => setRole(e.target.value)}
            placeholder="UX design team lead"
            className="w-field-md"
          />
        </div>

        <div>
          <FieldLabel>Main goal</FieldLabel>
          <Input
            value={mainGoal}
            onChange={(e) => setMainGoal(e.target.value)}
            placeholder="Build an agent-native OS"
            className="w-field-md"
          />
        </div>

        <div className="flex flex-wrap items-start gap-6">
          <div>
            <FieldLabel>Language</FieldLabel>
            <Input
              value={language}
              onChange={(e) => setLanguage(e.target.value)}
              placeholder="en"
              className="w-field-xs"
            />
          </div>
          <div>
            <FieldLabel>Timezone</FieldLabel>
            <div className="flex items-center gap-2">
              <Input
                value={timezone}
                onChange={(e) => setTimezone(e.target.value)}
                placeholder="Europe/Zurich"
                className="w-field-sm"
              />
              {detectedTz && timezone !== detectedTz && (
                <button
                  type="button"
                  onClick={() => setTimezone(detectedTz)}
                  className="flex shrink-0 items-center gap-0.5 whitespace-nowrap text-xs text-accent hover:underline"
                >
                  <Globe className="h-3 w-3" />
                  detected
                </button>
              )}
            </div>
          </div>
        </div>
      </div>

      <div className="flex items-center gap-3 pt-2">
        <Button
          size="sm"
          onClick={() => save.mutate()}
          disabled={save.isPending}
        >
          {save.isPending ? (
            <>
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              Saving…
            </>
          ) : (
            "Save changes"
          )}
        </Button>
        {save.isSuccess && (
          <span className="text-2xs text-success">Saved.</span>
        )}
      </div>
    </section>
  );
}

// ── Communication tab ───────────────────────────────────────────────

// Gate + form, the split `IdentityTab` documents.
function CommunicationTab() {
  const profile = useQuery({
    queryKey: ONBOARDING_PROFILE_KEY,
    queryFn: getProfile,
    staleTime: 10_000,
  });
  if (!profile.data) {
    return profile.isError ? <ErrorPane error={profile.error} /> : <LoadingPane />;
  }
  return (
    <div className="space-y-10">
      <CommunicationTabForm profile={profile.data} />
      <OwnerPresentationSection profile={profile.data} />
    </div>
  );
}

/**
 * PRESENTATION — the owner's own (PEOPLE-PORT W3, R3 Q3 = A): how information
 * is shown to you. The SAME PresentationItem a person's Practical panel uses,
 * in the same words, so the PEOPLE-NG You card reads you as it reads them.
 *
 * Its own Save: it is its own PATCH `{presentation}`, validated by the server
 * (yu.profile.normalise_profile — the one step both owner saves run). A refusal
 * answers 400 with the reason, shown here as the server said it, and nothing
 * is stored. The owner IS the person, so every option is open (the
 * self-stated-only rule binds what is recorded about someone else).
 */
function OwnerPresentationSection({ profile }: { profile: Profile }) {
  const qc = useQueryClient();
  const meta = useProfileMeta();
  const stored = readPresentation(profile.presentation);
  const [draft, setDraft] = useState<PresentationValue | null>(stored);
  const dirty = JSON.stringify(draft) !== JSON.stringify(stored);
  // CO-PRESENCE: "where do I set how things are shown to me?" (Communication tab).
  const { ref: coShownRef } = useCopresenceTarget("ui:settings.presentation-shown", "Shown");
  const { ref: coDecideRef } = useCopresenceTarget("ui:settings.presentation-decide", "Decides by seeing");
  const { ref: coSaveRef } = useCopresenceTarget("ui:settings.presentation-save", "Save presentation");
  const { ref: coDiscardRef } = useCopresenceTarget("ui:settings.presentation-discard", "Discard");
  const save = useMutation({
    mutationFn: () => patchProfile(ownerPresentationPatch(draft)),
    onSuccess: (next) => {
      setDraft(readPresentation(next.presentation));
      qc.invalidateQueries({ queryKey: ONBOARDING_PROFILE_KEY });
      toast.success("Presentation saved");
    },
  });

  return (
    <section className="space-y-4 max-w-2xl" aria-label={PRESENTATION_WORDS.title} data-testid="owner-presentation">
      <SubsectionHeading title={PRESENTATION_WORDS.title} hint={PRESENTATION_WORDS.hint} />
      <PresentationItem
        mode="edit"
        value={draft}
        meta={meta.data}
        disabled={save.isPending}
        selfStatedAllowed
        onChange={(next) => {
          save.reset();
          setDraft(next);
        }}
        coShown={coShownRef}
        coDecide={coDecideRef}
      />
      {save.isError && (
        <p role="alert" className="text-xs text-error">
          Not saved — {save.error instanceof Error ? save.error.message : "the server refused it"}
        </p>
      )}
      <div className="flex items-center gap-3">
        <Button ref={coSaveRef} size="sm" onClick={() => save.mutate()} disabled={!dirty || save.isPending}>
          {save.isPending ? (
            <>
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              Saving…
            </>
          ) : (
            "Save presentation"
          )}
        </Button>
        {dirty && !save.isPending && (
          <Button ref={coDiscardRef} size="sm" variant="ghost" onClick={() => setDraft(stored)}>
            Discard
          </Button>
        )}
        {save.isSuccess && !dirty && <span className="text-2xs text-success">Saved.</span>}
      </div>
    </section>
  );
}

function CommunicationTabForm({ profile }: { profile: Profile }) {
  const qc = useQueryClient();
  const current = (profile.communication as CommunicationSection | undefined) ?? {};

  const [responseLength, setResponseLength] = useState<string>(
    current.response_length ?? "concise",
  );
  const [patterns, setPatterns] = useState<string[]>(
    flattenRuleList(current.patterns),
  );
  const [petPeeves, setPetPeeves] = useState<string[]>(
    flattenRuleList(current.pet_peeves),
  );
  const [preferred, setPreferred] = useState<string[]>(
    flattenRuleList(current.format_preferences?.preferred),
  );
  const [avoid, setAvoid] = useState<string[]>(
    flattenRuleList(current.format_preferences?.avoid),
  );
  const [swearingMeaning, setSwearingMeaning] = useState(
    current.swearing?.meaning ?? "",
  );
  const [swearingResponse, setSwearingResponse] = useState(
    current.swearing?.agent_response ?? "",
  );
  const [angerTrigger, setAngerTrigger] = useState(
    current.anger_protocol?.trigger ?? "",
  );
  const [angerResponse, setAngerResponse] = useState(
    current.anger_protocol?.response ?? "",
  );
  const [angerDo, setAngerDo] = useState<string[]>(
    current.anger_protocol?.do ?? [],
  );
  const [angerNever, setAngerNever] = useState<string[]>(
    current.anger_protocol?.never ?? [],
  );
  const [angerSelfCheck, setAngerSelfCheck] = useState(
    current.anger_protocol?.self_check ?? "",
  );
  const [dangerLabel, setDangerLabel] = useState(
    current.danger_protocol?.label ?? "",
  );
  const [dangerFormat, setDangerFormat] = useState(
    current.danger_protocol?.format ?? "",
  );
  const [dangerThreshold, setDangerThreshold] = useState<string[]>(
    current.danger_protocol?.threshold ?? [],
  );

  const save = useMutation({
    mutationFn: async () => {
      const communication: CommunicationSection = {
        ...current,
        response_length: responseLength.trim(),
        patterns: stripEmpty(patterns),
        pet_peeves: stripEmpty(petPeeves),
        format_preferences: {
          ...(current.format_preferences ?? {}),
          preferred: stripEmpty(preferred),
          avoid: stripEmpty(avoid),
        },
        swearing: {
          ...(current.swearing ?? {}),
          meaning: swearingMeaning.trim(),
          agent_response: swearingResponse.trim(),
        },
        anger_protocol: {
          ...(current.anger_protocol ?? {}),
          trigger: angerTrigger.trim(),
          response: angerResponse.trim(),
          do: stripEmpty(angerDo),
          never: stripEmpty(angerNever),
          self_check: angerSelfCheck.trim(),
        },
        danger_protocol: {
          ...(current.danger_protocol ?? {}),
          label: dangerLabel.trim(),
          format: dangerFormat.trim(),
          threshold: stripEmpty(dangerThreshold),
        },
      };
      return patchProfile({ communication });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ONBOARDING_PROFILE_KEY });
      toast.success("Communication saved");
    },
    onError: (err) => {
      toastError("Save failed", err);
    },
  });

  return (
    <section className="space-y-8 max-w-2xl">
      <div>
        <h2 className="text-sm font-semibold text-fg">
          How should agents talk to you?
        </h2>
        <p className="mt-1 text-2xs text-tertiary">
          These fields shape the behavioral contract every agent reads at
          session start.
        </p>
      </div>

      {/* Response shape */}
      <div className="space-y-4">
        <SubsectionHeading
          title="Response shape"
          hint="Length + format patterns agents follow by default."
        />

        <div>
          <FieldLabel>Response length</FieldLabel>
          <Select value={responseLength} onValueChange={setResponseLength}>
            <SelectTrigger className="w-56">
              <SelectValue placeholder="Select length" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="concise">concise</SelectItem>
              <SelectItem value="balanced">balanced</SelectItem>
              <SelectItem value="detailed">detailed</SelectItem>
            </SelectContent>
          </Select>
        </div>

        <div>
          <FieldLabel>Patterns</FieldLabel>
          <p className="mb-2 text-2xs text-tertiary">
            Communication rules agents must follow (e.g. "lead with the
            answer, then explain").
          </p>
          <StringListEditor
            value={patterns}
            onChange={setPatterns}
            placeholder="lead with the answer, then explain"
            multiline
          />
        </div>
      </div>

      {/* Format preferences */}
      <div className="space-y-4">
        <SubsectionHeading
          title="Format preferences"
          hint="Shapes agents should reach for vs avoid."
        />

        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          <div>
            <FieldLabel>Preferred</FieldLabel>
            <StringListEditor
              value={preferred}
              onChange={setPreferred}
              placeholder="tables"
            />
          </div>
          <div>
            <FieldLabel>Avoid</FieldLabel>
            <StringListEditor
              value={avoid}
              onChange={setAvoid}
              placeholder="long paragraphs"
            />
          </div>
        </div>
      </div>

      {/* Pet peeves */}
      <div className="space-y-4">
        <SubsectionHeading
          title="Pet peeves"
          hint="Behaviors that erode trust — agents must never do these."
        />
        <StringListEditor
          value={petPeeves}
          onChange={setPetPeeves}
          placeholder="verbose explanations when a table would do"
          multiline
        />
      </div>

      {/* Advanced protocols — collapsed by default */}
      <div className="space-y-0">
        <h3 className="mb-3 text-2xs font-medium case-label tracking-wider text-tertiary">
          Advanced · how to respond to emotional signals
        </h3>

        <CollapsibleSubsection
          title="Swearing"
          hint="What swearing means and how agents should respond to it."
        >
          <div>
            <FieldLabel>Meaning</FieldLabel>
            <Textarea
              value={swearingMeaning}
              onChange={(e) => setSwearingMeaning(e.target.value)}
              placeholder="normal, lets off steam"
            />
          </div>
          <div>
            <FieldLabel>Agent response</FieldLabel>
            <Textarea
              value={swearingResponse}
              onChange={(e) => setSwearingResponse(e.target.value)}
              placeholder="match the energy, stay focused"
            />
          </div>
        </CollapsibleSubsection>

        <CollapsibleSubsection
          title="Anger protocol"
          hint="How agents detect frustration and how they should respond."
        >
          <div>
            <FieldLabel>Trigger</FieldLabel>
            <Textarea
              value={angerTrigger}
              onChange={(e) => setAngerTrigger(e.target.value)}
              placeholder="caps lock, exclamation marks"
            />
          </div>
          <div>
            <FieldLabel>Response (fallback if DO/NEVER are empty)</FieldLabel>
            <Textarea
              value={angerResponse}
              onChange={(e) => setAngerResponse(e.target.value)}
              placeholder="research more, not less. slow down."
            />
          </div>
          <div>
            <FieldLabel>DO (one per line)</FieldLabel>
            <Textarea
              value={angerDo.join("\n")}
              onChange={(e) => setAngerDo(e.target.value.split("\n"))}
              placeholder={"slow down\nwiden the research\nfind the ROOT cause first"}
            />
          </div>
          <div>
            <FieldLabel>NEVER (one per line)</FieldLabel>
            <Textarea
              value={angerNever.join("\n")}
              onChange={(e) => setAngerNever(e.target.value.split("\n"))}
              placeholder={"shortcut\npatch the symptom\nship a first guess"}
            />
          </div>
          <div>
            <FieldLabel>Self-check</FieldLabel>
            <Textarea
              value={angerSelfCheck}
              onChange={(e) => setAngerSelfCheck(e.target.value)}
              placeholder="root cause, or the first plausible one?"
            />
          </div>
        </CollapsibleSubsection>

        <CollapsibleSubsection
          title="Danger protocol"
          hint="How agents flag high-stakes actions."
        >
          <div>
            <FieldLabel>Label</FieldLabel>
            <Input
              value={dangerLabel}
              onChange={(e) => setDangerLabel(e.target.value)}
              placeholder="DANGER"
            />
          </div>
          <div>
            <FieldLabel>Format</FieldLabel>
            <Textarea
              value={dangerFormat}
              onChange={(e) => setDangerFormat(e.target.value)}
              placeholder="[what could happen]. [why it matters]."
            />
          </div>
          <div>
            <FieldLabel>Threshold</FieldLabel>
            <p className="mb-2 text-2xs text-tertiary">
              Situations that trigger the danger label.
            </p>
            <StringListEditor
              value={dangerThreshold}
              onChange={setDangerThreshold}
              placeholder="security"
            />
          </div>
        </CollapsibleSubsection>
      </div>

      <SaveButton
        pending={save.isPending}
        success={save.isSuccess}
        onClick={() => save.mutate()}
      />
    </section>
  );
}

// ── Work Style tab ──────────────────────────────────────────────────

// Gate + form, the split `IdentityTab` documents.
function WorkStyleTab() {
  const profile = useQuery({
    queryKey: ONBOARDING_PROFILE_KEY,
    queryFn: getProfile,
    staleTime: 10_000,
  });
  if (!profile.data) {
    return profile.isError ? <ErrorPane error={profile.error} /> : <LoadingPane />;
  }
  return <WorkStyleTabForm profile={profile.data} />;
}

function WorkStyleTabForm({ profile }: { profile: Profile }) {
  const qc = useQueryClient();
  const current = (profile.work_style as WorkStyleSection | undefined) ?? {};

  const [hates, setHates] = useState<string[]>(flattenRuleList(current.hates));
  const [loves, setLoves] = useState<string[]>(flattenRuleList(current.loves));
  const [hoursActive, setHoursActive] = useState<string[]>(
    current.hours?.active ?? [],
  );
  const [hoursBreaks, setHoursBreaks] = useState<string[]>(
    current.hours?.breaks ?? [],
  );
  const [rabbitHoles, setRabbitHoles] = useState(current.rabbit_holes ?? "");
  const [uiApproach, setUiApproach] = useState(
    current.ui_philosophy?.approach ?? "",
  );
  const [uiAutonomy, setUiAutonomy] = useState(
    current.ui_philosophy?.agent_autonomy ?? "",
  );

  // Scalars
  const [venv, setVenv] = useState(current.venv ?? "");
  const [domain, setDomain] = useState(current.domain ?? "");
  const [processNaming, setProcessNaming] = useState(current.process_naming ?? "");
  const [gpuAllocation, setGpuAllocation] = useState(current.gpu_allocation ?? "");
  const [database, setDatabase] = useState(current.database ?? "");
  const [secrets, setSecrets] = useState(current.secrets ?? "");
  // cleanup may arrive as boolean — coerce to string for the text input.
  const [cleanup, setCleanup] = useState(
    typeof current.cleanup === "boolean"
      ? String(current.cleanup)
      : current.cleanup ?? "",
  );
  const [modules, setModules] = useState(current.modules ?? "");

  const save = useMutation({
    mutationFn: async () => {
      const work_style: WorkStyleSection = {
        ...current,
        hates: stripEmpty(hates),
        loves: stripEmpty(loves),
        hours: {
          ...(current.hours ?? {}),
          active: stripEmpty(hoursActive),
          breaks: stripEmpty(hoursBreaks),
        },
        rabbit_holes: rabbitHoles.trim(),
        ui_philosophy: {
          ...(current.ui_philosophy ?? {}),
          approach: uiApproach.trim(),
          agent_autonomy: uiAutonomy.trim(),
        },
        venv: venv.trim(),
        domain: domain.trim(),
        process_naming: processNaming.trim(),
        gpu_allocation: gpuAllocation.trim(),
        database: database.trim(),
        secrets: secrets.trim(),
        cleanup: cleanup.trim(),
        modules: modules.trim(),
      };
      return patchProfile({ work_style });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ONBOARDING_PROFILE_KEY });
      toast.success("Work style saved");
    },
    onError: (err) => {
      toastError("Save failed", err);
    },
  });

  return (
    <section className="space-y-8 max-w-2xl">
      <div>
        <h2 className="text-sm font-semibold text-fg">
          How do you work?
        </h2>
        <p className="mt-1 text-2xs text-tertiary">
          Active hours, loves/hates, and the system conventions every agent
          must follow.
        </p>
      </div>

      {/* Loves + Hates */}
      <div className="space-y-4">
        <SubsectionHeading
          title="Energy"
          hint="What drains you vs what gives energy. Agents steer toward loves, away from hates."
        />

        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          <div>
            <FieldLabel>Hates</FieldLabel>
            <StringListEditor
              value={hates}
              onChange={setHates}
              placeholder="repetition"
            />
          </div>
          <div>
            <FieldLabel>Loves</FieldLabel>
            <StringListEditor
              value={loves}
              onChange={setLoves}
              placeholder="novelty"
            />
          </div>
        </div>
      </div>

      {/* Hours */}
      <div className="space-y-4">
        <SubsectionHeading
          title="Hours"
          hint="When you work. Use HH:MM-HH:MM for active blocks; HH:MM-HH:MM label for breaks."
        />

        <div>
          <FieldLabel>Active</FieldLabel>
          <StringListEditor
            value={hoursActive}
            onChange={setHoursActive}
            placeholder="09:00-12:00"
          />
        </div>

        <div>
          <FieldLabel>Breaks</FieldLabel>
          <StringListEditor
            value={hoursBreaks}
            onChange={setHoursBreaks}
            placeholder="12:00-13:00 lunch"
          />
        </div>
      </div>

      {/* Philosophy */}
      <div className="space-y-4">
        <SubsectionHeading
          title="Philosophy"
          hint="Guardrails agents follow when making aesthetic or depth-of-research decisions."
        />

        <div>
          <FieldLabel>Rabbit holes</FieldLabel>
          <Textarea
            value={rabbitHoles}
            onChange={(e) => setRabbitHoles(e.target.value)}
            placeholder="go deep enough to stay ahead, but not so deep it kills momentum"
          />
        </div>

        <div>
          <FieldLabel>UI approach</FieldLabel>
          <Input
            value={uiApproach}
            onChange={(e) => setUiApproach(e.target.value)}
            placeholder="design-system-first, single source of truth"
          />
        </div>

        <div>
          <FieldLabel>Agent autonomy</FieldLabel>
          <Textarea
            value={uiAutonomy}
            onChange={(e) => setUiAutonomy(e.target.value)}
            placeholder="can make aesthetic decisions via design system, never inline"
          />
        </div>
      </div>

      {/* System config */}
      <div className="space-y-4">
        <SubsectionHeading
          title="System config"
          hint="Machine-level conventions (venv, domain, secrets store, GPU allocator)."
        />

        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          <div>
            <FieldLabel>Venv</FieldLabel>
            {/* Free text is still valid here (a rule like "per-project .venv,
                else …"); Browse fills in one interpreter path. */}
            <PathPicker
              mode="file"
              value={venv}
              onChange={setVenv}
              placeholder="/path/to/.venv/bin/python"
              aria-label="Venv"
            />
          </div>
          <div>
            <FieldLabel>Domain</FieldLabel>
            <Input
              value={domain}
              onChange={(e) => setDomain(e.target.value)}
              placeholder="demo.lan"
            />
          </div>
          <div>
            <FieldLabel>Process naming</FieldLabel>
            <Input
              value={processNaming}
              onChange={(e) => setProcessNaming(e.target.value)}
              placeholder="tm-{name}"
            />
          </div>
          <div>
            <FieldLabel>GPU allocation</FieldLabel>
            <Input
              value={gpuAllocation}
              onChange={(e) => setGpuAllocation(e.target.value)}
              placeholder="gpu-lease"
            />
          </div>
          <div>
            <FieldLabel>Database</FieldLabel>
            <Input
              value={database}
              onChange={(e) => setDatabase(e.target.value)}
              placeholder="local_supabase"
            />
          </div>
          <div>
            <FieldLabel>Secrets</FieldLabel>
            <Input
              value={secrets}
              onChange={(e) => setSecrets(e.target.value)}
              placeholder="tm-keyring"
            />
          </div>
          <div>
            <FieldLabel>Cleanup</FieldLabel>
            <Input
              value={cleanup}
              onChange={(e) => setCleanup(e.target.value)}
              placeholder="true"
            />
          </div>
          <div>
            <FieldLabel>Modules</FieldLabel>
            <Input
              value={modules}
              onChange={(e) => setModules(e.target.value)}
              placeholder="subprocess"
            />
          </div>
        </div>
      </div>

      <SaveButton
        pending={save.isPending}
        success={save.isSuccess}
        onClick={() => save.mutate()}
      />
    </section>
  );
}

// ── Cognitive Style tab ─────────────────────────────────────────────

type CognitiveStyleSection = {
  neurotype?: string[];
  strengths?: string[];
  implications?: string[];
  ocd_tendency?: boolean;
  [key: string]: unknown;
};

// Gate + form, the split `IdentityTab` documents.
function CognitiveStyleTab() {
  const profile = useQuery({
    queryKey: ONBOARDING_PROFILE_KEY,
    queryFn: getProfile,
    staleTime: 10_000,
  });
  if (!profile.data) {
    return profile.isError ? <ErrorPane error={profile.error} /> : <LoadingPane />;
  }
  return <CognitiveStyleTabForm profile={profile.data} />;
}

function CognitiveStyleTabForm({ profile }: { profile: Profile }) {
  const qc = useQueryClient();
  const current =
    (profile.cognitive_style as CognitiveStyleSection | undefined) ?? {};

  const [neurotype, setNeurotype] = useState<string[]>(current.neurotype ?? []);
  const [strengths, setStrengths] = useState<string[]>(
    flattenRuleList(current.strengths),
  );
  const [implications, setImplications] = useState<string[]>(
    flattenRuleList(current.implications),
  );
  const [ocdTendency, setOcdTendency] = useState<boolean>(
    Boolean(current.ocd_tendency),
  );
  const [showOverrides, setShowOverrides] = useState(false);

  // behavioral_overrides lives at top-level of the profile (written by the
  // cognitive-traits questionnaire). Read-only display here — the user re-runs
  // the questionnaire via /onboarding?step=cognitive_style to regenerate it.
  const behavioralOverrides =
    (profile.behavioral_overrides as Record<string, unknown> | undefined) ?? null;

  const save = useMutation({
    mutationFn: async () => {
      const cognitive_style: CognitiveStyleSection = {
        ...current,
        neurotype: stripEmpty(neurotype),
        strengths: stripEmpty(strengths),
        implications: stripEmpty(implications),
        ocd_tendency: ocdTendency,
      };
      return patchProfile({ cognitive_style });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ONBOARDING_PROFILE_KEY });
      toast.success("Cognitive style saved");
    },
    onError: (err) => {
      toastError("Save failed", err);
    },
  });

  return (
    <section className="space-y-8 max-w-2xl">
      <div>
        <h2 className="text-sm font-semibold text-fg">How does your mind work?</h2>
        <p className="mt-1 text-2xs text-tertiary">
          Neurotype, strengths, and implications agents read at bootstrap.
          Behavioral overrides are derived from the cognitive trait
          questionnaire — see below.
        </p>
      </div>

      <div className="space-y-4">
        <SubsectionHeading
          title="Neurotype"
          hint="Labels you identify with (e.g. ADHD, dyslexia). Free-form — no clinical validation."
        />
        <StringListEditor
          value={neurotype}
          onChange={setNeurotype}
          placeholder="e.g. ADHD"
        />
      </div>

      <div className="space-y-4">
        <SubsectionHeading
          title="Strengths"
          hint="Cognitive strengths agents should lean on."
        />
        <StringListEditor
          value={strengths}
          onChange={setStrengths}
          placeholder="rapid pattern recognition across domains"
          multiline
        />
      </div>

      <div className="space-y-4">
        <SubsectionHeading
          title="Implications"
          hint="How these traits translate into agent-facing behavioral rules."
        />
        <StringListEditor
          value={implications}
          onChange={setImplications}
          placeholder="systems thinker — thinks in relations and overall solutions"
          multiline
        />
      </div>

      <div className="space-y-4">
        <SubsectionHeading
          title="OCD tendency"
          hint="When on, agents treat duplication/inconsistency as a higher-cost defect."
        />
        <div className="flex items-center gap-3">
          <Switch
            id="ocd-tendency"
            checked={ocdTendency}
            onCheckedChange={setOcdTendency}
          />
          <label htmlFor="ocd-tendency" className="text-xs text-fg">
            {ocdTendency ? "Enabled" : "Disabled"}
          </label>
        </div>
      </div>

      <SaveButton
        pending={save.isPending}
        success={save.isSuccess}
        onClick={() => save.mutate()}
      />

      {/* Behavioral overrides — read-only */}
      <div className="space-y-3 border-t border-border pt-6">
        <SubsectionHeading
          title="Behavioral overrides"
          hint="Derived from the cognitive trait questionnaire. Don't hand-edit — re-run the questionnaire to regenerate."
        />
        <div className="flex flex-wrap items-center gap-3">
          <Button
            size="sm"
            variant="outline"
            type="button"
            onClick={() => setShowOverrides((v) => !v)}
            disabled={!behavioralOverrides}
          >
            {showOverrides ? "Hide" : "Show"} current overrides
          </Button>
          <Link
            to="/onboarding?step=cognitive_style"
            className="text-2xs text-accent hover:underline"
          >
            Re-run cognitive traits questionnaire →
          </Link>
        </div>
        {!behavioralOverrides && (
          <p className="text-2xs text-tertiary italic">
            No overrides yet — run the cognitive traits questionnaire to
            populate this.
          </p>
        )}
        {showOverrides && behavioralOverrides && (
          <pre className="max-h-80 overflow-auto rounded border border-border bg-surface-elevated p-3 text-2xs text-fg">
            {JSON.stringify(behavioralOverrides, null, 2)}
          </pre>
        )}
      </div>
    </section>
  );
}

// ── Principles tab ──────────────────────────────────────────────────

type Principle = { id: string; name: string; description: string };

// Gate + form, the split `IdentityTab` documents. The gated value here is the
// principles document rather than the profile, which is why the form takes it
// by its own type instead of `Profile`.
function PrinciplesTab() {
  // /api/onboarding/principles returns {available, selected, custom}. It is
  // the single source of truth — we write back through the same endpoint
  // (POST) rather than the generic profile PATCH.
  const principlesQuery = useQuery({
    queryKey: ["onboarding", "principles"],
    queryFn: () => onboardingApi.principles(),
    staleTime: 10_000,
  });
  if (!principlesQuery.data) {
    return principlesQuery.isError ? (
      <ErrorPane error={principlesQuery.error} />
    ) : (
      <LoadingPane />
    );
  }
  return <PrinciplesTabForm doc={principlesQuery.data} />;
}

function PrinciplesTabForm({
  doc,
}: {
  doc: Awaited<ReturnType<typeof onboardingApi.principles>>;
}) {
  const qc = useQueryClient();

  const [selected, setSelected] = useState<string[]>(doc.selected ?? []);
  const [custom, setCustom] = useState<Principle[]>(doc.custom ?? []);

  // Inline custom-principle editor state
  const [customNeed, setCustomNeed] = useState("");
  const [formulating, setFormulating] = useState(false);
  const [customId, setCustomId] = useState("");
  const [customName, setCustomName] = useState("");
  const [customDesc, setCustomDesc] = useState("");

  const save = useMutation({
    mutationFn: async () =>
      onboardingApi.savePrinciples(stripEmpty(selected), custom),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["onboarding", "principles"] });
      qc.invalidateQueries({ queryKey: ONBOARDING_PROFILE_KEY });
      toast.success("Principles saved");
    },
    onError: (err) => {
      toastError("Save failed", err);
    },
  });

  const available: Principle[] = doc.available ?? [];

  // Merged pool: available (built-in) + custom. Look up by id for display.
  const pool: Record<string, Principle> = {};
  for (const p of available) pool[p.id] = p;
  for (const p of custom) pool[p.id] = p;

  const selectedRows = selected
    .map((id) => pool[id])
    .filter((p): p is Principle => p !== undefined);
  const unselected = Object.values(pool).filter((p) => !selected.includes(p.id));

  const toggle = (id: string) => {
    setSelected((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id],
    );
  };
  const moveUp = (idx: number) => {
    if (idx <= 0) return;
    const next = selected.slice();
    const a = next[idx - 1] ?? "";
    const b = next[idx] ?? "";
    next[idx - 1] = b;
    next[idx] = a;
    setSelected(next);
  };
  const moveDown = (idx: number) => {
    if (idx >= selected.length - 1) return;
    const next = selected.slice();
    const a = next[idx] ?? "";
    const b = next[idx + 1] ?? "";
    next[idx] = b;
    next[idx + 1] = a;
    setSelected(next);
  };
  const removeSelected = (idx: number) => {
    setSelected(selected.filter((_, i) => i !== idx));
  };

  const slugify = (s: string): string =>
    s
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 40);

  const addCustomManual = () => {
    const id = customId.trim() || `C-${slugify(customName)}`;
    const name = customName.trim();
    const description = customDesc.trim();
    if (!id || !name || !description) {
      toast.error("Custom principle needs id, name, and description");
      return;
    }
    if (pool[id]) {
      toast.error(`Principle id "${id}" already exists`);
      return;
    }
    setCustom([...custom, { id, name, description }]);
    setSelected([...selected, id]);
    setCustomId("");
    setCustomName("");
    setCustomDesc("");
  };

  const formulateFromNeed = async () => {
    const need = customNeed.trim();
    if (need.length < 3) {
      toast.error("Describe the need in at least a few words");
      return;
    }
    setFormulating(true);
    try {
      const p = await onboardingApi.formulatePrinciple(need);
      const finalId = pool[p.id]
        ? `${p.id}-${Math.random().toString(36).slice(2, 6)}`
        : p.id;
      const next: Principle = { ...p, id: finalId };
      setCustom([...custom, next]);
      setSelected([...selected, next.id]);
      setCustomNeed("");
    } catch (err) {
      toastError("Formulate failed", err);
    } finally {
      setFormulating(false);
    }
  };

  const removeCustom = (id: string) => {
    setCustom(custom.filter((p) => p.id !== id));
    setSelected(selected.filter((x) => x !== id));
  };

  return (
    <section className="space-y-8 max-w-3xl">
      <div>
        <h2 className="text-sm font-semibold text-fg">
          What matters to you?
        </h2>
        <p className="mt-1 text-2xs text-tertiary">
          These principles guide how agents make decisions on your behalf.
          Selected principles appear in the behavioral contract; order sets
          priority (highest first).
        </p>
      </div>

      <div className="grid grid-cols-1 gap-6 md:grid-cols-2">
        {/* Available column */}
        <div className="space-y-3">
          <SubsectionHeading
            title="Available"
            hint="Built-in + custom principles not currently selected."
          />
          {unselected.length === 0 && (
            <p className="text-2xs text-tertiary italic">
              Everything is selected.
            </p>
          )}
          <ul className="space-y-1.5">
            {unselected.map((p) => (
              <li
                key={p.id}
                className="flex items-start gap-2 rounded border border-border bg-surface px-3 py-2"
              >
                <div className="flex-1 min-w-0">
                  <div className="text-2xs font-semibold text-fg" title={p.id}>
                    {p.name}
                  </div>
                  <div className="mt-0.5 text-2xs text-tertiary">
                    {p.description}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => toggle(p.id)}
                  aria-label={`Select ${p.id}`}
                  className="shrink-0 rounded border border-border p-1 text-tertiary hover:border-accent hover:text-accent"
                >
                  <Plus className="h-3.5 w-3.5" />
                </button>
              </li>
            ))}
          </ul>
        </div>

        {/* Selected column */}
        <div className="space-y-3">
          <SubsectionHeading
            title="Selected"
            hint="Order = priority. Top is highest."
          />
          {selectedRows.length === 0 && (
            <p className="text-2xs text-tertiary italic">
              None selected yet — pick from the Available column.
            </p>
          )}
          <ol className="space-y-1.5">
            {selectedRows.map((p, idx) => (
              <li
                key={p.id}
                className="flex items-start gap-2 rounded border border-border bg-accent-subtle px-3 py-2"
              >
                <span className="mt-0.5 w-5 shrink-0 text-2xs font-bold text-accent">
                  {idx + 1}.
                </span>
                <div className="flex-1 min-w-0">
                  <div className="text-2xs font-semibold text-fg" title={p.id}>
                    {p.name}
                  </div>
                  <div className="mt-0.5 text-2xs text-tertiary">
                    {p.description}
                  </div>
                </div>
                <div className="flex shrink-0 items-center">
                  <button
                    type="button"
                    onClick={() => moveUp(idx)}
                    disabled={idx === 0}
                    aria-label="Move up"
                    className="p-1 text-tertiary hover:text-fg disabled:text-fg-disabled"
                  >
                    <ArrowUp className="h-3.5 w-3.5" />
                  </button>
                  <button
                    type="button"
                    onClick={() => moveDown(idx)}
                    disabled={idx === selectedRows.length - 1}
                    aria-label="Move down"
                    className="p-1 text-tertiary hover:text-fg disabled:text-fg-disabled"
                  >
                    <ArrowDown className="h-3.5 w-3.5" />
                  </button>
                  <button
                    type="button"
                    onClick={() => removeSelected(idx)}
                    aria-label="Remove"
                    className="p-1 text-tertiary hover:text-error"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>
              </li>
            ))}
          </ol>
        </div>
      </div>

      {/* Custom principles list (for removing custom ones entirely) */}
      {custom.length > 0 && (
        <div className="space-y-3">
          <SubsectionHeading
            title="Your custom principles"
            hint="Remove entirely from the custom pool (unselecting above only hides them)."
          />
          <ul className="space-y-1.5">
            {custom.map((p) => (
              <li
                key={p.id}
                className="flex items-start gap-2 rounded border border-border bg-surface-elevated px-3 py-2"
              >
                <div className="flex-1 min-w-0">
                  <div className="text-2xs font-semibold text-fg">
                    {p.id}: {p.name}
                  </div>
                  <div className="mt-0.5 text-2xs text-tertiary">
                    {p.description}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => removeCustom(p.id)}
                  aria-label={`Delete ${p.id}`}
                  className="shrink-0 p-1 text-tertiary hover:text-error"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Add custom principle */}
      <div className="space-y-4 rounded border border-border bg-surface-elevated p-4">
        <SubsectionHeading
          title="Add a custom principle"
          hint="Either describe a need and let an LLM formulate it, or enter all three fields yourself."
        />

        {/* LLM formulation */}
        <div className="space-y-2">
          <FieldLabel>Need → formulate with LLM</FieldLabel>
          <div className="flex items-start gap-2">
            <Textarea
              value={customNeed}
              onChange={(e) => setCustomNeed(e.target.value)}
              placeholder="I want agents to always verify claims with citations before asserting"
              className="min-h-16"
            />
            <Button
              size="sm"
              type="button"
              onClick={formulateFromNeed}
              disabled={formulating || customNeed.trim().length < 3}
            >
              {formulating ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Sparkles className="h-3.5 w-3.5" />
              )}
              Formulate
            </Button>
          </div>
        </div>

        {/* Manual entry */}
        <div className="space-y-2 border-t border-border pt-3">
          <FieldLabel>Or enter manually</FieldLabel>
          <div className="grid grid-cols-1 gap-2 md:grid-cols-[1fr_2fr]">
            <Input
              value={customId}
              onChange={(e) => setCustomId(e.target.value)}
              placeholder="id (auto from name)"
            />
            <Input
              value={customName}
              onChange={(e) => setCustomName(e.target.value)}
              placeholder="short name (e.g. CITE-FIRST)"
            />
          </div>
          <Textarea
            value={customDesc}
            onChange={(e) => setCustomDesc(e.target.value)}
            placeholder="One-sentence description of the principle."
          />
          <Button
            size="sm"
            type="button"
            variant="outline"
            onClick={addCustomManual}
            disabled={!customName.trim() || !customDesc.trim()}
          >
            <Plus className="h-3.5 w-3.5" />
            Add principle
          </Button>
        </div>
      </div>

      <SaveButton
        pending={save.isPending}
        success={save.isSuccess}
        onClick={() => save.mutate()}
      />
    </section>
  );
}

// ── Boundaries tab ──────────────────────────────────────────────────

type BoundariesSection = {
  ok_autonomous?: string[];
  never_without_asking?: string[];
  interruption_policy?: string;
  [key: string]: unknown;
};

// Gate + form, the split `IdentityTab` documents.
function BoundariesTab() {
  const profile = useQuery({
    queryKey: ONBOARDING_PROFILE_KEY,
    queryFn: getProfile,
    staleTime: 10_000,
  });
  if (!profile.data) {
    return profile.isError ? <ErrorPane error={profile.error} /> : <LoadingPane />;
  }
  return <BoundariesTabForm profile={profile.data} />;
}

function BoundariesTabForm({ profile }: { profile: Profile }) {
  const qc = useQueryClient();
  const current = (profile.boundaries as BoundariesSection | undefined) ?? {};

  const [okAutonomous, setOkAutonomous] = useState<string[]>(
    current.ok_autonomous ?? [],
  );
  const [neverWithoutAsking, setNeverWithoutAsking] = useState<string[]>(
    current.never_without_asking ?? [],
  );
  const [interruptionPolicy, setInterruptionPolicy] = useState(
    current.interruption_policy ?? "",
  );

  const save = useMutation({
    mutationFn: async () => {
      const boundaries: BoundariesSection = {
        ...current,
        ok_autonomous: stripEmpty(okAutonomous),
        never_without_asking: stripEmpty(neverWithoutAsking),
        interruption_policy: interruptionPolicy.trim(),
      };
      return patchProfile({ boundaries });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ONBOARDING_PROFILE_KEY });
      toast.success("Boundaries saved");
    },
    onError: (err) => {
      toastError("Save failed", err);
    },
  });

  return (
    <section className="space-y-8 max-w-3xl">
      <div>
        <h2 className="text-sm font-semibold text-fg">
          What can agents do without asking?
        </h2>
        <p className="mt-1 text-2xs text-tertiary">
          Pre-approved actions on the left, actions that always require your
          explicit OK on the right. Interruption policy below covers ambiguous
          cases.
        </p>
      </div>

      {/* CAN / MUST-ASK 2-col grid */}
      <div className="grid grid-cols-1 gap-6 md:grid-cols-2">
        <div className="space-y-2">
          <SubsectionHeading
            title="CAN — autonomous"
            hint="Pre-approved. Agents do these without stopping."
          />
          <StringListEditor
            value={okAutonomous}
            onChange={setOkAutonomous}
            placeholder="spend money if budget clear"
            multiline
          />
        </div>

        <div className="space-y-2">
          <SubsectionHeading
            title="MUST ASK — require approval"
            hint="Always stop and confirm — even if the task would be faster otherwise."
          />
          <StringListEditor
            value={neverWithoutAsking}
            onChange={setNeverWithoutAsking}
            placeholder="delete files"
            multiline
          />
        </div>
      </div>

      {/* Interruption policy full-width */}
      <div className="space-y-2">
        <SubsectionHeading
          title="Interruption policy"
          hint="When should agents interrupt you vs fix silently and log it? One prose rule."
        />
        <Textarea
          value={interruptionPolicy}
          onChange={(e) => setInterruptionPolicy(e.target.value)}
          placeholder="interrupt only if you need my decision. otherwise fix it and log it."
          className="min-h-20"
        />
      </div>

      <SaveButton
        pending={save.isPending}
        success={save.isSuccess}
        onClick={() => save.mutate()}
      />
    </section>
  );
}

// ── Decision Style tab ──────────────────────────────────────────────

type DecisionStyleSection = {
  build_vs_buy?: string;
  key_principles?: string[];
  research_first?: boolean;
  risk_tolerance?: string;
  speed_vs_quality?: string;
  evidence_over_assumptions?: boolean;
  [key: string]: unknown;
};

// Gate + form, the split `IdentityTab` documents.
function DecisionStyleTab({
  onGotoPrinciples,
}: {
  onGotoPrinciples: () => void;
}) {
  const profile = useQuery({
    queryKey: ONBOARDING_PROFILE_KEY,
    queryFn: getProfile,
    staleTime: 10_000,
  });
  if (!profile.data) {
    return profile.isError ? <ErrorPane error={profile.error} /> : <LoadingPane />;
  }
  return (
    <DecisionStyleTabForm
      profile={profile.data}
      onGotoPrinciples={onGotoPrinciples}
    />
  );
}

function DecisionStyleTabForm({
  profile,
  onGotoPrinciples,
}: {
  profile: Profile;
  onGotoPrinciples: () => void;
}) {
  const qc = useQueryClient();
  const current =
    (profile.decision_style as DecisionStyleSection | undefined) ?? {};

  const [buildVsBuy, setBuildVsBuy] = useState<string>(
    current.build_vs_buy ?? "balanced",
  );
  const [riskTolerance, setRiskTolerance] = useState<string>(
    current.risk_tolerance ?? "moderate",
  );
  const [speedVsQuality, setSpeedVsQuality] = useState<string>(
    current.speed_vs_quality ?? "systematic",
  );
  const [researchFirst, setResearchFirst] = useState<boolean>(
    Boolean(current.research_first ?? true),
  );
  const [evidenceOverAssumptions, setEvidenceOverAssumptions] = useState<boolean>(
    Boolean(current.evidence_over_assumptions ?? true),
  );

  /* READ-ONLY MIRROR OF THE PRINCIPLES TAB, and it is no longer STATE.
     It was a `useState` the seeding effect filled, which bought nothing: these
     chips are never edited here (the save below deliberately writes
     `current.key_principles` rather than anything local), so holding a copy
     only meant the list could go stale against the server it is displaying.
     Derived during render, it follows the query. */
  const keyPrinciples: string[] = current.key_principles ?? [];

  const save = useMutation({
    mutationFn: async () => {
      const decision_style: DecisionStyleSection = {
        ...current,
        build_vs_buy: buildVsBuy,
        risk_tolerance: riskTolerance,
        speed_vs_quality: speedVsQuality,
        research_first: researchFirst,
        evidence_over_assumptions: evidenceOverAssumptions,
        // key_principles is authored via Principles tab — preserve what's
        // on the server rather than anything this form holds.
        key_principles: keyPrinciples,
      };
      return patchProfile({ decision_style });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ONBOARDING_PROFILE_KEY });
      toast.success("Decision style saved");
    },
    onError: (err) => {
      toastError("Save failed", err);
    },
  });

  return (
    <section className="space-y-8 max-w-2xl">
      <div>
        <h2 className="text-sm font-semibold text-fg">
          How do you make decisions?
        </h2>
        <p className="mt-1 text-2xs text-tertiary">
          Agents use these defaults when choosing between alternatives
          (build-vs-buy, speed-vs-quality) and when weighing risk.
        </p>
      </div>

      {/* Tradeoff dropdowns */}
      <div className="space-y-4">
        <SubsectionHeading
          title="Tradeoffs"
          hint="Defaults for the three big axes. Override per-task when needed."
        />

        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          <div>
            <FieldLabel>Build vs buy</FieldLabel>
            <Select value={buildVsBuy} onValueChange={setBuildVsBuy}>
              <SelectTrigger>
                <SelectValue placeholder="Select" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="build">build</SelectItem>
                <SelectItem value="buy">buy</SelectItem>
                <SelectItem value="balanced">balanced</SelectItem>
              </SelectContent>
            </Select>
          </div>

          <div>
            <FieldLabel>Risk tolerance</FieldLabel>
            <Select value={riskTolerance} onValueChange={setRiskTolerance}>
              <SelectTrigger>
                <SelectValue placeholder="Select" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="low">low</SelectItem>
                <SelectItem value="moderate">moderate</SelectItem>
                <SelectItem value="high">high</SelectItem>
              </SelectContent>
            </Select>
          </div>

          <div>
            <FieldLabel>Speed vs quality</FieldLabel>
            <Select value={speedVsQuality} onValueChange={setSpeedVsQuality}>
              <SelectTrigger>
                <SelectValue placeholder="Select" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="speed">speed</SelectItem>
                <SelectItem value="systematic">systematic</SelectItem>
                <SelectItem value="quality">quality</SelectItem>
              </SelectContent>
            </Select>
          </div>
        </div>
      </div>

      {/* Bool toggles */}
      <div className="space-y-4">
        <SubsectionHeading
          title="Defaults"
          hint="On-by-default behaviors agents apply unless you override."
        />

        <div className="flex items-center gap-3">
          <Switch
            id="research-first"
            checked={researchFirst}
            onCheckedChange={setResearchFirst}
          />
          <label htmlFor="research-first" className="text-xs text-fg">
            Research first — investigate before acting on non-trivial changes
          </label>
        </div>

        <div className="flex items-center gap-3">
          <Switch
            id="evidence-over-assumptions"
            checked={evidenceOverAssumptions}
            onCheckedChange={setEvidenceOverAssumptions}
          />
          <label
            htmlFor="evidence-over-assumptions"
            className="text-xs text-fg"
          >
            Evidence over assumptions — cite sources, verify claims
          </label>
        </div>
      </div>

      {/* Key principles (read-only chips) */}
      <div className="space-y-3">
        <SubsectionHeading
          title="Key principles"
          hint="IDs of the principles that govern decisions. Edit in the Principles tab — this view is read-only."
        />
        {keyPrinciples.length === 0 ? (
          <p className="text-2xs text-tertiary italic">
            No principles selected yet.
          </p>
        ) : (
          <div className="flex flex-wrap gap-1.5">
            {keyPrinciples.map((id) => (
              <span
                key={id}
                className="rounded border border-border bg-accent-subtle px-2 py-0.5 text-2xs font-semibold text-accent"
              >
                {id}
              </span>
            ))}
          </div>
        )}
        <Button
          size="sm"
          variant="outline"
          type="button"
          onClick={onGotoPrinciples}
        >
          Edit in Principles tab
        </Button>
      </div>

      <SaveButton
        pending={save.isPending}
        success={save.isSuccess}
        onClick={() => save.mutate()}
      />
    </section>
  );
}

// ── Expertise tab ───────────────────────────────────────────────────

type ExpertiseSection = {
  strong?: string[];
  working?: string[];
  [key: string]: unknown;
};

type ExpertiseExtract = {
  strong: string[];
  working: string[];
};

// Normalizes the extractor response (`{expertise: {strong, working}}`) into
// a flat shape we can render + merge/replace with.
function extractExpertise(raw: Record<string, unknown>): ExpertiseExtract {
  const exp = (raw.expertise as Record<string, unknown> | undefined) ?? {};
  const strong = Array.isArray(exp.strong)
    ? (exp.strong as unknown[]).filter((x): x is string => typeof x === "string")
    : [];
  const working = Array.isArray(exp.working)
    ? (exp.working as unknown[]).filter((x): x is string => typeof x === "string")
    : [];
  return { strong, working };
}

function unionUnique(a: string[], b: string[]): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const item of [...a, ...b]) {
    const trimmed = item.trim();
    if (!trimmed) continue;
    const key = trimmed.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(trimmed);
  }
  return out;
}

// Gate + form, the split `IdentityTab` documents.
function ExpertiseTab() {
  const profile = useQuery({
    queryKey: ONBOARDING_PROFILE_KEY,
    queryFn: getProfile,
    staleTime: 10_000,
  });
  if (!profile.data) {
    return profile.isError ? <ErrorPane error={profile.error} /> : <LoadingPane />;
  }
  return <ExpertiseTabForm profile={profile.data} />;
}

function ExpertiseTabForm({ profile }: { profile: Profile }) {
  const qc = useQueryClient();
  const current = (profile.expertise as ExpertiseSection | undefined) ?? {};

  const [strong, setStrong] = useState<string[]>(current.strong ?? []);
  const [working, setWorking] = useState<string[]>(current.working ?? []);

  const save = useMutation({
    mutationFn: async (override?: ExpertiseExtract) => {
      const next: ExpertiseSection = {
        ...current,
        strong: stripEmpty(override?.strong ?? strong),
        working: stripEmpty(override?.working ?? working),
      };
      return patchProfile({ expertise: next });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ONBOARDING_PROFILE_KEY });
      toast.success("Expertise saved");
    },
    onError: (err) => {
      toastError("Save failed", err);
    },
  });

  // Replace = overwrite strong+working with extracted, then save
  const replaceWithExtract = async (extract: ExpertiseExtract) => {
    const next: ExpertiseExtract = {
      strong: stripEmpty(extract.strong),
      working: stripEmpty(extract.working),
    };
    setStrong(next.strong);
    setWorking(next.working);
    await save.mutateAsync(next);
  };

  // Merge = dedup union with current
  const mergeWithExtract = async (extract: ExpertiseExtract) => {
    const next: ExpertiseExtract = {
      strong: unionUnique(strong, extract.strong),
      working: unionUnique(working, extract.working),
    };
    setStrong(next.strong);
    setWorking(next.working);
    await save.mutateAsync(next);
  };

  return (
    <section className="space-y-8 max-w-3xl">
      <div>
        <h2 className="text-sm font-semibold text-fg">
          What are you expert in?
        </h2>
        <p className="mt-1 text-2xs text-tertiary">
          <strong>Strong</strong> = deep-skill domains agents should defer to
          you on. <strong>Working</strong> = active-learning domains where
          agents should teach / help you grow. Import from LinkedIn / GitHub /
          URLs below to backfill fast.
        </p>
      </div>

      {/* Direct editing */}
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <div>
          <FieldLabel>Strong domains</FieldLabel>
          <StringListEditor
            value={strong}
            onChange={setStrong}
            placeholder="system architecture"
          />
        </div>
        <div>
          <FieldLabel>Working domains</FieldLabel>
          <StringListEditor
            value={working}
            onChange={setWorking}
            placeholder="prompt engineering"
          />
        </div>
      </div>

      <SaveButton
        pending={save.isPending}
        success={save.isSuccess}
        onClick={() => save.mutate(undefined)}
      />

      {/* Import from sources */}
      <div className="space-y-4 border-t border-border pt-6">
        <SubsectionHeading
          title="Import from sources"
          hint="Scrape LinkedIn / GitHub / URLs, preview what the extractor inferred, then Replace or Merge into your expertise."
        />

        <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
          <LinkedInCard
            onReplace={replaceWithExtract}
            onMerge={mergeWithExtract}
          />
          <GitHubCard
            onReplace={replaceWithExtract}
            onMerge={mergeWithExtract}
          />
          <UrlCard
            onReplace={replaceWithExtract}
            onMerge={mergeWithExtract}
          />
        </div>
      </div>
    </section>
  );
}

// ── Import cards ────────────────────────────────────────────────────

function ImportCard({
  title,
  icon,
  children,
}: {
  title: string;
  icon: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-col gap-3 rounded border border-border bg-surface-elevated p-4">
      <div className="flex items-center gap-2">
        <span className="text-tertiary">{icon}</span>
        <h4 className="text-xs font-semibold text-fg">{title}</h4>
      </div>
      {children}
    </div>
  );
}

function ExtractPreview({
  extract,
  onReplace,
  onMerge,
  pending,
}: {
  extract: ExpertiseExtract;
  onReplace: () => void;
  onMerge: () => void;
  pending: boolean;
}) {
  const empty = extract.strong.length === 0 && extract.working.length === 0;
  return (
    <div className="space-y-2 border-t border-border pt-2">
      <FieldLabel>Extracted</FieldLabel>
      {empty ? (
        <p className="text-2xs text-tertiary italic">
          Nothing inferred. Try another source.
        </p>
      ) : (
        <pre className="max-h-40 overflow-auto rounded border border-border bg-surface p-2 text-2xs text-fg">
          {JSON.stringify(extract, null, 2)}
        </pre>
      )}
      <div className="flex flex-wrap gap-2 pt-1">
        <Button
          size="sm"
          type="button"
          onClick={onReplace}
          disabled={pending || empty}
        >
          {pending ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : null}
          Replace
        </Button>
        <Button
          size="sm"
          variant="outline"
          type="button"
          onClick={onMerge}
          disabled={pending || empty}
        >
          Merge
        </Button>
      </div>
    </div>
  );
}

function LinkedInCard({
  onReplace,
  onMerge,
}: {
  onReplace: (x: ExpertiseExtract) => Promise<void>;
  onMerge: (x: ExpertiseExtract) => Promise<void>;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [extracting, setExtracting] = useState(false);
  const [applying, setApplying] = useState(false);
  const [extract, setExtract] = useState<ExpertiseExtract | null>(null);

  const upload = async () => {
    if (!file) return;
    setExtracting(true);
    setExtract(null);
    try {
      const raw = await onboardingApi.extractLinkedIn(file);
      setExtract(extractExpertise(raw));
    } catch (err) {
      toastError("LinkedIn extraction failed", err);
    } finally {
      setExtracting(false);
    }
  };

  const apply = async (fn: (x: ExpertiseExtract) => Promise<void>) => {
    if (!extract) return;
    setApplying(true);
    try {
      await fn(extract);
    } finally {
      setApplying(false);
    }
  };

  return (
    <ImportCard title="LinkedIn PDF" icon={<Upload className="h-3.5 w-3.5" />}>
      <p className="text-2xs text-tertiary">
        Export your profile as PDF from LinkedIn → More → Save to PDF, then
        upload it here.
      </p>
      <Input
        type="file"
        accept=".pdf,application/pdf"
        onChange={(e) => {
          const f = e.target.files?.[0] ?? null;
          setFile(f);
          setExtract(null);
        }}
      />
      <Button
        size="sm"
        type="button"
        onClick={upload}
        disabled={!file || extracting}
      >
        {extracting ? (
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
        ) : (
          <Upload className="h-3.5 w-3.5" />
        )}
        Extract
      </Button>
      {extract && (
        <ExtractPreview
          extract={extract}
          onReplace={() => apply(onReplace)}
          onMerge={() => apply(onMerge)}
          pending={applying}
        />
      )}
    </ImportCard>
  );
}

function GitHubCard({
  onReplace,
  onMerge,
}: {
  onReplace: (x: ExpertiseExtract) => Promise<void>;
  onMerge: (x: ExpertiseExtract) => Promise<void>;
}) {
  const [handle, setHandle] = useState("");
  const [fetching, setFetching] = useState(false);
  const [applying, setApplying] = useState(false);
  const [extract, setExtract] = useState<ExpertiseExtract | null>(null);

  const fetchProfile = async () => {
    const h = handle.trim();
    if (!h) return;
    setFetching(true);
    setExtract(null);
    try {
      const raw = await onboardingApi.extractGitHub(h);
      setExtract(extractExpertise(raw));
    } catch (err) {
      toastError("GitHub extraction failed", err);
    } finally {
      setFetching(false);
    }
  };

  const apply = async (fn: (x: ExpertiseExtract) => Promise<void>) => {
    if (!extract) return;
    setApplying(true);
    try {
      await fn(extract);
    } finally {
      setApplying(false);
    }
  };

  return (
    <ImportCard title="GitHub" icon={<Github className="h-3.5 w-3.5" />}>
      <p className="text-2xs text-tertiary">
        Public profile only. Fetches your user info, top languages, and recent
        repo topics, then the LLM infers expertise.
      </p>
      <div>
        <FieldLabel>Username</FieldLabel>
        <Input
          value={handle}
          onChange={(e) => setHandle(e.target.value)}
          placeholder="octocat"
        />
      </div>
      <Button
        size="sm"
        type="button"
        onClick={fetchProfile}
        disabled={!handle.trim() || fetching}
      >
        {fetching ? (
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
        ) : (
          <Github className="h-3.5 w-3.5" />
        )}
        Fetch
      </Button>
      {extract && (
        <ExtractPreview
          extract={extract}
          onReplace={() => apply(onReplace)}
          onMerge={() => apply(onMerge)}
          pending={applying}
        />
      )}
    </ImportCard>
  );
}

function UrlCard({
  onReplace,
  onMerge,
}: {
  onReplace: (x: ExpertiseExtract) => Promise<void>;
  onMerge: (x: ExpertiseExtract) => Promise<void>;
}) {
  const [urls, setUrls] = useState<string[]>([""]);
  const [scraping, setScraping] = useState(false);
  const [applying, setApplying] = useState(false);
  const [extract, setExtract] = useState<ExpertiseExtract | null>(null);

  const scrape = async () => {
    const cleaned = stripEmpty(urls).slice(0, 6);
    if (cleaned.length === 0) return;
    setScraping(true);
    setExtract(null);
    try {
      // Backend takes one URL per call; fan out then merge via /sources/merge
      // for N>1. Each call times out at 20s server-side.
      const extracts: Record<string, unknown>[] = [];
      for (const url of cleaned) {
        try {
          const raw = await onboardingApi.extractUrl(url);
          extracts.push(raw);
        } catch (err) {
          toastError(`Scrape failed: ${url}`, err);
        }
      }
      if (extracts.length === 0) {
        return;
      }
      const merged =
        extracts.length === 1
          ? extracts[0]!
          : await onboardingApi.mergeSources(extracts);
      setExtract(extractExpertise(merged));
    } finally {
      setScraping(false);
    }
  };

  const apply = async (fn: (x: ExpertiseExtract) => Promise<void>) => {
    if (!extract) return;
    setApplying(true);
    try {
      await fn(extract);
    } finally {
      setApplying(false);
    }
  };

  return (
    <ImportCard title="URL scrape" icon={<LinkIcon className="h-3.5 w-3.5" />}>
      <p className="text-2xs text-tertiary">
        Up to 6 public URLs (blog, portfolio, about page). Each is fetched and
        sent to the LLM extractor; results are merged.
      </p>
      <StringListEditor
        value={urls}
        onChange={(next) => setUrls(next.slice(0, 6))}
        placeholder="https://example.com/about"
      />
      <Button
        size="sm"
        type="button"
        onClick={scrape}
        disabled={scraping || stripEmpty(urls).length === 0}
      >
        {scraping ? (
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
        ) : (
          <LinkIcon className="h-3.5 w-3.5" />
        )}
        Scrape
      </Button>
      {extract && (
        <ExtractPreview
          extract={extract}
          onReplace={() => apply(onReplace)}
          onMerge={() => apply(onMerge)}
          pending={applying}
        />
      )}
    </ImportCard>
  );
}

// ── Design tab ──────────────────────────────────────────────────────
//
// THIS TAB CHOOSES. IT DOES NOT AUTHOR — the charter's rule, applied on
// 2026-09-06 to the one screen that had never got it. A design system is
// created, edited, forked, scanned from a website and deleted in ONE place,
// DESIGN (/ds-engine-codex), and okuro-ds is duplicated rather than adjusted.
// It read `/design-engine` until wave 6 deleted that page; the rule did not
// change, only which surface it names.
//
// Four controls left with that ruling and each was untrue in its own way:
//   Active brand      — wrote design.brand; measured, nothing has read that key
//                       since v0 went. Dead, and its hint claimed it overrode
//                       the preset.
//   Accent picker     — worked, but it was the single exception to "okuro-ds is
//                       not editable", and silently inert on every other kit.
//   Token overrides   — "applied on next page reload" was false for every name
//                       but three; the two that still matter have their own
//                       control below (the pulse outline).
//   Scrape a design   — forks a kit from a website. Real, and authoring: it now
//                       lives on DESIGN beside Duplicate.
//
// What is left is the choice, the preview of what that choice paints, and the
// two pulse knobs, which are a canvas preference rather than a design token.
//
// Persistence flows through PATCH /api/onboarding/profile. ProfilePatch
// uses extra="allow" (orchestrator/api/onboarding.py:139) so the `design`
// section round-trips end-to-end without an explicit field declaration.

/**
 * Gate + form, the split `IdentityTab` documents — with TWO gated queries,
 * because the one value this tab seeds is resolved from both.
 *
 * The seeding effect here already refused to run until `profile` AND the
 * resolved kit had both landed (`if (!profile.data || !activeQuery.data)
 * return;`), so the dependency is not new. What is new is that it is now
 * VISIBLE: before, a kit query that never answered left the picker sitting on
 * Radix's placeholder with no way to tell a slow answer from a failed one —
 * the exact symptom `activeQuery`'s own comment was written about. The gate
 * shows the spinner while it is in flight and the error pane if it fails.
 */
function DesignTab() {
  const profile = useQuery({
    queryKey: ONBOARDING_PROFILE_KEY,
    queryFn: getProfile,
    staleTime: 10_000,
  });
  /**
   * WHICH SYSTEM IS ACTIVE, ASKED OF THE LAYER THAT ANSWERS IT.
   *
   * This asked `/api/design/active`, which reports the v0 PROFILE store — a
   * different layer, and one the engine reads only as a legacy fallback.
   * Measured: it returns `architecture-noir` while the picker's options are
   * KITS, so the select's value was never among its items and Radix rendered
   * the placeholder. The control could not show the running system even when
   * one was chosen.
   *
   * `/api/design-engine/kits` now carries `active`, resolved by the same
   * `_active_kit_id` that `/engine.css` uses — so the picker and the renderer
   * cannot disagree. `design.brand` is still read from the profile: it feeds a
   * different control below.
   */
  const activeQuery = useQuery({
    queryKey: ["design", "active"],
    queryFn: () => api<{ active: string }>("/api/design-engine/kits"),
    staleTime: 5_000,
  });
  if (!profile.data || !activeQuery.data) {
    const failure = profile.error ?? activeQuery.error;
    return failure ? <ErrorPane error={failure} /> : <LoadingPane />;
  }
  return (
    <DesignTabForm profile={profile.data} active={activeQuery.data.active} />
  );
}

function DesignTabForm({
  profile,
  active,
}: {
  profile: Profile;
  active: string;
}) {
  const qc = useQueryClient();

  // THE LIST IS KITS. This listed v0 design profiles, which is the store that
  // is being retired — and the preset picker it feeds was already measured
  // INERT for the app's appearance, because /engine.css never read a v0
  // profile. Listing kits makes the control name things that actually exist in
  // the one design-system module.
  const profilesQuery = useQuery({
    queryKey: ["design", "profiles"],
    queryFn: async () => {
      const res = await api<{
        kits: Array<{
          id: string;
          origin?: string;
          flags?: Flag[];
          signals?: Record<string, SignalInk>;
        }>;
      }>("/api/design-engine/kits");
      return res.kits.map((k) => ({
        id: k.id,
        name: k.id,
        description: k.origin === "package" ? "shipped" : "your kit",
        // THE ENGINE'S OWN FINDINGS, CARRIED TO THE SCREEN THAT CHOOSES.
        // `_kit_rows` lints each row; dropping the field here is how they
        // stayed invisible while sitting in the payload. Left `undefined`
        // rather than defaulted to `[]` — see `FlaggedKit.flags`.
        flags: k.flags,
        // AND THE CANDIDATES BEHIND A SIGNAL FINDING. A contrast flag on a
        // signal reports the reading of the ink an author SELECTED, out of the
        // two rule 13 allows; the pair is what stops the number reading as a
        // broken kit. Same omission, one field over.
        signals: k.signals,
      }));
    },
    staleTime: 5_000,
  });
  const design = (profile.design as DesignSection | undefined) ?? {};
  // The kit the engine RESOLVED wins over the raw profile key: a stored
  // `design.kit` naming a system that no longer exists falls back to okuro's
  // own, and the picker has to show what is painting rather than what was
  // last written.
  const [selectedPreset, setSelectedPreset] = useState<string>(
    active || design.kit || "",
  );

  const pulse = readPulseOutlineOverride(profile);

  return (
    <section className="space-y-8 max-w-3xl">
      <div>
        <h2 className="text-sm font-semibold text-fg">Design &amp; visual identity</h2>
        <p className="mt-1 text-2xs text-tertiary">
          Choose which design system paints okuro. To make your own, duplicate
          one on the Design Engine page and edit it there — okuro's own system
          ships fixed.
        </p>
      </div>

      <DesignPresetSection
        profiles={profilesQuery.data ?? []}
        selected={selectedPreset}
        /* THE SELECT MOVES, THE SHEET DOES NOT — not yet. This also called
           `reloadEngineSheet`, which re-fetches `/engine.css`; that fetch
           raced the PATCH below and usually won, so the server answered with
           the OLD kit and the app only re-themed on the next full reload.
           Measured: picking a second system turned the whole UI yellow — but
           not until F5. Persist first, re-fetch second. */
        onSelect={(id) => setSelectedPreset(id)}
        onPersist={async (id) => {
          // ONE WRITER, THREE CALLERS. The PATCH + `reloadEngineSheet` pair
          // that used to live inline here is `lib/active-kit.ts`; the Design
          // Engine's "Set as active" and its leave-prompt call the same
          // function, so a change to what "set as default" means cannot reach
          // one surface and miss two. See that module's header.
          await setActiveKit(id);
          qc.invalidateQueries({ queryKey: ONBOARDING_PROFILE_KEY });
          qc.invalidateQueries({ queryKey: ["design", "active"] });
        }}
        refetchProfiles={() => profilesQuery.refetch()}
      />

      {/* THE `key` IS WHAT REPLACED THE SECTION'S RE-SEEDING EFFECT, and React's
          docs name it for exactly this: "resetting all state when a prop
          changes". The section seeds its two knobs from `current` at mount and
          then owns them while the user drags, so when the SERVER's values move
          — a save landing, a reset, a profile fetched fresh — the honest answer
          is a new instance with new seeds, not an effect writing over state
          the component already owns. Keyed on the VALUES, so a save that
          round-trips what the user just picked changes nothing. */}
      <PulseOutlineSection
        key={`${pulse.outlinesOnly}:${pulse.strength}`}
        current={pulse}
        onChange={async (next) => {
          applyPulseOutlineOverride(next);
          const dict: Record<string, string> = {
            ...(design.overrides ?? {}),
            "--pulse-outlines-only": next.outlinesOnly ? "1" : "0",
            "--pulse-outline-strength": String(next.strength),
          };
          await patchProfile({ design: { ...design, overrides: dict } });
          qc.invalidateQueries({ queryKey: ONBOARDING_PROFILE_KEY });
        }}
        onReset={async () => {
          clearPulseOutlineOverride();
          // Null-as-delete: backend _deep_merge pops keys whose incoming
          // value is null. Preserves any non-pulse overrides unchanged.
          await patchProfile({
            design: {
              overrides: {
                "--pulse-outlines-only": null,
                "--pulse-outline-strength": null,
              },
            },
          });
          qc.invalidateQueries({ queryKey: ONBOARDING_PROFILE_KEY });
        }}
      />
    </section>
  );
}

/**
 * The `data-appearance` attribute as a store `useSyncExternalStore` can read.
 *
 * MODULE SCOPE IS LOAD-BEARING: the hook re-subscribes whenever this function's
 * identity changes, so a closure created in the component body would tear the
 * observer down and build a new one on every render.
 */
function subscribeAppearance(onChange: () => void): () => void {
  if (typeof document === "undefined") return () => {};
  const observer = new MutationObserver(onChange);
  observer.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["data-appearance"],
  });
  return () => observer.disconnect();
}

function DesignPresetSection({
  profiles,
  selected,
  onSelect,
  onPersist,
  refetchProfiles,
}: {
  profiles: Array<{
    id: string;
    name: string;
    description?: string;
    flags?: Flag[];
  }>;
  selected: string;
  onSelect: (id: string) => void;
  onPersist: (id: string) => Promise<void>;
  refetchProfiles: () => void;
}) {
  const [saving, setSaving] = useState(false);

  /**
   * THE READER'S ANSWERS, READ ONCE FOR EVERY KIT ON SCREEN.
   *
   * The acknowledgement store has been keyed by KIT since wave 3 — "an
   * acknowledgement is a statement about a FINDING ON A KIT, not about a page"
   * — for exactly this surface, which holds every kit at once. Reusing it is
   * what keeps an answer given while authoring from having to be given again
   * while choosing.
   */
  const { acknowledge, isAcknowledged } = useAcknowledgedKits();

  /**
   * WHICH APPEARANCE THE PREVIEW IS FOR, tracked rather than assumed.
   *
   * The strip used to read the light block unconditionally while the app
   * shipped dark, so its two neutrals were shown inverted. Reading the live
   * attribute fixes the first paint; observing it is what keeps the strip
   * honest when the user presses the dark/light switch, which changes no URL
   * and fires no query invalidation of its own.
   *
   * `useSyncExternalStore` RATHER THAN `useState` + AN EFFECT, and the effect
   * it replaces is the one legitimately-external member of this file's
   * set-state-in-effect family: `data-appearance` on `<html>` is a real
   * external system and subscribing to it is what effects are for. What the
   * effect could NOT do is read it at the right time. It seeded from
   * `liveAppearance` at mount and then called it AGAIN in the effect body,
   * because a toggle landing between render and commit would otherwise be
   * missed — a synchronous setState whose only job was to close a gap the
   * subscription model leaves open. `useSyncExternalStore` closes it by
   * construction: React re-reads the snapshot after subscribing and before
   * every commit, so there is no window and no extra render. Same primitive
   * `make-watch.tsx` and `use-orchestrator-state.ts` already use here.
   */
  const appearance = useSyncExternalStore(subscribeAppearance, liveAppearance);

  /**
   * THE SWATCHES COME FROM THE KIT'S OWN SHEET, not from the v0 generator.
   *
   * This fetched `/tokens.css?profile=<id>` while the picker above it lists
   * KITS. Measured: `okuro-ds` and every other kit come back as
   * `/* Profile not found *​/` with ZERO declarations, because v0 has never
   * heard of a kit id — only `architecture-noir` returned anything. So the
   * preview beside the picker was blank for every option the picker offered.
   *
   * `GET /api/design-engine/sheet/{id}.css` emits that kit. It is bearer-gated
   * like the rest of the module, which is why it goes through `apiText` rather
   * than a bare `fetch` — the same reason `/engine.css` needs its own
   * prefix-less route for the `<link>` the browser makes.
   *
   * AND SINCE 2026-09-06 IT IS THE SAME SHEET THE APP GETS. This route emits
   * the kit as authored; `/engine.css` used to additionally splice in the
   * user's accent, so the two disagreed the moment one was set — measured, the
   * panel showed mint while the whole UI was red. With the accent retired,
   * `/engine.css` for a kit and this route for that kit are byte-identical, so
   * previewing a system you have not switched to yet is honest.
   */
  const swatchQuery = useQuery({
    queryKey: ["design", "tokens", selected, appearance],
    queryFn: async () => {
      if (!selected) return { colours: [], typeface: null };
      const css = await apiText(
        `/api/design-engine/sheet/${encodeURIComponent(selected)}.css`,
      );
      return {
        colours: pickPreviewTokens(parseColorTokens(css, appearance)),
        typeface: typefaceIn(css),
      };
    },
    enabled: Boolean(selected),
    staleTime: 2_000,
  });

  const handleChange = async (id: string) => {
    onSelect(id);
    setSaving(true);
    try {
      await onPersist(id);
    } catch (err) {
      toastError("Could not switch design system", err);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-3">
      <SubsectionHeading
        title="Active design system"
        hint="Which system paints okuro. Saved to your profile, so it follows you across devices. Create and edit systems on the Design Engine page."
      />
      <div className="flex items-start gap-2">
        <div className="flex-1 min-w-0">
          <FieldLabel>Design system</FieldLabel>
          <Select value={selected} onValueChange={handleChange}>
            <SelectTrigger className="w-full max-w-sm">
              <SelectValue placeholder="Select a design system" />
            </SelectTrigger>
            <SelectContent>
              {profiles.length === 0 && (
                <SelectItem value="__empty__" disabled>
                  No design systems found
                </SelectItem>
              )}
              {profiles.map((p) => (
                <SelectItem key={p.id} value={p.id}>
                  <span className="flex w-full items-center">
                    <span className="min-w-0 truncate">{p.name}</span>
                    {/* THE MARK IS IN THE OPTION, not only beside the closed
                        control, because the question it answers is asked
                        BEFORE the choice is made. */}
                    <KitFlagMark warnings={warningsFor(p, isAcknowledged)} />
                  </span>
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <Button
          size="sm"
          variant="outline"
          type="button"
          onClick={() => {
            refetchProfiles();
            swatchQuery.refetch();
          }}
          title="Reload the list of design systems + the token preview"
          className="mt-5"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          Reload
        </Button>
      </div>
      {saving && (
        <p className="text-2xs text-tertiary">
          <Loader2 className="mr-1 inline h-3 w-3 animate-spin" />
          Saving…
        </p>
      )}

      {/* WHAT THE ENGINE ALREADY KNOWS, before "what it paints". A swatch
          strip shows what a system looks like; this says what it has been
          measured to do wrong, and it sits above the strip because it is the
          part a reader cannot work out by looking. */}
      <DesignKitFlags
        kits={profiles}
        selected={selected}
        isAcknowledged={isAcknowledged}
        onAcknowledge={acknowledge}
      />

      <div className="pt-2">
        <FieldLabel>What it paints</FieldLabel>
        {swatchQuery.isLoading ? (
          <p className="text-2xs text-tertiary italic">Loading tokens…</p>
        ) : (swatchQuery.data?.colours ?? []).length === 0 ? (
          <p className="text-2xs text-tertiary italic">
            No color tokens found for this design system.
          </p>
        ) : (
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            {(swatchQuery.data?.colours ?? []).map((t) => (
              <ColorChip key={t.name} name={t.name} value={t.value} />
            ))}
          </div>
        )}
        {/* SET IN ITSELF, which is the only honest way to show a typeface — a
            name rendered in the app's font tells you what it is CALLED and
            nothing about what it looks like. */}
        {swatchQuery.data?.typeface && (
          <div className="mt-2 flex items-center gap-2 rounded border border-border bg-surface p-1.5">
            <span
              className="inline-grid h-5 w-5 shrink-0 place-items-center rounded border border-border text-2xs"
              style={{ fontFamily: swatchQuery.data.typeface.stack }}
              aria-hidden
            >
              Aa
            </span>
            <span className="min-w-0 flex-1">
              <span className="block truncate font-mono text-2xs text-fg">
                --font-family-base
              </span>
              <span
                className="block truncate text-2xs text-tertiary"
                style={{ fontFamily: swatchQuery.data.typeface.stack }}
                title={swatchQuery.data.typeface.stack}
              >
                {swatchQuery.data.typeface.name}
              </span>
            </span>
          </div>
        )}
      </div>
    </div>
  );
}

function readPulseOutlineOverride(
  profile: Profile | undefined,
): PulseOutlineOverride {
  const design = profile?.design as DesignSection | undefined;
  const overrides = design?.overrides;
  const rawOnly = overrides?.["--pulse-outlines-only"];
  const rawStrength = overrides?.["--pulse-outline-strength"];
  const outlinesOnly = rawOnly === "1" || rawOnly === "true";
  const strengthNum = rawStrength !== undefined ? parseFloat(rawStrength) : NaN;
  return {
    outlinesOnly,
    strength: Number.isFinite(strengthNum) && strengthNum > 0
      ? strengthNum
      : PULSE_OUTLINE_DEFAULTS.strength,
  };
}

function PulseOutlineSection({
  current,
  onChange,
  onReset,
}: {
  current: PulseOutlineOverride;
  onChange: (next: PulseOutlineOverride) => Promise<void> | void;
  onReset: () => Promise<void> | void;
}) {
  // SEEDED AT MOUNT, AND RE-SEEDED BY REMOUNT. The effect that used to copy
  // `current` back over this state on every upstream change is gone; DesignTab
  // keys this component on the two values instead, so "the profile changed
  // upstream" and "this component is new" are the same event. See the comment
  // at that call site.
  const [outlinesOnly, setOutlinesOnly] = useState(current.outlinesOnly);
  const [strength, setStrength] = useState(current.strength);
  const [saving, setSaving] = useState(false);

  const commit = async (next: PulseOutlineOverride) => {
    setSaving(true);
    try { await onChange(next); } finally { setSaving(false); }
  };

  const handleToggle = (checked: boolean) => {
    setOutlinesOnly(checked);
    void commit({ outlinesOnly: checked, strength });
  };

  const handleStrengthChange = (raw: string) => {
    const parsed = parseFloat(raw);
    if (!Number.isFinite(parsed) || parsed <= 0) return;
    setStrength(parsed);
  };

  const handleStrengthCommit = () => {
    if (!Number.isFinite(strength) || strength <= 0) return;
    void commit({ outlinesOnly, strength });
  };

  const reset = async () => {
    setSaving(true);
    try {
      await onReset();
      setOutlinesOnly(PULSE_OUTLINE_DEFAULTS.outlinesOnly);
      setStrength(PULSE_OUTLINE_DEFAULTS.strength);
    } finally { setSaving(false); }
  };

  return (
    <div className="space-y-3 rounded border border-border bg-surface-elevated p-4">
      <div className="flex items-center gap-2">
        <Palette className="h-3.5 w-3.5 text-tertiary" />
        <h3 className="text-xs font-semibold text-fg">Pulse style</h3>
      </div>
      <p className="text-2xs text-tertiary">
        When outlines-only is on, the pulse blob is rendered as a stroked
        outline at the chosen strength — glow layers are suppressed.
      </p>

      <div className="flex items-center justify-between gap-3">
        <div className="flex flex-col">
          <label htmlFor="pulse-outlines-only" className="text-2xs font-semibold text-fg">
            Outlines only
          </label>
          <span className="text-3xs text-tertiary">
            Draw only the blob silhouette
          </span>
        </div>
        <Switch
          id="pulse-outlines-only"
          checked={outlinesOnly}
          onCheckedChange={handleToggle}
          disabled={saving}
        />
      </div>

      <div className="flex items-center justify-between gap-3">
        <div className="flex flex-col">
          <label htmlFor="pulse-outline-strength" className="text-2xs font-semibold text-fg">
            Outline strength
          </label>
          <span className="text-3xs text-tertiary">
            Stroke width in pixels (0.5–8)
          </span>
        </div>
        <Input
          id="pulse-outline-strength"
          type="number"
          inputMode="decimal"
          min={0.5}
          max={8}
          step={0.5}
          value={strength}
          onChange={(e) => handleStrengthChange(e.target.value)}
          onBlur={handleStrengthCommit}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              handleStrengthCommit();
            }
          }}
          disabled={!outlinesOnly || saving}
          className="w-field-sm font-mono"
        />
      </div>

      <div className="flex items-center justify-end">
        <Button
          size="sm"
          variant="outline"
          type="button"
          onClick={reset}
          disabled={saving}
          title="Clear the override and use defaults"
        >
          {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
          Reset to defaults
        </Button>
      </div>
    </div>
  );
}

function ColorChip({ name, value }: { name: string; value: string }) {
  return (
    <div className="flex items-center gap-2 rounded border border-border bg-surface p-1.5">
      <span
        className="inline-block h-5 w-5 shrink-0 rounded border border-border"
        style={{ backgroundColor: value }}
        aria-label={`${name} = ${value}`}
        title={`${name} = ${value}`}
      />
      <span className="min-w-0 flex-1">
        <span className="block truncate font-mono text-2xs text-fg">
          {name}
        </span>
        <span className="block truncate font-mono text-2xs text-tertiary">
          {value}
        </span>
      </span>
    </div>
  );
}

/**
 * The eight swatches that actually tell two design systems apart.
 *
 * This was `.slice(0, 8)` — the first eight `--color-*` names in emission
 * order, which are the BACKGROUNDS and the INKS. Measured on two kits: every
 * one of the eight is byte-identical between okuro's own system and a fork of
 * it, because "rest same as base" means the neutrals are the base's. A preview
 * whose job is to distinguish systems was showing the eight values guaranteed
 * not to differ, and the one value that does — the brand colour — was not in
 * the list at all.
 *
 * NAMED IN AN ORDER, and the rest fills in. The brand and its derivations come
 * first because they are what a fork changes; the signals next, because a brand
 * may author its own; the neutrals last, so a system that DOES move its black
 * still shows it. Anything missing from a sheet is skipped rather than blanked.
 */
const PREVIEW_ORDER = [
  "--color-accent",
  "--color-accent-hover",
  "--color-accent-subtle",
  "--color-status-error",
  "--color-status-success",
  "--color-status-info",
  "--color-background-base",
  "--color-foreground-primary",
];

function pickPreviewTokens(
  tokens: Array<{ name: string; value: string }>,
): Array<{ name: string; value: string }> {
  const byName = new Map(tokens.map((t) => [t.name, t]));
  const out = PREVIEW_ORDER.map((name) => byName.get(name)).filter(
    (t): t is { name: string; value: string } => Boolean(t),
  );
  // A sheet that names none of them is not a sheet this preview understands;
  // showing its first few is better than showing an empty row.
  return out.length ? out : tokens.slice(0, 8);
}

/* `liveAppearance` MOVED TO `lib/theme.ts` in the p4-SYSTEM pass — it reads the
   attribute `setAppearance` writes, so it belongs beside it, and SYSTEM/DESIGN
   needs it too.

   THE RE-EXPORT THAT STOOD HERE WAS DEAD, and it was costing hot reload. It
   said it existed "because this page's own tests import it from this module";
   measured 2026-10-01, `liveAppearance` appears in five source files and NOT
   ONE of them imports it from here — `design-appearance.test.ts` takes it from
   `@/lib/theme`, which is where it lives. A non-component export turns every
   edit to this 4,500-line page into a full page reload
   (`react-refresh/only-export-components`), so a re-export nobody imports was
   paying that price for nothing. `parseColorTokens` below is the real one:
   `settings-tokens.test.ts` imports it from `"./settings"`. */

/**
 * THE TYPEFACE THE SHEET SETS, SHOWN IN ITSELF.
 *
 * The preview answered "what does this system paint" with eight colours and
 * nothing else, so two kits differing only in their typeface previewed
 * identically — cosmetic, but it made the panel untrue about the one axis a
 * fork changes as often as the colour. `--font-family-base` is emitted by every
 * kit (`adapter.py`), in the same `:root` block the colours come out of.
 *
 * THE FAMILY NAME IS THE HEAD OF THE STACK, not the stack. The value is a CSS
 * font stack — `"Lato", ui-monospace, …` — and the fallbacks are the machine's,
 * not the brand's; naming them would be reading the local install back to the
 * user as if it were a design decision. The quotes come off for display and
 * stay on for the `fontFamily` that renders it.
 */
function typefaceIn(css: string): { name: string; stack: string } | null {
  const base = css.match(/:root\s*\{([\s\S]*?)\}/);
  const hit = /--font-family-base\s*:\s*([^;]+);/.exec(base ? base[1]! : css);
  if (!hit) return null;
  const stack = hit[1]!.trim();
  const head = stack.split(",")[0]!.trim().replace(/^['"]|['"]$/g, "");
  return head ? { name: head, stack } : null;
}

/** Pull the declarations out of one `:root…{ }` block. */
function declarationsIn(block: string): Array<{ name: string; value: string }> {
  const out: Array<{ name: string; value: string }> = [];
  const re = /(--color-[a-zA-Z0-9-]+)\s*:\s*([^;]+);/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(block)) !== null) {
    out.push({ name: m[1]!, value: m[2]!.trim() });
  }
  return out;
}

/**
 * The `--color-*` values the page is ACTUALLY painted with, resolved the way
 * the cascade resolves them: the base `:root` block, then the appearance block
 * laid over it.
 *
 * THE OLD VERSION READ ONE BLOCK AND IT WAS ALWAYS THE WRONG ONE. Its regex
 * was `/:root\s*\{/` with `.match` — one hit, and the `[` in
 * `:root[data-appearance="dark"]` means it could never reach the dark block.
 * The app has shipped `data-appearance="dark"` from the first byte of
 * index.html since 2026-09-03, so `--color-background-base` and
 * `--color-foreground-primary` were shown EXACTLY INVERTED to what was on
 * screen — measured 2026-09-06, #ffffff/#030303 against a painted
 * #030303/#ffffff.
 *
 * The engine emits the dark block as an OVERLAY, not a replacement: a token
 * that is the same in both appearances is declared once, in the base. So the
 * two are merged rather than one being chosen, which is also why a missing
 * dark declaration is not a hole.
 */
export function parseColorTokens(
  css: string,
  appearance: "dark" | "light" = "dark",
): Array<{ name: string; value: string }> {
  const base = css.match(/:root\s*\{([\s\S]*?)\}/);
  const merged = new Map<string, string>();
  for (const d of declarationsIn(base ? base[1]! : css)) {
    merged.set(d.name, d.value);
  }
  if (appearance !== "light") {
    const dark = css.match(/:root\[data-appearance="dark"\]\s*\{([\s\S]*?)\}/);
    if (dark) {
      for (const d of declarationsIn(dark[1]!)) merged.set(d.name, d.value);
    }
  }
  return Array.from(merged, ([name, value]) => ({ name, value }));
}

// ── Keyring tab ─────────────────────────────────────────────────────

/**
 * Keyring tab — three distinct states in one component:
 *   1. Not initialized → "Initialize vault" CTA
 *   2. Initialized but locked → password + "Unlock"
 *   3. Unlocked → secret table with CRUD
 *
 * The session token lives in module-scoped memory (keyring-api.ts),
 * NOT in localStorage. A page reload drops it; the user must re-enter
 * their master password. We also drive a client-side 15-min auto-lock
 * with a visible countdown.
 */
/** A keyring row's Dock key prefix (`key:<name>`) — a name, never a value. */
const KEY_ROW = "key:";

function KeyringTab() {
  const qc = useQueryClient();
  // The frontend flips this when it gets an unlock response. The
  // backend is the source of truth; the query key is the same either
  // way so every refetch re-derives unlocked from the session cookie
  // + session_token header.
  const [sessionExpiresAt, setSessionExpiresAt] = useState<number | null>(null);

  const statusQ = useQuery({
    queryKey: ["keyring", "status"],
    queryFn: keyringApi.status,
    // Poll every 30s so we reflect server-side session expiry without
    // needing push. Cheap and never hits the encrypted vault.
        // L4 / T9 — Law 3 keeps all five topic panes mounted, so an unguarded
    // interval polls from four topics away. MEASURED off-screen before the
    // guard; see the pass report for the A/B.
    refetchInterval: usePaneInterval(30_000),
  });

  const status: KeyringStatus | undefined = statusQ.data;

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["keyring"] });
  };

  if (statusQ.isLoading && !status) {
    return <LoadingPane />;
  }

  if (statusQ.isError) {
    return <ErrorPane error={statusQ.error} />;
  }

  // ── Branch: not initialized ──
  if (status && !status.initialized) {
    return <KeyringInitPane onInitialized={invalidate} />;
  }

  // ── Branch: initialized but locked ──
  if (status && status.initialized && !status.unlocked) {
    return (
      <KeyringUnlockPane
        onUnlocked={(expiresAt) => {
          setSessionExpiresAt(expiresAt);
          invalidate();
        }}
      />
    );
  }

  // ── Branch: unlocked ──
  return (
    <KeyringUnlockedPane
      sessionExpiresAt={sessionExpiresAt}
      onLocked={() => {
        setSessionExpiresAt(null);
        invalidate();
      }}
      count={status?.count ?? null}
    />
  );
}

function KeyringInitPane({ onInitialized }: { onInitialized: () => void }) {
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [err, setErr] = useState<string | null>(null);

  const init = useMutation({
    mutationFn: async () => {
      if (password.length < 8) throw new Error("Password must be at least 8 characters");
      if (password !== confirm) throw new Error("Passwords do not match");
      return keyringApi.initVault(password);
    },
    onSuccess: () => {
      toast.success("Vault initialized");
      setPassword("");
      setConfirm("");
      setErr(null);
      onInitialized();
    },
    onError: (e) => {
      setErr(e instanceof Error ? e.message : "unknown error");
    },
  });

  return (
    <section className="max-w-md space-y-4">
      <div>
        <h2 className="text-sm font-semibold text-fg">Vault not initialized</h2>
        <p className="mt-1 text-2xs text-tertiary">
          The okuro keyring stores API keys and credentials encrypted at rest
          with PBKDF2 + Fernet. Choose a master password — it cannot be
          recovered if lost.
        </p>
      </div>

      <div className="space-y-3">
        <div>
          <FieldLabel>Master password</FieldLabel>
          <Input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder="At least 8 characters"
            autoComplete="new-password"
          />
        </div>
        <div>
          <FieldLabel>Confirm</FieldLabel>
          <Input
            type="password"
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            placeholder="Type it again"
            autoComplete="new-password"
          />
        </div>
        {err && <p className="text-2xs text-error">{err}</p>}
      </div>

      <div className="flex items-center gap-3">
        <Button
          size="sm"
          onClick={() => init.mutate()}
          disabled={init.isPending || !password || !confirm}
        >
          {init.isPending ? (
            <>
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              Initializing…
            </>
          ) : (
            <>
              <KeyRound className="h-3.5 w-3.5" />
              Initialize vault
            </>
          )}
        </Button>
      </div>
    </section>
  );
}

function KeyringUnlockPane({
  onUnlocked,
}: {
  onUnlocked: (expiresAt: number) => void;
}) {
  const [password, setPassword] = useState("");
  const [err, setErr] = useState<string | null>(null);

  const unlock = useMutation({
    mutationFn: async () => {
      if (!password) throw new Error("Enter your master password");
      return keyringApi.unlock(password);
    },
    onSuccess: (res) => {
      toast.success("Vault unlocked");
      setPassword("");
      setErr(null);
      onUnlocked(res.expires_at);
    },
    onError: (e) => {
      setErr(e instanceof Error ? e.message : "unknown error");
    },
  });

  return (
    <section className="max-w-md space-y-4">
      <div>
        <h2 className="flex items-center gap-2 text-sm font-semibold text-fg">
          <Lock className="h-4 w-4" />
          Vault locked
        </h2>
        <p className="mt-1 text-2xs text-tertiary">
          Enter your master password to decrypt the vault for this session.
          Auto-locks after 15 minutes of inactivity.
        </p>
      </div>

      <div className="space-y-3">
        <div>
          <FieldLabel>Master password</FieldLabel>
          <Input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !unlock.isPending) unlock.mutate();
            }}
            placeholder="••••••••"
            autoComplete="current-password"
            autoFocus
          />
        </div>
        {err && <p className="text-2xs text-error">{err}</p>}
      </div>

      <div className="flex items-center gap-3">
        <Button
          size="sm"
          onClick={() => unlock.mutate()}
          disabled={unlock.isPending || !password}
        >
          {unlock.isPending ? (
            <>
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              Unlocking…
            </>
          ) : (
            <>
              <Unlock className="h-3.5 w-3.5" />
              Unlock
            </>
          )}
        </Button>
      </div>
    </section>
  );
}

function KeyringUnlockedPane({
  sessionExpiresAt,
  onLocked,
  count,
}: {
  sessionExpiresAt: number | null;
  onLocked: () => void;
  count: number | null;
}) {
  const qc = useQueryClient();
  const [now, setNow] = useState(() => Date.now() / 1000);

  // Tick every second for the countdown. Stops when no session.
  useEffect(() => {
    if (!sessionExpiresAt) return;
    const id = window.setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => window.clearInterval(id);
  }, [sessionExpiresAt]);

  // Auto-lock when the local countdown hits zero. The backend expires
  // on its own 15-min TTL too; this keeps the UI honest.
  //
  // Phase 5 — fire ONCE per session. `now` ticks every second and stays
  // >= sessionExpiresAt until the prop clears on the parent re-render, so
  // without this guard the auto-lock toast re-fired each tick in the gap.
  const autoLockedRef = useRef(false);
  // Re-arm whenever a new session starts (expiry changes to a future time).
  useEffect(() => {
    autoLockedRef.current = false;
  }, [sessionExpiresAt]);
  useEffect(() => {
    if (sessionExpiresAt && now >= sessionExpiresAt && !autoLockedRef.current) {
      autoLockedRef.current = true;
      setKeyringSession(null);
      toast.info("Vault auto-locked (timeout)");
      onLocked();
    }
  }, [now, sessionExpiresAt, onLocked]);

  const listQ = useQuery({
    queryKey: ["keyring", "secrets"],
    queryFn: keyringApi.list,
  });

  const lock = useMutation({
    mutationFn: keyringApi.lock,
    onSuccess: () => {
      toast.success("Vault locked");
      onLocked();
    },
  });

  /* ELEMENT MODE (owner 2026-11-27): a secret's row carries no icons; a click (or right-click /
     long-press) picks it and the Dock comes to it with Reveal (or Hide) · Edit · Delete. DELETE IS
     HELD BACK with an Undo instead of a modal: the row leaves at once and DELETE goes only when the
     toast ends (useDockToast onGone). An open edit keeps its own Save / Cancel — it is a field (Q2). */
  const [gone, setGone] = useState<ReadonlySet<string>>(new Set());
  const hide = (name: string, on: boolean) => setGone((g) => {
    const next = new Set(g);
    if (on) next.add(name); else next.delete(name);
    return next;
  });
  const del = useMutation({
    mutationFn: (name: string) => keyringApi.delete(name),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["keyring"] });
    },
    onError: (err, name) => {
      hide(name, false);
      toastError("Delete failed", err);
    },
  });
  const dockToast = useDockToast();

  const secrets: SecretRef[] = (listQ.data?.secrets ?? []).filter((s) => !gone.has(s.name));

  const [adding, setAdding] = useState(false);

  // one secret shown at a time, masked again after 10 s; one secret edited at a time
  const [revealed, setRevealed] = useState<{ name: string; value: string } | null>(null);
  const revealTimer = useRef<number | null>(null);
  useEffect(() => () => { if (revealTimer.current !== null) window.clearTimeout(revealTimer.current); }, []);
  const mask = () => {
    if (revealTimer.current !== null) window.clearTimeout(revealTimer.current);
    revealTimer.current = null;
    setRevealed(null);
  };
  const reveal = useMutation({
    mutationFn: (name: string) => keyringApi.reveal(name),
    onSuccess: (data, name) => {
      setRevealed({ name, value: data.value });
      if (revealTimer.current !== null) window.clearTimeout(revealTimer.current);
      revealTimer.current = window.setTimeout(() => {
        setRevealed(null);
        revealTimer.current = null;
      }, 10_000);
    },
    onError: (err) => {
      toastError("Reveal failed", err);
    },
  });
  const [editingName, setEditingName] = useState<string | null>(null);

  const { ref: coSecretActions } = useCopresenceTarget("ui:settings.secret-actions", "Secret functions");
  const ownRef = useRef<HTMLElement | null>(null);
  const { surface, sel } = useListSelection(ownRef);
  const pickedName = sel.selected?.key.startsWith(KEY_ROW) ? sel.selected.key.slice(KEY_ROW.length) : null;
  const picked = pickedName ? secrets.find((s) => s.name === pickedName) : undefined;
  const shown = !!picked && revealed?.name === picked.name;
  const items: DockItem[] = picked ? [
    { id: "el:reveal", icon: shown ? EyeOff : Eye, active: shown, busy: reveal.isPending,
      label: shown ? "Hide the value" : "Reveal the value — masked again after 10 s",
      member: "ui:settings.secret-actions",
      onSelect: () => { if (shown) mask(); else reveal.mutate(picked.name); } },
    { id: "el:edit", icon: Pencil, label: "Edit the value", member: "ui:settings.secret-actions",
      onSelect: () => { sel.clear("Edit"); mask(); setEditingName(picked.name); } },
    { id: "el:delete", icon: Trash2, label: "Delete the secret — Undo in the toast", member: "ui:settings.secret-actions",
      onSelect: () => {
        sel.clear("Delete");
        const name = picked.name;
        if (revealed?.name === name) mask();
        if (editingName === name) setEditingName(null);
        hide(name, true);
        dockToast(`Deleted ${name}`, {
          action: { label: "Undo", onClick: () => hide(name, false) },
          onGone: (how) => { if (how === "ended") del.mutate(name); },
        });
      } },
  ] : [];
  const dockSelection: DockSelection | null = sel.selected && picked
    ? { key: sel.selected.key, element: sel.selected.element, items, onClear: (how) => sel.clear(how) }
    : null;

  const remaining = sessionExpiresAt
    ? Math.max(0, Math.round(sessionExpiresAt - now))
    : null;

  return (
    <section ref={ownRef} className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="flex items-center gap-2 text-sm font-semibold text-fg">
            <Unlock className="h-4 w-4 text-success" />
            Vault unlocked
          </h2>
          <p className="mt-1 text-2xs text-tertiary">
            {count !== null ? `${count} secret${count === 1 ? "" : "s"} stored. ` : null}
            {remaining !== null
              ? `Auto-lock in ${formatDuration(remaining)}.`
              : "Session active."}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            size="sm"
            variant="outline"
            onClick={() => setAdding(true)}
            disabled={adding}
          >
            <Plus className="h-3.5 w-3.5" />
            Add secret
          </Button>
          <Button
            size="sm"
            variant="outline"
            onClick={() => lock.mutate()}
            disabled={lock.isPending}
          >
            <Lock className="h-3.5 w-3.5" />
            Lock vault
          </Button>
        </div>
      </div>

      {listQ.isError && (
        <EmptyState
          title="Could not list secrets"
          description={
            listQ.error instanceof Error ? listQ.error.message : "unknown error"
          }
        />
      )}

      {adding && (
        <AddSecretRow
          existing={secrets.map((s) => s.name)}
          onCancel={() => setAdding(false)}
          onSaved={() => {
            setAdding(false);
            qc.invalidateQueries({ queryKey: ["keyring"] });
          }}
        />
      )}

      {secrets.length === 0 && !listQ.isLoading && !adding ? (
        <EmptyState
          title="No secrets yet"
          description="Click Add secret to store your first API key or credential."
        />
      ) : (
        <div className="rounded border border-border bg-surface">
          <table {...DOCK_GRID("Secrets")} className="w-full text-sm">
            <thead>
              <tr className="border-b border-border text-2xs case-label tracking-wider text-tertiary">
                <th className="px-3 py-2 text-left font-medium">Name</th>
                <th className="px-3 py-2 text-left font-medium">Value</th>
              </tr>
            </thead>
            <tbody>
              {secrets.map((s) => (
                <SecretRow
                  key={s.name}
                  name={s.name}
                  revealed={revealed?.name === s.name ? revealed.value : null}
                  editing={editingName === s.name}
                  onEditDone={(saved) => {
                    setEditingName(null);
                    if (saved && revealed?.name === s.name) mask();
                  }}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
      <InSurface surface={surface}>
          <Dock id="keyring-secrets" label="Secret functions" containerRef={surface} groups={[]}
            selection={dockSelection} rootRef={coSecretActions} />
        </InSurface>

    </section>
  );
}

function formatDuration(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

/**
 * Row for a single secret. Handles:
 *  - masked display
 *  - reveal (10-second re-mask timer)
 *  - inline value edit (name immutable)
 *  - delete (parent owns confirmation)
 */
/** One secret: a Dock element (`key:<name>`). The value shows masked, revealed (from the Dock,
 *  the pane holds it and masks it after 10 s) or as an edit field with its own Save / Cancel. */
function SecretRow({
  name,
  revealed,
  editing,
  onEditDone,
}: {
  name: string;
  revealed: string | null;
  editing: boolean;
  onEditDone: (saved: boolean) => void;
}) {
  const qc = useQueryClient();
  const [editValue, setEditValue] = useState("");
  useEffect(() => { if (!editing) setEditValue(""); }, [editing]);

  const save = useMutation({
    mutationFn: () => keyringApi.update(name, editValue),
    onSuccess: () => {
      toast.success(`Updated ${name}`);
      setEditValue("");
      onEditDone(true);
      qc.invalidateQueries({ queryKey: ["keyring"] });
    },
    onError: (err) => {
      toastError("Save failed", err);
    },
  });

  return (
    <tr {...(editing ? {} : dockRow(`${KEY_ROW}${name}`, { shape: "row" }))} className={`border-b border-border last:border-b-0${editing ? "" : " cursor-pointer"}`}>
      <td className="px-3 py-2 font-mono text-xs">{name}</td>
      <td className="px-3 py-2 font-mono text-xs">
        {editing ? (
          <div className="flex items-center gap-1">
            <Input
              value={editValue}
              onChange={(e) => setEditValue(e.target.value)}
              placeholder="New value"
              autoFocus
              onKeyDown={(e) => {
                if (e.key === "Enter" && editValue) save.mutate();
                if (e.key === "Escape") onEditDone(false);
              }}
            />
            <Button
              size="sm"
              variant="outline"
              onClick={() => save.mutate()}
              disabled={save.isPending || !editValue}
            >
              {save.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                "Save"
              )}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => onEditDone(false)}>
              Cancel
            </Button>
          </div>
        ) : revealed !== null ? (
          <span className="break-all text-fg">{revealed}</span>
        ) : (
          <span className="text-tertiary">••••••••••••</span>
        )}
      </td>
    </tr>
  );
}

function AddSecretRow({
  existing,
  onSaved,
  onCancel,
}: {
  existing: string[];
  onSaved: () => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState("");
  const [value, setValue] = useState("");
  const [err, setErr] = useState<string | null>(null);

  const create = useMutation({
    mutationFn: async () => {
      const trimmed = name.trim();
      if (!trimmed) throw new Error("Name is required");
      if (existing.includes(trimmed)) throw new Error(`'${trimmed}' already exists`);
      if (!value) throw new Error("Value is required");
      return keyringApi.create(trimmed, value);
    },
    onSuccess: () => {
      toast.success(`Added ${name.trim()}`);
      setName("");
      setValue("");
      setErr(null);
      onSaved();
    },
    onError: (e) => {
      setErr(e instanceof Error ? e.message : "unknown error");
    },
  });

  return (
    <div className="space-y-3 rounded border border-dashed border-border bg-surface p-3">
      <SubsectionHeading
        title="Add secret"
        hint="Name is case-sensitive and must be unique. Value is stored encrypted."
      />
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div>
          <FieldLabel>Name</FieldLabel>
          <Input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="OPENAI_API_KEY"
            className="font-mono"
            autoFocus
          />
        </div>
        <div>
          <FieldLabel>Value</FieldLabel>
          <Input
            type="password"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            placeholder="sk-…"
            className="font-mono"
            onKeyDown={(e) => {
              if (e.key === "Enter" && name && value && !create.isPending) {
                create.mutate();
              }
            }}
          />
        </div>
      </div>
      {err && <p className="text-2xs text-error">{err}</p>}
      <div className="flex items-center gap-2">
        <Button
          size="sm"
          onClick={() => create.mutate()}
          disabled={create.isPending || !name || !value}
        >
          {create.isPending ? (
            <>
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              Saving…
            </>
          ) : (
            "Save"
          )}
        </Button>
        <Button size="sm" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

// ── Integrations tab ──────────────────────────────────────────────

function IntegrationsTab() {
  const qc = useQueryClient();
  const listQ = useQuery({
    queryKey: ["integrations", "list"],
    queryFn: integrationsApi.list,
        // L4 / T9 — Law 3 keeps all five topic panes mounted, so an unguarded
    // interval polls from four topics away. MEASURED off-screen before the
    // guard; see the pass report for the A/B.
    refetchInterval: usePaneInterval(10_000),
  });

  if (listQ.isLoading) return <LoadingPane />;
  if (listQ.isError) return <ErrorPane error={listQ.error} />;

  const items = listQ.data ?? [];
  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["integrations"] });
  };

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-sm font-semibold text-fg">Integrations</h2>
        <p className="mt-1 text-2xs text-tertiary">
          External channels that route inbound messages into okuro
          (thoughts, todos, reminders, orchestrator tasks).
        </p>
      </div>

      {items.length === 0 ? (
        <EmptyState title="No integrations configured" />
      ) : (
        items.map((it) => (
          <IntegrationCard key={it.channel} integration={it} onMutated={invalidate} />
        ))
      )}
    </div>
  );
}

function StatusPill({ state }: { state: string }) {
  const tone =
    state === "running"
      ? "text-accent border-border"
      : state === "error"
        ? "text-error border-border"
        : "text-tertiary border-border";
  return (
    <span
      className={`case-label inline-flex items-center rounded px-2 py-0.5 text-2xs tracking-wider border ${tone}`}
    >
      {state}
    </span>
  );
}

function IntegrationCard({
  integration,
  onMutated,
}: {
  integration: Integration;
  onMutated: () => void;
}) {
  const setEnabled = useMutation({
    mutationFn: (v: boolean) => integrationsApi.setEnabled(integration.channel, v),
    onSuccess: () => {
      toast.success(`Telegram ${integration.enabled ? "disabled" : "enabled"}`);
      onMutated();
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : "failed"),
  });

  const approve = useMutation({
    mutationFn: () => integrationsApi.approvePending(integration.channel),
    onSuccess: () => {
      toast.success("Chat approved");
      onMutated();
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : "failed"),
  });

  const reject = useMutation({
    mutationFn: () => integrationsApi.rejectPending(integration.channel),
    onSuccess: () => {
      toast.success("Chat rejected");
      onMutated();
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : "failed"),
  });

  /* ELEMENT MODE (owner 2026-11-27): an allowed chat and the pending request carry no buttons; a
     click (or right-click / long-press) picks one and the Dock comes to it — the pending request's
     answers Reject · Approve (triage, Q1 A), an allowed chat's Revoke. REVOKE IS HELD BACK with an
     Undo, not armed (R5's two-click arm, keyed per chat, before): the chat leaves the list at once
     and the revoke goes only when the toast ends (useDockToast onGone). */
  const [revoked, setRevoked] = useState<ReadonlySet<number>>(new Set());
  const hide = (id: number, on: boolean) => setRevoked((g) => {
    const next = new Set(g);
    if (on) next.add(id); else next.delete(id);
    return next;
  });
  const revoke = useMutation({
    mutationFn: (id: number) => integrationsApi.revoke(integration.channel, id),
    onSuccess: () => {
      onMutated();
    },
    onError: (e, id) => {
      hide(id, false);
      toast.error(e instanceof Error ? e.message : "failed");
    },
  });
  const dockToast = useDockToast();
  const allowed = integration.allowed_chat_ids.filter((id) => !revoked.has(id));

  const { ref: coChatActions } = useCopresenceTarget("ui:settings.chat-actions", "Chat functions");
  const ownRef = useRef<HTMLElement | null>(null);
  const { surface, sel } = useListSelection(ownRef);
  const pre = `chat:${integration.channel}:`;
  const key = sel.selected?.key ?? "";
  const pickedPending = key === `pending:${integration.channel}` && integration.pending_chat_id !== null;
  const pickedChat = key.startsWith(pre) ? allowed.find((id) => String(id) === key.slice(pre.length)) : undefined;
  const items: DockItem[] = pickedPending ? [
    { id: "el:reject", icon: Ban, label: "Reject the chat", busy: reject.isPending, member: "ui:settings.chat-actions",
      onSelect: () => { sel.clear("Reject"); reject.mutate(); } },
    { id: "el:approve", icon: Check, label: "Approve the chat — it may send messages", primary: true, busy: approve.isPending,
      member: "ui:settings.chat-actions", onSelect: () => { sel.clear("Approve"); approve.mutate(); } },
  ] : pickedChat !== undefined ? [
    { id: "el:revoke", icon: Unlink, label: "Revoke the chat — Undo in the toast", member: "ui:settings.chat-actions",
      onSelect: () => {
        sel.clear("Revoke");
        const id = pickedChat;
        hide(id, true);
        dockToast(`Revoked chat ${id}`, {
          action: { label: "Undo", onClick: () => hide(id, false) },
          onGone: (how) => { if (how === "ended") revoke.mutate(id); },
        });
      } },
  ] : [];
  const dockSelection: DockSelection | null = sel.selected && items.length
    ? { key: sel.selected.key, element: sel.selected.element, items, onClear: (how) => sel.clear(how) }
    : null;

  return (
    <section ref={ownRef} className="rounded border border-border bg-surface-elevated p-4 space-y-4">
      <header className="flex items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          {/* `capitalize` STAYS, and it is not the case ruling's subject.
              0d37d05e steers the case of LABELS from the kit; this turns a
              channel ID from the API ("slack") into a heading a person reads
              ("Slack"), which is a data presentation and not a type tier.
              `case-label` here would render "SLACK" under the active kit. Named
              rather than swept. */}
          <h3 className="text-sm font-semibold text-fg capitalize">
            {integration.channel}
          </h3>
          <StatusPill state={integration.adapter_health?.state ?? integration.status} />
        </div>
        <div className="flex items-center gap-3">
          <span className="text-2xs text-tertiary">
            {integration.has_token ? "token: present" : "token: missing"}
          </span>
          <Switch
            checked={integration.enabled}
            disabled={setEnabled.isPending}
            onCheckedChange={(v) => setEnabled.mutate(v)}
          />
        </div>
      </header>

      {integration.pending_chat_id !== null && (
        <div {...dockRow(`pending:${integration.channel}`, { shape: "tile" })}
          className="cursor-pointer rounded border border-border bg-warning-subtle p-3 space-y-2">
          <div className="text-2xs text-warning">
            Pending approval — chat_id{" "}
            <code className="font-mono">{integration.pending_chat_id}</code> wants to send messages.
          </div>
        </div>
      )}

      <div>
        <div className="text-2xs text-tertiary mb-1">
          Allowed chats ({allowed.length})
        </div>
        {allowed.length === 0 ? (
          <div className="text-2xs text-tertiary italic">none</div>
        ) : (
          <ul {...DOCK_LIST("Allowed chats")} className="space-y-1">
            {allowed.map((id) => (
              <li key={id} {...dockRow(`chat:${integration.channel}:${id}`, { shape: "option" })}
                className="flex cursor-pointer items-center justify-between text-2xs">
                <code className="font-mono text-fg">{id}</code>
              </li>
            ))}
          </ul>
        )}
      </div>

      <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-2xs text-tertiary">
        <dt>last poll</dt>
        <dd>{integration.adapter_health?.last_poll_at ?? "—"}</dd>
        <dt>last message</dt>
        <dd>{integration.last_message_at ?? "—"}</dd>
        {integration.last_error && (
          <>
            <dt className="text-error">last error</dt>
            <dd className="text-error">{integration.last_error}</dd>
          </>
        )}
      </dl>

      <ChallengesSection channel={integration.channel} />
      <InSurface surface={surface}>
          <Dock id={`integration-${integration.channel}`} label="Chat functions" containerRef={surface} groups={[]}
            selection={dockSelection} rootRef={coChatActions} />
        </InSurface>
    </section>
  );
}

function ChallengesSection({ channel }: { channel: string }) {
  const qc = useQueryClient();
  const session = getKeyringSession();

  const listQ = useQuery({
    queryKey: ["integrations", channel, "challenges"],
    queryFn: () => integrationsApi.listChallenges(channel, session ?? ""),
    enabled: !!session,
  });

  const [question, setQuestion] = useState("");
  const [patterns, setPatterns] = useState("");

  const add = useMutation({
    mutationFn: async () => {
      if (!session) throw new Error("Keyring locked");
      const pats = patterns
        .split(",")
        .map((p) => p.trim())
        .filter(Boolean);
      if (!question.trim() || pats.length === 0) {
        throw new Error("Question + at least one pattern required");
      }
      return integrationsApi.addChallenge(channel, session, {
        question: question.trim(),
        accepted_patterns: pats,
      });
    },
    onSuccess: () => {
      toast.success("Challenge added");
      setQuestion("");
      setPatterns("");
      qc.invalidateQueries({ queryKey: ["integrations", channel, "challenges"] });
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : "failed"),
  });

  /* ELEMENT MODE: a challenge carries no button; picked, the Dock holds its Remove. HELD BACK with
     an Undo (R5's arm before): the consequence is sharp — "orchestrator dispatches will be refused
     until you add one" when it was the last — so nothing is sent while the toast's Undo is offered,
     and the toast says when it is the last one. */
  const [removed, setRemoved] = useState<number | null>(null);
  const remove = useMutation({
    mutationFn: async (idx: number) => {
      if (!session) throw new Error("Keyring locked");
      return integrationsApi.deleteChallenge(channel, session, idx);
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["integrations", channel, "challenges"] });
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : "failed"),
    onSettled: () => setRemoved(null),
  });
  const dockToast = useDockToast();
  const { ref: coChallengeActions } = useCopresenceTarget("ui:settings.challenge-actions", "Challenge functions");
  const ownRef = useRef<HTMLDivElement | null>(null);
  const { surface, sel } = useListSelection(ownRef);
  const all: IntegrationChallenge[] = listQ.data ?? [];
  const pre = `challenge:${channel}:`;
  const pickedIdx = sel.selected?.key.startsWith(pre) ? Number(sel.selected.key.slice(pre.length)) : null;
  const pickedC = pickedIdx != null && pickedIdx !== removed ? all[pickedIdx] : undefined;
  const items: DockItem[] = pickedC && pickedIdx != null ? [
    { id: "el:remove", icon: Trash2, label: "Remove the challenge — Undo in the toast", member: "ui:settings.challenge-actions",
      disabled: removed !== null,
      onSelect: () => {
        sel.clear("Remove");
        const idx = pickedIdx;
        const last = all.length === 1;
        setRemoved(idx);
        dockToast(last ? "Removed the last challenge — dispatches will be refused" : "Removed the challenge", {
          action: { label: "Undo", onClick: () => setRemoved(null) },
          onGone: (how) => { if (how === "ended") remove.mutate(idx); },
        });
      } },
  ] : [];
  const dockSelection: DockSelection | null = sel.selected && items.length
    ? { key: sel.selected.key, element: sel.selected.element, items, onClear: (how) => sel.clear(how) }
    : null;

  if (!session) {
    return (
      // the same root on both branches: the Dock selection finds its surface from the first paint
      <div ref={ownRef} className="border-t border-border pt-3">
        <div className="text-2xs text-tertiary mb-1">Security challenges</div>
        <div className="text-2xs text-tertiary italic">
          Unlock the keyring (Settings → Keyring) to manage challenges.
          High-stakes intents (orchestrator task, reminder) require at
          least one challenge.
        </div>
      </div>
    );
  }

  const shown = all.map((c, i) => ({ c, i })).filter(({ i }) => i !== removed);

  return (
    <div ref={ownRef} className="border-t border-border pt-3 space-y-3">
      <div className="text-2xs text-tertiary">
        Security challenges ({shown.length})
      </div>
      {shown.length === 0 ? (
        <div className="text-2xs text-warning italic">
          No challenges yet — orchestrator dispatches will be refused until you add one.
        </div>
      ) : (
        <ul {...DOCK_LIST("Security challenges")} className="space-y-1">
          {shown.map(({ c, i }) => (
            <li key={i} {...dockRow(`challenge:${channel}:${i}`, { shape: "option" })} className="cursor-pointer text-2xs">
              <div className="min-w-0">
                <div className="text-fg">{c.question}</div>
                <div className="text-tertiary truncate">
                  patterns: {c.accepted_patterns.join(", ")}
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}

      <div className="space-y-2 rounded border border-border bg-background p-3">
        <div className="text-2xs text-tertiary">Add challenge</div>
        <Input
          placeholder="Question (e.g. capital of France?)"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
        />
        <Input
          placeholder="Accepted patterns, comma-separated (e.g. paris, paris france)"
          value={patterns}
          onChange={(e) => setPatterns(e.target.value)}
        />
        <Button
          size="sm"
          onClick={() => add.mutate()}
          disabled={add.isPending || !question.trim() || !patterns.trim()}
        >
          Add
        </Button>
        <div className="text-2xs text-tertiary">
          Patterns are case-insensitive regex (matched as substring of the answer).
        </div>
      </div>
      <InSurface surface={surface}>
          <Dock id={`challenges-${channel}`} label="Challenge functions" containerRef={surface} groups={[]}
            selection={dockSelection} rootRef={coChallengeActions} />
        </InSurface>
    </div>
  );
}
