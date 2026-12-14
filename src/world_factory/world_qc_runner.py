#!/usr/bin/env python3
"""W1-W6 World Deterministic QC Gates, 1080p Walkthrough Video & Witness Builder (Module M-D, Part 5)."""

from __future__ import annotations

import base64
import functools
import hashlib
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import tempfile
import threading
import urllib.request
from datetime import datetime, timezone
from typing import Any

import numpy as np
from PIL import Image

from src.world_factory.blender_terrain_gn import _point_in_exclusion_mask, build_terrain_and_chunks
from src.world_factory.navmesh_and_engines import (
    bake_world_navmesh,
    deploy_godot_world,
    deploy_threejs_world,
    deploy_unity_world,
)
from src.world_factory.rag_world_assembler import assemble_world_with_rag
from src.world_factory.world_planner import DEFAULT_WORLDS_ROOT, plan_world_blueprint

GODOT_BIN = os.environ.get("GODOT_BIN", "/mnt/c/ai_tools/godot/current/Godot_v4.7.2-stable_linux.x86_64")
VLM_ENDPOINT = os.environ.get("WORLD_VLM_URL", "http://127.0.0.1:8082/v1/chat/completions")


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _host_ram_used_gb() -> float:
    try:
        info = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                k, v = line.split(":", 1)
                info[k.strip()] = int(v.strip().split()[0])
        total_kb = info.get("MemTotal", 0)
        avail_kb = info.get("MemAvailable", 0)
        return round((total_kb - avail_kb) / (1024.0 * 1024.0), 2)
    except Exception:
        return 0.0


def _serve_dir_ephemeral(root_dir: str) -> tuple[socketserver.TCPServer, int]:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=root_dir)
    # Silence HTTP logs
    class _QuietHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=root_dir, **kwargs)

        def log_message(self, format, *args):
            pass

    srv = socketserver.TCPServer(("127.0.0.1", 0), _QuietHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, port


def _verify_godot_headless(godot_dir: str) -> dict[str, Any]:
    if not os.path.isfile(GODOT_BIN):
        return {"ok": False, "reason": f"Godot binary missing: {GODOT_BIN}"}
    env = dict(os.environ)
    env["CUDA_VISIBLE_DEVICES"] = ""
    cmd = [GODOT_BIN, "--headless", "--path", godot_dir, "--quit"]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=45)
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    has_script_err = ("SCRIPT ERROR" in out) or ("Parse Error" in out)
    return {
        "ok": proc.returncode == 0 and not has_script_err,
        "returncode": proc.returncode,
        "script_error": has_script_err,
        "tail": out[-400:],
    }


def _run_threejs_1080p_walkthrough(
    world_dir: str,
    *,
    record_video: bool = True,
    frames_count: int = 90,
) -> dict[str, Any]:
    """Load Three.js 1080p offline app in Playwright (0 external requests), check stats, and record H.264 MP4."""
    from playwright.sync_api import sync_playwright

    witness_dir = os.path.join(world_dir, "witness")
    os.makedirs(witness_dir, exist_ok=True)
    mp4_path = os.path.join(witness_dir, "walkthrough_threejs.mp4")
    keyframe_jpg = os.path.join(witness_dir, "walkthrough_threejs_keyframe.jpg")
    srv, port = _serve_dir_ephemeral(world_dir)
    external_reqs: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    try:
        env = dict(os.environ)
        env["CUDA_VISIBLE_DEVICES"] = ""
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=[
                    "--enable-webgl",
                    "--ignore-gpu-blocklist",
                    "--use-gl=angle",
                    "--use-angle=swiftshader",
                ],
            )
            page = browser.new_page(viewport={"width": 1920, "height": 1080})
            page.on(
                "request",
                lambda req: external_reqs.append(req.url)
                if not req.url.startswith(f"http://127.0.0.1:{port}") and not req.url.startswith("data:") and not req.url.startswith("blob:")
                else None,
            )
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(f"http://127.0.0.1:{port}/threejs_app/index.html", wait_until="networkidle", timeout=60000)
            page.wait_for_function("() => window.__WORLD_QA__ && window.__WORLD_QA__.ready === true", timeout=60000)
            stats = page.evaluate("() => window.__WORLD_QA__.getStats()")

            with tempfile.TemporaryDirectory(prefix="world_frames_") as tmp:
                n_frames = max(6, frames_count) if record_video else 3
                mid_idx = n_frames // 2
                for i in range(n_frames):
                    t_norm = i / max(1, n_frames - 1)
                    page.evaluate(f"() => window.__WORLD_QA__.renderFrame({t_norm:.6f})")
                    frame_png = os.path.join(tmp, f"frame_{i:04d}.png")
                    page.screenshot(path=frame_png)
                    if i == mid_idx:
                        Image.open(frame_png).convert("RGB").save(keyframe_jpg, quality=92)

                if record_video and shutil.which("ffmpeg"):
                    cmd = [
                        "ffmpeg",
                        "-y",
                        "-framerate",
                        "30",
                        "-i",
                        os.path.join(tmp, "frame_%04d.png"),
                        "-c:v",
                        "libx264",
                        "-pix_fmt",
                        "yuv420p",
                        "-movflags",
                        "+faststart",
                        mp4_path,
                    ]
                    subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=120)

            browser.close()
    finally:
        srv.shutdown()
        srv.server_close()

    arr = np.asarray(Image.open(keyframe_jpg).convert("RGB"), dtype=np.float32)
    px_std = round(float(arr.std()), 2)
    return {
        "ok": (len(external_reqs) == 0 and len(console_errors) == 0 and len(page_errors) == 0 and px_std > 12.0),
        "external_requests": external_reqs,
        "console_errors": console_errors,
        "page_errors": page_errors,
        "stats": stats,
        "pixel_std": px_std,
        "keyframe_jpg": keyframe_jpg,
        "walkthrough_mp4": mp4_path if os.path.isfile(mp4_path) else None,
        "frames_rendered": frames_count if record_video else 3,
    }


