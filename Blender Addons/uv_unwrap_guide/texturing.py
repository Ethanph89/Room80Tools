"""Starting texture and material.

The texture is saved as a PNG next to the .blend file (in the folder set in the preferences) and is never overwritten
unless the user asks. The material step only fills an empty Base Color: a material that already has something plugged
into Base Color is left alone.
"""

import os

import bpy

from . import session
from .core import texture

NODE_NAME = "UV Guide Texture"
UV_NODE_NAME = "UV Guide UV Map"


def texture_dir(context):
    """Absolute folder for starting textures, or '' while the .blend file is unsaved."""
    if not bpy.data.filepath:
        return ""
    p = session.prefs(context)
    sub = (p.texture_folder if p is not None else "textures").strip() or "."
    if sub.startswith("//"):
        return os.path.normpath(bpy.path.abspath(sub))
    return os.path.normpath(os.path.join(os.path.dirname(bpy.data.filepath), sub))


def texture_path(context, obj):
    folder = texture_dir(context)
    if not folder:
        return ""
    return os.path.join(folder, bpy.path.clean_name(obj.name) + "_BaseColor.png")


def short_path(path):
    """'//textures/Crate_BaseColor.png' when possible, so messages stay short."""
    try:
        return bpy.path.relpath(path).replace("\\", "/")
    except ValueError:      # another drive
        return path


def _same_file(a, b):
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def find_image(path):
    for img in bpy.data.images:
        if img.source == "FILE" and img.filepath and img.library is None:
            if _same_file(bpy.path.abspath(img.filepath), path):
                return img
    return None


def make_texture(context, obj, kind, size, overwrite=False):
    """Save the starting texture. Returns ``(image, created)``; ``created`` is False when an existing file was reused."""
    path = texture_path(context, obj)
    if not path:
        raise RuntimeError("Save the .blend file first")
    existing = find_image(path)
    if os.path.exists(path) and not overwrite:
        img = existing or bpy.data.images.load(path, check_existing=True)
        return img, False

    os.makedirs(os.path.dirname(path), exist_ok=True)
    name = os.path.basename(path)
    img = bpy.data.images.new(name, size, size, alpha=False)
    try:
        if kind == "GRID":
            img.generated_type = "COLOR_GRID"
        elif kind == "OUTLINES":
            md = session.read_mesh(context, obj, uv_index=0, evaluated_normals=False)
            img.pixels.foreach_set(texture.outline_pixels(md, md.uv, size))
        else:
            img.pixels.foreach_set(texture.plain_pixels(size))
        img.filepath_raw = path
        img.file_format = "PNG"
        img.save()
    except Exception:
        bpy.data.images.remove(img)
        raise
    img.filepath_raw = short_path(path)     # relative, so the .blend can move with its textures
    if existing is not None:
        existing.user_remap(img)
        bpy.data.images.remove(existing)
        img.name = name
    return img, True


# --------------------------------------------------------------------------------------------------- material
def _uv_node(tree, tex, uv_name):
    """Make the texture read the first UV map explicitly, so a lightmap UV2 can never be picked by mistake."""
    if not uv_name:
        return
    vec = tex.inputs["Vector"]
    if vec.is_linked:
        src = vec.links[0].from_node
        if src.type == "UVMAP":
            src.uv_map = uv_name
        return
    node = tree.nodes.get(UV_NODE_NAME)
    if node is None or node.type != "UVMAP":
        node = tree.nodes.new("ShaderNodeUVMap")
        node.name = UV_NODE_NAME
    node.uv_map = uv_name
    node.location = (tex.location.x - 220, tex.location.y - 80)
    tree.links.new(node.outputs["UV"], vec)


def wire(mat, image, uv_name):
    """Plug ``image`` into the material's Base Color. Returns 'connected', 'updated', 'kept', or 'skipped'."""
    if mat.library is not None or mat.node_tree is None:
        return "skipped"
    tree = mat.node_tree
    bsdf = next((n for n in tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        return "skipped"
    sock = bsdf.inputs["Base Color"]
    ours = tree.nodes.get(NODE_NAME)
    if sock.is_linked:
        src = sock.links[0].from_node
        if src.type == "TEX_IMAGE" and (src == ours or src.image == image):
            src.image = image
            _uv_node(tree, src, uv_name)
            tree.nodes.active = src
            return "updated"
        return "kept"
    if ours is None or ours.type != "TEX_IMAGE":
        ours = tree.nodes.new("ShaderNodeTexImage")
        ours.name = NODE_NAME
    ours.label = "Base Color"
    ours.image = image
    ours.location = (bsdf.location.x - 330, bsdf.location.y)
    tree.links.new(ours.outputs["Color"], sock)
    _uv_node(tree, ours, uv_name)
    tree.nodes.active = ours
    return "connected"


def connect_material(obj, image):
    """Put the texture on the object's material(s). Returns short messages for the user."""
    me = obj.data
    uv_name = me.uv_layers[0].name if me.uv_layers else ""
    mats = []
    for slot in obj.material_slots:
        if slot.material is not None and slot.material not in mats:
            mats.append(slot.material)
    if not mats:
        mat = bpy.data.materials.new(obj.name + "_Material")
        wire(mat, image, uv_name)
        if obj.material_slots:
            for slot in obj.material_slots:
                slot.material = mat
        else:
            me.materials.append(mat)
        return [f"made material '{mat.name}'"]
    out = []
    for mat in mats:
        result = wire(mat, image, uv_name)
        if result == "connected":
            out.append(f"added it to '{mat.name}'")
        elif result == "kept":
            out.append(f"'{mat.name}' already has a Base Color texture, left as is")
        elif result == "skipped":
            out.append(f"couldn't edit '{mat.name}'")
    return out


def show_in_viewport(context):
    """Switch the 3D Views to solid shading with texture colours, so the new texture shows without Material Preview."""
    for area in context.screen.areas:
        if area.type != "VIEW_3D":
            continue
        shading = area.spaces.active.shading
        if shading.type == "WIREFRAME":
            shading.type = "SOLID"
        if shading.type == "SOLID":
            shading.color_type = "TEXTURE"
        area.tag_redraw()
