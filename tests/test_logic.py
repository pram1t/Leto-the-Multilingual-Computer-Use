"""No windows, no network beyond localhost."""
from __future__ import annotations

import asyncio
import base64
import json
import time

import numpy as np
import pytest
from websockets.asyncio.server import serve

from leto.attention import Attention
from leto.model import ChatModel, ModelError
from leto.moments import Word, moments
from leto.pointer import PointerHistory, Sample
from leto.speech import SpeechError, Utterance, to_words


def words(text: str, start: float = 100.0) -> list[Word]:
    return [Word(t, start + i * 0.4, start + i * 0.4 + 0.3) for i, t in enumerate(text.split())]


def history(*legs) -> PointerHistory:
    """Legs of (start, end, from, to, window), 60 samples a second."""
    h = PointerHistory()
    for start, end, (x0, y0), (x1, y1), window in legs:
        n = max(int((end - start) * 60), 1)
        for i in range(n):
            f = i / n
            h.add(Sample(start + f * (end - start), int(x0 + f * (x1 - x0)), int(y0 + f * (y1 - y0)), window))
    return h


def test_a_word_goes_to_where_the_pointer_rested():
    h = history(
        (0.0, 1.0, (100, 100), (100, 100), 1), (1.0, 1.2, (100, 100), (900, 100), 3),
        (1.2, 2.0, (900, 100), (900, 100), 2),
    )
    assert h.pointed_at(0.5, 0.8).window == 1
    assert h.pointed_at(1.3, 1.6).window == 2


def test_sweeping_over_a_window_does_not_pick_it():
    h = history(
        (0.0, 0.5, (100, 100), (100, 100), 1), (0.5, 0.8, (100, 100), (1500, 100), 3),
        (0.8, 1.2, (1500, 100), (1500, 100), 2),
    )
    assert h.pointed_at(0.55, 0.8).window != 3


def test_no_pointer_data():
    assert PointerHistory().pointed_at(1, 2) is None
    assert history((0.0, 1.0, (0, 0), (0, 0), 1)).pointed_at(50, 51) is None


def test_the_mouse_cuts_the_sentence_where_it_goes_elsewhere():
    h = history(
        (99.0, 99.6, (0, 0), (100, 100), 1), (99.6, 101.1, (100, 100), (100, 100), 1),
        (101.1, 101.2, (100, 100), (900, 100), 2), (101.2, 103.0, (900, 100), (900, 100), 2),
    )
    found = moments(words("a b c d e f"), h, None)
    assert [m.mouse.window for m in found] == [1, 2] and all(m.pointing for m in found)
    assert " ".join(m.said for m in found) == "a b c d e f"


def test_the_eyes_cut_the_sentence_and_a_resting_mouse_does_not():
    row, column = np.mgrid[:60, :96] * 20.0 + 10
    attention = Attention()
    for i in range(60):
        t = 99 + i * 0.1
        chance = np.exp(-((column - (300 if t < 101 else 1500)) ** 2 + (row - 600) ** 2) / 2 / 150**2)
        attention.add(t, chance / chance.sum(), 20, (1920, 1200))
    h = history((95.0, 106.0, (700, 700), (700, 700), 3))
    found = moments(words("a b c d e f g h i j"), h, attention)
    assert len(found) == 2 and not any(m.pointing for m in found)
    assert found[0].zones.red[2] < 960 < found[1].zones.red[0]
    assert len(moments(words("a b c"), h, None)) == 1
    assert moments([], h, attention) == []


def test_word_times():
    message = {"text": "yeh band karo", "start_s": 1.0, "end_s": 2.5, "words": [
        {"text": "yeh", "start": 1.0, "end": 1.4}, {"text": "band karo", "start": None, "end": None}]}
    result = to_words(message, 10.0)
    assert [w.text for w in result] == ["yeh", "band", "karo"]
    assert result[0].start == 11.0 and 11.4 < result[1].start < result[2].start
    assert [w.text for w in to_words({"text": "a b"}, 0.0)] == ["a", "b"]
    assert to_words({"text": ""}, 0.0) == []


def test_speech_client():
    seen: dict = {"audio": b"", "events": []}

    async def server(socket):
        seen["path"] = socket.request.path
        seen["key"] = socket.request.headers["api-subscription-key"]
        async for raw in socket:
            message = json.loads(raw)
            seen["events"].append(message["event"])
            if message["event"] == "audio_input":
                seen["audio"] += base64.b64decode(message["audio"])
                await socket.send(json.dumps({"event": "transcript.partial", "text": "yeh"}))
            if message["event"] == "end":
                await socket.send(json.dumps({"event": "transcript.final", "text": "yeh band", "words": [
                    {"text": "yeh", "start": 0.1, "end": 0.4}, {"text": "band", "start": 0.5, "end": 0.7}]}))
                await socket.send(json.dumps({"event": "session.end"}))

    async def check():
        partials = []
        async with serve(server, "127.0.0.1", 0) as running:
            port = running.sockets[0].getsockname()[1]
            utterance = Utterance(f"ws://127.0.0.1:{port}", "k", "hi-IN", partials.append)
            utterance.feed(50.0, b"\x01\x20" * 800)
            utterance.feed(50.05, b"\x02\x00" * 800)
            result = await utterance.finish()
        assert [(w.text, w.start) for w in result] == [("yeh", 50.1), ("band", 50.5)]
        assert partials and len(seen["audio"]) == 3200 and seen["key"] == "k"
        assert seen["events"][0] == "speech_start" and seen["events"][-2:] == ["speech_end", "end"]
        assert "timestamp_granularity=word" in seen["path"]
        with pytest.raises(SpeechError):
            await Utterance("ws://127.0.0.1:1", "k", "hi-IN", print).finish()

    asyncio.run(check())


