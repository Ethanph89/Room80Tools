"""Operators. Every operator that changes the user's data is a single undo step and reports what it changed."""

import math
import os
from contextlib import contextmanager

import bmesh
import bpy
import numpy as np
from bpy.props import EnumProperty, FloatProperty, IntProperty
from bpy.types import Operator

from . import props, session, texturing
from .core import analysis, meshdata, uvmetrics, uvops

STEP_OVERLAY = {
    "ANALYSE": "SEAMS",
    "SEAMS": "SEAMS",
    "UNWRAP": "SEAMS",
    "QUALITY": "STRETCH",
    "ORIENT": "CHECKER",
    "DENSITY": "CHECKER",
    "PACK": "CHECKER",
    "FINAL": "CHECKER",
}
UV_STEPS = {"QUALITY", "ORIENT", "DENSITY", "PACK", "FINAL"}
MAX_GRID_ISLANDS = 300


# ------------------------------------------------------------------------------------------------- helpers
def usable(obj):
    if obj is None or obj.type != "MESH":
        return False
    if obj.library is not None or obj.data.library is not None:
        return False
    try:
        return obj.visible_get()
    except RuntimeError:
        return False


@contextmanager
def working_mode(context, objects, mode):
    """Put exactly ``objects`` (the first one active) into ``mode`` and restore selection and mode afterwards."""
    view_layer = context.view_layer
    prev_active = view_layer.objects.active
    prev_mode = prev_active.mode if prev_active is not None else "OBJECT"
    prev_selected = [o for o in view_layer.objects if o.select_get()]
    if prev_active is not None and prev_active.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    for o in prev_selected:
        o.select_set(False)
    for o in objects:
        o.select_set(True)
    view_layer.objects.active = objects[0]
    if mode != "OBJECT":
        bpy.ops.object.mode_set(mode=mode)
    try:
        yield
    finally:
        active = view_layer.objects.active
        if active is not None and active.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        for o in objects:
            o.select_set(False)
        for o in prev_selected:
            try:
                o.select_set(True)
            except (ReferenceError, RuntimeError):
                pass
        view_layer.objects.active = prev_active
        if prev_active is not None and prev_mode != "OBJECT":
            try:
                bpy.ops.object.mode_set(mode=prev_mode)
            except RuntimeError:
                pass


@contextmanager
def all_faces_selected(context):
    """In Edit Mode: select every face and turn on UV sync selection so UV tools see the whole mesh."""
    ts = context.scene.tool_settings
    prev_sync = ts.use_uv_select_sync
    ts.use_uv_select_sync = True
    bpy.ops.mesh.select_all(action="SELECT")
    try:
        yield
    finally:
        ts.use_uv_select_sync = prev_sync


def write_uv(obj, uv, index=0):
    """Write UVs back to a mesh (Object Mode only)."""
    layer = obj.data.uv_layers[index]
    layer.data.foreach_set("uv", np.asarray(uv, np.float32).ravel())
    obj.data.update()


def other_meshes(context, obj):
    seen = {obj.data}
    out = []
    for o in context.selected_objects:
        if o is obj or not usable(o) or o.data in seen:
            continue
        seen.add(o.data)
        out.append(o)
    return out


def go_to(context, step, message="", icon="CHECKMARK"):
    st = session.state(context)
    st.step = step
    st.message = message
    st.message_icon = icon
    st.overlay = STEP_OVERLAY[step]


def ensure_fresh(context, obj):
    """Re-analyse if the mesh changed shape since the guide last looked at it."""
    if obj.mode == "EDIT":
        obj.update_from_editmode()
    if not session.cache_valid(obj):
        session.analyse(context, obj)
        return False
    return True


class TargetOperator(Operator):
    """Base for operators that work on the guided object."""

    @classmethod
    def poll(cls, context):
        obj = session.target(context)
        if obj is None:
            cls.poll_message_set("Start the guide on a mesh object first")
            return False
        if not usable(obj):
            cls.poll_message_set("The guided object is hidden or linked from another file")
            return False
        return True


