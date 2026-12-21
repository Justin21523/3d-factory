"""Entry point of the transient service `3d-job-<id>` (see heavy_job.py): python -m src.discord_bot.job_runner <job_id> <artifacts_root>.
Runs the DAG (gpu-lease inside the dispatcher) and writes a small result file for the bot to read. Holds no Discord token."""
from __future__ import annotations

import json
import os
import sys

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)


OWNER_RUNNER_ID = 1398257678689763499   # the bot authorised the request before launching; the runner acts for the owner only


def run_call(job_id: str, root: str) -> dict:
    from src.discord_bot import handlers
    from src.discord_bot.heavy_job import CALLABLE_HANDLERS
    with open(os.path.join(root, "staging", job_id, "call.json"), encoding="utf-8") as f:
        spec = json.load(f)
    if spec.get("handler") not in CALLABLE_HANDLERS:
        raise ValueError("handler not allowed")
    kw = dict(spec.get("kwargs") or {})
    kw.pop("user_id", None); kw.pop("is_bot", None); kw.pop("allowed_ids", None)
    res = getattr(handlers, spec["handler"])(user_id=OWNER_RUNNER_ID, is_bot=False, allowed_ids=frozenset({OWNER_RUNNER_ID}), artifacts_root=root, **kw)
    return {"ok": bool(res.get("ok", True)), "status": "DONE", "result": json.loads(json.dumps(res, default=str))}


def main(argv: list[str]) -> int:
    if len(argv) not in (3, 4):
        print("usage: job_runner [dag|call] <job_id> <artifacts_root>", file=sys.stderr)
        return 2
    mode = argv[1] if len(argv) == 4 else "dag"
    job_id, root = argv[-2], argv[-1]
    from src.asset_factory.dag_orchestrator import run_asset_dag
    from src.discord_bot.heavy_job import result_path

    out = result_path(job_id, root)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    try:
        if mode == "call":
            res = run_call(job_id, root)
        else:
            st = run_asset_dag(job_id, root)
            res = {k: st.get(k) for k in ("job_id", "asset_id", "status", "published_dir", "staging_dir", "last_error", "category", "profile")}
            res["ok"] = True
    except Exception as exc:   # never leave the bot waiting without an answer
        res = {"ok": False, "job_id": job_id, "status": "RUNNER_ERROR", "last_error": f"{type(exc).__name__}: {exc}"[:500]}
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False)
    os.replace(tmp, out)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
