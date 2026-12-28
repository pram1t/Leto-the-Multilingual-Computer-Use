"""Windows, and the things inside them: what is at a point, what it says, and how to act on it."""
from __future__ import annotations

import base64
import ctypes
import io
import os
import re
import subprocess
import threading
import time
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any, TypeVar

from .vendor.skydive import windows_input as win
from .vendor.skydive.keys import KeyChord
from .vendor.skydive.support import MouseButton

T = TypeVar("T")
user32 = win.user32
kernel32 = win.kernel32
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetShellWindow.restype = wintypes.HWND
_ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [_ENUM, wintypes.LPARAM]
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
]

Rect = tuple[int, int, int, int]
_SHELL = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
_WM_CLOSE = 0x0010
_keys = win.WindowsInput()
own_layers: list[int] = []
"""Leto's drawings that a screen recorder may see. They are hidden only while Leto takes its own picture."""


class DesktopError(RuntimeError):
    """Something could not be done; the message is fit to show."""


@dataclass(frozen=True, slots=True)
class Element:
    kind: str
    name: str
    rect: Rect
    password: bool = False
    state: str = ""
    """on or off, if it is a switch"""


@dataclass(frozen=True, slots=True)
class Target:
    window: int
    title: str
    app: str
    rect: Rect
    x: int
    y: int
    element: Element | None = None
    shell: bool = False
    """The desktop or the taskbar: it holds things to open but is never closed itself."""

    @property
    def label(self) -> str:
        if self.element and self.element.name and (self.shell or self.openable):
            return self.element.name[:60]
        return (self.title or self.app or "window")[:60]

    @property
    def openable(self) -> bool:
        return self.element is not None and self.element.kind in _OPENABLE

    @property
    def shape(self) -> Rect:
        return self.element.rect if self.element and (self.shell or self.openable) else self.rect


_OPENABLE = {"ListItem", "Hyperlink", "Button", "TabItem", "TreeItem", "MenuItem", "SplitButton", "DataItem"}


# Windows


def cursor() -> tuple[int, int]:
    try:
        return _keys.cursor()
    except win.InputError:  # the lock screen or an elevation prompt is up
        return -1, -1


def window_at(x: int, y: int) -> int | None:
    """The top-level window at a point; None for our own windows."""
    found = win._window_at(x, y)
    root = user32.GetAncestor(found, 2) if found else None
    return None if not root or win._is_own_window(root) else int(root)


def title_of(window: int) -> str:
    text = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(window, text, 512)
    return text.value


def class_of(window: int) -> str:
    text = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(window, text, 256)
    return text.value


def rect_of(window: int) -> Rect:
    r = wintypes.RECT()
    # The visible frame; GetWindowRect includes an invisible resize border.
    if win.dwmapi.DwmGetWindowAttribute(window, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        user32.GetWindowRect(window, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def program_of(window: int) -> str:
    """The path of the program a window belongs to."""
    process = kernel32.OpenProcess(0x1000, False, win._process_of(window) or 0)
    if not process:
        return ""
    try:
        size = wintypes.DWORD(1024)
        path = ctypes.create_unicode_buffer(1024)
        ok = kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size))
        return path.value if ok else ""
    finally:
        kernel32.CloseHandle(process)


def app_of(window: int) -> str:
    return Path(program_of(window)).stem


def exists(window: int) -> bool:
    return bool(user32.IsWindow(window))


def describe(window: int, x: int, y: int, element: Element | None = None) -> Target:
    return Target(
        window, title_of(window), app_of(window), rect_of(window), x, y, element, class_of(window) in _SHELL
    )


def list_windows() -> list[Target]:
    """Front to back, the windows a person would call open (minimized ones included)."""
    found: list[int] = []

    @_ENUM
    def visit(window: int, _: int) -> bool:
        minimized = user32.IsIconic(window) and user32.IsWindowVisible(window)
        if (minimized or win._takes_focus(window)) and title_of(window) and class_of(window) not in _SHELL:
            if not win._is_own_window(window):
                found.append(int(window))
        return True

    user32.EnumWindows(visit, 0)
    return [describe(w, (r := rect_of(w))[0] + 1, r[1] + 1) for w in found]


def close(window: int, wait: float = 1.5) -> bool:
    """Ask politely, as the X button does, so an app can still offer to save. True once it is gone."""
    if class_of(window) in _SHELL or window == user32.GetShellWindow():
        raise DesktopError("that is the desktop, not a window")
    if win._outranks_this_process(window):
        raise DesktopError("that window runs as administrator, so Windows will not let me close it")
    if not user32.PostMessageW(window, _WM_CLOSE, 0, 0):
        if not exists(window):
            return True  # it went by itself meanwhile
        raise DesktopError("Windows refused to close it")
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if not exists(window) or not user32.IsWindowVisible(window):
            return True
        time.sleep(0.02)
    return False


def show(window: int, how: str) -> None:
    user32.ShowWindow(window, {"minimize": 6, "maximize": 3, "restore": 9}[how])


user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.BringWindowToTop.argtypes = [wintypes.HWND]
user32.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
user32.IsZoomed.argtypes = [wintypes.HWND]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]


def in_front(window: int) -> bool:
    front = user32.GetForegroundWindow()
    return bool(front) and (front == window or user32.GetAncestor(front, 3) == window)


