"""Stage-1 vNAVI ATC port tests: ramp decel, units, junction display, assist.

Covers the pieces the task pins down:
  * CarrotManSP speed fields are m/s (atcSpeed / routeSpeed km/h->m/s fix)
  * update_auto_turn fork/off-ramp speed selection per display type / nav type
  * _atc_confirmed_exit_taper gating
  * _vehicle_navi_junction_display phone-navi fallback
  * speed_n_sources: vehicle curve + road-graph ramp sources win correctly
  * JunctionAssist accel-cap gating in carrot_functions
"""
import unittest
from types import SimpleNamespace

# NOTE: carrot modules are imported lazily inside the tests. A module-level
# import of carrot_man binds its Params at collection time, which defeats
# test_carrot_man's sys.modules stub isolation for every test that runs after
# this file in the same process (alphabetical discovery order).

ATC_ADAPTIVE_MIN_KPH = 50.0
ATC_APPROACH_LATCH_DIST_M = 400.0


class _FakeCS(SimpleNamespace):
  """carState stand-in with the fields the carrot_serv ATC paths touch."""


def _make_cs(**kw):
  base = dict(
    vEgo=25.0, vCruise=0.0, gasPressed=False, brakePressed=False, canValid=True,
    steeringPressed=False, steeringTorque=0.0, steeringAngleDeg=0.0,
    speedLimit=0.0, speedLimitDistance=0.0, speedBumpDistance=0.0,
    schoolZoneActive=False, vehicleNaviActive=False, vehicleNaviSpeed=0.0,
    vehicleNaviSectionActive=False,
    vehicleNaviCurveRoadAllowed=False, vehicleNaviCurveSpeed=0.0,
    vehicleNaviCurveCurvature=0.0, vehicleNaviCurveRouteActive=False,
    vehicleNaviCurveRouteState=3, vehicleNaviCurveIsRamp=False,
    vehicleNaviCurveDistance=0.0,
    vehicleNaviJunctionType=0, vehicleNaviJunctionSide=0,
    vehicleNaviJunctionDistance=0.0, vehicleNaviCurrentLane=0,
    vehicleNaviLaneCount=0, vehicleNaviJunctionLane=0,
  )
  base.update(kw)
  return _FakeCS(**base)


class _FakeSM:
  """SubMaster stand-in: special methods must live on the type, not the instance."""

  def __init__(self, payload, alive=None, valid=None, seen=None, recv_time=None):
    self._payload = payload
    self.alive = alive if alive is not None else {"carState": True}
    self.valid = valid if valid is not None else {"carState": True}
    self.seen = seen
    self.recv_time = recv_time

  def __getitem__(self, key):
    return self._payload


def _make_sm(cs=None) -> _FakeSM:
  return _FakeSM(cs if cs is not None else _make_cs())


def _make_serv(**param_kw):
  from openpilot.sunnypilot.carrot.carrot_serv import CarrotServ
  serv = CarrotServ()
  serv.update_params()
  # Deterministic decel rate + cp-nominal fork tuning (the registered store
  # defaults are device-dependent via nav_params.json / the params catalog).
  serv.auto_navi_speed_decel_rate = 1.2
  serv.auto_turn_control_speed_turn = 20
  serv.auto_turn_control_turn_end = 6
  serv.auto_curve_speed_lower_limit = 30
  serv.map_turn_speed_factor = 1.0
  serv.auto_fork_dist_offset = 30
  serv.auto_do_fork_blinker_dist = 15
  serv.auto_do_fork_nav_dist = 15
  serv.auto_do_fork_decal_dist = 20
  serv.auto_fork_decal_rate = 0.8
  serv.auto_fork_speed_min = 45
  serv.auto_keep_fork_speed = 5
  serv.vehicle_navi_curve_control_end = 3.0
  # cp registered defaults (params_keys.h): mpp + ramp on, plain curve control off.
  serv.vehicle_navi_curve_mpp_control = True
  serv.vehicle_navi_ramp_curve_control = True
  serv.vehicle_navi_curve_control = False
  for key, value in param_kw.items():
    setattr(serv, key, value)
  return serv


