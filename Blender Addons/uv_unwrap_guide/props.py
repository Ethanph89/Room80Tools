"""Session state of the guide. It lives on the WindowManager, so it is never saved into .blend files."""

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatProperty, FloatVectorProperty,
                       IntProperty, PointerProperty, StringProperty)
from bpy.types import PropertyGroup

STEPS = [
    ("ANALYSE", "Look", "Look at the mesh and explain what it is"),
    ("SEAMS", "Seams", "Choose where to cut the mesh"),
    ("UNWRAP", "Unwrap", "Flatten the pieces"),
    ("QUALITY", "Check", "Check the pieces for stretching"),
    ("ORIENT", "Orient", "Straighten the pieces and point them up"),
    ("DENSITY", "Density", "Set the texel density"),
    ("PACK", "Pack", "Pack the pieces with padding"),
    ("FINAL", "Finish", "Final checklist"),
]
STEP_IDS = [s[0] for s in STEPS]
STEP_TITLES = {
    "ANALYSE": "Look at the mesh",
    "SEAMS": "Choose seams",
    "UNWRAP": "Unwrap",
    "QUALITY": "Check stretch",
    "ORIENT": "Straighten",
    "DENSITY": "Texel density",
    "PACK": "Pack",
    "FINAL": "Finish",
}

HIDDEN_ITEMS = [
    ("DOWN", "Down", "The underside: faces pointing down (-Z) are rarely seen"),
    ("BACK", "Back", "The back: faces pointing away from the front view (+Y) are rarely seen"),
    ("UP", "Up", "The top: faces pointing up (+Z) are rarely seen"),
    ("FRONT", "Front", "The front: faces pointing towards the front view (-Y) are rarely seen"),
    ("LEFT", "Left", "The left side as seen in the front view (-X)"),
    ("RIGHT", "Right", "The right side as seen in the front view (+X)"),
]

TEXTURE_ITEMS = [(str(s), str(s), f"The texture this object will use is {s} x {s} pixels")
                 for s in (256, 512, 1024, 2048, 4096)]

TEXTURE_KINDS = [
    ("OUTLINES", "UV outlines", "Grey with the outline of every UV piece drawn on, ready to paint over"),
    ("PLAIN", "Plain grey", "One flat grey, for painting from scratch (for example in Texture Paint)"),
    ("GRID", "Test grid", "Blender's colour grid, to check stretching and sharpness on the real material"),
]


def _session():
    from . import session
    return session


def _redraw(self, context):
    from . import overlay
    overlay.tag_redraw()


def _accept_changed(self, context):
    s = _session()
    if s.updates_suspended():
        return
    self.touched = True
    s.on_choice_changed(context)


def _settings_changed(self, context):
    _session().on_settings_changed(context)


def _texture_changed(self, context):
    _session().on_texture_changed(context)


def _overlay_changed(self, context):
    _session().on_overlay_changed(context)


class UVG_Note(PropertyGroup):
    level: StringProperty()
    icon: StringProperty()
    text: StringProperty()
    fix: StringProperty()
    fix_label: StringProperty()
    why: StringProperty()


class UVG_Group(PropertyGroup):
    gid: StringProperty()
    label: StringProperty()
    reason: StringProperty()
    note: StringProperty()
    details: StringProperty()
    count: IntProperty()
    total: IntProperty()
    required: BoolProperty()
    touched: BoolProperty()
    expanded: BoolProperty(name="Details", description="Show where these cuts go and why")
    accept: BoolProperty(
        name="Use",
        description="Use this group of seams. Unticked groups are drawn faded in the viewport",
        default=True,
        update=_accept_changed,
    )
    color: FloatVectorProperty(
        name="Colour",
        description="Colour of these seams in the viewport preview",
        subtype="COLOR", size=3, min=0.0, max=1.0,
        update=_redraw,
    )


class UVG_Island(PropertyGroup):
    index: IntProperty()
    faces: IntProperty()
    verdict: StringProperty()
    text: StringProperty()
    mean: FloatProperty()


