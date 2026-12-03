"""Hooks into Blender's glTF exporter.

While an export runs, every material that has an up-to-date Godot copy is swapped for that copy, then swapped
back. The exported material keeps the original's name, and this add-on's bookkeeping properties never end up in
the file's "extras".
"""

import bpy

from . import fix

_swapped = []
_DIALOG_KEY = "Godot-ready materials (Material Export Inspector)"
suspended = False  # Verify exports one exact material and must not be swapped


def use_copies():
    wm = bpy.context.window_manager
    return getattr(wm, "gltf_godot_use_copies", True) if wm is not None else True


def begin_swap():
    end_swap()
    if suspended:
        return
    # A copy left in a slot ("look inside") exports exactly as its original would.
    for obj, i, c in fix.copy_slots():
        try:
            obj.material_slots[i].material = fix.source_of(c)
            _swapped.append((obj, i, c))
        except (AttributeError, RuntimeError):
            pass
    if not use_copies():
        if _swapped:
            bpy.app.timers.register(_restore_later, first_interval=0.25)
        return
    stale = []
    fresh = {}
    for obj in bpy.data.objects:
        for i, slot in enumerate(obj.material_slots):
            mat = slot.material
            if mat is None or fix.copy_of(mat) is None:
                continue
            if mat.name_full not in fresh:
                fresh[mat.name_full] = fix.is_fresh(mat)
                if not fresh[mat.name_full]:
                    stale.append(mat.name)
            if not fresh[mat.name_full]:
                continue
            try:
                slot.material = fix.copy_of(mat)
                _swapped.append((obj, i, mat))
            except (AttributeError, RuntimeError):
                pass
    if stale:
        print("Material Export Inspector: these Godot copies are out of date, so the original materials were "
              "exported instead:", ", ".join(sorted(set(stale))))
    if _swapped:
        # Safety net: put the originals back even if the export fails before its post-export step.
        bpy.app.timers.register(_restore_later, first_interval=0.25)


def end_swap():
    while _swapped:
        obj, i, mat = _swapped.pop()
        try:
            obj.material_slots[i].material = mat
        except (ReferenceError, IndexError, AttributeError, RuntimeError):
            pass


def _restore_later():
    end_swap()
    return None


def _tidy(gltf_material, blender_material):
    src = fix.source_of(blender_material)
    if src is not None:
        gltf_material.name = src.name
    extras = getattr(gltf_material, "extras", None)
    if isinstance(extras, dict):
        for key in [k for k in extras if k.startswith("gltf_godot")]:
            del extras[key]
        if not extras:
            gltf_material.extras = None


class glTF2ExportUserExtension:
    def __init__(self):
        pass

    def pre_export_hook(self, export_settings):
        begin_swap()

    def post_export_hook(self, export_settings):
        end_swap()

    def gather_material_hook(self, gltf2_material, blender_material, export_settings):
        _tidy(gltf2_material, blender_material)

    def gather_material_unlit_hook(self, gltf2_material, blender_material, export_settings):
        _tidy(gltf2_material, blender_material)


def draw_export(context, layout):
    header, body = layout.panel("GLTFGODOT_export_panel", default_closed=True)
    header.use_property_split = False
    header.prop(context.window_manager, "gltf_godot_use_copies", text="Godot-ready Materials")
    if body is not None:
        ready = sum(1 for m in bpy.data.materials if fix.copy_of(m) is not None and fix.is_fresh(m))
        stale = sum(1 for m in bpy.data.materials if fix.copy_of(m) is not None and not fix.is_fresh(m))
        body.label(text=f"{ready} ready" + (f", {stale} out of date" if stale else ""), icon='MATERIAL')


def register():
    bpy.types.WindowManager.gltf_godot_use_copies = bpy.props.BoolProperty(
        name="Use Godot-ready Materials",
        description="When exporting glTF, use each material's up-to-date Godot copy (made with Fix) instead of the "
                    "original",
        default=True,
    )
    try:
        from io_scene_gltf2 import exporter_extension_layout_draw
        exporter_extension_layout_draw[_DIALOG_KEY] = draw_export
    except ImportError:
        pass


def unregister():
    end_swap()
    try:
        from io_scene_gltf2 import exporter_extension_layout_draw
        exporter_extension_layout_draw.pop(_DIALOG_KEY, None)
    except ImportError:
        pass
    if hasattr(bpy.types.WindowManager, "gltf_godot_use_copies"):
        del bpy.types.WindowManager.gltf_godot_use_copies
