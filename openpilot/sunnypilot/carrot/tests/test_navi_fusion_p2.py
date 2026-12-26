"""P2 navigation-fusion longitudinal tests.

Covers the three P2 longitudinal scenarios and their safety boundaries:

  * green-wave speed guidance (``apply_green_wave_speed``) - lower-only cap,
  * exit-sign 200 m advisory pre-deceleration (``apply_exit_sign_pre_decel``
    and its wiring at the ``route_turn_speed_preview`` exit),
  * fusion green-start trigger (``green_start_trigger_allowed`` + its wiring
    into the existing carrot ``trafficState`` 1->2 ``trigger_start`` chain).

Every test also pins the default-off invariant: with the param off the
pre-P2 behaviour must be reproduced exactly.

``carrot_functions`` pulls DT_MDL/Params from device-only modules, so this
file installs a minimal, self-removing stub set when the real import fails
(Windows dev host). On the device the real modules are used and no stub is
ever created.
"""
import math
import sys
import time
import types
import unittest
from types import SimpleNamespace

from openpilot.sunnypilot.carrot.route_speed import (
  EXIT_SIGN_PRE_DECEL_RANGE_M,
  apply_exit_sign_pre_decel,
  route_turn_speed_preview,
)
from openpilot.sunnypilot.carrot.signal_start_guard import (
  GREEN_START_MAX_VEGO,
  GREEN_START_MIN_LEAD_SPEED,
  StartDecision,
  green_start_trigger_allowed,
)


_STUB_NAMES = ('openpilot.common.realtime', 'openpilot.common.swaglog', 'openpilot.common.params')


def _install_stub_modules():
  """Stub the device-only modules carrot_functions imports at module load."""
  realtime = types.ModuleType('openpilot.common.realtime')
  realtime.DT_MDL = 0.05
  sys.modules['openpilot.common.realtime'] = realtime

  class _NoopLog:
    def __getattr__(self, _name):
      return lambda *args, **kwargs: None

  swaglog = types.ModuleType('openpilot.common.swaglog')
  swaglog.cloudlog = _NoopLog()
  swaglog.swaglog = _NoopLog()
  sys.modules['openpilot.common.swaglog'] = swaglog

  class _StubParams:
    def __init__(self, *args, **kwargs):
      pass

    def get(self, key, *args, **kwargs):
      return None

    def get_bool(self, key, *args, **kwargs):
      return False

    def get_int(self, key, *args, **kwargs):
      return 0

    def get_float(self, key, *args, **kwargs):
      return 0.0

    def put(self, key, value):
      return None

    def put_bool(self, key, value):
      return None

  params = types.ModuleType('openpilot.common.params')
  params.Params = _StubParams
  params.UnknownKeyName = Exception
  sys.modules['openpilot.common.params'] = params


def _push_stubs():
  """Install the stubs for the current block; None when the device stack exists.

  A sibling module probes ``import openpilot.common.params`` at import time to
  decide whether the real parameter store is available, so the stubs are only
  ever present inside this module's own import and its own test bodies.
  """
  try:
    import openpilot.common.params  # noqa: F401  real device stack available
    import openpilot.common.realtime  # noqa: F401  sibling tests may have stubbed params only
    return None
  except Exception:
    pass
  saved = {name: sys.modules.get(name) for name in _STUB_NAMES}
  _install_stub_modules()
  return saved


def _pop_stubs(saved):
  for name, previous in (saved or {}).items():
    if previous is None:
      sys.modules.pop(name, None)
    else:
      sys.modules[name] = previous


def _import_carrot_functions():
  saved = _push_stubs()
  try:
    import openpilot.sunnypilot.carrot.carrot_functions as module
  finally:
    _pop_stubs(saved)
  return module


cf = _import_carrot_functions()
CarrotPlanner = cf.CarrotPlanner
TrafficState = cf.TrafficState
XState = cf.XState
DT_MDL = cf.DT_MDL

KPHS_PER_MPS = 3.6


# --------------------------------------------------------------------------- #
# Fakes                                                                       #
# --------------------------------------------------------------------------- #


