# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE SAME-PERSON CHECK (Character I) — the picture-side twin of the
#          fact check (media/studio_facts). After a Studio step made a picture
#          or a clip of a KEPT person (media/studio_cast), a judge compares the
#          result with the person's kept views: still the same person? A "no"
#          parks the take for the person ("This may not be the same person:
#          <why>") with Make again / Keep it anyway; "unsure" never parks but
#          is shown. Generic: every person role of the "use as" catalogue
#          (derived, never a role id typed here), every Module output that is a
#          picture or a clip (a clip: frames at 10 / 50 / 90 %), no model
#          knowledge. ENGINE SEAM "identity": ``<kind>[:<name>]`` from
#          OKURO_STUDIO_IDENTITY / convention studio.identity.engine; the ONE
#          default needs no download — the local vision model the Studio
#          reader reads pictures with (studio_reader.engine_for(PICTURE)),
#          through okuro's gateway. An embedding judge (face identity model)
#          plugs in as another kind with the same ``id`` / ``route`` /
#          ``endpoint`` / ``ask``. The VLM is first asked whether the result
#          shows a FACE to judge at all (PRESENCE, one word): a picture or
#          frame without one is NO EVIDENCE — never a "no"; a clip's verdict
#          comes from its frames with a face only (none: unsure), and a clip
#          with fewer than 2 such frames of 3 is read at 30 / 70 % too. Then
#          TWO fixed questions on the same pictures (prompt identity-v3, temperature 0, fixed seed,
#          whitespace-free grammars {same: yes | no | unsure, reasons: [1-3
#          short]} — the verdict first, then the reasons first); the decision
#          is the CALIBRATED POLICY on each answer token's probabilities
#          (P(yes), P(no), P(unsure) from top_logprobs; the word itself when an
#          engine gives none): P(no) >= NO_AT is a no, P(yes) >= YES_AT a yes,
#          else unsure — and a picture is yes / no only when BOTH asks agree;
#          any disagreement is unsure, never a silent pass. Calibrated on neutral public
#          pictures only (FairFace, adults; tests/fixtures/studio/
#          identity_calibration_v3.json): it is NOT a measured face-recognition
#          accuracy. A check is async like the reader: a row per (result
#          bytes, view bytes, judge version) in studio_identity_checks
#          (migration 269; isolation TABLES + _MIGRATIONS), a daemon worker,
#          waiting / checking while the GPU is busy, paused when nobody asks.
#          Inside an isolation: the pictures pass its input check, the fixed
#          question its word check, the call goes only to a local route
#          (isolation.refuse_route), every row stays in its store; the job's
#          summary never names a person (hold ``of: "identity"``).
# index:
#   PROMPT_VERSION / SYSTEM / QUESTION + QUESTION_REASONED = ASKS / PRESENCE (asked first) /
#   labels / SIDE / MAX_VIEWS / CLIP_AT + CLIP_MORE + MIN_EVIDENCE / body params
#   policy: YES_AT / NO_AT / FACE_AT / POLICY_VERSION · decide (one ask) · face_seen ·
#   decide_frame (no face -> NO_FACE; else the asks agree) · combine_frames (a clip: frames with
#   evidence only) · evidence / needs_more · reasons_of
#   vocabulary: YES / NO / UNSURE · states (WAITING CHECKING DONE FAILED REFUSED SKIPPED)
#   engines: class VlmJudge · ENGINE_KINDS · configured · judge_for (JUDGE_FOR seam)
#   prompt: grammar · build_body · verdict_probs · parse_text · read_answer · read_presence
#   files: prepared · clip_frames (FRAMES seam) · result_pictures · more_frames · views_of ·
#   _sha_file
#   versions: judge_version · check_key
#   the check: check (THE hook: result asset + kept entry -> verdict) · check_view (Make views'
#   per-view hook, views.on_view) · get · public · worker
#   person roles: person_roles · who_of (the kept persons a step takes)
#   the take (plan.identity): T_* states · arm · take_rec · record · gate (the runner's)
#   · public_take · node_identity · make_again · keep_anyway · SAYS words
# AGENT_HEADER_END -->
"""The same-person check: a kept person's views against a result picture or clip."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import logging
import math
import os
import re
import subprocess
import threading
import time
import uuid
from concurrent.futures import Future
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from okuro.bridge.local import asking_for
from okuro.media import studio_reader as R

log = logging.getLogger(__name__)

#: why okuro asks its gateway (GET /okuro/callers, the GPU page)
PURPOSE = "Studio · checking it is the same person"

# --- the question (measured as worded here: change it, calibrate again) ----------------------

PROMPT_VERSION = "identity-v3"
SYSTEM = "You compare people in pictures. You answer with JSON only."
#: the label before each kept view / before the result (the views come first,
#: so frames of one clip share the [system][views] prefix in the engine's cache)
VIEW_LABEL = "Kept person, picture {k}:"
RESULT_LABEL = "New result:"
_ASK = ("The kept pictures show ONE person. Is that same person in the new result — the same "
        "individual, not someone who only looks alike? Judge the face: its shape, eyes, "
        "eyebrows, nose, mouth, hairline, skin and age. Clothes, hair style, pose, light, "
        "background and picture style may differ and do not count. ")
#: TWO QUESTIONS on the same pictures (the second reuses the engine's cached
#: [system][pictures] prefix): the verdict FIRST (sharp on lookalikes, but it
#: calls a blurred face someone else), and the reasons first (it says unsure
#: on a face it cannot see, but passes more lookalikes). Measured on the
#: neutral set (scripts/identity_calibration, 2026-11-18): each alone either
#: parks blurred faces or misses lookalikes; asked together, the verdict is
#: only a yes or a no where BOTH say it — every disagreement is unsure.
QUESTION = (_ASK + "same: yes, no, or unsure when no face can be seen well enough to tell. "
            "reasons: 1 to 3 short reasons, at most 12 words each.")
QUESTION_REASONED = (_ASK + "First give 1 to 3 short reasons, at most 12 words each, comparing "
                     "the faces; then the verdict. same: yes, no, or unsure — unsure when the "
                     "face in the new result is blurred, hidden, turned away or too small to "
                     "tell.")
#: (question, the grammar's order) per ask, in the order asked
ASKS = ((QUESTION, "verdict_first"), (QUESTION_REASONED, "reasons_first"))
#: ASKED FIRST, on every result picture: is there a face to judge at all? A
#: picture without one holds NO EVIDENCE — it is never a "no" (measured
#: 2026-11-19 on the CHAR-VID walk-in clips: at 10 % the person had not
#: entered yet, and BOTH asks above answered a confident "no", "No face
#: visible", turning 4 of 6 clips into "not the same person"). The class: a
#: verdict on input that holds no evidence was read as a negative. A picture
#: whose answer here is no skips the two asks (they are not asked at all).
PRESENCE = ("Look only at the new result. Is a person's face visible in it, clear enough to "
            "compare with the kept pictures? Answer with one word: yes or no.")
#: longest side a picture is sent at (Qwen-VL class readers: ~1 token per 32x32 px)
SIDE = 640
QUALITY = 90
#: kept views asked at once (the main view first)
MAX_VIEWS = 3
#: where in a clip its frames are read (share of its length)
CLIP_AT = (0.1, 0.5, 0.9)
#: frames read only when fewer than MIN_EVIDENCE of CLIP_AT show a face (a
#: walk-in clip is empty at 10 %): more chances to see the person, at no cost
#: for a clip whose face is there from the start
CLIP_MORE = (0.3, 0.7)
MIN_EVIDENCE = 2
MAX_TOKENS = 200
TEMPERATURE, SEED = 0.0, 7
TOP_LOGPROBS = 10
#: reasons the grammar allows / words per reason shown (the grammar allows more:
#: a cap AT the asked length forces the model's last word — studio_reader's lesson)
REASONS_MAX, REASON_WORDS, GRAMMAR_REASON_WORDS = 3, 12, 24
WORD_CHARS = 32

# --- the policy (calibrated, tests/fixtures/studio/identity_calibration_v3.json) --------------

#: P(yes) at or above, in EACH ask: the same person (a pass, nothing shown).
#: Near-certain only: on the neutral set no same-person pair scored P(yes)
#: between 0.5 and 0.99 in either ask, while 8 (first ask) and 7 (second ask)
#: of the 160 lookalikes did (v3 run; v2's: 9 and 7)
YES_AT = 0.99
#: P(no) at or above, in EACH ask: it may not be the same person (the take
#: parks). The answers are near-certain either way: from 0.5 to 0.8 the
#: parks did not change on the neutral set
NO_AT = 0.5
#: P(yes) at or above in the presence question: a face to judge is there
#: (more likely than not). Measured: every picture with nobody in it (39
#: neutral pictures, the 4 empty walk-in frames) and every blurred face (20)
#: scored 0.0; a face crop scored below 0.5 in 1 of 80 "same" pairs (the back
#: of a head), 7 of 80 degraded ones (profiles, extreme close-ups) and 3 of
#: 160 lookalikes (a profile, a washed-out close-up)
FACE_AT = 0.5
#: part of no cache key: probabilities are stored, the policy is applied on read
POLICY_VERSION = "identity-policy-v3"

YES, NO, UNSURE = "yes", "no", "unsure"
WORDS = (YES, NO, UNSURE)
#: a frame (or picture) without a face to judge: no evidence — never a "no"
NO_FACE = "no_face"
#: why a check without any face to judge is unsure, in plain words
NO_FACE_SAYS = "no face can be seen clearly enough to compare"

WAITING, CHECKING, DONE, FAILED, REFUSED, SKIPPED = (
    "waiting", "checking", "done", "failed", "refused", "skipped")
OPEN_STATES = (WAITING, CHECKING)

#: what an open check says, in plain words
SAYS_LOADING, SAYS_CHECKING = "loading the vision model…", "checking it is the same person…"
NO_VIEWS = "this kept person has no other picture to compare with"
NOT_A_PERSON = "only a kept person is compared"
NOT_A_PICTURE = "only pictures and clips are compared"
NO_FILE = "the picture's file is gone"
NO_FRAME = "no frame of the clip could be read"


class IdentityError(ValueError):
    """A check the judge will not do as asked (422), in plain words."""


# --- the policy ---------------------------------------------------------------------------------

def decide(p: dict) -> str:
    """THE POLICY: ``p`` = {yes, no, unsure} (they sum to 1) -> yes | no |
    unsure. A confident "no" parks, a confident "yes" passes, anything else is
    unsure — never a pass the judge was not sure of."""
    if float(p.get(NO) or 0.0) >= NO_AT:
        return NO
    if float(p.get(YES) or 0.0) >= YES_AT:
        return YES
    return UNSURE


def face_seen(frame: dict) -> bool:
    """Does this picture hold a face to judge? The presence answer (P(yes) >=
    FACE_AT); a frame recorded before the presence question (prompt v2) did."""
    face = frame.get("face")
    if not isinstance(face, dict):
        return True
    return float((face.get("p") or {}).get(YES) or 0.0) >= FACE_AT


def decide_frame(frame: dict) -> str:
    """One result picture: NO_FACE when it holds no face to judge (no
    evidence: never a no); else its asks AGREE or it is unsure — yes only when
    every ask says yes, no only when every ask says no."""
    if not face_seen(frame):
        return NO_FACE
    said = {decide(a.get("p") or {}) for a in frame.get("asks") or []}
    if said == {NO}:
        return NO
    if said == {YES}:
        return YES
    return UNSURE


def _no_mass(frame: dict) -> float:
    return min((float((a.get("p") or {}).get(NO) or 0.0) for a in frame.get("asks") or []),
               default=0.0)


def combine_frames(frames: list[dict]) -> tuple[str, int]:
    """A clip's frames -> one verdict and the frame that decides it, from the
    frames WITH EVIDENCE only (a frame without a face says nothing): any frame
    "no" -> no (the most confident one); else any "yes" -> yes (a frame where
    the face is turned away does not block it); else unsure — also when no
    frame shows a face at all."""
    said = [decide_frame(f) for f in frames]
    if NO in said:
        i = max((i for i, s in enumerate(said) if s == NO), key=lambda i: _no_mass(frames[i]))
        return NO, i
    if YES in said:
        return YES, said.index(YES)
    # unsure: name a frame that holds a face when there is one (its reasons)
    return UNSURE, next((i for i, s in enumerate(said) if s != NO_FACE), 0)


def evidence(frames: list[dict]) -> int:
    """How many of these pictures hold a face to judge."""
    return sum(1 for f in frames if face_seen(f))


def needs_more(frames: list[dict]) -> bool:
    """Fewer than MIN_EVIDENCE of a clip's frames show a face: read CLIP_MORE too."""
    return evidence(frames) < MIN_EVIDENCE


