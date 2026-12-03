# SPDX-License-Identifier: GPL-3.0-or-later
"""Game Collision Tools: author game collision in Blender and send it to Godot 4 through glTF.

Collision is written as the OMI_physics_body / OMI_physics_shape glTF
extensions, which Godot 4's importer turns into physics bodies and shapes.
"""

from . import gltf_export, operators, prefs, props, ui

# io_scene_gltf2 looks for this name on every enabled add-on and calls its hooks during export.
from .gltf_export import glTF2ExportUserExtension  # noqa: F401

_modules = (props, prefs, operators, ui)


def register():
    for module in _modules:
        module.register()
    gltf_export.register_export_panel()


def unregister():
    gltf_export.unregister_export_panel()
    for module in reversed(_modules):
        module.unregister()
