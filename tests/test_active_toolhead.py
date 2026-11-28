#!/usr/bin/env python3
"""Test active-toolhead mapping; methods are EXTRACTED FROM driver.py (ast)."""
import ast
import asyncio
import os
import unittest
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "..", "moonraker_filaman", "driver.py")
WANTED = {
    "_slot_to_ids", "_slot_extruder", "_poll_active_extruder",
    "_active_toolhead_index", "get_display_state",
}
source = open(PATH, encoding="utf-8").read()
tree = ast.parse(source)
cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Driver")
chunks = []
for node in cls.body:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in WANTED:
        seg = ast.get_source_segment(source, node)
        if node.decorator_list:
            seg = "\n".join(ast.get_source_segment(source, d, padded=False) and "@" + ast.get_source_segment(source, d) for d in node.decorator_list) + "\n" + seg
        chunks.append(seg)
assert len(chunks) == len(WANTED), "methods not found in driver.py"
body = "\n\n".join("    " + c.replace("\n", "\n    ") for c in chunks)
ns: dict[str, Any] = {"Any": Any}
exec("import logging\nlogger = logging.getLogger('t')\n" f"class Probe:\n{body}\n", ns)
Probe = ns["Probe"]


class Fake(Probe):
    def __init__(self, count=3, response=None, error=None):
        self.printer_id = 1
        self._connected = True
        self._printer_state = None
        self._active_extruder = None
        self._slots = [
            {"slot_index": f"0-{i}", "slot_kind": "toolhead",
             "toolhead_name": "extruder" if i == 0 else f"extruder{i}"}
            for i in range(count)
        ]
        self._slots.append({"slot_index": "1-0", "slot_kind": "tray"})
        self._response = response
        self._error = error
        self.requests = 0

    async def _request(self, method, path):
        self.requests += 1
        if self._error:
            raise self._error
        return self._response

    @staticmethod
    def _unwrap_result(payload):
        return payload.get("result", payload)


def reply(extruder, state="standby"):
    return {"result": {"status": {
        "toolhead": {"extruder": extruder}, "print_stats": {"state": state}}}}


def poll(fake):
    asyncio.run(fake._poll_active_extruder())
    return fake._active_toolhead_index()


class ActiveToolheadTests(unittest.TestCase):
    def test_extruder2_maps_to_2(self):
        self.assertEqual(poll(Fake(response=reply("extruder2"))), 2)

    def test_extruder_maps_to_0(self):
        self.assertEqual(poll(Fake(response=reply("extruder"))), 0)

    def test_unknown_name_is_none(self):
        self.assertIsNone(poll(Fake(response=reply("extruder9"))))

    def test_query_error_is_none_without_exception(self):
        fake = Fake(response=None, error=RuntimeError("down"))
        fake._active_extruder = "extruder1"
        self.assertIsNone(poll(fake))

    def test_state_is_cached(self):
        fake = Fake(response=reply("extruder", "printing"))
        poll(fake)
        self.assertEqual(fake._printer_state, "printing")

    def test_single_toolhead_still_reported(self):
        self.assertEqual(poll(Fake(count=1, response=reply("extruder"))), 0)

    def test_display_state_makes_no_request(self):
        fake = Fake(response=reply("extruder1"))
        poll(fake)
        before = fake.requests
        state = asyncio.run(fake.get_display_state())
        self.assertEqual(fake.requests, before)
        self.assertEqual(state, {"connected": True, "state": "standby", "active_toolhead": 1})


if __name__ == "__main__":
    unittest.main()
