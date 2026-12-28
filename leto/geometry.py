"""Gaze as geometry: where the line from the eyeball's centre through the iris meets the screen.

Everything is in millimetres in the camera's frame: x right and y down in the picture, z away from the camera.
Moving the head moves the eyeballs and the line with it, so head movement is computed instead of learned.

1. `FaceShape` is this person's rigid face, learned from the calibration frames. Matching it to a picture gives
   the head's position and angle (PnP) from some forty points at once.
2. `EyeModel` holds about fifteen physical numbers: where the eyeballs sit, how the visual axis differs from the
   iris's, how the lids bend the vertical reading, and where the screen is relative to the camera. Each starts
   from anatomy and may only move as far as anatomy allows.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import least_squares

from .gaze import Eyes, Look

RIGID = np.array([
    33, 133, 362, 263, 168, 6, 197, 195, 5, 4, 122, 351, 193, 417, 48, 278, 8, 9, 151, 10, 67, 297, 109, 338,
    103, 332, 54, 284, 21, 251, 162, 389, 127, 356, 234, 454, 93, 323, 116, 345,
])
"""Points on bone or cartilage; lips, brows and jaw move by themselves. The first four are the eye corners."""
IRIS = np.array([[468, 469, 470, 471, 472], [473, 474, 475, 476, 477]])
KEPT = np.concatenate([RIGID, IRIS.ravel()])
_N = len(RIGID)
_IRIS_MM = 11.7  # nearly the same in every adult
_FOCAL = 0.85  # of the picture's width; typical of laptop cameras. `depth` in the model absorbs the rest.

#          eyeball centre, from between the corners   iris   visual minus optical axis    gains and lid bend        screen
_NAMES = ("out", "down", "back", "radius", "yaw_a", "yaw_b", "pitch_0", "yaw_gain", "pitch_gain", "bend", "skew",
          "tilt", "screen_x", "screen_y", "depth")
_START = np.array([0, 0, 6.0, 10.5, 0, 0, 0, 1.0, 1.2, 0, 0, 0, 0, 8.0, 0])
_VARY = np.array([1.5, 2.0, 3.0, 1.0, .08, .08, .10, .20, .40, 1.0, .15, .07, 6.0, 6.0, .10])


def _normalized(points: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    """Pixels to directions: (x/z, y/z)."""
    focal = _FOCAL * size[0]
    return (points[..., :2] - (size[0] / 2, size[1] / 2)) / focal


class FaceShape:
    def __init__(self, points: np.ndarray) -> None:
        self.points = points
        """(n, 3) millimetres, the middle of the eye corners at the origin."""
        middle = points[:4].reshape(2, 2, 3).mean(axis=1)
        self.sockets = middle  # between the corners of the eye on the picture's left, then right
        self._guess: tuple[np.ndarray, np.ndarray] | None = None

    @classmethod
    def learn(cls, frames: np.ndarray, size: tuple[int, int], rounds: int = 6) -> FaceShape:
        """`frames`: (m, KEPT, 3) landmarks in pixels, ideally from several head angles."""
        rigid = frames[:, :_N]
        reference = np.median(rigid, axis=0)
        iris = np.median([
            np.hypot(*(frames[:, _N + 5 * e + 1, :2] - frames[:, _N + 5 * e + 3, :2]).T) for e in (0, 1)
        ])
        first = reference - reference[:4].mean(axis=0)
        shape = first * (_IRIS_MM / iris)
        prior = shape.copy()
        some = rigid[np.linspace(0, len(rigid) - 1, min(len(rigid), 120)).astype(int)]
        for _ in range(rounds):
            face = cls(shape)
            poses = [face.pose(f, size) for f in some]
            directions = _normalized(some, size)
            rotations = np.array([p[0] for p in poses])
            places = np.array([p[1] for p in poses])
            new = np.empty_like(shape)
            for i in range(_N):
                # Every frame says: this point lies on that line of sight. Linear in the point.
                rows, rights = [], []
                for axis in (0, 1):
                    d = directions[:, i, axis]
                    rows.append(d[:, None] * rotations[:, 2] - rotations[:, axis])
                    rights.append(places[:, axis] - d * places[:, 2])
                a, b = np.concatenate(rows), np.concatenate(rights)
                pull = np.diag([0.5, 0.5, 0.1]) * len(some) * 0.02  # depth is the tracker's weakest guess
                new[i] = np.linalg.solve(a.T @ a + pull, a.T @ b + pull @ prior[i])
            new -= new[:4].mean(axis=0)
            # The lines of sight cannot tell size, so keep it.
            width = np.linalg.norm(prior[0] - prior[3])
            shape = new * (width / np.linalg.norm(new[0] - new[3]))
        return cls(shape)

    def pose(self, points: np.ndarray, size: tuple[int, int]) -> tuple[np.ndarray, np.ndarray]:
        """The head's rotation matrix and position, from the rigid points of one picture."""
        seen = _normalized(points[:_N], size).astype(np.float64)
        spread = np.linalg.norm(self.points[0] - self.points[3])
        near = np.linalg.norm(seen[0] - seen[3])
        place = np.array([*seen[:4].mean(axis=0), 1.0]) * spread / max(near, 1e-6)
        _, turn, place = cv2.solvePnP(
            self.points, seen, np.eye(3), None, np.zeros(3), place.copy(), useExtrinsicGuess=True,
            flags=cv2.SOLVEPNP_ITERATIVE,
        )
        return cv2.Rodrigues(turn)[0], place.ravel()


