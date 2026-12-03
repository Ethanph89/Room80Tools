"""The guide panel (3D View and UV Editor sidebars, tab "UV Guide").

Layout rule for every step: one status line, one big button for the recommended action, the one or two choices that
matter, and everything else folded away. Explanations only appear when the user turns on "Explain".
"""

import math
import os
import textwrap

import bpy
from bpy.types import Menu, Panel

from . import ops, props, session, texturing
from .core import analysis, uvops

NOTE_ICONS = {"WARN": "ERROR", "NOTE": "INFO", "TIP": "INFO", "OK": "CHECKMARK"}


# ------------------------------------------------------------------------------------------------- helpers
def _chars(context, fraction=1.0):
    region = context.region
    width = region.width if region is not None else 300
    scale = context.preferences.system.ui_scale
    return max(14, int((width * fraction - 64 * scale) / (7.2 * scale)))


def wrap(layout, context, text, icon="NONE", active=True):
    """Labels that wrap to the panel width (Blender labels don't wrap by themselves)."""
    col = layout.column(align=True)
    col.scale_y = 0.85
    col.active = active
    lines = textwrap.wrap(text, _chars(context)) or [""]
    for i, line in enumerate(lines):
        if icon != "NONE":
            col.label(text=line, icon=icon if i == 0 else "BLANK1")
        else:
            col.label(text=line)
    return col


def why(layout, context, st, text):
    """A greyed-out explanation, shown only when "Explain" is on."""
    if st.explain and text:
        wrap(layout, context, text, "BLANK1", active=False)


def status(layout, context, ok, text):
    wrap(layout, context, text, "CHECKMARK" if ok else "ERROR")


def big_button(layout, op_id, text, icon="NONE", scale=1.6, **values):
    row = layout.row()
    row.scale_y = scale
    op = row.operator(op_id, text=text, icon=icon)
    for k, v in values.items():
        setattr(op, k, v)
    return op


def goto_button(layout, step, text, icon="NONE", scale=1.0):
    row = layout.row()
    row.scale_y = scale
    op = row.operator("uvguide.goto", text=text, icon=icon)
    op.step = step
    return op


def fold(layout, st, prop, text="More options"):
    """A collapsible box. Returns the box when open, else None."""
    box = layout.box()
    open_ = getattr(st, prop)
    box.prop(st, prop, text=text, icon="TRIA_DOWN" if open_ else "TRIA_RIGHT", emboss=False)
    return box if open_ else None


def fix_button(layout, fix, label):
    if not fix:
        return
    if fix.startswith("goto:"):
        op = layout.operator("uvguide.goto", text=label)
        op.step = fix[5:]
    else:
        layout.operator("uvguide." + fix, text=label)


def draw_note(layout, context, st, n):
    """One finding: icon + a few words, a fix button on the same line, and the reason when explaining."""
    icon = NOTE_ICONS.get(n.level, n.icon or "DOT")
    if n.fix and len(n.text) <= _chars(context, 0.62):
        split = layout.split(factor=0.62, align=True)
        split.label(text=n.text, icon=icon)
        fix_button(split, n.fix, n.fix_label)
    else:
        wrap(layout, context, n.text, icon)
        if n.fix:
            fix_button(layout.row(), n.fix, n.fix_label)
    why(layout, context, st, n.why)


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


# --------------------------------------------------------------------------------------------- welcome
def draw_welcome(layout, context):
    box = layout.box()
    box.label(text="UV Unwrap Guide", icon="UV")
    wrap(box, context, "Unwraps one mesh, step by step. Nothing changes until you press a button.")
    active = context.active_object
    if ops.usable(active):
        big_button(layout, "uvguide.start", f"Start on '{active.name}'", "PLAY")
    else:
        wrap(layout, context, "Select a mesh object to begin.", "INFO")


def draw_steps_bar(layout, st):
    row = layout.row(align=True)
    current = st.step_index()
    for i, (sid, _name, _desc) in enumerate(props.STEPS):
        done = st.is_done(sid)
        if done and i != current:
            op = row.operator("uvguide.goto", text="", icon="CHECKMARK")
        else:
            op = row.operator("uvguide.goto", text=str(i + 1), depress=i == current)
        op.step = sid
    row = layout.row()
    row.label(text=f"{current + 1}. {props.STEP_TITLES[st.step]}")
    sub = row.row()
    sub.alignment = "RIGHT"
    sub.prop(st, "explain", text="Explain", icon="QUESTION", toggle=True)