# ------------------------------------------------------------------------------------------------ navigation
class UVG_OT_start(Operator):
    bl_idname = "uvguide.start"
    bl_label = "Start the Guide"
    bl_description = "Start the step-by-step UV guide on the active mesh object. Nothing is changed until you " \
                     "press a button that says so"
    bl_options = {"REGISTER"}

    @classmethod
    def poll(cls, context):
        if not usable(context.active_object):
            cls.poll_message_set("Select a visible mesh object first")
            return False
        return True

    def execute(self, context):
        obj = context.active_object
        st = session.state(context)
        session.clear()
        st.reset()
        p = session.prefs(context)
        if p is not None:
            st.texture_size = p.texture_size
            st.density = p.density
            st.hidden_sides = set(p.hidden_sides)
            st.make_texture = p.make_texture
            st.texture_kind = p.texture_kind
            st.make_material = p.make_material
        st.target = obj.name
        session.analyse(context, obj)
        go_to(context, "ANALYSE")
        return {"FINISHED"}


class UVG_OT_stop(Operator):
    bl_idname = "uvguide.stop"
    bl_label = "Stop the Guide"
    bl_description = "Close the guide and hide its viewport preview. Your mesh keeps every change you applied"
    bl_options = {"REGISTER"}

    def execute(self, context):
        session.clear()
        st = session.state(context)
        st.reset()
        st.overlay = "OFF"
        return {"FINISHED"}


class UVG_OT_analyse(TargetOperator):
    bl_idname = "uvguide.analyse"
    bl_label = "Look Again"
    bl_description = "Look at the mesh again, for example after you edited it. Your choices are kept"
    bl_options = {"REGISTER"}

    def execute(self, context):
        obj = session.target(context)
        session.analyse(context, obj)
        session.state(context).message = ""
        return {"FINISHED"}


class UVG_OT_goto(TargetOperator):
    bl_idname = "uvguide.goto"
    bl_label = "Go to Step"
    bl_description = "Go to this step of the guide. You can always come back"
    bl_options = {"REGISTER"}

    step: EnumProperty(items=props.STEPS)

    @classmethod
    def description(cls, context, properties):
        return dict((s[0], s[2]) for s in props.STEPS).get(properties.step, cls.bl_description)

    def execute(self, context):
        obj = session.target(context)
        st = session.state(context)
        ensure_fresh(context, obj)
        # "Look" steps have no action of their own: moving on from them counts as done.
        if st.step_index() < st.step_index(self.step) and (st.step == "ANALYSE" or
                                                           (st.step == "QUALITY" and st.has_report)):
            st.done |= 1 << st.step_index()
        go_to(context, self.step, "")
        if self.step == "UNWRAP":
            session.update_mesh_status(context, obj)
        if self.step in UV_STEPS and obj.data.uv_layers:
            session.refresh_report(context, obj)
        if self.step == "FINAL":
            run_final_check(context, obj)
        st.finished = False
        return {"FINISHED"}


# --------------------------------------------------------------------------------------------- step 1: look
class UVG_OT_apply_scale(TargetOperator):
    bl_idname = "uvguide.apply_scale"
    bl_label = "Apply Scale"
    bl_description = "Bake the object's scale into the mesh so unwrapping sees its real proportions " \
                     "(Object > Apply > Scale)"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = session.target(context)
        if obj.data.users > 1:
            self.report({"ERROR"}, "This mesh is shared with other objects, so its scale can't be applied. "
                                   "Use Object > Relations > Make Single User first")
            return {"CANCELLED"}
        with working_mode(context, [obj], "OBJECT"):
            bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        session.analyse(context, obj)
        self.report({"INFO"}, f"Applied the scale of '{obj.name}'")
        return {"FINISHED"}


class UVG_OT_smooth_by_angle(TargetOperator):
    bl_idname = "uvguide.smooth_by_angle"
    bl_label = "Smooth by Angle"
    bl_description = "Shade the mesh smooth, keeping only edges sharper than the angle hard " \
                     "(Object > Shade Auto Smooth without a modifier)"
    bl_options = {"REGISTER", "UNDO"}

    angle: FloatProperty(name="Angle", subtype="ANGLE", default=math.radians(30), min=0.0, max=math.pi)

    def execute(self, context):
        obj = session.target(context)
        with working_mode(context, [obj], "OBJECT"):
            bpy.ops.object.shade_smooth_by_angle(angle=self.angle, keep_sharp_edges=True)
        session.analyse(context, obj)
        self.report({"INFO"}, f"Shaded '{obj.name}' smooth; edges sharper than "
                              f"{math.degrees(self.angle):.0f}° stay hard")
        return {"FINISHED"}


