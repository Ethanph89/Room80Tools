"""Material Export Inspector (glTF to Godot).

Shows, inside Blender's Shader Editor, which parts of a material survive Blender's glTF exporter and
Godot 4.6's glTF importer, and fixes what it can by building a "Godot copy" of the material that is used
automatically when exporting.
"""

from . import cache, export_hook, fix, overlay, prefs, ui
from .export_hook import draw_export, glTF2ExportUserExtension  # noqa: F401  (found by Blender's glTF exporter)


def register():
    prefs.register()
    fix.register()
    cache.register()
    export_hook.register()
    ui.register()
    overlay.register()


def unregister():
    overlay.unregister()
    ui.unregister()
    export_hook.unregister()
    cache.unregister()
    fix.unregister()
    prefs.unregister()
