import unittest

from ptc_ai.config import AiConfig
from ptc_ai.geometry import Box, Homography2D
from ptc_ai.identity import BaleIdentityRegistry, CameraBeltProjection


def _camera(role: str, inspection=None) -> dict:
    return {
        "role": role,
        "inspection": inspection
        or [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]],
        "accepted": [[0.7, 0.1], [1, 0.1], [1, 0.9], [0.7, 0.9]],
        "rejected": [[0, 0.1], [0.2, 0.1], [0.2, 0.9], [0, 0.9]],
        "scaleDisplay": [[0.8, 0], [1, 0], [1, 0.2], [0.8, 0.2]],
    }


class IdentityTests(unittest.TestCase):
    def test_detect_assigns_stable_bale_numbers(self):
        registry = BaleIdentityRegistry(mode="legacy_iou")
        box = Box(0.2, 0.2, 0.4, 0.4)
        first = registry.resolve_detect("CAM-01", "7", box, 1.0)
        again = registry.resolve_detect("CAM-01", "7", box, 1.1)
        second = registry.resolve_detect("CAM-01", "8", Box(0.6, 0.2, 0.8, 0.4), 1.2)
        self.assertEqual("bale-1", first)
        self.assertEqual("bale-1", again)
        self.assertEqual("bale-2", second)
        self.assertEqual(2, registry.allocated_count)

    def test_cross_camera_detect_reuses_id_by_iou(self):
        registry = BaleIdentityRegistry(mode="legacy_iou", cross_camera_iou=0.1)
        box = Box(0.2, 0.2, 0.5, 0.5)
        first = registry.resolve_detect("CAM-01", "1", box, 1.0)
        second = registry.resolve_detect("CAM-02", "99", Box(0.22, 0.22, 0.48, 0.48), 1.05)
        self.assertEqual(first, second)

    def test_inspect_uses_handoff_fifo(self):
        registry = BaleIdentityRegistry(mode="legacy_iou")
        box = Box(0.2, 0.2, 0.4, 0.4)
        bale_id = registry.resolve_detect("CAM-01", "1", box, 1.0)
        registry.offer_handoff(bale_id, 2.0)
        linked = registry.resolve_inspect("CAM-03", Box(0.7, 0.7, 0.9, 0.9), 2.5)
        self.assertEqual(bale_id, linked)

    def test_belt_plane_matches_different_image_boxes_same_belt_point(self):
        # CAM-01 and CAM-02 see the same belt location in different image regions.
        cam1 = Homography2D.from_point_pairs(
            ((0.0, 0.0), (0.5, 0.0), (0.5, 1.0), (0.0, 1.0)),
            ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)),
        )
        cam2 = Homography2D.from_point_pairs(
            ((0.5, 0.0), (1.0, 0.0), (1.0, 1.0), (0.5, 1.0)),
            ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)),
        )
        registry = BaleIdentityRegistry(
            mode="belt_plane",
            belt_match_distance=0.15,
            projections={
                "CAM-01": CameraBeltProjection("CAM-01", cam1, True, 0),
                "CAM-02": CameraBeltProjection("CAM-02", cam2, True, 1),
                "CAM-03": CameraBeltProjection("CAM-03", cam2, False, 2),
            },
        )
        # Image centers ~ (0.25, 0.5) and (0.75, 0.5) both map near belt (0.5, 0.5).
        first = registry.resolve_detect("CAM-01", "1", Box(0.15, 0.4, 0.35, 0.6), 1.0)
        second = registry.resolve_detect("CAM-02", "77", Box(0.65, 0.4, 0.85, 0.6), 1.05)
        self.assertEqual("bale-1", first)
        self.assertEqual("bale-1", second)
        self.assertEqual(1, registry.allocated_count)

    def test_belt_plane_inspect_camera_does_not_allocate(self):
        cam = Homography2D.from_image_quad(((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)))
        registry = BaleIdentityRegistry(
            mode="belt_plane",
            projections={
                "CAM-01": CameraBeltProjection("CAM-01", cam, True, 0),
                "CAM-03": CameraBeltProjection("CAM-03", cam, False, 1),
            },
        )
        alone = registry.resolve_detect("CAM-03", "9", Box(0.2, 0.2, 0.4, 0.4), 1.0)
        self.assertIsNone(alone)
        self.assertEqual(0, registry.allocated_count)

        created = registry.resolve_detect("CAM-01", "1", Box(0.2, 0.2, 0.4, 0.4), 1.0)
        registry.offer_handoff(created, 2.0)
        inherited = registry.resolve_detect("CAM-03", "42", Box(0.7, 0.7, 0.9, 0.9), 2.5)
        self.assertEqual(created, inherited)
        self.assertEqual(1, registry.allocated_count)

    def test_from_config_builds_belt_plane_registry(self):
        config = AiConfig.from_dict(
            {
                "versions": {"model": "m", "rules": "r", "config": "c"},
                "identity": {
                    "mode": "belt_plane",
                    "cameraOrder": ["CAM-01", "CAM-03"],
                    "allocatorCameras": ["CAM-01"],
                },
                "cameras": {
                    "CAM-01": _camera("detect"),
                    "CAM-03": _camera("inspect"),
                },
            }
        )
        registry = BaleIdentityRegistry.from_config(config)
        self.assertEqual("belt_plane", registry.mode)
        self.assertTrue(registry._projections["CAM-01"].can_allocate)
        self.assertFalse(registry._projections["CAM-03"].can_allocate)

    def test_from_config_legacy_rollback(self):
        config = AiConfig.from_dict(
            {
                "cameras": {"CAM-01": _camera("detect")},
                "identity": {"mode": "legacy_iou"},
            }
        )
        registry = BaleIdentityRegistry.from_config(config)
        self.assertEqual("legacy_iou", registry.mode)
        self.assertEqual({}, registry._projections)


class HomographyTests(unittest.TestCase):
    def test_unit_square_identity(self):
        homography = Homography2D.from_image_quad(((0, 0), (1, 0), (1, 1), (0, 1)))
        self.assertAlmostEqual(0.25, homography.map_point((0.25, 0.5))[0], places=5)
        self.assertAlmostEqual(0.5, homography.map_point((0.25, 0.5))[1], places=5)


if __name__ == "__main__":
    unittest.main()
