"""世界路線規劃：以真實 GLB 占地做障礙格，A* 求出不穿越任何物件的任務路線。

座標一律使用 Three.js 的水平面 (x, z)，等同 world_theme_compiler 版面的 (tx, tz)；
場景 JSON 的 (x, y) 轉換為 (x, -y)。
"""
from __future__ import annotations

import heapq
import math
from functools import lru_cache
from typing import Any, Iterable

import numpy as np

GRID_M = 0.5
# 角色膠囊 0.45 m + 彈簧臂最短 1.8 m 前方的緩衝
DEFAULT_CLEARANCE_M = 2.2
MIN_ROUTE_SPAN_M = 70.0


@lru_cache(maxsize=256)
def glb_dims(path: str) -> tuple[float, float, float]:
    """(寬 x, 高 y, 深 z)；glTF 為 Y-up。讀不到時回傳 1 m 方塊。"""
    try:
        import trimesh

        scene = trimesh.load(path, force="scene")
        lo, hi = scene.bounds
        d = np.maximum(hi - lo, 1e-3)
        return float(d[0]), float(d[1]), float(d[2])
    except Exception:
        return 1.0, 1.0, 1.0


def footprint_from_glb(path: str | None, target_height_m: float, fallback: tuple[float, float] = (1.0, 1.0)) -> tuple[float, float]:
    """依目標高度等比縮放後的水平占地 (x 寬, z 深)。"""
    if not path:
        return fallback
    w, h, d = glb_dims(path)
    s = float(target_height_m) / max(h, 1e-3)
    return w * s, d * s


