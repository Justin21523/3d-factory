#!/usr/bin/env python3
"""AI Workbench write-back: GLB editing, versions, rollback, crash recovery, HTTP guards. Synthetic GLBs in a temp root only."""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import struct
import sys
import tempfile
import threading
import unittest
from unittest import mock

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
sys.path.insert(0, REPO_ROOT)

from fastapi.testclient import TestClient  # noqa: E402

from src.asset_factory import workbench_patch as wp  # noqa: E402
from src.web_app import server  # noqa: E402

BLENDER = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")
IDENTITY = [0.0, 0.0, 0.0, 1.0]
Z10 = [0.0, 0.0, math.sin(math.radians(5)), math.cos(math.radians(5))]


# ---------------------------------------------------------------- synthetic GLB
class Builder:
    def __init__(self) -> None:
        self.bin = bytearray()
        self.g = {"asset": {"version": "2.0"}, "buffers": [{}], "bufferViews": [], "accessors": [], "extensionsUsed": ["VENDOR_unknown"],
                  "extensions": {"VENDOR_unknown": {"keep": [1, 2.5, "中文"]}}, "extras": {"origin": "test"}}

    def acc(self, rows, kind, comp="f", code=5126, **kw) -> int:
        raw = b"".join(struct.pack(f"<{len(r)}{comp}", *r) for r in rows)
        self.bin += b"\0" * (-len(self.bin) % 4)
        self.g["bufferViews"].append({"buffer": 0, "byteOffset": len(self.bin), "byteLength": len(raw)})
        self.bin += raw
        self.g["accessors"].append({"bufferView": len(self.g["bufferViews"]) - 1, "componentType": code, "count": len(rows), "type": kind,
                                    "min": [min(c) for c in zip(*rows)], "max": [max(c) for c in zip(*rows)], **kw})
        return len(self.g["accessors"]) - 1

    def done(self) -> bytes:
        self.g["buffers"] = [{"byteLength": len(self.bin)}]
        head = json.dumps(self.g).encode()
        head += b" " * (-len(head) % 4)
        body = bytes(self.bin) + b"\0" * (-len(self.bin) % 4)
        parts = struct.pack("<II", len(head), 0x4E4F534A) + head + struct.pack("<II", len(body), 0x004E4942) + body
        return struct.pack("<III", 0x46546C67, 2, 12 + len(parts)) + parts


def cube(b: Builder) -> int:
    v = [(x, y, z) for x in (-0.25, 0.25) for y in (0.0, 0.5) for z in (-0.25, 0.25)]
    f = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1), (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3)]
    pos = b.acc(v, "VEC3")
    idx = b.acc([(i,) for t in f for i in t], "SCALAR", "H", 5123)
    b.g["materials"] = [{"name": "m", "pbrMetallicRoughness": {"baseColorFactor": [0.5, 0.4, 0.3, 1.0]}}]
    b.g["meshes"] = [{"primitives": [{"attributes": {"POSITION": pos}, "indices": idx, "material": 0}]}]
    return 0


def prop_glb() -> bytes:
    b = Builder()
    cube(b)
    b.g |= {"nodes": [{"name": "crate", "mesh": 0, "children": [1]}, {"name": "child"}], "scenes": [{"nodes": [0]}], "scene": 0}
    return b.done()


def hero_glb() -> bytes:
    """Two joints; `idle` and `walk` share one time accessor and `walk` also moves the same joint."""
    b = Builder()
    cube(b)
    t = b.acc([(0.0,), (0.5,), (1.0,)], "SCALAR")
    rot = [b.acc([tuple(IDENTITY), tuple(Z10), tuple(IDENTITY)], "VEC4") for _ in range(2)]
    tr, sc = b.acc([(0.0, 1.0, 0.0), (0.0, 1.1, 0.0), (0.0, 1.0, 0.0)], "VEC3"), b.acc([(1.0, 1.0, 1.0)] * 3, "VEC3")

    def anim(name, r):
        s = [{"input": t, "output": r}, {"input": t, "output": tr, "interpolation": "STEP"}, {"input": t, "output": sc, "interpolation": "LINEAR"}]
        return {"name": name, "samplers": s, "channels": [{"sampler": i, "target": {"node": 1, "path": p}} for i, p in enumerate(("rotation", "translation", "scale"))]}

    ibm = b.acc([(1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0)] * 2, "MAT4")
    b.g |= {"nodes": [{"name": "root", "children": [1]}, {"name": "spine", "translation": [0.0, 1.0, 0.0]}, {"name": "body", "mesh": 0}], "scenes": [{"nodes": [0, 2]}], "scene": 0,
            "skins": [{"joints": [0, 1], "inverseBindMatrices": ibm}], "animations": [anim("idle", rot[0]), anim("walk", rot[1])]}
    return b.done()


