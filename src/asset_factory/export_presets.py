#!/usr/bin/env python3
"""Module M-G: NPR Anime Preset, Multi-Level LOD0-LOD2 Bundle & 3D Print STL Exporter (P3-3).

Pure Blender 4.5.17 LTS headless `bpy`/`bmesh` implementation (0 RTX 5080 usage).
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import subprocess
import sys
import tempfile
from typing import Any

_REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.asset_factory.face_vrm_pipeline import _pack_glb_chunks, _parse_glb_chunks

DEFAULT_BLENDER = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")


def _blender_npr_worker(input_glb: str, out_glb: str, outline: bool, report_json: str) -> None:
    import bmesh  # type: ignore
    import bpy  # type: ignore

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=input_glb)

    meshes = [o for o in bpy.data.objects if o.type == "MESH" and not o.name.startswith("Icosphere")]
    if not meshes:
        raise RuntimeError(f"No mesh found in {input_glb}")

    outline_meshes: list[str] = []
    if outline:
        mat = bpy.data.materials.new(name="NPR_Outline_Mat")
        mat.use_nodes = True
        bsdf = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.02, 0.02, 0.03, 1.0)
            bsdf.inputs["Roughness"].default_value = 1.0
        mat.use_backface_culling = True

        for obj in list(meshes):
            dup = obj.copy()
            dup.data = obj.data.copy()
            dup.name = f"{obj.name}_Outline"
            bpy.context.scene.collection.objects.link(dup)

            bm = bmesh.new()
            bm.from_mesh(dup.data)
            bm.normal_update()
            for v in bm.verts:
                v.co += v.normal * 0.004
            bmesh.ops.reverse_faces(bm, faces=list(bm.faces))
            bm.to_mesh(dup.data)
            bm.free()

            dup.data.materials.clear()
            dup.data.materials.append(mat)
            outline_meshes.append(dup.name)

    os.makedirs(os.path.dirname(os.path.abspath(out_glb)), exist_ok=True)
    bpy.ops.export_scene.gltf(
        filepath=os.path.abspath(out_glb),
        export_format="GLB",
        export_apply=False,
        export_tangents=True,
        export_skins=True,
        export_animations=True,
        export_draco_mesh_compression_enable=False,
    )

    with open(report_json, "w", encoding="utf-8") as f:
        json.dump(
            {"ok": True, "outline_meshes": outline_meshes},
            f,
            indent=2,
            ensure_ascii=False,
        )


def apply_npr_toon_preset(
    input_glb: str,
    out_glb: str,
    *,
    outline: bool = True,
) -> dict[str, Any]:
    """Tag glTF `asset.extras.style_profile='anime_npr'` and optionally add inverted-hull outline."""
    if not os.path.isfile(input_glb):
        raise FileNotFoundError(f"Input GLB not found: {input_glb}")
    if not os.path.isfile(DEFAULT_BLENDER):
        raise FileNotFoundError(f"Blender binary not found: {DEFAULT_BLENDER}")

    with tempfile.TemporaryDirectory(prefix="npr_") as tmp:
        rep_json = os.path.join(tmp, "report.json")
        cmd = [
            DEFAULT_BLENDER,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python",
            os.path.realpath(__file__),
            "--",
            "--_worker-npr",
            "--input",
            os.path.abspath(input_glb),
            "--out",
            os.path.abspath(out_glb),
            "--report",
            rep_json,
        ]
        if outline:
            cmd.append("--outline")
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if proc.returncode != 0 or not os.path.isfile(rep_json):
            raise RuntimeError(f"NPR preset failed rc={proc.returncode}: {(proc.stderr or proc.stdout)[-800:]}")
        with open(rep_json, "r", encoding="utf-8") as f:
            rep = json.load(f)

    # Inject style_profile into glTF asset.extras
    gltf_json, bin_chunk = _parse_glb_chunks(out_glb)
    asset_sec = gltf_json.setdefault("asset", {})
    extras = asset_sec.setdefault("extras", {})
    extras["style_profile"] = "anime_npr"
    extras["npr_outline"] = bool(outline)
    with open(out_glb, "wb") as f:
        f.write(_pack_glb_chunks(gltf_json, bin_chunk))

    return {
        "ok": True,
        "out_glb": os.path.abspath(out_glb),
        "style_profile": "anime_npr",
        "outline_meshes": rep.get("outline_meshes", []),
    }


def _blender_lod_worker(
    input_glb: str,
    out_glb: str,
    lod1_ratio: float,
    lod2_ratio: float,
    report_json: str,
) -> None:
    import bpy  # type: ignore

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=input_glb)

    meshes = [o for o in bpy.data.objects if o.type == "MESH" and not o.name.startswith("Icosphere")]
    if not meshes:
        raise RuntimeError(f"No mesh found in {input_glb}")

    primary = max(meshes, key=lambda o: len(o.data.polygons))
    base_name = primary.name.replace("_LOD0", "")
    primary.name = f"{base_name}_LOD0"

    def _tri_count(obj: Any) -> int:
        return sum(max(1, len(p.vertices) - 2) for p in obj.data.polygons)

    def _make_lod(src_obj: Any, suffix: str, ratio: float) -> tuple[str, int]:
        dup = src_obj.copy()
        dup.data = src_obj.data.copy()
        dup.name = f"{base_name}_{suffix}"
        bpy.context.scene.collection.objects.link(dup)
        mod = dup.modifiers.new(name=f"Decimate_{suffix}", type="DECIMATE")
        mod.decimate_type = "COLLAPSE"
        mod.ratio = max(0.02, min(0.95, float(ratio)))
        bpy.context.view_layer.objects.active = dup
        bpy.ops.object.modifier_apply(modifier=mod.name)
        return dup.name, _tri_count(dup)

    lod0_tris = _tri_count(primary)
    lod1_name, lod1_tris = _make_lod(primary, "LOD1", lod1_ratio)
    lod2_name, lod2_tris = _make_lod(primary, "LOD2", lod2_ratio)

    os.makedirs(os.path.dirname(os.path.abspath(out_glb)), exist_ok=True)
    bpy.ops.export_scene.gltf(
        filepath=os.path.abspath(out_glb),
        export_format="GLB",
        export_apply=True,
        export_tangents=True,
        export_draco_mesh_compression_enable=False,
    )

    with open(report_json, "w", encoding="utf-8") as f:
        json.dump(
            {
                "ok": lod0_tris > lod1_tris > lod2_tris > 0,
                "out_glb": os.path.abspath(out_glb),
                "lods": {
                    primary.name: lod0_tris,
                    lod1_name: lod1_tris,
                    lod2_name: lod2_tris,
                },
                "lod0_tris": lod0_tris,
                "lod1_tris": lod1_tris,
                "lod2_tris": lod2_tris,
            },
            f,
            indent=2,
            ensure_ascii=False,
        )


def build_lod_bundle(
    input_glb: str,
    out_glb: str,
    *,
    lod1_ratio: float = 0.35,
    lod2_ratio: float = 0.12,
) -> dict[str, Any]:
    """Generate _LOD0 (100%), _LOD1 (~35%), _LOD2 (~12%) nodes in one GLB."""
    if not os.path.isfile(input_glb):
        raise FileNotFoundError(f"Input GLB not found: {input_glb}")
    if not os.path.isfile(DEFAULT_BLENDER):
        raise FileNotFoundError(f"Blender binary not found: {DEFAULT_BLENDER}")

    with tempfile.TemporaryDirectory(prefix="lod_bundle_") as tmp:
        rep_json = os.path.join(tmp, "report.json")
        cmd = [
            DEFAULT_BLENDER,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python",
            os.path.realpath(__file__),
            "--",
            "--_worker-lod",
            "--input",
            os.path.abspath(input_glb),
            "--out",
            os.path.abspath(out_glb),
            "--lod1-ratio",
            str(float(lod1_ratio)),
            "--lod2-ratio",
            str(float(lod2_ratio)),
            "--report",
            rep_json,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if proc.returncode != 0 or not os.path.isfile(rep_json):
            raise RuntimeError(f"LOD bundle failed rc={proc.returncode}: {(proc.stderr or proc.stdout)[-800:]}")
        with open(rep_json, "r", encoding="utf-8") as f:
            return json.load(f)


def _blender_stl_worker(
    input_glb: str,
    out_stl: str,
    target_height_mm: float,
    report_json: str,
) -> None:
    import bmesh  # type: ignore
    import bpy  # type: ignore
    from mathutils import Matrix, Vector  # type: ignore

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=input_glb)

    meshes = [o for o in bpy.data.objects if o.type == "MESH" and not o.name.startswith("Icosphere")]
    if not meshes:
        raise RuntimeError(f"No mesh found in {input_glb}")

    # Combine into single watertight mesh in world space
    bm = bmesh.new()
    for obj in meshes:
        tmp_bm = bmesh.new()
        tmp_bm.from_mesh(obj.data)
        tmp_bm.transform(obj.matrix_world)
        tmp_me = bpy.data.meshes.new("_stl_src")
        tmp_bm.to_mesh(tmp_me)
        tmp_bm.free()
        bm.from_mesh(tmp_me)
        bpy.data.meshes.remove(tmp_me)

    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)

    bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=1e-5)
    boundary = [e for e in bm.edges if e.is_boundary]
    if boundary:
        bmesh.ops.holes_fill(bm, edges=boundary, sides=0)
    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))

    zs = [v.co.z for v in bm.verts]
    min_z, max_z = min(zs), max(zs)
    cur_h = max(1e-4, max_z - min_z)
    scale_mm = float(target_height_mm) / cur_h
    bmesh.ops.translate(bm, verts=list(bm.verts), vec=Vector((0.0, 0.0, -min_z)))
    bmesh.ops.transform(bm, verts=list(bm.verts), matrix=Matrix.Scale(scale_mm, 4))

    watertight = not any(e.is_boundary for e in bm.edges)
    print_me = bpy.data.meshes.new("PrintMaster")
    bm.to_mesh(print_me)
    bm.free()

    print_obj = bpy.data.objects.new("PrintMaster", print_me)
    bpy.context.scene.collection.objects.link(print_obj)
    bpy.ops.object.select_all(action="DESELECT")
    print_obj.select_set(True)
    bpy.context.view_layer.objects.active = print_obj

    os.makedirs(os.path.dirname(os.path.abspath(out_stl)), exist_ok=True)
    bpy.ops.wm.stl_export(
        filepath=os.path.abspath(out_stl),
        export_selected_objects=True,
        ascii_format=False,
    )

    with open(report_json, "w", encoding="utf-8") as f:
        json.dump(
            {
                "watertight": watertight,
                "target_height_mm": float(target_height_mm),
                "scale_factor": round(scale_mm, 4),
            },
            f,
            indent=2,
            ensure_ascii=False,
        )


def export_3d_print(
    input_glb: str,
    out_stl: str,
    *,
    target_height_mm: float = 120.0,
) -> dict[str, Any]:
    """Scale asset to target_height_mm, ground Z=0, and export binary .stl with header verification."""
    if not os.path.isfile(input_glb):
        raise FileNotFoundError(f"Input GLB not found: {input_glb}")
    if not os.path.isfile(DEFAULT_BLENDER):
        raise FileNotFoundError(f"Blender binary not found: {DEFAULT_BLENDER}")

    with tempfile.TemporaryDirectory(prefix="stl_print_") as tmp:
        rep_json = os.path.join(tmp, "report.json")
        cmd = [
            DEFAULT_BLENDER,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python",
            os.path.realpath(__file__),
            "--",
            "--_worker-stl",
            "--input",
            os.path.abspath(input_glb),
            "--out",
            os.path.abspath(out_stl),
            "--height-mm",
            str(float(target_height_mm)),
            "--report",
            rep_json,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if proc.returncode != 0 or not os.path.isfile(rep_json) or not os.path.isfile(out_stl):
            raise RuntimeError(f"3D print STL export failed rc={proc.returncode}: {(proc.stderr or proc.stdout)[-800:]}")
        with open(rep_json, "r", encoding="utf-8") as f:
            rep = json.load(f)

    # Parse binary STL header to verify non-empty valid triangle count
    with open(out_stl, "rb") as f:
        raw = f.read()
    if len(raw) < 84:
        raise RuntimeError(f"Invalid binary STL (<84 bytes): {out_stl}")
    tri_count = struct.unpack("<I", raw[80:84])[0]
    expected_bytes = 84 + 50 * tri_count
    if tri_count == 0 or len(raw) != expected_bytes:
        raise RuntimeError(f"Corrupt binary STL: tri_count={tri_count}, size={len(raw)}, expected={expected_bytes}")

    return {
        "ok": True,
        "out_stl": os.path.abspath(out_stl),
        "tri_count": tri_count,
        "size_bytes": len(raw),
        **rep,
    }


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        raw = sys.argv
        argv = raw[raw.index("--") + 1 :] if "--" in raw else raw[1:]

    ap = argparse.ArgumentParser(description="Module M-G: NPR, LOD Bundle & 3D Print STL")
    ap.add_argument("--_worker-npr", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--_worker-lod", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--_worker-stl", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--mode", choices=["npr", "lod", "stl"], default="stl")
    ap.add_argument("--outline", action="store_true")
    ap.add_argument("--lod1-ratio", type=float, default=0.35)
    ap.add_argument("--lod2-ratio", type=float, default=0.12)
    ap.add_argument("--height-mm", type=float, default=120.0)
    ap.add_argument("--report", default="")
    args = ap.parse_args(argv)

    if args._worker_npr:
        _blender_npr_worker(args.input, args.out, args.outline, args.report)
        return 0
    if args._worker_lod:
        _blender_lod_worker(args.input, args.out, args.lod1_ratio, args.lod2_ratio, args.report)
        return 0
    if args._worker_stl:
        _blender_stl_worker(args.input, args.out, args.height_mm, args.report)
        return 0

    if args.mode == "npr":
        res = apply_npr_toon_preset(args.input, args.out, outline=args.outline)
    elif args.mode == "lod":
        res = build_lod_bundle(args.input, args.out, lod1_ratio=args.lod1_ratio, lod2_ratio=args.lod2_ratio)
    else:
        res = export_3d_print(args.input, args.out, target_height_mm=args.height_mm)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
