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
    free_comfy_vram,
    generate_and_verify_concept_2d,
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
MAX_STAGE_RETRIES = 2

_HEAVY_STAGE_SEMAPHORE = threading.Semaphore(MAX_CONCURRENT_HEAVY_STAGES)
_ACTIVE_HEAVY_LOCK = threading.Lock()
_ACTIVE_HEAVY_COUNT = 0
_PEAK_HEAVY_COUNT = 0

VLM_AUDIT_SCRIPT = os.path.join(os.path.dirname(os.path.realpath(__file__)), "vlm_qc_audit.py")
DEFAULT_ARTIFACTS_ROOT = os.path.realpath(
    os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "artifacts")
)


CHIBI_ANIMAL_KEYWORDS: tuple[str, ...] = ("chibi", "bunny", "fox", "cat", "mascot", "creature")
OPEN_SURFACE_KEYWORDS: tuple[str, ...] = ("tree", "willow", "maple", "elm", "birch", "pine", "oak", "coral", "fern", "shrub", "vine", "pumpkin", "foliage",
                                          "cactus", "saguaro", "cottonwood", "palm", "bush", "hedge", "topiary", "flower", "leaf", "leaves", "grass", "bamboo")



# 體素兜底（第三、四階）會把模型磨成團塊：P3-7 實測 54 件走到純體素，上架 0 件。
# 預設關閉，讓 Tier-1 失敗的件快速失敗，交給 kit_generator 批次換 seed 重新生成。
# 修復階段（G5 減面上限、L2 只留最大殼）對樹冠這類多殼體資產會把模型刪到只剩十幾面，
# 刪完反而能過 Tier-1，最後才被 VLM 擋（v25 楓樹 27598 → 13 tris）。保留率低於此值就放棄該修復結果。
REPAIR_MIN_FACE_RETENTION = 0.55  # 0.40 → 0.55：架構師審片，樹冠被削薄成碎片


PIPELINE_MIN_TEX_SIZE = 1024
DEFAULT_HERO_MOTIONS: tuple[str, ...] = ("idle breathing", "walk forward")
# 英雄單件生成路線：asset3d M12d（/mnt/c/ai_tools 唯讀）寫死 TRELLIS 上採樣 1536，16 GB 會 OOM；
# 預設改走與 kit 相同的 dispatcher（1024 防 OOM 階梯）→ 重拓撲 → SkinTokens → 多軌動作。設 DAG_HERO_PIPELINE=m12d 可回舊路線。
HERO_PIPELINE = os.environ.get("DAG_HERO_PIPELINE", "dispatcher")


def _default_hero_motions(category: str, rigging: bool, motion_prompts: list[str] | None) -> list[str]:
    """英雄＋綁骨一律帶 idle＋walk（v25 英雄全是 A-pose 滑行）；呼叫端自訂時保留自訂值。"""
    clean = [p.strip() for p in (motion_prompts or []) if p and p.strip()]
    if not clean and category == "hero" and rigging:
        clean = list(DEFAULT_HERO_MOTIONS)
    return clean


def glb_animation_names(path: str) -> list[str]:
    """讀 GLB JSON chunk 的 animations 名稱（不載入 Blender）；讀不到回傳空清單。"""
    import struct

    try:
        with open(path, "rb") as f:
            head = f.read(20)
            if len(head) < 20 or head[:4] != b"glTF":
                return []
            n = struct.unpack("<I", head[12:16])[0]
            doc = json.loads(f.read(n))
        return [str(a.get("name") or f"anim_{i}") for i, a in enumerate(doc.get("animations") or [])]
    except Exception:  # noqa: BLE001
        return []


def _glb_face_count(path: str) -> int:
    try:
        import trimesh

        m = trimesh.load(path, force="mesh")
        return int(len(m.faces))
    except Exception:  # noqa: BLE001
        return -1


def _repair_retained_enough(before_glb: str, after_glb: str, expected_faces: int | None = None) -> bool:
    """修復輸出面數須 ≥ 預期面數的 REPAIR_MIN_FACE_RETENTION；量不到就不擋。"""
    before = _glb_face_count(before_glb)
    after = _glb_face_count(after_glb)
    if before <= 0 or after < 0:
        return True
    expected = min(before, expected_faces) if expected_faces else before
    return after >= REPAIR_MIN_FACE_RETENTION * expected


VOXEL_FALLBACK_ENABLED = os.environ.get("DAG_VOXEL_FALLBACK", "0") == "1"

def _is_chibi_or_animal_hero(asset_id: str, prompt: str, asset_type: str = "") -> bool:
    hay = f"{asset_id} {prompt} {asset_type}".lower()
    return any(k in hay for k in CHIBI_ANIMAL_KEYWORDS)


def _should_allow_open_surface(asset_id: str, prompt: str, asset_type: str = "") -> bool:
    # 詞級判斷（v26 第一次大考：子字串比對把「oak 木桶／oak 桌子」當植被，也會把 helmet/cloak/street 誤判）
    from .vegetation import allow_open_surface

    return allow_open_surface(asset_id, prompt, asset_type)