def reasons_of(frame: dict) -> list[str]:
    """The reasons shown for one picture: no face to judge says so; else the
    reasoned ask's (it gives them before its verdict), else the first ask's."""
    if not face_seen(frame):
        return [NO_FACE_SAYS]
    asks = frame.get("asks") or []
    for a in reversed(asks):
        if a.get("reasons"):
            return list(a["reasons"])
    return []


# --- engines (the seam) -------------------------------------------------------------------------

class VlmJudge:
    """THE default judge: a local vision model through okuro's gateway — the
    picture engine the Studio reader uses (studio_reader.engine_for(PICTURE):
    env, convention studio.reader.picture, then the See rule), or the bundle
    ``name`` pins. Nothing is downloaded. ``id`` is part of the judge version."""

    kind = "vlm"

    def __init__(self, name: str = ""):
        self.name = str(name or "").strip()
        self._engine = None

    @property
    def engine(self):
        if self._engine is None:
            self._engine = (R.ENGINE_KINDS["gateway"](self.name) if self.name
                            else R.engine_for(R.PICTURE))
        return self._engine

    @property
    def id(self) -> str:
        return f"{self.kind}:{self.engine.id}"

    @property
    def model(self) -> str:
        return self.engine.id

    @property
    def endpoint(self) -> str:
        return self.engine.endpoint

    @property
    def route(self) -> tuple[str, dict]:
        return getattr(self.engine, "route", None) or (
            "okuro-gateway", {"type": "local-http", "endpoint": self.engine.endpoint})

    def running(self) -> Optional[bool]:
        got = getattr(self.engine, "running", None)
        return got() if callable(got) else None

    def ask(self, views: list[bytes], result: bytes) -> dict:
        """The PRESENCE question, then — only when a face is there to judge —
        every question of :data:`ASKS`, on the kept views (JPEG bytes) and one
        result picture -> ``{face: {word, p: {yes, no}, logprobs}, asks:
        [{word, p: {yes, no, unsure}, reasons, logprobs}]}`` (``asks`` empty
        without a face). Raises the reader's EngineBusy / EngineDown /
        EngineFailed."""
        body = build_body(self.engine.id, views, result, question=PRESENCE, order="presence")
        with asking_for(PURPOSE):
            face = read_presence(self.engine.chat(body))
        if not face_seen({"face": face}):
            return {"face": face, "asks": []}
        out = []
        for question, order in ASKS:
            body = build_body(self.engine.id, views, result, question=question, order=order)
            with asking_for(PURPOSE):
                got = self.engine.chat(body)
            out.append(read_answer(got))
        return {"face": face, "asks": out}


