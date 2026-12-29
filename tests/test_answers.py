"""Answering Leto's questions, and what it remembers. No keys are sent."""
from __future__ import annotations

import asyncio

import pytest

from leto import desktop
from leto.attention import Attention
from leto.engine import Engine
from leto.model import ModelError, Reply, ToolCall
from leto.moments import Word, moments
from leto.pointer import PointerHistory, Sample


class Face:
    def __getattr__(self, _):
        return lambda *a, **k: None


class Keys:
    def __init__(self):
        self.answer, self.order = None, []

    def catch(self, answer, enter=False):
        self.answer = answer
        self.order.append("catch" if answer else "off")

    def let_go(self):
        self.order.append("let go")


def words(text):
    return [Word(t, i * 0.4, i * 0.4 + 0.3) for i, t in enumerate(text.split())]


class Model:
    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    async def respond(self, messages, tools, on_call, on_text, think="none"):
        self.seen.append(messages)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        for call in reply.calls:
            on_call(call)
        await asyncio.sleep(0)
        return reply


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    pressed = []
    monkeypatch.setattr(desktop, "press", pressed.append)
    monkeypatch.setattr(desktop, "settle", lambda: None)
    monkeypatch.setattr(desktop, "snapshot", lambda: None)
    monkeypatch.setattr(desktop, "list_windows", lambda: [])
    monkeypatch.setattr(desktop, "focused_element", lambda: None)
    monkeypatch.setattr(desktop, "screenshot", lambda *a, **k: ("data:,", (0, 0, 10, 10), []))
    return pressed


def meaning(value):
    return Reply(calls=[ToolCall("m", "answer", {"meaning": value})])


ENTER = Reply(calls=[ToolCall("1", "press_key", {"keys": "enter"})])


@pytest.mark.parametrize("value, sent", [("yes", True), ("no", False)])
def test_a_question_can_be_answered_by_voice(quiet, value, sent):
    async def check():
        keys = Keys()
        engine = Engine(PointerHistory(), Face(), keys, Model(ENTER, meaning(value), Reply(text="ok")))
        task = asyncio.create_task(engine.handle(words("bhej do")))
        while not engine._asking:
            await asyncio.sleep(0.01)
        engine.user_acted(desktop.win.UserAction.KEY)  # the talk key itself must not cancel
        assert await engine.answered(words("whatever they said"))
        return await task, keys

    line, keys = asyncio.run(check())
    assert line == "ok" and quiet == (["enter"] if sent else [])
    if sent:  # after the question, and again right before the key: nothing of ours may catch it
        assert keys.order.count("let go") == 2


def test_other_words_are_a_new_request_and_no_answer_is_no(quiet, monkeypatch):
    monkeypatch.setattr("leto.engine.CONFIRM_SECONDS", 0.3)

    async def check():
        engine = Engine(PointerHistory(), Face(), Keys(), Model(ENTER, meaning("something else"), Reply(text="ok")))
        task = asyncio.create_task(engine.handle(words("bhej do")))
        while not engine._asking:
            await asyncio.sleep(0.01)
        assert not await engine.answered(words("calculator kholo"))
        await task
        assert not await engine.answered(words("haan"))  # nothing is waiting now

    asyncio.run(check())
    assert quiet == []


def test_the_next_request_knows_the_last_and_what_was_really_done(quiet):
    async def check():
        tab = Reply(calls=[ToolCall("1", "press_key", {"keys": "tab"})])
        question = Reply(calls=[ToolCall("2", "ask", {"question": "Red or blue?"})])
        model = Model(tab, ModelError("busy"), question, Reply(text="done"))
        engine = Engine(PointerHistory(), Face(), Keys(), model)
        broken = await engine.handle(words("aage jao"))
        asked = await engine.handle(words("wo wala"))
        await engine.handle(words("blue"))
        return broken, asked, model.seen[-1][1]["content"][0]["text"]

    broken, asked, told = asyncio.run(check())
    assert "pressed tab" in broken and "busy" in broken
    assert asked == "Red or blue?"
    assert "aage jao" in told and "pressed tab" in told and "Red or blue?" in told


