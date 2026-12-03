# SPDX-License-Identifier: GPL-3.0-or-later
"""Operators. Each one is a single undo step and reports what it changed."""

import bpy
import numpy as np
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, StringProperty
from mathutils import Matrix, Vector

from . import collision, decompose, geometry, prefs
from .props import BODY_ITEMS, SHAPE_LABELS

GENERATE_ITEMS = [
    ('AUTO', "Auto", "Try box, sphere, capsule and cylinder and keep the tightest fit", 'AUTO', 0),
    ('BOX', "Box", "Smallest box around the object (it may be rotated)", 'MESH_CUBE', 1),
    ('SPHERE', "Sphere", "Smallest ball around the object", 'MESH_UVSPHERE', 2),
    ('CAPSULE', "Capsule", "Smallest capsule around the object, along its longest direction", 'MESH_CAPSULE', 3),
    ('CYLINDER', "Cylinder", "Smallest cylinder around the object", 'MESH_CYLINDER', 4),
    ('HULL', "Convex hull", "Shrink-wrap the whole object in one dent-free shape. Works on moving objects too",
     'MESH_ICOSPHERE', 5),
    ('DECOMPOSE', "Simple concave", "Several convex pieces that follow the object's dents. "
     "Use for concave things that move, or to keep collision cheap", 'MOD_EXPLODE', 6),
    ('TRIMESH', "Complex concave", "A copy of the object's triangles (optionally simplified). "
     "Exact, but only for things that never move", 'MESH_DATA', 7),
]
GENERATE_LABELS = {i[0]: i[1] for i in GENERATE_ITEMS}


def _report_list(names, limit=3):
    names = list(names)
    if len(names) <= limit:
        return ", ".join(names)
    return "{} and {} more".format(", ".join(names[:limit]), len(names) - limit)


def _ensure_object_mode(context):
    """Leave edit mode (so mesh edits are written back). Returns the mode to restore."""
    mode = context.mode
    if context.active_object is not None and context.active_object.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
        return mode
    return None


def _restore_mode(mode):
    if mode == 'EDIT_MESH':
        try:
            bpy.ops.object.mode_set(mode='EDIT')
        except RuntimeError:
            pass


class _Failed(Exception):
    """Raised after an operator has already reported an error."""


def _poll_shapes_or_bodies(cls, context):
    # Fix buttons in the Check list name a shape that may belong to the selected body.
    if any(collision.is_shape(o) or collision.is_body(o) for o in context.selected_objects):
        return True
    cls.poll_message_set("Select a collision shape")
    return False


def _targets_from(context, target_name, predicate):
    if target_name:
        obj = bpy.data.objects.get(target_name)
        return [obj] if obj is not None and predicate(obj) else []
    return [o for o in context.selected_objects if predicate(o)]


# --------------------------------------------------------------------------
# Generate
# --------------------------------------------------------------------------