def edit(data: bytes, fn) -> bytes:
    g = wp.Glb(data)
    fn(g.gltf)
    return g.dump()


def rows(g: wp.Glb, acc: int, width: int):
    return g._read(acc, width)


ROTATE = [{"op": "set_node_transform", "node": "spine", "rotation_quat": Z10}]
MOVE = [{"op": "set_node_transform", "node": "crate", "translation": [0.1, 0.0, 0.0]}]


class TestGlb(unittest.TestCase):
    def test_original_bytes_kept_and_unknown_fields_survive(self) -> None:
        src = hero_glb()
        a, b = wp.Glb(src), wp.Glb(wp.patch_glb(src, [*ROTATE, {"op": "set_animation_speed", "animation": "walk", "speed": 2.0}]))
        self.assertEqual(bytes(b.bin[:a.original_len]), bytes(a.bin))
        for key in ("meshes", "materials", "skins", "extensions", "extras", "extensionsUsed", "scenes"):
            self.assertEqual(a.gltf[key], b.gltf[key])
        n, v = len(a.gltf["accessors"]), len(a.gltf["bufferViews"])
        self.assertEqual((a.gltf["accessors"], a.gltf["bufferViews"]), (b.gltf["accessors"][:n], b.gltf["bufferViews"][:v]))
        self.assertEqual(wp.patch_glb(src, ROTATE), wp.patch_glb(src, ROTATE))
        self.assertEqual(wp.Glb(wp.Glb(src).dump()).gltf, a.gltf)

    def test_speed_changes_only_target_animation_with_shared_times(self) -> None:
        src = hero_glb()
        a, b = wp.Glb(src), wp.Glb(wp.patch_glb(src, [{"op": "set_animation_speed", "animation": "walk", "speed": 2.0}]))
        self.assertEqual(a.gltf["animations"][0], b.gltf["animations"][0])
        inputs = {s["input"] for s in b.gltf["animations"][1]["samplers"]}
        self.assertEqual(len(inputs), 1)  # still shared inside the animation
        acc = inputs.pop()
        self.assertEqual(rows(b, acc, 1), [(0.0,), (0.25,), (0.5,)])
        self.assertEqual((b.gltf["accessors"][acc]["min"], b.gltf["accessors"][acc]["max"]), ([0.0], [0.5]))

    def test_transform_adjusts_every_key_of_every_animation(self) -> None:
        op = {"op": "set_node_transform", "node": "spine", "rotation_quat": Z10, "translation": [0.5, 1.0, 0.0], "scale": [2.0, 1.0, 1.0]}
        g = wp.Glb(wp.patch_glb(hero_glb(), [op]))
        z20 = [0.0, 0.0, math.sin(math.radians(10)), math.cos(math.radians(10))]
        for anim in g.gltf["animations"]:
            r, t, s = (rows(g, anim["samplers"][i]["output"], w) for i, w in ((0, 4), (1, 3), (2, 3)))
            for got, want in ((r[0], Z10), (r[1], z20), (t[1], (0.5, 1.1, 0.0)), (s[2], (2.0, 1.0, 1.0))):
                self.assertTrue(all(abs(x - y) < 1e-6 for x, y in zip(got, want)), (got, want))
        # setting the same value again is relative to the new rest pose
        again = wp.Glb(wp.patch_glb(g.dump(), [op]))
        self.assertAlmostEqual(rows(again, again.gltf["animations"][0]["samplers"][0]["output"], 4)[1][2], z20[2], places=6)

    def test_sampler_shared_by_two_nodes_is_split(self) -> None:
        def share(g):
            g["animations"][0]["channels"].append({"sampler": 0, "target": {"node": 0, "path": "rotation"}})

        g = wp.Glb(wp.patch_glb(edit(hero_glb(), share), ROTATE))
        ch = g.gltf["animations"][0]["channels"]
        out = lambda c: rows(g, g.gltf["animations"][0]["samplers"][c["sampler"]]["output"], 4)[0]  # noqa: E731
        self.assertEqual(out(ch[3]), tuple(IDENTITY))
        self.assertAlmostEqual(out(ch[0])[2], Z10[2], places=6)

    def test_rejections(self) -> None:
        speed = [{"op": "set_animation_speed", "animation": "walk", "speed": 2.0}]

        def setter(path, value):
            def fn(g):
                x = g
                for k in path[:-1]:
                    x = x[k]
                x[path[-1]] = value
            return fn

        cases = [
            (hero_glb(), [{**ROTATE[0], "node": "body"}]), (hero_glb(), [{**ROTATE[0], "node": "nope"}]), (prop_glb(), [{**MOVE[0], "node": "child"}]),
            (edit(hero_glb(), setter(("nodes", 0, "name"), "spine")), ROTATE), (edit(hero_glb(), setter(("nodes", 1, "matrix"), [1.0] * 16)), ROTATE),
            (edit(hero_glb(), setter(("animations", 0, "samplers", 0, "interpolation"), "CUBICSPLINE")), ROTATE),
            (edit(hero_glb(), setter(("animations", 1, "samplers", 0, "interpolation"), "CUBICSPLINE")), speed),
            (edit(hero_glb(), setter(("accessors", 3, "componentType"), 5122)), ROTATE), (edit(hero_glb(), setter(("nodes", 1, "scale"), [0.0, 1.0, 1.0])), [{"op": "set_node_transform", "node": "spine", "scale": [1.0, 1.0, 1.0]}]),
            (edit(hero_glb(), setter(("animations", 0, "name"), "walk")), speed), (hero_glb(), [{**speed[0], "speed": 5.0}]), (hero_glb(), [{**speed[0], "speed": float("nan")}]),
            (hero_glb(), [{**ROTATE[0], "rotation_quat": [0.0, 0.0, 0.0, 2.0]}]), (hero_glb(), [{"op": "delete_everything"}]), (hero_glb()[:-4], ROTATE), (b"x", ROTATE),
        ]
        for i, (data, ops) in enumerate(cases):
            with self.subTest(i), self.assertRaises(wp.PatchRejected):
                wp.patch_glb(data, ops)