#: judge kinds by the prefix of the configured spec (``<kind>[:<name>]``). An
#: embedding judge (a face identity model on its own GPU lease) registers here
#: with the same id / route / endpoint / ask — the check, its cache and the
#: runner do not change.
ENGINE_KINDS: dict[str, Callable[[str], Any]] = {"vlm": lambda name: VlmJudge(name)}
DEFAULT = "vlm"
_ENV, _CONVENTION = "OKURO_STUDIO_IDENTITY", "studio.identity.engine"


def configured() -> str:
    """The judge spec: OKURO_STUDIO_IDENTITY, then the convention
    ``studio.identity.engine``, then :data:`DEFAULT`."""
    raw = os.environ.get(_ENV, "").strip()
    if raw:
        return raw
    try:
        from okuro.yu.conventions import get_convention

        got = get_convention(_CONVENTION, None)
        if isinstance(got, str) and got.strip():
            return got.strip()
    except Exception:  # noqa: BLE001 — config must never stop a check
        pass
    return DEFAULT


def _judge_for():
    spec = configured()
    kind, _, name = spec.partition(":")
    if kind not in ENGINE_KINDS:
        raise R.NoReader(f"okuro has no same-person judge named {kind!r} "
                         f"(known: {', '.join(sorted(ENGINE_KINDS))})")
    return ENGINE_KINDS[kind](name)


#: test seam: () -> the judge
JUDGE_FOR: Callable[[], Any] = _judge_for


def judge_for():
    return JUDGE_FOR()


# --- the prompt and the answer ------------------------------------------------------------------

def _lit(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def grammar(order: str = "verdict_first") -> str:
    """No whitespace; ``verdict_first``: the verdict, then 1-3 reasons;
    ``reasons_first``: the reasons, then the verdict. Reasons are capped by
    word count. The verdict token's probabilities are the policy's input.
    ``presence``: one word, yes or no (is there a face to judge?)."""
    if order == "presence":
        return 'root ::= "yes" | "no"'
    verdict = '"\\"same\\":\\"" verdict "\\""'
    reasons = '"\\"reasons\\":[" reason ("," reason){0,' + str(REASONS_MAX - 1) + '} "]"'
    first, then = (verdict, reasons) if order == "verdict_first" else (reasons, verdict)
    return "\n".join([
        f'root ::= "{{" {first} "," {then} "}}"',
        "verdict ::= " + " | ".join(_lit(w) for w in WORDS),
        f'reason ::= "\\"" word (" " word){{0,{GRAMMAR_REASON_WORDS - 1}}} "\\""',
        r'word ::= [^ "\\\n\r\t]{1,' + str(WORD_CHARS) + "}",
    ])


def _uri(jpeg: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")


def build_body(model: str, views: list[bytes], result: bytes, *, question: str = QUESTION,
               order: str = "verdict_first") -> dict:
    """[system][kept views, each labelled][the result][the question] — the
    pictures before the question, so the second ask reuses the cached prefix."""
    content: list[dict] = []
    for k, v in enumerate(views[:MAX_VIEWS], 1):
        content += [{"type": "text", "text": VIEW_LABEL.format(k=k)},
                    {"type": "image_url", "image_url": {"url": _uri(v)}}]
    content += [{"type": "text", "text": RESULT_LABEL},
                {"type": "image_url", "image_url": {"url": _uri(result)}},
                {"type": "text", "text": question}]
    return {"model": model, "stream": False,
            "max_tokens": PRESENCE_TOKENS if order == "presence" else MAX_TOKENS,
            "temperature": TEMPERATURE, "seed": SEED,
            "repeat_penalty": 1.0, "frequency_penalty": 0.0, "presence_penalty": 0.0,
            "logprobs": True, "top_logprobs": TOP_LOGPROBS, "grammar": grammar(order),
            "messages": [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": content}]}


#: the presence answer is one word
PRESENCE_TOKENS = 2

_VERDICT_AT = '"same":"'


def _word_class(token: str) -> Optional[str]:
    w = token.strip().strip('"').lower()
    if not w:
        return None
    if YES.startswith(w) or w.startswith(YES):
        return YES
    if UNSURE.startswith(w) or w.startswith("uns"):
        return UNSURE
    if NO.startswith(w) or w.startswith(NO):
        return NO
    return None


def verdict_probs(choice: dict) -> Optional[dict]:
    """P(yes), P(no), P(unsure) from the verdict token's top_logprobs (the
    token right after ``"same":"``; llama.cpp reports them before the
    grammar), normalised over the three — None when the engine gave none."""
    content = ((choice.get("logprobs") or {}).get("content") or [])
    acc = ""
    for entry in content:
        if acc.endswith(_VERDICT_AT):
            mass = {YES: 0.0, NO: 0.0, UNSURE: 0.0}
            for t in entry.get("top_logprobs") or []:
                cls = _word_class(str(t.get("token") or ""))
                if cls is not None:
                    try:
                        mass[cls] += math.exp(float(t["logprob"]))
                    except (KeyError, TypeError, ValueError, OverflowError):
                        continue
            total = sum(mass.values())
            return {k: v / total for k, v in mass.items()} if total > 0 else None
        acc += str(entry.get("token") or "")
    return None


def read_presence(got: dict) -> dict:
    """The presence answer -> ``{word, p: {yes, no}, logprobs}``: P from the
    FIRST answer token's top_logprobs (normalised over yes and no), else the
    word. IdentityError when it is neither."""
    choice = (got.get("choices") or [{}])[0]
    word = str((choice.get("message") or {}).get("content") or "").strip().strip('".,!').lower()
    word = word.split()[0] if word.split() else ""
    content = ((choice.get("logprobs") or {}).get("content") or [])
    mass = {YES: 0.0, NO: 0.0}
    for t in (content[0].get("top_logprobs") or []) if content else []:
        cls = _word_class(str(t.get("token") or ""))
        if cls in mass:
            try:
                mass[cls] += math.exp(float(t["logprob"]))
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
    total = sum(mass.values())
    if total > 0:
        return {"word": word or None, "p": {k: v / total for k, v in mass.items()},
                "logprobs": True}
    if word not in (YES, NO):
        raise IdentityError("the judge did not say whether a face can be seen")
    return {"word": word, "p": {YES: float(word == YES), NO: float(word == NO)}, "logprobs": False}


_SAME_RX = re.compile(r'"same"\s*:\s*"([a-zA-Z]+)"')
_REASON_RX = re.compile(r'"((?:[^"\\]|\\.)*)"')


def trim_words(text: str, cap: int) -> str:
    words = " ".join(str(text or "").split()).split(" ")
    return " ".join(words[:cap]).strip(" ,;:")


def parse_text(text: str) -> tuple[str, list[str]]:
    """The answer's verdict word and reasons — the JSON, repaired when an
    engine ignores the grammar; :class:`IdentityError` when no verdict reads."""
    word, reasons = None, []
    try:
        got = json.loads(text)
        if isinstance(got, dict):
            word = str(got.get("same") or "").strip().lower() or None
            reasons = [str(r) for r in got.get("reasons") or [] if isinstance(r, (str, int, float))]
    except (TypeError, ValueError):
        m = _SAME_RX.search(text or "")
        word = m.group(1).lower() if m else None
        tail = (text or "")[m.end():] if m else ""
        k = tail.find("[")
        if k >= 0:
            reasons = [json.loads(f'"{r}"') for r in _REASON_RX.findall(tail[k:].split("]")[0])]
    if word not in WORDS:
        raise IdentityError("the judge answered no same-person verdict")
    out = [trim_words(r, REASON_WORDS) for r in reasons if str(r).strip()]
    return word, [r for r in out if r][:REASONS_MAX]


def read_answer(got: dict) -> dict:
    """A chat completion -> ``{word, p, reasons, logprobs}``: ``p`` from the
    verdict token's probabilities, else the word (1.0 for it)."""
    choice = (got.get("choices") or [{}])[0]
    text = (choice.get("message") or {}).get("content") or ""
    word, reasons = parse_text(text)
    probs = verdict_probs(choice)
    return {"word": word, "reasons": reasons, "logprobs": probs is not None,
            "p": probs if probs is not None else {w: (1.0 if w == word else 0.0) for w in WORDS}}


# --- the files ----------------------------------------------------------------------------------

def prepared(data: bytes, *, side: int = SIDE) -> bytes:
    """A picture as it is asked: upright, RGB, at most ``side`` px, JPEG."""
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(data)) as im:
        im.seek(0)
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((side, side))
        out = io.BytesIO()
        im.save(out, format="JPEG", quality=QUALITY)
    return out.getvalue()


def _clip_length(path: Path) -> float:
    got = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=nw=1:nk=1", str(path)],
                         capture_output=True, text=True, timeout=60)
    try:
        s = float((got.stdout or "").strip() or "nan")
    except ValueError:
        s = float("nan")
    if got.returncode != 0 or not math.isfinite(s) or s <= 0:
        raise IdentityError("the clip's length does not read")
    return s


def _ffmpeg_frames(path: Path, at: tuple = CLIP_AT) -> list[tuple[float, bytes]]:
    length = _clip_length(path)
    out = []
    for share in at:
        got = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{length * share:.3f}", "-i",
                              str(path), "-frames:v", "1", "-f", "image2pipe", "-vcodec",
                              "mjpeg", "-"], capture_output=True, timeout=120)
        if got.returncode == 0 and got.stdout:
            out.append((share, got.stdout))
    return out


