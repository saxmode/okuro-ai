# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.profile_v2.selfform_html — render selfform.form() into ONE
#   self-contained offline page (file://, no network, CSP default-src 'none')
#   that exports the respondent's answers as a JSON file.
# index: CSP | _TEMPLATE | render
# AGENT_HEADER_END -->
"""The offline page of the profile v2 self-service form (contract r2, F2).

RENDERS, NEVER DEFINES. Every step, option, pole, sample, label and scale
value arrives on ``selfform.form()``; the template holds no key, no option
value and no respondent-facing sentence. tests/peer/test_selfform_html.py
refuses a second definition (a slider key, an option value or a catalogue
string inside the template).

NOTHING LEAVES THE DEVICE BY ITSELF. No fetch, no beacon, no storage. The
CSP below forbids any network load; the page ends with a download plus a
copy-the-text fallback (downloads fail in in-app browsers and email
previews — the v1 survey's lesson, reused).

ACCESSIBILITY IS ACCEPTANCE (critique M11). Native radios and checkboxes in
fieldset/legend, samples tied to their radio by aria-describedby, focus
moved to each step's heading and document.title updated per step, a polite
live region for progress, notes and "Copied", visible focus >= 3:1, targets
>= 24 px, light and dark from prefers-color-scheme, body >= 16 px, no
motion under prefers-reduced-motion. Unlike the v1 template, focus outlines
are never removed. Checked headless by tests/peer/test_selfform_walk.py.

TWO DECISIONS, PLUS NEXT. A slider is two choices (a card or "Either is
fine"; then "A bit" / "Clearly"), confirmed with Next. The page never
advances by itself when a radio changes: WCAG 3.2.2 (On Input).
"""

from __future__ import annotations

import html
from typing import Any

from okuro.peer.blind_check_offline import _script_json

CSP = ("default-src 'none'; style-src 'unsafe-inline'; "
       "script-src 'unsafe-inline'; img-src data:")

