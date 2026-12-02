# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The byte cap at the effect (owner decision O3 = C, 2026-10-12): a
#   download running under the owner's Try permission counts the bytes it
#   really writes and stops before writing the chunk that would pass the
#   allowed size. The partial file stays (resumable); the caller turns the
#   stop into an owner question bound to the real size.
# index: ByteCapExceeded | ByteCap (add / remaining / hf_tqdm_class) |
#   no_xet (byte-checked HF transfer while a cap is in force)
# AGENT_HEADER_END -->
"""One byte counter for every byte writer a pre-consent can cover.

The writers are ``acquire._download_to`` / ``acquire._download_hf`` (HF
``snapshot_download``) and ``source_http.SourceClient.download`` (Civitai). Both call
:meth:`ByteCap.add` with each chunk BEFORE writing it:

* Civitai: the streamed loop checks every 1 MiB chunk itself.
* HF: ``snapshot_download(tqdm_class=cap.hf_tqdm_class())`` — huggingface_hub
  calls ``progress.update(len(chunk))`` before ``temp_file.write(chunk)``
  (``file_download.http_get``, measured on 1.10.1), and every file's progress
  is aggregated into ONE ``unit="B"`` bar of that class, so raising there
  stops each worker before its next write. The Xet transfer reports bytes
  from native code after the fact, so while a cap is in force it is turned
  off (:func:`no_xet`) and HF falls back to the byte-checked HTTP path.
"""

from __future__ import annotations

import contextlib
import threading
from typing import Iterator, Optional


class ByteCapExceeded(Exception):
    """The next chunk would pass the allowed size; nothing of it was written."""

    def __init__(self, written_bytes: int, cap_bytes: int):
        super().__init__(f"stopped at {written_bytes} bytes — the allowed size is "
                         f"{cap_bytes} bytes")
        self.written_bytes = int(written_bytes)
        self.cap_bytes = int(cap_bytes)


class ByteCap:
    """Bytes allowed for one download (shared by every file it writes)."""

    def __init__(self, cap_bytes: int):
        if int(cap_bytes) <= 0:
            raise ValueError("a byte cap is more than 0 bytes")
        self.cap_bytes = int(cap_bytes)
        self.written = 0
        self._lock = threading.Lock()

    @property
    def remaining(self) -> int:
        return max(0, self.cap_bytes - self.written)

    def add(self, n: int) -> None:
        """Count ``n`` bytes about to be written; raise instead when they
        would pass the cap (they are then not counted)."""
        n = int(n or 0)
        with self._lock:
            if self.written + n > self.cap_bytes:
                raise ByteCapExceeded(self.written, self.cap_bytes)
            self.written += n

    def hf_tqdm_class(self):
        """A tqdm class for ``snapshot_download``: its byte bar (unit "B")
        feeds :meth:`add`; any other bar (the file count) only counts. The
        count is kept here, not in tqdm — a disabled bar does not count."""
        from tqdm.auto import tqdm

        cap = self

        class _CappedBar(tqdm):
            def __init__(self, *args, **kwargs):
                kwargs["disable"] = True
                self._bytes = kwargs.get("unit") == "B"
                super().__init__(*args, **kwargs)

            def update(self, n=1):
                if self._bytes and n:
                    cap.add(int(n))
                return super().update(n)

        return _CappedBar


_xet_lock = threading.Lock()
_xet_users = 0
_xet_before: Optional[bool] = None


@contextlib.contextmanager
def no_xet() -> Iterator[None]:
    """HF downloads take the byte-checked HTTP path while any capped download
    runs in this process (reference-counted; restored after the last)."""
    global _xet_users, _xet_before
    from huggingface_hub import constants

    with _xet_lock:
        if _xet_users == 0:
            _xet_before = constants.HF_HUB_DISABLE_XET
            constants.HF_HUB_DISABLE_XET = True
        _xet_users += 1
    try:
        yield
    finally:
        with _xet_lock:
            _xet_users -= 1
            if _xet_users == 0:
                constants.HF_HUB_DISABLE_XET = bool(_xet_before)


__all__ = ["ByteCap", "ByteCapExceeded", "no_xet"]