def fusion(**fields):
  """carrotNaviFusionSP stand-in (cereal struct field names)."""
  base = dict(
    publishMonoTimeNanos=123_456_789,
    greenWaveActive=False,
    greenWaveTargetKph=0.0,
    greenStartTrigger=False,
    exitSignPreDecelKph=0.0,
    exitSignDistanceM=0,
  )
  base.update(fields)
  return SimpleNamespace(**base)


class _Exploding:
  """Fusion object whose every field access raises (malformed publisher)."""

  def __getattr__(self, name):
    raise ValueError(name)


def carrot(**fields):
  base = dict(desiredSpeed=80, trafficState=0, activeCarrot=2, xDistToTurn=0, atcType="",
              xTurnInfo=0, vehicleNaviJunctionType=0, vehicleNaviJunctionDistance=0.0)
  base.update(fields)
  return SimpleNamespace(**base)


def radar(present=False, v_lead=0.0, d_rel=20.0):
  lead = SimpleNamespace(present=present, vLead=float(v_lead), aLeadK=0.0, dRel=float(d_rel))
  return SimpleNamespace(leadOne=lead, leadTwo=lead)


def car_state(**fields):
  base = dict(
    vEgo=0.0, aEgo=0.0, gasPressed=False, brakePressed=False, steeringPressed=False,
    steeringAngleDeg=0.0, leftBlinker=False, rightBlinker=False, leftBlindspot=False,
    rightBlindspot=False, vCluRatio=1.0, vEgoCluster=0.0, canValid=True, gearShifter="drive",
  )
  base.update(fields)
  return SimpleNamespace(**base)


def model(lane_change_state=0):
  return SimpleNamespace(
    meta=SimpleNamespace(laneChangeState=lane_change_state, desireState=[0.0] * 6),
    position=SimpleNamespace(x=[120.0] * 33, y=[0.0] * 33),
    velocity=SimpleNamespace(x=[0.0] * 33),
    orientationRate=SimpleNamespace(z=[0.0] * 33),
    leadsV3=[],
  )


class FakeSM:
  """SubMaster stand-in: attribute style seen/alive/valid/recv_time + indexing."""

  def __init__(self, data, *, seen=None, alive=None, valid=None, recv_time=None):
    now = time.monotonic()
    self._data = data
    self.valid = dict.fromkeys(data, True)
    self.alive = dict.fromkeys(data, True)
    self.seen = dict.fromkeys(data, True)
    self.updated = dict.fromkeys(data, True)
    self.recv_time = {key: now for key in data}
    self.logMonoTime = {"modelV2": 1000, "radarState": 1000, "carState": 1000}
    for target, override in ((self.seen, seen), (self.alive, alive),
                             (self.valid, valid), (self.recv_time, recv_time)):
      if override:
        target.update(override)

  def __getitem__(self, key):
    return self._data[key]


def make_sm(*, car=None, state=None, lead=None, fusion_state=None, with_fusion=True,
            carrot_man_app=None):
  state = state or car_state()
  lead = lead or radar()
  data = {"carState": state, "radarState": lead, "modelV2": model(),
          "carControl": SimpleNamespace(longActive=True)}
  if with_fusion:
    data["carrotNaviFusionSP"] = fusion_state if fusion_state is not None else fusion()
  if carrot_man_app is not None:
    data["carrotManSP"] = carrot_man_app
  return FakeSM(data)


class FakeParams:
  """UnifiedParams stand-in for the P2 param refresh branch."""

  def __init__(self, values=None):
    self.values = dict(values or {})

  def get_bool(self, key, default=False):
    if key not in self.values:
      return default
    return bool(int(self.values[key]))

  def get_int(self, key, default=0):
    return int(self.values.get(key, default))

  def get_float(self, key, default=0.0):
    return float(self.values.get(key, default))


# --------------------------------------------------------------------------- #
# 1. Green-wave speed guidance (pure)                                         #
# --------------------------------------------------------------------------- #


