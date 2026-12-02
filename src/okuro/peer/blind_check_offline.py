# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.blind_check_offline — A2.1, the blind-check transport. Generate a
#   run of unlabelled pairs, render it as one self-contained offline HTML, and
#   import the returned choices into record_outcome, all n per axis at once.
# index: BlindCheckRefused | SubjectNotApproved | UnknownRun | RunClosed |
#   ChoicesRefused | ProfileChanged | GenerationFailed | RUN_TOKEN_PREFIX |
#   generate_run | load_run | imported_runs | public_run |
#   build_blind_check_html | import_run
# AGENT_HEADER_END -->
"""The offline blind check: pairs out as one HTML file, choices back as JSON.

SAME TRANSPORT AS THE SURVEY (owner decision D-PM2): a self-contained file,
vanilla JS, zero network, opened from ``file://``. The respondent reads the
survey's privacy notice and agrees (or declines, which ends it), sees one
unlabelled pair per screen and picks A or B. The page downloads
``{run_id, choices, consent, started_at, answered_at}`` — with the survey's
copy-the-text fallback where downloads are blocked — and the owner imports
that file.

THE ANSWER KEY NEVER LEAVES THE SERVER. ``build_pair`` returns the options
and ``predicted_key`` side by side; only the options and an opaque pair id
go into the page. Which axis a pair tests, and which side the profile
predicts, live in the stored run alone, so neither the HTML nor the file it
downloads can tell the respondent which answer "counts".

WHERE A RUN LIVES: one ``person_questionnaires`` row, token
``blindcheck-<hex>``. It is the table that already holds an outbound form
for one person with its status, lang, sender, consent and fill times, and
the offline survey's intake rows already mark their kind by token prefix
(``offline-``). Being person-keyed, ``person_erase`` removes runs with every
other survey row. The token never appears in the file — the page carries the
row id as its run id — and the survey readers skip the prefix
(``questionnaire_timings``, ``/api/q/{token}``), so a run is neither a
survey fill time nor a form the public route can serve.

WHAT AN IMPORT REFUSES, before it writes anything: no consent; an unknown
run; a run already imported (status is claimed atomically, so a second
import cannot double-count); a choice set with a pair missing or extra, a
value other than A/B, or a count other than ``n`` on any axis; a protocol
other than the ratified one the run was generated under; and a profile that
moved since the pairs were made — choices about a value that is no longer
stored confirm nothing.
"""

from __future__ import annotations

import json
import random
import secrets
from typing import Any, Callable, Optional, Sequence

from okuro.peer.blind_check import (
    BlindCheckProtocol,
    axis_readiness,
    build_pair,
    judgement_from_choice,
    record_outcome,
)

#: Marks a person_questionnaires row as a blind-check run.
RUN_TOKEN_PREFIX = "blindcheck-"
_KIND = "blind_check"


class BlindCheckRefused(ValueError):
    """A run cannot be generated or imported as asked; the message says why."""


class SubjectNotApproved(BlindCheckRefused):
    """Neither approved by the owner nor a synthetic dry-run person."""


class UnknownRun(LookupError):
    """No blind-check run has this id."""


class RunClosed(BlindCheckRefused):
    """The run was already imported (or revoked); a second import is refused."""


class ChoicesRefused(BlindCheckRefused):
    """The returned choices do not match the run's pairs one to one."""


class ProfileChanged(BlindCheckRefused):
    """The stored value moved since the pairs were generated."""


class GenerationFailed(RuntimeError):
    """A pair could not be built; nothing was stored."""


# ── subjects ─────────────────────────────────────────────────────────────


def _subject_kind(person_id: str) -> str:
    """``approved`` or ``synthetic``, else :class:`SubjectNotApproved`.

    Approval is the owner's, in ``measure.blind_check.approved_subjects``;
    a synthetic person is a dry run. Checked at generation AND at import, so
    withdrawing an approval stops a file already sent from writing.
    """
    from okuro.measure.proofs import approved_blind_check_subjects, synthetic_persons

    if person_id in approved_blind_check_subjects():
        return "approved"
    if person_id in synthetic_persons():
        return "synthetic"
    raise SubjectNotApproved(
        f"{person_id!r} is neither approved for a blind check by the owner "
        "(measure.blind_check.approved_subjects in ~/.okuro/config.yaml) nor "
        "tagged 'synthetic' — approving a real person is the owner's decision"
    )


