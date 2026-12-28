"""Small types windows_input.py needs, condensed from OpenSkydive (MIT, see LICENSE)."""
from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum


class MouseButton(StrEnum):
    LEFT = "left"
    RIGHT = "right"
    MIDDLE = "middle"


class UserAction(StrEnum):
    POINTER_MOVE = "pointer_move"
    POINTER_BUTTON = "pointer_button"
    POINTER_RELEASE = "pointer_release"
    WHEEL = "wheel"
    KEY = "key"


class InputError(RuntimeError):
    pass


class UnmappedKeyError(InputError):
    pass


KeyCode = int
OnUserAction = Callable[[UserAction], None]
OnStop = Callable[[], None]
