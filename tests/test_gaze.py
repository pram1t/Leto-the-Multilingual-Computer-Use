"""Simulated people only (person3d.py). No camera is opened."""
from __future__ import annotations

import time

import numpy as np
import pytest

from leto import calibrate
from leto.attention import Attention
from leto.calibrate import moved, plan
from leto.eyes import Tracker
from leto.gaze import GazeFilter
from leto.geometry import EyeModel
from leto.heatmap import STOPS, Trail, at_least_faint, paint, paint_part
from person3d import DISPLAY, PICTURE, Person3D

SCREEN = (1920, 1200)


def record(person: Person3D):
    out = []
    for step in plan(DISPLAY):
        if step.kind == "move":
            seen = [e for _ in range(10) for pose in [person.sway()] for e in [person.eyes(step.spot, **pose) for _ in range(8)]]
        else:
            pose = person.sway(0.08 if step.kind == "teach" else 0.8)
            seen = [person.eyes(step.spot, **pose) for _ in range(16)]
        out.append((step, seen))
    return out


@pytest.fixture(scope="module")
def taught():
    person = Person3D(1)
    recorded = record(person)
    return person, recorded, calibrate.fit(recorded, DISPLAY, PICTURE)


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_survives_head_movement_and_is_honest(seed):
    person = Person3D(seed)
    recorded = record(person)
    model = calibrate.fit([s for s in recorded if s[0].kind != "check"], DISPLAY, PICTURE)
    result = calibrate.check(model, [s for s in recorded if s[0].kind == "check"], DISPLAY)
    print(f"\nperson {seed}: {result.error:.0f}px, worst {result.worst:.0f}, sure {result.claimed:.0%}, right {result.correct:.0%}")
    assert result.error < 60 and result.worst < 120
    assert result.correct >= result.claimed - 0.12


def test_a_jump_is_followed_and_a_blink_spreads(taught):
    person, _, model = taught
    f = GazeFilter(SCREEN, model)
    for spot, frames in (((300, 300), 20), ((1600, 900), 5)):
        for _ in range(frames):
            f.step(1 / 30, model.look(person.eyes(spot)))
    x, y, before = f.best()
    assert np.hypot(x - 1600, y - 900) < 150
    for _ in range(15):
        f.step(1 / 30, None)
    assert f.best()[2] < before * 0.75 and f.belief.sum() == pytest.approx(1.0)


def test_a_strange_pose_lowers_confidence(taught):
    person, _, model = taught
    near = model.look(person.eyes((900, 600))).spread
    far = model.look(person.eyes((900, 600), turn=(0.3, 0.6, 0.2), move=(150, 60, 200))).spread
    assert far > near * 1.4


class Watching:
    """Stands in for the camera: 30 frames a second of a person looking at `spot`."""

    def __init__(self, person: Person3D, spot, **pose) -> None:
        self.person, self.spot, self.pose, self.last, self.frames = person, spot, pose, time.monotonic(), []

    def since(self, t: float):
        now = time.monotonic()
        while self.last + 1 / 30 <= now:
            self.last += 1 / 30
            spot = self.spot() if callable(self.spot) else self.spot
            pose = self.pose["pose"]() if "pose" in self.pose else self.pose
            self.frames.append((self.last, self.person.eyes(spot, **pose)))
        return [f for f in self.frames if f[0] > t]


@pytest.mark.parametrize("shift", [12.0, 22.0])  # millimetres: about 75 and 140 pixels
def test_clicks_correct_a_lasting_error(taught, shift):
    person, _, model = taught
    wrong = object.__new__(EyeModel)
    wrong.__dict__.update(model.__dict__)
    wrong.numbers = model.numbers.copy()
    wrong.numbers[12] += shift  # as if the laptop had moved
    source = Watching(person, (900, 600))
    tracker = Tracker(source, wrong, SCREEN)
    time.sleep(0.3)

    def miss(gaze_map) -> float:  # one frame alone scatters by some 20 pixels
        return abs(np.median([gaze_map.look(person.eyes((900, 600))).point[0] for _ in range(40)]) - 900)

    before = miss(wrong)
    began = time.monotonic()
    assert tracker.clicked(900, 600)
    took = time.monotonic() - began
    for _ in range(3):
        tracker.clicked(900, 600)
    after = miss(tracker.filter.map)
    print(f"\nclicks: {before:.0f}px to {after:.0f}px, {took * 1000:.0f} ms each")
    assert after < before * 0.6
    assert not tracker.clicked(1300, 800)  # the eyes were elsewhere