class GCT_OT_add_collision(bpy.types.Operator):
    """Add game collision to the selected objects"""
    bl_idname = "gct.add_collision"
    bl_label = "Add Collision"
    bl_options = {'REGISTER', 'UNDO'}

    shape: EnumProperty(name="Shape", items=GENERATE_ITEMS, default='AUTO')
    hull_points: IntProperty(name="Max points per hull", default=32, min=4, max=255,
                             description="Most corners each convex hull may have. Fewer is faster in game")
    max_parts: IntProperty(name="Max pieces", default=16, min=1, max=128,
                           description="Most convex pieces Simple concave may make")
    concavity: FloatProperty(name="Tolerance", default=0.05, min=0.01, max=1.0, step=1, precision=3,
                             description="How big a dent may be ignored, as a fraction of the object's size. "
                                         "Lower follows dents more closely but makes more pieces")
    decimate: FloatProperty(name="Simplify", default=1.0, min=0.01, max=1.0, subtype='FACTOR',
                            description="Fraction of triangles to keep for Complex concave. 1 keeps them all. "
                                        "Adds a Decimate modifier you can change later")
    replace: BoolProperty(name="Replace existing", default=True,
                          description="Delete the object's existing collision first")

    @classmethod
    def description(cls, context, properties):
        return dict((i[0], i[2]) for i in GENERATE_ITEMS).get(properties.shape, cls.__doc__)

    @classmethod
    def poll(cls, context):
        if not any(o.type in collision.GEOMETRY_TYPES and not collision.is_shape(o)
                   for o in context.selected_objects):
            cls.poll_message_set("Select one or more mesh objects first")
            return False
        return True

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.prop(self, "shape")
        if self.shape in ('HULL', 'DECOMPOSE'):
            layout.prop(self, "hull_points")
        if self.shape == 'DECOMPOSE':
            layout.prop(self, "max_parts")
            layout.prop(self, "concavity")
        if self.shape == 'TRIMESH':
            layout.prop(self, "decimate")
        layout.prop(self, "replace")

    def execute(self, context):
        restore = _ensure_object_mode(context)
        try:
            return self._execute(context)
        finally:
            self._precomputed = None
            _restore_mode(restore)

    # ---- Simple concave with CoACD runs on a thread so Blender stays responsive ----

    def invoke(self, context, event):
        if self.shape != 'DECOMPOSE' or prefs.get("decompose_backend", context) == 'BUILTIN' \
                or not decompose.coacd_status()[0]:
            return self.execute(context)
        restore = _ensure_object_mode(context)
        depsgraph = context.evaluated_depsgraph_get()
        jobs = []
        for owner in context.selected_objects:
            if owner.type in collision.GEOMETRY_TYPES and not collision.is_shape(owner):
                pts, tris = collision.points_in_frame(owner, collision.body_frame(owner), depsgraph)
                if len(pts):
                    jobs.append((owner.name, pts, tris))
        _restore_mode(restore)
        if not jobs:
            return self.execute(context)  # reports the usual "select a mesh" message
        self._results, self._error = {}, None
        settings = (self.max_parts, self.concavity, self.hull_points)

        def work():
            try:
                for name, pts, tris in jobs:
                    self._results[name] = decompose.decompose(pts, tris, *settings, backend='COACD')
            except Exception as exc:  # reported from modal()
                self._error = exc

        import threading
        self._thread = threading.Thread(target=work, name="gct_coacd", daemon=True)
        self._thread.start()
        wm = context.window_manager
        self._timer = wm.event_timer_add(0.2, window=context.window)
        wm.modal_handler_add(self)
        context.workspace.status_text_set(
            "Simple concave: CoACD is splitting {} object{}. This can take a minute. Esc stops waiting.".format(
                len(jobs), "" if len(jobs) == 1 else "s"))
        return {'RUNNING_MODAL'}

    def _stop_waiting(self, context):
        context.window_manager.event_timer_remove(self._timer)
        context.workspace.status_text_set(None)

    def modal(self, context, event):
        if event.type == 'ESC':
            self._stop_waiting(context)
            self.report({'WARNING'}, "Stopped waiting for Simple concave; nothing was changed")
            return {'CANCELLED'}
        if event.type != 'TIMER' or self._thread.is_alive():
            return {'PASS_THROUGH'}
        self._stop_waiting(context)
        if self._error is not None:
            self.report({'ERROR'}, "Simple concave failed: {}".format(self._error))
            return {'CANCELLED'}
        self._precomputed = self._results
        return self.execute(context)

    def _execute(self, context):
        targets = [o for o in context.selected_objects
                   if o.type in collision.GEOMETRY_TYPES and not collision.is_shape(o)]
        if not targets:
            self.report({'ERROR'}, "Select one or more mesh objects first")
            return {'CANCELLED'}
        depsgraph = context.evaluated_depsgraph_get()
        made, notes = [], []
        backend_used = set()
        wm = context.window_manager
        wm.progress_begin(0, len(targets))
        try:
            for step, owner in enumerate(targets):
                wm.progress_update(step)
                self._one(context, owner, depsgraph, made, notes, backend_used)
        except _Failed:
            return {'CANCELLED'}
        finally:
            wm.progress_end()
        if not made:
            self.report({'WARNING'}, "No collision added. " + "; ".join(notes))
            return {'CANCELLED'}
        msg = "Added {} collision shape{} to {}".format(len(made), "" if len(made) == 1 else "s",
                                                        _report_list(o.name for o in targets))
        if notes:
            msg += ". " + "; ".join(notes)
        if 'BUILTIN' in backend_used:
            msg += " (used the built-in splitter: CoACD isn't available here)"
        self.report({'INFO'}, msg)
        return {'FINISHED'}

    def _one(self, context, owner, depsgraph, made, notes, backend_used):
        """Generate collision for one object. Raises _Failed after reporting an error."""
        frame = collision.body_frame(owner)
        pts, tris = collision.points_in_frame(owner, frame, depsgraph)
        if len(pts) == 0:
            notes.append("{} has no geometry".format(owner.name))
            return
        if self.replace:
            collision.remove_shapes(owner)
        try:
            result, note = self._generate(context, owner, frame, pts, tris, depsgraph)
        except Exception as exc:
            self.report({'ERROR'}, "{}: {}".format(owner.name, exc))
            raise _Failed() from exc
        made.extend(result)
        if note:
            notes.append(note)
        if self.shape == 'DECOMPOSE':
            backend_used.add(self._backend)

    def _generate(self, context, owner, frame, pts, tris, depsgraph):
        mt = collision.min_thickness_for(pts)
        kind = self.shape
        if kind == 'AUTO' or kind in geometry.PRIMITIVES:
            if kind == 'AUTO':
                fit, _ = geometry.fit_auto(pts, mt)
            else:
                fit = geometry.fit_primitive(pts, kind, mt)
            verts, faces = geometry.primitive_mesh(fit.kind, fit.params)
            obj = collision.create_shape(context, owner, fit.kind, verts, faces, frame @ fit.matrix())
            note = None
            hull = geometry.convex_hull(pts)
            if hull is not None and fit.volume > 0:
                fill = min(1.0, hull.volume / fit.volume)
                note = "{}: {} fills {:.0%}".format(owner.name, SHAPE_LABELS[fit.kind].lower(), fill)
            return [obj], note
        if kind == 'HULL':
            hull, added = geometry.reduce_hull(pts, self.hull_points, mt)
            obj = self._hull_object(context, owner, frame, hull, None)
            note = "{} was flat, so its hull got {:.3g} m of thickness".format(owner.name, added) if added else None
            return [obj], note
        if kind == 'DECOMPOSE':
            precomputed = getattr(self, "_precomputed", None) or {}
            if owner.name in precomputed:
                pieces, self._backend = precomputed[owner.name]
            else:
                pieces, self._backend = decompose.decompose(pts, tris, self.max_parts, self.concavity,
                                                            self.hull_points, prefs.get("decompose_backend", context))
            made = []
            for i, piece in enumerate(pieces, start=1):
                hull, _ = geometry.reduce_hull(piece, self.hull_points, mt)
                if hull is not None:
                    made.append(self._hull_object(context, owner, frame, hull, i if len(pieces) > 1 else None))
            return made, "{} split into {} piece{}".format(owner.name, len(made), "" if len(made) == 1 else "s")
        if kind == 'TRIMESH':
            verts, polys = collision.evaluated_geometry(owner, depsgraph, polygons=True)
            to_frame = frame.inverted_safe() @ owner.matrix_world
            verts = collision.transform_points(to_frame, verts)
            if not polys:
                raise ValueError("it has no faces to copy")
            obj = collision.create_shape(context, owner, 'TRIMESH', verts, polys, frame.copy())
            if self.decimate < 1.0:
                mod = obj.modifiers.new("Simplify", 'DECIMATE')
                mod.ratio = self.decimate
            return [obj], None
        raise ValueError(kind)

    @staticmethod
    def _hull_object(context, owner, frame, hull, index):
        centre = (hull.verts.min(axis=0) + hull.verts.max(axis=0)) * 0.5
        return collision.create_shape(context, owner, 'CONVEX', hull.verts - centre, hull.faces,
                                      frame @ Matrix.Translation(Vector(centre.tolist())),
                                      name=collision.shape_name(owner, 'CONVEX', index))


