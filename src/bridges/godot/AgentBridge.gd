extends Node
## AgentBridge v1 — Godot 4.7.2 Autoload JSON-RPC Bridge (DR-3 Specification)
##
## Unified 5-command JSON-RPC 2.0 over TCP 127.0.0.1 (newline-delimited JSON):
##   1. reset(seed, config)
##   2. step(action_chunk, ticks)
##   3. observe(include_rgb, width, height)
##   4. get_telemetry()
##   5. set_clock_mode(mode, time_scale)
##
## Clock modes:
##   - STEP_LOCK (Mode A)
##   - PAUSED_CHUNK_STEP (Mode B, fixed dt = 1/60, default 12 ticks = 200ms)
##   - ASYNC_DUAL_CLOCK (Mode C, dual version (e, k) stale-action drop)

const BRIDGE_VERSION := "1.0.0"
const PROTOCOL := "agentbridge-v1"
const DEFAULT_CHUNK_TICKS := 12
const TARGET_RENDER_FPS := 60.0
const VALID_CLOCK_MODES := ["STEP_LOCK", "PAUSED_CHUNK_STEP", "ASYNC_DUAL_CLOCK"]


class BridgeLogger extends Logger:
	var _mutex := Mutex.new()
	var _errors: Array[Dictionary] = []
	var _max_entries: int = 512

	# Strictly NO print() / push_error() / push_warning() inside logger callbacks.
	func _log_error(
		function: String,
		file: String,
		line: int,
		code: String,
		rationale: String,
		_editor_notify: bool,
		error_type: int,
		_script_backtraces: Array[ScriptBacktrace]
	) -> void:
		_mutex.lock()
		if _errors.size() < _max_entries:
			_errors.append({
				"type": error_type,
				"function": function,
				"file": file,
				"line": line,
				"code": code,
				"rationale": rationale,
			})
		_mutex.unlock()

	func _log_message(message: String, error: bool) -> void:
		if not error:
			return
		_mutex.lock()
		if _errors.size() < _max_entries:
			_errors.append({
				"type": -1,
				"message": message.strip_edges(),
			})
		_mutex.unlock()

	func snapshot() -> Array[Dictionary]:
		_mutex.lock()
		var copy: Array[Dictionary] = _errors.duplicate(true)
		_mutex.unlock()
		return copy

	func clear() -> void:
		_mutex.lock()
		_errors.clear()
		_mutex.unlock()


var _server: TCPServer = null
var _peer: StreamPeerTCP = null
var _recv_buffer: String = ""
var _bound_port: int = 0
var _enabled: bool = false
var _logger: BridgeLogger = null

var _clock_mode: String = "PAUSED_CHUNK_STEP"
var _time_scale: float = 1.0
var _episode_id: int = 0
var _step_seq: int = 0
var _total_ticks: int = 0
var _dropped_stale_actions: int = 0
var _warnings: Array[String] = []

# Active stepping state for STEP_LOCK / PAUSED_CHUNK_STEP
var _stepping: bool = false
var _pending_ticks: int = 0
var _pending_req_id: Variant = null
var _pending_ticks_requested: int = 0


func _enter_tree() -> void:
	process_mode = Node.PROCESS_MODE_ALWAYS
	process_physics_priority = 100000


func _ready() -> void:
	process_mode = Node.PROCESS_MODE_ALWAYS
	process_physics_priority = 100000

	# Security boundary: automatically disable in release exports; never open TCP port.
	if OS.has_feature("release"):
		_enabled = false
		set_process(false)
		set_physics_process(false)
		return

	_logger = BridgeLogger.new()
	OS.add_logger(_logger)

	_apply_clock_settings(_clock_mode, _time_scale)

	var env_port := OS.get_environment("AGENT_BRIDGE_PORT")
	var desired_port := int(env_port) if env_port.is_valid_int() else 0

	_server = TCPServer.new()
	var err := _server.listen(desired_port, "127.0.0.1")
	if err != OK:
		_warnings.append("tcp_listen_failed: err=%d port=%d" % [err, desired_port])
		_enabled = false
		return

	_bound_port = _server.get_local_port()
	_enabled = true

	var banner := JSON.stringify({
		"host": "127.0.0.1",
		"port": _bound_port,
		"bridge_version": BRIDGE_VERSION,
		"protocol": PROTOCOL,
		"clock_mode": _clock_mode,
		"headless": _is_headless_or_dummy(),
	})
	print("AGENT_BRIDGE_READY " + banner)