# -------------------------------------------------------------------------------------------- step 2: seams
class UVG_OT_apply_seams(TargetOperator):
    bl_idname = "uvguide.apply_seams"
    bl_label = "Apply Seams"
    bl_description = "Mark the ticked seam groups on the mesh in one undoable step. Seams you added by hand " \
                     "since the guide looked at the mesh are kept"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = session.target(context)
        if not ensure_fresh(context, obj):
            self.report({"WARNING"}, "The mesh changed since the guide looked at it, so the suggestions were "
                                     "refreshed. Check them, then apply again")
            return {"CANCELLED"}
        cache = session.cache()
        mask = session.final_seams()
        planner = cache["planner"]
        me = obj.data
        with working_mode(context, [obj], "OBJECT"):
            before = np.empty(len(me.edges), bool)
            me.edges.foreach_get("use_seam", before)
            known = planner.groups["existing"].mask | cache.get("applied", np.zeros(len(me.edges), bool))
            by_hand = before & ~known
            final = mask | by_hand
            me.edges.foreach_set("use_seam", final)
            me.update()
        cache["applied"] = final.copy()
        added = int((final & ~before).sum())
        removed = int((before & ~final).sum())
        session.update_mesh_status(context, obj)
        st = session.state(context)
        st.mark_done("SEAMS")
        text = f"Marked {int(final.sum())} seams"
        if by_hand.any():
            text += f" (kept {int(by_hand.sum())} of yours)"
        self.report({"INFO"}, f"{text}: {added} new, {removed} removed")
        go_to(context, "UNWRAP", text)
        return {"FINISHED"}


class UVG_OT_clear_seams(TargetOperator):
    bl_idname = "uvguide.clear_seams"
    bl_label = "Clear All Seams"
    bl_description = "Remove every seam from the mesh now, to start from scratch (undoable)"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = session.target(context)
        me = obj.data
        with working_mode(context, [obj], "OBJECT"):
            n = sum(1 for e in me.edges if e.use_seam)
            me.edges.foreach_set("use_seam", np.zeros(len(me.edges), bool))
            me.update()
        session.cache().pop("applied", None)
        session.analyse(context, obj)
        self.report({"INFO"}, f"Removed {n} seams")
        session.state(context).message = f"Removed {n} seams"
        return {"FINISHED"}


# ------------------------------------------------------------------------------------------- step 3: unwrap
METHOD_ITEMS = [("RECOMMENDED", "Recommended", "")] + [(k, v[0], v[1]) for k, v in analysis.UNWRAP_METHODS.items()]


class UVG_OT_unwrap(TargetOperator):
    bl_idname = "uvguide.unwrap"
    bl_label = "Unwrap"
    bl_description = "Flatten the mesh into UV pieces along its seams (UV > Unwrap) in one undoable step"
    bl_options = {"REGISTER", "UNDO"}

    method: EnumProperty(items=METHOD_ITEMS, default="RECOMMENDED")

    def execute(self, context):
        obj = session.target(context)
        st = session.state(context)
        method = self.method
        if method == "RECOMMENDED":
            method = st.unwrap_method if st.unwrap_method != "RECOMMENDED" else st.recommended_method
        me = obj.data
        if len(me.uv_layers):
            me.uv_layers.active_index = 0
        with working_mode(context, [obj], "EDIT"):
            with all_faces_selected(context):
                bpy.ops.uv.unwrap(method=method, fill_holes=st.fill_holes, correct_aspect=True,
                                  margin_method="FRACTION", margin=analysis.pack_margin(st.tex))
        rep = session.refresh_report(context, obj)
        st.last_method = method
        st.mark_done("UNWRAP")
        n = len(rep.islands) if rep else 0
        text = f"Unwrapped into {n} piece{'s' if n != 1 else ''}"
        self.report({"INFO"}, f"{text} ({analysis.UNWRAP_METHODS[method][0]})")
        go_to(context, "QUALITY", text)
        return {"FINISHED"}


