"""Status levels shared by the analyzer, the panels and the node overlay."""

from enum import IntEnum


class Status(IntEnum):
    # Ordered by severity, so max() gives the worst one.
    UNUSED = 0
    INFO = 1
    OK = 2
    LOST_GODOT = 3
    CHANGED = 4
    LOST_EXPORT = 5


LABEL = {
    Status.UNUSED: "Not used",
    Status.INFO: "Note",
    Status.OK: "Reaches Godot",
    Status.LOST_GODOT: "Lost in Godot",
    Status.CHANGED: "Changed",
    Status.LOST_EXPORT: "Lost at export",
}

SHORT = {
    Status.UNUSED: "",
    Status.INFO: "Note",
    Status.OK: "OK",
    Status.LOST_GODOT: "Lost in Godot",
    Status.CHANGED: "Changed",
    Status.LOST_EXPORT: "Lost at export",
}

EXPLAIN = {
    Status.OK: "Reaches Godot as you see it in Blender.",
    Status.CHANGED: "Reaches Godot, but looks or behaves differently there.",
    Status.LOST_GODOT: "Written into the .glb, but Godot 4.6's importer ignores it.",
    Status.LOST_EXPORT: "Never makes it into the .glb file.",
}

ICON = {
    Status.UNUSED: 'BLANK1',
    Status.INFO: 'INFO',
    Status.OK: 'CHECKMARK',
    Status.LOST_GODOT: 'UNLINKED',
    Status.CHANGED: 'ERROR',
    Status.LOST_EXPORT: 'CANCEL',
}

# Default overlay colours (RGBA). Users can change them in the add-on preferences.
COLOR = {
    Status.OK: (0.30, 0.80, 0.42, 0.90),
    Status.CHANGED: (1.00, 0.66, 0.14, 0.95),
    Status.LOST_GODOT: (0.62, 0.50, 1.00, 0.95),
    Status.LOST_EXPORT: (1.00, 0.28, 0.28, 0.95),
    Status.INFO: (0.55, 0.70, 0.95, 0.90),
}

PROBLEMS = (Status.CHANGED, Status.LOST_GODOT, Status.LOST_EXPORT)


def worst(*statuses):
    return max(statuses) if statuses else Status.UNUSED
