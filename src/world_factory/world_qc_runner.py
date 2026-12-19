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
SYSTEM_CHROMIUM = os.environ.get("WORLD_CHROMIUM_BIN", "/snap/bin/chromium")
IGPU_RENDER_NODE = os.environ.get("WORLD_IGPU_NODE", "/dev/dri/renderD129")
# 起始、中段、高台／水邊、終點
AUDIT_FRAME_FRACTIONS = (0.0, 0.35, 0.6, 1.0)
WORLD_AUDIT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "floating_buildings": {"type": "boolean"},
        "camera_clipping_into_geometry": {"type": "boolean"},
        "absurd_scale": {"type": "boolean"},
        "overlapping_objects": {"type": "boolean"},
        "crushed_black_regions": {"type": "boolean"},
        "defects": {"type": "array", "items": {"type": "string", "maxLength": 200}, "maxItems": 6},
    },
    "required": ["floating_buildings", "camera_clipping_into_geometry", "absurd_scale",
                 "overlapping_objects", "crushed_black_regions", "defects"],
}
WORLD_AUDIT_FLAGS = ("floating_buildings", "camera_clipping_into_geometry", "absurd_scale",
                     "overlapping_objects", "crushed_black_regions")


def _browser_launch_spec() -> tuple[str | None, list[str]]:
    """Chromium 執行檔與旗標：用 ANGLE gl-egl 綁 AMD iGPU（vulkan 會挑到 RTX 5080）。"""
    exe: str | None = None
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            if not os.path.isfile(p.chromium.executable_path):
                exe = SYSTEM_CHROMIUM
    except Exception:
        exe = SYSTEM_CHROMIUM
    if os.path.exists(IGPU_RENDER_NODE):
        args = ["--use-gl=angle", "--use-angle=gl-egl", f"--render-node-override={IGPU_RENDER_NODE}",
                "--ignore-gpu-blocklist", "--enable-gpu", "--enable-webgl"]
    else:
        args = ["--enable-webgl", "--ignore-gpu-blocklist", "--use-gl=angle", "--use-angle=swiftshader"]
    # M18-W2-01b 零雲端：Chromium 預設會連 Google（帳號／元件更新／網路時間）。頁面只讀本機，所以關掉背景連線、
    # 不吃環境 proxy，且除了 127.0.0.1 一律不解析。
    args += ["--disable-background-networking", "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"]
    # M18-W2-02a：考試旗標補強（元件更新、超連結 ping、domain reliability 回報全部關閉）。
    args += ["--disable-component-update", "--no-pings", "--disable-domain-reliability"]
    return exe, args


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
            exe, launch_args = _browser_launch_spec()
            browser = p.chromium.launch(headless=True, executable_path=exe, args=["--no-sandbox", *launch_args])
            page = browser.new_page(viewport={"width": 1920, "height": 1080})
            gl_renderer = page.evaluate(
                "() => { const g = document.createElement('canvas').getContext('webgl2');"
                " const e = g && g.getExtension('WEBGL_debug_renderer_info');"
                " return e ? g.getParameter(e.UNMASKED_RENDERER_WEBGL) : 'unknown'; }"
            )
            if "NVIDIA" in str(gl_renderer):
                raise RuntimeError(f"walkthrough would render on RTX 5080 ({gl_renderer}); refusing")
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
                audit_idx = {int(round(f * (n_frames - 1))): k for k, f in enumerate(AUDIT_FRAME_FRACTIONS)}
                audit_jpgs: list[str] = []
                game_states: list[dict[str, Any]] = []
                for i in range(n_frames):
                    t_norm = i / max(1, n_frames - 1)
                    page.evaluate(f"() => window.__WORLD_QA__.renderFrame({t_norm:.6f})")
                    if i in (0, int(n_frames * 0.35), int(n_frames * 0.60), n_frames - 1):
                        gs = page.evaluate("() => window.__WORLD_QA__.getGameState ? window.__WORLD_QA__.getGameState() : null")
                        if isinstance(gs, dict):
                            game_states.append(gs)
                    frame_png = os.path.join(tmp, f"frame_{i:04d}.png")
                    page.screenshot(path=frame_png)
                    if i == mid_idx:
                        Image.open(frame_png).convert("RGB").save(keyframe_jpg, quality=92)
                    if i in audit_idx:
                        aj = os.path.join(witness_dir, f"audit_frame_{audit_idx[i]}.jpg")
                        Image.open(frame_png).convert("RGB").save(aj, quality=90)
                        audit_jpgs.append(aj)
                stats = page.evaluate("() => window.__WORLD_QA__.getStats()")
                # 水面見證：從高處俯看最近的水域盆地（不計入錄影，只供人眼與畫廊檢查）
                if (stats.get("water") or {}).get("basins") and page.evaluate("() => Boolean(window.__WORLD_QA__.renderWaterView)"):
                    page.evaluate("() => window.__WORLD_QA__.renderWaterView()")
                    wv_png = os.path.join(tmp, "water_view.png")
                    page.screenshot(path=wv_png)
                    Image.open(wv_png).convert("RGB").save(os.path.join(witness_dir, "water_view.jpg"), quality=90)

                if record_video and shutil.which("ffmpeg"):
                    if n_frames >= 170:
                        fps_str = "12"
                    elif n_frames >= 140:
                        fps_str = "10"
                    else:
                        fps_str = "30"
                    cmd = [
                        "ffmpeg",
                        "-y",
                        "-framerate",
                        fps_str,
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
                    subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=180)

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
        "game_states": game_states,
        "pixel_std": px_std,
        "keyframe_jpg": keyframe_jpg,
        "audit_frames": audit_jpgs,
        "gl_renderer": gl_renderer,
        "walkthrough_mp4": mp4_path if os.path.isfile(mp4_path) else None,
        "frames_rendered": frames_count if record_video else 3,
    }