def test_saved_calibration_comes_back(taught, tmp_path):
    person, recorded, model = taught
    model.save(tmp_path / "c.npz")
    again = EyeModel.load(tmp_path / "c.npz", DISPLAY)
    eyes = person.eyes((500, 500))
    assert np.allclose(again.look(eyes).point, model.look(eyes).point) and again.picture == PICTURE
    assert EyeModel.load(tmp_path / "c.npz", type(DISPLAY)(800, 600, (300.0, 200.0))) is None
    np.savez(tmp_path / "old.npz", vectors=np.zeros((2, 9)))
    assert EyeModel.load(tmp_path / "old.npz", DISPLAY) is None
    calibrate.save_recording(tmp_path / "r.npz", recorded, DISPLAY, PICTURE)
    with np.load(tmp_path / "r.npz") as data:
        assert len(data["points"]) == len(data["step"])


def test_fast_enough_for_the_camera(taught):
    person, _, model = taught
    f, trail, eyes = GazeFilter(SCREEN, model), Trail(), person.eyes((900, 600))
    began = time.perf_counter()
    for _ in range(20):
        f.step(1 / 30, model.look(eyes))
        paint_part(trail.add(f.confidence(), 1 / 30), SCREEN)
    each = (time.perf_counter() - began) / 20
    print(f"\n{each * 1000:.1f} ms a frame")
    assert each < 0.035


def test_colours_follow_confidence():
    grid = np.zeros((60, 96))
    assert paint(grid, SCREEN).max() == 0
    grid[20:40, 10:30], grid[20:40, 60:80] = 0.2, 0.7
    picture = paint(grid, SCREEN)
    b, g, r, a = picture[600, 400]
    assert b > r > g and a > 0
    b, g, r, a = picture[600, 1400]
    assert r > 1.8 * int(g) and r > 1.8 * int(b) and max(b, g, r) <= a


def test_a_doubtful_guess_shows_violet_and_no_more():
    grid = np.full((60, 96), 0.01)
    grid[30, 40] = 0.05
    raised = at_least_faint(grid)
    assert raised.max() == pytest.approx(0.2) and raised.max() < next(s[0] for s in STOPS if s[1] > 140)
    sure = np.full((60, 96), 0.5)
    assert at_least_faint(sure) is sure


def test_calibration_screen_from_start_to_heatmap(monkeypatch, tmp_path):
    import tkinter as tk

    from leto import heat

    for name, value in {"_SETTLE": 0.1, "_HOLD": 0.35, "_MOVING": 1.5, "_READING": 0.2, "_PATIENCE": 0.3}.items():
        monkeypatch.setattr(calibrate, name, value)
    root = tk.Tk()
    root.withdraw()
    display = heat.display_of(root)
    assert (display.width, display.height) == SCREEN, "the simulated person sits at a 1920x1200 screen"
    person, results = Person3D(4), []
    source = Watching(person, (900, 600))
    dots = calibrate.Calibration(root, source, display, PICTURE, results.append, tmp_path / "r.npz")
    source.spot = lambda: dots._step.spot if hasattr(dots, "_step") else (900, 600)
    source.pose = {"pose": lambda: person.sway() if hasattr(dots, "_step") and dots._step.kind == "move" else {}}
    dots._begin()
    deadline = time.monotonic() + 60
    while not results and time.monotonic() < deadline:
        root.update()
        time.sleep(0.003)
    assert results and results[0] is not None and (tmp_path / "r.npz").exists()
    print(f"\ncalibration screen: {results[0].error:.0f}px, worst {results[0].worst:.0f}")
    assert results[0].error < 80
    tracker = Tracker(Watching(person, (600, 500)), results[0].gaze_map, SCREEN)
    attention, began = Attention(), time.monotonic()
    layer = heat.Heat(root, tracker, SCREEN, False, attention)
    end = time.monotonic() + 1.0
    while time.monotonic() < end:
        root.update()
        time.sleep(0.003)
    x, y, _ = tracker.filter.best()
    layer.close()
    root.destroy()
    assert np.hypot(x - 600, y - 500) < 100
    left, top, right, bottom = attention.during(began + 0.9, began + 1.0).orange
    assert left < 600 < right and top < 500 < bottom


