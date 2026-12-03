import json
import textwrap
import time

import bpy
from bpy.props import BoolProperty, StringProperty

from . import cache, fix, verify
from . import graph as g
from .status import EXPLAIN, ICON, LABEL, PROBLEMS, Status

CATEGORY = "Godot Export"

FIX_METHOD = {
    'pixel': "Fix computes the result from the image pixels (exact, quick).",
    'render': "Fix render-bakes it with Cycles onto the UV map (takes a few seconds).",
    'flatten': "Fix merges the shaders into one Principled BSDF, then bakes what's needed.",
    'settings': "Fix gives every texture the same filtering and repeat.",
}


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
        if area.type in ('NODE_EDITOR', 'PROPERTIES', 'VIEW_3D'):
            area.tag_redraw()


def wrap(layout, context, text, icon='NONE', scale=0.85):
    region = context.region
    width = region.width if region is not None else 320
    ui = context.preferences.system.ui_scale
    chars = max(20, int((width - 50 * ui) / (7.0 * ui)))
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


SHORT = {Status.OK: "OK", Status.CHANGED: "Changed", Status.LOST_GODOT: "Lost in Godot",
         Status.LOST_EXPORT: "Lost at export"}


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


class GLTFGODOT_OT_fix(bpy.types.Operator):
    bl_idname = "gltf_godot.fix"
    bl_label = "Fix for Godot"
    bl_description = ("Make or update this material's Godot copy with the problem fixed. The copy is used "
                      "automatically when you export glTF; your original material isn't changed")
    bl_options = {'REGISTER', 'UNDO'}

    material: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    channel: StringProperty(default="ALL", options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        mat = bpy.data.materials.get(self.material)
        if mat is None:
            return {'CANCELLED'}
        keys = None if self.channel == "ALL" else [self.channel]
        wm = context.window_manager
        start = time.perf_counter()
        wm.progress_begin(0, 1)
        try:
            log, errors = fix.fix(context, mat, keys)
        except fix.FixError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        finally:
            wm.progress_end()
        cache.fix_logs[mat.name_full] = (log, errors)
        cache.invalidate()
        redraw_all(context)
        for line in log:
            print("Godot fix:", line)
        if errors:
            self.report({'WARNING'}, " ".join(errors)[:300])
        else:
            self.report({'INFO'}, f"Godot copy ready ({time.perf_counter() - start:.1f}s)")
        return {'FINISHED'}


class GLTFGODOT_OT_remove_copy(bpy.types.Operator):
    bl_idname = "gltf_godot.remove_copy"
    bl_label = "Remove Godot Copy"
    bl_description = "Delete this material's Godot copy and its baked images. Exports go back to the original"
    bl_options = {'REGISTER', 'UNDO'}

    material: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        mat = bpy.data.materials.get(self.material)
        if mat is None:
            return {'CANCELLED'}
        fix.remove_copy(mat)
        cache.fix_logs.pop(mat.name_full, None)
        cache.invalidate()
        redraw_all(context)
        return {'FINISHED'}


class GLTFGODOT_OT_move_mapping(bpy.types.Operator):
    bl_idname = "gltf_godot.move_mapping"
    bl_label = "Move Mapping into UVs"
    bl_description = ("Apply the Mapping node's offset, rotation and scale to the mesh's UVs (only the faces using "
                      "this material) and remove it. Keeps full texture detail; Godot then lines everything up. "
                      "Changes the mesh: undo with Ctrl+Z")
    bl_options = {'REGISTER', 'UNDO'}

    material: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(
            self, event, title="Move Mapping into UVs?",
            message="This changes the mesh's UVs for faces using this material. Undo with Ctrl+Z.",
            confirm_text="Move")

    def execute(self, context):
        mat = bpy.data.materials.get(self.material)
        if mat is None:
            return {'CANCELLED'}
        if context.mode != 'OBJECT':
            self.report({'WARNING'}, "Switch to Object Mode first")
            return {'CANCELLED'}
        try:
            n = fix.move_mapping_to_uvs(mat)
        except fix.FixError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        cache.invalidate()
        redraw_all(context)
        self.report({'INFO'}, f"Moved the Mapping into the UVs of {n} mesh(es)")
        return {'FINISHED'}


class GLTFGODOT_OT_verify(bpy.types.Operator):
    bl_idname = "gltf_godot.verify"
    bl_label = "Verify with Exporter"
    bl_description = ("Export what Godot will get (the Godot copy, if it's up to date) with Blender's own glTF "
                      "exporter, to a temporary folder that is deleted afterwards, and compare it with the "
                      "prediction")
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
        target = mat
        if report.copy_fresh and getattr(context.window_manager, "gltf_godot_use_copies", True):
            target = fix.copy_of(mat)
        target_report = cache.get_report(target, obj)
        result = verify.run(context, target, obj, target_report)
        result.signature = cache.verify_signature(report)
        result.target = target.name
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


class GLTFGODOT_OT_show_copy(bpy.types.Operator):
    bl_idname = "gltf_godot.show_copy"
    bl_label = "Look Inside Godot Copy"
    bl_description = ("Show the Godot copy in the Shader Editor. It takes this material's place in its slots until "
                      "you click 'Back'; exports still work as usual meanwhile")
    bl_options = {'REGISTER', 'UNDO'}

    material: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        mat = bpy.data.materials.get(self.material)
        if mat is None:
            return {'CANCELLED'}
        obj = object_for(context, mat)
        if obj is None or not any(s.material == mat for s in obj.material_slots):
            self.report({'WARNING'}, "No object uses this material")
            return {'CANCELLED'}
        try:
            index = fix.show_copy(mat, obj)
        except fix.FixError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        obj.active_material_index = index
        cache.invalidate()
        redraw_all(context)
        return {'FINISHED'}


class GLTFGODOT_OT_put_original_back(bpy.types.Operator):
    bl_idname = "gltf_godot.put_original_back"
    bl_label = "Put Original Back"
    bl_description = "Put the original material back in the slots where its Godot copy is"
    bl_options = {'REGISTER', 'UNDO'}

    material: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})  # the copy or the original

    def execute(self, context):
        mat = bpy.data.materials.get(self.material)
        if mat is None:
            return {'CANCELLED'}
        copy = mat if fix.is_copy(mat) else fix.copy_of(mat)
        if copy is None or not fix.put_originals_back(copy):
            return {'CANCELLED'}
        cache.invalidate()
        redraw_all(context)
        return {'FINISHED'}


