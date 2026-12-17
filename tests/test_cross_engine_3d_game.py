#!/usr/bin/env python3
"""Cross-Engine Real 3D Game Integration Tests (P2-6A: Treasure Ruins 3D).

Covers:
  1. Spatial solver + Pre-Flight + recast-navigation WASM NavMesh (`level_builder.py`).
  2. Engine A: Godot 4.7.2 headless playthrough via `AgentBridge v1` (loads real GLBs, collects 3 chests, wins, 0 errors).
  3. Engine B: Three.js 0.187.0 Node.js 120-step deterministic SHA-256 hash parity +
               Playwright offline visual smoke (0 external requests, 0 console/page errors,
               0 webglcontextlost, pixel variance > 1.0, before/after movement delta).
  4. Engine C: Unity 6000.4.9f1 headless batchmode import & compile check (0 error CSxxxx, unique .meta GUIDs).
"""
from __future__ import annotations

import base64
import functools
import http.server
import io
import json
import math
import mimetypes
import os
import socket
import subprocess
import sys
import threading
import unittest

from src.playwright_chromium import launch_chromium

import numpy as np
from PIL import Image

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

GAME_DIR = os.path.join(REPO_ROOT, "games", "treasure_ruins_3d")
GODOT_DIR = os.path.join(GAME_DIR, "godot")
THREE_DIR = os.path.join(GAME_DIR, "threejs")
ASSETS_DIR = os.path.join(GAME_DIR, "assets")
VENDOR_THREE = "/mnt/c/ai_tools/app-adapters/vendor/node_modules/three"
BRIDGE_JS_DIR = os.path.join(REPO_ROOT, "src", "bridges", "threejs")

