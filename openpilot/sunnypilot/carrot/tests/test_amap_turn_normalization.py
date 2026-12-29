#!/usr/bin/env python3
"""Amap IconType -> TMAP turn-code namespace isolation.

The Amap bridge forwards ``com.amap.api.navi.enums.IconType`` as
``guidance_current.turn_type``.  Several codes collide with the TMAP table in
``carrot_serv.NAV_TYPE_MAPPING``; notably Amap 16 (ARRIVED_TUNNEL) used to be
interpreted as TMAP 16 ("turn", "sharp left", 1) and produced phantom left-turn
requests / emergency braking inside the Fengyishan tunnel.

Only the four turn codes verified against route 00000004--ce138826f9
(2 LEFT, 3 RIGHT, 4 LEFT_FRONT, 5 RIGHT_FRONT) are mapped; every other Amap code
fails closed to -1 so it can never arm a maneuver, a stop target or a blinker.
"""

import unittest

from openpilot.sunnypilot.carrot.carrot_navi_cereal import (
  AMAP_ICON_TO_TMAP,
  TURN_SCHEME_AMAP_ICON,
  TURN_SCHEME_TMAP,
  build_carrot_navi_payload,
  normalize_turn_type,
  turn_type_scheme,
)
from openpilot.sunnypilot.carrot.carrot_navi_control import parse_carrot_navi_control
from openpilot.sunnypilot.carrot.carrot_serv import NAV_TYPE_MAPPING, NavTypeMapper

# Amap IconType codes that must never reach a control consumer. 16 is the
# tunnel collision, 9/20 are straight continuations, 65/66 are merge hints,
# 6/7 are fork-like codes with unverified semantics, 8/11/12/14/15 are
# U-turn / roundabout / arrival maneuvers not yet verified on road.
FAIL_CLOSED_AMAP_CODES = (6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 65, 66, 99999, -1, 0, 1)

# Amap code -> expected (maneuver type, modifier, xTurnInfo) after normalisation.
EXPECTED_AMAP_TURNS = {
  2: ("turn", "left", 1),
  3: ("turn", "right", 2),
  4: ("turn", "slight left", 1),
  5: ("turn", "slight right", 2),
}


class TestAmapTurnNormalization(unittest.TestCase):
  def test_amap_turn_codes_map_to_verified_tmap_codes(self) -> None:
    for amap, expected in EXPECTED_AMAP_TURNS.items():
      tmap = normalize_turn_type(amap, TURN_SCHEME_AMAP_ICON)
      self.assertEqual(tmap, AMAP_ICON_TO_TMAP[amap], amap)
      self.assertEqual(NavTypeMapper.resolve(tmap), expected, amap)

  def test_amap_other_codes_fail_closed(self) -> None:
    for code in FAIL_CLOSED_AMAP_CODES:
      self.assertEqual(normalize_turn_type(code, TURN_SCHEME_AMAP_ICON), -1, code)

  def test_no_mapped_code_can_stop_or_lane_change(self) -> None:
    # xTurnInfo 3/4 arm fork lane changes (4 auto-starts on the right), 5/6/7/8
    # produce straight/stop targets. A turn mapping must stay in the city-turn
    # family (1/2) whose only lateral output is a turn desire within the arming
    # distance.
    for amap, tmap in AMAP_ICON_TO_TMAP.items():
      _, _, x_turn_info = NAV_TYPE_MAPPING[tmap]
      self.assertIn(x_turn_info, (1, 2), (amap, tmap, x_turn_info))

  def test_tmap_scheme_passthrough(self) -> None:
    for code in (-1, 3, 5, 6, 7, 9, 12, 13, 16, 65, 1007):
      self.assertEqual(normalize_turn_type(code, TURN_SCHEME_TMAP), code, code)

  def test_scheme_resolution(self) -> None:
    self.assertEqual(turn_type_scheme({}), TURN_SCHEME_TMAP)
    self.assertEqual(turn_type_scheme({"source_tag": "tencent"}), TURN_SCHEME_TMAP)
    self.assertEqual(turn_type_scheme({"source_tag": "amap"}), TURN_SCHEME_AMAP_ICON)
    self.assertEqual(turn_type_scheme({"source_tag": "amap", "turn_type_scheme": TURN_SCHEME_TMAP}),
                     TURN_SCHEME_TMAP)

  def _snapshot(self, turn_type: int, *, scheme: str, present: bool = True) -> dict:
    return {
      "generation": 1,
      "session_id": "sess",
      "source_tag": "amap" if scheme == TURN_SCHEME_AMAP_ICON else "tencent",
      "turn_type_scheme": scheme,
      "connected": True,
      "items": {
        "navigation_status": {
          "present": True, "sequence": 1, "source_timestamp_ms": 0,
          "received_mono_ns": 0, "value": {"off_route": False, "guidance_active": True},
        },
        "guidance_current": {
          "present": present, "sequence": 7, "source_timestamp_ms": 0,
          "received_mono_ns": 0,
          "value": {"distance_m": 1200, "turn_type": turn_type, "road_name": "龙景立交"},
        },
        "guidance_next": {
          "present": present, "sequence": 8, "source_timestamp_ms": 0,
          "received_mono_ns": 0,
          "value": {"distance_m": 2400, "turn_type": turn_type},
        },
      },
    }

  def test_payload_tunnel_and_straight_fail_closed(self) -> None:
    for code in (16, 9, 20, 65, 6, 7, 8, 11):
      payload = build_carrot_navi_payload(self._snapshot(code, scheme=TURN_SCHEME_AMAP_ICON))
      self.assertEqual(payload["guidanceCurrent"]["turnType"], -1, code)
      self.assertEqual(payload["guidanceNext"]["turnType"], -1, code)
      self.assertEqual(payload["guidanceCurrent"]["distanceM"], 1200)
      self.assertEqual(payload["guidanceCurrent"]["roadName"], "龙景立交")
      ctrl = parse_carrot_navi_control(payload)
      self.assertIsNotNone(ctrl)
      assert ctrl is not None
      self.assertEqual(ctrl.current.turn_type, -1)
      self.assertEqual(ctrl.next.turn_type, -1)
      # Downstream NavTypeMapper is the single source of xTurnInfo / ATC decisions.
      self.assertEqual(NavTypeMapper.resolve(ctrl.current.turn_type), ("invalid", "", -1))

  def test_payload_amap_turn_reaches_control_as_tmap_namespace(self) -> None:
    for amap, expected in EXPECTED_AMAP_TURNS.items():
      payload = build_carrot_navi_payload(self._snapshot(amap, scheme=TURN_SCHEME_AMAP_ICON))
      turn_type = payload["guidanceCurrent"]["turnType"]
      self.assertEqual(turn_type, AMAP_ICON_TO_TMAP[amap], amap)
      self.assertEqual(turn_type, payload["guidanceNext"]["turnType"], amap)
      ctrl = parse_carrot_navi_control(payload)
      self.assertIsNotNone(ctrl)
      assert ctrl is not None
      self.assertEqual(NavTypeMapper.resolve(ctrl.current.turn_type), expected, amap)

  def test_tmap_payload_unchanged(self) -> None:
    payload = build_carrot_navi_payload(self._snapshot(12, scheme=TURN_SCHEME_TMAP))
    self.assertEqual(payload["guidanceCurrent"]["turnType"], 12)
    self.assertEqual(NavTypeMapper.resolve(payload["guidanceCurrent"]["turnType"]), ("turn", "left", 1))


if __name__ == "__main__":
  unittest.main()
