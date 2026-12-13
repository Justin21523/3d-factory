/**
 * TreasureSim.js — Zero-DOM Deterministic 3D Core for Treasure Ruins 3D (P2-6A).
 *
 * Consumes the shared `level_layout.json` produced by `level_builder.py`.
 * Uses fixed dt = 1/60s, float32 quantization (`Math.fround`), Mulberry32 PRNG,
 * and canonical SHA-256 hashing for bit-identical Node.js + Browser execution.
 */
(function (root) {
  "use strict";

  const FIXED_DT = 1 / 60;

  // Difficulty contract constants (locked by agent-gate Gate 3)
  const TIME_LIMIT_S = 90.0;
  const CHEST_COUNT = 3;
  const PLAYER_SPEED = 3.2;
  const JUMP_VELOCITY = 5.5;
  const GRAVITY = 15.0;
  const PLAYER_RADIUS = 0.3;
  const PICKUP_RADIUS = 1.0;
  const PORTAL_RADIUS = 1.2;
  const FALL_Y = -4.0;
  const FLOOR_HALF = 8.0;

  function q(v) {
    return Math.fround(Number(v) || 0);
  }

  function mulberry32(seed) {
    let a = (Number(seed) >>> 0) || 0;
    return function next() {
      a = (a + 0x6d2b79f5) >>> 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  function sha256HexSync(str) {
    if (typeof require === "function") {
      return require("node:crypto").createHash("sha256").update(str, "utf8").digest("hex");
    }
    const bytes = new TextEncoder().encode(str);
    const K = [
      0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
      0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
      0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
      0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
      0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
      0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
      0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
      0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2,
    ];
    const H = [0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19];
    const bitLen = bytes.length * 8;
    const paddedLen = Math.ceil((bytes.length + 9) / 64) * 64;
    const msg = new Uint8Array(paddedLen);
    msg.set(bytes);
    msg[bytes.length] = 0x80;
    const dv = new DataView(msg.buffer);
    dv.setUint32(paddedLen - 4, bitLen >>> 0, false);
    dv.setUint32(paddedLen - 8, Math.floor(bitLen / 4294967296), false);
    const w = new Uint32Array(64);
    const rotr = (x, n) => (x >>> n) | (x << (32 - n));
    for (let off = 0; off < paddedLen; off += 64) {
      for (let i = 0; i < 16; i++) w[i] = dv.getUint32(off + i * 4, false);
      for (let i = 16; i < 64; i++) {
        const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
        const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
        w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
      }
      let [a, b, c, d, e, f, g, h] = H;
      for (let i = 0; i < 64; i++) {
        const S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
        const ch = (e & f) ^ (~e & g);
        const t1 = (h + S1 + ch + K[i] + w[i]) >>> 0;
        const S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
        const maj = (a & b) ^ (a & c) ^ (b & c);
        const t2 = (S0 + maj) >>> 0;
        h = g; g = f; f = e; e = (d + t1) >>> 0;
        d = c; c = b; b = a; a = (t1 + t2) >>> 0;
      }
      H[0] = (H[0] + a) >>> 0; H[1] = (H[1] + b) >>> 0;
      H[2] = (H[2] + c) >>> 0; H[3] = (H[3] + d) >>> 0;
      H[4] = (H[4] + e) >>> 0; H[5] = (H[5] + f) >>> 0;
      H[6] = (H[6] + g) >>> 0; H[7] = (H[7] + h) >>> 0;
    }
    return H.map((x) => x.toString(16).padStart(8, "0")).join("");
  }

  class TreasureSim {
    constructor(layout) {
      this.layout = layout;
      this.fixedDt = FIXED_DT;
      this.reset(0, {});
    }

    reset(seed = 0, config = {}) {
      this.seed = (Number(seed) >>> 0) || 0;
      this.rng = mulberry32(this.seed);
      this.ticks = 0;
      this.simTime = 0;
      const sp = this.layout.spawn.position_m;
      this.player = {
        pos: [q(sp[0]), q(sp[1]), q(sp[2])],
        vel: [0, 0, 0],
        yaw: 0,
        grounded: true,
        anim: "idle",
      };
      this.collected = [];
      this.currentAction = { move_x: 0, move_z: 0, jump: false };
      this.done = false;
      this.won = false;
      this.truncated = false;
      this.lostReason = "";
      this.reward = 0;
      this.totalReward = 0;
      this.progress = 0;
      this.config = Object.assign({}, config);
      return this.getObservation();
    }

    applyAction(actionChunk = {}) {
      const a = actionChunk && typeof actionChunk === "object" ? actionChunk : {};
      let mx = 0;
      let mz = 0;
      if (Array.isArray(a.move) && a.move.length >= 2) {
        mx = Number(a.move[0]) || 0;
        mz = Number(a.move[1]) || 0;
      } else if (a.move_x !== undefined || a.move_z !== undefined) {
        mx = Number(a.move_x) || 0;
        mz = Number(a.move_z) || 0;
      } else {
        const name = String(a.action || "NOOP");
        if (name === "MOVE_PX" || name === "RIGHT") mx = 1;
        else if (name === "MOVE_NX" || name === "LEFT") mx = -1;
        else if (name === "MOVE_PZ" || name === "BACKWARD") mz = 1;
        else if (name === "MOVE_NZ" || name === "FORWARD") mz = -1;
      }
      const len = Math.hypot(mx, mz);
      if (len > 1) {
        mx /= len;
        mz /= len;
      }
      this.currentAction = {
        move_x: q(mx),
        move_z: q(mz),
        jump: Boolean(a.jump || a.action === "JUMP"),
      };
    }

    step(ticks = 1) {
      const n = Math.max(1, Math.floor(ticks));
      this.reward = 0;
      for (let i = 0; i < n; i++) {
        if (this.done) break;
        this._tickOne(this.fixedDt);
      }
      return this.getObservation();
    }

    _resolveArchCollision(px, pz) {
      for (const a of this.layout.arches) {
        const [cx, , cz] = a.position_m;
        const [w, , d] = a.size_m;
        const yaw = Number(a.yaw_rad) || 0;
        const c = Math.cos(yaw);
        const s = Math.sin(yaw);
        const dx = px - cx;
        const dz = pz - cz;
        const lx = dx * c - dz * s;
        const lz = dx * s + dz * c;
        const hw = w * 0.5;
        const hd = d * 0.5;
        const clx = Math.max(-hw, Math.min(hw, lx));
        const clz = Math.max(-hd, Math.min(hd, lz));
        const ox = lx - clx;
        const oz = lz - clz;
        const dist = Math.hypot(ox, oz);
        if (dist < PLAYER_RADIUS && dist > 1e-6) {
          const push = PLAYER_RADIUS - dist;
          const nlx = lx + (ox / dist) * push;
          const nlz = lz + (oz / dist) * push;
          px = cx + nlx * c + nlz * s;
          pz = cz - nlx * s + nlz * c;
        }
      }
      return [q(px), q(pz)];
    }

    _tickOne(dt) {
      this.ticks += 1;
      this.simTime = q(this.ticks * dt);

      const vx = q(this.currentAction.move_x * PLAYER_SPEED);
      const vz = q(this.currentAction.move_z * PLAYER_SPEED);
      let vy = this.player.vel[1];
      if (this.currentAction.jump && this.player.grounded) {
        vy = q(JUMP_VELOCITY);
        this.player.grounded = false;
      }
      vy = q(vy - GRAVITY * dt);

      let px = q(this.player.pos[0] + vx * dt);
      let py = q(this.player.pos[1] + vy * dt);
      let pz = q(this.player.pos[2] + vz * dt);

      [px, pz] = this._resolveArchCollision(px, pz);
      px = q(Math.max(-FLOOR_HALF + PLAYER_RADIUS, Math.min(FLOOR_HALF - PLAYER_RADIUS, px)));
      pz = q(Math.max(-FLOOR_HALF + PLAYER_RADIUS, Math.min(FLOOR_HALF - PLAYER_RADIUS, pz)));

      if (py <= 0.0) {
        py = 0.0;
        vy = 0.0;
        this.player.grounded = true;
      }

      const hs = Math.hypot(vx, vz);
      this.player.pos = [px, py, pz];
      this.player.vel = [vx, vy, vz];
      this.player.anim = hs > 0.3 ? "walk" : "idle";
      if (hs > 0.05) {
        this.player.yaw = q(Math.atan2(vx, vz));
      }

      for (const ch of this.layout.chests) {
        if (this.collected.includes(ch.id)) continue;
        const [cx, cy, cz] = ch.position_m;
        if (Math.hypot(px - cx, pz - cz) < PICKUP_RADIUS && Math.abs(py - cy) < 1.5) {
          this.collected.push(ch.id);
          this.reward = q(this.reward + 1.0);
          this.totalReward = q(this.totalReward + 1.0);
        }
      }

      const pp = this.layout.portal.position_m;
      if (this.collected.length >= CHEST_COUNT && Math.hypot(px - pp[0], pz - pp[2]) < PORTAL_RADIUS) {
        this.won = true;
        this.done = true;
        this.reward = q(this.reward + 10.0);
        this.totalReward = q(this.totalReward + 10.0);
      } else if (py < FALL_Y) {
        this.done = true;
        this.lostReason = "fell";
      } else if (this.simTime >= TIME_LIMIT_S) {
        this.done = true;
        this.lostReason = "timeout";
      }

      this.progress = q((this.collected.length + (this.won ? 1 : 0)) / (CHEST_COUNT + 1));
    }

    syncToThreeScene(scene) {
      if (!scene || typeof scene.getObjectByName !== "function") return;
      const playerObj = scene.getObjectByName("Player");
      if (playerObj) {
        playerObj.position.set(this.player.pos[0], this.player.pos[1], this.player.pos[2]);
        playerObj.rotation.y = this.player.yaw;
      }
      for (const ch of this.layout.chests) {
        const obj = scene.getObjectByName(ch.id);
        if (obj) obj.visible = !this.collected.includes(ch.id);
      }
    }

    getStateHash() {
      const canonical = JSON.stringify({
        ticks: this.ticks,
        pos: this.player.pos.map((v) => Number(v.toFixed(5))),
        vel: this.player.vel.map((v) => Number(v.toFixed(5))),
        yaw: Number(this.player.yaw.toFixed(5)),
        collected: this.collected.slice().sort(),
        done: this.done,
        won: this.won,
      });
      return sha256HexSync(canonical);
    }

    getObservation() {
      const pp = this.layout.portal.position_m;
      const pdist = q(Math.hypot(this.player.pos[0] - pp[0], this.player.pos[2] - pp[2]));
      const rem = CHEST_COUNT - this.collected.length;
      return {
        structured: {
          engine: "threejs",
          ticks: this.ticks,
          sim_time: Number(this.simTime.toFixed(5)),
          player_pos: this.player.pos.slice(),
          player_vel: this.player.vel.slice(),
          grounded: this.player.grounded,
          anim: this.player.anim,
          chests_total: CHEST_COUNT,
          chests_remaining: rem,
          collected: this.collected.slice(),
          portal_dist: pdist,
          portal_open: rem <= 0,
          reward: this.reward,
          progress: this.progress,
          won: this.won,
          done: this.done,
          truncated: this.truncated,
          state_hash: this.getStateHash(),
          legal_actions: this.done ? [] : ["NOOP", "MOVE_PX", "MOVE_NX", "MOVE_PZ", "MOVE_NZ", "JUMP", "MOVE_VEC"],
        },
        vector: [
          this.player.pos[0], this.player.pos[1], this.player.pos[2],
          this.player.vel[0], this.player.vel[1], this.player.vel[2],
          rem, pdist, Math.max(0, TIME_LIMIT_S - this.simTime),
          this.player.grounded ? 1 : 0, this.won ? 1 : 0,
        ],
        frame_jpeg: "",
        warnings: [],
      };
    }
  }

  const exported = { FIXED_DT, TreasureSim };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = exported;
  } else if (root) {
    root.TreasureSimModule = exported;
  }
})(typeof window !== "undefined" ? window : globalThis);