def chunk(**delta) -> bytes:
    return f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n".encode()


def call(index: int, arguments: str, name: str | None = None) -> bytes:
    function = {"arguments": arguments, **({"name": name} if name else {})}
    return chunk(tool_calls=[{"index": index, "function": function, **({"id": f"c{index}"} if name else {})}])


async def fake_model(pieces, status=200):
    """An HTTP server that writes `pieces`, sleeping for each number."""

    async def handle(reader, writer):
        head = await reader.readuntil(b"\r\n\r\n")
        length = next(int(l.split(b":")[1]) for l in head.lower().split(b"\r\n") if l.startswith(b"content-length"))
        await reader.readexactly(length)
        writer.write(f"HTTP/1.1 {status} X\r\nConnection: close\r\n\r\n".encode())
        for piece in pieces:
            if isinstance(piece, bytes):
                writer.write(piece)
                await writer.drain()
            else:
                await asyncio.sleep(piece)
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"


def test_calls_run_before_the_reply_ends():
    async def check():
        server, url = await fake_model([
            call(0, "", "close_window"), call(0, '{"target":'), call(0, ' "T1"}'), 0.5,
            call(1, '{"target": "T2"}', "open_target"), call(2, '{"target": ', "look"), b"data: [DONE]\n\n",
        ])
        arrivals = []
        began = time.monotonic()
        async with server:
            model = ChatModel(url, "k", "m")
            reply = await model.respond([], [], lambda c: arrivals.append((c.name, time.monotonic() - began)), print)
            total = time.monotonic() - began
            await model.close()
        assert [c.name for c in reply.calls] == ["close_window", "open_target", "look"]
        assert reply.calls[0].arguments == {"target": "T1"} and reply.calls[2].problem
        assert arrivals[0][1] < total - 0.4

    asyncio.run(check())


def test_bad_key_is_explained():
    async def check():
        server, url = await fake_model([b"{}"], status=403)
        async with server:
            model = ChatModel(url, "k", "m")
            with pytest.raises(ModelError, match="API key"):
                await model.respond([], [], print, print)
            await model.close()

    asyncio.run(check())


def test_a_backup_steps_in_when_the_model_is_overloaded():
    async def check():
        asked = []

        async def handle(reader, writer):
            head = await reader.readuntil(b"\r\n\r\n")
            length = next(int(l.split(b":")[1]) for l in head.lower().split(b"\r\n") if l.startswith(b"content-length"))
            asked.append(json.loads(await reader.readexactly(length))["model"])
            busy = asked[-1] == "first"
            writer.write(f"HTTP/1.1 {429 if busy else 200} X\r\nConnection: close\r\n\r\n".encode())
            writer.write(b"{}" if busy else call(0, "{}", "look") + b"data: [DONE]\n\n")
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        calls = []
        async with server:
            client = ChatModel(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}", "k", "first", ("second",))
            await client.respond([], [], calls.append, lambda _: None)
            await client.close()
        return asked, len(calls)

    assert asyncio.run(check()) == (["first", "second"], 1)


def test_a_busy_model_is_asked_again(monkeypatch):
    from leto import model as module

    monkeypatch.setattr(module, "_WAITS", (0.01, 0.01))

    async def check(refusals: int):
        asked = 0

        async def handle(reader, writer):
            nonlocal asked
            asked += 1
            head = await reader.readuntil(b"\r\n\r\n")
            length = next(int(l.split(b":")[1]) for l in head.lower().split(b"\r\n") if l.startswith(b"content-length"))
            await reader.readexactly(length)
            status = 429 if asked <= refusals else 200
            writer.write(f"HTTP/1.1 {status} X\r\nConnection: close\r\n\r\n".encode())
            writer.write(b"{}" if status == 429 else call(0, "{}", "look") + b"data: [DONE]\n\n")
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        calls = []
        async with server:
            client = ChatModel(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}", "k", "m")
            try:
                await client.respond([], [], calls.append, lambda _: None)
            finally:
                await client.close()
        return asked, len(calls)

    assert asyncio.run(check(2)) == (3, 1)
    with pytest.raises(ModelError, match="busy"):
        asyncio.run(check(9))


def test_the_part_a_text_has_about_something():
    from leto.passages import passages

    text = "\n".join(["filler line about nothing"] * 300 + ["Climate", "Mean January low 1.7 °C", "Mean July high 19 °C"]
                     + ["other words"] * 300 + ["The nearest airport is Bagdogra, 90 km away"] + ["end"] * 50)
    assert "1.7 °C" in passages(text, "January temperature low") and "Bagdogra" in passages(text, "nearest airport")
    assert len(passages(text, "January airport")) < 600 and passages(text, "zebra") == ""
    assert "needle" in passages("word " * 2000 + "needle " + "word " * 2000, "needle")