# --------------------------------------------------------------------------------------------- drawing

def _status_line(layout, report):
    problems = [ch for ch in report.channels if ch.status in PROBLEMS]
    fixable = [ch for ch in problems if ch.fix]
    if not problems:
        if report.copy and report.copy_fresh:
            layout.label(text="Ready: exports its Godot copy", icon='CHECKMARK')
        else:
            layout.label(text="Ready for Godot", icon='CHECKMARK')
        return problems, fixable
    text = f"{len(problems)} problem{'s' if len(problems) != 1 else ''}"
    if fixable:
        text += f" · {len(fixable)} fixable"
    else:
        text += " · not fixable in Blender"
    worst = max(ch.status for ch in problems)
    layout.label(text=text, icon=ICON[worst])
    return problems, fixable


def _shared_slot_warning(layout, context, mat, obj, explain):
    """One material in several slots of an object is almost always a slip, and it breaks render baking."""
    if obj is None:
        return
    slots = [i for i, s in enumerate(obj.material_slots) if s.material == mat]
    if len(slots) < 2:
        return
    listing = " and ".join(str(i + 1) for i in slots)
    layout.label(text=f"In Slots {listing} of {obj.name}", icon='ERROR')
    if explain:
        wrap(layout, context, "Usually a slip: picking a material from the list next to its name replaces the "
             "current slot's material instead of switching slots. Ctrl+Z undoes it. Otherwise select the slot in "
             "the Slot drop-down and pick the material it should have.", icon='BLANK1')


def _draw_verify(layout, context, mat, report, explain):
    res, fresh = cache.get_verify(mat, report)
    if res is None:
        return
    when = time.strftime("%H:%M", time.localtime(res.when))
    what = "Godot copy" if getattr(res, "target", mat.name) != mat.name else "material"
    if res.error:
        layout.label(text=f"Verify failed ({when})", icon='CANCEL')
        wrap(layout, context, res.error)
        return
    if not fresh:
        layout.label(text=f"Verified {when} · changed since", icon='TIME')
    elif res.differences:
        layout.label(text=f"Verified {what} {when} · {len(res.differences)} difference(s)", icon='ERROR')
    else:
        layout.label(text=f"Verified {what} {when} · matches", icon='CHECKMARK')
    for d in res.differences:
        wrap(layout, context, d, icon='DOT')
    if explain and res.godot:
        box = layout.box()
        box.label(text=f"What {report.godot} builds:")
        for line in res.godot:
            wrap(box, context, line, icon='DOT', scale=0.8)
        for w in res.warnings:
            wrap(box, context, "Exporter: " + w, icon='CONSOLE', scale=0.8)


