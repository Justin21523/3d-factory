#!/usr/bin/env python3
"""Unit & CLI tests for P2-5B Discord Bot handlers & Hub Hermes delegation bridge."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.discord_bot.handlers import (
    handle_export,
    handle_gen3d,
    handle_qc,
    handle_status,
    is_authorized,
    parse_allowed_user_ids,
)

REAL_ARTIFACTS = os.path.join(REPO_ROOT, "artifacts")
ALLOWED_UID = 999888777666
BAD_UID = 111222333444
WL = frozenset({ALLOWED_UID})


class TestDiscordBotAndHermes(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp_root = tempfile.mkdtemp(prefix="p2_5b_bot_")
        cls.ref_img = os.path.join(cls.tmp_root, "ref.png")
        with open(cls.ref_img, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp_root, ignore_errors=True)

    def test_whitelist_blocks_unauthorized_and_bot_accounts(self) -> None:
        self.assertEqual(parse_allowed_user_ids("123, 456, bad"), frozenset({123, 456}))
        self.assertTrue(is_authorized(ALLOWED_UID, is_bot=False, allowed_ids=WL))
        self.assertFalse(is_authorized(BAD_UID, is_bot=False, allowed_ids=WL))
        self.assertFalse(is_authorized(ALLOWED_UID, is_bot=True, allowed_ids=WL))
        self.assertFalse(is_authorized(ALLOWED_UID, is_bot=False, allowed_ids=frozenset()))

        for res in (
            handle_gen3d(user_id=BAD_UID, prompt="x", allowed_ids=WL, artifacts_root=self.tmp_root),
            handle_gen3d(user_id=ALLOWED_UID, is_bot=True, prompt="x", allowed_ids=WL, artifacts_root=self.tmp_root),
            handle_status(user_id=BAD_UID, allowed_ids=WL, artifacts_root=self.tmp_root),
            handle_qc(user_id=BAD_UID, asset_id="iron_chest_smoke", allowed_ids=WL, artifacts_root=REAL_ARTIFACTS),
            handle_export(user_id=BAD_UID, asset_id="iron_chest_smoke", engine="godot", allowed_ids=WL, artifacts_root=REAL_ARTIFACTS, dest_root=self.tmp_root),
        ):
            self.assertFalse(res["ok"])
            self.assertFalse(res["authorized"])
            self.assertTrue(res["ignored"])

    def test_authorized_gen3d_and_status_dry_run(self) -> None:
        tmp_art = os.path.join(self.tmp_root, "artifacts")
        res = handle_gen3d(
            user_id=ALLOWED_UID,
            allowed_ids=WL,
            asset_id="bot_crate",
            prompt="wooden barrel prop",
            reference_images=[self.ref_img],
            category="prop",
            profile="personal_unrestricted",
            dry_run_gen=True,
            mock_vlm=True,
            artifacts_root=tmp_art,
            auto_run=True,
        )
        self.assertTrue(res["ok"], msg=res)
        self.assertEqual(res["asset_id"], "bot_crate")
        job_id = res["job_id"]

        st = handle_status(user_id=ALLOWED_UID, allowed_ids=WL, job_id=job_id, artifacts_root=tmp_art)
        self.assertTrue(st["ok"])
        self.assertEqual(st["job"]["job_id"], job_id)

        ls = handle_status(user_id=ALLOWED_UID, allowed_ids=WL, artifacts_root=tmp_art)
        self.assertTrue(ls["ok"])
        self.assertGreaterEqual(ls["count"], 1)

    def test_qc_and_export_on_real_iron_chest_smoke(self) -> None:
        qc = handle_qc(
            user_id=ALLOWED_UID,
            allowed_ids=WL,
            asset_id="iron_chest_smoke",
            artifacts_root=REAL_ARTIFACTS,
        )
        self.assertTrue(qc["ok"], msg=qc)
        self.assertEqual(qc["status"], "PUBLISHED")
        self.assertTrue(qc["tier1"]["passed"])
        self.assertTrue(qc["tier2"]["overall_pass"])
        self.assertTrue(qc["qc_sheet_path"] and os.path.isfile(qc["qc_sheet_path"]))
        self.assertTrue(qc["manifest_path"] and os.path.isfile(qc["manifest_path"]))

        exp = handle_export(
            user_id=ALLOWED_UID,
            allowed_ids=WL,
            asset_id="iron_chest_smoke",
            engine="godot",
            artifacts_root=REAL_ARTIFACTS,
            dest_root=os.path.join(self.tmp_root, "exports"),
        )
        self.assertTrue(exp["ok"], msg=exp)
        self.assertTrue(os.path.isfile(exp["destination_path"]))

    def test_hermes_bridge_cli_json_commands(self) -> None:
        tmp_art = os.path.join(self.tmp_root, "hermes_art")

        def _cli(*args: str) -> dict:
            proc = subprocess.run(
                [sys.executable, "-m", "src.discord_bot.hermes_bridge", *args],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, msg=f"rc={proc.returncode} stdout={proc.stdout} stderr={proc.stderr}")
            return json.loads(proc.stdout)

        lst = _cli("list")
        self.assertTrue(lst["ok"])
        self.assertGreater(len(lst["jobs"]), 0)
        self.assertTrue(any(j["status"] == "PUBLISHED" for j in lst["jobs"]))

        st = _cli("status", "--job-id", "iron_chest_smoke")
        self.assertTrue(st["ok"])
        self.assertTrue(st["tier1_passed"])

        sub = _cli(
            "--artifacts-root",
            tmp_art,
            "submit",
            "--dry-run",
            "--json",
            json.dumps({"asset_id": "hermes_crate", "prompt": "iron crate", "category": "prop"}),
        )
        self.assertTrue(sub["ok"])
        self.assertEqual(sub["asset_id"], "hermes_crate")

    def test_build_discord_bot_command_tree_registration(self) -> None:
        bot_py = os.path.join(REPO_ROOT, ".venv-bot", "bin", "python")
        py = bot_py if os.path.isfile(bot_py) else sys.executable
        check_imp = subprocess.run([py, "-c", "import discord"], capture_output=True, text=True, timeout=15)
        if check_imp.returncode != 0:
            self.skipTest("discord.py not installed in current env or .venv-bot")

        env = dict(os.environ)
        env["DISCORD_ALLOWED_USER_IDS"] = "123456789"
        proc = subprocess.run(
            [
                py,
                "-c",
                "from src.discord_bot.bot import build_discord_bot; c = build_discord_bot(); print('BOT_BUILD_OK', type(c).__name__)",
            ],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stdout={proc.stdout}\nstderr={proc.stderr}")
        self.assertIn("BOT_BUILD_OK Client", proc.stdout)

    def test_bot_cmd_gen_kit_has_no_stray_handler_arg(self) -> None:
        bot_src_path = os.path.join(REPO_ROOT, "src", "discord_bot", "bot.py")
        with open(bot_src_path, "r", encoding="utf-8") as f:
            src = f.read()
        start = src.index("async def cmd_gen_kit(")
        end = src.index("async def cmd_gen_world(", start)
        block = src[start:end]
        self.assertIn("handle_gen_kit,", block)
        self.assertNotIn("handle_gen_world", block)


if __name__ == "__main__":
    unittest.main()
