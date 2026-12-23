#!/usr/bin/env python3
"""3D Factory Local Web App (P2-5A-v3).

Security & Stability Contracts:
  - Strictly binds 127.0.0.1 (default port 8790). NEVER binds 0.0.0.0.
  - Serves Three.js 0.187.0 read-only from /mnt/c/ai_tools/app-adapters/vendor at /vendor/.
  - Zero external CDN dependencies.
  - /api/assets/{path} enforces strict realpath containment inside artifacts/.
  - Million-poly WebGL protection: sorts low-poly asset_master.glb assets first for auto-load
    and generates/caches preview_lod.glb (<= 50,000 tris) via headless Blender 4.5 for >100k
    face models (downloads/exports always serve the original file).
  - Supports profiles: personal_unrestricted (default), commercial_clean, research.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import uuid
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.asset_factory.dag_orchestrator import (
    DEFAULT_ARTIFACTS_ROOT,
    MAX_CONCURRENT_HEAVY_STAGES,
    retry_asset_stage,
    run_asset_dag,
    submit_asset_job,
)
from src.asset_factory.generators.dispatcher import (
    ALL_SUPPORTED_ENGINES,
    COMMERCIAL_MESH_ENGINES,
    GeneratorLicenseError,
    VALID_PROFILES,
)
from src.asset_factory.manifest import (
    CATEGORY_PRESETS,
    LicenseComplianceError,
    resolve_category_and_type,
)
from src.asset_factory.spellcast_bridge import (
    import_from_spellcast,
    list_spellcast_exports,
    probe_spellcast_sidecar,
)
from src.mcp_servers.game_server import import_engine_asset

STATIC_DIR = os.path.join(os.path.dirname(os.path.realpath(__file__)), "static")
VENDOR_DIR = os.environ.get("THREE_VENDOR_DIR", "/mnt/c/ai_tools/app-adapters/vendor")
GPU_LEASE_BIN = os.environ.get("GPU_LEASE_BIN", "/home/justin/.local/bin/gpu-lease")
DEFAULT_BLENDER = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")

ARTIFACTS_ROOT = os.path.realpath(os.environ.get("FACTORY_ARTIFACTS_ROOT", DEFAULT_ARTIFACTS_ROOT))
UPLOADS_DIR = os.path.join(ARTIFACTS_ROOT, "uploads")
EXPORTS_DIR = os.path.join(ARTIFACTS_ROOT, "exports")

HIGH_POLY_THRESHOLD = 100_000
PREVIEW_LOD_MAX_TRIS = 50_000
_LOD_LOCK = threading.Lock()


def _safe_slug(value: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_-]+", "_", value.strip()).strip("_")
    return clean[:48] or f"asset_{uuid.uuid4().hex[:6]}"


def _to_asset_url(abs_path: str | None) -> str | None:
    if not abs_path:
        return None
    real = os.path.realpath(abs_path)
    root = os.path.realpath(ARTIFACTS_ROOT)
    if real.startswith(root + os.sep) and os.path.isfile(real):
        rel = os.path.relpath(real, root).replace(os.sep, "/")
        return f"/api/assets/{rel}"
    return None


def _read_json_if_exists(path: str) -> dict[str, Any] | None:
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _generate_preview_lod_glb(src_glb: str, dst_glb: str, max_tris: int = PREVIEW_LOD_MAX_TRIS) -> bool:
    """Create a cached <= max_tris preview GLB via headless Blender 4.5 (never modifies src_glb)."""
    if not os.path.isfile(DEFAULT_BLENDER) or not os.path.isfile(src_glb):
        return False
    with _LOD_LOCK:
        if os.path.isfile(dst_glb) and os.path.getmtime(dst_glb) >= os.path.getmtime(src_glb):
            return True
        script = f"""
import bpy
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath={src_glb!r})
meshes = [o for o in bpy.data.objects if o.type == "MESH"]
total = sum(len(o.data.polygons) for o in meshes)
if total > {int(max_tris)}:
    ratio = max(0.01, min(1.0, float({int(max_tris)}) / float(total)))
    for o in meshes:
        if len(o.data.polygons) > 100:
            mod = o.modifiers.new(name="PreviewDecimate", type="DECIMATE")
            mod.decimate_type = "COLLAPSE"
            mod.ratio = ratio
            bpy.context.view_layer.objects.active = o
            bpy.ops.object.modifier_apply(modifier=mod.name)
