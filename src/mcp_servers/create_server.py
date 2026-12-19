#!/usr/bin/env python3
"""FastMCP /mcp/create Server Module (DR-B1 5 tools).

Exposes pure callable Python tool functions + TOOL_REGISTRY for unit testing,
and a `build_fastmcp_server()` factory compatible with FastMCP 4.2.7 stdio mode
(executed under `/mnt/c/ai_tools/mcp-gateway/venv/bin/python`).

Tools:
  1. submit_asset_job
  2. get_asset_job_status
  3. run_asset_qc
  4. retry_asset_stage
  5. export_engine_variants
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

DEFAULT_ARTIFACTS_ROOT = os.path.realpath(os.path.join(_REPO_ROOT, "artifacts"))


def submit_asset_job(
    asset_id: str,
    input_path: str | None = None,
    category: str = "prop",
    profile: str = "commercial_clean",
    prompt: str = "",
    reference_images: list[str] | None = None,
    input_mode: str | None = None,
    mesh_engine: str | None = None,
    part_split: bool = False,
    enable_rigging: bool = False,
    motion_prompts: list[str] | None = None,
    dry_run_gen: bool = False,
    components: list[str] | None = None,
    licenses: list[str] | None = None,
    target_tris: int = 0,
    tex_size: int = 1024,
    cpu_fallback: bool = True,
    rigged: bool = False,
    mock_vlm: bool = True,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
    auto_run: bool = True,
) -> dict[str, Any]:
    """Submit a 3D asset generation/retopo/bake/rig/QC job to the DAG orchestrator."""
    from src.asset_factory.dag_orchestrator import submit_asset_job as _submit_asset_job

    return _submit_asset_job(
        input_path=input_path,
        asset_id=asset_id,
        category=category,
        profile=profile,
        prompt=prompt,
        reference_images=reference_images,
        input_mode=input_mode,
        mesh_engine=mesh_engine,
        part_split=part_split,
        enable_rigging=enable_rigging,
        motion_prompts=motion_prompts,
        dry_run_gen=dry_run_gen,
        components=components,
        licenses=licenses,
        target_tris=target_tris,
        tex_size=tex_size,
        cpu_fallback=cpu_fallback,
        rigged=rigged,
        mock_vlm=mock_vlm,
        artifacts_root=artifacts_root,
        auto_run=auto_run,
    )


def get_asset_job_status(
    job_id: str,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
) -> dict[str, Any]:
    """Query status, stage history, and output paths for an asset job."""
    from src.asset_factory.dag_orchestrator import get_asset_job_status as _get_asset_job_status

    return _get_asset_job_status(job_id=job_id, artifacts_root=artifacts_root)


def run_asset_qc(
    input_path: str,
    out_path: str,
    profile: str = "prop",
    asset_class: str = "master",
    config_path: str | None = None,
) -> dict[str, Any]:
    """Run headless Blender 4.5 Tier-1 deterministic 3D geometry QC (9 hard gates)."""
    rc, report, stdout, stderr = run_qc(
        input_path=input_path,
        out_path=out_path,
        profile=profile,
        config_path=config_path,
        asset_class=asset_class,
    )
    return {
        "exit_code": rc,
        "passed": bool(rc == 0 and report and report.get("passed")),
        "report_path": os.path.abspath(out_path),
        "report": report,
        "stderr": stderr.strip()[-500:] if stderr else "",
    }


def retry_asset_stage(
    job_id: str,
    stage: str = "tier2_vlm",
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
    force_fail: bool = False,
) -> dict[str, Any]:
    """Perform a bounded surgical retry on a job stage (max 3 attempts -> quarantine/)."""
    from src.asset_factory.dag_orchestrator import retry_asset_stage as _retry_asset_stage

    return _retry_asset_stage(
        job_id=job_id,
        stage=stage,
        artifacts_root=artifacts_root,
        force_fail=force_fail,
    )


def export_engine_variants(
    input_path: str,
    out_dir: str,
    collider_objects: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Export uncompressed master GLB (Godot/Unity safe) and report optional .web.glb capability."""
    os.makedirs(out_dir, exist_ok=True)
    master_glb = os.path.join(os.path.abspath(out_dir), "asset_master.glb")
    export_res = export_master_glb(
        input_path=input_path,
        out_glb=master_glb,
        collider_objects=collider_objects,
    )
    gltf_transform = shutil.which("gltf-transform")
    return {
        "master_glb": export_res.get("out_glb", master_glb),
        "web_glb": None,
        "gltf_transform_available": bool(gltf_transform),
        "note": (
            "gltf-transform detected; web variant can be compressed separately."
            if gltf_transform
            else "gltf-transform CLI not installed; exported uncompressed asset_master.glb only."
        ),
        "export": export_res,
    }


