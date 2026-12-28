#!/usr/bin/env python3
"""Test _discover_slots: phantom trays must not appear on printers without an AMS.

Methods are EXTRACTED FROM driver.py (ast, by name), not retyped.
Run: python3 tests/test_discover_slots.py [path/to/driver.py]
"""
import ast
import asyncio
import os
import re
import sys
import unittest
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = (
    sys.argv.pop(1)
    if len(sys.argv) > 1 and sys.argv[1].endswith(".py")
    else os.path.join(HERE, "..", "moonraker_filaman", "driver.py")
)
WANTED = {"_has_uncounted_tray_system", "_discover_slots"}

source = open(PATH, encoding="utf-8").read()
tree = ast.parse(source)
cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Driver")
chunks = []
for node in cls.body:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in WANTED:
        chunks.append(ast.get_source_segment(source, node))
assert len(chunks) == len(WANTED), "methods not found in driver.py"


def module_node(name):
    for n in tree.body:
        targets = [n.target] if isinstance(n, ast.AnnAssign) else getattr(n, "targets", [])
        if targets and getattr(targets[0], "id", "") == name:
            return n
    raise AssertionError(f"{name} not found")


qidi = None
for el in module_node("SLOT_SENSOR_PRESETS").value.elts:
    try:
        preset = ast.literal_eval(el)
    except ValueError:
        continue
    if preset.get("match") == "multi_color_controller":
        qidi = preset
assert qidi is not None

ns: dict[str, Any] = {"re": re, "Any": Any, "SLOT_SENSOR_PRESETS": [qidi]}
for name in ("AFC_LANE_PREFIX", "MMU_GATE_PREFIX"):
    ns[name] = ast.literal_eval(module_node(name).value)
exec(ast.get_source_segment(source, next(
    n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_name_matches"
)), ns)
body = "\n\n".join("    " + c.replace("\n", "\n    ") for c in chunks)
exec(
    "import logging\nlogger = logging.getLogger('t')\n"
    f"class Probe:\n{body}\n",
    ns,
)
Probe = ns["Probe"]


class Fake(Probe):
    def __init__(self, objects, slot_count=4, sensor_objects=None,
                 autodetected=False, config_trays=0):
        self.printer_id = 1
        self._slot_targets = {}
        self._mmu_num_gates = 0
        self._slot_count = slot_count
        self._slot_sensor_objects = sensor_objects or []
        self._slot_sensor_autodetected = autodetected
        self._objects = objects
        self._config_trays = config_trays

    async def _probe_mmu(self):
        pass  # covered by test_mmu_gate.py

    async def _discover_objects(self):
        return self._objects

    async def _discover_tray_count_from_config(self):
        return self._config_trays

    async def _discover_afc_lanes(self, objects, extruder_names):
        return {}  # covered by test_afc_lanes.py


def kinds(slots):
    heads = [s for s in slots if s["slot_kind"] == "toolhead"]
    trays = [s for s in slots if s["slot_kind"] == "tray"]
    return len(heads), len(trays)


def run(fake):
    return kinds(asyncio.run(fake._discover_slots()))


class DiscoverSlotsTests(unittest.TestCase):
    def test_snapmaker_u1_four_toolheads_no_trays(self):
        objs = ["extruder", "extruder1", "extruder2", "extruder3", "print_stats"]
        self.assertEqual(run(Fake(objs, slot_count=4)), (4, 0))

    def test_qidi_box_keeps_slot_count_trays(self):
        objs = ["extruder", "multi_color_controller"]
        self.assertEqual(run(Fake(objs, slot_count=4)), (1, 4))

    def test_single_extruder_default_slot_count_only_toolhead(self):
        self.assertEqual(run(Fake(["extruder"])), (1, 0))

    def test_afc_lanes_counted(self):
        objs = ["extruder", "AFC_stepper lane1", "AFC_stepper lane2", "AFC_stepper lane3"]
        self.assertEqual(run(Fake(objs, slot_count=4)), (1, 3))

    def test_explicit_slot_sensor_object_enables_fallback(self):
        fake = Fake(["extruder", "custom_box"], sensor_objects=["custom_box"])
        self.assertEqual(run(fake), (1, 4))

    def test_autodetected_sensor_does_not_enable_fallback(self):
        fake = Fake(["extruder"], sensor_objects=["x"], autodetected=True)
        self.assertEqual(run(fake), (1, 0))


if __name__ == "__main__":
    unittest.main()