class TestGreenWaveSpeed(unittest.TestCase):
  """apply_green_wave_speed may only LOWER the longitudinal target."""

  def test_disabled_is_a_no_op_even_with_active_band(self):
    band = fusion(greenWaveActive=True, greenWaveTargetKph=40.0)
    # enabled defaults to False: the two-argument form is a no-op.
    self.assertEqual(cf.apply_green_wave_speed(20.0, band), 20.0)
    self.assertEqual(cf.apply_green_wave_speed(20.0, band, enabled=False), 20.0)

  def test_enabled_active_band_caps_in_mps(self):
    band = fusion(greenWaveActive=True, greenWaveTargetKph=40.0)
    capped = cf.apply_green_wave_speed(20.0, band, enabled=True)
    self.assertAlmostEqual(capped, 40.0 / KPHS_PER_MPS, places=12)
    self.assertLess(capped, 20.0)

  def test_inactive_band_does_not_cap(self):
    band = fusion(greenWaveActive=False, greenWaveTargetKph=40.0)
    self.assertEqual(cf.apply_green_wave_speed(20.0, band, enabled=True), 20.0)

  def test_zero_or_absent_target_does_not_cap(self):
    for kph in (0.0, -1.0, float('nan'), float('inf'), None):
      with self.subTest(kph=kph):
        band = fusion(greenWaveActive=True, greenWaveTargetKph=kph)
        self.assertEqual(cf.apply_green_wave_speed(20.0, band, enabled=True), 20.0)

  def test_band_above_current_speed_never_raises_the_target(self):
    # 200 km/h band vs a 10 m/s target: the green wave must not speed the car up.
    band = fusion(greenWaveActive=True, greenWaveTargetKph=200.0)
    self.assertEqual(cf.apply_green_wave_speed(10.0, band, enabled=True), 10.0)

  def test_missing_or_malformed_fusion_is_inert(self):
    self.assertEqual(cf.apply_green_wave_speed(20.0, None, enabled=True), 20.0)
    self.assertEqual(cf.apply_green_wave_speed(20.0, _Exploding(), enabled=True), 20.0)

  def test_non_finite_target_speed_is_passed_through(self):
    band = fusion(greenWaveActive=True, greenWaveTargetKph=40.0)
    for value in (float('nan'), float('inf')):
      with self.subTest(value=value):
        out = cf.apply_green_wave_speed(value, band, enabled=True)
        self.assertTrue(math.isnan(out) or math.isinf(out))

  def test_never_returns_more_than_input(self):
    band = fusion(greenWaveActive=True, greenWaveTargetKph=30.0)
    for target in (0.0, 1.0, 8.333333333333334, 50.0):
      with self.subTest(target=target):
        out = cf.apply_green_wave_speed(target, band, enabled=True)
        self.assertLessEqual(out, target)
        self.assertAlmostEqual(out, min(target, 30.0 / KPHS_PER_MPS), places=12)


# --------------------------------------------------------------------------- #
# 2. Exit-sign 200 m pre-deceleration                                         #
# --------------------------------------------------------------------------- #


class TestExitSignPreDecel(unittest.TestCase):
  """apply_exit_sign_pre_decel: 0 < d <= 200 m soft target cap."""

  def test_disabled_is_a_no_op(self):
    sign = fusion(exitSignPreDecelKph=60.0, exitSignDistanceM=120)
    self.assertEqual(apply_exit_sign_pre_decel(25.0, sign), 25.0)  # enabled defaults off
    self.assertEqual(apply_exit_sign_pre_decel(25.0, sign, enabled=False), 25.0)

  def test_enabled_inside_window_caps_in_mps(self):
    sign = fusion(exitSignPreDecelKph=60.0, exitSignDistanceM=120)
    out = apply_exit_sign_pre_decel(25.0, sign, enabled=True)
    self.assertAlmostEqual(out, 60.0 / KPHS_PER_MPS, places=12)

  def test_range_window_boundaries(self):
    for distance, applies in ((1, True), (200, True), (201, False), (300, False), (0, False), (-50, False)):
      with self.subTest(distance=distance):
        sign = fusion(exitSignPreDecelKph=60.0, exitSignDistanceM=distance)
        out = apply_exit_sign_pre_decel(25.0, sign, enabled=True)
        expected = 60.0 / KPHS_PER_MPS if applies else 25.0
        self.assertAlmostEqual(out, expected, places=12)

  def test_zero_or_invalid_advisory_does_not_cap(self):
    for kph in (0.0, -10.0, float('nan'), float('inf')):
      with self.subTest(kph=kph):
        sign = fusion(exitSignPreDecelKph=kph, exitSignDistanceM=120)
        self.assertEqual(apply_exit_sign_pre_decel(25.0, sign, enabled=True), 25.0)

  def test_advisory_above_current_speed_never_raises(self):
    sign = fusion(exitSignPreDecelKph=120.0, exitSignDistanceM=100)
    self.assertEqual(apply_exit_sign_pre_decel(10.0, sign, enabled=True), 10.0)

  def test_missing_or_malformed_fusion_is_inert(self):
    self.assertEqual(apply_exit_sign_pre_decel(25.0, None, enabled=True), 25.0)
    self.assertEqual(apply_exit_sign_pre_decel(25.0, _Exploding(), enabled=True), 25.0)
    bad = fusion(exitSignPreDecelKph=60.0, exitSignDistanceM="far")
    self.assertEqual(apply_exit_sign_pre_decel(25.0, bad, enabled=True), 25.0)

  def test_range_constant_is_200m(self):
    self.assertEqual(EXIT_SIGN_PRE_DECEL_RANGE_M, 200)


