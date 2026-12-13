extends Node3D
## Treasure Ruins 3D — playable Godot 4.7.2 level (Spoke B P2-6A).
##
## Loads the REAL published .glb assets at runtime (GLTFDocument) and builds the level from
## `level_layout.json` (produced by the deterministic spatial solver + Pre-Flight + NavMesh checks).
## Mounted behind AgentBridge v1 (autoload) through the "playtest" group.
##
## Difficulty contract constants (locked by agent-gate Gate 3 — do not nerf without authorisation):
const TIME_LIMIT_S := 90.0
const CHEST_COUNT := 3
const PLAYER_SPEED := 3.2
const JUMP_VELOCITY := 5.5
const GRAVITY := 15.0
const PLAYER_RADIUS := 0.3
const PICKUP_RADIUS := 1.0
const PORTAL_RADIUS := 1.2
const FALL_Y := -4.0
const FLOOR_HALF := 8.0

const LAYOUT_PATH := "res://level_layout.json"

var layout: Dictionary = {}
var player: CharacterBody3D = null
var model_root: Node3D = null
var anim_player: AnimationPlayer = null
var camera: Camera3D = null
var chest_nodes: Dictionary = {}
var chest_pos: Dictionary = {}
var collected: Array[String] = []
var spawn_pos: Vector3 = Vector3.ZERO
var portal_pos: Vector3 = Vector3.ZERO
var portal_node: Node3D = null

var move_vec: Vector2 = Vector2.ZERO
var want_jump: bool = false
var sim_time: float = 0.0
var won: bool = false
var done: bool = false
var lost_reason: String = ""
var step_reward: float = 0.0
var total_reward: float = 0.0
var current_anim: String = ""
var human_control: bool = false

var load_warnings: Array[String] = []
var asset_report: Dictionary = {
	"hero_loaded": false,
	"hero_mesh_instances": 0,
	"hero_animations": [],
	"arch_loaded": 0,
	"chest_loaded": 0,
}


func _ready() -> void:
	add_to_group("playtest")
	human_control = "--human" in OS.get_cmdline_user_args()
	if not _load_layout():
		return
	_build_world()
	_playtest_reset(0, {})
	if human_control:
		# Human play: disable the agent bridge pause logic and run in real time.
		call_deferred("_enable_human_mode")


func _enable_human_mode() -> void:
	var bridge := get_node_or_null("/root/AgentBridge")
	if bridge != null:
		bridge.set_process(false)
	get_tree().paused = false


func _load_layout() -> bool:
	if not FileAccess.file_exists(LAYOUT_PATH):
		load_warnings.append("layout_missing:" + LAYOUT_PATH)
		return false
	var f := FileAccess.open(LAYOUT_PATH, FileAccess.READ)
	var parsed: Variant = JSON.parse_string(f.get_as_text())
	f.close()
	if typeof(parsed) != TYPE_DICTIONARY:
		load_warnings.append("layout_parse_failed")
		return false
	layout = parsed
	return true


func _load_glb(rel_path: String) -> Node3D:
	var abs_path := ProjectSettings.globalize_path("res://" + rel_path)
	var doc := GLTFDocument.new()
	var state := GLTFState.new()
	var err := doc.append_from_file(abs_path, state)
	if err != OK:
		load_warnings.append("glb_load_failed:%s err=%d" % [rel_path, err])
		return null
	var scene: Node = doc.generate_scene(state)
	if scene == null or not (scene is Node3D):
		load_warnings.append("glb_scene_invalid:" + rel_path)
		return null
	return scene as Node3D


func _v3(arr: Array) -> Vector3:
	return Vector3(float(arr[0]), float(arr[1]), float(arr[2]))