def activate(window: int) -> None:
    """Windows often refuses to let a background program do this, so there are several ways, mildest first."""
    if not exists(window):
        raise DesktopError("that window is gone")
    if user32.IsIconic(window):
        show(window, "restore")

    def ask() -> None:
        user32.SetForegroundWindow(window)

    def joined() -> None:  # share the input queue of whoever is in front, and with it the right to hand it on
        here = kernel32.GetCurrentThreadId()
        there = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
        user32.AttachThreadInput(here, there, True)
        try:
            user32.BringWindowToTop(window)
            user32.SetForegroundWindow(window)
        finally:
            user32.AttachThreadInput(here, there, False)

    def after_alt() -> None:  # the program with the last input may; a lone Alt counts
        press("alt")
        user32.SetForegroundWindow(window)

    def switched() -> None:
        user32.SwitchToThisWindow(window, True)

    def reopened() -> None:  # a window that opens takes the front by itself
        large = user32.IsZoomed(window)
        show(window, "minimize")
        time.sleep(0.15)
        show(window, "maximize" if large else "restore")

    for way in (ask, joined, after_alt, switched, reopened):
        try:
            way()
        except (DesktopError, win.InputError):
            continue
        deadline = time.monotonic() + 0.35
        while time.monotonic() < deadline:
            if in_front(window):
                return
            time.sleep(0.01)
    raise DesktopError("Windows would not bring that window to the front")


# Mouse and keyboard


def _check(refused: bool) -> None:
    if refused:
        raise DesktopError("that window runs as administrator, so Windows drops my input")


def click(x: int, y: int, button: str = "left", count: int = 1, hold: str = "") -> None:
    """`hold`: ctrl or shift, held down meanwhile, to pick several things."""
    _check(_keys.refuses_point(x, y))
    codes = _keys.resolve(KeyChord.parse(hold)) if hold else []
    _keys.move(x, y, None)
    time.sleep(0.03)
    try:
        for code in codes:
            _keys.key(code, True)
        for _ in range(count):
            _keys.button(MouseButton(button), True, 1)
            time.sleep(0.02)
            _keys.button(MouseButton(button), False, 1)
            time.sleep(0.04)
    finally:
        for code in reversed(codes):
            _keys.key(code, False)


def drag(x: int, y: int, to_x: int, to_y: int, stop: threading.Event | None = None) -> None:
    _check(_keys.refuses_point(x, y))
    _keys.move(x, y, None)
    time.sleep(0.05)
    _keys.button(MouseButton("left"), True, 1)
    try:
        for i in range(1, 25):  # apps only notice a drag that passes through the places between
            if stop is not None and stop.is_set():
                break
            time.sleep(0.012)
            _keys.move(round(x + (to_x - x) * i / 24), round(y + (to_y - y) * i / 24), None)
        time.sleep(0.12)
    finally:
        _keys.button(MouseButton("left"), False, 1)


def scroll(x: int, y: int, down: int) -> None:
    _check(_keys.refuses_point(x, y))
    _keys.move(x, y, None)
    _keys.scroll(down, 0)


def press(chord: str) -> None:
    _check(_keys.refuses_focus())
    codes = _keys.resolve(KeyChord.parse(chord))
    held: list[int] = []
    try:
        for code in codes:
            _keys.key(code, True)
            held.append(code)
        time.sleep(0.02)
    finally:
        for code in reversed(held):
            _keys.key(code, False)


hold_on: Callable[[], bool] = lambda: False
"""True while the person talks: they may be correcting what is being typed."""
key_shown: Callable[[], bool] = lambda: False
"""True while other apps see the talk key held. It is Ctrl or Alt, and turns letters into shortcuts."""


def type_text(text: str, stop: threading.Event | None = None) -> None:
    _check(_keys.refuses_focus())
    front = user32.GetForegroundWindow()

    def stopped() -> bool:
        return stop is not None and stop.is_set()

    def send(piece: str) -> None:
        for part in re.findall(r"\r\n|\n|\t|[^\r\n\t]+", piece):
            if part in ("\r\n", "\n"):
                press("shift+enter")  # a new line; plain Enter would send in most chat apps
            elif part == "\t":
                press("tab")
            else:
                _keys.type_text(part)

    def let_them_talk(done: int) -> int:
        """Wait while they talk. If the app saw the talk key, it may have taken the last letters for shortcuts: return
        how many of the first `done` letters are really there."""
        seen = key_shown()
        while (hold_on() or key_shown()) and not stopped():
            seen = seen or key_shown()
            time.sleep(0.02)
        if not (seen and done) or stopped():
            return done
        field, last = focused_text(), None
        while field != last:  # the app may still be taking letters in
            time.sleep(0.1)
            field, last = focused_text(), field
        there = arrived(text[:done], field)
        if there is None:
            raise DesktopError("they pressed the talk key during typing and the field cannot be read: look at the "
                               "screenshot for what is missing at the end, and type only that")
        return there

    at = 0
    while True:
        at = let_them_talk(at)
        if stopped():
            return
        if user32.GetForegroundWindow() != front:
            raise DesktopError("another window came to the front, so I stopped typing")
        if at < len(text):
            piece = re.match(r"\r\n|\n|\t|[^\r\n\t]{1,24}|.", text[at:], re.DOTALL).group()
            send(piece)
            at += len(piece)
            time.sleep(0.004)
            continue
        if not key_shown():
            return


