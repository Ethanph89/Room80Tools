"""Godot import rules, loaded from godot_rules/*.json (shared data so a future Godot plugin can reuse it)."""

import json
import os

_DIR = os.path.join(os.path.dirname(__file__), "godot_rules")
_cache = {}

DEFAULT = "godot_4_6"


def load(rules_id=DEFAULT):
    if rules_id not in _cache:
        with open(os.path.join(_DIR, rules_id + ".json"), encoding="utf-8") as f:
            _cache[rules_id] = json.load(f)
    return _cache[rules_id]


def extension(rules, name):
    return rules.get("material_extensions", {}).get(name, {"imported": False, "hint": ""})


def imported(rules, name):
    return bool(extension(rules, name).get("imported"))


def hint(rules, name):
    return extension(rules, name).get("hint", "")


def label(rules):
    return rules.get("label", "Godot")
