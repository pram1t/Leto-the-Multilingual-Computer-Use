"""Sarvam realtime speech-to-text, with every word placed on the same clock as the pointer."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from collections import deque
from collections.abc import Callable
from urllib.parse import urlencode

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from . import record
from .moments import Word

log = logging.getLogger(__name__)
RATE = 16_000
BLOCK_SECONDS = 0.05
PRE_ROLL_SECONDS = 0.4
FINAL_TIMEOUT = 8.0
RUPEES_PER_MINUTE = 0.49  # pay as you go, docs.sarvam.ai pricing, December 2026


class SpeechError(RuntimeError):
    """The message is fit to show."""


class Microphone:
    """Hands out (time the block began, samples) while recording. Cold by default: the device is only open
    while the talk key is held. Warm keeps it open, and the last moments in memory, so no word is clipped."""

    def __init__(self, warm: bool) -> None:
        self._warm = warm
        self._stream = None
        self._sink: Callable[[float, bytes], None] | None = None
        self._recent: deque[tuple[float, bytes]] = deque(maxlen=int(PRE_ROLL_SECONDS / BLOCK_SECONDS))
        if warm:
            self._open()

    def _open(self) -> None:
        import sounddevice

        def callback(data, frames, _time, status) -> None:
            if status:
                log.info("microphone: %s", status)
            block = (time.monotonic() - frames / RATE, bytes(data))
            sink = self._sink
            if sink is not None:
                sink(*block)
            else:
                self._recent.append(block)

        try:
            self._stream = sounddevice.RawInputStream(
                samplerate=RATE, channels=1, dtype="int16", blocksize=int(RATE * BLOCK_SECONDS),
                latency="low", callback=callback,
            )
            self._stream.start()
        except (sounddevice.PortAudioError, ValueError) as error:
            self._stream = None
            raise SpeechError(f"the microphone will not open: {error}") from error

    def start(self, sink: Callable[[float, bytes], None]) -> None:
        for block in list(self._recent):
            sink(*block)
        self._recent.clear()
        self._sink = sink
        if self._stream is None:
            self._open()

    def stop(self) -> None:
        self._sink = None
        if not self._warm:
            self.close()

    def close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.stop()
            stream.close()


def to_words(message: dict, began: float) -> list[Word]:
    """Words of a `transcript.final`. Missing times are spread evenly over the utterance."""
    raw = [w for w in message.get("words") or [] if (w.get("text") or "").strip()]
    if not raw:
        raw = [{"text": t} for t in (message.get("text") or "").split()]
    if not raw:
        return []
    first = message.get("start_s") or 0.0
    last = message.get("end_s") or first + 0.35 * len(raw)
    step = (last - first) / len(raw)
    words: list[Word] = []
    for i, w in enumerate(raw):
        start, end = w.get("start"), w.get("end")
        start = first + i * step if start is None else start
        end = start + step if end is None else end
        # One timed entry can hold several tokens; share its time between them.
        tokens = w["text"].split()
        share = (end - start) / len(tokens)
        words += [
            Word(t, began + start + j * share, began + start + (j + 1) * share) for j, t in enumerate(tokens)
        ]
    return words


def _silent(pcm: bytes) -> bool:
    """Whether nobody spoke: recognition turns pure noise into words such as "haan", which here could mean yes."""
    import numpy as np

    samples = np.frombuffer(pcm, np.int16).astype(np.float64)
    blocks = samples[: len(samples) // 800 * 800].reshape(-1, 800)
    if not len(blocks):
        return True
    loud = np.sqrt((blocks**2).mean(axis=1))
    return bool(np.percentile(loud, 95) < 400 and np.percentile(loud, 95) < 2.5 * np.percentile(loud, 10) + 1)


_FRAME = 8000
"""Bytes at once. Sarvam drops anything over 16000, and that much piles up while connecting."""


class Utterance:
    # No keyterms: with app names as hints, Sarvam wrote apps nobody had named into plain sentences.
    """One press of the talk key: feed audio while it is held, then await the words."""

    def __init__(self, url: str, key: str, language: str, on_partial: Callable[[str], None]) -> None:
        query = urlencode({
            "model": "saaras:v4", "mode": "codemix", "language_code": language, "stream_type": "fast",
            "endpointing": "manual", "encoding": "linear16", "sample_rate": RATE,
            "return_timestamps": "true", "timestamp_granularity": "word",
        })
        self._url = f"{url}/speech-to-text-realtime/ws?{query}"
        self._key = key
        self._on_partial = on_partial
        self._more = asyncio.Event()
        self._ended = False
        self._began: float | None = None
        self._opened, self._connected, self._heard_first = time.monotonic(), None, None
        self._pcm = bytearray()
        self.language = "" if language == "auto" else language
        """What they spoke. With "auto", known once the words are."""
        self._task = asyncio.create_task(self._run())

    def feed(self, began: float, samples: bytes) -> None:
        if self._began is None:
            self._began = began
        self._pcm += samples
        self._more.set()

    async def finish(self) -> list[Word]:
        self._ended = True
        self._more.set()
        released, words, problem = time.monotonic(), [], None
        quiet = _silent(bytes(self._pcm))
        try:
            words = await asyncio.wait_for(self._task, FINAL_TIMEOUT)
            return [] if quiet else words
        except TimeoutError as error:
            problem = "Sarvam took too long to answer"
            raise SpeechError(problem) from error
        except SpeechError as error:
            problem = str(error)
            raise
        finally:
            def since_open(t: float | None) -> int | None:
                return None if t is None else round((t - self._opened) * 1000)

            record.note(
                "speech", file=record.sound(bytes(self._pcm), RATE),
                audio_seconds=round(len(self._pcm) / 2 / RATE, 2), connect_ms=since_open(self._connected),
                first_words_ms=since_open(self._heard_first), final_ms=round((time.monotonic() - released) * 1000),
                rupees=round(len(self._pcm) / 2 / RATE / 60 * RUPEES_PER_MINUTE, 5), silent=quiet, words=len(words), text=" ".join(w.text for w in words), problem=problem,
                language=self.language, times=[(w.text, round(w.start - (self._began or 0), 2), round(w.end - (self._began or 0), 2)) for w in words],
            )

    def cancel(self) -> None:
        self._task.cancel()

    async def _send(self, socket) -> None:
        await socket.send(json.dumps({"event": "speech_start"}))
        sent = 0
        while True:
            ended = self._ended
            if samples := bytes(self._pcm[sent : sent + _FRAME]):
                sent += len(samples)
                audio = base64.b64encode(samples).decode()
                await socket.send(json.dumps({"event": "audio_input", "audio": audio}))
            elif ended:
                break
            else:
                self._more.clear()
                await self._more.wait()
        await socket.send(json.dumps({"event": "speech_end"}))
        await socket.send(json.dumps({"event": "end"}))

    async def _run(self) -> list[Word]:
        words: list[Word] = []
        try:
            async with connect(
                self._url, additional_headers={"api-subscription-key": self._key}, open_timeout=6
            ) as socket:
                self._connected = time.monotonic()
                sending = asyncio.create_task(self._send(socket))
                try:
                    async for raw in socket:
                        message = json.loads(raw)
                        match message.get("event"):
                            case "transcript.partial":
                                self._heard_first = self._heard_first or time.monotonic()
                                self._on_partial(message.get("text", ""))
                            case "transcript.final":
                                words += to_words(message, self._began or time.monotonic())
                                self.language = message.get("language") or self.language
                            case "session.end":
                                return words
                            case "error":
                                log.warning("speech: %s", message)
                                if message.get("is_fatal"):
                                    raise SpeechError(f"Sarvam speech: {message.get('message', 'error')}")
                    raise SpeechError("Sarvam closed the connection early (check the key and credits)")
                finally:
                    sending.cancel()
        except (OSError, WebSocketException, TimeoutError) as error:
            raise SpeechError(f"cannot reach Sarvam speech: {error}") from error
