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

# (confidence, red, green, blue, opacity). Colour is absolute: a tracker that is never sure is never red.
STOPS = (
    (0.00, 60, 140, 0, 0.0), (0.10, 60, 140, 0, 0.0), (0.13, 66, 150, 0, 0.50), (0.24, 120, 190, 0, 0.55),
    (0.34, 235, 235, 20, 0.60), (0.46, 255, 140, 0, 0.66), (0.58, 255, 30, 0, 0.72), (1.00, 230, 0, 0, 0.75),
)


def _table() -> np.ndarray:
    levels = np.linspace(0, 1, 256)
    stops = np.array(STOPS)
    red, green, blue, alpha = (np.interp(levels, stops[:, 0], stops[:, i]) for i in range(1, 5))
    # Windows wants colours already multiplied by their opacity.
    return np.stack([blue * alpha, green * alpha, red * alpha, 255 * alpha], axis=1).round().astype(np.uint8)


_TABLE = _table()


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
    """Raise a doubtful map just enough that its best guess shows as green, never as yellow or red."""
    peak = float(confidence.max())
    return confidence * (FAINT / peak) if 0 < peak < FAINT else confidence


Box = tuple[int, int, int, int]
_VISIBLE = STOPS[1][0]


def paint_part(confidence: np.ndarray, size: tuple[int, int]) -> tuple[np.ndarray, Box] | None:
    """The coloured part of the picture as premultiplied BGRA, and where it goes (left, top, right, bottom)."""
    hot = confidence > _VISIBLE * 0.8
    if not hot.any():
        return None
    rows, columns = np.flatnonzero(hot.any(axis=1)), np.flatnonzero(hot.any(axis=0))
    cell_y, cell_x = size[1] / confidence.shape[0], size[0] / confidence.shape[1]
    # Two cells of margin, so that smoothing has faded out at the edge.
    top, bottom = max(rows[0] - 2, 0), min(rows[-1] + 3, confidence.shape[0])
    left, right = max(columns[0] - 2, 0), min(columns[-1] + 3, confidence.shape[1])
    box = (round(left * cell_x), round(top * cell_y), round(right * cell_x), round(bottom * cell_y))
    width, height = box[2] - box[0], box[3] - box[1]
    small = cv2.resize(
        confidence[top:bottom, left:right].astype(np.float32), (max(width // 4, 1), max(height // 4, 1)),
        interpolation=cv2.INTER_CUBIC,
    )
    levels = np.clip(small * 255, 0, 255).astype(np.uint8)
    return cv2.resize(_TABLE.take(levels, axis=0), (width, height), interpolation=cv2.INTER_LINEAR), box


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

    def show(self, confidence: np.ndarray) -> None:
        part = paint_part(confidence, self.size)
        if self._painted is not None:
            left, top, right, bottom = self._painted
            self._pixels[top:bottom, left:right] = 0
        self._painted = None
        if part is not None:
            colours, self._painted = part
            left, top, right, bottom = self._painted
            self._pixels[top:bottom, left:right] = colours
        self._push()

    def close(self) -> None:
        if self._window:
            user32.DestroyWindow(self._window)
            self._window = None
            gdi32.SelectObject(self._dc, self._old)
            gdi32.DeleteObject(self._bitmap)
            gdi32.DeleteDC(self._dc)
