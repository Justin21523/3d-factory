#!/usr/bin/env python3
"""Module M-C: Articulated Joints & Destructible Pre-Fractured Physics Props (P3-3).

Pure Blender 4.5.17 LTS headless `bpy`/`bmesh` implementation (0 RTX 5080 usage).
"""
from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
from typing import Any

_REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.asset_factory.face_vrm_pipeline import _pack_glb_chunks, _parse_glb_chunks

DEFAULT_BLENDER = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")


def tag_articulated_joint(
    input_glb: str,
    out_glb: str,
    *,
    part_name: str = "auto",
    joint_type: str = "hinge",
    axis: str = "X",
    limits_deg: tuple[float, float] = (0.0, 110.0),
) -> dict[str, Any]:
    """Write articulation joint metadata into glTF `node.extras` while preserving geometry/textures."""
    if not os.path.isfile(input_glb):
        raise FileNotFoundError(f"Input GLB not found: {input_glb}")

    gltf_json, bin_chunk = _parse_glb_chunks(input_glb)
    nodes = gltf_json.get("nodes") or []
    if not nodes:
        raise ValueError("No glTF nodes found in input GLB")

    target_idx: int | None = None
    low_part = (part_name or "auto").strip().lower()
    if low_part in ("auto", "*"):
        target_idx = next((i for i, n in enumerate(nodes) if "mesh" in n), 0)
    else:
        for i, n in enumerate(nodes):
            if str(n.get("name") or "").strip().lower() == low_part:
                target_idx = i
                break
        if target_idx is None:
            for i, n in enumerate(nodes):
                if low_part in str(n.get("name") or "").strip().lower():
                    target_idx = i
                    break
    if target_idx is None:
        raise ValueError(f"Part node '{part_name}' not found in glTF nodes")

    extras = nodes[target_idx].setdefault("extras", {})
    articulation = {
        "joint_type": str(joint_type),
        "axis": str(axis).upper(),
        "limits_deg": [float(limits_deg[0]), float(limits_deg[1])],
        "part_name": str(nodes[target_idx].get("name") or part_name),
    }
    extras["articulation"] = articulation

    os.makedirs(os.path.dirname(os.path.abspath(out_glb)), exist_ok=True)
    with open(out_glb, "wb") as f:
        f.write(_pack_glb_chunks(gltf_json, bin_chunk))

    return {
        "ok": True,
        "out_glb": os.path.abspath(out_glb),
        "node_index": target_idx,
        "node_name": nodes[target_idx].get("name", ""),
        "articulation": articulation,
    }


