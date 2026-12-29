"""A see-through heatmap over the whole screen that clicks pass through."""
from __future__ import annotations

import ctypes
import math
from ctypes import wintypes

import cv2
import numpy as np

from . import desktop

user32, gdi32 = desktop.user32, ctypes.WinDLL("gdi32")


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD),
    ]


class _BLEND(ctypes.Structure):
    _fields_ = [("op", ctypes.c_ubyte), ("flags", ctypes.c_ubyte), ("alpha", ctypes.c_ubyte), ("format", ctypes.c_ubyte)]


user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.UpdateLayeredWindow.argtypes = [
    wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(wintypes.SIZE), wintypes.HDC,
    ctypes.POINTER(wintypes.POINT), wintypes.DWORD, ctypes.POINTER(_BLEND), wintypes.DWORD,
]
gdi32.GetDeviceCaps.argtypes = [wintypes.HDC, ctypes.c_int]
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]

# (confidence, red, green, blue, opacity): where each tone of the blob is reached. Colour is absolute: a tracker that is never sure is never red.
STOPS = (
    (0.00, 74, 38, 110, 0.0), (0.10, 74, 38, 110, 0.0), (0.13, 90, 48, 132, 0.50), (0.24, 124, 74, 168, 0.55),
    (0.34, 168, 23, 50, 0.60), (0.46, 204, 36, 58, 0.66), (0.58, 227, 53, 69, 0.72), (1.00, 227, 53, 69, 0.75),
)


class Trail:
    """What was seen a moment ago fades instead of vanishing, which joins glances into the familiar shape."""

    def __init__(self, half_life: float = 0.6) -> None:
        self._half_life = half_life
        self._kept: np.ndarray | None = None

    def add(self, confidence: np.ndarray, seconds: float) -> np.ndarray:
        if self._kept is None:
            self._kept = confidence.copy()
        self._kept = np.maximum(confidence, self._kept * math.pow(0.5, seconds / self._half_life))
        return self._kept


FAINT = 0.20


def at_least_faint(confidence: np.ndarray) -> np.ndarray:
    """Raise a doubtful map just enough that its best guess shows as violet, never as red."""
    peak = float(confidence.max())
    return confidence * (FAINT / peak) if 0 < peak < FAINT else confidence


_REACH = 42.0
"""Screen pixels in which the drawn blob falls to about a third."""


def drawn_small(confidence: np.ndarray, size: tuple[int, int], glow: bool = False) -> np.ndarray:
    """A small blob on the best guess. Only for the eye: the model is told the whole map. With `glow` it has all its
    colours however unsure the guess is, as a webcam seldom is sure; a surer one only burns wider and brighter."""
    rows, columns = confidence.shape
    row, column = np.unravel_index(int(confidence.argmax()), confidence.shape)
    top, left = max(row - 2, 0), max(column - 2, 0)
    near = confidence[top : row + 3, left : column + 3]
    total = float(near.sum())
    if total <= 0:
        return np.zeros_like(confidence)
    y = (near.sum(axis=1) @ np.arange(top, top + near.shape[0])) / total
    x = (near.sum(axis=0) @ np.arange(left, left + near.shape[1])) / total
    down = (np.arange(rows) - y) * size[1] / rows / _REACH
    across = (np.arange(columns) - x) * size[0] / columns / _REACH
    peak = float(confidence[row, column])
    strength = 0.61 + 0.27 * min(peak / 0.5, 1.0) if glow else peak
    return strength * np.exp(-(down[:, None] ** 2 + across[None, :] ** 2))


Box = tuple[int, int, int, int]
_VISIBLE = STOPS[1][0]


DOT = 5
"""Screen pixels to one pixel of the blob."""
_LEVELS = np.array([s[0] for s in STOPS[1:7]])
_BAYER = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]], np.float32) / 16 + 1 / 32
"""The old printers' pattern: which dots are filled first as a tone grows stronger."""
_TONES = np.array(
    [(0, 0, 0, 0.0), (112, 50, 180, 0.28), (126, 48, 190, 0.39), (176, 12, 58, 0.48), (228, 22, 48, 0.53), (255, 84, 52, 0.56)]
)
_PALETTE = np.concatenate([_TONES[:, 2::-1] * _TONES[:, 3:], 255 * _TONES[:, 3:]], axis=1).round().astype(np.uint8)
_FLICKER = 10
"""Steps a second."""


