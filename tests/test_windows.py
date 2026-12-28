"""Real windows, but only ones these tests open themselves. The mouse is never moved: pointing is simulated by
writing pointer history. No clicks or keys are sent."""
from __future__ import annotations

import asyncio
import subprocess
import sys
import time
import uuid

import pytest

from leto import desktop
from leto.agent import Agent
from leto.engine import Engine
from leto.model import Reply, ToolCall
from leto.moments import Word
from leto.pointer import PointerHistory, Sample
from leto.vendor.skydive.support import UserAction

_WINDOW = """
import sys, tkinter as tk
root = tk.Tk(); root.title(sys.argv[1]); root.geometry(sys.argv[2]); root.attributes('-topmost', True)
root.mainloop()
"""


class Face:
    def __init__(self):
        self.outlines, self.lines = [], []

    def outline(self, shape, label, number):
        self.outlines.append((label, number))

    def zones(self, zones):
        self.zoned = zones

    def clear(self):
        pass

    def mark(self, shape):
        pass

    def status(self, text, mood="idle"):
        self.lines.append((mood, text))


class Catcher:
    """Answers as the person would: `reply` is what Enter/Esc gives when something asks."""

    def __init__(self, reply=None, on_preview=False):
        self.reply, self.on_preview, self.asked = reply, on_preview, 0

    def catch(self, answer, enter=False):
        if answer and enter:
            self.asked += 1
            if self.reply is not None:
                asyncio.get_running_loop().call_later(0.45, answer, self.reply)
        elif answer and self.on_preview:
            answer(False)

    def let_go(self):
        self.catch(None)


@pytest.fixture
def two_windows():
    tag = uuid.uuid4().hex[:6]
    names = [f"leto-a-{tag}", f"leto-b-{tag}"]
    spots = ["360x240+80+120", "360x240+520+120"]
    running = [subprocess.Popen([sys.executable, "-c", _WINDOW, n, s]) for n, s in zip(names, spots)]
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            found = {t.title: t for t in desktop.list_windows()}
            if all(n in found for n in names):
                break
            time.sleep(0.05)
        yield [found[n] for n in names]
    finally:
        for process in running:
            process.kill()
            process.wait()


def point(history: PointerHistory, target, start: float, end: float) -> None:
    left, top, right, bottom = desktop.rect_of(target.window)
    x, y = (left + right) // 2, (top + bottom) // 2
    window = desktop.window_at(x, y)
    assert window == target.window, "something covers the test window"
    t = start
    while t < end:
        history.add(Sample(t, x, y, window))
        t += 1 / 60


def say(text: str, start: float) -> list[Word]:
    return [Word(t, start + i * 0.4, start + i * 0.4 + 0.3) for i, t in enumerate(text.split())]


def engine(history, catcher=None, model=None, attention=None):
    face = Face()
    return Engine(history, face, catcher or Catcher(), model, attention), face


def test_the_desktop_is_never_closed():
    shell = desktop.user32.GetShellWindow()
    with pytest.raises(desktop.DesktopError):
        desktop.close(shell)


class Script:
    """A model that plays back replies."""

    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    async def respond(self, messages, tools, on_call, on_text, think="none"):
        self.seen.append(messages[-1])
        reply = self.replies.pop(0)
        for call in reply.calls:
            on_call(call)
            await asyncio.sleep(0)
        return reply


def moving(history: PointerHistory, target) -> None:
    """The mouse comes to `target` and stays: pointing, not lying about."""
    history.add(Sample(-0.5, 5, 5, None))
    point(history, target, 0.0, 2.0)


def calling(wanted, *tools):
    """A model that calls `tools` on the window titled `wanted`, as listed to it."""
    class Finder(Script):
        async def respond(self, messages, tools_, on_call, on_text):
            if not self.seen:
                self.told = messages[-1]["content"]
                text = self.told[0]["text"]
                name = next(l.split(":")[0] for l in text.splitlines() if l.startswith("W") and wanted.title in l)
                for call in self.replies[0].calls:
                    call.arguments["target"] = name
            return await super().respond(messages, tools_, on_call, on_text)

    return Finder(Reply(calls=[ToolCall(str(i), t, {}) for i, t in enumerate(tools)]), Reply(text="ok"))