def test_a_button_without_a_visible_result_is_not_pressed_twice(monkeypatch):
    import numpy as np

    screen, clicks = np.zeros((1200, 1920, 4), np.uint8), []
    book = desktop.Element("Button", "Book", (100, 100, 200, 150))

    def click(*_):
        clicks.append(1)
        screen[100:150, 100:200] = 9  # the button itself lights up; nothing else does

    monkeypatch.setattr(desktop, "click", click)
    monkeypatch.setattr(desktop, "element_at", lambda x, y: book)
    monkeypatch.setattr(desktop, "snapshot", screen.copy)
    press = Reply(calls=[ToolCall("1", "click", {"what": "Book", "x": 500, "y": 500, "final": False})])
    model = Model(press, press, Reply(text="ok"))
    engine = Engine(PointerHistory(), Face(), Keys(), model)
    asyncio.run(engine.handle(words("book karo")))
    told = [m["content"][0]["text"] for m in model.seen[0] if isinstance(m["content"], list)]
    assert len(clicks) == 1 and any("Nothing visible changed" in t for t in told)


def test_quick_looks_split_and_a_nudge_before_talking_is_not_pointing():
    import numpy as np

    row, column = np.mgrid[:60, :96] * 20.0 + 10
    attention = Attention()
    for i in range(60):
        t = 9 + i / 12
        x = 300 if t < 10.3 else 1500  # the eyes run ahead of the words
        chance = np.exp(-((column - x) ** 2 + (row - 600) ** 2) / 2 / 190**2)
        attention.add(t, chance / chance.sum(), 20, (1920, 1200))
    history = PointerHistory()
    for i in range(300):
        t = 9 + i / 60
        history.add(Sample(t, 700 if t < 9.5 else 780, 700, 3))
    said = [Word(w, 10 + i * 0.3, 10 + i * 0.3 + 0.25) for i, w in enumerate("put this in that".split())]
    found = moments(said, history, attention, since=9.9)
    assert [m.said for m in found] == ["put this", "in that"] and not any(m.pointing for m in found)
    assert found[0].zones.red[2] < 960 < found[1].zones.red[0]


def test_everything_is_recorded_and_adds_up(monkeypatch, tmp_path):
    from leto import record, stats

    monkeypatch.setattr(record, "FOLDER", tmp_path)
    path = record.begin(eyes=False)
    try:
        tab = Reply(calls=[ToolCall("1", "press_key", {"keys": "tab"})])
        engine = Engine(PointerHistory(), Face(), Keys(), Model(tab, Reply(text="ho gaya"), ModelError("busy")))
        asyncio.run(engine.handle(words("aage jao")))
        asyncio.run(engine.handle(words("phir se")))
        record.note("model", model="m", ms=900, first_ms=300, tokens_in=3000, tokens_cached=2000, tokens_out=40, rupees=0.03)
        record.note("gaze_check", click=(1, 1), off_px=250, inside="orange")
    finally:
        record.end()
    events = stats.load([path])
    assert [e["outcome"] for e in events if e["event"] == "end"] == ["done", "failed"]
    assert [(e["name"], e["ok"], e["request"]) for e in events if e["event"] == "action"][0][:2] == ("press_key", True)
    assert len({e["request"] for e in events if e["event"] == "request"}) == 2
    text = stats.report(events, each=True)
    for part in ("done                              1 of 2 (50%)", "3,000 (from cache 2,000)", "Rs 0.030", "aage jao",
                 "click within orange", "press_key"):
        assert part in text, text
    record.note("after the end")  # nothing is open: silently nothing


def test_shares_of_a_list():
    from leto.stats import at

    assert [at(list(range(1, 11)), s) for s in (0.5, 0.9, 1)] == [5, 9, 10] and at([7], 0.5) == 7


