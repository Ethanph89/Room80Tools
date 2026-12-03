"""Add-on preferences: the defaults the guide starts with. Every value can still be changed inside the guide."""

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, StringProperty
from bpy.types import AddonPreferences

from . import props


class UVG_Preferences(AddonPreferences):
    bl_idname = __package__

    texture_size: EnumProperty(
        name="Default texture size",
        description="Texture size the guide assumes when you start it",
        items=props.TEXTURE_ITEMS,
        default="2048",
    )
    density: FloatProperty(
        name="Default texel density",
        description="Pixels per metre the guide suggests. Use one value for your whole game",
        default=512.0, min=1.0, soft_max=4096.0, precision=0,
    )
    hidden_sides: EnumProperty(
        name="Default hidden sides",
        description="Sides of a model players rarely see, used to steer seams",
        items=props.HIDDEN_ITEMS,
        options={"ENUM_FLAG"},
        default={"DOWN", "BACK"},
    )
    show_legend: BoolProperty(
        name="Show viewport legend",
        description="Show a small colour key in the corner of the 3D View while the guide's preview is on",
        default=True,
    )
    make_texture: BoolProperty(
        name="Make a starting texture",
        description="Tick 'Starting texture' in the last step by default",
        default=True,
    )
    texture_kind: EnumProperty(
        name="Starting texture",
        description="What the starting texture looks like by default",
        items=props.TEXTURE_KINDS,
        default="OUTLINES",
    )
    make_material: BoolProperty(
        name="Connect it to a material",
        description="Tick 'Connect to a material' in the last step by default",
        default=True,
    )
    texture_folder: StringProperty(
        name="Texture folder",
        description="Folder for starting textures, relative to the .blend file. Use '.' for the .blend's own folder",
        default="textures",
    )

    def draw(self, context):
        layout = self.layout
        col = layout.column(heading="Defaults")
        col.prop(self, "texture_size")
        col.prop(self, "density")
        row = col.row(align=True)
        row.label(text="Default hidden sides")
        row.prop(self, "hidden_sides", expand=True)
        col.prop(self, "show_legend")
        col = layout.column(heading="Starting texture")
        col.prop(self, "make_texture")
        sub = col.column()
        sub.active = self.make_texture
        sub.prop(self, "texture_kind")
        sub.prop(self, "make_material")
        sub.prop(self, "texture_folder")


def register():
    bpy.utils.register_class(UVG_Preferences)


def unregister():
    bpy.utils.unregister_class(UVG_Preferences)