@pytest.mark.parametrize("pointed", [True, False])
def test_what_was_pointed_at_closes_and_the_rest_asks(two_windows, pointed):
    a, b = two_windows
    history = PointerHistory()
    moving(history, a)
    wanted, catcher = (a if pointed else b), Catcher(reply=False)
    script = calling(wanted, "close_window")
    run, face = engine(history, catcher, script)
    assert asyncio.run(run.handle(say("x y z", 0.4))) == "ok"
    assert f'pointed at T1: window "{a.title}"' in script.told[0]["text"]
    assert desktop.exists(wanted.window) != pointed and catcher.asked == (0 if pointed else 1)


def test_a_mouse_left_lying_does_not_let_a_window_close_unasked(two_windows):
    a, _ = two_windows
    history = PointerHistory()
    point(history, a, -3.0, 2.0)
    catcher = Catcher(reply=False)
    run, _ = engine(history, catcher, calling(a, "close_window"))
    asyncio.run(run.handle(say("x y z", 0.4)))
    assert desktop.exists(a.window) and catcher.asked == 1


def test_esc_before_it_closes_changes_nothing(two_windows):
    a, _ = two_windows
    history = PointerHistory()
    moving(history, a)
    run, _ = engine(history, Catcher(on_preview=True), calling(a, "close_window"))
    assert "Cancelled" in asyncio.run(run.handle(say("x y z", 0.4)))
    assert desktop.exists(a.window)


def test_sending_needs_a_yes(monkeypatch):
    pressed, typed, asked = [], [], []
    monkeypatch.setattr(desktop, "press", pressed.append)
    monkeypatch.setattr(desktop, "type_text", lambda text, stop=None: typed.append(text))
    monkeypatch.setattr(desktop, "focused_text", lambda: "")
    monkeypatch.setattr(desktop, "focused_element", lambda: None)

    async def no(question):
        asked.append(question)
        return False

    async def check():
        agent = Agent(None, lambda _: None, no)
        await agent._perform(ToolCall("1", "type_text", {"text": "kal bhejunga"}))
        for keys in ("enter", "ctrl+enter", "alt+f4", "ctrl+w"):
            with pytest.raises(desktop.DesktopError):
                await agent._perform(ToolCall("2", "press_key", {"keys": keys}))
        await agent._perform(ToolCall("3", "press_key", {"keys": "ctrl+f"}))

    asyncio.run(check())
    assert typed == ["kal bhejunga"] and pressed == ["ctrl+f"]
    assert len(asked) == 4 and "kal bhejunga" in asked[0]


def test_passwords_are_refused(monkeypatch):
    monkeypatch.setattr(
        desktop, "focused_element", lambda: desktop.Element("Edit", "Password", (0, 0, 1, 1), True)
    )
    agent = Agent(None, lambda _: None, None)
    with pytest.raises(desktop.DesktopError, match="password"):
        asyncio.run(agent._perform(ToolCall("1", "type_text", {"text": "x"})))


def test_reads_a_native_dialog_and_finds_its_button():
    title = f"leto-dialog-{uuid.uuid4().hex[:6]}"
    code = "import ctypes, sys; ctypes.windll.user32.MessageBoxW(0, 'Some text to read', sys.argv[1], 0x40000)"
    process = subprocess.Popen([sys.executable, "-c", code, title])
    try:
        deadline = time.monotonic() + 10
        dialog = None
        while dialog is None and time.monotonic() < deadline:
            dialog = next((t for t in desktop.list_windows() if t.title == title), None)
            time.sleep(0.05)
        assert dialog is not None
        time.sleep(0.2)
        assert "Some text to read" in desktop.window_text(dialog.window)
        left, _, right, bottom = dialog.rect
        found = {
            e.name for x in range(left + 10, right, 25) for y in range(bottom - 60, bottom - 15, 15)
            if (e := desktop.element_at(x, y)) and e.kind == "Button"
        }
        assert "OK" in found
    finally:
        process.kill()
        process.wait()


