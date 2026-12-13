#!/usr/bin/env python3
"""Offline unit tests for P2-4A multimodal 3D generator dispatcher & DAG wiring."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.asset_factory.dag_orchestrator import submit_asset_job
from src.asset_factory.generators.dispatcher import (
    GeneratorLicenseError,
    build_generation_command,
    infer_input_mode,
    resolve_route,
)


class TestGeneratorDispatcher(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp_root = tempfile.mkdtemp(prefix="p2_4a_gen_")
        cls.ref1 = os.path.join(cls.tmp_root, "front.png")
        cls.ref2 = os.path.join(cls.tmp_root, "left.png")
        for p in (cls.ref1, cls.ref2):
            with open(p, "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\n")

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp_root, ignore_errors=True)

    def test_three_input_modes_and_part_split_routing(self) -> None:
        self.assertEqual(infer_input_mode(prompt="wooden crate"), "text_to_3d")
        self.assertEqual(infer_input_mode(reference_images=[self.ref1]), "image_to_3d")
        self.assertEqual(infer_input_mode(reference_images=[self.ref1, self.ref2]), "multiview_to_3d")

        r_txt = resolve_route(input_mode="text_to_3d", profile="commercial_clean")
        self.assertEqual(r_txt["mesh_engine"], "trellis32")
        self.assertEqual(r_txt["bg_remover"], "birefnet")

        r_img = resolve_route(input_mode="image_to_3d", mesh_engine="pixal3d", profile="commercial_clean")
        self.assertEqual(r_img["mesh_engine"], "pixal3d")

        r_mv = resolve_route(input_mode="multiview_to_3d", profile="commercial_clean")
        self.assertEqual(r_mv["mesh_engine"], "pixal3d_mv")

        r_split = resolve_route(input_mode="multiview_to_3d", part_split=True, profile="commercial_clean")
        self.assertEqual(r_split["mesh_engine"], "partcrafter")
        self.assertEqual(r_split["backend"], "partcrafter")

    def test_commercial_clean_blocks_non_commercial_engines_and_bg(self) -> None:
        for bad_engine in ("hunyuan21", "hunyuan2mv", "xpart", "partpacker", "sonata"):
            with self.subTest(engine=bad_engine):
                with self.assertRaises(GeneratorLicenseError):
                    resolve_route(input_mode="image_to_3d", mesh_engine=bad_engine, profile="commercial_clean")

        with self.assertRaises(GeneratorLicenseError):
            resolve_route(input_mode="image_to_3d", mesh_engine="trellis32", bg_remover="RMBG-2.0", profile="commercial_clean")

    def test_personal_unrestricted_allows_all_engines_and_partcrafter_paint(self) -> None:
        r_hy = resolve_route(input_mode="image_to_3d", mesh_engine="hunyuan21", profile="personal_unrestricted")
        self.assertEqual(r_hy["mesh_engine"], "hunyuan21")

        spec_pc = build_generation_command(
            asset_id="pc_unrestricted",
            out_glb=os.path.join(self.tmp_root, "pc_u.glb"),
            work_dir=os.path.join(self.tmp_root, "pc_u_work"),
            reference_images=[self.ref1],
            mesh_engine="partcrafter",
            profile="personal_unrestricted",
        )
        self.assertNotIn("--no-paint", spec_pc["command"])

    def test_gpu_lease_command_wrapping(self) -> None:
        # ComfyUI-backed job defaults to HIGH so gpu-lease doesn't self-preempt on comfy_queue_nonempty
        spec = build_generation_command(
            asset_id="iron_chest",
            out_glb=os.path.join(self.tmp_root, "chest.glb"),
            work_dir=os.path.join(self.tmp_root, "work"),
            prompt="fantasy iron chest, isolated, studio lighting",
            profile="commercial_clean",
        )
        cmd = spec["command"]
        self.assertIn("gpu-lease", os.path.basename(cmd[0]))
        self.assertEqual(cmd[1:4], ["run", "--class", "HIGH"])
        self.assertEqual(spec["gpu_lease_tag"], "3d-factory:iron_chest:gen")
        self.assertIn("--tag", cmd)
        self.assertIn(spec["gpu_lease_tag"], cmd)
        self.assertIn("--", cmd)

        # Standalone runner (partcrafter) defaults to BATCH
        spec_batch = build_generation_command(
            asset_id="crate_parts",
            out_glb=os.path.join(self.tmp_root, "crate.glb"),
            work_dir=os.path.join(self.tmp_root, "work"),
            reference_images=[self.ref1, self.ref2],
            part_split=True,
            profile="commercial_clean",
        )
        self.assertEqual(spec_batch["command"][1:4], ["run", "--class", "BATCH"])

    def test_dag_orchestrator_accepts_prompt_dry_run(self) -> None:
        state = submit_asset_job(
            asset_id="dryrun_crate",
            category="prop",
            profile="commercial_clean",
            prompt="stylized wooden crate",
            dry_run_gen=True,
            artifacts_root=os.path.join(self.tmp_root, "artifacts"),
            auto_run=True,
        )
        self.assertTrue(state["needs_generation"])
        self.assertTrue(state["stages"]["generate"]["passed"])
        self.assertTrue(state["stages"]["generate"]["dry_run"])
        self.assertEqual(state["stages"]["generate"]["gpu_lease_tag"], "3d-factory:dryrun_crate:gen")
        self.assertEqual(state["status"], "QUEUED")


if __name__ == "__main__":
    unittest.main()
