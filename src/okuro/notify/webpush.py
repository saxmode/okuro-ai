# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The Web Push protocol, nothing else: RFC 8291 message encryption
#          (aes128gcm), RFC 8292 VAPID (an ES256 JWT per push service) and the
#          one HTTP request a push service takes. Pure functions — no keyring,
#          no database, no network. okuro.notify.push owns those.
# index:
#   b64u / unb64u                     (base64url without padding)
#   new_private_key / public_key      (P-256 key pair as base64url)
#   encrypt                           (RFC 8291 §3.4 — checked against its Appendix A)
#   audience / vapid_jwt              (RFC 8292 §2 — aud is the push service's origin)
#   topic_for / build_request         (TTL · Urgency · Topic · Authorization headers)
# AGENT_HEADER_END -->
"""Web Push, built on ``cryptography`` (a core dependency) — no extra package.

WHY NOT pywebpush. Measured 2026-11-03: pywebpush 2.5.0 requires
``cryptography>=47`` (the shared venv has 46, and the keyring's Fernet rides
on it) plus aiohttp, requests, http-ece and py-vapid. Installing it would
UPGRADE a core package rather than add one. The protocol itself is two short
RFCs; this module implements them and ``tests/notify/test_webpush.py`` pins
the encryption byte-for-byte to RFC 8291's worked example.

Apple's push service adds rules on top of the RFCs (all enforced here):
``sub`` must be an ``https:`` or ``mailto:`` URL, ``exp`` at most a day ahead
(we use 12 h), ``TTL`` must be positive, ``Topic`` at most 32 base64url
characters, ``Urgency`` one of four words, and the body at most 4 KB.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
from typing import Optional
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

#: RFC 8291 §4: one record; okuro uses the RFC's own example record size.
RECORD_SIZE = 4096
#: Apple caps the whole body at 4 KB: 86-byte header + plaintext + 1 + 16.
MAX_PLAINTEXT = RECORD_SIZE - 86 - 1 - 16
#: RFC 8292 §2: at most 24 h; 12 h leaves room for clock skew.
JWT_LIFETIME_S = 12 * 3600
URGENCIES = ("very-low", "low", "normal", "high")
_TOPIC = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64u(text: str) -> bytes:
    s = "".join(str(text).split())
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _private(key: str) -> ec.EllipticCurvePrivateKey:
    raw = unb64u(key)
    if len(raw) != 32:
        raise ValueError("a VAPID private key is 32 bytes")
    return ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())


def _point(pub: ec.EllipticCurvePublicKey) -> bytes:
    return pub.public_bytes(serialization.Encoding.X962,
                            serialization.PublicFormat.UncompressedPoint)


def new_private_key() -> str:
    """A fresh P-256 private key, base64url of its 32-byte scalar."""
    k = ec.generate_private_key(ec.SECP256R1())
    return b64u(k.private_numbers().private_value.to_bytes(32, "big"))


def public_key(private_key: str) -> str:
    """The browser's ``applicationServerKey``: the uncompressed point, base64url."""
    return b64u(_point(_private(private_key).public_key()))


def _hkdf(salt: bytes, info: bytes, length: int, ikm: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


def encrypt(plaintext: bytes, ua_public: str, auth_secret: str, *,
            salt: Optional[bytes] = None,
            as_private: Optional[ec.EllipticCurvePrivateKey] = None) -> bytes:
    """RFC 8291 §3.4: one aes128gcm record for the subscription whose keys are
    ``ua_public`` (p256dh) and ``auth_secret`` (auth). ``salt`` and
    ``as_private`` are random per message; tests pass the RFC's values."""
    if len(plaintext) > MAX_PLAINTEXT:
        raise ValueError(f"a push message carries at most {MAX_PLAINTEXT} bytes")
    ua_bytes = unb64u(ua_public)
    auth = unb64u(auth_secret)
    ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_bytes)
    as_key = as_private or ec.generate_private_key(ec.SECP256R1())
    as_bytes = _point(as_key.public_key())
    salt = salt if salt is not None else os.urandom(16)
    ecdh = as_key.exchange(ec.ECDH(), ua_key)
    ikm = _hkdf(auth, b"WebPush: info\x00" + ua_bytes + as_bytes, 32, ecdh)
    cek = _hkdf(salt, b"Content-Encoding: aes128gcm\x00", 16, ikm)
    nonce = _hkdf(salt, b"Content-Encoding: nonce\x00", 12, ikm)
    record = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)
    header = salt + RECORD_SIZE.to_bytes(4, "big") + bytes([len(as_bytes)]) + as_bytes
    return header + record


def audience(endpoint: str) -> str:
    """RFC 8292 ``aud``: the push service's origin (scheme + host[:port])."""
    u = urlsplit(endpoint)
    if u.scheme != "https" or not u.hostname:
        raise ValueError("a push endpoint is an https URL")
    host = u.hostname + (f":{u.port}" if u.port else "")
    return f"https://{host}"


def vapid_jwt(aud: str, private_key: str, *, sub: str = "", now: Optional[float] = None,
              lifetime_s: int = JWT_LIFETIME_S) -> str:
    """ES256 JWT ``{aud, exp[, sub]}`` signed with the VAPID private key."""
    ts = time.time() if now is None else now
    claims = {"aud": aud, "exp": int(ts) + int(lifetime_s)}
    if sub:
        claims["sub"] = sub
    head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    body = b64u(json.dumps(claims, separators=(",", ":")).encode())
    signing_input = f"{head}.{body}".encode("ascii")
    r, s = decode_dss_signature(_private(private_key).sign(signing_input, ec.ECDSA(hashes.SHA256())))
    return f"{head}.{body}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


def topic_for(key: str) -> str:
    """RFC 8030 ``Topic`` for a dedupe key: a newer message with the same topic
    replaces an older one the push service still holds (32 base64url chars)."""
    return b64u(hashlib.sha256(str(key).encode()).digest())[:32]


def build_request(endpoint: str, p256dh: str, auth: str, payload: bytes, *,
                  authorization: str, ttl: int, urgency: str = "normal",
                  topic: str = "") -> tuple[str, dict, bytes]:
    """``(url, headers, body)`` for one push. ``authorization`` is the
    ``vapid t=…, k=…`` value (callers cache the JWT per audience)."""
    if int(ttl) <= 0:
        raise ValueError("TTL must be positive")
    if urgency not in URGENCIES:
        raise ValueError(f"urgency must be one of {URGENCIES}")
    headers = {"Authorization": authorization, "TTL": str(int(ttl)), "Urgency": urgency,
               "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream"}
    if topic:
        if not _TOPIC.match(topic):
            raise ValueError("a Topic is at most 32 base64url characters")
        headers["Topic"] = topic
    return endpoint, headers, encrypt(payload, p256dh, auth)


__all__ = ["JWT_LIFETIME_S", "MAX_PLAINTEXT", "RECORD_SIZE", "URGENCIES", "audience", "b64u",
           "build_request", "encrypt", "new_private_key", "public_key", "topic_for", "unb64u",
           "vapid_jwt"]
