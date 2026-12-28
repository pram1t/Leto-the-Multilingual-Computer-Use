"""Look at the dots: learns this person's face and eyes in 3D, then checks itself after they have moved."""
from __future__ import annotations

import logging
import random
import time
import tkinter as tk
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from .gaze import Eyes, GazeFilter
from .geometry import Display, EyeModel

log = logging.getLogger(__name__)
_BACK, _INK, _DIM, _DOT, _MOVE, _CHECK = "#14110d", "#fff4e0", "#a8977c", "#ff7a1a", "#f2c14e", "#19c2a8"
_SETTLE, _HOLD, _PATIENCE = 0.75, 0.8, 1.6
"""Seconds for the eyes to arrive at a dot, to measure them, and to wait longer if they are still moving."""
_MOVING, _MOVING_LONGEST = 6.0, 18.0
"""A yellow dot takes at least the first, and up to the second until the head has really moved."""
_READING = 1.9
_STILL = np.array([0.008, 0.006, 0.02, 0.02])
"""The most ex, ey, yaw and pitch may drift between the two halves of a measurement."""
_ENOUGH, _TRIES = 8, 3
_PART = 8
"""Frames of a moving head that count together as one dot."""


@dataclass(frozen=True, slots=True)
class Step:
    spot: tuple[int, int]
    kind: str  # teach, move or check
    note: str = ""


def moved(note: str, seen: list[Eyes]) -> float:
    """0 to 1: how much of the movement asked for has been made."""
    if len(seen) < _ENOUGH:
        return 0.0
    vectors = np.array([e.vector for e in seen])
    yaw, pitch, _, sideways, _, closeness = (np.quantile(vectors, .95, axis=0) - np.quantile(vectors, .05, axis=0))[2:8]
    if "turn" in note:
        done = yaw / 0.18
    elif "nod" in note:
        done = pitch / 0.07
    else:
        done = min(sideways / 0.05, closeness / 0.07)
    return float(min(done, 1.0))


Seen = tuple[Step, list[Eyes]]


@dataclass(frozen=True, slots=True)
class Result:
    gaze_map: EyeModel
    error: float
    """Median pixels off on the check dots, which come after moving."""
    worst: float
    claimed: float
    correct: float
    """How sure it was of the check dots, and how often it was right."""


def plan(display: Display) -> list[Step]:
    def at(x: float, y: float) -> tuple[int, int]:
        return round(display.width * x), round(display.height * y)

    teach = [Step(at(x, y), "teach") for y in (.06, .35, .65, .94) for x in (.05, .35, .65, .95)]
    random.shuffle(teach)
    move = [
        Step(at(.5, .5), "move", "Keep looking at the dot.\nSlowly turn your head left and right."),
        Step(at(.18, .22), "move", "Keep looking at the dot.\nSlowly nod up and down."),
        Step(at(.82, .75), "move", "Keep looking at the dot.\nSlowly lean left, right, closer and back."),
    ]
    check = [
        Step(at(.25, .7), "check", "Sit a little to the left, then look at the dot."),
        Step(at(.75, .25), "check"),
        Step(at(.55, .85), "check", "Lean back a little, then look at the dot."),
        Step(at(.12, .45), "check"),
        Step(at(.88, .5), "check", "Sit a little to the right, then look at the dot."),
        Step(at(.4, .15), "check"),
    ]
    return [*teach, *move, *check]


def still(seen: list[Eyes]) -> bool:
    vectors = np.array([e.vector[:4] for e in seen])
    half = len(vectors) // 2
    drift = np.median(vectors[half:], axis=0) - np.median(vectors[:half], axis=0)
    return bool((np.abs(drift) <= _STILL).all())


def rows(recorded: list[Seen]):
    """Frames, targets, groups and openness, without blinks."""
    usual = float(np.median([e.openness for _, seen in recorded for e in seen]))
    points, targets, dots, openness = [], [], [], []
    dot = 0
    for step, seen in recorded:
        good = [e for e in seen if e.openness > 0.7 * usual] or seen
        for i, eyes in enumerate(good):
            if i and step.kind == "move" and i % _PART == 0:
                dot += 1
            points.append(eyes.points)
            targets.append(step.spot)
            dots.append(dot)
            openness.append(eyes.openness)
        dot += 1
    return np.array(points), np.array(targets, float), np.array(dots), np.array(openness)


