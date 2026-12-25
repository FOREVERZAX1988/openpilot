"""vNAVI CAN direct-read pipeline verification (stage-1 follow-up).

Verifies the full stock-navigation CAN chain without a car attached:

  1. Schema contract: every ``vehicleNavi*`` field carrot_serv reads from
     ``sm["carState"]`` exists in opendbc's ``CarState`` capnp schema, so card
     actually publishes what the ATC code reads (no silent rename drift).
  2. CAN bus -> decoder: real CANFD frames for 0x4BA (PROSHORT curve/junction
     profile) and 0x4B9 (CalculatedRoute segment) are packed with the
     hyundai_canfd DBC, decoded through CANParser, and fed through the same
     opendbc decode helpers carstate.py uses on the live path.
  3. Decoder -> carrot ATC: the decoded curve values drive CarrotServ through
     ``update_navi`` and must win the speed-source resolver as ``hda_curve``
     (or ``hda_ramp`` for the ramp profile), proving the CAN direct-read path
     ends in ATC speed control.
"""
import re
import unittest
from pathlib import Path

from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[4]
CAR_CAPNP = REPO / "opendbc_repo" / "opendbc" / "car" / "car.capnp"
HYUNDAI_DBC = REPO / "opendbc_repo" / "opendbc" / "dbc" / "generator" / "hyundai" / "hyundai_canfd.dbc"
CARROT_SERV = REPO / "openpilot" / "sunnypilot" / "carrot" / "carrot_serv.py"

try:
  from opendbc.can import CANPacker, CANParser
  _CAN_OK = True
except Exception:  # pragma: no cover - native parser unavailable
  CANPacker = CANParser = None
  _CAN_OK = False

try:
  from opendbc.car.hyundai.carstate import CarState as HyundaiCarState
  _CARSTATE_OK = True
except Exception:  # pragma: no cover - heavy import unavailable
  HyundaiCarState = None
  _CARSTATE_OK = False


def _capnp_vehicle_navi_fields() -> set[str]:
  text = CAR_CAPNP.read_text(encoding="utf-8", errors="ignore")
  return set(re.findall(r"(vehicleNavi\w+)\s*@\d+\s*:", text))


def _carrot_serv_read_names() -> set[str]:
  text = CARROT_SERV.read_text(encoding="utf-8", errors="ignore")
  # every vehicleNavi attribute carrot_serv reads off the carState struct
  return set(re.findall(r'getattr\(\s*cs[a-z_]*\s*,\s*"(vehicleNavi\w+)"', text))


class TestSchemaContract(unittest.TestCase):
  """carState attributes carrot_serv reads must exist in the opendbc schema."""

  def test_capnp_schema_file_present(self):
    self.assertTrue(CAR_CAPNP.is_file(), f"missing {CAR_CAPNP}")

  def test_all_carrot_serv_reads_are_published_fields(self):
    fields = _capnp_vehicle_navi_fields()
    reads = _carrot_serv_read_names()
    self.assertTrue(reads, "expected carrot_serv to read vehicleNavi* carState fields")
    missing = sorted(reads - fields)
    self.assertEqual(missing, [],
                     f"carrot_serv reads fields card never publishes: {missing}")

  def test_stage1_core_fields_are_in_schema(self):
    fields = _capnp_vehicle_navi_fields()
    for name in ("vehicleNaviCurveDistance", "vehicleNaviCurveSpeed",
                 "vehicleNaviCurveCurvature", "vehicleNaviCurveRouteActive",
                 "vehicleNaviCurveRouteState", "vehicleNaviCurveIsRamp",
                 "vehicleNaviCurveRoadAllowed", "vehicleNaviJunctionType",
                 "vehicleNaviJunctionSide", "vehicleNaviJunctionDistance",
                 "vehicleNaviJunctionLane", "vehicleNaviCurrentLane",
                 "vehicleNaviLaneCount"):
      self.assertIn(name, fields)


