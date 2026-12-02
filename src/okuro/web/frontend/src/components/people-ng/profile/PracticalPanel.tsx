/**
 * PRACTICAL — choices, not sliders (spec r3 §2): length, ranked languages with
 * reading comfort, address form per language, formats preferred / never, access
 * needs (own consent step), presentation (the shared PresentationItem; "audio"
 * only as they told you) and the read-only knowledge map.
 *
 * Click controls save on click, like the sliders; clicking the selected choice
 * again clears it. The language list is typed, so it has Save / Discard.
 */

import { useMemo, useState, type ReactNode } from "react";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { ArrowDown, ArrowUp, Plus, Save, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  NONE_FOR_HAT,
  type AccessNeed,
  type AccessNeedsValue,
  type AddressForm,
  type Comfort,
  type EditSource,
  type Format,
  type FormatList,
  type FormatsValue,
  type KnowledgeRow,
  type LanguageEntry,
  type Length,
  type PracticalKey,
  type PracticalOption,
  type PracticalStored,
  type PracticalValues,
  type PresentationValue,
  type Profile,
  type ProfileMeta,
  type ProfileValue,
} from "@/lib/profile-v2-api";
import { ArmButton, Choice, Dash, pill } from "../parts";
import {
  ACCESS_LABEL,
  SOURCE_LABEL,
  addressLanguages,
  FORMAT_LISTS,
  FORMAT_LIST_LABEL,
  formatsPayload,
  normFormats,
  invalidLanguages,
  labelOf,
  languagePayload,
  languageRules,
  moveItem,
  PRESENTATION_WORDS,
  practicalOptions,
  practicalSummary,
  presentationOptions,
  statedOnlyText,
  toggleFormat,
} from "./words";
import { PresentationItem } from "./PresentationItem";
// One date formatter for the leaf: "6 Jul", the year outside the current one (lead ruling, A).
import { listDate, stillTrueText } from "../person/dates";

export type PracticalWrite = <K extends PracticalKey>(key: K, value: PracticalStored<K> | null) => void;

/**
 * "None for this hat" (X2a m12) — only on a hat lens. `isNone`: the hat stores
 * "none", overriding the all-hats value; `onNone` stores it; `onInherit`
 * clears the hat's own value so the all-hats value applies again.
 */
type NoneControl = { isNone: boolean; onNone: () => void; onInherit: () => void; disabled: boolean };

/** What an editor shows for a stored "none": the empty value of its key. */
const EMPTY: { [K in PracticalKey]: PracticalValues[K] | null } = {
  length: null,
  language: [],
  address_form: {},
  formats: { required: [], preferred: [], never: [] },
  access_needs: { needs: [], consent: true },
  presentation: null,
};

function SourceChip({ pv }: { pv: ProfileValue | null | undefined }) {
  if (!pv) return <span className="text-2xs text-fg-subtle">not set</span>;
  // The owner's last interview "Still true", when newer than the value's own date.
  const stillTrue = stillTrueText(pv.updated_at, pv.confirmed_at, (d) => listDate(d));
  return (
    <span className="rounded-full border border-border bg-surface-subtle px-1.5 py-0.5 text-3xs case-label tracking-wider text-fg-subtle">
      {SOURCE_LABEL[pv.source] ?? pv.source}
      {pv.updated_at && ` · ${listDate(pv.updated_at)}`}
      {stillTrue && ` · ${stillTrue}`}
    </span>
  );
}