def fit(recorded: list[Seen], display: Display, picture: tuple[int, int]) -> EyeModel:
    return EyeModel.fit(*rows(recorded), display, picture)


def check(gaze_map: EyeModel, recorded: list[Seen], display: Display) -> Result:
    errors, claims = [], []
    for step, seen in recorded:
        f = GazeFilter((display.width, display.height), gaze_map)
        for eyes in seen:
            f.step(1 / 30, gaze_map.look(eyes))
        x, y, sure = f.best()
        errors.append(float(np.hypot(x - step.spot[0], y - step.spot[1])))
        claims.append(sure)
    right = float(np.mean(np.array(errors) <= GazeFilter.RADIUS))
    return Result(gaze_map, float(np.median(errors)), max(errors), float(np.mean(claims)), right)


def save_recording(path: Path, recorded: list[Seen], display: Display, picture: tuple[int, int]) -> None:
    """Face points only, so a poor calibration can be studied without repeating it."""
    np.savez_compressed(
        path, points=np.array([e.points for _, s in recorded for e in s]),
        vectors=np.array([e.vector for _, s in recorded for e in s]),
        step=np.concatenate([[i] * len(s) for i, (_, s) in enumerate(recorded)]),
        spots=[s.spot for s, _ in recorded], kinds=[s.kind for s, _ in recorded],
        display=[display.width, display.height, *display.millimetres], picture=picture,
    )