class TestRoutePreviewExitSignWiring(unittest.TestCase):
  """The cap must bind at the real route_speed exit, and only there."""

  @staticmethod
  def _targets_kph(value=80.0, count=12):
    return [value] * count

  def test_default_call_unchanged_without_fusion_options(self):
    base = route_turn_speed_preview(self._targets_kph(), 10.0, 25.0, 1.5)
    self.assertGreater(base, 60.0)  # a straight 80 km/h route allows speed
    with_none = route_turn_speed_preview(self._targets_kph(), 10.0, 25.0, 1.5, fusion=None,
                                         exit_sign_enabled=False)
    self.assertEqual(base, with_none)

  def test_disabled_flag_ignores_a_binding_advisory(self):
    sign = fusion(exitSignPreDecelKph=40.0, exitSignDistanceM=150)
    base = route_turn_speed_preview(self._targets_kph(), 10.0, 25.0, 1.5)
    off = route_turn_speed_preview(self._targets_kph(), 10.0, 25.0, 1.5, fusion=sign,
                                   exit_sign_enabled=False)
    self.assertEqual(base, off)

  def test_enabled_advisory_caps_the_preview(self):
    sign = fusion(exitSignPreDecelKph=40.0, exitSignDistanceM=150)
    base = route_turn_speed_preview(self._targets_kph(), 10.0, 25.0, 1.5)
    capped = route_turn_speed_preview(self._targets_kph(), 10.0, 25.0, 1.5, fusion=sign,
                                      exit_sign_enabled=True)
    self.assertAlmostEqual(capped, 40.0, places=9)
    self.assertLess(capped, base)

  def test_advisory_outside_200m_leaves_preview_untouched(self):
    sign = fusion(exitSignPreDecelKph=40.0, exitSignDistanceM=250)
    base = route_turn_speed_preview(self._targets_kph(), 10.0, 25.0, 1.5)
    out = route_turn_speed_preview(self._targets_kph(), 10.0, 25.0, 1.5, fusion=sign,
                                   exit_sign_enabled=True)
    self.assertEqual(out, base)

  def test_advisory_never_raises_a_slow_preview(self):
    # Curve targets that already force a slow ceiling stay the winner.
    slow = [20.0] * 12
    sign = fusion(exitSignPreDecelKph=120.0, exitSignDistanceM=50)
    base = route_turn_speed_preview(slow, 10.0, 25.0, 1.5)
    out = route_turn_speed_preview(slow, 10.0, 25.0, 1.5, fusion=sign, exit_sign_enabled=True)
    self.assertEqual(out, base)
    self.assertLessEqual(out, base)


# --------------------------------------------------------------------------- #
# 3. Fusion green-start trigger gate (pure)                                   #
# --------------------------------------------------------------------------- #


def gate_kwargs(**overrides):
  kwargs = dict(v_ego=0.0, enabled=True, green_confirmed=True, lead_present=True, lead_speed=1.0,
                brake=False, gas=False, steering=False)
  kwargs.update(overrides)
  return kwargs


