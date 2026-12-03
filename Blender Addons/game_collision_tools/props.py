# SPDX-License-Identifier: GPL-3.0-or-later
"""Settings stored on objects and scenes.

These are saved in the .blend on purpose: collision is part of the asset and
should travel with the file.
"""

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, PointerProperty

SHAPE_ITEMS = [
    ('BOX', "Box", "A box. The cheapest, most stable shape", 'MESH_CUBE', 0),
    ('SPHERE', "Sphere", "A ball. Cheap; rolls", 'MESH_UVSPHERE', 1),
    ('CAPSULE', "Capsule", "A cylinder with rounded ends. Good for characters, limbs, poles", 'MESH_CAPSULE', 2),
    ('CYLINDER', "Cylinder", "A flat-ended cylinder. Good for barrels and pillars", 'MESH_CYLINDER', 3),
    ('CONVEX', "Convex hull", "A shrink-wrapped shape with no dents. Works on anything, "
     "including moving bodies", 'MESH_ICOSPHERE', 4),
    ('TRIMESH', "Triangle mesh", "The exact triangles. Only for things that never move "
     "(floors, walls, level geometry)", 'MESH_DATA', 5),
]
SHAPE_LABELS = {item[0]: item[1] for item in SHAPE_ITEMS}

BODY_ITEMS = [
    ('STATIC', "Static", "Never moves: walls, floors, props that stay put. "
     "Becomes a StaticBody3D in Godot", 'LOCKED', 0),
    ('KINEMATIC', "Animated", "Moves only when animated or moved by code, and pushes things out of its way: "
     "doors, lifts, moving platforms. Becomes an AnimatableBody3D in Godot", 'ANIM', 1),
    ('DYNAMIC', "Physics", "Simulated: falls, tumbles and gets knocked about: crates, barrels, debris. "
     "Becomes a RigidBody3D in Godot", 'PHYSICS', 2),
    ('TRIGGER', "Trigger area", "Blocks nothing; notices when things enter or leave: pickups, "
     "checkpoints, kill zones. Becomes an Area3D in Godot", 'GHOST_ENABLED', 3),
]
BODY_LABELS = {item[0]: item[1] for item in BODY_ITEMS}
GODOT_NODE = {'STATIC': "StaticBody3D", 'KINEMATIC': "AnimatableBody3D",
              'DYNAMIC': "RigidBody3D", 'TRIGGER': "Area3D"}


class GCT_ObjectSettings(bpy.types.PropertyGroup):
    role: EnumProperty(
        name="Role",
        items=[('NONE', "Normal object", "Not a collision shape"),
               ('SHAPE', "Collision shape", "Invisible in the game; defines collision for its parent object")],
        default='NONE',
    )
    shape: EnumProperty(name="Shape", items=SHAPE_ITEMS, default='CONVEX',
                        description="What kind of collision shape Godot gets for this object")
    body_type: EnumProperty(name="Body type", items=BODY_ITEMS, default='STATIC',
                            description="How this object behaves in the game")
    mass: FloatProperty(name="Mass", default=1.0, min=0.001, soft_max=1000.0, unit='MASS',
                        description="Weight in kilograms. Only used by Physics bodies")
    center_of_mass: EnumProperty(
        name="Balance point",
        items=[('AUTO', "From collision", "Work out the balance point from the collision shapes "
                "(what Godot does by default)"),
               ('ORIGIN', "Object origin", "Use the object's origin as the balance point")],
        default='AUTO',
        description="Where the object balances (its centre of mass). Only used by Physics bodies",
    )


class GCT_SceneSettings(bpy.types.PropertyGroup):
    export_enabled: BoolProperty(
        name="Export collision",
        default=True,
        description="Add collision to glTF exports (File > Export > glTF 2.0). "
                    "Godot 4 reads it automatically and builds the physics bodies",
    )


classes = (GCT_ObjectSettings, GCT_SceneSettings)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Object.game_collision = PointerProperty(type=GCT_ObjectSettings)
    bpy.types.Scene.game_collision = PointerProperty(type=GCT_SceneSettings)


def unregister():
    del bpy.types.Scene.game_collision
    del bpy.types.Object.game_collision
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
