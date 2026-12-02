import json
import textwrap
import time

import bpy
from bpy.props import BoolProperty, StringProperty

from . import cache
from . import graph as g
from . import verify
from .status import EXPLAIN, ICON, LABEL, PROBLEMS, Status

CATEGORY = "Godot Export"


# --------------------------------------------------------------------------------------------- helpers

def shader_editor_material(context):
    space = context.space_data
    if (space is not None and space.type == 'NODE_EDITOR' and space.tree_type == 'ShaderNodeTree'
            and space.shader_type == 'OBJECT' and isinstance(space.id, bpy.types.Material)):
        obj = space.id_from if isinstance(space.id_from, bpy.types.Object) else context.object
        return space.id, obj
    return None, None


def object_for(context, material):
    obj = context.object
    if obj is not None and any(s.material == material for s in obj.material_slots):
        return obj
    for o in context.view_layer.objects:
        if any(s.material == material for s in o.material_slots):
            return o
    return obj


def redraw_all(context):
    screen = context.screen
    if screen is None:
        return
    for area in screen.areas:
        if area.type in ('NODE_EDITOR', 'PROPERTIES'):
            area.tag_redraw()


def wrap(layout, context, text, icon='NONE', scale=0.85):
    region = context.region
    width = region.width if region is not None else 320
    ui = context.preferences.system.ui_scale
    chars = max(20, int((width - 46 * ui) / (6.3 * ui)))
    col = layout.column(align=True)
    col.scale_y = scale
    for i, line in enumerate(textwrap.wrap(text, chars) or [""]):
        if icon == 'NONE':
            col.label(text=line)
        else:
            col.label(text=line, icon=icon if i == 0 else 'BLANK1')


def _find_node_editor(context, material):
    if context.area is not None and context.area.type == 'NODE_EDITOR' and context.space_data.id == material:
        area = context.area
    else:
        area = None
        for a in (context.screen.areas if context.screen else ()):
            if a.type == 'NODE_EDITOR' and a.spaces.active.tree_type == 'ShaderNodeTree' and \
                    a.spaces.active.id == material:
                area = a
                break
    if area is None:
        return None, None, None
    region = next((r for r in area.regions if r.type == 'WINDOW'), None)
    return area, region, area.spaces.active


# --------------------------------------------------------------------------------------------- operators

class GLTFGODOT_OT_focus_nodes(bpy.types.Operator):
    bl_idname = "gltf_godot.focus_nodes"
    bl_label = "Show These Nodes"
    bl_description = "Select and zoom to the nodes involved, in the Shader Editor"
    bl_options = {'REGISTER', 'UNDO'}

    keys: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    material: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        mat = bpy.data.materials.get(self.material)
        if mat is None:
            return {'CANCELLED'}
        area, region, space = _find_node_editor(context, mat)
        if space is None:
            self.report({'WARNING'}, "Open a Shader Editor showing this material first")
            return {'CANCELLED'}
        keys = [tuple(k) for k in json.loads(self.keys or "[]")]
        tree = space.edit_tree
        prefix = g.tree_prefix(tree, mat)
        names = [k[2] for k in keys if (k[0], k[1]) == prefix and k[2] in tree.nodes]
        if not names:
            group_trees = {k[1] for k in keys if k[0] == 'GROUP'}
            names = [n.name for n in tree.nodes
                     if n.type == 'GROUP' and n.node_tree is not None and n.node_tree.name_full in group_trees]
        if not names:
            self.report({'INFO'}, "Those nodes aren't in the node tree you're looking at (Tab out of the group)")
            return {'CANCELLED'}
        for n in tree.nodes:
            n.select = n.name in names
        tree.nodes.active = tree.nodes[names[0]]
        with context.temp_override(area=area, region=region, space_data=space):
            bpy.ops.node.view_selected()
        return {'FINISHED'}


class GLTFGODOT_OT_verify(bpy.types.Operator):
    bl_idname = "gltf_godot.verify"
    bl_label = "Verify with Exporter"
    bl_description = ("Export this material with Blender's own glTF exporter (to a temporary folder that is deleted "
                      "afterwards) and compare the real result with the prediction")
    bl_options = {'REGISTER'}

    material: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        mat = bpy.data.materials.get(self.material)
        if mat is None:
            return {'CANCELLED'}
        if context.mode != 'OBJECT':
            self.report({'WARNING'}, "Switch to Object Mode to verify")
            return {'CANCELLED'}
        obj = object_for(context, mat)
        report = cache.get_report(mat, obj)
        result = verify.run(context, mat, obj, report)
        cache.verify_results[mat.name_full] = result
        redraw_all(context)
        if result.error:
            self.report({'ERROR'}, result.error)
        elif result.differences:
            self.report({'WARNING'}, f"The real export differs in {len(result.differences)} place(s). See the panel.")
        else:
            self.report({'INFO'}, "The real export matches the prediction")
        return {'FINISHED'}