def _vlm_audit_walkthrough(keyframe_jpg: str) -> dict[str, Any]:
    try:
        with open(keyframe_jpg, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        payload = json.dumps(
            {
                "model": "llm-local/iq3s",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Inspect this 3D open-world game screenshot. Reply in 1-2 sentences in Traditional Chinese on terrain continuity, buildings grounding, fog lighting, and visible artifacts."},
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                        ],
                    }
                ],
                "max_tokens": 120,
                "temperature": 0.1,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            VLM_ENDPOINT, data=payload, headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=12.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        msg = data["choices"][0]["message"]
        txt = (msg.get("content") or msg.get("reasoning_content") or "").strip()
        return {"ok": bool(txt), "summary": txt}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _build_world_witness_html(world_dir: str, cert: dict[str, Any]) -> str:
    witness_dir = os.path.join(world_dir, "witness")
    os.makedirs(witness_dir, exist_ok=True)
    html_path = os.path.join(witness_dir, "index.html")
    gates_rows = "\n".join(
        f"<tr><td><b>{g['id']}</b></td><td>{g['name']}</td>"
        f"<td style='color:{'#22c55e' if g['passed'] else '#ef4444'};font-weight:700'>"
        f"{'PASS' if g['passed'] else 'FAIL'}</td><td><code>{g['detail']}</code></td></tr>"
        for g in cert["gates"]
    )
    mp4_tag = (
        '<video controls autoplay loop muted playsinline style="width:100%;max-width:960px;border-radius:10px;border:1px solid #334155">'
        '<source src="./walkthrough_threejs.mp4" type="video/mp4"></video>'
        if cert["w6"].get("walkthrough_mp4")
        else "<p>No MP4 recorded</p>"
    )
    html = f"""<!doctype html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8" />
  <title>{cert['world_id']} — Open-World Witness (M-D)</title>
  <style>
    body {{ font-family: system-ui, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 28px; }}
    .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 20px; margin-bottom: 20px; }}
    table {{ width: 100%; border-collapse: collapse; }}
    th, td {{ border-bottom: 1px solid #334155; padding: 10px 8px; text-align: left; font-size: 14px; }}
    code {{ color: #93c5fd; }}
  </style>
</head>
<body>
  <h1>Spoke B v2.4 (M-D) 大世界見證中心：{cert['world_id']}</h1>
  <div class="card">
    <p><b>總結論：</b><span style="color:{'#22c55e' if cert['passed'] else '#ef4444'};font-weight:700">{'ALL GATES PASSED' if cert['passed'] else 'FAILED'}</span>
     | <b>SHA-256：</b><code>{cert['sha256']}</code></p>
    <p><b>Three.js 1080p 漫遊錄影（1920×1080，AMD iGPU / 離線渲染）：</b></p>
    {mp4_tag}
    <p style="margin-top:12px"><a href="../threejs_app/index.html" style="color:#38bdf8">開啟 Three.js 互動大世界 ↗</a></p>
  </div>
  <div class="card">
    <h2>W1–W6 確定性品管閘門</h2>
    <table><thead><tr><th>Gate</th><th>項目</th><th>狀態</th><th>實測指標</th></tr></thead><tbody>{gates_rows}</tbody></table>
  </div>
</body>
</html>"""
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html)
    return html_path


