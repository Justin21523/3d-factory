#!/usr/bin/env python3
"""Tests for P2-5D motion_adapter, Discord /animate handler, and Web App AnimationMixer UI."""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from src.playwright_chromium import launch_chromium

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.asset_factory.generators.motion_adapter import build_motion_command, generate_and_retarget_motion
from src.discord_bot.handlers import handle_animate
from src.web_app import server as web_server

BLENDER_BIN = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _make_animated_glb(out_glb: str) -> None:
    script = f"""
import bpy
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.mesh.primitive_cube_add(size=0.8, location=(0.0, 0.0, 0.4))
obj = bpy.context.active_object
obj.name = "AnimCrate"
obj.animation_data_create()
act = bpy.data.actions.new(name="IdleBounce")
obj.animation_data.action = act
obj.location = (0.0, 0.0, 0.4)
obj.keyframe_insert(data_path="location", frame=1)
obj.location = (0.0, 0.0, 0.9)
obj.keyframe_insert(data_path="location", frame=15)
obj.location = (0.0, 0.0, 0.4)
obj.keyframe_insert(data_path="location", frame=30)
bpy.ops.export_scene.gltf(filepath={out_glb!r}, export_format="GLB", export_animations=True, export_draco_mesh_compression_enable=False)
"""
    proc = subprocess.run(
        [BLENDER_BIN, "--background", "--factory-startup", "--python-exit-code", "1", "--python-expr", script],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if proc.returncode != 0 or not os.path.isfile(out_glb):
        raise RuntimeError(f"Failed to generate animated GLB:\n{proc.stdout}\n{proc.stderr}")


class TestMotionAdapterAndAnimationUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp_root = tempfile.mkdtemp(prefix="p2_5d_anim_")
        cls.art_root = os.path.join(cls.tmp_root, "artifacts")
        pub_dir = os.path.join(cls.art_root, "published", "hero", "anim_demo")
        os.makedirs(pub_dir, exist_ok=True)
        cls.anim_glb = os.path.join(pub_dir, "asset_master.glb")
        _make_animated_glb(cls.anim_glb)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp_root, ignore_errors=True)

    def test_motion_adapter_gpu_lease_batch_wrapping(self) -> None:
        spec = build_motion_command(
            asset_id="knight_hero",
            char_glb=self.anim_glb,
            motion_prompt="idle breathing",
        )
        cmd = spec["command"]
        self.assertIn("gpu-lease", os.path.basename(cmd[0]))
        self.assertEqual(cmd[1:4], ["run", "--class", "BATCH"])
        self.assertEqual(spec["gpu_lease_tag"], "3d-factory:knight_hero:motion")

        dry = generate_and_retarget_motion(
            asset_id="knight_hero",
            char_glb=self.anim_glb,
            motion_prompt="walk forward",
            out_glb=os.path.join(self.tmp_root, "out.glb"),
            dry_run=True,
        )
        self.assertTrue(dry["ok"])
        self.assertTrue(dry["dry_run"])

    def test_discord_handle_animate_dry_run_and_whitelist(self) -> None:
        wl = frozenset({42})
        denied = handle_animate(user_id=99, allowed_ids=wl, asset_id="anim_demo", motion_prompt="wave", artifacts_root=self.art_root, dry_run=True)
        self.assertFalse(denied["authorized"])
        self.assertTrue(denied["ignored"])

        ok = handle_animate(user_id=42, allowed_ids=wl, asset_id="anim_demo", motion_prompt="wave", artifacts_root=self.art_root, dry_run=True)
        self.assertTrue(ok["ok"])
        self.assertTrue(ok["dry_run"])

    def test_playwright_animation_bar_appears_on_animated_glb(self) -> None:
        import uvicorn
        from playwright.sync_api import sync_playwright

        orig_art = web_server.ARTIFACTS_ROOT
        web_server.ARTIFACTS_ROOT = self.art_root
        app = web_server.create_app()
        port = _find_free_port()
        srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        t = threading.Thread(target=srv.run, daemon=True)
        t.start()
        for _ in range(40):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)

        console_errors: list[str] = []
        page_errors: list[str] = []
        try:
            with sync_playwright() as p:
                browser = launch_chromium(p, 
                    headless=True,
                    args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"],
                )
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda e: page_errors.append(str(e)))
                page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle", timeout=30000)
                page.wait_for_function("() => document.getElementById('animBar')?.style.display === 'flex'", timeout=15000)
                self.assertEqual(page.locator("#animPlayBtn").inner_text().strip(), "Play")
                page.locator("#animPlayBtn").click()
                self.assertEqual(page.locator("#animPlayBtn").inner_text().strip(), "Pause")
                page.locator("#animPlayBtn").click()
                self.assertEqual(page.locator("#animPlayBtn").inner_text().strip(), "Play")
                browser.close()
        finally:
            srv.should_exit = True
            t.join(timeout=5)
            web_server.ARTIFACTS_ROOT = orig_art

        self.assertEqual(page_errors, [], msg=page_errors)
        self.assertEqual(console_errors, [], msg=console_errors)


if __name__ == "__main__":
    unittest.main()
