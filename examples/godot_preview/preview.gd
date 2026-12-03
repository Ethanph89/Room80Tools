extends Node3D
## Room 80 export preview.
## Shows every .glb / .gltf in res://drop_glb_here/ side by side, each labelled with its file name.
##
## Mouse drag: orbit   Wheel: zoom   Space: turntable   C: show/hide collision shapes   R: reload files
## Run with  -- --screenshot=<path>  to save one frame and quit (used for automated checks).

const DROP_DIR := "res://drop_glb_here/"

var _pivot: Node3D
var _camera: Camera3D
var _yaw := deg_to_rad(-35.0)
var _pitch := deg_to_rad(-18.0)
var _distance := 4.0
var _spin := false
var _dragging := false
var _loaded: Array[Node] = []
var _help: Label


func _ready() -> void:
	_build_stage()
	_load_models()
	var shot := ""
	for arg in OS.get_cmdline_user_args():
		if arg.begins_with("--screenshot="):
			shot = arg.trim_prefix("--screenshot=")
		elif arg == "--collision":
			get_tree().debug_collisions_hint = true
			_load_models()
	if shot != "":
		_help.visible = false
		for i in 45:
			await get_tree().process_frame
		get_viewport().get_texture().get_image().save_png(shot)
		get_tree().quit()


func _build_stage() -> void:
	var sky_material := ProceduralSkyMaterial.new()
	sky_material.sky_top_color = Color(0.36, 0.48, 0.66)
	sky_material.sky_horizon_color = Color(0.68, 0.7, 0.72)
	sky_material.ground_horizon_color = Color(0.68, 0.7, 0.72)
	var sky := Sky.new()
	sky.sky_material = sky_material
	var env := Environment.new()
	env.background_mode = Environment.BG_SKY
	env.sky = sky
	env.ambient_light_source = Environment.AMBIENT_SOURCE_SKY
	env.reflected_light_source = Environment.REFLECTION_SOURCE_SKY
	env.tonemap_mode = Environment.TONE_MAPPER_AGX  # Blender's default view transform is AgX too
	env.glow_enabled = true
	env.ssao_enabled = true
	var world := WorldEnvironment.new()
	world.environment = env
	add_child(world)

	var sun := DirectionalLight3D.new()
	sun.rotation_degrees = Vector3(-50, -35, 0)
	sun.light_energy = 1.4
	sun.shadow_enabled = true
	add_child(sun)

	var floor_mesh := PlaneMesh.new()
	floor_mesh.size = Vector2(40, 40)
	var floor_material := StandardMaterial3D.new()
	floor_material.albedo_color = Color(0.32, 0.32, 0.33)
	floor_material.roughness = 0.9
	floor_mesh.material = floor_material
	var ground := MeshInstance3D.new()
	ground.mesh = floor_mesh
	add_child(ground)

	_pivot = Node3D.new()
	add_child(_pivot)
	_camera = Camera3D.new()
	_camera.fov = 40
	_pivot.add_child(_camera)

	_help = Label.new()
	_help.text = "Drag: orbit   Wheel: zoom   Space: turntable   C: collision shapes   R: reload"
	_help.position = Vector2(12, 10)
	var layer := CanvasLayer.new()
	layer.add_child(_help)
	add_child(layer)
	_update_camera()


func _load_models() -> void:
	for node in _loaded:
		node.queue_free()
	_loaded.clear()
	var dir := DirAccess.open(DROP_DIR)
	if dir == null:
		return
	var files: Array[String] = []
	for f in dir.get_files():
		if f.get_extension().to_lower() in ["glb", "gltf"]:
			files.append(f)
	files.sort()
	var x := 0.0
	var widest := 1.0
	var tallest := 0.5
	var placed: Array[Node3D] = []
	for f in files:
		var scene := load(DROP_DIR + f) as PackedScene
		if scene == null:
			push_warning("Couldn't load %s (is it imported?)" % f)
			continue
		var model := scene.instantiate() as Node3D
		add_child(model)
		var box := _bounds(model)
		model.position = Vector3(x - box.position.x, -box.position.y, -box.get_center().z)
		var label := Label3D.new()
		label.text = f.get_basename()
		label.billboard = BaseMaterial3D.BILLBOARD_ENABLED
		label.font_size = 48
		label.pixel_size = 0.004
		label.position = Vector3(x + box.size.x * 0.5, box.size.y + 0.25, 0)
		add_child(label)
		_loaded.append(model)
		_loaded.append(label)
		placed.append(model)
		x += box.size.x + max(0.6, box.size.x * 0.4)
		widest = max(widest, x)
		tallest = max(tallest, box.size.y)
	var width: float = max(x - max(0.6, 0.0), 1.0)
	_pivot.position = Vector3(width * 0.5, tallest * 0.45, 0)
	_distance = max(width, tallest * 2.0) * 1.35 + 1.0
	_update_camera()


func _bounds(root: Node) -> AABB:
	var result := AABB()
	var first := true
	for node in root.find_children("*", "VisualInstance3D", true, false):
		var vi := node as VisualInstance3D
		var box: AABB = vi.global_transform * vi.get_aabb()
		if first:
			result = box
			first = false
		else:
			result = result.merge(box)
	return result


func _update_camera() -> void:
	_pivot.rotation = Vector3(_pitch, _yaw, 0)
	_camera.position = Vector3(0, 0, _distance)


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		if event.button_index == MOUSE_BUTTON_LEFT:
			_dragging = event.pressed
		elif event.button_index == MOUSE_BUTTON_WHEEL_UP:
			_distance = max(0.5, _distance * 0.9)
		elif event.button_index == MOUSE_BUTTON_WHEEL_DOWN:
			_distance *= 1.1
		_update_camera()
	elif event is InputEventMouseMotion and _dragging:
		_yaw -= event.relative.x * 0.008
		_pitch = clamp(_pitch - event.relative.y * 0.008, -1.4, 1.2)
		_update_camera()
	elif event is InputEventKey and event.pressed and not event.echo:
		match event.keycode:
			KEY_SPACE:
				_spin = not _spin
			KEY_C:
				get_tree().debug_collisions_hint = not get_tree().debug_collisions_hint
				_load_models()
			KEY_R:
				_load_models()


func _process(delta: float) -> void:
	if _spin:
		_yaw += delta * 0.5
		_update_camera()
