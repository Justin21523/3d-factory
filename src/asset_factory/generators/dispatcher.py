#!/usr/bin/env python3
"""Unified Multimodal 3D Generator Dispatcher (P2-4A).

Supports 3 standard input modes:
  - text_to_3d:       prompt -> 2D concept + BiRefNet RGBA (ComfyUI flux3-image-klein) -> trellis32 / pixal3d
  - image_to_3d:      single reference image -> BiRefNet RGBA -> trellis32 / pixal3d
  - multiview_to_3d:  multiple reference images -> pixal3d_mv (or partcrafter when part_split=True)

Safety & Scheduling Contracts:
  1. Never modifies /mnt/c/ai_models/ or /mnt/c/ai_tools/3dgen/.
  2. profile="commercial_clean" (default) strictly enforces MIT / FLUX-Kommunity-Outputs-safe
     engines and blocks sonata / RMBG-2.0 / Hunyuan 2.1 / Hunyuan2MV / X-Part / PartPacker.
  3. Every CUDA generation runs in a short-lived independent subprocess wrapped by:
       gpu-lease run --class BATCH --tag 3d-factory:<asset_id>:gen -- ...
     with HF_HUB_OFFLINE=1 enforced.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from typing import Any

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", ".."))
GPU_LEASE_BIN = os.environ.get("GPU_LEASE_BIN", "/home/justin/.local/bin/gpu-lease")
ASSET3D_PATH = os.environ.get("ASSET3D_BIN", "/mnt/c/ai_tools/media/asset3d/asset3d.py")
G3_ROOT = os.environ.get("THREEDGEN_ROOT", "/mnt/c/ai_tools/3dgen")

VALID_INPUT_MODES = ("text_to_3d", "image_to_3d", "multiview_to_3d")
VALID_PROFILES = ("commercial_clean", "research", "personal_unrestricted")

COMMERCIAL_MESH_ENGINES = frozenset({"trellis32", "pixal3d", "pixal3d_mv", "partcrafter"})
ALL_SUPPORTED_ENGINES = frozenset(
    {
        "trellis32",
        "pixal3d",
        "pixal3d_mv",
        "partcrafter",
        "holopart",
        "hunyuan21",
        "hunyuan2mv",
        "partpacker",
        "direct3d_s2",
    }
)
FORBIDDEN_COMMERCIAL_TOKENS = frozenset(
    {
        "sonata",
        "rmbg-2.0",
        "rmbg2",
        "hunyuan21",
        "hunyuan2mv",
        "hunyuan 2.1",
        "hunyuan3d",
        "xpart",
        "partpacker",
        "p3sam",
        "gvhmr",
        "hymotion",
    }
)


class GeneratorLicenseError(ValueError):
    """Raised when a forbidden non-commercial engine/component is requested in commercial_clean mode."""


def _sanitize_tag(value: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_.:-]+", "_", value.strip()).strip("_")
    return clean[:48] or "asset"


def align_multiview_images(refs: list[str]) -> tuple[list[str], dict[str, str]]:
    """Map uploaded reference images to named views and return [front, left, back] order for pixal3d_mv."""
    clean = [os.path.abspath(p) for p in refs if p]
    view_map: dict[str, str] = {}
    unlabeled: list[str] = []
    for p in clean:
        stem = os.path.splitext(os.path.basename(p))[0].lower()
        matched = False
        for vk in ("front", "left", "back", "right"):
            if re.search(rf"(^|_|-){vk}($|_|-)", stem) or stem == vk:
                if vk not in view_map:
                    view_map[vk] = p
                    matched = True
                    break
        if not matched:
            unlabeled.append(p)

    for vk in ("front", "left", "back", "right"):
        if vk not in view_map and unlabeled:
            view_map[vk] = unlabeled.pop(0)

    front = view_map.get("front") or (clean[0] if clean else "")
    left = view_map.get("left") or view_map.get("right") or front
    back = view_map.get("back") or front
    ordered_mv = [p for p in (front, left, back) if p]
    return ordered_mv, view_map


def compose_multiview_sheet(view_map: dict[str, str], out_path: str) -> str | None:
    """Compose a 2x2 orthographic reference sheet (front/back/left/right) when >= 2 views exist."""
    if len(view_map) < 2:
        return None
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    tile = 512
    canvas = Image.new("RGB", (tile * 2, tile * 2), (235, 235, 238))
    draw = ImageDraw.Draw(canvas)
    slots = [("front", 0, 0), ("back", tile, 0), ("left", 0, tile), ("right", tile, tile)]
    for label, ox, oy in slots:
        src = view_map.get(label)
        if src and os.path.isfile(src):
            with Image.open(src) as im:
                rgb = im.convert("RGB")
                rgb.thumbnail((tile - 16, tile - 28))
                px = ox + (tile - rgb.width) // 2
                py = oy + 20 + (tile - 24 - rgb.height) // 2
                canvas.paste(rgb, (px, py))
        draw.text((ox + 8, oy + 4), label.upper(), fill=(30, 30, 40))
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    canvas.save(out_path, format="PNG")
    return os.path.abspath(out_path)


def infer_input_mode(
    prompt: str = "",
    reference_images: list[str] | None = None,
    explicit_mode: str | None = None,
) -> str:
    if explicit_mode:
        if explicit_mode not in VALID_INPUT_MODES:
            raise ValueError(f"Unsupported input_mode '{explicit_mode}'; expected one of {VALID_INPUT_MODES}")
        return explicit_mode
    refs = [p for p in (reference_images or []) if p]
    if len(refs) >= 2:
        return "multiview_to_3d"
    if len(refs) == 1:
        return "image_to_3d"
    if prompt and prompt.strip():
        return "text_to_3d"
    raise ValueError("Provide either prompt or reference_images (1 for image_to_3d, >=2 for multiview_to_3d)")


def validate_generation_policy(
    *,
    profile: str,
    mesh_engine: str,
    bg_remover: str = "birefnet",
    concept_engine: str = "flux",
    extra_components: list[str] | None = None,
) -> list[str]:
    """Validate license compliance; raises GeneratorLicenseError under commercial_clean."""
    if profile not in VALID_PROFILES:
        raise ValueError(f"Unknown profile '{profile}'; expected one of {VALID_PROFILES}")

    violations: list[str] = []
    if profile == "commercial_clean":
        if mesh_engine not in COMMERCIAL_MESH_ENGINES:
            violations.append(
                f"mesh_engine '{mesh_engine}' is not allowed under commercial_clean "
                f"(allowed: {sorted(COMMERCIAL_MESH_ENGINES)})"
            )
        candidates = [mesh_engine, bg_remover, concept_engine, *(extra_components or [])]
        for item in candidates:
            low = str(item).lower().strip()
            for tok in FORBIDDEN_COMMERCIAL_TOKENS:
                if tok in low:
                    violations.append(f"forbidden commercial_clean component '{item}' (matched '{tok}')")
                    break
        if violations:
            raise GeneratorLicenseError("; ".join(violations))
    return violations


def resolve_route(
    *,
    input_mode: str,
    mesh_engine: str | None = None,
    part_split: bool = False,
    profile: str = "commercial_clean",
    bg_remover: str = "birefnet",
    concept_engine: str = "flux",
) -> dict[str, Any]:
    """Select concrete engine & backend kind for the requested multimodal input mode."""
    if input_mode == "text_to_3d":
        chosen = mesh_engine or "trellis32"
        backend = "comfy"
        components = [f"concept:{concept_engine}", f"bg:{bg_remover}", chosen]
        licenses = ["FLUX-Kommunity-v1.0-Outputs" if concept_engine == "flux" else "Qwen-Research", "MIT", "MIT"]
    elif input_mode == "image_to_3d":
        chosen = mesh_engine or "trellis32"
        backend = "partcrafter" if chosen == "partcrafter" else "comfy"
        components = [f"bg:{bg_remover}", chosen]
        licenses = ["MIT", "MIT"]
    elif input_mode == "multiview_to_3d":
        if part_split:
            chosen = "partcrafter"
            backend = "partcrafter"
            components = [f"bg:{bg_remover}", "partcrafter"]
            licenses = ["MIT", "MIT"]
        else:
            chosen = mesh_engine or "pixal3d_mv"
            backend = "partcrafter" if chosen == "partcrafter" else "comfy"
            components = [f"bg:{bg_remover}", chosen]
            licenses = ["MIT", "MIT"]
    else:
        raise ValueError(f"Unsupported input_mode '{input_mode}'")

    validate_generation_policy(
        profile=profile,
        mesh_engine=chosen,
        bg_remover=bg_remover,
        concept_engine=concept_engine,
    )
    return {
        "input_mode": input_mode,
        "mesh_engine": chosen,
        "backend": backend,
        "part_split": bool(part_split),
        "bg_remover": bg_remover,
        "concept_engine": concept_engine,
        "components": components,
        "licenses": licenses,
    }


def build_generation_command(
    *,
    asset_id: str,
    out_glb: str,
    work_dir: str,
    input_mode: str | None = None,
    prompt: str = "",
    reference_images: list[str] | None = None,
    mesh_engine: str | None = None,
    part_split: bool = False,
    profile: str = "commercial_clean",
    bg_remover: str = "birefnet",
    concept_engine: str = "flux",
    seed: int = 42,
    tex_size: int = 1024,
    decimate_tris: int = 50000,
    lease_class: str | None = None,
    max_wait_s: int | None = 180,
) -> dict[str, Any]:
    """Validate policy and build a short-lived gpu-lease wrapped subprocess command."""
    mode = infer_input_mode(prompt=prompt, reference_images=reference_images, explicit_mode=input_mode)
    route = resolve_route(
        input_mode=mode,
        mesh_engine=mesh_engine,
        part_split=part_split,
        profile=profile,
        bg_remover=bg_remover,
        concept_engine=concept_engine,
    )
    # ComfyUI-backed jobs populate ComfyUI /queue themselves, so they MUST run as HIGH
    # (otherwise gpu-lease preempts them as BATCH on `comfy_queue_nonempty`).
    effective_lease_class = lease_class or ("HIGH" if route["backend"] == "comfy" else "BATCH")
    refs = [os.path.abspath(p) for p in (reference_images or []) if p]
    abs_out = os.path.abspath(out_glb)
    abs_work = os.path.abspath(work_dir)

    if route["backend"] == "partcrafter":
        py = os.path.join(G3_ROOT, "partcrafter", "venv", "bin", "python")
        runner = os.path.join(G3_ROOT, "partcrafter", "run.py")
        inner_cmd = [
            py,
            runner,
            "--out",
            abs_out,
            "--seed",
            str(int(seed)),
            "--images",
            *refs,
        ]
        # Under commercial_clean, MUST pass --no-paint so partcrafter/run.py does NOT shell out
        # to hunyuan21/run.py (Hunyuan3D-Paint-PBR-v2-1, Tencent Community License).
        if profile == "commercial_clean":
            inner_cmd.append("--no-paint")
    else:
        inner_cmd = [
            sys.executable,
            os.path.realpath(__file__),
            "--_worker-comfy",
            "--mode",
            mode,
            "--engine",
            route["mesh_engine"],
            "--concept-engine",
            concept_engine,
            "--prompt",
            prompt,
            "--out-glb",
            abs_out,
            "--work-dir",
            abs_work,
            "--seed",
            str(int(seed)),
            "--tex-size",
            str(int(tex_size)),
            "--decimate-tris",
            str(int(decimate_tris)),
            "--tag",
            _sanitize_tag(asset_id),
        ]
        for ref in refs:
            inner_cmd += ["--ref-image", ref]

    lease_tag = f"3d-factory:{_sanitize_tag(asset_id)}:gen"
    cmd = [
        GPU_LEASE_BIN,
        "run",
        "--class",
        effective_lease_class,
        "--tag",
        lease_tag,
    ]
    if max_wait_s is not None:
        cmd += ["--max-wait", str(int(max_wait_s))]
    cmd += ["--", *inner_cmd]

    return {
        "asset_id": asset_id,
        "profile": profile,
        "gpu_lease_tag": lease_tag,
        "route": route,
        "out_glb": abs_out,
        "work_dir": abs_work,
        "command": cmd,
    }


def dispatch_generation(
    *,
    asset_id: str,
    out_glb: str,
    work_dir: str,
    input_mode: str | None = None,
    prompt: str = "",
    reference_images: list[str] | None = None,
    mesh_engine: str | None = None,
    part_split: bool = False,
    profile: str = "commercial_clean",
    bg_remover: str = "birefnet",
    concept_engine: str = "flux",
    seed: int = 42,
    tex_size: int = 1024,
    decimate_tris: int = 50000,
    dry_run: bool = False,
    timeout: int = 1800,
) -> dict[str, Any]:
    """Build and optionally execute the gpu-lease-wrapped generation job."""
    spec = build_generation_command(
        asset_id=asset_id,
        out_glb=out_glb,
        work_dir=work_dir,
        input_mode=input_mode,
        prompt=prompt,
        reference_images=reference_images,
        mesh_engine=mesh_engine,
        part_split=part_split,
        profile=profile,
        bg_remover=bg_remover,
        concept_engine=concept_engine,
        seed=seed,
        tex_size=tex_size,
        decimate_tris=decimate_tris,
    )
    if dry_run:
        return {"ok": True, "dry_run": True, **spec}

    os.makedirs(spec["work_dir"], exist_ok=True)
    os.makedirs(os.path.dirname(spec["out_glb"]), exist_ok=True)
    env = dict(os.environ)
    env["HF_HUB_OFFLINE"] = "1"

    t0 = time.monotonic()
    proc = subprocess.run(spec["command"], capture_output=True, text=True, env=env, timeout=timeout)
    elapsed_s = round(time.monotonic() - t0, 2)

    worker_meta: dict[str, Any] = {}
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith("DISPATCH_WORKER_OK "):
            try:
                worker_meta = json.loads(line[len("DISPATCH_WORKER_OK ") :])
            except Exception:
                pass
            break

    ok = (proc.returncode == 0) and os.path.isfile(spec["out_glb"])
    return {
        "ok": ok,
        "dry_run": False,
        "returncode": proc.returncode,
        "elapsed_s": elapsed_s,
        "worker_meta": worker_meta,
        "stdout_tail": proc.stdout[-1500:],
        "stderr_tail": proc.stderr[-1500:],
        **spec,
    }


def _sample_rtx5080_vram_mib() -> int:
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if r.returncode == 0 and r.stdout.strip():
            return int(r.stdout.strip().splitlines()[0])
    except Exception:
        pass
    return 0


def _load_asset3d_module() -> Any:
    spec = importlib.util.spec_from_file_location("legacy_asset3d_ro", ASSET3D_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load read-only asset3d module from {ASSET3D_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def build_m12d_hero_command(
    *,
    asset_id: str,
    prompt: str,
    out_root: str,
    image: str | None = None,
    profile: str = "personal_unrestricted",
    mesh_engine: str = "trellis32",
    motions: list[str] | None = None,
    rig_tries: int = 3,
    tris: int = 20000,
    tex_size: int = 2048,
    split_mode: str | None = None,
    lease_class: str = "HIGH",
    max_wait_s: int | None = 180,
) -> dict[str, Any]:
    """Build a read-only gpu-lease-wrapped command for the mature M12d asset3d.py hero pipeline."""
    resolved_split = split_mode if split_mode in ("off", "p3sam") else ("off" if profile == "commercial_clean" else "p3sam")
    if profile == "commercial_clean" and mesh_engine not in COMMERCIAL_MESH_ENGINES:
        raise GeneratorLicenseError(f"mesh_engine '{mesh_engine}' blocked under commercial_clean")

    tag_core = _sanitize_tag(asset_id)
    lease_tag = f"3d-factory:{tag_core}:hero"
    inner_cmd = [
        sys.executable,
        ASSET3D_PATH,
        "--prompt",
        prompt.strip() or f"stylized game hero character {tag_core}",
        "--name",
        tag_core,
        "--out",
        os.path.abspath(out_root),
        "--mesh-engine",
        mesh_engine,
        "--tris",
        str(int(tris)),
        "--texture",
        str(int(tex_size)),
        "--pose-spec",
        "auto",
        "--split",
        resolved_split,
        "--garment",
        "s1",
        "--legs",
        "auto",
        "--skirt-chains",
        "off",
        "--rig-tries",
        str(max(1, int(rig_tries))),
        "--proportion",
        "auto",
    ]
    if image:
        inner_cmd += ["--image", os.path.abspath(image)]
    if motions:
        inner_cmd += ["--motions", ",".join(m.strip() for m in motions if m.strip())]

    cmd = [GPU_LEASE_BIN, "run", "--class", lease_class, "--tag", lease_tag]
    if max_wait_s is not None:
        cmd += ["--max-wait", str(int(max_wait_s))]
    cmd += ["--", *inner_cmd]
    return {
        "asset_id": asset_id,
        "pipeline": "asset3d_m12d",
        "profile": profile,
        "split": resolved_split,
        "mesh_engine": mesh_engine,
        "gpu_lease_tag": lease_tag,
        "out_root": os.path.abspath(out_root),
        "command": cmd,
    }


def free_comfy_vram(comfy_url: str = "http://127.0.0.1:8188") -> None:
    """Ask ComfyUI to unload models and free CUDA VRAM between heavy stages."""
    import urllib.request

    try:
        req = urllib.request.Request(
            f"{comfy_url.rstrip('/')}/free",
            data=json.dumps({"unload_models": True, "free_memory": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5.0):
            pass
    except Exception:
        pass


# 植被概念圖：要求厚實雕塑感的樹冠團塊，從源頭降低細碎針葉造成的體素爆量（OOM）與碎片化
VEGETATION_CONCEPT_KEYWORDS: tuple[str, ...] = (
    "tree", "canopy", "foliage", "bush", "shrub", "hedge", "willow", "maple", "birch", "pine", "oak", "elm",
    "palm", "cottonwood", "bamboo", "fern", "topiary", "sapling",
)
VEGETATION_CONCEPT_SUFFIX = (
    ", stylized chunky sculpted foliage clusters, layered solid canopy clumps, thick sturdy trunk, "
    "no thin scattered needles"
)


def is_vegetation(asset_id: str, prompt: str) -> bool:
    """樹木類（概念圖加厚實樹冠提示、單件走植被階梯）：詞級判斷，見 asset_factory/vegetation.py。"""
    try:
        from ..vegetation import is_vegetation as _veg
    except ImportError:  # 以腳本身分跑 worker 時沒有套件上下文
        if REPO_ROOT not in sys.path:
            sys.path.insert(0, REPO_ROOT)
        from src.asset_factory.vegetation import is_vegetation as _veg
    return _veg(asset_id, prompt, trees_only=True)


# ── 上採樣 OOM 事前預判（概念圖輪廓）──────────────────────────────────────────────
# 範圍：樹木類＋岩石／晶石類。v26b 的 7 次 OOM 全部發生在 1024 VAE decode（vae.py _apply_plan），
# 其中 6 件不同資產都是「又胖又矮、內部細節多」的輪廓：Alpha 填滿率高、高寬比 <= 1、遮罩內邊緣密度高。
# 校準（調參集＝v26b 100 件；保留集＝3A r1–r3／v25／v26 實際跑過 1024 的 184 件，OOM 由 ComfyUI journal 比對）：
#   範圍內 調參集 17 件：命中 6/6、誤判 3（照樣走 512，少一點細節）；保留集 16 件：命中 1/1、誤判 4。
# 限制：同一張概念圖不一定每次 OOM（v25 晶石 OOM、v26 同圖未 OOM），這是「高風險區」不是保證；
# 範圍外的 OOM（柵欄、架子、英雄，保留集 7 件）輪廓預測不到，仍靠 run_3d_with_fallback 降級救回。
# 周長平方／面積（compactness）與碎片數有計算並記錄，但對 OOM 沒有分辨力（棕櫚樹 C=49 未 OOM、晶石 C=1.6 OOM），不納入判斷。
UPSAMPLE_RISK_THRESHOLDS: dict[str, float] = {"fill_min": 0.38, "aspect_max": 1.05, "edge_min": 0.20}


def concept_silhouette_features(concept_rgba: str) -> dict[str, float]:
    """概念圖 Alpha 遮罩特徵（長邊縮到 512 後計算，與原圖尺寸無關）。"""
    import cv2  # type: ignore
    import numpy as np

    im = cv2.imread(concept_rgba, cv2.IMREAD_UNCHANGED)
    if im is None or im.ndim != 3 or im.shape[2] != 4:
        raise ValueError(f"concept is not RGBA: {concept_rgba}")
    alpha, rgb = im[..., 3], im[..., :3]
    scale = 512.0 / max(alpha.shape)
    alpha = cv2.resize(alpha, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    rgb = cv2.resize(rgb, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    mask = (alpha > 127).astype(np.uint8)
    area = int(mask.sum())
    if area < 64:
        return {"fill": 0.0, "aspect": 1.0, "edge": 0.0, "compactness": 0.0, "fragments": 0}
    inner = cv2.erode(mask, np.ones((5, 5), np.uint8)) > 0
    edges = cv2.Canny(cv2.cvtColor(rgb, cv2.COLOR_BGR2GRAY), 60, 150) > 0
    contours, _ = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    perimeter = float(sum(cv2.arcLength(c, True) for c in contours))
    stats = cv2.connectedComponentsWithStats(mask)[2]
    _x, _y, w, h = cv2.boundingRect(mask)
    return {
        "fill": round(area / float(mask.size), 3),
        "aspect": round(h / float(max(w, 1)), 3),
        "edge": round(float((edges & inner).sum()) / float(max(int(inner.sum()), 1)), 3),
        "compactness": round(perimeter ** 2 / (4.0 * math.pi * area), 2),
        "fragments": int(sum(1 for a in stats[1:, 4] if a >= 20)),
    }


def upsample_precheck(asset_id: str, prompt: str, concept_rgba: str | None) -> dict[str, Any]:
    """回傳 {in_scope, features, skip_upsample}。skip_upsample=True → 直接 512（無 cascade），不先撞 1024 OOM。"""
    try:
        from ..vegetation import is_rock_like
    except ImportError:
        if REPO_ROOT not in sys.path:
            sys.path.insert(0, REPO_ROOT)
        from src.asset_factory.vegetation import is_rock_like
    in_scope = is_vegetation(asset_id, prompt) or is_rock_like(asset_id, prompt)
    out: dict[str, Any] = {"in_scope": in_scope, "skip_upsample": False}
    if not in_scope or not concept_rgba or not os.path.isfile(concept_rgba):
        return out
    try:
        f = concept_silhouette_features(concept_rgba)
    except Exception as exc:  # 讀不到圖就照常走 1024，交給降級階梯
        out["error"] = f"{type(exc).__name__}: {exc}"[:200]
        return out
    t = UPSAMPLE_RISK_THRESHOLDS
    out["features"] = f
    out["skip_upsample"] = bool(f["fill"] >= t["fill_min"] and f["aspect"] <= t["aspect_max"] and f["edge"] >= t["edge_min"])
    return out


def concept_prompt_boosts(asset_id: str, prompt: str) -> str:
    try:
        from ..emissive_glow import concept_prompt_boost
    except ImportError:  # 以腳本身分跑 --_worker-batch-concept2d 時沒有套件上下文
        if REPO_ROOT not in sys.path:
            sys.path.insert(0, REPO_ROOT)
        from src.asset_factory.emissive_glow import concept_prompt_boost

    extra = VEGETATION_CONCEPT_SUFFIX if is_vegetation(asset_id, prompt) else ""
    return extra + concept_prompt_boost(asset_id, prompt)


def _build_safe_concept_prompt(prompt: str, category: str, asset_id: str = "") -> str:
    clean = (prompt or "").strip()
    boost = concept_prompt_boosts(asset_id, clean)
    if category in ("prop", "modular"):
        for bad_w in ("cozy RPG", "RPG", "adventurer", "adventure", "village", "merchant"):
            clean = clean.replace(bad_w, "stylized game")
        return (
            f"still life product shot of {clean}{boost}, inanimate object only, "
            "isolated single object centered on plain pure white studio background, "
            "clean even lighting, 3D game prop render"
        )
    return (
        f"{clean}{boost}, full body A-pose front view, centered in frame, "
        "plain pure white seamless background, clear facial features, no cropping, no text"
    )


def generate_and_verify_concept_2d(
    asset_id: str,
    prompt: str,
    *,
    category: str = "prop",
    out_dir: str = "/tmp/3d_factory_concept",
    concept_engine: str = "flux",
    max_retries: int = 3,
    skip_vlm: bool = False,
    dry_run: bool = False,
    lease_class: str = "HIGH",
    max_wait_s: int = 180,
) -> dict[str, Any]:
    """Stage 1: Generate 1024x1024 white-bg 2D concept + BiRefNet RGBA via gpu-lease, review via R9700 VLM, and free VRAM."""
    os.makedirs(out_dir, exist_ok=True)
    tag_core = _sanitize_tag(asset_id)
    final_rgba = os.path.join(out_dir, "concept_rgba.png")
    final_c2d = os.path.join(out_dir, "concept_2d.png")
    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "asset_id": asset_id,
            "concept_2d": final_c2d,
            "concept_rgba": final_rgba,
            "attempts": 0,
            "vlm_approved": False,
            "vlm_notes": "dry_run",
        }

    from src.asset_factory.vlm_qc_audit import (
        DEFAULT_ENDPOINT as VLM_ENDPOINT,
        DEFAULT_MODEL as VLM_MODEL,
        CONCEPT_JSON_SCHEMA,
        call_vlm,
        extract_json_object,
    )

    best_rgba = ""
    best_c2d = ""
    vlm_notes = ""
    vlm_approved = False
    attempts = 0
    peak_vram = 0
    t0 = time.monotonic()

    for attempt in range(max(1, int(max_retries))):
        attempts = attempt + 1
        seed = 42 + attempt * 17
        c2d = os.path.join(out_dir, f"concept_2d_try{attempt}.png")
        crgba = os.path.join(out_dir, f"concept_rgba_try{attempt}.png")
        free_comfy_vram()
        cmd = [
            GPU_LEASE_BIN,
            "run",
            "--class",
            lease_class,
            "--tag",
            f"3d-factory:{tag_core}:concept2d",
            "--max-wait",
            str(int(max_wait_s)),
            "--",
            sys.executable,
            os.path.realpath(__file__),
            "--_worker-concept2d",
            "--asset-id",
            asset_id,
            "--category",
            category,
            "--concept-engine",
            concept_engine,
            "--prompt",
            prompt,
            "--seed",
            str(seed),
            "--work-dir",
            out_dir,
            "--out-glb",
            crgba,
            "--tag",
            f"{tag_core}_c2d_{attempt}",
        ]
        proc = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True, timeout=960)
        free_comfy_vram()
        if proc.returncode != 0 or not os.path.isfile(crgba):
            vlm_notes = f"concept2d_worker_failed rc={proc.returncode}"
            continue
        for line in (proc.stdout or "").splitlines():
            if line.startswith("CONCEPT2D_OK "):
                try:
                    wmeta = json.loads(line[len("CONCEPT2D_OK "):])
                    peak_vram = max(peak_vram, int(wmeta.get("vram_peak_mib") or 0))
                    if wmeta.get("concept_2d") and os.path.isfile(wmeta["concept_2d"]):
                        shutil.copy2(wmeta["concept_2d"], c2d)
                except Exception:
                    pass
        best_rgba = crgba
        if os.path.isfile(c2d):
            best_c2d = c2d

        if skip_vlm:
            vlm_approved = True
            vlm_notes = "vlm_skipped"
            break

        check_img = c2d if os.path.isfile(c2d) else crgba
        vlm_q = (
            f'Inspect this 2D concept image for a "{category}" 3D asset with prompt: "{prompt}".\n'
            "Check strictly: (1) Is the main subject complete and uncropped? "
            "(2) Are key features clear (for characters: eyes, mouth, ears if applicable, limbs separated; "
            "for props/buildings: single isolated inanimate object without characters or fused clutter)?\n"
            'Respond ONLY with JSON: {"passed": true|false, "subject_complete": true|false, "clear_features": true|false, "reason": "..."}'
        )
        vres = call_vlm(
            VLM_ENDPOINT,
            VLM_MODEL,
            vlm_q,
            check_img,
            timeout=90,
            max_tokens=1500,
            reasoning_effort="none",
            json_schema=CONCEPT_JSON_SCHEMA,
            system_prompt="You are a strict 2D Concept Art Reviewer for a 3D game asset pipeline. Output ONLY valid JSON.",
        )
        if vres.get("ok"):
            parsed = extract_json_object(vres.get("content", ""))
            if isinstance(parsed, dict) and parsed.get("passed") is True:
                vlm_approved = True
                vlm_notes = str(parsed.get("reason") or "approved")
                break
            vlm_notes = str((parsed or {}).get("reason") or "rejected")
        else:
            # VLM unreachable: fail open on 2D concept so offline tests/runs don't stall
            vlm_notes = f"vlm_unreachable:{vres.get('error')}"
            break

    if not best_rgba or not os.path.isfile(best_rgba):
        return {
            "ok": False,
            "asset_id": asset_id,
            "attempts": attempts,
            "vlm_approved": False,
            "vlm_notes": vlm_notes or "concept_generation_failed",
            "elapsed_s": round(time.monotonic() - t0, 2),
        }

    shutil.copy2(best_rgba, final_rgba)
    if best_c2d and os.path.isfile(best_c2d):
        shutil.copy2(best_c2d, final_c2d)
    return {
        "ok": True,
        "asset_id": asset_id,
        "concept_2d": final_c2d if os.path.isfile(final_c2d) else "",
        "concept_rgba": final_rgba,
        "attempts": attempts,
        "vlm_approved": vlm_approved,
        "vlm_notes": vlm_notes,
        "vram_peak_mib": peak_vram,
        "elapsed_s": round(time.monotonic() - t0, 2),
    }


def _run_concept2d_worker(args: argparse.Namespace) -> int:
    """Short-lived gpu-lease worker that generates 1024x1024 concept + BiRefNet RGBA and frees FLUX VRAM."""
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.makedirs(args.work_dir, exist_ok=True)
    ns = _load_asset3d_module()
    vram_before = _sample_rtx5080_vram_mib()
    try:
        ns.comfy_free()
    except Exception:
        pass
    safe_prompt = _build_safe_concept_prompt(args.prompt, getattr(args, "category", "prop"))
    prefix = f"p35b/{args.tag}"
    g_concept = ns.wf_concept(args.concept_engine, safe_prompt, int(args.seed), prefix)
    if getattr(args, "category", "prop") in ("prop", "modular"):
        if args.concept_engine == "flux" and "4" in g_concept and "text" in g_concept["4"].get("inputs", {}):
            g_concept["4"]["inputs"]["text"] = safe_prompt
        elif "6" in g_concept and "prompt" in g_concept["6"].get("inputs", {}):
            g_concept["6"]["inputs"]["prompt"] = safe_prompt
    outs = ns.comfy_run(g_concept, f"{args.tag}_concept", timeout=900)
    peak_vram = max(vram_before, _sample_rtx5080_vram_mib())
    files = ns.out_files(outs)
    c_matches = [p for p in files if "_concept" in os.path.basename(p)]
    r_matches = [p for p in files if "_rgba" in os.path.basename(p)]
    if not r_matches:
        raise RuntimeError(f"Concept2D produced no _rgba output: {files}")
    c2d_dst = os.path.join(args.work_dir, f"{args.tag}_concept.png")
    if c_matches:
        shutil.copy2(c_matches[0], c2d_dst)
    shutil.copy2(r_matches[0], os.path.abspath(args.out_glb))
    try:
        ns.comfy_free()
    except Exception:
        pass
    free_comfy_vram()
    print("CONCEPT2D_OK " + json.dumps({"concept_2d": c2d_dst if c_matches else "", "vram_peak_mib": peak_vram}))
    return 0


def _run_comfy_worker(args: argparse.Namespace) -> int:
    """Short-lived worker executed inside `gpu-lease run`."""
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.makedirs(args.work_dir, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(args.out_glb)), exist_ok=True)

    ns = _load_asset3d_module()
    common_dir = os.path.join(G3_ROOT, "common")
    if common_dir not in sys.path:
        sys.path.insert(0, common_dir)
    import mesh_engines  # type: ignore

    t0 = time.monotonic()
    vram_before = _sample_rtx5080_vram_mib()
    peak_vram = vram_before

    try:
        ns.comfy_free()
    except Exception:
        pass

    prefix = f"p24/{args.tag}"
    front_rgba: str | None = None
    mv_rgbas: list[str] | None = None
    concept_path: str | None = None

    if args.mode == "text_to_3d":
        safe_prompt = _build_safe_concept_prompt(args.prompt, getattr(args, "category", "prop"), str(getattr(args, "tag", "") or ""))
        g_concept = ns.wf_concept(args.concept_engine, safe_prompt, args.seed, prefix)
        # Only override prompt for prop/modular assets; NEVER overwrite hero A-pose prompt!
        if getattr(args, "category", "prop") in ("prop", "modular"):
            if args.concept_engine == "flux" and "4" in g_concept and "text" in g_concept["4"].get("inputs", {}):
                g_concept["4"]["inputs"]["text"] = safe_prompt
            elif "6" in g_concept and "prompt" in g_concept["6"].get("inputs", {}):
                g_concept["6"]["inputs"]["prompt"] = safe_prompt
        outs = ns.comfy_run(g_concept, f"{args.tag}_concept", timeout=900)
        peak_vram = max(peak_vram, _sample_rtx5080_vram_mib())
        files = ns.out_files(outs)
        c_matches = [p for p in files if "_concept" in os.path.basename(p)]
        r_matches = [p for p in files if "_rgba" in os.path.basename(p)]
        if c_matches:
            concept_path = os.path.join(args.work_dir, "concept.png")
            shutil.copy2(c_matches[0], concept_path)
        if not r_matches:
            raise RuntimeError(f"Concept workflow produced no _rgba output: {files}")
        front_rgba = os.path.join(args.work_dir, "front_rgba.png")
        shutil.copy2(r_matches[0], front_rgba)
        try:
            ns.comfy_free()
        except Exception:
            pass
        free_comfy_vram()
    elif args.mode == "image_to_3d":
        if not args.ref_image:
            raise RuntimeError("image_to_3d requires --ref-image")
        src_name = f"{args.tag}_src.png"
        shutil.copy2(args.ref_image[0], os.path.join(ns.C_IN, src_name))
        outs = ns.comfy_run(ns.wf_bg_only(src_name, prefix), f"{args.tag}_bg", timeout=300)
        peak_vram = max(peak_vram, _sample_rtx5080_vram_mib())
        r_matches = [p for p in ns.out_files(outs) if "_rgba" in os.path.basename(p)]
        if not r_matches:
            raise RuntimeError("BiRefNet background removal produced no _rgba output")
        front_rgba = os.path.join(args.work_dir, "front_rgba.png")
        shutil.copy2(r_matches[0], front_rgba)
    elif args.mode == "multiview_to_3d":
        if len(args.ref_image) < 2:
            raise RuntimeError("multiview_to_3d requires >= 2 --ref-image paths")
        ordered_mv, view_map = align_multiview_images(args.ref_image)
        if len(view_map) >= 2:
            compose_multiview_sheet(view_map, os.path.join(args.work_dir, "multiview_sheet.png"))
        mv_rgbas = []
        for idx, ref in enumerate(ordered_mv[:3]):
            src_name = f"{args.tag}_mvsrc_{idx}.png"
            shutil.copy2(ref, os.path.join(ns.C_IN, src_name))
            outs = ns.comfy_run(ns.wf_bg_only(src_name, f"{prefix}_mv{idx}"), f"{args.tag}_mvbg_{idx}", timeout=300)
            r_matches = [p for p in ns.out_files(outs) if "_rgba" in os.path.basename(p)]
            if not r_matches:
                raise RuntimeError(f"BiRefNet failed on multiview image {idx}")
            dst = os.path.join(args.work_dir, f"mv_{idx}_rgba.png")
            shutil.copy2(r_matches[0], dst)
            mv_rgbas.append(dst)
        if len(mv_rgbas) == 2:
            mv_rgbas.append(mv_rgbas[0])
        peak_vram = max(peak_vram, _sample_rtx5080_vram_mib())

    # Generate 3D mesh via read-only mesh_engines.py —— 與批次（kit）完全相同的防 OOM 設定：
    # 1024 上採樣＋remesh 階梯＋單件逾時中斷＋同引擎降階（v26 前盤點：單件 /gen3d 仍走 asset3d 預設 1536）。
    profile = install_trellis_vram_profile(ns, item_timeout_s=int(getattr(args, "item_timeout", 0) or DEFAULT_3D_ITEM_TIMEOUT_S))

    def _reset_vram() -> None:
        try:
            ns.comfy_free_real()
        except Exception:
            pass
        free_comfy_vram()

    out_abs = os.path.abspath(args.out_glb)
    precheck = upsample_precheck(str(args.tag or ""), str(args.prompt or ""), front_rgba)
    gen_res = run_3d_with_fallback(
        lambda engine, seed, tag: mesh_engines.generate(ns, engine, front_rgba, mv_rgbas, out_abs, seed, tag),
        profile,
        engine=args.engine,
        seed=int(args.seed),
        tag=args.tag,
        reset=_reset_vram,
        low_vram_first=is_vegetation(str(args.tag or ""), str(args.prompt or "")),
        skip_upsample=bool(precheck.get("skip_upsample")),
    )
    if not gen_res.get("ok"):
        raise RuntimeError(f"3D generation failed after fallback ladder: {str(gen_res.get('error'))[:600]}")
    peak_vram = max(peak_vram, _sample_rtx5080_vram_mib())
    try:
        ns.comfy_free()
    except Exception:
        pass

    meta = {
        "mode": args.mode,
        "engine": args.engine,
        "out_glb": os.path.abspath(args.out_glb),
        "concept_path": concept_path,
        "front_rgba": front_rgba,
        "vram_before_mib": vram_before,
        "vram_peak_mib": peak_vram,
        "elapsed_s": round(time.monotonic() - t0, 2),
        "vram_profile": {"upsample": TRELLIS_UPSAMPLE_RESOLUTION, "tier": ACTIVE_VRAM_TIER},
        "fallback": {k: gen_res.get(k) for k in ("attempts", "cascade", "oom", "fallback")},
        "upsample_precheck": precheck,
    }
    print("DISPATCH_WORKER_OK " + json.dumps(meta, ensure_ascii=False))
    return 0


def _run_batch_concept2d_worker(args: argparse.Namespace) -> int:
    """Single gpu-lease persistent worker: keeps FLUX+BiRefNet warm across all items in batch_manifest."""
    os.environ["HF_HUB_OFFLINE"] = "1"
    with open(args.batch_manifest, "r", encoding="utf-8") as f:
        items = json.load(f)
    ns = _load_asset3d_module()
    try:
        ns.comfy_free()
    except Exception:
        pass
    item_timeout = min(300, int(getattr(args, "item_timeout", 300) or 300))
    for item in items:
        aid = item["asset_id"]
        out_rgba = os.path.abspath(item["out_rgba"])
        out_c2d = os.path.abspath(item["out_c2d"])
        work_dir = os.path.abspath(item["work_dir"])
        os.makedirs(work_dir, exist_ok=True)
        os.makedirs(os.path.dirname(out_rgba), exist_ok=True)
        if os.path.isfile(out_rgba) and os.path.getsize(out_rgba) > 1024:
            print("BATCH_C2D_OK " + json.dumps({"asset_id": aid, "cached": True, "out_rgba": out_rgba}))
            continue
        t_it = time.monotonic()
        try:
            safe_prompt = _build_safe_concept_prompt(item["prompt"], item.get("category", "prop"), aid)
            tag = f"{_sanitize_tag(aid)}_bc2d"
            prefix = f"p36/{tag}"
            g_concept = ns.wf_concept(item.get("concept_engine", "flux"), safe_prompt, int(item.get("seed", 42)), prefix)
            if item.get("category", "prop") in ("prop", "modular"):
                if item.get("concept_engine", "flux") == "flux" and "4" in g_concept and "text" in g_concept["4"].get("inputs", {}):
                    g_concept["4"]["inputs"]["text"] = safe_prompt
                elif "6" in g_concept and "prompt" in g_concept["6"].get("inputs", {}):
                    g_concept["6"]["inputs"]["prompt"] = safe_prompt
            outs = ns.comfy_run(g_concept, f"{tag}_concept", timeout=item_timeout)
            files = ns.out_files(outs)
            c_matches = [p for p in files if "_concept" in os.path.basename(p)]
            r_matches = [p for p in files if "_rgba" in os.path.basename(p)]
            if not r_matches:
                raise RuntimeError(f"No _rgba output: {files}")
            if c_matches:
                shutil.copy2(c_matches[0], out_c2d)
            shutil.copy2(r_matches[0], out_rgba)
            print("BATCH_C2D_OK " + json.dumps({"asset_id": aid, "out_rgba": out_rgba, "out_c2d": out_c2d if c_matches else "", "elapsed_s": round(time.monotonic() - t_it, 2)}))
        except Exception as exc:
            print("BATCH_C2D_ERR " + json.dumps({"asset_id": aid, "error": str(exc), "elapsed_s": round(time.monotonic() - t_it, 2)}))
    try:
        ns.comfy_free()
    except Exception:
        pass
    free_comfy_vram()
    return 0


# 16 GB RTX 5080：upsample 1536 會在 VaeDecodeShapeTrellis OOM（13.8 GiB 已配置 + 1.96 GiB 需求）。
# 1024 是 ComfyUI Trellis2UpsampleStage 的預設值與下限。
TRELLIS_UPSAMPLE_RESOLUTION = int(os.environ.get("KIT_TRELLIS_UPSAMPLE", "1024"))
TRELLIS_REMESH_LADDER = (int(os.environ.get("KIT_TRELLIS_REMESH", "768")), 512)
TRELLIS_DECIMATE_FACES = int(os.environ.get("KIT_TRELLIS_DECIMATE", "120000"))
VEGETATION_REMESH = 512

# 依顯示卡 VRAM 分級的能力表。本機 RTX 5080 = 16gb：以下 24gb 項目都會 OOM 或放不下，
# 留待未來 RTX 3090（24 GB）再開，不要在 16 GB 上嘗試。
VRAM_TIERS: dict[str, dict[str, object]] = {
    "16gb": {
        "gpu": "RTX 5080",
        "trellis_upsample": TRELLIS_UPSAMPLE_RESOLUTION,
        "trellis_remesh_ladder": TRELLIS_REMESH_LADDER,
        "vegetation": "upsample 1024 + remesh 512 first; 512 no-cascade only after a real CUDA OOM",
        "texture": 1024,
    },
    "24gb": {
        "gpu": "RTX 3090 (future)",
        "features": ["trellis_upsample_1536", "sparse_structure_64^3", "Direct3D-S2", "X-Part", "Puppeteer"],
        "note": "all of these OOM or do not fit on 16 GB; enable only on a 24 GB card",
    },
}
ACTIVE_VRAM_TIER = os.environ.get("SPOKE_B_VRAM_TIER", "16gb")
DEFAULT_3D_ITEM_TIMEOUT_S = 300
RETRY_SEED_STEP = 1009


def _comfy_interrupt(comfy_url: str = "http://127.0.0.1:8188") -> None:
    """Stop the running ComfyUI prompt so a timed-out item does not block the next one."""
    try:
        urllib.request.urlopen(urllib.request.Request(f"{comfy_url}/interrupt", data=b"", method="POST"), timeout=10).close()
    except Exception:
        pass


def install_trellis_vram_profile(ns: Any, *, item_timeout_s: int = DEFAULT_3D_ITEM_TIMEOUT_S) -> dict[str, int]:
    """Wrap ns.wf_trellis / ns.comfy_run (in-process only; the asset3d file is untouched).

    Returns a mutable profile; callers change profile["remesh"] between attempts.
    """
    profile = {"upsample": TRELLIS_UPSAMPLE_RESOLUTION, "remesh": TRELLIS_REMESH_LADDER[0], "cascade": 1}
    orig_wf, orig_run, orig_free = ns.wf_trellis, ns.comfy_run, ns.comfy_free

    def wf_trellis(*a: Any, **k: Any) -> dict[str, Any]:
        g = orig_wf(*a, **k)
        g["up"]["inputs"]["target_resolution"] = profile["upsample"]
        if not profile.get("cascade", 1):
            # 最後一階：不做 1024 升採樣，直接解碼 512 形狀潛變量（茂密樹冠在 1024 仍 OOM）
            g.pop("up", None)
            g.pop("ks_up", None)
            g["tex_st"]["inputs"].update(positive=["shape_st", 0], negative=["shape_st", 1], shape_latent=["ks_shape", 0])
            g["dshape"]["inputs"]["samples"] = ["ks_shape", 0]
        g["remesh"]["inputs"]["resolution"] = profile["remesh"]
        if "dec" in g:
            g["dec"]["inputs"]["target_face_count"] = TRELLIS_DECIMATE_FACES
        # retopo_bake 會從高模重烘 AO / 法線，這裡不重複做
        for node in ("ao", "nrm"):
            g.pop(node, None)
        if "apply" in g:
            g["apply"]["inputs"].pop("occlusion", None)
            g["apply"]["inputs"].pop("normal_map", None)
        return g

    state = {"dirty": False}  # 批次 worker 啟動時已先釋放過

    def comfy_free_between_items() -> None:
        # 實測 2026-12-17：模型常駐時第二件在 decode_tex_slat OOM（11.58 GiB 已配置），
        # 所以件與件之間仍須完整卸載。但上一件結尾剛釋放過、還沒跑新任務時不重複釋放（省 6 s sleep）。
        if state["dirty"]:
            orig_free()
            state["dirty"] = False

    def comfy_run(graph: Any, label: str, timeout: int = 3600) -> Any:
        state["dirty"] = True
        try:
            return orig_run(graph, label, timeout=min(timeout, item_timeout_s))
        except BaseException:
            _comfy_interrupt()
            raise

    ns.wf_trellis, ns.comfy_run, ns.comfy_free = wf_trellis, comfy_run, comfy_free_between_items
    ns.comfy_free_real = orig_free
    return profile


def run_3d_with_fallback(generate, profile: dict[str, int], *, engine: str, seed: int, tag: str, reset,
                         low_vram_first: bool = False, skip_upsample: bool = False) -> dict[str, Any]:
    """Attempt ladder（同引擎，不再用 pixal3d：P3-7 實測對同一張圖 45/45 次 IndexError）：
    1) 1024 cascade + remesh 768  2) 1024 cascade + remesh 512 + 新 seed  3) 無 cascade（512 形狀）+ remesh 512
    """
    # 1024 cascade OOM 後先改走 512（無 cascade），最後才換 seed 再試 1024：
    # 同一張概念圖換 seed 幾乎必定再 OOM（3A 第 3 輪：架子 2/2 次）
    ladder = [
        (engine, TRELLIS_REMESH_LADDER[0], seed, 1),
        (engine, TRELLIS_REMESH_LADDER[1], seed, 0),
        (engine, TRELLIS_REMESH_LADDER[1], seed + RETRY_SEED_STEP, 1),
    ]
    if low_vram_first:
        # 植被：先用 1024 上採樣＋remesh 512（盡量用滿 RTX 5080 16 GB 的細節），只有真的 CUDA OOM 才降到
        # 512 形狀（無 cascade）。v25 是一律直接 512，樹冠細節不足、碎片化（架構師審片意見）。
        ladder = [
            (engine, VEGETATION_REMESH, seed, 1),
            (engine, VEGETATION_REMESH, seed, 0),
        ]
    if skip_upsample:
        # 概念圖輪廓預判為 1024 decode 高風險（upsample_precheck）：直接 512 形狀，不先浪費 ~90 s 撞 OOM
        ladder = [
            (engine, VEGETATION_REMESH, seed, 0),
            (engine, VEGETATION_REMESH, seed + RETRY_SEED_STEP, 0),
        ]
    t0 = time.monotonic()
    errors: list[str] = []
    oom = False
    for n, (eng, remesh, sd, cascade) in enumerate(ladder):
        profile["remesh"], profile["cascade"] = remesh, cascade
        try:
            generate(eng, sd, tag if n == 0 else f"{tag}_r{n}")
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            oom = oom or "OutOfMemory" in msg or "out of memory" in msg
            errors.append(f"{eng}@remesh{remesh}/cascade{cascade}: {msg[:300]}")
            reset()
            continue
        profile["remesh"], profile["cascade"] = TRELLIS_REMESH_LADDER[0], 1
        return {"ok": True, "engine": eng, "oom": oom, "fallback": n > 0, "attempts": n + 1, "cascade": cascade,
                "errors": errors, "elapsed_s": round(time.monotonic() - t0, 2)}
    profile["remesh"], profile["cascade"] = TRELLIS_REMESH_LADDER[0], 1
    return {"ok": False, "oom": oom, "attempts": len(ladder), "error": " | ".join(errors),
            "elapsed_s": round(time.monotonic() - t0, 2)}


def _run_batch_3d_worker(args: argparse.Namespace) -> int:
    """Single gpu-lease persistent worker: keeps trellis32 warm across all items with OOM pixal3d fallback."""
    os.environ["HF_HUB_OFFLINE"] = "1"
    with open(args.batch_manifest, "r", encoding="utf-8") as f:
        items = json.load(f)
    ns = _load_asset3d_module()
    common_dir = os.path.join(G3_ROOT, "common")
    if common_dir not in sys.path:
        sys.path.insert(0, common_dir)
    import mesh_engines  # type: ignore

    try:
        ns.comfy_free()
    except Exception:
        pass
    free_comfy_vram()

    item_timeout_s = int(getattr(args, "item_timeout", 0) or DEFAULT_3D_ITEM_TIMEOUT_S)
    profile = install_trellis_vram_profile(ns, item_timeout_s=item_timeout_s)

    def _reset_vram() -> None:
        try:
            ns.comfy_free_real()
        except Exception:
            pass
        free_comfy_vram()

    for item in items:
        aid = item["asset_id"]
        out_glb = os.path.abspath(item["out_glb"])
        front_rgba = os.path.abspath(item["front_rgba"])
        os.makedirs(os.path.dirname(out_glb), exist_ok=True)
        if os.path.isfile(out_glb) and os.path.getsize(out_glb) > 4096:
            print("BATCH_3D_OK " + json.dumps({"asset_id": aid, "cached": True, "out_glb": out_glb}), flush=True)
            continue
        res = run_3d_with_fallback(
            lambda engine, seed, tag: mesh_engines.generate(ns, engine, front_rgba, None, out_glb, seed, tag),
            profile,
            engine=item.get("engine") or "trellis32",
            seed=int(item.get("seed", 42)),
            tag=f"{_sanitize_tag(aid)}_b3d",
            reset=_reset_vram,
            low_vram_first=bool(item.get("low_vram_first")),
            skip_upsample=bool((item.get("upsample_precheck") or {}).get("skip_upsample")),
        )
        res["upsample_precheck"] = item.get("upsample_precheck") or {}
        marker = "BATCH_3D_OK " if res.pop("ok") else "BATCH_3D_ERR "
        print(marker + json.dumps({"asset_id": aid, "out_glb": out_glb, **res}), flush=True)
    try:
        ns.comfy_free_real()
    except Exception:
        pass
    free_comfy_vram()
    return 0


def batch_generate_concept_2d(
    items: list[dict[str, Any]],
    *,
    work_dir: str,
    concept_engine: str = "flux",
    skip_vlm: bool = False,
    dry_run: bool = False,
    lease_class: str = "HIGH",
    max_wait_s: int = 180,
    item_timeout_s: int = 300,
    tag_prefix: str = "batch_c2d",
) -> dict[str, Any]:
    """Stage 1 Persistent Batch-Lease: 1 gpu-lease for all 2D concepts, then R9700 VLM review."""
    os.makedirs(work_dir, exist_ok=True)
    t0 = time.monotonic()
    prepared: list[dict[str, Any]] = []
    for idx, it in enumerate(items):
        aid = _sanitize_tag(it["asset_id"])
        idir = os.path.join(work_dir, aid)
        os.makedirs(idir, exist_ok=True)
        out_rgba = os.path.join(idir, "concept_rgba.png")
        out_c2d = os.path.join(idir, "concept_2d.png")
        prepared.append({
            "asset_id": it["asset_id"],
            "prompt": str(it.get("prompt") or ""),
            "category": str(it.get("category") or "prop"),
            "concept_engine": concept_engine,
            "seed": int(it.get("seed", 42 + idx * 7)),
            "work_dir": idir,
            "out_rgba": out_rgba,
            "out_c2d": out_c2d,
        })

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "lease_count": 0,
            "items": {p["asset_id"]: {"ok": True, "concept_rgba": p["out_rgba"], "concept_2d": p["out_c2d"]} for p in prepared},
            "elapsed_s": 0.0,
        }

    pending = [p for p in prepared if not (os.path.isfile(p["out_rgba"]) and os.path.getsize(p["out_rgba"]) > 1024)]
    lease_count = 0
    if pending:
        manifest_path = os.path.join(work_dir, "batch_concept2d_manifest.json")
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(pending, f, indent=2, ensure_ascii=False)
        free_comfy_vram()
        cmd = [
            GPU_LEASE_BIN,
            "run",
            "--class",
            lease_class,
            "--tag",
            f"3d-factory:{_sanitize_tag(tag_prefix)}:c2d",
            "--max-wait",
            str(int(max_wait_s)),
            "--",
            sys.executable,
            os.path.realpath(__file__),
            "--_worker-batch-concept2d",
            "--batch-manifest",
            manifest_path,
            "--item-timeout",
            str(int(item_timeout_s)),
            "--out-glb",
            manifest_path,
        ]
        try:
            subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True, timeout=max(1200, len(pending) * 600))
        except subprocess.TimeoutExpired:
            pass
        lease_count += 1
        free_comfy_vram()

    # R9700 VLM review (zero RTX 5080 usage)
    results: dict[str, Any] = {}
    rejected: list[dict[str, Any]] = []
    if not skip_vlm:
        from src.asset_factory.vlm_qc_audit import (
            DEFAULT_ENDPOINT as VLM_ENDPOINT,
            DEFAULT_MODEL as VLM_MODEL,
            CONCEPT_JSON_SCHEMA,
            call_vlm,
            extract_json_object,
        )
    for p in prepared:
        aid = p["asset_id"]
        ok = os.path.isfile(p["out_rgba"]) and os.path.getsize(p["out_rgba"]) > 1024
        vlm_ok = True
        vlm_notes = "vlm_skipped" if skip_vlm else "not_checked"
        if ok and not skip_vlm:
            check_img = p["out_c2d"] if os.path.isfile(p["out_c2d"]) else p["out_rgba"]
            vlm_q = (
                f'Inspect this 2D concept image for a "{p["category"]}" 3D asset with prompt: "{p["prompt"]}".\n'
                "Check: (1) main subject complete & uncropped? (2) clear features? "
                'Respond ONLY with JSON: {"passed": true|false, "reason": "..."}'
            )
            vres = call_vlm(
                VLM_ENDPOINT,
                VLM_MODEL,
                vlm_q,
                check_img,
                timeout=60,
                max_tokens=1500,
                reasoning_effort="none",
                json_schema=CONCEPT_JSON_SCHEMA,
                system_prompt="Strict 2D Concept Reviewer. Output ONLY valid JSON.",
            )
            if vres.get("ok"):
                parsed = extract_json_object(vres.get("content", ""))
                if isinstance(parsed, dict) and parsed.get("passed") is False:
                    vlm_ok = False
                    vlm_notes = str(parsed.get("reason") or "rejected")
                    rejected.append(p)
                else:
                    vlm_notes = str((parsed or {}).get("reason") or "approved")
            else:
                vlm_notes = f"vlm_unreachable:{vres.get('error')}"
        results[aid] = {
            "ok": ok,
            "concept_rgba": p["out_rgba"] if ok else "",
            "concept_2d": p["out_c2d"] if os.path.isfile(p["out_c2d"]) else "",
            "vlm_approved": vlm_ok,
            "vlm_notes": vlm_notes,
        }

    # Re-roll rejected items once in a single tiny follow-up lease
    if rejected:
        for r in rejected:
            r["seed"] += 101
            if os.path.isfile(r["out_rgba"]):
                os.remove(r["out_rgba"])
        rej_manifest = os.path.join(work_dir, "batch_concept2d_reroll.json")
        with open(rej_manifest, "w", encoding="utf-8") as f:
            json.dump(rejected, f, indent=2, ensure_ascii=False)
        cmd = [
            GPU_LEASE_BIN,
            "run",
            "--class",
            lease_class,
            "--tag",
            f"3d-factory:{_sanitize_tag(tag_prefix)}:c2d_reroll",
            "--max-wait",
            str(int(max_wait_s)),
            "--",
            sys.executable,
            os.path.realpath(__file__),
            "--_worker-batch-concept2d",
            "--batch-manifest",
            rej_manifest,
            "--item-timeout",
            str(int(item_timeout_s)),
            "--out-glb",
            rej_manifest,
        ]
        subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True, timeout=max(600, len(rejected) * 320))
        lease_count += 1
        free_comfy_vram()
        for r in rejected:
            aid = r["asset_id"]
            if os.path.isfile(r["out_rgba"]) and os.path.getsize(r["out_rgba"]) > 1024:
                results[aid]["ok"] = True
                results[aid]["concept_rgba"] = r["out_rgba"]
                results[aid]["vlm_notes"] = "rerolled"

    return {
        "ok": True,
        "lease_count": lease_count,
        "items": results,
        "elapsed_s": round(time.monotonic() - t0, 2),
    }


def batch_generate_3d(
    items: list[dict[str, Any]],
    *,
    work_dir: str,
    default_engine: str = "trellis32",
    dry_run: bool = False,
    lease_class: str = "HIGH",
    max_wait_s: int = 180,
    item_timeout_s: int = 300,
    tag_prefix: str = "batch_3d",
) -> dict[str, Any]:
    """Stage 2 Persistent Batch-Lease: 1 gpu-lease keeping trellis32 warm across all items."""
    os.makedirs(work_dir, exist_ok=True)
    t0 = time.monotonic()
    prepared: list[dict[str, Any]] = []
    for idx, it in enumerate(items):
        aid = _sanitize_tag(it["asset_id"])
        out_glb = os.path.abspath(it.get("out_glb") or os.path.join(work_dir, f"{aid}_raw.glb"))
        prepared.append({
            "asset_id": it["asset_id"],
            "front_rgba": os.path.abspath(it["front_rgba"]),
            "out_glb": out_glb,
            "engine": it.get("engine") or default_engine,
            "seed": int(it.get("seed", 42 + idx * 7)),
            "low_vram_first": bool(it.get("low_vram_first")),
            "upsample_precheck": upsample_precheck(str(it["asset_id"]), str(it.get("prompt") or ""), it.get("front_rgba")),
        })

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "lease_count": 0,
            "oom_count": 0,
            "items": {p["asset_id"]: {"ok": True, "out_glb": p["out_glb"]} for p in prepared},
            "elapsed_s": 0.0,
        }

    pending = [p for p in prepared if os.path.isfile(p["front_rgba"]) and not (os.path.isfile(p["out_glb"]) and os.path.getsize(p["out_glb"]) > 4096)]
    oom_count = 0
    lease_count = 0
    item_meta: dict[str, Any] = {}
    if pending:
        manifest_path = os.path.join(work_dir, "batch_3d_manifest.json")
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(pending, f, indent=2, ensure_ascii=False)
        free_comfy_vram()
        cmd = [
            GPU_LEASE_BIN,
            "run",
            "--class",
            lease_class,
            "--tag",
            f"3d-factory:{_sanitize_tag(tag_prefix)}:3d",
            "--max-wait",
            str(int(max_wait_s)),
            "--",
            sys.executable,
            os.path.realpath(__file__),
            "--_worker-batch-3d",
            "--batch-manifest",
            manifest_path,
            "--item-timeout",
            str(int(item_timeout_s)),
            "--out-glb",
            manifest_path,
        ]
        try:
            proc = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True, timeout=max(1200, len(pending) * 600))
            stdout_txt = proc.stdout or ""
        except subprocess.TimeoutExpired as tex:
            stdout_txt = (tex.stdout or "") if isinstance(tex.stdout, str) else ""
        lease_count += 1
        free_comfy_vram()
        for line in stdout_txt.splitlines():
            if line.startswith("BATCH_3D_OK "):
                try:
                    m = json.loads(line[len("BATCH_3D_OK "):])
                    if m.get("oom"):
                        oom_count += 1
                    item_meta[m["asset_id"]] = m
                except Exception:
                    pass
            elif line.startswith("BATCH_3D_ERR "):
                try:
                    m = json.loads(line[len("BATCH_3D_ERR "):])
                    if m.get("oom"):
                        oom_count += 1
                    item_meta[m["asset_id"]] = m
                except Exception:
                    pass

    results: dict[str, Any] = {}
    for p in prepared:
        aid = p["asset_id"]
        ok = os.path.isfile(p["out_glb"]) and os.path.getsize(p["out_glb"]) > 4096
        results[aid] = {
            "ok": ok,
            "out_glb": p["out_glb"] if ok else "",
            **(item_meta.get(aid) or {}),
        }
    return {
        "ok": True,
        "lease_count": lease_count,
        "oom_count": oom_count,
        "items": results,
        "elapsed_s": round(time.monotonic() - t0, 2),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Unified multimodal 3D generator dispatcher (P2-4A)")
    ap.add_argument("--_worker-comfy", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--_worker-concept2d", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--_worker-batch-concept2d", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--_worker-batch-3d", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--batch-manifest", default="")
    ap.add_argument("--item-timeout", type=int, default=300)
    ap.add_argument("--asset-id", default="prop_asset")
    ap.add_argument("--mode", choices=list(VALID_INPUT_MODES))
    ap.add_argument("--engine")
    ap.add_argument("--concept-engine", default="flux")
    ap.add_argument("--profile", choices=list(VALID_PROFILES), default="commercial_clean")
    ap.add_argument("--part-split", action="store_true")
    ap.add_argument("--prompt", default="")
    ap.add_argument("--ref-image", action="append", default=[])
    ap.add_argument("--out-glb", required=True)
    ap.add_argument("--work-dir", default="/tmp/3d_factory_gen")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--tex-size", type=int, default=1024)
    ap.add_argument("--decimate-tris", type=int, default=50000)
    ap.add_argument("--tag", default="gen")
    ap.add_argument("--category", default="prop")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    if args._worker_comfy:
        return _run_comfy_worker(args)
    if args._worker_concept2d:
        return _run_concept2d_worker(args)
    if args._worker_batch_concept2d:
        return _run_batch_concept2d_worker(args)
    if args._worker_batch_3d:
        return _run_batch_3d_worker(args)

    res = dispatch_generation(
        asset_id=args.asset_id,
        out_glb=args.out_glb,
        work_dir=args.work_dir,
        input_mode=args.mode,
        prompt=args.prompt,
        reference_images=args.ref_image,
        mesh_engine=args.engine,
        part_split=args.part_split,
        profile=args.profile,
        concept_engine=args.concept_engine,
        seed=args.seed,
        tex_size=args.tex_size,
        decimate_tris=args.decimate_tris,
        dry_run=args.dry_run,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
