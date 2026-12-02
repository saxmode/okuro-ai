// <!-- AGENT_HEADER
// role: code
// purpose: Made's grid cut by DAY (Made B, owner ruling 76d9ad75; report
//   092fe06a §5 W7): "what did I just make?" is the top band. Each band says
//   its day ("Today", "Yesterday", "Sat 31 Oct"), how many results it holds
//   and how many each model made, most first. Days are the viewer's own
//   (local) calendar days. Since Made runs (owner 2026-11-04) a band holds
//   RUNS — one click's results each — in the server's order (newest first),
//   so a band is a run of consecutive runs, cut by the day of each run's
//   newest result.
// index: DayBand | dayBands | dayLabel | NO_MODEL
// AGENT_HEADER_END -->
import type { MadeRun } from "./make-api";
import { parseWhen } from "./make-words";

export interface DayBand {
  /** the local day, YYYY-MM-DD ("" = no date known) */
  day: string;
  label: string;
  /** results in the band (a run counts each of its results) */
  count: number;
  /** results per model, most first */
  models: { name: string; n: number }[];
  runs: MadeRun[];
}

const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
/** a run whose record names no model at all (a transcript, an import) */
export const NO_MODEL = "no model recorded";

function localDay(d: Date): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

/** "Today" · "Yesterday" · "Sat 31 Oct" · "Sat 31 Oct 2025". */
export function dayLabel(d: Date, now: Date = new Date()): string {
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(now) - day(d)) / 86_400_000);
  if (diff === 0) return "Today";
  if (diff === 1) return "Yesterday";
  const base = `${DAYS[d.getDay()]} ${d.getDate()} ${MONTHS[d.getMonth()]}`;
  return d.getFullYear() === now.getFullYear() ? base : `${base} ${d.getFullYear()}`;
}

/** The runs cut by the day their newest result was made, in their order. */
export function dayBands(runs: readonly MadeRun[], now: Date = new Date()): DayBand[] {
  const out: DayBand[] = [];
  for (const r of runs) {
    const when = r.made_at ? parseWhen(r.made_at) : null;
    const day = when ? localDay(when) : "";
    let band = out.at(-1);
    if (!band || band.day !== day) {
      band = { day, label: when ? dayLabel(when, now) : "Date not recorded", count: 0, models: [], runs: [] };
      out.push(band);
    }
    band.runs.push(r);
    band.count += r.count;
    const models = r.models.length ? r.models : [{ name: NO_MODEL, count: r.count }];
    for (const m of models) {
      const name = m.name || NO_MODEL;
      const hit = band.models.find((x) => x.name === name);
      if (hit) hit.n += m.count;
      else band.models.push({ name, n: m.count });
    }
  }
  for (const b of out) b.models.sort((x, y) => y.n - x.n);
  return out;
}