bpy.ops.export_scene.gltf(
    filepath={dst_glb!r},
    export_format="GLB",
    export_apply=True,
    export_draco_mesh_compression_enable=False,
)
"""
        proc = subprocess.run(
            [DEFAULT_BLENDER, "--background", "--factory-startup", "--python-exit-code", "1", "--python-expr", script],
            capture_output=True,
            text=True,
            timeout=180,
        )
        return proc.returncode == 0 and os.path.isfile(dst_glb)


def _summarize_tier1(rep: dict[str, Any] | None) -> dict[str, Any] | None:
    if not rep:
        return None
    metrics = rep.get("metrics") or {}
    return {
        "passed": bool(rep.get("passed")),
        "total_tris": metrics.get("total_tris"),
        "disconnected_shells": metrics.get("disconnected_shells"),
        "min_z": metrics.get("min_z"),
        "dimensions_m": metrics.get("dimensions_m"),
        "fail_reasons": rep.get("fail_reasons") or [],
        "warnings": rep.get("warnings") or [],
        "gates": [
            {"id": g.get("id"), "status": g.get("status"), "name": g.get("name")}
            for g in (rep.get("gates") or [])
        ],
    }


def _summarize_tier2(rep: dict[str, Any] | None) -> dict[str, Any] | None:
    if not rep:
        return None
    return {
        "overall_pass": bool(rep.get("overall_pass")),
        "model": rep.get("model"),
        "verdict": rep.get("verdict") or {},
        "enforcement": rep.get("enforcement") or {},
        "retry_action": rep.get("retry_action"),
    }


def _enrich_record(state: dict[str, Any], base_dir: str) -> dict[str, Any]:
    out = dict(state)
    master_glb = os.path.join(base_dir, "asset_master.glb")
    preview_lod_glb = os.path.join(base_dir, "preview_lod.glb")
    parts_glb = os.path.join(base_dir, "parts_scene.glb")
    raw_glb = os.path.join(base_dir, "generated_raw.glb")
    parts_raw_glb = os.path.join(base_dir, "asset_parts_raw.glb")
    sheet_jpg = os.path.join(base_dir, "qc_sheet.jpg")

    t1 = _summarize_tier1(_read_json_if_exists(os.path.join(base_dir, "tier1_qc_report.json")))
    t2 = _summarize_tier2(_read_json_if_exists(os.path.join(base_dir, "tier2_vlm_audit.json")))
    out["tier1_summary"] = t1
    out["tier2_summary"] = t2

    est_tris = (t1 or {}).get("total_tris") or (out.get("engine_stats") or {}).get("shape_faces") or 0
    has_master = os.path.isfile(master_glb)
    orig_file = next(
        (p for p in (master_glb, parts_glb, parts_raw_glb, raw_glb) if os.path.isfile(p)),
        None,
    )
    is_high_poly = (not has_master) and (int(est_tris) > HIGH_POLY_THRESHOLD)

    preview_is_lod = False
    preview_note = ""
    if has_master:
        preview_url = _to_asset_url(master_glb)
        preview_name = os.path.basename(master_glb)
    elif is_high_poly and orig_file:
        preview_is_lod = True
        preview_note = "預覽模式（已降面至 50k，下載仍為原檔）"
        if os.path.isfile(preview_lod_glb):
            preview_url = _to_asset_url(preview_lod_glb)
        else:
            preview_url = f"/api/jobs/{out.get('job_id')}/preview_glb"
        preview_name = "preview_lod.glb"
    elif orig_file:
        preview_url = _to_asset_url(orig_file)
        preview_name = os.path.basename(orig_file)
    else:
        preview_url = None
        preview_name = None

    out["has_master_glb"] = has_master
    out["estimated_tris"] = int(est_tris)
    out["is_high_poly"] = is_high_poly
    out["preview_is_lod"] = preview_is_lod
    out["preview_note"] = preview_note
    out["preview_glb_url"] = preview_url
    out["preview_glb_name"] = preview_name
    out["original_glb_name"] = os.path.basename(orig_file) if orig_file else None
    out["download_glb_url"] = _to_asset_url(orig_file)
    out["qc_sheet_url"] = _to_asset_url(sheet_jpg)
    preview_mp4 = os.path.join(base_dir, "preview.mp4")
    out["preview_video_url"] = _to_asset_url(preview_mp4)

    variants: list[dict[str, str]] = []
    for p in (master_glb, preview_lod_glb, parts_glb, parts_raw_glb, raw_glb):
        url = _to_asset_url(p)
        if url:
            variants.append({"name": os.path.basename(p), "url": url})
    out["glb_variants"] = variants
    return out


def _collect_all_jobs() -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    published_asset_ids: set[str] = set()

    # 1. Published assets
    pub_root = os.path.join(ARTIFACTS_ROOT, "published")
    if os.path.isdir(pub_root):
        for cat in sorted(os.listdir(pub_root)):
            cat_dir = os.path.join(pub_root, cat)
            if not os.path.isdir(cat_dir):
                continue
            for asset_id in sorted(os.listdir(cat_dir)):
                adir = os.path.join(cat_dir, asset_id)
                if not os.path.isdir(adir):
                    continue
                st = _read_json_if_exists(os.path.join(adir, "job_state.json"))
                if st:
                    jid = st.get("job_id") or asset_id
                    aid = st.get("asset_id") or asset_id
                    # Assets physically inside artifacts/published/ are definitively PUBLISHED
                    # (handles jobs written before _move_to_published synced pub_dir/job_state.json).
                    st["status"] = "PUBLISHED"
                    st["published_dir"] = adir
                    seen_ids.add(jid)
                    published_asset_ids.add(aid)
                    records.append(_enrich_record(st, adir))
                else:
                    pc_stats = _read_json_if_exists(os.path.join(adir, "engine_stats_pc.json"))
                    synth = {
                        "job_id": asset_id,
                        "asset_id": asset_id,
                        "category": cat,
                        "profile": "personal_unrestricted",
                        "status": "PUBLISHED",
                        "current_stage": "PUBLISHED",
                        "published_dir": adir,
                        "retry_count": 0,
                        "max_retries": 3,
                        "updated_at": "",
                        "engine_stats": pc_stats,
                    }
                    seen_ids.add(asset_id)
                    published_asset_ids.add(asset_id)
                    records.append(_enrich_record(synth, adir))

    # 2. Staged / running / failed / queued jobs (skip stale duplicates of already-published assets)
    stg_root = os.path.join(ARTIFACTS_ROOT, "staging")
    if os.path.isdir(stg_root):
        for jid in sorted(os.listdir(stg_root), reverse=True):
            if jid in seen_ids:
                continue
            sdir = os.path.join(stg_root, jid)
            st = _read_json_if_exists(os.path.join(sdir, "job_state.json"))
            if not st:
                continue
            aid = st.get("asset_id")
            if aid and aid in published_asset_ids and st.get("status") in ("RUNNING", "QUEUED", "PUBLISHED"):
                continue
            seen_ids.add(jid)
            records.append(_enrich_record(st, sdir))

    # 3. Quarantine entries
    q_root = os.path.join(ARTIFACTS_ROOT, "quarantine")
    if os.path.isdir(q_root):
        for asset_id in sorted(os.listdir(q_root)):
            qdir = os.path.join(q_root, asset_id)
            if not os.path.isdir(qdir):
                continue
            st = _read_json_if_exists(os.path.join(qdir, "job_state.json"))
            if st and st.get("job_id") not in seen_ids:
                seen_ids.add(st["job_id"])
                records.append(_enrich_record(st, qdir))

    # Sort: PUBLISHED with low-poly asset_master.glb FIRST (never auto-load >100k raw mesh!)
    def _rank(r: dict[str, Any]) -> tuple[int, int, str]:
        s = r.get("status")
        if s == "PUBLISHED":
            return (0, 0 if r.get("has_master_glb") else 1, r.get("asset_id") or "")
        if s in ("RUNNING", "QUEUED"):
            return (1, 0, r.get("updated_at") or "")
        return (2, 0, r.get("updated_at") or "")

    records.sort(key=_rank)
    return records


def _gpu_lease_summary() -> dict[str, Any]:
    if not os.path.isfile(GPU_LEASE_BIN):
        return {"available": False, "summary": "gpu-lease binary not found"}
    try:
        proc = subprocess.run([GPU_LEASE_BIN, "status"], capture_output=True, text=True, timeout=5)
        return {
            "available": proc.returncode == 0,
            "summary": (proc.stdout or proc.stderr).strip()[:1000],
        }
    except Exception as exc:
        return {"available": False, "summary": f"error: {exc}"}


class ExportRequest(BaseModel):
    engine: str = "godot"
    variant: str | None = None


class SpellcastImportRequest(BaseModel):
    rel_path: str
    asset_id: str = ""
    category: str = "prop"
    profile: str = "personal_unrestricted"
    enable_rigging: bool = False
    run_retopo_bake: bool = True
    target_tris: int = 4000
    tex_size: int = 1024
    mock_vlm: bool = True
    sync: bool = False


def create_app() -> FastAPI:
    app = FastAPI(title="3D Factory Local Studio", version="1.2.1")

    @app.middleware("http")
    async def no_cache_static(request: Any, call_next: Any) -> Any:
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    if os.path.isdir(VENDOR_DIR):
        app.mount("/vendor", StaticFiles(directory=VENDOR_DIR), name="vendor")
    if os.path.isdir(STATIC_DIR):
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(os.path.join(STATIC_DIR, "index.html"))

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "bind": "127.0.0.1",
            "max_concurrent_heavy_stages": MAX_CONCURRENT_HEAVY_STAGES,
            "vendor_mounted": os.path.isdir(VENDOR_DIR),
            "profiles": list(VALID_PROFILES),
            "default_profile": "personal_unrestricted",
            "category_presets": list(CATEGORY_PRESETS),
            "commercial_engines": sorted(COMMERCIAL_MESH_ENGINES),
            "engines": sorted(ALL_SUPPORTED_ENGINES) + ["skintokens"],
            "high_poly_threshold": HIGH_POLY_THRESHOLD,
            "preview_lod_max_tris": PREVIEW_LOD_MAX_TRIS,
            "spellcast_sidecar": probe_spellcast_sidecar(),
            "gpu_lease": _gpu_lease_summary(),
        }

    @app.get("/api/rag/search")
    def rag_search(
        q: str = "",
        category: str = "",
        max_tris: int | None = None,
        rigged_only: bool = False,
        top_k: int = 5,
    ) -> dict[str, Any]:
        query = (q or "").strip()
        if not query:
            raise HTTPException(status_code=400, detail="Query parameter 'q' is required")
        canonical_cat = resolve_category_and_type(category)[0] if (category or "").strip() else None
        from src.asset_factory.asset_rag import search_3d_assets

        return search_3d_assets(
            query=query,
            category=canonical_cat,
            max_tris=max_tris,
            rigged_only=bool(rigged_only),
            top_k=max(1, min(int(top_k or 5), 20)),
        )

    @app.get("/api/jobs")
    def list_jobs() -> dict[str, Any]:
        jobs = _collect_all_jobs()
        return {"count": len(jobs), "jobs": jobs}

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str) -> dict[str, Any]:
        for rec in _collect_all_jobs():
            if rec.get("job_id") == job_id or rec.get("asset_id") == job_id:
                return rec
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")

    @app.get("/api/jobs/{job_id}/preview_glb")
    def get_preview_glb(job_id: str) -> FileResponse:
        rec = None
        for item in _collect_all_jobs():
            if item.get("job_id") == job_id or item.get("asset_id") == job_id:
                rec = item
                break
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        base_dir = rec.get("published_dir") or rec.get("staging_dir")
        if not base_dir or not os.path.isdir(base_dir):
            raise HTTPException(status_code=404, detail="Artifact directory missing")

        master_glb = os.path.join(base_dir, "asset_master.glb")
        if os.path.isfile(master_glb):
            return FileResponse(master_glb, media_type="model/gltf-binary")

        orig_name = rec.get("original_glb_name")
        if not orig_name:
            raise HTTPException(status_code=404, detail="No GLB available for preview")
        src_glb = os.path.join(base_dir, orig_name)
        if not os.path.isfile(src_glb):
            raise HTTPException(status_code=404, detail=f"Source GLB missing: {orig_name}")

        if rec.get("is_high_poly"):
            lod_glb = os.path.join(base_dir, "preview_lod.glb")
            if os.path.isfile(lod_glb) or _generate_preview_lod_glb(src_glb, lod_glb, PREVIEW_LOD_MAX_TRIS):
                return FileResponse(lod_glb, media_type="model/gltf-binary")
            raise HTTPException(status_code=500, detail="Failed to build preview_lod.glb cache")

        return FileResponse(src_glb, media_type="model/gltf-binary")

    @app.post("/api/jobs", status_code=202)
    async def create_job(
        asset_id: str = Form(""),
        prompt: str = Form(""),
        category: str = Form("prop"),
        custom_type: str = Form(""),
        profile: str = Form("personal_unrestricted"),
        mesh_engine: str = Form(""),
        part_split: bool = Form(False),
        enable_rigging: bool = Form(False),
        motion_prompt: str = Form(""),
        mock_vlm: bool = Form(False),
        dry_run_gen: bool = Form(False),
        target_tris: int = Form(4000),
        tex_size: int = Form(1024),
        ref_front: UploadFile | None = File(default=None),
        ref_back: UploadFile | None = File(default=None),
        ref_left: UploadFile | None = File(default=None),
        ref_right: UploadFile | None = File(default=None),
        reference_images: list[UploadFile] = File(default=[]),
    ) -> JSONResponse:
        canonical_category, asset_type = resolve_category_and_type(category, custom_type)

        slug = _safe_slug(asset_id or prompt[:24] or "asset")
        saved_refs: list[str] = []
        reference_views: dict[str, str] = {}
        upload_sub: str | None = None

        async def _save_upload(uf: UploadFile, target_stem: str) -> str | None:
            nonlocal upload_sub
            if not uf or not uf.filename:
                return None
            ext = os.path.splitext(uf.filename)[1].lower() or ".png"
            if ext not in (".png", ".jpg", ".jpeg", ".webp"):
                raise HTTPException(status_code=400, detail=f"Unsupported image extension: {ext}")
            content = await uf.read()
            if not content:
                return None
            if upload_sub is None:
                upload_sub = os.path.join(UPLOADS_DIR, f"{slug}_{uuid.uuid4().hex[:6]}")
                os.makedirs(upload_sub, exist_ok=True)
            dst = os.path.join(upload_sub, f"{target_stem}{ext}")
            with open(dst, "wb") as f:
                f.write(content)
            return dst

        for view_name, uf in (
            ("front", ref_front),
            ("back", ref_back),
            ("left", ref_left),
            ("right", ref_right),
        ):
            if uf is not None:
                saved = await _save_upload(uf, view_name)
                if saved:
                    saved_refs.append(saved)
                    reference_views[view_name] = saved

        if reference_images:
            for idx, uf in enumerate(reference_images):
                saved = await _save_upload(uf, f"ref_{idx}")
                if saved:
                    saved_refs.append(saved)

        try:
            state = submit_asset_job(
                asset_id=slug,
                category=canonical_category,
                profile=profile,
                prompt=prompt.strip(),
                reference_images=saved_refs or None,
                mesh_engine=mesh_engine.strip() or None,
                part_split=bool(part_split),
                enable_rigging=bool(enable_rigging),
                motion_prompts=[motion_prompt.strip()] if motion_prompt and motion_prompt.strip() else None,
                target_tris=int(target_tris),
                tex_size=int(tex_size),
                cpu_fallback=True,
                mock_vlm=bool(mock_vlm),
                dry_run_gen=bool(dry_run_gen),
                artifacts_root=ARTIFACTS_ROOT,
                auto_run=False,
            )
            state["asset_type"] = asset_type
            if reference_views:
                state["reference_views"] = list(reference_views.keys())
            st_dir = state.get("staging_dir")
            if st_dir and os.path.isdir(st_dir):
                with open(os.path.join(st_dir, "job_state.json"), "w", encoding="utf-8") as f:
                    json.dump(state, f, indent=2, ensure_ascii=False)
        except (GeneratorLicenseError, LicenseComplianceError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        job_id = state["job_id"]
        if dry_run_gen:
            state = run_asset_dag(job_id, artifacts_root=ARTIFACTS_ROOT)
        else:
            t = threading.Thread(
                target=run_asset_dag,
                kwargs={"job_id": job_id, "artifacts_root": ARTIFACTS_ROOT},
                daemon=True,
            )
            t.start()

        return JSONResponse(status_code=202, content=state)

    @app.post("/api/jobs/{job_id}/retry")
    def retry_job(job_id: str, stage: str = "tier2_vlm", force_fail: bool = False) -> dict[str, Any]:
        try:
            state = retry_asset_stage(
                job_id,
                stage=stage,
                artifacts_root=ARTIFACTS_ROOT,
                force_fail=bool(force_fail),
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        return state

    @app.post("/api/jobs/{job_id}/animate", status_code=202)
    def animate_job(job_id: str, payload: dict[str, Any]) -> JSONResponse:
        rec = None
        for item in _collect_all_jobs():
            if item.get("job_id") == job_id or item.get("asset_id") == job_id:
                rec = item
                break
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        motion_prompt = str(payload.get("motion_prompt") or "").strip()
        if not motion_prompt:
            raise HTTPException(status_code=400, detail="motion_prompt is required")
        dry_run = bool(payload.get("dry_run", False))
        base_dir = rec.get("published_dir") or rec.get("staging_dir")
        if not base_dir or not os.path.isdir(base_dir):
            raise HTTPException(status_code=400, detail="Job has no artifact directory")
        src_glb = os.path.join(base_dir, rec.get("original_glb_name") or "asset_master.glb")
        if not os.path.isfile(src_glb):
            raise HTTPException(status_code=404, detail=f"Base GLB not found: {src_glb}")

        from src.asset_factory.generators.motion_adapter import generate_and_retarget_motion

        res = generate_and_retarget_motion(
            asset_id=rec.get("asset_id") or job_id,
            char_glb=src_glb,
            motion_prompt=motion_prompt,
            out_glb=src_glb,
            retarget=not dry_run,
            dry_run=dry_run,
        )
        return JSONResponse(status_code=200 if dry_run else 202, content=res)

    @app.post("/api/jobs/{job_id}/face_vrm")
    def face_vrm_job(job_id: str) -> dict[str, Any]:
        rec = None
        for item in _collect_all_jobs():
            if item.get("job_id") == job_id or item.get("asset_id") == job_id:
                rec = item
                break
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        base_dir = rec.get("published_dir") or rec.get("staging_dir")
        if not base_dir or not os.path.isdir(base_dir):
            raise HTTPException(status_code=400, detail="Job has no artifact directory")
        src_glb = os.path.join(base_dir, rec.get("original_glb_name") or "asset_master.glb")
        if not os.path.isfile(src_glb):
            raise HTTPException(status_code=404, detail=f"Base GLB not found: {src_glb}")

        from src.asset_factory.face_vrm_pipeline import run_face_vrm_pipeline

        res = run_face_vrm_pipeline(src_glb, base_dir, asset_id=rec.get("asset_id") or job_id)
        return {
            **res,
            "arkit52_glb_url": _to_asset_url(res.get("arkit52_glb")),
            "vrm_url": _to_asset_url(res.get("vrm_path")),
            "expression_sheet_url": _to_asset_url(res.get("expression_sheet_path")),
        }

    @app.post("/api/jobs/{job_id}/mocap", status_code=202)
    async def mocap_job(
        job_id: str,
        clip_name: str = Form("mocap_clip"),
        dry_run: bool = Form(False),
        video: UploadFile | None = File(default=None),
    ) -> JSONResponse:
        rec = None
        for item in _collect_all_jobs():
            if item.get("job_id") == job_id or item.get("asset_id") == job_id:
                rec = item
                break
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        base_dir = rec.get("published_dir") or rec.get("staging_dir")
        if not base_dir or not os.path.isdir(base_dir):
            raise HTTPException(status_code=400, detail="Job has no artifact directory")
        src_glb = os.path.join(base_dir, rec.get("original_glb_name") or "asset_master.glb")
        if not os.path.isfile(src_glb):
            raise HTTPException(status_code=404, detail=f"Base GLB not found: {src_glb}")
        if video is None or not video.filename:
            raise HTTPException(status_code=400, detail="video file is required")

        ext = os.path.splitext(video.filename)[1].lower() or ".mp4"
        if ext not in (".mp4", ".mov", ".webm", ".mkv", ".avi"):
            raise HTTPException(status_code=400, detail=f"Unsupported video extension: {ext}")
        mocap_up_dir = os.path.join(UPLOADS_DIR, "mocap")
        os.makedirs(mocap_up_dir, exist_ok=True)
        dst_video = os.path.join(mocap_up_dir, f"{_safe_slug(rec.get('asset_id') or job_id)}_{uuid.uuid4().hex[:6]}{ext}")
        with open(dst_video, "wb") as f:
            f.write(await video.read())

        from src.asset_factory.generators.video_mocap_adapter import extract_video_mocap

        res = extract_video_mocap(
            asset_id=rec.get("asset_id") or job_id,
            char_glb=src_glb,
            video_path=dst_video,
            out_glb=src_glb,
            clip_name=clip_name,
            dry_run=bool(dry_run),
        )
        return JSONResponse(status_code=200 if dry_run else 202, content=res)

    @app.post("/api/jobs/{job_id}/variant")
    def variant_job(job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        rec = next((j for j in _collect_all_jobs() if j.get("job_id") == job_id or j.get("asset_id") == job_id), None)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        base_dir = rec.get("published_dir") or rec.get("staging_dir")
        if not base_dir or not os.path.isdir(base_dir):
            raise HTTPException(status_code=400, detail="Job has no artifact directory")
        src_glb = os.path.join(base_dir, rec.get("original_glb_name") or "asset_master.glb")
        if not os.path.isfile(src_glb):
            raise HTTPException(status_code=404, detail=f"Base GLB not found: {src_glb}")
        style = str(payload.get("variant") or payload.get("style") or "snow").strip()
        out_glb = os.path.join(base_dir, f"variant_{style}.glb")
        compare_jpg = os.path.join(base_dir, f"variant_{style}_preview.jpg")
        from src.asset_factory.variant_and_socket import build_material_variant

        try:
            res = build_material_variant(src_glb, out_glb, variant=style, compare_jpg=compare_jpg)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {**res, "out_glb_url": _to_asset_url(out_glb), "compare_jpg_url": _to_asset_url(compare_jpg)}

    @app.post("/api/jobs/{job_id}/destructible")
    def destructible_job(job_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        rec = next((j for j in _collect_all_jobs() if j.get("job_id") == job_id or j.get("asset_id") == job_id), None)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        base_dir = rec.get("published_dir") or rec.get("staging_dir")
        if not base_dir or not os.path.isdir(base_dir):
            raise HTTPException(status_code=400, detail="Job has no artifact directory")
        src_glb = os.path.join(base_dir, rec.get("original_glb_name") or "asset_master.glb")
        if not os.path.isfile(src_glb):
            raise HTTPException(status_code=404, detail=f"Base GLB not found: {src_glb}")
        pieces = int((payload or {}).get("pieces", 8))
        out_dir = os.path.join(base_dir, "destructible")
        from src.asset_factory.physics_variants import generate_destructible_pair

        res = generate_destructible_pair(src_glb, out_dir, pieces=pieces)
        return {
            **res,
            "intact_url": _to_asset_url(res.get("intact_glb")),
            "fractured_url": _to_asset_url(res.get("fractured_glb")),
        }

    @app.post("/api/jobs/{job_id}/export_3dprint")
    def export_3dprint_job(job_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        rec = next((j for j in _collect_all_jobs() if j.get("job_id") == job_id or j.get("asset_id") == job_id), None)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        base_dir = rec.get("published_dir") or rec.get("staging_dir")
        if not base_dir or not os.path.isdir(base_dir):
            raise HTTPException(status_code=400, detail="Job has no artifact directory")
        src_glb = os.path.join(base_dir, rec.get("original_glb_name") or "asset_master.glb")
        if not os.path.isfile(src_glb):
            raise HTTPException(status_code=404, detail=f"Base GLB not found: {src_glb}")
        height_mm = float((payload or {}).get("height_mm", 120.0))
        slug = _safe_slug(rec.get("asset_id") or job_id)
        out_stl = os.path.join(base_dir, f"{slug}_{int(round(height_mm))}mm.stl")
        from src.asset_factory.export_presets import export_3d_print

        res = export_3d_print(src_glb, out_stl, target_height_mm=height_mm)
        return {**res, "stl_url": _to_asset_url(out_stl)}

    @app.get("/api/jobs/{job_id}/diagnose")
    def diagnose_job(job_id: str, use_llm: bool = False) -> dict[str, Any]:
        rec = next((j for j in _collect_all_jobs() if j.get("job_id") == job_id or j.get("asset_id") == job_id), None)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        base_dir = rec.get("published_dir") or rec.get("staging_dir")
        if not base_dir or not os.path.isdir(base_dir):
            raise HTTPException(status_code=400, detail="Job has no artifact directory")
        from src.asset_factory.asset_doctor import diagnose_asset

        return diagnose_asset(base_dir, use_llm=bool(use_llm))

    @app.post("/api/jobs/{job_id}/auto_repair")
    def auto_repair_job(job_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        rec = next((j for j in _collect_all_jobs() if j.get("job_id") == job_id or j.get("asset_id") == job_id), None)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        base_dir = rec.get("published_dir") or rec.get("staging_dir")
        if not base_dir or not os.path.isdir(base_dir):
            raise HTTPException(status_code=400, detail="Job has no artifact directory")
        src_glb = os.path.join(base_dir, rec.get("original_glb_name") or "asset_master.glb")
        if not os.path.isfile(src_glb):
            raise HTTPException(status_code=404, detail=f"Base GLB not found: {src_glb}")
        from src.asset_factory.asset_doctor import auto_repair_asset
        from src.asset_factory.qc_cli import run_qc

        repaired_glb = os.path.join(base_dir, "asset_repaired.glb")
        actions = (payload or {}).get("actions")
        rep = auto_repair_asset(src_glb, repaired_glb, actions=actions)
        qc_rc, qc_rep, _, _ = run_qc(repaired_glb, os.path.join(base_dir, "tier1_qc_repaired.json"), profile=rec.get("category") or "prop")
        return {
            **rep,
            "repaired_glb_url": _to_asset_url(repaired_glb),
            "tier1_passed": bool(qc_rc == 0 and qc_rep and qc_rep.get("passed")),
            "tier1_failed_gates": (qc_rep.get("gate_summary") or {}).get("failed_gates") if qc_rep else None,
        }

    @app.get("/api/jobs/{job_id}/rig_studio")
    def rig_studio_job(job_id: str) -> dict[str, Any]:
        rec = next((j for j in _collect_all_jobs() if j.get("job_id") == job_id or j.get("asset_id") == job_id), None)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        base_dir = rec.get("published_dir") or rec.get("staging_dir")
        if not base_dir or not os.path.isdir(base_dir):
            raise HTTPException(status_code=400, detail="Job has no artifact directory")
        src_glb = os.path.join(base_dir, rec.get("original_glb_name") or "asset_master.glb")
        if not os.path.isfile(src_glb):
            raise HTTPException(status_code=404, detail=f"Base GLB not found: {src_glb}")
        from src.asset_factory.rig_motion_studio import inspect_rig_and_motions

        return inspect_rig_and_motions(src_glb)

    @app.post("/api/jobs/{job_id}/motion_edit")
    def motion_edit_job(job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        rec = next((j for j in _collect_all_jobs() if j.get("job_id") == job_id or j.get("asset_id") == job_id), None)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        base_dir = rec.get("published_dir") or rec.get("staging_dir")
        if not base_dir or not os.path.isdir(base_dir):
            raise HTTPException(status_code=400, detail="Job has no artifact directory")
        src_glb = os.path.join(base_dir, rec.get("original_glb_name") or "asset_master.glb")
        if not os.path.isfile(src_glb):
            raise HTTPException(status_code=404, detail=f"Base GLB not found: {src_glb}")
        from src.asset_factory.rig_motion_studio import edit_or_add_motion

        res = edit_or_add_motion(
            src_glb,
            src_glb,
            asset_id=rec.get("asset_id") or job_id,
            motion_prompt=str(payload.get("motion_prompt") or ""),
            clip_name=str(payload.get("clip_name") or ""),
            speed_scale=float(payload.get("speed_scale", 1.0)),
            arm_spread_deg=float(payload.get("arm_spread_deg", 0.0)),
            mirror_lr=bool(payload.get("mirror_lr", False)),
            clean_foot_sliding=bool(payload.get("clean_foot_sliding", True)),
            loop_blend_frames=int(payload.get("loop_blend_frames", 6)),
            render_video=bool(payload.get("render_video", True)),
        )
        return {**res, "preview_mp4_url": _to_asset_url(res.get("preview_mp4"))}

    @app.post("/api/jobs/{job_id}/export")
    def export_job(job_id: str, req: ExportRequest) -> dict[str, Any]:
        rec = None
        for item in _collect_all_jobs():
            if item.get("job_id") == job_id or item.get("asset_id") == job_id:
                rec = item
                break
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")

        base_dir = rec.get("published_dir") or rec.get("staging_dir")
        if not base_dir or not os.path.isdir(base_dir):
            raise HTTPException(status_code=400, detail="Job has no artifact directory")

        chosen_name = req.variant or rec.get("original_glb_name") or rec.get("preview_glb_name")
        if not chosen_name or os.sep in chosen_name or ".." in chosen_name:
            raise HTTPException(status_code=400, detail="No exportable GLB variant found")
        src_glb = os.path.join(base_dir, chosen_name)
        if not os.path.isfile(src_glb):
            raise HTTPException(status_code=404, detail=f"Variant not found: {chosen_name}")

        dest_dir = os.path.join(EXPORTS_DIR, req.engine.lower().strip(), _safe_slug(rec.get("asset_id") or job_id))
        try:
            result = import_engine_asset(asset_path=src_glb, engine=req.engine, dest_dir=dest_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return result

    @app.post("/api/kits", status_code=202)
    def submit_kit(payload: dict[str, Any]) -> JSONResponse:
        theme = str(payload.get("theme") or "").strip()
        if not theme and not payload.get("items"):
            raise HTTPException(status_code=400, detail="theme or items is required")
        from src.asset_factory.kit_generator import expand_theme_to_kit_manifest, run_theme_kit_batch

        km = expand_theme_to_kit_manifest(
            theme=theme or "custom kit",
            kit_name=str(payload.get("kit_name") or ""),
            items=payload.get("items"),
            use_llm=bool(payload.get("use_llm", False)),
            profile=str(payload.get("profile") or "personal_unrestricted"),
        )
        res = run_theme_kit_batch(
            km,
            dry_run=bool(payload.get("dry_run", True)),
            mock_vlm=bool(payload.get("mock_vlm", True)),
            artifacts_root=ARTIFACTS_ROOT,
        )
        return JSONResponse(status_code=202, content=res)

    @app.get("/api/spellcast/exports")
    def spellcast_exports() -> dict[str, Any]:
        return list_spellcast_exports()

    @app.post("/api/spellcast/import", status_code=202)
    def spellcast_import(req: SpellcastImportRequest) -> JSONResponse:
        canonical_category, _asset_type = resolve_category_and_type(req.category)
        try:
            state = import_from_spellcast(
                req.rel_path,
                asset_id=req.asset_id,
                category=canonical_category,
                profile=req.profile,
                enable_rigging=req.enable_rigging,
                run_retopo_bake=req.run_retopo_bake,
                target_tris=req.target_tris,
                tex_size=req.tex_size,
                mock_vlm=req.mock_vlm,
                artifacts_root=ARTIFACTS_ROOT,
                auto_run=bool(req.sync),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except (GeneratorLicenseError, LicenseComplianceError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        if not req.sync:
            t = threading.Thread(
                target=run_asset_dag,
                kwargs={"job_id": state["job_id"], "artifacts_root": ARTIFACTS_ROOT},
                daemon=True,
            )
            t.start()
        return JSONResponse(status_code=202, content=state)

    @app.get("/api/assets/{asset_path:path}")
    def serve_asset(asset_path: str) -> FileResponse:
        if "\x00" in asset_path or asset_path.startswith("/") or ".." in asset_path.split("/"):
            raise HTTPException(status_code=403, detail="Path traversal forbidden")
        root = os.path.realpath(ARTIFACTS_ROOT)
        candidate = os.path.realpath(os.path.join(root, asset_path))
        if not candidate.startswith(root + os.sep):
            raise HTTPException(status_code=403, detail="Access outside artifacts root forbidden")
        if not os.path.isfile(candidate):
            raise HTTPException(status_code=404, detail="Asset not found")
        return FileResponse(candidate)

    @app.get("/api/worlds")
    def list_worlds() -> JSONResponse:
        worlds_root = os.path.join(ARTIFACTS_ROOT, "worlds")
        items = []
        if os.path.isdir(worlds_root):
            for wid in sorted(os.listdir(worlds_root)):
                wdir = os.path.join(worlds_root, wid)
                cert_p = os.path.join(wdir, "world_gate_certificate.json")
                bp_p = os.path.join(wdir, "world_blueprint.json")
                if os.path.isfile(bp_p):
                    cert = {}
                    if os.path.isfile(cert_p):
                        with open(cert_p, "r", encoding="utf-8") as f:
                            cert = json.load(f)
                    items.append(
                        {
                            "world_id": wid,
                            "passed": cert.get("passed"),
                            "witness_url": f"/api/assets/worlds/{wid}/witness/index.html",
                            "threejs_url": f"/api/assets/worlds/{wid}/threejs_app/index.html",
                        }
                    )
        return JSONResponse({"ok": True, "worlds": items})

    @app.get("/api/worlds/{world_id}")
    def get_world(world_id: str) -> JSONResponse:
        if "/" in world_id or ".." in world_id:
            raise HTTPException(status_code=400, detail="invalid world_id")
        wdir = os.path.join(ARTIFACTS_ROOT, "worlds", world_id)
        bp_p = os.path.join(wdir, "world_blueprint.json")
        if not os.path.isfile(bp_p):
            raise HTTPException(status_code=404, detail="World not found")
        with open(bp_p, "r", encoding="utf-8") as f:
            bp = json.load(f)
        cert_p = os.path.join(wdir, "world_gate_certificate.json")
        cert = json.load(open(cert_p, "r", encoding="utf-8")) if os.path.isfile(cert_p) else None
        return JSONResponse(
            {
                "ok": True,
                "world_id": world_id,
                "blueprint": bp,
                "certificate": cert,
                "witness_url": f"/api/assets/worlds/{world_id}/witness/index.html",
                "threejs_url": f"/api/assets/worlds/{world_id}/threejs_app/index.html",
            }
        )

    @app.post("/api/worlds", status_code=202)
    def create_world(payload: dict[str, Any]) -> JSONResponse:
        prompt = str(payload.get("prompt") or "").strip()
        if not prompt:
            raise HTTPException(status_code=400, detail="prompt is required")
        worlds_root = os.path.join(ARTIFACTS_ROOT, "worlds")
        world_id = str(payload.get("world_id") or "").strip() or None
        seed = int(payload.get("seed", 42))
        dry_run = bool(payload.get("dry_run", True))
        if dry_run:
            from src.world_factory.world_planner import plan_world_blueprint

            bp = plan_world_blueprint(prompt, world_id=world_id, seed=seed, use_llm=bool(payload.get("use_llm", False)), worlds_root=worlds_root)
            return JSONResponse(
                status_code=202,
                content={
                    "ok": True,
                    "world_id": bp["world_id"],
                    "status": "PLANNED",
                    "blueprint_path": bp["blueprint_path"],
                    "witness_url": f"/api/assets/worlds/{bp['world_id']}/witness/index.html",
                },
            )
        from src.world_factory.world_qc_runner import build_full_world

        rep = build_full_world(
            prompt,
            world_id=world_id,
            seed=seed,
            use_llm=bool(payload.get("use_llm", True)),
            record_video=bool(payload.get("record_video", True)),
            use_vlm=bool(payload.get("use_vlm", False)),
            worlds_root=worlds_root,
        )
        return JSONResponse(
            status_code=202,
            content={
                "ok": bool(rep.get("ok")),
                "world_id": rep["world_id"],
                "status": "PASSED" if rep.get("passed") else "FAILED",
                "witness_url": f"/api/assets/worlds/{rep['world_id']}/witness/index.html",
                "threejs_url": f"/api/assets/worlds/{rep['world_id']}/threejs_app/index.html",
                **rep,
            },
        )

    # AI Workbench write-back: versioned edits of published GLBs with QC and rollback
    from src.web_app.workbench_routes import mount_workbench

    mount_workbench(app, ARTIFACTS_ROOT)

    return app


app = create_app()


def main() -> None:
    import uvicorn

    ap = argparse.ArgumentParser(description="3D Factory Local Web App (strictly 127.0.0.1)")
    ap.add_argument("--port", type=int, default=8790, help="Localhost port (default: 8790)")
    args = ap.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=int(args.port), log_level="info")


if __name__ == "__main__":
    main()
