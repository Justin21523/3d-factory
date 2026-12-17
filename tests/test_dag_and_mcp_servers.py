#!/usr/bin/env python3
"""End-to-end integration tests for P2-3:
  - asset_manifest.json v2 commercial_clean license guard
  - dag_orchestrator concurrency guard (<= 2), full Blender staging -> published flow, 3x retry -> quarantine
  - /mcp/create (5 tools) and /mcp/game (6 tools) registration & real callable execution
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.asset_factory.dag_orchestrator import (
    HeavyStageGuard,
    MAX_CONCURRENT_HEAVY_STAGES,
    get_concurrency_stats,
    reset_peak_concurrency,
    retry_asset_stage,
    submit_asset_job,
)
from src.asset_factory.manifest import (
    LicenseComplianceError,
    create_manifest,
    validate_manifest,
)
from src.mcp_servers import create_server, game_server

BLENDER_BIN = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")


def _generate_highpoly_prop_glb(out_glb: str) -> None:
    """Create a real manifold, grounded, UV-mapped subdivided cube prop via Blender 4.5 headless."""
    script = f"""
import bpy
from mathutils import Vector
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.5))
obj = bpy.context.active_object
obj.name = "TestCrate"
sub = obj.modifiers.new(name="Subsurf", type="SUBSURF")
sub.levels = 2
sub.render_levels = 2
bpy.ops.object.modifier_apply(modifier=sub.name)
bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
# Ground exactly to min_z == 0.0 after subsurf shrinkage
min_z = min((obj.matrix_world @ Vector(c)).z for c in obj.bound_box)
obj.location.z -= min_z
bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)
# Re-unwrap strictly inside [0, 1]^2 with margin
bpy.ops.object.mode_set(mode="EDIT")
bpy.ops.mesh.select_all(action="SELECT")
bpy.ops.uv.smart_project(angle_limit=1.15192, island_margin=0.03)
bpy.ops.uv.pack_islands(margin=0.02)
bpy.ops.object.mode_set(mode="OBJECT")
mat = bpy.data.materials.new(name="CrateMat")
mat.use_nodes = True
bsdf = mat.node_tree.nodes.get("Principled BSDF")
bsdf.inputs["Base Color"].default_value = (0.45, 0.35, 0.22, 1.0)
bsdf.inputs["Roughness"].default_value = 0.65
bsdf.inputs["Metallic"].default_value = 0.0
obj.data.materials.append(mat)
bpy.ops.export_scene.gltf(
    filepath={out_glb!r},
    export_format="GLB",
    export_apply=True,
    export_draco_mesh_compression_enable=False,
)
"""
    proc = subprocess.run(
        [BLENDER_BIN, "--background", "--factory-startup", "--python-exit-code", "1", "--python-expr", script],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if proc.returncode != 0 or not os.path.isfile(out_glb):
        raise RuntimeError(f"Failed to generate test prop GLB:\n{proc.stdout}\n{proc.stderr}")


class TestDagAndMcpServers(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp_root = tempfile.mkdtemp(prefix="p2_3_dag_mcp_")
        cls.artifacts_root = os.path.join(cls.tmp_root, "artifacts")
        cls.source_glb = os.path.join(cls.tmp_root, "source_crate_high.glb")
        _generate_highpoly_prop_glb(cls.source_glb)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp_root, ignore_errors=True)

    # --- manifest.py ---

    def test_manifest_blocks_non_commercial_markers(self) -> None:
        for bad_component, bad_license in (
            ("sonata", "CC-BY-NC-4.0"),
            ("Hunyuan 2.1", "Tencent-Community"),
            ("RMBG-2.0", "CC-BY-NC-4.0"),
        ):
            with self.subTest(component=bad_component):
                with self.assertRaises(LicenseComplianceError):
                    create_manifest(
                        asset_id="bad_asset",
                        category="prop",
                        profile="commercial_clean",
                        components=[bad_component],
                        licenses=[bad_license],
                    )

    def test_manifest_allows_mit_apache_chain(self) -> None:
        m = create_manifest(
            asset_id="clean_crate",
            category="prop",
            profile="commercial_clean",
            components=["trellis32", "blender-4.5"],
            licenses=["MIT", "GPL-3.0-tool-output-clean", "Apache-2.0"],
            prompt="wooden crate",
        )
        validate_manifest(m)
        self.assertEqual(m["schema_version"], "2.0.0")
        self.assertTrue(m["license_provenance"]["commercial_clean"])

    # --- dag_orchestrator.py ---

    def test_concurrency_guard_caps_at_two(self) -> None:
        self.assertLessEqual(MAX_CONCURRENT_HEAVY_STAGES, 2)
        reset_peak_concurrency()

        def worker() -> None:
            with HeavyStageGuard():
                time.sleep(0.12)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        stats = get_concurrency_stats()
        self.assertLessEqual(stats["peak_heavy_stages"], 2)
        self.assertEqual(stats["active_heavy_stages"], 0)

    def test_dag_full_prop_staging_to_published(self) -> None:
        state = submit_asset_job(
            input_path=self.source_glb,
            asset_id="pub_crate",
            category="prop",
            profile="commercial_clean",
            prompt="clean wooden crate",
            components=["trellis32"],
            licenses=["MIT"],
            target_tris=96,
            tex_size=256,
            cpu_fallback=True,
            mock_vlm=True,
            artifacts_root=self.artifacts_root,
            auto_run=True,
        )
        self.assertEqual(state["status"], "PUBLISHED", msg=str(state.get("last_error")))
        pub_dir = state["published_dir"]
        self.assertTrue(pub_dir and os.path.isdir(pub_dir))
        self.assertTrue(os.path.isfile(os.path.join(pub_dir, "asset_master.glb")))
        self.assertTrue(os.path.isfile(os.path.join(pub_dir, "asset_manifest.json")))

    def test_dag_three_retries_moves_to_quarantine(self) -> None:
        state = submit_asset_job(
            input_path=self.source_glb,
            asset_id="quarantine_crate",
            category="prop",
            profile="commercial_clean",
            components=["trellis32"],
            licenses=["MIT"],
            artifacts_root=self.artifacts_root,
            auto_run=False,
        )
        job_id = state["job_id"]
        from src.asset_factory.dag_orchestrator import MAX_STAGE_RETRIES

        # 工單規定單件重試上限 MAX_RETRIES = 2（原測試寫死 3 次）
        for i in range(1, MAX_STAGE_RETRIES + 1):
            state = retry_asset_stage(
                job_id,
                stage="tier2_vlm",
                artifacts_root=self.artifacts_root,
                force_fail=True,
            )
            self.assertEqual(state["retry_count"], i)

        self.assertEqual(state["status"], "QUARANTINE")
        q_dir = state["quarantine_dir"]
        self.assertTrue(q_dir and os.path.isdir(q_dir))
        self.assertIn(os.path.join("quarantine", "quarantine_crate"), q_dir)

    # --- MCP server registration & callable tests ---

    def test_mcp_tool_registries_complete(self) -> None:
        expected_create = {
            "submit_asset_job",
            "get_asset_job_status",
            "run_asset_qc",
            "retry_asset_stage",
            "export_engine_variants",
            "search_3d_assets",
            "submit_theme_kit",
            "build_character_vrm",
            "extract_video_mocap",
            "create_material_variant",
            "create_destructible_asset",
            "attach_socket_prop",
            "export_3d_print_stl",
            "diagnose_asset",
            "auto_repair_asset",
            "inspect_rig_and_motions",
            "edit_character_motion",
        }
        expected_game = {
            "export_validate_glb",
            "solve_spatial_layout",
            "validate_preflight_physics",
            "import_engine_asset",
            "run_deterministic_gates",
            "agent_bridge_rpc",
        }
        self.assertEqual(set(create_server.TOOL_REGISTRY.keys()), expected_create)
        self.assertEqual(set(game_server.TOOL_REGISTRY.keys()), expected_game)

    def test_mcp_callables_spatial_preflight_and_qc(self) -> None:
        spec = {
            "schema_version": "1.0.0",
            "room_bounds_m": {"min": [0.0, 0.0, 0.0], "max": [6.0, 3.0, 5.0]},
            "entities": [
                {"id": "table", "asset": "table.glb", "size_m": [1.2, 0.75, 0.8], "rot_dof": "yaw_only"},
                {"id": "chair", "asset": "chair.glb", "size_m": [0.5, 0.9, 0.5], "rot_dof": "yaw_only"},
            ],
            "constraints": [
                {"id": "c_clear", "type": "min_clearance", "subject": "chair", "target": "table", "min_m": 0.4},
            ],
        }
        solved = game_server.solve_spatial_layout(spec=spec, restarts=3)
        self.assertTrue(solved["feasible"])
        self.assertTrue(solved["converged"])

        pf = game_server.validate_preflight_physics(
            spec=spec,
            resolved=solved["resolved_transforms"],
            jumps=[{"delta_h": 0.0, "gap_m": 1.2, "v_jump": 5.5, "v_x_max": 5.0, "g": 9.81}],
        )
        self.assertTrue(pf["passed"], msg=str(pf.get("fail_reasons")))

        qc_out = os.path.join(self.tmp_root, "mcp_qc_report.json")
        qc_res = create_server.run_asset_qc(input_path=self.source_glb, out_path=qc_out, profile="prop")
        self.assertEqual(qc_res["exit_code"], 0, msg=str(qc_res.get("report")))
        self.assertTrue(qc_res["passed"])


if __name__ == "__main__":
    unittest.main()