# ---------------------------------------------------------------- store
def report(fails=(), **kw) -> dict:
    gates = [{"id": f"G{i}", "name": f"gate {i}", "status": "FAIL" if f"G{i}" in fails else "PASS", "fail_reasons": ["x"] if f"G{i}" in fails else [], "warnings": []} for i in range(1, 9)]
    return {"passed": not fails, "profile": "prop", "asset_class": "master", "rig_type": "humanoid", "input": "/somewhere/else.glb", "thresholds": {"allow_open_surface": True}, "gates": gates, "metrics": {}, **kw}


def snapshot(root: str) -> dict:
    out = {}
    for d, _dirs, files in os.walk(root):
        for f in files:
            p = os.path.join(d, f)
            st = os.stat(p)
            out[os.path.relpath(p, root)] = (st.st_mtime_ns, st.st_ino, hashlib.sha256(open(p, "rb").read()).hexdigest())
    return out


class Crash(BaseException):
    pass


class StoreCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="wb_patch_"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.fail_after: tuple[str, ...] = ()
        self.fail_before: tuple[str, ...] = ()
        self.qc_calls: list[dict] = []
        self.add("prop", "crate", prop_glb())
        self.original = open(self.path("asset_master.glb"), "rb").read()
        self.store = self.new_store()

    def new_store(self) -> wp.WorkbenchStore:
        def qc(src, out, **kw):
            self.qc_calls.append(kw)
            data = open(src, "rb").read()
            fails = self.fail_before if data == self.original else (*self.fail_before, *self.fail_after)
            return (2 if fails else 0), report(fails, input=src), "", ""

        return wp.WorkbenchStore(self.root, qc)

    def add(self, category: str, asset_id: str, glb: bytes) -> str:
        d = os.path.join(self.root, "published", category, asset_id)
        os.makedirs(d)
        with open(os.path.join(d, "asset_master.glb"), "wb") as f:
            f.write(glb)
        man = {"schema_version": "1.0", "asset_id": asset_id, "category": category, "updated_at": "2026-12-01T10:00:00+08:00", "qc_audit": {"status": "PUBLISHED", "tier1_passed": True}, "keep": {"me": 1}}
        json.dump(man, open(os.path.join(d, "asset_manifest.json"), "w"))
        json.dump(report(), open(os.path.join(d, "tier1_qc_report.json"), "w"))
        open(os.path.join(d, "asset_healed.glb"), "wb").write(b"other variant")
        return d

    def path(self, name: str) -> str:
        return os.path.join(self.root, "published", "prop", "crate", name)

    def read(self, name: str) -> bytes:
        with open(self.path(name), "rb") as f:
            return f.read()

    def rev(self) -> str:
        return self.store.describe("prop", "crate")["revision"]

    def patch(self, pid="pat-1", ops=MOVE, rev=None, store=None) -> dict:
        return (store or self.store).apply("prop", "crate", rev or self.rev(), pid, ops)

    def code(self, fn, *a, **k) -> str:
        with self.assertRaises(wp.WorkbenchError) as c:
            fn(*a, **k)
        return c.exception.code


