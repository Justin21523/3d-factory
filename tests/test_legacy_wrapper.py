#!/usr/bin/env python3
"""Unit tests for legacy_wrapper.py (gpu-lease wrapping & commercial license enforcement)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.asset_factory.legacy_wrapper import (
    ASSET3D_BIN,
    GPU_LEASE_BIN,
    MOTION3D_BIN,
    CommercialLicenseError,
    build_asset3d_command,
    build_motion3d_command,
    execute_wrapped,
)


class TestLegacyWrapper(unittest.TestCase):
    def test_commercial_asset3d_forces_gpu_lease_and_split_off(self) -> None:
        spec = build_asset3d_command(
            prompt="wooden crate prop",
            profile="commercial",
            mesh_engine="trellis32",
            job_tag="crate_01",
        )
        cmd = spec["command"]
        self.assertEqual(cmd[0], GPU_LEASE_BIN)
        self.assertEqual(cmd[1:6], ["run", "--class", "BATCH", "--tag", "3d-factory:crate_01"])
        self.assertEqual(cmd[6], "--")
        self.assertEqual(cmd[8], ASSET3D_BIN)
        self.assertEqual(spec["split"], "off")
        self.assertTrue(spec["commercial_clean"])
        self.assertEqual(spec["noncommercial_reasons"], [])

        dry = execute_wrapped(spec, dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["returncode"], 0)

    def test_commercial_blocks_noncommercial_engines_and_p3sam(self) -> None:
        for bad_engine in ("hunyuan21", "hunyuan2mv", "partpacker", "xpart", "holopart"):
            with self.assertRaises(CommercialLicenseError):
                build_asset3d_command(prompt="knight", profile="commercial", mesh_engine=bad_engine)

        with self.assertRaises(CommercialLicenseError):
            build_asset3d_command(prompt="knight", profile="commercial", mesh_engine="trellis32", split="p3sam")

        with self.assertRaises(CommercialLicenseError):
            build_asset3d_command(prompt="knight", profile="commercial", mesh_engine="trellis32", motions="run")

        with self.assertRaises(CommercialLicenseError):
            build_motion3d_command(char_path="/tmp/char", text="walk", profile="commercial")

    def test_research_allows_hunyuan_and_motion3d_with_notice(self) -> None:
        spec_a = build_asset3d_command(prompt="knight", profile="research", mesh_engine="hunyuan21")
        self.assertFalse(spec_a["commercial_clean"])
        self.assertIn("mesh_engine:hunyuan21", spec_a["noncommercial_reasons"])
        self.assertIn("split:p3sam+sonata(CC-BY-NC-4.0)", spec_a["noncommercial_reasons"])

        spec_m = build_motion3d_command(char_path="/tmp/char", text="run", profile="research", engine="hymotion", loop=True)
        cmd = spec_m["command"]
        self.assertEqual(cmd[0], GPU_LEASE_BIN)
        self.assertEqual(cmd[1:4], ["run", "--class", "BATCH"])
        self.assertIn(MOTION3D_BIN, cmd)
        self.assertIn("--loop", cmd)
        self.assertFalse(spec_m["commercial_clean"])

    def test_cli_dry_run_and_rejection_exit_codes(self) -> None:
        cli = os.path.join(REPO_ROOT, "src", "asset_factory", "legacy_wrapper.py")
        ok = subprocess.run(
            [sys.executable, cli, "asset3d", "--prompt", "lantern", "--profile", "commercial", "--dry-run"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(ok.returncode, 0, msg=ok.stderr)
        data = json.loads(ok.stdout)
        self.assertEqual(data["split"], "off")
        self.assertTrue(data["gpu_lease_tag"].startswith("3d-factory:"))

        blocked = subprocess.run(
            [sys.executable, cli, "asset3d", "--prompt", "knight", "--profile", "commercial", "--mesh-engine", "hunyuan21", "--dry-run"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(blocked.returncode, 2)
        self.assertIn("CommercialLicenseError", blocked.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
