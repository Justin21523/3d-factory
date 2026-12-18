#!/usr/bin/env python3
"""發光道具（熔岩提燈、火盆、發光孢子、符文水晶）的 Emissive 後處理。

TRELLIS.2 的 PBR 輸出沒有 emissive 通道：v25「熔岩提燈」4 次生成，核心全都烘成暗色煤塊，
VLM 判「核心沒有發光」連續退件。這裡在最終 GLB 上補一張 emissive 貼圖：

1. 顏色遮罩：基礎色中高飽和、高亮度的暖色（火／熔岩）或任意高飽和亮色（生物螢光／水晶）。
2. 幾何核心遮罩：提燈／火盆／火炬這類「籠子包核心」的道具，把中心軸附近、高度中段的內部面
   在 UV 上塗成暖色光源（即使烘焙色是暗的也會亮）。

直接改寫 GLB（JSON＋BIN chunk），不經 Blender 重新匯出，骨架／動畫／切線全部保留。
"""
from __future__ import annotations

import io
import json
import os
import re
import struct
from typing import Any

import numpy as np

WARM_KEYWORDS = ("magma", "lava", "ember", "molten", "fire", "flame", "torch", "brazier", "candle", "forge", "furnace", "lantern")
GLOW_KEYWORDS = ("glow", "glowing", "luminous", "bioluminescent", "emissive", "radiant", "neon", "rune", "crystal", "spore", "lit ")
CORE_KEYWORDS = ("lantern", "lamp", "brazier", "torch", "cage", "furnace", "lightpost", "gaslight", "beacon")
EMISSIVE_STRENGTH = 2.0
CORE_RGB = np.array([1.0, 0.55, 0.16])  # 暖橘：熔岩／燭火
PROJECTION_MIN_FACING = 0.4
PROJECTION_MIN_IOU = 0.55  # 投影方向與概念圖剪影吻合度不足時不用（避免整片亂塗）
CORE_HEIGHT_BINS, CORE_ANGLE_BINS = 24, 48
CORE_RECESS_FRAC = 0.04
CORE_BODY_RANGE = (0.22, 0.78)
# 幾何核心偵測預設關閉：v25 提燈實測兩種啟發式（中心軸、同格內凹）都把頂蓋或籠條塗亮，玻璃窗反而沒亮。
# TRELLIS 會把玻璃、核心與籠條熔成單層殼，沒有可靠的內外層級。改為：概念圖要求核心「畫成亮橘」，
# 這裡只用顏色遮罩把烘焙出的亮暖色轉成 emissive。
CORE_GEOMETRY_ENABLED = os.environ.get("EMISSIVE_CORE_GEOMETRY", "0") == "1"

_COMPONENTS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}
_DTYPES = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}


LIGHT_NOUNS = ("lantern", "lamp", "torch", "brazier", "candle", "beacon", "gaslight", "orb", "lightpost")
MOLTEN_WORDS = ("magma", "lava", "molten")
# 魔法／能量器物（v26b 法杖 VLM 三輪都退件「缺少發光藍色電弧環」）：器物名詞＋能量詞同時出現才算，顏色不限暖色
MAGIC_NOUNS = ("wand", "wands", "staff", "staves", "scepter", "scepters", "sceptre", "sceptres", "coil", "coils")
ENERGY_WORDS = ("glow", "glows", "glowing", "arc", "arcs", "electric", "electrical", "energy", "mana", "arcane",
                "luminous", "lightning", "plasma", "crackling")
# 投影時「亮色」門檻（冷色或任意色相）：比暖色寬一點，電弧／寶石常是 s≈0.5
BRIGHT_S_MIN = 0.45
BRIGHT_V_MIN = 0.55