# --------------------------------------------------------------------------
# Edit
# --------------------------------------------------------------------------

class GCT_OT_rehull(bpy.types.Operator):
    """Turn the selected collision back into a clean convex hull after editing it"""
    bl_idname = "gct.rehull"
    bl_label = "Re-hull"
    bl_options = {'REGISTER', 'UNDO'}

    hull_points: IntProperty(name="Max points", default=32, min=4, max=255,
                             description="Most corners the hull may have")
    target: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return _poll_shapes_or_bodies(cls, context)

    def invoke(self, context, event):
        if not self.properties.is_property_set("hull_points"):
            self.hull_points = context.window_manager.gct_hull_points
        return self.execute(context)

    def execute(self, context):
        restore = _ensure_object_mode(context)
        try:
            shapes = _targets_from(context, self.target, collision.is_shape)
            done = []
            for obj in shapes:
                verts = np.array([v.co[:] for v in obj.data.vertices], dtype=np.float64)
                if len(verts) == 0:
                    continue
                hull, _ = geometry.reduce_hull(verts, self.hull_points, collision.min_thickness_for(verts))
                if hull is None:
                    continue
                if obj.data.users > 1:
                    obj.data = obj.data.copy()
                collision.set_mesh(obj, hull.verts, hull.faces)
                obj.game_collision.shape = 'CONVEX'
                done.append(obj.name)
            if not done:
                self.report({'WARNING'}, "Nothing to re-hull: select a collision shape")
                return {'CANCELLED'}
            self.report({'INFO'}, "Re-hulled {} (max {} points)".format(_report_list(done), self.hull_points))
            return {'FINISHED'}
        finally:
            _restore_mode(restore)