def run_world_qc_and_walkthrough(
    world_dir: str,
    *,
    record_video: bool = True,
    use_vlm: bool = True,
    frames_count: int = 90,
) -> dict[str, Any]:
    """Execute W1-W6 deterministic open-world QC gates, 1080p walkthrough, and SHA-256 certificate."""
    with open(os.path.join(world_dir, "world_blueprint.json"), "r", encoding="utf-8") as f:
        bp = json.load(f)
    with open(os.path.join(world_dir, "terrain_report.json"), "r", encoding="utf-8") as f:
        terrain_rep = json.load(f)
    with open(os.path.join(world_dir, "assembled_scene.json"), "r", encoding="utf-8") as f:
        scene = json.load(f)
    with open(os.path.join(world_dir, "scatter_instances.json"), "r", encoding="utf-8") as f:
        scatter = json.load(f)
    with open(os.path.join(world_dir, "navmesh_report.json"), "r", encoding="utf-8") as f:
        nav_rep = json.load(f)

    # W1: Main road grade <= 8.0%, building pad 4-corner diff <= 0.001m, chunk normal seam <= 0.01 deg
    max_main_grade = max(
        (float(r["max_observed_grade"]) for r in bp["roads"] if r["road_type"] == "main"),
        default=0.0,
    )
    corner_diff = float(terrain_rep["max_building_corner_height_diff_m"])
    seam_deg = float(terrain_rep["max_chunk_normal_seam_deg"])
    w1_ok = (max_main_grade <= 0.080000 and corner_diff <= 0.001 and seam_deg <= 0.01)

    # W2: Grounding, zero vegetation encroachment, scale in [0.85, 1.15]
    ground_err = max(
        (abs(float(g["raycast_z"]) - float(g["pad_z"])) for g in terrain_rep.get("grounded_lots", [])),
        default=0.0,
    )
    veg_violations = sum(1 for t in scatter.get("trees", []) if _point_in_exclusion_mask(t["x"], t["y"], bp))
    scales = [float(n["scale"]) for n in scene.get("npcs", [])] + [float(t["scale"]) for t in scatter.get("trees", [])]
    scale_ok = all(0.85 <= s <= 1.15 for s in scales)
    w2_ok = (ground_err <= 0.05 and veg_violations == 0 and scale_ok)

    # W3: Global tiled NavMesh 100% reachability
    w3_ok = bool(nav_rep.get("ok"))

    # W4: Runtime RAM < 32 GB & instanced draw call budget
    ram_gb = _host_ram_used_gb()
    w5_godot = _verify_godot_headless(os.path.join(world_dir, "godot_proj"))
    w5_three = _run_threejs_1080p_walkthrough(world_dir, record_video=record_video, frames_count=frames_count)
    draw_calls = int((w5_three.get("stats") or {}).get("drawCalls", 0))
    w4_ok = (ram_gb < 32.0 and draw_calls < 600)
    w5_ok = (w5_godot["ok"] and w5_three["ok"])

    # W6: 1080p walkthrough pixel_std > 12.0 + optional VLM review
    vlm_res = _vlm_audit_walkthrough(w5_three["keyframe_jpg"]) if use_vlm else {"ok": False, "skipped": True}
    w6_ok = (w5_three["pixel_std"] > 12.0) and (not record_video or bool(w5_three.get("walkthrough_mp4")))

    gates = [
        {"id": "W1", "name": "Grade <=8% / Pad <=1mm / Normal Seam <=0.01deg", "passed": w1_ok, "detail": f"grade={max_main_grade}, pad_diff={corner_diff}m, seam={seam_deg}deg"},
        {"id": "W2", "name": "Zero Floating / 0 Veg Encroach / Scale [0.85,1.15]", "passed": w2_ok, "detail": f"ground_err={ground_err:.4f}m, veg_viol={veg_violations}, scale_ok={scale_ok}"},
        {"id": "W3", "name": "Global Tiled NavMesh 100% Reachable", "passed": w3_ok, "detail": f"checks={len(nav_rep.get('checks', []))}, ok={w3_ok}"},
        {"id": "W4", "name": "DrawCalls < 600 & Host RAM < 32GB", "passed": w4_ok, "detail": f"drawCalls={draw_calls}, ram_used={ram_gb}GB"},
        {"id": "W5", "name": "Godot 4.7 Headless & Three.js 0.187 Offline Load", "passed": w5_ok, "detail": f"godot={w5_godot['ok']}, three={w5_three['ok']}, ext_reqs={len(w5_three['external_requests'])}"},
        {"id": "W6", "name": "1080p Walkthrough Video (std>12) & Certificate", "passed": w6_ok, "detail": f"pixel_std={w5_three['pixel_std']}, mp4={bool(w5_three.get('walkthrough_mp4'))}"},
    ]
    all_passed = all(g["passed"] for g in gates)
    cert: dict[str, Any] = {
        "schema_version": "1.0.0",
        "world_id": bp["world_id"],
        "audited_at": _now_iso(),
        "passed": all_passed,
        "gates": gates,
        "w5_godot": w5_godot,
        "w6": {
            "pixel_std": w5_three["pixel_std"],
            "walkthrough_mp4": w5_three.get("walkthrough_mp4"),
            "keyframe_jpg": w5_three.get("keyframe_jpg"),
            "vlm_audit": vlm_res,
        },
    }
    cert["sha256"] = hashlib.sha256(
        json.dumps({k: v for k, v in cert.items() if k != "sha256"}, sort_keys=True).encode("utf-8")
    ).hexdigest()

    cert_path = os.path.join(world_dir, "world_gate_certificate.json")
    with open(cert_path, "w", encoding="utf-8") as f:
        json.dump(cert, f, indent=2, ensure_ascii=False)
    witness_html = _build_world_witness_html(world_dir, cert)
    cert["certificate_path"] = cert_path
    cert["witness_html_path"] = witness_html
    return cert