def draw_nav(layout, st):
    row = layout.row(align=True)
    i = st.step_index()
    if i > 0:
        op = row.operator("uvguide.goto", text="Back", icon="TRIA_LEFT")
        op.step = props.STEP_IDS[i - 1]
    else:
        row.label(text="")
    if i < len(props.STEP_IDS) - 1:
        op = row.operator("uvguide.goto", text="Skip", icon="TRIA_RIGHT")
        op.step = props.STEP_IDS[i + 1]


# ------------------------------------------------------------------------------------------------ steps
def draw_analyse(layout, context, st, obj):
    col = layout.column(align=True)
    for n in st.facts:
        if n.level == "MAIN":
            wrap(col, context, n.text, n.icon or "DOT")
    if st.explain:
        for n in st.facts:
            if n.level != "MAIN":
                wrap(col, context, n.text, n.icon or "DOT", active=False)

    shown = [n for n in st.warnings if n.level in ("WARN", "NOTE") or st.explain]
    if shown:
        box = layout.box()
        for n in shown:
            draw_note(box, context, st, n)

    col = layout.column()
    col.label(text="Texture size")
    col.row(align=True).prop(st, "texture_size", expand=True)
    why(col, context, st, "Sets the gap between pieces and how sharpness is measured.")
    col.label(text="Sides players rarely see")
    grid = col.grid_flow(row_major=True, columns=3, even_columns=True, align=True)
    grid.prop(st, "hidden_sides", expand=True)
    why(col, context, st, "Seams are steered to these sides.")

    goto_button(layout, "SEAMS", "Next: Seams", "TRIA_RIGHT", 1.6)


def draw_group(layout, context, st, g):
    row = layout.row(align=True)
    row.prop(g, "accept", text="")
    swatch = row.row(align=True)
    swatch.scale_x = 0.3
    swatch.prop(g, "color", text="")
    sub = row.row(align=True)
    sub.active = g.accept
    sub.label(text=f"{g.label} ({g.count})")
    row.prop(g, "expanded", text="", icon="TRIA_DOWN" if g.expanded else "TRIA_LEFT", emboss=False)
    if g.required and not g.accept and g.total:
        wrap(layout, context, "Needed so every piece lies flat", "ERROR")
    elif g.note and not g.accept:
        wrap(layout, context, g.note, "BLANK1", active=False)
    if g.expanded or st.explain:
        wrap(layout, context, g.reason, "BLANK1", active=False)
    if g.expanded:
        for line in g.details.split("\n"):
            if line:
                wrap(layout, context, line, "DOT", active=False)


def draw_seams(layout, context, st, obj):
    if st.not_flat == 0:
        status(layout, context, True, f"{plural(st.pieces, 'piece')}, all can lie flat")
    else:
        status(layout, context, False, f"{plural(st.not_flat, 'piece')} can't lie flat: tick 'Needed to lie flat'")
    why(layout, context, st, "Seams are where the mesh is cut so it can lie flat. Each group is drawn in its "
                             "colour in the viewport; unticked groups are faded. Orbit to see the hidden sides.")
    big_button(layout, "uvguide.apply_seams", "Apply Seams", "CHECKMARK")

    box = layout.box()
    for g in st.groups:
        if g.total > 0:
            draw_group(box, context, st, g)

    adv = fold(layout, st, "adv_seams")
    if adv:
        adv.label(text="Sides players rarely see")
        grid = adv.grid_flow(row_major=True, columns=3, even_columns=True, align=True)
        grid.prop(st, "hidden_sides", expand=True)
        adv.label(text="Stretch cuts")
        adv.row(align=True).prop(st, "sensitivity", expand=True)
        row = adv.row(align=True)
        row.operator("uvguide.analyse", icon="FILE_REFRESH")
        row.operator("uvguide.clear_seams", icon="X")