function Item({
  title,
  hint,
  pv,
  inheritedText,
  none,
  noneInHeader = true,
  children,
}: {
  title: string;
  hint?: string;
  pv?: ProfileValue | null;
  /** On a hat lens with no own value: the all-hats value that applies, in words. */
  inheritedText?: string;
  /** Hat lens only. */
  none?: NoneControl;
  /** False where "none" must sit behind another step (access needs: consent). */
  noneInHeader?: boolean;
  children: ReactNode;
}) {
  return (
    <div className="flex flex-col gap-2 rounded border border-border bg-surface p-2.5">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-xs font-medium text-fg">{title}</span>
        {none?.isNone ? (
          <>
            <span
              className="rounded-full border border-border px-1.5 py-0.5 text-3xs case-label tracking-wider text-fg-muted"
              title="Nothing for this hat: the all-hats value does not apply"
            >
              none for this hat
            </span>
            {pv && <SourceChip pv={pv} />}
          </>
        ) : pv === null && inheritedText ? (
          <span
            className="rounded-full border border-border px-1.5 py-0.5 text-3xs case-label tracking-wider text-fg-subtle"
            title="Not set for this hat: the all-hats value applies"
          >
            from all hats
          </span>
        ) : (
          pv !== undefined && <SourceChip pv={pv} />
        )}
        <span className="flex-1" />
        {none &&
          (none.isNone ? (
            <Button size="xs" variant="ghost" disabled={none.disabled} onClick={none.onInherit}>
              Use all hats
            </Button>
          ) : (
            noneInHeader && (
              <Button size="xs" variant="ghost" disabled={none.disabled} onClick={none.onNone}>
                None for this hat
              </Button>
            )
          ))}
      </div>
      {none?.isNone && (
        <p className="text-2xs text-fg-muted">
          Nothing for this hat{inheritedText ? ` — all hats has ${inheritedText}, which does not apply here` : ""}.
        </p>
      )}
      {!none?.isNone && pv === null && inheritedText && <p className="text-2xs text-fg-muted">All hats: {inheritedText}</p>}
      {hint && <p className="text-2xs text-fg-muted">{hint}</p>}
      {children}
    </div>
  );
}

function LengthItem({
  pv,
  options,
  disabled,
  write,
  inheritedText,
  none,
}: {
  pv: ProfileValue<Length> | null | undefined;
  options: PracticalOption[];
  disabled: boolean;
  write: PracticalWrite;
  inheritedText?: string;
  none?: NoneControl;
}) {
  const current = pv?.value ?? null;
  return (
    <Item title="Length"
      none={none}
      inheritedText={inheritedText} hint="How long a message may take to read. The single owner of the word budget." pv={pv ?? null}>
      <div className="flex flex-wrap gap-1" role="group" aria-label="Length">
        {options.map((o) => (
          <button
            key={o.value}
            type="button"
            disabled={disabled}
            aria-pressed={current === o.value}
            className={pill(current === o.value)}
            onClick={() => write("length", current === o.value ? null : (o.value as Length))}
          >
            {o.label}
          </button>
        ))}
      </div>
    </Item>
  );
}

