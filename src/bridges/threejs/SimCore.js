/**
 * SimCore.js — Zero-DOM Deterministic 3D Simulation Core for Three.js 0.187.0 (DR-B2 Section 3.2)
 *
 * - Runs bit-identically in headless Node.js (RL-2 / CI) and browser (Playwright / Three.js)
 * - Deterministic Mulberry32 PRNG + fixed dt = 1/60s integration
 * - Snapshot / restore support (`takeSnapshot` / `restoreSnapshot`)
 * - Canonical SHA-256 state hash (`getStateHash`)
 */

(function (root) {
  "use strict";

  const FIXED_DT = 1 / 60;
  const GRAVITY = -9.81;

  function mulberry32(seed) {
    let a = (Number(seed) >>> 0) || 0;
    return function next() {
      a = (a + 0x6d2b79f5) >>> 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  function quantize(v) {
    return Math.fround(Number(v) || 0);
  }

  function sha256HexSync(str) {
    if (typeof require === "function") {
      const crypto = require("node:crypto");
      return crypto.createHash("sha256").update(str, "utf8").digest("hex");
    }
    // Pure-JS SHA-256 fallback for browser environments without Node crypto
    const bytes = new TextEncoder().encode(str);
    const K = [
      0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
      0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
      0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
      0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
      0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
      0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
      0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
      0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
    ];
    const H = [
      0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
      0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
    ];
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
        const temp1 = (h + S1 + ch + K[i] + w[i]) >>> 0;
        const S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
        const maj = (a & b) ^ (a & c) ^ (b & c);
        const temp2 = (S0 + maj) >>> 0;
        h = g; g = f; f = e; e = (d + temp1) >>> 0;
        d = c; c = b; b = a; a = (temp1 + temp2) >>> 0;
      }
      H[0] = (H[0] + a) >>> 0; H[1] = (H[1] + b) >>> 0;
      H[2] = (H[2] + c) >>> 0; H[3] = (H[3] + d) >>> 0;
      H[4] = (H[4] + e) >>> 0; H[5] = (H[5] + f) >>> 0;
      H[6] = (H[6] + g) >>> 0; H[7] = (H[7] + h) >>> 0;
    }
    return H.map((x) => x.toString(16).padStart(8, "0")).join("");
  }

  class SimCore {
    constructor(options = {}) {
      this.fixedDt = options.fixedDt || FIXED_DT;
      this.boundsHalf = options.boundsHalf || 10.0;
      this.goalZ = options.goalZ !== undefined ? options.goalZ : 8.0;
      this.reset(0, {});
    }

    reset(seed = 0, config = {}) {
      this.seed = (Number(seed) >>> 0) || 0;
      this.rngState = this.seed;
      this.rng = mulberry32(this.seed);
      this.ticks = 0;
      this.simTime = 0;
      // Deterministic spawn jitter from seeded PRNG
      const jitterX = quantize((this.rng() - 0.5) * 0.2);
      this.player = {
        pos: [jitterX, 0.0, 0.0],
        vel: [0.0, 0.0, 0.0],
        yaw: 0.0,
        grounded: true,
      };
      this.currentAction = { move_x: 0, move_z: 0, jump: false };
      this.done = false;
      this.won = false;
      this.truncated = false;
      this.reward = 0;
      this.progress = 0;
      this.config = Object.assign({}, config);
      return this.getObservation();
    }

    applyAction(actionChunk = {}) {
      const a = actionChunk && typeof actionChunk === "object" ? actionChunk : {};
      let mx = Number(a.move_x || 0);
      let mz = Number(a.move_z || 0);
      if (a.action === "FORWARD") mz = 1;
      else if (a.action === "BACKWARD") mz = -1;
      else if (a.action === "LEFT") mx = -1;
      else if (a.action === "RIGHT") mx = 1;
      this.currentAction = {
        move_x: Math.max(-1, Math.min(1, mx)),
        move_z: Math.max(-1, Math.min(1, mz)),
        jump: Boolean(a.jump || a.action === "JUMP"),
      };
    }

    step(ticks = 1) {
      const n = Math.max(1, Math.floor(ticks));
      for (let i = 0; i < n; i++) {
        if (this.done) break;
        this._tickOne(this.fixedDt);
      }
      return this.getObservation();
    }

    _tickOne(dt) {
      this.ticks += 1;
      this.simTime = quantize(this.ticks * dt);

      const moveSpeed = 5.0;
      const vx = quantize(this.currentAction.move_x * moveSpeed);
      const vz = quantize(this.currentAction.move_z * moveSpeed);
      let vy = this.player.vel[1];

      if (this.currentAction.jump && this.player.grounded) {
        vy = quantize(6.0);
        this.player.grounded = false;
      }

      vy = quantize(vy + GRAVITY * dt);
      let px = quantize(this.player.pos[0] + vx * dt);
      let py = quantize(this.player.pos[1] + vy * dt);
      let pz = quantize(this.player.pos[2] + vz * dt);

      // Arena wall clamp
      px = quantize(Math.max(-this.boundsHalf, Math.min(this.boundsHalf, px)));
      pz = quantize(Math.max(-this.boundsHalf, Math.min(this.boundsHalf, pz)));

      // Ground plane y == 0
      if (py <= 0.0) {
        py = 0.0;
        vy = 0.0;
        this.player.grounded = true;
      }

      this.player.pos = [px, py, pz];
      this.player.vel = [vx, vy, vz];
      if (Math.abs(vx) > 1e-4 || Math.abs(vz) > 1e-4) {
        this.player.yaw = quantize(Math.atan2(vx, vz));
      }

      this.progress = quantize(Math.max(0.0, Math.min(1.0, pz / this.goalZ)));
      this.reward = quantize(pz * 0.1);
      if (pz >= this.goalZ) {
        this.won = true;
        this.done = true;
        this.reward = quantize(this.reward + 10.0);
      }
    }

    takeSnapshot() {
      return JSON.stringify({
        seed: this.seed,
        ticks: this.ticks,
        simTime: this.simTime,
        player: this.player,
        currentAction: this.currentAction,
        done: this.done,
        won: this.won,
        truncated: this.truncated,
        reward: this.reward,
        progress: this.progress,
      });
    }

    restoreSnapshot(snapJson) {
      const s = JSON.parse(snapJson);
      this.seed = s.seed;
      this.ticks = s.ticks;
      this.simTime = s.simTime;
      this.player = s.player;
      this.currentAction = s.currentAction;
      this.done = s.done;
      this.won = s.won;
      this.truncated = s.truncated;
      this.reward = s.reward;
      this.progress = s.progress;
    }

    syncToThreeScene(scene) {
      if (!scene || typeof scene.getObjectByName !== "function") return;
      const playerObj = scene.getObjectByName("Player");
      if (playerObj && playerObj.position) {
        playerObj.position.set(this.player.pos[0], this.player.pos[1], this.player.pos[2]);
        if (playerObj.rotation) {
          playerObj.rotation.y = this.player.yaw;
        }
      }
    }

    getStateHash() {
      const canonical = JSON.stringify({
        ticks: this.ticks,
        pos: this.player.pos.map((v) => Number(v.toFixed(6))),
        vel: this.player.vel.map((v) => Number(v.toFixed(6))),
        yaw: Number(this.player.yaw.toFixed(6)),
        grounded: this.player.grounded,
        done: this.done,
        won: this.won,
      });
      return sha256HexSync(canonical);
    }

    getObservation() {
      return {
        structured: {
          ticks: this.ticks,
          sim_time: Number(this.simTime.toFixed(6)),
          player_pos: this.player.pos.slice(),
          player_vel: this.player.vel.slice(),
          grounded: this.player.grounded,
          reward: this.reward,
          progress: this.progress,
          won: this.won,
          done: this.done,
          truncated: this.truncated,
          state_hash: this.getStateHash(),
          legal_actions: ["NOOP", "FORWARD", "BACKWARD", "LEFT", "RIGHT", "JUMP"],
        },
        vector: [
          this.player.pos[0],
          this.player.pos[1],
          this.player.pos[2],
          this.player.vel[0],
          this.player.vel[1],
          this.player.vel[2],
          this.player.grounded ? 1.0 : 0.0,
          this.progress,
        ],
        frame_jpeg: "",
        warnings: [],
      };
    }
  }

  const exported = { FIXED_DT, mulberry32, SimCore };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = exported;
  } else if (typeof root !== "undefined" && root) {
    root.SimCore3D = exported;
  }
})(typeof window !== "undefined" ? window : globalThis);