def draw_report(layout, context, mat, obj, in_node_editor=True):
    report = cache.get_report(mat, obj)
    wm = context.window_manager
    explain = getattr(wm, "gltf_godot_explain", False)
    if report.error:
        layout.label(text="The inspector hit an error on this material", icon='CANCEL')
        wrap(layout, context, report.error)
        return

    if report.is_copy:
        layout.label(text=f"Godot copy of '{report.source}'", icon='INFO')
        if fix.copy_slots(mat):
            row = layout.row()
            row.scale_y = 1.5
            op = row.operator(GLTFGODOT_OT_put_original_back.bl_idname, text=f"Back to {report.source}",
                              icon='LOOP_BACK')
            op.material = mat.name_full
        wrap(layout, context, "This is what gets exported. It's rebuilt each time you press Fix, so make changes in "
             "the original.", scale=0.8)
        return

    problems, fixable = _status_line(layout, report)
    _shared_slot_warning(layout, context, mat, obj, explain)
    stale = bool(report.copy) and not report.copy_fresh
    if fixable or stale:
        row = layout.row()
        row.scale_y = 1.5
        op = row.operator(GLTFGODOT_OT_fix.bl_idname, text="Update Godot Copy" if stale else "Fix All",
                          icon='SHADERFX')
        op.material = mat.name_full
        op.channel = "ALL"
    if stale and explain:
        wrap(layout, context, "The material or mesh changed since the Godot copy was made, so exports use the "
             "original until you update it.", icon='TIME')

    row = layout.row(align=True)
    if in_node_editor:
        row.prop(wm, "gltf_godot_overlay", text="", icon='OVERLAY')
    row.prop(wm, "gltf_godot_explain", text="Explain", icon='QUESTION', toggle=True)
    op = row.operator(GLTFGODOT_OT_verify.bl_idname, text="Verify", icon='FILE_REFRESH')
    op.material = mat.name_full

    show_all = getattr(wm, "gltf_godot_show_all", False)
    col = layout.column(align=True)
    for ch in report.channels:
        if not (ch.status in PROBLEMS or ch.fixed or show_all):
            continue
        box = col.box() if explain else col
        row = box.row(align=True)
        row.label(text=ch.label, icon='CHECKMARK' if ch.fixed else ICON[ch.status])
        right = row.row(align=True)
        right.alignment = 'RIGHT'
        right.label(text="Fixed" if ch.fixed else SHORT.get(ch.status, ""))
        if ch.fix:
            op = right.operator(GLTFGODOT_OT_fix.bl_idname, text="Fix")
            op.material = mat.name_full
            op.channel = ch.key
        if ch.uv_fix:
            op = right.operator(GLTFGODOT_OT_move_mapping.bl_idname, text="", icon='UV')
            op.material = mat.name_full
        if ch.focus and in_node_editor:
            op = right.operator(GLTFGODOT_OT_focus_nodes.bl_idname, text="", icon='ZOOM_SELECTED')
            op.keys = json.dumps(ch.focus)
            op.material = mat.name_full
        if explain:
            if ch.summary:
                wrap(box, context, ch.summary)
            for f in ch.findings:
                if f.status in (Status.OK, Status.UNUSED):
                    continue
                wrap(box, context, f.text, icon=ICON[f.status])
                if f.fix and not ch.fix:
                    wrap(box, context, "Tip: " + f.fix, icon='BLANK1')
            if ch.fix:
                wrap(box, context, FIX_METHOD.get(ch.fix, ""), icon='SHADERFX')
            elif ch.nofix:
                wrap(box, context, ch.nofix, icon='INFO')
            if ch.uv_fix:
                wrap(box, context, "Or use the UV button: move the Mapping into the mesh's UVs (keeps full "
                     "detail, changes the mesh).", icon='UV')
    sub = layout.row()
    sub.prop(wm, "gltf_godot_show_all", text="Show all inputs", emboss=False,
             icon='DISCLOSURE_TRI_DOWN' if show_all else 'DISCLOSURE_TRI_RIGHT')

    _draw_verify(layout, context, mat, report, explain)

    if report.copy:
        row = layout.row(align=True)
        row.label(text=report.copy, icon='MATERIAL')
        op = row.operator(GLTFGODOT_OT_show_copy.bl_idname, text="", icon='HIDE_OFF')
        op.material = mat.name_full
        op = row.operator(GLTFGODOT_OT_remove_copy.bl_idname, text="", icon='TRASH')
        op.material = mat.name_full
        if explain:
            log, errors = cache.fix_logs.get(mat.name_full, ([], []))
            for line in log:
                wrap(layout, context, line, icon='DOT', scale=0.8)
            for line in errors:
                wrap(layout, context, line, icon='ERROR', scale=0.8)

    if explain:
        if report.notes:
            box = layout.box()
            for n in report.notes:
                wrap(box, context, n.text, icon='INFO')
                if n.fix:
                    wrap(box, context, n.fix, icon='BLANK1')
        box = layout.box()
        col = box.column(align=True)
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
    bl_label = "All Materials"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        space = context.space_data
        return space is not None and space.type == 'NODE_EDITOR' and space.tree_type == 'ShaderNodeTree'

    def draw(self, context):
        layout = self.layout
        seen, shown = {}, {}
        for obj in context.view_layer.objects:
            for slot in obj.material_slots:
                m = slot.material
                if m is None:
                    continue
                if fix.is_copy(m):
                    shown.setdefault(m.name_full, m)
                elif m.name_full not in seen:
                    seen[m.name_full] = (m, obj)
        if not seen and not shown:
            layout.label(text="No materials on visible objects.")
            return
        col = layout.column(align=True)
        for copy in shown.values():
            # A copy on show ("look inside"): its original isn't in the slot right now.
            row = col.row(align=True)
            row.label(text=fix.source_of(copy).name, icon='HIDE_OFF')
            sub = row.row(align=True)
            sub.alignment = 'RIGHT'
            sub.label(text="showing copy")
            op = sub.operator(GLTFGODOT_OT_put_original_back.bl_idname, text="", icon='LOOP_BACK')
            op.material = copy.name_full
        rows = []
        for mat, obj in seen.values():
            rep = cache.get_report(mat, obj)
            rows.append((rep.worst if not rep.error else Status.LOST_EXPORT, mat, rep))
        rows.sort(key=lambda r: (-int(r[0]), r[1].name.lower()))
        for status, mat, rep in rows[:80]:
            row = col.row(align=True)
            n = rep.problem_count if not rep.error else 0
            row.label(text=mat.name, icon=ICON.get(status, 'MATERIAL'))
            sub = row.row(align=True)
            sub.alignment = 'RIGHT'
            sub.label(text="error" if rep.error else (f"{n} problem{'s' if n != 1 else ''}" if n else "OK"))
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
        report = cache.get_report(mat, object_for(context, mat))
        layout = self.layout
        if report.is_copy:
            layout.label(text=f"Godot copy of '{report.source}'", icon='INFO')
            return
        _problems, fixable = _status_line(layout, report)
        stale = bool(report.copy) and not report.copy_fresh
        if fixable or stale:
            row = layout.row()
            row.scale_y = 1.3
            op = row.operator(GLTFGODOT_OT_fix.bl_idname, text="Update Godot Copy" if stale else "Fix All",
                              icon='SHADERFX')
            op.material = mat.name_full
            op.channel = "ALL"
        layout.label(text="Details: Shader Editor > sidebar (N) > Godot Export", icon='INFO')