function LanguagesItem({
  pv,
  comforts,
  rules,
  disabled,
  write,
  inheritedText,
  none,
}: {
  pv: ProfileValue<LanguageEntry[]> | null | undefined;
  comforts: PracticalOption[];
  rules: { pattern: RegExp; max: number };
  disabled: boolean;
  write: PracticalWrite;
  inheritedText?: string;
  none?: NoneControl;
}) {
  // Re-seeded by remount: the parent keys this item on the stored list.
  const stored = useMemo(() => pv?.value ?? [], [pv]);
  const [rows, setRows] = useState<LanguageEntry[]>(stored);
  const dirty = JSON.stringify(languagePayload(rows)) !== JSON.stringify(languagePayload(stored));
  const invalid = invalidLanguages(rows, rules.pattern);
  const full = rows.length >= rules.max;
  const setRow = (i: number, patch: Partial<LanguageEntry>) =>
    setRows((rs) => rs.map((r, j) => (j === i ? { ...r, ...patch } : r)));

  return (
    <Item title="Languages"
      none={none}
      inheritedText={inheritedText} hint="Ranked: the first is the one they work in best." pv={pv ?? null}>
      {rows.length === 0 && (
        <p className="text-2xs text-fg-subtle">
          {none?.isNone
            ? "None for this hat."
            : inheritedText
              ? "Not set for this hat — the all-hats list applies."
              : "No language recorded."}
        </p>
      )}
      <ol className="flex flex-col gap-1.5">
        {rows.map((r, i) => (
          <li key={i} className="flex items-center gap-1.5">
            <span className="w-4 text-right text-2xs text-fg-subtle">{i + 1}</span>
            <Input
              className="h-8 w-20"
              aria-label={`Language ${i + 1} code`}
              placeholder="de"
              aria-invalid={invalid.includes(r.lang.trim()) || undefined}
              value={r.lang}
              onChange={(e) => setRow(i, { lang: e.target.value })}
            />
            <Choice
              className="min-w-0 flex-1"
              value={r.comfort}
              onChange={(v) => setRow(i, { comfort: (v || "fine") as Comfort })}
              options={comforts}
              ariaLabel={`Language ${i + 1} reading comfort`}
            />
            <Button
              size="icon-xs"
              variant="ghost"
              aria-label={`Move language ${i + 1} up`}
              disabled={i === 0}
              onClick={() => setRows((rs) => moveItem(rs, i, i - 1))}
            >
              <ArrowUp />
            </Button>
            <Button
              size="icon-xs"
              variant="ghost"
              aria-label={`Move language ${i + 1} down`}
              disabled={i === rows.length - 1}
              onClick={() => setRows((rs) => moveItem(rs, i, i + 1))}
            >
              <ArrowDown />
            </Button>
            <Button
              size="icon-xs"
              variant="ghost"
              aria-label={`Remove language ${i + 1}`}
              onClick={() => setRows((rs) => rs.filter((_, j) => j !== i))}
            >
              <X />
            </Button>
          </li>
        ))}
      </ol>
      {invalid.length > 0 && (
        <p role="alert" className="text-2xs text-error">
          Not a language tag: {invalid.join(", ")}. Use a code like de or de-CH.
        </p>
      )}
      <div className="flex items-center gap-2">
        <Button
          size="xs"
          variant="ghost"
          disabled={full}
          title={full ? `At most ${rules.max} languages` : undefined}
          onClick={() => setRows((rs) => [...rs, { lang: "", comfort: "fine" }])}
        >
          <Plus className="h-3 w-3" />
          Add language
        </Button>
        <span className="flex-1" />
        {dirty && (
          <Button size="xs" variant="ghost" onClick={() => setRows(stored)}>
            Discard
          </Button>
        )}
        <Button
          size="xs"
          disabled={!dirty || disabled || invalid.length > 0}
          onClick={() => {
            const payload = languagePayload(rows);
            write("language", payload.length ? payload : null);
          }}
        >
          <Save className="h-3 w-3" />
          Save languages
        </Button>
      </div>
    </Item>
  );
}

function AddressItem({
  pv,
  languages,
  forms,
  disabled,
  write,
  inheritedText,
  none,
}: {
  pv: ProfileValue<Record<string, AddressForm>> | null | undefined;
  languages: LanguageEntry[];
  forms: PracticalOption[];
  disabled: boolean;
  write: PracticalWrite;
  inheritedText?: string;
  none?: NoneControl;
}) {
  const stored = pv?.value ?? {};
  const langs = addressLanguages(languages, stored);
  const set = (lang: string, form: AddressForm | null) => {
    const next = { ...stored };
    if (form) next[lang] = form;
    else delete next[lang];
    write("address_form", Object.keys(next).length ? next : null);
  };
  return (
    <Item title="Address form"
      none={none}
      inheritedText={inheritedText} hint="Per language." pv={pv ?? null}>
      {langs.length === 0 ? (
        <p className="text-2xs text-fg-subtle">Add a language above to set its address form.</p>
      ) : (
        <ul className="flex flex-col gap-1.5">
          {langs.map((lang) => {
            const cur = stored[lang] ?? null;
            const orphan = !languagePayload(languages).some((l) => l.lang === lang);
            return (
              <li key={lang} className="flex items-center gap-2">
                <span className="w-12 font-mono text-2xs text-fg">{lang}</span>
                <div className="flex gap-1" role="group" aria-label={`Address form in ${lang}`}>
                  {forms.map((f) => (
                    <button
                      key={f.value}
                      type="button"
                      disabled={disabled}
                      aria-pressed={cur === f.value}
                      className={pill(cur === f.value)}
                      onClick={() => set(lang, cur === f.value ? null : (f.value as AddressForm))}
                    >
                      {f.label}
                    </button>
                  ))}
                </div>
                {orphan && <span className="text-2xs text-fg-subtle">not in the language list</span>}
              </li>
            );
          })}
        </ul>
      )}
    </Item>
  );
}