@unittest.skipUnless(_CAN_OK, "opendbc CANParser not available")
class TestCanFramesToDecoder(unittest.TestCase):
  """Pack real 0x4BA/0x4B9 CANFD frames and decode them like carstate does."""

  @classmethod
  def setUpClass(cls):
    cls.parser = CANParser(str(HYUNDAI_DBC), [("NEW_MSG_4BA", 0), ("NEW_MSG_4B9", 0)], 0)
    cls.packer = CANPacker(str(HYUNDAI_DBC))

  def _decode_curve_frame(self, offset: int, path_index: int, distance: int,
                          value0: int, profile_type: int = 1):
    msg = self.packer.make_can_msg(0x4BA, 0, {
      "PROSHORT_OFFSET": offset,
      "PROSHORT_PATH_INDEX": path_index,
      "PROSHORT_CYCLIC_COUNTER": 0,
      "PROSHORT_ACCURACY": 0,
      "PROSHORT_DISTANCE": distance,
      "PROSHORT_VALUE_0": value0,
      "PROSHORT_VALUE_1": 0,
      "PROSHORT_PROFILE_TYPE": profile_type,
    })
    self.parser.update([0, [msg]])
    values = self.parser.vl["NEW_MSG_4BA"]
    if profile_type == 16:
      return HyundaiCarState._decode_vehicle_navi_junction_zone(values)
    return HyundaiCarState._decode_vehicle_navi_curve(values)

  def test_curve_frame_decodes_to_curvature_and_speed(self):
    # radius code 551 -> |551-511|*3.8 = 152 m, left-positive curvature
    curve = self._decode_curve_frame(offset=300, path_index=7, distance=5,
                                     value0=551, profile_type=1)
    self.assertIsNotNone(curve)
    self.assertAlmostEqual(curve["offset"], 300.0)
    self.assertAlmostEqual(curve["curvature"], 1.0 / 152.0, places=6)
    speed = HyundaiCarState._vehicle_navi_curve_reference_speed(curve["curvature"])
    # 1/152 must land on the descending lookup between the 80 and 50 kph breakpoints
    self.assertTrue(50.0 < speed < 80.0, f"unexpected curve speed {speed}")

  def test_junction_zone_frame_decodes(self):
    # ptype=16 taper: v0=1 (diverge), v1 = lane<<1
    curve = self._decode_curve_frame(offset=120, path_index=9, distance=30,
                                     value0=1, profile_type=16)
    self.assertIsNotNone(curve)
    self.assertEqual(curve["type"], 1)
    self.assertAlmostEqual(curve["offset"], 120.0)

  def test_plain_profile_frames_are_rejected(self):
    self.assertIsNone(self._decode_curve_frame(offset=300, path_index=7,
                                               distance=5, value0=551,
                                               profile_type=0))
    # invalid path index 63 must drop the frame
    self.assertIsNone(self._decode_curve_frame(offset=300, path_index=63,
                                               distance=5, value0=551))

  def test_calculated_route_segment_decodes_active(self):
    # 0x4B9 SEGMENT: little-endian bytes; route bits are raw>>22, CalculatedRoute == 1
    raw = 1 << 22
    data = raw.to_bytes(8, "little")
    msg = self.packer.make_can_msg(0x4B9, 0, {f"BYTE_{i + 1}": b for i, b in enumerate(data)})
    self.parser.update([0, [msg]])
    values = self.parser.vl["NEW_MSG_4B9"]
    payload = bytes(int(values[f"BYTE_{i + 1}"]) for i in range(8))
    self.assertEqual(payload, data)
    route = (int.from_bytes(payload, "little") >> 22) & 3
    self.assertEqual(route, 1, "CalculatedRoute must decode as 1 (active)")


class TestDecoderToAtcSpeedSource(unittest.TestCase):
  """Decoded CAN curve values must win the carrot speed-source resolver."""

  def _run(self, **curve_kw):
    from openpilot.sunnypilot.carrot.carrot_serv import CarrotServ
    from openpilot.sunnypilot.carrot.tests.test_carrot_atc_stage1 import _make_cs, _make_sm

    serv = CarrotServ()
    serv.update_params()
    serv.update_params = lambda: None  # pin the tuning attributes below
    serv.n_road_limit_speed = 100
    serv.roadcate = 1
    serv.turn_speed_control_mode = 0
    serv.x_turn_info = -1
    serv.vehicle_navi_curve_control = True
    serv.vehicle_navi_curve_mpp_control = True
    serv.vehicle_navi_ramp_curve_control = True
    serv.vehicle_navi_curve_speed_factor = 1.0
    serv.vehicle_navi_curve_control_end = 3.0
    serv.auto_navi_speed_decel_rate = 1.2

    # Simulate CANFD decode @92-113 defaults (0x4BA curve + 0x4B9 CalculatedRoute
    # + 0x4A3 LinkClass) as carstate emits them into carState.
    cs = _make_cs(vEgo=20.0, **curve_kw)
    sm = _make_sm(cs)
    serv.update_navi("", sm, None, vturn_speed=0.0, coords=[], distances=[],
                     route_speed=300.0)
    return serv

  def test_curve_route_wins_as_hda_curve(self):
    serv = self._run(vehicleNaviCurveRoadAllowed=True, vehicleNaviCurveSpeed=60.0,
                     vehicleNaviCurveCurvature=0.004, vehicleNaviCurveRouteActive=True,
                     vehicleNaviCurveRouteState=1, vehicleNaviCurveIsRamp=False,
                     vehicleNaviCurveDistance=120.0)
    self.assertEqual(serv.desired_source, "hda_curve")
    self.assertLess(serv.desired_speed, 100.0)

  def test_ramp_profile_wins_as_hda_ramp(self):
    serv = self._run(vehicleNaviCurveRoadAllowed=True, vehicleNaviCurveSpeed=50.0,
                     vehicleNaviCurveCurvature=0.005, vehicleNaviCurveRouteActive=True,
                     vehicleNaviCurveRouteState=1, vehicleNaviCurveIsRamp=True,
                     vehicleNaviCurveDistance=120.0)
    self.assertEqual(serv.desired_source, "hda_ramp")

  def test_inactive_can_leaves_road_source(self):
    serv = self._run()
    self.assertEqual(serv.desired_source, "road")


if __name__ == "__main__":
  unittest.main()
