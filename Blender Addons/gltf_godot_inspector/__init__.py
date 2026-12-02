"""Material Export Inspector (glTF to Godot).

Shows, inside Blender's Shader Editor, which parts of a material survive Blender's glTF exporter and
Godot 4.6's glTF importer, and which are changed or lost on the way.
"""

from . import cache, overlay, prefs, ui


def register():
    prefs.register()
    cache.register()
    ui.register()
    overlay.register()


def unregister():
    overlay.unregister()
    ui.unregister()
    cache.unregister()
    prefs.unregister()