class UVG_OT_show_uv_editor(TargetOperator):
    bl_idname = "uvguide.show_uv_editor"
    bl_label = "Show UV Layout"
    bl_description = "Open a UV Editor next to this view and select the whole mesh in Edit Mode so you can see " \
                     "the flattened pieces"
    bl_options = {"REGISTER"}

    def execute(self, context):
        obj = session.target(context)
        view_layer = context.view_layer
        if obj.mode != "EDIT" or view_layer.objects.active is not obj:
            if context.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
            for o in context.selected_objects:
                o.select_set(False)
            obj.select_set(True)
            view_layer.objects.active = obj
            bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        screen = context.screen
        if any(a.type == "IMAGE_EDITOR" and a.ui_type == "UV" for a in screen.areas):
            self.report({"INFO"}, "The UV Editor is already open")
            return {"FINISHED"}
        area = context.area if context.area and context.area.type == "VIEW_3D" else None
        if area is None:
            views = [a for a in screen.areas if a.type == "VIEW_3D"]
            area = max(views, key=lambda a: a.width * a.height) if views else None
        if area is None:
            self.report({"WARNING"}, "No 3D View to split. Switch any area to the UV Editor instead")
            return {"CANCELLED"}
        before = {a.as_pointer() for a in screen.areas}
        try:
            with context.temp_override(area=area):
                bpy.ops.screen.area_split(direction="VERTICAL", factor=0.5)
        except RuntimeError as exc:
            self.report({"WARNING"}, f"Couldn't split the view ({exc}). Switch any area to the UV Editor instead")
            return {"CANCELLED"}
        new = [a for a in screen.areas if a.as_pointer() not in before]
        if new:
            new[0].ui_type = "UV"
        return {"FINISHED"}


# ------------------------------------------------------------------------------------------ step 4: quality
class UVG_OT_check(TargetOperator):
    bl_idname = "uvguide.check"
    bl_label = "Check Again"
    bl_description = "Measure the stretch of the current UVs again, for example after editing them by hand"
    bl_options = {"REGISTER"}

    def execute(self, context):
        obj = session.target(context)
        if not obj.data.uv_layers:
            self.report({"WARNING"}, "The mesh has no UV map yet. Unwrap it first")
            return {"CANCELLED"}
        session.refresh_report(context, obj)
        return {"FINISHED"}


class UVG_OT_suggest_fix_cuts(TargetOperator):
    bl_idname = "uvguide.suggest_fix_cuts"
    bl_label = "Suggest Cuts for Stretched Pieces"
    bl_description = "Find a short cut for every badly stretched piece and take you back to the Seams step to " \
                     "review it. Nothing is changed until you apply the seams"
    bl_options = {"REGISTER"}

    def execute(self, context):
        obj = session.target(context)
        ensure_fresh(context, obj)
        rep = session.refresh_report(context, obj)
        md = session.uv_mesh()
        planner = session.cache().get("planner")
        if rep is None or md is None or planner is None:
            self.report({"WARNING"}, "Unwrap the mesh first")
            return {"CANCELLED"}
        mask, details = uvmetrics.stretch_fix_cuts(md, md.uv, rep, planner.cost)
        if not mask.any():
            self.report({"INFO"}, "Couldn't find a cut that would help. Try the Minimum Stretch method instead")
            return {"CANCELLED"}
        planner.set_quality_cuts(mask, details)
        st = session.state(context)
        with session.suspended():
            for g in st.groups:
                if g.gid == "quality":
                    g.accept = True
        session.resolve(context)
        n = len(details)
        go_to(context, "SEAMS", f"Added {n} cut{'s' if n != 1 else ''} (pink). Apply, then unwrap again.", "INFO")
        return {"FINISHED"}


class UVG_OT_select_island(TargetOperator):
    bl_idname = "uvguide.select_island"
    bl_label = "Show This Piece"
    bl_description = "Select this piece in Edit Mode and zoom the 3D View to it"
    bl_options = {"REGISTER"}

    index: IntProperty()

    def execute(self, context):
        obj = session.target(context)
        rep = session.report()
        if rep is None or self.index >= len(rep.islands):
            self.report({"WARNING"}, "Check the stretch again first")
            return {"CANCELLED"}
        faces = rep.islands[self.index].faces
        view_layer = context.view_layer
        if obj.mode != "EDIT" or view_layer.objects.active is not obj:
            if context.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
            for o in context.selected_objects:
                o.select_set(False)
            obj.select_set(True)
            view_layer.objects.active = obj
            bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="DESELECT")
        bm = bmesh.from_edit_mesh(obj.data)
        bm.faces.ensure_lookup_table()
        if len(bm.faces) != len(rep.labels):
            self.report({"WARNING"}, "The mesh changed. Check the stretch again first")
            return {"CANCELLED"}
        for i in faces.tolist():
            bm.faces[i].select_set(True)
        bm.select_flush_mode()
        bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
        area = context.area if context.area and context.area.type == "VIEW_3D" else None
        if area is None:
            area = next((a for a in context.screen.areas if a.type == "VIEW_3D"), None)
        if area is not None:
            region = next((r for r in area.regions if r.type == "WINDOW"), None)
            try:
                with context.temp_override(area=area, region=region):
                    bpy.ops.view3d.view_selected()
            except RuntimeError:
                pass
        return {"FINISHED"}


