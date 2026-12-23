#!/usr/bin/env python3
"""Workbench write-back for published assets: in-place GLB edits, immutable versions, rollback, crash recovery.

- Pure-Python GLB editing. Nothing is re-exported through Blender, so meshes, textures, materials and skins stay
  byte-identical; edited animation data is appended to the end of the BIN chunk and only the target samplers move to it.
- Every write is checked with the existing Tier-1 QC on both the current file and the candidate; a gate that newly
  fails blocks the write, a gate that already failed is only listed.
- Versions live in artifacts/workbench_versions/ (outside published/). published/ is only touched after the new
  version is on disk, guarded by a per-asset flock and a pending.json journal.
"""
from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

from .qc_cli import run_qc

API_VERSION = "1.0"
CATEGORIES = ("hero", "modular", "prop")
ASSET_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
PATCH_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
OPERATIONS = ("set_node_transform", "set_animation_speed")
MASTER, TIER1, MANIFEST = "asset_master.glb", "tier1_qc_report.json", "asset_manifest.json"
FILES = (MASTER, TIER1, MANIFEST)  # publish order: the manifest (and with it the revision) goes last
VERSIONS_DIR = "workbench_versions"
MAX_GLB = 64 * 1024 * 1024
SPEED_MIN, SPEED_MAX = 0.1, 4.0
TRANSLATION_MAX, SCALE_MAX = 1000.0, 100.0
QC_TIMEOUT_S = 300
LOCK_WAIT_S = 5.0
ACTIVE_STATUS = {"RUNNING", "QUEUED"}


class WorkbenchError(Exception):
    def __init__(self, status: int, code: str, message: str, **extra: Any):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat()


# ---------------------------------------------------------------- revision (same algorithm as AI Workbench)
def iso(value: Any, fallback_ns: int) -> str:
    try:
        return datetime.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        return datetime.fromtimestamp(fallback_ns / 1e9, timezone.utc).isoformat(timespec="seconds")