@dataclass(frozen=True, slots=True)
class Display:
    width: int
    height: int
    millimetres: tuple[float, float]

    @property
    def scale(self) -> np.ndarray:
        return np.array([self.width / self.millimetres[0], self.height / self.millimetres[1]])


def _meet(model: np.ndarray, sockets: np.ndarray, rotations, places, iris, display: Display) -> np.ndarray:
    """Screen pixels for m frames. `iris`: (m, 2, 2) directions of the iris centres."""
    (out, down, back, radius, yaw_a, yaw_b, pitch_0, yaw_gain, pitch_gain, bend, skew, tilt, sx, sy, depth) = model
    places = places * np.exp(depth)
    hits = []
    for eye, (side, yaw_0) in enumerate(((-1, yaw_a), (1, yaw_b))):
        ball = (sockets[eye] + (side * out, down, back)) * np.exp(depth)
        centre = places + rotations @ ball
        ray = np.concatenate([iris[:, eye], np.ones((len(iris), 1))], axis=1)
        ray /= np.linalg.norm(ray, axis=1, keepdims=True)
        along = np.sum(ray * centre, axis=1)
        inside = radius**2 - (np.sum(centre**2, axis=1) - along**2)
        # Where the line of sight enters the eyeball; just beside it if noise pushed the iris off its edge.
        point = ray * (along - np.sqrt(np.maximum(inside, 0.05)))[:, None]
        local = np.einsum("mji,mj->mi", rotations, point - centre)
        yaw = np.arctan2(local[:, 0], -local[:, 2])
        pitch = np.arctan2(local[:, 1], np.hypot(local[:, 0], local[:, 2]))
        yaw, pitch = yaw_0 + yaw_gain * yaw, pitch_0 + pitch_gain * pitch + bend * pitch**2 + skew * yaw
        axis = np.stack([np.sin(yaw) * np.cos(pitch), np.sin(pitch), -np.cos(yaw) * np.cos(pitch)], axis=1)
        axis = np.einsum("mij,mj->mi", rotations, axis)
        # The screen is the plane through the camera, leaning by `tilt`.
        normal = np.array([0.0, np.sin(tilt), np.cos(tilt)])
        toward = np.minimum(axis @ normal, -0.15)
        hit = centre + axis * (-(centre @ normal) / toward)[:, None]
        lower = hit[:, 1] * np.cos(tilt) - hit[:, 2] * np.sin(tilt)
        hits.append(np.stack([-hit[:, 0] + sx, lower - sy], axis=1))
    middle = (hits[0] + hits[1]) / 2
    return middle * display.scale + (display.width / 2, 0)