# ------------------------------------------------------------------------------------------- step 5: orient
class UVG_OT_orient(TargetOperator):
    bl_idname = "uvguide.orient"
    bl_label = "Straighten and Orient"
    bl_description = "Turn every UV piece so the model's up points up in the texture, and straighten pieces " \
                     "that are grids or nearly straight. One undoable step"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = session.target(context)
        st = session.state(context)
        me = obj.data
        if not me.uv_layers:
            self.report({"WARNING"}, "Unwrap the mesh first")
            return {"CANCELLED"}
        me.uv_layers.active_index = 0
        straightened = 0
        if st.straighten_grids:
            straightened = self._straighten(context, obj)
        with working_mode(context, [obj], "OBJECT"):
            md = meshdata.MeshData(me, obj.matrix_world, uv_index=0)
            uv, n = uvops.orient_islands(md, md.uv, st.up_axis, st.snap_straight)
            write_uv(obj, uv)
        session.refresh_report(context, obj)
        st.mark_done("ORIENT")
        text = f"Turned {n} piece{'s' if n != 1 else ''} upright"
        if straightened:
            text += f", straightened {straightened}"
        self.report({"INFO"}, text)
        go_to(context, "DENSITY", text)
        return {"FINISHED"}

    @staticmethod
    def _straighten(context, obj):
        me = obj.data
        with working_mode(context, [obj], "OBJECT"):
            md = meshdata.MeshData(me, obj.matrix_world, uv_index=0)
        labels, count = uvmetrics.uv_islands(md, md.uv)
        grids = uvops.grid_islands(md, labels, count)[:MAX_GRID_ISLANDS]
        if not grids:
            return 0
        done = 0
        with working_mode(context, [obj], "EDIT"):
            with all_faces_selected(context):
                for isl in grids:
                    faces = np.nonzero(labels == isl)[0]
                    active = int(faces[np.argmax(md.face_area[faces])])
                    loops, rect = uvops.rectangle_for_quad(md, md.uv, active)
                    bm = bmesh.from_edit_mesh(me)
                    bm.faces.ensure_lookup_table()
                    uvl = bm.loops.layers.uv.active
                    for f in bm.faces:
                        f.select = False
                    for e in bm.edges:
                        e.select = False
                    for v in bm.verts:
                        v.select = False
                    for i in faces.tolist():
                        bm.faces[i].select_set(True)
                    face = bm.faces[active]
                    bm.faces.active = face
                    for loop, co in zip(face.loops, rect.tolist()):
                        loop[uvl].uv = co
                    bmesh.update_edit_mesh(me, loop_triangles=False, destructive=False)
                    if len(faces) > 1:
                        try:
                            bpy.ops.uv.follow_active_quads(mode="LENGTH_AVERAGE")
                        except RuntimeError:
                            continue
                    done += 1
        return done


# ------------------------------------------------------------------------------------------ step 6: density
class UVG_OT_set_density(TargetOperator):
    bl_idname = "uvguide.set_density"
    bl_label = "Set Texel Density"
    bl_description = "Scale every UV piece so it has the chosen pixels per metre. Packing comes next. " \
                     "One undoable step"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = session.target(context)
        st = session.state(context)
        objs = [obj] + (other_meshes(context, obj) if st.density_others else [])
        done, skipped = 0, []
        with working_mode(context, objs, "OBJECT"):
            for o in objs:
                if not o.data.uv_layers:
                    skipped.append(o.name)
                    continue
                md = meshdata.MeshData(o.data, o.matrix_world, uv_index=0)
                write_uv(o, uvops.scale_to_density(md, md.uv, st.density, st.tex))
                done += 1
        session.refresh_report(context, obj)
        st.density_mode = "MATCH"
        st.mark_done("DENSITY")
        text = f"Set {st.density:.0f} px/m"
        if done > 1:
            text += f" on {done} objects"
        if skipped:
            text += f" (skipped {', '.join(skipped)}: no UVs yet)"
        self.report({"INFO"}, text)
        go_to(context, "PACK", text)
        return {"FINISHED"}