class GLTFGODOT_OT_show_material(bpy.types.Operator):
    bl_idname = "gltf_godot.show_material"
    bl_label = "Show Material"
    bl_description = "Select an object that uses this material and make it the active material"
    bl_options = {'REGISTER', 'UNDO'}

    material: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        mat = bpy.data.materials.get(self.material)
        if mat is None:
            return {'CANCELLED'}
        if context.mode != 'OBJECT':
            self.report({'WARNING'}, "Switch to Object Mode first")
            return {'CANCELLED'}
        for obj in context.view_layer.objects:
            for i, slot in enumerate(obj.material_slots):
                if slot.material == mat:
                    for o in context.selected_objects:
                        o.select_set(False)
                    try:
                        obj.select_set(True)
                    except RuntimeError:
                        pass
                    context.view_layer.objects.active = obj
                    obj.active_material_index = i
                    return {'FINISHED'}
        self.report({'WARNING'}, "No visible object uses this material")
        return {'CANCELLED'}


# --------------------------------------------------------------------------------------------- drawing

def _draw_verify(layout, context, mat, report):
    res, fresh = cache.get_verify(mat, report)
    if res is None:
        return
    box = layout.box()
    when = time.strftime("%H:%M:%S", time.localtime(res.when))
    if res.error:
        box.label(text=f"Verify failed ({when})", icon='CANCEL')
        wrap(box, context, res.error)
        return
    if not fresh:
        box.label(text=f"Last verified {when} — the material changed since", icon='TIME')
    elif res.differences:
        box.label(text=f"Verified {when}: {len(res.differences)} difference(s)", icon='ERROR')
    else:
        box.label(text=f"Verified {when}: the real export matches", icon='CHECKMARK')
    for d in res.differences:
        wrap(box, context, d, icon='DOT')
    if res.godot:
        col = box.column(align=True)
        col.label(text=f"What {report.godot} builds from the real export:")
        for line in res.godot:
            wrap(col, context, line, icon='DOT', scale=0.8)
    if res.warnings:
        col = box.column(align=True)
        col.label(text="Exporter warnings:", icon='CONSOLE')
        for w in res.warnings:
            wrap(col, context, w, icon='BLANK1', scale=0.8)


def draw_report(layout, context, mat, obj, in_node_editor=True, compact=False):
    report = cache.get_report(mat, obj)
    if report.error:
        box = layout.box()
        box.label(text="The inspector hit an error on this material", icon='CANCEL')
        wrap(box, context, report.error)
        return

    wm = context.window_manager
    row = layout.row(align=True)
    if in_node_editor:
        row.prop(wm, "gltf_godot_overlay", text="Show on Nodes", icon='OVERLAY', toggle=True)
    op = row.operator(GLTFGODOT_OT_verify.bl_idname, text="Verify", icon='FILE_REFRESH')
    op.material = mat.name_full

    counts = report.counts()
    box = layout.box()
    box.label(text=f"'{mat.name}' in {report.godot}", icon='MATERIAL')
    col = box.column(align=True)
    for s in (Status.OK, Status.CHANGED, Status.LOST_GODOT, Status.LOST_EXPORT):
        sub = col.row()
        sub.active = counts[s] > 0
        sub.label(text=f"{counts[s]}  {LABEL[s]}", icon=ICON[s])

    _draw_verify(layout, context, mat, report)

    for ch in report.channels:
        is_problem = ch.status in PROBLEMS
        if compact and not is_problem:
            continue
        b = layout.box()
        row = b.row(align=True)
        row.label(text=ch.label, icon=ICON[ch.status])
        right = row.row(align=True)
        right.alignment = 'RIGHT'
        right.label(text=LABEL[ch.status])
        if ch.focus:
            op = right.operator(GLTFGODOT_OT_focus_nodes.bl_idname, text="", icon='ZOOM_SELECTED')
            op.keys = json.dumps(ch.focus)
            op.material = mat.name_full
        if ch.summary:
            wrap(b, context, ch.summary)
        for f in ch.findings:
            if f.status == Status.OK:
                continue
            wrap(b, context, f.text, icon=ICON[f.status])
            if f.fix:
                wrap(b, context, "Fix: " + f.fix, icon='BLANK1')
    if compact and report.problem_count == 0:
        layout.label(text="Everything reaches Godot.", icon='CHECKMARK')

    if report.notes:
        b = layout.box()
        b.label(text="Good to know", icon='INFO')
        for n in report.notes:
            wrap(b, context, n.text, icon='DOT')
            if n.fix:
                wrap(b, context, n.fix, icon='BLANK1')

    if not compact:
        b = layout.box()
        col = b.column(align=True)
        col.scale_y = 0.8
        for s in (Status.OK, Status.CHANGED, Status.LOST_GODOT, Status.LOST_EXPORT):
            col.label(text=f"{LABEL[s]}: {EXPLAIN[s]}", icon=ICON[s])


