import types
import unittest

from src.asset_factory.generators import dispatcher as d


def _ns(log):
    def wf_trellis(*a, **k):
        return {"up": {"inputs": {"target_resolution": 1536}}, "remesh": {"inputs": {"resolution": 768}},
                "dec": {"inputs": {"target_face_count": 200000}}, "ao": {}, "nrm": {},
                "apply": {"inputs": {"occlusion": ["ao", 0], "normal_map": ["nrm", 0], "base_color": ["bake", 0]}}}

    def comfy_run(graph, label, timeout=3600):
        log.append(timeout)
        return {}

    return types.SimpleNamespace(wf_trellis=wf_trellis, comfy_run=comfy_run, comfy_free=lambda: log.append("free"))


class TrellisVramProfileTests(unittest.TestCase):
    def test_graph_is_forced_to_1024_and_item_timeout_caps_comfy_run(self):
        log = []
        ns = _ns(log)
        d.install_trellis_vram_profile(ns, item_timeout_s=300)
        g = ns.wf_trellis("x.png", "p", 1)
        self.assertEqual(g["up"]["inputs"]["target_resolution"], 1024)
        self.assertNotIn("ao", g)
        self.assertNotIn("occlusion", g["apply"]["inputs"])
        ns.comfy_run(g, "trellis32", timeout=3600)
        ns.comfy_free()  # 跑過任務後要完整卸載（模型常駐會 OOM）
        ns.comfy_free()  # 沒有新任務時不重複釋放
        self.assertEqual(log, [300, "free"])

    def test_fallback_retries_same_engine_at_lower_remesh_before_pixal3d(self):
        profile = {"upsample": 1024, "remesh": 768, "cascade": 1}
        calls = []

        def generate(engine, seed, tag):
            calls.append((engine, profile["remesh"], seed, profile["cascade"]))
            if len(calls) == 1:
                raise RuntimeError("torch.OutOfMemoryError: CUDA out of memory")

        res = d.run_3d_with_fallback(generate, profile, engine="trellis32", seed=42, tag="t", reset=lambda: None)
        self.assertEqual(calls, [("trellis32", 768, 42, 1), ("trellis32", 512, 42, 0)])
        self.assertTrue(res["ok"] and res["oom"] and res["fallback"])
        self.assertEqual(profile["remesh"], 768)

    def test_vegetation_starts_at_1024_remesh_512(self):
        # v26：植被先跑 1024 上採樣＋remesh 512（cascade=1），沒有 OOM 就不降階（v25 一律 512 無 cascade）
        profile = {"upsample": 1024, "remesh": 768, "cascade": 1}
        calls = []

        def generate(engine, seed, tag):
            calls.append((profile["remesh"], profile["cascade"]))

        res = d.run_3d_with_fallback(generate, profile, engine="trellis32", seed=1, tag="t", reset=lambda: None, low_vram_first=True)
        self.assertEqual(calls, [(512, 1)])
        self.assertFalse(res["oom"])

    def test_all_attempts_fail_reports_every_error(self):
        def generate(engine, seed, tag):
            raise IndexError(engine)

        res = d.run_3d_with_fallback(generate, {"upsample": 1024, "remesh": 768, "cascade": 1}, engine="trellis32", seed=1, tag="t", reset=lambda: None)
        self.assertFalse(res["ok"])
        self.assertEqual(res["attempts"], 3)
        self.assertIn("cascade0", res["error"])
        self.assertIn("cascade1", res["error"])
        self.assertNotIn("pixal3d", res["error"])


if __name__ == "__main__":
    unittest.main()


class BatchManifestCarriesFlagsTests(unittest.TestCase):
    def test_low_vram_flag_reaches_worker_manifest(self):
        import json, os, tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            img = os.path.join(td, "c.png"); open(img, "wb").write(b"x" * 2048)
            captured = {}

            def fake_run(cmd, **kw):
                mp = cmd[cmd.index("--batch-manifest") + 1]
                captured["items"] = json.load(open(mp))
                return mock.Mock(stdout="", stderr="", returncode=0)

            with mock.patch.object(d.subprocess, "run", fake_run), mock.patch.object(d, "free_comfy_vram", lambda *a, **k: None):
                d.batch_generate_3d([{"asset_id": "t", "front_rgba": img, "out_glb": os.path.join(td, "t.glb"), "low_vram_first": True}], work_dir=td)
            self.assertTrue(captured["items"][0]["low_vram_first"])