class UVG_OT_fill_texture(TargetOperator):
    bl_idname = "uvguide.fill_texture"
    bl_label = "Next: Pack"
    bl_description = "Skip setting a density: packing will scale the pieces to use as much of the texture as " \
                     "possible. Best when this object has a texture of its own"
    bl_options = {"REGISTER"}

    def execute(self, context):
        st = session.state(context)
        st.density_mode = "FILL"
        st.mark_done("DENSITY")
        go_to(context, "PACK", "Packing will fill the texture")
        return {"FINISHED"}


class UVG_OT_measure_density(TargetOperator):
    bl_idname = "uvguide.measure_density"
    bl_label = "Use Current Density"
    bl_description = "Set the target to the density this object has right now, for example to match other " \
                     "objects to it"
    bl_options = {"REGISTER"}

    def execute(self, context):
        obj = session.target(context)
        st = session.state(context)
        if session.refresh_report(context, obj) is None:
            self.report({"WARNING"}, "Unwrap the mesh first")
            return {"CANCELLED"}
        st.density = max(1.0, round(st.density_current))
        return {"FINISHED"}


class UVG_OT_density_value(Operator):
    bl_idname = "uvguide.density_value"
    bl_label = "Set Density Value"
    bl_description = "Use this texel density"
    bl_options = {"REGISTER", "INTERNAL"}

    value: FloatProperty()

    def execute(self, context):
        session.state(context).density = self.value
        return {"FINISHED"}


# --------------------------------------------------------------------------------------------- step 7: pack
class UVG_OT_pack(TargetOperator):
    bl_idname = "uvguide.pack"
    bl_label = "Pack"
    bl_description = "Arrange the UV pieces inside the 0-1 square without overlaps, with enough padding for " \
                     "mipmaps (UV > Pack Islands). One undoable step"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = session.target(context)
        st = session.state(context)
        objs = [obj] + (other_meshes(context, obj) if st.pack_others else [])
        objs = [o for o in objs if o.data.uv_layers]
        if not objs:
            self.report({"WARNING"}, "Unwrap the mesh first")
            return {"CANCELLED"}
        for o in objs:
            o.data.uv_layers.active_index = 0
        kwargs = dict(udim_source="CLOSEST_UDIM", rotate=st.allow_rotate, rotate_method="CARDINAL",
                      scale=st.density_mode == "FILL", merge_overlap=False, margin_method="FRACTION",
                      margin=analysis.pack_margin(st.tex), pin=False,
                      shape_method="CONCAVE" if st.pack_exact else "AABB")
        batches = [objs] if st.pack_together else [[o] for o in objs]
        for batch in batches:
            with working_mode(context, batch, "EDIT"):
                with all_faces_selected(context):
                    bpy.ops.uv.pack_islands(**kwargs)
        rep = session.refresh_report(context, obj)
        st.mark_done("PACK")
        text = f"Packed: uses {st.used_percent:.0f}% of the texture"
        icon = "CHECKMARK"
        if rep.outside:
            text = f"{len(rep.outside)} piece(s) didn't fit. Lower the px/m or use a bigger texture"
            icon = "ERROR"
        self.report({"INFO"}, text)
        go_to(context, "FINAL", text, icon)
        run_final_check(context, obj)
        return {"FINISHED"}