func _exit_tree() -> void:
	if _peer != null:
		_peer.disconnect_from_host()
		_peer = null
	if _server != null:
		_server.stop()
		_server = null
	if _logger != null:
		OS.remove_logger(_logger)
		_logger = null


func _is_headless_or_dummy() -> bool:
	var disp := DisplayServer.get_name().to_lower()
	if disp == "headless" or disp == "dummy":
		return true
	var rm := RenderingServer.get_current_rendering_method().to_lower()
	if rm == "dummy" or rm.is_empty():
		return true
	var rd := RenderingServer.get_current_rendering_driver_name().to_lower()
	if rd == "dummy":
		return true
	return false


func _apply_clock_settings(mode: String, time_scale: float) -> void:
	_clock_mode = mode
	_time_scale = clampf(time_scale, 0.01, 100.0)
	Engine.time_scale = _time_scale
	var physics_hz := float(Engine.physics_ticks_per_second)
	var required_steps := int(ceili(physics_hz * _time_scale / TARGET_RENDER_FPS))
	Engine.max_physics_steps_per_frame = maxi(8, required_steps)

	if get_tree() != null:
		if _clock_mode == "PAUSED_CHUNK_STEP" or _clock_mode == "STEP_LOCK":
			get_tree().paused = not _stepping
		else:
			get_tree().paused = false


func _process(_delta: float) -> void:
	if not _enabled or _server == null:
		return

	if _server.is_connection_available():
		var incoming := _server.take_connection()
		if _peer != null:
			_peer.disconnect_from_host()
		_peer = incoming
		_peer.set_no_delay(true)
		_recv_buffer = ""

	if _peer == null:
		return

	_peer.poll()
	var st := _peer.get_status()
	if st == StreamPeerTCP.STATUS_NONE or st == StreamPeerTCP.STATUS_ERROR:
		_peer = null
		_recv_buffer = ""
		return
	if st != StreamPeerTCP.STATUS_CONNECTED:
		return

	var avail := _peer.get_available_bytes()
	if avail > 0:
		var chunk := _peer.get_utf8_string(avail)
		_recv_buffer += chunk

	# Process one complete line at a time (wait if a synchronous step is in flight)
	while not _stepping:
		var nl := _recv_buffer.find("\n")
		if nl < 0:
			break
		var line := _recv_buffer.substr(0, nl).strip_edges()
		_recv_buffer = _recv_buffer.substr(nl + 1)
		if line.is_empty():
			continue
		_handle_rpc_line(line)


func _physics_process(_delta: float) -> void:
	if not _enabled or not _stepping:
		return

	_pending_ticks -= 1
	_total_ticks += 1

	if _pending_ticks <= 0:
		_stepping = false
		if get_tree() != null and (_clock_mode == "PAUSED_CHUNK_STEP" or _clock_mode == "STEP_LOCK"):
			get_tree().paused = true
		_step_seq += 1
		var res := _build_step_result(_pending_ticks_requested, false)
		var req_id = _pending_req_id
		_pending_req_id = null
		_pending_ticks_requested = 0
		_send_rpc_result(req_id, res)