# What went wrong in the first real session, one by one


def test_the_talk_key_pauses_and_only_new_words_replace(quiet):
    async def check():
        tab = Reply(calls=[ToolCall("1", "press_key", {"keys": "tab"})])
        engine = Engine(PointerHistory(), Face(), Keys(), Model(tab, Reply(text="ok")))
        held = True
        engine.talking = lambda: held
        task = asyncio.create_task(engine.handle(words("aage jao")))
        await asyncio.sleep(0.3)
        engine.user_acted(desktop.win.UserAction.KEY)
        await asyncio.sleep(0.2)
        before = list(quiet)
        held = False
        return before, await task

    before, line = asyncio.run(check())
    assert before == [] and quiet == ["tab"] and line == "ok"


def button(name, left=100, kind="Button", state=""):
    return desktop.Element(kind, name, (left, 100, left + 50, 150), False, state)


def clicking(monkeypatch, under, near, what):
    from leto.agent import Agent

    clicks = []
    monkeypatch.setattr(desktop, "click", lambda x, y, *_: clicks.append((x, y)))
    monkeypatch.setattr(desktop, "element_at", lambda x, y: under)
    monkeypatch.setattr(desktop, "window_at", lambda x, y: 1)
    monkeypatch.setattr(desktop, "pressables", lambda *_: [(i, e) for i, e in enumerate(near)])
    agent = Agent(None, lambda _: None, None)
    call = ToolCall("1", "click", {"what": what, "x": 1, "y": 1, "final": False})
    try:
        return clicks, asyncio.run(agent._perform(call))
    except desktop.DesktopError as error:
        return clicks, str(error)


def test_the_wrong_button_is_never_pressed(monkeypatch):
    light = button("Night light")
    clicks, told = clicking(monkeypatch, light, [light, button("Accessibility", 300)], "Volume slider")
    assert clicks == [] and "not clicked" in told and "Accessibility" in told
    clicks, _ = clicking(monkeypatch, light, [light, button("Volume", 500, "Slider")], "Volume slider")
    assert clicks == [(525, 125)]
    clicks, _ = clicking(monkeypatch, button("Message Rahul", kind="Edit"), [], "Type a message field")
    assert len(clicks) == 1


def test_a_switch_says_what_it_was_and_is(monkeypatch):
    states = iter(("on", "off"))
    monkeypatch.setattr(desktop, "click", lambda *_: None)
    monkeypatch.setattr(desktop, "element_at", lambda x, y: button("Bluetooth", state=next(states)))
    from leto.agent import Agent

    agent = Agent(None, lambda _: None, None)
    said = asyncio.run(agent._perform(ToolCall("1", "click", {"what": "Bluetooth", "x": 1, "y": 1, "final": False})))
    assert "was on" in said and "off now" in said


@pytest.mark.parametrize("said, keys, more, asks", [
    ("youtube par search karo", "enter", {"final": False}, False),
    ("reply karo aur send kar do", "enter", {"final": True, "asked_for": "send kar do"}, False),
    ("जवाब लिखो और भेज दो।", "ctrl+enter", {"final": True, "asked_for": "भेज दो"}, False),
    ("reply likh do", "enter", {"final": True}, True),
    ("reply likh do", "enter", {"final": True, "asked_for": "send it"}, True),  # they never said that
    ("reply likh do", "enter", {}, True),
    ("yeh delete karo", "delete", {"final": True, "asked_for": "delete karo"}, False),
    ("yeh delete karo", "shift+delete", {"final": True, "asked_for": "delete karo"}, True),
    ("pay kar do", "enter", {"final": True, "asked_for": "pay kar do", "grave": True}, True),
    ("aage jao", "alt+f4", {"final": False}, True), ("aage jao", "f11", {"final": False}, False),
])
def test_only_steps_that_were_not_ordered_are_asked(quiet, said, keys, more, asks):
    from leto.agent import Agent

    asked = []

    async def yes(question):
        asked.append(question)
        return True

    agent = Agent(Model(Reply(text="yes")), lambda _: None, yes)
    agent.said = said
    asyncio.run(agent._perform(ToolCall("1", "press_key", {"keys": keys} | more)))
    assert bool(asked) == asks and quiet == [keys]