function FormatsItem({
  pv,
  formats,
  disabled,
  write,
  inheritedText,
  none,
}: {
  pv: ProfileValue<FormatsValue> | null | undefined;
  formats: PracticalOption[];
  disabled: boolean;
  write: PracticalWrite;
  inheritedText?: string;
  none?: NoneControl;
}) {
  const value = normFormats(pv?.value);
  // Every write carries all three lists: a PUT replaces formats whole.
  const toggle = (list: FormatList, f: Format) => write("formats", formatsPayload(toggleFormat(value, list, f)));
  return (
    <Item
      title="Formats"
      none={none}
      inheritedText={inheritedText}
      hint="Each format sits in one list at most. Only these = no other format is used. Preferred: the order you click is the rank."
      pv={pv ?? null}
    >
      {FORMAT_LISTS.map((list) => (
        <div key={list} className="flex flex-col gap-1">
          <span className="text-2xs text-fg-muted">{FORMAT_LIST_LABEL[list]}</span>
          <div className="flex flex-wrap gap-1" role="group" aria-label={`Formats ${FORMAT_LIST_LABEL[list].toLowerCase()}`}>
            {formats.map((f) => {
              const rank = value[list].indexOf(f.value as Format);
              const on = rank >= 0;
              return (
                <button
                  key={f.value}
                  type="button"
                  disabled={disabled}
                  aria-pressed={on}
                  aria-label={`${f.label} — ${FORMAT_LIST_LABEL[list].toLowerCase()}${on && list === "preferred" ? `, rank ${rank + 1}` : ""}`}
                  className={pill(on)}
                  onClick={() => toggle(list, f.value as Format)}
                >
                  {f.label}
                  {on && list === "preferred" && <span className="ml-1 opacity-70">{rank + 1}</span>}
                </button>
              );
            })}
          </div>
        </div>
      ))}
    </Item>
  );
}

/**
 * ACCESS NEEDS — self-stated only, with explicit consent (spec r3 §2). Editing
 * starts behind the two-step arm (no modal): the armed label says what the
 * owner confirms. The write is always `source: stated` with `consent: true`,
 * whatever the edit-source selector says.
 */
function AccessItem({
  pv,
  needsOptions,
  disabled,
  writeAccess,
  personName,
  resetKey,
  inheritedText,
  none,
}: {
  pv: ProfileValue<AccessNeedsValue> | null | undefined;
  needsOptions: PracticalOption[];
  disabled: boolean;
  writeAccess: (value: AccessNeedsValue | null | typeof NONE_FOR_HAT) => void;
  personName: string;
  resetKey: unknown;
  inheritedText?: string;
  none?: NoneControl;
}) {
  // Back to read mode by remount: the parent keys this item on person, lens and value.
  const stored = pv?.value?.needs ?? [];
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<AccessNeed[]>(stored);

  return (
    <Item
      title="Access needs"
      none={none}
      noneInHeader={false}
      inheritedText={inheritedText}
      hint={`Self-stated only. Record them only when ${personName} told you and agreed to it being kept.`}
      pv={pv ?? null}
    >
      {!editing ? (
        <div className="flex flex-wrap items-center gap-2">
          {stored.length ? (
            <span className="text-xs text-fg">
              {stored.map((n) => needsOptions.find((o) => o.value === n)?.label ?? labelOf(ACCESS_LABEL, n)).join(", ")}
            </span>
          ) : (
            <span className="text-2xs text-fg-subtle">
              {none?.isNone ? "None for this hat." : inheritedText ? "Not set for this hat." : "None recorded."}
            </span>
          )}
          <span className="flex-1" />
          <ArmButton
            label={stored.length ? "Change" : "Record access needs"}
            armedLabel={`${personName} stated these and agreed — continue`}
            onConfirm={() => {
              setDraft(stored);
              setEditing(true);
            }}
            resetKey={resetKey}
            pending={disabled}
          />
          {stored.length > 0 && (
            <ArmButton label="Clear" armedLabel="Clear access needs — click again" onConfirm={() => writeAccess(null)} resetKey={resetKey} pending={disabled} />
          )}
        </div>
      ) : (
        <>
          <div className="flex flex-wrap gap-1" role="group" aria-label="Access needs">
            {needsOptions.map((n) => {
              const need = n.value as AccessNeed;
              const on = draft.includes(need);
              return (
                <button
                  key={n.value}
                  type="button"
                  aria-pressed={on}
                  className={pill(on)}
                  onClick={() => setDraft((d) => (on ? d.filter((x) => x !== need) : [...d, need]))}
                >
                  {n.label}
                </button>
              );
            })}
          </div>
          <div className="flex items-center justify-end gap-2">
            {none && !none.isNone && (
              <Button size="xs" variant="ghost" disabled={disabled} onClick={none.onNone}>
                None for this hat
              </Button>
            )}
            <Button size="xs" variant="ghost" onClick={() => setEditing(false)}>
              Cancel
            </Button>
            <Button
              size="xs"
              disabled={disabled}
              onClick={() => writeAccess(draft.length ? { needs: draft, consent: true } : null)}
            >
              <Save className="h-3 w-3" />
              Save as stated, with consent
            </Button>
          </div>
        </>
      )}
    </Item>
  );
}

