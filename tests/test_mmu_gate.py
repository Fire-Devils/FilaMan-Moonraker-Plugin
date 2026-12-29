"""MMU found by status query only (Rinkhals + ACE Pro) and gate tracking.

Run with the FilaMan backend on PYTHONPATH.
"""

import unittest
from unittest.mock import patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Base, Filament, Location, Manufacturer, Printer, Spool, SpoolStatus
from moonraker_filaman import driver as moonraker


class FakeMoonraker:
    """Moonraker plus the filaman component, as far as the driver sees them."""

    def __init__(self, num_gates=4):
        self.objects = ["extruder", "print_stats"]  # `mmu` is never listed
        self.mmu = None if num_gates is None else {
            "num_gates": num_gates,
            "gate": -1,
            "gate_status": [1] * num_gates,
        }
        self.hub = None  # filament_hub.current_filament
        self.hub_query_fails = False
        self.named_query_fails = False
        self.queries_fail = False
        self.posts_fail = False
        self.active = None
        self.posts = []
        self.queries = []

    async def request(self, method, path, body=None):
        if path == "/server/filaman/spool_id":
            if self.posts_fail:
                raise RuntimeError("post failed")
            self.active = body.get("spool_id")
            self.posts.append(self.active)
            return {"result": {}}
        if path == "/server/filaman/status":
            return {"result": {
                "filaman_connected": True,
                "spool_id": self.active,
                "extruder_spools": {"extruder": self.active},
                "filament_present": {},
            }}
        if path == "/printer/objects/list":
            return {"result": {"objects": self.objects}}
        if path.startswith("/printer/objects/query"):
            self.queries.append(path)
            if self.queries_fail or (self.named_query_fails and "?mmu" in path):
                raise RuntimeError("query failed")
            status = {"print_stats": {"state": "standby"}}
            if self.mmu is not None:
                status["mmu"] = dict(self.mmu)
            if "filament_hub" in path:
                if self.hub_query_fails:
                    raise RuntimeError("query failed")
                if self.hub is not None:
                    status["filament_hub"] = {"current_filament": self.hub}
            return {"result": {"status": status}}
        return {"result": {}}


class MmuGateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(self.engine.dispose)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        session_patch = patch.object(moonraker, "async_session_maker", self.sessions)
        session_patch.start()
        self.addCleanup(session_patch.stop)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with self.sessions() as db:
            manufacturer = Manufacturer(name="Test")
            status = SpoolStatus(key="active", label="Active")
            printer = Printer(name="Kobra", driver_key="moonraker_filaman")
            self.shelf = Location(name="Shelf")
            db.add_all([manufacturer, status, printer, self.shelf])
            await db.flush()
            filament = Filament(manufacturer_id=manufacturer.id, designation="PLA",
                                material_type="PLA", diameter_mm=1.75)
            db.add(filament)
            await db.flush()
            spools = [Spool(filament_id=filament.id, status_id=status.id,
                            location_id=self.shelf.id) for _ in range(3)]
            db.add_all(spools)
            await db.commit()
        self.printer_id = printer.id
        self.a, self.b, self.c = (spool.id for spool in spools)
        self.moonraker = FakeMoonraker()

    async def start(self, **config):
        driver = moonraker.Driver(
            self.printer_id,
            {"moonraker_url": "http://printer.test", "slot_count": 4, **config},
            lambda _event: None,
        )
        driver._request = self.moonraker.request
        await driver.start()
        await driver.stop()  # the tests drive the polls themselves
        return driver

    async def poll(self, driver, gate=None):
        if gate is not None:
            self.moonraker.mmu["gate"] = gate
        await driver.refresh_status()
        await driver._poll_slot_sensor()
        await driver._poll_active_gate()

    async def assign(self, driver, tray, spool_id, unit=1):
        await driver.send_filament_to_tray(unit, tray, {"id": spool_id})

    async def location(self, spool_id):
        async with self.sessions() as db:
            spool = await db.get(Spool, spool_id)
            return (await db.get(Location, spool.location_id)).identifier

    async def printed_from_tray(self):
        """Spool a was printed from tray 0; no gate is selected afterwards."""
        driver = await self.start()
        await self.assign(driver, 0, self.a)
        await self.poll(driver, 0)
        await self.poll(driver, -1)
        self.assertEqual(self.moonraker.active, self.a)
        return driver

    async def assert_back_on_shelf(self, driver, spool_id):
        self.assertIsNone(driver._find_slot("0-0")["spool_id"])
        async with self.sessions() as db:
            spool = await db.get(Spool, spool_id)
            self.assertEqual(spool.location_id, self.shelf.id)
            toolhead = await db.scalar(
                select(Location).where(Location.identifier == "moonraker_1_0-0")
            )
            self.assertIsNone(toolhead)

    async def test_release_without_gate_detaches_the_spool(self):
        driver = await self.printed_from_tray()
        await driver._release_slot("0", "1-0", self.a)
        self.assertIsNone(self.moonraker.active)
        await self.poll(driver)
        await self.assert_back_on_shelf(driver, self.a)

    async def test_replacement_without_gate_detaches_the_spool(self):
        driver = await self.printed_from_tray()
        await self.assign(driver, 0, self.b)
        self.assertIsNone(self.moonraker.active)
        await self.poll(driver)
        await self.assert_back_on_shelf(driver, self.a)

    async def test_failed_detach_is_retried(self):
        for replace in (False, True):
            driver = await self.printed_from_tray()
            self.moonraker.posts_fail = True
            if replace:
                await self.assign(driver, 0, self.b)
            else:
                await driver._release_slot("0", "1-0", self.a)
            await self.poll(driver)
            self.assertEqual(self.moonraker.active, self.a)
            await self.assert_back_on_shelf(driver, self.a)
            self.moonraker.posts_fail = False
            await self.poll(driver)
            self.assertIsNone(self.moonraker.active)
            await self.poll(driver)
            self.assertIsNone(driver._detached_spool_id)
            await self.assert_back_on_shelf(driver, self.a)

    async def test_detached_spool_can_be_assigned_to_the_toolhead(self):
        driver = await self.printed_from_tray()
        self.moonraker.posts_fail = True
        await driver._release_slot("0", "1-0", self.a)
        self.moonraker.posts_fail = False
        await self.assign(driver, 0, self.a, unit=0)
        await self.poll(driver)
        await self.poll(driver)
        self.assertEqual(self.moonraker.active, self.a)
        self.assertEqual(driver._find_slot("0-0")["spool_id"], self.a)
        self.assertEqual(await self.location(self.a), "moonraker_1_0-0")

    def kinds(self, driver):
        return [slot["slot_kind"] for slot in driver._slots]

    async def test_unlisted_mmu_gives_trays_and_sensor(self):
        driver = await self.start()
        self.assertEqual(self.kinds(driver), ["toolhead"] + ["tray"] * 4)
        self.assertEqual(driver._slot_sensor_objects, ["mmu"])
        self.assertEqual(driver._slot_sensor_states_path, "gate_status")

    async def test_configured_sensor_wins(self):
        driver = await self.start(slot_sensor_object="custom",
                                  slot_sensor_states_path="x")
        self.assertEqual(driver._slot_sensor_objects, ["custom"])

    async def test_fallback_query(self):
        self.moonraker.named_query_fails = True
        driver = await self.start()
        self.assertEqual(self.kinds(driver).count("tray"), 4)

    async def test_no_mmu_means_no_trays_and_no_gate_query(self):
        self.moonraker = FakeMoonraker(num_gates=None)
        driver = await self.start()
        self.assertEqual(self.kinds(driver), ["toolhead"])
        self.moonraker.queries.clear()
        await driver._poll_active_gate()
        self.assertEqual(self.moonraker.queries, [])

    async def test_trays_survive_query_error_and_zero_gates(self):
        driver = await self.start()
        await self.assign(driver, 0, self.a)
        self.moonraker.queries_fail = True
        await driver._rediscover()
        self.assertEqual(self.kinds(driver).count("tray"), 4)
        self.moonraker.queries_fail = False
        self.moonraker.mmu.update(num_gates=0, gate_status=[])
        await driver._rediscover()
        self.assertEqual(self.kinds(driver).count("tray"), 4)
        self.assertEqual(driver._find_slot("1-0")["spool_id"], self.a)

    async def test_mmu_appearing_later_adds_trays_sensor_and_assignments(self):
        first = await self.start()
        await self.assign(first, 1, self.a)
        self.moonraker.mmu["num_gates"] = 0
        driver = await self.start()
        self.assertEqual(self.kinds(driver), ["toolhead"])
        self.assertEqual(driver._slot_sensor_objects, [])
        self.moonraker.mmu["num_gates"] = 4
        await driver._rediscover()
        self.assertEqual(driver._slot_sensor_objects, ["mmu"])
        self.assertEqual(driver._find_slot("1-1")["spool_id"], self.a)

    async def test_gate_changes_follow_the_tray(self):
        driver = await self.start()
        await self.assign(driver, 0, self.a)
        await self.assign(driver, 1, self.b)
        self.assertEqual(self.moonraker.posts, [])  # no gate selected yet
        await self.poll(driver, 0)
        await self.poll(driver, 0)
        self.assertEqual(self.moonraker.posts, [self.a])
        for gate in (1, 0, 1):
            await self.poll(driver, gate)
            await self.poll(driver, gate)
        self.assertEqual(self.moonraker.posts, [self.a, self.b, self.a, self.b])
        await self.poll(driver, 2)  # empty tray
        self.assertIsNone(self.moonraker.posts[-1])
        count = len(self.moonraker.posts)
        for gate in (-1, -2, 9):
            await self.poll(driver, gate)
        self.assertEqual(len(self.moonraker.posts), count)
        self.assertIsNone(driver._find_slot("0-0")["spool_id"])
        self.assertEqual(await self.location(self.a), "moonraker_1_1-0")
        self.assertEqual(await self.location(self.b), "moonraker_1_1-1")

    async def test_failed_post_is_retried(self):
        driver = await self.start()
        await self.assign(driver, 0, self.a)
        self.moonraker.posts_fail = True
        with self.assertLogs(moonraker.logger, "WARNING") as logs:
            await self.poll(driver, 0)
            await self.poll(driver, 0)
        self.assertEqual(len(logs.records), 1)
        self.assertTrue(driver._connected)
        self.moonraker.posts_fail = False
        await self.poll(driver, 0)
        self.assertEqual(self.moonraker.posts, [self.a])

    async def test_assignment_redirects_usage_only_for_the_active_tray(self):
        driver = await self.start()
        await self.assign(driver, 0, self.a)
        await self.poll(driver, 0)
        await self.assign(driver, 1, self.b)
        self.assertEqual(self.moonraker.posts, [self.a])
        await self.assign(driver, 0, self.c)
        self.assertEqual(self.moonraker.posts, [self.a, self.c])

    async def test_restart_keeps_the_active_spool_in_its_tray(self):
        driver = await self.start()
        await self.assign(driver, 0, self.a)
        await self.poll(driver, 0)
        restarted = await self.start()
        await self.poll(restarted, 0)
        self.assertEqual(restarted._find_slot("1-0")["spool_id"], self.a)
        self.assertIsNone(restarted._find_slot("0-0")["spool_id"])
        self.assertEqual(await self.location(self.a), "moonraker_1_1-0")

    async def test_tray_to_toolhead_move_survives(self):
        driver = await self.start()
        await self.assign(driver, 0, self.a)
        await self.poll(driver, 0)
        # Once right after the status poll, once more between two polls.
        await self.assign(driver, 0, self.a, unit=0)
        await driver._poll_active_gate()
        await self.poll(driver, 0)
        await self.poll(driver, 0)
        self.assertEqual(self.moonraker.active, self.a)
        self.assertIsNone(driver._find_slot("1-0")["spool_id"])
        self.assertEqual(driver._find_slot("0-0")["spool_id"], self.a)
        self.assertEqual(await self.location(self.a), "moonraker_1_0-0")

    async def hub_driver(self, spools):
        """Driver on a printer with filament_hub; `spools` maps tray to spool."""
        self.moonraker.hub = ""
        driver = await self.start()
        for tray, spool_id in spools.items():
            await self.assign(driver, tray, spool_id)
        self.assertEqual(self.moonraker.posts, [])
        return driver

    async def hub_poll(self, driver, current):
        self.moonraker.hub = current
        await self.poll(driver)

    async def test_filament_hub_wins_over_lost_gate(self):
        driver = await self.hub_driver({3: self.a})
        await self.hub_poll(driver, "0-3")
        self.assertEqual(self.moonraker.posts, [self.a])

    async def test_filament_hub_empty_keeps_the_active_spool(self):
        driver = await self.hub_driver({3: self.a, 2: self.b})
        await self.hub_poll(driver, "0-3")
        await self.hub_poll(driver, "")
        self.assertEqual(self.moonraker.posts, [self.a])
        await self.hub_poll(driver, "0-2")
        self.assertEqual(self.moonraker.posts, [self.a, self.b])

    async def test_filament_hub_sets_spool_when_none_is_active(self):
        driver = await self.hub_driver({0: self.a})
        await self.hub_poll(driver, "0-0")
        await driver._release_slot("0", "1-0", self.a)
        self.assertIsNone(self.moonraker.active)
        await self.hub_poll(driver, "")
        await self.assign(driver, 0, self.b)
        self.assertIsNone(self.moonraker.active)
        await self.hub_poll(driver, "0-0")
        self.assertEqual(self.moonraker.active, self.b)

    async def test_filament_hub_wins_over_stale_gate(self):
        driver = await self.hub_driver({1: self.a, 2: self.b})
        self.moonraker.mmu["gate"] = 1
        await self.hub_poll(driver, "0-2")
        self.assertEqual(self.moonraker.posts, [self.b])

    async def test_filament_hub_query_error_and_unknown_format(self):
        driver = await self.hub_driver({1: self.a})
        self.moonraker.mmu["gate"] = 1
        self.moonraker.hub_query_fails = True
        await self.hub_poll(driver, "0-1")
        self.assertEqual(self.moonraker.posts, [])
        self.moonraker.hub_query_fails = False
        await self.hub_poll(driver, "tray two")
        self.assertEqual(self.moonraker.posts, [self.a])

    async def test_filament_hub_unit_and_slot(self):
        driver = await self.hub_driver({})
        for current, gate in (("1-0", 4), ("0-3", 3), ("", -1)):
            self.moonraker.hub = current
            self.assertEqual(await driver._read_active_gate(), gate)

    async def test_without_filament_hub_no_extra_query_per_poll(self):
        driver = await self.start()
        await self.assign(driver, 0, self.a)
        self.moonraker.queries.clear()
        await self.poll(driver, 0)
        self.assertEqual(self.moonraker.posts, [self.a])
        self.assertEqual([q for q in self.moonraker.queries if "filament_hub" in q], [])


if __name__ == "__main__":
    unittest.main()