class TestGreenStartTriggerGate(unittest.TestCase):
  """green_start_trigger_allowed: fail-closed AND of every P2 gate."""

  def test_all_gates_open_allows_the_trigger_source(self):
    self.assertTrue(green_start_trigger_allowed(fusion(greenStartTrigger=True), **gate_kwargs()))

  def test_thresholds_are_the_documented_values(self):
    self.assertEqual(GREEN_START_MAX_VEGO, 0.3)
    self.assertEqual(GREEN_START_MIN_LEAD_SPEED, 0.3)

  def test_switch_off_blocks(self):
    flag = fusion(greenStartTrigger=True)
    self.assertFalse(green_start_trigger_allowed(flag, **gate_kwargs(enabled=False)))

  def test_red_or_missing_green_evidence_blocks(self):
    flag = fusion(greenStartTrigger=True)
    # green_confirmed False covers red, unknown and unobserved lights alike.
    self.assertFalse(green_start_trigger_allowed(flag, **gate_kwargs(green_confirmed=False)))

  def test_driver_inputs_block(self):
    flag = fusion(greenStartTrigger=True)
    for name in ("brake", "gas", "steering"):
      with self.subTest(input=name):
        self.assertFalse(green_start_trigger_allowed(flag, **gate_kwargs(**{name: True})))

  def test_missing_lead_blocks(self):
    flag = fusion(greenStartTrigger=True)
    self.assertFalse(green_start_trigger_allowed(flag, **gate_kwargs(lead_present=False)))

  def test_standing_or_reversing_lead_blocks(self):
    flag = fusion(greenStartTrigger=True)
    for lead_speed in (0.0, 0.29, -1.0, float('nan'), float('inf')):
      with self.subTest(lead_speed=lead_speed):
        self.assertFalse(green_start_trigger_allowed(flag, **gate_kwargs(lead_speed=lead_speed)))

  def test_v_ego_at_or_above_rest_boundary_blocks(self):
    flag = fusion(greenStartTrigger=True)
    for v_ego in (0.3, 0.31, 1.0, 5.0, float('nan'), float('inf')):
      with self.subTest(v_ego=v_ego):
        self.assertFalse(green_start_trigger_allowed(flag, **gate_kwargs(v_ego=v_ego)))

  def test_v_ego_below_boundary_allows(self):
    flag = fusion(greenStartTrigger=True)
    for v_ego in (0.0, 0.1, 0.29, -0.1):
      with self.subTest(v_ego=v_ego):
        self.assertTrue(green_start_trigger_allowed(flag, **gate_kwargs(v_ego=v_ego)))

  def test_missing_flag_or_fusion_blocks(self):
    self.assertFalse(green_start_trigger_allowed(fusion(greenStartTrigger=False), **gate_kwargs()))
    self.assertFalse(green_start_trigger_allowed(fusion(), **gate_kwargs()))
    self.assertFalse(green_start_trigger_allowed(None, **gate_kwargs()))
    self.assertFalse(green_start_trigger_allowed(_Exploding(), **gate_kwargs()))


# --------------------------------------------------------------------------- #
# 4. Fusion green-start trigger wiring in the planner                         #
# --------------------------------------------------------------------------- #


class _PlannerCase(unittest.TestCase):
  """Base for cases that build a CarrotPlanner (needs the device stubs)."""

  def setUp(self):
    self._stub_saved = _push_stubs()

  def tearDown(self):
    _pop_stubs(self._stub_saved)