class TestStore(StoreCase):
    def test_revision_vector_shared_with_workbench(self) -> None:
        """The same vector is asserted in ai-workbench-platform/tests/api/test_w3b_writeback.py."""
        self.assertEqual(wp.revision_of("demo_crate", wp.iso("2026-12-01T10:00:00+08:00", 0), "ab" * 32), "0b8e0d0d3407f3b22d9534d4564ae3bffa21a1e1a9884cb0ed0a165062b0146e")
        self.assertEqual(wp.iso(None, 1_700_000_000_123_456_789), "2023-11-14T22:13:20+00:00")

    def test_patch_then_rollback_is_byte_identical(self) -> None:
        before = {n: self.read(n) for n in ("asset_master.glb", "tier1_qc_report.json", "asset_healed.glb")}
        r = self.patch()
        self.assertEqual((r["version"], r["parent_version"], r["derived_stale"], r["revision"]), (2, 1, True, self.rev()))
        man = json.loads(self.read("asset_manifest.json"))
        self.assertEqual((man["keep"], man["qc_audit"]["status"], man["qc_audit"]["workbench"]["derived_stale"]), ({"me": 1}, "PUBLISHED", True))
        self.assertEqual(json.loads(self.read("tier1_qc_report.json"))["input"], self.path("asset_master.glb"))
        self.assertEqual({k: v for k, v in self.qc_calls[0].items() if k != "timeout"}, {"profile": "prop", "asset_class": "master", "rig_type": "humanoid", "allow_open_surface": True})
        self.assertNotEqual(self.read("asset_master.glb"), before["asset_master.glb"])
        self.assertEqual(self.read("asset_healed.glb"), before["asset_healed.glb"])
        r = self.store.rollback("prop", "crate", self.rev(), "rb-1", 1, "undo")
        self.assertEqual((r["version"], r["rollback_of"], r["derived_stale"]), (3, 1, False))
        self.assertEqual({n: self.read(n) for n in before}, before)
        d = self.store.describe("prop", "crate")
        self.assertEqual([(v["version"], v["source"]) for v in d["versions"]], [(1, "ai_generated"), (2, "human_patch"), (3, "rollback")])
        self.assertNotIn(self.root, json.dumps(d))
        self.assertEqual(os.listdir(os.path.join(self.root, "workbench_versions", ".tmp")), [])
        self.assertEqual(self.code(self.store.rollback, "prop", "crate", self.rev(), "rb-2", 3, "x"), "rollback_invalid")
        self.assertEqual(self.code(self.store.rollback, "prop", "crate", self.rev(), "rb-3", 9, "x"), "version_not_found")

    def test_describe_and_validate_change_nothing(self) -> None:
        before = snapshot(os.path.join(self.root, "published"))
        self.assertEqual(self.store.describe("prop", "crate")["version"], 1)
        self.assertFalse(os.path.exists(os.path.join(self.root, "workbench_versions")))
        r = self.store.validate("prop", "crate", self.rev(), MOVE)
        self.assertTrue(r["qc"]["passed"])
        self.assertEqual(snapshot(os.path.join(self.root, "published")), before)
        self.assertEqual(self.store.describe("prop", "crate")["versions"], [])
        n = len(self.qc_calls)
        self.patch()  # same bytes: the QC result is reused
        self.assertEqual(len(self.qc_calls), n)

    def test_stale_revision_and_idempotent_patch_id(self) -> None:
        rev = self.rev()
        first = self.patch(rev=rev)
        before = snapshot(os.path.join(self.root, "published"))
        self.assertEqual(self.patch(rev=rev), first)  # resend after a timeout
        self.assertEqual(self.patch(rev=rev, store=self.new_store()), first)  # also after a restart
        self.assertEqual(self.code(self.patch, ops=[{**MOVE[0], "translation": [0.2, 0.0, 0.0]}], rev=rev), "patch_id_conflict")
        with self.assertRaises(wp.WorkbenchError) as c:
            self.patch("pat-2", rev=rev)
        self.assertEqual((c.exception.code, c.exception.extra), ("base_revision_conflict", {"revision": first["revision"], "version": 2}))
        self.assertEqual(snapshot(os.path.join(self.root, "published")), before)

    def test_two_parallel_writers_one_wins(self) -> None:
        rev, out = self.rev(), []
        gate = threading.Barrier(2)

        def go(i: int) -> None:
            store = self.new_store()
            gate.wait()
            try:
                out.append(self.patch(f"pat-{i}", [{**MOVE[0], "translation": [0.1 * (i + 1), 0.0, 0.0]}], rev, store)["version"])
            except wp.WorkbenchError as e:
                out.append(e.code)

        ts = [threading.Thread(target=go, args=(i,)) for i in range(2)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(map(str, out)), ["2", "base_revision_conflict"])

    def test_qc_new_failure_blocks_existing_failure_does_not(self) -> None:
        before = snapshot(os.path.join(self.root, "published"))
        self.fail_after = ("G3",)
        with self.assertRaises(wp.WorkbenchError) as c:
            self.patch()
        self.assertEqual((c.exception.status, c.exception.code, c.exception.extra["qc"]["new_failures"]), (422, "qc_new_failures", ["G3"]))
        self.assertEqual(self.store.validate("prop", "crate", self.rev(), MOVE)["qc"]["passed"], False)
        self.assertEqual(snapshot(os.path.join(self.root, "published")), before)
        self.fail_after, self.fail_before = (), ("G4", "G8")
        self.store = self.new_store()
        r = self.patch("pat-2")
        self.assertEqual((r["qc"]["new_failures"], r["qc"]["existing_failures"]), ([], ["G4", "G8"]))

    def test_qc_without_report_writes_nothing(self) -> None:
        before = snapshot(os.path.join(self.root, "published"))
        self.assertEqual(self.code(self.patch, store=wp.WorkbenchStore(self.root, lambda *_a, **_k: (1, None, "", "boom"))), "qc_unavailable")
        self.assertEqual(snapshot(os.path.join(self.root, "published")), before)

    def test_external_rebuild_is_recorded_then_conflicts(self) -> None:
        rev = self.patch()["revision"]
        man = json.loads(self.read("asset_manifest.json")) | {"updated_at": "2027-01-01T00:00:00+08:00"}
        open(self.path("asset_master.glb"), "wb").write(prop_glb() + b"")
        json.dump(man, open(self.path("asset_manifest.json"), "w"))
        self.assertEqual(self.store.describe("prop", "crate")["version"], 3)
        self.assertEqual(self.code(self.patch, "pat-2", rev=rev), "base_revision_conflict")
        self.assertEqual([v["source"] for v in self.store.describe("prop", "crate")["versions"]], ["ai_generated", "human_patch", "external"])
        self.assertEqual(self.patch("pat-3")["version"], 4)

    def test_rebuild_during_qc_is_detected(self) -> None:
        rev = self.rev()

        def qc(src, out, **kw):
            open(self.path("asset_master.glb"), "ab").write(b"\0\0\0\0")
            return 0, report(), "", ""

        self.assertEqual(self.code(self.patch, rev=rev, store=wp.WorkbenchStore(self.root, qc)), "base_revision_conflict")
        self.assertFalse(os.path.exists(os.path.join(self.root, "workbench_versions", "prop", "crate", "v0002")))

    def test_blocked_while_factory_works_on_it(self) -> None:
        d = os.path.join(self.root, "staging", "job1")
        os.makedirs(d)
        for status, blocked in (("RUNNING", True), ("QUEUED", True), ("FAILED", False)):
            json.dump({"asset_id": "crate", "status": status}, open(os.path.join(d, "job_state.json"), "w"))
            if blocked:
                self.assertEqual(self.code(self.patch), "asset_in_production")
        self.patch()

    def test_not_editable_without_report_or_master(self) -> None:
        os.unlink(self.path("tier1_qc_report.json"))
        d = self.store.describe("prop", "crate")
        self.assertFalse(d["editable"])
        self.assertIn("Tier 1", d["reason"])
        self.assertEqual(self.code(self.patch), "asset_not_editable")
        os.unlink(self.path("asset_master.glb"))
        self.assertIsNone(self.store.describe("prop", "crate")["revision"])

    def test_crash_at_every_step_recovers(self) -> None:
        """Interrupt before the n-th filesystem step until one run completes; the next call must always end consistent."""
        names = ("replace", "rename", "unlink", "fsync")
        real = {n: getattr(os, n) for n in names}
        steps = 0
        while True:
            shutil.rmtree(self.root)
            self.add("prop", "crate", prop_glb())
            self.store = self.new_store()
            old = {n: self.read(n) for n in wp.FILES}
            rev, count = self.rev(), [0]

            def stepped(name):
                def f(*a, **k):
                    count[0] += 1
                    if count[0] > steps:
                        raise Crash
                    return real[name](*a, **k)
                return f

            try:
                with mock.patch.multiple(wp.os, **{n: stepped(n) for n in names}):
                    self.patch(rev=rev)
                finished = True
            except Crash:
                finished = False
            store = self.new_store()
            r = store.apply("prop", "crate", rev, "pat-1", MOVE)  # same id: finish, or return the finished result
            self.assertEqual(r["version"], 2, steps)
            v1 = os.path.join(self.root, "workbench_versions", "prop", "crate", "v0001")
            self.assertEqual({n: open(os.path.join(v1, n), "rb").read() for n in wp.FILES}, old, steps)
            self.assertEqual(hashlib.sha256(self.read("asset_master.glb")).hexdigest(), r["master_sha256"])
            self.assertEqual(store.describe("prop", "crate")["revision"], r["revision"])
            self.assertFalse(os.path.exists(os.path.join(os.path.dirname(v1), "pending.json")))
            store.rollback("prop", "crate", r["revision"], "rb", 1, "x")
            self.assertEqual(self.read("asset_master.glb"), old["asset_master.glb"])
            if finished:
                break
            steps += 1
        self.assertGreater(steps, 20)

    def test_third_content_after_crash_is_never_overwritten(self) -> None:
        rev, real, seen = self.rev(), os.replace, []

        def replace(a, b):
            real(a, b)
            if b == self.path("asset_master.glb"):
                raise Crash

        with mock.patch.object(wp.os, "replace", replace), self.assertRaises(Crash):
            self.patch(rev=rev)
        open(self.path("asset_master.glb"), "wb").write(b"someone else")
        before = snapshot(os.path.join(self.root, "published"))
        for _ in range(2):
            seen.append(self.code(self.patch, "pat-9", rev=rev))
        self.assertEqual(seen, ["manual_recovery_required"] * 2)
        self.assertEqual(snapshot(os.path.join(self.root, "published")), before)

    def test_corrupt_version_backup_blocks_rollback(self) -> None:
        self.patch()
        p = os.path.join(self.root, "workbench_versions", "prop", "crate", "v0001", "asset_master.glb")
        os.chmod(p, 0o644)
        open(p, "ab").write(b"x")
        before = snapshot(os.path.join(self.root, "published"))
        self.assertEqual(self.code(self.store.rollback, "prop", "crate", self.rev(), "rb", 1, "x"), "version_corrupt")
        self.assertEqual(snapshot(os.path.join(self.root, "published")), before)


