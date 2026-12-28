"""Leto says its answers and questions aloud, with Sarvam Bulbul, in the language they are written in."""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import time

import httpx

from . import record
from .prism import Prism

log = logging.getLogger(__name__)
RATE = 24_000
RUPEES_PER_1000 = 2.0  # pay as you go, docs.sarvam.ai pricing, December 2026
_LONGEST = 600
"""Characters. Anything longer is on the screen; hearing it out would take a minute."""

_SPEAKERS = {
    "hi-IN": "simran_enhi_companion", "en-IN": "simran_enhi_companion", "bn-IN": "roopa_bn_conversational",
    "gu-IN": "pooja_gu_conversational", "kn-IN": "chaitra_kn_conversation", "ml-IN": "anagha_ml_companion",
    "mr-IN": "ishita_mr_conversational", "od-IN": "rashmita_or_companion", "pa-IN": "anand_pa_conversation",
    "ta-IN": "nila_ta_customer", "te-IN": "kavitha_te_conversation",
}
_SCRIPTS = (
    (0x0900, "hi-IN"), (0x0980, "bn-IN"), (0x0A00, "pa-IN"), (0x0A80, "gu-IN"), (0x0B00, "od-IN"), (0x0B80, "ta-IN"),
    (0x0C00, "te-IN"), (0x0C80, "kn-IN"), (0x0D00, "ml-IN"),
)
"""Where each script's 128 characters begin."""


def language_of(text: str, heard: str = "") -> str:
    """By its letters. English words inside an Indian sentence do not make it English."""
    counts: dict[str, int] = {}
    for c in text:
        for start, language in _SCRIPTS:
            if start <= ord(c) < start + 0x80:
                counts[language] = counts.get(language, 0) + 1
    if not counts:
        return "en-IN"
    language = max(counts, key=counts.__getitem__)
    return "mr-IN" if language == "hi-IN" and heard == "mr-IN" else language


def speakable(text: str) -> str:
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[*_`#|<>]+", " ", text)
    text = re.sub(r" +([:;,.!?।])", r"\1", " ".join(text.split()))
    if len(text) <= _LONGEST:
        return text
    cut = text[:_LONGEST]
    end = max(cut.rfind(mark) for mark in (". ", "। ", "? ", "! ", "; "))
    return cut[: end + 1] if end > _LONGEST // 3 else cut.rsplit(" ", 1)[0]


def question(text: str, heard: str) -> str:
    """Leto's own questions are in English; for those who speak Hindi, ask in Hindi."""
    if heard != "hi-IN":
        return text
    for pattern, spoken in ((r"Press (.+)\?", r"\1 दबा दूँ?"), (r"Close (.+)\?", r"\1 बंद कर दूँ?"),
                            (r"Copy (.+) to the desktop\?", r"\1 desktop पर copy कर दूँ?")):
        if re.fullmatch(pattern, text, re.S):
            return re.sub(pattern, spoken, text, flags=re.S)
    return text


class Voice:
    """Call from the event loop only."""

    def __init__(self, url: str, key: str, heard: str, prism: Prism | None = None) -> None:
        self._url = f"{url}/text-to-speech/stream"
        self._client = httpx.AsyncClient(headers={"api-subscription-key": key}, timeout=httpx.Timeout(15, connect=5))
        self._other, self._prism = f"{url}/transliterate", prism
        self.heard = heard
        """The language they last spoke."""
        self._task: asyncio.Task | None = None

    def ask(self, text: str) -> None:
        self.say(question(text, self.heard))

    def say(self, text: str) -> None:
        self.hush()
        if text := speakable(text):
            self._task = asyncio.get_running_loop().create_task(self._speak(text))

    async def finished(self) -> None:
        if self._task is not None:
            await asyncio.wait([self._task])

    def hush(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _in_its_script(self, text: str) -> str:
        """Hindi in Latin letters, read by the English voice, is hard to follow. The model writes it now and then, whatever
        it is told, so it is put into its own script here."""
        if self._prism is None or self.heard == "en-IN" or language_of(text) != "en-IN" or not await self._prism.not_english(text):
            return text
        with record.timer() as took:
            try:
                answer = await self._client.post(self._other, json={
                    "input": text, "source_language_code": "auto", "target_language_code": self.heard}, timeout=3)
                answer.raise_for_status()
                changed = answer.json()["transliterated_text"] or text
            except (httpx.HTTPError, ValueError, KeyError) as error:
                log.warning("transliteration: %r", error)
                changed = text
        record.note("transliterated", text=text, into=changed, ms=took.ms)
        return changed

    async def _speak(self, text: str) -> None:
        import sounddevice

        text = await self._in_its_script(text)
        language = language_of(text, self.heard)
        body = {"text": text, "language_code": language, "speaker": _SPEAKERS[language], "model": "bulbul:v4-flash",
                "output_audio_codec": "linear16", "speech_sample_rate": RATE}
        began, first, problem, hushed = time.monotonic(), None, None, False
        waiting, lock, total, speaker = bytearray(), threading.Lock(), 0, None

        def fill(out, frames, _time, _status) -> None:
            with lock:
                have = min(len(waiting) & ~1, len(out))
                out[:have] = bytes(waiting[:have])
                del waiting[:have]
            out[have:] = bytes(len(out) - have)

        try:
            async with self._client.stream("POST", self._url, json=body) as response:
                if response.status_code != 200:
                    raise ValueError(f"{response.status_code}: {(await response.aread())[:200]!r}")
                async for piece in response.aiter_bytes():
                    with lock:
                        waiting += piece
                    total += len(piece)
                    if speaker is None:
                        first = time.monotonic()
                        speaker = sounddevice.RawOutputStream(samplerate=RATE, channels=1, dtype="int16", callback=fill)
                        speaker.start()
            while speaker is not None and len(waiting) > 1:
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.25)  # what the sound card still holds
        except asyncio.CancelledError:
            hushed = True
            raise
        except (httpx.HTTPError, ValueError, sounddevice.PortAudioError) as error:  # it is on the screen anyway
            problem = repr(error)
            log.warning("voice: %s", problem)
        finally:
            if speaker is not None:
                speaker.abort()
                speaker.close()
            record.note("voice", text=text, language=language, characters=len(text), hushed=hushed, problem=problem,
                        first_ms=round((first - began) * 1000) if first else None, audio_seconds=round(total / 2 / RATE, 2),
                        rupees=0 if problem else round(len(text) * RUPEES_PER_1000 / 1000, 5))
