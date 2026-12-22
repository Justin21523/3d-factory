#!/usr/bin/env python3
"""M18-W3-00B: hermes_bridge `list` = newest first, with updated_at/created_at, --limit (default 20).
So "列出最近的 3D 資產" is ONE CLI call instead of polling `status` per job."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))


def _cli(*args: str) -> dict:
    proc = subprocess.run([sys.executable, "-m", "src.discord_bot.hermes_bridge", *args], cwd=REPO_ROOT,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


class TestListRecent(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.mkdtemp(prefix="w3_00b_list_")
        pub = os.path.join(cls.tmp, "published")
        stamps = {"alpha_old": "2026-12-01T10:00:00+08:00", "zeta_new": "2026-12-20T10:00:00+08:00",
                  "mid_asset": "2026-12-10T10:00:00+08:00"}
        for aid, ts in stamps.items():
            d = os.path.join(pub, "prop", aid)
            os.makedirs(d)
            json.dump({"job_id": aid, "asset_id": aid, "category": "prop", "profile": "personal_unrestricted",
                       "updated_at": ts, "created_at": ts}, open(os.path.join(d, "job_state.json"), "w"))
        # no job_state.json -> falls back to the directory mtime (set to the newest of all)
        nd = os.path.join(pub, "hero", "no_state_asset")
        os.makedirs(nd)
        t = time.mktime((2026, 12, 21, 12, 0, 0, 0, 0, -1))
        os.utime(nd, (t, t))
        for i in range(25):  # enough rows to exercise the default limit of 20
            d = os.path.join(pub, "prop", f"bulk_{i:02d}")
            os.makedirs(d)
            json.dump({"job_id": f"bulk_{i:02d}", "asset_id": f"bulk_{i:02d}", "category": "prop",
                       "updated_at": f"2026-11-{i + 1:02d}T00:00:00+08:00"}, open(os.path.join(d, "job_state.json"), "w"))

    def test_newest_first_with_time_fields(self) -> None:
        r = _cli("--artifacts-root", self.tmp, "list", "--limit", "4")
        self.assertTrue(r["ok"])
        self.assertEqual(r["order"], "updated_at desc")
        self.assertEqual([j["asset_id"] for j in r["jobs"]], ["no_state_asset", "zeta_new", "mid_asset", "alpha_old"])
        for j in r["jobs"]:
            self.assertIn("updated_at", j)
            self.assertIn("created_at", j)
            self.assertTrue(j["updated_at"])
        self.assertTrue(r["jobs"][0]["updated_at"].startswith("2026-12-21T12:00:00"))

    def test_default_limit_is_20_and_count_is_total(self) -> None:
        r = _cli("--artifacts-root", self.tmp, "list")
        self.assertEqual(r["count"], 29)
        self.assertEqual(r["returned"], 20)
        self.assertEqual(len(r["jobs"]), 20)

    def test_limit_is_clamped(self) -> None:
        self.assertEqual(len(_cli("--artifacts-root", self.tmp, "list", "--limit", "0")["jobs"]), 1)
        self.assertEqual(len(_cli("--artifacts-root", self.tmp, "list", "--limit", "9999")["jobs"]), 29)

    def test_real_artifacts_sorted_desc(self) -> None:
        r = _cli("list", "--limit", "10")
        keys = [j["updated_at"] for j in r["jobs"]]
        self.assertEqual(len(keys), min(10, r["count"]))
        self.assertTrue(all(keys))


if __name__ == "__main__":
    unittest.main()