def _blender_fracture_worker(input_glb: str, out_dir: str, pieces: int, seed: int, report_json: str) -> None:
    import bmesh  # type: ignore
    import bpy  # type: ignore
    from mathutils import Vector  # type: ignore

    os.makedirs(out_dir, exist_ok=True)
    intact_glb = os.path.join(out_dir, "intact.glb")
    fractured_glb = os.path.join(out_dir, "fractured.glb")

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=input_glb)

    # Export intact copy cleanly
    bpy.ops.export_scene.gltf(
        filepath=intact_glb,
        export_format="GLB",
        export_apply=True,
        export_tangents=True,
        export_draco_mesh_compression_enable=False,
    )

    meshes = [o for o in bpy.data.objects if o.type == "MESH" and not o.name.startswith("Icosphere")]
    if not meshes:
        raise RuntimeError(f"No mesh found in {input_glb}")

    # Build a combined world-space bmesh for deterministic planar slicing
    master_bm = bmesh.new()
    for obj in meshes:
        tmp_bm = bmesh.new()
        tmp_bm.from_mesh(obj.data)
        tmp_bm.transform(obj.matrix_world)
        # Copy into master_bm via temporary mesh
        tmp_me = bpy.data.meshes.new("_tmp_frag_src")
        tmp_bm.to_mesh(tmp_me)
        tmp_bm.free()
        master_bm.from_mesh(tmp_me)
        bpy.data.meshes.remove(tmp_me)

    # Remove initial imported objects
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)

    rng = random.Random(seed)
    frags: list[Any] = [master_bm]
    target_pieces = max(2, int(pieces))

    def _bm_center_and_size(bm_obj: Any) -> tuple[Vector, Vector]:
        cos = [v.co for v in bm_obj.verts]
        if not cos:
            return Vector((0, 0, 0)), Vector((0, 0, 0))
        vmin = Vector((min(c.x for c in cos), min(c.y for c in cos), min(c.z for c in cos)))
        vmax = Vector((max(c.x for c in cos), max(c.y for c in cos), max(c.z for c in cos)))
        return (vmin + vmax) * 0.5, (vmax - vmin)

    def _cap_and_clean(bm_obj: Any) -> bool:
        if len(bm_obj.faces) < 4 or len(bm_obj.verts) < 4:
            return False
        bmesh.ops.holes_fill(bm_obj, edges=[e for e in bm_obj.edges if e.is_boundary], sides=0)
        bmesh.ops.recalc_face_normals(bm_obj, faces=list(bm_obj.faces))
        # Ensure strictly closed positive volume convex chunk if boundary edges remain
        if any(e.is_boundary for e in bm_obj.edges) or bm_obj.calc_volume(signed=True) <= 1e-9:
            ch_res = bmesh.ops.convex_hull(bm_obj, input=list(bm_obj.verts))
            unused_v = [g for g in ch_res.get("geom_interior", []) + ch_res.get("geom_unused", []) if isinstance(g, bmesh.types.BMVert)]
            if unused_v:
                bmesh.ops.delete(bm_obj, geom=unused_v, context="VERTS")
            # Remove any non-hull loose/interior faces
            hull_set = set(ch_res.get("geom", []))
            extra_f = [f for f in list(bm_obj.faces) if f not in hull_set]
            if extra_f:
                bmesh.ops.delete(bm_obj, geom=extra_f, context="FACES")
            bmesh.ops.recalc_face_normals(bm_obj, faces=list(bm_obj.faces))
        return len(bm_obj.faces) >= 4 and bm_obj.calc_volume(signed=True) > 1e-9

    attempts = 0
    while len(frags) < target_pieces and attempts < target_pieces * 4:
        attempts += 1
        # Split the largest fragment by vertex count
        frags.sort(key=lambda b: len(b.verts), reverse=True)
        src_bm = frags.pop(0)
        center, size = _bm_center_and_size(src_bm)
        # Pick dominant axis with deterministic perturbation
        axes = [(size.x, Vector((1, 0, 0))), (size.y, Vector((0, 1, 0))), (size.z, Vector((0, 0, 1)))]
        axes.sort(key=lambda x: x[0], reverse=True)
        base_n = axes[attempts % min(2, len(axes))][1]
        normal = (base_n + Vector((rng.uniform(-0.25, 0.25), rng.uniform(-0.25, 0.25), rng.uniform(-0.25, 0.25)))).normalized()
        plane_co = center + normal * rng.uniform(-0.08, 0.08) * max(0.05, size.length)

        bm_a = src_bm.copy()
        bm_b = src_bm.copy()

        bmesh.ops.bisect_plane(
            bm_a,
            geom=list(bm_a.verts) + list(bm_a.edges) + list(bm_a.faces),
            plane_co=plane_co,
            plane_no=normal,
            clear_outer=True,
            clear_inner=False,
        )
        bmesh.ops.bisect_plane(
            bm_b,
            geom=list(bm_b.verts) + list(bm_b.edges) + list(bm_b.faces),
            plane_co=plane_co,
            plane_no=normal,
            clear_outer=False,
            clear_inner=True,
        )

        ok_a = _cap_and_clean(bm_a)
        ok_b = _cap_and_clean(bm_b)
        if ok_a and ok_b:
            src_bm.free()
            frags.extend([bm_a, bm_b])
        else:
            bm_a.free()
            bm_b.free()
            frags.append(src_bm)

    piece_records: list[dict[str, Any]] = []
    for idx, bm_piece in enumerate(frags):
        _cap_and_clean(bm_piece)
        vol = float(bm_piece.calc_volume(signed=True))
        watertight = not any(e.is_boundary for e in bm_piece.edges)
        pname = f"piece_{idx:02d}-convcol"
        me = bpy.data.meshes.new(pname)
        bm_piece.to_mesh(me)
        bm_piece.free()
        obj = bpy.data.objects.new(pname, me)
        obj["rigid_body"] = True
        bpy.context.scene.collection.objects.link(obj)
        piece_records.append(
            {
                "name": pname,
                "faces": len(me.polygons),
                "verts": len(me.vertices),
                "volume_m3": round(vol, 6),
                "watertight": watertight,
            }
        )

    bpy.ops.export_scene.gltf(
        filepath=fractured_glb,
        export_format="GLB",
        export_apply=True,
        export_extras=True,
        export_draco_mesh_compression_enable=False,
    )

    manifest = {
        "ok": len(piece_records) >= 2 and all(p["volume_m3"] > 0 and p["watertight"] for p in piece_records),
        "intact_glb": intact_glb,
        "fractured_glb": fractured_glb,
        "piece_count": len(piece_records),
        "pieces": piece_records,
    }
    manifest_path = os.path.join(out_dir, "fracture_manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
    with open(report_json, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)


def generate_destructible_pair(
    input_glb: str,
    out_dir: str,
    *,
    pieces: int = 8,
    seed: int = 42,
) -> dict[str, Any]:
    """Generate intact.glb + fractured.glb (watertight -convcol convex pieces) + fracture_manifest.json."""
    if not os.path.isfile(input_glb):
        raise FileNotFoundError(f"Input GLB not found: {input_glb}")
    if not os.path.isfile(DEFAULT_BLENDER):
        raise FileNotFoundError(f"Blender binary not found: {DEFAULT_BLENDER}")

    abs_out = os.path.abspath(out_dir)
    os.makedirs(abs_out, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="fracture_") as tmp:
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
            "--_worker-fracture",
            "--input",
            os.path.abspath(input_glb),
            "--out-dir",
            abs_out,
            "--pieces",
            str(int(pieces)),
            "--seed",
            str(int(seed)),
            "--report",
            rep_json,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if proc.returncode != 0 or not os.path.isfile(rep_json):
            raise RuntimeError(
                f"Destructible fracture failed rc={proc.returncode}: {(proc.stderr or proc.stdout)[-800:]}"
            )
        with open(rep_json, "r", encoding="utf-8") as f:
            data = json.load(f)
        data["manifest_path"] = os.path.join(abs_out, "fracture_manifest.json")
        return data


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        raw = sys.argv
        argv = raw[raw.index("--") + 1 :] if "--" in raw else raw[1:]

    ap = argparse.ArgumentParser(description="Module M-C: Articulated & Destructible Physics")
    ap.add_argument("--_worker-fracture", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--input", required=True)
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--pieces", type=int, default=8)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--report", default="")
    args = ap.parse_args(argv)

    if args._worker_fracture:
        _blender_fracture_worker(args.input, args.out_dir, args.pieces, args.seed, args.report)
        return 0

    res = generate_destructible_pair(args.input, args.out_dir or os.path.dirname(args.input), pieces=args.pieces, seed=args.seed)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