class TestPlannerFusionStartTrigger(_PlannerCase):
  """_update_carrot_man: fusion flag joins the trafficState 1->2 trigger chain."""

  def _planner(self, **attrs):
    planner = CarrotPlanner()
    planner._x_state = XState.e2eStopped
    planner._traffic_state = TrafficState.green
    planner._traffic_state_carrot = 2
    planner._traffic_starting_count = 0.0
    planner._fusion_start_flag_last = False
    for key, value in attrs.items():
      setattr(planner, key, value)
    return planner

  def _sm(self, *, flag=True, v_lead=1.0, lead_present=True, state=None, carrot_app=None):
    data = {
      "carState": state or car_state(vEgo=0.0),
      "radarState": radar(present=lead_present, v_lead=v_lead),
      "modelV2": model(),
      "carrotNaviFusionSP": fusion(greenStartTrigger=flag),
      "carrotManSP": carrot_app if carrot_app is not None else carrot(trafficState=2),
    }
    return FakeSM(data)

  def _tick(self, planner, sm, *, enabled=True, v_ego=0.0):
    planner._update_carrot_man(sm, v_ego * KPHS_PER_MPS, 60.0,
                               fusion=sm["carrotNaviFusionSP"], green_start_enabled=enabled, v_ego=v_ego)

  def test_disabled_switch_keeps_the_old_behaviour(self):
    planner = self._planner()
    self._tick(planner, self._sm(), enabled=False)
    self.assertEqual(planner._x_state, XState.e2eStopped)
    self.assertEqual(planner._traffic_starting_count, 0.0)

  def test_all_gates_open_starts_the_existing_departure_chain(self):
    planner = self._planner()
    self._tick(planner, self._sm())
    self.assertEqual(planner._x_state, XState.e2eCruise)
    self.assertAlmostEqual(planner._traffic_starting_count, 10.0 / DT_MDL, places=9)

  def test_red_light_blocks_the_fusion_trigger(self):
    for traffic in (TrafficState.red, TrafficState.off, TrafficState.left):
      with self.subTest(traffic=traffic):
        planner = self._planner()
        planner._traffic_state = traffic
        self._tick(planner, self._sm())
        self.assertEqual(planner._x_state, XState.e2eStopped)
        self.assertEqual(planner._traffic_starting_count, 0.0)

  def test_brake_pressed_blocks_the_fusion_trigger(self):
    planner = self._planner()
    self._tick(planner, self._sm(state=car_state(vEgo=0.0, brakePressed=True)))
    self.assertEqual(planner._x_state, XState.e2eStopped)

  def test_gas_or_steering_intervention_blocks_the_fusion_trigger(self):
    for field in ("gasPressed", "steeringPressed"):
      with self.subTest(field=field):
        planner = self._planner()
        self._tick(planner, self._sm(state=car_state(vEgo=0.0, **{field: True})))
        self.assertEqual(planner._x_state, XState.e2eStopped)

  def test_missing_lead_blocks_the_fusion_trigger(self):
    planner = self._planner()
    self._tick(planner, self._sm(lead_present=False, v_lead=0.0))
    self.assertEqual(planner._x_state, XState.e2eStopped)

  def test_standing_lead_blocks_the_fusion_trigger(self):
    planner = self._planner()
    self._tick(planner, self._sm(lead_present=True, v_lead=0.0))
    self.assertEqual(planner._x_state, XState.e2eStopped)

  def test_v_ego_above_rest_boundary_blocks_the_fusion_trigger(self):
    for v_ego in (0.3, 0.5, 2.0):
      with self.subTest(v_ego=v_ego):
        planner = self._planner()
        self._tick(planner, self._sm(state=car_state(vEgo=v_ego)), v_ego=v_ego)
        self.assertEqual(planner._x_state, XState.e2eStopped)

  def test_map_flag_alone_is_not_green_evidence(self):
    # Fusion flag high, but no vision green and no guard release: no trigger.
    planner = self._planner()
    planner._traffic_state = TrafficState.off
    planner.start_decision = StartDecision()
    self._tick(planner, self._sm())
    self.assertEqual(planner._x_state, XState.e2eStopped)

  def test_start_guard_release_counts_as_green_evidence(self):
    planner = self._planner()
    planner._traffic_state = TrafficState.off
    planner.start_decision = StartDecision(hold=False, released=True, reason="green", green_confirmed=True)
    self._tick(planner, self._sm())
    self.assertEqual(planner._x_state, XState.e2eCruise)

  def test_stuck_high_flag_only_triggers_once(self):
    planner = self._planner()
    sm = self._sm()
    self._tick(planner, sm)
    self.assertEqual(planner._x_state, XState.e2eCruise)
    # Same (still high) flag on the next tick must not re-arm the grace counter.
    planner._x_state = XState.e2eStopped
    planner._traffic_starting_count = 0.0
    self._tick(planner, sm)
    self.assertEqual(planner._x_state, XState.e2eStopped)
    self.assertEqual(planner._traffic_starting_count, 0.0)

  def test_driver_stay_stop_blocks_the_fusion_trigger(self):
    # The planner's own departure vetoes are stricter than the legacy 1->2 vote.
    planner = self._planner()
    planner._carrot_stay_stop = True
    self._tick(planner, self._sm())
    self.assertEqual(planner._x_state, XState.e2eStopped)

  def test_left_blinker_blocks_the_fusion_trigger(self):
    planner = self._planner()
    self._tick(planner, self._sm(state=car_state(vEgo=0.0, leftBlinker=True)))
    self.assertEqual(planner._x_state, XState.e2eStopped)

  def test_stop_only_light_mode_blocks_the_fusion_trigger(self):
    planner = self._planner()
    planner._traffic_light_detect_mode = 1
    self._tick(planner, self._sm())
    self.assertEqual(planner._x_state, XState.e2eStopped)

  def test_triggers_without_any_carrot_phone_projection(self):
    planner = self._planner()
    sm = FakeSM({
      "carState": car_state(vEgo=0.0),
      "radarState": radar(present=True, v_lead=1.0),
      "modelV2": model(),
      "carrotNaviFusionSP": fusion(greenStartTrigger=True),
    })
    _, atc_active = planner._update_carrot_man(sm, 0.0, 60.0, fusion=sm["carrotNaviFusionSP"],
                                               green_start_enabled=True, v_ego=0.0)
    self.assertEqual(planner._x_state, XState.e2eCruise)
    self.assertFalse(atc_active)

  def test_existing_traffic_state_transition_still_triggers(self):
    # Regression: the pre-P2 1->2 carrot chain works without any fusion data.
    planner = self._planner()
    planner._traffic_state_carrot = 1
    planner._fusion_start_flag_last = True  # any prior state must not matter
    sm = FakeSM({
      "carState": car_state(vEgo=0.0),
      "radarState": radar(),
      "modelV2": model(),
      "carrotManSP": carrot(trafficState=2),
    })
    planner._update_carrot_man(sm, 0.0, 60.0, fusion=None, green_start_enabled=False, v_ego=0.0)
    self.assertEqual(planner._x_state, XState.e2eCruise)
    self.assertAlmostEqual(planner._traffic_starting_count, 10.0 / DT_MDL, places=9)
    self.assertEqual(planner._traffic_state_carrot, 2)

  def test_absent_carrot_phone_projection_keeps_atc_inactive(self):
    planner = self._planner()
    sm = FakeSM({
      "carState": car_state(vEgo=0.0),
      "radarState": radar(),
      "modelV2": model(),
      "carrotNaviFusionSP": fusion(greenStartTrigger=False),
    })
    _, atc_active = planner._update_carrot_man(sm, 0.0, 60.0, fusion=sm["carrotNaviFusionSP"],
                                               green_start_enabled=True, v_ego=0.0)
    self.assertFalse(atc_active)
    self.assertEqual(planner._traffic_state_carrot, 2)  # untouched, as before


