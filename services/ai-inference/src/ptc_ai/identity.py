"""Cross-camera stable bale identity (bale-1, bale-2, ...).

Two modes (config `identity.mode`):

- ``belt_plane`` (trial default): project each box onto a shared belt plane via
  per-camera homography, match by belt distance + time, and only allocator
  cameras (detect/combined) may create new IDs. Non-allocators inherit via
  belt match or FIFO handoff.
- ``legacy_iou``: previous normalized-box IoU matching (instant rollback).

Detection cameras allocate and refresh IDs. Inspection cameras attach opening /
inspection signals onto the same global IDs via belt match, IoU, or FIFO handoff.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable, Mapping

from .geometry import Box, Homography2D, euclidean_distance, intersection_over_union

if TYPE_CHECKING:
    from .config import AiConfig, Point as ConfigPoint

Point = tuple[float, float]

IDENTITY_MODES = frozenset({"belt_plane", "legacy_iou"})


@dataclass(frozen=True, slots=True)
class CameraBeltProjection:
    camera_id: str
    homography: Homography2D
    can_allocate: bool
    order_index: int

    def project(self, box: Box) -> Point:
        return self.homography.map_point(box.center)


@dataclass(slots=True)
class _GlobalState:
    last_box: Box
    last_camera_id: str
    last_seen: float
    last_belt: Point | None = None
    inspected: bool = False


def _quad_from_points(points: Iterable[ConfigPoint]) -> tuple[Point, ...]:
    quad = tuple((float(x), float(y)) for x, y in points)
    if len(quad) >= 4:
        return quad[:4]
    if not quad:
        raise ValueError("Belt image quad requires at least one point")
    xs = [point[0] for point in quad]
    ys = [point[1] for point in quad]
    return (
        (min(xs), min(ys)),
        (max(xs), min(ys)),
        (max(xs), max(ys)),
        (min(xs), max(ys)),
    )


class BaleIdentityRegistry:
    """Assign consistent bale numbers across CAM-01..CAM-04."""

    def __init__(
        self,
        *,
        mode: str = "belt_plane",
        handoff_ttl_seconds: float = 45.0,
        cross_camera_iou: float = 0.12,
        inspect_iou: float = 0.08,
        belt_match_distance: float = 0.22,
        projections: Mapping[str, CameraBeltProjection] | None = None,
    ) -> None:
        if mode not in IDENTITY_MODES:
            raise ValueError(f"identity mode must be one of {sorted(IDENTITY_MODES)}")
        if handoff_ttl_seconds <= 0:
            raise ValueError("handoff_ttl_seconds must be positive")
        if belt_match_distance <= 0:
            raise ValueError("belt_match_distance must be positive")
        self.mode = mode
        self.handoff_ttl_seconds = handoff_ttl_seconds
        self.cross_camera_iou = cross_camera_iou
        self.inspect_iou = inspect_iou
        self.belt_match_distance = belt_match_distance
        self._projections = dict(projections or {})
        self._next_index = 1
        self._bindings: dict[tuple[str, str], str] = {}
        self._globals: dict[str, _GlobalState] = {}
        self._handoff: deque[tuple[str, float]] = deque()

    @classmethod
    def from_config(cls, config: "AiConfig") -> "BaleIdentityRegistry":
        identity = config.identity
        if identity.mode == "legacy_iou":
            return cls(
                mode="legacy_iou",
                handoff_ttl_seconds=identity.handoff_ttl_seconds,
                cross_camera_iou=identity.cross_camera_iou,
                inspect_iou=identity.inspect_iou,
                belt_match_distance=identity.belt_match_distance,
            )
        camera_ids = list(identity.camera_order) if identity.camera_order else sorted(config.cameras)
        missing = [camera_id for camera_id in camera_ids if camera_id not in config.cameras]
        if missing:
            raise ValueError(f"identity.cameraOrder references unknown cameras: {missing}")
        for camera_id in config.cameras:
            if camera_id not in camera_ids:
                camera_ids.append(camera_id)
        if identity.allocator_cameras:
            allocators = set(identity.allocator_cameras)
        else:
            allocators = {
                camera_id
                for camera_id, rois in config.cameras.items()
                if rois.role in {"detect", "combined"}
            }
        projections: dict[str, CameraBeltProjection] = {}
        for order_index, camera_id in enumerate(camera_ids):
            rois = config.cameras[camera_id]
            image_quad = _quad_from_points(rois.belt_image_points or rois.inspection)
            projections[camera_id] = CameraBeltProjection(
                camera_id=camera_id,
                homography=Homography2D.from_image_quad(image_quad),
                can_allocate=camera_id in allocators,
                order_index=order_index,
            )
        return cls(
            mode="belt_plane",
            handoff_ttl_seconds=identity.handoff_ttl_seconds,
            cross_camera_iou=identity.cross_camera_iou,
            inspect_iou=identity.inspect_iou,
            belt_match_distance=identity.belt_match_distance,
            projections=projections,
        )

    @property
    def allocated_count(self) -> int:
        return self._next_index - 1

    def _allocate(self) -> str:
        bale_id = f"bale-{self._next_index}"
        self._next_index += 1
        return bale_id

    def _can_allocate(self, camera_id: str) -> bool:
        if self.mode != "belt_plane":
            return True
        projection = self._projections.get(camera_id)
        if projection is None:
            return True
        return projection.can_allocate

    def _project_box(self, camera_id: str, box: Box) -> Point | None:
        projection = self._projections.get(camera_id)
        if projection is None:
            return None
        try:
            return projection.project(box)
        except ValueError:
            return None

    def _touch(
        self,
        bale_id: str,
        camera_id: str,
        box: Box,
        timestamp: float,
        belt: Point | None = None,
    ) -> None:
        projected = belt if belt is not None else self._project_box(camera_id, box)
        state = self._globals.get(bale_id)
        if state is None:
            self._globals[bale_id] = _GlobalState(box, camera_id, timestamp, projected)
            return
        state.last_box = box
        state.last_camera_id = camera_id
        state.last_seen = timestamp
        if projected is not None:
            state.last_belt = projected

    def _purge_handoff(self, timestamp: float) -> None:
        while self._handoff and timestamp - self._handoff[0][1] > self.handoff_ttl_seconds:
            self._handoff.popleft()

    def _match_cross_camera_iou(self, camera_id: str, box: Box, timestamp: float) -> str | None:
        best_id: str | None = None
        best_iou = self.cross_camera_iou
        for bale_id, state in self._globals.items():
            if state.last_camera_id == camera_id:
                continue
            if timestamp - state.last_seen > self.handoff_ttl_seconds:
                continue
            score = intersection_over_union(box, state.last_box)
            if score > best_iou:
                best_iou = score
                best_id = bale_id
        return best_id

    def _match_cross_camera_belt(
        self,
        camera_id: str,
        belt: Point,
        timestamp: float,
        *,
        max_distance: float | None = None,
    ) -> str | None:
        limit = self.belt_match_distance if max_distance is None else max_distance
        best_id: str | None = None
        best_distance = limit
        for bale_id, state in self._globals.items():
            if state.last_camera_id == camera_id:
                continue
            if timestamp - state.last_seen > self.handoff_ttl_seconds:
                continue
            if state.last_belt is None:
                continue
            distance = euclidean_distance(belt, state.last_belt)
            if distance <= best_distance:
                best_distance = distance
                best_id = bale_id
        return best_id

    def _take_handoff(self, camera_id: str, box: Box, timestamp: float) -> str | None:
        self._purge_handoff(timestamp)
        while self._handoff:
            candidate, _queued_at = self._handoff.popleft()
            state = self._globals.get(candidate)
            if state is None:
                continue
            if timestamp - state.last_seen > self.handoff_ttl_seconds:
                continue
            self._touch(candidate, camera_id, box, timestamp)
            return candidate
        return None

    def _oldest_active_uninspected(self, camera_id: str, box: Box, timestamp: float) -> str | None:
        active = [
            (bale_id, state)
            for bale_id, state in self._globals.items()
            if not state.inspected and timestamp - state.last_seen <= self.handoff_ttl_seconds
        ]
        if not active:
            return None
        active.sort(key=lambda item: item[1].last_seen)
        bale_id = active[0][0]
        self._touch(bale_id, camera_id, box, timestamp)
        return bale_id

    def resolve_detect(
        self,
        camera_id: str,
        local_track_id: str,
        box: Box,
        timestamp: float,
    ) -> str | None:
        """Map a local ByteTrack ID onto a stable global bale ID.

        Returns ``None`` in ``belt_plane`` mode when a non-allocator camera cannot
        inherit an existing ID (caller should skip starting a new session).
        """
        if not local_track_id.strip():
            raise ValueError("local_track_id is required")
        key = (camera_id, local_track_id)
        existing = self._bindings.get(key)
        if existing is not None:
            self._touch(existing, camera_id, box, timestamp)
            return existing

        belt = self._project_box(camera_id, box)
        matched: str | None = None
        if self.mode == "belt_plane" and belt is not None:
            matched = self._match_cross_camera_belt(camera_id, belt, timestamp)
        if matched is None:
            matched = self._match_cross_camera_iou(camera_id, box, timestamp)

        if matched is not None:
            self._bindings[key] = matched
            self._touch(matched, camera_id, box, timestamp, belt)
            return matched

        if self._can_allocate(camera_id):
            bale_id = self._allocate()
            self._bindings[key] = bale_id
            self._touch(bale_id, camera_id, box, timestamp, belt)
            return bale_id

        # Non-allocator: inherit via handoff / conveyor order; never mint a new ID.
        inherited = self._take_handoff(camera_id, box, timestamp)
        if inherited is None:
            inherited = self._oldest_active_uninspected(camera_id, box, timestamp)
        if inherited is None:
            return None
        self._bindings[key] = inherited
        self._touch(inherited, camera_id, box, timestamp, belt)
        return inherited

    def offer_handoff(self, bale_id: str, timestamp: float) -> None:
        """Queue a tracked bale for the next inspection-camera association."""
        if bale_id not in self._globals:
            return
        self._purge_handoff(timestamp)
        if any(item[0] == bale_id for item in self._handoff):
            return
        self._handoff.append((bale_id, timestamp))

    def mark_inspected(self, bale_id: str) -> None:
        state = self._globals.get(bale_id)
        if state is not None:
            state.inspected = True

    def resolve_inspect(self, camera_id: str, box: Box, timestamp: float) -> str | None:
        """Attach an inspection-camera detection to an existing global bale ID."""
        self._purge_handoff(timestamp)
        belt = self._project_box(camera_id, box)
        if self.mode == "belt_plane" and belt is not None:
            matched = self._match_cross_camera_belt(camera_id, belt, timestamp)
            if matched is not None:
                self._touch(matched, camera_id, box, timestamp, belt)
                return matched

        best_id: str | None = None
        best_iou = self.inspect_iou
        for bale_id, state in self._globals.items():
            if timestamp - state.last_seen > self.handoff_ttl_seconds:
                continue
            score = intersection_over_union(box, state.last_box)
            if score > best_iou:
                best_iou = score
                best_id = bale_id
        if best_id is not None:
            self._touch(best_id, camera_id, box, timestamp, belt)
            return best_id

        handed = self._take_handoff(camera_id, box, timestamp)
        if handed is not None:
            return handed
        return self._oldest_active_uninspected(camera_id, box, timestamp)
