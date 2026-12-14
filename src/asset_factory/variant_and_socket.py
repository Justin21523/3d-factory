#!/usr/bin/env python3
"""Module M-E: Procedural Material Variants & Character Socket Kitbashing (P3-3).

Pure Blender 4.5.17 LTS headless `bpy` implementation (0 RTX 5080 usage).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from typing import Any

DEFAULT_BLENDER = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")
VALID_VARIANTS = ("snow", "moss", "battle_damaged")
SOCKET_BONE_ALIASES: dict[str, tuple[str, ...]] = {
    "hand_r_socket": ("RightHand", "Hand.R", "mixamorig:RightHand"),
    "hand_l_socket": ("LeftHand", "Hand.L", "mixamorig:LeftHand"),
    "head_socket": ("Head", "mixamorig:Head"),
    "back_socket": ("UpperChest", "Chest", "Spine1", "Spine", "mixamorig:Spine2"),
}


def _blender_variant_worker(
    input_glb: str,
    out_glb: str,
    variant: str,
    tex_size: int,
    compare_jpg: str,
    report_json: str,
) -> None:
    import bpy  # type: ignore

    if variant not in VALID_VARIANTS:
        raise ValueError(f"Unsupported variant '{variant}'; expected {VALID_VARIANTS}")

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=input_glb)

    meshes = [o for o in bpy.data.objects if o.type == "MESH" and not o.name.startswith("Icosphere")]
    if not meshes:
        raise RuntimeError(f"No mesh found in {input_glb}")

    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 4
    scene.cycles.use_denoising = False
    scene.cycles.bake_type = "EMIT"
    scene.render.bake.margin = 4
    scene.render.bake.use_clear = True

    variant_cfgs = {
        "snow": {"color": (0.93, 0.96, 1.0, 1.0), "ramp_lo": 0.25, "ramp_hi": 0.65, "use_z_up": True, "noise_scale": 8.0},
        "moss": {"color": (0.13, 0.36, 0.10, 1.0), "ramp_lo": 0.30, "ramp_hi": 0.72, "use_z_up": False, "noise_scale": 12.0},
        "battle_damaged": {"color": (0.09, 0.08, 0.08, 1.0), "ramp_lo": 0.35, "ramp_hi": 0.68, "use_z_up": False, "noise_scale": 18.0},
    }
    cfg = variant_cfgs[variant]

    baked_images: list[str] = []
    seen_mats: set[str] = set()
    for obj in meshes:
        if not obj.data.uv_layers:
            bpy.context.view_layer.objects.active = obj
            bpy.ops.object.mode_set(mode="EDIT")
            bpy.ops.uv.smart_project(angle_limit=1.15192, island_margin=0.02)
            bpy.ops.object.mode_set(mode="OBJECT")

        for slot in obj.material_slots:
            mat = slot.material
            if mat is None:
                mat = bpy.data.materials.new(name=f"{obj.name}_{variant}_mat")
                slot.material = mat
            if mat.name in seen_mats:
                continue
            seen_mats.add(mat.name)

            mat.use_nodes = True
            nt = mat.node_tree
            nodes = nt.nodes
            links = nt.links

            bsdf = next((n for n in nodes if n.type == "BSDF_PRINCIPLED"), None)
            if bsdf is None:
                bsdf = nodes.new("ShaderNodeBsdfPrincipled")

            # Find existing Base Color source (image or constant)
            base_socket = bsdf.inputs["Base Color"]
            orig_source = base_socket.links[0].from_socket if base_socket.is_linked else None
            orig_col = tuple(base_socket.default_value)

            # Build procedural weather/damage mask
            geom = nodes.new("ShaderNodeNewGeometry")
            sep = nodes.new("ShaderNodeSeparateXYZ")
            if cfg["use_z_up"]:
                links.new(geom.outputs["Normal"], sep.inputs["Vector"])
                mask_src = sep.outputs["Z"]
            else:
                noise = nodes.new("ShaderNodeTexNoise")
                noise.inputs["Scale"].default_value = cfg["noise_scale"]
                noise.inputs["Detail"].default_value = 6.0
                links.new(geom.outputs["Position"], noise.inputs["Vector"])
                mask_src = noise.outputs["Fac"]

            ramp = nodes.new("ShaderNodeValToRGB")
            ramp.color_ramp.elements[0].position = cfg["ramp_lo"]
            ramp.color_ramp.elements[1].position = cfg["ramp_hi"]
            links.new(mask_src, ramp.inputs["Fac"])

            mix = nodes.new("ShaderNodeMix")
            mix.data_type = "RGBA"
            mix.inputs[7].default_value = cfg["color"]
            if orig_source is not None:
                links.new(orig_source, mix.inputs[6])
            else:
                mix.inputs[6].default_value = orig_col
            links.new(ramp.outputs["Color"], mix.inputs[0])

            emit = nodes.new("ShaderNodeEmission")
            links.new(mix.outputs[2], emit.inputs["Color"])
            out_node = next((n for n in nodes if n.type == "OUTPUT_MATERIAL"), None) or nodes.new("ShaderNodeOutputMaterial")
            old_surf = out_node.inputs["Surface"].links[0].from_socket if out_node.inputs["Surface"].is_linked else None
            links.new(emit.outputs["Emission"], out_node.inputs["Surface"])

            bake_img = bpy.data.images.new(name=f"{mat.name}_{variant}_albedo", width=tex_size, height=tex_size)
            img_node = nodes.new("ShaderNodeTexImage")
            img_node.image = bake_img
            nodes.active = img_node

            bpy.ops.object.select_all(action="DESELECT")
            obj.select_set(True)
            bpy.context.view_layer.objects.active = obj
            bpy.ops.object.bake(type="EMIT")

            # Reconnect baked image into Principled BSDF
            links.new(img_node.outputs["Color"], bsdf.inputs["Base Color"])
            if variant == "snow":
                bsdf.inputs["Roughness"].default_value = 0.65
            elif variant == "moss":
                bsdf.inputs["Roughness"].default_value = 0.85
            else:
                bsdf.inputs["Roughness"].default_value = 0.55

            if old_surf is not None:
                links.new(old_surf, out_node.inputs["Surface"])
            else:
                links.new(bsdf.outputs["BSDF"], out_node.inputs["Surface"])
            baked_images.append(bake_img.name)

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

    if compare_jpg:
        from mathutils import Vector  # type: ignore

        scene.render.engine = "BLENDER_WORKBENCH"
        scene.display.shading.light = "STUDIO"
        scene.display.shading.color_type = "TEXTURE"
        scene.render.resolution_x = 512
        scene.render.resolution_y = 512
        scene.render.image_settings.file_format = "JPEG"
        pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
        vmin = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
        vmax = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
        center = (vmin + vmax) * 0.5
        rad = max((vmax - vmin).length * 0.5, 0.35)
        cam_d = bpy.data.cameras.new("VarCam")
        cam_o = bpy.data.objects.new("VarCam", cam_d)
        scene.collection.objects.link(cam_o)
        scene.camera = cam_o
        cam_o.location = center + Vector((rad * 1.9, -rad * 2.1, rad * 1.2))
        cam_o.rotation_euler = (center - cam_o.location).normalized().to_track_quat("-Z", "Y").to_euler()
        scene.render.filepath = os.path.abspath(compare_jpg)
        bpy.ops.render.render(write_still=True)

    with open(report_json, "w", encoding="utf-8") as f:
        json.dump(
            {
                "ok": True,
                "variant": variant,
                "out_glb": os.path.abspath(out_glb),
                "baked_materials": baked_images,
                "compare_jpg": os.path.abspath(compare_jpg) if compare_jpg else None,
            },
            f,
            indent=2,
            ensure_ascii=False,
        )


def build_material_variant(
    input_glb: str,
    out_glb: str,
    *,
    variant: str = "snow",
    tex_size: int = 512,
    compare_jpg: str = "",
) -> dict[str, Any]:
    """Build a procedural snow/moss/battle_damaged PBR variant GLB via headless Blender 4.5."""
    if not os.path.isfile(input_glb):
        raise FileNotFoundError(f"Input GLB not found: {input_glb}")
    if variant not in VALID_VARIANTS:
        raise ValueError(f"Unsupported variant '{variant}'; expected {VALID_VARIANTS}")
    if not os.path.isfile(DEFAULT_BLENDER):
        raise FileNotFoundError(f"Blender binary not found: {DEFAULT_BLENDER}")

    with tempfile.TemporaryDirectory(prefix="mat_var_") as tmp:
        rep_json = os.path.join(tmp, "report.json")
        cmd = [
            DEFAULT_BLENDER,
            "--background",
            "--factory-startup",
            "--python",
            os.path.realpath(__file__),
            "--",
            "--_worker-variant",
            "--input",
            os.path.abspath(input_glb),
            "--out",
            os.path.abspath(out_glb),
            "--variant",
            variant,
            "--tex-size",
            str(int(tex_size)),
            "--compare-jpg",
            os.path.abspath(compare_jpg) if compare_jpg else "",
            "--report",
            rep_json,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if proc.returncode != 0 or not os.path.isfile(rep_json):
            raise RuntimeError(
                f"Material variant failed rc={proc.returncode}: {(proc.stderr or proc.stdout)[-800:]}"
            )
        with open(rep_json, "r", encoding="utf-8") as f:
            return json.load(f)


def _blender_socket_worker(
    char_glb: str,
    prop_glb: str,
    out_glb: str,
    socket: str,
    scale: float,
    report_json: str,
) -> None:
    import bpy  # type: ignore
    from mathutils import Matrix, Vector  # type: ignore

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=char_glb)

    arm = next((o for o in bpy.data.objects if o.type == "ARMATURE"), None)
    if arm is None:
        raise RuntimeError(f"No Armature found in character GLB: {char_glb}")

    aliases = SOCKET_BONE_ALIASES.get(socket, (socket,))
    bone_name = None
    for alias in aliases:
        for b in arm.data.bones:
            if b.name.lower() == alias.lower():
                bone_name = b.name
                break
        if bone_name:
            break
    if bone_name is None:
        bone_name = arm.data.bones[0].name

    # Compute bone socket world position
    bone = arm.data.bones[bone_name]
    bone_world = arm.matrix_world @ bone.matrix_local
    bone_pos = bone_world.translation.copy()
    if socket == "back_socket":
        bone_pos += Vector((0.0, 0.18, 0.02))

    before_objs = set(bpy.data.objects.keys())
    bpy.ops.import_scene.gltf(filepath=prop_glb)
    new_objs = [bpy.data.objects[k] for k in bpy.data.objects.keys() if k not in before_objs]
    prop_meshes = [o for o in new_objs if o.type == "MESH" and not o.name.startswith("Icosphere")]
    if not prop_meshes:
        raise RuntimeError(f"No mesh found in prop GLB: {prop_glb}")

    # Normalize prop pivot to its center and place at bone socket
    pts = [o.matrix_world @ Vector(c) for o in prop_meshes for c in o.bound_box]
    prop_center = Vector((
        (min(p.x for p in pts) + max(p.x for p in pts)) * 0.5,
        (min(p.y for p in pts) + max(p.y for p in pts)) * 0.5,
        (min(p.z for p in pts) + max(p.z for p in pts)) * 0.5,
    ))

    attached_names: list[str] = []
    for idx, pm in enumerate(prop_meshes):
        pm.parent = None
        pm.name = f"socket_{socket}_{idx}"
        # Bake world transform + scale + socket offset directly into mesh vertices
        xf = Matrix.Translation(bone_pos) @ Matrix.Scale(scale, 4) @ Matrix.Translation(-prop_center) @ pm.matrix_world
        pm.data.transform(xf)
        pm.matrix_world = Matrix.Identity(4)

        # Clear existing vertex groups & bind 100% to target bone (strictly satisfies G7: k=1, sum=1.0)
        pm.vertex_groups.clear()
        vg = pm.vertex_groups.new(name=bone_name)
        all_v = list(range(len(pm.data.vertices)))
        if all_v:
            vg.add(all_v, 1.0, "REPLACE")

        for mod in list(pm.modifiers):
            pm.modifiers.remove(mod)
        arm_mod = pm.modifiers.new(name="Armature", type="ARMATURE")
        arm_mod.object = arm
        arm_mod.use_deform_preserve_volume = False
        pm.parent = arm
        attached_names.append(pm.name)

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
        json.dump(
            {
                "ok": True,
                "out_glb": os.path.abspath(out_glb),
                "socket": socket,
                "bone_name": bone_name,
                "scale": scale,
                "attached_meshes": attached_names,
            },
            f,
            indent=2,
            ensure_ascii=False,
        )


def attach_prop_to_socket(
    character_glb: str,
    prop_glb: str,
    out_glb: str,
    *,
    socket: str = "back_socket",
    scale: float = 1.0,
) -> dict[str, Any]:
    """Attach and skin a prop mesh onto a character skeleton socket while keeping NLA animations."""
    if not os.path.isfile(character_glb):
        raise FileNotFoundError(f"Character GLB not found: {character_glb}")
    if not os.path.isfile(prop_glb):
        raise FileNotFoundError(f"Prop GLB not found: {prop_glb}")
    if not os.path.isfile(DEFAULT_BLENDER):
        raise FileNotFoundError(f"Blender binary not found: {DEFAULT_BLENDER}")

    with tempfile.TemporaryDirectory(prefix="sock_kit_") as tmp:
        rep_json = os.path.join(tmp, "report.json")
        cmd = [
            DEFAULT_BLENDER,
            "--background",
            "--factory-startup",
            "--python",
            os.path.realpath(__file__),
            "--",
            "--_worker-socket",
            "--char",
            os.path.abspath(character_glb),
            "--prop",
            os.path.abspath(prop_glb),
            "--out",
            os.path.abspath(out_glb),
            "--socket",
            socket,
            "--scale",
            str(float(scale)),
            "--report",
            rep_json,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if proc.returncode != 0 or not os.path.isfile(rep_json):
            raise RuntimeError(
                f"Socket attachment failed rc={proc.returncode}: {(proc.stderr or proc.stdout)[-800:]}"
            )
        with open(rep_json, "r", encoding="utf-8") as f:
            return json.load(f)


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        raw = sys.argv
        argv = raw[raw.index("--") + 1 :] if "--" in raw else raw[1:]

    ap = argparse.ArgumentParser(description="Module M-E: Material Variants & Socket Kitbashing")
    ap.add_argument("--_worker-variant", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--_worker-socket", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--input", default="")
    ap.add_argument("--char", default="")
    ap.add_argument("--prop", default="")
    ap.add_argument("--out", required=True)
    ap.add_argument("--variant", default="snow")
    ap.add_argument("--tex-size", type=int, default=512)
    ap.add_argument("--compare-jpg", default="")
    ap.add_argument("--socket", default="back_socket")
    ap.add_argument("--scale", type=float, default=1.0)
    ap.add_argument("--report", default="")
    args = ap.parse_args(argv)

    if args._worker_variant:
        _blender_variant_worker(args.input, args.out, args.variant, args.tex_size, args.compare_jpg, args.report)
        return 0
    if args._worker_socket:
        _blender_socket_worker(args.char, args.prop, args.out, args.socket, args.scale, args.report)
        return 0

    if args.char and args.prop:
        res = attach_prop_to_socket(args.char, args.prop, args.out, socket=args.socket, scale=args.scale)
    else:
        res = build_material_variant(args.input, args.out, variant=args.variant, tex_size=args.tex_size, compare_jpg=args.compare_jpg)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
