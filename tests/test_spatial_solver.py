#!/usr/bin/env python3
"""Integration and unit tests for P1-2 deterministic spatial solver & preflight verifier."""
from __future__ import annotations

import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.spatial_solver.preflight import (
    check_camera_occlusion,
    check_doorway_clearance,
    check_jump_kinematics,
    run_preflight_suite,
    verify_navmesh_connectivity,
)
from src.spatial_solver.schema import validate_scene_spec
from src.spatial_solver.solver import solve_scene


def make_room_spec() -> dict:
    return {
        "room_bounds_m": {"min": [0.0, 0.0, 0.0], "max": [6.0, 3.2, 5.0]},
        "entities": [
            {"id": "desk_01", "asset": "props/desk.glb", "size_m": [1.6, 0.75, 0.8], "rot_dof": "yaw_only"},
            {"id": "chair_01", "asset": "props/chair.glb", "size_m": [0.6, 0.90, 0.6], "rot_dof": "yaw_only"},
            {"id": "lamp_01", "asset": "props/lamp.glb", "size_m": [0.25, 0.45, 0.25], "rot_dof": "yaw_only"},
            {"id": "crate_01", "asset": "props/crate.glb", "size_m": [0.8, 0.80, 0.8], "rot_dof": "yaw_only"},
        ],
        "constraints": [
            {"id": "c1", "type": "grounded_on", "subject": "desk_01", "target": "floor"},
            {"id": "c2", "type": "flush_against", "subject": "desk_01", "target": "wall_north", "gap_m": 0.0},
            {"id": "c3", "type": "on_top_of", "subject": "lamp_01", "target": "desk_01", "margin_m": 0.1},
            {"id": "c4", "type": "facing", "subject": "chair_01", "target": "desk_01", "side": "front", "dist_m": [0.4, 0.8]},
            {"id": "c5", "type": "min_clearance", "subject": "crate_01", "target": ["desk_01", "chair_01"], "min_m": 1.2},
            {"id": "c6", "type": "within_zone", "subject": "ALL", "zone": "room_bounds_m"},
        ],
    }


