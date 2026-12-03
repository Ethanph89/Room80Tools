# SPDX-License-Identifier: GPL-3.0-or-later
"""Sidebar panels: 3D View > Sidebar (N) > Collision."""

import textwrap

import bpy
from bpy.props import BoolProperty, FloatProperty, IntProperty

from . import collision, validate
from .operators import GENERATE_ITEMS
from .props import GODOT_NODE, SHAPE_ITEMS, SHAPE_LABELS

GODOT_SHAPE = {'BOX': "BoxShape3D", 'SPHERE': "SphereShape3D", 'CAPSULE': "CapsuleShape3D",
               'CYLINDER': "CylinderShape3D", 'CONVEX': "ConvexPolygonShape3D",
               'TRIMESH': "ConcavePolygonShape3D"}
SHAPE_ICON = {i[0]: i[3] for i in SHAPE_ITEMS}
LEVEL_ICON = {'ERROR': 'CANCEL', 'WARNING': 'ERROR', 'INFO': 'INFO'}
MAX_CHECKED = 50


def _wrap(layout, text, context, icon='NONE'):
    scale = context.preferences.system.ui_scale or 1.0
    width = max(20, int(context.region.width / (7.0 * scale)) - 4)
    lines = textwrap.wrap(text, width) or [""]
    col = layout.column(align=True)
    col.scale_y = 0.85
    for i, line in enumerate(lines):
        col.label(text=line, icon=icon if i == 0 else 'BLANK1' if icon != 'NONE' else 'NONE')


class _Base:
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Collision"


class GCT_PT_main(_Base, bpy.types.Panel):
    bl_label = "Game Collision"
    bl_idname = "GCT_PT_main"

    def _button(self, layout, kind, text=None):
        wm = bpy.context.window_manager
        item = next(i for i in GENERATE_ITEMS if i[0] == kind)
        op = layout.operator("gct.add_collision", text=text or item[1], icon=item[3])
        op.shape = kind
        op.hull_points = wm.gct_hull_points
        op.max_parts = wm.gct_max_parts
        op.concavity = wm.gct_concavity
        op.decimate = wm.gct_decimate
        op.replace = wm.gct_replace

    def draw(self, context):
        layout = self.layout
        col = layout.column(align=True)
        col.label(text="Add to selected objects:")
        row = col.row(align=True)
        row.scale_y = 1.4
        self._button(row, 'AUTO', "Auto (tightest primitive)")
        grid = col.grid_flow(row_major=True, columns=2, even_columns=True, align=True)
        for kind in ('BOX', 'SPHERE', 'CAPSULE', 'CYLINDER'):
            self._button(grid, kind)
        col.separator()
        self._button(col, 'HULL')
        self._button(col, 'DECOMPOSE')
        self._button(col, 'TRIMESH')

        layout.separator()
        col = layout.column(align=True)
        col.label(text="Add at the 3D cursor:")
        row = col.row(align=True)
        op = row.operator("gct.add_volume", text="Trigger area", icon='GHOST_ENABLED')
        op.body_type = 'TRIGGER'
        op = row.operator("gct.add_volume", text="Invisible wall", icon='CUBE')
        op.body_type = 'STATIC'
        col.separator()
        col.operator("gct.mark_as_collision", text="Use selected mesh as collision", icon='MESH_DATA')


class GCT_PT_settings(_Base, bpy.types.Panel):
    bl_label = "Generation settings"
    bl_parent_id = "GCT_PT_main"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        wm = context.window_manager
        col = layout.column()
        col.prop(wm, "gct_hull_points")
        col.prop(wm, "gct_max_parts")
        col.prop(wm, "gct_concavity")
        col.prop(wm, "gct_decimate")
        col.prop(wm, "gct_replace")
        _wrap(layout, "Tip: after clicking a button, tweak these in the Adjust Last Operation panel "
                      "(bottom left) to see the result update.", context)


class GCT_PT_body(_Base, bpy.types.Panel):
    bl_label = "Body"
    bl_parent_id = "GCT_PT_main"

    @classmethod
    def poll(cls, context):
        return context.active_object is not None

    def draw(self, context):
        layout = self.layout
        obj = context.active_object
        target = collision.body_settings_object(obj)
        if collision.is_shape(obj) and target is obj:
            owner = collision.owner_of(obj)
            why = collision.owner_problem(owner) if owner else "has no parent"
            _wrap(layout, "This shape {}, so it is a body on its own.".format(why), context, 'INFO')
        elif collision.owner_problem(target):
            _wrap(layout, "{} can't be a physics body: it {}.".format(target.name, collision.owner_problem(target)),
                  context, 'INFO')
            return
        settings = target.game_collision
        box = layout.box()
        box.label(text=target.name, icon='OBJECT_DATA')
        col = box.column(align=True)
        col.prop(settings, "body_type", expand=True)
        box.label(text="In Godot: " + GODOT_NODE[settings.body_type], icon='EXPORT')
        if settings.body_type == 'DYNAMIC':
            col = box.column()
            col.use_property_split = True
            col.prop(settings, "mass")
            col.prop(settings, "center_of_mass")
        shapes = collision.shapes_of(target) if not collision.is_shape(target) else [target]
        if not shapes:
            box.label(text="No collision yet: add some above.", icon='INFO')
            return
        col = box.column(align=True)
        col.label(text="{} collision shape{}:".format(len(shapes), "" if len(shapes) == 1 else "s"))
        for s in shapes[:12]:
            row = col.row(align=True)
            op = row.operator("gct.select", text=s.name, icon=SHAPE_ICON[collision.shape_kind(s)], emboss=False)
            op.what = 'ONE'
            op.name = s.name
        if len(shapes) > 12:
            col.label(text="... and {} more".format(len(shapes) - 12))
        row = box.row(align=True)
        if not collision.is_shape(obj):
            op = row.operator("gct.select", text="Select shapes", icon='RESTRICT_SELECT_OFF')
            op.what = 'SHAPES'
        row.operator("gct.remove_collision", text="Remove", icon='TRASH')


