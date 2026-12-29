from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .config import Point, Polygon


@dataclass(frozen=True, slots=True)
class Box:
    x1: float
    y1: float
    x2: float
    y2: float

    @property
    def center(self) -> tuple[float, float]:
        return ((self.x1 + self.x2) / 2.0, (self.y1 + self.y2) / 2.0)

    @property
    def area(self) -> float:
        return max(0.0, self.x2 - self.x1) * max(0.0, self.y2 - self.y1)

    def expanded(self, fraction: float) -> "Box":
        width = self.x2 - self.x1
        height = self.y2 - self.y1
        return Box(
            max(0.0, self.x1 - width * fraction),
            max(0.0, self.y1 - height * fraction),
            min(1.0, self.x2 + width * fraction),
            min(1.0, self.y2 + height * fraction),
        )

    def contains(self, point: tuple[float, float]) -> bool:
        x, y = point
        return self.x1 <= x <= self.x2 and self.y1 <= y <= self.y2


def point_in_polygon(point: tuple[float, float], polygon: Polygon) -> bool:
    x, y = point
    inside = False
    j = len(polygon) - 1
    for i, (xi, yi) in enumerate(polygon):
        xj, yj = polygon[j]
        intersects = ((yi > y) != (yj > y)) and (
            x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi
        )
        if intersects:
            inside = not inside
        j = i
    return inside


def intersection_over_union(left: Box, right: Box) -> float:
    x1 = max(left.x1, right.x1)
    y1 = max(left.y1, right.y1)
    x2 = min(left.x2, right.x2)
    y2 = min(left.y2, right.y2)
    intersection = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    union = left.area + right.area - intersection
    return 0.0 if union <= 0 else intersection / union


def euclidean_distance(left: Point, right: Point) -> float:
    dx = left[0] - right[0]
    dy = left[1] - right[1]
    return (dx * dx + dy * dy) ** 0.5


def _solve_linear_system(matrix: list[list[float]], rhs: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting for a square system."""
    n = len(rhs)
    aug = [row[:] + [rhs[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda row: abs(aug[row][col]))
        if abs(aug[pivot][col]) < 1e-12:
            raise ValueError("Homography point pairs are degenerate")
        if pivot != col:
            aug[col], aug[pivot] = aug[pivot], aug[col]
        pivot_val = aug[col][col]
        for j in range(col, n + 1):
            aug[col][j] /= pivot_val
        for row in range(n):
            if row == col:
                continue
            factor = aug[row][col]
            for j in range(col, n + 1):
                aug[row][j] -= factor * aug[col][j]
    return [aug[i][n] for i in range(n)]


@dataclass(frozen=True, slots=True)
class Homography2D:
    """Maps normalized image points onto a shared belt / ground plane."""

    matrix: tuple[float, float, float, float, float, float, float, float, float]

    @classmethod
    def from_point_pairs(cls, source: Sequence[Point], destination: Sequence[Point]) -> "Homography2D":
        if len(source) != 4 or len(destination) != 4:
            raise ValueError("Homography requires exactly four point pairs")
        rows: list[list[float]] = []
        rhs: list[float] = []
        for (x, y), (u, v) in zip(source, destination, strict=True):
            rows.append([x, y, 1.0, 0.0, 0.0, 0.0, -u * x, -u * y])
            rhs.append(u)
            rows.append([0.0, 0.0, 0.0, x, y, 1.0, -v * x, -v * y])
            rhs.append(v)
        solved = _solve_linear_system(rows, rhs)
        return cls(
            (
                solved[0],
                solved[1],
                solved[2],
                solved[3],
                solved[4],
                solved[5],
                solved[6],
                solved[7],
                1.0,
            )
        )

    @classmethod
    def from_image_quad(cls, image_quad: Sequence[Point]) -> "Homography2D":
        """Map a camera belt quad onto the shared unit square."""
        if len(image_quad) < 4:
            raise ValueError("beltImagePoints / inspection ROI needs at least four points")
        destination: tuple[Point, ...] = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
        return cls.from_point_pairs(tuple(image_quad[:4]), destination)

    def map_point(self, point: Point) -> Point:
        x, y = point
        m = self.matrix
        denom = m[6] * x + m[7] * y + m[8]
        if abs(denom) < 1e-12:
            raise ValueError("Homography projection is invalid at this point")
        u = (m[0] * x + m[1] * y + m[2]) / denom
        v = (m[3] * x + m[4] * y + m[5]) / denom
        return (u, v)