def emissive_intent(asset_id: str, prompt: str) -> dict[str, bool]:
    """只對「光源物件」與熔岩類加 emissive；寫到 glowing 的建物、桌子、樹不加（v26 盤點：五主題原本 40+ 件都會被套）。"""
    hay = f"{asset_id} {prompt}".lower().replace("_", " ")
    words = set(re.findall(r"[a-z]+", hay))
    try:
        from .vegetation import is_vegetation
    except ImportError:
        from src.asset_factory.vegetation import is_vegetation  # type: ignore
    if is_vegetation(asset_id, prompt):
        return {"any": False, "warm": False, "glow": False, "core": False, "magic": False}
    light = bool(words & set(LIGHT_NOUNS)) or "jack-o-lantern" in hay
    molten = bool(words & set(MOLTEN_WORDS))
    glowing = any(k in hay for k in GLOW_KEYWORDS)
    magic = bool(words & set(MAGIC_NOUNS)) and bool(words & set(ENERGY_WORDS))
    if not (molten or (light and glowing) or magic):
        return {"any": False, "warm": False, "glow": False, "core": False, "magic": False}
    warm = molten or any(k in words for k in ("ember", "fire", "flame", "amber", "orange", "candle", "torch", "brazier"))
    return {"any": True, "warm": bool(warm), "glow": True, "core": bool(light), "magic": bool(magic)}


def concept_prompt_boost(asset_id: str, prompt: str) -> str:
    """2D 概念圖：要求核心用亮色「畫」出來（TRELLIS 只烘得到顏色，烘不到光）。"""
    it = emissive_intent(asset_id, prompt)
    if not it["any"]:
        return ""
    if it["warm"]:
        return ", the glowing core is hand-painted in bright saturated orange-yellow, clearly visible and bright, not dark"
    if it.get("magic"):
        return (", the glowing magical energy parts (arcs, rings, gems, runes) are hand-painted in bright saturated "
                "luminous color, thick and clearly visible, high contrast against the darker body, not thin wisps")
    return ", the glowing parts are hand-painted in bright saturated luminous colors, clearly visible"


# ------------------------------------------------------------------ GLB I/O
def _read_glb(path: str) -> tuple[dict[str, Any], bytearray]:
    with open(path, "rb") as f:
        data = f.read()
    if data[:4] != b"glTF":
        raise ValueError("not a GLB")
    off, doc, bin_ = 12, None, bytearray()
    while off < len(data):
        ln, typ = struct.unpack("<II", data[off:off + 8])
        chunk = data[off + 8:off + 8 + ln]
        if typ == 0x4E4F534A:
            doc = json.loads(chunk)
        elif typ == 0x004E4942:
            bin_ = bytearray(chunk)
        off += 8 + ln
    if doc is None:
        raise ValueError("GLB without JSON chunk")
    return doc, bin_


def _write_glb(path: str, doc: dict[str, Any], bin_: bytearray) -> None:
    js = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    js += b" " * ((4 - len(js) % 4) % 4)
    bin_ = bytes(bin_) + b"\0" * ((4 - len(bin_) % 4) % 4)
    if doc.get("buffers"):
        doc["buffers"][0]["byteLength"] = len(bin_)
        js = json.dumps(doc, separators=(",", ":")).encode("utf-8")
        js += b" " * ((4 - len(js) % 4) % 4)
    total = 12 + 8 + len(js) + 8 + len(bin_)
    with open(path, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, total))
        f.write(struct.pack("<II", len(js), 0x4E4F534A) + js)
        f.write(struct.pack("<II", len(bin_), 0x004E4942) + bin_)


def _accessor(doc: dict[str, Any], bin_: bytearray, idx: int) -> np.ndarray:
    acc = doc["accessors"][idx]
    bv = doc["bufferViews"][acc["bufferView"]]
    comps = _COMPONENTS[acc["type"]]
    dt = np.dtype(_DTYPES[acc["componentType"]])
    start = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    stride = int(bv.get("byteStride") or comps * dt.itemsize)
    count = int(acc["count"])
    if stride == comps * dt.itemsize:
        arr = np.frombuffer(bytes(bin_[start:start + count * stride]), dtype=dt).reshape(count, comps)
    else:
        raw = np.frombuffer(bytes(bin_[start:start + count * stride]), dtype=np.uint8).reshape(count, stride)
        arr = raw[:, : comps * dt.itemsize].copy().view(dt).reshape(count, comps)
    if acc.get("normalized") and dt.kind in "iu":
        arr = arr.astype(np.float32) / float(np.iinfo(dt).max)
    return arr