def _header(self, context):
    mat, _obj = shader_editor_material(context)
    if mat is None:
        return
    self.layout.prop(context.window_manager, "gltf_godot_overlay", text="Godot", icon='OVERLAY')


def _redraw_update(_self, context):
    redraw_all(context)


classes = (
    GLTFGODOT_OT_focus_nodes,
    GLTFGODOT_OT_fix,
    GLTFGODOT_OT_remove_copy,
    GLTFGODOT_OT_move_mapping,
    GLTFGODOT_OT_verify,
    GLTFGODOT_OT_show_material,
    GLTFGODOT_OT_show_copy,
    GLTFGODOT_OT_put_original_back,
    GLTFGODOT_PT_node_inspector,
    GLTFGODOT_PT_scene_check,
    GLTFGODOT_PT_material_props,
)


def register():
    for c in classes:
        bpy.utils.register_class(c)
    wm = bpy.types.WindowManager
    wm.gltf_godot_overlay = BoolProperty(
        name="Godot Export Overlay",
        description="Outline shader nodes by whether they make it to Godot through a glTF export",
        default=True, update=_redraw_update)
    wm.gltf_godot_explain = BoolProperty(
        name="Explain", description="Show why each input is changed or lost, and what Fix will do",
        default=False, update=_redraw_update)
    wm.gltf_godot_show_all = BoolProperty(
        name="Show All Inputs", description="Also list the inputs that already reach Godot",
        default=False, update=_redraw_update)
    bpy.types.NODE_HT_header.append(_header)


def unregister():
    bpy.types.NODE_HT_header.remove(_header)
    for name in ("gltf_godot_overlay", "gltf_godot_explain", "gltf_godot_show_all"):
        if hasattr(bpy.types.WindowManager, name):
            delattr(bpy.types.WindowManager, name)
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
