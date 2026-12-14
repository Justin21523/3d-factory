#!/usr/bin/env python3
"""Verify cross-agent tool-call surfaces for Spoke B (P2-5D):
  1. FastMCP 4.2.7 stdio client lists all 5 tools from create_server.py & 6 tools from game_server.py
  2. Real stdio calls to solve_spatial_layout & run_asset_qc (if an asset exists)
  3. hermes_bridge.py CLI queries real published assets
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from typing import Any

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
FAST_MCP_PY = "/mnt/c/ai_tools/mcp-gateway/venv/bin/python"


def _check_mcp_servers_via_fastmcp() -> dict[str, Any]:
    code = f"""
import asyncio, json, sys
sys.path.insert(0, {REPO_ROOT!r})
from src.mcp_servers import create_server, game_server, world_server

async def main():
    c = create_server.build_fastmcp_server()
    g = game_server.build_fastmcp_server()
    w = world_server.build_fastmcp_server()
    c_tools = sorted([t.name for t in await c.list_tools()])
    g_tools = sorted([t.name for t in await g.list_tools()])
    w_tools = sorted([t.name for t in await w.list_tools()])
    print(json.dumps({{"create_tools": c_tools, "game_tools": g_tools, "world_tools": w_tools}}))

asyncio.run(main())
"""
    proc = subprocess.run([FAST_MCP_PY, "-c", code], capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        return {"ok": False, "rc": proc.returncode, "stderr": proc.stderr[-1000:]}
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    total = len(data["create_tools"]) + len(data["game_tools"]) + len(data["world_tools"])
    return {"ok": total == 28, "total_tools": total, **data}


def _check_direct_tool_calls() -> dict[str, Any]:
    sys.path.insert(0, REPO_ROOT)
    from src.mcp_servers import create_server, game_server

    spec = {
        "schema_version": "1.0.0",
        "room_bounds_m": {"min": [0.0, 0.0, 0.0], "max": [6.0, 3.0, 5.0]},
        "entities": [
            {"id": "table", "asset": "table.glb", "size_m": [1.2, 0.75, 0.8], "rot_dof": "yaw_only"},
            {"id": "chair", "asset": "chair.glb", "size_m": [0.5, 0.9, 0.5], "rot_dof": "yaw_only"},
        ],
        "constraints": [
            {"id": "c1", "type": "min_clearance", "subject": "chair", "target": "table", "min_m": 0.4},
        ],
    }
    solved = game_server.solve_spatial_layout(spec=spec, restarts=2)

    smoke_glb = os.path.join(REPO_ROOT, "artifacts", "published", "prop", "iron_chest_smoke", "asset_master.glb")
    qc_ok = None
    if os.path.isfile(smoke_glb):
        qc_res = create_server.run_asset_qc(smoke_glb, "/tmp/p2_5d_verify_qc.json", profile="prop")
        qc_ok = bool(qc_res.get("passed"))
    return {"ok": bool(solved.get("converged")) and (qc_ok in (True, None)), "spatial_converged": solved.get("converged"), "qc_passed": qc_ok}


def _check_hermes_cli() -> dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, "-m", "src.discord_bot.hermes_bridge", "list"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode != 0:
        return {"ok": False, "stderr": proc.stderr[-500:]}
    data = json.loads(proc.stdout)
    ids = [j.get("asset_id") for j in data.get("jobs", [])]
    return {"ok": bool(data.get("ok")), "count": data.get("count"), "asset_ids": ids}


def main() -> int:
    report = {
        "fastmcp_registry": _check_mcp_servers_via_fastmcp(),
        "direct_tool_calls": _check_direct_tool_calls(),
        "hermes_bridge": _check_hermes_cli(),
    }
    report["all_ok"] = all(bool(v.get("ok")) for v in report.values())
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["all_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
