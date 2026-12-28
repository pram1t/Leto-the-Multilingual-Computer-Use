"""How Leto looks: the night, the hunter and the bird from its website. Everything here only makes pictures."""
from __future__ import annotations

import ctypes
import math
from ctypes import wintypes
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ABYSS, OBSIDIAN, NIGHTSHADE, AMETHYST, VIOLET = "#070509", "#100b14", "#1b1028", "#321747", "#654080"
MOON, PALE, BLOOD, CRIMSON, SCARLET, PREY = "#c4addc", "#ece2f5", "#520b19", "#a81732", "#e33545", "#97b843"
SEE_THROUGH = "#010203"
_ART = Path(__file__).resolve().parent / "art"

MOODS = {  # the heading and its colour
    "ready": ("Leto", PALE), "idle": ("it waits.", MOON), "listening": ("you speak.", PALE), "thinking": ("it tracks.", PALE),
    "acting": ("it hunts.", PALE), "asking": ("it asks.", SCARLET), "done": ("it obeys.", SCARLET),
    "error": ("it lost the trail.", MOON),
}

# The same boot and bird prints as on the website, one character a pixel.
_HUNTER = ("    #####  ", "### #######", "### #######", "### #######", "    #####  ")
_BIRD = ("   #    ", "    #   ", "     #  ", "####### ", "     #  ", "    #   ", "   #    ")

# Letters are drawn by Windows itself, which joins Devanagari, Tamil and the rest correctly.
_gdi, _user = ctypes.WinDLL("gdi32"), ctypes.WinDLL("user32")
_gdi.CreateCompatibleDC.argtypes, _gdi.CreateCompatibleDC.restype = [wintypes.HDC], wintypes.HDC
_gdi.CreateFontW.argtypes = [ctypes.c_int] * 5 + [wintypes.DWORD] * 8 + [wintypes.LPCWSTR]
_gdi.CreateFontW.restype = wintypes.HFONT
_gdi.SelectObject.argtypes, _gdi.SelectObject.restype = [wintypes.HDC, wintypes.HGDIOBJ], wintypes.HGDIOBJ
_gdi.DeleteObject.argtypes, _gdi.DeleteDC.argtypes = [wintypes.HGDIOBJ], [wintypes.HDC]
_gdi.SetTextColor.argtypes, _gdi.SetBkMode.argtypes = [wintypes.HDC, wintypes.DWORD], [wintypes.HDC, ctypes.c_int]
_gdi.GetTextFaceW.argtypes = [wintypes.HDC, ctypes.c_int, wintypes.LPWSTR]
_gdi.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
_gdi.CreateDIBSection.restype = wintypes.HBITMAP
_user.DrawTextW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.RECT), wintypes.UINT]
_WRAP, _NO_PREFIX, _MEASURE = 0x10, 0x800, 0x400


def _font(family: str, size: int):
    return _gdi.CreateFontW(-size, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 4, 0, family)


@lru_cache
def family(kind: str) -> str:
    """The first of the website's fonts that this computer has."""
    wanted = ("Jacquard 24", "Old English Text MT", "Georgia") if kind == "display" else ("Nirmala UI", "Segoe UI")
    dc, found = _gdi.CreateCompatibleDC(None), ctypes.create_unicode_buffer(64)
    try:
        for name in wanted:
            font = _font(name, 20)
            old = _gdi.SelectObject(dc, font)
            _gdi.GetTextFaceW(dc, 64, found)
            _gdi.SelectObject(dc, old)
            _gdi.DeleteObject(font)
            if found.value.casefold() == name.casefold():
                return name
        return wanted[-1]
    finally:
        _gdi.DeleteDC(dc)