/**
 * PRESENTATION — the shared editor in a person's frame. Saves on click like
 * the other choices. A self-stated-only option ("audio") is offered only when
 * edits are saved as "They told me" (owner decision 47791378); otherwise the
 * item says why. "None for this hat" works as for every practical key.
 */
function PresentationPracticalItem({
  pv,
  meta,
  source,
  personName,
  disabled,
  write,
  inheritedText,
  none,
}: {
  pv: ProfileValue<PresentationValue> | null | undefined;
  meta: ProfileMeta | undefined;
  source: EditSource;
  personName: string;
  disabled: boolean;
  write: PracticalWrite;
  inheritedText?: string;
  none?: NoneControl;
}) {
  const o = presentationOptions(meta);
  const statedOnly = o.modalities.filter((m) => o.selfStatedOnly.includes(m.value)).map((m) => m.label);
  // CO-PRESENCE: the two pill groups on a person (Edit › Profile › Practical).
  const { ref: coShownRef } = useCopresenceTarget("ui:people.presentation-shown", "Shown");
  const { ref: coDecideRef } = useCopresenceTarget("ui:people.presentation-decide", "Decides by seeing");
  return (
    <Item
      title={PRESENTATION_WORDS.title}
      none={none}
      inheritedText={inheritedText}
      hint={PRESENTATION_WORDS.hint}
      pv={pv ?? null}
    >
      <PresentationItem
        mode="edit"
        value={pv?.value}
        meta={meta}
        disabled={disabled}
        selfStatedAllowed={source === "stated"}
        statedOnlyWhy={statedOnly.length ? statedOnlyText(statedOnly, personName) : undefined}
        onChange={(next) => write("presentation", next)}
        coShown={coShownRef}
        coDecide={coDecideRef}
      />
    </Item>
  );
}

