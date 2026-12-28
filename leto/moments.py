"""What the person was attending to as they spoke, phrase by phrase.

There is no word list here: any language, any wording. The sentence is cut only where the eyes or the mouse went
somewhere else, and the model works out what the words mean.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .attention import Attention, Zones
from .pointer import PointerHistory, Sample

_SAME = 0.35
"""Two words share a look if their gaze maps overlap at least this much, of 1."""
_NEAR = 60  # pixels the mouse may shift and still be on the same thing
_LEAD = 0.3
"""How far the eyes run ahead of the words, in seconds."""
_SHORTEST, _MOST = 0.2, 4  # "this" and "that" are short words


@dataclass(frozen=True, slots=True)
class Word:
    text: str
    start: float
    end: float
    """Seconds on the time.monotonic() clock."""


@dataclass(frozen=True, slots=True)
class Moment:
    said: str
    zones: Zones | None
    mouse: Sample | None
    pointing: bool
    """The mouse was being used then, not just left lying there."""


def moments(
    words: list[Word], history: PointerHistory, attention: Attention | None, since: float | None = None,
) -> list[Moment]:
    """`since` is when the talk key went down. With the eyes on, the mouse counts only if it moved after that."""
    if attention is None:
        since = None

    def seen(some: list[Word], before: float = _LEAD, after: float = -_LEAD) -> Moment:
        # While looking for the cuts, neighbours must not share any gaze, or short looks melt into one.
        start, end = some[0].start, some[-1].end
        return Moment(
            " ".join(w.text for w in some), attention.during(start, end, before, after) if attention else None,
            history.pointed_at(start, end), history.moved(start, end, since),
        )

    def alike(a: Moment, b: Moment) -> float:
        if (a.pointing or b.pointing) and a.mouse and b.mouse:
            near = np.hypot(a.mouse.x - b.mouse.x, a.mouse.y - b.mouse.y) < _NEAR
            return float(near and a.mouse.window == b.mouse.window)
        if a.zones and b.zones and not (a.pointing or b.pointing):
            return float(np.minimum(a.zones.chance, b.zones.chance).sum())
        return 1.0

    # Join the most alike neighbours first. Going word by word instead would follow a slow shift without a cut.
    groups = [[word] for word in words]
    looks = [seen(g) for g in groups]

    def join(i: int) -> None:
        groups[i : i + 2] = [groups[i] + groups[i + 1]]
        looks[i : i + 2] = [seen(groups[i])]

    while len(groups) > 1:
        likeness = [alike(a, b) for a, b in zip(looks, looks[1:])]
        i = int(np.argmax(likeness))
        if likeness[i] < _SAME:
            break
        join(i)
    # A glance in passing, or one too many: join it to the neighbour it is more like.
    while len(groups) > 1:
        length = [g[-1].end - g[0].start for g in groups]
        i = int(np.argmin(length))
        if length[i] >= _SHORTEST and len(groups) <= _MOST:
            break
        left = alike(looks[i - 1], looks[i]) if i else -1.0
        right = alike(looks[i], looks[i + 1]) if i + 1 < len(groups) else -1.0
        join(i - 1 if left >= right else i)
    # What each phrase was about: the eyes arrive early, but not before the last phrase let go of them.
    return [
        seen(g, min(0.7, g[0].start - groups[i - 1][-1].end + _LEAD) if i else 0.7,
             -_LEAD if i + 1 < len(groups) else 0.2)
        for i, g in enumerate(groups)
    ]
