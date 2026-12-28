"""Eye measurements, and the probability map over the screen.

`features` reads the lids and iris from face landmarks. geometry.EyeModel turns them into a screen point and says
how wrong it usually is, split into jitter (averages out while the eye rests) and bias (does not). `GazeFilter`
keeps a probability for every cell of the screen. Eyes rest or jump, so each frame it mixes "still here" with
"jumped anywhere", then multiplies by how well each cell explains what the camera saw.
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

# MediaPipe face mesh indices: outer corner, inner corner, upper lid, lower lid, iris centre, iris left/right edge
_EYES = ((33, 133, 159, 145, 468, 469, 471), (263, 362, 386, 374, 473, 474, 476))
_TEMPLES, _FOREHEAD_CHIN = (234, 454), (10, 152)
CLOSED = 0.55
"""An eye this much less open than during calibration is blinking."""


@dataclass(frozen=True, slots=True)
class Eyes:
    vector: np.ndarray
    """ex, ey (iris in the eye, both eyes averaged), yaw, pitch, roll, face x, face y, closeness, openness"""
    points: np.ndarray | None = None
    """The landmarks the 3D model needs, in pixels."""

    @property
    def openness(self) -> float:
        return float(self.vector[8])


def features(points: np.ndarray, width: int, height: int) -> Eyes | None:
    """`points`: landmarks as (n, 3) pixels, z in the same scale as x."""
    iris: list[np.ndarray] = []
    opening: list[float] = []
    diameter: list[float] = []
    for outer, inner, upper, lower, centre, edge_a, edge_b in _EYES:
        a, b = points[outer, :2], points[inner, :2]
        if a[0] > b[0]:
            a, b = b, a  # both eyes measured left to right
        axis = b - a
        size = float(np.hypot(*axis))
        if size < 8:
            return None  # too far away, or turned to the side
        u = axis / size
        v = np.array([-u[1], u[0]])
        offset = points[centre, :2] - (a + b) / 2
        iris.append(np.array([offset @ u, offset @ v]) / size)
        opening.append(float((points[lower, :2] - points[upper, :2]) @ v) / size)
        diameter.append(float(np.hypot(*(points[edge_a, :2] - points[edge_b, :2]))))
    x_axis = points[_TEMPLES[1]] - points[_TEMPLES[0]]
    y_axis = points[_FOREHEAD_CHIN[1]] - points[_FOREHEAD_CHIN[0]]
    x_axis = x_axis / np.linalg.norm(x_axis)
    y_axis = y_axis / np.linalg.norm(y_axis)
    between = (points[33, :2] + points[263, :2]) / 2
    apart = float(np.hypot(*(points[263, :2] - points[33, :2])))
    ex, ey = np.mean(iris, axis=0)
    vector = np.array([
        ex, ey,
        np.arctan2(x_axis[2], x_axis[0]), np.arctan2(y_axis[2], y_axis[1]), np.arctan2(x_axis[1], x_axis[0]),
        between[0] / width - 0.5, between[1] / height - 0.5, np.log(apart / width), np.mean(opening),
    ])
    return Eyes(vector) if np.isfinite(vector).all() else None


@dataclass(frozen=True, slots=True)
class Look:
    """One frame's estimate in pixels, and how much worse than usual it is (1 = as in calibration)."""

    point: np.ndarray
    spread: float


