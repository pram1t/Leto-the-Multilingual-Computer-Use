"""From timed words to actions: gather what was attended to, show it, and let the agent judge."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Callable
from typing import Protocol

from . import desktop, record
from .agent import Agent, Attended
from .attention import Attention, Zones
from .desktop import DesktopError, Target
from .model import ChatModel, ModelError
from .moments import Word, moments
from .pointer import PointerHistory
from .prism import Prism
from .vendor.skydive.support import UserAction
from .voice import Voice

log = logging.getLogger(__name__)
CONFIRM_SECONDS = 15.0
_REMEMBER_SECONDS = 180.0
_ANSWER = [{"type": "function", "function": {
    "name": "answer", "description": "What the person meant.",
    "parameters": {"type": "object", "required": ["meaning"], "properties": {
        "meaning": {"type": "string", "enum": ["yes", "no", "something else"]}}},
}}]


class Face(Protocol):
    """What the person sees. May be called from any thread."""

    def outline(self, shape: desktop.Rect, label: str, number: int) -> None: ...
    def zones(self, zones: Zones) -> None: ...
    def mark(self, shape: desktop.Rect | None) -> None: ...
    def clear(self) -> None: ...
    def status(self, text: str, mood: str = "idle") -> None: ...


class Catcher(Protocol):
    def catch(self, answer: Callable[[bool], None] | None, enter: bool = False) -> None: ...
    def let_go(self) -> None: ...


class Cancelled(Exception):
    pass


class Engine:
    def __init__(self, history: PointerHistory, face: Face, catcher: Catcher, model: ChatModel | None,
                 attention: Attention | None = None, voice: Voice | None = None, prism: Prism | None = None) -> None:
        self._history = history
        self._face = face
        self._catcher = catcher
        self._model = model
        self._attention = attention
        self._voice, self._prism = voice, prism
        self._past: deque[tuple[float, str]] = deque(maxlen=3)

    def attend(self, words: list[Word], since: float | None = None) -> list[Attended]:
        """What was looked at and pointed at, phrase by phrase, as things were before anything is done."""
        attended: list[Attended] = []
        for moment in moments(words, self._history, self._attention, since):
            mouse, target = moment.mouse, None
            # Next to a known gaze, a mouse left lying somewhere only misleads.
            if mouse and mouse.window and desktop.exists(mouse.window) and (moment.pointing or not moment.zones):
                target = desktop.describe(mouse.window, mouse.x, mouse.y, desktop.element_at(mouse.x, mouse.y))
            attended.append((moment, target))
        return attended

    async def handle(self, words: list[Word], since: float | None = None) -> str:
        """`since` is when the talk key went down. Returns the line shown at the end."""
        self._agent: Agent | None = None
        request = " ".join(w.text for w in words)
        outcome = "replaced"
        record.new_request()
        record.note("request", said=request, words=len(words), spoken=since is not None)
        started = time.monotonic()
        log.info("request: %s", request)
        try:
            if self._model is None:
                raise ModelError("Add SARVAM_API_KEY to .env first.")
            with record.timer() as took:
                attended = await asyncio.to_thread(self.attend, words, since)
            record.note("attended", ms=took.ms, eyes=self._attention is not None, phrases=[{
                "said": m.said, "pointing": m.pointing,
                "mouse": (m.mouse.x, m.mouse.y) if m.mouse else None,
                "red": m.zones.red if m.zones else None, "orange": m.zones.orange if m.zones else None,
                "yellow": m.zones.yellow if m.zones else None, "on": target.label if target else None,
            } for m, target in attended])
            self._face.clear()
            self._face.mark(None)
            zones = next((m.zones for m, _ in attended if m.zones), None)
            if zones:
                self._face.zones(zones)
            for number, (moment, target) in enumerate(attended):
                if target and moment.pointing:
                    self._face.outline(target.shape, target.label, number)
            line = await self._run_agent(self._model, request, attended, zones)
            outcome = "asked back" if self._agent and self._agent.question else "done"
            # What they say to a question belongs to the task that raised it.
            before = f"{self._unfinished} … " if self._unfinished else ""
            self._unfinished = f"{before}{request}" if outcome == "asked back" else ""
            if self._agent and self._agent.gave_up:
                outcome = "gave up"
            self._face.status(line, {"asked back": "asking", "gave up": "error"}.get(outcome, "done"))
            self._speak(line)
        except Cancelled:
            outcome, self._unfinished = "stopped by the person", ""
            line = f"Stopped. Done so far: {self._so_far()}" if self._so_far() else "Cancelled."
            self._face.status(line, "idle")
        except (DesktopError, ModelError, desktop.win.InputError) as error:
            outcome, self._unfinished = "failed", ""
            line = f"Done so far: {self._so_far()}. Then it failed: {error}" if self._so_far() else str(error)
            self._face.status(line, "error")
            self._speak(line)
        finally:
            record.note("end", outcome=outcome, ms=round((time.monotonic() - started) * 1000),
                        ms_since_last_word=round((time.monotonic() - words[-1].end) * 1000) if words else None,
                        line=locals().get("line"), did=self._agent.done if self._agent else [])
            if outcome == "replaced":  # corrected twice: all of it is still open
                self._unfinished = f"{self._unfinished} … {request}" if self._unfinished else request
            self._remember(request, locals().get("line") or "(NOT FINISHED: they said the next thing while you were doing this)")
            self._catcher.catch(None)
            self._face.clear()
        log.info("answer after %.1f s: %s", time.monotonic() - started, line)
        return line

    def _speak(self, line: str) -> None:
        if self._voice is not None and not self.paused():  # never over them
            self._voice.say(line)

    _agent: Agent | None = None

    def _so_far(self) -> str:
        return "; ".join(self._agent.done) if self._agent else ""

    _unfinished = ""
    """What they asked for before, if they spoke again before it was done."""

    def _remember(self, request: str, line: str) -> None:
        did = f" You did: {self._so_far()}." if self._so_far() else ""
        if self._agent and self._agent.plan():
            did += f" Your plan then: {self._agent.plan()}."
        self._past.append((time.monotonic(), f'They said: "{request}".{did} You replied: "{line}"'))

    def _before(self) -> str:
        now = time.monotonic()
        kept = [f"- {now - t:.0f} s ago. {what}" for t, what in self._past if now - t < _REMEMBER_SECONDS]
        if not kept:
            return ""
        open_task = ""
        if self._unfinished and now - self._past[-1][0] < _REMEMBER_SECONDS:
            open_task = (f'STILL OPEN: "{self._unfinished}" is not finished: they spoke, or you asked them something. If what they say now answers, corrects or adds '
                         "to it, do everything that is left of it too, changed as they say, before you finish. Drop it "
                         "only if they now want something else instead.\n\n")
        return "Just before:\n" + "\n".join(kept) + f"\n\n{open_task}Now. "

    async def _run_agent(self, model: ChatModel, request: str, attended: list[Attended], zones: Zones | None) -> str:
        self._face.status("", "thinking")
        latest = self._history.latest()
        at = (latest.x, latest.y) if latest else (0, 0)
        if zones:  # the screen looked at, wherever the mouse was left
            left, top, right, bottom = zones.red
            at = ((left + right) // 2, (top + bottom) // 2)

        def show(target: Target) -> None:
            self._face.clear()
            self._face.outline(target.shape, target.label, 0)

        async def press(keys: str) -> None:
            await asyncio.to_thread(self._catcher.let_go)
            try:
                await asyncio.to_thread(desktop.press, keys)
                await asyncio.sleep(0.05)
            finally:
                self._catcher.catch(self._stop)

        agent = self._agent = Agent(
            model, lambda text: self._face.status(text, "acting"), self.confirm, show, press, self._before(),
            self._wait_for_them, self._face.mark, self._tell,
        )
        agent.said, agent.prism = self._unfinished, self._prism
        task = asyncio.create_task(agent.run(request, attended, at))
        loop = asyncio.get_running_loop()
        self._stop = lambda _: loop.call_soon_threadsafe(task.cancel)
        self._catcher.catch(self._stop)
        try:
            return await task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise  # the program is closing, or a new request replaced this one
            raise Cancelled from None

        finally:
            self._stop = None

    talking: Callable[[], bool] = staticmethod(lambda: False)
    """Whether the talk key is down right now."""
    hearing = 0
    """How many things they said are still being made out."""

    def paused(self) -> bool:
        """Work waits while they speak: they may be correcting it. It goes on if nothing came of that."""
        return self.hearing > 0 or self.talking()

    async def _tell(self, text: str) -> None:
        """Say it, and go on when it has been said."""
        if self._voice is None or self.paused():
            await asyncio.sleep(min(max(len(text) / 18, 1.5), 7))  # time to read it
            return
        self._voice.say(text)
        try:
            await self._voice.finished()
        except asyncio.CancelledError:
            self._voice.hush()
            raise

    async def _wait_for_them(self) -> None:
        waited = time.monotonic()
        while self.paused() and time.monotonic() - waited < 90:
            await asyncio.sleep(0.03)

    _stop: Callable[[bool], None] | None = None
    _asking = False
    _excused_until = 0.0

    def user_acted(self, action: UserAction) -> None:
        """The person clicked or typed while the model was working: they win. Moving the mouse is fine, and so
        is the key that answers a question. Called from the input monitor's thread."""
        if action in (UserAction.POINTER_BUTTON, UserAction.KEY, UserAction.WHEEL):
            self._face.mark(None)  # the page may move under it
        stop = self._stop
        if stop is None or self._asking or time.monotonic() < self._excused_until:
            return
        if action is UserAction.KEY and self.talking():
            return  # the talk key: pause, do not stop
        if action in (UserAction.POINTER_BUTTON, UserAction.KEY):
            stop(False)

    async def confirm(self, question: str) -> bool:
        """Enter, or saying so, is yes. Esc, or no answer, is no."""
        loop = asyncio.get_running_loop()
        answered: asyncio.Future[bool] = loop.create_future()

        asked = time.monotonic()

        def answer(yes: bool) -> None:
            loop.call_soon_threadsafe(lambda: answered.done() or answered.set_result(yes))

        def key(yes: bool) -> None:
            # An Enter meant for the app they were typing in, a blink after the question came up, is not a yes.
            if not yes or time.monotonic() - asked >= 0.4:
                answer(yes)

        self._face.status(f"{question}   Enter  Yes   Esc  No", "asking")
        self._question, self._answer = question, answer
        self._until = asked + CONFIRM_SECONDS
        self._asking = True
        self._catcher.catch(key, enter=True)
        if self._voice is not None and not self.paused():
            self._voice.ask(question)
        try:
            while not answered.done() and (time.monotonic() < self._until or self.paused()):
                await asyncio.wait([answered], timeout=min(max(self._until - time.monotonic(), 0.05), 0.5))
            return answered.done() and answered.result()
        finally:
            if self._voice is not None:
                self._voice.hush()
            record.note("question", asked=question, ms=round((time.monotonic() - asked) * 1000),
                        answer=("yes" if answered.result() else "no") if answered.done() and not answered.cancelled()
                        else "none")
            self._excused_until = time.monotonic() + 3.5
            await asyncio.shield(asyncio.to_thread(self._catcher.let_go))
            self._excused_until = time.monotonic() + 0.4
            self._asking = False
            self._catcher.catch(self._stop)

    _question = ""
    _answer: Callable[[bool], None] = staticmethod(lambda yes: None)
    _until = 0.0

    def wait_for_voice(self) -> None:
        """They began to talk while something waits for a yes: give them time."""
        self._until = max(self._until, time.monotonic() + CONFIRM_SECONDS + 10)

    async def answered(self, words: list[Word]) -> bool:
        """Whether these words were the yes or no that is being waited for, in any language. Prism reads them, and the
        model when Prism is not sure, since no list of words would do."""
        if not self._asking or self._model is None:
            return False
        said = " ".join(w.text for w in words)
        meaning = await self._prism.answer(self._question, said) if self._prism is not None else None
        if meaning is None:
            meaning = await self._read_answer(said)
            if meaning is None:
                return True  # still waiting
        log.info("asked %r, they said %r: %s", self._question, said, meaning)
        record.note("spoken_answer", asked=self._question, said=said, meaning=meaning)
        if meaning not in ("yes", "no") or not self._asking:
            return False
        self._answer(meaning == "yes")
        return True

    async def _read_answer(self, said: str) -> str | None:
        try:
            reply = await self._model.respond([
                {"role": "system", "content": "A person was asked before something is done on their computer. Decide "
                 "what they answered. Say yes only if they clearly agree. A new or changed request is something else."},
                {"role": "user", "content": f"Asked: {self._question}\nThey said: {said}"},
            ], _ANSWER, lambda _: None, lambda _: None)
        except ModelError as error:
            log.warning("could not read the spoken answer: %s", error)
            self._face.status(f"{self._question}   Enter  Yes   Esc  No", "asking")
            return None
        return next((c.arguments.get("meaning") for c in reply.calls), "something else")