class TestSpatialSolver(unittest.TestCase):
    def test_schema_rejects_euler_or_non_yaw_only(self) -> None:
        bad = make_room_spec()
        bad["entities"][0]["rot_dof"] = "free_3d"
        with self.assertRaises(ValueError):
            validate_scene_spec(bad)

        bad2 = make_room_spec()
        bad2["entities"][0]["euler_xyz"] = [0.1, 0.2, 0.3]
        with self.assertRaises(ValueError):
            validate_scene_spec(bad2)

    def test_6x5_room_colliding_initial_guess_converges_zero_collision(self) -> None:
        spec = make_room_spec()
        # Deliberately overlapping initial positions in XZ
        colliding_init = {
            "desk_01": [2.5, 1.0, 0.0],
            "chair_01": [2.5, 1.2, 0.0],
            "lamp_01": [2.5, 1.0, 0.0],
            "crate_01": [2.8, 1.5, 0.0],
        }
        sol = solve_scene(spec, initial_positions=colliding_init)
        self.assertTrue(sol["feasible"])
        self.assertTrue(sol["converged"], msg=f"final_loss={sol['final_loss']}")
        self.assertLess(sol["final_loss"], 1e-4)

        tr = sol["resolved_transforms"]
        # Desk flush against north wall (z_min == 0.0)
        self.assertAlmostEqual(tr["desk_01"]["aabb_min"][2], 0.0, places=3)
        # Lamp stacked directly on top of desk (y_base == 0.75)
        self.assertAlmostEqual(tr["lamp_01"]["position_m"][1], 0.75, places=4)

        # Full preflight check (collision + 5-point grounding + doorway + camera + navmesh)
        pf = run_preflight_suite(
            spec,
            tr,
            doorways=[{"id": "entry_door", "width_m": 1.4, "height_m": 2.2}],
            camera_checks=[{"camera_pos": [3.0, 2.2, 4.5], "target_id": "desk_01"}],
            nav_query={"spawn": [0.5, 0.0, 4.3], "goal": [4.5, 0.0, 1.0]},
        )
        self.assertTrue(pf["passed"], msg=f"Preflight failed: {pf['fail_reasons']}")
        self.assertTrue(pf["collision_and_grounding"]["passed"])
        self.assertTrue(pf["navmesh"]["reachable"])

    def test_infeasible_constraints_report_conflict_ids(self) -> None:
        bad = {
            "room_bounds_m": {"min": [0.0, 0.0, 0.0], "max": [3.0, 3.0, 3.0]},
            "entities": [
                {"id": "huge_desk", "asset": "props/desk.glb", "size_m": [4.0, 0.8, 1.0], "rot_dof": "yaw_only"},
                {"id": "crate_01", "asset": "props/crate.glb", "size_m": [0.8, 0.8, 0.8], "rot_dof": "yaw_only"},
            ],
            "constraints": [
                {"id": "c_zone", "type": "within_zone", "subject": "ALL", "zone": "room_bounds_m"},
                {"id": "c_clear", "type": "min_clearance", "subject": "crate_01", "target": ["huge_desk"], "min_m": 5.0},
            ],
        }
        sol = solve_scene(bad)
        self.assertFalse(sol["feasible"])
        self.assertIn("c_zone", sol["conflict_ids"])
        self.assertIn("c_clear", sol["conflict_ids"])

    def test_jump_kinematics_flat_vs_unreachable_2m(self) -> None:
        flat_ok = check_jump_kinematics(delta_h=0.0, gap_m=4.5)
        self.assertTrue(flat_ok["reachable"])
        self.assertAlmostEqual(flat_ok["h_apex_m"], 1.8349, places=2)
        self.assertAlmostEqual(flat_ok["d_safe_m"], 5.6238, places=1)

        too_wide = check_jump_kinematics(delta_h=0.0, gap_m=6.0)
        self.assertFalse(too_wide["reachable"])
        self.assertEqual(too_wide["reason"], "UNREACHABLE_JUMP")

        too_high = check_jump_kinematics(delta_h=2.0, gap_m=1.0)
        self.assertFalse(too_high["reachable"])
        self.assertEqual(too_high["reason"], "UNREACHABLE_JUMP")

    def test_doorway_and_camera_occlusion(self) -> None:
        dw_bad = check_doorway_clearance([{"id": "narrow_door", "width_m": 0.9, "height_m": 2.1}])
        self.assertFalse(dw_bad["passed"])

        resolved_mock = {
            "wall_block": {
                "size_m": [2.0, 2.0, 0.3],
                "position_m": [2.0, 0.0, 2.0],
                "yaw_rad": 0.0,
                "aabb_min": [1.0, 0.0, 1.85],
                "aabb_max": [3.0, 2.0, 2.15],
            },
            "chest": {
                "size_m": [0.6, 0.6, 0.6],
                "position_m": [2.0, 0.0, 0.5],
                "yaw_rad": 0.0,
                "aabb_min": [1.7, 0.0, 0.2],
                "aabb_max": [2.3, 0.6, 0.8],
            },
        }
        occ = check_camera_occlusion([2.0, 1.0, 4.0], "chest", resolved_mock)
        self.assertFalse(occ["passed"])
        self.assertTrue(occ["center_blocked"])
        self.assertIn("wall_block", occ["blocking_entities"])

    def test_navmesh_worker_wasm_or_fallback(self) -> None:
        spec = make_room_spec()
        sol = solve_scene(spec)
        nav = verify_navmesh_connectivity(spec, sol["resolved_transforms"], [0.5, 0.0, 4.3], [5.2, 0.0, 4.3])
        self.assertTrue(nav["reachable"], msg=nav)
        self.assertGreaterEqual(nav["waypoint_count"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
