"""Everything Leto hears, sees, decides and does, one line of JSON per event, kept for good in logs/.

It stays on this computer. `python -m leto.stats` turns it into numbers.
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)
FOLDER = Path(os.environ.get("LETO_LOGS") or Path(__file__).resolve().parent.parent / "logs")
_lock = threading.Lock()
_file = None
_count = 0
_request: contextvars.ContextVar[int | None] = contextvars.ContextVar("request", default=None)


def begin(**about: Any) -> Path:
    """A new file for this run. Until then `note` does nothing, so tests leave no trace."""
    global _file
    FOLDER.mkdir(parents=True, exist_ok=True)
    path = FOLDER / f"{datetime.now():%Y-%m-%d_%H-%M-%S}_{os.getpid()}.jsonl"
    _file = path.open("a", encoding="utf-8", buffering=1)
    note("start", **about)
    return path


def end() -> None:
    global _file
    note("stop")
    with _lock:
        if _file is not None:
            _file.close()
            _file = None


def new_request() -> int:
    """What is noted from here on, in this task and those it starts, belongs to this request."""
    global _count
    with _lock:
        _count += 1
        _request.set(_count)
        return _count


def note(event: str, **fields: Any) -> None:
    """Never raises: a full disk must not stop what the person asked for."""
    if _file is None:
        return
    line = {"at": datetime.now().isoformat(timespec="milliseconds"), "event": event, "request": _request.get(), **fields}
    try:
        text = json.dumps(line, ensure_ascii=False, default=str)
        with _lock:
            if _file is not None:
                _file.write(text + "\n")
    except (OSError, ValueError) as error:
        log.warning("could not record %s: %s", event, error)


def picture(name: str, url: str) -> None:
    """Each picture the model was sent."""
    import base64

    _keep(f"{name}.jpg", lambda: base64.b64decode(url.partition(",")[2]))


def sound(pcm: bytes, rate: int) -> str | None:
    """What the microphone heard, as Sarvam got it. Returns the file's name."""
    import io
    import wave

    def make() -> bytes:
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm)
        return out.getvalue()

    return _keep("voice.wav", make) if pcm else None


def _keep(name: str, make: Callable[[], bytes]) -> str | None:
    """Beside the record, unless LETO_KEEP_MEDIA=0."""
    if _file is None or os.environ.get("LETO_KEEP_MEDIA") == "0":
        return None
    try:
        folder = FOLDER / Path(_file.name).stem
        folder.mkdir(exist_ok=True)
        path = folder / f"{datetime.now():%H-%M-%S-%f}_{name}"
        path.write_bytes(make())
        note("file", name=path.name)
        return path.name
    except (OSError, ValueError) as error:
        log.warning("could not keep %s: %s", name, error)
        return None


class timer:
    """with timer() as t: ...   then t.ms"""

    ms = 0

    def __enter__(self) -> timer:
        self._began = time.perf_counter()
        return self

    def __exit__(self, *_: object) -> None:
        self.ms = round((time.perf_counter() - self._began) * 1000)