func _handle_rpc_line(line: String) -> void:
	var parsed = JSON.parse_string(line)
	if typeof(parsed) != TYPE_DICTIONARY:
		_send_rpc_error(null, -32700, "Parse error: invalid JSON object")
		return

	var req_id = parsed.get("id", null)
	var method := str(parsed.get("method", ""))
	var params: Dictionary = parsed.get("params", {}) if typeof(parsed.get("params", {})) == TYPE_DICTIONARY else {}

	match method:
		"reset":
			var seed_val := int(params.get("seed", 0))
			var cfg: Dictionary = params.get("config", {}) if typeof(params.get("config", {})) == TYPE_DICTIONARY else {}
			_send_rpc_result(req_id, _cmd_reset(seed_val, cfg))
		"step":
			var action_chunk = params.get("action_chunk", {})
			var default_ticks := 1 if _clock_mode == "STEP_LOCK" else DEFAULT_CHUNK_TICKS
			var ticks := int(params.get("ticks", default_ticks))
			_cmd_step(req_id, action_chunk, ticks)
		"observe":
			var include_rgb := bool(params.get("include_rgb", false))
			var width := int(params.get("width", 320))
			var height := int(params.get("height", 180))
			_send_rpc_result(req_id, _cmd_observe(include_rgb, width, height))
		"get_telemetry":
			_send_rpc_result(req_id, _cmd_get_telemetry())
		"set_clock_mode":
			var mode := str(params.get("mode", _clock_mode))
			var time_scale := float(params.get("time_scale", _time_scale))
			if not VALID_CLOCK_MODES.has(mode):
				_send_rpc_error(req_id, -32602, "Invalid clock mode: " + mode)
			else:
				_send_rpc_result(req_id, _cmd_set_clock_mode(mode, time_scale))
		_:
			_send_rpc_error(req_id, -32601, "Method not found: " + method)


func _get_playtest_nodes() -> Array[Node]:
	if get_tree() == null:
		return []
	return get_tree().get_nodes_in_group("playtest")


func _cmd_reset(seed_val: int, config: Dictionary) -> Dictionary:
	_stepping = false
	_pending_ticks = 0
	_episode_id += 1
	_step_seq = 0
	_dropped_stale_actions = 0
	seed(seed_val)

	for node in _get_playtest_nodes():
		if node.has_method("_playtest_reset"):
			node.call("_playtest_reset", seed_val, config)

	if get_tree() != null and (_clock_mode == "PAUSED_CHUNK_STEP" or _clock_mode == "STEP_LOCK"):
		get_tree().paused = true

	var obs := _cmd_observe(false, 0, 0)
	return {
		"episode_id": _episode_id,
		"step_seq": _step_seq,
		"seed": seed_val,
		"obs": obs,
		"info": {"clock_mode": _clock_mode},
	}


func _cmd_step(req_id: Variant, action_chunk: Variant, ticks: int) -> void:
	var safe_ticks := maxi(1, ticks)

	# Mode C (ASYNC_DUAL_CLOCK): drop stale actions with outdated (e, k)
	if _clock_mode == "ASYNC_DUAL_CLOCK" and typeof(action_chunk) == TYPE_DICTIONARY:
		var req_e := int(action_chunk.get("episode_id", _episode_id))
		var req_k := int(action_chunk.get("step_seq", _step_seq))
		if req_e != _episode_id or req_k < _step_seq:
			_dropped_stale_actions += 1
			_send_rpc_result(req_id, _build_step_result(0, true))
			return

	for node in _get_playtest_nodes():
		if node.has_method("_playtest_apply_action"):
			node.call("_playtest_apply_action", action_chunk)

	if _clock_mode == "ASYNC_DUAL_CLOCK":
		_step_seq += 1
		_total_ticks += safe_ticks
		_send_rpc_result(req_id, _build_step_result(safe_ticks, false))
		return

	# STEP_LOCK / PAUSED_CHUNK_STEP: unpause for exactly `safe_ticks` physics ticks
	_pending_req_id = req_id
	_pending_ticks = safe_ticks
	_pending_ticks_requested = safe_ticks
	_stepping = true
	if get_tree() != null:
		get_tree().paused = false


func _build_step_result(ticks_executed: int, dropped_stale: bool) -> Dictionary:
	var obs := _cmd_observe(false, 0, 0)
	var structured: Dictionary = obs.get("structured", {})
	var reward := float(structured.get("reward", 0.0))
	var done := bool(structured.get("done", false))
	var truncated := bool(structured.get("truncated", false))
	var fixed_dt := 1.0 / float(Engine.physics_ticks_per_second)
	return {
		"episode_id": _episode_id,
		"step_seq": _step_seq,
		"ticks_executed": ticks_executed,
		"dt": fixed_dt,
		"obs": obs,
		"reward": reward,
		"done": done,
		"truncated": truncated,
		"dropped_stale": dropped_stale,
		"info": {
			"progress": float(structured.get("progress", 0.0)),
			"won": bool(structured.get("won", false)),
		},
	}