func _make_box_body(pos: Vector3, size: Vector3, yaw: float, color: Color, with_mesh: bool) -> StaticBody3D:
	var body := StaticBody3D.new()
	body.position = pos + Vector3(0.0, size.y * 0.5, 0.0)
	body.rotation.y = yaw
	var cs := CollisionShape3D.new()
	var shape := BoxShape3D.new()
	shape.size = size
	cs.shape = shape
	body.add_child(cs)
	if with_mesh:
		var mi := MeshInstance3D.new()
		var bm := BoxMesh.new()
		bm.size = size
		mi.mesh = bm
		var mat := StandardMaterial3D.new()
		mat.albedo_color = color
		mi.material_override = mat
		body.add_child(mi)
	return body


func _build_world() -> void:
	var assets: Dictionary = layout["assets"]
	var scales: Dictionary = layout["asset_scale"]

	# Environment + light + camera
	var env := WorldEnvironment.new()
	var e := Environment.new()
	e.background_mode = Environment.BG_COLOR
	e.background_color = Color(0.10, 0.12, 0.16)
	e.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	e.ambient_light_color = Color(0.75, 0.75, 0.8)
	e.ambient_light_energy = 0.8
	env.environment = e
	add_child(env)
	var sun := DirectionalLight3D.new()
	sun.rotation_degrees = Vector3(-55.0, 35.0, 0.0)
	add_child(sun)
	camera = Camera3D.new()
	camera.current = true
	add_child(camera)

	# Floor (top surface at y == 0)
	var fh: float = FLOOR_HALF
	var floor_body := _make_box_body(Vector3(0.0, -1.0, 0.0), Vector3(fh * 2.0, 1.0, fh * 2.0), 0.0, Color(0.30, 0.28, 0.25), true)
	floor_body.name = "Floor"
	add_child(floor_body)

	# Arches: real GLB + exact collision box from the solved layout
	for a in layout["arches"]:
		var size := _v3(a["size_m"])
		var pos := _v3(a["position_m"])
		var yaw: float = float(a["yaw_rad"])
		var body := _make_box_body(pos, size, yaw, Color.WHITE, false)
		body.name = String(a["id"])
		add_child(body)
		var model := _load_glb(String(assets["arch"]))
		if model != null:
			model.scale = Vector3.ONE * float(scales["arch"])
			model.position = Vector3(0.0, -size.y * 0.5, 0.0)  # GLB origin sits at its base
			body.add_child(model)
			asset_report["arch_loaded"] = int(asset_report["arch_loaded"]) + 1

	# Chests: real GLB, trigger-only (collected by proximity)
	for c in layout["chests"]:
		var cid := String(c["id"])
		var node := Node3D.new()
		node.name = cid
		node.position = _v3(c["position_m"])
		node.rotation.y = float(c["yaw_rad"])
		add_child(node)
		var cm := _load_glb(String(assets["chest"]))
		if cm != null:
			cm.scale = Vector3.ONE * float(scales["chest"])
			node.add_child(cm)
			asset_report["chest_loaded"] = int(asset_report["chest_loaded"]) + 1
		chest_nodes[cid] = node
		chest_pos[cid] = node.position

	# Portal (procedural glowing ring) + spawn pad marker
	portal_pos = _v3(layout["portal"]["position_m"])
	portal_node = Node3D.new()
	portal_node.name = "Portal"
	portal_node.position = portal_pos
	var torus := MeshInstance3D.new()
	var tm := TorusMesh.new()
	tm.inner_radius = 0.7
	tm.outer_radius = 1.0
	torus.mesh = tm
	torus.rotation_degrees = Vector3(90.0, 0.0, 0.0)
	torus.position = Vector3(0.0, 1.2, 0.0)
	var pm := StandardMaterial3D.new()
	pm.albedo_color = Color(0.3, 0.6, 1.0)
	pm.emission_enabled = true
	pm.emission = Color(0.2, 0.5, 1.0)
	torus.material_override = pm
	portal_node.add_child(torus)
	add_child(portal_node)

	spawn_pos = _v3(layout["spawn"]["position_m"])

	# Player: CharacterBody3D + real animated hero GLB
	var height: float = float(layout["player"]["height_m"])
	player = CharacterBody3D.new()
	player.name = "Player"
	var pcs := CollisionShape3D.new()
	var cap := CapsuleShape3D.new()
	cap.radius = PLAYER_RADIUS
	cap.height = height
	pcs.shape = cap
	pcs.position = Vector3(0.0, height * 0.5, 0.0)
	player.add_child(pcs)
	add_child(player)
	var hero := _load_glb(String(assets["hero"]))
	if hero != null:
		model_root = hero
		model_root.scale = Vector3.ONE * float(scales["hero"])
		player.add_child(model_root)
		asset_report["hero_loaded"] = true
		asset_report["hero_mesh_instances"] = model_root.find_children("*", "MeshInstance3D", true, false).size()
		var players := model_root.find_children("*", "AnimationPlayer", true, false)
		if players.size() > 0:
			anim_player = players[0] as AnimationPlayer
			anim_player.callback_mode_process = AnimationMixer.ANIMATION_CALLBACK_MODE_PROCESS_PHYSICS
			var names: Array = []
			for an in anim_player.get_animation_list():
				names.append(String(an))
				var anim := anim_player.get_animation(an)
				anim.loop_mode = Animation.LOOP_LINEAR
			asset_report["hero_animations"] = names