#: test seam: (clip path, shares) -> [(share of its length, picture bytes)]
FRAMES: Callable[..., list[tuple[float, bytes]]] = _ffmpeg_frames


def clip_frames(path: Path) -> list[tuple[float, bytes]]:
    """The clip's frames at :data:`CLIP_AT` — ``[(share, jpeg)]``;
    :class:`IdentityError` when none reads."""
    got = [(share, prepared(b)) for share, b in FRAMES(Path(path), CLIP_AT)]
    if not got:
        raise IdentityError(NO_FRAME)
    return got


def _media(row: Optional[dict]) -> Optional[str]:
    from okuro.media.file_media import media_of

    return media_of(row)


def result_pictures(row: dict, path: Path) -> list[tuple[Optional[float], bytes]]:
    """What is compared of a result: its picture, or a clip's frames."""
    if _media(row) == "video":
        return [(share, jpeg) for share, jpeg in clip_frames(path)]
    return [(None, prepared(Path(path).read_bytes()))]


def more_frames(path: Path) -> list[tuple[float, bytes]]:
    """A clip's further frames at :data:`CLIP_MORE` (asked only when too few of
    the first ones show a face) — none that reads is no failure."""
    return [(share, prepared(b)) for share, b in FRAMES(Path(path), CLIP_MORE)]


def _sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def views_of(kept_entry: dict, result_asset: Optional[str] = None) -> list[str]:
    """A kept person's views to compare with (picture assets, the main view
    first, at most :data:`MAX_VIEWS`) — never the result itself (a view being
    checked against the others)."""
    out = []
    for p in kept_entry.get("pictures") or []:
        aid = p.get("asset") if isinstance(p, dict) else p
        if isinstance(aid, str) and aid and aid != result_asset and aid not in out:
            out.append(aid)
    return out[:MAX_VIEWS]


# --- versions ----------------------------------------------------------------------------------

