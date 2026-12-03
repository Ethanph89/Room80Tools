# SPDX-License-Identifier: GPL-3.0-or-later
"""Add-on preferences. Core code must work without them (tests import the package directly)."""

import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty

DEFAULTS = {
    "collection_name": "Collision",
    "decompose_backend": 'AUTO',
    "use_collection": True,
}


class GCT_Preferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    use_collection: BoolProperty(
        name="Keep collision in its own collection",
        default=DEFAULTS["use_collection"],
        description="Put new collision shapes in one collection so you can hide or show them all at once. "
                    "Off: put them in the same collection as the object they belong to",
    )
    collection_name: StringProperty(
        name="Collection name", default=DEFAULTS["collection_name"],
        description="Name of the collection new collision shapes go into",
    )
    decompose_backend: EnumProperty(
        name="Simple concave method",
        items=[('AUTO', "Best available", "Use CoACD if it works on this computer, otherwise the built-in method"),
               ('COACD', "CoACD only", "Always use CoACD; fail with a message if it isn't available"),
               ('BUILTIN', "Built-in only", "Use the simple built-in splitter (faster, rougher)")],
        default=DEFAULTS["decompose_backend"],
    )

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        col = layout.column()
        col.prop(self, "use_collection")
        sub = col.column()
        sub.active = self.use_collection
        sub.prop(self, "collection_name")
        col.separator()
        col.prop(self, "decompose_backend")
        row = col.row()
        row.operator("gct.check_coacd", icon='INFO')


def get(name, context=None):
    """Read a preference, falling back to the default when preferences aren't available."""
    context = context or bpy.context
    try:
        addon = context.preferences.addons.get(__package__)
        if addon is not None and addon.preferences is not None:
            return getattr(addon.preferences, name)
    except Exception:
        pass
    return DEFAULTS[name]


classes = (GCT_Preferences,)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