def test_finds_the_file_that_was_meant(tmp_path):
    folder = tmp_path / f"leto-{uuid.uuid4().hex[:6]}"
    folder.mkdir()
    for name in ("budget", "photo list", "report"):
        (folder / f"{name}.txt").write_text("x")
    subprocess.Popen(["explorer.exe", str(folder)])
    window = None
    try:
        deadline = time.monotonic() + 12
        found = None
        while found is None and time.monotonic() < deadline:
            time.sleep(0.2)
            window = next((t for t in desktop.list_windows() if folder.name in t.title), None)
            if window:
                left, top, right, bottom = window.rect
                middle = (left + right) // 2, (top + bottom) // 2
                found = desktop.find_named(window.window, "the report file", *middle, reach=3000)
        assert found and found.name.startswith("report")
        assert desktop.find_named(window.window, "invoice", *middle, reach=3000) is None
    finally:
        if window:
            desktop.close(window.window)


def test_photographs():
    url, area, _ = desktop.screenshot(100, 100)
    assert url.startswith("data:image/jpeg;base64,") and area[2] > area[0]


def test_a_click_stops_the_model_but_moving_does_not():
    class Slow:
        async def respond(self, messages, tools, on_call, on_text):
            await asyncio.sleep(0.4)
            return Reply(text="finished")

    async def check(action):
        run, _ = engine(PointerHistory(), model=Slow())
        task = asyncio.create_task(run.handle(say("kuch karo yaar", 0.0)))
        while run._stop is None:
            await asyncio.sleep(0.01)
        run.user_acted(action)
        return await task

    assert "Cancelled" in asyncio.run(check(UserAction.POINTER_BUTTON))
    assert asyncio.run(check(UserAction.POINTER_MOVE)) == "finished"


def looking_at(target, sigma: float, t: float):
    import numpy as np

    from leto.attention import Attention

    left, top, right, bottom = desktop.rect_of(target.window)
    row, column = np.mgrid[:60, :96] * 20.0 + 10
    chance = np.exp(-((column - (left + right) / 2) ** 2 + (row - (top + bottom) / 2) ** 2) / 2 / sigma**2)
    attention = Attention()
    attention.add(t, chance / chance.sum(), 20, (1920, 1200))
    return attention


@pytest.mark.parametrize("sigma, asks", [(40, 0), (400, 1)])
def test_gaze_guides_the_model_and_vague_gaze_makes_closing_ask(two_windows, sigma, asks):
    a, b = two_windows
    history = PointerHistory()
    point(history, b, 0.0, 2.0)  # the mouse was left lying on the other window

    script = calling(a, "close_window")
    catcher = Catcher(reply=False)
    run, face = engine(history, catcher, script, looking_at(a, sigma, 0.4))
    assert asyncio.run(run.handle(say("x y z", 0.4))) == "ok"
    assert catcher.asked == asks and desktop.exists(a.window) == bool(asks) and desktop.exists(b.window)
    assert face.zoned is not None
    assert [p["type"] for p in script.told] == ["text", "image_url", "text", "image_url"]
    assert "T1" not in script.told[0]["text"] and "Gaze 1 fell on: W" in script.told[0]["text"]


def test_a_mouse_that_moves_still_points(two_windows):
    a, b = two_windows
    history = PointerHistory()
    history.add(Sample(-0.5, 5, 5, None))
    point(history, b, 0.0, 2.0)
    script = calling(b, "close_window")
    run, _ = engine(history, None, script, looking_at(a, 40, 0.4))
    asyncio.run(run.handle(say("x y z", 0.4)))
    assert f'pointed at T1: window "{b.title}"' in script.told[0]["text"]
    assert desktop.exists(a.window) and not desktop.exists(b.window)


def test_the_talk_key_is_hidden_only_during_work():
    from leto.hidden_key import HiddenKey

    def key(down):
        desktop.user32.keybd_event(0x91, 0x46, 0 if down else 2, 0)  # scroll lock: harmless
        time.sleep(0.05)
        return hidden.shown(), hidden.down()

    lit = desktop.user32.GetKeyState(0x91) & 1
    hidden = HiddenKey(0x91)
    try:
        hidden.hide(True)
        assert key(True) == (False, True) and key(False) == (False, False)
        key(True)
        hidden.hide(False)  # the work ends while it is held: its release stays hidden too
        assert hidden.down()
        assert key(False) == (False, False)
        time.sleep(0.05)
        assert key(True) == (True, True)
        hidden.hide(True)  # the work begins while apps see it held: they must see the release
        assert key(False) == (False, False)
        hidden.hide(False)
    finally:
        hidden.close()
        if desktop.user32.GetKeyState(0x91) & 1 != lit:
            key(True), key(False)
