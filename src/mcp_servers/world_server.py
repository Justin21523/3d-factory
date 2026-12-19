#!/usr/bin/env python3
"""FastMCP /mcp/world server for Module M-D procedural 3D open-world generation."""

from __future__ import annotations

import os as _os

# M18-W2-01b 零雲端：FastMCP 啟動橫幅會向 pypi.org 查新版（值必須是 "off"）。要在 import fastmcp 之前設定。
_os.environ.setdefault("FASTMCP_CHECK_FOR_UPDATES", "off")

import os
from typing import Any


def plan_world_blueprint(
    prompt: str,
    world_id: str | None = None,
    world_size_m: float = 512.0,
    chunk_size_m: float = 64.0,
    seed: int = 42,
    license_profile: str = "personal_unrestricted",
    use_llm: bool = True,
) -> dict[str, Any]:
    from src.world_factory.world_planner import plan_world_blueprint as _plan

    return _plan(
        prompt,
        world_id=world_id,
        world_size_m=world_size_m,
        chunk_size_m=chunk_size_m,
        seed=seed,
        license_profile=license_profile,
        use_llm=use_llm,
    )


def build_terrain_and_pads(blueprint_path: str) -> dict[str, Any]:
    from src.world_factory.blender_terrain_gn import build_terrain_and_chunks

    return build_terrain_and_chunks(blueprint_path)


def assemble_world_rag(blueprint_path: str) -> dict[str, Any]:
    from src.world_factory.rag_world_assembler import assemble_world_with_rag

    return assemble_world_with_rag(blueprint_path)


def bake_and_export_world(blueprint_path: str) -> dict[str, Any]:
    import json
    from src.world_factory.navmesh_and_engines import (
        bake_world_navmesh,
        deploy_godot_world,
        deploy_threejs_world,
        deploy_unity_world,
    )

    world_dir = os.path.dirname(os.path.abspath(blueprint_path))
    hf_path = os.path.join(world_dir, "flattened_heightfield.npy")
    scene_path = os.path.join(world_dir, "assembled_scene.json")
    scatter_path = os.path.join(world_dir, "scatter_instances.json")
    nav = bake_world_navmesh(blueprint_path, hf_path)
    godot = deploy_godot_world(blueprint_path, scene_path)
    three = deploy_threejs_world(blueprint_path, scene_path, scatter_path)
    unity = deploy_unity_world(blueprint_path, scene_path)
    return {"ok": nav["ok"], "navmesh": nav, "godot": godot, "threejs": three, "unity": unity}


def verify_world_walkthrough(
    world_dir: str,
    record_video: bool = True,
    use_vlm: bool = True,
    frames_count: int = 90,
) -> dict[str, Any]:
    from src.world_factory.world_qc_runner import run_world_qc_and_walkthrough

    return run_world_qc_and_walkthrough(
        world_dir, record_video=record_video, use_vlm=use_vlm, frames_count=frames_count
    )


TOOL_REGISTRY = {
    "plan_world_blueprint": plan_world_blueprint,
    "build_terrain_and_pads": build_terrain_and_pads,
    "assemble_world_rag": assemble_world_rag,
    "bake_and_export_world": bake_and_export_world,
    "verify_world_walkthrough": verify_world_walkthrough,
}


def build_fastmcp_server() -> Any:
    try:
        from fastmcp import FastMCP  # type: ignore
    except ImportError as exc:
        raise RuntimeError("fastmcp package is not installed in the active environment") from exc

    mcp = FastMCP("3d-factory-world")
    for fn in TOOL_REGISTRY.values():
        mcp.tool()(fn)
    return mcp


if __name__ == "__main__":
    build_fastmcp_server().run()
