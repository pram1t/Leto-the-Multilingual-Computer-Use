"""Quick typed decisions by Sarvam Prism: no text to write or parse, only a probability for each option."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

from . import record

log = logging.getLogger(__name__)
RUPEES_PER_MILLION = 4.0  # pay as you go, docs.sarvam.ai pricing, December 2026
_PATIENCE = 1.5
_SURE = 0.85

_ANSWERED = {
    "type": "choice", "instructions": "What did the person answer?",
    "criteria": {
        "yes": "They clearly agree that it be done as asked",
        "no": "They refuse, or say to stop or wait",
        "something else": "They change the request, ask something, or want something else",
    },
}
_LANGUAGE = {
    "type": "choice", "instructions": "Which language is this text in? Names of apps, places and things do not count.",
    "criteria": {"english": "The sentence is English",
                 "other": "The sentence is another language, such as Hindi or Tamil, written in Latin letters"},
}
_WANTED = {
    "wanted": {
        "type": "choice", "instructions": "What did the person want regarding the next step?",
        "criteria": {
            "carry_out": "They want this step carried out: they asked to send, tell, submit, accept, delete, rename, close "
                         "or open exactly this",
            "sets_up": "It only sets up what they asked to find out and commits them to nothing: a filter, or a place or date "
                       "for a check",
            "prepare_only": "They only want something written, drafted, filled in, added or looked up; this step goes "
                            "further than they asked",
            "not_wanted": "They asked a question, asked for something else, or said not to do this",
        },
    },
    "upset": {
        "type": "noul", "instructions": "Would the person be upset if the assistant took the next step without checking "
                                        "with them first?",
        "criteria": {"true": "It goes beyond their words, or against them", "false": "It is just what their words asked for"},
    },
}


class Prism:
    def __init__(self, url: str, key: str) -> None:
        self._url = f"{url}/v2/systemone"
        self._client = httpx.AsyncClient(headers={"api-subscription-key": key}, timeout=10)

    async def _decide(self, about: str, state: dict[str, str], questions: dict[str, Any]) -> dict[str, Any] | None:
        """None when it does not answer in time: whoever asks must have another way."""
        began, answers, tokens, problem = time.perf_counter(), None, 0, None
        try:
            response = await asyncio.wait_for(self._client.post(
                self._url, json={"model": "sarvam-prism", "state": state, "questions": questions}), _PATIENCE)
            response.raise_for_status()
            body = response.json()
            answers, tokens = {k: body["answers"][k] for k in questions}, (body.get("usage") or {}).get("input_tokens") or 0
        except (httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError) as error:
            problem = repr(error)
            log.warning("prism: %s", problem)
        record.note("prism", about=about, state=state, answers=answers, problem=problem, tokens_in=tokens,
                    ms=round((time.perf_counter() - began) * 1000), rupees=round(tokens * RUPEES_PER_MILLION / 1e6, 6))
        return answers

    async def answer(self, asked: str, said: str) -> str | None:
        """yes, no or something else, or None when it is not sure."""
        found = await self._decide("answer", {"they were asked": asked, "they said": said}, {"answer": _ANSWERED})
        if found is None:
            return None
        option, share = max(found["answer"]["probabilities"].items(), key=lambda item: item[1])
        return option if share >= _SURE else None

    async def not_english(self, text: str) -> bool:
        """Whether text in Latin letters is sure to be another language."""
        found = await self._decide("language", {"text": text}, {"language": _LANGUAGE})
        return found is not None and found["language"]["probabilities"]["other"] >= _SURE

    async def objects(self, said: str, step: str) -> bool:
        """Whether this step clearly goes beyond what they said. It may only hold a step back, never allow one: it
        takes "write a reply" for "send it" too often."""
        found = await self._decide("next step", {"the person said": said, "the assistant's next step": step}, _WANTED)
        if found is None:
            return False
        return (wanted := found["wanted"]["probabilities"])["carry_out"] + wanted["sets_up"] < 0.5 or found["upset"]["noul"] > 0.8
