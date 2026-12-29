#!/usr/bin/env python3
"""Amap turn codes -> ATC behaviour on a source with no road class.

The Amap 17.05 Horus bridge never publishes ``lane_current``, so ``roadcate``
stays 0 for a whole Amap drive.  These tests pin the two halves of the turn
deceleration path:

  * a full LEFT/RIGHT (Amap 2/3 -> TMAP 12/13) on roadcate 0 uses the urban turn
    target (20 km/h configured) instead of the >= 50 km/h expressway floor;
  * a slight RIGHT/LEFT (Amap 5/4 -> TMAP 1001/1000) keeps the ramp handling;
  * tunnel / straight codes (16, 9, 65) never arm anything.
"""

import unittest

from openpilot.sunnypilot.carrot.carrot_navi_cereal import (
  TURN_SCHEME_AMAP_ICON,
  normalize_turn_type,
)
from openpilot.sunnypilot.carrot.carrot_serv import NAV_TYPE_MAPPING, NavTypeMapper, atc_highway_for
from openpilot.sunnypilot.carrot.tests.test_carrot_atc_stage1 import _make_cs, _make_serv, _make_sm


class TestAtcHighwayFor(unittest.TestCase):
  def test_known_road_classes_unchanged(self):
    self.assertFalse(atc_highway_for(2, "right"))
    self.assertFalse(atc_highway_for(8, "left"))
    # roadcate == 1 is an explicit highway: ramp branch even for a sharp turn
    self.assertTrue(atc_highway_for(1, "right"))
    self.assertTrue(atc_highway_for(1, ""))

  def test_unknown_road_class_full_turn_is_urban(self):
    self.assertFalse(atc_highway_for(0, "left"))
    self.assertFalse(atc_highway_for(0, "right"))
    self.assertFalse(atc_highway_for(0, "  Right "))

  def test_unknown_road_class_slight_or_fork_keeps_ramp_branch(self):
    for modifier in ("slight left", "slight right", "uturn", "sharp left", ""):
      self.assertTrue(atc_highway_for(0, modifier), modifier)


class TestAmapTurnAtc(unittest.TestCase):
  def _run(self, amap_code: int, speed_kph: float, dist: float, roadcate: int = 0):
    tmap = normalize_turn_type(amap_code, TURN_SCHEME_AMAP_ICON)
    nav_type, nav_modifier, x_turn_info = NavTypeMapper.resolve(tmap)
    serv = _make_serv()
    serv.roadcate = roadcate
    serv.nav_type = nav_type
    serv.nav_modifier = nav_modifier
    serv.vehicle_navi_tbt_active = x_turn_info in (1, 2, 3, 4)
    serv.x_dist_to_turn = dist
    highway = atc_highway_for(roadcate, nav_modifier)
    desired, atc_type, atc_speed, _ = serv.update_auto_turn(
      speed_kph, _make_sm(_make_cs(vEgo=speed_kph / 3.6)), x_turn_info, dist, True,
      highway=highway, controlled_access=highway)
    return desired, atc_type, atc_speed, x_turn_info

  def test_amap_right_turn_uses_city_target_and_decelerates(self):
    # 45 km/h approaching an urban right turn 60 m ahead: must already be
    # slowing below the current speed, targeting the configured 20 km/h turn.
    desired, atc_type, atc_speed, x_turn_info = self._run(3, 45.0, 60.0)
    self.assertEqual(x_turn_info, 2)
    self.assertAlmostEqual(atc_speed, 20.0)
    self.assertIn(atc_type, ("turn right", "atc right"))
    self.assertLess(desired, 45.0)

  def test_amap_left_turn_uses_city_target_and_decelerates(self):
    desired, atc_type, atc_speed, x_turn_info = self._run(2, 45.0, 60.0)
    self.assertEqual(x_turn_info, 1)
    self.assertAlmostEqual(atc_speed, 20.0)
    self.assertIn(atc_type, ("turn left", "atc left"))
    self.assertLess(desired, 45.0)

  def test_amap_slight_right_keeps_ramp_floor(self):
    # Amap RIGHT_FRONT (5) is an interchange / off-ramp maneuver: it must not
    # drop to the 20 km/h city turn target.
    desired, _, atc_speed, x_turn_info = self._run(5, 80.0, 200.0)
    self.assertEqual(x_turn_info, 2)
    self.assertGreaterEqual(atc_speed, 50.0)
    self.assertGreater(desired, 20.0)

  def test_known_highway_class_keeps_ramp_floor_for_full_turn(self):
    _, _, atc_speed, _ = self._run(3, 80.0, 200.0, roadcate=1)
    self.assertGreaterEqual(atc_speed, 50.0)

  def test_tunnel_and_straight_arm_nothing(self):
    for code in (16, 9, 65, 20):
      desired, atc_type, atc_speed, x_turn_info = self._run(code, 60.0, 120.0)
      self.assertEqual(x_turn_info, -1, code)
      self.assertEqual(atc_type, "none", code)
      self.assertEqual(atc_speed, 0.0, code)
      self.assertEqual(desired, 250.0, code)

  def test_every_mapped_amap_code_has_a_tmap_definition(self):
    for amap in (2, 3, 4, 5):
      tmap = normalize_turn_type(amap, TURN_SCHEME_AMAP_ICON)
      self.assertIn(tmap, NAV_TYPE_MAPPING, amap)


if __name__ == "__main__":
  unittest.main()
