from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

Point = tuple[float, float]
Polygon = tuple[Point, ...]


def _polygon(value: Any, name: str) -> Polygon:
    if not isinstance(value, list) or len(value) < 3:
        raise ValueError(f"{name} must contain at least three points")
    points: list[Point] = []
    for item in value:
        if not isinstance(item, list) or len(item) != 2:
            raise ValueError(f"{name} points must be [x, y]")
        x, y = float(item[0]), float(item[1])
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            raise ValueError(f"{name} coordinates must be normalized to 0..1")
        points.append((x, y))
    return tuple(points)


CAMERA_ROLES = frozenset({"detect", "inspect", "combined"})
IDENTITY_MODES = frozenset({"belt_plane", "legacy_iou"})
# Recommended production layout (set explicitly in camera config):
# CAM-01/CAM-02 = detect, CAM-03/CAM-04 = inspect.


@dataclass(frozen=True, slots=True)
class CameraRois:
    inspection: Polygon
    accepted: Polygon
    rejected: Polygon
    scale_display: Polygon
    entry: Polygon | None = None
    grading: Polygon | None = None
    role: str = "combined"
    belt_image_points: Polygon | None = None

    @property
    def entry_zone(self) -> Polygon:
        """Physical entry ROI, falling back to the legacy inspection ROI."""
        return self.entry or self.inspection

    @property
    def grading_zone(self) -> Polygon:
        """Physical grading ROI, falling back to the legacy inspection ROI."""
        return self.grading or self.inspection


@dataclass(frozen=True, slots=True)
class IdentityConfig:
    """Cross-camera bale ID fusion.

    Set ``mode`` to ``legacy_iou`` to roll back the belt-plane trial.
    """

    mode: str = "belt_plane"
    handoff_ttl_seconds: float = 45.0
    cross_camera_iou: float = 0.12
    inspect_iou: float = 0.08
    belt_match_distance: float = 0.22
    camera_order: tuple[str, ...] = ()
    allocator_cameras: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Thresholds:
    min_observation_confidence: float = 0.55
    detect_min_confidence: float = 0.50
    inspect_min_confidence: float = 0.40
    hand_min_contact_seconds: float = 2.0
    hand_min_motion: float = 0.04
    grading_min_seconds: float = 0.5
    inspection_min_seconds: float = 0.5
    ocr_min_confidence: float = 0.70
    ocr_stable_frames: int = 3
    ocr_tolerance: float = 0.05
    session_timeout_seconds: float = 180.0


@dataclass(frozen=True, slots=True)
class ReleaseVersions:
    model: str
    rules: str
    config: str
    roi: str
    ocr: str
    dataset: str


