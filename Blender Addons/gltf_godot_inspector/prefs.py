import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty, IntProperty

_SIZES = [(s, f"{s} px", f"{s} × {s} pixels") for s in ("512", "1024", "2048", "4096")]

from .status import COLOR, Status


def _color(name, status, description):
    return FloatVectorProperty(name=name, description=description, subtype='COLOR', size=4, min=0.0, max=1.0,
                               default=COLOR[status])


class GLTFGODOT_AddonPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    show_ok: BoolProperty(
        name="Outline nodes that are OK",
        description="Also outline nodes that reach Godot unchanged. Turn off to only see problems",
        default=True,
    )
    show_legend: BoolProperty(
        name="Show colour legend",
        description="Show a small legend explaining the outline colours in the corner of the Shader Editor",
        default=True,
    )
    badge_size: IntProperty(
        name="Badge text size", description="Size of the status text drawn above nodes", default=11, min=8, max=24,
    )
    line_width: FloatProperty(
        name="Outline width", description="Thickness of the outline drawn around nodes", default=3.0, min=1.0,
        max=8.0,
    )
    color_ok: _color("Reaches Godot", Status.OK, "Outline colour for nodes that reach Godot unchanged")
    color_changed: _color("Changed", Status.CHANGED, "Outline colour for nodes whose result looks different in Godot")
    color_lost_godot: _color("Lost in Godot", Status.LOST_GODOT,
                             "Outline colour for settings that are exported but ignored by Godot")
    color_lost_export: _color("Lost at export", Status.LOST_EXPORT,
                              "Outline colour for nodes the glTF exporter skips")
    bake_resolution: EnumProperty(
        name="Render Bake Size", items=_SIZES, default="1024",
        description="Size of images made by render baking (procedural textures, bump, mixed shaders)",
    )
    bake_samples: IntProperty(
        name="Render Bake Samples", default=4, min=1, max=64,
        description="Cycles samples per pixel when render baking. More is smoother but slower",
    )
    pixel_max_resolution: EnumProperty(
        name="Largest Pixel Bake", items=_SIZES[1:], default="2048",
        description="Images bigger than this are scaled down when baking from pixels",
    )

    def draw(self, context):
        layout = self.layout
        col = layout.column()
        col.prop(self, "show_ok")
        col.prop(self, "show_legend")
        row = col.row()
        row.prop(self, "badge_size")
        row.prop(self, "line_width")
        box = layout.box()
        box.label(text="Fixing")
        row = box.row()
        row.prop(self, "bake_resolution")
        row.prop(self, "bake_samples")
        box.prop(self, "pixel_max_resolution")
        box = layout.box()
        box.label(text="Colours")
        grid = box.grid_flow(columns=2, even_columns=True)
        for name in ("color_ok", "color_changed", "color_lost_godot", "color_lost_export"):
            grid.prop(self, name)


class _Defaults:
    show_ok = True
    show_legend = True
    badge_size = 11
    line_width = 3.0
    color_ok = COLOR[Status.OK]
    color_changed = COLOR[Status.CHANGED]
    color_lost_godot = COLOR[Status.LOST_GODOT]
    color_lost_export = COLOR[Status.LOST_EXPORT]
    bake_resolution = "1024"
    bake_samples = 4
    pixel_max_resolution = "2048"


def get():
    try:
        return bpy.context.preferences.addons[__package__].preferences
    except (KeyError, AttributeError):
        return _Defaults


def status_color(p, status):
    return tuple({
        Status.OK: p.color_ok,
        Status.CHANGED: p.color_changed,
        Status.LOST_GODOT: p.color_lost_godot,
        Status.LOST_EXPORT: p.color_lost_export,
    }.get(status, COLOR.get(status, (0.7, 0.7, 0.7, 0.9))))


classes = (GLTFGODOT_AddonPreferences,)


def register():
    for c in classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