class GCT_PT_shape(_Base, bpy.types.Panel):
    bl_label = "Collision shape"
    bl_parent_id = "GCT_PT_main"

    @classmethod
    def poll(cls, context):
        return collision.is_shape(context.active_object)

    def draw(self, context):
        layout = self.layout
        obj = context.active_object
        kind = collision.shape_kind(obj)
        col = layout.column(align=True)
        col.label(text="{}: {}".format(SHAPE_LABELS[kind], obj.name), icon=SHAPE_ICON[kind])
        col.label(text="In Godot: " + GODOT_SHAPE[kind], icon='EXPORT')
        if kind == 'CONVEX':
            col.label(text="{} points".format(len(obj.data.vertices)))
        elif kind == 'TRIMESH':
            col.label(text="{:,} faces (before modifiers)".format(len(obj.data.polygons)))
        row = layout.row(align=True)
        if kind == 'CONVEX':
            op = row.operator("gct.rehull", icon='FILE_REFRESH')
            op.hull_points = context.window_manager.gct_hull_points
        row.operator("gct.apply_scale", icon='FIXED_SIZE')
        if collision.owner_of(obj) is not None:
            op = row.operator("gct.select", text="Body", icon='RESTRICT_SELECT_OFF')
            op.what = 'BODY'
        if kind in ('BOX', 'SPHERE', 'CAPSULE', 'CYLINDER'):
            _wrap(layout, "Move, rotate and scale it freely; its size comes from its bounding box.", context)
        elif kind == 'CONVEX':
            _wrap(layout, "Edit it freely, then Re-hull to make it convex again.", context)


class GCT_PT_check(_Base, bpy.types.Panel):
    bl_label = "Check"
    bl_parent_id = "GCT_PT_main"

    def draw(self, context):
        layout = self.layout
        objs = list(context.selected_objects)
        if context.active_object is not None and context.active_object not in objs:
            objs.append(context.active_object)
        if not objs:
            layout.label(text="Select objects to check their collision.")
            return
        if len(objs) > MAX_CHECKED:
            layout.label(text="Checking the first {} selected objects.".format(MAX_CHECKED), icon='INFO')
            objs = objs[:MAX_CHECKED]
        bodies, standalone = validate.gather(objs)
        if not bodies and not standalone:
            layout.label(text="Nothing selected has collision.")
            return
        issues = validate.check(objs, context.evaluated_depsgraph_get(), context.window_manager.gct_hull_points)
        if not issues:
            layout.label(text="No problems found", icon='CHECKMARK')
            return
        for issue in issues:
            box = layout.box()
            _wrap(box, "{}: {}".format(issue.obj, issue.text), context, LEVEL_ICON[issue.level])
            if issue.fix_op:
                op = box.operator(issue.fix_op, text=issue.fix_label)
                op.target = issue.obj


class GCT_PT_export(_Base, bpy.types.Panel):
    bl_label = "Export"
    bl_parent_id = "GCT_PT_main"

    def draw(self, context):
        layout = self.layout
        layout.prop(context.scene.game_collision, "export_enabled")
        layout.operator("gct.toggle_visibility", icon='HIDE_OFF')
        _wrap(layout, "Export with File > Export > glTF 2.0 as usual. Godot 4 builds the physics bodies "
                      "on import; hidden collision is still exported.", context)


classes = (GCT_PT_main, GCT_PT_settings, GCT_PT_body, GCT_PT_shape, GCT_PT_check, GCT_PT_export)


def register():
    wm = bpy.types.WindowManager
    wm.gct_hull_points = IntProperty(name="Max points per hull", default=32, min=4, max=255,
                                     description="Most corners each convex hull may have. Fewer is faster in game")
    wm.gct_max_parts = IntProperty(name="Max pieces", default=16, min=1, max=128,
                                   description="Most convex pieces Simple concave may make")
    wm.gct_concavity = FloatProperty(name="Tolerance", default=0.05, min=0.01, max=1.0, step=1, precision=3,
                                     description="How big a dent Simple concave may ignore, as a fraction of the "
                                                 "object's size. Lower follows dents more closely, with more pieces")
    wm.gct_decimate = FloatProperty(name="Simplify", default=1.0, min=0.01, max=1.0, subtype='FACTOR',
                                    description="Fraction of triangles Complex concave keeps (1 keeps them all)")
    wm.gct_replace = BoolProperty(name="Replace existing", default=True,
                                  description="Delete an object's existing collision before adding new collision")
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
    wm = bpy.types.WindowManager
    for name in ("gct_hull_points", "gct_max_parts", "gct_concavity", "gct_decimate", "gct_replace"):
        if hasattr(wm, name):
            delattr(wm, name)