def test_it_gives_up_instead_of_going_round_in_circles(monkeypatch):
    def gone(*_):
        raise desktop.DesktopError("Windows would not bring that window to the front")

    monkeypatch.setattr(desktop, "open_app", gone)
    again = Reply(calls=[ToolCall("1", "open_app", {"name": "Chrome"})])
    model = Model(*[again] * 20)
    line = asyncio.run(Engine(PointerHistory(), Face(), Keys(), model).handle(words("chrome kholo")))
    assert "stuck" in line and "would not bring" in line and len(model.seen) == 5


def test_what_was_heard_is_kept(monkeypatch, tmp_path):
    from leto import record, speech

    monkeypatch.setattr(record, "FOLDER", tmp_path)
    record.begin()

    async def check():
        utterance = speech.Utterance("ws://127.0.0.1:1", "k", "hi-IN", print)
        utterance.feed(1.0, b"\x01\x00" * 800)
        with pytest.raises(speech.SpeechError):
            await utterance.finish()

    try:
        asyncio.run(check())
    finally:
        record.end()
    assert len(list(tmp_path.glob("*/*_voice.wav"))) == 1


def test_misheard_app_names_are_pointed_out(monkeypatch):
    monkeypatch.setattr(desktop, "apps", lambda: [
        "Microsoft Edge", "Google Chrome", "Visual Studio Code", "PuTTY", "Word", "Windows Defender Firewall"])
    for said in ("ads खोल के YouTube पर search करना", "Age खोलो"):
        assert ("Microsoft Edge" in dict(desktop.sounds_like(said)).values()), said
    assert desktop.sounds_like("Edge खोलो और best videos search करके play करो full screen") == []
    assert desktop.sounds_like("best videos by Tanmay Bhatt, सबसे पहले जो video आएगा उसको play करके") == []
    assert desktop.sounds_like("Speaker mute में है, volume बढ़ाओ, invoice की detail form में भर दो") == []


def test_silence_is_not_a_yes():
    import numpy as np

    from leto.speech import _silent

    noise = np.random.default_rng(0).normal(0, 60, 16000)
    assert _silent(bytes(32000)) and _silent(noise.astype(np.int16).tobytes())
    noise[6000:9000] += 900 * np.sin(np.arange(3000) / 8)
    assert not _silent(noise.astype(np.int16).tobytes())


def test_a_slow_connection_loses_no_speech():
    """Sarvam drops frames over 16000 bytes, and that much is said while a slow connection opens."""
    import base64
    import json

    from websockets.asyncio.server import serve

    from leto import speech

    got = []

    async def sarvam(socket):
        async for raw in socket:
            message = json.loads(raw)
            if message["event"] == "audio_input":
                got.append(base64.b64decode(message["audio"]))
            elif message["event"] == "end":
                await socket.send(json.dumps({"event": "session.end"}))

    async def slowly(connection, request):
        await asyncio.sleep(0.5)

    said = [bytes([i, 32]) * 800 for i in range(60)]

    async def check():
        async with serve(sarvam, "127.0.0.1", 0, process_request=slowly) as server:
            port = server.sockets[0].getsockname()[1]
            utterance = speech.Utterance(f"ws://127.0.0.1:{port}", "k", "hi-IN", print)
            for piece in said:
                utterance.feed(1.0, piece)
                await asyncio.sleep(0.004)
            await utterance.finish()

    asyncio.run(check())
    assert b"".join(got) == b"".join(said) and max(map(len, got)) <= 16000


