"""Prism may hold a step back but never allow one; the voice picks the language by its letters. Nothing is sent."""
from __future__ import annotations

import asyncio

import pytest

from leto import voice
from leto.agent import Agent
from leto.engine import Engine
from leto.model import Reply
from leto.pointer import PointerHistory
from test_answers import Face, Keys, Model, meaning, words


class Prism:
    def __init__(self, verdict):
        self.verdict = verdict

    async def objects(self, said, step):
        return self.verdict

    async def answer(self, asked, said):
        return self.verdict


@pytest.mark.parametrize("objects, model_says, ordered", [
    (True, "yes", False), (False, "no", False), (False, "yes", True), (None, "yes", True),
])
def test_both_must_agree_that_a_step_was_ordered(objects, model_says, ordered):
    async def check():
        agent = Agent(Model(Reply(text=model_says)), *[lambda *a: None] * 4)
        agent.prism = Prism(objects) if objects is not None else None
        return await agent._was_ordered("press enter")

    assert asyncio.run(check()) is ordered


@pytest.mark.parametrize("sure, model_calls, handled", [("yes", 0, True), ("something else", 0, False), (None, 1, True)])
def test_the_model_reads_an_answer_only_when_prism_is_unsure(sure, model_calls, handled):
    async def check():
        model = Model(meaning("yes"))
        engine = Engine(PointerHistory(), Face(), Keys(), model, prism=Prism(sure))
        engine._asking, given = True, []
        engine._answer = given.append
        assert await engine.answered(words("haan")) is handled
        assert len(model.seen) == model_calls and given == ([True] if handled else [])

    asyncio.run(check())


def test_the_voice_speaks_the_language_it_is_written_in():
    assert voice.language_of("Gmail में 3 नए mails हैं") == "hi-IN"
    assert voice.language_of("हा mail बंद केला", "mr-IN") == "mr-IN"
    assert voice.language_of("YouTube open பண்ணிட்டேன்") == "ta-IN"
    assert voice.language_of("Done, Edge is open.", "hi-IN") == "en-IN"
    assert set(voice._SPEAKERS) == {"en-IN", *(language for _, language in voice._SCRIPTS), "mr-IN"}


def test_what_is_said_is_short_and_plain():
    assert voice.speakable("**Done**: see https://a.b/c now") == "Done: see now"
    assert len(voice.speakable("One sentence here. " * 100)) <= voice._LONGEST
    assert voice.question('Press "Send"?', "hi-IN") == '"Send" दबा दूँ?'
    assert voice.question('Press "Send"?', "ta-IN") == 'Press "Send"?'


def test_scouts_stay_on_the_open_web():
    from leto import scouts

    assert scouts._public("https://example.com/a?b=c") and scouts._public("http://8.8.8.8/")
    for address in ("http://localhost:3000", "http://127.0.0.1/", "http://192.168.1.1", "http://[::1]/", "http://printer/",
                    "file:///C:/Windows/win.ini", "http://nas.local/", "javascript:alert(1)"):
        assert not scouts._public(address), address
