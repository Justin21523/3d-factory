#!/usr/bin/env python3
"""Blender 4.5.17 LTS headless dual-track master .glb exporter (DR-B2 Section 1.3).

Features:
  - Imports .blend, .glb, .gltf, .obj, or .fbx
  - Applies Rotation + Scale transforms (`transform_apply`)
  - Recalculates outward normals via `bmesh`
  - Grounds combined scene so world `min_z == 0.0`
  - Enforces collision suffixes (-colonly, -convcolonly, -boxcolonly, -col, -convcol)
    directly on `bpy.types.Object.name` (avoiding Godot godot#115869 mesh-only suffix bug)
    and attaches matching glTF node `extras`
  - Exports uncompressed master GLB (Draco disabled, tangents & extras enabled)

Can be invoked directly with `python3` (automatically spawns headless Blender 4.5)
or inside Blender (`blender --background --factory-startup --python ... -- ...`).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from typing import Any

DEFAULT_BLENDER = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")
COLLIDER_SUFFIXES = ("-convcolonly", "-boxcolonly", "-colonly", "-convcol", "-col")

SUFFIX_TO_EXTRAS: dict[str, dict[str, Any]] = {
    "-col": {"collider": "mesh", "visible": True},
    "-convcol": {"collider": "convex", "visible": True},
    "-colonly": {"collider": "mesh", "visible": False},
    "-convcolonly": {"collider": "convex", "visible": False},
    "-boxcolonly": {"collider": "box", "visible": False},
}

try:
    import bpy  # type: ignore
    import bmesh  # type: ignore
    from mathutils import Vector  # type: ignore
    IN_BLENDER = True
except ImportError:
    IN_BLENDER = False


def _find_suffix(name: str) -> str | None:
    for suf in COLLIDER_SUFFIXES:
        if name.endswith(suf):
            return suf
    return None


def _blender_import(input_path: str) -> None:
    ext = os.path.splitext(input_path)[1].lower()
    if ext == ".blend":
        bpy.ops.wm.open_mainfile(filepath=input_path)
        return
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=input_path)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=input_path)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=input_path)
    else:
        raise ValueError(f"Unsupported format '{ext}'")
    bpy.context.view_layer.update()


def _blender_export_master(
    input_path: str,
    out_glb: str,
    collider_objects: dict[str, str] | None = None,
    recalc_normals: bool = True,
    ground_to_zero: bool = True,
) -> dict[str, Any]:
    _blender_import(input_path)
    mesh_objs = [o for o in bpy.data.objects if o.type == "MESH"]
    if not mesh_objs:
        raise RuntimeError(f"No MESH objects found in {input_path}")

    # 1. Enforce collision suffixes on bpy.types.Object.name (avoids godot#115869)
    enforced_colliders: list[dict[str, str]] = []
    for obj in mesh_objs:
        # Remove Blender duplicate numeric suffix like ".001" if needed when checking suffix
        base_obj_name = obj.name.split(".")[0] if "." in obj.name and any(
            obj.name.split(".")[0].endswith(s) for s in COLLIDER_SUFFIXES
        ) else obj.name
        if base_obj_name != obj.name:
            obj.name = base_obj_name

        obj_suf = _find_suffix(obj.name)
        data_suf = _find_suffix(obj.data.name) if obj.data else None

        # Explicit override mapping takes precedence
        if collider_objects:
            for key, want_suf in collider_objects.items():
                if obj.name == key or obj.name.startswith(key) or (obj.data and obj.data.name == key):
                    if not obj.name.endswith(want_suf):
                        obj.name = f"{obj.name}{want_suf}"
                    obj_suf = want_suf
                    break

        if obj_suf is None and data_suf is not None:
            # Propagate suffix from mesh data name onto Object name (fixes godot#115869)
            stem = obj.name
            if not stem.endswith(data_suf):
                obj.name = f"{stem}{data_suf}"
            obj_suf = data_suf

        if obj_suf is not None and obj_suf in SUFFIX_TO_EXTRAS:
            for k, v in SUFFIX_TO_EXTRAS[obj_suf].items():
                obj[k] = v
            enforced_colliders.append({"object": obj.name, "suffix": obj_suf})

    # 2. Apply Rotation + Scale transforms on all mesh objects (make single-user data first)
    bpy.ops.object.select_all(action="DESELECT")
    for obj in mesh_objs:
        if obj.data and obj.data.users > 1:
            obj.data = obj.data.copy()
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
    bpy.context.view_layer.update()

    # 3. Recalculate outward face normals via bmesh
    if recalc_normals:
        for obj in mesh_objs:
            bm = bmesh.new()
            bm.from_mesh(obj.data)
            if len(bm.faces) > 0:
                bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
            bm.to_mesh(obj.data)
            bm.free()
            obj.data.update()

    # 4. Ground combined scene to world min_z == 0.0
    min_z = float("inf")
    for obj in mesh_objs:
        mat = obj.matrix_world
        for v in obj.data.vertices:
            wco = mat @ v.co
            if wco.z < min_z:
                min_z = wco.z

    shift_z = 0.0
    if ground_to_zero and min_z != float("inf") and abs(min_z) > 1e-7:
        shift_z = -min_z
        # Shift root objects (parents=None) so hierarchy stays intact
        shifted_roots = set()
        for obj in mesh_objs:
            root = obj
            while root.parent is not None:
                root = root.parent
            if root.name not in shifted_roots:
                root.location.z += shift_z
                shifted_roots.add(root.name)
        bpy.context.view_layer.update()

    # 5. Ensure every mesh has at least one UV layer
    for obj in mesh_objs:
        if len(obj.data.uv_layers) == 0:
            obj.data.uv_layers.new(name="UVMap")

    # 6. Export uncompressed asset_master.glb (Draco OFF, tangents ON, extras ON)
    os.makedirs(os.path.dirname(os.path.abspath(out_glb)), exist_ok=True)
    bpy.ops.export_scene.gltf(
        filepath=os.path.abspath(out_glb),
        export_format="GLB",
        export_apply=True,
        export_tangents=True,
        export_extras=True,
        export_draco_mesh_compression_enable=False,
    )

    return {
        "out_glb": os.path.abspath(out_glb),
        "mesh_objects": [o.name for o in mesh_objs],
        "enforced_colliders": enforced_colliders,
        "shift_z_m": round(shift_z, 6),
        "draco_enabled": False,
    }


def export_master_glb(
    input_path: str,
    out_glb: str,
    *,
    collider_objects: dict[str, str] | None = None,
    blender_bin: str = DEFAULT_BLENDER,
    timeout: int = 300,
) -> dict[str, Any]:
    """Run headless Blender 4.5 to export uncompressed master GLB."""
    if IN_BLENDER:
        return _blender_export_master(input_path, out_glb, collider_objects=collider_objects)

    if not os.path.isfile(blender_bin):
        raise FileNotFoundError(f"Blender binary not found: {blender_bin}")
    if not os.path.isfile(input_path):
        raise FileNotFoundError(f"Input asset not found: {input_path}")

    cmd = [
        blender_bin,
        "--background",
        "--factory-startup",
        "--python-exit-code",
        "1",
        "--python",
        os.path.realpath(__file__),
        "--",
        "--input",
        os.path.abspath(input_path),
        "--out",
        os.path.abspath(out_glb),
    ]
    if collider_objects:
        cmd += ["--collider-map", json.dumps(collider_objects)]

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0 or not os.path.isfile(out_glb):
        raise RuntimeError(f"blender_exporter failed rc={proc.returncode}:\n{proc.stdout}\n{proc.stderr}")

    for line in reversed(proc.stdout.splitlines()):
        if line.startswith("EXPORTER_OK "):
            return json.loads(line[len("EXPORTER_OK ") :])
    return {"out_glb": os.path.abspath(out_glb)}


def main() -> int:
    argv = sys.argv
    if IN_BLENDER:
        argv = argv[argv.index("--") + 1 :] if "--" in argv else []
    else:
        argv = argv[1:]

    ap = argparse.ArgumentParser(description="Blender 4.5 dual-track uncompressed master .glb exporter")
    ap.add_argument("--input", required=True, help="Source 3D asset (.blend/.glb/.gltf/.obj/.fbx)")
    ap.add_argument("--out", required=True, help="Output master .glb path (e.g. asset_master.glb)")
    ap.add_argument("--collider-map", default="", help="JSON dict mapping object name -> collider suffix")
    ap.add_argument("--blender", default=DEFAULT_BLENDER, help="Blender binary path")
    args = ap.parse_args(argv)

    cmap = json.loads(args.collider_map) if args.collider_map else None
    if IN_BLENDER:
        res = _blender_export_master(args.input, args.out, collider_objects=cmap)
        print("EXPORTER_OK " + json.dumps(res, ensure_ascii=False))
        return 0
    res = export_master_glb(args.input, args.out, collider_objects=cmap, blender_bin=args.blender)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