# ---------------------------------------------------------------- HTTP
class TestHttp(StoreCase):
    P = "/api/workbench/v1"

    def setUp(self) -> None:
        super().setUp()
        with mock.patch.object(server, "ARTIFACTS_ROOT", self.root):
            app = server.create_app()
        app.state.workbench_store.qc = self.new_store().qc
        self.c = TestClient(app, base_url="http://127.0.0.1:8790")
        self.h = {"X-Workbench-Client": "1"}

    def test_guards(self) -> None:
        body = {"base_revision": self.rev(), "operations": MOVE}
        url = f"{self.P}/assets/prop/crate/validate"
        self.assertEqual(self.c.get(f"{self.P}/capabilities").json()["operations"], list(wp.OPERATIONS))
        self.assertEqual(self.c.post(url, json=body, headers=self.h).status_code, 200)
        self.assertEqual(self.c.post(url, json=body).status_code, 403)
        for extra in ({"Origin": "http://127.0.0.1:8790"}, {"Origin": "null"}, {"Host": "evil.example:8790"}, {"Host": "127.0.0.1"}, {"Host": "localhost:9999"}):
            self.assertEqual(self.c.post(url, json=body, headers={**self.h, **extra}).status_code, 403, extra)
        self.assertEqual(self.c.get(f"{self.P}/assets/prop/crate", headers={"Host": "localhost:8790"}).status_code, 200)

    def test_path_escape_and_symlinks(self) -> None:
        out = os.path.join(self.root, "outside")
        shutil.copytree(os.path.join(self.root, "published", "prop", "crate"), out)
        os.symlink(out, os.path.join(self.root, "published", "prop", "linked"))
        for path in ("prop/..", "prop/%2e%2e", "prop/..%2f..%2foutside", "other/crate", "prop/linked", "prop/none", "prop/a%00b", "../prop/crate"):
            self.assertIn(self.c.get(f"{self.P}/assets/{path}").status_code, (404, 422), path)
        shutil.move(self.path("asset_master.glb"), self.path("real.glb"))
        os.symlink(self.path("real.glb"), self.path("asset_master.glb"))
        self.assertEqual(self.c.get(f"{self.P}/assets/prop/crate").status_code, 409)

    def test_patch_and_rollback_round_trip(self) -> None:
        u = f"{self.P}/assets/prop/crate"
        before, rev = self.read("asset_master.glb"), self.c.get(u).json()["revision"]
        r = self.c.post(f"{u}/patches", json={"base_revision": rev, "patch_id": "p1", "operations": MOVE}, headers=self.h)
        self.assertEqual(r.status_code, 201, r.text)
        self.assertNotIn(self.root, r.text)
        r2 = self.c.post(f"{u}/patches", json={"base_revision": rev, "patch_id": "p2", "operations": MOVE}, headers=self.h)
        self.assertEqual((r2.status_code, r2.json()["code"], r2.json()["revision"]), (409, "base_revision_conflict", r.json()["revision"]))
        r3 = self.c.post(f"{u}/rollback", json={"base_revision": r.json()["revision"], "patch_id": "r1", "target_version": 1, "reason": "x"}, headers=self.h)
        self.assertEqual((r3.status_code, self.read("asset_master.glb")), (201, before))
        for bad in ({"operations": []}, {"patch_id": "../x"}, {"extra": 1}, {"base_revision": "zz"}, {"operations": [{"op": "set_node_transform", "node": "crate", "translation": [1, 2]}]}):
            self.assertEqual(self.c.post(f"{u}/patches", json={"base_revision": rev, "patch_id": "p3", "operations": MOVE, **bad}, headers=self.h).status_code, 422, bad)


@unittest.skipUnless(os.path.isfile(BLENDER), "Blender not installed")
class TestRealQc(StoreCase):
    def test_real_blender_qc_on_synthetic_prop(self) -> None:
        """CPU-only background QC: the patched file still opens and the comparison uses both reports."""
        self.store = wp.WorkbenchStore(self.root)
        qc = self.store.validate("prop", "crate", self.rev(), MOVE)["qc"]
        self.assertEqual(qc["new_failures"], [], qc)
        self.assertGreaterEqual(len(qc["gates"]), 8)
        lifted = self.store.validate("prop", "crate", self.rev(), [{**MOVE[0], "translation": [0.0, 5.0, 0.0]}])["qc"]
        self.assertFalse(lifted["passed"], lifted)  # floating in the air: grounding gate newly fails


if __name__ == "__main__":
    unittest.main()