class GazeFilter:
    """A probability for every cell of the screen, `belief`, summing to 1."""

    JUMPS_PER_SECOND = 3.0
    RADIUS = 120
    """`confidence` answers: how sure am I that you are looking within this many pixels of here?"""
    _DRIFT = 45.0  # pixels per square-root second while the eye rests
    _SURPRISE = 0.02  # how often the camera is simply wrong

    def __init__(self, screen: tuple[int, int], gaze_map, cell: int = 20) -> None:
        self.cell = cell
        self.shape = (-(-screen[1] // cell), -(-screen[0] // cell))
        self._y, self._x = np.mgrid[0 : self.shape[0], 0 : self.shape[1]] * float(cell) + cell / 2
        self.belief = np.full(self.shape, 1.0 / (self.shape[0] * self.shape[1]))
        self.use(gaze_map)

    def use(self, gaze_map) -> None:
        self.map = gaze_map
        # Frames share some of their jitter, so ten of them say less than ten independent ones would.
        self._noise = gaze_map.jitter * 3.0
        self._spread = 1.0
        self._kernels: dict[float, np.ndarray] = {}

    def _bias_kernel(self, bias: np.ndarray) -> np.ndarray:
        reach = int(np.ceil((3 * np.sqrt(np.linalg.eigvalsh(bias)[-1]) + self.RADIUS) / self.cell))
        reach = min(reach, max(self.shape))
        y, x = np.mgrid[-reach : reach + 1, -reach : reach + 1] * float(self.cell)
        offsets = np.stack([x, y], axis=-1)
        gauss = np.exp(-0.5 * np.einsum("...i,ij,...j", offsets, np.linalg.inv(bias), offsets))
        disk = (np.hypot(x, y) <= self.RADIUS).astype(float)
        return cv2.filter2D(gauss / gauss.sum(), -1, disk, borderType=cv2.BORDER_CONSTANT)

    def step(self, seconds: float, look: Look | None) -> None:
        """`look` is None while blinking or out of view: the belief then only spreads."""
        seconds = min(max(seconds, 0.001), 0.5)
        jump = 1.0 - np.exp(-self.JUMPS_PER_SECOND * seconds)
        sigma = max(self._DRIFT * np.sqrt(seconds) / self.cell, 0.3)
        stay = cv2.GaussianBlur(self.belief, (0, 0), sigma, borderType=cv2.BORDER_REFLECT)
        if look is not None:  # a strange head pose makes the map itself doubtful, however long the eye rests
            self._spread += 0.2 * (min(look.spread, 4.0) - self._spread)
        belief = (1.0 - jump) * stay + jump / belief_cells(self.shape)
        if look is not None:
            inverse = np.linalg.inv(self._noise * look.spread**2)
            limit = np.array([self.shape[1], self.shape[0]]) * self.cell
            point = np.clip(look.point, 0, limit)  # looking just past the edge still means the edge
            dx, dy = self._x - point[0], self._y - point[1]
            distance = inverse[0, 0] * dx * dx + 2 * inverse[0, 1] * dx * dy + inverse[1, 1] * dy * dy
            belief *= np.exp(-0.5 * distance) + self._SURPRISE
        self.belief = belief / belief.sum()

    def confidence(self) -> np.ndarray:
        """Per cell, the probability that the gaze is within RADIUS of it, calibration error included."""
        spread = round(self._spread * 4) / 4
        if spread not in self._kernels:
            self._kernels[spread] = self._bias_kernel(self.map.bias * spread**2)
        return np.clip(cv2.filter2D(self.belief, -1, self._kernels[spread], borderType=cv2.BORDER_CONSTANT), 0.0, 1.0)

    def chance(self) -> np.ndarray:
        """Per cell, the probability that the gaze is on it, calibration error included; sums to 1."""
        spread = max(self._spread, 1.0)
        sigma = np.sqrt(np.diag(self.map.bias)) * spread / self.cell
        blurred = cv2.GaussianBlur(
            self.belief, (0, 0), min(float(sigma[0]), 30.0), sigmaY=min(float(sigma[1]), 30.0),
            borderType=cv2.BORDER_REPLICATE,
        )
        return blurred / blurred.sum()

    def best(self) -> tuple[int, int, float]:
        """Where confidence peaks, and that confidence."""
        confidence = self.confidence()
        row, column = np.unravel_index(int(np.argmax(confidence)), self.shape)
        return int(self._x[row, column]), int(self._y[row, column]), float(confidence[row, column])


def belief_cells(shape: tuple[int, int]) -> int:
    return shape[0] * shape[1]
