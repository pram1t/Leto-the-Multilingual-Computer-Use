"""Where the eyes were while something was said, as a rough hint: red inside orange inside yellow.

A webcam cannot name a button, so nothing is acted on from this alone. The agent reads the whole screen, weighs
what is in the zones more, and decides from the words.
"""
from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

import cv2
import numpy as np

Rect = tuple[int, int, int, int]
_BEFORE, _AFTER = 0.7, 0.2
"""Eyes reach a thing before the word for it is said."""
_HOLDS = (0.3, 0.6, 0.85)
_SMALLEST = ((260, 170), (430, 270), (680, 430))
_SHAPE = 1.5  # zones are wider than high, like what is on a screen


@dataclass(frozen=True, slots=True)
class Zones:
    red: Rect
    orange: Rect
    yellow: Rect
    chance: np.ndarray
    """Per cell of the screen, the probability that the eyes were on it; sums to 1."""
    cell: int

    def share(self, window_at: Callable[[int, int], int | None], stride: int = 2) -> dict[int, float]:
        """How much of the gaze falls on what is visible of each window, most first."""
        shares: dict[int, float] = {}
        rows, columns = self.chance.shape
        for row in range(0, rows, stride):
            for column in range(0, columns, stride):
                weight = float(self.chance[row : row + stride, column : column + stride].sum())
                if weight < 0.0002:
                    continue
                x = min(column + stride // 2, columns - 1) * self.cell
                y = min(row + stride // 2, rows - 1) * self.cell
                window = window_at(x, y)
                if window is not None:
                    shares[window] = shares.get(window, 0.0) + weight
        return dict(sorted(shares.items(), key=lambda item: -item[1]))


def zones_of(chance: np.ndarray, cell: int, screen: tuple[int, int]) -> Zones:
    # The centre of the best orange-sized area, not the single best cell, which is mostly noise.
    window = (_SMALLEST[1][0] // cell | 1, _SMALLEST[1][1] // cell | 1)
    near = cv2.boxFilter(chance.astype(np.float64), -1, window, normalize=False, borderType=cv2.BORDER_CONSTANT)
    row, column = np.unravel_index(int(np.argmax(near)), near.shape)
    x, y = (column + 0.5) * cell, (row + 0.5) * cell
    total = np.pad(chance.cumsum(0).cumsum(1), ((1, 0), (1, 0)))

    def box(half: float) -> Rect:
        return (
            max(round(x - half * _SHAPE), 0), max(round(y - half), 0),
            min(round(x + half * _SHAPE), screen[0]), min(round(y + half), screen[1]),
        )

    def holds(r: Rect) -> float:
        a, b, c, d = r[0] // cell, r[1] // cell, -(-r[2] // cell), -(-r[3] // cell)
        return float(total[d, c] - total[b, c] - total[d, a] + total[b, a])

    found, half = [], 0.0
    for share, (_, height) in zip(_HOLDS, _SMALLEST):
        half = max(half * 1.25, height / 2)
        while holds(box(half)) < share and half < max(screen):
            half += cell / 2
        found.append(box(half))
    return Zones(*found, chance, cell)


class Attention:
    """The last seconds of belief. Written on the drawing thread, read by the engine."""

    def __init__(self, seconds: float = 40.0, rate: float = 12.0) -> None:
        self._kept: deque[tuple[float, np.ndarray]] = deque(maxlen=int(seconds * rate))
        self._every = 1.0 / rate
        self._lock = threading.Lock()
        self._cell, self._screen = 20, (1, 1)

    def add(self, t: float, chance: np.ndarray, cell: int, screen: tuple[int, int]) -> None:
        with self._lock:
            if self._kept and t - self._kept[-1][0] < self._every * 0.9:
                return
            self._cell, self._screen = cell, screen
            self._kept.append((t, chance.astype(np.float32)))

    def during(self, start: float, end: float, before: float = _BEFORE, after: float = _AFTER) -> Zones | None:
        """None if the eyes were not seen then."""
        with self._lock:
            near = [c for t, c in self._kept if start - before <= t <= end + after]
            cell, screen = self._cell, self._screen
        if not near:
            return None
        chance = np.mean(near, axis=0, dtype=np.float64)
        return zones_of(chance / chance.sum(), cell, screen)