def arrived(typed: str, field: str) -> int | None:
    """How many letters of `typed` the field holds, counted from the start; None if that cannot be told."""
    def plain(t: str) -> str:
        return t.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")

    if not field:
        return None
    field = plain(field)
    for count in range(len(typed), max(len(typed) - 60, 0), -1):
        if plain(typed[:count])[-200:] in field:
            return count
    return None


# Inside windows, through UI Automation. COM wants one thread, so everything goes through this one.


def _start_uia() -> None:
    import comtypes

    try:
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    except OSError:
        pass
    import uiautomation

    uiautomation.SetGlobalSearchTimeout(0.5)


uia_thread = ThreadPoolExecutor(1, thread_name_prefix="uia", initializer=_start_uia)
text_thread = ThreadPoolExecutor(1, thread_name_prefix="uia-text", initializer=_start_uia)
"""Long texts are read here, so that a slow app never holds up a check before a click."""


def _on_uia(call: Callable[..., T], *args: Any, timeout: float = 3.0, thread: ThreadPoolExecutor = uia_thread) -> T:
    return thread.submit(call, *args).result(timeout)


def volume(level: int | None = None, change: int | None = None, mute: bool | None = None) -> tuple[int, bool]:
    from . import sound

    try:
        return _on_uia(sound.adjust, level, change, mute)
    except Exception as error:
        raise DesktopError("Windows would not change the volume") from error


def _to_element(control: Any) -> Element | None:
    r = control.BoundingRectangle
    if r.width() <= 0 or r.height() <= 0:
        return None
    kind = control.ControlTypeName.removesuffix("Control")
    password = False
    if kind == "Edit":
        import uiautomation as auto

        password = bool(control.GetPropertyValue(auto.PropertyId.IsPasswordProperty))
    state = ""
    if kind in ("Button", "CheckBox"):
        import uiautomation as auto

        switch = control.GetPattern(auto.PatternId.TogglePattern)
        state = {0: "off", 1: "on"}.get(switch.ToggleState, "") if switch else ""
    return Element(kind, (control.Name or "").strip(), (r.left, r.top, r.right, r.bottom), password, state)


def _element_at(x: int, y: int) -> Element | None:
    import uiautomation as auto

    control = auto.ControlFromPoint(x, y)
    first: Element | None = None
    # A click lands on the text inside a link or a list row; what matters is the row.
    for _ in range(5):
        if control is None or control.ProcessId == os.getpid():
            break
        element = _to_element(control)
        if element is not None:
            first = first or element
            if element.kind in _OPENABLE:
                return element
        control = control.GetParentControl()
    return first


def element_at(x: int, y: int) -> Element | None:
    try:
        return _on_uia(_element_at, x, y)
    except Exception:  # apps answer UI Automation with every kind of COM error; pointing still works
        return None


def _focused() -> Element | None:
    import uiautomation as auto

    control = auto.GetFocusedControl()
    return _to_element(control) if control else None


def focused_element() -> Element | None:
    try:
        return _on_uia(_focused)
    except Exception:
        return None


def _focused_text() -> str:
    import uiautomation as auto

    control = auto.GetFocusedControl()
    if control is None or control.GetPropertyValue(auto.PropertyId.IsPasswordProperty):
        return ""
    value = control.GetPattern(auto.PatternId.ValuePattern)
    if value and value.Value:
        return value.Value
    text = control.GetPattern(auto.PatternId.TextPattern)
    return text.DocumentRange.GetText(4000) if text else ""


def focused_text() -> str:
    """What the field with the caret holds now, so that typing can be checked."""
    try:
        return _on_uia(_focused_text)
    except Exception:
        return ""


_PRESSABLE = _OPENABLE | {"Edit", "CheckBox", "RadioButton", "ComboBox", "Slider", "Spinner"}


def words_of(text: str) -> set[str]:
    return set(re.findall(r"[\w\u0900-\u0dff\u200c\u200d]+", text.casefold()))  # with Indian vowel signs


def _pressables(window: int, x: int, y: int, reach: int) -> list[tuple[int, Element]]:
    """(how far from there, thing), nearest first"""
    import uiautomation as auto
    from uiautomation.uiautomation import _AutomationClient

    client = _AutomationClient.instance().IUIAutomation
    request = client.CreateCacheRequest()
    for wanted in (auto.PropertyId.NameProperty, auto.PropertyId.ControlTypeProperty,
                   auto.PropertyId.BoundingRectangleProperty, auto.PropertyId.IsOffscreenProperty):
        request.AddProperty(wanted)
    kinds = [number for number, name in auto.ControlTypeNames.items() if name.removesuffix("Control") in _PRESSABLE]
    pressable = client.CreatePropertyCondition(auto.PropertyId.ControlTypeProperty, kinds[0])
    for number in kinds[1:]:
        pressable = client.CreateOrCondition(
            pressable, client.CreatePropertyCondition(auto.PropertyId.ControlTypeProperty, number)
        )
    found = client.ElementFromHandle(window).FindAllBuildCache(4, pressable, request)
    things: list[tuple[int, Element]] = []
    for i in range(min(found.Length, 3000)):
        item = found.GetElement(i)
        r = item.CachedBoundingRectangle
        name = (item.CachedName or "").strip()
        if not name or item.CachedIsOffscreen or r.right <= r.left or r.bottom <= r.top:
            continue
        away = max(r.left - x, x - r.right, 0) + max(r.top - y, y - r.bottom, 0)
        if away <= reach:
            kind = auto.ControlTypeNames.get(item.CachedControlType, "").removesuffix("Control")
            things.append((away, Element(kind, name, (r.left, r.top, r.right, r.bottom))))
    return sorted(things, key=lambda t: t[0])


