import fs from 'node:fs';
import { init, NavMeshQuery } from 'recast-navigation';
import { generateSoloNavMesh } from 'recast-navigation/generators';

async function main() {
  const raw = fs.readFileSync(0, 'utf-8');
  const req = JSON.parse(raw);
  const positions = new Float32Array(req.positions);
  const indices = new Uint32Array(req.indices);
  const agent = req.agent || {};
  const cs = 0.15;
  const ch = 0.15;

  await init();
  const { success, navMesh } = generateSoloNavMesh(positions, indices, {
    cs,
    ch,
    walkableSlopeAngle: agent.maxSlopeDeg ?? 45,
    walkableHeight: Math.ceil((agent.height ?? 1.8) / ch),
    walkableClimb: Math.floor((agent.stepHeight ?? 0.4) / ch),
    walkableRadius: Math.ceil((agent.radius ?? 0.35) / cs),
    offMeshConnections: req.jump_links || [],
  });

  if (!success || !navMesh) {
    console.log(JSON.stringify({ reachable: false, waypoint_count: 0, reason: 'NAVMESH_BAKE_FAILED' }));
    return;
  }

  const query = new NavMeshQuery(navMesh);
  const spawnArr = req.spawn;
  const goalArr = req.goal;
  const spawn = { x: spawnArr[0], y: spawnArr[1], z: spawnArr[2] };
  const goal = { x: goalArr[0], y: goalArr[1], z: goalArr[2] };

  const res = query.computePath(spawn, goal);
  const ok = Boolean(res && res.success && Array.isArray(res.path) && res.path.length >= 2);
  console.log(
    JSON.stringify({
      reachable: ok,
      waypoint_count: res && res.path ? res.path.length : 0,
      reason: ok ? 'OK' : 'NO_PATH',
    })
  );
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