def _vlm_audit_frame(jpg: str, timeout_s: float = 120.0) -> dict[str, Any]:
    with open(jpg, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    payload = {
        "model": "llm-local/iq3s",
        "temperature": 0.0,
        "max_tokens": 2048,
        "reasoning_effort": "none",
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {"type": "json_schema", "json_schema": {"name": "world_audit", "strict": True, "schema": WORLD_AUDIT_SCHEMA}},
        "messages": [
            {"role": "system", "content": "You are a strict 3D game-world QA auditor. Output only the JSON object."},
            {"role": "user", "content": [
                {"type": "text", "text": (
                    "This is a frame of a third-person stylized 3D RPG walkthrough. Reference sizes: the player character is about 1.5 m tall, "
                    "houses 7-14 m, landmark tower up to 14 m, trees/cacti 4-12 m, boulders 1.5-3.5 m wide, lamps 2.5-4 m. "
                    "Intended features, NOT defects: an enterable building close to the player becomes semi-transparent (roof fade); "
                    "the stylized quest portal ring hovers by design; clouds are stylized. "
                    "Set a flag true ONLY if the defect is clearly visible: floating_buildings (a building or large prop visibly hovering "
                    "above the ground with a gap), camera_clipping_into_geometry (the view is inside a wall/mesh/tree), absurd_scale "
                    "(an object at least ~2x outside the reference sizes above), overlapping_objects (solid objects interpenetrating), "
                    "crushed_black_regions (large pure-black areas hiding content). List concrete defects.")},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            ]},
        ],
    }
    req = urllib.request.Request(VLM_ENDPOINT, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    txt = (data["choices"][0]["message"].get("content") or "").strip()
    start, end = txt.find("{"), txt.rfind("}")
    verdict = json.loads(txt[start:end + 1])
    if not all(isinstance(verdict.get(k), bool) for k in WORLD_AUDIT_FLAGS):
        raise ValueError(f"VLM_OUTPUT_INVALID: {txt[:200]}")
    return verdict


def _vlm_audit_walkthrough(frames: list[str]) -> dict[str, Any]:
    """4 幀嚴格審計：任一幀有任一缺陷旗標即不通過；輸出不合法即記為 invalid。"""
    per_frame: list[dict[str, Any]] = []
    invalid = 0
    for jpg in frames:
        try:
            v = _vlm_audit_frame(jpg)
            per_frame.append({"frame": os.path.basename(jpg), **v,
                              "clean": not any(v[k] for k in WORLD_AUDIT_FLAGS)})
        except Exception as e:  # noqa: BLE001
            invalid += 1
            per_frame.append({"frame": os.path.basename(jpg), "clean": False, "error": str(e)[:300]})
    ok = bool(frames) and invalid == 0 and all(f["clean"] for f in per_frame)
    return {"ok": ok, "frames": per_frame, "vlm_output_invalid": invalid}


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
    vlm_res = _vlm_audit_walkthrough(w5_three.get("audit_frames") or [w5_three["keyframe_jpg"]]) if use_vlm else {"ok": False, "skipped": True}
    w6_ok = (w5_three["pixel_std"] > 12.0) and (not record_video or bool(w5_three.get("walkthrough_mp4")))

    gates = [
        {"id": "W1", "name": "Grade <=8% / Pad <=1mm / Normal Seam <=0.01deg", "passed": w1_ok, "detail": f"grade={max_main_grade}, pad_diff={corner_diff}m, seam={seam_deg}deg"},
        {"id": "W2", "name": "Zero Floating / 0 Veg Encroach / Scale [0.85,1.15]", "passed": w2_ok, "detail": f"ground_err={ground_err:.4f}m, veg_viol={veg_violations}, scale_ok={scale_ok}"},
        {"id": "W3", "name": "Global Tiled NavMesh 100% Reachable", "passed": w3_ok, "detail": f"checks={len(nav_rep.get('checks', []))}, ok={w3_ok}"},
        {"id": "W4", "name": "DrawCalls < 600 & Host RAM < 32GB", "passed": w4_ok, "detail": f"drawCalls={draw_calls}, ram_used={ram_gb}GB"},
        {"id": "W5", "name": "Godot 4.7 Headless & Three.js 0.187 Offline Load", "passed": w5_ok, "detail": f"godot={w5_godot['ok']}, three={w5_three['ok']}, ext_reqs={len(w5_three['external_requests'])}"},
        {"id": "W6", "name": "1080p Walkthrough Video (std>12) & Certificate", "passed": w6_ok, "detail": f"pixel_std={w5_three['pixel_std']}, mp4={bool(w5_three.get('walkthrough_mp4'))}"},
    ]
    wman_path = os.path.join(world_dir, "world_manifest.json")
    if scene.get("rpg_mode") or os.path.isfile(wman_path):
        wman = {}
        if os.path.isfile(wman_path):
            with open(wman_path, "r", encoding="utf-8") as f:
                wman = json.load(f)
        w7_ok = (
            int(wman.get("cube_placeholder_count", 1)) == 0
            and bool(wman.get("all_from_published"))
            and bool(wman.get("all_textured"))
            and int(wman.get("asset_count", 0)) >= 15
        )
        gates.append({
            "id": "W7",
            "name": "Zero-Fake-Cube Art Gate (100% Published Textured GLB)",
            "passed": w7_ok,
            "detail": f"cubes={wman.get('cube_placeholder_count')}, assets={wman.get('asset_count')}, textured={wman.get('all_textured')}",
        })
        gs_list = w5_three.get("game_states") or []
        any_roof = any(g.get("roofFaded") for g in gs_list)
        any_barrel = any(g.get("barrelShattered") and g.get("hasKey") for g in gs_list)
        any_portal = any(g.get("chestOpened") and g.get("portalActive") for g in gs_list)
        t_stats = w5_three.get("stats") or {}
        buildings_cnt = int(t_stats.get("buildings", 0))
        max_bld_h = float(t_stats.get("maxBuildingHeightM", 0.0))
        tree_cnt = int(t_stats.get("treeInstances", 0))
        cam_inside = int(t_stats.get("cameraInsideMeshFrames", 0))
        explored_span = float(t_stats.get("exploredBboxSpanM", 0.0))
        density_ok = (buildings_cnt >= 12 and max_bld_h >= 12.0 and tree_cnt >= 200)
        cam_ok = (cam_inside == 0) and (explored_span >= 65.0 if "exploredBboxSpanM" in t_stats else True)
        # 水面：啟用水域的世界，盆地探針點地形必須低於水面，且錄影期間至少有幀看得到水（v25 水面全埋在地下）
        water = t_stats.get("water") or {}
        water_ok = (not water.get("enabled")) or bool(water.get("visible"))
        w8_ok = (
            w5_three["pixel_std"] > 20.0
            and (not record_video or bool(w5_three.get("walkthrough_mp4")))
            and any_roof
            and any_barrel
            and any_portal
            and density_ok
            and cam_ok
            and water_ok
            and (bool(vlm_res.get("ok")) or not use_vlm)
        )
        gates.append({
            "id": "W8",
            "name": "3rd-Person Ground RPG Playthrough (1080p std>20 + Density + SpringArm + Quest + VLM)",
            "passed": w8_ok,
            "detail": f"std={w5_three['pixel_std']}, buildings={buildings_cnt}, max_h={max_bld_h}m, trees={tree_cnt}, cam_inside={cam_inside}, span={explored_span}m, roofFade={any_roof}, barrelShatter={any_barrel}, portal={any_portal}, water={'n/a' if not water.get('enabled') else str(water.get('visible')) + '(' + str(water.get('inViewFrames')) + 'f)'}, vlm={vlm_res.get('ok')}",
        })
        max_float_m = float(t_stats.get("maxBuildingFloatM", 0.0))
        # 含 HUD 第 0 幀初值（index.html）：v26 前 quest-text 寫死 Cat Knight／Village Plaza，直到第一次互動才換掉
        legacy_tokens = ("Embervale", "Sir Whiskers", "Archmage Elio", "Ancient Moss Chest", "Cat Knight", "Village Plaza",
                         "Moss Chest", "East Ruins")
        leaks: list[str] = []
        if "embervale" not in str(bp["world_id"]).lower():
            for fname in (os.path.join(world_dir, "threejs_app", "cozy_rpg_app.js"), os.path.join(world_dir, "threejs_app", "index.html"),
                          os.path.join(world_dir, "assembled_scene.json")):
                if os.path.isfile(fname):
                    with open(fname, "r", encoding="utf-8") as lf:
                        txt = lf.read()
                    for tok in legacy_tokens:
                        if tok in txt:
                            leaks.append(f"{os.path.basename(fname)}:{tok}")
        w9_ok = (max_float_m <= 0.02) and (len(leaks) == 0)
        gates.append({
            "id": "W9",
            "name": "Zero-Floating (<=0.02m) & Anti-Reskin Theme Purity",
            "passed": w9_ok,
            "detail": f"max_building_float_m={max_float_m:.4f}, legacy_leaks={leaks}",
        })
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
            "audit_frames": w5_three.get("audit_frames"),
            "gl_renderer": w5_three.get("gl_renderer"),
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
    rpg_mode: bool = False,
    worlds_root: str = DEFAULT_WORLDS_ROOT,
) -> dict[str, Any]:
    """End-to-end M-D world factory: Plan -> Blender GN Chunks -> RAG & NPCs -> NavMesh & 3 Engines -> W1-W8."""
    is_rpg = bool(rpg_mode or (world_id and "cozy_rpg" in world_id))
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
    if is_rpg:
        bp["rpg_mode"] = True
        with open(bp["blueprint_path"], "w", encoding="utf-8") as f:
            json.dump(bp, f, indent=2, ensure_ascii=False)
        if record_video and frames_count == 90:
            frames_count = 180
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


def verify_cross_world_divergence(world_dirs: list[str], min_mean_dist_m: float = 4.0) -> dict[str, Any]:
    """Verify pairwise layout divergence across compiled worlds (mean nearest-neighbor building distance > 4.0m)."""
    import math

    worlds_info: list[dict[str, Any]] = []
    for wd in world_dirs:
        sp = os.path.join(wd, "assembled_scene.json")
        if not os.path.isfile(sp):
            continue
        with open(sp, "r", encoding="utf-8") as f:
            sc = json.load(f)
        pts = [(float(b["center_xy"][0]), float(b["center_xy"][1])) for b in sc.get("buildings", [])]
        worlds_info.append({
            "world_id": sc.get("world_id", os.path.basename(wd)),
            "layout_archetype": sc.get("layout_archetype", "unknown"),
            "pts": pts,
        })

    pairs: list[dict[str, Any]] = []
    all_ok = len(worlds_info) >= 2
    for i in range(len(worlds_info)):
        for j in range(i + 1, len(worlds_info)):
            a, b = worlds_info[i], worlds_info[j]
            dists = [
                min(math.hypot(ax - bx, ay - by) for bx, by in b["pts"])
                for ax, ay in a["pts"]
            ] if (a["pts"] and b["pts"]) else [0.0]
            mean_d = sum(dists) / len(dists)
            pair_ok = mean_d > min_mean_dist_m
            if not pair_ok:
                all_ok = False
            pairs.append({
                "pair": f"{a['world_id']} vs {b['world_id']}",
                "archetypes": [a["layout_archetype"], b["layout_archetype"]],
                "mean_nn_dist_m": round(mean_d, 2),
                "ok": pair_ok,
            })
    return {
        "ok": all_ok,
        "world_count": len(worlds_info),
        "min_mean_dist_m": min_mean_dist_m,
        "pairs": pairs,
    }