def revision_of(asset_id: str, updated_at: str, master_sha256: str) -> str:
    body = json.dumps({"asset_id": asset_id, "updated_at": updated_at, "master_sha256": master_sha256}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(body.encode())


# ---------------------------------------------------------------- GLB
class PatchRejected(Exception):
    """The operation cannot be applied safely to this file."""


class Glb:
    """One GLB. The original BIN bytes are never modified, only appended to."""

    def __init__(self, data: bytes):
        try:
            magic, version, length = struct.unpack_from("<III", data, 0)
            if magic != 0x46546C67 or version != 2 or length != len(data):
                raise PatchRejected("不是完整的 GLB 2.0 檔案")
            chunks, off = [], 12
            while off < length:
                size, kind = struct.unpack_from("<II", data, off)
                if off + 8 + size > length:
                    raise PatchRejected("GLB 區段超出檔案範圍")
                chunks.append((kind, data[off + 8:off + 8 + size]))
                off += 8 + size
            if len(chunks) < 2 or chunks[0][0] != 0x4E4F534A or chunks[1][0] != 0x004E4942:
                raise PatchRejected("GLB 缺少 JSON 或 BIN 區段")
            self.gltf: dict[str, Any] = json.loads(chunks[0][1])
            buffers = self.gltf["buffers"]
            if len(buffers) != 1 or "uri" in buffers[0] or buffers[0]["byteLength"] > len(chunks[1][1]):
                raise PatchRejected("只支援單一內嵌 buffer 的 GLB")
        except (struct.error, ValueError, KeyError, TypeError):
            raise PatchRejected("GLB 內容無法解析") from None
        self.bin = bytearray(chunks[1][1][:buffers[0]["byteLength"]])
        self.original_len = len(self.bin)
        self.rest = chunks[2:]

    def dump(self) -> bytes:
        g = copy.deepcopy(self.gltf)
        g["buffers"][0]["byteLength"] = len(self.bin)
        head = json.dumps(g, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
        head += b" " * (-len(head) % 4)
        body = bytes(self.bin) + b"\0" * (-len(self.bin) % 4)
        parts = b"".join(struct.pack("<II", len(c), k) + c for k, c in ((0x4E4F534A, head), (0x004E4942, body), *self.rest))
        return struct.pack("<III", 0x46546C67, 2, 12 + len(parts)) + parts

    # ------------------------------------------------------------ lookup
    def _unique(self, kind: str, name: str, label: str) -> int:
        hits = [i for i, x in enumerate(self.gltf.get(kind, [])) if x.get("name") == name]
        if not hits:
            raise PatchRejected(f"找不到{label} {name!r}")
        if len(hits) > 1:
            raise PatchRejected(f"有 {len(hits)} 個{label}都叫 {name!r}，無法確定要改哪一個")
        return hits[0]

    def editable_nodes(self) -> set[int]:
        skins = self.gltf.get("skins") or []
        if skins:
            return {j for s in skins for j in s["joints"]}
        scenes = self.gltf.get("scenes") or [{}]
        return set(scenes[self.gltf.get("scene", 0)].get("nodes", []))

    # ------------------------------------------------------------ accessors
    def _read(self, index: int, width: int) -> list[tuple[float, ...]]:
        a = self.gltf["accessors"][index]
        if a.get("componentType") != 5126 or a.get("normalized") or "sparse" in a or "bufferView" not in a:
            raise PatchRejected("動畫使用量化或稀疏格式，不支援修改")
        if a.get("type") != {1: "SCALAR", 3: "VEC3", 4: "VEC4"}[width]:
            raise PatchRejected("動畫資料的型別與預期不同")
        v = self.gltf["bufferViews"][a["bufferView"]]
        stride, off = v.get("byteStride") or 4 * width, v.get("byteOffset", 0) + a.get("byteOffset", 0)
        if a["count"] < 1 or off + stride * (a["count"] - 1) + 4 * width > len(self.bin):
            raise PatchRejected("動畫資料超出檔案範圍")
        rows = [struct.unpack_from(f"<{width}f", self.bin, off + i * stride) for i in range(a["count"])]
        if not all(math.isfinite(x) for r in rows for x in r):
            raise PatchRejected("動畫資料含有非數值")
        return rows

    def _append(self, source: int, rows: list[tuple[float, ...]]) -> int:
        """Store rows as a new accessor + bufferView at the end of BIN; the source accessor stays as it was."""
        raw = b"".join(struct.pack(f"<{len(r)}f", *r) for r in rows)
        stored = list(struct.iter_unpack(f"<{len(rows[0])}f", raw))  # min/max must match the float32 values
        self.bin += b"\0" * (-len(self.bin) % 4)
        views, accs = self.gltf["bufferViews"], self.gltf["accessors"]
        views.append({"buffer": 0, "byteOffset": len(self.bin), "byteLength": len(raw)})
        self.bin += raw
        old = accs[source]
        new = {k: copy.deepcopy(v) for k, v in old.items() if k not in ("byteOffset", "min", "max")} | {"bufferView": len(views) - 1}
        if "min" in old or "max" in old or len(rows[0]) == 1:
            new["min"], new["max"] = [min(c) for c in zip(*stored)], [max(c) for c in zip(*stored)]
        accs.append(new)
        return len(accs) - 1

    @staticmethod
    def _check_sampler(s: dict[str, Any]) -> None:
        if s.get("interpolation", "LINEAR") not in ("LINEAR", "STEP"):
            raise PatchRejected("CUBICSPLINE 動畫不支援修改")

    # ------------------------------------------------------------ operations
    def apply(self, operations: list[dict[str, Any]]) -> None:
        for i, op in enumerate(operations):
            try:
                if op.get("op") == "set_node_transform":
                    self._transform(op)
                elif op.get("op") == "set_animation_speed":
                    self._speed(op)
                else:
                    raise PatchRejected(f"不支援的操作 {op.get('op')!r}")
            except PatchRejected as e:
                raise PatchRejected(f"第 {i + 1} 項：{e}") from None
            except (KeyError, IndexError, TypeError, ValueError, OverflowError, struct.error):
                raise PatchRejected(f"第 {i + 1} 項：GLB 結構或操作內容不符預期") from None

    def _transform(self, op: dict[str, Any]) -> None:
        index = self._unique("nodes", op["node"], "節點")
        node = self.gltf["nodes"][index]
        if index not in self.editable_nodes():
            raise PatchRejected(f"{op['node']!r} 不是可編輯的節點（有骨架的資產限關節，靜態資產限最上層節點）")
        if "matrix" in node:
            raise PatchRejected(f"{op['node']!r} 使用 matrix 而非 TRS，不支援修改")
        t, r, s = (None if op.get(k) is None else [float(x) for x in op[k]] for k in ("translation", "rotation_quat", "scale"))
        if t is None and r is None and s is None:
            raise PatchRejected("沒有指定要修改的內容")
        if any(v is not None and (len(v) != n or not all(map(math.isfinite, v))) for v, n in ((t, 3), (r, 4), (s, 3))):
            raise PatchRejected("數值不合法")
        if t is not None:
            if max(map(abs, t)) > TRANSLATION_MAX:
                raise PatchRejected("位移超出範圍")
            old = node.get("translation", [0.0, 0.0, 0.0])
            d = [a - b for a, b in zip(t, old)]
            self._shift_tracks(index, "translation", 3, lambda k: tuple(a + b for a, b in zip(k, d)))
            node["translation"] = t
        if r is not None:
            if abs(math.hypot(*r) - 1) > 1e-3:
                raise PatchRejected("旋轉不是單位四元數")
            r = _unit(r)
            x, y, z, w = _unit(node.get("rotation", [0.0, 0.0, 0.0, 1.0]))
            d = _mul(r, (-x, -y, -z, w))
            self._shift_tracks(index, "rotation", 4, lambda k: tuple(_unit(_mul(d, k))))
            node["rotation"] = r
        if s is not None:
            old = node.get("scale", [1.0, 1.0, 1.0])
            if any(b == 0 for b in old):
                raise PatchRejected("原本的縮放為 0，無法計算調整量")
            if any(a * b <= 0 or not 1 / SCALE_MAX <= abs(a) <= SCALE_MAX for a, b in zip(s, old)):
                raise PatchRejected("縮放超出範圍，或正負號與原本不同")
            d = [a / b for a, b in zip(s, old)]
            self._shift_tracks(index, "scale", 3, lambda k: tuple(a * b for a, b in zip(k, d)))
            node["scale"] = s

    def _shift_tracks(self, node: int, path: str, width: int, change: Callable[[tuple[float, ...]], tuple[float, ...]]) -> None:
        """Apply the same adjustment to every key of every animation track of this node."""
        for anim in self.gltf.get("animations", []):
            for ch in anim["channels"]:
                if ch.get("target", {}).get("node") != node or ch["target"].get("path") != path:
                    continue
                sampler = anim["samplers"][ch["sampler"]]
                self._check_sampler(sampler)
                output = self._append(sampler["output"], [change(k) for k in self._read(sampler["output"], width)])
                if sum(c["sampler"] == ch["sampler"] for c in anim["channels"]) > 1:  # another node plays the same sampler
                    anim["samplers"].append({**sampler, "output": output})
                    ch["sampler"] = len(anim["samplers"]) - 1
                else:
                    sampler["output"] = output

    def _speed(self, op: dict[str, Any]) -> None:
        anim = self.gltf["animations"][self._unique("animations", op["animation"], "動畫")]
        speed = float(op["speed"])
        if not (math.isfinite(speed) and SPEED_MIN <= speed <= SPEED_MAX):
            raise PatchRejected(f"動畫速率必須在 {SPEED_MIN}–{SPEED_MAX}")
        moved: dict[int, int] = {}
        for s in anim["samplers"]:
            self._check_sampler(s)
            if s["input"] not in moved:
                moved[s["input"]] = self._append(s["input"], [(t / speed,) for (t,) in self._read(s["input"], 1)])
            s["input"] = moved[s["input"]]


def _mul(a: Any, b: Any) -> tuple[float, float, float, float]:
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by, aw * by - ax * bz + ay * bw + az * bx, aw * bz + ax * by - ay * bx + az * bw, aw * bw - ax * bx - ay * by - az * bz)


def _unit(q: Any) -> list[float]:
    n = math.hypot(*q)
    if n < 1e-9:
        raise PatchRejected("旋轉不是單位四元數")
    return [float(x) / n for x in q]


def patch_glb(data: bytes, operations: list[dict[str, Any]]) -> bytes:
    g = Glb(data)
    g.apply(operations)
    return g.dump()


# ---------------------------------------------------------------- files
def _fsync_dir(path: str) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write(path: str, data: bytes, mode: int = 0o644) -> None:
    with open(path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(path, mode)


def _read(path: str, limit: int = MAX_GLB) -> bytes | None:
    """None if missing. Refuses symlinks and anything that is not a regular file."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError:
        raise WorkbenchError(409, "asset_unreadable", f"{os.path.basename(path)} 無法讀取或是連結") from None
    with os.fdopen(fd, "rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise WorkbenchError(409, "asset_too_large", f"{os.path.basename(path)} 超過大小上限")
    return data


def _dict(x: Any) -> dict[str, Any]:
    return x if isinstance(x, dict) else {}


class State:
    """What is published right now, read once."""

    def __init__(self, asset_id: str, pub: str):
        self.files = {n: _read(os.path.join(pub, n)) for n in FILES}
        raw, self.manifest, self.report = self.files, {}, None
        try:
            self.manifest = _dict(json.loads(raw[MANIFEST] or b"{}"))
        except ValueError:
            pass
        try:
            self.report = _dict(json.loads(raw[TIER1])) if raw[TIER1] is not None else None
        except ValueError:
            pass
        master = raw[MASTER]
        mtime = os.stat(os.path.join(pub, MANIFEST)).st_mtime_ns if raw[MANIFEST] is not None else 0
        self.sha = {n: sha256(b) if b is not None else None for n, b in raw.items()}
        self.updated_at = iso(self.manifest.get("updated_at"), mtime)
        self.revision = revision_of(asset_id, self.updated_at, self.sha[MASTER]) if master is not None else None  # type: ignore[arg-type]
        self.derived_stale = _dict(_dict(self.manifest.get("qc_audit")).get("workbench")).get("derived_stale") is True
        self.problem = ("沒有主檔 asset_master.glb" if master is None else "manifest 無法解析" if not self.manifest else "manifest 的 asset_id 與資料夾不一致"
                        if self.manifest.get("asset_id") != asset_id else "沒有可用的 Tier 1 報告，無法確認檢查參數" if not self.report or not isinstance(self.report.get("gates"), list) else None)


def _failed(report: dict[str, Any]) -> list[str]:
    return [str(g.get("id")) for g in report["gates"] if isinstance(g, dict) and g.get("status") == "FAIL"]


class WorkbenchStore:
    def __init__(self, artifacts_root: str, qc: Callable[..., Any] = run_qc):
        self.root = os.path.realpath(artifacts_root)
        self.published, self.versions, self.qc = os.path.join(self.root, "published"), os.path.join(self.root, VERSIONS_DIR), qc
        self._qc_cache: OrderedDict[tuple, dict[str, Any]] = OrderedDict()
        self._qc_lock = threading.Lock()

    # ------------------------------------------------------------ paths and lock
    def _pub(self, category: str, asset_id: str) -> str:
        if category not in CATEGORIES or not ASSET_ID_RE.fullmatch(asset_id):
            raise WorkbenchError(404, "asset_not_found", "找不到資產")
        p = os.path.join(self.published, category, asset_id)
        if os.path.realpath(p) != p or not os.path.isdir(p):  # any symlink on the way changes the real path
            raise WorkbenchError(404, "asset_not_found", "找不到資產")
        return p

    def _home(self, category: str, asset_id: str) -> str:
        return os.path.join(self.versions, category, asset_id)

    @contextmanager
    def _locked(self, category: str, asset_id: str) -> Iterator[None]:
        d = os.path.join(self.versions, ".locks")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{category}__{asset_id}.lock"), "w") as f:
            end = time.monotonic() + LOCK_WAIT_S
            while True:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= end:
                        raise WorkbenchError(409, "asset_busy", "這個資產正在處理另一個寫入，請稍後再試") from None
                    time.sleep(0.05)
            yield

    @contextmanager
    def _tmp(self) -> Iterator[str]:
        d = os.path.join(self.versions, ".tmp", uuid.uuid4().hex)
        os.makedirs(d)
        try:
            yield d
        finally:
            shutil.rmtree(d, ignore_errors=True)

    # ------------------------------------------------------------ index
    def _index(self, category: str, asset_id: str) -> dict[str, Any]:
        p = os.path.join(self._home(category, asset_id), "index.json")
        raw = _read(p)
        if raw is None:
            return {"schema_version": API_VERSION, "category": category, "asset_id": asset_id, "versions": [], "patches": {}}
        try:
            idx = json.loads(raw)
            if isinstance(idx["versions"], list) and isinstance(idx["patches"], dict):
                return idx
        except (ValueError, KeyError, TypeError):
            pass
        raise WorkbenchError(409, "manual_recovery_required", "版本索引損壞，需要人工處理")

    def _save_json(self, home: str, name: str, obj: Any) -> None:
        tmp = os.path.join(home, f".{name}.tmp")
        _write(tmp, json.dumps(obj, ensure_ascii=False, indent=2).encode())
        os.replace(tmp, os.path.join(home, name))
        _fsync_dir(home)

    def _save_version(self, home: str, idx: dict[str, Any], files: dict[str, bytes | None], **meta: Any) -> dict[str, Any]:
        """Write vNNNN/ completely, then rename it into place. The caller decides when the index lists it."""
        n = (idx["versions"][-1]["version"] if idx["versions"] else 0) + 1
        dest, tmp = os.path.join(home, f"v{n:04d}"), os.path.join(home, f".v{n:04d}.tmp")
        os.makedirs(home, exist_ok=True)
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp)
        for name, data in files.items():
            if data is not None:
                _write(os.path.join(tmp, name), data, 0o444)
        _fsync_dir(tmp)
        if os.path.isdir(dest):  # left over from an interrupted write that was never listed
            shutil.rmtree(dest)
        os.rename(tmp, dest)
        _fsync_dir(home)
        master = files[MASTER]
        return {"version": n, "files": {k: sha256(v) if v is not None else None for k, v in files.items()}, "master_sha256": sha256(master) if master is not None else None,
                "size_bytes": len(master or b""), "created_at": _now(), **meta}

    @staticmethod
    def _qc_meta(report: dict[str, Any] | None) -> dict[str, Any]:
        failed = _failed(report) if report and isinstance(report.get("gates"), list) else []
        return {"qc_passed": bool(report and report.get("passed") is True), "qc_failed_gates": failed}

    # ------------------------------------------------------------ recovery and sync (lock held)
    def _recover(self, category: str, asset_id: str, pub: str, idx: dict[str, Any]) -> None:
        home = self._home(category, asset_id)
        raw = _read(os.path.join(home, "pending.json"))
        if raw is None:
            return
        try:
            p = json.loads(raw)
            old, new, old_dir = p["old"], p["new"], os.path.join(home, f"v{int(p['old_version']):04d}")
        except (ValueError, KeyError, TypeError):
            raise WorkbenchError(409, "manual_recovery_required", "寫入紀錄損壞，需要人工處理") from None
        now = State(asset_id, pub).sha
        if any(now[n] not in (old[n], new[n]) for n in FILES):
            raise WorkbenchError(409, "manual_recovery_required", "上次寫入中斷後，檔案又被其他程式改過；為避免覆蓋，請人工確認")
        committed = any(v["version"] == p["new_version"] for v in idx["versions"])
        if not (committed and now == new):
            for n in FILES:
                if now[n] != old[n]:
                    data = _read(os.path.join(old_dir, n))
                    if data is None or sha256(data) != old[n]:
                        raise WorkbenchError(409, "manual_recovery_required", "舊版備份不完整，需要人工處理")
                    self._replace(home, pub, n, data)
        os.unlink(os.path.join(home, "pending.json"))
        _fsync_dir(home)

    def _replace(self, home: str, pub: str, name: str, data: bytes) -> None:
        dest, tmp = os.path.join(pub, name), os.path.join(home, f".publish-{name}")
        _write(tmp, data, os.stat(dest).st_mode & 0o777 if os.path.exists(dest) else 0o644)
        os.replace(tmp, dest)
        _fsync_dir(pub)

    def _sync(self, category: str, asset_id: str, idx: dict[str, Any], st: State) -> bool:
        """Record the current state if history does not end with it. True if 3D Factory rebuilt the asset."""
        last = idx["versions"][-1] if idx["versions"] else None
        if last and last["revision"] == st.revision:
            return False
        home = self._home(category, asset_id)
        entry = self._save_version(home, idx, st.files, revision=st.revision, source="external" if last else "ai_generated", patch_id=None, rollback_of=None,
                                   parent_version=last["version"] if last else None, derived_stale=st.derived_stale,
                                   note="3D Factory 重新產生" if last else "3D Factory 原始發布", **self._qc_meta(st.report))
        idx["versions"].append(entry)
        self._save_json(home, "index.json", idx)
        return last is not None

    def _check_idle(self, asset_id: str) -> None:
        root = os.path.join(self.root, "staging")
        for name in sorted(os.listdir(root)) if os.path.isdir(root) else []:
            try:
                with open(os.path.join(root, name, "job_state.json"), encoding="utf-8") as f:
                    s = _dict(json.load(f))
            except (OSError, ValueError):
                continue
            if s.get("asset_id") == asset_id and s.get("status") in ACTIVE_STATUS:
                raise WorkbenchError(409, "asset_in_production", "3D Factory 正在重做這個資產，請等它結束")

    def _conflict(self, idx: dict[str, Any], st: State) -> WorkbenchError:
        return WorkbenchError(409, "base_revision_conflict", "資產已經不是你載入的版本，請重新載入", revision=st.revision, version=self._version_now(idx, st))

    @staticmethod
    def _version_now(idx: dict[str, Any], st: State) -> int:
        if not idx["versions"]:
            return 1
        last = idx["versions"][-1]
        return last["version"] if last["revision"] == st.revision else last["version"] + 1

    # ------------------------------------------------------------ QC
    def _run_qc(self, data: bytes, params: dict[str, Any]) -> dict[str, Any]:
        """Tier-1 QC of these exact bytes; the check is deterministic, so results are cached by content."""
        key = (sha256(data), json.dumps(params, sort_keys=True))
        with self._qc_lock:
            if key in self._qc_cache:
                self._qc_cache.move_to_end(key)
                return copy.deepcopy(self._qc_cache[key])
        with self._tmp() as d:
            src = os.path.join(d, MASTER)
            _write(src, data)
            try:
                rc, report, _out, _err = self.qc(src, os.path.join(d, TIER1), timeout=QC_TIMEOUT_S, **params)
            except (OSError, ValueError, subprocess.SubprocessError):
                rc, report = 1, None
        if rc not in (0, 2) or not isinstance(report, dict) or not isinstance(report.get("gates"), list):
            raise WorkbenchError(502, "qc_unavailable", "品質檢查沒有完成，沒有寫入任何檔案")
        with self._qc_lock:
            self._qc_cache[key] = copy.deepcopy(report)
            while len(self._qc_cache) > 32:
                self._qc_cache.popitem(last=False)
        return report

    def _candidate(self, category: str, st: State, operations: list[dict[str, Any]]) -> tuple[bytes, dict[str, Any], dict[str, Any]]:
        """(new GLB, its QC report, comparison with the current file)."""
        if st.problem:
            raise WorkbenchError(409, "asset_not_editable", st.problem)
        report = st.report or {}
        params = {"profile": report.get("profile") or category, "asset_class": report.get("asset_class") or "master", "rig_type": report.get("rig_type") or "humanoid",
                  "allow_open_surface": _dict(report.get("thresholds")).get("allow_open_surface") is True}
        current: bytes = st.files[MASTER]  # type: ignore[assignment]
        try:
            data = patch_glb(current, operations)
        except PatchRejected as e:
            raise WorkbenchError(422, "patch_rejected", str(e)) from None
        if len(data) > MAX_GLB:
            raise WorkbenchError(422, "patch_rejected", "修改後的檔案超過大小上限")
        before, after = self._run_qc(current, params), self._run_qc(data, params)
        was, now = _failed(before), _failed(after)
        qc = {"passed": not set(now) - set(was), "new_failures": [g for g in now if g not in was], "existing_failures": [g for g in now if g in was],
              "gates": [{"id": str(g.get("id")), "name": str(g.get("name") or ""), "status": str(g.get("status")), "fail_reasons": [str(x) for x in g.get("fail_reasons") or []][:10]}
                        for g in after["gates"] if isinstance(g, dict)]}
        return data, after, qc

    # ------------------------------------------------------------ public API
    def describe(self, category: str, asset_id: str) -> dict[str, Any]:
        """Read only."""
        pub = self._pub(category, asset_id)
        st, idx = State(asset_id, pub), self._index(category, asset_id)
        hidden = ("files", "revision")
        return {"asset_id": asset_id, "category": category, "revision": st.revision, "version": self._version_now(idx, st), "editable": st.problem is None, "reason": st.problem,
                "derived_stale": st.derived_stale, "versions": [{k: x for k, x in v.items() if k not in hidden} for v in idx["versions"]]}

    def validate(self, category: str, asset_id: str, base_revision: str, operations: list[dict[str, Any]]) -> dict[str, Any]:
        """Full dry run including QC. Never touches published/."""
        pub = self._pub(category, asset_id)
        st, idx = State(asset_id, pub), self._index(category, asset_id)
        if st.revision != base_revision:
            raise self._conflict(idx, st)
        data, _report, qc = self._candidate(category, st, operations)
        return {"asset_id": asset_id, "base_revision": base_revision, "candidate_sha256": sha256(data), "size_bytes": len(data), "qc": qc}

    def apply(self, category: str, asset_id: str, base_revision: str, patch_id: str, operations: list[dict[str, Any]]) -> dict[str, Any]:
        def build(st: State, _idx: dict[str, Any]) -> tuple[dict[str, bytes | None], dict[str, Any], dict[str, Any]]:
            data, report, qc = self._candidate(category, st, operations)
            if qc["new_failures"]:
                raise WorkbenchError(422, "qc_new_failures", "修改後新增了未通過的檢查：" + "、".join(qc["new_failures"]), qc=qc)
            if data == st.files[MASTER]:
                raise WorkbenchError(422, "patch_rejected", "修改後與目前內容相同")
            report["input"] = os.path.join(self._pub(category, asset_id), MASTER)
            meta = {"source": "human_patch", "rollback_of": None, "derived_stale": True, "note": f"Workbench 人工修改（{len(operations)} 項）"}
            return {MASTER: data, TIER1: json.dumps(report, ensure_ascii=False, indent=2).encode()}, meta, {"qc": qc}

        return self._commit(category, asset_id, base_revision, patch_id, {"kind": "patch", "base_revision": base_revision, "operations": operations}, build)

    def rollback(self, category: str, asset_id: str, base_revision: str, patch_id: str, target_version: int, reason: str) -> dict[str, Any]:
        def build(_st: State, idx: dict[str, Any]) -> tuple[dict[str, bytes | None], dict[str, Any], dict[str, Any]]:
            target = next((v for v in idx["versions"] if v["version"] == target_version), None)
            if target is None:
                raise WorkbenchError(404, "version_not_found", f"找不到 v{target_version}")
            if target is idx["versions"][-1]:
                raise WorkbenchError(400, "rollback_invalid", "目標就是目前版本")
            files: dict[str, bytes | None] = {}
            for n in (MASTER, TIER1):
                data = _read(os.path.join(self._home(category, asset_id), f"v{target_version:04d}", n))
                if data is None or sha256(data) != target["files"][n]:
                    raise WorkbenchError(409, "version_corrupt", f"v{target_version} 的備份不完整，無法還原")
                files[n] = data
            meta = {"source": "rollback", "rollback_of": target_version, "derived_stale": target["derived_stale"], "note": f"還原到 v{target_version}：{reason}"[:500]}
            return files, meta, {"rollback_of": target_version}

        return self._commit(category, asset_id, base_revision, patch_id, {"kind": "rollback", "base_revision": base_revision, "target_version": target_version, "reason": reason}, build)

    def _commit(self, category: str, asset_id: str, base_revision: str, patch_id: str, request: dict[str, Any], build: Callable[..., Any]) -> dict[str, Any]:
        pub, home = self._pub(category, asset_id), self._home(category, asset_id)
        if not PATCH_ID_RE.fullmatch(patch_id):
            raise WorkbenchError(422, "invalid_patch_id", "patch_id 格式不合法")
        digest = sha256(json.dumps(request, sort_keys=True, ensure_ascii=False).encode())
        with self._locked(category, asset_id):
            idx = self._index(category, asset_id)
            self._recover(category, asset_id, pub, idx)
            done = idx["patches"].get(patch_id)
            if done:
                if done["request_sha256"] != digest:
                    raise WorkbenchError(409, "patch_id_conflict", "同一個 patch_id 已用於不同的內容")
                return done["result"]
            self._check_idle(asset_id)
            st = State(asset_id, pub)
            if st.problem:
                raise WorkbenchError(409, "asset_not_editable", st.problem)
            if idx["versions"]:
                self._sync(category, asset_id, idx, st)
            if st.revision != base_revision:
                raise self._conflict(idx, st)
            files, meta, extra = build(st, idx)
            # The factory's own publish step takes no lock, so look again right before writing.
            self._check_idle(asset_id)
            again = State(asset_id, pub)
            if again.sha != st.sha:
                raise self._conflict(idx, again)
            self._sync(category, asset_id, idx, st)  # first write: keep the original as v1
            old = idx["versions"][-1]
            manifest = copy.deepcopy(st.manifest)
            manifest["updated_at"] = _now()
            manifest["qc_audit"] = _dict(manifest.get("qc_audit")) | {"workbench": {
                "version": old["version"] + 1, "source": meta["source"], "patch_id": patch_id, "derived_stale": meta["derived_stale"], "updated_at": manifest["updated_at"]}}
            files[MANIFEST] = json.dumps(manifest, ensure_ascii=False, indent=2).encode()
            revision = revision_of(asset_id, iso(manifest["updated_at"], 0), sha256(files[MASTER]))
            entry = self._save_version(home, idx, files, revision=revision, patch_id=patch_id, parent_version=old["version"], **meta, **self._qc_meta(json.loads(files[TIER1])))
            self._save_json(home, "pending.json", {"patch_id": patch_id, "old_version": old["version"], "new_version": entry["version"], "old": st.sha, "new": entry["files"]})
            for n in FILES:
                self._replace(home, pub, n, files[n])
            result = {"asset_id": asset_id, "category": category, "patch_id": patch_id, "version": entry["version"], "parent_version": old["version"], "revision": revision,
                      "master_sha256": entry["master_sha256"], "derived_stale": meta["derived_stale"], **extra}
            idx["versions"].append(entry)
            idx["patches"][patch_id] = {"request_sha256": digest, "result": result}
            self._save_json(home, "index.json", idx)
            os.unlink(os.path.join(home, "pending.json"))
            _fsync_dir(home)
            return result