def draw_unwrap(layout, context, st, obj):
    if st.seams_on_mesh == 0:
        status(layout, context, False, "No seams on the mesh yet")
        goto_button(layout, "SEAMS", "Back to Seams", "TRIA_LEFT")
    elif st.not_flat_on_mesh:
        status(layout, context, False, f"{plural(st.not_flat_on_mesh, 'piece')} can't lie flat")
        goto_button(layout, "SEAMS", "Back to Seams", "TRIA_LEFT")
    else:
        status(layout, context, True, f"{plural(st.seams_on_mesh, 'seam')} make {plural(st.pieces_on_mesh, 'piece')}")

    rec = st.recommended_method
    chosen = st.unwrap_method if st.unwrap_method != "RECOMMENDED" else rec
    name = analysis.UNWRAP_METHODS[chosen][0]
    big_button(layout, "uvguide.unwrap", f"Unwrap ({name})", "UV", method="RECOMMENDED")
    if chosen == rec:
        why(layout, context, st, st.recommended_reason)
    else:
        wrap(layout, context, f"Recommended: {analysis.UNWRAP_METHODS[rec][0]}", "LIGHT", active=False)
        why(layout, context, st, analysis.UNWRAP_METHODS[chosen][1])
    layout.operator("uvguide.show_uv_editor", icon="WINDOW")

    adv = fold(layout, st, "adv_unwrap")
    if adv:
        adv.prop(st, "unwrap_method")
        adv.prop(st, "fill_holes")


def draw_quality(layout, context, st, obj):
    if not st.has_report:
        status(layout, context, False, "Unwrap the mesh first")
        goto_button(layout, "UNWRAP", "Back to Unwrap", "TRIA_LEFT", 1.4)
        return
    row = layout.row()
    row.label(text=f"{st.count_good} good", icon="CHECKMARK")
    row.label(text=f"{st.count_slight} slight", icon="INFO")
    row.label(text=f"{st.count_bad} bad", icon="ERROR")
    why(layout, context, st, "Viewport colours: green is good, yellow a little stretched, red stretched. A little "
                             "stretch is normal.")

    if st.count_bad:
        big_button(layout, "uvguide.suggest_fix_cuts", "Suggest Cuts", "MOD_EDGESPLIT")
        why(layout, context, st, "Stretched pieces make textures look smeared. A short cut lets them relax. You "
                                 "see the cuts before anything changes.")
        col = layout.column(align=True)
        if st.last_method != "MINIMUM_STRETCH":
            op = col.operator("uvguide.unwrap", text="Try Minimum Stretch", icon="UV")
            op.method = "MINIMUM_STRETCH"
        op = col.operator("uvguide.goto", text="It's Fine, Continue", icon="TRIA_RIGHT")
        op.step = "ORIENT"
    else:
        goto_button(layout, "ORIENT", "Next: Straighten", "TRIA_RIGHT", 1.6)

    problems = [i for i in st.islands if i.verdict != "GOOD"]
    if problems:
        box = layout.box()
        icons = {"SLIGHT": "INFO", "BAD": "ERROR"}
        limit = 8
        for item in problems[:limit]:
            row = box.row(align=True)
            row.label(text=f"Piece {item.index + 1}: {item.text}", icon=icons.get(item.verdict, "DOT"))
            op = row.operator("uvguide.select_island", text="", icon="ZOOM_SELECTED")
            op.index = item.index
        if len(problems) > limit:
            box.label(text=f"+{len(problems) - limit} more", icon="BLANK1")

    adv = fold(layout, st, "adv_quality")
    if adv:
        row = adv.row(align=True)
        row.operator("uvguide.check", icon="FILE_REFRESH")
        row.operator("uvguide.show_uv_editor", icon="WINDOW")


def draw_orient(layout, context, st, obj):
    layout.prop(st, "up_axis", text="Up")
    items = st.bl_rna.properties["up_axis"].enum_items
    why(layout, context, st, next((i.description for i in items if i.identifier == st.up_axis), ""))
    big_button(layout, "uvguide.orient", "Straighten and Orient", "EVENT_UP_ARROW")
    why(layout, context, st, "Wood grain, bricks and text follow the texture's up. Afterwards, the arrows on the "
                             "checker should point up on the model.")
    adv = fold(layout, st, "adv_orient")
    if adv:
        adv.prop(st, "straighten_grids", text=f"Straighten grid pieces ({st.grid_count} found)")
        adv.prop(st, "snap_straight")