# --------------------------------------------------------------------------------------------- step 8: final
def run_final_check(context, obj):
    st = session.state(context)
    st.checks.clear()

    def add(level, text, fix="", fix_label="", why=""):
        item = st.checks.add()
        item.level = level
        item.icon = {"OK": "CHECKMARK", "WARN": "ERROR", "NOTE": "INFO", "TIP": "INFO"}[level]
        item.text = text
        item.fix = fix
        item.fix_label = fix_label
        item.why = why

    me = obj.data
    st.lightmap_name = me.uv_layers[1].name if len(me.uv_layers) >= 2 else ""
    st.lightmap_ok = False
    if not me.uv_layers:
        add("WARN", "No UV map yet", "goto:UNWRAP", "Unwrap")
        return
    rep = session.refresh_report(context, obj)
    md = session.uv_mesh()
    tex = st.tex

    involved = {i for pair in rep.overlaps for i in pair}
    if involved:
        add("WARN", f"{len(involved)} pieces overlap", "pack", "Pack",
            why="Only OK for mirrored parts you stacked on purpose, and never for lightmaps.")
    else:
        add("OK", "No overlaps")
    if rep.outside and st.density_mode == "MATCH" and st.used_percent > 90:
        add("WARN", f"{len(rep.outside)} pieces don't fit", "goto:DENSITY", "Fix Density",
            why="At this texel density the pieces need more room than the texture has. Lower the px/m or use "
                "a bigger texture, then pack again.")
    elif rep.outside:
        add("WARN", f"{len(rep.outside)} outside the square", "pack", "Pack",
            why="Pieces outside the 0-1 square show the wrong part of the texture.")
    else:
        add("OK", "All inside the 0-1 square")
    if rep.flipped:
        add("WARN", f"{rep.flipped} flipped faces", "goto:UNWRAP", "Unwrap",
            why="Flipped (mirrored) faces show the texture backwards.")
    else:
        add("OK", "No flipped faces")
    if st.count_bad:
        add("WARN", f"{st.count_bad} stretched pieces", "goto:QUALITY", "Review")
    else:
        add("OK", "Stretch is fine",
            why=f"{st.count_slight} piece(s) are a little stretched, which is normal." if st.count_slight else "")
    mean, spread = rep.density_stats()
    if spread > 0.1:
        add("WARN", f"Uneven density (±{spread * 100:.0f}%)", "goto:DENSITY", "Fix",
            why="Some parts will look blurrier than others.")
    else:
        add("OK", f"Even density: {mean:.0f} px/m")
    if not me.uv_layers[0].active_render:
        add("WARN", "Wrong UV map set to render", "fix_uv_order", "Fix",
            why=f"Godot uses the first UV map ('{me.uv_layers[0].name}') as UV, so it should be the render map.")
    used = st.used_percent
    smaller = analysis.recommend_texture(md, st.density) if st.density_mode == "MATCH" else None
    if used < 35 and smaller and smaller < tex:
        add("NOTE", f"Uses only {used:.0f}% of the texture",
            why=f"A {smaller} texture would be enough at {st.density:.0f} px/m.")
    else:
        add("NOTE", f"Uses {used:.0f}% of the texture")
    tiny = sum(1 for i in rep.islands if math.sqrt(abs(i.area_uv)) * tex < 4)
    if tiny:
        add("TIP", f"{tiny} tiny pieces", why="Under 4 pixels across, they'll just be one blurry colour.")

    lm_uv = None
    if len(me.uv_layers) >= 2:
        md2 = session.read_mesh(context, obj, uv_index=1, evaluated_normals=False)
        rep2 = uvmetrics.analyse(md2, md2.uv, int(st.lightmap_size))
        lm = me.uv_layers[1].name
        lm_uv = md2.uv
        if rep2.overlaps or rep2.outside:
            add("WARN", "Lightmap UV needs a rebuild", "make_lightmap", "Rebuild",
                why=f"'{lm}' has {len(rep2.overlaps)} overlap(s) and {len(rep2.outside)} piece(s) outside 0-1.")
        else:
            add("OK", f"Lightmap UV '{lm}' is clean")
            st.lightmap_ok = True

    count = uvmetrics.engine_vertex_count(md, md.uv if lm_uv is None else np.concatenate([md.uv, lm_uv], 1))
    add("TIP", f"About {count} vertices in Godot",
        why=f"Blender shows {md.nv}. Seams and hard edges add the extra ones.")


class UVG_OT_final_check(TargetOperator):
    bl_idname = "uvguide.final_check"
    bl_label = "Check Again"
    bl_description = "Run the final checklist again"
    bl_options = {"REGISTER"}

    def execute(self, context):
        run_final_check(context, session.target(context))
        return {"FINISHED"}


