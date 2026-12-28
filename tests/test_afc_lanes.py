#!/usr/bin/env python3
"""Test standalone AFC lane support (lane->toolhead mapping, push on assign).

Methods are EXTRACTED FROM driver.py (ast, by name), not retyped.
Fixture mirrors the object list of a Creator 5 Pro (OpenCreator, Kalico, AFC).
Run: python3 tests/test_afc_lanes.py [path/to/driver.py]
"""
import ast
import asyncio
import os
import re
import sys
import unittest
from typing import Any
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = (
    sys.argv.pop(1)
    if len(sys.argv) > 1 and sys.argv[1].endswith(".py")
    else os.path.join(HERE, "..", "moonraker_filaman", "driver.py")
)
WANTED = {
    "_discover_slots", "_discover_afc_lanes",
    "_klipper_extruder_from_name", "_push_afc_filament",
}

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


ns: dict[str, Any] = {"re": re, "Any": Any, "quote": quote, "SLOT_SENSOR_PRESETS": []}
for name in ("AFC_LANE_PREFIX", "MMU_GATE_PREFIX",
             "AFC_STANDALONE_LANE_PREFIX", "AFC_STANDALONE_EXTRUDER_PREFIX"):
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

CREATOR5 = (
    ["AFC", "toolhead", "extruder", "extruder1", "extruder2", "extruder3", "print_stats"]
    + [f"AFC_lane extruder{i}" for i in range(4)]
    + [f"AFC_extruder extruder{i}" for i in range(4)]
    + [f"filament_motion_sensor fm_ex{i}" for i in range(4)]
)


def creator5_status(lane_extruder=None, klipper=None):
    """AFC_lane status 'extruder' is the AFC_extruder name; that object's
    'extruder_name' is the real Klipper extruder (extruder0 -> 'extruder')."""
    out = {}
    for i in range(4):
        out[f"AFC_lane extruder{i}"] = {
            "extruder": (lane_extruder or {}).get(i, f"extruder{i}"), "prep": False,
        }
        out[f"AFC_extruder extruder{i}"] = {
            "extruder_name": (klipper or {}).get(i, "extruder" if i == 0 else f"extruder{i}"),
        }
    return out


class Fake(Probe):
    def __init__(self, objects, status=None, afc_sync=True, fail=False):
        self.printer_id = 1
        self._slot_targets = {}
        self._mmu_num_gates = 0
        self._slot_count = 4
        self._slot_sensor_objects = []
        self._slot_sensor_autodetected = False
        self._afc_sync = afc_sync
        self._objects = objects
        self._status = status if status is not None else creator5_status()
        self._fail = fail
        self.posts = []

    @staticmethod
    def _unwrap_result(payload):
        return payload["result"]

    async def _probe_mmu(self):
        pass  # covered by test_mmu_gate.py

    async def _discover_objects(self):
        return self._objects

    async def _discover_tray_count_from_config(self):
        return 0

    def _has_uncounted_tray_system(self, objects):
        return False

    async def _request(self, method, path, body=None):
        if method == "POST":
            if self._fail:
                raise RuntimeError("Moonraker HTTP 400")
            self.posts.append((path, body))
            return {}
        return {"result": {"status": self._status}}


def slots(fake):
    return asyncio.run(fake._discover_slots())


class AfcLaneTests(unittest.TestCase):
    def test_lanes_map_to_toolheads_extruder0_is_extruder(self):
        mapping = {s["toolhead_name"]: s.get("afc_lane") for s in slots(Fake(CREATOR5))}
        self.assertEqual(
            mapping,
            {"extruder": "extruder0", "extruder1": "extruder1",
             "extruder2": "extruder2", "extruder3": "extruder3"},
        )

    def test_no_extra_tray_slots(self):
        result = slots(Fake(CREATOR5))
        self.assertEqual([s["slot_kind"] for s in result], ["toolhead"] * 4)

    def test_status_extruder_field_wins_over_lane_name(self):
        # lane extruder0 reports Klipper extruder2 and vice versa
        status = creator5_status(klipper={0: "extruder2", 2: "extruder"})
        mapping = {s["toolhead_name"]: s.get("afc_lane")
                   for s in slots(Fake(CREATOR5, status=status))}
        self.assertEqual(mapping["extruder2"], "extruder0")
        self.assertEqual(mapping["extruder"], "extruder2")

    def test_fallback_to_lane_name_without_status(self):
        mapping = {s["toolhead_name"]: s.get("afc_lane")
                   for s in slots(Fake(CREATOR5, status={}))}
        self.assertEqual(mapping["extruder"], "extruder0")
        self.assertEqual(mapping["extruder3"], "extruder3")

    def test_ambiguous_mapping_ignored(self):
        status = creator5_status(klipper={1: "extruder"})  # lanes 0 and 1 -> extruder
        mapping = {s["toolhead_name"]: s.get("afc_lane")
                   for s in slots(Fake(CREATOR5, status=status))}
        self.assertIsNone(mapping["extruder"])
        self.assertEqual(mapping["extruder2"], "extruder2")

    def test_no_afc_no_lane_key(self):
        result = slots(Fake(["extruder", "extruder1"]))
        self.assertTrue(all("afc_lane" not in s for s in result))


class PushTests(unittest.TestCase):
    DATA = {"material_type": "PLA", "color": "#ff8800", "remaining_weight_g": 812.4}

    def push(self, fake, slot, data=None):
        asyncio.run(fake._push_afc_filament(slot, data or self.DATA))

    def test_script_content_on_assign(self):
        fake = Fake(CREATOR5)
        self.push(fake, {"afc_lane": "extruder1"})
        self.assertEqual(len(fake.posts), 1)
        path, body = fake.posts[0]
        self.assertEqual(path, "/printer/gcode/script")
        self.assertEqual(
            body["script"].split("\n"),
            ["SET_COLOR LANE=extruder1 COLOR=FF8800",
             "SET_MATERIAL LANE=extruder1 MATERIAL=PLA",
             "SET_WEIGHT LANE=extruder1 WEIGHT=812"],
        )
        self.assertNotIn("SET_SPOOL_ID", body["script"])

    def test_weight_skipped_when_unknown(self):
        fake = Fake(CREATOR5)
        self.push(fake, {"afc_lane": "extruder0"}, {"material_type": "PETG", "color": "00FF00"})
        self.assertNotIn("SET_WEIGHT", fake.posts[0][1]["script"])

    def test_no_gcode_when_sync_disabled(self):
        fake = Fake(CREATOR5, afc_sync=False)
        self.push(fake, {"afc_lane": "extruder1"})
        self.assertEqual(fake.posts, [])

    def test_no_gcode_without_lane(self):
        fake = Fake(CREATOR5)
        self.push(fake, {"toolhead_name": "extruder"})
        self.push(fake, None)
        self.assertEqual(fake.posts, [])

    def test_gcode_failure_does_not_raise(self):
        fake = Fake(CREATOR5, fail=True)
        self.push(fake, {"afc_lane": "extruder1"})  # must not raise


if __name__ == "__main__":
    unittest.main()