class TestSpeedFieldUnits(unittest.TestCase):
  """CarrotManSP.atcSpeed / routeSpeed are m/s fields; carrot computes km/h."""

  def test_atc_speed_conversion(self):
    from openpilot.sunnypilot.carrot.carrot_man import _atc_speed_ms
    self.assertAlmostEqual(_atc_speed_ms(72.0), 20.0)
    self.assertAlmostEqual(_atc_speed_ms(36.0), 10.0)
    self.assertEqual(_atc_speed_ms(0.0), 0.0)
    self.assertEqual(_atc_speed_ms(-5.0), 0.0)  # negative stays "no value"

  def test_route_speed_conversion_and_sentinel(self):
    from openpilot.sunnypilot.carrot.carrot_man import _route_speed_ms
    self.assertAlmostEqual(_route_speed_ms(108.0), 30.0)
    self.assertEqual(_route_speed_ms(300.0), 0.0)  # "no route" sentinel
    self.assertEqual(_route_speed_ms(0.0), 0.0)

  def test_route_speed_below_sentinel_publishes(self):
    from openpilot.sunnypilot.carrot.carrot_man import _route_speed_ms
    self.assertAlmostEqual(_route_speed_ms(299.0), 299.0 / 3.6)


class TestUpdateAutoTurnForkSpeeds(unittest.TestCase):
  def _serv(self):
    serv = _make_serv()
    serv.n_road_limit_speed = 100
    serv.roadcate = 2  # city fork offsets (30 m) so the fork arms inside 400 m
    serv.vehicle_navi_tbt_active = True
    serv.nav_type = ""
    serv.x_dist_to_turn = 350  # update_navi sets this before calling update_auto_turn
    return serv

  def test_fork_without_ramp_data_keeps_mainline_speed(self):
    # cp semantics: a plain freeway fork without an armed ramp profile keeps
    # the mainline limit (max(road, adaptive)); the slowdown must come from
    # ramp curves or the off-ramp exit classification, not from the fork alone.
    serv = self._serv()
    sm = _make_sm()
    speed, atype, atc_speed, _ = serv.update_auto_turn(100.0, sm, 3, 350.0, True,
                                                       highway=True, controlled_access=True)
    self.assertEqual(atype, "atc left")
    self.assertAlmostEqual(atc_speed, 100.0)

  def test_fork_slowdown_from_ramp_json(self):
    # Road-graph ramp curves (stage 2b) stand in for the stock ramp profile.
    serv = self._serv()
    serv.vehicle_navi_ramp_curve_control = True
    serv.map_ramp_curves = [(250.0, 60.0)]  # 250 m ahead, radius 60 m -> ~55 kph
    sm = _make_sm()
    speed, atype, atc_speed, _ = serv.update_auto_turn(100.0, sm, 4, 350.0, True,
                                                       highway=True, controlled_access=True)
    self.assertEqual(atype, "atc right")
    self.assertLess(atc_speed, 100.0)
    self.assertGreater(atc_speed, 40.0)

  def test_fork_off_ramp_exit_takes_below_road_limit(self):
    serv = self._serv()
    serv.nav_type = "off ramp"  # phone navi off-ramp maps below the mainline limit
    sm = _make_sm()
    speed, atype, atc_speed, _ = serv.update_auto_turn(100.0, sm, 4, 350.0, True,
                                                       highway=True, controlled_access=True)
    self.assertEqual(atype, "atc right")
    self.assertAlmostEqual(atc_speed, 80.0)  # adaptive, not max(road, adaptive)

  def test_fork_ramp_curve_sets_fork_speed(self):
    serv = self._serv()
    serv.vehicle_navi_ramp_curve_control = True
    cs = _make_cs(vehicleNaviCurveRoadAllowed=True, vehicleNaviCurveSpeed=50.0,
                  vehicleNaviCurveCurvature=0.005, vehicleNaviCurveRouteState=2,
                  vehicleNaviCurveIsRamp=True, vehicleNaviCurveDistance=450.0)
    sm = _make_sm(cs)
    approach = 100.0
    serv._atc_approach_speed(4, 400.0, approach, True)
    speed, _, atc_speed, _ = serv.update_auto_turn(approach, sm, 4, 350.0, True,
                                                   highway=True, controlled_access=True)
    # ramp target 50 km/h at 300 m ahead of the TBT point -> fork speed keeps
    # most of the approach but must not exceed the curve-limited reach
    self.assertLess(atc_speed, 80.0)
    self.assertGreater(atc_speed, 40.0)

  def test_fork_left_mainline_latch_cancels_slowdown(self):
    serv = self._serv()
    cs = _make_cs(vehicleNaviJunctionType=1, vehicleNaviJunctionSide=2,
                  vehicleNaviJunctionDistance=100.0)
    sm = _make_sm(cs)
    serv.atc_keep_mainline = [3, 350.0, True]  # latched: diverging road on the right
    speed, _, _, _ = serv.update_auto_turn(100.0, sm, 3, 350.0, True,
                                           highway=True, controlled_access=True)
    self.assertAlmostEqual(speed, 250.0)

  def test_approach_speed_latches_inside_window(self):
    serv = self._serv()
    approach, road = serv._atc_approach_speed(3, ATC_APPROACH_LATCH_DIST_M + 100, 100.0, True)
    self.assertAlmostEqual(approach, 100.0)
    # now decelerating inside the latch window: the approach speed must not chase down
    approach, road = serv._atc_approach_speed(3, 300.0, 60.0, True)
    self.assertAlmostEqual(approach, 100.0)
    approach, _ = serv._atc_approach_speed(3, 200.0, 40.0, True)
    self.assertAlmostEqual(approach, 100.0)

  def test_display_type_off_ramp_list(self):
    serv = self._serv()
    serv.vehicle_navi_tbt_display_type = 0xA4  # stock/CarPlay off-ramp exit
    sm = _make_sm()
    _, _, atc_speed, _ = serv.update_auto_turn(100.0, sm, 4, 350.0, True,
                                               highway=True, controlled_access=True)
    self.assertAlmostEqual(atc_speed, 80.0)