_TEMPLATE = r"""<!doctype html>
<html lang="__LANG__">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="__CSP__">
<meta name="referrer" content="no-referrer">
<title>__TITLE__</title>
<style>
  :root {
    color-scheme: light dark;
    --bg: #ffffff; --fg: #1a1a1f; --muted: #50505a; --line: #767680;
    --card: #f4f4f6; --on: #e7eefc; --onl: #0b57d0; --focus: #0b57d0;
    --accent: #1a1a1f; --accent-fg: #ffffff; --err: #b3261e; --ok: #1e6b34;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #0f0f11; --fg: #ececef; --muted: #b0b0b8; --line: #8a8a94;
      --card: #1a1a1e; --on: #1c2b47; --onl: #8ab4f8; --focus: #8ab4f8;
      --accent: #ececef; --accent-fg: #0f0f11; --err: #f2b8b5; --ok: #9fd8a8;
    }
  }
  * { box-sizing: border-box; }
  [hidden] { display: none !important; }
  html { -webkit-text-size-adjust: 100%; }
  body { margin: 0; background: var(--bg); color: var(--fg);
    font: 1.0625rem/1.55 system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif; }
  .wrap { max-width: 760px; margin: 0 auto; padding: 24px 16px 64px; }
  h1 { font-size: 1.5rem; line-height: 1.25; margin: 0 0 20px; }
  h2 { font-size: 1.3125rem; line-height: 1.3; margin: 0 0 8px; }
  h3 { font-size: 1.0625rem; margin: 20px 0 4px; }
  h2:focus { outline: none; }
  h2:focus-visible { outline: 3px solid var(--focus); outline-offset: 4px; }
  p { margin: 0 0 12px; }
  .lead { font-size: 1.125rem; }
  .hint, .muted { color: var(--muted); }
  :focus-visible { outline: 3px solid var(--focus); outline-offset: 2px; }
  .prog { margin: 0 0 16px; }
  .prog .step { margin: 0 0 6px; font-size: .9375rem; color: var(--muted); }
  .bar { height: 8px; border-radius: 999px; border: 1px solid var(--line); overflow: hidden; }
  .bar > div { height: 100%; background: var(--onl); transition: width .25s ease; }
  .box { border: 1px solid var(--line); background: var(--card); border-radius: 12px; padding: 14px 16px; margin: 12px 0 16px; }
  .box p:last-child { margin-bottom: 0; }
  fieldset { border: 0; padding: 0; margin: 16px 0; min-width: 0; }
  legend { padding: 0; margin: 0 0 8px; font-weight: 600; font-size: 1.0625rem; }
  .opts, .stack { display: flex; flex-direction: column; gap: 8px; }
  .seg { display: flex; flex-wrap: wrap; gap: 8px; }
  .opt { display: flex; align-items: flex-start; gap: 10px; min-height: 44px; padding: 9px 12px;
    border: 1px solid var(--line); border-radius: 10px; background: var(--bg); cursor: pointer; }
  .seg .opt { flex: 1 1 140px; }
  .opt:has(input:checked) { border-color: var(--onl); background: var(--on); box-shadow: inset 0 0 0 1px var(--onl); }
  .opt label { cursor: pointer; flex: 1; }
  .opt .desc { color: var(--muted); }
  input[type=radio], input[type=checkbox] { width: 24px; height: 24px; margin: 1px 0 0; flex: 0 0 24px; accent-color: var(--onl); cursor: pointer; }
  .pair { display: grid; gap: 12px; }
  @media (min-width: 720px) { .pair { grid-template-columns: 1fr 1fr; } }
  .card { border: 2px solid var(--line); border-radius: 12px; padding: 12px; background: var(--card); cursor: pointer; }
  .card:has(input:checked) { border-color: var(--onl); background: var(--on); }
  .card:has(input:focus-visible) { outline: 3px solid var(--focus); outline-offset: 2px; }
  .card .opt, .card .opt:has(input:checked) { border: 0; padding: 0; min-height: 0; background: transparent; box-shadow: none; }
  .card .opt label { font-weight: 600; }
  .sample { margin: 10px 0 0; white-space: pre-line; overflow-wrap: anywhere; }
  .sample svg { display: block; margin-top: 8px; max-width: 100%; height: auto; }
  .either { margin-top: 12px; }
  .scenario { border-left: 4px solid var(--onl); padding: 4px 0 4px 12px; margin: 8px 0 16px; }
  .scenario h3 { margin-top: 0; }
  .scenario p { margin: 4px 0 0; }
  summary { cursor: pointer; padding: 10px 0; color: var(--fg); text-decoration: underline; text-underline-offset: 3px; }
  .chips { display: flex; flex-wrap: wrap; gap: 8px; }
  .chip { min-height: 44px; padding: 8px 14px; border-radius: 999px; border: 1px solid var(--line);
    background: var(--bg); color: var(--fg); font: inherit; cursor: pointer; }
  .chip[aria-pressed=true] { border-color: var(--onl); background: var(--on); font-weight: 600; box-shadow: inset 0 0 0 1px var(--onl); }
  .row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .row input { flex: 1 1 180px; }
  .other { margin-top: 14px; }
  .other label, .field label { display: block; margin-bottom: 6px; font-weight: 600; }
  .field { margin: 16px 0; }
  input[type=text], input[type=email], input:not([type]), textarea {
    width: 100%; min-height: 44px; padding: 10px 12px; border-radius: 10px; border: 1px solid var(--line);
    background: var(--bg); color: var(--fg); font: inherit; }
  textarea { min-height: 160px; font: .875rem/1.45 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; resize: vertical; }
  ol.ranked { padding-left: 1.4em; margin: 8px 0; }
  ol.ranked li { margin: 0 0 12px; }
  ol.ranked fieldset { margin: 4px 0 8px; }
  .matrix { margin: 16px 0; }
  .mgrid { display: grid; grid-template-columns: minmax(0, 1fr) repeat(var(--cols, 3), 3.75rem); gap: 4px; align-items: center; }
  .mhead span { font-size: .875rem; line-height: 1.25; font-weight: 600; text-align: center; color: var(--muted); }
  .mrow { margin: 0; padding: 4px 0; border-top: 1px solid var(--line); }
  .mrow .rl { font-weight: 600; padding-right: 8px; overflow-wrap: anywhere; }
  .cell { display: flex; justify-content: center; align-items: center; min-height: 44px; border-radius: 8px; cursor: pointer; }
  .cell:has(input:checked) { background: var(--on); box-shadow: inset 0 0 0 2px var(--onl); }
  .rowbtn { display: flex; flex-wrap: wrap; gap: 8px; }
  .check { display: flex; align-items: flex-start; gap: 10px; margin: 12px 0; }
  .check label { cursor: pointer; }
  .check .hint { display: block; margin: 2px 0 0; }
  .btn { min-height: 44px; padding: 10px 18px; border-radius: 10px; border: 1px solid var(--line);
    background: var(--bg); color: var(--fg); font: inherit; cursor: pointer; }
  .btn.primary { background: var(--accent); color: var(--accent-fg); border-color: var(--accent); font-weight: 600; }
  .btn.small { min-height: 36px; padding: 6px 12px; font-size: .9375rem; }
  .link { min-height: 44px; padding: 10px 4px; background: none; border: 0; color: var(--fg);
    font: inherit; text-decoration: underline; text-underline-offset: 3px; cursor: pointer; }
  .nav { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 12px; margin-top: 24px; }
  .nav2 { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 12px; margin-top: 12px; }
  .err { color: var(--err); font-weight: 600; margin: 8px 0 0; }
  .note { border-left: 4px solid var(--onl); padding: 4px 0 4px 12px; }
  .ok { color: var(--ok); font-weight: 600; }
  ul.recap { list-style: none; padding: 0; margin: 12px 0; display: flex; flex-direction: column; gap: 8px; }
  ul.recap li { display: flex; justify-content: space-between; align-items: center; gap: 12px;
    border: 1px solid var(--line); border-radius: 10px; padding: 8px 8px 8px 12px; }
  ul.recap li span { flex: 1; }
  .sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden;
    clip: rect(0 0 0 0); white-space: nowrap; border: 0; }
  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after { transition: none !important; animation: none !important; scroll-behavior: auto !important; }
  }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1 id="title">__TITLE__</h1>
  </header>
  <main>
    <noscript><p>__NOSCRIPT__</p></noscript>
    <div id="progress" class="prog" aria-live="polite"></div>
    <div id="app"></div>
    <div id="live" class="sr-only" aria-live="polite"></div>
  </main>
</div>
<script>
"use strict";
(function () {
// Everything the page shows and asks comes from selfform.form(): steps,
// options, poles, samples, the scale, the cross-rules, every sentence. This
// script only draws it and collects answers. tests/peer/test_selfform_html.py
// refuses a key, an option value or a sentence written here.
const FORM = __FORM_JSON__;
const UI = FORM.ui || {};
const SENDER = FORM.sender || "";
const ALL = FORM.steps || [];
const SCALE = FORM.scale || {};
const CROSS = (FORM.rules || {}).cross || [];
const ENVELOPE = FORM.payload || {};
const RECAP = (ALL.find(function (s) { return s.kind === "recap"; }) || {}).recap || {};
const FIRST_SLIDER = ALL.findIndex(function (s) { return s.kind === "slider"; });
const app = document.getElementById("app");
const progressEl = document.getElementById("progress");
const live = document.getElementById("live");

// ── text ──────────────────────────────────────────────────────────────
const esc = function (s) {
  return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
};
const cap = function (s) { s = String(s || ""); return s ? s.charAt(0).toLocaleUpperCase(FORM.lang) + s.slice(1) : s; };
// {placeholder} filling. A placeholder that opens the sentence is capitalised
// (a language name that opens a question in Italian or French), anywhere
// else left as is.
function fill(tpl, vars) {
  const v = Object.assign({ sender: SENDER }, vars || {});
  return String(tpl == null ? "" : tpl).replace(/\{(\w+)\}/g, function (m, k, off) {
    if (!(k in v)) return m;
    return off === 0 ? cap(String(v[k])) : String(v[k]);
  });
}
const t = function (k, vars) { return fill(UI[k], vars); };
const paras = function (text) {
  return String(text || "").split(/\n\n+/).map(function (p) { return "<p>" + esc(fill(p)) + "</p>"; }).join("");
};
let DN = null;
try { DN = new Intl.DisplayNames([FORM.lang], { type: "language" }); } catch (e) { DN = null; }
function langName(tag) { let n = null; try { n = DN && DN.of(tag); } catch (e) { n = null; } return n || tag; }
function primary(tag) { return String(tag).split("-")[0].toLowerCase(); }
function rid() {
  const b = new Uint8Array(16);
  crypto.getRandomValues(b);
  return Array.from(b, function (x) { return x.toString(16).padStart(2, "0"); }).join("");
}

// ── state (memory only: nothing is stored on the device) ─────────────────
const S = {
  i: 0, started: new Date().toISOString(), rid: rid(), consent: null, declined: false,
  subject: { display_name: "", email: "" },
  pick: {}, strength: {}, seen: {}, single: {},
  langs: [], address: {}, fmt: {}, fmtOrder: [],
  agree: false, agreeAt: null, needs: [], withdraw: false,
  more: null, ret: false, exported: false, downloaded: false,
  err: null, notes: [], text: "", fname: "",
};

const byKind = function (k) { return ALL.find(function (s) { return s.kind === k; }); };
const idxOf = function (pred) { return ALL.findIndex(pred); };
const sliders = function () { return ALL.filter(function (s) { return s.kind === "slider"; }); };
const optLabel = function (st, v) { const o = ((st && st.options) || []).find(function (x) { return x.value === v; }); return o ? o.label : v; };
function stepName(st) { return st.name || t("step_" + st.kind) || st.title || st.question || st.id; }

function addressLangs() {
  const st = byKind("address_form");
  const words = (st && st.address_words) || {};
  const out = [], seen = {};
  S.langs.forEach(function (l) {
    const p = primary(l.lang);
    if (words[p] && !seen[p]) { seen[p] = 1; out.push({ p: p, tag: l.lang, words: words[p] }); }
  });
  return out;
}
function visible(st) {
  if (!st) return false;
  if (st.kind === "identity") return !!FORM.blank;
  if (st.kind === "address_form") return addressLangs().length > 0;
  if (st.tier === "optional") return S.more === true;
  return true;
}
// The 1–5 value: the card, then how much. The "either" answer is the
// scale's middle; a skip is no value at all.
function sliderValue(st) {
  const p = S.pick[st.id];
  if (p === "either") return SCALE.either;
  const s = S.strength[st.id];
  if (s && SCALE[p] && typeof SCALE[p] === "object") return SCALE[p][s];
  return undefined;
}
function strengths(p) {
  const scale = SCALE[p] || {};
  return Object.keys(scale).sort(function (a, b) {
    return Math.abs(scale[a] - SCALE.either) - Math.abs(scale[b] - SCALE.either);
  });
}
// Answers that are a payload list; the remaining one stores nothing.
const FMT_LISTS = ["preferred", "never"];
function fmtNeutral(st) { return ((st && st.answers) || []).find(function (a) { return FMT_LISTS.indexOf(a) < 0; }); }
function setFmt(c, a) {
  S.fmtOrder = S.fmtOrder.filter(function (x) { return x !== c; });
  if (FMT_LISTS.indexOf(a) < 0) { delete S.fmt[c]; return; }
  S.fmt[c] = a;
  if (a === "preferred") S.fmtOrder.push(c);
}
// The cross-rules between access needs and formats (form.rules.cross). The
// later, more specific statement — the access need — wins, visibly.
function enforceCross() {
  const msgs = [];
  if (!S.agree || S.withdraw) return msgs;
  CROSS.forEach(function (r) {
    if (S.needs.indexOf(r.need) < 0) return;
    if (r.rule === "never" && S.fmt[r.container] !== "never") { setFmt(r.container, "never"); msgs.push(t("fmt_note_" + r.need)); }
    if (r.rule === "not_never" && S.fmt[r.container] === "never") { setFmt(r.container, null); msgs.push(t("fmt_note_" + r.need)); }
  });
  return msgs;
}
function say(msg) { live.textContent = ""; if (msg) setTimeout(function () { live.textContent = msg; }, 30); }

// ── building blocks ──────────────────────────────────────────────────────
function head(title, hint) {
  return '<h2 id="h" tabindex="-1">' + esc(title) + '</h2>' + (hint ? '<p class="hint">' + esc(hint) + '</p>' : '');
}
function radio(id, name, value, label, checked, attrs, desc) {
  return '<div class="opt"><input type="radio" id="' + esc(id) + '" name="' + esc(name) + '" value="' + esc(value) + '"' +
    (checked ? " checked" : "") + " " + (attrs || "") + '><label for="' + esc(id) + '">' + esc(label) +
    (desc ? ' <span class="desc">(' + esc(desc) + ')</span>' : '') + '</label></div>';
}
function check(id, label, checked, attrs, hint) {
  return '<div class="check"><input type="checkbox" id="' + esc(id) + '"' + (checked ? " checked" : "") + " " + (attrs || "") +
    (hint ? ' aria-describedby="' + esc(id) + '-h"' : '') + '><div><label for="' + esc(id) + '">' + esc(label) + '</label>' +
    (hint ? '<span class="hint" id="' + esc(id) + '-h">' + esc(hint) + '</span>' : '') + '</div></div>';
}
function errP(id, msg) { return '<p id="' + id + '" class="err"' + (msg ? '' : ' hidden') + '>' + esc(msg) + '</p>'; }
function notesHtml() { return '<div id="notes">' + S.notes.map(function (n) { return '<p class="note">' + esc(n) + '</p>'; }).join("") + '</div>'; }
function chartSvg(bars) {
  const max = Math.max.apply(null, bars.map(function (b) { return Number(b.value) || 0; }).concat([1]));
  const labelW = 110, barW = 150, rowH = 30, h = bars.length * rowH;
  const rows = bars.map(function (b, i) {
    const y = i * rowH, w = Math.max(2, Math.round(barW * (Number(b.value) || 0) / max));
    return '<text x="0" y="' + (y + 19) + '" fill="currentColor" font-size="15">' + esc(b.label) + '</text>' +
      '<rect x="' + labelW + '" y="' + (y + 6) + '" width="' + w + '" height="18" rx="3" fill="currentColor" opacity=".75"></rect>' +
      '<text x="' + (labelW + w + 8) + '" y="' + (y + 19) + '" fill="currentColor" font-size="15" font-weight="600">' + esc(b.value) + '</text>';
  }).join("");
  const list = bars.map(function (b) { return b.label + " " + b.value; }).join(", ");
  return '<svg role="img" aria-label="' + esc(t("chart_label", { list: list })) + '" viewBox="0 0 ' + (labelW + barW + 40) + ' ' + h +
    '" width="' + (labelW + barW + 40) + '" height="' + h + '">' + rows + '</svg>';
}

// ── one renderer per step KIND (the form decides which steps exist) ──────
const BODY = {};
BODY.notice = function () {
  return head(t("notice_title")) +
    '<p class="lead">' + esc(t("time_core")) + '</p>' +
    '<p class="muted">' + esc(t("intro_kept")) + '</p>' +
    '<section class="box" aria-labelledby="h">' + paras((FORM.notice || {}).text) + '</section>' +
    '<div class="nav"><button type="button" class="btn" data-act="decline">' + esc(t("decline")) + '</button>' +
    '<button type="button" class="btn primary" data-act="agree">' + esc(t("agree")) + '</button></div>';
};
BODY.identity = function () {
  const bad = S.err === "name";
  return head(t("identity_title"), t("identity_hint")) +
    '<div class="field"><label for="f-name">' + esc(t("name_label")) + '</label>' +
    '<input id="f-name" type="text" data-k="display_name" autocomplete="name" required aria-required="true" aria-describedby="f-name-err"' +
    (bad ? ' aria-invalid="true"' : '') + ' value="' + esc(S.subject.display_name) + '">' +
    errP("f-name-err", bad ? t("name_required") : "") + '</div>' +
    '<div class="field"><label for="f-email">' + esc(t("email_label")) + '</label>' +
    '<p class="hint" id="f-email-h">' + esc(t("email_hint")) + '</p>' +
    '<input id="f-email" type="email" data-k="email" autocomplete="email" aria-describedby="f-email-h" value="' + esc(S.subject.email) + '"></div>';
};
BODY.language = function (st) {
  const max = st.max || 6;
  const picked = function (tag) { return S.langs.some(function (l) { return l.lang.toLowerCase() === tag.toLowerCase(); }); };
  let h = head(stepName(st)) + '<p class="lead">' + esc(st.title) + '</p>' + (st.hint ? '<p class="hint">' + esc(st.hint) + '</p>' : '');
  h += '<fieldset><legend>' + esc(t("lang_pick_legend")) + '</legend><div class="chips">' +
    (st.choices || []).map(function (tag) {
      const on = picked(tag);
      return '<button type="button" class="chip" data-act="lang-toggle" data-tag="' + esc(tag) + '" aria-pressed="' + on + '">' +
        (on ? '<span aria-hidden="true">✓ </span>' : '') + esc(cap(langName(tag))) + '</button>';
    }).join("") + '</div>' +
    '<div class="other"><label for="f-other">' + esc(t("lang_other_label")) + '</label><div class="row">' +
    '<input id="f-other" type="text" autocomplete="off" spellcheck="false" aria-describedby="f-other-err">' +
    '<button type="button" class="btn" data-act="lang-add">' + esc(t("lang_add")) + '</button></div>' +
    errP("f-other-err", S.err === "other" ? t("lang_other_invalid") : (S.err === "max" ? t("lang_max", { max: max }) : "")) +
    '</div></fieldset>';
  if (S.langs.length) {
    h += '<h3>' + esc(t("lang_ranked")) + '</h3><p class="hint">' + esc(t("lang_first_note")) + '</p><ol class="ranked">' +
      S.langs.map(function (l, i) {
        const nm = cap(langName(l.lang));
        return '<li><fieldset><legend>' + esc(t("lang_comfort_legend", { lang: langName(l.lang) })) + '</legend><div class="seg">' +
          (st.options || []).map(function (o) {
            return radio("c-" + i + "-" + o.value, "comfort-" + i, o.value, o.label, l.comfort === o.value, 'data-act="comfort" data-i="' + i + '"');
          }).join("") + '</div></fieldset><div class="rowbtn">' +
          (i > 0 ? '<button type="button" class="btn small" data-act="lang-up" data-i="' + i + '">' + esc(t("lang_up", { lang: nm })) + '</button>' : '') +
          '<button type="button" class="btn small" data-act="lang-rm" data-i="' + i + '">' + esc(t("lang_remove", { lang: nm })) + '</button></div></li>';
      }).join("") + '</ol>';
  }
  return h + errP("lang-err", S.err === "comfort" ? t("lang_need_comfort") : "");
};
BODY.address_form = function (st) {
  return head(stepName(st)) + '<p class="lead">' + esc(st.title) + '</p>' + (st.hint ? '<p class="hint">' + esc(st.hint) + '</p>' : '') +
    addressLangs().map(function (a) {
      return '<fieldset><legend>' + esc(t("address_legend", { lang: langName(a.tag) })) + '</legend><div class="seg">' +
        (st.options || []).map(function (o) {
          return radio("a-" + a.p + "-" + o.value, "addr-" + a.p, o.value, a.words[o.value] || o.label,
            (S.address[a.p] || {}).form === o.value, 'data-act="addr" data-p="' + esc(a.p) + '" data-tag="' + esc(a.tag) + '"',
            a.words[o.value] ? o.label : "");
        }).join("") + '</div></fieldset>';
    }).join("");
};
// A matrix: one row per container, one column per answer. Each row is a
// fieldset (its legend is the container); each radio is named by its answer.
BODY.formats = function (st) {
  const answers = st.answers || [];
  const neutral = fmtNeutral(st);
  const cols = ' style="--cols:' + answers.length + '"';
  return head(stepName(st)) + '<p class="lead">' + esc(st.title) + '</p>' + (st.hint ? '<p class="hint">' + esc(st.hint) + '</p>' : '') +
    '<div class="matrix"><div class="mgrid mhead" aria-hidden="true"' + cols + '><span></span>' +
    answers.map(function (a) { return '<span>' + esc(t("fmt_" + a)) + '</span>'; }).join("") + '</div>' +
    (st.options || []).map(function (o) {
      const cur = S.fmt[o.value] || neutral;
      return '<fieldset class="mrow"><legend class="sr-only">' + esc(o.label) + '</legend><div class="mgrid"' + cols + '>' +
        '<span class="rl" aria-hidden="true">' + esc(o.label) + '</span>' +
        answers.map(function (a) {
          const id = "f-" + o.value + "-" + a;
          return '<label class="cell" for="' + esc(id) + '"><input type="radio" id="' + esc(id) + '" name="fmt-' + esc(o.value) +
            '" value="' + esc(a) + '"' + (cur === a ? " checked" : "") + ' data-act="fmt" data-c="' + esc(o.value) + '">' +
            '<span class="sr-only">' + esc(t("fmt_" + a)) + '</span></label>';
        }).join("") + '</div></fieldset>';
    }).join("") + '</div>' + notesHtml();
};
BODY.access_needs = function (st) {
  let h = head(stepName(st)) + (st.title && st.title !== stepName(st) ? '<p class="lead">' + esc(st.title) + '</p>' : '') +
    (st.hint ? '<p class="hint">' + esc(st.hint) + '</p>' : '') +
    '<section class="box" aria-label="' + esc(stepName(st)) + '">' + paras((FORM.access_consent || {}).text) + '</section>';
  // Withdrawal only on a personal form: a blank form has nobody to withdraw for.
  if (!FORM.blank) h += check("f-withdraw", t("access_withdraw"), S.withdraw, 'data-act="withdraw"', t("access_withdraw_hint"));
  h += check("f-agree", t("access_agree"), S.agree && !S.withdraw, 'data-act="agree-access" aria-controls="needs"' + (S.withdraw ? " disabled" : ""));
  h += '<fieldset id="needs"' + (S.agree && !S.withdraw ? '' : ' hidden') + '><legend>' + esc(t("access_legend")) + '</legend>' +
    (st.options || []).map(function (o) {
      return check("n-" + o.value, o.label, S.needs.indexOf(o.value) >= 0, 'data-act="need" data-v="' + esc(o.value) + '"');
    }).join("") + '</fieldset>';
  return h + notesHtml();
};
// Any other practical step with options is one choice from a list (length
// today; a new registry key renders here without a template change).
BODY.single = function (st) {
  return head(stepName(st), st.hint) + '<fieldset><legend>' + esc(st.title || stepName(st)) + '</legend><div class="opts">' +
    (st.options || []).map(function (o) {
      return radio("o-" + st.id + "-" + o.value, "single-" + st.id, o.value, o.label, S.single[st.id] === o.value,
        'data-act="single" data-id="' + esc(st.id) + '"');
    }).join("") + '</div></fieldset>';
};
BODY.slider = function (st) {
  const first = sliders()[0] === st;
  const poles = st.poles || {};
  const order = st.side === "high_left" ? ["high", "low"] : ["low", "high"];
  const pick = S.pick[st.id];
  const card = function (p) {
    const pole = poles[p] || {};
    const id = "p-" + st.id + "-" + p;
    return '<div class="card">' +
      '<div class="opt"><input type="radio" id="' + esc(id) + '" name="pick-' + esc(st.id) + '" value="' + p + '"' +
      (pick === p ? " checked" : "") + ' data-act="pick" data-id="' + esc(st.id) + '" aria-describedby="' + esc(id) + '-s">' +
      '<label for="' + esc(id) + '">' + esc(pole.label) + '</label></div>' +
      '<div class="sample" id="' + esc(id) + '-s">' + esc(pole.sample) + (pole.chart ? chartSvg(pole.chart) : '') + '</div></div>';
  };
  const eid = "p-" + st.id + "-either";
  let h = head(stepName(st));
  h += first
    ? '<section class="scenario"><h3>' + esc(t("scenario_title")) + '</h3><p>' + esc(FORM.scenario) + '</p></section>'
    : '<details class="scenario"><summary>' + esc(t("scenario_again")) + '</summary><p>' + esc(FORM.scenario) + '</p></details>';
  if (st.hint) h += '<p class="hint">' + esc(st.hint) + '</p>';
  h += '<p class="muted">' + esc(t("both_good")) + '</p>';
  h += '<fieldset><legend>' + esc(st.question) + '</legend><div class="pair">' + order.map(card).join("") + '</div>' +
    '<div class="opt either"><input type="radio" id="' + esc(eid) + '" name="pick-' + esc(st.id) + '" value="either"' +
    (pick === "either" ? " checked" : "") + ' data-act="pick" data-id="' + esc(st.id) + '"><label for="' + esc(eid) + '">' +
    esc(t("either")) + '</label></div></fieldset>';
  const shown = pick && pick !== "either";
  h += '<fieldset id="strength"' + (shown ? '' : ' hidden') + '><legend>' + esc(t("how_much")) + '</legend><div class="seg">' +
    strengths("high").map(function (s) {
      return radio("s-" + st.id + "-" + s, "strength-" + st.id, s, t(s), S.strength[st.id] === s, 'data-act="strength" data-id="' + esc(st.id) + '"');
    }).join("") + '</div>' + errP("strength-err", S.err === "strength" ? t("need_strength") : "") + '</fieldset>';
  return h + '<button type="button" class="link" data-act="skip">' + esc(t("skip")) + '</button>';
};
BODY.fine_tune = function () {
  return head(t("gate_title")) + '<p>' + esc(t("gate_body")) + '</p><div class="stack">' +
    '<button type="button" class="btn primary" data-act="more-yes">' + esc(t("gate_yes")) + '</button>' +
    '<button type="button" class="btn" data-act="more-no">' + esc(t("gate_no")) + '</button></div>';
};
function recapLines() {
  const out = [];
  ALL.forEach(function (st) {
    if (!visible(st)) return;
    const line = function (text) { out.push({ id: st.id, name: stepName(st), text: text }); };
    if (st.kind === "language" && S.langs.length) {
      line(t("recap_languages", { list: S.langs.map(function (l) {
        return cap(langName(l.lang)) + (l.comfort ? " (" + optLabel(st, l.comfort) + ")" : "");
      }).join(", ") }));
    } else if (st.kind === "address_form") {
      const list = addressLangs().filter(function (a) { return S.address[a.p]; }).map(function (a) {
        return cap(langName(a.tag)) + ": " + (a.words[S.address[a.p].form] || optLabel(st, S.address[a.p].form));
      });
      if (list.length) line(t("recap_address", { list: list.join(", ") }));
    } else if (st.kind === "formats") {
      const yes = S.fmtOrder.map(function (c) { return optLabel(st, c); });
      const no = (st.options || []).filter(function (o) { return S.fmt[o.value] === "never"; }).map(function (o) { return o.label; });
      if (yes.length) line(t("recap_formats_yes", { list: yes.join(", ") }));
      if (no.length) line(t("recap_formats_no", { list: no.join(", ") }));
    } else if (st.kind === "access_needs") {
      if (S.withdraw) line(t("recap_access_withdraw"));
      else if (S.agree && S.needs.length) {
        line(t("recap_access", { list: (st.options || []).filter(function (o) { return S.needs.indexOf(o.value) >= 0; })
          .map(function (o) { return o.label; }).join(", ") }));
      }
    } else if (st.kind === "slider") {
      const v = sliderValue(st);
      const texts = RECAP[st.id] || {};
      if (v !== undefined) line(texts[String(v)] || (stepName(st) + ": " + (v === SCALE.either ? t("either") : v)));
      else if (S.seen[st.id]) line(t("recap_skipped", { name: stepName(st) }));
    } else if (st.options && S.single[st.id] !== undefined) {
      const label = optLabel(st, S.single[st.id]);
      line(UI["recap_" + st.id] ? t("recap_" + st.id, { value: label }) : stepName(st) + ": " + label);
    }
  });
  return out;
}
BODY.recap = function () {
  const lines = recapLines();
  return head(t("recap_title"), t("recap_hint")) + '<p class="muted">' + esc(t("intro_kept")) + '</p>' +
    (lines.length
      ? '<ul class="recap">' + lines.map(function (l) {
          return '<li><span>' + esc(l.text) + '</span><button type="button" class="btn small" data-act="change" data-id="' + esc(l.id) +
            '" aria-label="' + esc(t("recap_change_label", { name: l.name })) + '">' + esc(t("recap_change")) + '</button></li>';
        }).join("") + '</ul>'
      : '<p>' + esc(t("recap_empty")) + '</p>');
};

// ── the file ───────────────────────────────────────────────────────────
function practicalValue(st) {
  if (st.kind === "language") {
    const items = S.langs.filter(function (l) { return l.comfort; }).map(function (l) { return { lang: l.lang, comfort: l.comfort }; });
    return items.length ? items : null;
  }
  if (st.kind === "address_form") {
    const out = {};
    addressLangs().forEach(function (a) { if (S.address[a.p]) out[a.tag] = S.address[a.p].form; });
    return Object.keys(out).length ? out : null;
  }
  if (st.kind === "formats") {
    enforceCross();
    const preferred = S.fmtOrder.filter(function (c) { return S.fmt[c] === "preferred"; });
    const never = (st.options || []).map(function (o) { return o.value; }).filter(function (c) { return S.fmt[c] === "never"; });
    return preferred.length || never.length ? { preferred: preferred, never: never } : null;
  }
  if (st.kind === "access_needs") {
    if (!S.agree || S.withdraw) return null;
    const needs = (st.options || []).map(function (o) { return o.value; }).filter(function (v) { return S.needs.indexOf(v) >= 0; });
    return needs.length ? { needs: needs, consent: true } : null;
  }
  return S.single[st.id] !== undefined ? S.single[st.id] : null;
}
function payload() {
  const values = {}, practical = {};
  ALL.forEach(function (st) {
    if (!visible(st)) return;
    if (st.kind === "slider") {
      const v = sliderValue(st);
      if (v !== undefined) values[st.id] = v;
    } else if (st.options) {
      const v = practicalValue(st);
      if (v !== null && v !== undefined) practical[st.id] = v;
    }
  });
  const access = byKind("access_needs");
  const subject = { display_name: S.subject.display_name.trim() };
  if (S.subject.email.trim()) subject.email = S.subject.email.trim();
  return {
    kind: ENVELOPE.kind, version: ENVELOPE.version,
    row_id: FORM.row_id || null, response_id: S.rid, lang: FORM.lang,
    started_at: S.started, finished_at: new Date().toISOString(),
    subject: FORM.blank ? subject : null,
    consent: S.consent,
    access_consent: access && practical[access.id]
      ? { agreed: true, version: (FORM.access_consent || {}).version, given_at: S.agreeAt } : null,
    access_withdraw: !FORM.blank && S.withdraw,
    sliders: values, practical: practical,
    seed: FORM.seed, sides: FORM.sides,
  };
}
BODY.export = function () {
  S.text = JSON.stringify(payload(), null, 2);
  S.fname = "okuro-profile-answers-" + (FORM.row_id || S.rid.slice(0, 8)) + ".json";
  return head(t("export_title"), t("export_hint")) +
    '<div class="stack"><button type="button" class="btn primary" data-act="download">' + esc(t("download")) + '</button></div>' +
    '<p id="dl-status" class="ok" role="status">' + (S.downloaded ? esc(t("download_done", { file: S.fname })) : '') + '</p>' +
    '<p class="hint">' + esc(t("copy_hint")) + '</p>' +
    '<div class="field"><label for="payload">' + esc(t("payload_label")) + '</label>' +
    '<textarea id="payload" readonly rows="8">' + esc(S.text) + '</textarea></div>' +
    '<div class="row"><button type="button" class="btn" data-act="copy">' + esc(t("copy")) + '</button>' +
    '<span id="copied" role="status"></span></div><p class="lead">' + esc(t("thanks")) + '</p>';
};

// ── render + navigation ────────────────────────────────────────────────
function progress(st) {
  if (st.kind === "notice") { progressEl.innerHTML = ""; return; }
  const shown = ALL.filter(function (s) { return s.kind !== "notice" && visible(s); });
  const at = shown.indexOf(st) + 1;
  progressEl.innerHTML = '<p class="step">' + esc(t("step_of", { n: at, total: shown.length })) + " — " + esc(stepName(st)) + '</p>' +
    '<div class="bar" aria-hidden="true"><div style="width:' + Math.round(at / shown.length * 100) + '%"></div></div>';
}
function nav(st) {
  if (st.kind === "notice") return "";
  const back = '<button type="button" class="btn" data-act="back">' + esc(t("back")) + '</button>';
  if (st.kind === "fine_tune" || st.kind === "export") return '<div class="nav">' + back + '</div>';
  const label = S.ret && st.kind !== "recap" ? t("recap_back") : t("next");
  let h = '<div class="nav">' + back + '<button type="button" class="btn primary" data-act="next">' + esc(label) + '</button></div>';
  const extra = [];
  if (st.options) extra.push('<button type="button" class="link" data-act="skip">' + esc(t("skip_step")) + '</button>');
  if (FIRST_SLIDER >= 0 && S.i >= FIRST_SLIDER && st.kind !== "recap" && !S.ret) {
    extra.push('<button type="button" class="btn" data-act="finish">' + esc(t("finish_now")) + '</button>');
  }
  return h + (extra.length ? '<div class="nav2">' + extra.join("") + '</div>' : '');
}
function render(focus) {
  if (S.declined) {
    progressEl.innerHTML = "";
    app.innerHTML = head(t("declined_title")) + '<p>' + esc(t("declined_body")) + '</p>';
    document.title = t("declined_title") + " — " + t("doc_title");
    document.getElementById("h").focus();
    return;
  }
  const st = ALL[S.i];
  if (!st) return;
  if (st.kind === "slider") S.seen[st.id] = true;
  progress(st);
  const body = BODY[st.kind] || (st.options ? BODY.single : function () { return head(stepName(st)); });
  app.innerHTML = body(st) + nav(st);
  document.title = stepName(st) + " — " + t("doc_title");
  if (focus === false) return;
  const el = focus ? app.querySelector(focus) : null;
  (el || document.getElementById("h")).focus();
}
function walk(from, dir) {
  let i = from + dir;
  while (i > 0 && i < ALL.length - 1 && !visible(ALL[i])) i += dir;
  return Math.max(0, Math.min(i, ALL.length - 1));
}
function go(i) { S.i = i; S.err = null; S.notes = []; render(); }
const recapIdx = function () { return idxOf(function (s) { return s.kind === "recap"; }); };
function fail(err, focus, msg) { S.err = err; render(focus); say(msg); return false; }
function valid(st) {
  if (st.kind === "identity" && !S.subject.display_name.trim()) return fail("name", "#f-name", t("name_required"));
  if (st.kind === "language") {
    const i = S.langs.findIndex(function (l) { return !l.comfort; });
    if (i >= 0) return fail("comfort", 'input[name="comfort-' + i + '"]', t("lang_need_comfort"));
  }
  if (st.kind === "slider" && (S.pick[st.id] === "low" || S.pick[st.id] === "high") && !S.strength[st.id]) {
    return fail("strength", 'input[name="strength-' + st.id + '"]', t("need_strength"));
  }
  return true;
}
function clearStep(st) {
  if (st.kind === "slider") { delete S.pick[st.id]; delete S.strength[st.id]; }
  else if (st.kind === "language") { S.langs = []; S.address = {}; }
  else if (st.kind === "address_form") { S.address = {}; }
  else if (st.kind === "formats") { S.fmt = {}; S.fmtOrder = []; }
  else if (st.kind === "access_needs") { S.agree = false; S.agreeAt = null; S.needs = []; S.withdraw = false; }
  else delete S.single[st.id];
}
function normTag(raw) {
  const parts = String(raw || "").trim().replace(/_/g, "-").split("-");
  if (!parts[0]) return "";
  let tag = parts[0].toLowerCase();
  if (parts.length > 1) {
    const sub = parts[1];
    tag += "-" + (sub.length === 2 ? sub.toUpperCase() : sub.charAt(0).toUpperCase() + sub.slice(1).toLowerCase());
  }
  return parts.length > 2 ? "" : tag;
}
function addLang(tag) {
  const st = byKind("language") || {};
  if (S.langs.some(function (l) { return l.lang.toLowerCase() === tag.toLowerCase(); })) return true;
  if (S.langs.length >= (st.max || 6)) return false;
  S.langs.push({ lang: tag, comfort: null });
  return true;
}
function dropLang(i) {
  const gone = S.langs.splice(i, 1)[0];
  if (gone && !S.langs.some(function (l) { return primary(l.lang) === primary(gone.lang); })) delete S.address[primary(gone.lang)];
}

const ACT = {
  agree: function () {
    S.consent = { agreed: true, notice_version: (FORM.notice || {}).version, given_at: new Date().toISOString(),
                  lang: FORM.lang, sender: SENDER };
    go(walk(S.i, 1));
  },
  decline: function () { S.declined = true; render(); },
  next: function () {
    const st = ALL[S.i];
    if (!valid(st)) return;
    if (S.ret) { S.ret = false; go(recapIdx()); return; }
    go(walk(S.i, 1));
  },
  back: function () { S.ret = false; go(walk(S.i, -1)); },
  skip: function () { const st = ALL[S.i]; clearStep(st); if (S.ret) { S.ret = false; go(recapIdx()); } else go(walk(S.i, 1)); },
  finish: function () { go(recapIdx()); },
  "more-yes": function () { S.more = true; go(walk(S.i, 1)); },
  "more-no": function () { S.more = false; go(recapIdx()); },
  change: function (b) {
    const i = idxOf(function (s) { return s.id === b.dataset.id; });
    if (i >= 0) { S.ret = true; go(i); }
  },
  "lang-toggle": function (b) {
    const tag = b.dataset.tag;
    const i = S.langs.findIndex(function (l) { return l.lang.toLowerCase() === tag.toLowerCase(); });
    if (i >= 0) { dropLang(i); S.err = null; }
    else S.err = addLang(tag) ? null : "max";
    render('[data-tag="' + tag + '"]');
    if (S.err === "max") say(t("lang_max", { max: (byKind("language") || {}).max || 6 }));
  },
  "lang-add": function () {
    const st = byKind("language") || {};
    const input = document.getElementById("f-other");
    const tag = normTag(input && input.value);
    let ok = false;
    try { ok = !!tag && new RegExp(st.lang_pattern || "^$").test(tag); } catch (e) { ok = false; }
    if (!ok) { S.err = "other"; render("#f-other"); say(t("lang_other_invalid")); return; }
    S.err = addLang(tag) ? null : "max";
    render("#f-other");
    if (S.err === "max") say(t("lang_max", { max: st.max || 6 }));
  },
  "lang-up": function (b) {
    const i = Number(b.dataset.i);
    if (i > 0) { const x = S.langs[i]; S.langs[i] = S.langs[i - 1]; S.langs[i - 1] = x; }
    render(i - 1 > 0 ? '[data-act="lang-up"][data-i="' + (i - 1) + '"]' : 'input[name="comfort-0"]');
  },
  "lang-rm": function (b) { dropLang(Number(b.dataset.i)); render("#f-other"); },
  download: function () {
    let ok = false;
    try {
      const a = document.createElement("a");
      if (!("download" in a)) throw new Error("no download support");
      a.href = URL.createObjectURL(new Blob([S.text], { type: "application/json" }));
      a.download = S.fname;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(function () { URL.revokeObjectURL(a.href); }, 4000);
      ok = true;
    } catch (e) { ok = false; }
    S.downloaded = ok;
    if (ok) S.exported = true;
    document.getElementById("dl-status").textContent = ok ? t("download_done", { file: S.fname }) : "";
  },
  copy: function () {
    const ta = document.getElementById("payload");
    const out = document.getElementById("copied");
    ta.focus(); ta.select(); ta.setSelectionRange(0, ta.value.length);
    const done = function () { S.exported = true; out.textContent = t("copied"); };
    let ok = false;
    // execCommand first: it is the path that works inside the in-app
    // browsers this fallback exists for; clipboard.writeText may need a
    // secure context, and this page is opened from a file.
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    if (ok) { done(); return; }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(ta.value).then(done, function () { out.textContent = t("copy_failed"); });
      return;
    }
    out.textContent = t("copy_failed");
  },
};
// Changes never re-render the control being used unless the step's shape
// changes; a re-render restores focus to the same control.
const CHG = {
  pick: function (el) {
    const id = el.dataset.id;
    S.pick[id] = el.value;
    if (el.value === "either") delete S.strength[id];
    document.getElementById("strength").hidden = el.value === "either";
    if (S.err === "strength") { S.err = null; document.getElementById("strength-err").hidden = true; }
  },
  strength: function (el) {
    S.strength[el.dataset.id] = el.value;
    S.err = null;
    const e = document.getElementById("strength-err"); if (e) e.hidden = true;
  },
  comfort: function (el) {
    S.langs[Number(el.dataset.i)].comfort = el.value;
    if (S.err === "comfort" && S.langs.every(function (l) { return l.comfort; })) {
      S.err = null; document.getElementById("lang-err").hidden = true;
    }
  },
  addr: function (el) { S.address[el.dataset.p] = { tag: el.dataset.tag, form: el.value }; },
  single: function (el) { S.single[el.dataset.id] = el.value; },
  fmt: function (el) {
    const c = el.dataset.c;
    setFmt(c, el.value);
    const msgs = enforceCross();
    if (msgs.length) { S.notes = msgs; render('input[name="fmt-' + c + '"]:checked'); say(msgs.join(" ")); }
  },
  withdraw: function (el) {
    S.withdraw = el.checked;
    if (S.withdraw) { S.agree = false; S.agreeAt = null; S.needs = []; }
    render("#f-withdraw");
  },
  "agree-access": function (el) {
    S.agree = el.checked;
    S.agreeAt = el.checked ? new Date().toISOString() : null;
    if (!el.checked) S.needs = [];
    render("#f-agree");
  },
  need: function (el) {
    const v = el.dataset.v;
    S.needs = S.needs.filter(function (x) { return x !== v; });
    if (el.checked) S.needs.push(v);
    const msgs = enforceCross();
    if (msgs.length) {
      S.notes = msgs;
      document.getElementById("notes").innerHTML = msgs.map(function (n) { return '<p class="note">' + esc(n) + '</p>'; }).join("");
      say(msgs.join(" "));
    }
  },
};

app.addEventListener("click", function (e) {
  const b = e.target.closest("button[data-act]");
  if (b && ACT[b.dataset.act]) { ACT[b.dataset.act](b); return; }
  // The whole card is the target, not only its radio: a tap on the sample
  // picks it.
  const card = e.target.closest(".card");
  if (card && !e.target.closest("input, label")) {
    const r = card.querySelector('input[type="radio"]');
    if (r && !r.checked) { r.click(); }
    if (r) r.focus();
  }
});
app.addEventListener("change", function (e) {
  const el = e.target;
  if (el && el.dataset && CHG[el.dataset.act]) CHG[el.dataset.act](el);
});
app.addEventListener("input", function (e) {
  const el = e.target;
  if (!el || !el.dataset || !el.dataset.k) return;
  S.subject[el.dataset.k] = el.value;
  if (S.err === "name" && el.value.trim()) {
    S.err = null; el.removeAttribute("aria-invalid"); document.getElementById("f-name-err").hidden = true;
  }
});
app.addEventListener("keydown", function (e) {
  if (e.target && e.target.id === "f-other" && e.key === "Enter") { e.preventDefault(); ACT["lang-add"](); }
});
function answered() {
  return !!S.consent && (Object.keys(S.pick).length > 0 || S.langs.length > 0 || Object.keys(S.single).length > 0 ||
    Object.keys(S.fmt).length > 0 || S.needs.length > 0 || S.withdraw || !!S.subject.display_name.trim());
}
window.addEventListener("beforeunload", function (e) {
  if (!answered() || S.exported) return;
  e.preventDefault();
  e.returnValue = t("leave_warning");
  return t("leave_warning");
});

render(false);
})();
</script>
</body>
</html>
"""


def render(form: dict[str, Any]) -> str:
    """One self-contained page for ``form`` (as ``selfform.form()`` returns it).

    The form is embedded with ``_script_json``: its strings include copy a
    future translator writes, and a ``</script>`` in one would end the script.
    The document's ``lang`` is the form's, so a screen reader pronounces it
    in the right language.
    """
    # What the page emits is the importer's contract: its kind and version
    # come from selfform (one definition), never from this template.
    from okuro.peer.profile_v2.selfform import PAYLOAD_KIND, PAYLOAD_VERSIONS

    form = {**form, "payload": {"kind": PAYLOAD_KIND, "version": max(PAYLOAD_VERSIONS)}}
    ui = form.get("ui") or {}
    lang = str(form.get("lang") or "en")
    return (
        _TEMPLATE
        .replace("__LANG__", html.escape(lang, quote=True))
        .replace("__CSP__", CSP)
        .replace("__TITLE__", html.escape(str(ui.get("doc_title") or ""), quote=False))
        .replace("__NOSCRIPT__", html.escape(str(ui.get("noscript") or ""), quote=False))
        .replace("__FORM_JSON__", _script_json(form))
    )


__all__ = ["CSP", "render"]