@lru_cache(64)
def letters(text: str, kind: str, size: int, width: int) -> Image.Image:
    """The text as a mask, wrapped to `width`."""
    dc = _gdi.CreateCompatibleDC(None)
    font = _font(family(kind), size)
    old_font = _gdi.SelectObject(dc, font)
    try:
        room = wintypes.RECT(0, 0, width, 0)
        _user.DrawTextW(dc, text, -1, ctypes.byref(room), _WRAP | _NO_PREFIX | _MEASURE)
        spare = size // 4  # some letters lean out of their box
        wide, high = max(room.right, 1) + 2 * spare, max(room.bottom, 1)
        header = np.zeros(10, np.int32)
        header[:3] = 40, wide, -high
        header[3] = 1 | 32 << 16
        bits = ctypes.c_void_p()
        bitmap = _gdi.CreateDIBSection(dc, header.ctypes.data, 0, ctypes.byref(bits), None, 0)
        if not bitmap:
            return Image.new("L", (1, 1))
        old_bitmap = _gdi.SelectObject(dc, bitmap)
        _gdi.SetTextColor(dc, 0xFFFFFF)
        _gdi.SetBkMode(dc, 1)
        room = wintypes.RECT(spare, 0, spare + max(room.right, 1), high)
        _user.DrawTextW(dc, text, -1, ctypes.byref(room), _WRAP | _NO_PREFIX)
        _gdi.GdiFlush()
        pixels = np.frombuffer((ctypes.c_ubyte * (wide * high * 4)).from_address(bits.value), np.uint8)
        mask = Image.fromarray(pixels.reshape(high, wide, 4)[:, :, 1].copy())
        _gdi.SelectObject(dc, old_bitmap)
        _gdi.DeleteObject(bitmap)
        return mask
    finally:
        _gdi.SelectObject(dc, old_font)
        _gdi.DeleteObject(font)
        _gdi.DeleteDC(dc)


def _write(picture: Image.Image, at: tuple[int, int], mask: Image.Image, color: str) -> None:
    picture.paste(color, at, mask)


def _notch(picture: Image.Image, step: int) -> None:
    """Pixel corners, cut out to see through."""
    draw, (w, h) = ImageDraw.Draw(picture), picture.size
    for i, cut in enumerate((2 * step, step)):
        for x in ((0, cut - 1), (w - cut, w - 1)):
            for y in (i * step, h - (i + 1) * step):
                draw.rectangle((x[0], y, x[1], y + step - 1), SEE_THROUGH)


def _edge(picture: Image.Image, step: int, color: str) -> None:
    draw, (w, h) = ImageDraw.Draw(picture), picture.size
    draw.rectangle((0, 0, w - 1, h - 1), outline=color, width=step)
    for x in (step, w - 2 * step):
        for y in (step, h - 2 * step):
            draw.rectangle((x, y, x + step - 1, y + step - 1), color)


def night(width: int, height: int) -> Image.Image:
    """The first scene of the website, filling a whole screen."""
    picture = Image.open(_ART / "night.webp").convert("RGB")
    scale = max(width / picture.width, height / picture.height)
    picture = picture.resize((round(picture.width * scale), round(picture.height * scale)), Image.Resampling.LANCZOS)
    left = (picture.width - width) // 2
    return picture.crop((left, picture.height - height, left + width, picture.height))


def _sprite(draw: ImageDraw.ImageDraw, rows: tuple[str, ...], x: int, y: int, dot: int, color: str) -> None:
    for j, row in enumerate(rows):
        for i, on in enumerate(row):
            if on != " ":
                draw.rectangle((x + i * dot, y + j * dot, x + (i + 1) * dot - 1, y + (j + 1) * dot - 1), color)


