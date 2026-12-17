#!/usr/bin/env python3
"""Part 1: 3D Proactive Asset Doctor & Self-Healing Repair Engine (P3-4A-Plus).

Provides:
  - diagnose_asset(asset_dir, use_llm=False) -> diagnosis_report.json
  - auto_repair_asset(glb_path, out_glb, actions=None) -> headless Blender 4.5 mesh/UV/tangent heal
  - rescue_difficult_character_rig(raw_mesh_glb, out_glb, rig_type="humanoid") -> clean 22-bone
    distance-falloff LBS rig + idle/walk NLA animations (rescues wide-robe / chibi characters)
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import subprocess
import sys
import tempfile
import urllib.request
from typing import Any

_REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

DEFAULT_BLENDER = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _read_json(path: str) -> dict[str, Any] | None:
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def detect_robe_sticking(glb_path: str) -> dict[str, Any]:
    """Quantify wide-robe / leg skinning sticking below pelvis (DR-B3).

    Computes below-pelvis ratios:
      - webbing_ratio (> 0.08): vertices influenced > 0.15 by BOTH left & right leg bones
      - cross_bleed_ratio (> 0.05): vertices on one side of X=center with > 0.15 weight on opposite leg
      - center_wall_ratio (> 0.08): vertices near |x - cx| < 0.04 * width_x below pelvis
    """
    import struct

    if not os.path.isfile(glb_path):
        return {"ok": False, "error": f"GLB not found: {glb_path}"}
    with open(glb_path, "rb") as rf:
        raw = rf.read()
    if len(raw) < 20 or raw[:4] != b"glTF":
        return {"ok": False, "error": "Invalid GLB header"}
    jlen = struct.unpack_from("<I", raw, 12)[0]
    gltf = json.loads(raw[20 : 20 + jlen].decode("utf-8"))
    bin_off = 20 + jlen + 8

    def _read_accessor(acc_idx: int) -> list[tuple[float, ...]]:
        acc = gltf["accessors"][acc_idx]
        bv = gltf["bufferViews"][acc["bufferView"]]
        start = bin_off + bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
        ctype = acc["componentType"]
        atype = acc["type"]
        ncomp = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}[atype]
        fmt_ch = {5126: "f", 5123: "H", 5121: "B", 5125: "I"}[ctype]
        csize = struct.calcsize(fmt_ch)
        stride = bv.get("byteStride") or (ncomp * csize)
        out = []
        for k in range(acc["count"]):
            p = start + k * stride
            out.append(struct.unpack_from("<" + fmt_ch * ncomp, raw, p))
        return out

    nodes = gltf.get("nodes", [])
    skins = gltf.get("skins", [])
    left_joints: set[int] = set()
    right_joints: set[int] = set()
    if skins:
        for j_pos, n_idx in enumerate(skins[0].get("joints", [])):
            jname = str(nodes[n_idx].get("name") or "").lower()
            if any(k in jname for k in ("upleg", "upperleg", "lowerleg", "thigh", "shin", "calf", "foot", "toe", "leg")):
                if "left" in jname or jname.endswith(".l") or "_l" in jname:
                    left_joints.add(j_pos)
                elif "right" in jname or jname.endswith(".r") or "_r" in jname:
                    right_joints.add(j_pos)

    all_pos: list[tuple[float, float, float]] = []
    all_j: list[tuple[int, int, int, int]] = []
    all_w: list[tuple[float, float, float, float]] = []
    for mesh in gltf.get("meshes", []):
        for prim in mesh.get("primitives", []):
            attrs = prim.get("attributes") or {}
            if "POSITION" not in attrs:
                continue
            pos = _read_accessor(attrs["POSITION"])
            all_pos.extend((float(p[0]), float(p[1]), float(p[2])) for p in pos)
            if "JOINTS_0" in attrs and "WEIGHTS_0" in attrs:
                js = _read_accessor(attrs["JOINTS_0"])
                ws = _read_accessor(attrs["WEIGHTS_0"])
                all_j.extend((int(j[0]), int(j[1]), int(j[2]), int(j[3])) for j in js)
                all_w.extend((float(w[0]), float(w[1]), float(w[2]), float(w[3])) for w in ws)
            else:
                all_j.extend([(0, 0, 0, 0)] * len(pos))
                all_w.extend([(0.0, 0.0, 0.0, 0.0)] * len(pos))

    if not all_pos:
        return {"ok": True, "below_pelvis_verts": 0, "webbing_ratio": 0.0, "cross_bleed_ratio": 0.0, "center_wall_ratio": 0.0, "sticking_detected": False}

    xs = [p[0] for p in all_pos]
    ys = [p[1] for p in all_pos]  # glTF Y-up
    min_y, max_y = min(ys), max(ys)
    h = max(0.1, max_y - min_y)
    pelvis_y = min_y + 0.48 * h
    cx = 0.5 * (min(xs) + max(xs))
    wx = max(0.1, max(xs) - min(xs))

    below = 0
    webbing = 0
    cross_bleed = 0
    center_wall = 0
    for idx, (vx, vy, _vz) in enumerate(all_pos):
        if vy >= pelvis_y:
            continue
        below += 1
        if abs(vx - cx) < 0.04 * wx:
            center_wall += 1
        wl = 0.0
        wr = 0.0
        for jid, wt in zip(all_j[idx], all_w[idx]):
            if jid in left_joints:
                wl += wt
            elif jid in right_joints:
                wr += wt
        if wl > 0.15 and wr > 0.15:
            webbing += 1
        if (vx > cx + 0.02 and wr > 0.15) or (vx < cx - 0.02 and wl > 0.15):
            cross_bleed += 1

    denom = max(1, below)
    web_r = round(webbing / denom, 4)
    cb_r = round(cross_bleed / denom, 4)
    cw_r = round(center_wall / denom, 4)
    detected = (web_r > 0.08) or (cb_r > 0.05) or (cw_r > 0.08)
    return {
        "ok": True,
        "below_pelvis_verts": below,
        "webbing_ratio": web_r,
        "cross_bleed_ratio": cb_r,
        "center_wall_ratio": cw_r,
        "sticking_detected": detected,
        "thresholds": {"webbing": 0.08, "cross_bleed": 0.05, "center_wall": 0.08},
    }


def diagnose_asset(
    asset_dir: str,
    *,
    use_llm: bool = False,
    llm_endpoint: str = "http://127.0.0.1:8082/v1/chat/completions",
) -> dict[str, Any]:
    """Analyze Tier-1 QC, Tier-2 VLM, job_state & GLB metadata into diagnosis_report.json."""
    abs_dir = os.path.abspath(asset_dir)
    if not os.path.isdir(abs_dir):
        raise FileNotFoundError(f"Asset directory not found: {abs_dir}")

    t1 = _read_json(os.path.join(abs_dir, "tier1_qc_report.json")) or {}
    t2 = _read_json(os.path.join(abs_dir, "tier2_vlm_audit.json")) or {}
    js = _read_json(os.path.join(abs_dir, "job_state.json")) or {}

    issues: dict[str, list[str]] = {
        "mesh_topology": [],
        "uv_texture": [],
        "rigging": [],
        "motion": [],
    }
    recommended_actions: list[str] = []

    failed_gates = (t1.get("gate_summary") or {}).get("failed_gates") or []
    fail_reasons = t1.get("fail_reasons") or []
    warnings = t1.get("warnings") or []

    for fg in failed_gates:
        if fg in ("G1_manifold_topology", "G2_normal_orientation", "G3_degenerate_geometry", "G4_floating_fragments"):
            issues["mesh_topology"].append(fg)
            if "repair_mesh_and_tangents" not in recommended_actions:
                recommended_actions.append("repair_mesh_and_tangents")
        elif fg in ("G6_uv_integrity_and_utilization", "G9_gltf2_spec_and_extension_contract"):
            issues["uv_texture"].append(fg)
            if "repair_mesh_and_tangents" not in recommended_actions:
                recommended_actions.append("repair_mesh_and_tangents")
            if "repack_uv_and_rebake" not in recommended_actions and fg.startswith("G6"):
                recommended_actions.append("repack_uv_and_rebake")
        elif fg == "G7_skin_weight_integrity":
            issues["rigging"].append(fg)
            if "fallback_cage_or_generic_rig" not in recommended_actions:
                recommended_actions.append("fallback_cage_or_generic_rig")

    for r in fail_reasons:
        low = str(r).lower()
        if "non_manifold" in low or "boundary" in low or "fragment" in low:
            if r not in issues["mesh_topology"]:
                issues["mesh_topology"].append(r)
            if "repair_mesh_and_tangents" not in recommended_actions:
                recommended_actions.append("repair_mesh_and_tangents")
        elif "uv" in low or "tangent" in low:
            if r not in issues["uv_texture"]:
                issues["uv_texture"].append(r)
            if "repair_mesh_and_tangents" not in recommended_actions:
                recommended_actions.append("repair_mesh_and_tangents")

    last_err = str(js.get("last_error") or "")
    if "m12d_hero_failed" in last_err or "rig" in last_err.lower():
        issues["rigging"].append(last_err[:240])
        if "fallback_cage_or_generic_rig" not in recommended_actions:
            recommended_actions.append("fallback_cage_or_generic_rig")

    if t2 and not t2.get("overall_pass"):
        v = t2.get("verdict") or {}
        if not v.get("pbr_texture_cleanliness", True):
            issues["uv_texture"].append("vlm: pbr_texture_cleanliness=False")
        if not v.get("semantic_alignment", True) or not v.get("structural_integrity", True):
            issues["mesh_topology"].append("vlm: structural/semantic defect")
            if "regenerate_with_prompt_patch" not in recommended_actions:
                recommended_actions.append("regenerate_with_prompt_patch")

    for w in warnings:
        if "uv_utilization_low" in str(w):
            issues["uv_texture"].append(str(w))

    # Locate candidate GLBs & run DR-B3 robe-sticking detector
    glbs = []
    for dp, _dns, fns in os.walk(abs_dir):
        for fn in sorted(fns):
            if fn.lower().endswith(".glb"):
                glbs.append(os.path.join(dp, fn))
    primary_glb = next((g for g in glbs if os.path.basename(g) == "asset_master.glb"), glbs[0] if glbs else None)
    robe_sticking = detect_robe_sticking(primary_glb) if primary_glb else None
    advisory_notes: list[str] = []
    t1_g7_pass = any(
        g.get("id") == "G7_skin_weight_integrity" and g.get("status") == "PASS"
        for g in (t1.get("gates") or [])
    )
    is_published = str(js.get("status") or "").upper() == "PUBLISHED"
    if robe_sticking and robe_sticking.get("sticking_detected"):
        msg = f"WIDE_ROBE_OR_SKIRT (webbing={robe_sticking['webbing_ratio']}, cross_bleed={robe_sticking['cross_bleed_ratio']}, center_wall={robe_sticking['center_wall_ratio']})"
        if t1_g7_pass and is_published:
            robe_sticking["advisory"] = True
            advisory_notes.append(f"advisory: {msg} (G7 PASS & PUBLISHED)")
        else:
            robe_sticking["advisory"] = False
            issues["rigging"].append(msg)
            if "fallback_cage_or_generic_rig" not in recommended_actions:
                recommended_actions.append("fallback_cage_or_generic_rig")

    llm_note = None
    if use_llm:
        try:
            payload = json.dumps(
                {
                    "model": "llm-local/iq3s",
                    "messages": [
                        {"role": "system", "content": "Give a 1-sentence 3D asset repair recommendation in Traditional Chinese."},
                        {"role": "user", "content": json.dumps({"issues": issues, "actions": recommended_actions}, ensure_ascii=False)},
                    ],
                    "max_tokens": 120,
                    "temperature": 0.1,
                }
            ).encode("utf-8")
            req = urllib.request.Request(llm_endpoint, data=payload, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            llm_note = data["choices"][0]["message"]["content"].strip()
        except Exception:
            llm_note = None

    healthy = not any(issues.values()) and (t1.get("passed") is True)
    report = {
        "ok": True,
        "diagnosed_at": _now_iso(),
        "asset_dir": abs_dir,
        "asset_id": js.get("asset_id") or os.path.basename(abs_dir),
        "status": js.get("status") or ("PUBLISHED" if healthy else "NEEDS_REPAIR"),
        "healthy": healthy,
        "issues": issues,
        "robe_sticking": robe_sticking,
        "advisory_notes": advisory_notes,
        "recommended_actions": recommended_actions,
        "available_glbs": glbs[:20],
        "llm_advisor_note": llm_note,
    }
    out_path = os.path.join(abs_dir, "diagnosis_report.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    report["report_path"] = out_path
    return report


def _blender_repair_worker(
    input_glb: str,
    out_glb: str,
    repack_uv: bool,
    report_json: str,
) -> None:
    import bmesh  # type: ignore
    import bpy  # type: ignore

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=input_glb)

    meshes = [o for o in bpy.data.objects if o.type == "MESH" and not o.name.startswith("Icosphere")]
    if not meshes:
        raise RuntimeError(f"No mesh found in {input_glb}")

    stats = {
        "welded_meshes": 0,
        "non_manifold_faces_removed": 0,
        "holes_filled": 0,
        "uv_clamped_loops": 0,
        "uv_repacked": False,
    }

    min_z_world = None
    for obj in meshes:
        bm = bmesh.new()
        bm.from_mesh(obj.data)

        # Check world-equivalent topology on a copy first; if already manifold & clean, preserve shape keys intact
        w_scale = max(obj.matrix_world.to_scale().length / math.sqrt(3.0), 1e-4)
        bm_chk = bm.copy()
        bm_chk.transform(obj.matrix_world)
        bmesh.ops.remove_doubles(bm_chk, verts=list(bm_chk.verts), dist=1.2e-4)
        already_clean = (
            not any(not e.is_manifold for e in bm_chk.edges)
            and not any(not v.is_manifold and v.link_faces for v in bm_chk.verts)
            and not any(f.calc_area() < 1e-8 for f in bm_chk.faces)
        )
        bm_chk.free()

        if not already_clean:
            if obj.data.shape_keys:
                obj.shape_key_clear()
            bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=1e-4 / w_scale)
            bmesh.ops.dissolve_degenerate(bm, dist=1e-5 / w_scale, edges=list(bm.edges))
            tiny_faces = [f for f in bm.faces if f.calc_area() < 1e-8]
            if tiny_faces:
                bmesh.ops.delete(bm, geom=tiny_faces, context="FACES")

            # 1b. Prune micro-fragment & excess disconnected shells before manifold repair
            if len(bm.faces) > 20:
                bm.faces.ensure_lookup_table()
                visited_f = set()
                shells: list[list] = []
                for f in bm.faces:
                    if f in visited_f:
                        continue
                    comp = []
                    stack = [f]
                    visited_f.add(f)
                    while stack:
                        cur = stack.pop()
                        comp.append(cur)
                        for e in cur.edges:
                            for nf in e.link_faces:
                                if nf not in visited_f:
                                    visited_f.add(nf)
                                    stack.append(nf)
                    shells.append(comp)
                if len(shells) > 1:
                    shells.sort(key=len, reverse=True)
                    total_f = len(bm.faces)
                    drop_faces = []
                    for idx, comp in enumerate(shells):
                        if idx == 0:
                            continue
                        if len(comp) < 20 or (len(shells) > 8 and (idx >= 8 or len(comp) < int(total_f * 0.01))):
                            drop_faces.extend(comp)
                    if drop_faces:
                        bmesh.ops.delete(bm, geom=drop_faces, context="FACES")

            # 2. Iteratively resolve non-manifold edges (>2 linked faces) & unfillable boundary loops
            for _ in range(12):
                flaps_early = [
                    f for f in bm.faces
                    if any(len(e.link_faces) > 2 for e in f.edges) and any(e.is_boundary for e in f.edges)
                ]
                if flaps_early:
                    stats["non_manifold_faces_removed"] += len(flaps_early)
                    bmesh.ops.delete(bm, geom=flaps_early, context="FACES")
                nm_edges = [e for e in bm.edges if len(e.link_faces) > 2]
                if nm_edges:
                    to_del = {sorted(e.link_faces, key=lambda f: f.calc_area())[0] for e in nm_edges if e.link_faces}
                    if to_del:
                        stats["non_manifold_faces_removed"] += len(to_del)
                        bmesh.ops.delete(bm, geom=list(to_del), context="FACES")
                boundary = [e for e in bm.edges if e.is_boundary]
                if boundary:
                    res = bmesh.ops.holes_fill(bm, edges=boundary, sides=0)
                    stats["holes_filled"] += len(res.get("faces", []))
                rem_boundary = [e for e in bm.edges if e.is_boundary]
                if rem_boundary:
                    try:
                        bmesh.ops.triangle_fill(bm, edges=rem_boundary, use_beauty=True)
                    except Exception:
                        pass
                rem_boundary = [e for e in bm.edges if e.is_boundary]
                rem_nm_edges = [e for e in bm.edges if len(e.link_faces) > 2]
                rem_nm_verts = [v for v in bm.verts if not v.is_manifold and v.link_faces]
                if not rem_boundary and not rem_nm_edges and not rem_nm_verts:
                    break
                prune_f = set()
                for e in rem_boundary:
                    for f in e.link_faces:
                        prune_f.add(f)
                for e in rem_nm_edges:
                    if e.link_faces:
                        prune_f.add(sorted(e.link_faces, key=lambda f: f.calc_area())[0])
                for v in rem_nm_verts:
                    for f in v.link_faces:
                        if f.calc_area() < 0.01:
                            prune_f.add(f)
                if prune_f and len(prune_f) < len(bm.faces) * 0.25:
                    bmesh.ops.delete(bm, geom=list(prune_f), context="FACES")
                    rem_b2 = [e for e in bm.edges if e.is_boundary]
                    if rem_b2:
                        bmesh.ops.holes_fill(bm, edges=rem_b2, sides=0)
                        rem_b3 = [e for e in bm.edges if e.is_boundary]
                        if rem_b3:
                            try:
                                bmesh.ops.triangle_fill(bm, edges=rem_b3, use_beauty=True)
                            except Exception:
                                pass
                else:
                    break

            # Final pass: resolve 2-edge slits / residual pinch non-manifold edges
            for _ in range(4):
                rem_b = [e for e in bm.edges if e.is_boundary]
                rem_nm = [e for e in bm.edges if len(e.link_faces) > 2]
                if not rem_b and not rem_nm:
                    break
                if rem_b and len(rem_b) == 2:
                    flap_faces = list(set(rem_b[0].link_faces) & set(rem_b[1].link_faces))
                    if flap_faces:
                        bmesh.ops.delete(bm, geom=flap_faces, context="FACES")
                    else:
                        bmesh.ops.collapse(bm, edges=[rem_b[0]])
                    bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=1e-4 / w_scale)
                    continue
                drop = set()
                for e in rem_nm:
                    if e.link_faces:
                        drop.add(sorted(e.link_faces, key=lambda f: f.calc_area())[0])
                if rem_b and len(rem_b) <= 6:
                    for e in rem_b:
                        for f in e.link_faces:
                            drop.add(f)
                if not drop or len(drop) >= len(bm.faces) * 0.15:
                    break
                bmesh.ops.delete(bm, geom=list(drop), context="FACES")
                new_b = [e for e in bm.edges if e.is_boundary]
                if new_b:
                    bmesh.ops.holes_fill(bm, edges=new_b, sides=0)

            # Drop isolated verts/edges & triangulate any >4-gon caps so export_tangents=True succeeds
            loose_v = [v for v in bm.verts if not v.link_faces]
            if loose_v:
                bmesh.ops.delete(bm, geom=loose_v, context="VERTS")
            loose_e = [e for e in bm.edges if not e.link_faces]
            if loose_e:
                bmesh.ops.delete(bm, geom=loose_e, context="EDGES")
            ngons = [f for f in bm.faces if len(f.verts) > 4]
            if ngons:
                bmesh.ops.triangulate(bm, faces=ngons)
            # Clean any residual protruding flap faces (sharing both >2-face edge and boundary edge)
            for _ in range(4):
                bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=1e-4 / w_scale)
                flaps = [
                    f for f in bm.faces
                    if any(len(e.link_faces) > 2 for e in f.edges) and any(e.is_boundary for e in f.edges)
                ]
                rem_nm_e = [e for e in bm.edges if len(e.link_faces) > 2]
                rem_nm_v = [v for v in bm.verts if not v.is_manifold and v.link_faces]
                if not flaps and not rem_nm_e and not rem_nm_v:
                    break
                if flaps:
                    bmesh.ops.delete(bm, geom=flaps, context="FACES")
                elif rem_nm_e:
                    drop_nm = []
                    for e in rem_nm_e:
                        if len(e.link_faces) >= 4:
                            drop_nm.extend(e.link_faces)
                        elif e.link_faces:
                            drop_nm.append(sorted(e.link_faces, key=lambda f: f.calc_area())[0])
                    if drop_nm:
                        bmesh.ops.delete(bm, geom=list(set(drop_nm)), context="FACES")
                elif rem_nm_v:
                    drop_nv = [sorted(v.link_faces, key=lambda f: f.calc_area())[0] for v in rem_nm_v if v.link_faces]
                    if drop_nv:
                        bmesh.ops.delete(bm, geom=list(set(drop_nv)), context="FACES")
                rem_b = [e for e in bm.edges if e.is_boundary]
                if rem_b:
                    bmesh.ops.holes_fill(bm, edges=rem_b, sides=0)
            bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))

            # 3. Ensure every face has non-zero UV area (prevents glTF tangent division-by-zero)
            uv_layer = bm.loops.layers.uv.active
            if uv_layer is not None:
                for f in bm.faces:
                    uvs = []
                    for loop in f.loops:
                        u, v = loop[uv_layer].uv.x, loop[uv_layer].uv.y
                        nu = max(0.001, min(0.999, u if math.isfinite(u) else 0.5))
                        nv = max(0.001, min(0.999, v if math.isfinite(v) else 0.5))
                        if nu != u or nv != v:
                            stats["uv_clamped_loops"] += 1
                            loop[uv_layer].uv = (nu, nv)
                        uvs.append((nu, nv))
                    if len(uvs) >= 3:
                        ax, ay = uvs[1][0] - uvs[0][0], uvs[1][1] - uvs[0][1]
                        bx, by = uvs[2][0] - uvs[0][0], uvs[2][1] - uvs[0][1]
                        if abs(ax * by - ay * bx) < 1e-10:
                            f.loops[0][uv_layer].uv = (uvs[0][0], min(0.999, uvs[0][1] + 1e-4))
                            f.loops[1][uv_layer].uv = (min(0.999, uvs[1][0] + 1e-4), uvs[1][1])

            bm.to_mesh(obj.data)
            obj.data.update()
        bm.free()
        stats["welded_meshes"] += 1

        if repack_uv or not obj.data.uv_layers:
            bpy.ops.object.select_all(action="DESELECT")
            obj.select_set(True)
            bpy.context.view_layer.objects.active = obj
            bpy.ops.object.mode_set(mode="EDIT")
            bpy.ops.mesh.select_all(action="SELECT")
            bpy.ops.uv.smart_project(angle_limit=1.15192, island_margin=0.02)
            bpy.ops.uv.pack_islands(margin=0.01)
            bpy.ops.object.mode_set(mode="OBJECT")
            stats["uv_repacked"] = True

        bpy.context.view_layer.update()
        from mathutils import Vector  # type: ignore

        for c in obj.bound_box:
            vz = (obj.matrix_world @ Vector(c)).z
            min_z_world = vz if min_z_world is None else min(min_z_world, vz)

    # 5. Ground scene min_z == 0.0
    if min_z_world is not None and abs(min_z_world) > 1e-4:
        roots = [o for o in bpy.data.objects if o.parent is None and not o.name.startswith("Icosphere")]
        for r in roots:
            r.location.z -= min_z_world

    os.makedirs(os.path.dirname(os.path.abspath(out_glb)), exist_ok=True)
    bpy.ops.export_scene.gltf(
        filepath=os.path.abspath(out_glb),
        export_format="GLB",
        export_apply=False,
        export_tangents=True,
        export_skins=True,
        export_animations=True,
        export_morph=True,
        export_draco_mesh_compression_enable=False,
    )

    with open(report_json, "w", encoding="utf-8") as f:
        json.dump({"ok": True, "out_glb": os.path.abspath(out_glb), **stats}, f, indent=2)


def sanitize_glb_tangents(glb_path: str) -> bool:
    """Normalize any degenerate (0,0,0,w) TANGENT vectors in a GLB binary buffer."""
    import math
    import struct

    if not os.path.isfile(glb_path):
        return False
    with open(glb_path, "rb") as rf:
        raw = bytearray(rf.read())
    if len(raw) < 20 or raw[:4] != b"glTF":
        return False
    jlen = struct.unpack_from("<I", raw, 12)[0]
    if 20 + jlen + 8 > len(raw):
        return False
    gltf = json.loads(raw[20 : 20 + jlen].decode("utf-8"))
    bin_off = 20 + jlen + 8
    fixed = False
    for mesh in gltf.get("meshes", []):
        for prim in mesh.get("primitives", []):
            t_acc_idx = (prim.get("attributes") or {}).get("TANGENT")
            if t_acc_idx is None:
                continue
            acc = gltf["accessors"][t_acc_idx]
            bv = gltf["bufferViews"][acc["bufferView"]]
            start = bin_off + bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
            stride = bv.get("byteStride") or 16
            for k in range(acc["count"]):
                pos = start + k * stride
                if pos + 16 > len(raw):
                    break
                tx, ty, tz, tw = struct.unpack_from("<ffff", raw, pos)
                norm = math.sqrt(tx * tx + ty * ty + tz * tz)
                if not math.isfinite(norm) or abs(norm - 1.0) > 1e-4:
                    if not math.isfinite(norm) or norm < 1e-6:
                        struct.pack_into("<ffff", raw, pos, 1.0, 0.0, 0.0, 1.0 if not math.isfinite(tw) else tw)
                    else:
                        struct.pack_into("<ffff", raw, pos, tx / norm, ty / norm, tz / norm, tw)
                    fixed = True
    if fixed:
        with open(glb_path, "wb") as wf:
            wf.write(raw)
    return fixed


def auto_repair_asset(
    glb_path: str,
    out_glb: str,
    *,
    actions: list[str] | None = None,
) -> dict[str, Any]:
    """Run headless Blender 4.5 deterministic mesh, UV, grounding & tangent self-healing."""
    if not os.path.isfile(glb_path):
        raise FileNotFoundError(f"Input GLB not found: {glb_path}")
    if not os.path.isfile(DEFAULT_BLENDER):
        raise FileNotFoundError(f"Blender binary not found: {DEFAULT_BLENDER}")

    repack_uv = bool(actions and "repack_uv_and_rebake" in actions)
    with tempfile.TemporaryDirectory(prefix="doctor_heal_") as tmp:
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
            "--_worker-repair",
            "--input",
            os.path.abspath(glb_path),
            "--out",
            os.path.abspath(out_glb),
            "--report",
            rep_json,
        ]
        if repack_uv:
            cmd.append("--repack-uv")
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if proc.returncode != 0 or not os.path.isfile(rep_json):
            raise RuntimeError(f"Auto-repair failed rc={proc.returncode}: {(proc.stderr or proc.stdout)[-800:]}")
        sanitize_glb_tangents(os.path.abspath(out_glb))
        with open(rep_json, "r", encoding="utf-8") as f:
            return json.load(f)


def _blender_rescue_rig_worker(raw_mesh_glb: str, out_glb: str, report_json: str) -> None:
    import bmesh  # type: ignore
    import bpy  # type: ignore
    from mathutils import Euler, Matrix, Vector  # type: ignore

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=raw_mesh_glb)

    # Clear existing armatures/icospheres so we rebuild a clean 22-bone Humanoid rig
    for o in list(bpy.data.objects):
        if o.type == "ARMATURE" or o.name.startswith("Icosphere"):
            bpy.data.objects.remove(o, do_unlink=True)

    meshes = [o for o in bpy.data.objects if o.type == "MESH"]
    if not meshes:
        raise RuntimeError(f"No mesh found in {raw_mesh_glb}")

    # Clean mesh topology, UV, and bake world transforms directly into vertices
    for obj in meshes:
        obj.parent = None
        for mod in list(obj.modifiers):
            obj.modifiers.remove(mod)
        obj.vertex_groups.clear()

        bm = bmesh.new()
        bm.from_mesh(obj.data)
        bmesh.ops.transform(bm, verts=list(bm.verts), matrix=obj.matrix_world)
        obj.matrix_world = Matrix.Identity(4)

        bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=1e-4)
        bmesh.ops.dissolve_degenerate(bm, dist=1e-4, edges=list(bm.edges))
        tiny_f = [f for f in bm.faces if f.calc_area() < 1e-6]
        if tiny_f:
            bmesh.ops.delete(bm, geom=tiny_f, context="FACES")
        for _ in range(10):
            nm_edges = [e for e in bm.edges if len(e.link_faces) > 2]
            if nm_edges:
                to_del = {sorted(e.link_faces, key=lambda f: f.calc_area())[0] for e in nm_edges if e.link_faces}
                if to_del:
                    bmesh.ops.delete(bm, geom=list(to_del), context="FACES")
            boundary = [e for e in bm.edges if e.is_boundary]
            if boundary:
                bmesh.ops.holes_fill(bm, edges=boundary, sides=0)
            rem_b = [e for e in bm.edges if e.is_boundary]
            if rem_b:
                try:
                    bmesh.ops.triangle_fill(bm, edges=rem_b, use_beauty=True)
                except Exception:
                    pass
            rem_b = [e for e in bm.edges if e.is_boundary]
            rem_nm_e = [e for e in bm.edges if len(e.link_faces) > 2]
            rem_nm = [v for v in bm.verts if not v.is_manifold and v.link_faces]
            if not rem_b and not rem_nm_e and not rem_nm:
                break
            prune_f = {f for e in rem_b for f in e.link_faces} | {f for v in rem_nm for f in v.link_faces if f.calc_area() < 0.01}
            if prune_f and len(prune_f) < len(bm.faces) * 0.25:
                bmesh.ops.delete(bm, geom=list(prune_f), context="FACES")
                rem_b2 = [e for e in bm.edges if e.is_boundary]
                if rem_b2:
                    bmesh.ops.holes_fill(bm, edges=rem_b2, sides=0)
                    rem_b3 = [e for e in bm.edges if e.is_boundary]
                    if rem_b3:
                        try:
                            bmesh.ops.triangle_fill(bm, edges=rem_b3, use_beauty=True)
                        except Exception:
                            pass
            else:
                break
        loose_v = [v for v in bm.verts if not v.link_faces]
        if loose_v:
            bmesh.ops.delete(bm, geom=loose_v, context="VERTS")
        ngons = [f for f in bm.faces if len(f.verts) > 4]
        if ngons:
            bmesh.ops.triangulate(bm, faces=ngons)
        bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))

        uv_layer = bm.loops.layers.uv.active
        if uv_layer is not None:
            for f in bm.faces:
                uvs = []
                for loop in f.loops:
                    u, v = loop[uv_layer].uv.x, loop[uv_layer].uv.y
                    nu = max(0.001, min(0.999, u if math.isfinite(u) else 0.5))
                    nv = max(0.001, min(0.999, v if math.isfinite(v) else 0.5))
                    loop[uv_layer].uv = (nu, nv)
                    uvs.append((nu, nv))
                if len(uvs) >= 3:
                    ax, ay = uvs[1][0] - uvs[0][0], uvs[1][1] - uvs[0][1]
                    bx, by = uvs[2][0] - uvs[0][0], uvs[2][1] - uvs[0][1]
                    if abs(ax * by - ay * bx) < 1e-10:
                        f.loops[0][uv_layer].uv = (uvs[0][0], min(0.999, uvs[0][1] + 1e-4))
                        f.loops[1][uv_layer].uv = (min(0.999, uvs[1][0] + 1e-4), uvs[1][1])
        bm.to_mesh(obj.data)
        bm.free()
        obj.data.update()

    # Compute overall bounds and ground min_z = 0, normalize height to ~1.70m if tiny/huge
    all_pts = [Vector(v.co) for o in meshes for v in o.data.vertices]
    min_z = min(p.z for p in all_pts)
    max_z = max(p.z for p in all_pts)
    min_x = min(p.x for p in all_pts)
    max_x = max(p.x for p in all_pts)
    cx = (min_x + max_x) * 0.5
    cy = (min(p.y for p in all_pts) + max(p.y for p in all_pts)) * 0.5
    cur_h = max(0.05, max_z - min_z)
    scale = 1.70 / cur_h if (cur_h < 0.8 or cur_h > 2.4) else 1.0

    for o in meshes:
        xf = Matrix.Scale(scale, 4) @ Matrix.Translation(Vector((-cx, -cy, -min_z)))
        o.data.transform(xf)
        o.data.update()

    all_pts = [Vector(v.co) for o in meshes for v in o.data.vertices]
    h = max(0.5, max(p.z for p in all_pts))
    w = max(0.2, max(p.x for p in all_pts) - min(p.x for p in all_pts))

    # Build clean 22-bone Humanoid Armature aligned to character proportions
    arm_data = bpy.data.armatures.new("HumanoidArmature")
    arm_obj = bpy.data.objects.new("HumanoidArmature", arm_data)
    bpy.context.scene.collection.objects.link(arm_obj)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")

    bone_specs = [
        ("Hips", None, (0, 0, h * 0.50), (0, 0, h * 0.57)),
        ("Spine", "Hips", (0, 0, h * 0.57), (0, 0, h * 0.65)),
        ("Chest", "Spine", (0, 0, h * 0.65), (0, 0, h * 0.74)),
        ("UpperChest", "Chest", (0, 0, h * 0.74), (0, 0, h * 0.81)),
        ("Neck", "UpperChest", (0, 0, h * 0.81), (0, 0, h * 0.86)),
        ("Head", "Neck", (0, 0, h * 0.86), (0, 0, h * 0.98)),
        ("LeftShoulder", "UpperChest", (w * 0.06, 0, h * 0.78), (w * 0.14, 0, h * 0.78)),
        ("LeftUpperArm", "LeftShoulder", (w * 0.14, 0, h * 0.78), (w * 0.28, 0, h * 0.68)),
        ("LeftLowerArm", "LeftUpperArm", (w * 0.28, 0, h * 0.68), (w * 0.40, 0, h * 0.58)),
        ("LeftHand", "LeftLowerArm", (w * 0.40, 0, h * 0.58), (w * 0.46, 0, h * 0.53)),
        ("RightShoulder", "UpperChest", (-w * 0.06, 0, h * 0.78), (-w * 0.14, 0, h * 0.78)),
        ("RightUpperArm", "RightShoulder", (-w * 0.14, 0, h * 0.78), (-w * 0.28, 0, h * 0.68)),
        ("RightLowerArm", "RightUpperArm", (-w * 0.28, 0, h * 0.68), (-w * 0.40, 0, h * 0.58)),
        ("RightHand", "RightLowerArm", (-w * 0.40, 0, h * 0.58), (-w * 0.46, 0, h * 0.53)),
        ("LeftUpperLeg", "Hips", (w * 0.10, 0, h * 0.49), (w * 0.10, 0, h * 0.27)),
        ("LeftLowerLeg", "LeftUpperLeg", (w * 0.10, 0, h * 0.27), (w * 0.10, 0, h * 0.06)),
        ("LeftFoot", "LeftLowerLeg", (w * 0.10, 0, h * 0.06), (w * 0.10, -0.08, h * 0.02)),
        ("LeftToes", "LeftFoot", (w * 0.10, -0.08, h * 0.02), (w * 0.10, -0.14, 0.0)),
        ("RightUpperLeg", "Hips", (-w * 0.10, 0, h * 0.49), (-w * 0.10, 0, h * 0.27)),
        ("RightLowerLeg", "RightUpperLeg", (-w * 0.10, 0, h * 0.27), (-w * 0.10, 0, h * 0.06)),
        ("RightFoot", "RightLowerLeg", (-w * 0.10, 0, h * 0.06), (-w * 0.10, -0.08, h * 0.02)),
        ("RightToes", "RightFoot", (-w * 0.10, -0.08, h * 0.02), (-w * 0.10, -0.14, 0.0)),
    ]

    ebones = {}
    bone_mids: dict[str, Vector] = {}
    for bname, parent_name, head_co, tail_co in bone_specs:
        eb = arm_data.edit_bones.new(bname)
        eb.head = Vector(head_co)
        eb.tail = Vector(tail_co)
        if parent_name and parent_name in ebones:
            eb.parent = ebones[parent_name]
        ebones[bname] = eb
        bone_mids[bname] = (eb.head + eb.tail) * 0.5

    bpy.ops.object.mode_set(mode="OBJECT")

    # Distance-falloff skinning (strictly 1 <= k <= 4 influences, |sum - 1| < 1e-6)
    for obj in meshes:
        vgs = {bname: obj.vertex_groups.new(name=bname) for bname, *_ in bone_specs}
        for vi, v in enumerate(obj.data.vertices):
            p = Vector(v.co)
            dists = sorted(((p - mid).length, bname) for bname, mid in bone_mids.items())[:4]
            raw_w = [(bname, 1.0 / (d * d + 1e-4)) for d, bname in dists]
            tot = sum(val for _, val in raw_w) or 1.0
            for bname, val in raw_w:
                nw = val / tot
                if nw >= 0.01:
                    vgs[bname].add([vi], nw, "REPLACE")
            # Re-normalize after 0.01 pruning
            kept = [(g.group, g.weight) for g in v.groups]
            ktot = sum(wt for _, wt in kept) or 1.0
            if abs(ktot - 1.0) > 1e-6:
                for gid, wt in kept:
                    obj.vertex_groups[gid].add([vi], wt / ktot, "REPLACE")

        mod = obj.modifiers.new(name="Armature", type="ARMATURE")
        mod.object = arm_obj
        mod.use_deform_preserve_volume = False
        obj.parent = arm_obj

    # Create 2 clean NLA animation tracks: idle-loop and walk-loop
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="POSE")
    arm_obj.animation_data_create()

    def _add_clip(clip_name: str, is_walk: bool) -> None:
        act = bpy.data.actions.new(name=clip_name)
        arm_obj.animation_data.action = act
        frames = [1, 15, 30, 45, 60]
        for fr in frames:
            t = (fr - 1) / 59.0 * 2.0 * math.pi
            hips = arm_obj.pose.bones["Hips"]
            hips.location = (0.0, 0.0, 0.015 * math.sin(t * 2.0))
            hips.keyframe_insert("location", frame=fr)
            chest = arm_obj.pose.bones["Chest"]
            chest.rotation_mode = "XYZ"
            chest.rotation_euler = Euler((0.03 * math.sin(t), 0.0, 0.06 * math.sin(t) if is_walk else 0.0))
            chest.keyframe_insert("rotation_euler", frame=fr)
            if is_walk:
                for side, sign in (("Left", 1.0), ("Right", -1.0)):
                    ua = arm_obj.pose.bones[f"{side}UpperArm"]
                    ua.rotation_mode = "XYZ"
                    ua.rotation_euler = Euler((0.28 * sign * math.sin(t), 0.0, 0.0))
                    ua.keyframe_insert("rotation_euler", frame=fr)
                    ul = arm_obj.pose.bones[f"{side}UpperLeg"]
                    ul.rotation_mode = "XYZ"
                    ul.rotation_euler = Euler((-0.32 * sign * math.sin(t), 0.0, 0.0))
                    ul.keyframe_insert("rotation_euler", frame=fr)
        track = arm_obj.animation_data.nla_tracks.new()
        track.name = clip_name
        track.strips.new(clip_name, 1, act)
        arm_obj.animation_data.action = None

    _add_clip("idle-loop", False)
    _add_clip("walk-loop", True)
    bpy.ops.object.mode_set(mode="OBJECT")

    os.makedirs(os.path.dirname(os.path.abspath(out_glb)), exist_ok=True)
    bpy.ops.export_scene.gltf(
        filepath=os.path.abspath(out_glb),
        export_format="GLB",
        export_apply=False,
        export_tangents=True,
        export_skins=True,
        export_animations=True,
        export_nla_strips=True,
        export_draco_mesh_compression_enable=False,
    )

    with open(report_json, "w", encoding="utf-8") as f:
        json.dump(
            {
                "ok": True,
                "out_glb": os.path.abspath(out_glb),
                "bones": len(bone_specs),
                "clips": ["idle-loop", "walk-loop"],
                "height_m": round(h, 4),
            },
            f,
            indent=2,
        )


def rescue_difficult_character_rig(
    raw_mesh_glb: str,
    out_glb: str,
    *,
    rig_type: str = "humanoid",
) -> dict[str, Any]:
    """Rescue a wide-robed or chibi character mesh with clean 22-bone LBS rig + idle/walk NLA."""
    if not os.path.isfile(raw_mesh_glb):
        raise FileNotFoundError(f"Raw mesh GLB not found: {raw_mesh_glb}")
    if not os.path.isfile(DEFAULT_BLENDER):
        raise FileNotFoundError(f"Blender binary not found: {DEFAULT_BLENDER}")

    with tempfile.TemporaryDirectory(prefix="rescue_rig_") as tmp:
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
            "--_worker-rescue",
            "--input",
            os.path.abspath(raw_mesh_glb),
            "--out",
            os.path.abspath(out_glb),
            "--report",
            rep_json,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if proc.returncode != 0 or not os.path.isfile(rep_json):
            raise RuntimeError(f"Rescue rig failed rc={proc.returncode}: {(proc.stderr or proc.stdout)[-800:]}")
        sanitize_glb_tangents(os.path.abspath(out_glb))
        with open(rep_json, "r", encoding="utf-8") as f:
            data = json.load(f)
        data["rig_type"] = rig_type
        return data


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        raw = sys.argv
        argv = raw[raw.index("--") + 1 :] if "--" in raw else raw[1:]

    ap = argparse.ArgumentParser(description="3D Proactive Asset Doctor & Self-Healing Engine")
    ap.add_argument("--_worker-repair", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--_worker-rescue", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--input", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--asset-dir", default="")
    ap.add_argument("--repack-uv", action="store_true")
    ap.add_argument("--rescue", action="store_true")
    ap.add_argument("--report", default="")
    args = ap.parse_args(argv)

    if args._worker_repair:
        _blender_repair_worker(args.input, args.out, args.repack_uv, args.report)
        return 0
    if args._worker_rescue:
        _blender_rescue_rig_worker(args.input, args.out, args.report)
        return 0

    if args.asset_dir:
        res = diagnose_asset(args.asset_dir)
    elif args.rescue:
        res = rescue_difficult_character_rig(args.input, args.out)
    else:
        res = auto_repair_asset(args.input, args.out)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