function KnowledgeItem({ rows }: { rows: KnowledgeRow[] }) {
  return (
    <Item title="Knowledge" hint="Read-only — from the survey's knowledge module and existing records.">
      {rows.length === 0 ? (
        <p className="text-2xs text-fg-subtle">No knowledge areas recorded.</p>
      ) : (
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-2xs text-fg-subtle">
              <th className="py-1 pr-2 font-medium">Area</th>
              <th className="py-1 pr-2 font-medium">Depth</th>
              <th className="py-1 pr-2 font-medium">Jargon</th>
              <th className="py-1 pr-2 font-medium">Mode</th>
              <th className="py-1 font-medium">Source</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((k, i) => (
              <tr key={`${k.area}-${i}`} className="border-t border-border">
                <td className="py-1 pr-2 text-fg">{k.area}</td>
                <td className="py-1 pr-2 text-fg-muted">{k.depth ?? <Dash />}</td>
                <td className="py-1 pr-2 text-fg-muted">{k.jargon ?? <Dash />}</td>
                <td className="py-1 pr-2 text-fg-muted">{k.mode ?? <Dash />}</td>
                <td className="py-1 text-fg-subtle">{k.source ?? <Dash />}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Item>
  );
}

export function PracticalPanel({
  practical,
  inherited,
  hatLens = false,
  knowledge,
  meta,
  source,
  saving,
  write,
  writeAccess,
  personName,
  resetKey,
}: {
  practical: Profile["practical"];
  /** On a hat lens: the all-hats practical values (undefined on the all-hats lens). */
  inherited?: Profile["practical"];
  /** The lens is one hat: "None for this hat" is offered. */
  hatLens?: boolean;
  knowledge: KnowledgeRow[];
  meta: ProfileMeta | undefined;
  /** The source edits are saved as — decides whether a self-stated-only option may be written. */
  source: EditSource;
  saving: boolean;
  write: PracticalWrite;
  writeAccess: (value: AccessNeedsValue | null | typeof NONE_FOR_HAT) => void;
  personName: string;
  /** Person + lens: an armed consent never survives a switch. */
  resetKey: unknown;
}) {
  const inh = (key: PracticalKey) =>
    inherited?.[key] ? practicalSummary(key, inherited[key]!.value, meta) || undefined : undefined;
  const none = (key: PracticalKey): NoneControl | undefined =>
    hatLens
      ? {
          isNone: practical[key]?.value === NONE_FOR_HAT,
          onNone: () => (key === "access_needs" ? writeAccess(NONE_FOR_HAT) : write(key, NONE_FOR_HAT)),
          onInherit: () => (key === "access_needs" ? writeAccess(null) : write(key, null)),
          disabled: saving,
        }
      : undefined;
  /** The editors read a real value: a stored "none" shows as an empty one (the chip says none). */
  const own = <K extends PracticalKey>(key: K) => {
    const pv = practical[key];
    return (pv && pv.value === NONE_FOR_HAT ? { ...pv, value: EMPTY[key] } : pv) as
      | ProfileValue<PracticalValues[K]>
      | null
      | undefined;
  };
  const languages = own("language")?.value ?? [];
  return (
    <div className="flex flex-col gap-2">
      <LengthItem
        pv={own("length")}
        none={none("length")}
        inheritedText={inh("length")}
        options={practicalOptions(meta, "length")}
        disabled={saving}
        write={write}
      />
      <LanguagesItem
        key={JSON.stringify(practical.language?.value ?? [])}
        pv={own("language")}
        none={none("language")}
        inheritedText={inh("language")}
        comforts={practicalOptions(meta, "language")}
        rules={languageRules(meta)}
        disabled={saving}
        write={write}
      />
      <AddressItem
        pv={own("address_form")}
        none={none("address_form")}
        inheritedText={inh("address_form")}
        languages={languages}
        forms={practicalOptions(meta, "address_form")}
        disabled={saving}
        write={write}
      />
      <FormatsItem
        pv={own("formats")}
        none={none("formats")}
        inheritedText={inh("formats")}
        formats={practicalOptions(meta, "formats")}
        disabled={saving}
        write={write}
      />
      <AccessItem
        key={`${String(resetKey)}|${JSON.stringify(practical.access_needs?.value ?? null)}`}
        pv={own("access_needs")}
        none={none("access_needs")}
        inheritedText={inh("access_needs")}
        needsOptions={practicalOptions(meta, "access_needs")}
        disabled={saving}
        writeAccess={writeAccess}
        personName={personName}
        resetKey={resetKey}
      />
      <PresentationPracticalItem
        pv={own("presentation")}
        none={none("presentation")}
        inheritedText={inh("presentation")}
        meta={meta}
        source={source}
        personName={personName}
        disabled={saving}
        write={write}
      />
      <KnowledgeItem rows={knowledge} />
    </div>
  );
}
