#!/usr/bin/env python3
"""Tests for P3-4A: Discord Bot 12-command handler coverage + Natural-Language Chat Router."""
from __future__ import annotations

import os
import tempfile
import unittest

from src.discord_bot.handlers import (
    handle_animate,
    handle_chat_message,
    handle_export,
    handle_export_stl,
    handle_face_vrm,
    handle_gen3d,
    handle_gen_kit,
    handle_mocap,
    handle_qc,
    handle_search,
    handle_spellcast,
    handle_status,
    handle_variant,
)

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))


class TestDiscordChatAnd12Commands(unittest.TestCase):
    def setUp(self) -> None:
        self.wl = frozenset({123456})

    def test_chat_security_whitelist_and_bot_ignore(self) -> None:
        self.assertFalse(handle_chat_message(user_id=999999, content="status", allowed_ids=self.wl)["authorized"])
        self.assertFalse(handle_chat_message(user_id=123456, is_bot=True, content="status", allowed_ids=self.wl)["authorized"])

    def test_chat_keyword_routing_all_intents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            r_search = handle_chat_message(user_id=123456, allowed_ids=self.wl, content="搜尋 treasure chest", use_llm=False)
            self.assertTrue(r_search["ok"])
            self.assertEqual(r_search["intent"], "search")

            r_status = handle_chat_message(user_id=123456, allowed_ids=self.wl, content="gpu 狀態", use_llm=False)
            self.assertTrue(r_status["ok"])
            self.assertEqual(r_status["intent"], "status")

            r_qc = handle_chat_message(user_id=123456, allowed_ids=self.wl, content="查看 iron_chest_smoke qc 拼圖", use_llm=False)
            self.assertTrue(r_qc["ok"])
            self.assertEqual(r_qc["intent"], "qc")

            r_gen = handle_chat_message(
                user_id=123456,
                allowed_ids=self.wl,
                content="幫我生成一個 wooden barrel",
                use_llm=False,
                artifacts_root=tmp,
                dry_run_gen=True,
            )
            self.assertTrue(r_gen["ok"])
            self.assertEqual(r_gen["intent"], "gen3d")

            r_kit = handle_chat_message(user_id=123456, allowed_ids=self.wl, content="生成 dungeon 主題包", use_llm=False, artifacts_root=tmp)
            self.assertTrue(r_kit["ok"])
            self.assertEqual(r_kit["intent"], "gen_kit")

    def test_all_12_slash_command_handlers_callable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(handle_status(user_id=123456, allowed_ids=self.wl)["ok"])
            self.assertTrue(handle_search(user_id=123456, allowed_ids=self.wl, query="chest")["ok"])
            self.assertTrue(handle_qc(user_id=123456, allowed_ids=self.wl, asset_id="iron_chest_smoke")["ok"])
            self.assertTrue(handle_export(user_id=123456, allowed_ids=self.wl, asset_id="iron_chest_smoke", engine="godot", dest_root=tmp)["ok"])
            self.assertTrue(handle_gen3d(user_id=123456, allowed_ids=self.wl, prompt="crate", dry_run_gen=True, artifacts_root=tmp)["ok"])
            self.assertTrue(handle_animate(user_id=123456, allowed_ids=self.wl, asset_id="hero_m12d_upgraded", motion_prompt="jump", dry_run=True)["ok"])
            self.assertTrue(handle_spellcast(user_id=123456, allowed_ids=self.wl)["ok"])
            self.assertTrue(handle_gen_kit(user_id=123456, allowed_ids=self.wl, theme="ruins", dry_run=True, artifacts_root=tmp)["ok"])
            self.assertTrue(handle_mocap(user_id=123456, allowed_ids=self.wl, asset_id="hero_m12d_upgraded", video_path="/tmp/a.mp4", dry_run=True)["ok"])
            # Unprivileged user blocked on variant / export_stl / face_vrm
            self.assertFalse(handle_variant(user_id=999, allowed_ids=self.wl, asset_id="iron_chest_smoke")["ok"])
            self.assertFalse(handle_export_stl(user_id=999, allowed_ids=self.wl, asset_id="iron_chest_smoke")["ok"])
            self.assertFalse(handle_face_vrm(user_id=999, allowed_ids=self.wl, asset_id="hero_m12d_upgraded")["ok"])

    def test_diagnose_repair_rig_qa_chat_routing(self) -> None:
        r_diag = handle_chat_message(user_id=123456, allowed_ids=self.wl, content="幫我診斷 chibifox_v23 的品質問題", use_llm=False)
        self.assertEqual(r_diag["intent"], "diagnose")
        self.assertIn("chibifox_v23", r_diag["reply"])

        r_rig = handle_chat_message(user_id=123456, allowed_ids=self.wl, content="檢查 hero_m12d_upgraded 的骨架與滑步", use_llm=False)
        self.assertEqual(r_rig["intent"], "rig_qa")
        self.assertIn("hero_m12d_upgraded", r_rig["reply"])

        r_rep = handle_chat_message(user_id=123456, allowed_ids=self.wl, content="幫我自動修復 wizard_v23 網格", use_llm=False)
        self.assertEqual(r_rep["intent"], "repair")

        r_vrm = handle_chat_message(user_id=123456, allowed_ids=self.wl, content="匯出 hero_m12d_upgraded 的 ARKit VRM 角色檔", use_llm=False)
        self.assertEqual(r_vrm["intent"], "face_vrm")


if __name__ == "__main__":
    unittest.main()