class Calibration:
    """A full-screen window on `root`; calls `done` with the result, or None if it was given up."""

    def __init__(
        self, root: tk.Tk, source, display: Display, picture: tuple[int, int], done, recording: Path | None = None
    ) -> None:
        self._source, self._display, self._picture, self._done = source, display, picture, done
        self._recording = recording
        self._steps = plan(display)
        self._recorded: list[Seen] = []
        self._tries = 0
        self._running = self._over = False
        self._window = window = tk.Toplevel(root, background=_BACK, cursor="none")
        window.overrideredirect(True)
        window.geometry(f"{display.width}x{display.height}+0+0")
        window.attributes("-topmost", True)
        self._canvas = tk.Canvas(window, background=_BACK, highlightthickness=0)
        self._canvas.pack(fill="both", expand=True)
        window.bind("<space>", lambda _: self._begin())
        window.bind("<Escape>", lambda _: self._finish(None))
        window.update_idletasks()
        window.focus_force()
        self._welcome()

    def _write(self, title: str, body: str) -> None:
        middle = self._display.width // 2, self._display.height // 2
        self._canvas.delete("all")
        self._canvas.create_text(*middle, text=title, fill=_INK, font=("Bahnschrift SemiBold", 30), anchor="s")
        self._canvas.create_text(
            middle[0], middle[1] + 24, text=body, fill=_DIM, font=("Bahnschrift", 15), anchor="n", justify="center"
        )

    def _welcome(self) -> None:
        if self._running or self._over:
            return
        recent = self._source.since(time.monotonic() - 0.7)
        seen = sum(eyes is not None for _, eyes in recent)
        good = bool(recent) and seen > 0.7 * len(recent)
        self._write(
            "Look at each dot until it closes",
            "Orange dots: sit comfortably and just move your eyes.\n"
            "Yellow dots: keep your eyes on the dot while you move your head.\n"
            "Green dots: follow the note, then look. These are the test.\n\n"
            + ("I can see your eyes. Press Space to start, Esc to leave." if good
               else "I cannot see your eyes yet. Check the light and the camera shutter."),
        )
        self._window.after(300, self._welcome)

    def _begin(self) -> None:
        if not self._running and not self._over:
            self._running = True
            self._next()

    def _next(self) -> None:
        if self._over:
            return
        if len(self._recorded) == len(self._steps):
            self._write("Working it out…", "")
            self._window.after(50, self._solve)
            return
        self._step = self._steps[len(self._recorded)]
        if not self._recorded:
            self._settle = 2 * _SETTLE  # the first dot also has to find the person after the Space key
        else:
            self._settle = _SETTLE + (_READING if self._step.note else 0) * (1.5 if self._step.kind == "move" else 1)
        self._began = time.monotonic()
        self._animate()

    def _animate(self) -> None:
        if self._over:
            return
        passed = time.monotonic() - self._began
        moving = self._step.kind == "move"
        whole = self._settle + (_MOVING if moving else _HOLD)
        seen = self._seen(moving) if moving or passed >= whole else []
        amount = moved(self._step.note, seen) if moving and passed > self._settle else 0.0
        if passed >= whole:
            late = passed >= (self._settle + _MOVING_LONGEST if moving else whole + _PATIENCE)
            if len(seen) >= _ENOUGH and (late or (amount >= 1 if moving else still(seen))):
                self._recorded.append((self._step, seen))
                self._tries = 0
                self._next()
                return
            if late:
                self._missed()
                return
        x, y = self._step.spot
        color = {"teach": _DOT, "move": _MOVE, "check": _CHECK}[self._step.kind]
        left = 1 - passed / whole
        if moving and passed > self._settle:  # closes with the movement made, not with time alone
            left = 1 - min(amount, (passed - self._settle) / _MOVING)
        ring = 34 * max(left, 0) + 7
        self._canvas.delete("all")
        self._canvas.create_oval(x - ring, y - ring, x + ring, y + ring, outline=color, width=3)
        self._canvas.create_oval(x - 5, y - 5, x + 5, y + 5, fill=_INK, outline="")
        if moving and passed > self._settle:
            verb = "turn" if "turn" in self._step.note else "nod" if "nod" in self._step.note else "lean"
            text = {"turn": "keep turning", "nod": "keep nodding", "lean": "keep leaning"}[verb] if amount >= 0.5 else f"{verb} more"
            self._canvas.create_text(x, y + 46, text=text, fill=_MOVE, font=("Bahnschrift SemiBold", 15), anchor="n")
        # The note goes away before measuring starts, or the eyes would be on it.
        if self._step.note and passed < self._settle - 0.6:
            below = y < self._display.height * 0.6
            left = min(max(x, 380), self._display.width - 380)
            self._canvas.create_text(
                left, y + (60 if below else -60), text=self._step.note, fill=_INK, font=("Bahnschrift SemiBold", 20),
                anchor="n" if below else "s", justify="center",
            )
        self._window.after(16, self._animate)

    def _seen(self, moving: bool) -> list[Eyes]:
        start = self._began + self._settle
        if not moving:
            start = max(start, time.monotonic() - _HOLD)
        return [e for _, e in self._source.since(start) if e is not None]

    def _missed(self) -> None:
        self._tries += 1
        if self._tries < _TRIES:
            self._next()
            return
        self._running = False
        self._tries = 0
        self._recorded.clear()
        self._welcome()  # says that the eyes are not visible

    def _solve(self) -> None:
        if self._recording is not None:
            save_recording(self._recording, self._recorded, self._display, self._picture)
        taught = [s for s in self._recorded if s[0].kind != "check"]
        checks = [s for s in self._recorded if s[0].kind == "check"]
        measured = check(fit(taught, self._display, self._picture), checks, self._display)
        # The error is measured first; then the check dots teach too.
        result = replace(measured, gaze_map=fit(self._recorded, self._display, self._picture))
        log.info("eye model: %s", result.gaze_map.describe())
        self._write(
            f"Usually within {result.error:.0f} pixels, even after you move",
            f"Measured on {len(checks)} dots it was not taught. Worst: {result.worst:.0f} pixels.",
        )
        self._window.after(2600, lambda: self._finish(result))

    def _finish(self, result: Result | None) -> None:
        if not self._over:
            self._over = True
            self._window.destroy()
            self._done(result)
