#!/usr/bin/env python3
"""純本地零雲端冒煙驗證（P3-9）：以真正的 MCP stdio 傳輸呼叫全部 28 個工具，加上 :8082 本地 LLM 與 Hermes CLI。

本地 Agent（M18）實際的用法是把 `python -m src.mcp_servers.<server>` 當 stdio 子程序掛上去。這個腳本照同樣方式：
- 啟動 create／game／world 三個 server（`.venv-mcp`：fastmcp＋ai_env 的 numpy／trimesh／cv2）。
- 列出工具（必須正好 17＋6＋5＝28 個），再逐一 call_tool。參數用真實的已發佈資產，不用 mock。
- 整棵程序樹稽核（M18-W2-01b，預設開啟）：整個腳本在 `strace -f` 下重跑，任何子程序（含原生執行檔）的非 loopback 連線、
  連到 proxy 丟棄埠 :9、DNS 查詢都算違規（scripts/net_tree_audit.py）。strace 下 snap launcher 起不來，所以改用 snap 內的
  chrome 執行檔。`--no-strace` 可關閉。systemd 等既有常駐服務代勞的連線不在這棵樹裡。
- 零雲端守門：server 程序以 PYTHONPATH 注入 sitecustomize，用 sys.addaudithook 攔截 socket.connect／getaddrinfo。
  非 loopback 連線一律拒絕，並寫進 violations log。HTTP(S)_PROXY 指向 127.0.0.1:9（discard），
  讓會讀 proxy 的子程序也連不出去。Blender／Godot 等外部執行檔內的連線不在 Python 稽核範圍，報告另註。

用法：python3 scripts/local_zero_cloud_smoke.py [--skip-world] [--out artifacts/smoke_p39/report.json]
輸出：每個工具的 ok／錯誤／秒數／摘要，`all_ok` 需要 28/28 工具成功、:8082 成功、Hermes 成功、零雲端違規 0。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from typing import Any

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENV_PY = os.path.join(REPO, ".venv-mcp", "bin", "python")
LLM_URL = os.environ.get("LOCAL_LLM_URL", "http://127.0.0.1:8082/v1/chat/completions")
LLM_MODEL = "llm-local/iq3s"
SNAP_CHROME = "/snap/chromium/current/usr/lib/chromium-browser/chrome"
EXPECTED = {"create": 17, "game": 6, "world": 5}

GUARD_SRC = r'''
import os, socket, sys, json, time
_LOG = os.environ.get("ZERO_CLOUD_LOG")
_LOCAL = ("127.", "::1", "localhost", "0.0.0.0")
def _is_local(host):
    h = str(host or "")
    return h == "" or h.startswith(_LOCAL) or h == "::ffff:127.0.0.1"
def _hook(event, args):
    if event == "socket.connect":
        sock, addr = args[0], args[1]
        if getattr(sock, "family", None) in (socket.AF_INET, socket.AF_INET6) and isinstance(addr, tuple) and not _is_local(addr[0]):
            _deny(event, addr[0], addr[1] if len(addr) > 1 else None)
    elif event == "socket.getaddrinfo":
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode(errors="ignore")
        if host and not _is_local(host):
            _deny(event, host, args[1] if len(args) > 1 else None)
def _deny(event, host, port):
    if _LOG:
        with open(_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.time(), "pid": os.getpid(), "event": event, "host": str(host), "port": str(port),
                                "argv": " ".join(sys.argv)[:200]}) + "\n")
    raise ConnectionRefusedError(f"zero-cloud guard: blocked {event} to {host}:{port}")
sys.addaudithook(_hook)
'''


def _guard_env(work: str) -> tuple[dict[str, str], str]:
    gdir = os.path.join(work, "guard")
    os.makedirs(gdir, exist_ok=True)
    with open(os.path.join(gdir, "sitecustomize.py"), "w", encoding="utf-8") as f:
        f.write(GUARD_SRC)
    log = os.path.join(work, "zero_cloud_violations.jsonl")
    open(log, "w").close()
    env = dict(os.environ)
    env.update({
        "PYTHONPATH": os.pathsep.join([gdir, REPO]),
        "ZERO_CLOUD_LOG": log,
        "HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
        "http_proxy": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9",
        "NO_PROXY": "localhost,127.0.0.1,::1", "no_proxy": "localhost,127.0.0.1,::1",
        "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_DATASETS_OFFLINE": "1",
        "PYTHONUNBUFFERED": "1",
        "FASTMCP_CHECK_FOR_UPDATES": "off", "HF_HUB_DISABLE_TELEMETRY": "1", "DO_NOT_TRACK": "1",
    })
    if os.path.isfile(SNAP_CHROME):
        env.setdefault("WORLD_CHROMIUM_BIN", SNAP_CHROME)
    return env, log


def _summ(obj: Any, n: int = 260) -> str:
    try:
        s = json.dumps(obj, ensure_ascii=False, default=str)
    except Exception:
        s = str(obj)
    return s[:n]


def check_local_llm() -> dict[str, Any]:
    body = json.dumps({
        "model": LLM_MODEL,
        "messages": [{"role": "user", "content": "Reply with exactly one word: ready"}],
        "max_tokens": 16, "temperature": 0,
        "chat_template_kwargs": {"enable_thinking": False},
    }).encode()
    t0 = time.monotonic()
    try:
        req = urllib.request.Request(LLM_URL, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as r:
            d = json.loads(r.read())
        txt = d["choices"][0]["message"]["content"]
        return {"ok": bool(txt.strip()), "model": d.get("model"), "reply": txt.strip()[:40], "usage": d.get("usage"),
                "elapsed_s": round(time.monotonic() - t0, 2)}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}


def check_hermes(env: dict[str, str], asset_id: str) -> dict[str, Any]:
    out = {}
    for name, argv in (("list", ["list"]), ("qc", ["qc", "--asset-id", asset_id])):
        p = subprocess.run([sys.executable, "-m", "src.discord_bot.hermes_bridge", *argv], cwd=REPO, env=env,
                           capture_output=True, text=True, timeout=120)
        try:
            data = json.loads(p.stdout)
        except Exception:
            data = {}
        out[name] = {"rc": p.returncode, "ok": p.returncode == 0 and bool(data.get("ok", True)), "stdout_head": p.stdout[:160],
                     "stderr_tail": p.stderr[-200:]}
    out["ok"] = all(v["ok"] for v in out.values())
    return out


def build_calls(work: str, skip_world: bool) -> dict[str, list[tuple[str, dict[str, Any]]]]:
    pub = os.path.join(REPO, "artifacts", "published")
    wand_dir = os.path.join(pub, "prop", "steam_tesla_coil_wand_v26b")
    hero_src = os.path.join(pub, "hero", "steam_aviator_captain_v26b", "asset_master.glb")
    barrel_src = os.path.join(pub, "prop", "steam_brass_oil_drum_v26b", "asset_master.glb")
    inp = os.path.join(work, "inputs")
    os.makedirs(inp, exist_ok=True)
    wand = shutil.copy2(os.path.join(wand_dir, "asset_master.glb"), os.path.join(inp, "wand.glb"))
    hero = shutil.copy2(hero_src, os.path.join(inp, "hero.glb"))
    barrel = shutil.copy2(barrel_src, os.path.join(inp, "barrel.glb"))
    o = lambda *p: os.path.join(work, "out", *p)  # noqa: E731
    os.makedirs(o(), exist_ok=True)
    root = os.path.join(work, "artifacts_root")
    spec = {
        "schema_version": "1.0.0",
        "room_bounds_m": {"min": [0.0, 0.0, 0.0], "max": [6.0, 3.0, 5.0]},
        "entities": [
            {"id": "table", "asset": "table.glb", "size_m": [1.2, 0.75, 0.8], "rot_dof": "yaw_only"},
            {"id": "chair", "asset": "chair.glb", "size_m": [0.5, 0.9, 0.5], "rot_dof": "yaw_only"},
        ],
        "constraints": [{"id": "c1", "type": "min_clearance", "subject": "chair", "target": "table", "min_m": 0.4}],
    }
    calls: dict[str, list[tuple[str, dict[str, Any]]]] = {
        "create": [
            ("submit_asset_job", {"asset_id": "smoke_p39_wand", "input_path": wand, "category": "prop", "profile": "personal_unrestricted",
                                  "prompt": "steampunk copper tesla coil wand staff with glowing blue arc rings, RPG 3D wand",
                                  "mock_vlm": False, "artifacts_root": root}),
            ("get_asset_job_status", {"job_id": "@job_id", "artifacts_root": root}),
            ("retry_asset_stage", {"job_id": "@job_id", "stage": "tier2_vlm", "artifacts_root": root}),
            ("run_asset_qc", {"input_path": wand, "out_path": o("qc_wand.json"), "profile": "prop"}),
            ("export_engine_variants", {"input_path": wand, "out_dir": o("engine_variants")}),
            ("search_3d_assets", {"query": "steampunk tesla coil wand", "top_k": 3, "min_score": 0.3}),
            ("submit_theme_kit", {"theme": "zero cloud smoke mini kit", "kit_name": "smoke_p39_kit", "dry_run": True, "mock_vlm": True,
                                  "artifacts_root": root}),
            ("build_character_vrm", {"input_path": hero, "out_dir": o("vrm"), "asset_id": "smoke_p39_captain"}),
            ("extract_video_mocap", {"asset_id": "smoke_p39_captain", "char_glb": hero, "video_path": o("no_video.mp4"),
                                     "out_glb": o("mocap.glb"), "dry_run": True}),
            ("create_material_variant", {"input_path": wand, "out_path": o("wand_snow.glb"), "variant": "snow", "tex_size": 512}),
            ("create_destructible_asset", {"input_path": barrel, "out_dir": o("destructible"), "pieces": 4}),
            ("attach_socket_prop", {"character_glb": hero, "prop_glb": wand, "out_glb": o("hero_with_wand.glb"), "socket": "back_socket",
                                    "scale": 0.6}),
            ("export_3d_print_stl", {"input_path": wand, "out_stl": o("wand.stl"), "target_height_mm": 120.0}),
            ("diagnose_asset", {"asset_dir": wand_dir, "use_llm": True}),
            ("auto_repair_asset", {"input_path": wand, "out_path": o("wand_repaired.glb")}),
            ("inspect_rig_and_motions", {"glb_path": hero}),
            ("edit_character_motion", {"glb_path": hero, "out_glb": o("hero_fast_walk.glb"), "asset_id": "smoke_p39_captain",
                                       "clip_name": "walk_forward-loop", "speed_scale": 1.25}),
        ],
        "game": [
            ("export_validate_glb", {"input_path": wand, "out_glb": o("wand_validated.glb"), "profile": "prop",
                                     "out_report": o("wand_validated.json")}),
            ("solve_spatial_layout", {"spec": spec, "restarts": 2}),
            ("validate_preflight_physics", {"spec": spec, "resolved": "@resolved",
                                            "jumps": [{"delta_h": 0.8, "gap_m": 1.2, "v_jump": 5.5, "g": 15.0}]}),
            ("import_engine_asset", {"asset_path": wand, "engine": "godot", "dest_dir": o("godot_import")}),
            ("run_deterministic_gates", {"baseline_snapshot": {"PICKUP_RADIUS": 1.0, "TIME_LIMIT_S": 90.0},
                                         "current_constants": {"PICKUP_RADIUS": 1.0, "TIME_LIMIT_S": 90.0}}),
            ("agent_bridge_rpc", {"host": "127.0.0.1", "port": "@godot_port", "method": "get_telemetry", "params": {}}),
        ],
        "world": [] if skip_world else [
            ("plan_world_blueprint", {"prompt": "small cozy lakeside village with a stone bridge and a few trees",
                                      "world_id": "smoke_p39_world", "use_llm": True}),
            ("build_terrain_and_pads", {"blueprint_path": "@blueprint"}),
            ("assemble_world_rag", {"blueprint_path": "@blueprint"}),
            ("bake_and_export_world", {"blueprint_path": "@blueprint"}),
            ("verify_world_walkthrough", {"world_dir": "@world_dir", "record_video": True, "use_vlm": True, "frames_count": 90}),
        ],
    }
    return calls


def _resolve(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    return {k: (ctx.get(v[1:]) if isinstance(v, str) and v.startswith("@") else v) for k, v in args.items()}


def _learn(name: str, data: Any, ctx: dict[str, Any]) -> None:
    if not isinstance(data, dict):
        return
    if name == "submit_asset_job":
        ctx["job_id"] = data.get("job_id")
    elif name == "solve_spatial_layout":
        ctx["resolved"] = data.get("resolved_transforms") or {}
    elif name == "plan_world_blueprint":
        ctx["world_planner_source"] = data.get("planner_source")
        bp = data.get("blueprint_path") or data.get("path")
        ctx["blueprint"] = bp
        ctx["world_dir"] = os.path.dirname(bp) if bp else None


async def run_server(server: str, calls: list[tuple[str, dict[str, Any]]], env: dict[str, str], ctx: dict[str, Any],
                     log_dir: str) -> dict[str, Any]:
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport

    transport = StdioTransport(command=VENV_PY, args=["-m", f"src.mcp_servers.{server}_server"], env=env, cwd=REPO,
                               log_file=open(os.path.join(log_dir, f"{server}_server.stderr.log"), "w"))
    res: dict[str, Any] = {"tools": [], "calls": []}
    async with Client(transport, timeout=1800) as client:
        res["tools"] = sorted(t.name for t in await client.list_tools())
        for name, args in calls:
            t0 = time.monotonic()
            entry: dict[str, Any] = {"tool": name}
            try:
                r = await client.call_tool(name, _resolve(args, ctx), timeout=1800, raise_on_error=False)
                data = r.data if r.data is not None else r.structured_content
                if data is None and r.content:
                    data = getattr(r.content[0], "text", None)
                # 工具沒拋例外還不夠：回傳資料自己寫 ok/passed=false（例如 NavMesh 檢查失敗、W 門禁沒過）也算失敗
                inner_fail = isinstance(data, dict) and (data.get("ok") is False or data.get("passed") is False)
                entry["ok"] = (not r.is_error) and not inner_fail
                if inner_fail:
                    entry["error"] = "inner_fail: " + _summ(data, 600)
                entry["result"] = _summ(data)
                if r.is_error:
                    entry["error"] = _summ(data or [getattr(c, "text", "") for c in r.content], 600)
                _learn(name, data, ctx)
            except Exception as exc:
                entry["ok"] = False
                entry["error"] = f"{type(exc).__name__}: {exc}"[:600]
            entry["elapsed_s"] = round(time.monotonic() - t0, 2)
            print(f"[{server}] {name}: {'OK' if entry['ok'] else 'FAIL'} {entry['elapsed_s']}s {entry.get('error', '')[:160]}", flush=True)
            res["calls"].append(entry)
    return res


async def main_async(args: argparse.Namespace) -> dict[str, Any]:
    work = os.path.abspath(os.path.dirname(args.out))
    if os.path.isdir(work):
        shutil.rmtree(work)
    os.makedirs(work, exist_ok=True)
    env, vlog = _guard_env(work)
    report: dict[str, Any] = {"started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "python": VENV_PY}
    report["local_llm_8082"] = check_local_llm()
    calls = build_calls(work, args.skip_world)
    ctx: dict[str, Any] = {}

    # agent_bridge_rpc 需要一個活的 Godot AgentBridge：用 treasure_ruins_3d 的 Godot 4.7.2 headless 專案
    sys.path.insert(0, REPO)
    from src.bridges.python_sdk.client import GodotBridgeProcess

    servers: dict[str, Any] = {}
    with GodotBridgeProcess(os.path.join(REPO, "games", "treasure_ruins_3d", "godot"), headless=True, port=0,
                            startup_timeout=60.0) as bridge:
        ctx["godot_port"] = int(getattr(bridge, "port", 0) or 0)
        for server in ("create", "game", "world"):
            servers[server] = await run_server(server, calls[server], env, ctx, work)
    report["servers"] = servers
    report["hermes_bridge"] = check_hermes(env, "steam_tesla_coil_wand_v26b")
    with open(vlog, encoding="utf-8") as f:
        viol = [json.loads(line) for line in f if line.strip()]
    tools_listed = {s: len(v["tools"]) for s, v in servers.items()}
    called = [c for v in servers.values() for c in v["calls"]]
    report["summary"] = {
        "tools_listed": tools_listed,
        "tools_listed_total": sum(tools_listed.values()),
        "tools_called": len(called),
        "tools_ok": sum(1 for c in called if c["ok"]),
        "failed": [c["tool"] for c in called if not c["ok"]],
        "zero_cloud_violations": len(viol),
        "violation_hosts": sorted({v["host"] for v in viol}),
        "skip_world": bool(args.skip_world),
        "world_planner_source": ctx.get("world_planner_source"),
    }
    s = report["summary"]
    report["all_ok"] = (
        tools_listed == EXPECTED and s["tools_ok"] == s["tools_called"] == (23 if args.skip_world else 28)
        and report["local_llm_8082"]["ok"] and report["hermes_bridge"]["ok"] and s["zero_cloud_violations"] == 0
    )
    report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    report["notes"] = ("Python 程序（MCP server 與其 Python 子程序）的 socket 由 audit hook 攔截；Blender／Godot／Chromium 等原生執行檔"
                       "只受 proxy 環境變數約束，不在 audit hook 範圍。")
    return report


def run_under_strace(out: str) -> int:
    """外層：strace -f 包住整個冒煙流程，再把程序樹稽核結果併進報告（沒有 strace 就失敗，不默默略過）。"""
    sys.path.insert(0, os.path.join(REPO, "scripts"))
    import net_tree_audit

    if not shutil.which("strace"):
        print("strace not found: cannot audit the process tree (use --no-strace to skip)", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory(prefix="smoke_strace_") as tmp:
        trace = os.path.join(tmp, "tree.trace")
        if os.path.exists(out):
            os.remove(out)
        rc = subprocess.run(["strace", *net_tree_audit.STRACE_ARGS, "-o", trace, sys.executable, os.path.abspath(__file__),
                             *sys.argv[1:]], env={**os.environ, "SMOKE_UNDER_STRACE": "1"}).returncode
        if not os.path.isfile(out):
            return rc or 1
        audit = net_tree_audit.analyze(trace)
    with open(out, encoding="utf-8") as f:
        report = json.load(f)
    report["process_tree_audit"] = audit
    report["all_ok"] = bool(report["all_ok"]) and audit["violations"] == 0
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    print(json.dumps({"all_ok": report["all_ok"], "process_tree_violations": audit["violations"],
                      "processes_traced": audit["processes_traced"], "udp_route_probes": audit["udp_route_probes"]}))
    return 0 if report["all_ok"] else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(REPO, "artifacts", "smoke_p39", "local_zero_cloud_smoke_report.json"))
    ap.add_argument("--skip-world", action="store_true", help="不跑 world 5 個工具（Blender／Chromium 較重）")
    ap.add_argument("--no-strace", action="store_true", help="不做整棵程序樹的 strace 稽核")
    args = ap.parse_args()
    # .venv-mcp/bin/python 是 ai_env python 的 symlink，realpath 相同；以 sys.prefix 判斷是否已在 venv 內
    if os.path.realpath(sys.prefix) != os.path.realpath(os.path.join(REPO, ".venv-mcp")) and os.path.isfile(VENV_PY):
        os.execv(VENV_PY, [VENV_PY, os.path.abspath(__file__), *sys.argv[1:]])
    if not args.no_strace and not os.environ.get("SMOKE_UNDER_STRACE"):
        return run_under_strace(os.path.abspath(args.out))
    report = asyncio.run(main_async(args))
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    print(json.dumps({"all_ok": report["all_ok"], **report["summary"], "llm": report["local_llm_8082"].get("ok"),
                      "hermes": report["hermes_bridge"]["ok"], "out": args.out}, ensure_ascii=False))
    return 0 if report["all_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