func _set_anim(name: String) -> void:
	if anim_player == null or name == current_anim:
		return
	if anim_player.has_animation(name):
		anim_player.play(name)
		current_anim = name


func _playtest_reset(_seed: int, _config: Dictionary) -> void:
	if player == null:
		return
	player.position = spawn_pos
	player.velocity = Vector3.ZERO
	move_vec = Vector2.ZERO
	want_jump = false
	sim_time = 0.0
	won = false
	done = false
	lost_reason = ""
	step_reward = 0.0
	total_reward = 0.0
	collected.clear()
	for cid in chest_nodes:
		(chest_nodes[cid] as Node3D).visible = true
	current_anim = ""
	_set_anim("idle")


func _playtest_apply_action(action_chunk: Variant) -> void:
	step_reward = 0.0
	move_vec = Vector2.ZERO
	want_jump = false
	if typeof(action_chunk) != TYPE_DICTIONARY:
		return
	var d: Dictionary = action_chunk
	var a := str(d.get("action", "NOOP"))
	match a:
		"MOVE_PX":
			move_vec = Vector2(1.0, 0.0)
		"MOVE_NX":
			move_vec = Vector2(-1.0, 0.0)
		"MOVE_PZ":
			move_vec = Vector2(0.0, 1.0)
		"MOVE_NZ":
			move_vec = Vector2(0.0, -1.0)
		"JUMP":
			want_jump = true
	if d.has("move"):
		var mv: Variant = d["move"]
		if typeof(mv) == TYPE_ARRAY and (mv as Array).size() >= 2:
			var mx := clampf(float(mv[0]), -1.0, 1.0)
			var mz := clampf(float(mv[1]), -1.0, 1.0)
			move_vec = Vector2(mx, mz)
	if bool(d.get("jump", false)):
		want_jump = true


func _horiz_dist(a: Vector3, b: Vector3) -> float:
	return Vector2(a.x - b.x, a.z - b.z).length()