def _image_bytes(doc: dict[str, Any], bin_: bytearray, img_idx: int) -> bytes:
    img = doc["images"][img_idx]
    bv = doc["bufferViews"][img["bufferView"]]
    s = int(bv.get("byteOffset", 0))
    return bytes(bin_[s:s + int(bv["byteLength"])])


def _rgb_to_hsv(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    mx, mn = rgb.max(-1), rgb.min(-1)
    d = mx - mn + 1e-6
    h = np.where(mx == r, ((g - b) / d) % 6, np.where(mx == g, (b - r) / d + 2, (r - g) / d + 4)) * 60.0
    s = np.where(mx > 1e-6, (mx - mn) / (mx + 1e-6), 0.0)
    return h, s, mx


def build_emissive_map(base_rgb: np.ndarray, intent: dict[str, bool], core_uv_tris: list[np.ndarray]) -> tuple[np.ndarray, dict[str, float]]:
    from PIL import Image, ImageDraw

    h, s, v = _rgb_to_hsv(base_rgb)
    mask = np.zeros(base_rgb.shape[:2], dtype=np.float32)
    if intent["warm"]:
        warm = ((h <= 55) | (h >= 335)) & (s > 0.45) & (v > 0.45)
        mask = np.maximum(mask, warm.astype(np.float32))
    if intent["glow"]:
        bright = (s > 0.5) & (v > 0.6)
        mask = np.maximum(mask, bright.astype(np.float32) * 0.9)
    emis = base_rgb * mask[..., None]
    core_px = 0
    if core_uv_tris:
        H, W = base_rgb.shape[:2]
        layer = Image.new("L", (W, H), 0)
        dr = ImageDraw.Draw(layer)
        for tri in core_uv_tris:
            dr.polygon([(float(u) * W, float(vv) * H) for u, vv in tri], fill=255)
        cm = np.asarray(layer, dtype=np.float32) / 255.0
        core_px = int((cm > 0.5).sum())
        core_col = np.clip(0.35 * base_rgb + 0.65 * CORE_RGB, 0, 1)
        emis = np.where(cm[..., None] > 0.5, np.maximum(emis, core_col), emis)
    stats = {"color_mask_ratio": round(float((mask > 0.5).mean()), 4), "core_px_ratio": round(core_px / float(mask.size), 4)}
    return np.clip(emis, 0, 1), stats


def _core_face_uvs(doc: dict[str, Any], bin_: bytearray) -> list[np.ndarray]:
    """籠子包核心：中心軸附近（半徑 < 55% 最大半徑）、高度 15–85% 的面＝核心。glTF 為 Y-up。"""
    pos_all, uv_all, tri_all = [], [], []
    base = 0
    for mesh in doc.get("meshes", []):
        for prim in mesh.get("primitives", []):
            at = prim.get("attributes", {})
            if "POSITION" not in at or "TEXCOORD_0" not in at:
                continue
            p = _accessor(doc, bin_, at["POSITION"]).astype(np.float64)
            uv = _accessor(doc, bin_, at["TEXCOORD_0"]).astype(np.float64)
            idx = _accessor(doc, bin_, prim["indices"]).reshape(-1, 3).astype(np.int64) if "indices" in prim else np.arange(len(p)).reshape(-1, 3)
            pos_all.append(p)
            uv_all.append(uv)
            tri_all.append(idx + base)
            base += len(p)
    if not pos_all:
        return []
    P, UV, T = np.vstack(pos_all), np.vstack(uv_all), np.vstack(tri_all)
    c = P[T].mean(axis=1)
    lo, hi = P.min(0), P.max(0)
    cx, cz = (lo[0] + hi[0]) / 2, (lo[2] + hi[2]) / 2
    r = np.hypot(c[:, 0] - cx, c[:, 2] - cz)
    rmax = max(np.hypot(P[:, 0] - cx, P[:, 2] - cz).max(), 1e-6)
    hy = (c[:, 1] - lo[1]) / max(hi[1] - lo[1], 1e-6)
    ang = np.arctan2(c[:, 2] - cz, c[:, 0] - cx)
    # TRELLIS 會把玻璃＋核心熔成籠條之間的一層內凹面（v25 提燈），不是中心軸上的獨立幾何：
    # 依「高度 × 方位角」分格，比同格最外層（籠條）凹進去的面＝核心；排除頂蓋與底座。
    hb = np.clip((hy * CORE_HEIGHT_BINS).astype(int), 0, CORE_HEIGHT_BINS - 1)
    ab = np.clip(((ang + np.pi) / (2 * np.pi) * CORE_ANGLE_BINS).astype(int), 0, CORE_ANGLE_BINS - 1)
    cell = hb * CORE_ANGLE_BINS + ab
    cell_max = np.zeros(CORE_HEIGHT_BINS * CORE_ANGLE_BINS)
    np.maximum.at(cell_max, cell, r)
    recessed = r < cell_max[cell] - CORE_RECESS_FRAC * rmax
    inner = r < 0.45 * rmax
    body = (hy > CORE_BODY_RANGE[0]) & (hy < CORE_BODY_RANGE[1])
    sel = body & (recessed | inner)
    return [UV[t] for t in T[sel]]


def _mesh_arrays(doc: dict[str, Any], bin_: bytearray) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    pos_all, uv_all, tri_all, base = [], [], [], 0
    for mesh in doc.get("meshes", []):
        for prim in mesh.get("primitives", []):
            at = prim.get("attributes", {})
            if "POSITION" not in at or "TEXCOORD_0" not in at:
                continue
            p = _accessor(doc, bin_, at["POSITION"]).astype(np.float64)
            uv = _accessor(doc, bin_, at["TEXCOORD_0"]).astype(np.float64)
            idx = _accessor(doc, bin_, prim["indices"]).reshape(-1, 3).astype(np.int64) if "indices" in prim else np.arange(len(p)).reshape(-1, 3)
            pos_all.append(p)
            uv_all.append(uv)
            tri_all.append(idx + base)
            base += len(p)
    if not pos_all:
        return None
    return np.vstack(pos_all), np.vstack(uv_all), np.vstack(tri_all)


def _rasterize_positions(P: np.ndarray, UV: np.ndarray, T: np.ndarray, size: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """在 UV 空間把每個三角形的 3D 位置內插到貼圖格點：回傳 (pos[H,W,3], valid[H,W], face_normal[H,W,3])。"""
    pos = np.zeros((size, size, 3), dtype=np.float32)
    nrm = np.zeros((size, size, 3), dtype=np.float32)
    valid = np.zeros((size, size), dtype=bool)
    fn = np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])
    fn /= np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-12)
    uvp = UV[T] * size  # (n,3,2)；glTF UV 原點在左上，v 向下＝影像列
    for k in range(len(T)):
        tri = uvp[k]
        x0, y0 = np.floor(tri.min(0)).astype(int)
        x1, y1 = np.ceil(tri.max(0)).astype(int)
        x0, y0 = max(x0, 0), max(y0, 0)
        x1, y1 = min(x1, size - 1), min(y1, size - 1)
        if x1 < x0 or y1 < y0:
            continue
        xs, ys = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
        (ax, ay), (bx, by), (cx, cy) = tri
        den = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
        if abs(den) < 1e-12:
            continue
        w0 = ((by - cy) * (xs - cx) + (cx - bx) * (ys - cy)) / den
        w1 = ((cy - ay) * (xs - cx) + (ax - cx) * (ys - cy)) / den
        w2 = 1 - w0 - w1
        inside = (w0 >= -1e-3) & (w1 >= -1e-3) & (w2 >= -1e-3)
        if not inside.any():
            continue
        p3 = P[T[k]]
        q = w0[..., None] * p3[0] + w1[..., None] * p3[1] + w2[..., None] * p3[2]
        sub_pos = pos[y0:y1 + 1, x0:x1 + 1]
        sub_val = valid[y0:y1 + 1, x0:x1 + 1]
        sub_pos[inside] = q[inside]
        sub_val[inside] = True
        nrm[y0:y1 + 1, x0:x1 + 1][inside] = fn[k]
    return pos, valid, nrm