class TestConfirmedExitTaper(unittest.TestCase):
  def _serv(self):
    serv = _make_serv()
    serv.vehicle_navi_tbt_active = True
    return serv

  def test_confirmed_taper(self):
    serv = self._serv()
    cs = _make_cs(canValid=True, vehicleNaviCurveIsRamp=True,
                  vehicleNaviCurveRoadAllowed=True, vehicleNaviCurveSpeed=50.0,
                  vehicleNaviCurveCurvature=0.005, vehicleNaviCurveRouteState=2,
                  vehicleNaviCurveDistance=400.0,
                  vehicleNaviJunctionType=1, vehicleNaviJunctionSide=2,
                  vehicleNaviJunctionDistance=150.0,
                  vehicleNaviCurrentLane=2, vehicleNaviLaneCount=3,
                  vehicleNaviJunctionLane=3)
    self.assertTrue(serv._atc_confirmed_exit_taper(cs, 4, 200.0))

  def test_gap_too_large_rejected(self):
    serv = self._serv()
    cs = _make_cs(canValid=True, vehicleNaviCurveIsRamp=True,
                  vehicleNaviCurveRoadAllowed=True, vehicleNaviCurveSpeed=50.0,
                  vehicleNaviCurveCurvature=0.005, vehicleNaviCurveRouteState=3,
                  vehicleNaviCurveDistance=400.0,
                  vehicleNaviJunctionType=1, vehicleNaviJunctionSide=2,
                  vehicleNaviJunctionDistance=500.0)
    self.assertFalse(serv._atc_confirmed_exit_taper(cs, 4, 200.0))

  def test_requires_can_data(self):
    serv = self._serv()
    cs = _make_cs(canValid=False)
    self.assertFalse(serv._atc_confirmed_exit_taper(cs, 4, 200.0))
    self.assertFalse(serv._atc_confirmed_exit_taper(None, 4, 200.0))


class TestJunctionDisplay(unittest.TestCase):
  def test_phone_tbt_fork_fallback(self):
    serv = _make_serv()
    serv.x_turn_info = 4
    serv.x_dist_to_turn = 320
    jtype, jside, jdist = serv._vehicle_navi_junction_display(_make_cs())
    self.assertEqual((jtype, jside, jdist), (1, 2, 320))

  def test_no_maneuver_means_no_junction(self):
    serv = _make_serv()
    serv.x_turn_info = -1
    jtype, _, _ = serv._vehicle_navi_junction_display(_make_cs())
    self.assertEqual(jtype, 0)

  def test_can_junction_wins(self):
    serv = _make_serv()
    serv.x_turn_info = -1
    cs = _make_cs(vehicleNaviJunctionType=2, vehicleNaviJunctionSide=1,
                  vehicleNaviJunctionDistance=80.0)
    jtype, jside, jdist = serv._vehicle_navi_junction_display(cs)
    self.assertEqual((jtype, jside, jdist), (2, 1, 80))