def pressables(window: int, x: int, y: int, reach: int = 300) -> list[tuple[int, Element]]:
    try:
        return _on_uia(_pressables, window, x, y, reach)
    except Exception:
        return []


def named(things: list[tuple[int, Element]], what: str) -> Element | None:
    """The one the model meant: Windows knows where things are, a model only roughly. "The report file" is
    "report", never "budget"."""
    asked = words_of(what)
    best: tuple[tuple[int, int, int], Element] | None = None
    for away, thing in things:
        name = words_of(thing.name)
        shared = len(name & asked)
        if not shared or not (name <= asked or asked <= name):
            continue
        rank = shared, -len(name ^ asked), -away
        if best is None or rank > best[0]:
            best = rank, thing
    return best[1] if best else None


def find_named(window: int, what: str, x: int, y: int, reach: int = 300) -> Element | None:
    return named(pressables(window, x, y, reach), what)


def _window_text(window: int, limit: int, seconds: float) -> str:
    import uiautomation as auto

    root = auto.ControlFromHandle(window)
    if root is None:
        return ""
    deadline = time.monotonic() + seconds
    lines: list[str] = []
    size = 0
    for control, _ in auto.WalkControl(root, maxDepth=25):
        if time.monotonic() > deadline or size > limit:
            break
        kind = control.ControlTypeName.removesuffix("Control")
        parts = [(control.Name or "").strip()]
        if kind == "Edit" and not control.GetPropertyValue(auto.PropertyId.IsPasswordProperty):
            value = control.GetPattern(auto.PatternId.ValuePattern)
            parts.append((value.Value or "").strip() if value else "")
        text = " = ".join(p for p in parts if p)
        if text and (not lines or not lines[-1].endswith(text)):
            line = text if kind == "Text" else f"[{kind}] {text}"
            lines.append(line)
            size += len(line)
    return "\n".join(lines)[:limit]


def _found(window: int, kind: int) -> list[Any]:
    import uiautomation as auto
    from uiautomation.uiautomation import _AutomationClient

    client = _AutomationClient.instance().IUIAutomation
    found = client.ElementFromHandle(window).FindAll(
        4, client.CreatePropertyCondition(auto.PropertyId.ControlTypeProperty, kind))
    return [auto.Control.CreateControlFromElement(found.GetElement(i)) for i in range(found.Length)]


def _document(window: int) -> Any | None:
    """The page itself. Browsers also have small documents of their own, and pages have frames: the largest is meant."""
    import uiautomation as auto

    def size(document: Any) -> int:
        r = document.BoundingRectangle
        return max(r.width(), 0) * max(r.height(), 0)

    return max((d for d in _found(window, auto.ControlType.DocumentControl) if not d.IsOffscreen), key=size, default=None)


def _page_text(window: int, limit: int) -> str:
    """All of a web page or document at once, what is scrolled away included."""
    import uiautomation as auto

    document = _document(window)
    if document is None:
        return ""
    pattern = document.GetPattern(auto.PatternId.TextPattern)
    return re.sub(r"\s*\n\s*", "\n", pattern.DocumentRange.GetText(limit)).strip() if pattern else ""


PAGE = 6000


def whole_text(window: int, patience: float = 6.0) -> str | None:
    """All the text in the window; None if it took longer than `patience`."""
    ends = time.monotonic() + patience
    whole = ""
    try:
        whole = _on_uia(_page_text, window, 200_000, timeout=patience, thread=text_thread)
        if len(whole) < 200:  # not a page: what its controls say
            left = max(ends - time.monotonic(), 0.2)
            whole = _on_uia(_window_text, window, 5 * PAGE, min(left * 0.7, 2.5), timeout=left, thread=text_thread) or whole
    except TimeoutError:
        return None
    except Exception:
        pass
    return whole


