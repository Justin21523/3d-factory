"""v25 五主題大考後的修正回歸測試。

- 修復階段面數保留率保護（楓樹 27598 → 13 tris 卻過 Tier-1）
- 建物路線淨空 / 可進入觸發半徑依實際占地（珊瑚 roofFade=False、女巫/精靈相機貼牆）
- three.js 跟隨相機補光（火山主題深色建物被壓成全黑剪影）
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class RepairRetentionGuardTest(unittest.TestCase):
    def _export(self, mesh, d, name):
        p = os.path.join(d, name)
        mesh.export(p)
        return p

    def test_rejects_catastrophic_face_loss(self):
        import trimesh

        from src.asset_factory import dag_orchestrator as dag

        with tempfile.TemporaryDirectory() as d:
            big = self._export(trimesh.creation.icosphere(subdivisions=5), d, "big.glb")  # 20480 faces
            tiny = self._export(trimesh.creation.box(), d, "tiny.glb")  # 12 faces
            self.assertFalse(dag._repair_retained_enough(big, tiny))
            self.assertFalse(dag._repair_retained_enough(big, tiny, expected_faces=11900))

    def test_accepts_normal_decimation(self):
        import trimesh

        from src.asset_factory import dag_orchestrator as dag

        with tempfile.TemporaryDirectory() as d:
            big = self._export(trimesh.creation.icosphere(subdivisions=5), d, "big.glb")  # 20480
            mid = self._export(trimesh.creation.icosphere(subdivisions=4), d, "mid.glb")  # 5120
            # 減面上限 cap*0.85 = 5100：5120 面完全合理
            self.assertTrue(dag._repair_retained_enough(big, mid, expected_faces=5100))
            # 沒有預期值時以輸入面數為準：5120/20480 = 25% < 40% → 拒絕
            self.assertFalse(dag._repair_retained_enough(big, mid))

    def test_unreadable_does_not_block(self):
        from src.asset_factory import dag_orchestrator as dag

        self.assertTrue(dag._repair_retained_enough("/nonexistent/a.glb", "/nonexistent/b.glb"))


class WorldClearanceConstantsTest(unittest.TestCase):
    def test_building_clearance_larger_than_prop_clearance(self):
        from src.world_factory import world_theme_compiler as wtc
        from src.world_factory.route_planner import DEFAULT_CLEARANCE_M

        self.assertGreater(wtc.BUILDING_CLEARANCE_M, DEFAULT_CLEARANCE_M)
        # 觸發半徑 = 半占地 + 淨空 + 餘裕，必須大於造訪點最遠距離（半占地 + 淨空 + 0.6）+ 1 m 餘裕
        self.assertGreater(wtc.ENTERABLE_TRIGGER_MARGIN_M, 0.6 + 1.0)


class CameraFillLightTest(unittest.TestCase):
    def test_threejs_template_has_camera_follow_fill(self):
        src = open(os.path.join(ROOT, "src", "world_factory", "navmesh_and_engines.py"), encoding="utf-8").read()
        self.assertIn("const camFill = new THREE.DirectionalLight", src)
        self.assertIn("camFill.position.set(camera.position.x", src)
        self.assertIn("camFill.target.position.set(", src)
        self.assertIn("new THREE.AmbientLight(0xffffff, Number(tv.ambient_floor", src)

    def test_camera_push_out_is_iterative_with_fallback(self):
        src = open(os.path.join(ROOT, "src", "world_factory", "navmesh_and_engines.py"), encoding="utf-8").read()
        self.assertIn("for (let pass = 0; pass < 4; pass++)", src)
        self.assertIn("staticColliderBoxes.some((bx) => bx.containsPoint(camera.position))", src)


class VisitReachabilityTest(unittest.TestCase):
    def test_visit_uses_ruins_anchor_and_final_grid_recheck(self):
        src = open(os.path.join(ROOT, "src", "world_factory", "world_theme_compiler.py"), encoding="utf-8").read()
        # 可達性以遺跡入口為錨點（不是常被包成封閉小區的噴泉中心）
        self.assertIn("reach_anchor = grid.nearest_free(ruins_center_x - 5.0, ruins_center_z)", src)
        self.assertNotIn("start_free = grid.nearest_free(*raw_wps[0])", src)
        # 最終路線後重驗造訪點並在最終障礙格上重挑
        self.assertIn('visit_info["final_grid_retry"]', src)
        self.assertIn('visit_info["route_hits_trigger"]', src)
        # 路燈用建物等級淨空、距離量到路線線段
        self.assertIn("clear=BUILDING_CLEARANCE_M", src)
        self.assertIn("def _dist_to_route(", src)

    def test_fountain_pocket_does_not_block_visit(self):
        """噴泉中心被障礙包住時，從遺跡錨點仍可找到造訪點。"""
        from src.world_factory.route_planner import ObstacleGrid

        g = ObstacleGrid((-40.0, -40.0, 40.0, 40.0))
        # 用四個盒子把 (0,0) 周圍封死，形成封閉小區
        for x, z, w, d in ((0, 4, 10, 1.0), (0, -4, 10, 1.0), (4, 0, 1.0, 10), (-4, 0, 1.0, 10)):
            g.add_box(x, z, w, d, 0.0, 0.3)
        pocket = g.nearest_free(0.0, 0.0)
        anchor = g.nearest_free(-30.0, 0.0)
        target = (20.0, 20.0)
        self.assertIsNone(g.astar(pocket, target))
        self.assertIsNotNone(g.astar(anchor, target))


if __name__ == "__main__":
    unittest.main()
