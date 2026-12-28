"""A simulated person whose head really moves, seen through a simulated webcam. Face, eyes, camera and screen all
differ from what the model assumes, and the landmarks have both jitter and lasting mistakes."""
from __future__ import annotations

import cv2
import numpy as np

from leto.gaze import Eyes, features
from leto.geometry import IRIS, RIGID, Display, with_points

DISPLAY = Display(1920, 1200, (301.0, 188.0))
PICTURE = (1280, 720)


class Person3D:
    def __init__(self, seed: int = 0, jitter: float = 0.35, lasting: float = 0.4, depth: float = 2.0) -> None:
        r = self.random = np.random.default_rng(seed)
        self.jitter, self.depth = jitter, depth
        self.focal = PICTURE[0] * r.normal(0.85, 0.05)
        self.sit = np.array([r.normal(0, 25), r.normal(40, 25), r.normal(560, 40)])
        angle, side = r.uniform(-1, 1, len(RIGID)), r.uniform(-1, 1, len(RIGID))
        face = np.stack([65 * side, 60 * angle - 5, 55 * side**2 + 10 * angle**2 - 5 + r.normal(0, 4, len(RIGID))], 1)
        face[4:12, 0] *= 0.1
        face[4:12, 2] -= 18  # the nose
        face[:4] = [[-46, 0, 6], [-17, 1, 3], [17, 1, 3], [46, 0, 6]]
        self.face = face
        self.wrong = r.normal(0, lasting, (478, 2))
        self.kappa = np.array([[r.normal(.07, .02), r.normal(.02, .02)], [r.normal(-.07, .02), r.normal(.02, .02)]])
        self.balls = np.array([[-31.5, r.normal(0, 1), r.normal(11, 1.5)], [31.5, r.normal(0, 1), r.normal(11, 1.5)]])
        self.radius = r.normal(10.5, 0.4)
        self.tilt, self.drop, self.shift = r.normal(0, .03), r.normal(8, 2), r.normal(0, 3)
        self.lid = r.uniform(0.7, 0.95)  # the lid hides the iris's edge, so it seems to move less up and down

    def eyes(self, target, turn=(0.0, 0.0, 0.0), move=(0.0, 0.0, 0.0)) -> Eyes:
        rotate = cv2.Rodrigues(np.array(turn, float))[0]
        place = self.sit + move
        x, y = target[0] / DISPLAY.scale[0], target[1] / DISPLAY.scale[1]
        aim = np.array([
            DISPLAY.millimetres[0] / 2 - x + self.shift, (y + self.drop) * np.cos(self.tilt),
            -(y + self.drop) * np.sin(self.tilt),
        ])
        points = np.zeros((478, 3))

        def show(p):
            return [PICTURE[0] / 2 + self.focal * p[0] / p[2], PICTURE[1] / 2 + self.focal * p[1] / p[2],
                    self.focal * (p[2] - place[2]) / place[2] * 0.9]

        for i, p in zip(RIGID, self.face):
            points[i] = show(place + rotate @ p)
        points[10], points[152] = show(place + rotate @ [0, -70, 5]), show(place + rotate @ [0, 110, 5])
        for e, lids in enumerate(((159, 145), (386, 374))):
            centre = place + rotate @ self.balls[e]
            gaze = rotate.T @ ((aim - centre) / np.linalg.norm(aim - centre))
            yaw, pitch = np.arctan2(gaze[0], -gaze[2]) - self.kappa[e, 0], np.arcsin(gaze[1]) - self.kappa[e, 1]
            pitch *= self.lid
            axis = np.array([np.sin(yaw) * np.cos(pitch), np.sin(pitch), -np.cos(yaw) * np.cos(pitch)])
            iris = centre + rotate @ (axis * self.radius)
            for i, o in zip(IRIS[e], ((0, 0), (5.85, 0), (0, -5.85), (-5.85, 0), (0, 5.85))):
                points[i] = show(iris + [*o, 0])
            socket = self.balls[e] * [1, 0, 0]
            points[lids[0]] = show(place + rotate @ (socket + [0, -4.5 + 8 * max(pitch, 0), 0]))
            points[lids[1]] = show(place + rotate @ (socket + [0, 5.5, 0]))
        points[:, :2] += self.wrong + self.random.normal(0, self.jitter, (478, 2))
        points[:, 2] += self.random.normal(0, self.depth, 478)
        found = features(points, *PICTURE)
        assert found is not None
        return with_points(found, points)

    def sway(self, amount: float = 1.0):
        """A random head pose: up to some 12 degrees and a few centimetres."""
        r = self.random
        return {"turn": r.uniform(-1, 1, 3) * (.18, .22, .08) * amount, "move": r.uniform(-1, 1, 3) * (45, 25, 50) * amount}
