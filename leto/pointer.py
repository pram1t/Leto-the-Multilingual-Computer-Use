"""Remembers where the pointer was, so a word can be matched to what was pointed at when it was said.

One thread also watches the talk key and, while something waits for an answer, catches Enter and Esc
before the focused app gets them.
"""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass

from . import desktop
from .hidden_key import HiddenKey

log = logging.getLogger(__name__)
user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.PeekMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT,
]

TALK_KEYS = {"right ctrl": 0xA3, "right alt": 0xA5, "f8": 0x77, "f9": 0x78, "scroll lock": 0x91}
_WM_HOTKEY = 0x0312
_ENTER, _ESCAPE, _TYPE_BOX, _HEAT = 1, 2, 3, 4
_BEFORE, _AFTER = 0.25, 0.20
"""People reach a target slightly before or just as they say the word."""


@dataclass(frozen=True, slots=True)
class Sample:
    t: float
    x: int
    y: int
    window: int | None


class PointerHistory:
    def __init__(self, seconds: float = 60.0, rate: float = 60.0) -> None:
        self._samples: deque[Sample] = deque(maxlen=int(seconds * rate))
        self._lock = threading.Lock()

    def add(self, sample: Sample) -> None:
        with self._lock:
            self._samples.append(sample)

    def latest(self) -> Sample | None:
        with self._lock:
            return next((s for s in reversed(self._samples) if s.window), None)

    def moved(self, start: float, end: float, since: float | None = None) -> bool:
        """Whether the pointer was being used around then, rather than left lying somewhere. With `since`, the
        moment the talk key went down, only what it did from then on counts."""
        first = start - 1.5 if since is None else since
        with self._lock:
            near = [(s.x, s.y) for s in self._samples if first <= s.t <= end + _AFTER]
        if not near:
            return False
        xs, ys = zip(*near)
        return max(xs) - min(xs) + max(ys) - min(ys) > 40

    def pointed_at(self, start: float, end: float) -> Sample | None:
        """The window that got the most still time around the word, and a still point inside it."""
        with self._lock:
            samples = list(self._samples)
        near = [s for s in samples if start - _BEFORE <= s.t <= end + _AFTER]
        if not near:
            # The pointer thread stalled or the clock is off: the closest sample, if it is close.
            closest = min(samples, key=lambda s: abs(s.t - start), default=None)
            return closest if closest and closest.window and abs(closest.t - start) < 1.0 else None
        votes: dict[int, float] = {}
        weights: list[float] = []
        previous = near[0]
        for s in near:
            speed = (abs(s.x - previous.x) + abs(s.y - previous.y)) / max(s.t - previous.t, 0.005)
            weight = 1.0 / (1.0 + speed / 200.0)
            weights.append(weight)
            if s.window:
                votes[s.window] = votes.get(s.window, 0.0) + weight
            previous = s
        if not votes:
            return None
        winner = max(votes, key=votes.__getitem__)
        return max(
            ((w, s.t, s) for w, s in zip(weights, near, strict=True) if s.window == winner),
            key=lambda item: item[:2],
        )[2]


class InputWatcher:
    def __init__(
        self,
        history: PointerHistory,
        talk_key: str,
        on_talk: Callable[[bool], None],
        on_type_box: Callable[[], None],
        on_heat: Callable[[], None] | None = None,
        rate: float = 60.0,
    ) -> None:
        self._history = history
        self._vk = TALK_KEYS[talk_key]
        self.key = HiddenKey(self._vk)
        self._on_talk = on_talk
        self._on_type_box, self._on_heat = on_type_box, on_heat
        self._interval = 1.0 / rate
        self._closing = threading.Event()
        self._answer: Callable[[bool], None] | None = None
        self._wants_enter = False
        self._lock = threading.Lock()
        self._registered: frozenset[int] = frozenset()
        self._thread = threading.Thread(target=self._run, name="pointer", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._closing.set()
        self._thread.join(timeout=2)
        self.key.close()

    def catch(self, answer: Callable[[bool], None] | None, enter: bool = False) -> None:
        """Until called with None: Esc answers False and, with `enter`, Enter answers True."""
        with self._lock:
            self._answer, self._wants_enter = answer, enter

    def talk_down(self) -> bool:
        return self.key.down()

    def let_go(self, wait: float = 3.0) -> None:
        """Stop catching, and return once Enter and Esc reach the focused app again and the person's own finger
        is off them. Until then a key Leto presses would come back to Leto instead of reaching the app."""
        self.catch(None)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and self._thread.is_alive():
            held = any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in (0x0D, 0x1B, self._vk))
            if not self._registered and not held:
                return
            time.sleep(0.005)

    def _run(self) -> None:
        registered: set[int] = set()
        if not user32.RegisterHotKey(None, _TYPE_BOX, 0x4003, 0x4B):  # Ctrl+Alt+K, no repeat
            log.warning("Ctrl+Alt+K is taken by another program; the typing box has no shortcut")
        if self._on_heat and not user32.RegisterHotKey(None, _HEAT, 0x4003, 0x48):  # Ctrl+Alt+H, no repeat
            log.warning("Ctrl+Alt+H is taken by another program; the heatmap has no shortcut")
        talking = False
        message = wintypes.MSG()
        while not self._closing.wait(self._interval):
            x, y = desktop.cursor()
            self._history.add(Sample(time.monotonic(), x, y, desktop.window_at(x, y)))
            down = self.key.down()
            if down != talking:
                talking = down
                self._on_talk(down)
            with self._lock:
                answer, enter = self._answer, self._wants_enter
            wanted = {_ESCAPE} if answer else set()
            if answer and enter:
                wanted.add(_ENTER)
            for key in wanted - registered:
                if user32.RegisterHotKey(None, key, 0x4000, 0x0D if key == _ENTER else 0x1B):
                    registered.add(key)
            for key in registered - wanted:
                user32.UnregisterHotKey(None, key)
            registered &= wanted
            self._registered = frozenset(registered)
            while user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                if message.message != _WM_HOTKEY:
                    continue
                if message.wParam == _TYPE_BOX:
                    self._on_type_box()
                elif message.wParam == _HEAT:
                    if self._on_heat:
                        self._on_heat()
                elif answer:
                    answer(message.wParam == _ENTER)