@dataclass(frozen=True, slots=True)
class AiConfig:
    versions: ReleaseVersions
    cameras: dict[str, CameraRois]
    thresholds: Thresholds
    identity: IdentityConfig = IdentityConfig()
    weight_unit: str = "kg"
    weight_pattern: str = r"\d+(?:\.\d+)?"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AiConfig":
        versions_data = data.get("versions") or {}
        config_version = str(versions_data.get("config") or "config-v1")
        versions = ReleaseVersions(
            model=str(versions_data.get("model") or "untrained"),
            rules=str(versions_data.get("rules") or "rules-v1"),
            config=config_version,
            roi=str(versions_data.get("roi") or config_version),
            ocr=str(versions_data.get("ocr") or "ocr-unversioned"),
            dataset=str(versions_data.get("dataset") or "dataset-unfrozen"),
        )
        camera_data = data.get("cameras")
        if not isinstance(camera_data, dict) or not camera_data:
            raise ValueError("At least one camera configuration is required")
        cameras: dict[str, CameraRois] = {}
        for camera_id, raw in camera_data.items():
            if not isinstance(raw, dict):
                raise ValueError(f"Camera {camera_id} configuration must be an object")
            camera_key = str(camera_id)
            inspection = _polygon(raw.get("inspection"), f"{camera_id}.inspection")
            entry_raw = raw.get("entry")
            grading_raw = raw.get("grading")
            belt_raw = raw.get("beltImagePoints")
            role_raw = raw.get("role", "combined")
            role = str(role_raw).strip().lower()
            if role not in CAMERA_ROLES:
                raise ValueError(
                    f"Camera {camera_id} role must be one of {sorted(CAMERA_ROLES)}"
                )
            cameras[camera_key] = CameraRois(
                inspection=inspection,
                accepted=_polygon(raw.get("accepted"), f"{camera_id}.accepted"),
                rejected=_polygon(raw.get("rejected"), f"{camera_id}.rejected"),
                scale_display=_polygon(raw.get("scaleDisplay"), f"{camera_id}.scaleDisplay"),
                entry=_polygon(entry_raw, f"{camera_id}.entry") if entry_raw is not None else None,
                grading=_polygon(grading_raw, f"{camera_id}.grading") if grading_raw is not None else None,
                role=role,
                belt_image_points=(
                    _polygon(belt_raw, f"{camera_id}.beltImagePoints") if belt_raw is not None else None
                ),
            )
        threshold_data = data.get("thresholds") or {}
        thresholds = Thresholds(
            min_observation_confidence=float(threshold_data.get("minObservationConfidence", 0.55)),
            detect_min_confidence=float(threshold_data.get("detectMinConfidence", 0.50)),
            inspect_min_confidence=float(threshold_data.get("inspectMinConfidence", 0.40)),
            hand_min_contact_seconds=float(threshold_data.get("handMinContactSeconds", 2.0)),
            hand_min_motion=float(threshold_data.get("handMinMotion", 0.04)),
            grading_min_seconds=float(threshold_data.get("gradingMinSeconds", 0.5)),
            inspection_min_seconds=float(threshold_data.get("inspectionMinSeconds", 0.5)),
            ocr_min_confidence=float(threshold_data.get("ocrMinConfidence", 0.70)),
            ocr_stable_frames=int(threshold_data.get("ocrStableFrames", 3)),
            ocr_tolerance=float(threshold_data.get("ocrTolerance", 0.05)),
            session_timeout_seconds=float(threshold_data.get("sessionTimeoutSeconds", 180.0)),
        )
        identity_data = data.get("identity") or {}
        if not isinstance(identity_data, dict):
            raise ValueError("identity configuration must be an object")
        mode = str(identity_data.get("mode") or "belt_plane").strip().lower()
        if mode not in IDENTITY_MODES:
            raise ValueError(f"identity.mode must be one of {sorted(IDENTITY_MODES)}")
        camera_order_raw = identity_data.get("cameraOrder") or []
        allocator_raw = identity_data.get("allocatorCameras") or []
        if not isinstance(camera_order_raw, list) or not isinstance(allocator_raw, list):
            raise ValueError("identity.cameraOrder and identity.allocatorCameras must be arrays")
        identity = IdentityConfig(
            mode=mode,
            handoff_ttl_seconds=float(identity_data.get("handoffTtlSeconds", 45.0)),
            cross_camera_iou=float(identity_data.get("crossCameraIou", 0.12)),
            inspect_iou=float(identity_data.get("inspectIou", 0.08)),
            belt_match_distance=float(identity_data.get("beltMatchDistance", 0.22)),
            camera_order=tuple(str(item) for item in camera_order_raw),
            allocator_cameras=tuple(str(item) for item in allocator_raw),
        )
        return cls(
            versions=versions,
            cameras=cameras,
            thresholds=thresholds,
            identity=identity,
            weight_unit=str(data.get("weightUnit") or "kg"),
            weight_pattern=str(data.get("weightPattern") or r"\d+(?:\.\d+)?"),
        )

    @classmethod
    def load(cls, path: str | Path) -> "AiConfig":
        with Path(path).open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            raise ValueError("Configuration root must be an object")
        return cls.from_dict(data)
