import math
import unittest
from unittest import mock

from src.world_factory import route_planner as rp
from src.world_factory import world_qc_runner as qc


class RoutePlannerTests(unittest.TestCase):
    def _grid(self):
        g = rp.ObstacleGrid((-40.0, -40.0, 40.0, 40.0))
        g.add_box(0.0, 0.0, 10.0, 10.0, 0.3, rp.DEFAULT_CLEARANCE_M)  # 噴泉擋在正中間
        return g

    def test_route_never_enters_inflated_obstacle_and_detours(self):
        g = self._grid()
        res = rp.plan_route(g, [(-30.0, 0.0), (0.0, 0.0), (30.0, 0.0)])
        self.assertTrue(res["all_points_clear"])
        self.assertEqual(res["unreachable"], [])
        self.assertTrue(any(m.get("moved_to") for m in res["waypoints_moved"]))  # 中心航點被推出障礙
        for x, z in res["points"]:
            self.assertGreater(math.hypot(x, z), 5.0)
        self.assertGreaterEqual(res["span_m"], 59.0)

    def test_enclosed_target_reported_unreachable(self):
        g = rp.ObstacleGrid((-20.0, -20.0, 20.0, 20.0))
        for k in range(4):  # 四面牆圍住 (10, 10)
            ang = k * math.pi / 2
            g.add_box(10 + 4 * math.cos(ang), 10 + 4 * math.sin(ang), 1.0 if k % 2 == 0 else 9.0, 9.0 if k % 2 == 0 else 1.0, 0.0, 0.0)
        res = rp.plan_route(g, [(-15.0, -15.0), (10.0, 10.0)])
        self.assertEqual(len(res["unreachable"]), 1)

    def test_footprint_scales_by_target_height(self):
        with mock.patch.object(rp, "glb_dims", return_value=(2.0, 4.0, 1.0)):
            self.assertEqual(rp.footprint_from_glb("x.glb", 8.0), (4.0, 2.0))


class WorldVlmAuditGateTests(unittest.TestCase):
    CLEAN = {k: False for k in qc.WORLD_AUDIT_FLAGS} | {"defects": []}

    def test_any_flag_on_any_frame_fails(self):
        bad = dict(self.CLEAN, floating_buildings=True)
        with mock.patch.object(qc, "_vlm_audit_frame", side_effect=[self.CLEAN, bad, self.CLEAN, self.CLEAN]):
            res = qc._vlm_audit_walkthrough(["a.jpg", "b.jpg", "c.jpg", "d.jpg"])
        self.assertFalse(res["ok"])

    def test_invalid_output_fails_and_is_counted(self):
        with mock.patch.object(qc, "_vlm_audit_frame", side_effect=[self.CLEAN, ValueError("VLM_OUTPUT_INVALID"), self.CLEAN, self.CLEAN]):
            res = qc._vlm_audit_walkthrough(["a", "b", "c", "d"])
        self.assertFalse(res["ok"])
        self.assertEqual(res["vlm_output_invalid"], 1)

    def test_four_clean_frames_pass(self):
        with mock.patch.object(qc, "_vlm_audit_frame", return_value=self.CLEAN):
            self.assertTrue(qc._vlm_audit_walkthrough(["a", "b", "c", "d"])["ok"])

    def test_browser_never_selects_vulkan(self):
        _exe, args = qc._browser_launch_spec()
        self.assertNotIn("--use-angle=vulkan", args)


if __name__ == "__main__":
    unittest.main()
