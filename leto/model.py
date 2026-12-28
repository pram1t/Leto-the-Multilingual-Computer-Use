"""Streaming chat with tools. Each tool call is handed over the moment its arguments are complete, while
the model is still writing the next one."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from . import record

log = logging.getLogger(__name__)


class ModelError(RuntimeError):
    """The message is fit to show."""


@dataclass(slots=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    problem: str = ""


@dataclass(slots=True)
class Reply:
    text: str = ""
    calls: list[ToolCall] = field(default_factory=list)

    def as_message(self) -> dict[str, Any]:
        message: dict[str, Any] = {"role": "assistant", "content": self.text}
        if self.calls:
            message["tool_calls"] = [
                {"id": c.id, "type": "function",
                 "function": {"name": c.name, "arguments": json.dumps(c.arguments, ensure_ascii=False)}}
                for c in self.calls
            ]
        return message


@dataclass(slots=True)
class _Partial:
    id: str = ""
    name: str = ""
    arguments: str = ""
    sent: bool = False


class _Busy(ModelError):
    pass


_WAITS = (0.4, 1.0, 2.0, 3.0, 4.0)
"""Between rounds. Each round asks the usual model, then the backups."""


class ChatModel:
    def __init__(self, url: str, key: str, model: str, backups: tuple[str, ...] = ()) -> None:
        self._url = f"{url}/v2/chat/completions"
        self._models = (model, *(b for b in backups if b != model))
        self._prices: dict[str, dict[str, float]] = {}
        self._list = f"{url}/v2/models"
        self._client = httpx.AsyncClient(
            headers={"api-subscription-key": key, "Authorization": f"Bearer {key}"},
            timeout=httpx.Timeout(30, connect=6),
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def learn_prices(self) -> None:
        """Rupees per million tokens, from Sarvam's own list, so that the record can say what each call cost."""
        try:
            answer = await self._client.get(self._list)
            self._prices = {m["id"]: m["pricing"] for m in answer.json()["data"] if m.get("pricing")}
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            log.info("no prices: %r", error)
        record.note("prices", per_million_tokens={m: self._prices.get(m) for m in self._models})

    def _cost(self, model: str, used: tuple[int, int, int]) -> float | None:
        price = self._prices.get(model)
        if not price:
            return None
        fresh, cached = used[0] - used[1], used[1]
        return round((fresh * price["input"] + cached * price.get("cached_input", price["input"])
                      + used[2] * price["output"]) / 1e6, 5)

    async def respond(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_call: Callable[[ToolCall], None],
        on_text: Callable[[str], None],
        think: str = "none",
    ) -> Reply:
        for round_, wait in enumerate((*_WAITS, None), 1):
            busy: _Busy | None = None
            for model in self._models:
                try:
                    return await self._once(model, messages, tools, on_call, on_text, think)
                except _Busy as error:  # refused before it began, so nothing has been done yet
                    log.info("%s: %s", model, error)
                    record.note("model_busy", model=model, round=round_, why=str(error))
                    busy = busy or error
            assert busy is not None
            if wait is None:
                raise busy
            on_text("Sarvam is slow to answer, trying again…")
            await asyncio.sleep(wait)
        raise AssertionError

    async def _once(self, model: str, messages, tools, on_call, on_text, think) -> Reply:
        body = {
            "model": model, "messages": messages, "tools": tools, "tool_choice": "auto",
            "stream": True, "stream_options": {"include_usage": True}, "temperature": 0.1, "max_tokens": 1500 if think == "none" else 4000, "reasoning_effort": think,
        }
        began, first_ms = time.perf_counter(), None
        reply = Reply()
        used: tuple[int, int, int] | None = None
        partials: dict[int, _Partial] = {}

        def complete(partial: _Partial, last: bool) -> None:
            if partial.sent or not partial.name:
                return
            problem = ""
            try:
                arguments = json.loads(partial.arguments or ("{}" if last else ""))
                if not isinstance(arguments, dict):
                    raise ValueError("not an object")
            except ValueError as error:
                if not last:
                    return
                arguments, problem = {}, f"the arguments were not valid JSON: {error}"
            partial.sent = True
            call = ToolCall(partial.id or f"call_{len(reply.calls)}", partial.name, arguments, problem)
            reply.calls.append(call)
            on_call(call)

        try:
            async with self._client.stream("POST", self._url, json=body) as response:
                if response.status_code != 200:
                    kind = _Busy if response.status_code in (429, 500, 502, 503, 504) else ModelError
                    raise kind(_explain(response.status_code, await response.aread()))
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    event = json.loads(data)
                    if event.get("error"):
                        raise ModelError(f"Sarvam model: {event['error']}")
                    if usage := event.get("usage"):
                        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
                        used = usage.get("prompt_tokens", 0), cached, usage.get("completion_tokens", 0)
                    if first_ms is None and event.get("choices"):
                        first_ms = round((time.perf_counter() - began) * 1000)
                    for choice in event.get("choices") or []:
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            reply.text += delta["content"]
                            on_text(reply.text)
                        for piece in delta.get("tool_calls") or []:
                            index = piece.get("index", 0)
                            for earlier in [p for i, p in sorted(partials.items()) if i < index]:
                                complete(earlier, last=True)
                            partial = partials.setdefault(index, _Partial())
                            function = piece.get("function") or {}
                            partial.id = piece.get("id") or partial.id
                            partial.name = function.get("name") or partial.name
                            partial.arguments += function.get("arguments") or ""
                            complete(partial, last=False)
        except (httpx.HTTPError, json.JSONDecodeError) as error:
            if isinstance(error, httpx.TransportError) and not reply.text and not partials:
                raise _Busy(f"cannot reach the Sarvam model: {error or type(error).__name__}") from error
            raise ModelError(f"cannot reach the Sarvam model: {error or type(error).__name__}") from error
        for _, partial in sorted(partials.items()):
            complete(partial, last=True)
        tokens = dict(zip(("tokens_in", "tokens_cached", "tokens_out"), used)) if used else {}
        record.note(
            "model", model=model, ms=round((time.perf_counter() - began) * 1000), first_ms=first_ms, **tokens,
            rupees=self._cost(model, used) if used else None, calls=[c.name for c in reply.calls], text=reply.text,
        )
        return reply


def _explain(status: int, body: bytes) -> str:
    log.warning("model answered %s: %s", status, body[:500])
    return {
        401: "Sarvam did not accept the API key",
        402: "the Sarvam account is out of credits",
        403: "Sarvam did not accept the API key",
        404: "Sarvam does not know that model; check LETO_MODEL",
        429: "Sarvam's model is busy right now; try again in a moment",
    }.get(status, f"the Sarvam model answered with error {status}")