from games.treasure_ruins_3d.level_builder import build_level
from games.treasure_ruins_3d.setup_game import setup_game
from games.treasure_ruins_3d.unity_verify.verify_unity import verify_unity_import
from src.bridges.python_sdk.client import GodotBridgeProcess


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _GameHTTPHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/" or path == "/index.html":
            target = os.path.join(THREE_DIR, "index.html")
        elif path.startswith("/game/"):
            target = os.path.join(THREE_DIR, path[len("/game/") :])
        elif path.startswith("/layout/"):
            target = os.path.join(GAME_DIR, path[len("/layout/") :])
        elif path.startswith("/assets/"):
            target = os.path.join(ASSETS_DIR, path[len("/assets/") :])
        elif path.startswith("/bridge/"):
            target = os.path.join(BRIDGE_JS_DIR, path[len("/bridge/") :])
        elif path.startswith("/vendor/three/"):
            target = os.path.join(VENDOR_THREE, path[len("/vendor/three/") :])
        else:
            self.send_response(404)
            self.end_headers()
            return

        real = os.path.realpath(target)
        if not os.path.isfile(real):
            self.send_response(404)
            self.end_headers()
            return
        ctype = mimetypes.guess_type(real)[0] or "application/octet-stream"
        if real.endswith(".js") or real.endswith(".mjs"):
            ctype = "application/javascript"
        elif real.endswith(".glb"):
            ctype = "model/gltf-binary"
        with open(real, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class TestCrossEngine3DGame(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.layout = build_level(write=True)
        setup_game()

    def test_01_spatial_solver_and_navmesh_preflight(self) -> None:
        pre = self.layout["preflight"]
        self.assertTrue(pre["passed"], msg=pre.get("fail_reasons"))
        self.assertTrue(pre["collision_passed"])
        self.assertEqual(pre["grounding_min_y"], 0.0)
        self.assertGreaterEqual(pre["corridor_min_width_m"], 1.2)
        self.assertTrue(pre["navmesh_all_reachable"])
        self.assertEqual(len(self.layout["arches"]), 4)
        self.assertEqual(len(self.layout["chests"]), 3)

    def test_02_godot_headless_real_glbs_and_win(self) -> None:
        with GodotBridgeProcess(GODOT_DIR, headless=True, port=0, startup_timeout=30.0) as client:
            client.reset(seed=42, config={})
            client.set_clock_mode("PAUSED_CHUNK_STEP", 1.0)
            st0 = client.observe(include_rgb=False)["structured"]
            self.assertTrue(st0["assets"]["hero_loaded"])
            self.assertEqual(st0["assets"]["arch_loaded"], 4)
            self.assertEqual(st0["assets"]["chest_loaded"], 3)
            self.assertGreaterEqual(len(st0["assets"]["hero_animations"]), 2)
            self.assertEqual(st0["load_warnings"], [])

            for seg in self.layout["reference_route"]:
                for wx, wz in seg["waypoints"]:
                    for _ in range(80):
                        st = client.observe(include_rgb=False)["structured"]
                        if st["done"]:
                            break
                        px, _, pz = st["player_pos"]
                        dx, dz = wx - px, wz - pz
                        dist = math.hypot(dx, dz)
                        if dist < 0.45:
                            break
                        client.step({"action": "MOVE_VEC", "move": [dx / dist, dz / dist]}, ticks=12)

            for _ in range(60):
                st = client.observe(include_rgb=False)["structured"]
                if st["done"]:
                    break
                px, _, pz = st["player_pos"]
                if st["chests_remaining"] > 0:
                    nc = st["nearest_chest"]
                    d = max(1e-6, math.hypot(nc["dx"], nc["dz"]))
                    client.step({"action": "MOVE_VEC", "move": [nc["dx"] / d, nc["dz"] / d]}, ticks=12)
                else:
                    tx, _, tz = st["portal_pos"]
                    dx, dz = tx - px, tz - pz
                    d = max(1e-6, math.hypot(dx, dz))
                    client.step({"action": "MOVE_VEC", "move": [dx / d, dz / d]}, ticks=12)

            obs = client.observe(include_rgb=False)
            st_end = obs["structured"]
            self.assertTrue(all(math.isfinite(v) for v in obs["vector"]))
            self.assertEqual(st_end["chests_remaining"], 0)
            self.assertTrue(st_end["won"])
            tel = client.get_telemetry()
            self.assertEqual(len(tel["errors"]), 0, msg=tel["errors"])

    def test_03_threejs_node_120_step_deterministic_hash(self) -> None:
        js = f"""
const fs = require('node:fs');
const {{ TreasureSim }} = require({os.path.join(THREE_DIR, "TreasureSim.js")!r});
const layout = JSON.parse(fs.readFileSync({os.path.join(GAME_DIR, "level_layout.json")!r}, 'utf8'));
function run() {{
  const sim = new TreasureSim(layout);
  sim.reset(42, {{}});
  for (let i = 0; i < 120; i++) {{
    sim.applyAction({{ action: i < 40 ? 'MOVE_NZ' : (i < 80 ? 'MOVE_PX' : 'JUMP') }});
    sim.step(1);
  }}
  return sim.getStateHash();
}}
const h1 = run(), h2 = run();
console.log(JSON.stringify({{ h1, h2, equal: h1 === h2 }}));
"""
        proc = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        res = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(res["equal"], msg=res)

    def test_04_threejs_playwright_offline_visual_and_motion(self) -> None:
        from playwright.sync_api import sync_playwright

        port = _find_free_port()
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), _GameHTTPHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        url = f"http://127.0.0.1:{port}/"
        console_errors: list[str] = []
        page_errors: list[str] = []
        ext_reqs: list[str] = []

        try:
            with sync_playwright() as p:
                browser = launch_chromium(p, 
                    headless=True,
                    args=[
                        "--use-gl=angle",
                        "--use-angle=swiftshader",
                        "--enable-unsafe-swiftshader",
                        "--ignore-gpu-blocklist",
                    ],
                )
                page = browser.new_page(viewport={"width": 960, "height": 540})
                page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda e: page_errors.append(str(e)))
                page.on(
                    "request",
                    lambda req: ext_reqs.append(req.url)
                    if req.url.startswith(("http://", "https://")) and not req.url.startswith(url)
                    else None,
                )
                page.goto(url, wait_until="networkidle", timeout=30000)
                page.wait_for_function("() => window.__GAME_READY__ === true && !!window.__AGENT_BRIDGE__", timeout=25000)

                r0 = page.evaluate("() => window.__AGENT_BRIDGE__.stepAndObserve({action:'NOOP'}, 1, true)")
                r1 = page.evaluate("() => window.__AGENT_BRIDGE__.stepAndObserve({action:'MOVE_NZ'}, 24, true)")
                tel = page.evaluate("() => window.__AGENT_BRIDGE__.getTelemetry()")
                browser.close()

            self.assertEqual(ext_reqs, [], msg=f"External requests: {ext_reqs}")
            self.assertEqual(console_errors, [], msg=f"Console errors: {console_errors}")
            self.assertEqual(page_errors, [], msg=f"Page errors: {page_errors}")
            self.assertNotIn("WEBGL_CONTEXT_LOST", tel["errors"])

            im0 = np.asarray(Image.open(io.BytesIO(base64.b64decode(r0["obs"]["frame_jpeg"]))).convert("RGB"), dtype=np.float32)
            im1 = np.asarray(Image.open(io.BytesIO(base64.b64decode(r1["obs"]["frame_jpeg"]))).convert("RGB"), dtype=np.float32)
            self.assertGreater(float(np.var(im0)), 1.0, msg="Initial frame looks blank/black")
            self.assertGreater(float(np.mean(np.abs(im1 - im0))), 0.1, msg="No visual change after MOVE_NZ")
            self.assertNotEqual(r0["obs"]["structured"]["player_pos"], r1["obs"]["structured"]["player_pos"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_05_unity_headless_import_and_compile(self) -> None:
        res = verify_unity_import()
        self.assertTrue(res["ok"], msg=json.dumps(res, indent=2))
        self.assertEqual(res["cs_errors"], [])
        self.assertEqual(res["meta_missing"], [])
        self.assertTrue(res["unique_guids"])


if __name__ == "__main__":
    unittest.main()
