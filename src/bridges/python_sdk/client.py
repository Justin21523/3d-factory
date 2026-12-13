#!/usr/bin/env python3
"""AgentBridge v1 — Unified Python SDK Client (DR-3 Specification).

Communicates over TCP 127.0.0.1 using newline-delimited JSON-RPC 2.0 with the 5
unified commands:
  - reset(seed, config)
  - step(action_chunk, ticks)
  - observe(include_rgb, width, height)
  - get_telemetry()
  - set_clock_mode(mode, time_scale)
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import time
from typing import Any

BRIDGE_VERSION = "1.0.0"
VALID_CLOCK_MODES = ("STEP_LOCK", "PAUSED_CHUNK_STEP", "ASYNC_DUAL_CLOCK")
DEFAULT_GODOT_BIN = os.environ.get(
    "GODOT_BIN",
    "/mnt/c/ai_tools/godot/current/Godot_v4.7.2-stable_linux.x86_64",
)


class AgentBridgeError(RuntimeError):
    """Raised when an AgentBridge RPC or transport operation fails."""


class AgentBridgeClient:
    """Synchronous JSON-RPC 2.0 TCP client for AgentBridge v1."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0, timeout: float = 30.0) -> None:
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)
        self._sock: socket.socket | None = None
        self._rfile: Any = None
        self._rpc_id = 0

    def connect(self, retries: int = 20, retry_delay: float = 0.1) -> None:
        last_err: Exception | None = None
        for _ in range(max(1, retries)):
            try:
                sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self._sock = sock
                self._rfile = sock.makefile("r", encoding="utf-8", newline="\n")
                return
            except OSError as exc:
                last_err = exc
                time.sleep(retry_delay)
        raise AgentBridgeError(f"Failed to connect to {self.host}:{self.port}: {last_err}")

    def close(self) -> None:
        if self._rfile is not None:
            try:
                self._rfile.close()
            except OSError:
                pass
            self._rfile = None
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def __enter__(self) -> "AgentBridgeClient":
        if self._sock is None:
            self.connect()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._sock is None or self._rfile is None:
            raise AgentBridgeError("Client is not connected")
        self._rpc_id += 1
        req_id = self._rpc_id
        payload = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params or {},
        }
        wire = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        self._sock.sendall(wire)

        line = self._rfile.readline()
        if not line:
            raise AgentBridgeError(f"Connection closed while waiting for response to '{method}'")
        resp = json.loads(line)
        if "error" in resp and resp["error"] is not None:
            err = resp["error"]
            raise AgentBridgeError(f"RPC error ({err.get('code')}): {err.get('message')}")
        if resp.get("id") != req_id:
            raise AgentBridgeError(f"RPC id mismatch: expected {req_id}, got {resp.get('id')}")
        return resp["result"]

    # --- 5 Unified DR-3 RPC Commands ---

    def reset(self, seed: int = 0, config: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._call("reset", {"seed": int(seed), "config": config or {}})

    def step(self, action_chunk: Any = None, ticks: int | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"action_chunk": {} if action_chunk is None else action_chunk}
        if ticks is not None:
            params["ticks"] = int(ticks)
        return self._call("step", params)

    def observe(self, include_rgb: bool = False, width: int = 320, height: int = 180) -> dict[str, Any]:
        return self._call(
            "observe",
            {"include_rgb": bool(include_rgb), "width": int(width), "height": int(height)},
        )

    def get_telemetry(self) -> dict[str, Any]:
        return self._call("get_telemetry", {})

    def set_clock_mode(self, mode: str, time_scale: float = 1.0) -> dict[str, Any]:
        if mode not in VALID_CLOCK_MODES:
            raise ValueError(f"Invalid clock mode '{mode}'; expected one of {VALID_CLOCK_MODES}")
        return self._call("set_clock_mode", {"mode": mode, "time_scale": float(time_scale)})


class GodotBridgeProcess:
    """Context manager that launches a headless Godot project with AgentBridge.gd on a dynamic port."""

    def __init__(
        self,
        project_dir: str,
        godot_bin: str = DEFAULT_GODOT_BIN,
        headless: bool = True,
        port: int = 0,
        startup_timeout: float = 20.0,
        extra_args: list[str] | None = None,
    ) -> None:
        self.project_dir = os.path.abspath(project_dir)
        self.godot_bin = godot_bin
        self.headless = headless
        self.port = int(port)
        self.startup_timeout = float(startup_timeout)
        self.extra_args = list(extra_args or [])
        self.proc: subprocess.Popen[str] | None = None
        self.banner: dict[str, Any] = {}
        self.client: AgentBridgeClient | None = None

    def __enter__(self) -> AgentBridgeClient:
        env = dict(os.environ)
        env["AGENT_BRIDGE_PORT"] = str(self.port)

        cmd = [self.godot_bin]
        if self.headless:
            cmd.append("--headless")
        cmd += ["--path", self.project_dir, *self.extra_args]

        self.proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=env,
        )

        deadline = time.monotonic() + self.startup_timeout
        captured_lines: list[str] = []
        assert self.proc.stdout is not None

        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                rem = self.proc.stdout.read()
                captured_lines.append(rem)
                raise AgentBridgeError(
                    f"Godot exited early (rc={self.proc.returncode}):\n" + "".join(captured_lines)
                )
            line = self.proc.stdout.readline()
            if not line:
                time.sleep(0.05)
                continue
            captured_lines.append(line)
            if "AGENT_BRIDGE_READY " in line:
                raw = line.split("AGENT_BRIDGE_READY ", 1)[1].strip()
                self.banner = json.loads(raw)
                break
        else:
            self._terminate()
            raise AgentBridgeError(
                f"Timed out waiting for AGENT_BRIDGE_READY after {self.startup_timeout}s:\n"
                + "".join(captured_lines)
            )

        self.client = AgentBridgeClient(
            host=self.banner.get("host", "127.0.0.1"),
            port=int(self.banner["port"]),
        )
        self.client.connect()
        return self.client

    def _terminate(self) -> None:
        if self.client is not None:
            self.client.close()
            self.client = None
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=5.0)
            if self.proc.stdout is not None:
                try:
                    self.proc.stdout.close()
                except OSError:
                    pass
            self.proc = None

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._terminate()