class TestRampCurveSources(unittest.TestCase):
  def test_curve_speed_for_radius(self):
    from openpilot.sunnypilot.carrot.carrot_serv import curve_speed_for_radius
    # radius 400 m lands on the 1/440..1/360 slope between 110 and 100 km/h
    self.assertTrue(90.0 < curve_speed_for_radius(400.0) < 115.0)
    self.assertAlmostEqual(curve_speed_for_radius(30.0), 15.0)  # 1/30 breakpoint

  def test_map_ramp_curve_speed_empty_is_no_limit(self):
    serv = _make_serv()
    serv.map_ramp_curves = []
    self.assertAlmostEqual(serv._map_ramp_curve_speed(), 250.0)

  def test_map_ramp_curve_speed_applies_decel(self):
    serv = _make_serv()
    serv.map_ramp_curves = [(50.0, 40.0), (150.0, 60.0)]
    speed = serv._map_ramp_curve_speed()
    # the near curve targets ~46 kph at 1.2 m/s^2 and 3 s completion margin
    self.assertTrue(40.0 <= speed <= 60.0)

  def test_curve_source_wins_in_update_navi(self):
    serv = _make_serv()
    serv.n_road_limit_speed = 100
    serv.roadcate = 1
    serv.turn_speed_control_mode = 0  # keep the vturn/route candidates out of this test
    serv.x_turn_info = -1
    serv.vehicle_navi_curve_control = True
    serv.update_params = lambda: None  # freeze the tuning attributes above
    cs = _make_cs(vehicleNaviCurveRoadAllowed=True, vehicleNaviCurveSpeed=60.0,
                  vehicleNaviCurveCurvature=0.004, vehicleNaviCurveRouteActive=True,
                  vehicleNaviCurveRouteState=1, vehicleNaviCurveIsRamp=False,
                  vehicleNaviCurveDistance=120.0, vEgo=20.0)
    sm = _make_sm(cs)
    sm.alive["navInstruction"] = False
    sm.valid["navInstruction"] = False
    serv.update_navi("", sm, None, vturn_speed=0.0, coords=[], distances=[],
                     route_speed=300.0)
    # 60 km/h curve target 120 m ahead: the curve source must win the resolver.
    self.assertEqual(serv.desired_source, "hda_curve")
    # calculate_current_speed adds the completion-margin allowance (76 > 60);
    # it must still be well under the 100 km/h road limit.
    self.assertLess(serv.desired_speed, 100.0)

  def test_ramp_label_when_curve_is_ramp(self):
    serv = _make_serv()
    serv.n_road_limit_speed = 100
    serv.roadcate = 1
    serv.turn_speed_control_mode = 0
    serv.x_turn_info = -1
    serv.vehicle_navi_curve_control = True
    serv.update_params = lambda: None  # freeze the tuning attributes above
    cs = _make_cs(vehicleNaviCurveRoadAllowed=True, vehicleNaviCurveSpeed=50.0,
                  vehicleNaviCurveCurvature=0.005, vehicleNaviCurveRouteActive=True,
                  vehicleNaviCurveRouteState=1, vehicleNaviCurveIsRamp=True,
                  vehicleNaviCurveDistance=120.0, vEgo=20.0)
    sm = _make_sm(cs)
    serv.update_navi("", sm, None, vturn_speed=0.0, coords=[], distances=[],
                     route_speed=300.0)
    self.assertEqual(serv.desired_source, "hda_ramp")


