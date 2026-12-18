"""SPOKE-B-HOTFIX-STDOUT：generate_and_verify_concept_2d 解析 worker 的 proc.stdout（迴歸測試）。

修正前 dispatcher.py 用了未定義的 `stdout_txt`，概念圖 worker 成功（rc=0、RGBA 已寫出）之後一定丟 NameError，
導致所有純文字 prompt 的 text→3D 失敗。這裡把 gpu-lease 子程序換成假的 CompletedProcess，不碰 GPU／ComfyUI／VLM。
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from src.asset_factory.generators import dispatcher


def _fake_worker(stdout, *, write_concept: bool):
    """回傳一個假的 subprocess.run：照 worker 的行為寫出 RGBA（與概念圖），stdout 帶 CONCEPT2D_OK 行。"""

    def _run(cmd, **kwargs):
        out_glb = cmd[cmd.index("--out-glb") + 1]
        work_dir = cmd[cmd.index("--work-dir") + 1]
        with open(out_glb, "wb") as f:
            f.write(b"rgba")
        text = stdout
        if write_concept:
            src = os.path.join(work_dir, "worker_concept.png")
            with open(src, "wb") as f:
                f.write(b"concept")
            text = stdout.replace("__CONCEPT__", src)
        return subprocess.CompletedProcess(cmd, 0, stdout=text, stderr="")

    return _run


class Concept2DStdoutHotfixTest(unittest.TestCase):
    def _call(self, fake):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(dispatcher.subprocess, "run", side_effect=fake), \
                mock.patch.object(dispatcher, "free_comfy_vram", lambda *a, **k: None):
            res = dispatcher.generate_and_verify_concept_2d(
                "hotfix_lantern", "a small iron lantern", category="prop", out_dir=td, skip_vlm=True, max_retries=1
            )
            res["_c2d_exists"] = bool(res.get("concept_2d")) and os.path.isfile(res["concept_2d"])
            res["_rgba_exists"] = os.path.isfile(res.get("concept_rgba", ""))
            return res

    def test_parses_concept2d_ok_line_from_proc_stdout(self):
        meta = {"concept_2d": "__CONCEPT__", "vram_peak_mib": 12345}
        stdout = "gpu-lease: lease #1 granted\nCONCEPT2D_OK " + json.dumps(meta) + "\n"
        res = self._call(_fake_worker(stdout, write_concept=True))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["vram_peak_mib"], 12345)
        self.assertTrue(res["_c2d_exists"], "concept_2d 應從 CONCEPT2D_OK 指向的檔案複製出來")
        self.assertTrue(res["_rgba_exists"])
        self.assertEqual(res["vlm_notes"], "vlm_skipped")

    def test_none_stdout_does_not_crash(self):
        res = self._call(_fake_worker(None, write_concept=False))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["vram_peak_mib"], 0)
        self.assertFalse(res["_c2d_exists"])


if __name__ == "__main__":
    unittest.main()
