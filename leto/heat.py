"""The live heatmap. On its own:  python -m leto.heat"""
from __future__ import annotations

import argparse
import logging
import queue
import signal
import time
import tkinter as tk
from pathlib import Path

from .vendor.skydive import windows_input

if __name__ == "__main__":
    windows_input.make_dpi_aware()  # before any window exists

from . import look  # noqa: E402
from .attention import Attention  # noqa: E402
from .calibrate import Calibration, Result  # noqa: E402
from .eyes import CameraError, EyeCamera, Tracker  # noqa: E402
from .geometry import Display, EyeModel  # noqa: E402
from .heatmap import HeatLayer, Trail, at_least_faint, drawn_small, gdi32, user32  # noqa: E402

log = logging.getLogger("leto.heat")
CALIBRATION = Path(__file__).resolve().parent.parent / "gaze_calibration.npz"
_FRAME_MS = 40


class Heat:
    """Draws what `tracker` believes. Lives on the Tk thread; `clicked` may come from any thread."""

    def __init__(self, root: tk.Tk, tracker: Tracker, screen: tuple[int, int], recordable: bool,
                 attention: Attention | None = None) -> None:
        self._root, self._tracker = root, tracker
        self._layer = HeatLayer(screen, recordable)
        self._trail = Trail()
        self._attention, self._screen = attention, screen
        self._clicks: queue.SimpleQueue[tuple[int, int]] = queue.SimpleQueue()
        self._last = time.monotonic()
        self._lost, self._moves = False, look.may_move()
        self.shown = True
        """Whether it is drawn. Hidden, it still follows the eyes and guides the model."""
        self._started = self._last
        self._after = root.after(_FRAME_MS, self._tick)

    def clicked(self, x: int, y: int) -> None:
        self._clicks.put((x, y))

    def _tick(self) -> None:
        began = time.monotonic()
        self._tracker.update()
        lost = began - max(self._tracker.seen_at, self._started) > 1.5
        if lost != self._lost:
            self._lost = lost
            print(time.strftime("%H:%M:%S"), "I cannot see open eyes." if lost else "I can see your eyes again.")
        while not self._clicks.empty():
            used = self._tracker.clicked(*self._clicks.get())
            log.debug("click %s", "used to correct the map" if used else "ignored")
        eyes = self._tracker.filter
        if self._attention is not None and began - self._tracker.seen_at < 0.4:
            self._attention.add(began, eyes.chance(), eyes.cell, self._screen)
        confidence = eyes.confidence()
        if not lost:
            confidence = at_least_faint(confidence)
        if self.shown:
            blob = self._trail.add(drawn_small(confidence, self._screen, glow=not lost), began - self._last)
            self._layer.show(blob, began - self._started if self._moves else 0.0)
        else:
            self._layer.hide()
        self._last = began
        spent = int((time.monotonic() - began) * 1000)
        self._after = self._root.after(max(_FRAME_MS - spent, 5), self._tick)

    def close(self) -> None:
        self._root.after_cancel(self._after)
        self._layer.close()


def display_of(root: tk.Tk) -> Display:
    width, height = root.winfo_screenwidth(), root.winfo_screenheight()
    screen = user32.GetDC(None)
    try:
        real = gdi32.GetDeviceCaps(screen, 4), gdi32.GetDeviceCaps(screen, 6)
    finally:
        user32.ReleaseDC(None, screen)
    if not (100 < real[0] < 2000 and 60 < real[1] < 1500):  # some displays report nothing useful
        real = width * 0.157, height * 0.157
    return Display(width, height, (float(real[0]), float(real[1])))


def begin(
    root: tk.Tk, camera: EyeCamera, recalibrate: bool, recordable: bool, ready, gave_up,
    attention: Attention | None = None,
) -> None:
    """Calibrates if needed, then calls ready(Heat) or gave_up()."""
    display = display_of(root)
    screen = (display.width, display.height)
    known = None if recalibrate else EyeModel.load(CALIBRATION, display)
    if known is not None and known.picture != tuple(camera.size):
        known = None

    def start(gaze_map: EyeModel) -> None:
        ready(Heat(root, Tracker(camera, gaze_map, screen), screen, recordable, attention))

    def calibrated(result: Result | None) -> None:
        if result is None:
            gave_up()
            return
        result.gaze_map.save(CALIBRATION)
        print(
            f"Eye calibration, checked after you moved: usually within {result.error:.0f} px, at worst "
            f"{result.worst:.0f}. It was {result.claimed:.0%} sure and right {result.correct:.0%} of the time."
        )
        start(result.gaze_map)

    if known is not None:
        start(known)
    else:
        Calibration(root, camera, display, camera.size, calibrated, CALIBRATION.with_name("gaze_recording.npz"))


def main() -> None:
    parser = argparse.ArgumentParser(prog="leto.heat")
    parser.add_argument("--recalibrate", action="store_true", help="look at the dots again")
    parser.add_argument("--recordable", action="store_true", help="let screen recorders see the heatmap")
    parser.add_argument("--camera", type=int, default=0)
    options = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    print("Starting the camera. Pictures stay on this computer and are not saved.")
    camera = EyeCamera(options.camera)
    try:
        camera.start()
    except CameraError as error:
        raise SystemExit(f"Eye tracking cannot start: {error}") from error
    root = tk.Tk()
    root.withdraw()
    heat: list[Heat] = []
    stopping: list[bool] = []
    monitor = windows_input.WindowsActivityMonitor()

    def acted(action) -> None:
        if heat and action is windows_input.UserAction.POINTER_BUTTON:
            heat[0].clicked(*windows_input.WindowsInput().cursor())

    def ready(started: Heat) -> None:
        heat.append(started)
        print("The heatmap is on. Ctrl+Alt+Backspace turns it off.")

    def watch() -> None:
        if camera.problem:
            print(f"Eye tracking stopped: {camera.problem}")
            stopping.append(True)
        if stopping:
            root.quit()
        else:
            root.after(100, watch)

    try:
        monitor.start(acted, lambda: stopping.append(True))
    except windows_input.InputError as error:
        print(f"Clicks will not improve the map, and Ctrl+C here is the way to stop ({error.__cause__}).")
    signal.signal(signal.SIGINT, lambda *_: stopping.append(True))
    try:
        begin(root, camera, options.recalibrate, options.recordable, ready, lambda: stopping.append(True))
        watch()
        root.mainloop()
    finally:
        if heat:
            heat[0].close()
        monitor.close()
        camera.close()


if __name__ == "__main__":
    main()