def judge_version(judge_id: str) -> str:
    """DERIVED from what is asked — prompt, labels, grammar, body parameters,
    sizes, clip frames and the judge — so any change is a new cache key."""
    blob = json.dumps({"v": PROMPT_VERSION, "system": SYSTEM, "view": VIEW_LABEL,
                       "result": RESULT_LABEL,
                       "asks": [[q, grammar(order)] for q, order in ASKS],
                       "presence": [PRESENCE, grammar("presence"), PRESENCE_TOKENS],
                       "clip_more": CLIP_MORE, "min_evidence": MIN_EVIDENCE,
                       "side": SIDE, "quality": QUALITY, "views": MAX_VIEWS,
                       "clip_at": CLIP_AT, "max_tokens": MAX_TOKENS,
                       "temperature": TEMPERATURE, "seed": SEED, "top": TOP_LOGPROBS,
                       "judge": judge_id}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def check_key(result_sha: str, view_shas: list[str], version: str) -> str:
    blob = json.dumps({"result": result_sha, "views": list(view_shas), "version": version})
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# --- the store ---------------------------------------------------------------------------------

def _db(db: Any = None):
    if db is not None:
        return db
    from okuro.extensions.isolation import scoped_db

    return scoped_db()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _set(db, check_id: str, **cols) -> None:
    cols["updated_at"] = _now()
    names = ", ".join(f"{k} = ?" for k in cols)
    db.execute(f"UPDATE studio_identity_checks SET {names} WHERE id = ?", (*cols.values(), check_id))


def _row(db, check_id: str) -> Optional[dict]:
    row = db.fetchone("SELECT * FROM studio_identity_checks WHERE id = ?", (str(check_id),))
    return dict(row) if row else None


def _loads(value, default):
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def public(row: dict, *, cached: bool = False) -> dict:
    """A check as the API answers it. ``same`` only when it is done — the
    POLICY applied now to the stored probabilities."""
    frames = _loads(row.get("frames"), [])
    same, at = (combine_frames(frames) if frames and row["state"] == DONE else (None, 0))
    worst = frames[at] if frames and same is not None else {}
    return {"id": row["id"], "state": row["state"], "cached": cached,
            "result": row.get("result_asset"), "cast": row.get("cast_id"),
            "views": _loads(row.get("views"), []), "judge": row.get("judge"),
            "same": same, "reasons": reasons_of(worst) if worst else [],
            # done: did any picture show a face to judge (False: unsure for want of one)
            "face": (evidence(frames) > 0) if frames and row["state"] == DONE else None,
            "p": [a.get("p") for a in worst.get("asks") or []] if worst else None,
            "at": worst.get("at"),
            "frames": [{"at": f.get("at"), "same": decide_frame(f), "face": face_seen(f),
                        "p": [a.get("p") for a in f.get("asks") or []]}
                       for f in frames] if row["state"] == DONE else [],
            "ms": row.get("ms"),
            "says": row.get("says") if row["state"] in OPEN_STATES else None,
            "error": row.get("error") if row["state"] in (FAILED, REFUSED, SKIPPED) else None}


def _plain(state: str, says: str, *, result: Optional[str] = None,
           cast: Optional[str] = None) -> dict:
    """An answer that is no row (nothing to compare, not a picture)."""
    return {"id": None, "state": state, "cached": False, "result": result, "cast": cast,
            "views": [], "judge": None, "same": None, "reasons": [], "face": None, "p": None,
            "at": None,
            "frames": [], "ms": None, "says": None, "error": says}


# --- the worker (the reader's pattern: a daemon pool, asked again while someone polls) ---------

_lock = threading.Lock()
_inflight: dict[str, Future] = {}
_seen: dict[str, float] = {}
_pool: list = []
#: test seams: how the worker pauses; the clock abandonment is measured on
SLEEP: Callable[[float], None] = time.sleep
CLOCK: Callable[[], float] = time.monotonic
#: a check nobody asked about for this long stops (the next ask starts it again)
ABANDON_S = R.ABANDON_S
BUSY_RETRY_S = R.BUSY_RETRY_S
DOWN_RETRIES_S = R.DOWN_RETRIES_S
WORKERS = 1
#: how long :func:`check` waits for a verdict before answering it open
INLINE_WAIT_S = 8.0


def _executor():
    with _lock:
        if not _pool:
            _pool.append(R._DaemonPool(WORKERS))
        return _pool[0]


def _touch(check_id: str) -> None:
    with _lock:
        _seen[check_id] = CLOCK()


def _abandoned(check_id: str) -> bool:
    with _lock:
        return CLOCK() - _seen.get(check_id, 0.0) > ABANDON_S


def _arm(check_id: str, iso) -> Future:
    ex = _executor()
    with _lock:
        fut = _inflight.get(check_id)
        if fut is not None and not fut.done():
            return fut
        fut = ex.submit(_work, check_id, iso)
        _inflight[check_id] = fut
    fut.add_done_callback(lambda f, cid=check_id: _forget(cid, f))
    return fut


def _forget(check_id: str, fut: Future) -> None:
    with _lock:
        if _inflight.get(check_id) is fut:
            _inflight.pop(check_id, None)


def _pause(db, check_id: str, why: str) -> None:
    _set(db, check_id, state=WAITING,
         says=f"paused: {why} and nobody is waiting — asking again starts it")


def _work(check_id: str, iso) -> None:
    from okuro.extensions import isolation

    scope = isolation.entered(iso) if iso is not None else contextlib.nullcontext()
    with scope:
        db = _db()
        try:
            _work_in_scope(db, check_id, iso)
        except Exception as exc:  # noqa: BLE001 — a check never stays open on a bug
            log.exception("studio identity: check %s failed", check_id)
            _set(db, check_id, state=FAILED, says=None,
                 error=f"the check broke: {type(exc).__name__}: {exc}"[:500])


def _file(asset_id: str) -> tuple[Optional[dict], Optional[Path]]:
    from okuro.assets import store

    row = store.get_asset(str(asset_id))
    path = store.resolve_file(row) if row else None
    return row, (Path(path) if path else None)


def _work_in_scope(db, check_id: str, iso) -> None:
    from okuro.extensions import isolation

    row = _row(db, check_id)
    if row is None or row["state"] not in OPEN_STATES:
        return
    if _abandoned(check_id):
        _pause(db, check_id, "it waited in line")
        return
    try:
        judge = judge_for()
    except R.NoReader as exc:
        _set(db, check_id, state=FAILED, says=None, error=str(exc)[:500])
        return
    _set(db, check_id, state=CHECKING, error=None,
         says=SAYS_LOADING if judge.running() is False else SAYS_CHECKING)
    res_row, res_path = _file(row["result_asset"])
    views = _loads(row.get("views"), [])
    files = [_file(v) for v in views]
    if res_path is None or any(p is None for _, p in files):
        _set(db, check_id, state=FAILED, says=None, error=NO_FILE)
        return
    with contextlib.ExitStack() as stack:
        if iso is not None:
            try:
                inputs = [isolation.asset_input(a, port="identity")
                          for a in [row["result_asset"], *views]]
                if any(f is None for f in inputs):     # fail closed: never an unchecked picture
                    raise IdentityError("a picture could not be handed to the input check")
                isolation.check_inputs(iso, inputs, reads=isolation.READS_INPUT)
                stack.enter_context(isolation.checked_words(
                    iso, [SYSTEM, PRESENCE, *(q for q, _ in ASKS)], reads=isolation.READS_WORDS))
            except Exception as exc:  # noqa: BLE001 — the isolation's refusal, in its words
                _set(db, check_id, state=REFUSED, says=None, error=str(exc)[:500] or "refused")
                return
            provider, cfg = judge.route
            why = isolation.refuse_route(provider, cfg, judge.endpoint)
            if why:
                _set(db, check_id, state=REFUSED, says=None, error=why)
                return
        try:
            pics = result_pictures(res_row, res_path)
            kept = [prepared(p.read_bytes()) for _, p in files]
        except IdentityError as exc:
            _set(db, check_id, state=FAILED, says=None, error=str(exc)[:500])
            return
        except Exception as exc:  # noqa: BLE001 — a picture that does not read
            _set(db, check_id, state=FAILED, says=None,
                 error=f"a picture could not be read ({type(exc).__name__})")
            return
        more = (lambda: more_frames(res_path)) if _media(res_row) == "video" else None
        _ask(db, check_id, row, judge, kept, pics, more=more)


def _ask(db, check_id: str, row: dict, judge, kept: list[bytes],
         pics: list[tuple[Optional[float], bytes]], *,
         more: Optional[Callable[[], list]] = None) -> None:
    """Ask the judge once per result picture (a clip: per frame) until every
    answer is in — a clip whose first frames show too few faces is asked on
    :data:`CLIP_MORE` too (``more``); a busy GPU or a judge that does not
    answer waits and asks again (paused when nobody asks)."""
    frames: list[dict] = []
    pics = list(pics)
    busy = down = starts = 0
    t0 = time.monotonic()
    while len(frames) < len(pics):
        at, jpeg = pics[len(frames)]
        try:
            if judge_version(judge.id) != row["judge_version"]:
                _set(db, check_id, state=FAILED, says=None,
                     error="the judge changed since this check was asked — check again")
                return
            got = judge.ask(kept, jpeg)
        except R.EngineStartFailed as exc:
            starts += 1
            wait = exc.retry_after_s if exc.retry_after_s is not None else R.START_RETRY_DEFAULT_S
            if starts > R.START_RETRIES or wait > R.START_WAIT_MAX_S:
                _set(db, check_id, state=FAILED, says=None,
                     error=f"the vision model could not start: {exc}"[:500])
                return
            _set(db, check_id, state=WAITING, says="the vision model did not start — trying again")
            SLEEP(max(wait, BUSY_RETRY_S))
            if _abandoned(check_id):
                _pause(db, check_id, "the vision model did not start")
                return
            continue
        except R.EngineBusy:
            busy += 1
            _set(db, check_id, state=WAITING,
                 says=f"no room on the GPU yet — waiting for it (asked {busy}×)")
            SLEEP(BUSY_RETRY_S)
            if _abandoned(check_id):
                _pause(db, check_id, "no room on the GPU")
                return
            continue
        except R.EngineDown as exc:
            if down >= len(DOWN_RETRIES_S):
                _set(db, check_id, state=FAILED, says=None, error=str(exc)[:500])
                return
            _set(db, check_id, state=WAITING,
                 says=f"the vision model is not answering — trying again ({exc})"[:300])
            SLEEP(DOWN_RETRIES_S[down])
            down += 1
            if _abandoned(check_id):
                _pause(db, check_id, "the vision model is not answering")
                return
            continue
        except (R.EngineFailed, IdentityError) as exc:
            _set(db, check_id, state=FAILED, says=None, error=str(exc)[:500])
            return
        face = got.get("face")
        frames.append({"at": at, **({"face": {k: face.get(k) for k in ("p", "word", "logprobs")}}
                                    if isinstance(face, dict) else {}),
                       "asks": [{k: a.get(k) for k in ("p", "word", "reasons", "logprobs")}
                                for a in got.get("asks") or []]})
        if more is not None and len(frames) == len(pics) and needs_more(frames):
            # a clip whose first frames show too few faces (a walk-in): read more of it
            try:
                pics += more()
            except Exception as exc:  # noqa: BLE001 — the frames asked so far decide
                log.info("studio identity: %s: further frames not read (%s)", check_id, exc)
            more = None
    _set(db, check_id, state=DONE, says=None, error=None,
         ms=int((time.monotonic() - t0) * 1000), frames=json.dumps(frames, ensure_ascii=False))


# --- THE hook ----------------------------------------------------------------------------------

def check(result_asset: str, kept_entry: dict, *, wait_s: Optional[float] = None,
          db: Any = None) -> dict:
    """THE SAME-PERSON CHECK: does ``result_asset`` (a picture or a clip)
    still show the person of ``kept_entry`` (a studio_cast entry: its pictures
    are the kept views; the result itself is left out of them)? -> the
    verdict (:func:`public`): ``state`` done with ``same`` yes | no | unsure
    and ``reasons``, or waiting / checking (ask again: the same call polls),
    failed / refused (``error``), skipped (not a picture or clip, nothing to
    compare with). Cached per result bytes, view bytes and judge version."""
    from okuro.extensions import isolation

    isolation.refuse_if_denied("Checking a person")
    iso = isolation.current()
    d = _db(db)
    cast_id = kept_entry.get("id")
    if kept_entry.get("role") and kept_entry["role"] not in person_roles():
        return _plain(SKIPPED, NOT_A_PERSON, result=result_asset, cast=cast_id)
    views = views_of(kept_entry, result_asset)
    if not views:
        return _plain(SKIPPED, NO_VIEWS, result=result_asset, cast=cast_id)
    res_row, res_path = _file(result_asset)
    if res_row is None:
        raise IdentityError("there is no such item here")
    if _media(res_row) not in ("image", "video"):
        return _plain(SKIPPED, NOT_A_PICTURE, result=result_asset, cast=cast_id)
    if res_path is None:
        return _plain(FAILED, NO_FILE, result=result_asset, cast=cast_id)
    view_shas = []
    for v in views:
        _, p = _file(v)
        if p is None:
            return _plain(FAILED, NO_FILE, result=result_asset, cast=cast_id)
        view_shas.append(_sha_file(p))
    try:
        judge = judge_for()
        version = judge_version(judge.id)
    except R.NoReader as exc:
        return _plain(FAILED, str(exc), result=result_asset, cast=cast_id)
    except (R.EngineDown, R.EngineBusy) as exc:
        return _plain(FAILED, f"the vision model cannot be named now: {exc}",
                      result=result_asset, cast=cast_id)
    key = check_key(_sha_file(res_path), view_shas, version)
    found = d.fetchone("SELECT * FROM studio_identity_checks WHERE key = ?", (key,))
    if found and found["state"] == DONE:
        return public(dict(found), cached=True)
    if found is None:
        d.execute("INSERT OR IGNORE INTO studio_identity_checks (id, key, cast_id, result_asset, "
                  "views, judge, judge_version, state, says) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  (str(uuid.uuid4()), key, cast_id, result_asset, json.dumps(views), judge.id,
                   version, WAITING, "in line to be checked"))
        found = d.fetchone("SELECT * FROM studio_identity_checks WHERE key = ?", (key,))
        if found["state"] == DONE:
            return public(dict(found), cached=True)
    elif found["state"] in (FAILED, REFUSED):
        _set(d, found["id"], state=WAITING, says="in line to be checked", error=None)
    check_id = found["id"]
    _touch(check_id)
    fut = _arm(check_id, iso)
    wait = INLINE_WAIT_S if wait_s is None else max(0.0, float(wait_s))
    if wait:
        try:
            fut.result(timeout=wait)
        except Exception:  # noqa: BLE001 — not done in time (or broke): the row says which
            pass
    return public(_row(d, check_id))


