// <!-- AGENT_HEADER
// role: test
// purpose: Made runs fixtures for tests that render the Made grid: server-shaped
//   runs (media/made_runs — one click's results each, with its models), a page
//   of them, the lightbox's sequence over them, and ONE fetch answer for every
//   /api/made/runs… and /api/made/sequence URL (null for any other URL, so a
//   test's own mock stays in charge of the rest). The grouping is the test's:
//   a fixture names its runs; loneRuns makes each result a run of one.
// index: runOf | loneRuns | runsPage | sequenceOf | madeRunsAnswer
// AGENT_HEADER_END -->
import type { MadeItem, MadeRun, MadeRunsPage, MadeSequence } from "@/lib/make-api";
import { NO_MODEL } from "@/lib/made-days";

/** A run of these results, its models counted from their `model`. */
export function runOf(key: string, items: readonly MadeItem[], o: Partial<MadeRun> = {}): MadeRun {
  const models: MadeRun["models"] = [];
  for (const it of items) {
    const m = it.model ?? { id: null, name: NO_MODEL, cloud: false };
    const hit = models.find((x) => x.id === m.id && x.name === m.name);
    if (hit) hit.count += 1;
    else models.push({ ...m, count: 1 });
  }
  const [kind = "item", ...ref] = key.split(":");
  return {
    key, kind: kind as MadeRun["kind"], ref: ref.join(":"), name: null, made_at: items[0]?.made_at ?? null,
    count: items.length, total: null, models, items: [...items], next: null, group: null, ...o,
  };
}

/** Each result a run of its own (what the server says of results with no run link). */
export const loneRuns = (items: readonly MadeItem[]): MadeRun[] => items.map((it) => runOf(`item:${it.id}`, [it]));

export function runsPage(runs: readonly MadeRun[], o: Partial<MadeRunsPage> = {}): MadeRunsPage {
  const entries = runs.reduce((n, r) => n + r.count, 0);
  return { runs: [...runs], next: null, runs_total: runs.length, total: entries, entries, ...o };
}

/** GET /api/made/sequence over these runs, as media/made_runs.neighbours answers. */
export function sequenceOf(runs: readonly MadeRun[], url: string): MadeSequence {
  const u = new URL(url, "http://okuro.test");
  const id = u.searchParams.get("id");
  const run = u.searchParams.get("run");
  const seq = runs.flatMap((r) => r.items.map((it) => ({ run: r.key, id: it.id })));
  let i = seq.findIndex((e) => e.run === run && e.id === id);
  if (i < 0) i = seq.findIndex((e) => e.id === id);
  if (i < 0) return { index: null, total: seq.length };
  const at = (k: number) => seq[((k % seq.length) + seq.length) % seq.length]!;
  const starts: number[] = [];
  let n = 0;
  for (const r of runs) {
    starts.push(n);
    n += r.items.length;
  }
  const ri = runs.findIndex((r) => r.key === seq[i]!.run);
  const here = runs[ri]!;
  const runAt = (k: number) => at(starts[((k % runs.length) + runs.length) % runs.length]!);
  return {
    index: i, total: seq.length, at: at(i), prev: at(i - 1), next: at(i + 1),
    run: { key: here.key, kind: here.kind, index: i - starts[ri]!, count: here.items.length },
    runs: { index: ri, count: runs.length, prev: runAt(ri - 1), next: runAt(ri + 1) },
  };
}

/** The answer to a Made runs URL over these runs — a page, a run's rest, its
 *  ids, the sequence — or null when the URL is none of them. */
export function madeRunsAnswer(url: string, runs: readonly MadeRun[]): unknown | null {
  if (url.startsWith("/api/made/sequence")) return sequenceOf(runs, url);
  const path = url.split("?")[0]!;
  if (path === "/api/made/runs") return runsPage(runs);
  const m = /^\/api\/made\/runs\/([^/]+)(\/ids)?$/.exec(path);
  if (!m) return null;
  const run = runs.find((r) => r.key === decodeURIComponent(m[1]!));
  if (m[2]) {
    return { ids: run?.items.map((it) => it.id) ?? [],
      models: Object.fromEntries((run?.items ?? []).filter((it) => it.model?.id).map((it) => [it.id, it.model!.id])) };
  }
  return { key: run?.key ?? "", count: run?.count ?? 0, items: [], next: null };
}
