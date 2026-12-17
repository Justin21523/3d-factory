import os
import tempfile
import unittest
from unittest import mock

from src.asset_factory import kit_generator as kg


class KitBatchRetryTests(unittest.TestCase):
    """批次重做排程邏輯（生成與 DAG 以注入函式取代；真實 GPU 驗證在 Stage 3A）。"""

    def _run(self, dag_status_by_call):
        calls = {"c2d": [], "b3d": []}

        def c2d(items, *, work_dir, **k):
            calls["c2d"].append([(i["asset_id"], i.get("seed", 42)) for i in items])
            out = {}
            for i in items:
                d = os.path.join(work_dir, i["asset_id"]); os.makedirs(d, exist_ok=True)
                p = os.path.join(d, "concept_rgba.png")
                open(p, "wb").write(b"x" * 4096)
                out[i["asset_id"]] = {"ok": True, "concept_rgba": p}
            return {"items": out}

        def b3d(items, *, work_dir, **k):
            calls["b3d"].append([i["asset_id"] for i in items])
            os.makedirs(work_dir, exist_ok=True)
            for i in items:
                open(i["out_glb"], "wb").write(b"g" * 9000)
            return {"items": {i["asset_id"]: {"ok": True, "out_glb": i["out_glb"]} for i in items}, "oom_count": 0}

        jobs = {}
        seen = {}

        def submit(**k):
            jid = f"{k['asset_id']}_{len(jobs)}"
            jobs[jid] = k["asset_id"]
            return {"job_id": jid, "asset_id": k["asset_id"], "category": k["category"]}

        def dag(job_id, root):
            aid = jobs[job_id]
            n = seen.get(aid, 0); seen[aid] = n + 1
            status = dag_status_by_call(aid, n)
            return {"job_id": job_id, "asset_id": aid, "category": "prop", "status": status, "last_error": None}

        manifest = {"kit_name": "retry_t", "items": [{"asset_id": "a", "prompt": "a"}, {"asset_id": "b", "prompt": "b"}]}
        with tempfile.TemporaryDirectory() as root, mock.patch.multiple(
            kg, batch_generate_concept_2d=c2d, batch_generate_3d=b3d, submit_asset_job=submit,
            run_asset_dag=dag, free_comfy_vram=lambda: None,
        ):
            return kg.run_theme_kit_batch(manifest, dry_run=False, artifacts_root=root), calls

    def test_failed_item_is_regenerated_in_a_batch_with_new_seed(self):
        rep, calls = self._run(lambda aid, n: "FAILED" if (aid == "b" and n == 0) else "PUBLISHED")
        self.assertEqual((rep["first_pass_published"], rep["published_count"], rep["retry_rounds"]), (1, 2, 1))
        self.assertEqual(calls["c2d"][1], [("b", 42 + kg.RETRY_SEED_STEP)])
        self.assertEqual(calls["b3d"], [["a", "b"], ["b"]])
        self.assertEqual(rep["item_count"], 2)

    def test_retry_rounds_are_capped(self):
        rep, calls = self._run(lambda aid, n: "FAILED" if aid == "b" else "PUBLISHED")
        self.assertEqual(rep["retry_rounds"], kg.MAX_BATCH_RETRY_ROUNDS)
        self.assertEqual(len(calls["b3d"]), 1 + kg.MAX_BATCH_RETRY_ROUNDS)
        self.assertEqual(rep["published_count"], 1)


if __name__ == "__main__":
    unittest.main()
