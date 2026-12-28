"""What the person sees: what they pointed or looked at, and one line of status."""
from __future__ import annotations

import ctypes
import logging
import queue
import time
import tkinter as tk
from collections.abc import Callable

from PIL import ImageTk

from . import desktop, look
from .moments import Word

log = logging.getLogger(__name__)
_KEY = look.SEE_THROUGH
_PLACES = (look.SCARLET, look.VIOLET, look.CRIMSON, look.AMETHYST)
_FRAME = 0.1
"""Seconds between drawings of the moving panel: slow steps, like the website's."""
_SLASH = 0.22
_TOP = 10
"""Pixels between the bar and the top of the screen."""
_MARKED = 60.0
"""Seconds a marked place stays marked at most."""
_POLL_MS = 16


class Overlay:
    """All drawing happens on the thread that calls `run`; the public methods only queue it."""

    def __init__(self, recordable: bool, on_typed: Callable[[list[Word]], None], hover: Callable) -> None:
        self._calls: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._on_typed = on_typed
        self._hover = hover
        self._listening = False
        self._hide_at = self._unmark_at = 0.0
        self._line, self._mood, self._since, self._drawn = "", "", 0.0, 0.0
        self._picture: ImageTk.PhotoImage | None = None
        self._tags: list[ImageTk.PhotoImage] = []
        self._slash_until, self._slashed = 0.0, (0, 0, 0, 0)
        self._scale, self._moves = look.scale_now(), look.may_move()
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
            # Three rings closing in: loose dots, then dots, then corners.
            for rect, color, arm in ((zones.yellow, look.VIOLET, 0), (zones.orange, look.CRIMSON, 0), (zones.red, look.SCARLET, 3)):
                self._corners(self._inside(rect), color, arm, "target")

        self._calls.put(draw)

    def mark(self, shape: desktop.Rect | None) -> None:
        """The place on a page that Leto is talking about, until the person does something; None takes it away."""
        def draw() -> None:
            self._canvas.delete("mark")
            self._unmark_at = 0.0
            if shape is None:
                return
            pad, bar = round(6 * self._scale), max(3, round(4 * self._scale))
            left, top, right, bottom = shape
            left, top, right, bottom = self._inside((left - pad, top - pad, right + pad, bottom + pad))
            self._corners((left, top, right, bottom), look.SCARLET, 4, "mark")
            self._canvas.create_rectangle(left, top, left + bar, bottom, fill=look.SCARLET, outline="", tags="mark")
            self._unmark_at = time.monotonic() + _MARKED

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
                    self._outline(desktop.rect_of(sample.window), "", look.VIOLET, "hover")
        if self._hide_at and time.monotonic() > self._hide_at:
            self._hide_at = 0.0
            self._mood = ""
            self._canvas.delete("status")
        now = time.monotonic()
        if self._unmark_at and now > self._unmark_at:
            self._unmark_at = 0.0
            self._canvas.delete("mark")
        if self._moves and self._mood in look.ANIMATED and now - self._drawn >= _FRAME:
            self._draw_panel()
        if self._slash_until:
            self._claw(1 - (self._slash_until - now) / _SLASH)
        self._root.after(_POLL_MS, self._tick)

    def _outline(self, shape: desktop.Rect, label: str, color: str, tag: str) -> None:
        left, top, right, bottom = self._inside(shape)
        draw, thick = self._canvas, max(2, round(3 * self._scale))
        self._corners((left, top, right, bottom), color, 5, tag)
        if label:
            name = ImageTk.PhotoImage(look.tag(label, self._scale, color), master=self._root)
            self._tags = [*self._tags[-7:], name]  # Tk forgets pictures nobody holds
            above = top - name.height() - thick
            draw.create_image(max(right - name.width() + thick, 0), above if above > 0 else top, image=name, anchor="nw", tags=tag)
            if self._moves:
                self._slashed, self._slash_until = (left, top, right, bottom), time.monotonic() + _SLASH

    def _inside(self, shape: desktop.Rect) -> desktop.Rect:
        left, top, right, bottom = shape
        width, height = self._canvas.winfo_width(), self._canvas.winfo_height()
        return (max(left - self._left, 3), max(top - self._top, 3),
                min(right - self._left, width - 3), min(bottom - self._top, height - 3))

    def _corners(self, shape: desktop.Rect, color: str, arm: int, tag: str) -> None:
        """Only the corners, in square dots: `arm` more of them along each side."""
        left, top, right, bottom = shape
        dot = max(3, round(4 * self._scale))
        for x, dx in ((left, dot), (right - dot, -dot)):
            for y, dy in ((top, dot), (bottom - dot, -dot)):
                for n in range(arm + 1):
                    for a, b in {(x + n * dx, y), (x, y + n * dy)}:
                        self._canvas.create_rectangle(a, b, a + dot, b + dot, fill=color, outline="", tags=tag)

    def _claw(self, done: float) -> None:
        """Three quick cuts across what is about to be acted on."""
        self._canvas.delete("claw")
        if done >= 1:
            self._slash_until = 0.0
            return
        left, top, right, bottom = self._slashed
        long = min(right - left, bottom - top, 420 * self._scale) * 0.7
        x, y = (left + right) / 2, (top + bottom) / 2
        reach = long * min(1.0, (int(done * 5) + 1) / 4)
        for i, wide in ((-1, 3), (0, 5), (1, 3)):
            begin = x + long * (0.18 + 0.24 * i), y - long / 2
            self._canvas.create_line(*begin, begin[0] - 0.4 * reach, begin[1] + reach, fill=look.SCARLET,
                                     width=wide * self._scale, tags="claw")

    def _status(self, text: str, mood: str) -> None:
        now = time.monotonic()
        if mood != self._mood:
            self._since = now
        self._line, self._mood = text, mood
        self._draw_panel()
        self._hide_at = now + 3 + len(text) / 18 if mood in ("done", "error", "idle", "ready") else 0.0
        if mood == "ready":
            self._hide_at += 3
        if mood == "asking":
            self._hide_at = now + 45

    def _draw_panel(self) -> None:
        self._drawn = time.monotonic()
        seconds = self._drawn - self._since if self._moves else 2.0
        # The old picture must live until the new one is in its place, or the panel blinks.
        picture = ImageTk.PhotoImage(look.panel(self._line, self._mood, seconds, self._scale), master=self._root)
        if self._canvas.find_withtag("status"):
            self._canvas.itemconfigure("status", image=picture)
        else:
            self._canvas.create_image(self._screen[0] // 2 - self._left, _TOP - self._top,
                                      image=picture, anchor="n", tags="status")
        self._picture = picture

    # Typing instead of talking: each word is timed by when it was begun, so pointing works the same way.

    def _open_box(self) -> None:
        if self._box is not None:
            self._close_box()
            return
        keys = desktop.win.WindowsInput()
        keys.remember_focus()
        self._box = box = tk.Toplevel(self._root, background=_KEY)
        box.overrideredirect(True)
        box.attributes("-topmost", True)
        box.attributes("-transparentcolor", _KEY)
        drawn, (left, top, wide, high) = look.type_box(self._scale)
        box.geometry(f"{drawn.width}x{drawn.height}+{(self._screen[0] - drawn.width) // 2}"
                     f"+{_TOP}")
        box.picture = ImageTk.PhotoImage(drawn, master=self._root)
        tk.Label(box, image=box.picture, borderwidth=0, background=_KEY).place(x=0, y=0)
        entry = tk.Entry(
            box, font=(look.family("text"), -round(17 * self._scale)), background=look.ABYSS, foreground=look.PALE,
            insertbackground=look.SCARLET, insertwidth=3, selectbackground=look.CRIMSON, selectforeground=look.PALE,
            relief="flat", borderwidth=0, highlightthickness=0,
        )
        entry.place(x=left, y=top, width=wide, height=high)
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