def check_view(view: dict) -> Optional[dict]:
    """THE PER-VIEW HOOK (media/views.on_view, Make views): a finished view of a
    KEPT PERSON is checked against the person's other views — non-blocking
    (``wait_s=0``: the answer lands in studio_identity_checks, the page follows
    it), in the scope the view was made in. None when the set keeps nobody or
    the kept thing is no person. ``view`` = {asset, cast, …} (views._tell)."""
    from okuro.media import studio_cast

    cast_id, asset = view.get("cast"), view.get("asset")
    if not cast_id or not asset:
        return None
    entry = studio_cast.get(str(cast_id))
    if entry is None or entry.get("role") not in person_roles():
        return None
    return check(str(asset), entry, wait_s=0)


def get(check_id: str, *, db: Any = None) -> Optional[dict]:
    """One check by id (None: not here). An open one is asked again."""
    from okuro.extensions import isolation

    d = _db(db)
    row = _row(d, check_id)
    if row is None:
        return None
    if row["state"] in OPEN_STATES:
        _touch(check_id)
        _arm(check_id, isolation.current())
    return public(row)


# --- person roles: which kept things a step makes a picture of ---------------------------------

def person_roles() -> frozenset:
    """The keepable roles that ARE a person — derived: a "use as" role whose
    label is one of the reader's person handles (Person, People: the who
    family), never an id typed here."""
    from okuro.media import studio_cast

    persons = {n.lower() for n, f in R.VOCAB[R.PICTURE] if f == "who" and n in ("Person", "People")}
    return frozenset(r["id"] for r in studio_cast.keepable_roles() if r["label"].lower() in persons)