def draw_density(layout, context, st, obj):
    layout.row(align=True).prop(st, "density_mode", expand=True)
    if st.density_mode == "FILL":
        why(layout, context, st, "Packing will scale the pieces to use as much of the texture as possible. Good "
                                 "for an object with a texture of its own.")
        big_button(layout, "uvguide.fill_texture", "Next: Pack", "TRIA_RIGHT")
        return

    layout.prop(st, "texture_size", text="Texture")
    row = layout.row(align=True)
    row.prop(st, "density", text="Pixels per metre")
    row.menu("UVG_MT_density_presets", text="", icon="PRESET")
    row.operator("uvguide.measure_density", text="", icon="EYEDROPPER")

    md = session.uv_mesh() or (session.cache().get("planner").md if session.cache().get("planner") else None)
    too_big = False
    if md is not None and md.total_area > 0:
        need = uvops.needed_fraction(md, st.density, st.tex) / analysis.PACK_EFFICIENCY
        too_big = need > 1.0
        if not too_big:
            status(layout, context, True, f"Fits: needs about {need * 100:.0f}% of the texture")
        else:
            status(layout, context, False, f"Too big for a {st.tex} texture")
            row = layout.row(align=True)
            lower = max(1, math.floor(st.density / math.sqrt(need)))
            op = row.operator("uvguide.density_value", text=f"Use {lower} px/m")
            op.value = float(lower)
            size = analysis.recommend_texture(md, st.density)
            if size:
                row.prop_enum(st, "texture_size", str(size), text=f"Use {size}")
    others = len(ops.other_meshes(context, obj))
    if others:
        layout.prop(st, "density_others", text=f"Also the {plural(others, 'other selected object')}")
    if too_big:     # the fix buttons above are the real recommendation, so this one is small
        layout.operator("uvguide.set_density", text=f"Set {st.density:.0f} px/m Anyway")
    else:
        big_button(layout, "uvguide.set_density", f"Set {st.density:.0f} px/m", "CHECKMARK")
    why(layout, context, st, "Objects with the same pixels per metre look equally sharp side by side. Pick one "
                             "value for the whole game.")


def draw_pack(layout, context, st, obj):
    pad = analysis.padding_px(st.tex)
    wrap(layout, context, f"{pad} px gap between pieces", "INFO")
    why(layout, context, st, "Each smaller mipmap halves the gap, so colours won't bleed between pieces until the "
                             "texture is shown at 128 px, far away.")
    layout.prop(st, "allow_rotate")
    why(layout, context, st, "Off keeps 'up' pointing up. Turn it on only for textures with no direction.")
    others = len(ops.other_meshes(context, obj))
    if others:
        layout.prop(st, "pack_others", text=f"Pack the {plural(others, 'other selected object')} too")
        if st.pack_others:
            layout.prop(st, "pack_together")
    if st.density_mode == "MATCH":
        why(layout, context, st, f"Pieces keep their size ({st.density:.0f} px/m).")
    else:
        why(layout, context, st, "Pieces are scaled up to fill the texture.")
    big_button(layout, "uvguide.pack", "Pack", "PACKAGE")
    if st.is_done("PACK"):
        status(layout, context, True, f"Uses {st.used_percent:.0f}% of the texture")
    adv = fold(layout, st, "adv_pack")
    if adv:
        adv.prop(st, "pack_exact")
        why(adv, context, st, "Fits odd-shaped pieces tighter, but Blender's exact packer can take up to a minute "
                              "on some meshes. Off packs by bounding boxes, which is instant.")


def _material_label(obj):
    mats = []
    for slot in obj.material_slots:
        if slot.material is not None and slot.material not in mats:
            mats.append(slot.material)
    if not mats:
        return "Make a material with it"
    if len(mats) == 1:
        return f"Add it to '{mats[0].name}'"
    return f"Add it to its {len(mats)} materials"


def draw_texture(layout, context, st, obj):
    box = layout.box()
    box.prop(st, "make_texture")
    if not st.make_texture:
        return
    col = box.column()
    col.prop(st, "texture_kind", text="")
    col.prop(st, "make_material", text=_material_label(obj))
    path = texturing.texture_path(context, obj)
    if not path:
        wrap(col, context, "Save the .blend first: the texture goes next to it", "ERROR")
        col.operator("wm.save_as_mainfile", text="Save .blend As...", icon="FILE_TICK")
    else:
        note = texturing.short_path(path)
        if os.path.exists(path) and not st.overwrite_texture:
            note += " (exists: reused)"
        wrap(col, context, note, "FILE_IMAGE", active=False)
    items = st.bl_rna.properties["texture_kind"].enum_items
    why(col, context, st, next((i.description for i in items if i.identifier == st.texture_kind), "") +
        f". {st.tex} x {st.tex}, saved when you press Finish.")