def _stored_value(person_id: str, axis: str) -> Optional[int]:
    from okuro.db import get_db

    row = get_db().fetchone("SELECT cognitive FROM persons WHERE id = ?", (person_id,))
    try:
        sliders = (json.loads((row or {})["cognitive"] or "{}") or {}).get("sliders") or {}
    except (TypeError, KeyError, json.JSONDecodeError):
        return None
    return int(sliders[axis]) if axis in sliders else None


def _distinct(messages: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for m in messages or []:
        text = str(m or "").strip()
        key = " ".join(text.split()).casefold()
        if text and key not in seen:
            seen.add(key)
            out.append(text)
    return out


# ── generate ─────────────────────────────────────────────────────────────


def generate_run(
    person_id: str,
    messages: Sequence[str],
    protocol: BlindCheckProtocol,
    *,
    sender: str,
    lang: str = "en",
    seed: Optional[int] = None,
    provider: Optional[str] = None,
) -> dict[str, Any]:
    """Build ``n`` pairs per testable registered axis and store them as one run.

    ``n`` and the axes come from ``protocol`` alone. Every pair is on a
    different message, across axes too, so no message is shown twice. An
    axis :func:`axis_readiness` refuses is recorded as untestable — reported,
    never tested. All pairs are built before anything is stored: a run with
    a failed pair is not a run.

    ``seed`` fixes which message goes with which pair, each pair's A/B side
    and the screen order, and is stored with the run. The model's wording is
    not reproducible from it.
    """
    protocol.require_ratified("blind_check_offline.generate_run")
    subject = _subject_kind(person_id)

    readiness = {axis: axis_readiness(person_id, axis) for axis in protocol.axes}
    testable = [a for a in protocol.axes if readiness[a] is None]
    untestable = {a: why for a, why in readiness.items() if why}
    if not testable:
        raise BlindCheckRefused(
            f"no registered axis is testable for {person_id}: "
            + "; ".join(f"{a}: {why}" for a, why in untestable.items())
        )

    texts = _distinct(messages)
    needed = protocol.n * len(testable)
    if len(texts) < needed:
        raise BlindCheckRefused(
            f"{needed} distinct messages are needed ({protocol.n} per axis x "
            f"{len(testable)} testable axes, one message per pair), got {len(texts)}"
        )

    seed = secrets.randbelow(2**31) if seed is None else int(seed)
    rng = random.Random(seed)
    picks = rng.sample(range(len(texts)), needed)

    pairs: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    for i, axis in enumerate(testable):
        for j in range(protocol.n):
            mi = picks[i * protocol.n + j]
            built = build_pair(person_id, texts[mi], axis, protocol,
                               seed=rng.randrange(2**31), provider=provider)
            if not built.get("success"):
                raise GenerationFailed(f"pair {len(pairs) + 1} ({axis}): {built.get('error')}")
            options = built["options"]
            if options["A"].strip() == options["B"].strip():
                raise GenerationFailed(
                    f"pair {len(pairs) + 1} ({axis}): both rewrites came back identical, "
                    "so the pair carries no contrast and its answer would measure nothing"
                )
            pid = secrets.token_hex(4)
            while pid in used_ids:
                pid = secrets.token_hex(4)
            used_ids.add(pid)
            pairs.append({"pair_id": pid, "axis": axis, "message_index": mi,
                          "options": {"A": options["A"], "B": options["B"]},
                          "predicted_key": built["predicted_key"]})
    rng.shuffle(pairs)

    record = {
        "kind": _KIND,
        "subject": subject,
        "protocol": {
            "artifact_id": protocol.registered_artifact_id,
            "sha256": protocol.ratified_sha256,
            "n": protocol.n,
            "agreement_threshold": protocol.agreement_threshold,
            "axes": list(protocol.axes),
        },
        "seed": seed,
        "provider": provider,
        "predicted_values": {a: _stored_value(person_id, a) for a in testable},
        "untestable": untestable,
        "messages": texts,
        "pairs": pairs,
    }
    from okuro.db import get_db

    run_id = f"bc-{secrets.token_hex(8)}"
    db = get_db()
    # sent_at stays NULL as on the offline survey's rows: nobody knows when
    # the file is sent. created_at is when the run was generated.
    db.execute(
        """INSERT INTO person_questionnaires (
               id, person_id, token, questions, status, sent_at, lang, sender
           ) VALUES (?, ?, ?, ?, 'sent', NULL, ?, ?)""",
        (run_id, person_id, f"{RUN_TOKEN_PREFIX}{secrets.token_hex(16)}",
         json.dumps(record), lang, sender),
    )
    db.conn.commit()
    return load_run(run_id)


# ── read ─────────────────────────────────────────────────────────────────


def _row_to_run(row: Any) -> dict[str, Any]:
    r = dict(row)
    try:
        r["run"] = json.loads(r.get("questions") or "{}")
    except (TypeError, json.JSONDecodeError):
        r["run"] = {}
    try:
        r["responses"] = json.loads(r["responses"]) if r.get("responses") else None
    except (TypeError, json.JSONDecodeError):
        r["responses"] = None
    r.pop("questions", None)
    r.pop("token", None)
    return r


def load_run(run_id: str) -> dict[str, Any]:
    """One stored run, key included — for the server side only."""
    from okuro.db import get_db

    row = get_db().fetchone(
        "SELECT * FROM person_questionnaires WHERE id = ? AND token LIKE ?",
        (str(run_id or ""), f"{RUN_TOKEN_PREFIX}%"),
    )
    if not row:
        raise UnknownRun(f"no blind-check run {run_id!r}")
    return _row_to_run(row)


def imported_runs(person_id: Optional[str] = None) -> list[dict[str, Any]]:
    """Every imported run, oldest import first — the measurement's input."""
    from okuro.db import get_db

    sql = ("SELECT * FROM person_questionnaires WHERE token LIKE ? AND status = 'applied'")
    params: tuple = (f"{RUN_TOKEN_PREFIX}%",)
    if person_id:
        sql += " AND person_id = ?"
        params += (person_id,)
    sql += " ORDER BY applied_at ASC, id ASC"
    return [_row_to_run(r) for r in get_db().fetchall(sql, params)]


def public_run(run: dict[str, Any]) -> dict[str, Any]:
    """What the page may carry: the run id and each pair's id and two texts.

    A whitelist, not a filter: a field added to the stored run later stays
    on the server unless it is named here.
    """
    return {
        "run_id": run["id"],
        "pairs": [{"pair_id": p["pair_id"], "options": {"A": p["options"]["A"],
                                                        "B": p["options"]["B"]}}
                  for p in (run.get("run") or {}).get("pairs") or []],
    }


# ── the page ─────────────────────────────────────────────────────────────

_TEMPLATE = r"""<!doctype html>
<html lang="__LANG__">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>__TITLE__</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body { margin:0; background:#0c0c0d; color:#e8e8ea;
    font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; }
  .wrap { max-width:640px; margin:0 auto; padding:40px 20px 80px; }
  .eyebrow { font-size:10px; letter-spacing:.12em; text-transform:uppercase; color:#8a8a90; }
  h1 { font-size:24px; margin:4px 0 0; font-weight:600; }
  h2 { font-size:16px; margin:0 0 4px; font-weight:600; color:#e8e8ea; }
  .hint { font-size:13px; color:#8a8a90; margin:0 0 16px; }
  button.btn { min-height:44px; padding:10px 16px; border-radius:8px; border:1px solid #2a2a2e;
    background:#141416; color:#e8e8ea; font-size:14px; cursor:pointer; }
  button.primary { background:#fff; color:#0c0c0d; border-color:#fff; font-weight:600; }
  button.primary:disabled { opacity:.4; cursor:not-allowed; }
  .cards { display:flex; flex-direction:column; gap:10px; }
  .card { display:block; width:100%; text-align:left; border-radius:8px; border:1px solid #2a2a2e;
    background:#141416; color:#b6b6bb; padding:12px 14px; cursor:pointer; font:inherit; }
  .card.on { border-color:#fff; background:rgba(255,255,255,.14); color:#e8e8ea; }
  .card .lbl { display:flex; gap:8px; font-size:12px; letter-spacing:.06em; text-transform:uppercase;
    color:#8a8a90; margin-bottom:6px; }
  .card .ck { width:14px; color:transparent; font-weight:700; }
  .card.on .ck { color:#fff; }
  .card .txt { display:block; font-size:14px; color:#e8e8ea; white-space:pre-wrap; overflow-wrap:anywhere; }
  .notice { border:1px solid #2a2a2e; background:#141416; border-radius:10px; padding:14px; margin-top:4px; }
  .notice dl { margin:0; display:flex; flex-direction:column; gap:10px; }
  .notice dt { font-size:11px; letter-spacing:.08em; text-transform:uppercase; color:#8a8a90; }
  .notice dd { margin:2px 0 0; font-size:13px; line-height:1.45; color:#b6b6bb; }
  .notice .hint { margin:12px 0 0; }
  .glabel { font-size:11px; letter-spacing:.08em; text-transform:uppercase; color:#8a8a90; margin-bottom:8px; }
  .prog { margin-bottom:18px; }
  .prog .step { font-size:11px; letter-spacing:.08em; text-transform:uppercase; color:#8a8a90; margin-bottom:6px; }
  .bar { height:4px; border-radius:999px; background:#141416; overflow:hidden; }
  .bar > div { height:100%; background:#fff; }
  .nav { display:flex; justify-content:space-between; gap:12px; margin-top:28px; }
  .done { border:1px solid #2a4a2e; background:#11210f; border-radius:10px; padding:20px; }
  .done textarea { width:100%; margin-top:8px; padding:10px; border-radius:8px; border:1px solid #2a2a2e;
    background:#0c0c0d; color:#b6b6bb; font:12px/1.45 ui-monospace,SFMono-Regular,Menlo,monospace;
    resize:vertical; }
</style>
</head>
<body>
<div class="wrap">
  <div class="eyebrow" id="eyebrow"></div>
  <h1 id="who"></h1>
  <div id="app"></div>
</div>
<script>
// Every word on this page arrives in COPY (peer.blind_check_i18n, with the
// survey's notice and chrome). RUN holds the run id and, per pair, an opaque
// id and two texts — never the axis, never which side the profile predicts.
const COPY = __COPY_JSON__;
const RUN = __RUN_JSON__;
const META = __META_JSON__;

const T = COPY.ui || {};
const t = (k, fallback) => (T[k] !== undefined ? T[k] : (fallback || ""));
const SENDER = META.sender || "";
const withSender = (s) => String(s == null ? "" : s).split("{sender}").join(SENDER);
const NOTICE = COPY.notice || {};
const PAIRS = RUN.pairs || [];

const S = {
  step: 0,              // 0 = notice, 1..N = pair N
  choices: {},          // pair_id -> "A" | "B"
  consent: null,        // set by agree()
  declined: false,
  startedAt: new Date().toISOString(),
};

const app = document.getElementById("app");
const esc = (s) => String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

function noticeHtml() {
  // The survey's privacy notice, word for word and under its version.
  const N = (k) => esc(withSender(NOTICE[k] || ""));
  const row = (k) => '<div><dt>' + N(k + "_label") + '</dt><dd>' + N(k) + '</dd></div>';
  return '<div class="notice"><div class="glabel">' + N("title") + '</div><dl>' +
    row("who") + row("why") + row("what") + row("keep") + row("rights") + '</dl>' +
    '<p class="hint">' + N("voluntary") + '</p></div>' +
    '<div class="nav" style="margin-top:16px">' +
    '<button class="btn" onclick="decline()">' + N("decline") + '</button>' +
    '<button class="btn primary" onclick="agree()">' + N("agree") + '</button></div>';
}

function pairHtml(i) {
  const p = PAIRS[i];
  const cur = S.choices[p.pair_id];
  // Both sides are built by the same function from the same template: the
  // only thing that differs between A and B is the text.
  const card = (k, label) =>
    '<button class="card' + (cur === k ? ' on' : '') + '" aria-pressed="' + (cur === k) + '" data-choice="' + k + '" onclick="pick(\'' + k + '\')">' +
    '<span class="lbl"><span class="ck">✓</span>' + esc(label) + '</span>' +
    '<span class="txt">' + esc((p.options || {})[k]) + '</span></button>';
  return '<h2>' + esc(t("pair_heading")) + '</h2><p class="hint">' + esc(t("pair_hint")) + '</p>' +
    '<div class="cards">' + card("A", t("version_a", "A")) + card("B", t("version_b", "B")) + '</div>';
}

function render() {
  document.getElementById("eyebrow").textContent = t("eyebrow");
  document.getElementById("who").textContent = META.display_name || t("title");
  if (S.declined) {
    app.innerHTML = '<div class="done"><b>' + esc(NOTICE.declined_title || "") + '</b>' +
      '<div class="hint" style="margin-top:6px">' + esc(NOTICE.declined_body || "") + '</div></div>';
    return;
  }
  if (!PAIRS.length) { app.innerHTML = '<p class="hint">' + esc(t("unavailable")) + '</p>'; return; }
  if (S.step === 0) {
    app.innerHTML = '<h2>' + esc(withSender(t("intro_heading"))) + '</h2>' +
      '<p class="hint">' + esc(withSender(t("intro_hint")).split("{n}").join(String(PAIRS.length))) + '</p>' +
      noticeHtml();
    return;
  }
  const i = S.step - 1;
  const last = i === PAIRS.length - 1;
  const chosen = !!S.choices[PAIRS[i].pair_id];
  const pct = Math.round(((i + 1) / PAIRS.length) * 100);
  let h = '<div class="prog"><div class="step">' +
    esc(t("pair_of", "{i} / {n}").replace("{i}", i + 1).replace("{n}", PAIRS.length)) + '</div>' +
    '<div class="bar"><div style="width:' + pct + '%"></div></div></div>';
  h += pairHtml(i);
  h += '<div class="nav">' +
    (i > 0 ? '<button class="btn" onclick="back()">' + esc(t("back", "Back")) + '</button>' : '<span></span>') +
    '<button class="btn primary" ' + (chosen ? '' : 'disabled') + ' onclick="' + (last ? 'finish()' : 'next()') + '">' +
    esc(last ? t("finish_download", "Finish") : t("next", "Next")) + '</button></div>';
  app.innerHTML = h;
}

// Agreeing records what was agreed to — the notice version, language and
// sender shown — and when. Declining ends it with nothing produced.
window.agree = function () {
  S.consent = {
    agreed: true,
    notice_version: NOTICE.version || "",
    given_at: new Date().toISOString(),
    lang: COPY.lang || "",
    sender: SENDER,
  };
  S.step = 1;
  render();
};
window.decline = function () { S.declined = true; render(); };
window.pick = function (k) {
  if (k !== "A" && k !== "B") return;
  S.choices[PAIRS[S.step - 1].pair_id] = k;
  render();
};
window.next = function () { if (S.step < PAIRS.length) { S.step += 1; render(); window.scrollTo(0, 0); } };
window.back = function () { if (S.step > 1) { S.step -= 1; render(); } };

window.finish = function () {
  const choices = {};
  PAIRS.forEach(p => { if (S.choices[p.pair_id]) choices[p.pair_id] = S.choices[p.pair_id]; });
  const payload = {
    run_id: RUN.run_id,
    choices: choices,
    // The import refuses a file without this record.
    consent: S.consent,
    started_at: S.startedAt,
    answered_at: new Date().toISOString(),
  };
  const fname = "okuro-blind-check-" + RUN.run_id + ".json";
  const text = JSON.stringify(payload, null, 2);

  // Best-effort, as in the survey: a.download is blocked on iOS Safari, in
  // in-app mail browsers and in sandboxed previews. The visible text below
  // is the guarantee; the file is the convenience.
  let downloadOk = false;
  try {
    const blob = new Blob([text], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = fname;
    if (!("download" in a)) throw new Error("no download support");
    document.body.appendChild(a); a.click(); a.remove();
    downloadOk = true;
  } catch (e) { downloadOk = false; }

  app.innerHTML = '<div class="done"><b>' + esc(t("download_title", "Done")) + '</b>' +
    (downloadOk
      ? '<div class="hint" style="margin-top:6px">' +
        esc(t("download_body", "")).replace("{file}", '<b>' + esc(fname) + '</b>') + '</div>'
      : '') +
    '<div class="hint" style="margin-top:14px">' + esc(t("copy_hint", "")) + '</div>' +
    '<textarea id="payload" readonly rows="8" onclick="this.select()">' + esc(text) + '</textarea>' +
    '<button class="btn primary" style="margin-top:8px" onclick="copyPayload()">' +
    esc(t("copy_button", "Copy")) + '</button>' +
    '<span id="copied" class="hint" style="margin-left:10px"></span></div>';
};

window.copyPayload = function () {
  const ta = document.getElementById("payload");
  ta.select();
  ta.setSelectionRange(0, ta.value.length);
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
  if (!ok && navigator.clipboard) {
    navigator.clipboard.writeText(ta.value).then(
      () => { document.getElementById("copied").textContent = t("copied", "Copied"); },
      () => {});
    return;
  }
  document.getElementById("copied").textContent = ok ? t("copied", "Copied") : "";
};

render();
</script>
</body>
</html>
"""


def _script_json(obj: Any) -> str:
    """JSON that cannot close the ``<script>`` it is embedded in.

    The pair texts are model output: a ``</script>`` in one would end the
    script and turn the rest of the page into markup.
    """
    return (
        json.dumps(obj, ensure_ascii=False)
        .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
        .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    )


def build_blind_check_html(
    run: dict[str, Any],
    copy: dict[str, Any],
    *,
    sender: str,
    display_name: Optional[str] = None,
) -> str:
    """One self-contained page for ``run`` (as :func:`load_run` returns it).

    ``copy`` is ``peer.blind_check_i18n.blind_check_copy(lang)``. Only
    :func:`public_run` of the run reaches the page.
    """
    import html as _html

    meta = {"sender": sender or "", "display_name": display_name or ""}
    return (
        _TEMPLATE
        .replace("__LANG__", _html.escape(str(copy.get("lang") or "en")))
        .replace("__TITLE__", _html.escape(str((copy.get("ui") or {}).get("title") or "")))
        .replace("__COPY_JSON__", _script_json(copy))
        .replace("__RUN_JSON__", _script_json(public_run(run)))
        .replace("__META_JSON__", _script_json(meta))
    )


# ── import ───────────────────────────────────────────────────────────────


def _judgements(run: dict[str, Any], choices: Any, n: int) -> dict[str, list[bool]]:
    """``{axis: [judgement, ...]}`` from the returned choices, or ChoicesRefused."""
    pairs = (run.get("run") or {}).get("pairs") or []
    if not isinstance(choices, dict):
        raise ChoicesRefused("choices must be an object of {pair_id: 'A' | 'B'}")
    expected = {p["pair_id"] for p in pairs}
    got = {str(k) for k in choices}
    missing, extra = sorted(expected - got), sorted(got - expected)
    if missing or extra:
        raise ChoicesRefused(
            "the choices do not match the run's pairs"
            + (f"; missing {missing}" if missing else "")
            + (f"; not in this run {extra}" if extra else "")
        )
    by_axis: dict[str, list[bool]] = {}
    for p in pairs:
        try:
            j = judgement_from_choice(choices[p["pair_id"]], p["predicted_key"])
        except ValueError as exc:
            raise ChoicesRefused(f"pair {p['pair_id']}: {exc}") from None
        by_axis.setdefault(p["axis"], []).append(j)
    wrong = {a: len(js) for a, js in by_axis.items() if len(js) != n}
    if wrong:
        raise ChoicesRefused(
            f"the protocol registered n={n} judgements per axis; this run has {wrong} "
            "— a partial or extended run is not a result"
        )
    return by_axis


def import_run(
    payload: dict[str, Any],
    protocol: BlindCheckProtocol,
    *,
    record: Callable[..., dict[str, Any]] = record_outcome,
) -> dict[str, Any]:
    """Score a returned file into ``record_outcome``, every axis with all ``n``.

    Every refusal is raised before the first write. Then the run is claimed
    with one conditional UPDATE (``status 'sent' -> 'applied'``), so two
    imports of the same file cannot both get past it, and only then are the
    outcomes written.
    """
    from okuro.peer.survey_i18n import KNOWN_NOTICE_VERSIONS
    from okuro.peer.survey_intake import fill_times, require_consent

    payload = payload if isinstance(payload, dict) else {}
    # The page shows the v1 survey's notice, so it cites that notice's versions.
    consent = require_consent(payload.get("consent"), known=KNOWN_NOTICE_VERSIONS)
    run = load_run(payload.get("run_id"))
    if run.get("status") != "sent":
        raise RunClosed(
            f"run {run['id']} is {run.get('status')!r}"
            + (f" since {run.get('applied_at')}" if run.get("applied_at") else "")
            + " — a run is imported once, never counted twice"
        )

    stored = run.get("run") or {}
    proto = stored.get("protocol") or {}
    protocol.require_ratified("blind_check_offline.import_run")
    if (proto.get("artifact_id") != protocol.registered_artifact_id
            or proto.get("sha256") != protocol.ratified_sha256):
        raise BlindCheckRefused(
            f"run {run['id']} was generated under pre-registration "
            f"{proto.get('artifact_id')!r} (sha256 {str(proto.get('sha256'))[:12]}), not the "
            f"ratified {protocol.registered_artifact_id!r} (sha256 {protocol.ratified_sha256[:12]})"
        )
    person_id = run["person_id"]
    _subject_kind(person_id)
    by_axis = _judgements(run, payload.get("choices"), protocol.n)

    predicted = stored.get("predicted_values") or {}
    for axis in by_axis:
        why = axis_readiness(person_id, axis)
        now = _stored_value(person_id, axis)
        if why or now != predicted.get(axis):
            raise ProfileChanged(
                f"{axis}: the pairs tested the stored value {predicted.get(axis)!r}, the "
                f"profile now holds {now!r}"
                + (f" ({why})" if why else "")
                + " — choices about a value no longer stored confirm nothing"
            )

    started_at, answered_at = fill_times(payload.get("started_at"), payload.get("answered_at"))
    choices = {str(k): str(v).strip().upper() for k, v in payload["choices"].items()}
    from okuro.db import get_db

    db = get_db()
    cur = db.execute(
        """UPDATE person_questionnaires
              SET status = 'applied', responses = ?, started_at = ?, answered_at = ?,
                  applied_at = datetime('now'), consent_at = ?, notice_version = ?
            WHERE id = ? AND status = 'sent'""",
        (json.dumps({"choices": choices}), started_at, answered_at,
         consent["given_at"], consent["notice_version"], run["id"]),
    )
    db.conn.commit()
    if cur.rowcount != 1:
        raise RunClosed(f"run {run['id']} was imported concurrently — not counted twice")

    outcomes = {
        axis: record(person_id, axis, judgements=js, protocol=protocol)
        for axis, js in by_axis.items()
    }
    db.execute(
        "UPDATE person_questionnaires SET responses = ? WHERE id = ?",
        (json.dumps({"choices": choices,
                     "judgements": by_axis,
                     "outcomes": {a: {k: o[k] for k in ("agreed", "tier", "value", "confidence",
                                                         "verdict")}
                                  for a, o in outcomes.items()}}),
         run["id"]),
    )
    db.conn.commit()
    return {
        "run_id": run["id"],
        "person_id": person_id,
        "subject": stored.get("subject"),
        "outcomes": outcomes,
        "untestable": stored.get("untestable") or {},
    }


__all__ = [
    "BlindCheckRefused",
    "ChoicesRefused",
    "GenerationFailed",
    "ProfileChanged",
    "RUN_TOKEN_PREFIX",
    "RunClosed",
    "SubjectNotApproved",
    "UnknownRun",
    "build_blind_check_html",
    "generate_run",
    "import_run",
    "imported_runs",
    "load_run",
    "public_run",
]
