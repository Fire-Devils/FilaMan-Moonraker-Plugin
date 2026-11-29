"""One scale weigh arms several printers; only the first confirmation gets the spool.

Run with the FilaMan backend on PYTHONPATH.
"""

import inspect
import unittest
from functools import partial
from threading import Lock
from unittest.mock import AsyncMock

from moonraker_filaman.driver import Driver


def shared_claim():
    lock = Lock()
    return lock, partial(lock.acquire, False)


class PendingClaimTests(unittest.IsolatedAsyncioTestCase):
    def driver(self, confirm="sensor", slots=None, printer_id=1):
        driver = Driver(
            printer_id,
            {"moonraker_url": "http://printer.test", "auto_assign_confirm": confirm},
            lambda _event: None,
        )
        driver._slots = slots or [
            {"slot_index": "0-0", "slot_kind": "toolhead", "toolhead_name": "extruder"}
        ]
        driver.send_filament_to_tray = AsyncMock()
        self.addCleanup(driver._clear_pending)
        return driver

    def test_core_can_detect_claim_support(self):
        # FilaMan inspects the signature; without it the driver counts as legacy.
        parameter = inspect.signature(Driver.assign_pending_spool).parameters["claim"]
        self.assertIsNone(parameter.default)
        self.assertIn(
            parameter.kind,
            (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            ),
        )

    async def test_second_printer_can_win_and_the_first_drops_its_pending(self):
        _, claim = shared_claim()
        first, second = self.driver(), self.driver(printer_id=2)
        for driver in (first, second):
            await driver.assign_pending_spool(7, {}, claim=claim)
            self.assertIsNotNone(driver._pending)

        await second._complete_pending_assignment("extruder")
        await first._complete_pending_assignment("extruder")

        second.send_filament_to_tray.assert_awaited_once_with(0, 0, {}, spool_id=7)
        first.send_filament_to_tray.assert_not_awaited()
        self.assertIsNone(first._pending)
        self.assertIsNone(first._pending_timer)

    async def test_arming_alone_does_not_use_up_the_claim(self):
        lock, claim = shared_claim()
        await self.driver().assign_pending_spool(7, {}, claim=claim)
        self.assertFalse(lock.locked())

    async def test_unplaceable_confirmations_do_not_use_up_the_claim(self):
        lock, claim = shared_claim()
        driver = self.driver(slots=[{"slot_index": "1-0", "slot_kind": "tray"}])
        await driver.assign_pending_spool(7, {}, claim=claim)

        await driver._complete_pending_assignment("extruder")
        self.assertFalse(lock.locked())
        self.assertIsNotNone(driver._pending)

        # The slot sensor can still confirm it afterwards.
        await driver._complete_pending_assignment(slot_index="1-0")
        self.assertTrue(lock.locked())
        driver.send_filament_to_tray.assert_awaited_once_with(1, 0, {}, spool_id=7)

        other_lock, other_claim = shared_claim()
        await driver.assign_pending_spool(8, {}, slot_index="9-9", claim=other_claim)
        await driver._complete_pending_assignment()
        self.assertFalse(other_lock.locked())

    async def test_timeout_does_not_use_up_the_claim(self):
        lock, claim = shared_claim()
        driver = self.driver()
        await driver.assign_pending_spool(7, {}, claim=claim)
        await driver._pending_timeout_task(0)
        self.assertIsNone(driver._pending)
        self.assertFalse(lock.locked())

    async def test_immediate_takes_the_claim_once(self):
        lock, claim = shared_claim()
        first = self.driver("immediate")
        second = self.driver("immediate", printer_id=2)
        await first.assign_pending_spool(7, {}, claim=claim)
        await second.assign_pending_spool(7, {}, claim=claim)
        self.assertTrue(lock.locked())
        first.send_filament_to_tray.assert_awaited_once()
        second.send_filament_to_tray.assert_not_awaited()

    async def test_off_ignores_the_weigh_and_leaves_the_claim(self):
        lock, claim = shared_claim()
        driver = self.driver("off")
        await driver.assign_pending_spool(7, {}, claim=claim)
        self.assertIsNone(driver._pending)
        self.assertFalse(lock.locked())

    async def test_without_claim_assignment_is_unchanged(self):
        driver = self.driver()
        await driver.assign_pending_spool(7, {})
        await driver._complete_pending_assignment("extruder")
        driver.send_filament_to_tray.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
