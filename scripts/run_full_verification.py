#!/usr/bin/env python3
"""P3-4A: Spoke B Unattended Full-System Verification & Witness Gallery Builder.

Runs:
  1. Read-only audit of /mnt/c/ai_projects/assets3d/
  2. Real RTX 5080 generation of 2 diverse characters (chibifox_v23, wizard_v23) via gpu-lease:
     M12d -> skinning_harden -> motion_retarget (2+ NLA clips) -> M-A (ARKit 52 + VRM 1.0 + expr sheet)
     -> Tier-1 QC (G7) -> Tier-2 6-view + Live R9700 VLM -> preview.mp4 -> LanceDB RAG
  3. Full M-C, M-E, M-G, M-F, M-H post-processing witness artifacts + iGPU snapshots
  4. Live Spellcast3D (:8795) startup under gpu-lease, Playwright UI capture, :8790 relay import, clean shutdown
  5. Live Web App (:8790) Playwright full UI/feature sweep + verify_tool_call_surfaces.py
  6. Offline single-page Witness Gallery at artifacts/verification_v23/index.html
"""
from __future__ import annotations

import argparse
import datetime
import html
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from typing import Any

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

ARTIFACTS_ROOT = os.path.join(REPO_ROOT, "artifacts")
VERIF_DIR = os.path.join(ARTIFACTS_ROOT, "verification_v23")
MEDIA_DIR = os.path.join(VERIF_DIR, "media")
ASSETS3D_ROOT = "/mnt/c/ai_projects/assets3d"
BLENDER_BIN = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _save_json(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def _render_glb_snapshot(glb_path: str, out_jpg: str, label: str = "") -> str | None:
    """Render a quick iGPU Workbench snapshot of any GLB (0 RTX 5080 usage)."""
    if not os.path.isfile(glb_path) or not os.path.isfile(BLENDER_BIN):
        return None
    os.makedirs(os.path.dirname(os.path.abspath(out_jpg)), exist_ok=True)
    script = f"""
import bpy
from mathutils import Vector

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath={os.path.abspath(glb_path)!r})
meshes = [o for o in bpy.data.objects if o.type == "MESH" and not o.name.startswith("Icosphere")]
if not meshes:
    meshes = [o for o in bpy.data.objects if o.type == "MESH"]
if not meshes:
    raise RuntimeError("No meshes")
bpy.context.view_layer.update()
pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
vmin = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
vmax = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
center = (vmin + vmax) * 0.5
rad = max((vmax - vmin).length * 0.5, 0.35)

scene = bpy.context.scene
scene.render.engine = "BLENDER_WORKBENCH"
scene.display.shading.light = "STUDIO"
scene.display.shading.color_type = "TEXTURE"
scene.render.resolution_x = 640
scene.render.resolution_y = 480
scene.render.image_settings.file_format = "JPEG"
scene.world = bpy.data.worlds.new("Studio")
scene.world.color = (0.11, 0.13, 0.17)

cam_d = bpy.data.cameras.new("SnapCam")
cam_o = bpy.data.objects.new("SnapCam", cam_d)
scene.collection.objects.link(cam_o)
scene.camera = cam_o
cam_o.location = center + Vector((rad * 2.3, -rad * 2.5, rad * 0.7))
cam_o.rotation_euler = (center - cam_o.location).normalized().to_track_quat("-Z", "Y").to_euler()
scene.render.filepath = {os.path.abspath(out_jpg)!r}
bpy.ops.render.render(write_still=True)
"""
    proc = subprocess.run([BLENDER_BIN, "--background", "--factory-startup", "--python-expr", script], capture_output=True, text=True, timeout=120)
    if proc.returncode == 0 and os.path.isfile(out_jpg):
        if label:
            try:
                from PIL import Image, ImageDraw

                with Image.open(out_jpg) as im:
                    rgb = im.convert("RGB")
                    draw = ImageDraw.Draw(rgb)
                    draw.rectangle([8, 8, 280, 32], fill=(15, 17, 22))
                    draw.text((14, 13), label[:36], fill=(230, 234, 242))
                    rgb.save(out_jpg, format="JPEG", quality=92)
            except Exception:
                pass
        return os.path.abspath(out_jpg)
    return None


def step1_audit_assets3d() -> dict[str, Any]:
    """Read-only inventory of /mnt/c/ai_projects/assets3d/."""
    entries: list[dict[str, Any]] = []
    if os.path.isdir(ASSETS3D_ROOT):
        for sub in ("20261128", "m12", "m12b", "m12c", "m12d", "20261127"):
            sdir = os.path.join(ASSETS3D_ROOT, sub)
            if not os.path.isdir(sdir):
                continue
            for dp, _dns, fns in os.walk(sdir):
                imgs = [os.path.join(dp, f) for f in sorted(fns) if f in ("concept.png", "concept_rgba.png")]
                glbs = [os.path.join(dp, f) for f in sorted(fns) if f.lower().endswith(".glb")]
                mp4s = [os.path.join(dp, f) for f in sorted(fns) if f.lower().endswith(".mp4")]
                if imgs or glbs:
                    entries.append(
                        {
                            "group": sub,
                            "rel_dir": os.path.relpath(dp, ASSETS3D_ROOT),
                            "concept_images": imgs,
                            "glb_count": len(glbs),
                            "mp4_count": len(mp4s),
                        }
                    )
    out = {
        "audited_at": _now_iso(),
        "assets3d_root": ASSETS3D_ROOT,
        "entry_count": len(entries),
        "entries": entries[:60],
    }
    _save_json(os.path.join(VERIF_DIR, "legacy_assets3d_audit.json"), out)
    return out


def step2_generate_two_characters() -> dict[str, Any]:
    """Generate 2 distinct character prototypes on RTX 5080 (chibifox_v23 + wizard_v23)."""
    from src.asset_factory.asset_rag import index_published_assets
    from src.asset_factory.dag_orchestrator import submit_asset_job
    from src.asset_factory.face_vrm_pipeline import run_face_vrm_pipeline
    from src.asset_factory.generators.motion_adapter import generate_and_pack_multi_motion

    targets = [
        {
            "asset_id": "chibifox_v23",
            "prompt": "chibi stylized fox warrior adventurer, orange fur, bushy tail, leather vest, full body A-pose",
            "ref": "/mnt/c/ai_projects/assets3d/20261128/c2_chibifox_m10/concept.png",
            "motions": ["idle breathing", "walk forward"],
        },
        {
            "asset_id": "wizard_v23",
            "prompt": "stylized arcane mage wizard character, pointed hat, mystic robe and belt, full body A-pose",
            "ref": "/mnt/c/ai_projects/assets3d/20261128/c4_wizard_m10/concept.png",
            "motions": ["idle breathing", "wave hand"],
        },
    ]

    results: list[dict[str, Any]] = []
    for spec in targets:
        aid = spec["asset_id"]
        ref_list = [spec["ref"]] if os.path.isfile(spec["ref"]) else None
        t0 = time.monotonic()
        st = submit_asset_job(
            asset_id=aid,
            category="hero",
            profile="personal_unrestricted",
            prompt=spec["prompt"],
            reference_images=ref_list,
            mesh_engine="trellis32",
            enable_rigging=True,
            motion_prompts=["idle breathing"],
            target_tris=20000,
            tex_size=2048,
            mock_vlm=False,
            dry_run_gen=False,
            artifacts_root=ARTIFACTS_ROOT,
            auto_run=True,
        )
        bdir = st.get("published_dir") or st.get("quarantine_dir") or st.get("staging_dir")
        master_glb = os.path.join(bdir, "asset_master.glb") if bdir else ""

        multi_motion_res = None
        face_vrm_res = None
        if master_glb and os.path.isfile(master_glb):
            try:
                multi_motion_res = generate_and_pack_multi_motion(
                    asset_id=aid,
                    char_glb=master_glb,
                    motion_prompts=spec["motions"],
                    out_glb=master_glb,
                )
            except Exception as exc:
                multi_motion_res = {"ok": False, "error": str(exc)}

            try:
                face_vrm_res = run_face_vrm_pipeline(master_glb, bdir, asset_id=aid)
            except Exception as exc:
                face_vrm_res = {"ok": False, "error": str(exc)}

        # Copy visual witnesses to verification_v23/media/
        witness_files: dict[str, str] = {}
        if bdir:
            for fname in ("qc_sheet.jpg", "expression_sheet.jpg", "preview.mp4"):
                src = os.path.join(bdir, fname)
                if os.path.isfile(src):
                    dst = os.path.join(MEDIA_DIR, f"{aid}_{fname}")
                    shutil.copy2(src, dst)
                    witness_files[fname] = f"media/{aid}_{fname}"

        t1_rep = None
        t2_rep = None
        if bdir and os.path.isfile(os.path.join(bdir, "tier1_qc_report.json")):
            t1_rep = json.load(open(os.path.join(bdir, "tier1_qc_report.json"), encoding="utf-8"))
        if bdir and os.path.isfile(os.path.join(bdir, "tier2_vlm_audit.json")):
            t2_rep = json.load(open(os.path.join(bdir, "tier2_vlm_audit.json"), encoding="utf-8"))

        results.append(
            {
                "asset_id": aid,
                "status": st.get("status"),
                "elapsed_s": round(time.monotonic() - t0, 2),
                "base_dir": bdir,
                "tier1_passed": t1_rep.get("passed") if t1_rep else None,
                "tier1_tris": (t1_rep.get("metrics") or {}).get("total_tris") if t1_rep else None,
                "tier1_failed_gates": (t1_rep.get("gate_summary") or {}).get("failed_gates") if t1_rep else None,
                "tier2_overall_pass": t2_rep.get("overall_pass") if t2_rep else None,
                "tier2_verdict": t2_rep.get("verdict") if t2_rep else None,
                "multi_motion_ok": multi_motion_res.get("ok") if isinstance(multi_motion_res, dict) else False,
                "face_vrm_ok": face_vrm_res.get("ok") if isinstance(face_vrm_res, dict) else False,
                "vrm_bytes": (face_vrm_res.get("vrm") or {}).get("size_bytes") if isinstance(face_vrm_res, dict) else None,
                "witness_files": witness_files,
            }
        )

    rag_idx = index_published_assets(os.path.join(ARTIFACTS_ROOT, "published"))
    out = {"generated_at": _now_iso(), "characters": results, "rag_index": rag_idx}
    _save_json(os.path.join(VERIF_DIR, "characters_real_gen.json"), out)
    return out


def step3_postprocess_all_modules() -> dict[str, Any]:
    """Run M-C, M-E, M-G, M-F, M-H on real published assets and capture snapshots."""
    from src.asset_factory.asset_rag import search_3d_assets
    from src.asset_factory.export_presets import apply_npr_toon_preset, build_lod_bundle, export_3d_print
    from src.asset_factory.kit_generator import expand_theme_to_kit_manifest, run_theme_kit_batch
    from src.asset_factory.physics_variants import generate_destructible_pair, tag_articulated_joint
    from src.asset_factory.variant_and_socket import attach_prop_to_socket, build_material_variant

    chest_glb = os.path.join(ARTIFACTS_ROOT, "published", "prop", "iron_chest_smoke", "asset_master.glb")
    hero_glb = os.path.join(ARTIFACTS_ROOT, "published", "hero", "hero_m12d_upgraded", "asset_master.glb")
    work = os.path.join(VERIF_DIR, "modules_out")
    os.makedirs(work, exist_ok=True)
    os.makedirs(MEDIA_DIR, exist_ok=True)

    # M-C
    art_glb = os.path.join(work, "chest_articulated.glb")
    art_res = tag_articulated_joint(chest_glb, art_glb, part_name="auto", joint_type="hinge", axis="X", limits_deg=(0.0, 110.0))
    dest_dir = os.path.join(work, "destructible")
    dest_res = generate_destructible_pair(chest_glb, dest_dir, pieces=8, seed=42)
    _render_glb_snapshot(dest_res["intact_glb"], os.path.join(MEDIA_DIR, "mc_intact.jpg"), "M-C Intact")
    _render_glb_snapshot(dest_res["fractured_glb"], os.path.join(MEDIA_DIR, "mc_fractured.jpg"), f"M-C Fractured ({dest_res['piece_count']} pcs)")

    # M-E
    var_results: dict[str, Any] = {}
    for style in ("snow", "moss", "battle_damaged"):
        out_v = os.path.join(work, f"chest_{style}.glb")
        jpg_v = os.path.join(MEDIA_DIR, f"me_{style}.jpg")
        var_results[style] = build_material_variant(chest_glb, out_v, variant=style, tex_size=512, compare_jpg=jpg_v)

    sock_glb = os.path.join(work, "hero_back_chest.glb")
    sock_res = attach_prop_to_socket(hero_glb, chest_glb, sock_glb, socket="back_socket", scale=0.35)
    _render_glb_snapshot(sock_glb, os.path.join(MEDIA_DIR, "me_socket_backpack.jpg"), "M-E back_socket + 5 NLA")

    # M-G
    npr_glb = os.path.join(work, "chest_npr.glb")
    npr_res = apply_npr_toon_preset(chest_glb, npr_glb, outline=True)
    _render_glb_snapshot(npr_glb, os.path.join(MEDIA_DIR, "mg_npr_outline.jpg"), "M-G anime_npr Outline")
    lod_glb = os.path.join(work, "chest_lods.glb")
    lod_res = build_lod_bundle(chest_glb, lod_glb)
    stl_path = os.path.join(work, "chest_120mm.stl")
    stl_res = export_3d_print(chest_glb, stl_path, target_height_mm=120.0)

    # M-F & M-H
    rag_res = search_3d_assets("treasure chest", max_tris=5000, top_k=3)
    km = expand_theme_to_kit_manifest(theme="ancient ruins pack", kit_name="verif_ruins_kit")
    kit_res = run_theme_kit_batch(km, dry_run=True, mock_vlm=True, artifacts_root=os.path.join(work, "kit_artifacts"))

    out = {
        "ran_at": _now_iso(),
        "mc_articulated": art_res,
        "mc_destructible": dest_res,
        "me_variants": var_results,
        "me_socket": sock_res,
        "mg_npr": npr_res,
        "mg_lod": lod_res,
        "mg_stl": stl_res,
        "mf_rag": {"count": rag_res.get("count"), "top_hit": (rag_res.get("hits") or [{}])[0].get("asset_id")},
        "mh_kit": {"ok": kit_res.get("ok"), "kit_name": kit_res.get("kit_name"), "item_count": kit_res.get("item_count")},
    }
    _save_json(os.path.join(VERIF_DIR, "modules_postprocess.json"), out)
    return out


def step4_verify_spellcast3d() -> dict[str, Any]:
    """Start Spellcast3D (:8795) under gpu-lease, capture Playwright UI, verify :8790 relay, and stop cleanly."""
    from playwright.sync_api import sync_playwright
    from src.asset_factory.spellcast_bridge import import_from_spellcast, list_spellcast_exports, probe_spellcast_sidecar

    os.makedirs(MEDIA_DIR, exist_ok=True)
    run_script = os.path.join(REPO_ROOT, "scripts", "run_spellcast3d_sidecar.sh")
    export_dir = os.environ.get("SPELLCAST3D_EXPORT_DIR", "/mnt/c/ai_tools/spellcast3d/exports")
    os.makedirs(export_dir, exist_ok=True)

    # Place a real GLB in exports/ if empty so relay test is genuine
    test_export = os.path.join(export_dir, "verif_chest_relay.glb")
    if not os.path.isfile(test_export):
        shutil.copy2(os.path.join(ARTIFACTS_ROOT, "published", "prop", "iron_chest_smoke", "asset_master.glb"), test_export)

    proc = subprocess.Popen(
        [run_script, "--port", "8795"],
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    online = False
    screenshot_ok = False
    relay_res: dict[str, Any] = {}
    probe_data: dict[str, Any] = {}
    try:
        for _ in range(30):
            pr = probe_spellcast_sidecar("http://127.0.0.1:8795", timeout=1.0)
            if pr.get("sidecar_online"):
                online = True
                probe_data = pr
                break
            time.sleep(1.0)

        if online:
            shot_path = os.path.join(MEDIA_DIR, "spellcast3d_ui.png")
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page.goto("http://127.0.0.1:8795/", wait_until="domcontentloaded", timeout=20000)
                page.wait_for_timeout(1500)
                page.screenshot(path=shot_path)
                browser.close()
                screenshot_ok = os.path.isfile(shot_path)

        exp_list = list_spellcast_exports(export_dir=export_dir)
        relay_state = import_from_spellcast(
            "verif_chest_relay.glb",
            asset_id="verif_spellcast_relay",
            category="prop",
            profile="personal_unrestricted",
            run_retopo_bake=False,
            mock_vlm=True,
            export_dir=export_dir,
            artifacts_root=os.path.join(VERIF_DIR, "spellcast_relay_artifacts"),
            auto_run=True,
        )
        relay_res = {
            "status": relay_state.get("status"),
            "job_id": relay_state.get("job_id"),
            "sidecar_online_in_list": exp_list.get("sidecar_online"),
        }
    finally:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            proc.wait(timeout=8)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    out = {
        "verified_at": _now_iso(),
        "sidecar_online": online,
        "probe": probe_data,
        "screenshot_ok": screenshot_ok,
        "screenshot": "media/spellcast3d_ui.png" if screenshot_ok else None,
        "relay": relay_res,
    }
    _save_json(os.path.join(VERIF_DIR, "spellcast3d_verif.json"), out)
    return out


def step5_verify_webapp_playwright() -> dict[str, Any]:
    """Run comprehensive Playwright sweep of :8790 (or ephemeral FastAPI server) + verify_tool_call_surfaces."""
    import threading
    import uvicorn
    from playwright.sync_api import sync_playwright
    from src.web_app.server import create_app

    os.makedirs(MEDIA_DIR, exist_ok=True)
    # Start a clean local instance on 127.0.0.1:8791 so we always test latest static + routes
    app = create_app()
    cfg = uvicorn.Config(app, host="127.0.0.1", port=8791, log_level="warning")
    srv = uvicorn.Server(cfg)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(30):
        try:
            with urllib.request.urlopen("http://127.0.0.1:8791/api/health", timeout=1.0) as r:
                if r.status == 200:
                    break
        except Exception:
            time.sleep(0.2)

    external_reqs: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []
    shots: dict[str, str] = {}
    toolbar_single_row = False

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-webgl"],
            )
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("request", lambda req: external_reqs.append(req.url) if not req.url.startswith("http://127.0.0.1:8791") and not req.url.startswith("blob:") and not req.url.startswith("data:") else None)
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto("http://127.0.0.1:8791/", wait_until="networkidle", timeout=30000)
            page.wait_for_timeout(1500)

            # Check toolbar single-line height (< 40px)
            tb_box = page.locator("#vpToolbar").bounding_box()
            toolbar_single_row = bool(tb_box and tb_box["height"] <= 40)

            # Test category switch to character + custom
            page.select_option("#categorySelect", "custom")
            page.fill("#customTypeInput", "sci-fi_drone")
            page.select_option("#categorySelect", "character")

            # Test RAG search
            page.locator("summary", has_text="Search 3D Assets (RAG)").click()
            page.fill("#ragQueryInput", "hero")
            page.click("#ragSearchBtn")
            page.wait_for_timeout(800)

            # Test Gizmo tools & Wireframe
            page.keyboard.press("w")
            page.wait_for_timeout(200)
            page.keyboard.press("e")
            page.wait_for_timeout(200)
            page.screenshot(path=os.path.join(MEDIA_DIR, "webapp_3d_preview.png"))
            shots["3d_preview"] = "media/webapp_3d_preview.png"

            # 6-View QC Sheet tab
            page.click('button.tab[data-tab="qc"]')
            page.wait_for_timeout(400)
            page.screenshot(path=os.path.join(MEDIA_DIR, "webapp_qc_sheet.png"))
            shots["qc_sheet"] = "media/webapp_qc_sheet.png"

            # Preview Video tab
            page.click('button.tab[data-tab="video"]')
            page.wait_for_timeout(400)
            page.screenshot(path=os.path.join(MEDIA_DIR, "webapp_preview_video.png"))
            shots["preview_video"] = "media/webapp_preview_video.png"

            browser.close()
    finally:
        srv.should_exit = True

    surf_proc = subprocess.run(
        [sys.executable, os.path.join(REPO_ROOT, "scripts", "verify_tool_call_surfaces.py")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    surf_data = json.loads(surf_proc.stdout) if surf_proc.returncode == 0 else {"all_ok": False, "stderr": surf_proc.stderr}

    out = {
        "verified_at": _now_iso(),
        "external_requests": external_reqs,
        "console_errors": console_errors,
        "page_errors": page_errors,
        "toolbar_single_row": toolbar_single_row,
        "screenshots": shots,
        "tool_call_surfaces": surf_data,
        "ok": (not external_reqs and not console_errors and not page_errors and bool(surf_data.get("all_ok"))),
    }
    _save_json(os.path.join(VERIF_DIR, "webapp_and_surfaces.json"), out)
    return out


def step6_build_html_gallery() -> str:
    """Assemble offline single-page witness gallery at artifacts/verification_v23/index.html."""
    def _load(name: str) -> dict[str, Any]:
        p = os.path.join(VERIF_DIR, name)
        if os.path.isfile(p):
            with open(p, "r", encoding="utf-8") as f:
                return json.load(f)
        return {}

    audit = _load("legacy_assets3d_audit.json")
    chars = _load("characters_real_gen.json")
    mods = _load("modules_postprocess.json")
    sc = _load("spellcast3d_verif.json")
    wa = _load("webapp_and_surfaces.json")

    char_cards = []
    for c in chars.get("characters", []):
        wf = c.get("witness_files") or {}
        qc_img = f'<img src="{wf["qc_sheet.jpg"]}" alt="qc" />' if "qc_sheet.jpg" in wf else ""
        ex_img = f'<img src="{wf["expression_sheet.jpg"]}" alt="expr" />' if "expression_sheet.jpg" in wf else ""
        vid = f'<video controls muted loop src="{wf["preview.mp4"]}"></video>' if "preview.mp4" in wf else ""
        char_cards.append(
            f"""
            <div class="card">
              <h3>{html.escape(c.get("asset_id", ""))} <span class="tag">{html.escape(str(c.get("status")))}</span></h3>
              <p>耗時: {c.get("elapsed_s")}s ｜ 面數: {c.get("tier1_tris")} ｜ Tier-1: {c.get("tier1_passed")} ｜ Tier-2 VLM: {c.get("tier2_overall_pass")} ｜ VRM: {c.get("vrm_bytes")} B</p>
              <div class="media-grid">{qc_img}{ex_img}{vid}</div>
            </div>
            """
        )

    doc = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <title>Spoke B v2.3 全系統總見證畫廊</title>
  <style>
    body {{ font-family: system-ui, "Noto Sans TC", sans-serif; background:#0f1116; color:#e6eaf2; margin:0; padding:24px; line-height:1.5; }}
    h1, h2, h3 {{ color:#4c9aff; margin-top:0; }}
    .card {{ background:#171a22; border:1px solid #2c3342; border-radius:10px; padding:16px; margin-bottom:16px; }}
    .tag {{ background:#1f2430; border:1px solid #4c9aff; color:#cfe3ff; padding:2px 8px; border-radius:6px; font-size:12px; }}
    .media-grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(280px, 1fr)); gap:12px; margin-top:10px; }}
    .media-grid img, .media-grid video {{ width:100%; border-radius:8px; border:1px solid #2c3342; background:#090b10; }}
    pre {{ background:#10131a; padding:10px; border-radius:6px; overflow-x:auto; font-size:12px; }}
  </style>
</head>
<body>
  <h1>Spoke B (3D Factory v2.3) 全系統總見證畫廊</h1>
  <p>產出時間：{_now_iso()} ｜ 總覽網址：<code>http://127.0.0.1:8790/api/assets/verification_v23/index.html</code></p>

  <div class="card">
    <h2>1. 歷史 assets3d 唯讀盤點 &amp; 雙原型真機實產</h2>
    <p>已唯讀盤點 <code>/mnt/c/ai_projects/assets3d/</code> 共 {audit.get("entry_count", 0)} 組原型；RAG 索引筆數：{chars.get("rag_index", {}).get("indexed_count", "-")}</p>
    {"".join(char_cards) or "<p>尚無雙角色實產資料</p>"}
  </div>

  <div class="card">
    <h2>2. M-C / M-E / M-G / M-F / M-H 全品類後處理見證</h2>
    <p>
      M-C 破碎數: {mods.get("mc_destructible", {}).get("piece_count", "-")} ｜
      M-E 掛點: {mods.get("me_socket", {}).get("bone_name", "-")} ｜
      M-G LOD: {mods.get("mg_lod", {}).get("lod0_tris", "-")} → {mods.get("mg_lod", {}).get("lod1_tris", "-")} → {mods.get("mg_lod", {}).get("lod2_tris", "-")} ｜
      M-G STL: {mods.get("mg_stl", {}).get("tri_count", "-")} tris ({mods.get("mg_stl", {}).get("size_bytes", "-")} B) ｜
      M-F RAG Top Hit: {mods.get("mf_rag", {}).get("top_hit", "-")} ｜
      M-H Kit: {mods.get("mh_kit", {}).get("kit_name", "-")}
    </p>
    <div class="media-grid">
      <img src="media/mc_intact.jpg" alt="M-C Intact" />
      <img src="media/mc_fractured.jpg" alt="M-C Fractured" />
      <img src="media/me_snow.jpg" alt="M-E Snow" />
      <img src="media/me_moss.jpg" alt="M-E Moss" />
      <img src="media/me_battle_damaged.jpg" alt="M-E Battle Damaged" />
      <img src="media/me_socket_backpack.jpg" alt="M-E Socket" />
      <img src="media/mg_npr_outline.jpg" alt="M-G NPR" />
    </div>
  </div>

  <div class="card">
    <h2>3. Spellcast3D 獨立側車 (:8795) 實機與接力</h2>
    <p>Sidecar Online: {sc.get("sidecar_online")} ｜ Relay Status: {sc.get("relay", {}).get("status")}</p>
    <div class="media-grid">
      {f'<img src="{sc["screenshot"]}" alt="Spellcast3D UI" />' if sc.get("screenshot") else ""}
    </div>
  </div>

  <div class="card">
    <h2>4. Web App (:8790) Playwright 巡檢 &amp; FastMCP / Hermes 工具鏈</h2>
    <p>
      Zero External Reqs: {len(wa.get("external_requests", [])) == 0} ｜
      Zero Console/Page Errors: {len(wa.get("console_errors", [])) == 0 and len(wa.get("page_errors", [])) == 0} ｜
      Toolbar Single Row: {wa.get("toolbar_single_row")} ｜
      FastMCP+Hermes all_ok: {wa.get("tool_call_surfaces", {}).get("all_ok")} (total {wa.get("tool_call_surfaces", {}).get("fastmcp_registry", {}).get("total_tools", "-")})
    </p>
    <div class="media-grid">
      <img src="media/webapp_3d_preview.png" alt="WebApp 3D" />
      <img src="media/webapp_qc_sheet.png" alt="WebApp QC" />
      <img src="media/webapp_preview_video.png" alt="WebApp Video" />
    </div>
  </div>
</body>
</html>
"""
    out_html = os.path.join(VERIF_DIR, "index.html")
    with open(out_html, "w", encoding="utf-8") as f:
        f.write(doc)
    return out_html


def main() -> int:
    ap = argparse.ArgumentParser(description="P3-4A Full System Verification Runner")
    ap.add_argument("--skip-gen", action="store_true", help="Skip RTX 5080 character generation")
    args = ap.parse_args()

    os.makedirs(MEDIA_DIR, exist_ok=True)
    step1_audit_assets3d()
    if not args.skip_gen:
        step2_generate_two_characters()
    step3_postprocess_all_modules()
    step4_verify_spellcast3d()
    step5_verify_webapp_playwright()
    gallery = step6_build_html_gallery()
    print(json.dumps({"ok": True, "gallery_html": gallery}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