def _embers(columns: np.ndarray, rows: np.ndarray, seconds: float) -> np.ndarray:
    """-1 to 1: slow tongues that rise through the blob and never quite repeat."""
    x, y, t = columns[None, :].astype(np.float32), rows[:, None].astype(np.float32), seconds
    return (np.sin(x * 0.43 + 1.7 * np.sin(y * 0.21 + t * 2.3) + t * 0.9) * 0.45
            + np.sin(y * 0.52 + t * 4.4 + 1.3 * np.sin(x * 0.29 - t * 1.1)) * 0.35
            + np.sin((x + y) * 0.91 - t * 5.3) * 0.20)


_RISE, _LOOSE = 16, 9


def _let_loose(picked: np.ndarray, middle: float, base: int, half: float, beat: float) -> None:
    """Single embers that come off the top, sway and go out. `middle`, `base` and `half` are where the blob is, in dots."""
    for i in range(_LOOSE):
        age = beat * (0.45 + 0.03 * (i * 7 % 11)) + i * 0.618
        life = age % 1
        start = math.sin(12.9898 * (i + 1) + 78.233 * int(age)) * 43758.5453 % 1 * 2 - 1
        x = round(middle + start * half + 1.6 * math.sin(age * 9 + i))
        y = round(base - life * _RISE + (start * start) * half * 0.5)
        if life < 0.85 and 0 <= y < picked.shape[0] and 0 <= x < picked.shape[1] and picked[y, x] < 3:
            picked[y, x] = 4 if life < 0.35 else 3 if life < 0.6 else 2