def test_camera_thread_delivers_what_the_model_needs(taught, monkeypatch):
    """The real EyeCamera, with a pretend camera and face finder that is given a simulated face."""
    from types import SimpleNamespace as Box

    import cv2
    import mediapipe

    import person3d
    from leto.eyes import EyeCamera

    person, _, model = taught
    raw = []
    keep = person3d.features
    monkeypatch.setattr(person3d, "features", lambda points, w, h: raw.append(points.copy()) or keep(points, w, h))
    person.eyes((700, 500))
    w, h = PICTURE
    face = Box(landmark=[Box(x=x / w, y=y / h, z=z / w) for x, y, z in raw[0]])

    class Camera:
        def __init__(self, *_): ...
        def set(self, *_): ...
        def release(self): ...
        def isOpened(self): return True
        def get(self, what): return w if what == cv2.CAP_PROP_FRAME_WIDTH else h

        def read(self):
            time.sleep(0.02)
            return True, np.zeros((h, w, 3), np.uint8)

    class Mesh:
        def __init__(self, **_): ...
        def __enter__(self): return self
        def __exit__(self, *_): ...
        def process(self, _): return Box(multi_face_landmarks=[face])

    monkeypatch.setattr(cv2, "VideoCapture", Camera)
    monkeypatch.setattr(mediapipe.solutions.face_mesh, "FaceMesh", Mesh)
    began = time.monotonic()
    camera = EyeCamera()
    camera.start()
    try:
        while not camera.since(began) and time.monotonic() - began < 20:
            time.sleep(0.05)
        assert not camera.problem and camera.size == PICTURE
        x, y = model.look(camera.since(began)[-1][1]).point
    finally:
        camera.close()
    assert np.hypot(x - 700, y - 500) < 120


def blob(x: float, y: float, sigma: float) -> np.ndarray:
    row, column = np.mgrid[:60, :96] * 20.0 + 10
    chance = np.exp(-((column - x) ** 2 + (row - y) ** 2) / 2 / sigma**2)
    return chance / chance.sum()


def test_zones_grow_with_doubt_and_stay_on_screen():
    attention = Attention()
    attention.add(10.0, blob(900, 600, 60), 20, SCREEN)
    attention.add(20.0, blob(1850, 60, 260), 20, SCREEN)
    sure, unsure = attention.during(10, 10.3), attention.during(20, 20.3)
    area = lambda r: (r[2] - r[0]) * (r[3] - r[1])  # noqa: E731
    for z in (sure, unsure):
        assert area(z.red) < area(z.orange) < area(z.yellow)
        for inner, outer in ((z.red, z.orange), (z.orange, z.yellow)):
            assert all(o <= i for i, o in zip(inner[:2], outer[:2])) and all(o >= i for i, o in zip(inner[2:], outer[2:]))
    assert area(unsure.yellow) > area(sure.yellow)
    assert unsure.yellow[2] == 1920 and unsure.yellow[1] == 0
    assert attention.during(14, 15) is None  # the eyes were not seen then
    shares = sure.share(lambda x, y: 1 if x < 920 else 2)  # 63% of a bell 60 wide lies left of 20
    assert shares[1] == pytest.approx(0.63, abs=0.03) and sum(shares.values()) == pytest.approx(1, abs=0.02)


def test_calibration_notices_a_head_that_does_not_move():
    person = Person3D(1, jitter=0.05, depth=0.12)  # as steady as a real recording
    keep = [person.eyes((960, 600)) for _ in range(60)]
    swing = np.sin(np.linspace(0, 12, 60))
    turn = [person.eyes((960, 600), turn=(0, 0.2 * s, 0)) for s in swing]
    nod = [person.eyes((960, 600), turn=(0.15 * s, 0, 0)) for s in swing]
    lean = [person.eyes((960, 600), move=(35 * s, 0, 50 * np.cos(3 * s))) for s in swing]
    for note, seen in (("turn", turn), ("nod", nod), ("lean", lean)):
        assert moved(note, seen) == 1.0 and moved(note, keep) < 0.5, note