func _cmd_observe(include_rgb: bool, width: int, height: int) -> Dictionary:
	var structured: Dictionary = {}
	var vector_out: Array[float] = []
	var obs_warnings: Array[String] = []

	for node in _get_playtest_nodes():
		if node.has_method("_playtest_get_state"):
			var st = node.call("_playtest_get_state")
			if typeof(st) == TYPE_DICTIONARY:
				structured.merge(st, true)
		if node.has_method("_playtest_get_vector"):
			var vec = node.call("_playtest_get_vector")
			if typeof(vec) == TYPE_ARRAY:
				for v in vec:
					vector_out.append(float(v))

	if not structured.has("legal_actions"):
		structured["legal_actions"] = []

	if vector_out.is_empty() and structured.has("vector") and typeof(structured["vector"]) == TYPE_ARRAY:
		for v in structured["vector"]:
			vector_out.append(float(v))

	var frame_jpeg := ""
	if include_rgb:
		if _is_headless_or_dummy():
			var w := "include_rgb_skipped: headless/dummy renderer detected; returning empty frame_jpeg to avoid viewport deadlock"
			obs_warnings.append(w)
			if not _warnings.has(w):
				_warnings.append(w)
		else:
			var vp := get_viewport()
			if vp != null and vp.get_texture() != null:
				var img := vp.get_texture().get_image()
				if img != null and not img.is_empty():
					if width > 0 and height > 0:
						img.resize(width, height, Image.INTERPOLATE_BILINEAR)
					var jpg_bytes := img.save_jpg_to_buffer(0.8)
					frame_jpeg = Marshalls.raw_to_base64(jpg_bytes)

	return {
		"structured": structured,
		"vector": vector_out,
		"frame_jpeg": frame_jpeg,
		"warnings": obs_warnings,
	}


func _cmd_get_telemetry() -> Dictionary:
	var fixed_dt := 1.0 / float(Engine.physics_ticks_per_second)
	return {
		"bridge_version": BRIDGE_VERSION,
		"protocol": PROTOCOL,
		"host": "127.0.0.1",
		"port": _bound_port,
		"clock_mode": _clock_mode,
		"time_scale": _time_scale,
		"physics_ticks_per_second": Engine.physics_ticks_per_second,
		"max_physics_steps_per_frame": Engine.max_physics_steps_per_frame,
		"fixed_dt": fixed_dt,
		"episode_id": _episode_id,
		"step_seq": _step_seq,
		"total_ticks": _total_ticks,
		"dropped_stale_actions": _dropped_stale_actions,
		"headless": _is_headless_or_dummy(),
		"display_driver": DisplayServer.get_name(),
		"renderer": RenderingServer.get_current_rendering_method(),
		"fps": Engine.get_frames_per_second(),
		"errors": _logger.snapshot() if _logger != null else [],
		"warnings": _warnings.duplicate(),
	}


func _cmd_set_clock_mode(mode: String, time_scale: float) -> Dictionary:
	_apply_clock_settings(mode, time_scale)
	return {
		"clock_mode": _clock_mode,
		"time_scale": _time_scale,
		"physics_ticks_per_second": Engine.physics_ticks_per_second,
		"max_physics_steps_per_frame": Engine.max_physics_steps_per_frame,
		"fixed_dt": 1.0 / float(Engine.physics_ticks_per_second),
	}


func _send_rpc_result(req_id: Variant, result: Variant) -> void:
	_send_json({
		"jsonrpc": "2.0",
		"id": req_id,
		"result": result,
	})


func _send_rpc_error(req_id: Variant, code: int, message: String) -> void:
	_send_json({
		"jsonrpc": "2.0",
		"id": req_id,
		"error": {
			"code": code,
			"message": message,
		},
	})


func _send_json(payload: Dictionary) -> void:
	if _peer == null or _peer.get_status() != StreamPeerTCP.STATUS_CONNECTED:
		return
	var text := JSON.stringify(payload) + "\n"
	_peer.put_data(text.to_utf8_buffer())
