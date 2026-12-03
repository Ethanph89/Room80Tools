"""UV Unwrap Guide: a step-by-step walkthrough for unwrapping a mesh for games (Blender -> glTF -> Godot).

Open it in the 3D View sidebar (N) under the "UV Guide" tab.
"""

import bpy
from bpy.app.handlers import persistent

from . import ops, overlay, prefs, props, session, ui

_modules = (props, prefs, ops, ui)


@persistent
def _on_load(_dummy):
    session.clear()


def register():
    for m in _modules:
        m.register()
    overlay.register()
    if _on_load not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load)


def unregister():
    if _on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load)
    overlay.unregister()
    session.clear()
    for m in reversed(_modules):
        m.unregister()