# --------------------------------------------------------------------------- #
# 5. Planner wiring at the real target-speed exit                             #
# --------------------------------------------------------------------------- #


class TestPlannerTargetSpeedExit(_PlannerCase):
  """apply_green_wave_speed must bind at the planner's real target exit."""

  def _sm(self, fusion_state):
    return FakeSM({
      "carState": car_state(vEgo=15.0, vEgoCluster=15.0),
      "radarState": radar(),
      "modelV2": model(),
      "carControl": SimpleNamespace(longActive=True),
      "carrotNaviFusionSP": fusion_state,
    })

  def test_params_default_off(self):
    planner = CarrotPlanner()
    self.assertFalse(planner._nav_green_wave_enabled)
    self.assertFalse(planner._nav_green_start_enabled)

  def test_half_second_refresh_reads_the_p2_switches(self):
    planner = CarrotPlanner()
    planner._params = FakeParams({"MyDrivingMode": 3, "MyDrivingModeAuto": 0,
                                  "CarrotNavGreenWaveEnabled": "1",
                                  "CarrotNavGreenStartTriggerEnabled": "1"})
    planner._params_count = 59
    planner._params_update()
    self.assertTrue(planner._nav_green_wave_enabled)
    self.assertTrue(planner._nav_green_start_enabled)

    planner._params = FakeParams({"MyDrivingMode": 3, "MyDrivingModeAuto": 0})
    planner._params_count = 59
    planner._params_update()
    self.assertFalse(planner._nav_green_wave_enabled)
    self.assertFalse(planner._nav_green_start_enabled)

  def test_disabled_switch_matches_fusion_absent_exactly(self):
    baseline_planner = CarrotPlanner()
    baseline = baseline_planner.update(self._sm(fusion()), 60.0)
    planner = CarrotPlanner()
    with_band = planner.update(self._sm(fusion(greenWaveActive=True, greenWaveTargetKph=30.0)), 60.0)
    self.assertFalse(planner._nav_green_wave_enabled)
    self.assertEqual(with_band, baseline)
    self.assertEqual(planner._v_cruise, baseline_planner._v_cruise)

  def test_enabled_active_band_lowers_both_outputs(self):
    band = fusion(greenWaveActive=True, greenWaveTargetKph=30.0)
    baseline_planner = CarrotPlanner()
    baseline_kph = baseline_planner.update(self._sm(fusion()), 60.0)

    planner = CarrotPlanner()
    planner._nav_green_wave_enabled = True
    out_kph = planner.update(self._sm(band), 60.0)

    self.assertLess(out_kph, baseline_kph)
    self.assertAlmostEqual(out_kph, 30.0, places=9)
    self.assertAlmostEqual(planner._v_cruise, 30.0 / KPHS_PER_MPS, places=9)
    self.assertLess(planner._v_cruise, baseline_planner._v_cruise)

  def test_enabled_band_above_target_does_not_speed_up(self):
    band = fusion(greenWaveActive=True, greenWaveTargetKph=200.0)
    baseline_planner = CarrotPlanner()
    baseline_kph = baseline_planner.update(self._sm(fusion()), 60.0)

    planner = CarrotPlanner()
    planner._nav_green_wave_enabled = True
    out_kph = planner.update(self._sm(band), 60.0)

    self.assertEqual(out_kph, baseline_kph)
    self.assertEqual(planner._v_cruise, baseline_planner._v_cruise)

  def test_stale_fusion_frame_is_ignored(self):
    band = fusion(greenWaveActive=True, greenWaveTargetKph=30.0)
    sm = self._sm(band)
    sm.recv_time["carrotNaviFusionSP"] = time.monotonic() - 5.0
    self.assertIsNone(cf.get_carrot_navi_fusion(sm))

    planner = CarrotPlanner()
    planner._nav_green_wave_enabled = True
    out_kph = planner.update(sm, 60.0)
    self.assertAlmostEqual(out_kph, CarrotPlanner().update(self._sm(fusion()), 60.0), places=9)

  def test_unsubscribed_service_is_ignored(self):
    sm = self._sm(fusion(greenWaveActive=True, greenWaveTargetKph=30.0))
    sm.seen["carrotNaviFusionSP"] = False
    self.assertIsNone(cf.get_carrot_navi_fusion(sm))
    sm.seen["carrotNaviFusionSP"] = True
    sm.valid["carrotNaviFusionSP"] = False
    self.assertIsNone(cf.get_carrot_navi_fusion(sm))

  def test_minimal_submaster_without_fusion_attributes_is_safe(self):
    sm = FakeSM({"carState": car_state(), "radarState": radar(), "modelV2": model()})
    self.assertIsNone(cf.get_carrot_navi_fusion(sm))
    self.assertIsNone(cf.get_carrot_navi_fusion(object()))


class TestReadBoolParamFailClosed(unittest.TestCase):
  """_read_bool_param maps an unregistered key (older libparams_c.so) to off."""

  def test_unregistered_key_raises_unknown_key_name_and_reads_false(self):
    class UnknownKeyName(Exception):
      pass

    class StrictParams:
      def get_bool(self, key):
        raise UnknownKeyName(key)

    self.assertFalse(cf._read_bool_param(StrictParams(), "CarrotNavGreenWaveEnabled"))

  def test_registered_key_value_is_returned(self):
    class StrictParams:
      def __init__(self, value):
        self.value = value

      def get_bool(self, key):
        return self.value

    self.assertTrue(cf._read_bool_param(StrictParams(True), "CarrotNavGreenWaveEnabled"))
    self.assertFalse(cf._read_bool_param(StrictParams(False), "CarrotNavGreenWaveEnabled"))

  def test_unexpected_getter_type_error_is_swallowed_to_false(self):
    class _ErrorParams:
      def get_bool(self, key, return_default=None):
        raise TypeError("get_bool got an unexpected keyword argument")

    self.assertFalse(cf._read_bool_param(_ErrorParams(), "CarrotNavGreenWaveEnabled"))


if __name__ == "__main__":
  unittest.main()
