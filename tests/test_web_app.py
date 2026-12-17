#!/usr/bin/env python3
"""Integration & Playwright smoke tests for P2-5A 3D Factory Local Web App."""
from __future__ import annotations

import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest

from src.playwright_chromium import launch_chromium

from fastapi.testclient import TestClient

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.web_app import server as web_server


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestWebAppAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp_root = tempfile.mkdtemp(prefix="p2_5a_web_")
        cls.orig_artifacts = web_server.ARTIFACTS_ROOT
        cls.orig_uploads = web_server.UPLOADS_DIR
        cls.orig_exports = web_server.EXPORTS_DIR
        web_server.ARTIFACTS_ROOT = os.path.join(cls.tmp_root, "artifacts")
        web_server.UPLOADS_DIR = os.path.join(web_server.ARTIFACTS_ROOT, "uploads")
        web_server.EXPORTS_DIR = os.path.join(web_server.ARTIFACTS_ROOT, "exports")
        os.makedirs(web_server.ARTIFACTS_ROOT, exist_ok=True)
        cls.client = TestClient(web_server.create_app())

    @classmethod
    def tearDownClass(cls) -> None:
        web_server.ARTIFACTS_ROOT = cls.orig_artifacts
        web_server.UPLOADS_DIR = cls.orig_uploads
        web_server.EXPORTS_DIR = cls.orig_exports
        shutil.rmtree(cls.tmp_root, ignore_errors=True)

    def test_health_and_vendor_mount(self) -> None:
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["bind"], "127.0.0.1")
        self.assertTrue(data["vendor_mounted"])
        self.assertIn("trellis32", data["engines"])

        v = self.client.get("/vendor/node_modules/three/build/three.module.js")
        self.assertEqual(v.status_code, 200)

        js = self.client.get("/static/app.js")
        self.assertEqual(js.status_code, 200)
        self.assertEqual(js.headers.get("cache-control"), "no-store")
        idx = self.client.get("/")
        self.assertEqual(idx.status_code, 200)
        self.assertEqual(idx.headers.get("cache-control"), "no-store")

    def test_create_job_upload_dry_run_and_retry(self) -> None:
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
        r = self.client.post(
            "/api/jobs",
            data={
                "asset_id": "web_test_crate",
                "prompt": "wooden crate",
                "category": "prop",
                "profile": "commercial_clean",
                "dry_run_gen": "true",
                "mock_vlm": "true",
            },
            files=[("reference_images", ("front.png", png_bytes, "image/png"))],
        )
        self.assertEqual(r.status_code, 202, msg=r.text)
        job = r.json()
        job_id = job["job_id"]
        self.assertTrue(job["needs_generation"])
        self.assertTrue(job["stages"]["generate"]["dry_run"])

        # Retry endpoint increments retry_count
        rr = self.client.post(f"/api/jobs/{job_id}/retry", params={"force_fail": "true"})
        self.assertEqual(rr.status_code, 200)
        self.assertEqual(rr.json()["retry_count"], 1)

        # Listing returns our job
        lr = self.client.get("/api/jobs")
        self.assertEqual(lr.status_code, 200)
        ids = [j["job_id"] for j in lr.json()["jobs"]]
        self.assertIn(job_id, ids)

    def test_commercial_clean_rejects_non_commercial_engine(self) -> None:
        r = self.client.post(
            "/api/jobs",
            data={
                "asset_id": "bad_hy",
                "prompt": "evil crate",
                "category": "prop",
                "profile": "commercial_clean",
                "mesh_engine": "hunyuan21",
                "dry_run_gen": "true",
            },
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("commercial_clean", r.json()["detail"])

        r_ok = self.client.post(
            "/api/jobs",
            data={
                "asset_id": "personal_hy",
                "prompt": "personal crate",
                "category": "prop",
                "profile": "personal_unrestricted",
                "mesh_engine": "hunyuan21",
                "dry_run_gen": "true",
            },
        )
        self.assertEqual(r_ok.status_code, 202, msg=r_ok.text)

    def test_path_traversal_blocked(self) -> None:
        for bad in ("../../etc/passwd", "%2e%2e/%2e%2e/etc/passwd", "/etc/passwd"):
            with self.subTest(path=bad):
                r = self.client.get(f"/api/assets/{bad}")
                self.assertIn(r.status_code, (400, 403, 404))
                self.assertNotIn("root:", r.text)


class TestWebAppPlaywright(unittest.TestCase):
    def test_real_published_assets_listed_and_playwright_smoke(self) -> None:
        # Use real repository artifacts root for published asset viewing
        app = web_server.create_app()
        client = TestClient(app)
        lr = client.get("/api/jobs")
        self.assertEqual(lr.status_code, 200)
        jobs = lr.json()["jobs"]
        published = [j for j in jobs if j["status"] == "PUBLISHED"]
        pub_ids = [j["asset_id"] for j in published]
        self.assertIn("iron_chest_smoke", pub_ids)
        self.assertIn("iron_chest_partcrafter", pub_ids)
        self.assertIn("hero_m12d_upgraded", pub_ids)
        # Low-poly asset_master.glb MUST sort before high-poly partcrafter for auto-load safety
        self.assertFalse(published[0]["is_high_poly"])
        self.assertNotEqual(published[0]["asset_id"], "iron_chest_partcrafter")
        pc = next(j for j in published if j["asset_id"] == "iron_chest_partcrafter")
        self.assertTrue(pc["is_high_poly"])
        self.assertTrue(pc["preview_is_lod"])

        import uvicorn
        from playwright.sync_api import sync_playwright

        port = _find_free_port()
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
        srv = uvicorn.Server(config)
        t = threading.Thread(target=srv.run, daemon=True)
        t.start()

        url = f"http://127.0.0.1:{port}/"
        for _ in range(40):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)

        console_errors: list[str] = []
        page_errors: list[str] = []
        external_requests: list[str] = []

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
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "request",
                    lambda req: external_requests.append(req.url)
                    if req.url.startswith(("http://", "https://")) and not req.url.startswith(f"http://127.0.0.1:{port}/")
                    else None,
                )

                page.goto(url, wait_until="networkidle", timeout=30000)
                page.wait_for_selector("#viewport3d canvas", timeout=15000)
                box = page.locator("#viewport3d canvas").bounding_box()
                self.assertIsNotNone(box)
                self.assertGreater(box["width"], 100)
                self.assertGreater(box["height"], 100)

                # Wait briefly for GLTFLoader to load iron_chest_smoke/asset_master.glb
                page.wait_for_function(
                    "() => document.getElementById('viewerHint')?.textContent?.includes('已載入')",
                    timeout=15000,
                )

                # Verify interactive orientation gizmo canvas exists
                cube_box = page.locator("#orientationCube").bounding_box()
                self.assertIsNotNone(cube_box)
                self.assertGreater(cube_box["width"], 50)

                # Verify keyboard shortcuts: W / E / R / Z / 5 / 1 / F
                page.keyboard.press("w")
                self.assertEqual(page.locator("#viewport3d").get_attribute("data-active-tool"), "translate")
                page.keyboard.press("e")
                self.assertEqual(page.locator("#viewport3d").get_attribute("data-active-tool"), "rotate")
                page.keyboard.press("r")
                self.assertEqual(page.locator("#viewport3d").get_attribute("data-active-tool"), "scale")
                page.keyboard.press("z")
                self.assertIn("active", page.locator("#wireframeBtn").get_attribute("class") or "")
                page.keyboard.press("5")
                self.assertEqual(page.locator("#viewport3d").get_attribute("data-cam-mode"), "ortho")
                self.assertEqual(page.locator("#camModeBtn").inner_text().strip(), "Ortho")
                page.keyboard.press("1")
                self.assertIn("FRONT", page.locator("#viewerHint").inner_text())
                page.keyboard.press("f")

                # Verify Transform Inspector numeric edit + Ground to Y=0 + Reset Transform
                page.locator("#posY").fill("1.25")
                page.locator("#posY").dispatch_event("change")
                page.locator("#groundBtn").click()
                pos_y_after_ground = float(page.locator("#posY").input_value())
                self.assertAlmostEqual(pos_y_after_ground, 0.0, delta=0.05)

                page.locator("#posX").fill("2.5")
                page.locator("#posX").dispatch_event("change")
                page.locator("#resetTfBtn").click()
                self.assertAlmostEqual(float(page.locator("#posX").input_value()), 0.0, delta=0.01)
                self.assertAlmostEqual(float(page.locator("#posY").input_value()), 0.0, delta=0.01)

                # Verify Gizmo always-on-top depthTest === false & - / = scale shortcuts
                self.assertTrue(page.evaluate("() => window.__STUDIO_DEBUG__.isGizmoDepthTestDisabled()"))
                s0 = page.evaluate("() => window.__STUDIO_DEBUG__.getGizmoScale()")
                page.keyboard.press("=")
                s_up = page.evaluate("() => window.__STUDIO_DEBUG__.getGizmoScale()")
                self.assertGreater(s_up, s0)
                page.keyboard.press("-")
                s_dn = page.evaluate("() => window.__STUDIO_DEBUG__.getGizmoScale()")
                self.assertAlmostEqual(s_dn, s0, delta=0.02)

                browser.close()
        finally:
            srv.should_exit = True
            t.join(timeout=5)

        self.assertEqual(external_requests, [], msg=f"External CDN/requests detected: {external_requests}")
        self.assertEqual(page_errors, [], msg=f"Page errors: {page_errors}")
        self.assertEqual(console_errors, [], msg=f"Console errors: {console_errors}")

    def test_webgl_disabled_graceful_fallback_keeps_ui_alive(self) -> None:
        import uvicorn
        from playwright.sync_api import sync_playwright

        app = web_server.create_app()
        port = _find_free_port()
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
        srv = uvicorn.Server(config)
        t = threading.Thread(target=srv.run, daemon=True)
        t.start()
        for _ in range(40):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)

        page_errors: list[str] = []
        try:
            with sync_playwright() as p:
                browser = launch_chromium(p, headless=True, args=["--disable-webgl", "--disable-3d-apis"])
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle", timeout=30000)

                # Health bar & job list must still load even when WebGL is disabled
                page.wait_for_function(
                    "() => !document.getElementById('healthBar')?.textContent?.includes('檢查本機引擎')",
                    timeout=10000,
                )
                page.wait_for_function(
                    "() => document.getElementById('jobList')?.textContent?.includes('iron_chest_smoke')",
                    timeout=10000,
                )
                self.assertFalse(page.evaluate("() => window.__STUDIO_DEBUG__.isWebGLReady()"))
                # Switching to 6-View QC Sheet must still work smoothly
                page.locator('.tab[data-tab="qc"]').click()
                self.assertIn("active", page.locator("#tab-qc").get_attribute("class") or "")
                browser.close()
        finally:
            srv.should_exit = True
            t.join(timeout=5)

        self.assertEqual(page_errors, [], msg=f"Uncaught page errors when WebGL disabled: {page_errors}")


if __name__ == "__main__":
    unittest.main()