class TestJunctionAssistGating(unittest.TestCase):
  """carrot_functions JunctionAssist: param-gated accel cap near a fork."""

  def _planner(self):
    from openpilot.sunnypilot.carrot.carrot_functions import CarrotPlanner
    planner = CarrotPlanner.__new__(CarrotPlanner)
    planner.vehicle_navi_junction_assist = False
    planner.vehicle_navi_junction_accel_limited = False
    return planner

  def _sm_with_junction(self, jtype=0, jdist=None, x_turn_info=4, x_dist=150.0):
    cs = _make_cs()
    junction = SimpleNamespace(
      vehicleNaviJunctionType=jtype, vehicleNaviJunctionDistance=jdist,
      xTurnInfo=x_turn_info, xDistToTurn=x_dist, desiredSpeed=80,
      trafficState=0, activeCarrot=2, atcType="fork right",
    )
    now = __import__("time").monotonic()
    return _FakeSM(junction, seen={"carrotManSP": True}, alive={"carrotManSP": True},
                   valid={"carrotManSP": True}, recv_time={"carrotManSP": now}), cs

  def test_assist_off_means_no_cap(self):
    planner = self._planner()
    sm, cs = self._sm_with_junction()
    planner._update_vehicle_navi_junction_assist(sm, cs)
    self.assertFalse(planner.vehicle_navi_junction_accel_limited)

  def test_phone_fork_fallback_caps_accel(self):
    planner = self._planner()
    planner.vehicle_navi_junction_assist = True
    sm, cs = self._sm_with_junction(jtype=0, x_turn_info=4, x_dist=150.0)
    planner._update_vehicle_navi_junction_assist(sm, cs)
    self.assertTrue(planner.vehicle_navi_junction_accel_limited)

  def test_distance_window_gates(self):
    planner = self._planner()
    planner.vehicle_navi_junction_assist = True
    sm, cs = self._sm_with_junction(jtype=1, jdist=400.0, x_turn_info=4, x_dist=400.0)
    planner._update_vehicle_navi_junction_assist(sm, cs)
    self.assertFalse(planner.vehicle_navi_junction_accel_limited)
    sm, cs = self._sm_with_junction(jtype=1, jdist=200.0, x_turn_info=4, x_dist=200.0)
    planner._update_vehicle_navi_junction_assist(sm, cs)
    self.assertTrue(planner.vehicle_navi_junction_accel_limited)

  def test_gas_pressed_releases_cap(self):
    planner = self._planner()
    planner.vehicle_navi_junction_assist = True
    sm, cs = self._sm_with_junction(jtype=1, jdist=200.0)
    cs.gasPressed = True
    planner._update_vehicle_navi_junction_assist(sm, cs)
    self.assertFalse(planner.vehicle_navi_junction_accel_limited)

  def test_get_carrot_accel_capped(self):
    from openpilot.sunnypilot.carrot.carrot_functions import CarrotPlanner, DrivingMode
    planner = self._planner()
    planner._traffic_mode_enabled = False
    planner._my_driving_mode = DrivingMode.Normal
    planner._my_high_mode_factor = 1.0
    planner._my_safe_factor = 1.0
    planner._cruise_max_vals = [1.6] * 7
    planner.vehicle_navi_junction_accel_limited = True
    self.assertLessEqual(planner.get_carrot_accel(30.0), 0.8)
    planner.vehicle_navi_junction_accel_limited = False
    self.assertGreater(planner.get_carrot_accel(0.0), 0.8)


class TestDecelerationSourceVehicleNavi(unittest.TestCase):
  def test_curve_v_and_ramp_v_are_vehicle_navi(self):
    from openpilot.sunnypilot.carrot.deceleration_source import (
      deceleration_source_presentation, is_vehicle_navigation_source,
    )
    self.assertTrue(is_vehicle_navigation_source("curve:v"))
    self.assertTrue(is_vehicle_navigation_source("ramp:v"))
    label, mode = deceleration_source_presentation("ramp:v")
    self.assertEqual((label, mode), ("ramp", 3))
    label, mode = deceleration_source_presentation("curve:v")
    self.assertEqual((label, mode), ("curve", 3))

  def test_gas_with_vehicle_navi_active(self):
    from openpilot.sunnypilot.carrot.deceleration_source import deceleration_source_presentation
    self.assertEqual(deceleration_source_presentation("gas", vehicle_navi_active=True), ("gas", 3))
    self.assertEqual(deceleration_source_presentation("gas", vehicle_navi_active=False), ("gas", 2))


if __name__ == "__main__":
  unittest.main()