class GCT_OT_apply_scale(bpy.types.Operator):
    """Bake the selected collision shapes' scale into their size, so what you see is exactly what Godot gets"""
    bl_idname = "gct.apply_scale"
    bl_label = "Apply Scale"
    bl_options = {'REGISTER', 'UNDO'}

    target: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return _poll_shapes_or_bodies(cls, context)

    def execute(self, context):
        restore = _ensure_object_mode(context)
        try:
            depsgraph = context.evaluated_depsgraph_get()
            done = []
            for obj in _targets_from(context, self.target, collision.is_shape):
                if obj.data.users > 1:
                    obj.data = obj.data.copy()
                kind = collision.shape_kind(obj)
                loc, rot, scale = obj.matrix_world.decompose()
                world_rot = Matrix.LocRotScale(loc, rot, None)
                info = collision.read_shape(obj, world_rot, depsgraph)
                if kind in geometry.PRIMITIVES:
                    verts, faces = geometry.primitive_mesh(kind, info.params)
                    collision.set_mesh(obj, verts, faces)
                    obj.matrix_world = world_rot @ Matrix.LocRotScale(info.translation, info.rotation, None)
                else:
                    mesh = obj.data
                    mesh.transform(Matrix.Diagonal(scale).to_4x4())
                    if scale.x * scale.y * scale.z < 0:
                        mesh.flip_normals()
                    mesh.update()
                    obj.matrix_world = world_rot
                done.append(obj.name)
            if not done:
                return {'CANCELLED'}
            self.report({'INFO'}, "Applied scale to {}".format(_report_list(done)))
            return {'FINISHED'}
        finally:
            _restore_mode(restore)


