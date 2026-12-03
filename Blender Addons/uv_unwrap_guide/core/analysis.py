"""Plain-language findings and recommendations for the guide.

Every note has a short ``text`` that is always shown and an optional ``why`` that the panel only shows when the user
turns on "Explain". Keep ``text`` to a few words.
"""

from collections import Counter
from dataclasses import dataclass

import numpy as np

from . import topology

TEXTURE_SIZES = (256, 512, 1024, 2048, 4096)
PACK_EFFICIENCY = 0.7     # how much of the square a typical pack actually fills

DENSITY_PRESETS = (
    (256.0, "Far away or background props"),
    (512.0, "Typical third-person game"),
    (1024.0, "First-person, seen up close"),
    (2048.0, "Hero props in close-ups"),
)

UNWRAP_METHODS = {
    "ANGLE_BASED": (
        "Angle Based",
        "Your pieces are flat or simply curved. Angle Based keeps their shapes accurate.",
    ),
    "MINIMUM_STRETCH": (
        "Minimum Stretch",
        "Your mesh has rounded areas. Minimum Stretch spreads the stretch out evenly.",
    ),
    "CONFORMAL": (
        "Conformal",
        "Keeps angles but lets sizes drift. Only for simple, flat pieces.",
    ),
}

KIND_PLURAL = {
    "flat": "flat panels",
    "curved": "curved panels",
    "box": "boxes",
    "cylinder": "cylinders",
    "sphere": "ball shapes",
    "complex": "complex shapes",
}
KIND_SINGULAR = {
    "flat": "flat panel",
    "curved": "curved panel",
    "box": "box",
    "cylinder": "cylinder",
    "sphere": "ball shape",
    "complex": "complex shape",
}


@dataclass
class Note:
    level: str          # facts: MAIN, INFO. warnings: WARN, NOTE, TIP. checks: OK, WARN, NOTE, TIP
    icon: str
    text: str           # always shown: a few words
    fix: str = ""       # operator name in the uvguide namespace that fixes it, or "goto:STEP"
    fix_label: str = ""
    why: str = ""       # shown only when "Explain" is on


