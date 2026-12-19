#!/usr/bin/env python3
"""FastMCP /mcp/game Server Module (DR-B2 6 core tools).

Exposes pure callable Python tool functions + TOOL_REGISTRY for unit testing,
and a `build_fastmcp_server()` factory compatible with FastMCP 4.2.7 stdio mode
(executed under `/mnt/c/ai_tools/mcp-gateway/venv/bin/python`).

Tools:
  1. export_validate_glb
  2. solve_spatial_layout
  3. validate_preflight_physics
  4. import_engine_asset
  5. run_deterministic_gates
  6. agent_bridge_rpc
"""
from __future__ import annotations

import os as _os

# M18-W2-01b 零雲端：FastMCP 啟動橫幅會向 pypi.org 查新版（值必須是 "off"）。要在 import fastmcp 之前設定。
_os.environ.setdefault("FASTMCP_CHECK_FOR_UPDATES", "off")

import os
import shutil
import sys
from typing import Any

# Ensure repo root is importable when launched directly via stdio transport
_REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.asset_factory.blender_exporter import export_master_glb
from src.asset_factory.qc_cli import run_qc
from src.bridges.python_sdk.client import AgentBridgeClient
from src.gate.audit_gates import (
    generate_audit_certificate,
    get_git_sha,
    run_gate3_ast_contract_diff,
)


def export_validate_glb(
    input_path: str,
    out_glb: str,
    profile: str = "prop",
    out_report: str | None = None,
    collider_objects: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Export an uncompressed master .glb via Blender 4.5 and immediately run Tier-1 QC."""
    export_res = export_master_glb(
        input_path=input_path,
        out_glb=out_glb,
        collider_objects=collider_objects,
    )
    report_path = out_report or (os.path.splitext(os.path.abspath(out_glb))[0] + "_qc.json")
    rc, report, _stdout, stderr = run_qc(
        input_path=export_res.get("out_glb", out_glb),
        out_path=report_path,
        profile=profile,
        asset_class="master",
    )
    return {
        "export": export_res,
        "qc_exit_code": rc,
        "qc_passed": bool(rc == 0 and report and report.get("passed")),
        "qc_report_path": report_path,
        "qc_report": report,
        "stderr": stderr.strip()[-500:] if stderr else "",
    }


def solve_spatial_layout(
    spec: dict[str, Any],
    initial_positions: dict[str, list[float]] | None = None,
    restarts: int = 4,
) -> dict[str, Any]:
    """Run the two-stage deterministic spatial solver (DAG elevation + SLSQP zero-collision)."""
    from src.spatial_solver.solver import solve_scene

    return solve_scene(spec=spec, initial_positions=initial_positions, restarts=restarts)


def validate_preflight_physics(
    spec: dict[str, Any],
    resolved: dict[str, dict[str, Any]],
    jumps: list[dict[str, float]] | None = None,
    doorways: list[dict[str, float]] | None = None,
    camera_checks: list[dict[str, Any]] | None = None,
    nav_query: dict[str, list[float]] | None = None,
) -> dict[str, Any]:
    """Run deterministic Pre-Flight checks: penetration, grounding, jump kinematics, doorway clearance, NavMesh."""
    from src.spatial_solver.preflight import run_preflight_suite

    return run_preflight_suite(
        spec=spec,
        resolved=resolved,
        jumps=jumps,
        doorways=doorways,
        camera_checks=camera_checks,
        nav_query=nav_query,
    )


def import_engine_asset(
    asset_path: str,
    engine: str,
    dest_dir: str,
) -> dict[str, Any]:
    """Copy a validated asset into an engine target directory and emit engine-specific import notes."""
    eng = engine.lower().strip()
    if eng not in ("godot", "unity", "threejs"):
        raise ValueError(f"Unsupported engine '{engine}'; expected one of: godot, unity, threejs")
    if not os.path.isfile(asset_path):
        raise FileNotFoundError(f"Asset file not found: {asset_path}")

    os.makedirs(dest_dir, exist_ok=True)
    dst_path = os.path.join(os.path.abspath(dest_dir), os.path.basename(asset_path))
    shutil.copy2(asset_path, dst_path)

    notes = {
        "godot": "Preserve Object.name collider suffixes (-colonly/-convcolonly/-boxcolonly); Godot 4.7 native glTF import.",
        "unity": "Import via Assets/.../CrossEngineGlbImporter.cs (glTFast wrapper with gltfast#63 tangent fix).",
        "threejs": "Load via GLTFLoader; use optional .web.glb if Draco/Meshopt compressed.",
    }
    return {
        "engine": eng,
        "source_path": os.path.abspath(asset_path),
        "destination_path": dst_path,
        "bytes": os.path.getsize(dst_path),
        "import_note": notes[eng],
    }


def run_deterministic_gates(
    baseline_snapshot: dict[str, Any],
    current_constants: dict[str, float],
    max_drop_ratio: float = 0.10,
    repo_dir: str | None = None,
    authorized_overrides: list[str] | None = None,
) -> dict[str, Any]:
    """Run Gate 3 AST constant contract diff guard and issue a SHA-256 signed certificate."""
    g3 = run_gate3_ast_contract_diff(
        baseline_snapshot=baseline_snapshot,
        current_constants=current_constants,
        max_drop_ratio=max_drop_ratio,
        authorized_overrides=set(authorized_overrides or []),
    )
    sha = get_git_sha(repo_dir or _REPO_ROOT)
    cert = generate_audit_certificate(game_git_sha=sha, gate_results=[g3])
    return {
        "passed": bool(g3["passed"]),
        "gate3": g3,
        "certificate": cert,
    }


def agent_bridge_rpc(
    host: str,
    port: int,
    method: str,
    params: dict[str, Any] | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Execute one of the 5 unified AgentBridge v1 JSON-RPC commands over TCP."""
    allowed = {"reset", "step", "observe", "get_telemetry", "set_clock_mode"}
    if method not in allowed:
        raise ValueError(f"Unsupported AgentBridge method '{method}'; allowed: {sorted(allowed)}")

    args = params or {}
    with AgentBridgeClient(host=host, port=port, timeout=timeout) as client:
        if method == "reset":
            return client.reset(seed=int(args.get("seed", 0)), config=args.get("config"))
        if method == "step":
            return client.step(action_chunk=args.get("action_chunk"), ticks=args.get("ticks"))
        if method == "observe":
            return client.observe(
                include_rgb=bool(args.get("include_rgb", False)),
                width=int(args.get("width", 320)),
                height=int(args.get("height", 180)),
            )
        if method == "get_telemetry":
            return client.get_telemetry()
        return client.set_clock_mode(
            mode=str(args["mode"]),
            time_scale=float(args.get("time_scale", 1.0)),
        )


TOOL_REGISTRY: dict[str, Any] = {
    "export_validate_glb": export_validate_glb,
    "solve_spatial_layout": solve_spatial_layout,
    "validate_preflight_physics": validate_preflight_physics,
    "import_engine_asset": import_engine_asset,
    "run_deterministic_gates": run_deterministic_gates,
    "agent_bridge_rpc": agent_bridge_rpc,
}


def build_fastmcp_server(name: str = "3d-factory-game") -> Any:
    """Build a FastMCP 4.x server instance with all 6 /mcp/game tools registered."""
    from fastmcp import FastMCP  # type: ignore

    mcp = FastMCP(name)
    for fn in TOOL_REGISTRY.values():
        mcp.tool()(fn)
    return mcp


def main() -> None:
    mcp = build_fastmcp_server()
    mcp.run()


if __name__ == "__main__":
    main()
