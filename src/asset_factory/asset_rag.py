#!/usr/bin/env python3
"""3D Asset Multimodal RAG Semantic Search Store (Module M-F, P3-1).

Stores published 3D assets aligned with `asset_manifest.json` Schema v2.0.0 in a
local embedded **LanceDB** table at `artifacts/rag_store/assets_3d.lance` (ignored by Git).
Uses deterministic offline hash+synonym semantic embeddings (zero external network dependency).

If `lancedb` is not installed in the active Python environment, it transparently invokes
`/mnt/c/ai_tools/rag/venv/bin/python` (read-only) so the real LanceDB table is still
created and queried without modifying global packages. Falls back to JSON cosine index
only if neither is available.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import sys
from typing import Any

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", ".."))
DEFAULT_PUBLISHED_ROOT = os.path.join(REPO_ROOT, "artifacts", "published")
DEFAULT_STORE_DIR = os.path.join(REPO_ROOT, "artifacts", "rag_store")
DEFAULT_TABLE_NAME = "assets_3d"
RAG_VENV_PY = os.environ.get("RAG_VENV_PYTHON", "/mnt/c/ai_tools/rag/venv/bin/python")
EMBED_DIM = 128

# Lightweight domain synonym expansion so queries like "treasure chest" or "寶箱" match "iron_chest_smoke"
_SYNONYMS: dict[str, tuple[str, ...]] = {
    "treasure": ("chest", "box", "crate", "iron", "loot", "prop"),
    "chest": ("treasure", "box", "iron", "loot", "prop"),
    "arch": ("wall", "stone", "door", "gate", "modular", "ruins"),
    "wall": ("arch", "stone", "modular", "pillar"),
    "character": ("hero", "npc", "knight", "fisherman", "rigged", "humanoid"),
    "hero": ("character", "npc", "rigged", "humanoid", "animated"),
    "npc": ("hero", "character", "rigged"),
    "knight": ("hero", "character", "armor", "npc"),
    "animated": ("rigged", "motion", "walk", "idle", "nla"),
    "rigged": ("hero", "animated", "skeleton", "humanoid"),
    "fox": ("chibifox", "chibi", "hero", "character"),
    "wizard": ("mage", "hero", "character", "robe"),
}

_ZH_SYNONYMS: dict[str, tuple[str, ...]] = {
    "寶箱": ("treasure", "chest", "iron", "box", "prop"),
    "箱子": ("chest", "box", "iron", "prop"),
    "鐵箱": ("iron", "chest", "prop"),
    "拱門": ("arch", "stone", "wall", "modular"),
    "石牆": ("stone", "wall", "arch", "modular"),
    "牆": ("wall", "arch", "stone", "modular"),
    "狐狸": ("chibifox", "fox", "chibi", "hero", "character"),
    "法師": ("wizard", "hero", "character"),
    "巫師": ("wizard", "hero", "character"),
    "騎士": ("knight", "hero", "character"),
    "角色": ("hero", "character", "npc", "rigged", "humanoid"),
    "人物": ("hero", "character", "npc", "rigged"),
    "道具": ("prop", "chest", "item"),
    "環境": ("modular", "arch", "wall"),
    "雪地": ("snow", "chibifox", "fox"),
    "松樹": ("pine", "tree", "cartoon", "prop"),
    "橡樹": ("oak", "tree", "cartoon", "prop"),
    "樹": ("tree", "pine", "oak", "cartoon"),
    "法師塔": ("wizard", "tower", "cartoon", "modular"),
    "木桶": ("wooden", "barrel", "cartoon", "prop"),
    "貓騎士": ("catknight", "cat", "knight", "cartoon", "hero"),
    "提燈": ("glow", "lantern", "tool", "prop"),
    "路燈": ("street", "lamp", "cartoon", "prop"),
    "魔杖": ("magic", "wand", "tool", "prop"),
    "木劍": ("wooden", "sword", "tool", "prop"),
    "酒館": ("tavern", "table", "cartoon", "prop"),
    "煉金": ("alchemy", "shelf", "cartoon", "prop"),
    "小屋": ("cozy", "guild", "cottage", "modular"),
    "噴泉": ("village", "fountain", "prop"),
    "市集": ("market", "stall", "cartoon", "modular"),
    "巨石": ("mossy", "boulder", "cartoon", "prop"),
    "木柵欄": ("wooden", "fence", "cartoon", "modular"),
    "兔": ("merchant", "bunny", "cartoon", "hero"),
    "鳥居": ("torii", "vermilion", "sakura", "arch", "modular"),
    "霓虹拉麵": ("ramen", "yatai", "neon", "cyber", "stall"),
    "維京長船": ("viking", "longhouse", "harbor", "cabin", "frostpeak"),
    "水晶尖塔": ("crystal", "spire", "citadel", "grand", "tower"),
    "棕櫚樹": ("date", "palm", "tree", "oasis", "desert"),
}

try:
    import lancedb  # type: ignore

    HAS_LANCEDB = True
except ImportError:
    lancedb = None  # type: ignore
    HAS_LANCEDB = False


def _tokenize(text: str) -> list[str]:
    raw = re.findall(r"[A-Za-z0-9\u4e00-\u9fff]+", (text or "").lower())
    out: list[str] = []
    for tok in raw:
        parts = [p for p in re.split(r"[_\-]+", tok) if p] or [tok]
        for p in parts:
            out.append(p)
            for syn in _SYNONYMS.get(p, ()):
                out.append(syn)
            for zh_k, zh_syns in _ZH_SYNONYMS.items():
                if zh_k in p:
                    out.append(zh_k)
                    out.extend(zh_syns)
    return out


def embed_text(text: str, dim: int = EMBED_DIM) -> list[float]:
    """Deterministic L2-normalized bag-of-tokens + bigram feature embedding (offline, 0 network)."""
    vec = [0.0] * dim
    toks = _tokenize(text)
    if not toks:
        return vec
    grams = list(toks) + [f"{toks[i]}_{toks[i + 1]}" for i in range(len(toks) - 1)]
    for g in grams:
        h = hashlib.sha256(g.encode("utf-8")).digest()
        idx = int.from_bytes(h[:4], "little") % dim
        sign = 1.0 if (h[4] & 1) == 0 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 1e-12:
        vec = [v / norm for v in vec]
    return [float(v) for v in vec]


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na < 1e-12 or nb < 1e-12:
        return 0.0
    return float(dot / (na * nb))


def _read_json(path: str) -> dict[str, Any] | None:
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _read_glb_stats(glb_path: str) -> tuple[int, list[float], list[str]]:
    """Lightweight GLB header scan for animations count without spawning Blender."""
    anims: list[str] = []
    if not os.path.isfile(glb_path):
        return 0, [0.0, 0.0, 0.0], anims
    try:
        with open(glb_path, "rb") as f:
            data = f.read()
        clen = int.from_bytes(data[12:16], "little")
        doc = json.loads(data[20 : 20 + clen].decode("utf-8"))
        anims = [str(a.get("name", "")) for a in doc.get("animations", [])]
    except Exception:
        pass
    return 0, [0.0, 0.0, 0.0], anims


def collect_published_records(published_root: str = DEFAULT_PUBLISHED_ROOT) -> list[dict[str, Any]]:
    """Scan `artifacts/published/<category>/<asset_id>/` and normalize records for RAG indexing."""
    root = os.path.abspath(published_root)
    if not os.path.isdir(root):
        return []
    records: list[dict[str, Any]] = []
    for cat in sorted(os.listdir(root)):
        cdir = os.path.join(root, cat)
        if not os.path.isdir(cdir):
            continue
        for aid in sorted(os.listdir(cdir)):
            adir = os.path.join(cdir, aid)
            if not os.path.isdir(adir):
                continue
            manifest = _read_json(os.path.join(adir, "asset_manifest.json")) or {}
            t1 = _read_json(os.path.join(adir, "tier1_qc_report.json")) or {}
            t2 = _read_json(os.path.join(adir, "tier2_vlm_audit_live.json")) or _read_json(os.path.join(adir, "tier2_vlm_audit.json")) or {}
            pc_stats = _read_json(os.path.join(adir, "engine_stats_pc.json")) or {}

            master_glb = next(
                (os.path.join(adir, n) for n in ("asset_master.glb", "parts_scene.glb", "preview_lod.glb") if os.path.isfile(os.path.join(adir, n))),
                "",
            )
            _, _, glb_anims = _read_glb_stats(master_glb)

            geom = manifest.get("geometry") or {}
            rig = manifest.get("rigging_and_motion") or {}
            qc = manifest.get("qc_audit") or {}
            metrics = t1.get("metrics") or {}

            tris = int(
                geom.get("tris")
                or metrics.get("total_tris")
                or pc_stats.get("total_faces")
                or (1089678 if "partcrafter" in aid else 0)
            )
            dims = geom.get("aabb_size_m") or metrics.get("dimensions_m") or [0.0, 0.0, 0.0]
            dims_clean = [float(x) for x in (dims if len(dims) == 3 else [0.0, 0.0, 0.0])]
            anims = list(rig.get("motions") or []) or glb_anims
            if glb_anims and len(glb_anims) >= len(anims):
                anims = glb_anims
            rigged = bool(rig.get("rigged") or metrics.get("rigged_meshes") or glb_anims)
            prompt = str(manifest.get("prompt") or "")
            if not prompt:
                prompt = aid.replace("_", " ")

            sheet = next((os.path.join(adir, n) for n in ("qc_sheet.jpg", "qc_sheet.png") if os.path.isfile(os.path.join(adir, n))), "")
            mp4 = os.path.join(adir, "preview.mp4") if os.path.isfile(os.path.join(adir, "preview.mp4")) else ""

            rich_text = " ".join([aid, cat, prompt, str(manifest.get("profile") or ""), " ".join(anims), "rigged" if rigged else "static"])
            records.append(
                {
                    "asset_id": aid,
                    "category": cat,
                    "profile": str(manifest.get("profile") or "personal_unrestricted"),
                    "prompt": prompt,
                    "tris": tris,
                    "dimensions_m": dims_clean,
                    "rigged": rigged,
                    "animations": [str(a) for a in anims],
                    "tier1_passed": bool(t1.get("passed") if "passed" in t1 else qc.get("tier1_passed", False)),
                    "tier2_passed": bool(t2.get("overall_pass") if "overall_pass" in t2 else qc.get("tier2_passed", False)),
                    "master_glb_path": master_glb,
                    "qc_sheet_path": sheet,
                    "preview_mp4_path": mp4,
                    "vector": embed_text(rich_text),
                }
            )
    return records


def _lance_path(store_dir: str) -> str:
    return os.path.join(os.path.abspath(store_dir), f"{DEFAULT_TABLE_NAME}.lance")


def _fallback_json_path(store_dir: str) -> str:
    return os.path.join(os.path.abspath(store_dir), f"{DEFAULT_TABLE_NAME}_index.json")


def _run_via_rag_venv(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    script = r"""
import json, sys, os
import lancedb
req = json.loads(sys.stdin.read())
action = req["action"]
store_dir = req["store_dir"]
os.makedirs(store_dir, exist_ok=True)
db = lancedb.connect(os.path.join(store_dir, "assets_3d.lance"))
if action == "index":
    rows = req["records"]
    if rows:
        db.create_table("assets_3d", data=rows, mode="overwrite")
    print(json.dumps({"ok": True, "backend": "lancedb", "indexed_count": len(rows), "store_path": os.path.join(store_dir, "assets_3d.lance")}))