def concept_projection_emissive(glb_doc: dict[str, Any], bin_: bytearray, concept_rgba: str, size: int,
                                mode: str = "warm") -> tuple[np.ndarray, dict[str, Any]] | None:
    """把正面概念圖（白底／RGBA）沿最吻合的水平軸正交投影到模型上，取亮暖色像素作 emissive。

    TRELLIS 會把籠內的熔岩核心貼成暗色（v26 前實測：原始 base color 暖色像素 0%，概念圖卻是亮橘），
    投影時籠條落在概念圖的暗色籠條像素上，自然被排除。
    mode="bright"：任意色相的高飽和亮色（s > BRIGHT_S_MIN、v > BRIGHT_V_MIN），給冷色電弧／魔法寶石用。
    """
    from PIL import Image

    arrs = _mesh_arrays(glb_doc, bin_)
    if arrs is None or not os.path.isfile(concept_rgba):
        return None
    P, UV, T = arrs
    im = Image.open(concept_rgba).convert("RGBA")
    rgba = np.asarray(im, dtype=np.float32) / 255.0
    alpha = rgba[..., 3] > 0.5
    if alpha.mean() > 0.97:  # 沒有去背：以白底判斷
        alpha = rgba[..., :3].min(-1) < 0.94
    ys, xs = np.nonzero(alpha)
    if len(xs) < 100:
        return None
    ax0, ax1, ay0, ay1 = xs.min(), xs.max(), ys.min(), ys.max()
    lo, hi = P.min(0), P.max(0)
    best = None
    # glTF Y-up；候選投影：沿 ±Z 看（螢幕 x = ±X），沿 ±X 看（螢幕 x = ∓Z）
    for name, hx, sgn in (("+Z", 0, 1.0), ("-Z", 0, -1.0), ("+X", 2, -1.0), ("-X", 2, 1.0)):
        u = (P[:, hx] - lo[hx]) / max(hi[hx] - lo[hx], 1e-6)
        u = u if sgn > 0 else 1 - u
        v = 1 - (P[:, 1] - lo[1]) / max(hi[1] - lo[1], 1e-6)
        from PIL import ImageDraw

        px = ax0 + u * (ax1 - ax0)
        py = ay0 + v * (ay1 - ay0)
        sil_img = Image.new("L", (alpha.shape[1], alpha.shape[0]), 0)
        dr = ImageDraw.Draw(sil_img)
        for t in T:
            dr.polygon([(float(px[i]), float(py[i])) for i in t], fill=255)
        sil = np.asarray(sil_img) > 0
        iou = float((sil & alpha).sum()) / max(float((sil | alpha).sum()), 1.0)
        if best is None or iou > best[1]:
            best = (name, iou, hx, sgn)
    name, iou, hx, sgn = best
    pos, valid, nrm = _rasterize_positions(P, UV, T, size)
    # 與投影軸接近垂直的面（側面）正交投影會拉成橫紋：只在 |n·軸| 夠大的面上使用投影色
    axis_idx = 2 if name.endswith("Z") else 0
    facing = np.abs(nrm[..., axis_idx]) > PROJECTION_MIN_FACING
    u = (pos[..., hx] - lo[hx]) / max(hi[hx] - lo[hx], 1e-6)
    u = u if sgn > 0 else 1 - u
    v = 1 - (pos[..., 1] - lo[1]) / max(hi[1] - lo[1], 1e-6)
    px = np.clip((ax0 + u * (ax1 - ax0)).astype(int), 0, rgba.shape[1] - 1)
    py = np.clip((ay0 + v * (ay1 - ay0)).astype(int), 0, rgba.shape[0] - 1)
    sample = rgba[py, px, :3]
    h, s_, vv = _rgb_to_hsv(sample)
    if mode == "bright":
        color = (s_ > BRIGHT_S_MIN) & (vv > BRIGHT_V_MIN)
    else:
        color = ((h <= 55) | (h >= 335)) & (s_ > 0.5) & (vv > 0.55)
    sel = color & valid & facing & alpha[py, px]
    emis = np.where(sel[..., None], sample, 0.0)
    return emis, {"projection": name, "projection_mode": mode, "silhouette_iou": round(iou, 3),
                  "projected_ratio": round(float(sel.mean()), 4)}