class GLTFGODOT_PT_node_inspector(bpy.types.Panel):
    bl_space_type = 'NODE_EDITOR'
    bl_region_type = 'UI'
    bl_category = CATEGORY
    bl_label = "Godot Export Check"

    @classmethod
    def poll(cls, context):
        return shader_editor_material(context)[0] is not None

    def draw(self, context):
        mat, obj = shader_editor_material(context)
        draw_report(self.layout, context, mat, obj, in_node_editor=True)


class GLTFGODOT_PT_scene_check(bpy.types.Panel):
    bl_space_type = 'NODE_EDITOR'
    bl_region_type = 'UI'
    bl_category = CATEGORY
    bl_label = "All Materials in View Layer"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        space = context.space_data
        return space is not None and space.type == 'NODE_EDITOR' and space.tree_type == 'ShaderNodeTree'

    def draw(self, context):
        layout = self.layout
        seen = {}
        for obj in context.view_layer.objects:
            for slot in obj.material_slots:
                if slot.material is not None and slot.material.name_full not in seen:
                    seen[slot.material.name_full] = (slot.material, obj)
        if not seen:
            layout.label(text="No materials on visible objects.")
            return
        rows = []
        for mat, obj in seen.values():
            rep = cache.get_report(mat, obj)
            rows.append((rep.worst if not rep.error else Status.LOST_EXPORT, mat, rep))
        rows.sort(key=lambda r: (-int(r[0]), r[1].name.lower()))
        col = layout.column(align=True)
        for status, mat, rep in rows[:80]:
            row = col.row(align=True)
            counts = rep.counts() if not rep.error else {}
            parts = []
            lost = counts.get(Status.LOST_EXPORT, 0) + counts.get(Status.LOST_GODOT, 0)
            if lost:
                parts.append(f"{lost} lost")
            if counts.get(Status.CHANGED):
                parts.append(f"{counts[Status.CHANGED]} changed")
            row.label(text=mat.name, icon=ICON[status] if status in ICON else 'MATERIAL')
            sub = row.row(align=True)
            sub.alignment = 'RIGHT'
            sub.label(text=", ".join(parts) if parts else ("error" if rep.error else "OK"))
            op = sub.operator(GLTFGODOT_OT_show_material.bl_idname, text="", icon='RESTRICT_SELECT_OFF')
            op.material = mat.name_full
        if len(rows) > 80:
            layout.label(text=f"…and {len(rows) - 80} more")


class GLTFGODOT_PT_material_props(bpy.types.Panel):
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "material"
    bl_label = "Godot Export Check"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return getattr(context, "material", None) is not None

    def draw(self, context):
        mat = context.material
        draw_report(self.layout, context, mat, object_for(context, mat), in_node_editor=False, compact=True)
        self.layout.label(text="Full details: Shader Editor > sidebar (N) > Godot Export", icon='INFO')


def _header(self, context):
    mat, _obj = shader_editor_material(context)
    if mat is None:
        return
    self.layout.prop(context.window_manager, "gltf_godot_overlay", text="Godot", icon='OVERLAY')


def _overlay_update(_self, context):
    redraw_all(context)


classes = (
    GLTFGODOT_OT_focus_nodes,
    GLTFGODOT_OT_verify,
    GLTFGODOT_OT_show_material,
    GLTFGODOT_PT_node_inspector,
    GLTFGODOT_PT_scene_check,
    GLTFGODOT_PT_material_props,
)


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.WindowManager.gltf_godot_overlay = BoolProperty(
        name="Godot Export Overlay",
        description="Outline shader nodes by whether they make it to Godot through a glTF export",
        default=True,
        update=_overlay_update,
    )
    bpy.types.NODE_HT_header.append(_header)


def unregister():
    bpy.types.NODE_HT_header.remove(_header)
    del bpy.types.WindowManager.gltf_godot_overlay
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
