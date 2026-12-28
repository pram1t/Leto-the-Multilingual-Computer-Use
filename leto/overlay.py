"""What the person sees: what they pointed or looked at, and one line of status."""
from __future__ import annotations

import ctypes
import logging
import queue
import time
import tkinter as tk
from collections.abc import Callable

from . import desktop
from .moments import Word

log = logging.getLogger(__name__)
_KEY = "#010203"  # drawn as see-through
_PAPER, _INK, _DIM = "#14110d", "#fff4e0", "#a8977c"
_PLACES = ("#ff7a1a", "#19c2a8", "#f2c14e", "#7aa8ff")
_MOOD = {
    "idle": _DIM, "listening": "#ff7a1a", "thinking": "#f2c14e", "acting": "#19c2a8", "asking": "#f2c14e",
    "done": "#19c2a8", "error": "#ff4d4d",
}
_FONT = ("Bahnschrift SemiBold", 13)
_POLL_MS = 16


class Overlay:
    """All drawing happens on the thread that calls `run`; the public methods only queue it."""

    def __init__(self, recordable: bool, on_typed: Callable[[list[Word]], None], hover: Callable) -> None:
        self._calls: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._on_typed = on_typed
        self._hover = hover
        self._listening = False
        self._hide_at = 0.0
        self._root = root = tk.Tk()
        root.withdraw()
        self._left, self._top, width, height = desktop.win.virtual_screen()
        self._screen = (root.winfo_screenwidth(), root.winfo_screenheight())
        self._layer = layer = tk.Toplevel(root, background=_KEY)
        layer.withdraw()
        layer.overrideredirect(True)
        layer.geometry(f"{width}x{height}+{self._left}+{self._top}")
        layer.attributes("-transparentcolor", _KEY)
        layer.attributes("-topmost", True)
        self._canvas = tk.Canvas(layer, background=_KEY, highlightthickness=0)
        self._canvas.pack(fill="both", expand=True)
        layer.update_idletasks()
        handle = int(layer.wm_frame(), 16)
        desktop.win.make_overlay(handle)
        if recordable:
            desktop.user32.SetWindowDisplayAffinity(handle, 0)
            desktop.own_layers.append(handle)
        layer.deiconify()
        self._box: tk.Toplevel | None = None

    # From any thread

    def outline(self, shape: desktop.Rect, label: str, number: int) -> None:
        self._calls.put(lambda: self._outline(shape, label, _PLACES[number % len(_PLACES)], "target"))

    def zones(self, zones) -> None:
        """What the eyes were on, as the agent is told it."""
        def draw() -> None:
            self._canvas.delete("target")
            for rect, color in ((zones.yellow, "#ffc814"), (zones.orange, "#ff7a1a"), (zones.red, "#ff2d2d")):
                self._outline(rect, "", color, "target")

        self._calls.put(draw)

    def clear(self) -> None:
        self._calls.put(lambda: self._canvas.delete("target"))

    def status(self, text: str, mood: str = "idle") -> None:
        if mood == "error":
            log.warning("shown: %s", text)
        self._calls.put(lambda: self._status(text, mood))

    def listening(self, on: bool) -> None:
        def change() -> None:
            self._listening = on
            self._canvas.delete("hover")

        self._calls.put(change)

    def ask_text(self) -> None:
        self._calls.put(self._open_box)

    def with_root(self, call: Callable[[tk.Tk], None]) -> None:
        """Run something that needs Tk on the drawing thread, then keep the outlines on top of it."""
        self._calls.put(lambda: (call(self._root), self._layer.lift()))

    def quit(self) -> None:
        self._calls.put(self._root.destroy)

    # On the drawing thread

    def run(self) -> None:
        self._root.after(_POLL_MS, self._tick)
        self._root.mainloop()

    def _tick(self) -> None:
        while True:
            try:
                call = self._calls.get_nowait()
            except queue.Empty:
                break
            call()
            try:
                self._root.winfo_exists()
            except tk.TclError:
                return  # quit
        if self._listening:
            self._canvas.delete("hover")
            sample = self._hover()
            if sample and sample.window and desktop.exists(sample.window):
                if desktop.class_of(sample.window) not in desktop._SHELL:
                    self._outline(desktop.rect_of(sample.window), "", _PLACES[0], "hover")
        if self._hide_at and time.monotonic() > self._hide_at:
            self._hide_at = 0.0
            self._canvas.delete("status")
        self._root.after(_POLL_MS, self._tick)

    def _outline(self, shape: desktop.Rect, label: str, color: str, tag: str) -> None:
        left, top, right, bottom = shape
        width, height = self._canvas.winfo_width(), self._canvas.winfo_height()
        left, right = max(left - self._left, 3), min(right - self._left, width - 3)
        top, bottom = max(top - self._top, 3), min(bottom - self._top, height - 3)
        arm = max(10, min(46, (right - left) // 3, (bottom - top) // 3))
        draw = self._canvas
        draw.create_rectangle(left, top, right, bottom, outline=color, width=1, tags=tag)
        for x, y, dx, dy in (
            (left, top, arm, arm), (right, top, -arm, arm), (left, bottom, arm, -arm), (right, bottom, -arm, -arm)
        ):
            draw.create_line(x + dx, y, x, y, x, y + dy, fill=color, width=6, tags=tag, joinstyle="miter")
        if label:
            text = draw.create_text(left + 14, top + 12, text=label, fill=_PAPER, font=_FONT, anchor="nw", tags=tag)
            a, b, c, d = draw.bbox(text)
            back = draw.create_rectangle(a - 10, b - 6, c + 10, d + 6, fill=color, outline="", tags=tag)
            draw.tag_lower(back, text)

    def _status(self, text: str, mood: str) -> None:
        draw = self._canvas
        draw.delete("status")
        color = _MOOD[mood]
        x = self._screen[0] // 2 - self._left
        y = self._screen[1] - 110 - self._top
        line = draw.create_text(
            x, y, text=text, fill=_INK, font=_FONT, width=760, justify="left", anchor="s", tags="status"
        )
        a, b, c, d = draw.bbox(line)
        back = draw.create_rectangle(a - 30, b - 14, c + 20, d + 14, fill=_PAPER, outline="", tags="status")
        bar = draw.create_rectangle(a - 30, b - 14, a - 22, d + 14, fill=color, outline="", tags="status")
        draw.tag_lower(bar, line)
        draw.tag_lower(back, bar)
        self._hide_at = time.monotonic() + 3 + len(text) / 18 if mood in ("done", "error", "idle") else 0.0
        if mood == "asking":
            self._hide_at = time.monotonic() + 45

    # Typing instead of talking: each word is timed by when it was begun, so pointing works the same way.

    def _open_box(self) -> None:
        if self._box is not None:
            self._close_box()
            return
        keys = desktop.win.WindowsInput()
        keys.remember_focus()
        self._box = box = tk.Toplevel(self._root, background=_PLACES[0])
        box.overrideredirect(True)
        box.attributes("-topmost", True)
        width = 620
        box.geometry(f"{width}x52+{(self._screen[0] - width) // 2}+{self._screen[1] - 190}")
        entry = tk.Entry(
            box, font=("Bahnschrift", 16), background=_PAPER, foreground=_INK, insertbackground=_INK, relief="flat"
        )
        entry.pack(fill="both", expand=True, padx=(8, 0))
        begun: list[float] = []

        def changed(_: object) -> None:
            count = len(entry.get().split())
            now = time.monotonic()
            del begun[count:]
            begun.extend([now] * (count - len(begun)))

        def submit(_: object) -> None:
            tokens = entry.get().split()
            begun.extend([time.monotonic()] * (len(tokens) - len(begun)))
            words = [Word(t, at, at + 0.2) for t, at in zip(tokens, begun)]
            self._close_box()
            keys.restore_focus()
            if words:
                self._on_typed(words)

        def leave(_: object) -> None:
            self._close_box()
            keys.restore_focus()

        entry.bind("<KeyRelease>", changed)
        entry.bind("<Return>", submit)
        entry.bind("<Escape>", leave)
        box.update_idletasks()
        ctypes.windll.user32.SetForegroundWindow(ctypes.c_void_p(int(box.wm_frame(), 16)))
        entry.focus_force()

    def _close_box(self) -> None:
        if self._box is not None:
            self._box.destroy()
            self._box = None
