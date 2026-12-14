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
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Any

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
    lease_class: str = "HIGH",
    max_wait_s: int | None = 180,
) -> dict[str, Any]:
    """Build a read-only gpu-lease-wrapped command for the mature M12d asset3d.py hero pipeline."""
    split_mode = "off" if profile == "commercial_clean" else "p3sam"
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
        split_mode,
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
        "split": split_mode,
        "mesh_engine": mesh_engine,
        "gpu_lease_tag": lease_tag,
        "out_root": os.path.abspath(out_root),
        "command": cmd,
    }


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
        g_concept = ns.wf_concept(args.concept_engine, args.prompt, args.seed, prefix)
        # Only override prompt for prop/modular assets; NEVER overwrite hero A-pose prompt!
        if getattr(args, "category", "prop") in ("prop", "modular"):
            prop_prompt = (
                f"{args.prompt}, single isolated 3D game asset, three-quarter front view, centered in frame, "
                "plain light grey seamless background, no ground shadow, no text, no watermark, clean even studio lighting"
            )
            if args.concept_engine == "flux" and "4" in g_concept and "text" in g_concept["4"].get("inputs", {}):
                g_concept["4"]["inputs"]["text"] = prop_prompt
            elif "6" in g_concept and "prompt" in g_concept["6"].get("inputs", {}):
                g_concept["6"]["inputs"]["prompt"] = prop_prompt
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

    # Generate 3D mesh via read-only mesh_engines.py
    mesh_engines.generate(
        ns,
        args.engine,
        front_rgba,
        mv_rgbas,
        os.path.abspath(args.out_glb),
        int(args.seed),
        args.tag,
    )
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
    }
    print("DISPATCH_WORKER_OK " + json.dumps(meta, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Unified multimodal 3D generator dispatcher (P2-4A)")
    ap.add_argument("--_worker-comfy", action="store_true", help=argparse.SUPPRESS)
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