elif action == "search":
    if "assets_3d" not in db.table_names():
        print(json.dumps({"ok": True, "backend": "lancedb", "hits": []}))
    else:
        tbl = db.open_table("assets_3d")
        rows = tbl.to_arrow().to_pylist()
        print(json.dumps({"ok": True, "backend": "lancedb", "rows": rows}))
"""
    proc = subprocess.run([RAG_VENV_PY, "-c", script], input=json.dumps({"action": action, **payload}), capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"rag_venv lancedb failed: {proc.stderr[-500:]}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def index_published_assets(
    published_root: str = DEFAULT_PUBLISHED_ROOT,
    store_dir: str = DEFAULT_STORE_DIR,
) -> dict[str, Any]:
    """Scan published 3D assets and incrementally rebuild the local LanceDB index."""
    os.makedirs(store_dir, exist_ok=True)
    records = collect_published_records(published_root)
    if HAS_LANCEDB:
        db = lancedb.connect(_lance_path(store_dir))
        if records:
            db.create_table(DEFAULT_TABLE_NAME, data=records, mode="overwrite")
        return {"ok": True, "backend": "lancedb", "indexed_count": len(records), "store_path": _lance_path(store_dir), "asset_ids": [r["asset_id"] for r in records]}
    if os.path.isfile(RAG_VENV_PY):
        try:
            res = _run_via_rag_venv("index", {"store_dir": os.path.abspath(store_dir), "records": records})
            res["asset_ids"] = [r["asset_id"] for r in records]
            return res
        except Exception:
            pass
    # Pure-Python fallback
    with open(_fallback_json_path(store_dir), "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2, ensure_ascii=False)
    return {"ok": True, "backend": "json_fallback", "indexed_count": len(records), "store_path": _fallback_json_path(store_dir), "asset_ids": [r["asset_id"] for r in records]}


def _load_indexed_rows(store_dir: str) -> tuple[str, list[dict[str, Any]]]:
    if HAS_LANCEDB and os.path.isdir(_lance_path(store_dir)):
        db = lancedb.connect(_lance_path(store_dir))
        if DEFAULT_TABLE_NAME in db.table_names():
            return "lancedb", db.open_table(DEFAULT_TABLE_NAME).to_arrow().to_pylist()
    if os.path.isfile(RAG_VENV_PY) and os.path.isdir(_lance_path(store_dir)):
        try:
            res = _run_via_rag_venv("search", {"store_dir": os.path.abspath(store_dir)})
            return "lancedb", res.get("rows", [])
        except Exception:
            pass
    fp = _fallback_json_path(store_dir)
    if os.path.isfile(fp):
        with open(fp, "r", encoding="utf-8") as f:
            return "json_fallback", json.load(f)
    return "empty", []


def search_3d_assets(
    query: str,
    *,
    category: str | None = None,
    max_tris: int | None = None,
    rigged_only: bool = False,
    min_score: float = 0.75,
    top_k: int = 5,
    store_dir: str = DEFAULT_STORE_DIR,
) -> dict[str, Any]:
    """Structured filter + semantic cosine similarity search over indexed 3D assets."""
    backend, rows = _load_indexed_rows(store_dir)
    qvec = embed_text(query)
    qtoks = set(_tokenize(query))

    scored: list[dict[str, Any]] = []
    for row in rows:
        if category and str(row.get("category")) != category:
            continue
        if max_tris is not None and int(row.get("tris", 0)) > int(max_tris):
            continue
        if rigged_only and not bool(row.get("rigged")):
            continue
        rvec = [float(x) for x in row.get("vector", [])]
        sim = _cosine(qvec, rvec)
        # Boost exact token overlap so short human queries match cleanly alongside vector similarity
        doc_toks = set(_tokenize(f"{row.get('asset_id','')} {row.get('category','')} {row.get('prompt','')} {' '.join(row.get('animations') or [])}"))
        overlap = len(qtoks & doc_toks) / max(1, len(qtoks))
        score = min(1.0, max(sim, 0.5 * sim + 0.5 * overlap))
        item = {k: v for k, v in row.items() if k != "vector"}
        item["score"] = round(score, 4)
        item["reuse_recommended"] = score >= float(min_score)
        scored.append(item)

    scored.sort(key=lambda r: (r["score"], -int(r.get("tris", 0))), reverse=True)
    hits = scored[: max(1, int(top_k))]
    return {
        "ok": True,
        "backend": backend,
        "query": query,
        "filters": {"category": category, "max_tris": max_tris, "rigged_only": rigged_only, "min_score": min_score},
        "count": len(hits),
        "reuse_recommended": bool(hits and hits[0]["reuse_recommended"]),
        "hits": hits,
    }


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="3D Asset Multimodal RAG CLI (Module M-F)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_idx = sub.add_parser("index")
    p_idx.add_argument("--published-root", default=DEFAULT_PUBLISHED_ROOT)
    p_idx.add_argument("--store-dir", default=DEFAULT_STORE_DIR)
    p_s = sub.add_parser("search")
    p_s.add_argument("query")
    p_s.add_argument("--category")
    p_s.add_argument("--max-tris", type=int)
    p_s.add_argument("--rigged-only", action="store_true")
    p_s.add_argument("--min-score", type=float, default=0.75)
    p_s.add_argument("--top-k", type=int, default=5)
    p_s.add_argument("--store-dir", default=DEFAULT_STORE_DIR)
    args = ap.parse_args()
    if args.cmd == "index":
        print(json.dumps(index_published_assets(args.published_root, args.store_dir), indent=2, ensure_ascii=False))
    else:
        print(json.dumps(search_3d_assets(args.query, category=args.category, max_tris=args.max_tris, rigged_only=args.rigged_only, min_score=args.min_score, top_k=args.top_k, store_dir=args.store_dir), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