class ObstacleGrid:
    def __init__(self, bounds: tuple[float, float, float, float], grid_m: float = GRID_M):
        self.x0, self.z0, x1, z1 = bounds
        self.g = grid_m
        self.nx = int(math.ceil((x1 - self.x0) / grid_m)) + 1
        self.nz = int(math.ceil((z1 - self.z0) / grid_m)) + 1
        self.blocked = np.zeros((self.nx, self.nz), dtype=bool)

    def cell(self, x: float, z: float) -> tuple[int, int]:
        return (int(round((x - self.x0) / self.g)), int(round((z - self.z0) / self.g)))

    def pos(self, i: int, j: int) -> tuple[float, float]:
        return (self.x0 + i * self.g, self.z0 + j * self.g)

    def inside(self, i: int, j: int) -> bool:
        return 0 <= i < self.nx and 0 <= j < self.nz

    def add_box(self, cx: float, cz: float, w: float, d: float, yaw: float, inflate: float) -> None:
        """旋轉矩形（含膨脹）標為阻擋。"""
        c, s = math.cos(yaw), math.sin(yaw)
        hw, hd = w / 2.0 + inflate, d / 2.0 + inflate
        r = math.hypot(hw, hd)
        i0, j0 = self.cell(cx - r, cz - r)
        i1, j1 = self.cell(cx + r, cz + r)
        i0, j0 = max(i0, 0), max(j0, 0)
        i1, j1 = min(i1, self.nx - 1), min(j1, self.nz - 1)
        if i1 < i0 or j1 < j0:
            return
        xs = self.x0 + np.arange(i0, i1 + 1) * self.g - cx
        zs = self.z0 + np.arange(j0, j1 + 1) * self.g - cz
        X, Z = np.meshgrid(xs, zs, indexing="ij")
        lx = X * c - Z * s
        lz = X * s + Z * c
        self.blocked[i0:i1 + 1, j0:j1 + 1] |= (np.abs(lx) <= hw) & (np.abs(lz) <= hd)

    def add_circle(self, cx: float, cz: float, radius: float) -> None:
        i0, j0 = self.cell(cx - radius, cz - radius)
        i1, j1 = self.cell(cx + radius, cz + radius)
        i0, j0 = max(i0, 0), max(j0, 0)
        i1, j1 = min(i1, self.nx - 1), min(j1, self.nz - 1)
        if i1 < i0 or j1 < j0:
            return
        xs = self.x0 + np.arange(i0, i1 + 1) * self.g - cx
        zs = self.z0 + np.arange(j0, j1 + 1) * self.g - cz
        X, Z = np.meshgrid(xs, zs, indexing="ij")
        self.blocked[i0:i1 + 1, j0:j1 + 1] |= (X * X + Z * Z) <= radius * radius

    def is_free(self, x: float, z: float) -> bool:
        i, j = self.cell(x, z)
        return self.inside(i, j) and not self.blocked[i, j]

    def nearest_free(self, x: float, z: float, max_r_m: float = 30.0) -> tuple[float, float] | None:
        ci, cj = self.cell(x, z)
        if self.inside(ci, cj) and not self.blocked[ci, cj]:
            return self.pos(ci, cj)
        for r in range(1, int(max_r_m / self.g) + 1):
            best = None
            for di in range(-r, r + 1):
                for dj in (-r, r) if abs(di) != r else range(-r, r + 1):
                    i, j = ci + di, cj + dj
                    if self.inside(i, j) and not self.blocked[i, j]:
                        dd = di * di + dj * dj
                        if best is None or dd < best[0]:
                            best = (dd, i, j)
            if best:
                return self.pos(best[1], best[2])
        return None

    def line_free(self, a: tuple[float, float], b: tuple[float, float]) -> bool:
        n = max(2, int(math.hypot(b[0] - a[0], b[1] - a[1]) / (self.g * 0.5)))
        for k in range(n + 1):
            t = k / n
            if not self.is_free(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t):
                return False
        return True

    def astar(self, a: tuple[float, float], b: tuple[float, float]) -> list[tuple[float, float]] | None:
        s, goal = self.cell(*a), self.cell(*b)
        if not (self.inside(*s) and self.inside(*goal)) or self.blocked[s] or self.blocked[goal]:
            return None
        moves = [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0),
                 (1, 1, 1.4142), (1, -1, 1.4142), (-1, 1, 1.4142), (-1, -1, 1.4142)]
        h = lambda c: math.hypot(c[0] - goal[0], c[1] - goal[1])  # noqa: E731
        openq: list[tuple[float, float, tuple[int, int]]] = [(h(s), 0.0, s)]
        came: dict[tuple[int, int], tuple[int, int]] = {}
        cost = {s: 0.0}
        while openq:
            _, g, cur = heapq.heappop(openq)
            if cur == goal:
                path = [cur]
                while cur in came:
                    cur = came[cur]
                    path.append(cur)
                return [self.pos(*c) for c in reversed(path)]
            if g > cost.get(cur, math.inf):
                continue
            for di, dj, w in moves:
                nb = (cur[0] + di, cur[1] + dj)
                if not self.inside(*nb) or self.blocked[nb]:
                    continue
                if di and dj and (self.blocked[cur[0] + di, cur[1]] or self.blocked[cur[0], cur[1] + dj]):
                    continue
                ng = g + w
                if ng < cost.get(nb, math.inf):
                    cost[nb] = ng
                    came[nb] = cur
                    heapq.heappush(openq, (ng + h(nb), ng, nb))
        return None

    def simplify(self, pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
        if len(pts) <= 2:
            return pts
        out = [pts[0]]
        i = 0
        while i < len(pts) - 1:
            j = len(pts) - 1
            while j > i + 1 and not self.line_free(pts[i], pts[j]):
                j -= 1
            out.append(pts[j])
            i = j
        return out


def densify(pts: list[tuple[float, float]], step_m: float = 6.0) -> list[tuple[float, float]]:
    """在長直線段插點，讓 Catmull-Rom 曲線不會大幅偏離已驗證的折線。"""
    out = [pts[0]]
    for a, b in zip(pts, pts[1:]):
        n = max(1, int(math.hypot(b[0] - a[0], b[1] - a[1]) / step_m))
        for k in range(1, n + 1):
            out.append((a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n))
    return out


def route_span(pts: Iterable[tuple[float, float]]) -> float:
    pts = list(pts)
    xs, zs = [p[0] for p in pts], [p[1] for p in pts]
    return max(max(xs) - min(xs), max(zs) - min(zs)) if pts else 0.0


def plan_route(grid: ObstacleGrid, waypoints: list[tuple[float, float]]) -> dict[str, Any]:
    """逐段 A*；無法到達的航點跳過並記錄。回傳簡化＋加密後的折線。"""
    snapped: list[tuple[float, float]] = []
    moved: list[dict[str, Any]] = []
    for w in waypoints:
        f = grid.nearest_free(w[0], w[1])
        if f is None:
            moved.append({"waypoint": list(w), "dropped": True})
            continue
        if math.hypot(f[0] - w[0], f[1] - w[1]) > 1e-6:
            moved.append({"waypoint": list(w), "moved_to": [round(f[0], 2), round(f[1], 2)]})
        if not snapped or math.hypot(f[0] - snapped[-1][0], f[1] - snapped[-1][1]) > 1.0:
            snapped.append(f)
    path: list[tuple[float, float]] = [snapped[0]] if snapped else []
    unreachable: list[list[float]] = []
    for b in snapped[1:]:
        seg = grid.astar(path[-1], b)
        if seg is None:
            unreachable.append([round(b[0], 2), round(b[1], 2)])
            continue
        path.extend(grid.simplify(seg)[1:])
    dense = densify(path) if len(path) >= 2 else path
    clear = all(grid.is_free(x, z) for x, z in dense)
    return {
        "points": [[round(x, 2), round(z, 2)] for x, z in dense],
        "span_m": round(route_span(dense), 2),
        "waypoints_moved": moved,
        "unreachable": unreachable,
        "all_points_clear": clear,
    }
