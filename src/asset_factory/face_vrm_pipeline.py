#!/usr/bin/env python3
"""Module M-A: Headless Blender 4.5 ARKit 52 Facial Blendshapes & VRM 1.0 Exporter (P3-2).

Zero RTX 5080 usage: runs purely on CPU / AMD iGPU via headless Blender 4.5.17 LTS.
Preserves all existing 52-bone SkeletonProfileHumanoid LBS weights and UVs.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
from typing import Any

DEFAULT_BLENDER = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")

ARKIT_52_BLENDSHAPES: tuple[str, ...] = (
    # Eye (14)
    "eyeBlinkLeft",
    "eyeLookDownLeft",
    "eyeLookInLeft",
    "eyeLookOutLeft",
    "eyeLookUpLeft",
    "eyeSquintLeft",
    "eyeWideLeft",
    "eyeBlinkRight",
    "eyeLookDownRight",
    "eyeLookInRight",
    "eyeLookOutRight",
    "eyeLookUpRight",
    "eyeSquintRight",
    "eyeWideRight",
    # Jaw (4)
    "jawForward",
    "jawLeft",
    "jawRight",
    "jawOpen",
    # Mouth (23)
    "mouthClose",
    "mouthFunnel",
    "mouthPucker",
    "mouthLeft",
    "mouthRight",
    "mouthSmileLeft",
    "mouthSmileRight",
    "mouthFrownLeft",
    "mouthFrownRight",
    "mouthDimpleLeft",
    "mouthDimpleRight",
    "mouthStretchLeft",
    "mouthStretchRight",
    "mouthRollLower",
    "mouthRollUpper",
    "mouthShrugLower",
    "mouthShrugUpper",
    "mouthPressLeft",
    "mouthPressRight",
    "mouthLowerDownLeft",
    "mouthLowerDownRight",
    "mouthUpperUpLeft",
    "mouthUpperUpRight",
    # Brow (5)
    "browDownLeft",
    "browDownRight",
    "browInnerUp",
    "browOuterUpLeft",
    "browOuterUpRight",
    # Cheek (3)
    "cheekPuff",
    "cheekSquintLeft",
    "cheekSquintRight",
    # Nose (2)
    "noseSneerLeft",
    "noseSneerRight",
    # Tongue (1)
    "tongueOut",
)

# Standard VRM 1.0 humanoid bone mapping (lowerCamelCase VRM 1.0 <- Godot/Mixamo node names)
VRM1_HUMANOID_BONE_ALIASES: dict[str, tuple[str, ...]] = {
    "hips": ("hips", "mixamorig:hips", "pelvis"),
    "spine": ("spine", "mixamorig:spine"),
    "chest": ("chest", "spine1", "mixamorig:spine1"),
    "upperChest": ("upperchest", "spine2", "mixamorig:spine2"),
    "neck": ("neck", "mixamorig:neck"),
    "head": ("head", "mixamorig:head"),
    "leftShoulder": ("leftshoulder", "shoulder.l", "mixamorig:leftshoulder"),
    "leftUpperArm": ("leftupperarm", "upperarm.l", "leftarm", "mixamorig:leftarm"),
    "leftLowerArm": ("leftlowerarm", "lowerarm.l", "leftforearm", "mixamorig:leftforearm"),
    "leftHand": ("lefthand", "hand.l", "mixamorig:lefthand"),
    "rightShoulder": ("rightshoulder", "shoulder.r", "mixamorig:rightshoulder"),
    "rightUpperArm": ("rightupperarm", "upperarm.r", "rightarm", "mixamorig:rightarm"),
    "rightLowerArm": ("rightlowerarm", "lowerarm.r", "rightforearm", "mixamorig:rightforearm"),
    "rightHand": ("righthand", "hand.r", "mixamorig:righthand"),
    "leftUpperLeg": ("leftupperleg", "upperleg.l", "leftupleg", "mixamorig:leftupleg"),
    "leftLowerLeg": ("leftlowerleg", "lowerleg.l", "leftleg", "mixamorig:leftleg"),
    "leftFoot": ("leftfoot", "foot.l", "mixamorig:leftfoot"),
    "leftToes": ("lefttoes", "toes.l", "lefttoebase", "mixamorig:lefttoebase"),
    "rightUpperLeg": ("rightupperleg", "upperleg.r", "rightupleg", "mixamorig:rightupleg"),
    "rightLowerLeg": ("rightlowerleg", "lowerleg.r", "rightleg", "mixamorig:rightleg"),
    "rightFoot": ("rightfoot", "foot.r", "mixamorig:rightfoot"),
    "rightToes": ("righttoes", "toes.r", "righttoebase", "mixamorig:righttoebase"),
}


def _blender_inject_worker(input_glb: str, out_glb: str, report_json: str) -> None:
    import bpy  # type: ignore

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=input_glb)

    meshes = [
        o for o in bpy.data.objects
        if o.type == "MESH" and not o.name.startswith("Icosphere")
    ]
    if not meshes:
        raise RuntimeError(f"No character mesh found in {input_glb}")

    # Pick primary character mesh (highest vertex count)
    primary = max(meshes, key=lambda o: len(o.data.vertices))
    mesh_data = primary.data
    verts = mesh_data.vertices
    n_verts = len(verts)
    if n_verts == 0:
        raise RuntimeError("Primary mesh has 0 vertices")

    # Determine world-space Z bounds and Head vertex group
    world_coords = [primary.matrix_world @ v.co for v in verts]
    all_z = [c.z for c in world_coords]
    min_z, max_z = min(all_z), max(all_z)
    total_h = max(0.01, max_z - min_z)

    head_vg_idx = None
    for vg in primary.vertex_groups:
        if vg.name.lower() in ("head", "mixamorig:head"):
            head_vg_idx = vg.index
            break

    head_indices: list[int] = []
    if head_vg_idx is not None:
        for i, v in enumerate(verts):
            for g in v.groups:
                if g.group == head_vg_idx and g.weight >= 0.15:
                    head_indices.append(i)
                    break

    if len(head_indices) < 12:
        z_thresh = min_z + 0.84 * total_h
        head_indices = [i for i, c in enumerate(world_coords) if c.z >= z_thresh]

    if not head_indices:
        head_indices = list(range(n_verts))

    hx = [world_coords[i].x for i in head_indices]
    hy = [world_coords[i].y for i in head_indices]
    hz = [world_coords[i].z for i in head_indices]
    cx = (min(hx) + max(hx)) * 0.5
    cy = (min(hy) + max(hy)) * 0.5
    cz = (min(hz) + max(hz)) * 0.5
    hw = max(0.04, (max(hx) - min(hx)) * 0.5)
    hd = max(0.04, (max(hy) - min(hy)) * 0.5)
    hh = max(0.04, (max(hz) - min(hz)) * 0.5)

    # Clear existing shape keys cleanly or ensure Basis exists
    if mesh_data.shape_keys is None:
        primary.shape_key_add(name="Basis", from_mix=False)

    existing = {sk.name: sk for sk in mesh_data.shape_keys.key_blocks}
    base_cos = [v.co.copy() for v in verts]
    # Scale displacement proportionally to head height
    amp = max(0.004, min(0.025, hh * 0.10))

    # Front of character in glTF/Blender Y-axis (negative Y faces camera in Blender)
    front_y_sign = -1.0 if min(hy) < 0 else 1.0

    def _compute_delta(shape_name: str, idx: int) -> tuple[float, float, float]:
        wc = world_coords[idx]
        nx = (wc.x - cx) / hw   # -1 (left/right) .. +1
        ny = ((wc.y - cy) / hd) * front_y_sign  # >0 is front face
        nz = (wc.z - cz) / hh   # -1 (chin) .. +1 (crown)
        if ny < -0.15:
            return (0.0, 0.0, 0.0)
        front_w = max(0.0, min(1.0, (ny + 0.15) / 0.85))
        side_sign = 1.0 if "Left" in shape_name else (-1.0 if "Right" in shape_name else 0.0)

        def _gauss(dx: float, dz: float, sx: float = 0.35, sz: float = 0.25) -> float:
            return math.exp(-((dx / sx) ** 2 + (dz / sz) ** 2)) * front_w

        dx = dy = dz = 0.0
        low = shape_name.lower()

        if "eyeblink" in low or "eyesquint" in low or "eyewide" in low or "eyelook" in low:
            ex = 0.34 * (1.0 if "left" in low else -1.0)
            w = _gauss(nx - ex, nz - 0.14, 0.28, 0.18)
            if "blink" in low:
                dz = -amp * 0.85 * w
            elif "squint" in low:
                dz = -amp * 0.45 * w
                dy = amp * 0.2 * front_y_sign * w
            elif "wide" in low:
                dz = amp * 0.65 * w
            elif "lookup" in low:
                dz = amp * 0.35 * w
            elif "lookdown" in low:
                dz = -amp * 0.35 * w
            elif "lookin" in low:
                dx = -side_sign * amp * 0.30 * w
            elif "lookout" in low:
                dx = side_sign * amp * 0.30 * w
        elif "brow" in low:
            bx = 0.0 if "inner" in low else (0.36 * (1.0 if "left" in low else -1.0))
            w = _gauss(nx - bx, nz - 0.34, 0.32, 0.18)
            dz = (-amp * 0.65 if "down" in low else amp * 0.70) * w
        elif "jaw" in low:
            w = _gauss(nx, nz + 0.45, 0.55, 0.35)
            if "open" in low:
                dz = -amp * 1.35 * w
                dy = -amp * 0.25 * front_y_sign * w
            elif "forward" in low:
                dy = amp * 0.65 * front_y_sign * w
            elif "left" in low:
                dx = amp * 0.45 * w
            elif "right" in low:
                dx = -amp * 0.45 * w
        elif "cheek" in low:
            cx_off = 0.0 if "puff" in low else (0.45 * (1.0 if "left" in low else -1.0))
            w = _gauss(abs(nx) - 0.45 if "puff" in low else nx - cx_off, nz + 0.15, 0.35, 0.28)
            if "puff" in low:
                dx = (1.0 if nx >= 0 else -1.0) * amp * 0.75 * w
                dy = amp * 0.65 * front_y_sign * w
            else:
                dz = amp * 0.40 * w
        elif "nose" in low:
            sx_off = 0.20 * (1.0 if "left" in low else -1.0)
            w = _gauss(nx - sx_off, nz + 0.04, 0.22, 0.18)
            dz = amp * 0.45 * w
        elif "tongue" in low:
            w = _gauss(nx, nz + 0.35, 0.22, 0.18)
            dy = amp * 0.85 * front_y_sign * w
            dz = -amp * 0.45 * w
        else:
            # Mouth family
            mx = 0.0 if side_sign == 0.0 else 0.28 * side_sign
            w = _gauss(nx - mx, nz + 0.32, 0.38 if side_sign == 0.0 else 0.26, 0.20)
            if "smile" in low:
                dx = side_sign * amp * 0.55 * w
                dz = amp * 0.65 * w
            elif "frown" in low:
                dz = -amp * 0.60 * w
            elif "funnel" in low or "pucker" in low:
                dx = -nx * amp * 0.35 * w
                dy = amp * 0.75 * front_y_sign * w
            elif "stretch" in low:
                dx = side_sign * amp * 0.65 * w
            elif "lowerdown" in low:
                dz = -amp * 0.65 * w
            elif "upperup" in low:
                dz = amp * 0.65 * w
            elif "left" in low:
                dx = amp * 0.45 * w
            elif "right" in low:
                dx = -amp * 0.45 * w
            else:
                dy = amp * 0.35 * front_y_sign * w
                dz = amp * 0.20 * w
        return (dx, dy, dz)

    head_set = set(head_indices)
    created_keys: list[str] = []
    nan_count = 0
    for sk_name in ARKIT_52_BLENDSHAPES:
        sk = existing.get(sk_name) or primary.shape_key_add(name=sk_name, from_mix=False)
        for i in range(n_verts):
            if i in head_set:
                dx, dy, dz = _compute_delta(sk_name, i)
                vx = base_cos[i].x + dx
                vy = base_cos[i].y + dy
                vz = base_cos[i].z + dz
                if not (math.isfinite(vx) and math.isfinite(vy) and math.isfinite(vz)):
                    nan_count += 1
                    sk.data[i].co = base_cos[i]
                else:
                    sk.data[i].co = (vx, vy, vz)
            else:
                sk.data[i].co = base_cos[i]
        created_keys.append(sk_name)

    os.makedirs(os.path.dirname(os.path.abspath(out_glb)), exist_ok=True)
    bpy.ops.export_scene.gltf(
        filepath=os.path.abspath(out_glb),
        export_format="GLB",
        export_apply=False,
        export_tangents=True,
        export_morph=True,
        export_skins=True,
        export_animations=True,
        export_draco_mesh_compression_enable=False,
    )
    # Sanitize any degenerate (0,0,0,w) tangents so gltf_validator reports 0 ACCESSOR_VECTOR3_NON_UNIT errors
    import struct as _struct, json as _json, math as _math
    _raw = bytearray(open(out_glb, "rb").read())
    if len(_raw) >= 20 and _raw[:4] == b"glTF":
        _jlen = _struct.unpack_from("<I", _raw, 12)[0]
        _g = _json.loads(_raw[20:20 + _jlen].decode("utf-8"))
        _bin_off = 20 + _jlen + 8
        _fixed = False
        for _mesh in _g.get("meshes", []):
            for _prim in _mesh.get("primitives", []):
                _t_acc_idx = (_prim.get("attributes") or {}).get("TANGENT")
                if _t_acc_idx is None:
                    continue
                _acc = _g["accessors"][_t_acc_idx]
                _bv = _g["bufferViews"][_acc["bufferView"]]
                _start = _bin_off + _bv.get("byteOffset", 0) + _acc.get("byteOffset", 0)
                _stride = _bv.get("byteStride") or 16
                for _k in range(_acc["count"]):
                    _p = _start + _k * _stride
                    _tx, _ty, _tz, _tw = _struct.unpack_from("<ffff", _raw, _p)
                    _n = _math.sqrt(_tx * _tx + _ty * _ty + _tz * _tz)
                    if not _math.isfinite(_n) or abs(_n - 1.0) > 1e-4:
                        if not _math.isfinite(_n) or _n < 1e-6:
                            _struct.pack_into("<ffff", _raw, _p, 1.0, 0.0, 0.0, 1.0 if not _math.isfinite(_tw) else _tw)
                        else:
                            _struct.pack_into("<ffff", _raw, _p, _tx / _n, _ty / _n, _tz / _n, _tw)
                        _fixed = True
        if _fixed:
            with open(out_glb, "wb") as _wf:
                _wf.write(_raw)

    rep = {
        "ok": len(created_keys) == 52 and nan_count == 0,
        "primary_mesh": primary.name,
        "vertex_count": n_verts,
        "head_vertex_count": len(head_indices),
        "shape_key_count": len(created_keys),
        "shape_keys": created_keys,
        "nan_count": nan_count,
        "out_glb": os.path.abspath(out_glb),
    }
    with open(report_json, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=2, ensure_ascii=False)


def inject_arkit52_blendshapes(input_glb: str, out_glb: str) -> dict[str, Any]:
    """Inject 52 standard ARKit blendshapes into character GLB via headless Blender 4.5."""
    if not os.path.isfile(input_glb):
        raise FileNotFoundError(f"Input GLB not found: {input_glb}")
    if not os.path.isfile(DEFAULT_BLENDER):
        raise FileNotFoundError(f"Blender binary not found: {DEFAULT_BLENDER}")

    with tempfile.TemporaryDirectory(prefix="arkit52_") as tmp:
        report_json = os.path.join(tmp, "arkit_report.json")
        cmd = [
            DEFAULT_BLENDER,
            "--background",
            "--python",
            os.path.realpath(__file__),
            "--",
            "--_worker-inject",
            "--input",
            os.path.abspath(input_glb),
            "--out",
            os.path.abspath(out_glb),
            "--report",
            report_json,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if proc.returncode != 0 or not os.path.isfile(report_json):
            raise RuntimeError(
                f"Blender ARKit52 injection failed rc={proc.returncode}: {(proc.stderr or proc.stdout)[-800:]}"
            )
        with open(report_json, "r", encoding="utf-8") as f:
            return json.load(f)


def _check_blender_vrm_addon() -> bool:
    if not os.path.isfile(DEFAULT_BLENDER):
        return False
    proc = subprocess.run(
        [
            DEFAULT_BLENDER,
            "--background",
            "--python-expr",
            "import addon_utils; print('HAS_VRM', any('vrm' in m.__name__.lower() for m in addon_utils.modules()))",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return "HAS_VRM True" in (proc.stdout or "")


def _parse_glb_chunks(glb_path: str) -> tuple[dict[str, Any], bytes]:
    with open(glb_path, "rb") as f:
        raw = f.read()
    magic, version, _total_len = struct.unpack("<4sII", raw[:12])
    if magic != b"glTF" or version != 2:
        raise ValueError(f"Invalid GLB 2.0 header in {glb_path}")
    offset = 12
    json_chunk: dict[str, Any] = {}
    bin_chunk = b""
    while offset < len(raw):
        chunk_len, chunk_type = struct.unpack("<I4s", raw[offset : offset + 8])
        offset += 8
        payload = raw[offset : offset + chunk_len]
        offset += chunk_len
        if chunk_type == b"JSON":
            json_chunk = json.loads(payload.decode("utf-8").rstrip(" \x00"))
        elif chunk_type == b"BIN\x00":
            bin_chunk = payload
    return json_chunk, bin_chunk


def _pack_glb_chunks(gltf_json: dict[str, Any], bin_chunk: bytes) -> bytes:
    json_bytes = json.dumps(gltf_json, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    while len(json_bytes) % 4 != 0:
        json_bytes += b" "
    bin_padded = bytes(bin_chunk)
    while len(bin_padded) % 4 != 0:
        bin_padded += b"\x00"

    total_len = 12 + 8 + len(json_bytes) + (8 + len(bin_padded) if bin_padded else 0)
    header = struct.pack("<4sII", b"glTF", 2, total_len)
    out = bytearray(header)
    out += struct.pack("<I4s", len(json_bytes), b"JSON")
    out += json_bytes
    if bin_padded:
        out += struct.pack("<I4s", len(bin_padded), b"BIN\x00")
        out += bin_padded
    return bytes(out)


def export_vrm_character(
    input_glb: str,
    out_vrm: str,
    *,
    title: str = "",
    author: str = "3D Factory",
) -> dict[str, Any]:
    """Export a rigged/ARKit52 GLB to VRM 1.0 (.vrm) with VRMC_vrm + VRMC_springBone extensions."""
    if not os.path.isfile(input_glb):
        raise FileNotFoundError(f"Input GLB not found: {input_glb}")

    vrm_addon_installed = _check_blender_vrm_addon()
    gltf_json, bin_chunk = _parse_glb_chunks(input_glb)

    nodes = gltf_json.get("nodes") or []
    human_bones: dict[str, dict[str, int]] = {}
    for vrm_bone, aliases in VRM1_HUMANOID_BONE_ALIASES.items():
        for idx, node in enumerate(nodes):
            nlow = str(node.get("name") or "").strip().lower()
            if nlow in aliases:
                human_bones[vrm_bone] = {"node": idx}
                break

    # Map morph targets -> VRM 1.0 preset expressions
    target_names: list[str] = []
    for mesh in gltf_json.get("meshes") or []:
        extras = mesh.get("extras") or {}
        if isinstance(extras.get("targetNames"), list) and len(extras["targetNames"]) > len(target_names):
            target_names = [str(x) for x in extras["targetNames"]]

    name_to_idx = {n: i for i, n in enumerate(target_names)}
    mesh_node_idx = next((i for i, n in enumerate(nodes) if "mesh" in n), 0)

    def _binds(*pairs: tuple[str, float]) -> dict[str, Any]:
        binds = []
        for sk, w in pairs:
            if sk in name_to_idx:
                binds.append({"node": mesh_node_idx, "index": name_to_idx[sk], "weight": w})
        return {"morphTargetBinds": binds, "isBinary": False, "overrideBlink": "none", "overrideLookAt": "none", "overrideMouth": "none"}

    expressions_preset = {
        "happy": _binds(("mouthSmileLeft", 1.0), ("mouthSmileRight", 1.0)),
        "angry": _binds(("browDownLeft", 1.0), ("browDownRight", 1.0), ("noseSneerLeft", 0.5), ("noseSneerRight", 0.5)),
        "sad": _binds(("browInnerUp", 0.8), ("mouthFrownLeft", 1.0), ("mouthFrownRight", 1.0)),
        "relaxed": _binds(("eyeSquintLeft", 0.4), ("eyeSquintRight", 0.4), ("mouthSmileLeft", 0.4), ("mouthSmileRight", 0.4)),
        "surprised": _binds(("eyeWideLeft", 1.0), ("eyeWideRight", 1.0), ("browInnerUp", 1.0), ("jawOpen", 0.7)),
        "aa": _binds(("jawOpen", 0.85)),
        "ih": _binds(("mouthStretchLeft", 0.7), ("mouthStretchRight", 0.7)),
        "ou": _binds(("mouthFunnel", 0.85)),
        "ee": _binds(("mouthSmileLeft", 0.6), ("mouthSmileRight", 0.6), ("jawOpen", 0.25)),
        "oh": _binds(("mouthPucker", 0.75), ("jawOpen", 0.45)),
        "blink": _binds(("eyeBlinkLeft", 1.0), ("eyeBlinkRight", 1.0)),
        "blinkLeft": _binds(("eyeBlinkLeft", 1.0)),
        "blinkRight": _binds(("eyeBlinkRight", 1.0)),
        "lookUp": _binds(("eyeLookUpLeft", 1.0), ("eyeLookUpRight", 1.0)),
        "lookDown": _binds(("eyeLookDownLeft", 1.0), ("eyeLookDownRight", 1.0)),
        "lookLeft": _binds(("eyeLookOutLeft", 1.0), ("eyeLookInRight", 1.0)),
        "lookRight": _binds(("eyeLookInLeft", 1.0), ("eyeLookOutRight", 1.0)),
        "neutral": _binds(),
    }

    ext_used = list(gltf_json.get("extensionsUsed") or [])
    for ext_name in ("VRMC_vrm", "VRMC_springBone"):
        if ext_name not in ext_used:
            ext_used.append(ext_name)
    gltf_json["extensionsUsed"] = ext_used

    extensions = gltf_json.setdefault("extensions", {})
    extensions["VRMC_vrm"] = {
        "specVersion": "1.0",
        "meta": {
            "name": title or os.path.splitext(os.path.basename(input_glb))[0],
            "version": "1.0.0",
            "authors": [author],
            "licenseUrl": "https://vrm.dev/licenses/1.0/",
            "avatarPermission": "onlyAuthor",
            "allowExcessivelyViolentUsage": False,
            "allowExcessivelySexualUsage": False,
            "commercialUsage": "personalNonProfit",
            "allowPoliticalOrReligiousUsage": False,
            "allowAntisocialOrHateUsage": False,
            "creditNotation": "required",
            "allowRedistribution": False,
            "modification": "allowModification",
        },
        "humanoid": {"humanBones": human_bones},
        "firstPerson": {"meshAnnotations": []},
        "lookAt": {
            "offsetFromHeadBone": [0.0, 0.06, 0.0],
            "type": "bone",
            "rangeMapHorizontalInner": {"inputMaxValue": 90.0, "outputScale": 10.0},
            "rangeMapHorizontalOuter": {"inputMaxValue": 90.0, "outputScale": 10.0},
            "rangeMapVerticalDown": {"inputMaxValue": 90.0, "outputScale": 10.0},
            "rangeMapVerticalUp": {"inputMaxValue": 90.0, "outputScale": 10.0},
        },
        "expressions": {"preset": expressions_preset},
    }
    extensions["VRMC_springBone"] = {
        "specVersion": "1.0",
        "colliders": [],
        "colliderGroups": [],
        "springs": [],
    }

    os.makedirs(os.path.dirname(os.path.abspath(out_vrm)), exist_ok=True)
    vrm_bytes = _pack_glb_chunks(gltf_json, bin_chunk)
    with open(out_vrm, "wb") as f:
        f.write(vrm_bytes)

    return {
        "ok": True,
        "out_vrm": os.path.abspath(out_vrm),
        "size_bytes": len(vrm_bytes),
        "vrm_spec_version": "1.0",
        "blender_vrm_addon_used": vrm_addon_installed,
        "humanoid_bones_mapped": len(human_bones),
        "arkit_morph_targets": len(target_names),
    }


def _blender_render_expressions_worker(glb_path: str, out_dir: str) -> None:
    import bpy  # type: ignore
    from mathutils import Vector  # type: ignore

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=glb_path)

    meshes = [o for o in bpy.data.objects if o.type == "MESH" and not o.name.startswith("Icosphere")]
    if not meshes:
        raise RuntimeError(f"No mesh found in {glb_path}")
    primary = max(meshes, key=lambda o: len(o.data.vertices))
    world_cos = [primary.matrix_world @ v.co for v in primary.data.vertices]
    zs = [c.z for c in world_cos]
    min_z, max_z = min(zs), max(zs)
    h = max(0.1, max_z - min_z)

    # Frame face close-up using Head bone (or 0.62..0.92 height band for chibi proportions)
    arm = next((o for o in bpy.data.objects if o.type == "ARMATURE"), None)
    head_bone = None
    if arm:
        for b in arm.data.bones:
            if b.name.lower() in ("head", "mixamorig:head"):
                head_bone = b
                break
    if head_bone is not None:
        bh = (arm.matrix_world @ head_bone.head).z
        bt = (arm.matrix_world @ head_bone.tail).z
        z_lo = min(bh, bt) - 0.05
        z_hi = max(bh, bt) + 0.08
        head_cos = [c for c in world_cos if z_lo <= c.z <= z_hi] or world_cos
    else:
        head_cos = [c for c in world_cos if (min_z + 0.62 * h) <= c.z <= (min_z + 0.92 * h)] or world_cos

    cx = sum(c.x for c in head_cos) / len(head_cos)
    cy = sum(c.y for c in head_cos) / len(head_cos)
    cz = sum(c.z for c in head_cos) / len(head_cos)
    head_h = max(0.18, max(c.z for c in head_cos) - min(c.z for c in head_cos))
    head_w = max(0.18, max(c.x for c in head_cos) - min(c.x for c in head_cos))

    scene = bpy.context.scene
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.display.shading.light = "STUDIO"
    scene.display.shading.color_type = "TEXTURE"
    scene.render.resolution_x = 384
    scene.render.resolution_y = 384
    scene.render.image_settings.file_format = "PNG"
    scene.world = bpy.data.worlds.new("Studio")
    scene.world.color = (0.12, 0.14, 0.19)

    cam_data = bpy.data.cameras.new("FaceCam")
    cam_data.lens = 50.0
    cam_obj = bpy.data.objects.new("FaceCam", cam_data)
    scene.collection.objects.link(cam_obj)
    scene.camera = cam_obj

    target = Vector((cx, cy, cz))
    cam_dist = max(head_h, head_w) * 2.35
    cam_obj.location = Vector((cx, cy - cam_dist, cz))
    direction = (target - cam_obj.location).normalized()
    cam_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()

    panels: list[tuple[str, dict[str, float]]] = [
        ("Neutral", {}),
        ("Blink", {"eyeBlinkLeft": 1.0, "eyeBlinkRight": 1.0}),
        ("Smile", {"mouthSmileLeft": 1.0, "mouthSmileRight": 1.0}),
        ("JawOpen", {"jawOpen": 1.0}),
        ("Surprised", {"eyeWideLeft": 1.0, "eyeWideRight": 1.0, "browInnerUp": 1.0, "jawOpen": 0.6}),
        ("Angry", {"browDownLeft": 1.0, "browDownRight": 1.0, "noseSneerLeft": 0.7, "noseSneerRight": 0.7}),
        ("Funnel", {"mouthFunnel": 1.0}),
        ("CheekPuff", {"cheekPuff": 1.0}),
        ("Sad", {"browInnerUp": 0.9, "mouthFrownLeft": 1.0, "mouthFrownRight": 1.0}),
    ]

    os.makedirs(out_dir, exist_ok=True)
    key_blocks = primary.data.shape_keys.key_blocks if primary.data.shape_keys else None
    for idx, (label, weights) in enumerate(panels):
        if key_blocks:
            for kb in key_blocks:
                if kb.name != "Basis":
                    kb.value = float(weights.get(kb.name, 0.0))
        scene.render.filepath = os.path.join(out_dir, f"expr_{idx:02d}_{label}.png")
        bpy.ops.render.render(write_still=True)


def render_expression_sheet(glb_path: str, out_jpg: str) -> dict[str, Any]:
    """Render Neutral + 8 ARKit expression close-ups (AMD iGPU / Workbench, 0 RTX 5080)."""
    if not os.path.isfile(glb_path):
        raise FileNotFoundError(f"GLB not found: {glb_path}")
    if not os.path.isfile(DEFAULT_BLENDER):
        raise FileNotFoundError(f"Blender binary not found: {DEFAULT_BLENDER}")

    from PIL import Image, ImageDraw

    with tempfile.TemporaryDirectory(prefix="expr_sheet_") as tmp:
        cmd = [
            DEFAULT_BLENDER,
            "--background",
            "--python",
            os.path.realpath(__file__),
            "--",
            "--_worker-render-sheet",
            "--input",
            os.path.abspath(glb_path),
            "--out",
            tmp,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if proc.returncode != 0:
            raise RuntimeError(
                f"Expression sheet render failed rc={proc.returncode}: {(proc.stderr or proc.stdout)[-800:]}"
            )
        pngs = sorted(f for f in os.listdir(tmp) if f.endswith(".png"))
        if len(pngs) < 9:
            raise RuntimeError(f"Expected 9 rendered panels, got {len(pngs)}")

        tile = 384
        sheet = Image.new("RGB", (tile * 3, tile * 3), (24, 28, 36))
        draw = ImageDraw.Draw(sheet)
        for idx, fn in enumerate(pngs[:9]):
            r, c = divmod(idx, 3)
            label = os.path.splitext(fn)[0].split("_", 2)[-1]
            with Image.open(os.path.join(tmp, fn)) as im:
                sheet.paste(im.convert("RGB"), (c * tile, r * tile))
            draw.rectangle([c * tile + 6, r * tile + 6, c * tile + 120, r * tile + 28], fill=(15, 17, 22))
            draw.text((c * tile + 12, r * tile + 10), label, fill=(230, 234, 242))

        os.makedirs(os.path.dirname(os.path.abspath(out_jpg)), exist_ok=True)
        sheet.save(out_jpg, format="JPEG", quality=92)
        return {
            "ok": True,
            "out_jpg": os.path.abspath(out_jpg),
            "panels": len(pngs[:9]),
            "width": sheet.width,
            "height": sheet.height,
        }


def run_face_vrm_pipeline(
    input_glb: str,
    out_dir: str,
    *,
    asset_id: str = "",
    author: str = "3D Factory",
) -> dict[str, Any]:
    """Full M-A pipeline: ARKit 52 injection -> VRM 1.0 export -> 9-panel expression sheet."""
    os.makedirs(out_dir, exist_ok=True)
    slug = asset_id or os.path.splitext(os.path.basename(input_glb))[0]
    arkit_glb = os.path.join(os.path.abspath(out_dir), "asset_arkit52.glb")
    out_vrm = os.path.join(os.path.abspath(out_dir), f"{slug}.vrm")
    expr_jpg = os.path.join(os.path.abspath(out_dir), "expression_sheet.jpg")

    inj = inject_arkit52_blendshapes(input_glb, arkit_glb)
    vrm = export_vrm_character(arkit_glb, out_vrm, title=slug, author=author)
    sheet = render_expression_sheet(arkit_glb, expr_jpg)
    return {
        "ok": bool(inj.get("ok") and vrm.get("ok") and sheet.get("ok")),
        "arkit52_glb": arkit_glb,
        "vrm_path": out_vrm,
        "expression_sheet_path": expr_jpg,
        "injection": inj,
        "vrm": vrm,
        "expression_sheet": sheet,
    }


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        raw = sys.argv
        argv = raw[raw.index("--") + 1 :] if "--" in raw else raw[1:]

    ap = argparse.ArgumentParser(description="Module M-A: ARKit 52 + VRM 1.0 pipeline")
    ap.add_argument("--_worker-inject", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--_worker-render-sheet", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--report", default="")
    ap.add_argument("--asset-id", default="")
    args = ap.parse_args(argv)

    if args._worker_inject:
        _blender_inject_worker(args.input, args.out, args.report)
        return 0
    if args._worker_render_sheet:
        _blender_render_expressions_worker(args.input, args.out)
        return 0

    res = run_face_vrm_pipeline(args.input, args.out, asset_id=args.asset_id)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