def _eyes(draw: ImageDraw.ImageDraw, x: int, y: int, dot: int, openness: float) -> None:
    tall = max(1, round(3 * openness))
    for side in (0, 7):
        left = x + side * dot
        draw.rectangle((left, y + (3 - tall) * dot // 2, left + 3 * dot - 1, y + (3 + tall) * dot // 2 - 1), SCARLET)


def _chase(mood: str, seconds: float) -> tuple[float, float, str]:
    """Where the hunter and the bird are along the line, 0 to 1, and the colour of the bird."""
    match mood:
        case "listening":
            return 0.04, 0.62, PREY
        case "thinking":
            return 0.04 + 0.26 * (1 - math.exp(-seconds / 3)), 0.70 + 0.04 * math.exp(-seconds), PREY
        case "acting":  # it never arrives before the work is really done
            return 0.30 + 0.48 * (1 - math.exp(-seconds / 9)), 0.74 + 0.15 * (1 - math.exp(-seconds / 5)), PREY
        case "asking":
            return 0.80, 0.89, PREY
        case "done":
            return 0.82, 0.89, CRIMSON
        case "error":
            return 0.12, 0.95, PREY
        case _:
            return 0.04, 0.92, PREY


ANIMATED = {"listening", "thinking", "acting", "asking"}


@lru_cache(24)
def _still(text: str, mood: str, scale: float) -> Image.Image:
    """Everything on the bar that does not move: one line if it fits, and no wider than it needs to be."""
    def px(n: float) -> int:
        return max(1, round(n * scale))

    title, color = MOODS[mood]
    said, *keys = [part.strip() for part in text.split("   ") if part.strip()] or [""]
    step, pad = px(2), px(12)
    heading = letters(title, "display", px(22), px(300))
    body = letters(said, "text", px(15), px(390)) if said else Image.new("L", (1, 1))
    chips = [letters(key, "text", px(13), px(300)) for key in keys]
    left = pad + heading.width + px(4)
    row = max(heading.height, body.height)
    under = max((c.height for c in chips), default=0) + px(6) if chips else 0
    along = sum(c.width + px(14) for c in chips)
    width = max(left + max(body.width, along) + pad, px(230))
    height = px(7) + row + (under + px(4) if chips else 0) + px(17)
    picture = Image.new("RGB", (width, height), ABYSS)
    _edge(picture, step, AMETHYST if mood != "asking" else CRIMSON)
    _write(picture, (pad - px(5), px(7)), heading, color)
    _write(picture, (left, px(7) + max(0, (heading.height - body.height) // 2) + px(1)), body, PALE)
    x, y = left + px(4), px(7) + row + px(4)
    for i, chip in enumerate(chips):
        plate = Image.new("RGB", (chip.width + px(6), chip.height + px(4)), CRIMSON if i == 0 else AMETHYST)
        _write(plate, (px(3), px(2)), chip, "#ffffff" if i == 0 else PALE)
        picture.paste(plate, (x, y))
        x += plate.width + px(8)
    _notch(picture, step)
    return picture


def panel(text: str, mood: str, seconds: float, scale: float = 1.0) -> Image.Image:
    """What Leto says, `seconds` after it got into this mood. The hunt runs along the bottom."""
    def px(n: float) -> int:
        return max(1, round(n * scale))

    picture = _still(text, mood, scale).copy()
    draw = ImageDraw.Draw(picture)
    dot = max(1, round(1.4 * scale))
    start, length, line = px(14), picture.width - px(28), picture.height - px(11)
    hunter, bird, color = _chase(mood, seconds)
    hop = dot if mood in ("thinking", "acting") and int(seconds * 8) % 2 else 0
    draw.rectangle((start, line, start + length, line), AMETHYST)
    for rows, along, tint, lift in ((_HUNTER, hunter, CRIMSON, 0), (_BIRD, bird, color, hop)):
        x, y = start + int(along * length), line - len(rows) // 2 * dot - lift
        draw.rectangle((x - dot, line, x + len(rows[0]) * dot, line), ABYSS)
        _sprite(draw, rows, x, y, dot, tint)
    return picture


def tag(text: str, scale: float = 1.0, color: str = SCARLET) -> Image.Image:
    """The label on something Leto has its eye on."""
    size = max(1, round(17 * scale))
    mask = letters(text, "text", size, round(520 * scale))
    picture = Image.new("RGB", (mask.width + size // 2, mask.height + size // 4), color)
    _write(picture, (size // 4, size // 8), mask, "#1a0308" if color == SCARLET else "#ffffff")
    return picture


def type_box(scale: float = 1.0) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """The box to type in, and where the typing goes: left, top, width, height."""
    def px(n: float) -> int:
        return max(1, round(n * scale))

    picture = Image.new("RGB", (px(480), px(44)), ABYSS)
    _edge(picture, px(2), CRIMSON)
    _eyes(ImageDraw.Draw(picture), px(14), px(19), px(2), 1.0)
    _notch(picture, px(2))
    return picture, (px(46), px(7), px(420), px(30))


def scale_now() -> float:
    try:
        return _user.GetDpiForSystem() / 96
    except AttributeError:
        return 1.0


def may_move() -> bool:
    """Whether animations are on in Windows."""
    wanted = wintypes.BOOL(True)
    _user.SystemParametersInfoW(0x1042, 0, ctypes.byref(wanted), 0)
    return bool(wanted.value)