def who_of(node: dict, body: dict, *, pictures: dict, roles: Optional[list] = None,
           badges: Optional[dict] = None, reading_asset=None) -> list[dict]:
    """The kept PERSONS one Make step takes (exact or by words) — the fact
    check's one rule of which kept things a step takes (studio_facts.keeps_of,
    a kept thing with no facts included) — ``[{cast, name, how}]``."""
    from okuro.media import studio_facts as FACTS

    persons = person_roles()
    keeps = FACTS.keeps_of(node, body, pictures=pictures, roles=roles, badges=badges,
                           reading_asset=reading_asset, need_facts=False)
    return [{"cast": k["cast"], "name": k.get("name"), "how": k["how"]}
            for k in keeps if k.get("role") in persons]


# --- the take: plan.identity, the runner's gate, Make again / Keep it anyway ------------------

#: the take's ``plan.identity.state``
T_CHECKING, T_SAME, T_UNSURE, T_DIFFERENT, T_ANYWAY, T_AGAIN, T_UNCHECKED, T_SKIPPED = (
    "checking", "same", "unsure", "different", "anyway", "again", "unchecked", "skipped")
#: what parks a run (studio_runs.park ``of``): the job's summary then never names a person
OF = "identity"
SAYS = "This may not be the same person: {who}"
UNSURE_SAYS = "okuro is not sure this is the same person: {who}"
UNCHECKED_SAYS = "okuro could not check whether this is the same person: {why}"
NOTHING_PARKED = "no step of this run waits on a same-person check"
SEED_PINNED = "the flow pins the seed of this step — remove that seed to make it again"
GONE = "it is no longer kept"
#: the gate's answers besides None (go on)
WAIT, PARKED = "wait", "parked"


def take_rec(t: dict) -> Optional[dict]:
    plan = t.get("plan")
    rec = plan.get(OF) if isinstance(plan, dict) else None
    return dict(rec) if isinstance(rec, dict) and rec.get("state") else None


def record(take_id: str, rec: dict, *, db: Any = None) -> None:
    """Keep the check on the take (``plan.identity``), merged into its plan."""
    _db(db).execute("UPDATE studio_takes SET plan = json_set(COALESCE(plan, '{}'), '$.identity', "
                    "json(?)) WHERE id = ?", (json.dumps(rec, ensure_ascii=False), str(take_id)))


def arm(take_id: str, who: list[dict], *, db: Any = None) -> None:
    """Before a step that takes a kept person is made: its take will be
    checked once it is made (the runner's :func:`gate`)."""
    if who:
        record(take_id, {"state": T_CHECKING, "who": who, "at": _now()}, db=db)


def _who_words(items: list[tuple[dict, dict]]) -> str:
    out = []
    for w, v in items:
        name = w.get("name") or "the kept person"
        why = "; ".join(v.get("reasons") or []) or v.get("error") or ""
        out.append(f"{name} — {why}" if why else name)
    return "; ".join(out)


def _covered(flow_id: str, t: dict, asset: str, casts: set, db: Any) -> Optional[dict]:
    """A Keep it anyway the person said for this very result (on any take of
    this node and step) that covers every person found different now."""
    rows = _db(db).fetchall("SELECT plan FROM studio_takes WHERE flow_id = ? AND node_id = ? "
                            "AND step = ?", (str(flow_id), t["node_id"], int(t.get("step") or 0)))
    for r in rows:
        rec = (_loads(r["plan"], {}) or {}).get(OF) or {}
        said = rec.get("anyway") if isinstance(rec, dict) else None
        if isinstance(said, dict) and said.get("result") == asset \
                and casts <= set(said.get("casts") or []):
            return said
    return None


def gate(run_row: dict, takes: list[dict], *, ask: Callable[[str, dict], dict],
         locked: Callable[[], bool], db: Any = None, log_: Optional[list] = None) -> Optional[str]:
    """THE RUNNER'S SAME-PERSON GATE, before its next step: every made take
    still to check is checked (``ask(result asset, kept entry)`` — the port's
    :func:`check`); one found "no" PARKS the run for the person (hold you, plain
    words, ``of: identity``) unless they kept this very result anyway before;
    unsure or not checkable is recorded and shown, never parked. A take parked
    before and not answered (Resume alone) parks again. -> None (go on), WAIT
    (a check is under way: poll again) or PARKED."""
    from okuro.media import studio_cast
    from okuro.media import studio_runs as RUNS

    log_ = log_ if log_ is not None else []
    for t in takes:
        rec = take_rec(t)
        if rec is None or t["state"] != RUNS.T_DONE:
            continue
        what = t["node_id"] + (f" step {t['step']}" if t.get("step") else "")
        if rec["state"] == T_DIFFERENT:
            RUNS.park(run_row["id"], RUNS.HOLD_YOU, rec.get("says") or SAYS.format(who="—"),
                      of=OF, db=db)
            log_.append(f"{what}: still waits for you (same person)")
            return PARKED
        if rec["state"] != T_CHECKING:
            continue
        asset = (t.get("asset_ids") or [None])[0]
        if not asset:
            record(t["id"], {**rec, "state": T_UNCHECKED, "says": UNCHECKED_SAYS.format(
                why="the step made nothing to look at")}, db=db)
            continue
        if locked():
            return PARKED
        got: list[tuple[dict, dict]] = []
        for w in rec.get("who") or []:
            entry = studio_cast.get(w["cast"], db=db)
            if entry is None:
                got.append((w, _plain(SKIPPED, GONE)))
                continue
            try:
                got.append((w, ask(asset, entry)))
            except Exception as exc:  # noqa: BLE001 — a refused or broken check: shown, never parked
                got.append((w, _plain(FAILED, f"{type(exc).__name__}: {exc}"[:300])))
        if any(v.get("state") in OPEN_STATES for _, v in got):
            return WAIT
        checks = [{"cast": w["cast"], "name": w.get("name"), "how": w.get("how"),
                   "check": v.get("id"), "state": v.get("state"), "same": v.get("same"),
                   "reasons": v.get("reasons") or [], "error": v.get("error")} for w, v in got]
        out = {**rec, "result": asset, "checks": checks, "checked_at": _now()}
        live = [(w, v) for w, v in got if v.get("state") != SKIPPED]
        if not live:
            # nothing to compare (a sound or words result, a person no longer
            # kept, no other picture of them): kept quietly, never shown
            record(t["id"], {**out, "state": T_SKIPPED}, db=db)
            continue
        no = [(w, v) for w, v in live if v.get("same") == NO]
        unsure = [(w, v) for w, v in live if v.get("same") == UNSURE]
        broken = [(w, v) for w, v in live if v.get("state") in (FAILED, REFUSED)]
        out["by_words"] = [w.get("name") for w, _ in (no or unsure)
                           if w.get("how") == "by_words" and w.get("name")]
        if no:
            said = _covered(run_row["flow_id"], t, asset, {w["cast"] for w, _ in no}, db)
            if said is not None:
                record(t["id"], {**out, "state": T_ANYWAY, "anyway": said,
                                 "says": SAYS.format(who=_who_words(no))}, db=db)
                log_.append(f"{what}: kept anyway, as you said ({len(no)} person(s))")
                continue
            says = SAYS.format(who=_who_words(no))
            record(t["id"], {**out, "state": T_DIFFERENT, "says": says}, db=db)
            RUNS.park(run_row["id"], RUNS.HOLD_YOU, says, of=OF, db=db)
            # counts only: the job's own log lives outside an isolation's store
            log_.append(f"{what}: parked for you — {len(no)} kept person(s) may not be the same")
            return PARKED
        if unsure:
            record(t["id"], {**out, "state": T_UNSURE,
                             "says": UNSURE_SAYS.format(who=_who_words(unsure))}, db=db)
            log_.append(f"{what}: not sure it is the same person ({len(unsure)})")
        elif broken:
            record(t["id"], {**out, "state": T_UNCHECKED, "says": UNCHECKED_SAYS.format(
                why="; ".join(v.get("error") or "" for _, v in broken))}, db=db)
            log_.append(f"{what}: the same-person check could not run ({len(broken)})")
        else:
            record(t["id"], {**out, "state": T_SAME}, db=db)
            log_.append(f"{what}: the same person ({len(got)} checked)")
    return None