def read_page(window: int, page: int = 1, patience: float = 6.0) -> tuple[str, int]:
    """(that part of the text in the window, how many parts there are); 0 parts if it took longer than `patience`."""
    whole = whole_text(window, patience)
    if whole is None:
        return "", 0
    parts = max(-(-len(whole) // PAGE), 1)
    page = min(max(page, 1), parts)
    return whole[(page - 1) * PAGE : page * PAGE], parts


def window_text(window: int, limit: int = 5000, seconds: float = 1.2) -> str:
    try:
        return _on_uia(_window_text, window, limit, seconds, timeout=seconds + 3)
    except Exception:
        return ""


# Showing a place on a page


def _bare(text: str) -> str:
    return re.sub(r"[\s\u200b-\u200f\ufeff\u00ad]+", "", text).casefold()


def _pieces(document: Any) -> list[tuple[str, Any]]:
    """Every piece of text in a page, in order. The browsers' own search for a text returns a wrong place in long pages."""
    import uiautomation as auto
    from uiautomation.uiautomation import _AutomationClient

    client = _AutomationClient.instance().IUIAutomation
    request = client.CreateCacheRequest()
    request.AddProperty(auto.PropertyId.NameProperty)
    request.TreeFilter = client.RawViewCondition  # the usual view leaves out the words inside links and buttons
    found = document.Element.FindAllBuildCache(
        4, client.CreatePropertyCondition(auto.PropertyId.ControlTypeProperty, auto.ControlType.TextControl), request)
    return [(_bare(piece.CachedName or ""), piece) for piece in (found.GetElement(i) for i in range(found.Length))]


def _place_of(document: Any, text: str) -> list[Any]:
    """The pieces that text stands in, wherever it was first seen in a visible size. A long beginning of it will do: the
    rest may have been read from something that is no text."""
    import uiautomation as auto

    pieces = _pieces(document)
    whole = "".join(bare for bare, _ in pieces)
    starts = [0]
    for bare, _ in pieces:
        starts.append(starts[-1] + len(bare))
    words = text.split()
    lines = sorted(text.splitlines(), key=len, reverse=True)
    for wanted in dict.fromkeys(map(_bare, [text, *lines[:2], *(" ".join(words[:n]) for n in (12, 8, 5) if len(words) > n)])):
        if len(wanted) < 3:
            continue
        at = -1
        for _ in range(40):
            if (at := whole.find(wanted, at + 1)) < 0:
                break
            first, last = bisect_right(starts, at) - 1, bisect_left(starts, at + len(wanted))
            place = [auto.Control.CreateControlFromElement(piece) for bare, piece in pieces[first:last] if bare]
            r = place[0].BoundingRectangle
            if r.width() > 3 and r.height() > 3:  # texts for screen readers have no size
                return place
    return []


def _around(place: list[Any], page: Rect) -> Rect | None:
    """Where the text is on the screen now, with the row or card it stands in."""
    lines = [r for r in (piece.BoundingRectangle for piece in place) if r.width() > 3 and r.height() > 3]
    if not lines:
        return None
    box = (min(r.left for r in lines), min(r.top for r in lines), max(r.right for r in lines), max(r.bottom for r in lines))
    control = place[0].GetParentControl()
    for _ in range(8):
        if control is None:
            break
        r = control.BoundingRectangle
        if r.height() > 0.4 * (page[3] - page[1]):
            break
        if r.left <= box[0] and r.top <= box[1] and r.right >= box[2] and r.bottom >= box[3]:
            box = (r.left, r.top, r.right, r.bottom)
        control = control.GetParentControl()
    return box


def _show_text(window: int, text: str) -> Rect:
    import uiautomation as auto

    document = _document(window)
    place = _place_of(document, text) if document is not None else []
    if not place:
        raise DesktopError("that text is not on the page as given; copy a few words exactly as read_window gave them")
    r = document.BoundingRectangle
    page = (r.left, r.top, r.right, r.bottom)
    high = max(page[3] - page[1], 1)

    def settled() -> Rect | None:
        before: Rect | None = None
        for _ in range(14):  # pages may glide
            time.sleep(0.12)
            now = _around(place, page)
            if now is not None and now == before:
                break
            before = now
        return before

    def off(box: Rect | None) -> bool:
        return box is None or box[1] < page[1] + 0.1 * high or box[3] > page[3] - 0.1 * high

    box = _around(place, page)
    if off(box):
        scroller = place[0].GetPattern(auto.PatternId.ScrollItemPattern)
        if scroller is not None:
            scroller.ScrollIntoView(0)
            box = settled()
        # Still at an edge, where it may lie under a header of the page: turn the wheel for the rest.
        if box is not None and off(box) and (far := (box[1] + box[3]) / 2 - (page[1] + 0.45 * high)):
            try:
                x = min(max((box[0] + box[2]) // 2, page[0] + 20), page[2] - 20)
                scroll(x, round(page[1] + 0.5 * high), min(max(round(far / 100), -20), 20))
                box = settled()
            except (DesktopError, win.InputError):
                pass
    if box is None or box[3] <= page[1] + 5 or box[1] >= page[3] - 5:
        raise DesktopError("found it on the page, but it could not be scrolled into view")
    return max(box[0], page[0]), max(box[1], page[1]), min(box[2], page[2]), min(box[3], page[3])


def show_text(window: int, text: str) -> Rect:
    """Scroll to that text in a page or document; returns where it is on the screen then."""
    if not in_front(window):
        activate(window)
    try:
        return _on_uia(_show_text, window, text, timeout=8, thread=text_thread)
    except (DesktopError, win.InputError):
        raise
    except Exception as error:
        raise DesktopError("this window does not let its text be found") from error


# Web pages


def _page_now(window: int) -> tuple[str, str, str]:
    """(address, title, text) of the page in front in a browser window"""
    import uiautomation as auto

    document = _document(window)
    if document is None:
        return "", "", ""
    value = document.GetPattern(auto.PatternId.ValuePattern)
    return (value.Value or "" if value else ""), (document.Name or "").strip(), _page_text(window, 200_000)


def page_now(window: int, timeout: float = 5.0) -> tuple[str, str, str]:
    try:
        return _on_uia(_page_now, window, timeout=timeout, thread=text_thread)
    except Exception:
        return "", "", ""


def _page_links(window: int) -> list[tuple[str, str]]:
    import uiautomation as auto
    from uiautomation.uiautomation import _AutomationClient

    document = _document(window)
    if document is None:
        return []
    client, wanted = _AutomationClient.instance().IUIAutomation, auto.PropertyId
    request = client.CreateCacheRequest()
    request.AddProperty(wanted.NameProperty)
    request.AddProperty(wanted.ValueValueProperty)
    found = document.Element.FindAllBuildCache(
        4, client.CreatePropertyCondition(wanted.ControlTypeProperty, auto.ControlType.HyperlinkControl), request)
    links: dict[str, str] = {}
    for i in range(found.Length):
        link = found.GetElement(i)
        name, address = " ".join((link.CachedName or "").split()), str(link.GetCachedPropertyValue(wanted.ValueValueProperty) or "")
        if address.startswith("http") and len(address) <= 220 and len(name) > len(links.get(address, "")):
            links[address] = name
    return [(name, address) for address, name in links.items()]


def links(window: int, here: str) -> list[tuple[str, str]]:
    """(words, address) of the links on the page in front: those that lead to other sites first, then the ones that say most."""
    try:
        found = _on_uia(_page_links, window, timeout=4, thread=text_thread)
    except Exception:
        return []
    host = urlsplit(here).hostname
    return sorted(found, key=lambda link: (urlsplit(link[1]).hostname == host, -min(len(link[0]), 60)))


def is_browser(window: int) -> bool:
    return app_of(window).lower() in _BROWSERS | {"firefox"}


def open_page(address: str, window: int | None, patience: float = 9.0) -> tuple[int, str, str, str]:
    """Open a web address in a new tab and wait until it can be read: (window, address, title, text)."""
    parts = urlsplit(address)
    if parts.scheme not in ("http", "https") or not parts.hostname or re.search(r"\s", address):
        raise DesktopError(f"not a web address: {address[:80]!r}")
    before = ""

    def old(now: str) -> bool:
        """Still the page that was there before, and not because the same one was asked for."""
        return now == before and address.rstrip("/") != before.rstrip("/")

    if window is not None:
        activate(window)  # a browser opens it in the window used last
        before = page_now(window, 2)[0]
        subprocess.Popen([program_of(window), address])
    else:
        os.startfile(address)
    began, last = time.monotonic(), -1
    place, now, title, text = window or 0, "", "", ""
    while time.monotonic() - began < patience:
        time.sleep(0.35)
        front = user32.GetForegroundWindow()
        if front and is_browser(front):
            place = front
        if not place:
            continue
        now, title, text = page_now(place)
        if not now.startswith("http") or old(now) or now == before and time.monotonic() - began < 3:
            last = -1
            continue
        if len(text) >= 200 and abs(len(text) - last) <= len(text) * 0.02:
            break
        last = len(text)
    if not now.startswith("http") or old(now):
        raise DesktopError(f"{parts.hostname} did not open")
    return place, now, title, text


def open_more(addresses: list[str], window: int, patience: float = 9.0) -> list[tuple[str, str, str, list[tuple[str, str]]]]:
    """Several web pages in new tabs, all loading at the same time: (address, title, text, links) of each, in that order.
    The first is in front afterwards."""
    for address in addresses:
        parts = urlsplit(address)
        if parts.scheme not in ("http", "https") or not parts.hostname or re.search(r"\s", address):
            raise DesktopError(f"not a web address: {address[:80]!r}")
    activate(window)
    program, before = program_of(window), page_now(window, 2)[0]
    for address in addresses:
        subprocess.Popen([program, address])
        time.sleep(0.3)  # so that they stand in this order
    began, found = time.monotonic(), []
    for number in range(len(addresses)):  # from the last, which is in front, back to the first
        last, page = -1, ("", "", "")
        while time.monotonic() - began < patience + 2 * number:
            page = page_now(window)
            if page[0].startswith("http") and page[0] != before:
                if len(page[2]) >= 200 and abs(len(page[2]) - last) <= len(page[2]) * 0.02:
                    break
                last = len(page[2])
            time.sleep(0.3)
        good = page[0].startswith("http") and page[0] != before
        found.append((*page, links(window, page[0])) if good else ("", "", "", []))
        before = page[0]
        if number < len(addresses) - 1:
            press("ctrl+shift+tab")
            time.sleep(0.25)
    return found[::-1]


def show_tab(window: int, title: str) -> None:
    """Bring a tab opened before to the front."""
    import uiautomation as auto

    def tab() -> Rect | None:
        for item in _found(window, auto.ControlType.TabItemControl):
            if title and (item.Name or "").strip().startswith(title[:60]):
                r = item.BoundingRectangle
                return r.left, r.top, r.right, r.bottom
        return None

    if not in_front(window):
        activate(window)
    if title and title_of(window).startswith(title[:60]):
        return
    try:
        place = _on_uia(tab)
    except Exception:
        place = None
    if place is None:
        raise DesktopError(f"the tab {title[:60]!r} is not there any more")
    click((place[0] + place[2]) // 2, (place[1] + place[3]) // 2)
    left, top, _, bottom = rect_of(window)
    try:
        _check(_keys.refuses_point(left + 24, (top + bottom) // 2))
        _keys.move(left + 24, (top + bottom) // 2, None)  # left on the tab, the mouse brings up a card over the page
    except (DesktopError, win.InputError):
        pass
    time.sleep(0.3)


# Opening


def open_target(target: Target) -> str:
    """Open what was pointed at: a file or icon, a link or tab, else bring the window forward."""
    if target.shell and not target.openable:
        raise DesktopError("there is nothing to open there")
    if not target.openable:
        activate(target.window)
        return f"opened {target.label}"
    assert target.element is not None
    if not target.shell:
        activate(target.window)
    left, top, right, bottom = target.element.rect
    inside = left <= target.x < right and top <= target.y < bottom
    x, y = (target.x, target.y) if inside else ((left + right) // 2, (top + bottom) // 2)
    is_file = target.element.kind in ("ListItem", "DataItem") and (
        class_of(target.window) in ("Progman", "WorkerW", "CabinetWClass")
    )
    click(x, y, count=2 if is_file else 1)
    return f"opened {target.label}"


_START_MENUS = [
    Path(os.environ.get("ProgramData", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu\Programs",
    Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
]
_BUILT_IN = {
    "notepad": "notepad.exe", "calculator": "calc.exe", "calc": "calc.exe", "paint": "mspaint.exe",
    "explorer": "explorer.exe", "files": "explorer.exe", "settings": "ms-settings:",
}


def _last_used() -> dict[str, int]:
    """When each Start menu entry was last opened, from Windows' own count."""
    import codecs
    import winreg

    path = r"Software\Microsoft\Windows\CurrentVersion\Explorer\UserAssist\{F4E57C4B-2036-45F0-A9AB-443BCFE33D9F}\Count"
    used: dict[str, int] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            for i in range(winreg.QueryInfoKey(key)[1]):
                name, value, _ = winreg.EnumValue(key, i)
                if isinstance(value, bytes) and len(value) >= 68:
                    stem = Path(codecs.decode(name, "rot13").replace("\\", "/")).stem
                    used[stem] = max(used.get(stem, 0), int.from_bytes(value[60:68], "little"))
    except OSError:
        pass
    return used


_NOT_AN_APP = re.compile(r"uninstall|help|manual|docs|guide|notes|web ?site|forum|what is new|offer", re.IGNORECASE)


@lru_cache(1)
def _links() -> dict[str, Path]:
    """Start menu entries by name, the ones used lately first."""
    links = {p.stem.strip(): p for menu in _START_MENUS if menu.is_dir() for p in menu.rglob("*.lnk")
             if not _NOT_AN_APP.search(p.stem)}
    used = _last_used()
    return dict(sorted(links.items(), key=lambda item: (-used.get(item[0], 0), item[0].lower())))


def apps() -> list[str]:
    return [*_links(), "Calculator", "Settings", "Paint", "Notepad"]


_SOUNDS = [("tion", "S"), ("dge|ge|gi|j", "DS"), ("ch|sh|ce|ci|[szx]", "S"), ("[ckqg]", "K"), ("ph|f", "F"), ("[vw]", "V"),
           ("b", "B"), ("p", "P"), ("d", "D"), ("t", "T"), ("[mn]", "N"), ("l", "L"), ("r", "R"), ("[aeiouyh]+", "a")]


def _sound(word: str) -> str:
    """Roughly how a word sounds: "edge" and "ads" come out the same."""
    code, rest = "", word.casefold()
    while rest:
        for pattern, sound in _SOUNDS:
            if found := re.match(pattern, rest):
                code += sound
                rest = rest[found.end():]
                break
        else:
            code, rest = code + rest[0], rest[1:]
    return code[0] + code[1:].replace("a", "") if code else ""


def sounds_like(said: str) -> list[tuple[str, str]]:
    """(word they are said to have said, app name it sounds like), for words that are no app's name themselves."""
    names: dict[str, str] = {}
    for name in apps()[:40]:
        for word in name.split():
            if word.isalpha() and word.isascii() and len(word) > 3:
                names.setdefault(word, name)
    known = {w.casefold() for w in names}
    pairs = []
    for word in dict.fromkeys(re.findall(r"[A-Za-z]{3,}", said)):
        if word.casefold() in known:
            continue
        code = _sound(word)
        for other, name in names.items():
            if len(code) >= 2 and _sound(other) == code and abs(len(word) - len(other)) <= 2:
                pairs.append((word, name))
    return pairs[:4]


def _start(what: str | Path, name: str) -> str:
    """Start it and wait for its window: the model must not look before there is something to see."""
    front = user32.GetForegroundWindow()
    os.startfile(what)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        time.sleep(0.05)
        now = user32.GetForegroundWindow()
        if now and now != front and title_of(now):
            time.sleep(0.4)
            return f"started {name}; its window is in front"
    return f"started {name}, but no window has come up yet: wait, do not start it again"


_private: dict[int, bool] = {}
"""A window is private or not for its whole life."""


def _is_private(window: int) -> bool:
    import uiautomation as auto

    root = auto.ControlFromHandle(window).PaneControl(searchDepth=6, ClassName="BrowserRootView")
    if not root.Exists(0.4, 0.1):
        return False
    # Chrome's title hides it, but this name says "YouTube - Google Chrome (Incognito)", in the language of Windows.
    mark = re.search(r"\(([^()]+)\)$", (root.Name or "").strip())
    return bool(mark) and not title_of(window).strip().endswith(mark.group())


def is_private(window: int) -> bool:
    """Whether this is an incognito or InPrivate browser window."""
    if window not in _private:
        if class_of(window) != "Chrome_WidgetWin_1" or app_of(window).lower() not in _BROWSERS:
            return False
        try:
            _private[window] = _on_uia(_is_private, window)
        except Exception:
            return False  # could not tell now; look again next time
    return _private[window]


_BROWSERS = {"chrome", "msedge", "brave", "vivaldi", "opera"}


def open_app(name: str, new: bool = False) -> str:
    """A running window of that name first, unless `new`, then the Start menu. Never runs an arbitrary command."""
    wanted = " ".join(name.lower().split())
    if not wanted:
        raise DesktopError("no app name")
    if not new:
        word = re.compile(rf"\b{re.escape(wanted)}\b")
        # Apps put their own name last in the title; anywhere else it may be the subject of a document.
        ends = [w for w in list_windows() if wanted == w.app.lower() or word.search(w.title.lower()[-len(wanted) - 12 :])]
        for window in ends + [w for w in list_windows() if word.search(w.title.lower())]:
            if is_private(window.window):
                continue  # never land in incognito by itself; starting the app gives a normal window
            activate(window.window)
            return f"switched to {window.label}"
    if wanted in _BUILT_IN:
        return _start(_BUILT_IN[wanted], name)
    asked = words_of(name)
    matches = [(stem, link) for stem, link in _links().items() if asked <= words_of(stem) or wanted in stem.lower()]
    if matches:
        stem, link = min(matches, key=lambda m: (m[0].lower() != wanted, len(m[0])))
        return _start(link, stem)
    raise DesktopError(f"there is no app called {name}; if it is a website, open a browser and go there")


# Screenshots


def _as_url(image, quality: int = 72) -> str:
    out = io.BytesIO()
    image.save(out, "JPEG", quality=quality)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()


@contextmanager
def _own_layers_hidden() -> Iterator[None]:
    for layer in own_layers:
        user32.SetWindowDisplayAffinity(layer, 0x11)
    try:
        yield
    finally:
        for layer in own_layers:
            user32.SetWindowDisplayAffinity(layer, 0)


def snapshot():
    """The main display's pixels, to compare with later."""
    import mss
    import numpy as np

    with _own_layers_hidden(), mss.MSS() as grabber:
        shot = grabber.grab(grabber.monitors[1])
        return np.frombuffer(shot.bgra, np.uint8).reshape(shot.height, shot.width, 4)


def differs(before, now, besides: list[Rect]) -> bool:
    """Whether anything changed, other than in these places: a pressed button lights up whether it worked or not."""
    if before.shape != now.shape:
        return True
    changed = (before != now).any(axis=2)
    for left, top, right, bottom in besides:
        changed[max(top - 12, 0) : bottom + 12, max(left - 12, 0) : right + 12] = False
    return int(changed.sum()) > 120  # a blinking caret is less


def settle(least: float = 0.25, most: float = 1.5) -> None:
    """Wait until the screen stops changing, so the next picture shows the result and not the way there."""
    import mss

    ends = time.monotonic() + most
    time.sleep(least)
    with mss.MSS() as grabber:
        before = None
        while time.monotonic() < ends:
            now = grabber.grab(grabber.monitors[1]).raw[::997]
            if now == before:
                return
            before = now
            time.sleep(0.12)


def screenshot(
    x: int, y: int, longest: int = 1280, boxes: list[tuple[Rect, str]] = [], closer: list[Rect] = [],
) -> tuple[str, Rect, list[str]]:
    """The display holding (x, y) as a JPEG data URL with `boxes` drawn on it, that display's area, and each
    `closer` area in full sharpness, without boxes."""
    import mss
    from PIL import Image, ImageDraw

    with _own_layers_hidden(), mss.MSS() as grabber:
        displays = grabber.monitors[1:]
        display = next(
            (m for m in displays
             if m["left"] <= x < m["left"] + m["width"] and m["top"] <= y < m["top"] + m["height"]),
            displays[0],
        )
        shot = grabber.grab(display)
    image = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    left, top = display["left"], display["top"]
    sharp = [_as_url(image.crop((a - left, b - top, c - left, d - top)), 78) for a, b, c, d in closer]
    image.thumbnail((longest, longest))
    scale = image.width / display["width"]
    draw = ImageDraw.Draw(image)
    for rect, color in boxes:
        draw.rectangle([round((v - o) * scale) for v, o in zip(rect, (left, top, left + 1, top + 1))], outline=color, width=3)
    area = (
        display["left"], display["top"], display["left"] + display["width"], display["top"] + display["height"]
    )
    return _as_url(image), area, sharp