def padding_px(tex_size):
    """Gap between islands in pixels: 1/128 of the texture, so islands stay apart down to the 128x128 mip."""
    return max(2, int(tex_size) // 128)


def pack_margin(tex_size):
    """Blender's FRACTION margin is added around every island, so it is half the gap between two islands."""
    return padding_px(tex_size) / 2.0 / float(tex_size)


def recommend_texture(md, density):
    for size in TEXTURE_SIZES:
        if md.total_area * (density / size) ** 2 <= PACK_EFFICIENCY:
            return size
    return None


def _plural(n, word, plural=None):
    return f"{n} {word if n == 1 else (plural or word + 's')}"


def describe(md, parts, hard, hard_group_note, obj_info):
    """Return ``(facts, warnings)``: lists of Notes describing the mesh in plain words."""
    facts = []
    warnings = []

    # ---- facts: two short MAIN lines, the rest only when explaining
    if len(parts) == 1:
        text = parts[0].describe()
        facts.append(Note("MAIN", parts[0].icon, text[0].upper() + text[1:]))
    elif len(parts) <= 4:
        for p in parts:
            text = p.describe()
            facts.append(Note("MAIN", p.icon, text[0].upper() + text[1:]))
    else:
        kinds = Counter(p.kind for p in parts)
        bits = [f"{n} {KIND_PLURAL[k] if n > 1 else KIND_SINGULAR[k]}" for k, n in kinds.most_common()]
        facts.append(Note("MAIN", "OUTLINER_OB_GROUP_INSTANCE", f"{len(parts)} parts: " + ", ".join(bits)))

    n_hard = int((hard & md.manifold).sum())
    used = np.unique(md.material) if md.nf else np.zeros(0)
    stats = [_plural(md.nf, "face")]
    if n_hard:
        stats.append(_plural(n_hard, "hard edge"))
    if len(used) > 1:
        stats.append(_plural(len(used), "material"))
    facts.append(Note("MAIN", "MESH_DATA", " · ".join(stats)))

    if n_hard:
        facts.append(Note("INFO", "EDGESEL", "Hard (sharp-shaded) edges are free places for seams."))
    if len(used) > 1:
        facts.append(Note("INFO", "MATERIAL", "Material borders are free places for seams."))
    if not md.uv_names:
        facts.append(Note("INFO", "GROUP_UVS", "No UV map yet. Unwrapping will make one."))
    else:
        text = "UV maps: " + ", ".join(f"'{n}'" for n in md.uv_names) + "."
        if len(md.uv_names) >= 2:
            text += " Godot uses the first as UV, the second as UV2."
        facts.append(Note("INFO", "GROUP_UVS", text))
    n_seams = int((md.seam & (md.edge_count > 0)).sum())
    facts.append(Note("INFO", "MOD_EDGESPLIT",
                      f"{_plural(n_seams, 'seam')} already marked." if n_seams else "No seams marked yet."))

    # ---- warnings, most important first. WARN and NOTE are always shown, TIP only when explaining.
    scale = obj_info.get("scale", (1.0, 1.0, 1.0))
    sabs = np.abs(np.array(scale, float))
    if (np.array(scale) < 0).any() or (sabs.max() > 1e-9 and sabs.max() / max(sabs.min(), 1e-9) > 1.01):
        warnings.append(Note(
            "WARN", "OBJECT_ORIGIN", "Object is scaled unevenly",
            "apply_scale", "Apply Scale",
            why=f"Scale is ({scale[0]:.2f}, {scale[1]:.2f}, {scale[2]:.2f}). Unwrapping ignores object scale, so "
                "textures would look squashed."))

    if hard_group_note:
        warnings.append(Note(
            "WARN", "SHADING_SOLID", "Too many hard edges",
            "smooth_by_angle", "Smooth by Angle",
            why="The mesh would fall apart into tiny UV pieces, and every hard edge splits the mesh in a game too. "
                "Smooth it unless you want a faceted look."))

    degenerate = int((md.face_area < 1e-12).sum())
    if degenerate:
        warnings.append(Note(
            "WARN", "ERROR", f"{_plural(degenerate, 'collapsed face')}",
            why="Faces with no area can't be unwrapped. Fix: Mesh > Clean Up > Degenerate Dissolve."))

    n_nm = int(md.nonmanifold.sum())
    if n_nm:
        warnings.append(Note(
            "WARN", "ERROR", f"{_plural(n_nm, 'edge')} shared by 3+ faces",
            why="They are always cut and can cause odd results. Find them with Select > Select All by Trait > "
                "Non Manifold."))

    users = obj_info.get("users", 1)
    if users > 1:
        warnings.append(Note("NOTE", "LINKED", f"Mesh shared by {users} objects",
                             why="UV changes affect all of them."))
    if len(md.uv_names) > 2:
        warnings.append(Note("NOTE", "GROUP_UVS", f"{len(md.uv_names)} UV maps",
                             why="Godot only uses the first two; the rest are ignored."))
    size = float(np.linalg.norm(md.co_w.max(0) - md.co_w.min(0))) if md.nv else 0.0
    if md.nv and (size < 0.01 or size > 1000):
        warnings.append(Note("NOTE", "DRIVER_DISTANCE", f"Object is {size:.3g} m across",
                             why="Texel density assumes 1 Blender unit = 1 metre."))

    for mod_type, mod_name in obj_info.get("modifiers", []):
        if mod_type == "SMOOTH_BY_ANGLE":
            warnings.append(Note(
                "TIP", "MODIFIER", "Hard edges come from a modifier",
                why=f"Keep 'Apply Modifiers' on when exporting to glTF so Godot gets the same hard edges "
                    f"('{mod_name}')."))
        elif mod_type == "MIRROR":
            warnings.append(Note(
                "TIP", "MOD_MIRROR", "Mirror: both halves share texture space",
                why="Fine for textures. Apply it before making a lightmap UV."))
        elif mod_type in ("SUBSURF", "MULTIRES", "REMESH", "DECIMATE", "TRIANGULATE", "SOLIDIFY", "BEVEL"):
            warnings.append(Note(
                "TIP", "MODIFIER", f"'{mod_name}' changes the mesh later",
                why="UVs are made on the mesh before modifiers, which is usually what you want."))
    if md.nf > 60000:
        warnings.append(Note("TIP", "TIME", "Large mesh", why="Some steps may take a few seconds."))
    return facts, warnings


def recommend_unwrap(md, parts, cut):
    """Pick the unwrap method for the current seams. Returns ``(method_id, reason)``."""
    full = np.asarray(cut, bool) | ~md.manifold
    on_cut = np.zeros(md.nv, bool)
    on_cut[md.edge_verts[full & (md.edge_count > 0)].ravel()] = True
    interior = md.vert_has_face & ~on_cut
    curvature = float(np.abs(md.vertex_deficit()[interior]).sum())
    topo = topology.region_topology(md, cut)
    per_piece = curvature / max(topo.count, 1)
    organic = any(p.kind in ("sphere", "complex") for p in parts)
    method = "MINIMUM_STRETCH" if organic and per_piece > 0.6 else "ANGLE_BASED"
    return method, UNWRAP_METHODS[method][1]
