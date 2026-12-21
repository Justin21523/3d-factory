"""M18-W2-P2c: run heavy 3D work OUTSIDE the Discord bot's 700M cgroup.

The Discord bot (user-bots.slice, MemoryMax=700M, CPUWeight=20) stays a thin front end. A heavy job (/gen3d and other DAG runs) is started as an
independent transient *service* under ai.slice (the user-level ai.slice, 54G ledger of D8b) with `systemd-run --user --unit=3d-job-<id> --slice=ai.slice`.
NEVER --scope: a scope is a child of the caller, a bot restart would take the job with it.
Why not the :8770/mcp/3d_create path for the bot (documented in the P2c report): the bot would need its own gateway Bearer token (a new credential),
and submit_asset_job(auto_run=True) is one synchronous multi-hour MCP call. The DAG itself still goes through the same dispatcher => gpu-lease / engine-switch
(RTX 5080 shared with H3 and ComfyUI). Guards here: exam mode refuses, at most ONE heavy job at a time.
Pure helpers take injectable `runner`/`lock_dir` so tests need no systemd.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
from contextlib import contextmanager
from typing import Any, Callable

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", ".."))
RUNNER_PY = os.environ.get("FACTORY_JOB_PYTHON", os.path.join(REPO_ROOT, ".venv-mcp", "bin", "python"))
EXAM_NETGUARD = os.environ.get("EXAM_NETGUARD_BIN", os.path.expanduser("~/.local/bin/exam-netguard"))
LOCK_PATH = os.environ.get("FACTORY_HEAVY_LOCK", f"/run/user/{os.getuid()}/3d-heavy-job.lock")
UNIT_PREFIX = "3d-job-"
SLICE = "ai.slice"
MSG_EXAM = "目前處於零雲端考試模式，已暫停 3D 生成任務。考試結束（exam-netguard off）後再下達。"
MSG_BUSY = "目前已有 3D 任務執行中，請稍候（同時最多 1 個重工作；完成後再下達）。"
MSG_EXAM_UNKNOWN = "無法確認考試模式狀態（exam-netguard 查詢失敗），為安全起見暫不啟動 3D 任務。"

Run = Callable[..., Any]


def _run(argv: list[str], timeout: int = 20) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)


def exam_mode_on(run: Run = _run) -> tuple[bool | None, str]:
    """True = exam on (or partly on), False = off, None = cannot tell (caller must fail closed)."""
    try:
        done = run([EXAM_NETGUARD, "status", "--json"])
        data = json.loads((done.stdout or "").strip().splitlines()[-1])
    except Exception as exc:
        return None, type(exc).__name__
    on = bool(data.get("on")) or bool(data.get("nft")) or bool(data.get("hosts_sinkhole"))
    return on, "on" if on else "off"


def active_heavy_units(run: Run = _run) -> list[str]:
    try:
        done = run(["systemctl", "--user", "list-units", f"{UNIT_PREFIX}*", "--type=service", "--state=active,activating,deactivating",
                    "--no-legend", "--plain"])
    except Exception:
        return ["?"]   # cannot tell -> treat as busy (fail closed)
    return [ln.split()[0] for ln in (done.stdout or "").splitlines() if ln.strip().startswith(UNIT_PREFIX)]


@contextmanager
def _lock(path: str):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def unit_name(job_id: str) -> str:
    return UNIT_PREFIX + re.sub(r"[^A-Za-z0-9_.-]+", "_", job_id)[:80]


def build_command(job_id: str, artifacts_root: str, mode: str = "dag") -> list[str]:
    return ["systemd-run", "--user", f"--unit={unit_name(job_id)}", f"--slice={SLICE}", "--collect", "--quiet",
            "-p", f"WorkingDirectory={REPO_ROOT}", "-p", "Type=exec",
            "--", RUNNER_PY, "-m", "src.discord_bot.job_runner", mode, job_id, artifacts_root]


def launch(job_id: str, artifacts_root: str, *, mode: str = "dag", run: Run = _run, lock_path: str = LOCK_PATH) -> dict[str, Any]:
    """-> {ok, unit} or {ok False, reason: exam|busy|exam_unknown|start_failed, message}. Check + start happen under one flock."""
    with _lock(lock_path):
        on, detail = exam_mode_on(run)
        if on is None:
            return {"ok": False, "reason": "exam_unknown", "message": MSG_EXAM_UNKNOWN, "detail": detail}
        if on:
            return {"ok": False, "reason": "exam", "message": MSG_EXAM}
        busy = active_heavy_units(run)
        if busy:
            return {"ok": False, "reason": "busy", "message": MSG_BUSY, "running": busy}
        cmd = build_command(job_id, artifacts_root, mode)
        try:
            done = run(cmd, timeout=30)
        except Exception as exc:
            return {"ok": False, "reason": "start_failed", "message": f"3D 任務啟動失敗（{type(exc).__name__}）"}
        if getattr(done, "returncode", 1) != 0:
            return {"ok": False, "reason": "start_failed", "message": "3D 任務啟動失敗：" + (done.stderr or "")[-200:].strip()}
        return {"ok": True, "unit": unit_name(job_id), "slice": SLICE, "command": cmd}


def is_running(job_id: str, run: Run = _run) -> bool:
    return unit_name(job_id) + ".service" in active_heavy_units(run)


def result_path(job_id: str, artifacts_root: str) -> str:
    return os.path.join(artifacts_root, "staging", job_id, "runner_result.json")


def read_result(job_id: str, artifacts_root: str) -> dict[str, Any] | None:
    try:
        with open(result_path(job_id, artifacts_root), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


CALLABLE_HANDLERS = frozenset({"handle_animate", "handle_mocap", "handle_gen_world", "handle_gen_kit"})


def launch_call(handler: str, kwargs: dict[str, Any], artifacts_root: str, *, run: Run = _run, lock_path: str = LOCK_PATH) -> dict[str, Any]:
    """Run one whitelisted heavy handler (animate / mocap / full world / full kit) in its own transient service. kwargs must be JSON-able
    and carry no identity: the runner supplies its own (the job was already authorised by the bot before this call)."""
    import uuid
    if handler not in CALLABLE_HANDLERS:
        return {"ok": False, "reason": "bad_handler", "message": "不支援的重工作"}
    call_id = f"call_{handler.removeprefix('handle_')}_{uuid.uuid4().hex[:8]}"
    d = os.path.join(artifacts_root, "staging", call_id)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "call.json"), "w", encoding="utf-8") as f:
        json.dump({"handler": handler, "kwargs": kwargs}, f, ensure_ascii=False)
    res = launch(call_id, artifacts_root, mode="call", run=run, lock_path=lock_path)
    res["job_id"] = call_id
    return res


async def wait_result(job_id: str, artifacts_root: str, *, poll: float = 15.0, timeout: float = 6 * 3600) -> dict[str, Any] | None:
    """Poll for the runner's result file (the unit may outlive a bot restart; call again with the same id after a restart)."""
    import asyncio
    waited = 0.0
    while waited < timeout:
        res = read_result(job_id, artifacts_root)
        if res is not None:
            return res
        if not await asyncio.to_thread(is_running, job_id):
            return read_result(job_id, artifacts_root) or {"ok": False, "status": "RUNNER_EXITED", "last_error": "工作程序已結束但沒有結果檔"}
        await asyncio.sleep(poll)
        waited += poll
    return {"ok": False, "status": "TIMEOUT", "last_error": "等待逾時（工作可能仍在背景執行：systemctl --user status " + unit_name(job_id) + "）"}