def public_take(rec: Optional[dict], *, waits: Optional[bool] = None) -> Optional[dict]:
    """A take's same-person check as the page reads it."""
    if not isinstance(rec, dict) or not rec.get("state"):
        return None
    out = {k: rec.get(k) for k in ("state", "says", "result", "by_words") if rec.get(k) is not None}
    out["checks"] = [{k: c.get(k) for k in ("cast", "name", "how", "same", "reasons", "state",
                                            "error")} for c in rec.get("checks") or []]
    out["who"] = [{k: w.get(k) for k in ("cast", "name", "how")} for w in rec.get("who") or []]
    if isinstance(rec.get("anyway"), dict):
        out["anyway"] = {k: rec["anyway"].get(k) for k in ("by", "at")}
    if waits is not None:
        out["waits"] = waits
    return out


_RANK = {T_DIFFERENT: 0, T_CHECKING: 1, T_UNSURE: 2, T_UNCHECKED: 3, T_ANYWAY: 4, T_AGAIN: 5,
         T_SAME: 6, T_SKIPPED: 7}


def node_identity(takes: Iterable[dict]) -> Optional[dict]:
    """A node's same-person check in a run (its own take and its plan's
    steps): the one that matters most — a parked one, one under way, unsure …"""
    recs = [(take_rec(t), t) for t in takes]
    recs = [(r, t) for r, t in recs if r is not None and t.get("state") == "done"]
    if not recs:
        return None
    rec, t = min(recs, key=lambda x: _RANK.get(x[0]["state"], 9))
    return {**(public_take(rec) or {}), "take": t["id"], "step": int(t.get("step") or 0)}


def _parked(run_id: str, db: Any) -> list[dict]:
    from okuro.media import studio_runs as RUNS

    return [t for t in RUNS.takes_of(run_id, db=db) if t["state"] == RUNS.T_DONE
            and (take_rec(t) or {}).get("state") == T_DIFFERENT]


def _waiting(flow_id: str, run_id: str, db: Any) -> tuple[dict, list[dict]]:
    from okuro.media import studio_runs as RUNS

    run = RUNS._of_flow(flow_id, run_id, db)
    parked = _parked(run_id, db) if run["state"] == RUNS.PARKED else []
    if not parked:
        raise RUNS.Refusal(NOTHING_PARKED, code="nothing_parked")
    return run, parked


def keep_anyway(flow_id: str, run_id: str, *, db: Any = None, **resume) -> dict:
    """KEEP IT ANYWAY: the person's explicit verb on a run parked on a
    same-person check — recorded on the take (``plan.identity.anyway``: by
    you, when, for this result and these people) and the run resumes; the take
    flows on. KeyError: no such run · studio_runs.Refusal: nothing waits."""
    from okuro.media import studio_runs as RUNS

    _, parked = _waiting(flow_id, run_id, db)
    for t in parked:
        rec = take_rec(t) or {}
        casts = [c["cast"] for c in rec.get("checks") or [] if c.get("same") == NO]
        rec.update(state=T_ANYWAY, anyway={"by": "you", "at": _now(), "result": rec.get("result"),
                                           "casts": casts})
        record(t["id"], rec, db=db)
    return RUNS.resume_run(flow_id, run_id, db=db, **resume)


def make_again(flow_id: str, run_id: str, *, db: Any = None, **resume) -> dict:
    """MAKE AGAIN: the parked take stays (it is one take of the node, in Made);
    a NEW take of the same step with a fresh seed is planned in this run — made
    before anything that waits on it — and the run resumes. Refused for a node
    whose seed the flow pins (``seed_pinned``: the same seed makes the same
    picture). KeyError · studio_runs.Refusal (``nothing_parked``)."""
    from okuro.media import studio_flows
    from okuro.media import studio_runs as RUNS

    run, parked = _waiting(flow_id, run_id, db)
    flow = studio_flows.get(flow_id, db=db) or {}
    nodes = {n.get("id"): n for n in (flow.get("doc") or {}).get("nodes") or []}
    for t in parked:
        if not t.get("step") and RUNS.pinned_seed(nodes.get(t["node_id"]) or {}) is not None:
            raise RUNS.Refusal(SEED_PINNED, code="seed_pinned")
    d = _db(db)
    for t in parked:
        rec = take_rec(t) or {}
        rec.update(state=T_AGAIN, again={"by": "you", "at": _now()})
        record(t["id"], rec, db=d)
        d.execute("INSERT INTO studio_takes (id, run_id, flow_id, node_id, state, seed, step, "
                  "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                  (str(uuid.uuid4()), run_id, flow_id, t["node_id"], RUNS.T_WAITING,
                   RUNS.fresh_seed(t.get("seed")), int(t.get("step") or 0), _now()))
    return RUNS.resume_run(flow_id, run_id, db=db, **resume)


# --- test seams ----------------------------------------------------------------------------------

def drain(timeout: float = 10.0) -> None:
    """Wait until no check is being worked (tests)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with _lock:
            live = [f for f in _inflight.values() if not f.done()]
        if not live:
            return
        time.sleep(0.02)


def reset() -> None:
    """Forget the worker state (tests)."""
    with _lock:
        _inflight.clear()
        _seen.clear()
        pool = _pool[:]
        _pool.clear()
    for p in pool:
        p.shutdown(wait=False, cancel_futures=True)


__all__ = ["ASKS", "CHECKING", "CLIP_MORE", "FACE_AT", "MIN_EVIDENCE", "NO_FACE", "NO_FACE_SAYS",
           "PRESENCE", "evidence", "face_seen", "more_frames", "needs_more", "read_presence", "CLIP_AT", "DONE", "ENGINE_KINDS", "FAILED", "IdentityError", "JUDGE_FOR",
           "MAX_VIEWS", "NO", "NO_AT", "OF", "PARKED", "PROMPT_VERSION", "QUESTION", "REFUSED",
           "SKIPPED", "T_AGAIN", "T_ANYWAY", "T_CHECKING", "T_DIFFERENT", "T_SAME", "T_UNCHECKED",
           "T_SKIPPED", "T_UNSURE", "UNSURE", "VlmJudge", "WAIT", "WAITING", "YES", "YES_AT", "arm", "build_body",
           "check", "check_view", "clip_frames", "combine_frames", "configured", "decide", "decide_frame", "gate", "get",
           "grammar", "judge_for", "judge_version", "keep_anyway", "make_again", "node_identity",
           "parse_text", "person_roles", "prepared", "public", "public_take", "read_answer", "reasons_of",
           "record", "take_rec", "verdict_probs", "views_of", "who_of"]