def inject_emissive(glb_in: str, glb_out: str, *, asset_id: str, prompt: str, concept_rgba: str | None = None) -> dict[str, Any]:
    from PIL import Image

    intent = emissive_intent(asset_id, prompt)
    if not intent["any"]:
        return {"ok": True, "applied": False, "reason": "no_emissive_intent"}
    doc, bin_ = _read_glb(glb_in)
    mats = doc.get("materials") or []
    tex_idx = next(((m.get("pbrMetallicRoughness") or {}).get("baseColorTexture", {}).get("index") for m in mats
                    if (m.get("pbrMetallicRoughness") or {}).get("baseColorTexture")), None)
    if tex_idx is None:
        return {"ok": True, "applied": False, "reason": "no_base_color_texture"}
    tex = doc["textures"][tex_idx]
    base = Image.open(io.BytesIO(_image_bytes(doc, bin_, tex["source"]))).convert("RGB")
    base_rgb = np.asarray(base, dtype=np.float32) / 255.0
    core = _core_face_uvs(doc, bin_) if (intent["core"] and CORE_GEOMETRY_ENABLED) else []
    emis, stats = build_emissive_map(base_rgb, intent, core)
    if (intent["warm"] or intent.get("magic")) and concept_rgba:
        proj = concept_projection_emissive(doc, bin_, concept_rgba, base_rgb.shape[0],
                                           mode="warm" if intent["warm"] else "bright")
        if proj is not None:
            pe, pstats = proj
            stats.update(pstats)
            if pstats["silhouette_iou"] >= PROJECTION_MIN_IOU:
                emis = np.maximum(emis, pe)
                stats["projected_used"] = True
    if stats["color_mask_ratio"] < 1e-4 and stats["core_px_ratio"] < 1e-4 and not stats.get("projected_used"):
        return {"ok": True, "applied": False, "reason": "empty_mask", "intent": intent, **stats}
    buf = io.BytesIO()
    Image.fromarray((emis * 255).astype(np.uint8)).save(buf, format="PNG", optimize=True)
    png = buf.getvalue()
    while len(bin_) % 4:
        bin_.append(0)
    bv_idx = len(doc.setdefault("bufferViews", []))
    doc["bufferViews"].append({"buffer": 0, "byteOffset": len(bin_), "byteLength": len(png)})
    bin_.extend(png)
    img_idx = len(doc.setdefault("images", []))
    doc["images"].append({"bufferView": bv_idx, "mimeType": "image/png", "name": "emissive"})
    new_tex = {"source": img_idx}
    if "sampler" in tex:
        new_tex["sampler"] = tex["sampler"]
    et_idx = len(doc["textures"])
    doc["textures"].append(new_tex)
    for m in mats:
        tc = {"index": et_idx}
        bct = (m.get("pbrMetallicRoughness") or {}).get("baseColorTexture") or {}
        if "texCoord" in bct:
            tc["texCoord"] = bct["texCoord"]
        m["emissiveTexture"] = tc
        m["emissiveFactor"] = [1.0, 1.0, 1.0]
        m.setdefault("extensions", {})["KHR_materials_emissive_strength"] = {"emissiveStrength": EMISSIVE_STRENGTH}
    used = doc.setdefault("extensionsUsed", [])
    if "KHR_materials_emissive_strength" not in used:
        used.append("KHR_materials_emissive_strength")
    _write_glb(glb_out, doc, bin_)
    return {"ok": True, "applied": True, "intent": intent, "core_faces": len(core), "emissive_strength": EMISSIVE_STRENGTH, **stats}


VLM_EMISSIVE_NOTE = (
    " NOTE: this asset has an intended glowing/emissive part. Glow is delivered through an emissive texture "
    "(KHR_materials_emissive_strength); the contact sheet has no bloom, so a glowing core appears as a bright "
    "saturated area (warm like fire, or cool like electric arcs and magic gems) rather than casting light. Judge whether the glowing element is present and bright; "
    "do NOT fail the asset only because it does not emit real light or bloom."
)