def build_full_world(
    prompt: str,
    *,
    world_id: str | None = None,
    world_size_m: float = 512.0,
    chunk_size_m: float = 64.0,
    seed: int = 42,
    license_profile: str = "personal_unrestricted",
    use_llm: bool = True,
    record_video: bool = True,
    use_vlm: bool = True,
    frames_count: int = 90,
    worlds_root: str = DEFAULT_WORLDS_ROOT,
) -> dict[str, Any]:
    """End-to-end M-D world factory: Plan -> Blender GN Chunks -> RAG & NPCs -> NavMesh & 3 Engines -> W1-W6."""
    bp = plan_world_blueprint(
        prompt,
        world_id=world_id,
        world_size_m=world_size_m,
        chunk_size_m=chunk_size_m,
        seed=seed,
        license_profile=license_profile,
        use_llm=use_llm,
        worlds_root=worlds_root,
    )
    world_dir = os.path.dirname(bp["blueprint_path"])
    terrain = build_terrain_and_chunks(bp["blueprint_path"])
    scene = assemble_world_with_rag(bp["blueprint_path"])
    nav = bake_world_navmesh(bp["blueprint_path"], terrain["flattened_heightfield_path"])
    godot = deploy_godot_world(bp["blueprint_path"], scene["assembled_scene_path"])
    three = deploy_threejs_world(bp["blueprint_path"], scene["assembled_scene_path"], terrain["scatter_instances_path"])
    unity = deploy_unity_world(bp["blueprint_path"], scene["assembled_scene_path"])
    cert = run_world_qc_and_walkthrough(
        world_dir, record_video=record_video, use_vlm=use_vlm, frames_count=frames_count
    )
    return {
        "ok": cert["passed"],
        "world_id": bp["world_id"],
        "world_dir": world_dir,
        "blueprint_path": bp["blueprint_path"],
        "terrain_report_path": terrain["terrain_report_path"],
        "assembled_scene_path": scene["assembled_scene_path"],
        "navmesh_report_path": nav["navmesh_report_path"],
        "godot_project_dir": godot["godot_project_dir"],
        "threejs_app_dir": three["threejs_app_dir"],
        "unity_export_dir": unity["unity_export_dir"],
        "certificate_path": cert["certificate_path"],
        "witness_html_path": cert["witness_html_path"],
        "walkthrough_mp4": cert["w6"].get("walkthrough_mp4"),
        "passed": cert["passed"],
        "gates": cert["gates"],
    }
