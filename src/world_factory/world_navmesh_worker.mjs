import fs from 'node:fs';
import { init, NavMeshQuery, exportNavMesh } from 'recast-navigation';
import { generateTiledNavMesh } from 'recast-navigation/generators';

async function main() {
  const raw = fs.readFileSync(0, 'utf-8');
  const req = JSON.parse(raw);
  const positions = new Float32Array(req.positions);
  const indices = new Uint32Array(req.indices);
  const cfg = req.config || {};

  await init();
  const cs = cfg.cs ?? 0.25;
  const ch = cfg.ch ?? 0.20;
  const tileSize = cfg.tileSize ?? 64;
  const { success, navMesh } = generateTiledNavMesh(positions, indices, {
    cs,
    ch,
    tileSize,
    walkableSlopeAngle: cfg.walkableSlopeAngle ?? 42.0,
    walkableHeight: Math.ceil((cfg.agentHeight ?? 1.80) / ch),
    walkableClimb: Math.floor((cfg.agentClimb ?? 0.45) / ch),
    walkableRadius: Math.ceil((cfg.agentRadius ?? 0.45) / cs),
    borderSize: Math.ceil((cfg.borderSize ?? 1.0) / cs),
    maxSimplificationError: 1.3,
    minRegionArea: 4,
    mergeRegionArea: 16,
  });

  if (!success || !navMesh) {
    console.log(JSON.stringify({ ok: false, reason: 'TILED_NAVMESH_BAKE_FAILED', checks: [] }));
    return;
  }

  if (req.outBin) {
    const bin = exportNavMesh(navMesh);
    fs.writeFileSync(req.outBin, Buffer.from(bin));
  }

  const query = new NavMeshQuery(navMesh);
  const spawn = req.spawn;
  const spClosest = query.findClosestPoint({ x: spawn[0], y: spawn[1], z: spawn[2] }, { halfExtents: { x: 4, y: 8, z: 4 } });
  const spPt = spClosest && spClosest.success ? spClosest.point : { x: spawn[0], y: spawn[1], z: spawn[2] };

  const checks = [];
  let allReachable = true;
  for (const target of req.targets || []) {
    const tgClosest = query.findClosestPoint(
      { x: target.pos[0], y: target.pos[1], z: target.pos[2] },
      { halfExtents: { x: 4, y: 8, z: 4 } }
    );
    const tgPt = tgClosest && tgClosest.success ? tgClosest.point : { x: target.pos[0], y: target.pos[1], z: target.pos[2] };
    const res = query.computePath(spPt, tgPt);
    const ok = Boolean(res && res.success && Array.isArray(res.path) && res.path.length >= 2);
    if (!ok) allReachable = false;
    checks.push({
      id: target.id,
      kind: target.kind || 'waypoint',
      reachable: ok,
      waypoints: res && res.path ? res.path.length : 0,
    });
  }

  console.log(
    JSON.stringify({
      ok: allReachable,
      cs,
      ch,
      tileSize,
      tileSizeMeters: cs * tileSize,
      navmeshBinBytes: req.outBin ? fs.statSync(req.outBin).size : 0,
      checks,
    })
  );
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