class GCT_OT_mark_as_collision(bpy.types.Operator):
    """Use your own meshes as collision. Select them, then select the object they belong to last (active).
With only one object selected, it keeps its current parent"""
    bl_idname = "gct.mark_as_collision"
    bl_label = "Use as Collision"
    bl_options = {'REGISTER', 'UNDO'}

    shape: EnumProperty(name="Shape", items=[i for i in GENERATE_ITEMS if i[0] not in ('AUTO', 'DECOMPOSE')],
                        default='HULL')
    fit: BoolProperty(name="Fit the shape", default=True,
                      description="Replace the mesh with the chosen shape fitted around it "
                                  "(a convex hull, or the smallest box/sphere/...). Off keeps your mesh as it is")
    hull_points: IntProperty(name="Max points", default=32, min=4, max=255)

    @classmethod
    def poll(cls, context):
        if not any(o.type == 'MESH' for o in context.selected_objects):
            cls.poll_message_set("Select the mesh you want to use as collision")
            return False
        return True

    def invoke(self, context, event):
        if not self.properties.is_property_set("hull_points"):
            self.hull_points = context.window_manager.gct_hull_points
        return context.window_manager.invoke_props_dialog(self, confirm_text="Use as Collision")

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.prop(self, "shape")
        layout.prop(self, "fit")
        if self.shape == 'HULL' and self.fit:
            layout.prop(self, "hull_points")

    def execute(self, context):
        restore = _ensure_object_mode(context)
        try:
            return self._execute(context)
        finally:
            _restore_mode(restore)

    def _execute(self, context):
        active = context.active_object
        marks = [o for o in context.selected_objects if o is not active and o.type == 'MESH']
        owner = active if marks else None
        if not marks:
            marks = [active] if active is not None and active.type == 'MESH' else []
        if owner is not None and collision.owner_problem(owner):
            self.report({'ERROR'}, "{} can't own collision: it {}".format(owner.name, collision.owner_problem(owner)))
            return {'CANCELLED'}
        kind = 'CONVEX' if self.shape == 'HULL' else self.shape
        depsgraph = context.evaluated_depsgraph_get()
        for obj in marks:
            world = obj.matrix_world.copy()
            if owner is not None:
                obj.parent = owner
                obj.matrix_parent_inverse = owner.matrix_world.inverted_safe()
                obj.matrix_world = world
            if obj.data.users > 1:
                obj.data = obj.data.copy()
            if self.fit:
                frame = collision.body_frame(obj)
                pts, _ = collision.points_in_frame(obj, frame, depsgraph)
                if len(pts):
                    mt = collision.min_thickness_for(pts)
                    if kind == 'CONVEX':
                        hull, _ = geometry.reduce_hull(pts, self.hull_points, mt)
                        obj.modifiers.clear()
                        collision.set_mesh(obj, hull.verts, hull.faces)
                        obj.matrix_world = frame
                    elif kind in geometry.PRIMITIVES:
                        fit = geometry.fit_primitive(pts, kind, mt)
                        obj.modifiers.clear()
                        collision.set_mesh(obj, *geometry.primitive_mesh(kind, fit.params))
                        obj.matrix_world = frame @ fit.matrix()
            obj.game_collision.role = 'SHAPE'
            obj.game_collision.shape = kind
            collision.style_shape(obj)
            if prefs.get("use_collection", context):
                coll = collision.ensure_collection(context, owner)
                if coll not in obj.users_collection:
                    coll.objects.link(obj)
                for c in list(obj.users_collection):
                    if c is not coll:
                        c.objects.unlink(obj)
        where = " for {}".format(owner.name) if owner else ""
        self.report({'INFO'}, "{} now {} {} collision{}".format(
            _report_list(o.name for o in marks), "is" if len(marks) == 1 else "are",
            SHAPE_LABELS[kind].lower(), where))
        return {'FINISHED'}


class GCT_OT_add_volume(bpy.types.Operator):
    """Add an invisible box at the 3D cursor: a trigger area or an invisible wall"""
    bl_idname = "gct.add_volume"
    bl_label = "Add Collision Volume"
    bl_options = {'REGISTER', 'UNDO'}

    body_type: EnumProperty(name="Body type", items=BODY_ITEMS, default='TRIGGER')
    size: FloatProperty(name="Size", default=2.0, min=0.001, unit='LENGTH')

    @classmethod
    def description(cls, context, properties):
        if properties.body_type == 'TRIGGER':
            return "Add a trigger area at the 3D cursor (an Area3D in Godot): notices when things enter it"
        if properties.body_type == 'STATIC':
            return "Add an invisible wall at the 3D cursor: blocks things but isn't drawn"
        return cls.__doc__

    def execute(self, context):
        if context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        name = "Trigger" if self.body_type == 'TRIGGER' else "Volume"
        empty = bpy.data.objects.new(name, None)
        empty.empty_display_type = 'PLAIN_AXES'
        empty.empty_display_size = self.size * 0.25
        context.collection.objects.link(empty)
        empty.location = context.scene.cursor.location
        empty.game_collision.body_type = self.body_type
        context.view_layer.update()
        verts, faces = geometry.box_mesh((self.size,) * 3)
        collision.create_shape(context, empty, 'BOX', verts, faces, empty.matrix_world.copy())
        for o in context.selected_objects:
            o.select_set(False)
        empty.select_set(True)
        context.view_layer.objects.active = empty
        self.report({'INFO'}, "Added {} ({}). Scale or move its box to fit".format(
            empty.name, dict((i[0], i[1]) for i in BODY_ITEMS)[self.body_type].lower()))
        return {'FINISHED'}