class UVG_State(PropertyGroup):
    target: StringProperty(name="Object", description="The object the guide is working on")
    step: EnumProperty(items=STEPS, default="ANALYSE")
    done: IntProperty(description="Bit mask of finished steps")
    analysed: BoolProperty()
    message: StringProperty()
    message_icon: StringProperty(default="CHECKMARK")
    explain: BoolProperty(
        name="Explain",
        description="Show a short explanation under each choice",
        default=False,
    )

    overlay: EnumProperty(
        name="Viewport preview",
        items=[
            ("SEAMS", "Seams", "Show the suggested seams in colour"),
            ("STRETCH", "Stretch", "Colour faces by how stretched their UVs are: green good, yellow some, red bad"),
            ("CHECKER", "Checker", "Show a checker pattern with up-arrows, like a test texture"),
            ("OFF", "Off", "Hide the guide's viewport preview"),
        ],
        default="SEAMS",
        update=_overlay_changed,
    )

    # Settings shared by several steps.
    texture_size: EnumProperty(
        name="Texture size",
        description="Size of the texture this object will use. It sets the padding between pieces and is used to "
                    "measure texel density",
        items=TEXTURE_ITEMS, default="2048",
        update=_texture_changed,
    )
    hidden_sides: EnumProperty(
        name="Hidden sides",
        description="Which sides of the model players rarely see. Seams are steered there",
        items=HIDDEN_ITEMS, options={"ENUM_FLAG"}, default={"DOWN", "BACK"},
        update=_settings_changed,
    )
    sensitivity: EnumProperty(
        name="Stretch cuts",
        description="How eagerly to suggest short cuts at pointy or strongly curved spots",
        items=[
            ("LOW", "Few", "Only cut at very pointy spots"),
            ("MEDIUM", "Normal", "A good balance for most game meshes"),
            ("HIGH", "Many", "Cut at gently curved spots too: less stretch, more seams"),
        ],
        default="MEDIUM",
        update=_settings_changed,
    )

    # Seams step.
    groups: CollectionProperty(type=UVG_Group)
    pieces: IntProperty()
    not_flat: IntProperty()
    seam_total: IntProperty()

    # Unwrap step.
    unwrap_method: EnumProperty(
        name="Method",
        items=[
            ("RECOMMENDED", "Recommended", "Use the method the guide recommends for this mesh"),
            ("ANGLE_BASED", "Angle Based", "Keeps shapes accurate. Blender's reliable all-rounder"),
            ("MINIMUM_STRETCH", "Minimum Stretch", "Spreads distortion out evenly for the least stretch. Slower"),
            ("CONFORMAL", "Conformal", "Keeps angles but lets sizes drift. For simple flat-ish pieces"),
        ],
        default="RECOMMENDED",
    )
    recommended_method: StringProperty(default="ANGLE_BASED")
    recommended_reason: StringProperty()
    fill_holes: BoolProperty(
        name="Fill holes",
        description="Treat holes in a piece as filled while flattening, so the piece can't fold over itself",
        default=True,
    )
    seams_on_mesh: IntProperty()
    pieces_on_mesh: IntProperty()
    not_flat_on_mesh: IntProperty()
    last_method: StringProperty()

    # Quality step.
    islands: CollectionProperty(type=UVG_Island)
    count_good: IntProperty()
    count_slight: IntProperty()
    count_bad: IntProperty()
    has_report: BoolProperty()

    # Orient step.
    up_axis: EnumProperty(
        name="Up on the model",
        items=[
            ("Z", "Up (Z)", "The model's up is the world's up. Right for most props and buildings"),
            ("LONGEST", "Along its length", "For things lying down, like planks, beams or pipes: the texture's "
                                            "up runs along the object's longest side"),
            ("X", "X", "The texture's up follows the world X axis"),
            ("Y", "Y", "The texture's up follows the world Y axis"),
        ],
        default="Z",
    )
    straighten_grids: BoolProperty(
        name="Straighten grid pieces",
        description="Turn pieces made of a clean grid of quads into perfect rectangles (Follow Active Quads). "
                    "Great for trims, planks and pipes",
        default=True,
    )
    snap_straight: BoolProperty(
        name="Line up nearly-straight pieces",
        description="If a piece's edges are within a few degrees of straight, turn it so they are exactly straight",
        default=True,
    )
    grid_count: IntProperty()

    # Density step.
    density: FloatProperty(
        name="Texel density",
        description="Pixels of texture per metre of surface. Objects with the same density look equally sharp",
        default=512.0, min=1.0, soft_max=4096.0, precision=0, unit="NONE",
        update=_texture_changed,
    )
    density_mode: EnumProperty(
        name="Density mode",
        items=[
            ("MATCH", "Match a density", "Give every piece the same pixels-per-metre, so objects look equally sharp"),
            ("FILL", "Fill the texture", "Let packing scale the pieces to use as much of the texture as possible"),
        ],
        default="MATCH",
    )
    density_others: BoolProperty(
        name="Also the other selected objects",
        description="Give the other selected mesh objects the same texel density",
        default=True,
    )
    density_current: FloatProperty()
    density_spread: FloatProperty()

    # Pack step.
    allow_rotate: BoolProperty(
        name="Allow 90° turns",
        description="Let the packer turn pieces by 90° to fit them tighter. Off keeps 'up' pointing up",
        default=False,
    )
    pack_others: BoolProperty(
        name="Pack the other selected objects too",
        description="Also pack the other selected mesh objects",
        default=True,
    )
    pack_together: BoolProperty(
        name="They share one texture",
        description="Pack all selected objects into the same 0-1 square because they use the same texture. "
                    "Leave off if each object has its own texture",
        default=False,
    )
    pack_exact: BoolProperty(
        name="Tighter packing (exact shapes)",
        description="Pack by the exact outline of each piece instead of its bounding box. Fits irregular pieces "
                    "tighter, but Blender's exact packer can take a long time on some meshes",
        default=False,
    )
    used_percent: FloatProperty()

    # Final step.
    checks: CollectionProperty(type=UVG_Note)
    lightmap_name: StringProperty()
    lightmap_ok: BoolProperty()
    finished: BoolProperty()
    show_lightmap: BoolProperty(name="Lightmap UV for Godot", description="Show the optional lightmap UV (UV2)")
    make_texture: BoolProperty(
        name="Starting texture",
        description="When you press Finish, save a texture file of the chosen size next to your .blend file",
        default=True,
    )
    texture_kind: EnumProperty(
        name="Texture",
        items=TEXTURE_KINDS,
        default="OUTLINES",
    )
    make_material: BoolProperty(
        name="Connect to a material",
        description="Plug the texture into the object's material (Base Color), or make a material if it has none",
        default=True,
    )
    overwrite_texture: BoolProperty(
        name="Replace the existing file",
        description="Draw a fresh texture over the existing file. Anything painted on it is lost",
        default=False,
    )
    texture_file: StringProperty(description="Path of the texture made by Finish")
    lightmap_size: EnumProperty(
        name="Lightmap size",
        description="Rough size the lightmap will be baked at in Godot. Sets the gap between lightmap pieces",
        items=[(str(s), str(s), f"About {s} x {s} lightmap pixels for this object") for s in (128, 256, 512, 1024)],
        default="256",
    )

    # Look step.
    facts: CollectionProperty(type=UVG_Note)
    warnings: CollectionProperty(type=UVG_Note)

    # Folded "more options" boxes.
    adv_analyse: BoolProperty(name="More options")
    adv_seams: BoolProperty(name="More options")
    adv_unwrap: BoolProperty(name="More options")
    adv_quality: BoolProperty(name="More options")
    adv_orient: BoolProperty(name="More options")
    adv_density: BoolProperty(name="More options")
    adv_pack: BoolProperty(name="More options")
    adv_final: BoolProperty(name="More options")

    # ---------------------------------------------------------------------------------------------- helpers
    def step_index(self, step=None):
        return STEP_IDS.index(step or self.step)

    def is_done(self, step):
        return bool(self.done & (1 << STEP_IDS.index(step)))

    def mark_done(self, step):
        """Mark a step finished and every later step as needing a redo (its result is now out of date)."""
        i = STEP_IDS.index(step)
        self.done = (self.done & ((1 << i) - 1)) | (1 << i)

    def reset(self):
        """Forget everything about the previous object. Shared settings (texture size, density, hidden sides)
        are kept."""
        self.target = ""
        self.step = "ANALYSE"
        self.done = 0
        self.analysed = False
        self.finished = False
        self.message = ""
        self.has_report = False
        self.unwrap_method = "RECOMMENDED"
        self.last_method = ""
        self.density_mode = "MATCH"
        self.up_axis = "Z"
        self.allow_rotate = False
        self.pack_together = False
        self.lightmap_name = ""
        self.lightmap_ok = False
        self.overwrite_texture = False
        self.texture_file = ""
        self.groups.clear()
        self.islands.clear()
        self.checks.clear()
        self.facts.clear()
        self.warnings.clear()

    @property
    def tex(self):
        return int(self.texture_size)


classes = (UVG_Note, UVG_Group, UVG_Island, UVG_State)


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.WindowManager.uv_guide = PointerProperty(type=UVG_State)


def unregister():
    del bpy.types.WindowManager.uv_guide
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
