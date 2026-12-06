import unittest
from unittest import mock

from openpilot.system.manager.process_config import (
  _radar_tracks_latched,
  radar_tracks_enabled,
  radar_tracks_disabled,
)


class FakeParams:
  """get_bool stand-in whose value can be rewritten mid-test, like a param
  written behind manager's back (server API, settings UI, adb)."""

  def __init__(self, value=False):
    self.value = value

  def get_bool(self, key):
    return self.value


class TestRadarTracksLatch(unittest.TestCase):
  def setUp(self):
    # reset the module-level latch between tests
    import openpilot.system.manager.process_config as pc
    pc._RADAR_TRACKS_LATCH = None
    self.pc = pc

  def _gates(self, started, p):
    return radar_tracks_enabled(started, p, None), radar_tracks_disabled(started, p, None)

  def test_offroad_write_takes_effect_immediately(self):
    p = FakeParams(False)
    self.assertEqual(self._gates(False, p), (False, False))
    p.value = True
    # still offroad: re-read every pass, the swap happens before going onroad
    self.assertEqual(self._gates(False, p), (False, False))
    self.assertEqual(self._gates(False, p), (False, False))

  def test_onroad_write_is_lazy_until_next_offroad(self):
    p = FakeParams(False)
    self.assertEqual(self._gates(False, p), (False, False))
    # go onroad: latch picks up the current (False) value
    self.assertEqual(self._gates(True, p), (False, True))
    # mid-drive write via any surface: gates stay on the latched decision
    p.value = True
    self.assertEqual(self._gates(True, p), (False, True))
    self.assertEqual(self._gates(True, p), (False, True))
    # back offroad: re-read (gates stay False while offroad), latch now True,
    # then the next onroad pass swaps the publisher
    self.assertEqual(self._gates(False, p), (False, False))
    self.assertEqual(self._gates(True, p), (True, False))

  def test_both_gates_never_run_the_same_stack(self):
    p = FakeParams(True)
    en, dis = self._gates(True, p)
    self.assertTrue(en)
    self.assertFalse(dis)
    # a latch flip must be visible to both gates on the same pass
    self.pc._RADAR_TRACKS_LATCH = False
    en, dis = self._gates(True, p)
    self.assertFalse(en)
    self.assertTrue(dis)

  def test_first_pass_started_without_boot_read_still_latches(self):
    # manager restart onroad: latch is None and started=True, so the current
    # param value is picked up (accepted boundary: the swap happens then)
    p = FakeParams(True)
    self.assertEqual(self._gates(True, p), (True, False))


if __name__ == "__main__":
  unittest.main()