def paint_part(confidence: np.ndarray, size: tuple[int, int], seconds: float = 0.0) -> tuple[np.ndarray, Box] | None:
    """The coloured part of the picture as premultiplied BGRA, and where it goes (left, top, right, bottom)."""
    hot = confidence > _VISIBLE * 0.5
    if not hot.any() or confidence.max() <= _VISIBLE:
        return None
    rows, columns = np.flatnonzero(hot.any(axis=1)), np.flatnonzero(hot.any(axis=0))
    cell_y, cell_x = size[1] / confidence.shape[0], size[0] / confidence.shape[1]
    # The dots stay on one grid over the whole screen, so that they light up and go out instead of sliding.
    first_x, last_x = int(max(columns[0] - 1, 0) * cell_x // DOT), math.ceil(min((columns[-1] + 2) * cell_x, size[0]) / DOT)
    first_y, last_y = int(max(rows[0] - 1, 0) * cell_y // DOT), math.ceil(min((rows[-1] + 2) * cell_y, size[1]) / DOT)
    first_y = max(first_y - _RISE, 0)
    x, y = np.arange(first_x, last_x), np.arange(first_y, last_y)
    across, down = np.meshgrid(((x + 0.5) * DOT / cell_x - 0.5).astype(np.float32), ((y + 0.5) * DOT / cell_y - 0.5).astype(np.float32))
    level = cv2.remap(confidence.astype(np.float32), across, down, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    # From how sure to which tone. The first tone thins out over a wide edge, dot by dot.
    tone = np.interp(level, (_VISIBLE * 0.35, _LEVELS[1], _LEVELS[2], _LEVELS[3], _LEVELS[4], 0.70), (0, 1, 2, 3, 4, 5))
    beat = int(seconds * _FLICKER) / _FLICKER
    tone += np.where(tone > 0, _embers(x, y, beat) * 0.38 * np.minimum(tone, 1), 0)
    # The flicker never lets it look surer than it is.
    tone = np.clip(tone, 0, np.interp(level.max(), (*_LEVELS[1:5], 0.70), (1.4, 2, 3, 4, 5)))
    picked = np.minimum(np.floor(tone + _BAYER[np.ix_(y % 4, x % 4)]), 5).astype(np.uint8)
    if seconds and level.max() >= _LEVELS[2]:  # only once it is fairly sure
        row, column = np.unravel_index(int(level.argmax()), level.shape)
        warm = level >= _LEVELS[2]  # the strongest spot only: the last one may still be fading elsewhere
        above, beside = row - np.argmin(warm[row::-1, column]), np.argmin(warm[row, column:])
        _let_loose(picked, float(column), int(above), float(max(beside, 2)), beat)
    dots = _PALETTE[picked].repeat(DOT, axis=0).repeat(DOT, axis=1)
    left, top = first_x * DOT, first_y * DOT
    right, bottom = min(last_x * DOT, size[0]), min(last_y * DOT, size[1])
    return dots[: bottom - top, : right - left], (left, top, right, bottom)


def paint(confidence: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    """The whole picture."""
    picture = np.zeros((size[1], size[0], 4), np.uint8)
    part = paint_part(confidence, size)
    if part is not None:
        colours, (left, top, right, bottom) = part
        picture[top:bottom, left:right] = colours
    return picture


class HeatLayer:
    """Create and use it on one thread that pumps window messages (Tk's does)."""

    def __init__(self, size: tuple[int, int], recordable: bool = False) -> None:
        self.size = size
        style = 0x00080000 | 0x00000020 | 0x08000000 | 0x00000080 | 0x00000008  # layered, click-through, topmost
        self._window = user32.CreateWindowExW(
            style, "Static", "leto-heat", 0x80000000, 0, 0, *size, None, None, None, None
        )
        if not self._window:
            raise ctypes.WinError(ctypes.get_last_error())
        if not recordable:  # also keeps the heat out of the screenshots the model sees
            user32.SetWindowDisplayAffinity(self._window, 0x11)
        else:
            desktop.own_layers.append(self._window)
        screen = user32.GetDC(None)
        self._dc = gdi32.CreateCompatibleDC(screen)
        user32.ReleaseDC(None, screen)
        header = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), size[0], -size[1], 1, 32)
        bits = ctypes.c_void_p()
        self._bitmap = gdi32.CreateDIBSection(self._dc, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
        if not self._bitmap or not bits.value:
            raise MemoryError("no memory for the heatmap")
        self._old = gdi32.SelectObject(self._dc, self._bitmap)
        buffer = (ctypes.c_ubyte * (size[0] * size[1] * 4)).from_address(bits.value)
        self._pixels = np.frombuffer(buffer, np.uint8).reshape(size[1], size[0], 4)
        self._pixels[:] = 0
        self._painted: Box | None = None
        self._push()
        user32.ShowWindow(self._window, 4)  # shown without taking focus

    def _push(self) -> None:
        origin, size = wintypes.POINT(0, 0), wintypes.SIZE(*self.size)
        blend = _BLEND(0, 0, 255, 1)
        if not user32.UpdateLayeredWindow(
            self._window, None, ctypes.byref(origin), ctypes.byref(size), self._dc, ctypes.byref(origin), 0,
            ctypes.byref(blend), 2,
        ):
            raise ctypes.WinError(ctypes.get_last_error())

    def show(self, confidence: np.ndarray, seconds: float = 0.0) -> None:
        part = paint_part(confidence, self.size, seconds)
        if self._painted is not None:
            left, top, right, bottom = self._painted
            self._pixels[top:bottom, left:right] = 0
        self._painted = None
        if part is not None:
            colours, self._painted = part
            left, top, right, bottom = self._painted
            self._pixels[top:bottom, left:right] = colours
        self._push()

    def hide(self) -> None:
        if self._painted is not None:
            self.show(np.zeros((2, 2), np.float32))

    def close(self) -> None:
        if self._window:
            user32.DestroyWindow(self._window)
            self._window = None
            gdi32.SelectObject(self._dc, self._old)
            gdi32.DeleteObject(self._bitmap)
            gdi32.DeleteDC(self._dc)
