"""The webcam, on its own thread. Pictures are measured and dropped: never saved, never sent."""
from __future__ import annotations

import logging
import threading
import time
from collections import deque

import cv2
import numpy as np

from .gaze import CLOSED, Eyes, GazeFilter, features
from .geometry import EyeModel, with_points

log = logging.getLogger(__name__)


class CameraError(RuntimeError):
    """The message is fit to show."""


class EyeCamera:
    """Keeps the last few seconds of (time, eyes); eyes is None when no face is seen."""

    def __init__(self, index: int = 0) -> None:
        self._index = index
        self.recent: deque[tuple[float, Eyes | None]] = deque(maxlen=400)
        self._lock = threading.Lock()
        self._closing = threading.Event()
        self._opened = threading.Event()
        self.problem = ""
        self.size = (1280, 720)
        self._thread = threading.Thread(target=self._run, name="eyes", daemon=True)

    def start(self) -> None:
        self._thread.start()
        if not self._opened.wait(20):
            raise CameraError("the camera did not start")
        if self.problem:
            raise CameraError(self.problem)

    def close(self) -> None:
        self._closing.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def since(self, t: float) -> list[tuple[float, Eyes | None]]:
        with self._lock:
            return [item for item in self.recent if item[0] > t]

    def _run(self) -> None:
        try:
            self._watch()
        except Exception as error:
            log.exception("the eye tracker stopped")
            self.problem = f"the eye tracker stopped: {error}"
        finally:
            self._opened.set()

    def _watch(self) -> None:
        import mediapipe

        camera = cv2.VideoCapture(self._index, cv2.CAP_DSHOW)
        try:
            camera.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            camera.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
            camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
            camera.set(cv2.CAP_PROP_FPS, 30)
            camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            if not camera.isOpened() or not camera.read()[0]:
                self.problem = "the camera will not open; is another app using it, or its shutter closed?"
                return
            # Some cameras pick another size than the one asked for.
            self.size = (int(camera.get(cv2.CAP_PROP_FRAME_WIDTH)), int(camera.get(cv2.CAP_PROP_FRAME_HEIGHT)))
            with mediapipe.solutions.face_mesh.FaceMesh(
                max_num_faces=1, refine_landmarks=True, min_detection_confidence=0.5, min_tracking_confidence=0.5
            ) as mesh:
                self._opened.set()
                misses = 0
                while not self._closing.is_set():
                    ok, picture = camera.read()
                    now = time.monotonic()
                    if not ok:
                        misses += 1
                        if misses > 60:
                            self.problem = "the camera stopped sending pictures"
                            return
                        time.sleep(0.02)
                        continue
                    misses = 0
                    height, width = picture.shape[:2]
                    found = mesh.process(cv2.cvtColor(picture, cv2.COLOR_BGR2RGB)).multi_face_landmarks
                    eyes = None
                    if found:
                        raw = np.array([(p.x, p.y, p.z) for p in found[0].landmark])
                        points = raw * (width, height, width)
                        eyes = features(points, width, height)
                        if eyes is not None:
                            eyes = with_points(eyes, points)
                    with self._lock:
                        self.recent.append((now, eyes))
        finally:
            camera.release()


class Tracker:
    """Camera frames in, belief out. Call `update` often, always from one thread."""

    _LOOKING_AT_CLICK = 0.25
    _DRIFT = 60.0
    """Pixels everything may have shifted since calibration, as when the laptop's lid moves. Clicks up to some
    200 pixels away still count; with calibration's own small error alone, they could never repair a shift."""

    def __init__(self, source, gaze_map: EyeModel, screen: tuple[int, int]) -> None:
        self._source = source
        self.filter = GazeFilter(screen, gaze_map)
        self._last = time.monotonic()
        self.seen_at = 0.0
        """When open eyes were last measured."""

    def update(self) -> None:
        for t, eyes in self._source.since(self._last):
            gaze_map = self.filter.map
            look = None
            if eyes is not None and eyes.openness > CLOSED * gaze_map.open:
                look = gaze_map.look(eyes)
                self.seen_at = t
            self.filter.step(t - self._last, look)
            self._last = t
        now = time.monotonic()
        if now - self._last > 0.3:  # the camera stalled: spread
            self.filter.step(now - self._last, None)
            self._last = now

    def clicked(self, x: int, y: int) -> bool:
        """Learn from a click, unless the eyes were clearly elsewhere. True if it was used."""
        gaze_map = self.filter.map
        frames = self._source.since(time.monotonic() - self._LOOKING_AT_CLICK)
        eyes = [e for _, e in frames if e is not None and e.openness > CLOSED * gaze_map.open]
        if len(eyes) < 3:
            return False
        off = np.median([gaze_map.look(e).point for e in eyes], axis=0) - (x, y)
        spread = gaze_map.bias + gaze_map.jitter + np.eye(2) * self._DRIFT**2
        if off @ np.linalg.inv(spread) @ off > 3.0**2:
            return False
        self.filter.use(gaze_map.learn(eyes, (x, y)))
        return True