class GCT_OT_remove_collision(bpy.types.Operator):
    """Delete the collision of the selected objects (or the selected collision shapes themselves)"""
    bl_idname = "gct.remove_collision"
    bl_label = "Remove Collision"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        if not context.selected_objects:
            cls.poll_message_set("Select objects with collision")
            return False
        return True

    def execute(self, context):
        restore = _ensure_object_mode(context)
        try:
            count = 0
            for obj in list(context.selected_objects):
                if obj.name not in bpy.data.objects:
                    continue  # already removed with its owner
                if collision.is_shape(obj):
                    mesh = obj.data
                    bpy.data.objects.remove(obj, do_unlink=True)
                    if mesh is not None and mesh.users == 0:
                        bpy.data.meshes.remove(mesh)
                    count += 1
                else:
                    count += collision.remove_shapes(obj)
            if not count:
                self.report({'WARNING'}, "The selection has no collision")
                return {'CANCELLED'}
            self.report({'INFO'}, "Removed {} collision shape{}".format(count, "" if count == 1 else "s"))
            return {'FINISHED'}
        finally:
            if restore and context.active_object is not None:
                _restore_mode(restore)


class GCT_OT_toggle_visibility(bpy.types.Operator):
    """Hide or show every collision shape in the scene. Hidden collision still exports"""
    bl_idname = "gct.toggle_visibility"
    bl_label = "Show/Hide Collision"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        shapes = [o for o in context.view_layer.objects if collision.is_shape(o)]
        if not shapes:
            self.report({'INFO'}, "This scene has no collision shapes")
            return {'CANCELLED'}
        hide = any(not o.hide_get() for o in shapes)
        for o in shapes:
            o.hide_set(hide)
        self.report({'INFO'}, "{} {} collision shape{}".format("Hid" if hide else "Showed", len(shapes),
                                                               "" if len(shapes) == 1 else "s"))
        return {'FINISHED'}


class GCT_OT_select(bpy.types.Operator):
    """Select related collision objects"""
    bl_idname = "gct.select"
    bl_label = "Select"
    bl_options = {'REGISTER', 'UNDO'}

    what: EnumProperty(items=[('BODY', "Body", "Select the object this collision belongs to"),
                              ('SHAPES', "Shapes", "Select the collision shapes of the selected objects"),
                              ('ONE', "Object", "Select one object by name")])
    name: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def description(cls, context, properties):
        return {'BODY': "Select the object this collision belongs to",
                'SHAPES': "Select the collision shapes of the selected objects",
                'ONE': "Select this object"}[properties.what]

    def execute(self, context):
        if self.what == 'ONE':
            new = [bpy.data.objects.get(self.name)]
        elif self.what == 'BODY':
            new = [collision.owner_of(o) for o in context.selected_objects if collision.is_shape(o)]
        else:
            new = [s for o in context.selected_objects if not collision.is_shape(o) for s in collision.shapes_of(o)]
        new = [o for o in new if o is not None and o.name in context.view_layer.objects]
        if not new:
            return {'CANCELLED'}
        for o in context.selected_objects:
            o.select_set(False)
        for o in new:
            o.hide_set(False)
            o.select_set(True)
        context.view_layer.objects.active = new[0]
        return {'FINISHED'}


class GCT_OT_check_coacd(bpy.types.Operator):
    """Check whether the CoACD decomposition library works on this computer"""
    bl_idname = "gct.check_coacd"
    bl_label = "Check CoACD"

    def execute(self, context):
        ok, msg = decompose.coacd_status()
        self.report({'INFO'} if ok else {'WARNING'}, msg + ("" if ok else ". Simple concave will use the "
                                                                         "built-in splitter instead."))
        return {'FINISHED'}


classes = (
    GCT_OT_add_collision,
    GCT_OT_rehull,
    GCT_OT_apply_scale,
    GCT_OT_mark_as_collision,
    GCT_OT_add_volume,
    GCT_OT_remove_collision,
    GCT_OT_toggle_visibility,
    GCT_OT_select,
    GCT_OT_check_coacd,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
