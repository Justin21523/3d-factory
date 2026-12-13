/**
 * agent_bridge_3d.js — Three.js 0.187.0 3D AgentBridge v1 (DR-B2 Section 3.2 & DR-3)
 *
 * - Unified 5-command protocol: reset, step, observe, get_telemetry, set_clock_mode
 * - Plus Playwright-safe `stepAndObserve(action, ticks, includeRgb)`
 * - Disables `renderer.setAnimationLoop(null)` in STEP_LOCK / PAUSED_CHUNK_STEP
 * - Executes `renderer.render(scene, camera)` + `canvas.toDataURL('image/jpeg', 0.85)`
 *   synchronously in the same microtask (prevents black frame buffer clear)
 * - Registers `webglcontextlost` listener into `l0Errors`
 */

(function (root) {
  "use strict";

  const BRIDGE_VERSION = "1.0.0";
  const PROTOCOL = "agentbridge-v1";
  const DEFAULT_CHUNK_TICKS = 12;
  const VALID_CLOCK_MODES = ["STEP_LOCK", "PAUSED_CHUNK_STEP", "ASYNC_DUAL_CLOCK"];

  class Three3DAgentBridge {
    constructor(simCore, renderer, scene, camera) {
      if (!simCore || typeof simCore.step !== "function") {
        throw new Error("Three3DAgentBridge requires a SimCore instance");
      }
      this.sim = simCore;
      this.renderer = renderer || null;
      this.scene = scene || null;
      this.camera = camera || null;

      this.mode = "PAUSED_CHUNK_STEP";
      this.timeScale = 1.0;
      this.episodeId = 0;
      this.stepSeq = 0;
      this.totalTicks = 0;
      this.droppedStaleActions = 0;
      this.l0Errors = [];
      this.warnings = [];

      if (
        this.renderer &&
        this.renderer.domElement &&
        typeof this.renderer.domElement.addEventListener === "function"
      ) {
        this.renderer.domElement.addEventListener("webglcontextlost", (e) => {
          if (e && typeof e.preventDefault === "function") {
            e.preventDefault();
          }
          this.l0Errors.push("WEBGL_CONTEXT_LOST");
        });
      }
    }

    setClockMode(mode, timeScale = 1.0) {
      if (!VALID_CLOCK_MODES.includes(mode)) {
        throw new Error(`Invalid clock mode: ${mode}`);
      }
      this.mode = mode;
      this.timeScale = Math.max(0.01, Math.min(100.0, Number(timeScale) || 1.0));
      if (this.mode !== "ASYNC_DUAL_CLOCK" && this.renderer && typeof this.renderer.setAnimationLoop === "function") {
        this.renderer.setAnimationLoop(null);
      }
      return {
        clock_mode: this.mode,
        time_scale: this.timeScale,
        fixed_dt: this.sim.fixedDt,
      };
    }

    reset(seed = 0, config = {}) {
      this.l0Errors = [];
      this.episodeId += 1;
      this.stepSeq = 0;
      this.droppedStaleActions = 0;
      const obs = this.sim.reset(seed, config);
      this.sim.syncToThreeScene(this.scene);
      return {
        episode_id: this.episodeId,
        step_seq: this.stepSeq,
        seed: Number(seed) >>> 0,
        obs,
        info: { clock_mode: this.mode },
      };
    }

    step(actionChunk = {}, ticks = null) {
      const defaultTicks = this.mode === "STEP_LOCK" ? 1 : DEFAULT_CHUNK_TICKS;
      const nTicks = Math.max(1, Number.isFinite(ticks) && ticks !== null ? Math.floor(ticks) : defaultTicks);

      if (this.mode === "ASYNC_DUAL_CLOCK" && actionChunk && typeof actionChunk === "object") {
        const reqE = actionChunk.episode_id !== undefined ? Number(actionChunk.episode_id) : this.episodeId;
        const reqK = actionChunk.step_seq !== undefined ? Number(actionChunk.step_seq) : this.stepSeq;
        if (reqE !== this.episodeId || reqK < this.stepSeq) {
          this.droppedStaleActions += 1;
          return this._buildStepResult(this.sim.getObservation(), 0, true);
        }
      }

      this.sim.applyAction(actionChunk);
      const obs = this.sim.step(nTicks);
      this.sim.syncToThreeScene(this.scene);
      this.totalTicks += nTicks;
      this.stepSeq += 1;
      return this._buildStepResult(obs, nTicks, false);
    }

    observe(includeRgb = false, _width = 640, _height = 360) {
      const obs = this.sim.getObservation();
      if (!includeRgb) {
        return obs;
      }
      if (
        this.renderer &&
        typeof this.renderer.render === "function" &&
        this.renderer.domElement &&
        typeof this.renderer.domElement.toDataURL === "function"
      ) {
        // Synchronous same-microtask render + readback prevents black frame when preserveDrawingBuffer is false
        this.renderer.render(this.scene, this.camera);
        const dataUrl = this.renderer.domElement.toDataURL("image/jpeg", 0.85);
        obs.frame_jpeg = dataUrl.replace(/^data:image\/jpeg;base64,/, "");
      } else {
        const msg = "include_rgb_skipped: WebGL renderer/canvas unavailable in headless Node context";
        obs.warnings.push(msg);
        if (!this.warnings.includes(msg)) {
          this.warnings.push(msg);
        }
      }
      return obs;
    }

    stepAndObserve(action = {}, ticks = DEFAULT_CHUNK_TICKS, includeRgb = false, width = 640, height = 360) {
      const res = this.step(action, ticks);
      if (includeRgb) {
        res.obs = this.observe(true, width, height);
      }
      return res;
    }

    getTelemetry() {
      return {
        bridge_version: BRIDGE_VERSION,
        protocol: PROTOCOL,
        clock_mode: this.mode,
        time_scale: this.timeScale,
        fixed_dt: this.sim.fixedDt,
        episode_id: this.episodeId,
        step_seq: this.stepSeq,
        total_ticks: this.totalTicks,
        dropped_stale_actions: this.droppedStaleActions,
        state_hash: this.sim.getStateHash(),
        errors: this.l0Errors.slice(),
        warnings: this.warnings.slice(),
      };
    }

    _buildStepResult(obs, ticksExecuted, droppedStale) {
      const st = obs.structured;
      return {
        episode_id: this.episodeId,
        step_seq: this.stepSeq,
        ticks_executed: ticksExecuted,
        dt: this.sim.fixedDt,
        obs,
        reward: Number(st.reward || 0),
        done: Boolean(st.done),
        truncated: Boolean(st.truncated),
        dropped_stale: droppedStale,
        info: {
          progress: Number(st.progress || 0),
          won: Boolean(st.won),
          state_hash: st.state_hash,
        },
      };
    }
  }

  function installThree3DBridge(simCore, renderer, scene, camera) {
    const bridge = new Three3DAgentBridge(simCore, renderer, scene, camera);
    if (typeof root !== "undefined" && root) {
      root.__AGENT_BRIDGE__ = bridge;
    }
    return bridge;
  }

  const exported = {
    BRIDGE_VERSION,
    PROTOCOL,
    DEFAULT_CHUNK_TICKS,
    Three3DAgentBridge,
    installThree3DBridge,
  };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = exported;
  } else if (typeof root !== "undefined" && root) {
    root.Three3DAgentBridgeModule = exported;
  }
})(typeof window !== "undefined" ? window : globalThis);
