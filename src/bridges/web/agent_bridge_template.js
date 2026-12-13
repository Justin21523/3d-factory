/**
 * AgentBridge v1 — 2D Web Game Bridge Template (DR-3 Specification)
 *
 * - Deterministic seedable PRNG (Mulberry32)
 * - Logic / rendering decoupled BaseGameEngine.tick(dt)
 * - Zero dependency on requestAnimationFrame (prevents Playwright clock deadlock)
 * - Exposes window.__AGENT_BRIDGE__ with unified 5-command protocol + stepAndObserve(action, ticks)
 */

(function (root) {
  "use strict";

  const BRIDGE_VERSION = "1.0.0";
  const PROTOCOL = "agentbridge-v1";
  const FIXED_DT = 1 / 60;
  const DEFAULT_CHUNK_TICKS = 12; // 12 * (1/60) = 200ms
  const VALID_CLOCK_MODES = ["STEP_LOCK", "PAUSED_CHUNK_STEP", "ASYNC_DUAL_CLOCK"];

  /**
   * Deterministic Mulberry32 PRNG returning floats in [0, 1).
   * @param {number} seed
   * @returns {function(): number}
   */
  function mulberry32(seed) {
    let a = (Number(seed) >>> 0) || 0;
    return function next() {
      a = (a + 0x6d2b79f5) >>> 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  /**
   * Logic-first base engine. Subclass and override onReset / onApplyAction / tick / getStructuredState / getVectorState.
   * Never calls requestAnimationFrame internally.
   */
  class BaseGameEngine {
    constructor(options = {}) {
      this.canvas = options.canvas || null;
      this.ctx = this.canvas && typeof this.canvas.getContext === "function"
        ? this.canvas.getContext("2d")
        : null;
      this.seed = 0;
      this.rng = mulberry32(0);
      this.simTime = 0;
      this.tickCount = 0;
      this.done = false;
      this.truncated = false;
      this.won = false;
      this.reward = 0;
      this.progress = 0;
      this.currentAction = null;
    }

    reset(seed = 0, config = {}) {
      this.seed = Number(seed) >>> 0;
      this.rng = mulberry32(this.seed);
      this.simTime = 0;
      this.tickCount = 0;
      this.done = false;
      this.truncated = false;
      this.won = false;
      this.reward = 0;
      this.progress = 0;
      this.currentAction = null;
      this.onReset(this.seed, config);
    }

    // Override in subclass
    onReset(_seed, _config) {}

    applyAction(actionChunk) {
      this.currentAction = actionChunk;
      this.onApplyAction(actionChunk);
    }

    // Override in subclass
    onApplyAction(_actionChunk) {}

    /**
     * Advance deterministic game simulation by fixed dt (seconds).
     * Subclasses should call super.tick(dt) or update simTime & tickCount.
     * @param {number} dt
     */
    tick(dt) {
      this.simTime += dt;
      this.tickCount += 1;
    }

    // Optional visual render; never required for deterministic stepping
    render(_ctx) {}

    getLegalActions() {
      return ["NOOP"];
    }

    getStructuredState() {
      return {
        sim_time: Number(this.simTime.toFixed(6)),
        tick_count: this.tickCount,
        reward: this.reward,
        done: this.done,
        truncated: this.truncated,
        won: this.won,
        progress: this.progress,
        legal_actions: this.getLegalActions(),
      };
    }

    getVectorState() {
      return [this.simTime, this.progress, this.done ? 1.0 : 0.0];
    }
  }

  /**
   * Unified AgentBridge v1 runtime for 2D Web games.
   */
  class AgentBridgeWeb {
    constructor(engine) {
      if (!engine || typeof engine.tick !== "function") {
        throw new Error("AgentBridgeWeb requires a BaseGameEngine instance with tick(dt)");
      }
      this.engine = engine;
      this.clockMode = "PAUSED_CHUNK_STEP";
      this.timeScale = 1.0;
      this.fixedDt = FIXED_DT;
      this.episodeId = 0;
      this.stepSeq = 0;
      this.totalTicks = 0;
      this.droppedStaleActions = 0;
      this.errors = [];
      this.warnings = [];
    }

    reset(seed = 0, config = {}) {
      this.episodeId += 1;
      this.stepSeq = 0;
      this.droppedStaleActions = 0;
      this.engine.reset(seed, config);
      return {
        episode_id: this.episodeId,
        step_seq: this.stepSeq,
        seed: Number(seed) >>> 0,
        obs: this.observe(false, 0, 0),
        info: { clock_mode: this.clockMode },
      };
    }

    step(actionChunk = {}, ticks = null) {
      const defaultTicks = this.clockMode === "STEP_LOCK" ? 1 : DEFAULT_CHUNK_TICKS;
      const nTicks = Math.max(1, Number.isFinite(ticks) && ticks !== null ? Math.floor(ticks) : defaultTicks);

      // Mode C (ASYNC_DUAL_CLOCK): stale (e, k) drop guard
      if (this.clockMode === "ASYNC_DUAL_CLOCK" && actionChunk && typeof actionChunk === "object") {
        const reqE = actionChunk.episode_id !== undefined ? Number(actionChunk.episode_id) : this.episodeId;
        const reqK = actionChunk.step_seq !== undefined ? Number(actionChunk.step_seq) : this.stepSeq;
        if (reqE !== this.episodeId || reqK < this.stepSeq) {
          this.droppedStaleActions += 1;
          return this._buildStepResult(0, true);
        }
      }

      try {
        this.engine.applyAction(actionChunk);
        for (let i = 0; i < nTicks; i++) {
          if (this.engine.done) {
            break;
          }
          this.engine.tick(this.fixedDt);
          this.totalTicks += 1;
        }
        this.stepSeq += 1;
      } catch (err) {
        this.errors.push({ message: String(err && err.stack ? err.stack : err) });
        throw err;
      }

      return this._buildStepResult(nTicks, false);
    }

    /**
     * Convenience helper for Playwright / headless Web evaluation:
     * deterministically steps without requestAnimationFrame and returns observation.
     */
    stepAndObserve(action = {}, ticks = DEFAULT_CHUNK_TICKS, includeRgb = false, width = 320, height = 180) {
      const res = this.step(action, ticks);
      if (includeRgb) {
        res.obs = this.observe(true, width, height);
      }
      return res;
    }

    observe(includeRgb = false, width = 320, height = 180) {
      const structured = Object.assign({ legal_actions: [] }, this.engine.getStructuredState());
      const rawVec = this.engine.getVectorState();
      const vector = Array.isArray(rawVec) ? rawVec.map((v) => Number(v)) : [];
      const obsWarnings = [];
      let frameJpeg = "";

      if (includeRgb) {
        if (this.engine.canvas && typeof this.engine.canvas.toDataURL === "function") {
          if (this.engine.ctx && typeof this.engine.render === "function") {
            this.engine.render(this.engine.ctx);
          }
          const dataUrl = this.engine.canvas.toDataURL("image/jpeg", 0.8);
          frameJpeg = dataUrl.replace(/^data:image\/jpeg;base64,/, "");
        } else {
          const msg = "include_rgb_skipped: no HTMLCanvasElement available in headless context";
          obsWarnings.push(msg);
          if (!this.warnings.includes(msg)) {
            this.warnings.push(msg);
          }
        }
      }

      return {
        structured,
        vector,
        frame_jpeg: frameJpeg,
        warnings: obsWarnings,
      };
    }

    getTelemetry() {
      return {
        bridge_version: BRIDGE_VERSION,
        protocol: PROTOCOL,
        clock_mode: this.clockMode,
        time_scale: this.timeScale,
        fixed_dt: this.fixedDt,
        episode_id: this.episodeId,
        step_seq: this.stepSeq,
        total_ticks: this.totalTicks,
        dropped_stale_actions: this.droppedStaleActions,
        errors: this.errors.slice(),
        warnings: this.warnings.slice(),
      };
    }

    setClockMode(mode, timeScale = 1.0) {
      if (!VALID_CLOCK_MODES.includes(mode)) {
        throw new Error(`Invalid clock mode: ${mode}`);
      }
      this.clockMode = mode;
      this.timeScale = Math.max(0.01, Math.min(100.0, Number(timeScale) || 1.0));
      return {
        clock_mode: this.clockMode,
        time_scale: this.timeScale,
        fixed_dt: this.fixedDt,
      };
    }

    _buildStepResult(ticksExecuted, droppedStale) {
      const obs = this.observe(false, 0, 0);
      const st = obs.structured;
      return {
        episode_id: this.episodeId,
        step_seq: this.stepSeq,
        ticks_executed: ticksExecuted,
        dt: this.fixedDt,
        obs,
        reward: Number(st.reward || 0),
        done: Boolean(st.done),
        truncated: Boolean(st.truncated),
        dropped_stale: droppedStale,
        info: {
          progress: Number(st.progress || 0),
          won: Boolean(st.won),
        },
      };
    }
  }

  function installAgentBridge(engine) {
    const bridge = new AgentBridgeWeb(engine);
    if (typeof root !== "undefined" && root) {
      root.__AGENT_BRIDGE__ = bridge;
    }
    return bridge;
  }

  const exportsObj = {
    BRIDGE_VERSION,
    PROTOCOL,
    FIXED_DT,
    DEFAULT_CHUNK_TICKS,
    mulberry32,
    BaseGameEngine,
    AgentBridgeWeb,
    installAgentBridge,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = exportsObj;
  } else if (typeof root !== "undefined" && root) {
    root.AgentBridgeTemplate = exportsObj;
  }
})(typeof window !== "undefined" ? window : globalThis);