def search_3d_assets(
    query: str,
    category: str | None = None,
    max_tris: int | None = None,
    rigged_only: bool = False,
    min_score: float = 0.75,
    top_k: int = 5,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
) -> dict[str, Any]:
    """Semantic + structured filter search over published 3D assets (Module M-F LanceDB RAG)."""
    from src.asset_factory.asset_rag import search_3d_assets as _search

    return _search(
        query=query,
        category=category,
        max_tris=max_tris,
        rigged_only=rigged_only,
        min_score=min_score,
        top_k=top_k,
        store_dir=os.path.join(os.path.abspath(artifacts_root), "rag_store"),
    )


def submit_theme_kit(
    theme: str,
    kit_name: str = "",
    items: list[dict[str, Any]] | None = None,
    use_llm: bool = False,
    dry_run: bool = True,
    mock_vlm: bool = True,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
) -> dict[str, Any]:
    """Expand and run a stage-wise batch 3D theme kit (Module M-H)."""
    from src.asset_factory.kit_generator import expand_theme_to_kit_manifest, run_theme_kit_batch

    km = expand_theme_to_kit_manifest(theme=theme, kit_name=kit_name, items=items, use_llm=use_llm)
    return run_theme_kit_batch(km, dry_run=dry_run, mock_vlm=mock_vlm, artifacts_root=artifacts_root)


def build_character_vrm(
    input_path: str,
    out_dir: str,
    asset_id: str = "",
    author: str = "3D Factory",
) -> dict[str, Any]:
    """Inject ARKit 52 facial blendshapes, export VRM 1.0 (.vrm), and render expression sheet (Module M-A)."""
    from src.asset_factory.face_vrm_pipeline import run_face_vrm_pipeline

    return run_face_vrm_pipeline(input_glb=input_path, out_dir=out_dir, asset_id=asset_id, author=author)


def extract_video_mocap(
    asset_id: str,
    char_glb: str,
    video_path: str,
    out_glb: str,
    clip_name: str = "mocap_clip",
    clean_foot_sliding: bool = True,
    dry_run: bool = False,
    fallback_motion_glb: str | None = None,
) -> dict[str, Any]:
    """Extract 3D motion from video via GVHMR (gpu-lease) and pack into character NLA tracks (Module M-B)."""
    from src.asset_factory.generators.video_mocap_adapter import extract_video_mocap as _extract_mocap

    return _extract_mocap(
        asset_id=asset_id,
        char_glb=char_glb,
        video_path=video_path,
        out_glb=out_glb,
        clip_name=clip_name,
        clean_foot_sliding=clean_foot_sliding,
        dry_run=dry_run,
        fallback_motion_glb=fallback_motion_glb,
    )


def create_material_variant(
    input_path: str,
    out_path: str,
    variant: str = "snow",
    tex_size: int = 1024,
    compare_jpg: str = "",
) -> dict[str, Any]:
    """Create a snow/moss/battle_damaged PBR material variant GLB (Module M-E)."""
    from src.asset_factory.variant_and_socket import build_material_variant

    return build_material_variant(
        input_path,
        out_path,
        variant=variant,
        tex_size=tex_size,
        compare_jpg=compare_jpg,
    )


def create_destructible_asset(
    input_path: str,
    out_dir: str,
    pieces: int = 8,
    seed: int = 42,
) -> dict[str, Any]:
    """Generate intact.glb + fractured.glb watertight -convcol pieces + fracture_manifest.json (Module M-C)."""
    from src.asset_factory.physics_variants import generate_destructible_pair

    return generate_destructible_pair(input_path, out_dir, pieces=pieces, seed=seed)