def draw_final(layout, context, st, obj):
    box = layout.box()
    row = box.row()
    row.label(text="Checklist", icon="CHECKBOX_HLT")
    row.operator("uvguide.final_check", text="", icon="FILE_REFRESH", emboss=False)
    passed = [c for c in st.checks if c.level == "OK"]
    if passed and not st.explain:
        box.label(text=f"{len(passed)} checks passed", icon="CHECKMARK")
    for c in st.checks:
        if c.level in ("WARN", "NOTE") or st.explain:
            draw_note(box, context, st, c)

    draw_texture(layout, context, st, obj)

    lm = fold(layout, st, "show_lightmap", "Lightmap UV for Godot (optional)")
    if lm:
        why(lm, context, st, "Godot's LightmapGI bakes lighting into a second UV map (UV2). Only needed if this "
                             "object gets baked lighting.")
        lm.row(align=True).prop(st, "lightmap_size", expand=True)
        if st.lightmap_name:
            lm.operator("uvguide.make_lightmap", text=f"Rebuild '{st.lightmap_name}'", icon="FILE_REFRESH")
        else:
            lm.operator("uvguide.make_lightmap", icon="ADD")
        wrap(lm, context, "In Godot's import settings, set Light Baking to Static.", "INFO")
        why(lm, context, st, "'Static Lightmaps' makes Godot generate its own UV2 instead.")

    if not st.finished:
        big_button(layout, "uvguide.finish", "Finish", "CHECKMARK")
    elif st.texture_file:
        layout.operator("uvguide.show_texture", icon="TEXTURE")

    adv = fold(layout, st, "adv_final")
    if adv:
        adv.prop(st, "overwrite_texture")


STEP_DRAW = {
    "ANALYSE": draw_analyse,
    "SEAMS": draw_seams,
    "UNWRAP": draw_unwrap,
    "QUALITY": draw_quality,
    "ORIENT": draw_orient,
    "DENSITY": draw_density,
    "PACK": draw_pack,
    "FINAL": draw_final,
}


def draw_guide(layout, context):
    st = session.state(context)
    obj = session.target(context)
    if obj is None:
        draw_welcome(layout, context)
        return

    row = layout.row(align=True)
    row.label(text=obj.name, icon="OUTLINER_OB_MESH")
    row.operator("uvguide.stop", text="", icon="X")
    active = context.active_object
    if active is not None and active is not obj and ops.usable(active):
        layout.operator("uvguide.start", text=f"Switch to '{active.name}'", icon="FILE_REFRESH")
    if not ops.usable(obj):
        wrap(layout, context, f"'{obj.name}' is hidden or linked from another file.", "ERROR")
        return
    if st.analysed and not session.cache_valid(obj):
        row = layout.row()
        row.label(text="The mesh changed", icon="INFO")
        row.operator("uvguide.analyse", icon="FILE_REFRESH")

    draw_steps_bar(layout, st)
    if st.message:
        box = layout.box()
        wrap(box, context, st.message, st.message_icon or "CHECKMARK")

    STEP_DRAW[st.step](layout, context, st, obj)

    layout.separator()
    layout.prop(st, "overlay", text="Preview")
    draw_nav(layout, st)


class UVG_MT_density_presets(Menu):
    bl_idname = "UVG_MT_density_presets"
    bl_label = "Common texel densities"

    def draw(self, context):
        for value, text in analysis.DENSITY_PRESETS:
            op = self.layout.operator("uvguide.density_value", text=f"{value:.0f} px/m: {text}")
            op.value = value


class UVG_PT_guide(Panel):
    bl_idname = "UVG_PT_guide"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "UV Guide"
    bl_label = "UV Unwrap Guide"

    def draw(self, context):
        draw_guide(self.layout, context)


class UVG_PT_guide_uv(Panel):
    bl_idname = "UVG_PT_guide_uv"
    bl_space_type = "IMAGE_EDITOR"
    bl_region_type = "UI"
    bl_category = "UV Guide"
    bl_label = "UV Unwrap Guide"

    def draw(self, context):
        draw_guide(self.layout, context)


classes = (UVG_MT_density_presets, UVG_PT_guide, UVG_PT_guide_uv)


def register():
    for c in classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