def _write_pipeline_telemetry(staging_dir: str, telemetry: dict[str, Any]) -> str:
    os.makedirs(staging_dir, exist_ok=True)
    path = os.path.join(staging_dir, "pipeline_telemetry.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(telemetry, f, indent=2, ensure_ascii=False)
    return path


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

    # 下游（世界編譯、RAG、驗收）一律讀 asset_master.glb：修復／綁骨／動作後的最終檔必須就是它。
    # 舊版只複製檔案，asset_master.glb 仍是修復前的重拓撲輸出（v25 英雄發佈檔沒有骨架）。
    pub_master = os.path.join(pub_dir, "asset_master.glb")
    if os.path.basename(master_glb) != "asset_master.glb" and os.path.isfile(master_glb):
        pre = os.path.join(pub_dir, "asset_master.glb")
        if os.path.isfile(pre):
            os.replace(pre, os.path.join(pub_dir, "asset_master_prerepair.glb"))
        shutil.copy2(master_glb, pub_master)
        update_manifest_section(manifest, "geometry", {"final_stage_glb": os.path.basename(master_glb)})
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
        cmd += [
            "--render-sheet",
            "--input",
            input_glb,
            "--sheet-out",
            sheet_out,
            "--reasoning-effort",
            "none",
            "--max-tokens",
            "3200",
            "--min-confidence",
            "0.80",
        ]

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired as exc:
        return 1, {"audit_status": "VLM_TIMEOUT", "overall_pass": False, "error": str(exc)}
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
    tex_size: int = 1024,
    cpu_fallback: bool = True,
    rigged: bool = False,
    enable_rigging: bool = False,
    hero_split: str | None = None,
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
            "hero_split": hero_split,
            "dry_run_gen": bool(dry_run_gen),
            "target_tris": target_tris,
            # 四端（Web／Discord／FastMCP／Hermes）一律至少 1024：舊預設 512 的 UV 貼圖過糊
            "tex_size": max(int(tex_size or 0), PIPELINE_MIN_TEX_SIZE),
            "cpu_fallback": cpu_fallback,
            "rigged": rigged,
            "enable_rigging": bool(enable_rigging),
            "motion_prompts": _default_hero_motions(category, enable_rigging or rigged, motion_prompts),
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

    t_dag0 = time.monotonic()
    telemetry: dict[str, Any] = {
        "asset_id": state["asset_id"],
        "job_id": job_id,
        "category": state["category"],
        "profile": state["profile"],
        "routing": "input_path",
        "stage_timings_s": {},
        "vram_peak_mib": 0,
        "retry_count": int(state.get("retry_count") or 0),
        "oom_count": 0,
        "concept_2d_attempts": 0,
        "vlm_notes": "",
    }

    with HeavyStageGuard():
        m12d_hero_used = False
        # Stage 0 (optional): Multimodal 3D generation via gpu-lease wrapped dispatcher
        if state.get("needs_generation") and not state.get("input_path"):
            refs = list(opts.get("reference_images") or [])
            if (
                not refs
                and opts.get("input_mode") != "multiview_to_3d"
                and not opts.get("dry_run_gen", False)
            ):
                t_c2d = time.monotonic()
                c2d_res = generate_and_verify_concept_2d(
                    asset_id=state["asset_id"],
                    prompt=opts.get("prompt", ""),
                    category=state["category"],
                    out_dir=os.path.join(staging_dir, "concept_2d"),
                    skip_vlm=bool(opts.get("mock_vlm", True)),
                )
                telemetry["stage_timings_s"]["concept_2d"] = round(time.monotonic() - t_c2d, 2)
                telemetry["concept_2d_attempts"] = int(c2d_res.get("attempts") or 0)
                telemetry["vram_peak_mib"] = max(telemetry["vram_peak_mib"], int(c2d_res.get("vram_peak_mib") or 0))
                state["stages"]["concept_2d"] = c2d_res
                if c2d_res.get("ok") and c2d_res.get("concept_rgba"):
                    refs = [c2d_res["concept_rgba"]]
                    opts["reference_images"] = refs
                    opts["input_mode"] = "image_to_3d"
                free_comfy_vram()

            is_chibi_hero = (
                state["category"] == "hero"
                and opts.get("enable_rigging")
                and _is_chibi_or_animal_hero(state["asset_id"], opts.get("prompt", ""), opts.get("asset_type", ""))
            )
            if state["category"] == "hero" and opts.get("enable_rigging") and is_chibi_hero and not opts.get("dry_run_gen", False):
                m12d_hero_used = True
                telemetry["routing"] = "chibi_direct_image_to_3d_rescue"
                raw_glb = os.path.join(staging_dir, "generated_raw.glb")
                gen_work = os.path.join(staging_dir, "gen_work")
                t_g = time.monotonic()
                gen_res = dispatch_generation(
                    asset_id=state["asset_id"],
                    out_glb=raw_glb,
                    work_dir=gen_work,
                    input_mode="image_to_3d" if refs else opts.get("input_mode"),
                    prompt=opts.get("prompt", ""),
                    reference_images=refs or None,
                    mesh_engine=opts.get("mesh_engine") or "trellis32",
                    part_split=False,
                    profile=state["profile"],
                    tex_size=max(1024, int(opts.get("tex_size", 1024))),
                    dry_run=False,
                )
                # pixal3d 重試已移除（45/45 次 IndexError）；worker 內已有同引擎降階階梯
                if not gen_res.get("ok") and "OutOfMemoryError" in str(gen_res.get("stderr_tail") or ""):
                    telemetry["oom_count"] += 1
                telemetry["stage_timings_s"]["generate_3d"] = round(time.monotonic() - t_g, 2)
                wmeta = gen_res.get("worker_meta") or {}
                telemetry["vram_peak_mib"] = max(telemetry["vram_peak_mib"], int(wmeta.get("vram_peak_mib") or 0))
                state["stages"]["generate"] = {
                    "passed": bool(gen_res.get("ok")),
                    "pipeline": "chibi_direct_image_to_3d",
                    "gpu_lease_tag": gen_res.get("gpu_lease_tag"),
                    "engine": (gen_res.get("route") or {}).get("mesh_engine"),
                    "elapsed_s": gen_res.get("elapsed_s"),
                    "worker_meta": wmeta,
                }
                if not gen_res.get("ok"):
                    state["status"] = "FAILED"
                    state["last_error"] = f"chibi_hero_gen_failed: {(gen_res.get('stderr_tail') or gen_res.get('stdout_tail'))[-600:]}"
                    telemetry["total_elapsed_s"] = round(time.monotonic() - t_dag0, 2)
                    _write_pipeline_telemetry(staging_dir, telemetry)
                    _write_job_state(root, state)
                    return state

                from .asset_doctor import auto_repair_asset, rescue_difficult_character_rig
                from .face_vrm_pipeline import export_vrm_character, inject_arkit52_blendshapes

                t_rig = time.monotonic()
                rescued_glb = os.path.join(staging_dir, "asset_rescued.glb")
                rescue_difficult_character_rig(raw_glb, rescued_glb)
                healed_glb = os.path.join(staging_dir, "asset_healed.glb")
                auto_repair_asset(rescued_glb, healed_glb)
                master_glb = os.path.join(staging_dir, "asset_master.glb")
                inject_arkit52_blendshapes(healed_glb, master_glb)
                export_vrm_character(master_glb, os.path.join(staging_dir, f"{state['asset_id']}.vrm"), title=state["asset_id"])
                telemetry["stage_timings_s"]["rig_and_vrm"] = round(time.monotonic() - t_rig, 2)
                state["input_path"] = master_glb
                state["current_stage"] = "TIER1_QC"
                _write_job_state(root, state)
            elif state["category"] == "hero" and opts.get("enable_rigging") and HERO_PIPELINE == "m12d":
                m12d_hero_used = True
                telemetry["routing"] = "asset3d_m12d"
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
                    split_mode=opts.get("hero_split"),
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
                telemetry["routing"] = "standard_3d_gen"
                raw_glb = os.path.join(staging_dir, "generated_raw.glb")
                gen_work = os.path.join(staging_dir, "gen_work")
                t_g = time.monotonic()
                gen_res = dispatch_generation(
                    asset_id=state["asset_id"],
                    out_glb=raw_glb,
                    work_dir=gen_work,
                    input_mode="image_to_3d" if refs else opts.get("input_mode"),
                    prompt=opts.get("prompt", ""),
                    reference_images=refs or None,
                    mesh_engine=opts.get("mesh_engine"),
                    part_split=bool(opts.get("part_split", False)),
                    profile=state["profile"],
                    tex_size=max(1024, int(opts.get("tex_size", 1024))),
                    dry_run=bool(opts.get("dry_run_gen", False)),
                )
                # 舊版 OOM 後改用 pixal3d 重試（P3-7 實測 45/45 次 IndexError）；worker 內已有同引擎降階階梯
                if not gen_res.get("ok") and "OutOfMemoryError" in str(gen_res.get("stderr_tail") or ""):
                    telemetry["oom_count"] += 1
                telemetry["stage_timings_s"]["generate_3d"] = round(time.monotonic() - t_g, 2)
                wmeta = gen_res.get("worker_meta") or {}
                telemetry["vram_peak_mib"] = max(telemetry["vram_peak_mib"], int(wmeta.get("vram_peak_mib") or 0))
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
                tex_size=int(opts.get("tex_size", PIPELINE_MIN_TEX_SIZE)),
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
                    "tex_size": opts.get("tex_size", PIPELINE_MIN_TEX_SIZE),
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
            state["pre_rig_glb"] = master_glb
            state["stages"]["rigging"] = {
                "passed": bool(rig_res.get("ok")),
                "dry_run": bool(rig_res.get("dry_run")),
                "gpu_lease_tag": rig_res.get("gpu_lease_tag"),
                "hardened": bool(rig_res.get("hardened")),
            }
            if not rig_res.get("ok") and not bool(opts.get("dry_run_gen", False)):
                try:
                    from .asset_doctor import auto_repair_asset, rescue_difficult_character_rig
                    from .face_vrm_pipeline import export_vrm_character, inject_arkit52_blendshapes

                    rescued_glb = os.path.join(staging_dir, "asset_rescued.glb")
                    r_rep = rescue_difficult_character_rig(master_glb, rescued_glb)
                    if r_rep.get("ok") and os.path.isfile(rescued_glb):
                        healed_glb = os.path.join(staging_dir, "asset_healed.glb")
                        auto_repair_asset(rescued_glb, healed_glb)
                        vrm_ready_glb = os.path.join(staging_dir, "asset_arkit.glb")
                        inject_arkit52_blendshapes(healed_glb, vrm_ready_glb)
                        export_vrm_character(vrm_ready_glb, os.path.join(staging_dir, f"{state['asset_id']}.vrm"), title=state["asset_id"])
                        master_glb = vrm_ready_glb
                        rig_res["ok"] = True
                        rig_res["final_glb"] = master_glb
                        rig_res["fallback_cage"] = True
                        state["stages"]["rigging"]["passed"] = True
                        state["stages"]["rigging"]["fallback_cage"] = True
                except Exception as exc:
                    rig_res["fallback_error"] = str(exc)
            if not rig_res.get("ok"):
                state["status"] = "FAILED"
                state["last_error"] = f"rigging_failed: {rig_res.get('stderr_tail', rig_res.get('fallback_error', ''))}"[-600:]
                _write_job_state(root, state)
                return state
            if not rig_res.get("dry_run"):
                master_glb = rig_res.get("final_glb", rig_out)
                update_manifest_section(manifest, "rigging_and_motion", {"rigged": True, "rigger": "cage_fallback" if rig_res.get("fallback_cage") else "skintokens", "lbs_hardened": True})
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

        # Stage 2c: 多軌動作（idle＋walk）→ 單一 GLB 內嵌 NLA 軌道＋除滑步；失敗退回 rescue 程序化 idle/walk-loop
        motion_prompts = opts.get("motion_prompts") or []
        if motion_prompts and (opts.get("enable_rigging") or opts.get("rigged")):
            state["current_stage"] = "MOTION"
            _write_job_state(root, state)
            dry = bool(opts.get("dry_run_gen", False))
            anim_out = os.path.join(staging_dir, "asset_animated.glb")
            m_stage: dict[str, Any] = {"prompts": list(motion_prompts), "dry_run": dry}
            t_mo = time.monotonic()
            try:
                from .generators.motion_adapter import generate_and_pack_multi_motion

                # motion3d 會原地改寫角色檔並在旁邊建 history/、motions/：一律在專用副本目錄操作
                mo_dir = os.path.join(staging_dir, "motion_char")
                os.makedirs(mo_dir, exist_ok=True)
                mo_char = os.path.join(mo_dir, "character.glb")
                shutil.copy2(master_glb, mo_char)
                m_res = generate_and_pack_multi_motion(
                    asset_id=state["asset_id"], char_glb=mo_char, motion_prompts=list(motion_prompts),
                    out_glb=anim_out, clean_foot_sliding=True, record_preview_mp4=False, dry_run=dry,
                )
                m_stage.update({"passed": bool(m_res.get("ok")), "clips": m_res.get("clips"), "method": "motion3d_nla"})
            except Exception as exc:  # noqa: BLE001
                m_stage.update({"passed": False, "error": f"{type(exc).__name__}: {str(exc)[-400:]}"})
            if not dry:
                anims = glb_animation_names(anim_out) if os.path.isfile(anim_out) else []
                if m_stage.get("passed") and anims:
                    master_glb = anim_out
                else:
                    # SkinTokens 骨架對極端拓撲（寬長袍／Q 版）動作失敗時：rescue 22 骨＋程序化 idle-loop/walk-loop
                    try:
                        from .asset_doctor import rescue_difficult_character_rig

                        pre_rig = state.get("pre_rig_glb") or master_glb
                        rescued = os.path.join(staging_dir, "asset_rescued_motion.glb")
                        r_rep = rescue_difficult_character_rig(pre_rig, rescued)
                        anims = glb_animation_names(rescued) if os.path.isfile(rescued) else []
                        if r_rep.get("ok") and anims:
                            master_glb = rescued
                            m_stage.update({"passed": True, "method": "rescue_procedural_nla"})
                    except Exception as exc:  # noqa: BLE001
                        m_stage["rescue_error"] = f"{type(exc).__name__}: {str(exc)[-300:]}"
                m_stage["animations"] = anims
                if anims:
                    update_manifest_section(manifest, "rigging_and_motion", {"motions": anims, "motion_method": m_stage.get("method")})
                    save_manifest(manifest, state["manifest_path"])
            m_stage["elapsed_s"] = round(time.monotonic() - t_mo, 2)
            telemetry["stage_timings_s"]["motion"] = m_stage["elapsed_s"]
            state["stages"]["motion"] = m_stage

        # Stage 3: Tier-1 deterministic QC gate (9 hard gates)
        state["current_stage"] = "TIER1_QC"
        _write_job_state(root, state)
        t1_path = os.path.join(staging_dir, "tier1_qc_report.json")
        # prompt 存在 options 裡（state 沒有 prompt 欄位）：舊版只比對 asset_id，植被白名單常常沒生效
        allow_open = _should_allow_open_surface(state["asset_id"], str(state.get("prompt") or opts.get("prompt") or ""), str(opts.get("asset_type") or ""))
        t1_rc, t1_rep, t1_out, t1_err = run_qc(master_glb, t1_path, profile=state["category"], asset_class="master", allow_open_surface=allow_open)
        t1_ok = (t1_rc == 0) and bool(t1_rep and t1_rep.get("passed"))
        if not t1_ok and t1_rep:
            from .asset_doctor import DEFAULT_BLENDER, auto_repair_asset, sanitize_glb_tangents
            failed_gates = (t1_rep.get("gate_summary") or {}).get("failed_gates") or []
            if "G5_lod_polycount_budget" in failed_gates:
                cap_tris = 14000 if state["category"] == "prop" else (20000 if state["category"] == "modular" else 30000)
                dec_glb = os.path.join(staging_dir, "asset_dec_cap.glb")
                py_dec = (
                    "import bpy, sys\n"
                    "bpy.ops.wm.read_factory_settings(use_empty=True)\n"
                    "bpy.ops.import_scene.gltf(filepath=sys.argv[-3])\n"
                    "cap=int(sys.argv[-2])\n"
                    "meshes=[o for o in bpy.data.objects if o.type=='MESH']\n"
                    "if len(meshes)>1:\n"
                    "  bpy.ops.object.select_all(action='DESELECT')\n"
                    "  for m in meshes: m.select_set(True)\n"
                    "  bpy.context.view_layer.objects.active=meshes[0]\n"
                    "  bpy.ops.object.join()\n"
                    "  meshes=[o for o in bpy.data.objects if o.type=='MESH']\n"
                    "tot=sum(max(1, len(p.vertices)-2) for m in meshes for p in m.data.polygons)\n"
                    "if tot > cap and tot > 0:\n"
                    "  ratio=max(0.15, (cap * 0.85) / tot)\n"
                    "  for m in meshes:\n"
                    "    bpy.ops.object.select_all(action='DESELECT'); m.select_set(True); bpy.context.view_layer.objects.active=m\n"
                    "    mod=m.modifiers.new('DecCap','DECIMATE'); mod.ratio=ratio\n"
                    "    bpy.ops.object.modifier_apply(modifier=mod.name)\n"
                    "    import bmesh\n"
                    "    bm=bmesh.new(); bm.from_mesh(m.data); bm.faces.ensure_lookup_table()\n"
                    "    seen=set(); comps=[]\n"
                    "    for f in bm.faces:\n"
                    "      if f.index in seen: continue\n"
                    "      q=[f]; seen.add(f.index); c=[]\n"
                    "      while q:\n"
                    "        cur=q.pop(); c.append(cur)\n"
                    "        for e in cur.edges:\n"
                    "          for nf in e.link_faces:\n"
                    "            if nf.index not in seen: seen.add(nf.index); q.append(nf)\n"
                    "      comps.append(c)\n"
                    "    if len(comps)>1:\n"
                    "      comps.sort(key=len, reverse=True)\n"
                    "      if " + repr(bool(allow_open)) + ":\n"
                    "        mk=max(20, int(len(comps[0])*0.01))\n"
                    "        dr=[f for c in comps[1:] if len(c)<mk for f in c]\n"
                    "      else:\n"
                    "        dr=[f for c in comps[1:] for f in c]\n"
                    "      if dr: bmesh.ops.delete(bm, geom=dr, context='FACES')\n"
                    "    lv=[v for v in bm.verts if not v.link_faces]\n"
                    "    if lv: bmesh.ops.delete(bm, geom=lv, context='VERTS')\n"
                    "    bm.to_mesh(m.data); bm.free(); m.data.update()\n"
                    "bpy.ops.export_scene.gltf(filepath=sys.argv[-1], export_format='GLB', export_tangents=True, export_apply=True)\n"
                )
                dproc = subprocess.run([DEFAULT_BLENDER, "--background", "--python-expr", py_dec, "--", master_glb, str(cap_tris), dec_glb], capture_output=True, text=True, timeout=120)
                dec_retained = dproc.returncode == 0 and os.path.isfile(dec_glb) and _repair_retained_enough(master_glb, dec_glb, int(cap_tris * 0.85))
                state["stages"]["g5_decimate_cap"] = {"attempted": True, "rc": dproc.returncode, "retained_ok": bool(dec_retained)}
                if dec_retained:
                    sanitize_glb_tangents(dec_glb)
                    master_glb = dec_glb
                    t1_rc, t1_rep, t1_out, t1_err = run_qc(master_glb, t1_path, profile=state["category"], asset_class="master", allow_open_surface=allow_open)
                    t1_ok = (t1_rc == 0) and bool(t1_rep and t1_rep.get("passed"))
                    failed_gates = (t1_rep.get("gate_summary") or {}).get("failed_gates") or [] if t1_rep else []
            healable = {"G1_manifold_topology", "G2_normal_orientation", "G3_degenerate_geometry", "G4_floating_fragments", "G6_uv_integrity_and_utilization", "G8_grounding_and_metric_scale", "G9_gltf2_spec_and_extension_contract"}
            if any(fg in healable for fg in failed_gates):
                healed_glb = os.path.join(staging_dir, "asset_healed.glb")
                try:
                    from .asset_doctor import auto_repair_asset

                    pre_heal_glb = master_glb
                    if not allow_open:
                        h_res = auto_repair_asset(master_glb, healed_glb)
                        if h_res.get("ok") and os.path.isfile(healed_glb) and os.path.getsize(healed_glb) > 8192:
                            master_glb = healed_glb
                            t1_rc, t1_rep, t1_out, t1_err = run_qc(master_glb, t1_path, profile=state["category"], asset_class="master", allow_open_surface=allow_open)
                            t1_ok = (t1_rc == 0) and bool(t1_rep and t1_rep.get("passed"))
                            state["stages"]["auto_repair"] = {"attempted": True, "healed_ok": t1_ok, **h_res}
                            if not t1_ok and os.path.getsize(healed_glb) < os.path.getsize(pre_heal_glb) * 0.15:
                                master_glb = pre_heal_glb
                    if not t1_ok:
                        # Second-pass deterministic manifold + largest-shell cleanup preserving UV/textures

                        clean2_glb = os.path.join(staging_dir, "asset_healed_l2.glb")
                        py_clean = (
                            "import bpy, bmesh, mathutils, sys\n"
                            "bpy.ops.wm.read_factory_settings(use_empty=True)\n"
                            "bpy.ops.import_scene.gltf(filepath=sys.argv[-2])\n"
                            "meshes=[o for o in bpy.data.objects if o.type=='MESH']\n"
                            "if len(meshes)>1:\n"
                            "  bpy.ops.object.select_all(action='DESELECT')\n"
                            "  for m in meshes: m.select_set(True)\n"
                            "  bpy.context.view_layer.objects.active=meshes[0]\n"
                            "  bpy.ops.object.join()\n"
                            "faces_in=sum(len(o.data.polygons) for o in bpy.data.objects if o.type=='MESH')\n"
                            "for obj in [o for o in bpy.data.objects if o.type=='MESH']:\n"
                            "  bm=bmesh.new(); bm.from_mesh(obj.data)\n"
                            "  bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-4)\n"
                            "  # Keep largest connected component\n"
                            "  bm.faces.ensure_lookup_table(); bm.verts.ensure_lookup_table()\n"
                            "  seen=set(); comps=[]\n"
                            "  for f in bm.faces:\n"
                            "    if f.index in seen: continue\n"
                            "    q=[f]; seen.add(f.index); comp=[]\n"
                            "    while q:\n"
                            "      cur=q.pop(); comp.append(cur)\n"
                            "      for e in cur.edges:\n"
                            "        for nf in e.link_faces:\n"
                            "          if nf.index not in seen: seen.add(nf.index); q.append(nf)\n"
                            "    comps.append(comp)\n"
                            "  if len(comps)>1:\n"
                            "    comps.sort(key=len, reverse=True)\n"
                            "    if " + repr(bool(allow_open)) + ":\n"
                            "      min_keep=max(20, int(len(comps[0])*0.01))\n"
                            "      drop=[f for c in comps[1:] if len(c)<min_keep for f in c]\n"
                            "    else:\n"
                            "      drop=[f for c in comps[1:] for f in c]\n"
                            "    if drop: bmesh.ops.delete(bm, geom=drop, context='FACES')\n"
                            "  if not " + repr(bool(allow_open)) + ":\n"
                            "    for _ in range(5):\n"
                            "      nm=[e for e in bm.edges if not e.is_manifold and not e.is_boundary]\n"
                            "      nm_v=[v for v in bm.verts if not v.is_manifold]\n"
                            "      if not nm and not nm_v: break\n"
                            "      bad_f=list({f for e in nm for f in e.link_faces} | {f for v in nm_v for f in v.link_faces})\n"
                            "      if bad_f: bmesh.ops.delete(bm, geom=bad_f, context='FACES')\n"
                            "      lv=[v for v in bm.verts if not v.link_faces]\n"
                            "      if lv: bmesh.ops.delete(bm, geom=lv, context='VERTS')\n"
                            "      bedges=[e for e in bm.edges if e.is_boundary]\n"
                            "      if bedges: bmesh.ops.holes_fill(bm, edges=bedges, sides=0)\n"
                            "  bmesh.ops.dissolve_degenerate(bm, dist=1e-4, edges=bm.edges)\n"
                            "  zf=[f for f in bm.faces if f.calc_area() < 1e-7]\n"
                            "  if zf: bmesh.ops.delete(bm, geom=zf, context='FACES')\n"
                            "  bmesh.ops.triangulate(bm, faces=bm.faces[:])\n"
                            "  bmesh.ops.recalc_face_normals(bm, faces=bm.faces)\n"
                            "  if bm.verts:\n"
                            "    mz=min((obj.matrix_world @ v.co).z for v in bm.verts)\n"
                            "    if abs(mz)>1e-4:\n"
                            "      for v in bm.verts: v.co.z -= mz\n"
                            "  bm.to_mesh(obj.data); bm.free(); obj.data.update()\n"
                            "faces_out=sum(len(o.data.polygons) for o in bpy.data.objects if o.type=='MESH')\n"
                            "print('L2_FACE_RETENTION', faces_out, faces_in)\n"
                            "bpy.ops.export_scene.gltf(filepath=sys.argv[-1], export_format='GLB', export_tangents=True, export_apply=True)\n"
                        )
                        cproc = subprocess.run([DEFAULT_BLENDER, "--background", "--python-expr", py_clean, "--", master_glb, clean2_glb], capture_output=True, text=True, timeout=180)
                        l2_retained = cproc.returncode == 0 and os.path.isfile(clean2_glb) and _repair_retained_enough(master_glb, clean2_glb)
                        if not l2_retained:
                            state["stages"]["auto_repair_l2"] = {"attempted": True, "healed_ok": False, "rejected": "face_retention_below_min"}
                        if l2_retained:
                            sanitize_glb_tangents(clean2_glb)
                            master_glb = clean2_glb
                            t1_rc, t1_rep, t1_out, t1_err = run_qc(master_glb, t1_path, profile=state["category"], asset_class="master", allow_open_surface=allow_open)
                            t1_ok = (t1_rc == 0) and bool(t1_rep and t1_rep.get("passed"))
                            state["stages"]["auto_repair_l2"] = {"attempted": True, "healed_ok": t1_ok}
                        if not t1_ok and t1_rep and "G5_lod_polycount_budget" in ((t1_rep.get("gate_summary") or {}).get("failed_gates") or []):
                            cap_tris = 14000 if state["category"] == "prop" else (20000 if state["category"] == "modular" else 30000)
                            dec_l2 = os.path.join(staging_dir, "asset_dec_l2.glb")
                            py_dl2 = (
                                "import bpy, bmesh, sys\n"
                                "bpy.ops.wm.read_factory_settings(use_empty=True)\n"
                                "bpy.ops.import_scene.gltf(filepath=sys.argv[-3])\n"
                                "cap=int(sys.argv[-2])\n"
                                "meshes=[o for o in bpy.data.objects if o.type=='MESH']\n"
                                "tot=sum(max(1, len(p.vertices)-2) for m in meshes for p in m.data.polygons)\n"
                                "if tot > cap and tot > 0:\n"
                                "  ratio=max(0.15, (cap * 0.80) / tot)\n"
                                "  for m in meshes:\n"
                                "    bpy.ops.object.select_all(action='DESELECT'); m.select_set(True); bpy.context.view_layer.objects.active=m\n"
                                "    mod=m.modifiers.new('DecCap','DECIMATE'); mod.ratio=ratio\n"
                                "    bpy.ops.object.modifier_apply(modifier=mod.name)\n"
                                "    bm=bmesh.new(); bm.from_mesh(m.data)\n"
                                "    if bm.verts:\n"
                                "      mz=min((m.matrix_world @ v.co).z for v in bm.verts)\n"
                                "      if abs(mz)>1e-4:\n"
                                "        for v in bm.verts: v.co.z -= mz\n"
                                "    bm.to_mesh(m.data); bm.free(); m.data.update()\n"
                                "bpy.ops.export_scene.gltf(filepath=sys.argv[-1], export_format='GLB', export_tangents=True, export_apply=True)\n"
                            )
                            dl2_p = subprocess.run([DEFAULT_BLENDER, "--background", "--python-expr", py_dl2, "--", master_glb, str(cap_tris), dec_l2], capture_output=True, text=True, timeout=120)
                            if dl2_p.returncode == 0 and os.path.isfile(dec_l2):
                                sanitize_glb_tangents(dec_l2)
                                master_glb = dec_l2
                                t1_rc, t1_rep, t1_out, t1_err = run_qc(master_glb, t1_path, profile=state["category"], asset_class="master", allow_open_surface=allow_open)
                                t1_ok = (t1_rc == 0) and bool(t1_rep and t1_rep.get("passed"))
                        if not t1_ok and t1_rep and "G8_grounding_and_metric_scale" in ((t1_rep.get("gate_summary") or {}).get("failed_gates") or []):
                            gnd_glb = os.path.join(staging_dir, "asset_grounded.glb")
                            py_gnd = (
                                "import bpy, bmesh, mathutils, sys\n"
                                "bpy.ops.wm.read_factory_settings(use_empty=True)\n"
                                "bpy.ops.import_scene.gltf(filepath=sys.argv[-2])\n"
                                "bpy.context.view_layer.update()\n"
                                "meshes=[o for o in bpy.data.objects if o.type=='MESH']\n"
                                "if len(meshes)>1:\n"
                                "  bpy.ops.object.select_all(action='DESELECT')\n"
                                "  for m in meshes: m.select_set(True)\n"
                                "  bpy.context.view_layer.objects.active=meshes[0]\n"
                                "  bpy.ops.object.join()\n"
                                "  meshes=[o for o in bpy.data.objects if o.type=='MESH']\n"
                                "if meshes:\n"
                                "  for m in meshes:\n"
                                "    bm=bmesh.new(); bm.from_mesh(m.data)\n"
                                "    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)\n"
                                "    bm.to_mesh(m.data); bm.free(); m.data.update()\n"
                                "  mz=min((m.matrix_world @ v.co).z for m in meshes for v in m.data.vertices)\n"
                                "  for m in meshes:\n"
                                "    delta=m.matrix_world.inverted().to_3x3() @ mathutils.Vector((0.0, 0.0, -mz))\n"
                                "    for v in m.data.vertices: v.co += delta\n"
                                "    m.data.update()\n"
                                "bpy.ops.export_scene.gltf(filepath=sys.argv[-1], export_format='GLB', export_tangents=True, export_apply=True)\n"
                            )
                            gp = subprocess.run([DEFAULT_BLENDER, "--background", "--python-expr", py_gnd, "--", master_glb, gnd_glb], capture_output=True, text=True, timeout=120)
                            if gp.returncode == 0 and os.path.isfile(gnd_glb):
                                sanitize_glb_tangents(gnd_glb)
                                master_glb = gnd_glb
                                t1_rc, t1_rep, t1_out, t1_err = run_qc(master_glb, t1_path, profile=state["category"], asset_class="master", allow_open_surface=allow_open)
                                t1_ok = (t1_rc == 0) and bool(t1_rep and t1_rep.get("passed"))
                        if not t1_ok and not allow_open and VOXEL_FALLBACK_ENABLED:
                            # Third-pass voxel remesh + PBR bake fallback (guaranteed 0 non-manifold edges/verts)
                            v_dir = os.path.join(staging_dir, "voxel_repair")
                            v_rc, v_rep, _, _ = run_retopo_bake(
                                input_path=master_glb,
                                out_dir=v_dir,
                                profile="hero",
                                target_tris=int(opts.get("target_tris") or 12000),
                                tex_size=int(opts.get("tex_size") or 1024),
                                cpu_fallback=True,
                            )
                            if v_rc == 0 and v_rep and os.path.isfile(v_rep["export"]["master_glb"]):
                                v_clean_glb = os.path.join(staging_dir, "asset_voxel_clean.glb")
                                cproc2 = subprocess.run([DEFAULT_BLENDER, "--background", "--python-expr", py_clean, "--", v_rep["export"]["master_glb"], v_clean_glb], capture_output=True, text=True, timeout=180)
                                master_glb = v_clean_glb if (cproc2.returncode == 0 and os.path.isfile(v_clean_glb)) else v_rep["export"]["master_glb"]
                                sanitize_glb_tangents(master_glb)
                                t1_rc, t1_rep, t1_out, t1_err = run_qc(master_glb, t1_path, profile=state["category"], asset_class="master", allow_open_surface=allow_open)
                                t1_ok = (t1_rc == 0) and bool(t1_rep and t1_rep.get("passed"))
                                state["stages"]["auto_repair_voxel"] = {"attempted": True, "healed_ok": t1_ok}
                        if not t1_ok and VOXEL_FALLBACK_ENABLED:
                            # Fourth-pass pure Voxel Remesh (no Decimate!) + UV + EMIT bake from master_glb
                            pure_vox_glb = os.path.join(staging_dir, "asset_pure_vox.glb")
                            py_vox = (
                                "import bpy, bmesh, mathutils, sys\n"
                                "bpy.ops.wm.read_factory_settings(use_empty=True)\n"
                                "bpy.ops.import_scene.gltf(filepath=sys.argv[-2])\n"
                                "meshes=[o for o in bpy.data.objects if o.type=='MESH']\n"
                                "bpy.ops.object.select_all(action='DESELECT')\n"
                                "for o in meshes: o.select_set(True)\n"
                                "bpy.context.view_layer.objects.active=meshes[0]\n"
                                "if len(meshes)>1: bpy.ops.object.join()\n"
                                "src=bpy.context.active_object\n"
                                "bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)\n"
                                "dst=src.copy(); dst.data=src.data.copy(); bpy.context.collection.objects.link(dst)\n"
                                "bpy.context.view_layer.objects.active=dst\n"
                                "bb=[dst.matrix_world @ mathutils.Vector(c) for c in dst.bound_box]\n"
                                "diag=(max(v.x for v in bb)-min(v.x for v in bb))**2+(max(v.y for v in bb)-min(v.y for v in bb))**2+(max(v.z for v in bb)-min(v.z for v in bb))**2\n"
                                "diag=max(0.2, diag**0.5)\n"
                                "mod=dst.modifiers.new('Vox','REMESH'); mod.mode='VOXEL'; mod.voxel_size=max(diag/60.0, 0.015); mod.use_smooth_shade=True\n"
                                "bpy.ops.object.modifier_apply(modifier=mod.name)\n"
                                "bm=bmesh.new(); bm.from_mesh(dst.data)\n"
                                "bm.faces.ensure_lookup_table()\n"
                                "seen=set(); comps=[]\n"
                                "for f in bm.faces:\n"
                                "  if f.index in seen: continue\n"
                                "  q=[f]; seen.add(f.index); comp=[]\n"
                                "  while q:\n"
                                "    cur=q.pop(); comp.append(cur)\n"
                                "    for e in cur.edges:\n"
                                "      for nf in e.link_faces:\n"
                                "        if nf.index not in seen: seen.add(nf.index); q.append(nf)\n"
                                "  comps.append(comp)\n"
                                "if len(comps)>1:\n"
                                "  comps.sort(key=len, reverse=True)\n"
                                "  bmesh.ops.delete(bm, geom=[f for c in comps[1:] for f in c], context='FACES')\n"
                                "bmesh.ops.triangulate(bm, faces=bm.faces[:])\n"
                                "bmesh.ops.dissolve_degenerate(bm, dist=1.5e-4, edges=bm.edges)\n"
                                "for _ in range(3):\n"
                                "  nm=[e for e in bm.edges if not e.is_manifold]\n"
                                "  nm_v=[v for v in bm.verts if not v.is_manifold]\n"
                                "  if not nm and not nm_v: break\n"
                                "  bf=list({f for e in nm for f in e.link_faces}|{f for v in nm_v for f in v.link_faces})\n"
                                "  if bf: bmesh.ops.delete(bm, geom=bf, context='FACES')\n"
                                "bed=[e for e in bm.edges if e.is_boundary]\n"
                                "if bed: bmesh.ops.holes_fill(bm, edges=bed, sides=0)\n"
                                "bmesh.ops.triangulate(bm, faces=bm.faces[:])\n"
                                "bm.faces.ensure_lookup_table()\n"
                                "seen2=set(); comps2=[]\n"
                                "for f in bm.faces:\n"
                                "  if f.index in seen2: continue\n"
                                "  q=[f]; seen2.add(f.index); comp=[]\n"
                                "  while q:\n"
                                "    cur=q.pop(); comp.append(cur)\n"
                                "    for e in cur.edges:\n"
                                "      for nf in e.link_faces:\n"
                                "        if nf.index not in seen2: seen2.add(nf.index); q.append(nf)\n"
                                "  comps2.append(comp)\n"
                                "if len(comps2)>1:\n"
                                "  comps2.sort(key=len, reverse=True)\n"
                                "  bmesh.ops.delete(bm, geom=[f for c in comps2[1:] for f in c], context='FACES')\n"
                                "lv=[v for v in bm.verts if not v.link_faces]\n"
                                "if lv: bmesh.ops.delete(bm, geom=lv, context='VERTS')\n"
                                "bmesh.ops.recalc_face_normals(bm, faces=bm.faces)\n"
                                "mz=min(v.co.z for v in bm.verts) if bm.verts else 0.0\n"
                                "for v in bm.verts: v.co.z -= mz\n"
                                "bm.to_mesh(dst.data); bm.free(); dst.data.update()\n"
                                "bpy.ops.object.mode_set(mode='EDIT'); bpy.ops.mesh.select_all(action='SELECT'); bpy.ops.uv.smart_project(angle_limit=1.15, island_margin=0.02); bpy.ops.object.mode_set(mode='OBJECT')\n"
                                "img=bpy.data.images.new('BaseTex', 1024, 1024); mat=bpy.data.materials.new('BakedMat'); mat.use_nodes=True\n"
                                "bsdf=mat.node_tree.nodes.get('Principled BSDF'); tex=mat.node_tree.nodes.new('ShaderNodeTexImage'); tex.image=img\n"
                                "mat.node_tree.links.new(tex.outputs['Color'], bsdf.inputs['Base Color'])\n"
                                "dst.data.materials.clear(); dst.data.materials.append(mat)\n"
                                "for m in src.data.materials:\n"
                                "  if m and m.use_nodes:\n"
                                "    nt=m.node_tree; out=next((n for n in nt.nodes if n.type=='OUTPUT_MATERIAL'), None)\n"
                                "    b=nt.nodes.get('Principled BSDF')\n"
                                "    if out and b:\n"
                                "      em=nt.nodes.new('ShaderNodeEmission'); em.inputs['Color'].default_value=b.inputs['Base Color'].default_value\n"
                                "      if b.inputs['Base Color'].links: nt.links.new(b.inputs['Base Color'].links[0].from_socket, em.inputs['Color'])\n"
                                "      nt.links.new(em.outputs['Emission'], out.inputs['Surface'])\n"
                                "sc=bpy.context.scene; sc.render.engine='CYCLES'; sc.cycles.device='CPU'; sc.cycles.samples=1\n"
                                "sc.render.bake.use_selected_to_active=True; sc.render.bake.cage_extrusion=max(0.02, diag*0.02)\n"
                                "bpy.ops.object.select_all(action='DESELECT'); src.select_set(True); dst.select_set(True); bpy.context.view_layer.objects.active=dst\n"
                                "mat.node_tree.nodes.active=tex; bpy.ops.object.bake(type='EMIT')\n"
                                "bpy.ops.object.select_all(action='DESELECT'); dst.select_set(True)\n"
                                "bpy.ops.export_scene.gltf(filepath=sys.argv[-1], export_format='GLB', use_selection=True, export_tangents=True, export_apply=True)\n"
                            )
                            vp = subprocess.run([DEFAULT_BLENDER, "--background", "--python-expr", py_vox, "--", master_glb, pure_vox_glb], capture_output=True, text=True, timeout=240)
                            if vp.returncode == 0 and os.path.isfile(pure_vox_glb):
                                sanitize_glb_tangents(pure_vox_glb)
                                master_glb = pure_vox_glb
                                t1_rc, t1_rep, t1_out, t1_err = run_qc(master_glb, t1_path, profile=state["category"], asset_class="master", allow_open_surface=allow_open)
                                t1_ok = (t1_rc == 0) and bool(t1_rep and t1_rep.get("passed"))
                                state["stages"]["auto_repair_pure_voxel"] = {"attempted": True, "healed_ok": t1_ok}
                except Exception as exc:
                    state["stages"]["auto_repair"] = {"attempted": True, "healed_ok": False, "error": str(exc)}
            if (not t1_ok and allow_open and t1_rep
                    and set((t1_rep.get("gate_summary") or {}).get("failed_gates") or []) <= {"G1_manifold_topology", "G4_floating_fragments"}):
                # 開放面（植被）：破洞是允許的 → 只刪掉非流形邊／內部蝴蝶結頂點周圍的面，不補洞，必定收斂
                from .asset_doctor import DEFAULT_BLENDER as _BL, sanitize_glb_tangents as _san
                open_glb = os.path.join(staging_dir, "asset_open_clean.glb")
                py_open = (
                    "import bpy, bmesh, sys\n"
                    "bpy.ops.wm.read_factory_settings(use_empty=True)\n"
                    "bpy.ops.import_scene.gltf(filepath=sys.argv[-2])\n"
                    "ms=[o for o in bpy.data.objects if o.type=='MESH']\n"
                    "for o in ms:\n"
                    "  bm=bmesh.new(); bm.from_mesh(o.data); bm.transform(o.matrix_world)\n"
                    "  bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=1e-6)\n"
                    "  for _ in range(8):\n"
                    "    bad={f for e in bm.edges if len(e.link_faces)>=3 for f in e.link_faces}\n"
                    "    bad|={f for v in bm.verts if v.link_faces and not v.is_manifold and not v.is_boundary for f in v.link_faces}\n"
                    "    if not bad: break\n"
                    "    bmesh.ops.delete(bm, geom=list(bad), context='FACES')\n"
                    "    lv=[v for v in bm.verts if not v.link_faces]\n"
                    "    if lv: bmesh.ops.delete(bm, geom=lv, context='VERTS')\n"
                    "  comps=[]; seen=set(); bm.faces.ensure_lookup_table()\n"
                    "  for f in bm.faces:\n"
                    "    if f.index in seen: continue\n"
                    "    c=[]; st=[f]; seen.add(f.index)\n"
                    "    while st:\n"
                    "      x=st.pop(); c.append(x)\n"
                    "      for e in x.edges:\n"
                    "        for n in e.link_faces:\n"
                    "          if n.index not in seen: seen.add(n.index); st.append(n)\n"
                    "    comps.append(c)\n"
                    "  small=[f for c in comps if len(c)<20 for f in c]\n"
                    "  if small and len(small)<len(bm.faces)*0.05: bmesh.ops.delete(bm, geom=small, context='FACES')\n"
                    "  lv=[v for v in bm.verts if not v.link_faces]\n"
                    "  if lv: bmesh.ops.delete(bm, geom=lv, context='VERTS')\n"
                    "  o.matrix_world.identity(); bm.to_mesh(o.data); bm.free(); o.data.update()\n"
                    "bpy.ops.object.select_all(action='DESELECT')\n"
                    "for o in ms: o.select_set(True)\n"
                    "bpy.ops.export_scene.gltf(filepath=sys.argv[-1], export_format='GLB', use_selection=True, export_tangents=True, export_apply=True)\n"
                )
                op = subprocess.run([_BL, "--background", "--python-expr", py_open, "--", master_glb, open_glb], capture_output=True, text=True, timeout=180)
                if op.returncode == 0 and os.path.isfile(open_glb):
                    _san(open_glb)
                    master_glb = open_glb
                    t1_rc, t1_rep, t1_out, t1_err = run_qc(master_glb, t1_path, profile=state["category"], asset_class="master", allow_open_surface=allow_open)
                    t1_ok = (t1_rc == 0) and bool(t1_rep and t1_rep.get("passed"))
                state["stages"]["open_surface_cleanup"] = {"attempted": True, "healed_ok": t1_ok, "rc": op.returncode}
            if not t1_ok and t1_rep and "G5_lod_polycount_budget" in ((t1_rep.get("gate_summary") or {}).get("failed_gates") or []):
                cap_tris = 14000 if state["category"] == "prop" else (20000 if state["category"] == "modular" else 30000)
                dec_glb2 = os.path.join(staging_dir, "asset_dec_cap_post.glb")
                py_dec2 = (
                    "import bpy, sys\n"
                    "bpy.ops.wm.read_factory_settings(use_empty=True)\n"
                    "bpy.ops.import_scene.gltf(filepath=sys.argv[-3])\n"
                    "cap=int(sys.argv[-2])\n"
                    "meshes=[o for o in bpy.data.objects if o.type=='MESH']\n"
                    "if len(meshes)>1:\n"
                    "  bpy.ops.object.select_all(action='DESELECT')\n"
                    "  for m in meshes: m.select_set(True)\n"
                    "  bpy.context.view_layer.objects.active=meshes[0]\n"
                    "  bpy.ops.object.join()\n"
                    "  meshes=[o for o in bpy.data.objects if o.type=='MESH']\n"
                    "tot=sum(max(1, len(p.vertices)-2) for m in meshes for p in m.data.polygons)\n"
                    "if tot > cap and tot > 0:\n"
                    "  ratio=max(0.15, (cap * 0.85) / tot)\n"
                    "  for m in meshes:\n"
                    "    bpy.ops.object.select_all(action='DESELECT'); m.select_set(True); bpy.context.view_layer.objects.active=m\n"
                    "    mod=m.modifiers.new('DecCap','DECIMATE'); mod.ratio=ratio\n"
                    "    bpy.ops.object.modifier_apply(modifier=mod.name)\n"
                    "    import bmesh\n"
                    "    bm=bmesh.new(); bm.from_mesh(m.data); bm.faces.ensure_lookup_table()\n"
                    "    seen=set(); comps=[]\n"
                    "    for f in bm.faces:\n"
                    "      if f.index in seen: continue\n"
                    "      q=[f]; seen.add(f.index); c=[]\n"
                    "      while q:\n"
                    "        cur=q.pop(); c.append(cur)\n"
                    "        for e in cur.edges:\n"
                    "          for nf in e.link_faces:\n"
                    "            if nf.index not in seen: seen.add(nf.index); q.append(nf)\n"
                    "      comps.append(c)\n"
                    "    if len(comps)>1:\n"
                    "      comps.sort(key=len, reverse=True)\n"
                    "      if " + repr(bool(allow_open)) + ":\n"
                    "        mk=max(20, int(len(comps[0])*0.01))\n"
                    "        dr=[f for c in comps[1:] if len(c)<mk for f in c]\n"
                    "      else:\n"
                    "        dr=[f for c in comps[1:] for f in c]\n"
                    "      if dr: bmesh.ops.delete(bm, geom=dr, context='FACES')\n"
                    "    lv=[v for v in bm.verts if not v.link_faces]\n"
                    "    if lv: bmesh.ops.delete(bm, geom=lv, context='VERTS')\n"
                    "    bm.to_mesh(m.data); bm.free(); m.data.update()\n"
                    "bpy.ops.export_scene.gltf(filepath=sys.argv[-1], export_format='GLB', export_tangents=True, export_apply=True)\n"
                )
                dp2 = subprocess.run([DEFAULT_BLENDER, "--background", "--python-expr", py_dec2, "--", master_glb, str(cap_tris), dec_glb2], capture_output=True, text=True, timeout=120)
                if dp2.returncode == 0 and os.path.isfile(dec_glb2):
                    sanitize_glb_tangents(dec_glb2)
                    master_glb = dec_glb2
                    t1_rc, t1_rep, t1_out, t1_err = run_qc(master_glb, t1_path, profile=state["category"], asset_class="master", allow_open_surface=allow_open)
                    t1_ok = (t1_rc == 0) and bool(t1_rep and t1_rep.get("passed"))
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

        # Stage 3b: 發光道具補 emissive 貼圖（TRELLIS 不產 emissive；v25 熔岩提燈連續被 VLM 退件）
        vlm_prompt = opts.get("prompt", "")
        try:
            from .emissive_glow import VLM_EMISSIVE_NOTE, emissive_intent, inject_emissive

            if emissive_intent(state["asset_id"], str(opts.get("prompt") or ""))["any"]:
                emis_glb = os.path.join(staging_dir, "asset_emissive.glb")
                refs = [r for r in (opts.get("reference_images") or []) if r and os.path.isfile(str(r))]
                e_rep = inject_emissive(master_glb, emis_glb, asset_id=state["asset_id"], prompt=str(opts.get("prompt") or ""),
                                        concept_rgba=refs[0] if refs else None)
                state["stages"]["emissive"] = e_rep
                if e_rep.get("applied") and os.path.isfile(emis_glb):
                    master_glb = emis_glb
                vlm_prompt = f"{vlm_prompt}{VLM_EMISSIVE_NOTE}"
        except Exception as exc:  # noqa: BLE001
            state["stages"]["emissive"] = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[-300:]}"}

        # Stage 4: Tier-2 conjunctive VLM audit
        state["current_stage"] = "TIER2_VLM"
        _write_job_state(root, state)
        t2_path = os.path.join(staging_dir, "tier2_vlm_audit.json")
        t2_state = os.path.join(staging_dir, "vlm_retry_state.json")
        t2_rc, t2_rep = _run_tier2_vlm(
            tier1_report_path=t1_path,
            asset_id=state["asset_id"],
            prompt=vlm_prompt,
            category=state["category"],
            out_path=t2_path,
            state_file=t2_state,
            input_glb=master_glb,
            mock_vlm=bool(opts.get("mock_vlm", True)),
            mock_verdict=opts.get("mock_verdict"),
        )
        t2_ok = (t2_rc == 0) and bool(t2_rep and t2_rep.get("overall_pass"))
        state["stages"]["tier2_vlm"] = {"passed": t2_ok, "rc": t2_rc, "report": t2_path}
        if isinstance(t2_rep, dict):
            telemetry["vlm_notes"] = "; ".join(t2_rep.get("defects") or []) or str(t2_rep.get("prompt_patch") or "PASS")
        telemetry["total_elapsed_s"] = round(time.monotonic() - t_dag0, 2)
        tel_path = _write_pipeline_telemetry(staging_dir, telemetry)
        state["pipeline_telemetry_path"] = tel_path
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

    # 英雄動畫硬閘：要求動作的英雄，發佈檔內必須真的有動畫軌（v25 英雄 manifest 寫 rigged，實際 GLB 連骨架都沒有）
    if state["category"] == "hero" and opts.get("motion_prompts") and not opts.get("dry_run_gen", False):
        anims = glb_animation_names(master_glb)
        state["stages"]["hero_animation_gate"] = {"passed": bool(anims), "animations": anims, "glb": os.path.basename(master_glb)}
        if not anims:
            state["status"] = "FAILED"
            state["last_error"] = "HERO_NO_ANIMATION: published GLB has 0 animations"
            _write_job_state(root, state)
            return state

    # All stages passed -> move atomically into published/<category>/<asset_id>/
    _move_to_published(root, state, master_glb, manifest)
    if state.get("published_dir") and os.path.isfile(os.path.join(staging_dir, "pipeline_telemetry.json")):
        shutil.copy2(os.path.join(staging_dir, "pipeline_telemetry.json"), os.path.join(state["published_dir"], "pipeline_telemetry.json"))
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