def attach_socket_prop(
    character_glb: str,
    prop_glb: str,
    out_glb: str,
    socket: str = "back_socket",
    scale: float = 1.0,
) -> dict[str, Any]:
    """Attach and skin a prop mesh onto a character skeleton socket while preserving NLA (Module M-E)."""
    from src.asset_factory.variant_and_socket import attach_prop_to_socket

    return attach_prop_to_socket(character_glb, prop_glb, out_glb, socket=socket, scale=scale)


def export_3d_print_stl(
    input_path: str,
    out_stl: str,
    target_height_mm: float = 120.0,
) -> dict[str, Any]:
    """Scale, ground Z=0, and export watertight binary .stl for 3D printing (Module M-G)."""
    from src.asset_factory.export_presets import export_3d_print

    return export_3d_print(input_path, out_stl, target_height_mm=target_height_mm)


def diagnose_asset(
    asset_dir: str,
    use_llm: bool = False,
) -> dict[str, Any]:
    """Run proactive 3D Asset Doctor diagnosis on a staging/published directory."""
    from src.asset_factory.asset_doctor import diagnose_asset as _diagnose

    return _diagnose(asset_dir, use_llm=use_llm)


def auto_repair_asset(
    input_path: str,
    out_path: str,
    actions: list[str] | None = None,
) -> dict[str, Any]:
    """Run headless Blender 4.5 self-healing repair (manifold, UV clamp/repack, Z=0, tangents)."""
    from src.asset_factory.asset_doctor import auto_repair_asset as _repair

    return _repair(input_path, out_path, actions=actions)


def inspect_rig_and_motions(glb_path: str) -> dict[str, Any]:
    """Inspect skeleton hierarchy, Humanoid coverage, G7 weights & per-clip Motion QA Scorecards."""
    from src.asset_factory.rig_motion_studio import inspect_rig_and_motions as _inspect

    return _inspect(glb_path)


def edit_character_motion(
    glb_path: str,
    out_glb: str,
    asset_id: str = "hero",
    motion_prompt: str = "",
    clip_name: str = "",
    speed_scale: float = 1.0,
    arm_spread_deg: float = 0.0,
    mirror_lr: bool = False,
    clean_foot_sliding: bool = True,
    loop_blend_frames: int = 6,
) -> dict[str, Any]:
    """Add or procedurally edit character motion with before/after Motion QA Scorecards."""
    from src.asset_factory.rig_motion_studio import edit_or_add_motion

    return edit_or_add_motion(
        glb_path,
        out_glb,
        asset_id=asset_id,
        motion_prompt=motion_prompt,
        clip_name=clip_name,
        speed_scale=speed_scale,
        arm_spread_deg=arm_spread_deg,
        mirror_lr=mirror_lr,
        clean_foot_sliding=clean_foot_sliding,
        loop_blend_frames=loop_blend_frames,
    )


TOOL_REGISTRY: dict[str, Any] = {
    "submit_asset_job": submit_asset_job,
    "get_asset_job_status": get_asset_job_status,
    "run_asset_qc": run_asset_qc,
    "retry_asset_stage": retry_asset_stage,
    "export_engine_variants": export_engine_variants,
    "search_3d_assets": search_3d_assets,
    "submit_theme_kit": submit_theme_kit,
    "build_character_vrm": build_character_vrm,
    "extract_video_mocap": extract_video_mocap,
    "create_material_variant": create_material_variant,
    "create_destructible_asset": create_destructible_asset,
    "attach_socket_prop": attach_socket_prop,
    "export_3d_print_stl": export_3d_print_stl,
    "diagnose_asset": diagnose_asset,
    "auto_repair_asset": auto_repair_asset,
    "inspect_rig_and_motions": inspect_rig_and_motions,
    "edit_character_motion": edit_character_motion,
}


READONLY_TOOLS = frozenset({
    "get_asset_job_status",
    "search_3d_assets",
    "diagnose_asset",
    "inspect_rig_and_motions",
})


def build_fastmcp_server(name: str = "3d-factory-create") -> Any:
    """Build a FastMCP 4.x server instance with all /mcp/create tools and readOnlyHint annotations."""
    from fastmcp import FastMCP  # type: ignore

    mcp = FastMCP(name)
    for tname, fn in TOOL_REGISTRY.items():
        if tname in READONLY_TOOLS:
            mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True})(fn)
        else:
            mcp.tool()(fn)
    return mcp


def main() -> None:
    mcp = build_fastmcp_server()
    mcp.run()


if __name__ == "__main__":
    main()