func _physics_process(delta: float) -> void:
	if player == null or done:
		return
	if human_control:
		move_vec = Input.get_vector("ui_left", "ui_right", "ui_up", "ui_down")
		want_jump = Input.is_action_pressed("ui_accept")

	sim_time += delta
	var v := player.velocity
	var m := move_vec
	if m.length() > 1.0:
		m = m.normalized()
	v.x = m.x * PLAYER_SPEED
	v.z = m.y * PLAYER_SPEED
	if want_jump and player.is_on_floor():
		v.y = JUMP_VELOCITY
	v.y -= GRAVITY * delta
	player.velocity = v
	player.move_and_slide()

	var hs := Vector2(player.velocity.x, player.velocity.z)
	if hs.length() > 0.3:
		_set_anim("walk")
		if model_root != null:
			model_root.rotation.y = atan2(player.velocity.x, player.velocity.z)
	else:
		_set_anim("idle")

	# Chest pickups
	for cid in chest_pos:
		if collected.has(cid):
			continue
		var cp: Vector3 = chest_pos[cid]
		if _horiz_dist(player.position, cp) < PICKUP_RADIUS and absf(player.position.y - cp.y) < 1.5:
			collected.append(cid)
			(chest_nodes[cid] as Node3D).visible = false
			step_reward += 1.0
			total_reward += 1.0

	# Win / lose
	if collected.size() >= CHEST_COUNT and _horiz_dist(player.position, portal_pos) < PORTAL_RADIUS:
		won = true
		done = true
		step_reward += 10.0
		total_reward += 10.0
	elif player.position.y < FALL_Y:
		done = true
		lost_reason = "fell"
		step_reward -= 10.0
		total_reward -= 10.0
	elif sim_time >= TIME_LIMIT_S:
		done = true
		lost_reason = "timeout"

	if camera != null:
		camera.position = player.position + Vector3(0.0, 7.0, 6.0)
		camera.look_at(player.position + Vector3(0.0, 0.5, 0.0), Vector3.UP)


func _nearest_chest() -> Dictionary:
	var best := ""
	var best_d := INF
	for cid in chest_pos:
		if collected.has(cid):
			continue
		var d := _horiz_dist(player.position, chest_pos[cid])
		if d < best_d:
			best_d = d
			best = String(cid)
	if best == "":
		return {"id": "", "dx": 0.0, "dz": 0.0, "dist": 0.0}
	var cp: Vector3 = chest_pos[best]
	return {"id": best, "dx": cp.x - player.position.x, "dz": cp.z - player.position.z, "dist": best_d}


func _playtest_get_state() -> Dictionary:
	if player == null:
		return {"ready": false, "legal_actions": [], "warnings": load_warnings}
	var chest_list: Array = []
	for cid in chest_pos:
		var cp: Vector3 = chest_pos[cid]
		chest_list.append({"id": cid, "pos": [cp.x, cp.y, cp.z], "collected": collected.has(cid)})
	var nc := _nearest_chest()
	var remaining := CHEST_COUNT - collected.size()
	var legal: Array = []
	if not done:
		legal = ["NOOP", "MOVE_PX", "MOVE_NX", "MOVE_PZ", "MOVE_NZ", "JUMP", "MOVE_VEC"]
	var progress := (float(collected.size()) + (1.0 if won else 0.0)) / float(CHEST_COUNT + 1)
	return {
		"ready": true,
		"engine": "godot",
		"sim_time": sim_time,
		"player_pos": [player.position.x, player.position.y, player.position.z],
		"player_vel": [player.velocity.x, player.velocity.y, player.velocity.z],
		"grounded": player.is_on_floor(),
		"anim": current_anim,
		"chests_total": CHEST_COUNT,
		"chests_remaining": remaining,
		"collected": collected.duplicate(),
		"chests": chest_list,
		"nearest_chest": nc,
		"portal_pos": [portal_pos.x, portal_pos.y, portal_pos.z],
		"portal_dist": _horiz_dist(player.position, portal_pos),
		"portal_open": remaining <= 0,
		"time_left": maxf(0.0, TIME_LIMIT_S - sim_time),
		"won": won,
		"done": done,
		"truncated": false,
		"lost_reason": lost_reason,
		"reward": step_reward,
		"progress": progress,
		"assets": asset_report,
		"load_warnings": load_warnings,
		"legal_actions": legal,
	}


func _playtest_get_vector() -> Array:
	if player == null:
		return []
	var nc := _nearest_chest()
	return [
		player.position.x, player.position.y, player.position.z,
		player.velocity.x, player.velocity.y, player.velocity.z,
		float(CHEST_COUNT - collected.size()),
		_horiz_dist(player.position, portal_pos),
		maxf(0.0, TIME_LIMIT_S - sim_time),
		float(nc["dx"]), float(nc["dz"]),
		1.0 if player.is_on_floor() else 0.0,
		1.0 if won else 0.0,
	]