class UVG_OT_make_lightmap(TargetOperator):
    bl_idname = "uvguide.make_lightmap"
    bl_label = "Create Lightmap UV"
    bl_description = "Make a second UV map for Godot's LightmapGI: a copy of your pieces, evenly scaled and " \
                     "packed with no overlaps. If a second UV map already exists it is replaced. One undoable step"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = session.target(context)
        st = session.state(context)
        me = obj.data
        if not me.uv_layers:
            self.report({"WARNING"}, "Unwrap the mesh first")
            return {"CANCELLED"}
        me.uv_layers.active_index = 0
        if len(me.uv_layers) >= 2:
            layer = me.uv_layers[1]
            with working_mode(context, [obj], "OBJECT"):
                src = np.empty(len(me.loops) * 2, np.float32)
                me.uv_layers[0].data.foreach_get("uv", src)
                layer.data.foreach_set("uv", src)
                me.update()
            created = False
        else:
            layer = me.uv_layers.new(name="Lightmap", do_init=True)
            created = True
        name = layer.name
        size = int(st.lightmap_size)
        try:
            me.uv_layers.active_index = 1
            with working_mode(context, [obj], "EDIT"):
                with all_faces_selected(context):
                    bpy.ops.uv.average_islands_scale()
                    bpy.ops.uv.pack_islands(udim_source="CLOSEST_UDIM", rotate=True, rotate_method="ANY",
                                            scale=True, merge_overlap=False, margin_method="FRACTION",
                                            margin=2.0 / size, pin=False, shape_method="AABB")
        finally:
            me.uv_layers.active_index = 0
            me.uv_layers[0].active_render = True
        run_final_check(context, obj)
        text = f"{'Created' if created else 'Rebuilt'} lightmap UV '{name}'"
        self.report({"INFO"}, text)
        st.message = text
        st.message_icon = "CHECKMARK"
        return {"FINISHED"}


class UVG_OT_fix_uv_order(TargetOperator):
    bl_idname = "uvguide.fix_uv_order"
    bl_label = "Use First UV Map for Render"
    bl_description = "Set the first UV map as the render UV map, so Blender and Godot agree on which map is UV"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = session.target(context)
        if obj.data.uv_layers:
            obj.data.uv_layers[0].active_render = True
        run_final_check(context, obj)
        return {"FINISHED"}


class UVG_OT_finish(TargetOperator):
    bl_idname = "uvguide.finish"
    bl_label = "Finish"
    bl_description = "Save the starting texture and connect it to a material (if ticked), then hide the guide's " \
                     "viewport preview"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = session.target(context)
        st = session.state(context)
        done = []
        if st.make_texture:
            if not obj.data.uv_layers:
                self.report({"WARNING"}, "Unwrap the mesh first")
                return {"CANCELLED"}
            if not bpy.data.filepath:
                self.report({"WARNING"}, "Save the .blend file first: the texture is saved next to it")
                return {"CANCELLED"}
            try:
                img, created = texturing.make_texture(context, obj, st.texture_kind, st.tex, st.overwrite_texture)
            except (OSError, RuntimeError) as exc:
                self.report({"WARNING"}, f"Couldn't save the texture: {exc}")
                return {"CANCELLED"}
            path = texturing.texture_path(context, obj)
            st.texture_file = texturing.short_path(path)
            done.append(("saved " if created else "reused ") + os.path.basename(path))
            if st.make_material:
                done.extend(texturing.connect_material(obj, img))
            self.report({"INFO"}, ("Saved " if created else "Reused ") + path)
        st.mark_done("FINAL")
        st.finished = True
        st.overlay = "OFF"
        summary = "; ".join(done)
        st.message = "Done! " + (summary[0].upper() + summary[1:] if summary else "Export to glTF as usual")
        st.message_icon = "CHECKMARK"
        return {"FINISHED"}


class UVG_OT_show_texture(TargetOperator):
    bl_idname = "uvguide.show_texture"
    bl_label = "Show Texture"
    bl_description = "Show the texture on the model: the 3D View switches to solid shading with texture colours"
    bl_options = {"REGISTER"}

    def execute(self, context):
        st = session.state(context)
        st.overlay = "OFF"
        texturing.show_in_viewport(context)
        return {"FINISHED"}


classes = (
    UVG_OT_start, UVG_OT_stop, UVG_OT_analyse, UVG_OT_goto,
    UVG_OT_apply_scale, UVG_OT_smooth_by_angle,
    UVG_OT_apply_seams, UVG_OT_clear_seams,
    UVG_OT_unwrap, UVG_OT_show_uv_editor,
    UVG_OT_check, UVG_OT_suggest_fix_cuts, UVG_OT_select_island,
    UVG_OT_orient,
    UVG_OT_set_density, UVG_OT_fill_texture, UVG_OT_measure_density, UVG_OT_density_value,
    UVG_OT_pack,
    UVG_OT_final_check, UVG_OT_make_lightmap, UVG_OT_fix_uv_order, UVG_OT_finish, UVG_OT_show_texture,
)


def register():
    for c in classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
