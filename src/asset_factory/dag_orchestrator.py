#!/usr/bin/env python3
"""3D Asset Factory DAG Orchestrator & Job State Machine (DR-B1 5.1-5.2).

State machine:
  QUEUED -> RUNNING -> PUBLISHED / QUARANTINE / FAILED

Directory lifecycle (under artifacts_root):
  staging/<job_id>/  ->  published/<category>/<asset_id>/
                     ->  quarantine/<asset_id>/

64GB DDR5 RAM concurrency guard:
  MAX_CONCURRENT_HEAVY_STAGES = 2 (enforced via threading.Semaphore).

Chains existing modules:
  retopo_bake_cli -> [skinning_harden] -> blender_exporter -> qc_cli (Tier-1) -> vlm_qc_audit (Tier-2)
  with bounded surgical retries (`retry_asset_stage`, max 3 attempts -> QUARANTINE).
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from typing import Any

from .blender_exporter import export_master_glb
from .generators.dispatcher import (
    align_multiview_images,
    build_m12d_hero_command,
    compose_multiview_sheet,
    dispatch_generation,
    infer_input_mode,
    resolve_route,
)
from .generators.motion_adapter import generate_and_retarget_motion
from .generators.rigging_adapter import run_skintokens_rig
from .manifest import (
    create_manifest,
    load_manifest,
    save_manifest,
    update_manifest_section,
)
from .qc_cli import run_qc
from .retopo_bake_cli import run_retopo_bake
from .skinning_harden import harden_skinning

# Hard 64GB DDR5 RAM concurrency guard (DR-B1 5.2)
MAX_CONCURRENT_HEAVY_STAGES = 2
MAX_STAGE_RETRIES = 3

_HEAVY_STAGE_SEMAPHORE = threading.Semaphore(MAX_CONCURRENT_HEAVY_STAGES)
_ACTIVE_HEAVY_LOCK = threading.Lock()
_ACTIVE_HEAVY_COUNT = 0
_PEAK_HEAVY_COUNT = 0

VLM_AUDIT_SCRIPT = os.path.join(os.path.dirname(os.path.realpath(__file__)), "vlm_qc_audit.py")
DEFAULT_ARTIFACTS_ROOT = os.path.realpath(
    os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "artifacts")
)


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def get_concurrency_stats() -> dict[str, int]:
    with _ACTIVE_HEAVY_LOCK:
        return {
            "max_concurrent_heavy_stages": MAX_CONCURRENT_HEAVY_STAGES,
            "active_heavy_stages": _ACTIVE_HEAVY_COUNT,
            "peak_heavy_stages": _PEAK_HEAVY_COUNT,
        }


def reset_peak_concurrency() -> None:
    global _PEAK_HEAVY_COUNT
    with _ACTIVE_HEAVY_LOCK:
        _PEAK_HEAVY_COUNT = 0


class HeavyStageGuard:
    """Context manager enforcing MAX_CONCURRENT_HEAVY_STAGES <= 2."""

    def __enter__(self) -> "HeavyStageGuard":
        global _ACTIVE_HEAVY_COUNT, _PEAK_HEAVY_COUNT
        _HEAVY_STAGE_SEMAPHORE.acquire()
        with _ACTIVE_HEAVY_LOCK:
            _ACTIVE_HEAVY_COUNT += 1
            if _ACTIVE_HEAVY_COUNT > _PEAK_HEAVY_COUNT:
                _PEAK_HEAVY_COUNT = _ACTIVE_HEAVY_COUNT
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        global _ACTIVE_HEAVY_COUNT
        with _ACTIVE_HEAVY_LOCK:
            _ACTIVE_HEAVY_COUNT = max(0, _ACTIVE_HEAVY_COUNT - 1)
        _HEAVY_STAGE_SEMAPHORE.release()


def _job_state_path(artifacts_root: str, job_id: str) -> str:
    return os.path.join(artifacts_root, "staging", job_id, "job_state.json")


def _write_job_state(artifacts_root: str, state: dict[str, Any]) -> str:
    state["updated_at"] = _now_iso()
    path = _job_state_path(artifacts_root, state["job_id"])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    return path


def _move_to_quarantine(artifacts_root: str, state: dict[str, Any], reason: str) -> str:
    asset_id = state["asset_id"]
    staging_dir = state["staging_dir"]
    q_dir = os.path.join(artifacts_root, "quarantine", asset_id)
    os.makedirs(q_dir, exist_ok=True)
    if os.path.isdir(staging_dir):
        for name in os.listdir(staging_dir):
            src = os.path.join(staging_dir, name)
            dst = os.path.join(q_dir, name)
            if os.path.isfile(src):
                shutil.copy2(src, dst)
    state["status"] = "QUARANTINE"
    state["quarantine_dir"] = q_dir
    state["last_error"] = reason
    _write_job_state(artifacts_root, state)
    return q_dir


def _move_to_published(artifacts_root: str, state: dict[str, Any], master_glb: str, manifest: dict[str, Any]) -> str:
    category = state["category"]
    asset_id = state["asset_id"]
    pub_dir = os.path.join(artifacts_root, "published", category, asset_id)
    os.makedirs(pub_dir, exist_ok=True)

    staging_dir = state["staging_dir"]
    for name in os.listdir(staging_dir):
        src = os.path.join(staging_dir, name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(pub_dir, name))

    pub_master = os.path.join(pub_dir, os.path.basename(master_glb))
    update_manifest_section(manifest, "geometry", {"master_glb": pub_master})
    update_manifest_section(manifest, "qc_audit", {"status": "PUBLISHED"})
    save_manifest(manifest, os.path.join(pub_dir, "asset_manifest.json"))

    state["status"] = "PUBLISHED"
    state["published_dir"] = pub_dir
    _write_job_state(artifacts_root, state)
    with open(os.path.join(pub_dir, "job_state.json"), "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    return pub_dir


def _run_tier2_vlm(
    *,
    tier1_report_path: str,
    asset_id: str,
    prompt: str,
    category: str,
    out_path: str,
    state_file: str,
    input_glb: str = "",
    mock_vlm: bool = False,
    mock_verdict: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any] | None]:
    staging_dir = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(staging_dir, exist_ok=True)
    cmd = [
        sys.executable,
        VLM_AUDIT_SCRIPT,
        "--tier1-report",
        tier1_report_path,
        "--asset-id",
        asset_id,
        "--prompt",
        prompt or asset_id,
        "--category",
        category,
        "--out",
        out_path,
        "--state-file",
        state_file,
    ]
    if mock_vlm:
        mock_sheet = os.path.join(staging_dir, "mock_qc_sheet.jpg")
        if not os.path.isfile(mock_sheet):
            # Minimal valid 1x1 JPEG placeholder for offline mock audits
            with open(mock_sheet, "wb") as f:
                f.write(
                    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
                    b"\xff\xdb\x00C\x00\x08\x06\x06\x07\x06\x05\x08\x07\x07\x07\t\t\x08\n\x0c"
                    b"\x14\r\x0c\x0b\x0b\x0c\x19\x12\x13\x0f\x14\x1d\x1a\x1f\x1e\x1d\x1a\x1c"
                    b"\x1c $.' \",#\x1c\x1c(7),01444\x1f'9=82<.342\xff\xc0\x00\x0b\x08\x00\x01"
                    b"\x00\x01\x01\x01\x11\x00\xff\xc4\x00\x1f\x00\x00\x01\x05\x01\x01\x01\x01"
                    b"\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x01\x02\x03\x04\x05\x06\x07\x08"
                    b"\t\n\x0b\xff\xda\x00\x08\x01\x01\x00\x00?\x00\xfb\xd5\x00\x00\xff\xd9"
                )
        verdict = mock_verdict or {
            "semantic_alignment": True,
            "structural_integrity": True,
            "anatomy_or_symmetry": True,
            "pbr_texture_cleanliness": True,
            "scale_and_grounding_visual": True,
            "overall_pass": True,
            "confidence": 0.95,
            "defects": [],
            "retry_action": "NONE",
            "prompt_patch": "",
        }
        cmd += ["--sheet", mock_sheet, "--mock-vlm", "--mock-verdict", json.dumps(verdict)]
    else:
        sheet_out = os.path.join(staging_dir, "qc_sheet.jpg")
        cmd += ["--render-sheet", "--input", input_glb, "--sheet-out", sheet_out]

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if os.path.isfile(out_path):
        with open(out_path, "r", encoding="utf-8") as f:
            return proc.returncode, json.load(f)
    return proc.returncode, None


def submit_asset_job(
    *,
    input_path: str | None = None,
    asset_id: str,
    category: str = "prop",
    profile: str = "commercial_clean",
    prompt: str = "",
    reference_images: list[str] | None = None,
    input_mode: str | None = None,
    mesh_engine: str | None = None,
    part_split: bool = False,
    dry_run_gen: bool = False,
    components: list[str] | None = None,
    licenses: list[str] | None = None,
    target_tris: int = 0,
    tex_size: int = 512,
    cpu_fallback: bool = True,
    rigged: bool = False,
    enable_rigging: bool = False,
    motion_prompts: list[str] | None = None,
    mock_vlm: bool = True,
    mock_verdict: dict[str, Any] | None = None,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
    auto_run: bool = True,
) -> dict[str, Any]:
    """Create a staged asset job, validate its manifest v2 license, and optionally execute the DAG.

    Accepts either an existing 3D file (`input_path`) or multimodal generation inputs
    (`prompt` and/or `reference_images`), which are routed through `generators.dispatcher`.
    """
    needs_generation = not (input_path and str(input_path).strip())
    gen_route: dict[str, Any] | None = None
    if needs_generation:
        resolved_mode = infer_input_mode(
            prompt=prompt,
            reference_images=reference_images,
            explicit_mode=input_mode,
        )
        gen_route = resolve_route(
            input_mode=resolved_mode,
            mesh_engine=mesh_engine,
            part_split=part_split,
            profile=profile,
        )
        if components is None:
            components = gen_route["components"]
        if licenses is None:
            licenses = gen_route["licenses"]

    job_id = f"{asset_id}_{uuid.uuid4().hex[:8]}"
    staging_dir = os.path.join(os.path.abspath(artifacts_root), "staging", job_id)
    os.makedirs(staging_dir, exist_ok=True)

    _ordered_mv, ref_view_map = align_multiview_images(reference_images or [])
    extra_prov = {"reference_views": list(ref_view_map.keys())} if ref_view_map else None

    manifest = create_manifest(
        asset_id=asset_id,
        category=category,
        profile=profile,
        components=components,
        licenses=licenses,
        prompt=prompt,
        extra_provenance=extra_prov,
    )
    if ref_view_map:
        manifest["reference_views"] = ref_view_map
    manifest_path = save_manifest(manifest, os.path.join(staging_dir, "asset_manifest.json"))

    state: dict[str, Any] = {
        "job_id": job_id,
        "asset_id": manifest["asset_id"],
        "category": category,
        "profile": profile,
        "status": "QUEUED",
        "current_stage": "QUEUED",
        "input_path": os.path.abspath(input_path) if input_path else "",
        "needs_generation": needs_generation,
        "generation_route": gen_route,
        "staging_dir": staging_dir,
        "manifest_path": manifest_path,
        "published_dir": None,
        "quarantine_dir": None,
        "retry_count": 0,
        "max_retries": MAX_STAGE_RETRIES,
        "stages": {},
        "last_error": None,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
        "options": {
            "prompt": prompt,
            "reference_images": [os.path.abspath(p) for p in (reference_images or []) if p],
            "input_mode": gen_route["input_mode"] if gen_route else input_mode,
            "mesh_engine": gen_route["mesh_engine"] if gen_route else mesh_engine,
            "part_split": bool(part_split),
            "dry_run_gen": bool(dry_run_gen),
            "target_tris": target_tris,
            "tex_size": tex_size,
            "cpu_fallback": cpu_fallback,
            "rigged": rigged,
            "enable_rigging": bool(enable_rigging),
            "motion_prompts": [p.strip() for p in (motion_prompts or []) if p and p.strip()],
            "mock_vlm": mock_vlm,
            "mock_verdict": mock_verdict,
        },
    }
    _write_job_state(artifacts_root, state)

    if auto_run:
        return run_asset_dag(job_id, artifacts_root=artifacts_root)
    return state


def get_asset_job_status(job_id: str, artifacts_root: str = DEFAULT_ARTIFACTS_ROOT) -> dict[str, Any]:
    path = _job_state_path(os.path.abspath(artifacts_root), job_id)
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Job not found: {job_id} (expected {path})")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def run_asset_dag(job_id: str, artifacts_root: str = DEFAULT_ARTIFACTS_ROOT) -> dict[str, Any]:
    """Execute staging -> retopo_bake -> [skinning_harden] -> Tier-1 QC -> Tier-2 VLM -> published/quarantine."""
    root = os.path.abspath(artifacts_root)
    state = get_asset_job_status(job_id, artifacts_root=root)
    staging_dir = state["staging_dir"]
    opts = state["options"]
    manifest = load_manifest(state["manifest_path"])

    state["status"] = "RUNNING"
    state["current_stage"] = "GENERATE" if state.get("needs_generation") and not state.get("input_path") else "RETOPO_BAKE"
    _write_job_state(root, state)

    with HeavyStageGuard():
        m12d_hero_used = False
        # Stage 0 (optional): Multimodal 3D generation via gpu-lease wrapped dispatcher
        if state.get("needs_generation") and not state.get("input_path"):
            if state["category"] == "hero" and opts.get("enable_rigging"):
                m12d_hero_used = True
                m12d_out = os.path.join(staging_dir, "m12d_out")
                os.makedirs(m12d_out, exist_ok=True)
                refs = opts.get("reference_images") or []
                ordered_mv, view_map = align_multiview_images(refs)
                hero_ref = view_map.get("front") or (ordered_mv[0] if ordered_mv else None)
                if len(view_map) >= 2:
                    sheet = compose_multiview_sheet(view_map, os.path.join(staging_dir, "multiview_sheet.png"))
                    if sheet:
                        state["multiview_sheet"] = sheet
                m12d_spec = build_m12d_hero_command(
                    asset_id=state["asset_id"],
                    prompt=opts.get("prompt", ""),
                    out_root=m12d_out,
                    image=hero_ref,
                    profile=state["profile"],
                    mesh_engine=opts.get("mesh_engine") or "trellis32",
                    motions=opts.get("motion_prompts") or None,
                    tris=int(opts.get("target_tris") or 20000),
                    tex_size=max(1024, int(opts.get("tex_size") or 2048)),
                )
                state["stages"]["generate"] = {
                    "passed": True,
                    "dry_run": bool(opts.get("dry_run_gen", False)),
                    "pipeline": "asset3d_m12d",
                    "gpu_lease_tag": m12d_spec["gpu_lease_tag"],
                    "engine": m12d_spec["mesh_engine"],
                    "split": m12d_spec["split"],
                    "command": m12d_spec["command"],
                }
                if opts.get("dry_run_gen", False):
                    state["status"] = "QUEUED"
                    _write_job_state(root, state)
                    return state
                t0 = time.monotonic()
                proc = subprocess.run(m12d_spec["command"], capture_output=True, text=True, timeout=3600)
                state["stages"]["generate"]["elapsed_s"] = round(time.monotonic() - t0, 2)
                state["stages"]["generate"]["rc"] = proc.returncode
                if proc.returncode != 0:
                    # Attempt proactive M12d rig rescue if a raw/clean mesh GLB already exists
                    raw_candidates: list[str] = []
                    for dp, _, fns in os.walk(m12d_out):
                        for fn in fns:
                            if fn.lower() in ("clean.glb", "split.glb", "raw_trellis.glb"):
                                raw_candidates.append(os.path.join(dp, fn))
                    rescued = False
                    if raw_candidates:
                        raw_candidates.sort(key=lambda p: (0 if "clean" in os.path.basename(p).lower() else 1, -os.path.getsize(p)))
                        rescue_out = os.path.join(staging_dir, "asset_rescued_rig.glb")
                        try:
                            from .asset_doctor import rescue_difficult_character_rig

                            r_res = rescue_difficult_character_rig(raw_candidates[0], rescue_out)
                            if r_res.get("ok") and os.path.isfile(rescue_out):
                                rescued = True
                                state["stages"]["generate"]["passed"] = True
                                state["stages"]["generate"]["rescued_by_doctor"] = True
                                master_glb = rescue_out
                                state["input_path"] = master_glb
                        except Exception:
                            rescued = False
                    if not rescued:
                        state["stages"]["generate"]["passed"] = False
                        state["status"] = "FAILED"
                        state["last_error"] = f"m12d_hero_failed rc={proc.returncode}: {(proc.stderr or proc.stdout)[-800:]}"
                        _write_job_state(root, state)
                        return state
                if proc.returncode == 0:
                    # Locate rigged GLB produced by asset3d.py (prefer *_rigged.glb / rigged.glb / largest .glb)
                    candidates: list[str] = []
                    for dp, _, fns in os.walk(m12d_out):
                        for fn in fns:
                            if fn.lower().endswith(".glb"):
                                candidates.append(os.path.join(dp, fn))
                    if not candidates:
                        state["stages"]["generate"]["passed"] = False
                        state["status"] = "FAILED"
                        state["last_error"] = "m12d_hero_failed: no .glb produced under m12d_out"
                        _write_job_state(root, state)
                        return state
                    candidates.sort(key=lambda p: (
                        0 if "rigged" in os.path.basename(p).lower() else 1,
                        -os.path.getsize(p),
                    ))
                    master_glb = candidates[0]
                    state["input_path"] = master_glb
                state["current_stage"] = "SKINNING_HARDEN"
                _write_job_state(root, state)
            else:
                raw_glb = os.path.join(staging_dir, "generated_raw.glb")
                gen_work = os.path.join(staging_dir, "gen_work")
                gen_res = dispatch_generation(
                    asset_id=state["asset_id"],
                    out_glb=raw_glb,
                    work_dir=gen_work,
                    input_mode=opts.get("input_mode"),
                    prompt=opts.get("prompt", ""),
                    reference_images=opts.get("reference_images") or None,
                    mesh_engine=opts.get("mesh_engine"),
                    part_split=bool(opts.get("part_split", False)),
                    profile=state["profile"],
                    tex_size=max(1024, int(opts.get("tex_size", 1024))),
                    dry_run=bool(opts.get("dry_run_gen", False)),
                )
                state["stages"]["generate"] = {
                    "passed": bool(gen_res.get("ok")),
                    "dry_run": bool(gen_res.get("dry_run")),
                    "gpu_lease_tag": gen_res.get("gpu_lease_tag"),
                    "engine": (gen_res.get("route") or {}).get("mesh_engine"),
                    "elapsed_s": gen_res.get("elapsed_s"),
                    "worker_meta": gen_res.get("worker_meta"),
                }
                if gen_res.get("dry_run"):
                    state["status"] = "QUEUED"
                    _write_job_state(root, state)
                    return state
                if not gen_res.get("ok"):
                    state["status"] = "FAILED"
                    state["last_error"] = (
                        f"generate_failed rc={gen_res.get('returncode')}: "
                        f"{gen_res.get('stderr_tail') or gen_res.get('stdout_tail')}"
                    )[-800:]
                    _write_job_state(root, state)
                    return state
                state["input_path"] = raw_glb
                state["current_stage"] = "RETOPO_BAKE"
                _write_job_state(root, state)

        # Stage 1: Retopo / UV / PBR Bake -> asset_master.glb (skipped when M12d already produced a rigged hero)
        if not m12d_hero_used:
            bake_rc, bake_rep, bake_out, bake_err = run_retopo_bake(
                input_path=state["input_path"],
                out_dir=staging_dir,
                profile=state["category"],
                target_tris=int(opts.get("target_tris", 0)),
                tex_size=int(opts.get("tex_size", 512)),
                cpu_fallback=bool(opts.get("cpu_fallback", True)),
            )
            if bake_rc != 0 or bake_rep is None:
                state["status"] = "FAILED"
                state["last_error"] = f"retopo_bake_failed rc={bake_rc}: {bake_err or bake_out}"[-800:]
                state["stages"]["retopo_bake"] = {"passed": False, "rc": bake_rc}
                _write_job_state(root, state)
                return state

            master_glb = bake_rep["export"]["master_glb"]
            state["stages"]["retopo_bake"] = {"passed": True, "tris_after": bake_rep["retopo"]["tris_after"]}
            update_manifest_section(
                manifest,
                "geometry",
                {
                    "master_glb": master_glb,
                    "web_glb": bake_rep["export"].get("web_glb"),
                    "tris": bake_rep["retopo"]["tris_after"],
                },
            )
            update_manifest_section(
                manifest,
                "materials",
                {
                    **bake_rep["bake"]["maps"],
                    "tex_size": opts.get("tex_size", 512),
                    "texel_density_px_per_m": bake_rep["uv"]["texel_density_px_per_m"],
                },
            )
            save_manifest(manifest, state["manifest_path"])

        # Stage 2 (optional): SkinTokens auto-rigging for hero characters -> skinning_harden
        if m12d_hero_used:
            state["current_stage"] = "SKINNING_HARDEN"
            _write_job_state(root, state)
            hardened_glb = os.path.join(staging_dir, "asset_hardened.glb")
            skin_rep = harden_skinning(master_glb, hardened_glb)
            master_glb = hardened_glb
            state["stages"]["skinning_harden"] = {"passed": bool(skin_rep.get("ok"))}
            update_manifest_section(manifest, "rigging_and_motion", {"rigged": True, "rigger": "asset3d_m12d", "lbs_hardened": True})
            save_manifest(manifest, state["manifest_path"])
        elif opts.get("enable_rigging") and state["category"] == "hero":
            state["current_stage"] = "RIGGING"
            _write_job_state(root, state)
            rig_out = os.path.join(staging_dir, "asset_rigged.glb")
            rig_work = os.path.join(staging_dir, "rig_work")
            rig_res = run_skintokens_rig(
                asset_id=state["asset_id"],
                input_glb=master_glb,
                out_glb=rig_out,
                work_dir=rig_work,
                harden=True,
                dry_run=bool(opts.get("dry_run_gen", False)),
            )
            state["stages"]["rigging"] = {
                "passed": bool(rig_res.get("ok")),
                "dry_run": bool(rig_res.get("dry_run")),
                "gpu_lease_tag": rig_res.get("gpu_lease_tag"),
                "hardened": bool(rig_res.get("hardened")),
            }
            if not rig_res.get("ok"):
                state["status"] = "FAILED"
                state["last_error"] = f"rigging_failed: {rig_res.get('stderr_tail', '')}"[-600:]
                _write_job_state(root, state)
                return state
            if not rig_res.get("dry_run"):
                master_glb = rig_res.get("final_glb", rig_out)
                update_manifest_section(manifest, "rigging_and_motion", {"rigged": True, "rigger": "skintokens", "lbs_hardened": True})
                save_manifest(manifest, state["manifest_path"])
        elif opts.get("rigged"):
            # Stage 2b (optional): Skinning hardening for pre-rigged hero characters
            state["current_stage"] = "SKINNING_HARDEN"
            _write_job_state(root, state)
            hardened_glb = os.path.join(staging_dir, "asset_hardened.glb")
            skin_rep = harden_skinning(master_glb, hardened_glb)
            master_glb = hardened_glb
            state["stages"]["skinning_harden"] = {"passed": bool(skin_rep.get("ok"))}
            update_manifest_section(manifest, "rigging_and_motion", {"rigged": True, "lbs_hardened": True})
            save_manifest(manifest, state["manifest_path"])

        # Stage 2c (optional): motion3d animation generation -> motion_retarget
        motion_prompts = opts.get("motion_prompts") or []
        if motion_prompts and (opts.get("enable_rigging") or opts.get("rigged")):
            state["current_stage"] = "MOTION"
            _write_job_state(root, state)
            anim_out = os.path.join(staging_dir, "asset_animated.glb")
            m_res = generate_and_retarget_motion(
                asset_id=state["asset_id"],
                char_glb=master_glb,
                motion_prompt=motion_prompts[0],
                out_glb=anim_out,
                dry_run=bool(opts.get("dry_run_gen", False)),
            )
            state["stages"]["motion"] = {
                "passed": bool(m_res.get("ok")),
                "dry_run": bool(m_res.get("dry_run")),
                "gpu_lease_tag": m_res.get("gpu_lease_tag"),
                "prompt": motion_prompts[0],
            }
            if m_res.get("ok") and not m_res.get("dry_run") and os.path.isfile(anim_out):
                master_glb = anim_out
                update_manifest_section(manifest, "rigging_and_motion", {"motions": motion_prompts})
                save_manifest(manifest, state["manifest_path"])

        # Stage 3: Tier-1 deterministic QC gate (9 hard gates)
        state["current_stage"] = "TIER1_QC"
        _write_job_state(root, state)
        t1_path = os.path.join(staging_dir, "tier1_qc_report.json")
        t1_rc, t1_rep, t1_out, t1_err = run_qc(master_glb, t1_path, profile=state["category"], asset_class="master")
        t1_ok = (t1_rc == 0) and bool(t1_rep and t1_rep.get("passed"))
        if not t1_ok and t1_rep:
            failed_gates = (t1_rep.get("gate_summary") or {}).get("failed_gates") or []
            healable = {"G1_manifold_topology", "G2_normal_orientation", "G3_degenerate_geometry", "G4_floating_fragments", "G6_uv_integrity_and_utilization", "G9_gltf2_spec_and_extension_contract"}
            if any(fg in healable for fg in failed_gates):
                healed_glb = os.path.join(staging_dir, "asset_healed.glb")
                try:
                    from .asset_doctor import auto_repair_asset

                    h_res = auto_repair_asset(master_glb, healed_glb)
                    if h_res.get("ok") and os.path.isfile(healed_glb):
                        master_glb = healed_glb
                        t1_rc, t1_rep, t1_out, t1_err = run_qc(master_glb, t1_path, profile=state["category"], asset_class="master")
                        t1_ok = (t1_rc == 0) and bool(t1_rep and t1_rep.get("passed"))
                        state["stages"]["auto_repair"] = {"attempted": True, "healed_ok": t1_ok, **h_res}
                except Exception as exc:
                    state["stages"]["auto_repair"] = {"attempted": True, "healed_ok": False, "error": str(exc)}
        state["stages"]["tier1_qc"] = {"passed": t1_ok, "rc": t1_rc, "report": t1_path}
        update_manifest_section(
            manifest,
            "qc_audit",
            {"tier1_passed": t1_ok, "tier1_report": t1_path},
        )
        save_manifest(manifest, state["manifest_path"])
        if not t1_ok:
            state["status"] = "FAILED"
            state["last_error"] = f"tier1_qc_failed: {(t1_rep or {}).get('fail_reasons', t1_err or t1_out)}"
            _write_job_state(root, state)
            return state

        # Stage 4: Tier-2 conjunctive VLM audit
        state["current_stage"] = "TIER2_VLM"
        _write_job_state(root, state)
        t2_path = os.path.join(staging_dir, "tier2_vlm_audit.json")
        t2_state = os.path.join(staging_dir, "vlm_retry_state.json")
        t2_rc, t2_rep = _run_tier2_vlm(
            tier1_report_path=t1_path,
            asset_id=state["asset_id"],
            prompt=opts.get("prompt", ""),
            category=state["category"],
            out_path=t2_path,
            state_file=t2_state,
            input_glb=master_glb,
            mock_vlm=bool(opts.get("mock_vlm", True)),
            mock_verdict=opts.get("mock_verdict"),
        )
        t2_ok = (t2_rc == 0) and bool(t2_rep and t2_rep.get("overall_pass"))
        state["stages"]["tier2_vlm"] = {"passed": t2_ok, "rc": t2_rc, "report": t2_path}
        update_manifest_section(
            manifest,
            "qc_audit",
            {"tier2_passed": t2_ok, "tier2_report": t2_path},
        )
        save_manifest(manifest, state["manifest_path"])
        if not t2_ok:
            state["status"] = "FAILED"
            state["last_error"] = f"tier2_vlm_failed rc={t2_rc}"
            _write_job_state(root, state)
            return state

    # All stages passed -> move atomically into published/<category>/<asset_id>/
    _move_to_published(root, state, master_glb, manifest)
    try:
        from .asset_rag import index_published_assets

        index_published_assets(
            published_root=os.path.join(root, "published"),
            store_dir=os.path.join(root, "rag_store"),
        )
    except Exception:
        pass
    return state


def retry_asset_stage(
    job_id: str,
    stage: str = "tier2_vlm",
    *,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
    force_fail: bool = False,
) -> dict[str, Any]:
    """Bounded surgical retry (max 3 attempts); exceeding MAX_STAGE_RETRIES moves asset to quarantine/."""
    root = os.path.abspath(artifacts_root)
    state = get_asset_job_status(job_id, artifacts_root=root)

    if state["status"] == "QUARANTINE":
        return state

    state["retry_count"] = int(state.get("retry_count", 0)) + 1
    if state["retry_count"] > int(state.get("max_retries", MAX_STAGE_RETRIES)):
        _move_to_quarantine(root, state, f"max_retries_exceeded ({state['max_retries']}) on stage '{stage}'")
        return state

    manifest = load_manifest(state["manifest_path"])
    update_manifest_section(manifest, "qc_audit", {"retry_count": state["retry_count"]})
    save_manifest(manifest, state["manifest_path"])

    if force_fail:
        state["status"] = "FAILED"
        state["last_error"] = f"retry_attempt_{state['retry_count']}_failed_on_{stage}"
        state.setdefault("retry_history", []).append(
            {"attempt": state["retry_count"], "stage": stage, "ok": False, "ts": _now_iso()}
        )
        if state["retry_count"] >= int(state.get("max_retries", MAX_STAGE_RETRIES)):
            _move_to_quarantine(root, state, f"exhausted_{state['max_retries']}_retries_on_{stage}")
        else:
            _write_job_state(root, state)
        return state

    if stage == "export":
        staging_dir = state["staging_dir"]
        out_glb = os.path.join(staging_dir, "asset_master.glb")
        res = export_master_glb(state["input_path"], out_glb)
        state["stages"]["export"] = {"passed": True, "out_glb": res["out_glb"]}
        state["status"] = "RUNNING"
        _write_job_state(root, state)
        return state

    return run_asset_dag(job_id, artifacts_root=root)