def test_letters_lost_to_the_talk_key_are_typed_again(monkeypatch):
    text = "Sharma Steel Traders, Balasore, invoice 4471\nand the rest of it"
    field, held, sent = "", 0, 0

    def typed(piece):
        nonlocal field, held, sent
        sent += 1
        if sent in (1, 3):  # the key goes down while the app is still taking these in
            field, held = field + piece[:9], 3
        else:
            field += piece

    def hold():
        nonlocal held
        held = max(held - 1, 0)
        return held > 0

    class Pressing:
        refuses_focus = staticmethod(lambda: False)
        type_text = staticmethod(typed)

    monkeypatch.setattr(desktop, "_keys", Pressing)
    monkeypatch.setattr(desktop, "press", lambda _: typed("\n"))
    monkeypatch.setattr(desktop, "key_shown", hold)
    monkeypatch.setattr(desktop, "focused_text", lambda: field)
    monkeypatch.setattr(desktop.user32, "GetForegroundWindow", lambda: 1)
    desktop.type_text(text)
    assert field == text
    assert desktop.arrived("Sharma Steel Traders", "") is None


def test_an_interrupted_task_stays_open_until_done(quiet):
    async def check():
        class Slow(Model):
            async def respond(self, *a, **k):
                if not self.seen:
                    self.seen.append(a[0])
                    await asyncio.sleep(5)
                return await super().respond(*a, **k)

        model = Slow(Reply(text="ho gaya"), Reply(text="ok"))
        engine = Engine(PointerHistory(), Face(), Keys(), model)
        first = asyncio.create_task(engine.handle(words("poora form bhar do")))
        await asyncio.sleep(1.5)
        first.cancel()
        await asyncio.wait([first])
        await engine.handle(words("remarks mein number likhna"))
        await engine.handle(words("aur kuch"))
        return [str(m) for m in model.seen]

    _, second, third = asyncio.run(check())
    assert "STILL OPEN" in second and "poora form bhar do" in second
    assert "STILL OPEN" not in third


def test_writing_is_not_an_order_to_send(quiet):
    from leto.agent import Agent

    asked = []

    async def no(question):
        asked.append(question)
        return False

    agent = Agent(Model(Reply(text="No")), lambda _: None, no)
    agent.said = "reply likh do"
    with pytest.raises(desktop.DesktopError):
        asyncio.run(agent._perform(ToolCall("1", "press_key", {"keys": "enter", "final": True, "asked_for": "reply likh do"})))
    assert len(asked) == 1 and quiet == []


def test_incognito_is_never_used_by_itself(monkeypatch, quiet):
    from leto.agent import Agent

    def window(number, title):
        return desktop.Target(number, title, "chrome", (0, 0, 9, 9), 1, 1, None, False)

    fronted, started = [], []
    monkeypatch.setattr(desktop, "list_windows", lambda: [window(1, "YouTube - Google Chrome"), window(2, "Mail - Google Chrome")])
    monkeypatch.setattr(desktop, "activate", fronted.append)
    monkeypatch.setattr(desktop, "_start", lambda what, name: started.append(name) or name)
    monkeypatch.setattr(desktop, "is_private", lambda w: w == 1)
    desktop.open_app("Google Chrome")
    assert fronted == [2] and not started
    monkeypatch.setattr(desktop, "is_private", lambda w: True)
    monkeypatch.setattr(desktop, "_links", lambda: {"Google Chrome": "x"})
    desktop.open_app("Google Chrome")
    assert fronted == [2] and started == ["Google Chrome"]

    monkeypatch.setattr(desktop, "app_of", lambda w: "chrome")
    call = ToolCall("1", "press_key", {"keys": "ctrl+shift+n", "final": False})
    agent = Agent(Model(Reply(text="no"), Reply(text="yes")), lambda _: None, None)
    with pytest.raises(desktop.DesktopError, match="incognito"):
        asyncio.run(agent._perform(call))
    assert quiet == []
    asyncio.run(agent._perform(call))
    assert quiet == ["ctrl+shift+n"]