class EyeModel:
    """`look` estimates; `bias` and `jitter` say how wrong it usually is; `learn` takes in a click."""

    def __init__(self, face: FaceShape, numbers: np.ndarray, display: Display, picture: tuple[int, int]) -> None:
        self.face, self.numbers, self.display, self.picture = face, numbers, display, picture
        self.open = 0.25
        self.bias = np.eye(2) * 100.0**2
        self.jitter = np.eye(2) * 50.0**2
        self._clicks: list[tuple[np.ndarray, np.ndarray]] = []
        self._usual = (np.zeros(6), np.ones(6))

    # Learning

    @classmethod
    def fit(
        cls, frames: np.ndarray, targets: np.ndarray, dots: np.ndarray, openness: np.ndarray, display: Display,
        picture: tuple[int, int], folds: int = 6,
    ) -> EyeModel:
        """`dots` tells which frames belong together; a dot watched while the head moved may be split in parts."""
        face = FaceShape.learn(frames, picture)
        prepared = _prepare(face, frames, picture)
        numbers = _solve(face, prepared, targets, display)
        model = cls(face, numbers, display, picture)
        model.open = float(np.median(openness))
        # Honest error: predict places the model was not shown.
        spots = np.unique(targets, axis=0, return_inverse=True)[1].ravel()
        order = np.random.default_rng(0).permutation(spots.max() + 1) % folds
        errors = np.empty((len(frames), 2))
        for fold in range(folds):
            out = order[spots] == fold
            if not out.any():
                continue
            other = _solve(face, [p[~out] for p in prepared], targets[~out], display, numbers)
            errors[out] = _meet(other, face.sockets, *(p[out] for p in prepared), display) - targets[out]
        middles = np.array([np.median(errors[dots == d], axis=0) for d in np.unique(dots)])
        size = np.hypot(*middles.T)
        trust = 1.0 / (1.0 + (size / (2.5 * np.median(size))) ** 2)
        model.bias = (middles.T * trust) @ middles / trust.sum() + np.eye(2) * 15.0**2
        within = np.concatenate([errors[dots == d] - np.median(errors[dots == d], axis=0) for d in np.unique(dots)])
        limit = np.quantile(np.abs(within), 0.95, axis=0)
        within = np.clip(within, -limit, limit)
        model.jitter = within.T @ within / len(within) + np.eye(2) * 10.0**2
        poses = _pose_numbers(prepared[0], prepared[1])
        model._usual = (np.median(poses, axis=0), np.maximum(poses.std(axis=0), [.05, .05, .05, 15, 15, 20]))
        return model

    @property
    def typical_error(self) -> float:
        return float(np.sqrt(np.trace(self.bias)))

    def points(self, frames: np.ndarray) -> np.ndarray:
        return _meet(self.numbers, self.face.sockets, *_prepare(self.face, frames, self.picture), self.display)

    # Looking

    def look(self, eyes: Eyes) -> Look:
        assert eyes.points is not None
        rotations, places, iris = _prepare(self.face, eyes.points[None], self.picture)
        point = _meet(self.numbers, self.face.sockets, rotations, places, iris, self.display)[0]
        away = (_pose_numbers(rotations, places)[0] - self._usual[0]) / self._usual[1]
        strange = max(float(np.mean(away**2)) - 1.0, 0.0)
        return Look(point - self._correction(point), float(np.sqrt(1.0 + 0.15 * strange)))

    def _correction(self, point: np.ndarray) -> np.ndarray:
        """What recent clicks nearby say is still wrong."""
        if not self._clicks:
            return np.zeros(2)
        at, off = (np.array(x) for x in zip(*self._clicks))
        age = np.arange(len(at))[::-1]
        weight = np.exp(-0.5 * np.sum((at - point) ** 2, axis=1) / 500.0**2) * 0.9**age
        return weight @ off / (weight.sum() + 1.0)

    def learn(self, eyes: list[Eyes], target: tuple[int, int]) -> EyeModel:
        point = np.median(self.points(np.array([e.points for e in eyes])), axis=0)
        new = object.__new__(EyeModel)
        new.__dict__.update(self.__dict__)
        new._clicks = [*self._clicks, (point, point - np.array(target, float))][-20:]
        return new

    def save(self, path: Path) -> None:
        d = self.display
        np.savez(
            path, kind="3d", face=self.face.points, numbers=self.numbers, bias=self.bias, jitter=self.jitter,
            open=self.open, usual=np.array(self._usual), picture=self.picture,
            display=[d.width, d.height, *d.millimetres],
        )

    @classmethod
    def load(cls, path: Path, display: Display) -> EyeModel | None:
        if not path.is_file():
            return None
        with np.load(path) as data:
            if "kind" not in data or tuple(data["display"][:2]) != (display.width, display.height):
                return None  # an older calibration, or another screen
            model = cls(FaceShape(data["face"]), data["numbers"], display, tuple(int(v) for v in data["picture"]))
            model.bias, model.jitter, model.open = data["bias"], data["jitter"], float(data["open"])
            model._usual = (data["usual"][0], data["usual"][1])
            return model

    def describe(self) -> str:
        return ", ".join(f"{n} {v:.2f}" for n, v in zip(_NAMES, self.numbers))


def _pose_numbers(rotations: np.ndarray, places: np.ndarray) -> np.ndarray:
    turns = np.array([cv2.Rodrigues(r)[0].ravel() for r in rotations])
    return np.concatenate([turns, places], axis=1)


def _prepare(face: FaceShape, frames: np.ndarray, picture: tuple[int, int]) -> list[np.ndarray]:
    poses = [face.pose(f, picture) for f in frames]
    # The centre and the four edge points of an iris agree on its middle better than the centre alone.
    iris = frames[:, _N:].reshape(len(frames), 2, 5, 3)[..., :2].mean(axis=2)
    return [np.array([p[0] for p in poses]), np.array([p[1] for p in poses]), _normalized(iris, picture)]


def _solve(face, prepared, targets, display: Display, start: np.ndarray = _START) -> np.ndarray:
    # Each place on the screen counts the same, however long it was watched; 60 pixels is a usual miss.
    _, where, counts = np.unique(targets, axis=0, return_inverse=True, return_counts=True)
    weight = np.sqrt(1.0 / counts[where.ravel()])[:, None] / 60.0

    def misses(numbers: np.ndarray) -> np.ndarray:
        off = (_meet(numbers, face.sockets, *prepared, display) - targets) * weight
        # Frames of glances elsewhere stop pulling once they are far off.
        size = np.linalg.norm(off, axis=1, keepdims=True) / (weight * 60.0)
        off = off * np.sqrt(np.log1p((size / 2.5) ** 2)) / np.maximum(size / 2.5, 1e-9)
        return np.concatenate([off.ravel(), (numbers - _START) / _VARY])

    return least_squares(misses, start, x_scale=_VARY, method="trf", max_nfev=60).x


def with_points(eyes: Eyes, landmarks: np.ndarray) -> Eyes:
    return replace(eyes, points=landmarks[KEPT])