def verdict(finished, missing=""):
    return Reply(calls=[ToolCall("v", "verdict", {"finished": finished, "missing": missing})])


def planned(*states):
    return Reply(calls=[ToolCall("p", "plan", {"points": [{"what": f"point {i}", "state": s} for i, s in enumerate(states)]})])


def test_unfinished_work_is_sent_back_before_they_hear_of_it(quiet):
    model = Model(planned("open", "open"), Reply(text="ho gaya"), verdict(False, "the second part was never opened"),
                  planned("met", "met"), Reply(text="sach mein ho gaya"), verdict(True))
    line = asyncio.run(Engine(PointerHistory(), Face(), Keys(), model).handle(words("dono dhoondo")))
    assert line == "sach mein ho gaya" and not model.replies
    assert "never opened" in str(model.seen[3])


def test_the_check_does_not_go_on_for_ever(quiet):
    model = Model(planned("open"), Reply(text="1"), verdict(False, "x"), Reply(text="2"), verdict(False, "x"), Reply(text="3"))
    assert asyncio.run(Engine(PointerHistory(), Face(), Keys(), model).handle(words("dhoondo"))) == "3"


def test_a_short_job_is_not_checked(quiet):
    model = Model(Reply(calls=[ToolCall("1", "press_key", {"keys": "f5", "final": False})]), Reply(text="ho gaya"))
    assert asyncio.run(Engine(PointerHistory(), Face(), Keys(), model).handle(words("refresh karo"))) == "ho gaya"


def test_an_answer_goes_on_with_the_task_that_asked(quiet):
    async def check():
        model = Model(Reply(calls=[ToolCall("1", "ask", {"question": "Kis size mein?"})]), Reply(text="ok"), Reply(text="ok"))
        engine = Engine(PointerHistory(), Face(), Keys(), model)
        assert await engine.handle(words("joote dhoondo")) == "Kis size mein?"
        await engine.handle(words("nau number"))
        await engine.handle(words("aur kuch"))
        return [str(m) for m in model.seen]

    _, second, third = asyncio.run(check())
    assert "STILL OPEN" in second and "joote dhoondo" in second and "STILL OPEN" not in third


def test_nothing_waits_for_wmi():
    import platform

    with pytest.raises(OSError):
        platform._wmi_query("CPU", "Architecture")
    assert platform.system() == "Windows"


def test_what_only_they_know_is_asked_before_anything_is_done(quiet, monkeypatch):
    opened = []
    monkeypatch.setattr(desktop, "open_app", lambda *a: opened.append(a) or "opened")
    points = [{"what": "a good one is found", "state": "open"}]
    both = Reply(calls=[ToolCall("1", "plan", {"points": points, "only_they_know": "Kitne tak ka?"}),
                        ToolCall("2", "open_app", {"name": "Edge"})])

    async def check():
        engine = Engine(PointerHistory(), Face(), Keys(), Model(both, both, Reply(text="mil gaya"), verdict(True)))
        assert await engine.handle(words("ek dhoondo")) == "Kitne tak ka?" and not opened
        assert await engine.handle(words("paanch hazaar")) == "mil gaya"  # asked once, not again
        assert len(opened) == 1

    asyncio.run(check())


def test_the_heatmap_is_shown_and_hidden_on_request(quiet):
    seen = []
    hide, show = (Reply(calls=[ToolCall("1", "show_heatmap", {"shown": on})]) for on in (False, True))
    model = Model(hide, Reply(text="chhupa diya"), show, Reply(text="nahi hai"))
    engine = Engine(PointerHistory(), Face(), Keys(), model)
    engine.heatmap = lambda shown: seen.append(shown) or True
    assert asyncio.run(engine.handle(words("heatmap hatao"))) == "chhupa diya" and seen == [False]
    engine.heatmap = None  # no camera
    asyncio.run(engine.handle(words("wapas dikhao")))
    assert "not on" in str(model.seen[-1])
