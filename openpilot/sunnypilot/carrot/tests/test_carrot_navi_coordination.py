#!/usr/bin/env python3
"""
Offline unit tests for sunnypilot/carrot/carrot_navi_coordination.py.

These run WITHOUT building cereal/gen (no pycapnp import), mirroring
test_carrot_navi_fusion.py. They verify the constraint-only semantics:
away-from-exit lane changes are blocked inside the convergence window, the
exit side stays open, and everything is inert when the gate is off.
"""
import importlib.util
import pathlib
import sys
import unittest


# carrot_navi_coordination imports Params lazily inside _read_param and has no
# hard module-level openpilot imports, so it can be exec'd directly.
_SRC = pathlib.Path(__file__).resolve().parent.parent / "carrot_navi_coordination.py"
_spec = importlib.util.spec_from_file_location("carrot_navi_coordination_under_test", _SRC)
coord = importlib.util.module_from_spec(_spec)
sys.modules["carrot_navi_coordination_under_test"] = coord
_spec.loader.exec_module(coord)


class _FakeMeta:
  def __init__(self, present: bool = False):
    self.present = present


class _FakeGuidance:
  def __init__(self, present: bool, distance_m: int):
    self.present = present
    self.distanceM = distance_m
    self.meta = _FakeMeta(present)


class _FakeNavi:
  def __init__(self, distances: dict[str, tuple[bool, int]] | None = None):
    self.guidanceNext = _FakeGuidance(*distances.get("next", (False, 0))) if distances else _FakeGuidance(False, 0)
    self.guidanceCurrent = _FakeGuidance(*distances.get("current", (False, 0))) if distances else _FakeGuidance(False, 0)
    # capnp publish heartbeat timestamp (ns); default to a live value.
    self.publishMonoTimeNanos = 987_654_321_000_000_000


class _FakeParams:
  def __init__(self, enabled: bool):
    self.enabled = enabled
    self.get_bool_calls = 0

  def get_bool(self, key: str) -> bool:
    self.get_bool_calls += 1
    assert key == "CarrotNavLaneCoordination"
    return self.enabled

  def get(self, key: str, return_default: bool = False) -> bool:
    # Mirrors the real Params.get(return_default=True) path the coordinator uses
    # so the registered default (params_keys.h) applies to unstored keys.
    self.get_bool_calls += 1
    assert key == "CarrotNavLaneCoordination"
    return self.enabled


def _make_coordinator(enabled: bool) -> tuple[coord.CarrotNaviLaneCoordinator, _FakeParams]:
  params = _FakeParams(enabled)
  return coord.CarrotNaviLaneCoordinator(params), params


class TestNormalizeAtcDirection(unittest.TestCase):
  def test_raw_types(self):
    self.assertEqual(coord.normalize_atc_direction("fork right"), "right")
    self.assertEqual(coord.normalize_atc_direction("turn left"), "left")

  def test_prepare_suffix(self):
    self.assertEqual(coord.normalize_atc_direction("fork right prepare"), "right")
    self.assertEqual(coord.normalize_atc_direction("turn left prepare"), "left")

  def test_active_prefix(self):
    self.assertEqual(coord.normalize_atc_direction("atc right"), "right")
    self.assertEqual(coord.normalize_atc_direction("atc left"), "left")

  def test_non_lateral_types(self):
    for t in ("", "none", "straight", None):
      self.assertEqual(coord.normalize_atc_direction(t), "")


class TestCoordinationUpdate(unittest.TestCase):
  _DT = 0.01

  def test_gate_off_means_inert(self):
    coordinator, params = _make_coordinator(enabled=False)
    navi = _FakeNavi({"next": (True, 300)})
    self.assertEqual(coordinator.update(navi, "fork right", self._DT), (False, False))

  def test_exit_right_blocks_left_side(self):
    coordinator, _ = _make_coordinator(enabled=True)
    coordinator._enabled = True  # skip the 1 Hz param throttle window
    navi = _FakeNavi({"next": (True, 300)})
    self.assertEqual(coordinator.update(navi, "fork right", self._DT), (True, False))
    self.assertEqual(coordinator.update(navi, "atc right", self._DT), (True, False))

  def test_exit_left_blocks_right_side(self):
    coordinator, _ = _make_coordinator(enabled=True)
    coordinator._enabled = True
    navi = _FakeNavi({"next": (True, 300)})
    self.assertEqual(coordinator.update(navi, "fork left", self._DT), (False, True))

  def test_beyond_window_is_inert(self):
    coordinator, _ = _make_coordinator(enabled=True)
    coordinator._enabled = True
    navi = _FakeNavi({"next": (True, coord.EXIT_CONSTRAINT_RANGE_M + 1)})
    self.assertEqual(coordinator.update(navi, "fork right", self._DT), (False, False))

  def test_no_guidance_distance_scopes_by_atc_lifecycle(self):
    # Stage 1 (phone/navd-only navigation): no carrotNaviSP guidance blocks.
    # The window is then scoped by the ATC arming lifecycle - carrot_serv only
    # keeps a fork/off-ramp atcType armed inside its start window (<= ~550 m),
    # and the constraint clears the moment the maneuver disappears.
    coordinator, _ = _make_coordinator(enabled=True)
    coordinator._enabled = True
    self.assertEqual(coordinator.update(None, "fork right", self._DT), (True, False))
    self.assertEqual(coordinator.update(_FakeNavi(), "fork right", self._DT), (True, False))
    # The moment the direction clears, the constraint clears too.
    self.assertEqual(coordinator.update(None, "", self._DT), (False, False))

  def test_no_direction_is_inert(self):
    coordinator, _ = _make_coordinator(enabled=True)
    coordinator._enabled = True
    navi = _FakeNavi({"next": (True, 300)})
    self.assertEqual(coordinator.update(navi, "straight", self._DT), (False, False))
    self.assertEqual(coordinator.update(navi, "", self._DT), (False, False))

  def test_uses_closest_guidance_distance(self):
    coordinator, _ = _make_coordinator(enabled=True)
    coordinator._enabled = True
    # next far (outside), current near (inside) -> constraint applies
    navi = _FakeNavi({"next": (True, coord.EXIT_CONSTRAINT_RANGE_M + 500),
                      "current": (True, 200)})
    self.assertEqual(coordinator.update(navi, "fork right", self._DT), (True, False))

  def test_param_refresh_is_throttled(self):
    coordinator, params = _make_coordinator(enabled=True)
    coordinator.update(None, "straight", self._DT)
    initial_calls = params.get_bool_calls
    for _ in range(10):
      coordinator.update(None, "straight", self._DT)
    self.assertEqual(params.get_bool_calls, initial_calls, "param reads must be throttled to 1 Hz")

  def test_param_flip_is_picked_up(self):
    params = _FakeParams(enabled=False)
    coordinator = coord.CarrotNaviLaneCoordinator(params)
    navi = _FakeNavi({"next": (True, 300)})
    self.assertEqual(coordinator.update(navi, "fork right", 1.1), (False, False))
    params.enabled = True
    self.assertEqual(coordinator.update(navi, "fork right", 1.1), (True, False))


class TestCoordinationFreshnessGate(unittest.TestCase):
  """Safety review C3: a stalled navigation stream must not keep blocking."""

  _DT = 0.01

  def _primed_coordinator(self):
    coordinator, _ = _make_coordinator(enabled=True)
    coordinator._enabled = True
    navi = _FakeNavi({"next": (True, 300)})
    # Prime with one publish timestamp; freeze the clock to a known point.
    coordinator.update(navi, "fork right", self._DT)
    primed_publish_ns = coordinator._last_publish_ns
    primed_mono = coordinator._last_publish_mono
    self.assertGreater(primed_publish_ns, 0)
    return coordinator, navi, primed_publish_ns, primed_mono

  def test_fresh_timestamps_block(self):
    coordinator, navi, primed_ns, primed_mono = self._primed_coordinator()
    # New publish timestamp (stream alive) + tiny clock advance -> still blocks.
    navi.publishMonoTimeNanos = primed_ns + 1
    coordinator._last_publish_mono = primed_mono - 0.1
    self.assertEqual(coordinator.update(navi, "fork right", self._DT), (True, False))

  def test_repeated_timestamp_within_window_blocks(self):
    coordinator, navi, primed_ns, primed_mono = self._primed_coordinator()
    coordinator._last_publish_mono = primed_mono - coord.NAV_COORD_MAX_AGE_S / 2
    self.assertEqual(coordinator.update(navi, "fork right", self._DT), (True, False))

  def test_stalled_stream_goes_inert(self):
    coordinator, navi, primed_ns, primed_mono = self._primed_coordinator()
    # Same publish timestamp (no new publish) beyond the max age -> inert.
    coordinator._last_publish_mono = primed_mono - (coord.NAV_COORD_MAX_AGE_S + 0.1)
    self.assertEqual(coordinator.update(navi, "fork right", self._DT), (False, False))

  def test_missing_publish_timestamp_tracks_atc_source(self):
    # Stage 1: without a carrotNaviSP publisher there is no heartbeat to
    # watch; the constraint tracks the carrotManSP atcType, which modeld
    # re-reads every frame, so a dead stream clears the direction at the
    # source instead of being caught here.
    coordinator, _ = _make_coordinator(enabled=True)
    coordinator._enabled = True
    navi = _FakeNavi({"next": (True, 300)})
    navi.publishMonoTimeNanos = 0
    self.assertEqual(coordinator.update(navi, "fork right", self._DT), (True, False))

  def test_stream_resumes_after_stall(self):
    coordinator, navi, primed_ns, primed_mono = self._primed_coordinator()
    coordinator._last_publish_mono = primed_mono - (coord.NAV_COORD_MAX_AGE_S + 0.1)
    self.assertEqual(coordinator.update(navi, "fork right", self._DT), (False, False))
    # Fresh publish timestamp revives the constraint.
    navi.publishMonoTimeNanos = primed_ns + 1
    self.assertEqual(coordinator.update(navi, "fork right", self._DT), (True, False))


if __name__ == "__main__":
  unittest.main()


# tc-v61 P3: route-change revocation — a route recalculation must end the old
# maneuver's constraint until atcType changes or disappears. Fail-safe
# property: a route change may only ever REMOVE a constraint, never add one.
# NOTE: the trigger is the route identity (sessionId / route presence / planned
# total distance), NOT carrotNaviSP.generation — that field is the receiver's
# state tick and bumps on every App item update (~3 Hz on device), so keying
# revocation on it revoked the constraint on every publish.


class _FakeRouteMeta:
  def __init__(self, present: bool = True):
    self.present = present


class _FakeRoute:
  def __init__(self, total_distance_m: int = 0, present: bool = True):
    self.meta = _FakeRouteMeta(present)
    self.totalDistanceM = total_distance_m


class _RouteNavi(_FakeNavi):
  """Fake navi whose route identity is configurable. ``generation`` mirrors the
  real per-update state tick and is deliberately present-but-changing to prove
  consumers ignore it."""

  def __init__(self, distances=None, route_total: int = 0, session: str = "s1",
               generation: int = 0):
    super().__init__(distances)
    self.sessionId = session
    self.route = _FakeRoute(route_total, present=route_total > 0)
    self.generation = generation


class TestRouteChangeRevocation(unittest.TestCase):
  _DT = 0.01

  def _coordinator(self):
    coordinator, _ = _make_coordinator(enabled=True)
    coordinator._enabled = True
    return coordinator

  def test_no_change_keeps_constraint(self):
    coordinator = self._coordinator()
    navi = _RouteNavi({"next": (True, 300)}, route_total=7000, generation=1)
    self.assertEqual(coordinator.update(navi, "fork right", self._DT), (True, False))
    self.assertEqual(coordinator.update(navi, "atc right", self._DT), (True, False))

  def test_state_tick_does_not_revoke(self):
    # Regression: generation ticks on every App update while the route stays
    # the same. The constraint must survive (previously it was revoked ~3x/s).
    coordinator = self._coordinator()
    for tick in range(1, 30):
      navi = _RouteNavi({"next": (True, 300)}, route_total=7000, session="s1", generation=tick)
      self.assertEqual(coordinator.update(navi, "atc right", self._DT), (True, False), f"tick {tick}")

  def test_route_change_while_armed_revokes_same_direction(self):
    coordinator = self._coordinator()
    navi = _RouteNavi({"next": (True, 300)}, route_total=7000)
    self.assertEqual(coordinator.update(navi, "atc right", self._DT), (True, False))
    # Route recalculated (new planned total distance): the armed direction's constraint dies.
    navi2 = _RouteNavi({"next": (True, 300)}, route_total=8200)
    self.assertEqual(coordinator.update(navi2, "atc right", self._DT), (False, False))
    # ...and stays revoked while the same direction persists.
    self.assertEqual(coordinator.update(navi2, "atc right", self._DT), (False, False))
    # ...even while the state tick keeps ticking on the new route.
    navi3 = _RouteNavi({"next": (True, 300)}, route_total=8200, generation=99)
    self.assertEqual(coordinator.update(navi3, "atc right", self._DT), (False, False))

  def test_session_change_revokes(self):
    coordinator = self._coordinator()
    navi = _RouteNavi({"next": (True, 300)}, route_total=7000, session="s1")
    self.assertEqual(coordinator.update(navi, "atc right", self._DT), (True, False))
    navi2 = _RouteNavi({"next": (True, 300)}, route_total=7000, session="s2")
    self.assertEqual(coordinator.update(navi2, "atc right", self._DT), (False, False))

  def test_rearmed_direction_ends_revocation(self):
    coordinator = self._coordinator()
    navi = _RouteNavi({"next": (True, 300)}, route_total=7000)
    coordinator.update(navi, "atc right", self._DT)
    navi2 = _RouteNavi({"next": (True, 300)}, route_total=8200)
    self.assertEqual(coordinator.update(navi2, "atc right", self._DT), (False, False))
    # A different (re-armed) direction ends the revocation.
    self.assertEqual(coordinator.update(navi2, "atc left", self._DT), (False, True))
    self.assertEqual(coordinator.update(navi2, "atc right", self._DT), (True, False))

  def test_direction_disappear_clears_revocation(self):
    coordinator = self._coordinator()
    navi = _RouteNavi({"next": (True, 300)}, route_total=7000)
    coordinator.update(navi, "atc right", self._DT)
    navi2 = _RouteNavi({"next": (True, 300)}, route_total=8200)
    self.assertEqual(coordinator.update(navi2, "atc right", self._DT), (False, False))
    self.assertEqual(coordinator.update(navi2, "", self._DT), (False, False))
    # Same direction re-armed after the guidance cleared: constraint is back.
    self.assertEqual(coordinator.update(navi2, "atc right", self._DT), (True, False))

  def test_change_with_no_direction_does_not_revoke_future(self):
    coordinator = self._coordinator()
    navi = _RouteNavi({"next": (True, 300)}, route_total=7000)
    self.assertEqual(coordinator.update(navi, "", self._DT), (False, False))
    navi2 = _RouteNavi({"next": (True, 300)}, route_total=8200)
    self.assertEqual(coordinator.update(navi2, "", self._DT), (False, False))
    # Direction armed after a directionless change is a fresh maneuver.
    self.assertEqual(coordinator.update(navi2, "atc right", self._DT), (True, False))

  def test_change_never_adds_a_constraint(self):
    coordinator = self._coordinator()
    navi = _RouteNavi({"next": (True, 300)}, route_total=7000)
    self.assertEqual(coordinator.update(navi, "atc right", self._DT), (True, False))
    # A route change can only relax, never block: assert both flags are False after it.
    navi2 = _RouteNavi({"next": (True, 300)}, route_total=8200)
    blocks = coordinator.update(navi2, "atc right", self._DT)
    self.assertEqual(blocks, (False, False))


class TestNavAdvisoryLatch(unittest.TestCase):
  """Rising-edge advisories: one prompt per event, independent of state ticks."""

  def test_arrival_fires_once_while_remaining_at_destination(self):
    latch = coord.NavAdvisoryLatch()
    # Reproduces the C4 report: guidance active, remaining stuck at ~4 m while
    # the receiver keeps bumping generation. The advisory must fire exactly once.
    fired = [latch.update_arrival(True, True, 4) for _ in range(50)]
    self.assertEqual(fired.count(True), 1)
    self.assertTrue(fired[0])

  def test_arrival_rearms_for_new_route(self):
    latch = coord.NavAdvisoryLatch()
    self.assertTrue(latch.update_arrival(True, True, 480))
    self.assertFalse(latch.update_arrival(True, True, 10))
    # New destination far away: remaining leaves the re-arm margin -> resets.
    self.assertFalse(latch.update_arrival(True, True, 12000))
    self.assertTrue(latch.update_arrival(True, True, 490))

  def test_arrival_hysteresis_band_does_not_flap(self):
    latch = coord.NavAdvisoryLatch()
    self.assertTrue(latch.update_arrival(True, True, 495))
    # Jitter just past the 500 m gate but inside the +100 m margin: stays latched.
    self.assertFalse(latch.update_arrival(True, True, 540))
    self.assertFalse(latch.update_arrival(True, True, 495))
    # Well past the margin: re-arms for the next approach.
    self.assertFalse(latch.update_arrival(True, True, 650))
    self.assertTrue(latch.update_arrival(True, True, 495))

  def test_arrival_resets_when_guidance_inactive_or_route_absent(self):
    latch = coord.NavAdvisoryLatch()
    self.assertTrue(latch.update_arrival(True, True, 300))
    self.assertFalse(latch.update_arrival(False, True, 300))
    self.assertTrue(latch.update_arrival(True, True, 300))
    self.assertFalse(latch.update_arrival(True, False, 300))
    self.assertTrue(latch.update_arrival(True, True, 300))

  def test_exit_fires_once_and_rearms_after_clear(self):
    latch = coord.NavAdvisoryLatch()
    self.assertTrue(latch.update_exit("right", 300))
    self.assertFalse(latch.update_exit("right", 250))
    self.assertFalse(latch.update_exit("right", 780))
    self.assertFalse(latch.update_exit("right", 950))   # past margin -> re-arm
    self.assertTrue(latch.update_exit("right", 400))

  def test_exit_direction_clear_rearms(self):
    latch = coord.NavAdvisoryLatch()
    self.assertTrue(latch.update_exit("left", 200))
    self.assertFalse(latch.update_exit("", 200))
    self.assertTrue(latch.update_exit("left", 200))

  def test_turns_fire_once_per_pair(self):
    latch = coord.NavAdvisoryLatch()
    self.assertTrue(latch.update_turns(True, True, 12, 13, 150))
    self.assertFalse(latch.update_turns(True, True, 12, 13, 100))
    self.assertFalse(latch.update_turns(True, True, 12, 13, 450))  # hysteresis band
    self.assertFalse(latch.update_turns(True, True, 12, 13, 0))    # clears
    self.assertTrue(latch.update_turns(True, True, 12, 13, 150))

  def test_lane_hd_downgrade_once_per_spell(self):
    latch = coord.NavAdvisoryLatch()
    self.assertFalse(latch.update_lane_hd(True, True))
    self.assertTrue(latch.update_lane_hd(True, False))
    self.assertFalse(latch.update_lane_hd(True, False))
    self.assertFalse(latch.update_lane_hd(True, True))
    self.assertTrue(latch.update_lane_hd(True, False))
    # Unavailable probe resets the spell.
    self.assertFalse(latch.update_lane_hd(False, False))
    self.assertFalse(latch.update_lane_hd(True, False))


class TestTurnFamilyClassifier(unittest.TestCase):
  """tc-v61 P2: consecutive-turn classification (fail-inert on unknown codes)."""

  def test_unknown_codes_yield_empty(self):
    for code in (None, "", "x", True, -1, 999999):
      self.assertEqual(coord.navi_turn_family(code), "")

  def test_is_consecutive_turns_gates(self):
    # Distance gate: beyond the range there is nothing to prepare for.
    self.assertFalse(coord.is_consecutive_turns(12, 13, coord.CONSECUTIVE_TURN_NEXT_RANGE_M + 1))
    self.assertFalse(coord.is_consecutive_turns(12, 13, 0))
    self.assertFalse(coord.is_consecutive_turns(12, 13, -5))

  def test_classifier_matches_carrot_table_when_importable(self):
    if coord.NavTypeMapper is None:
      self.skipTest("carrot_serv not importable on this offline workstation")
    self.assertEqual(coord.navi_turn_family(12), "turn")     # left
    self.assertEqual(coord.navi_turn_family(13), "turn")     # right
    self.assertEqual(coord.navi_turn_family(131), "rotary")
    # forks / off-ramps belong to the exit advisory, not the turn family
    self.assertEqual(coord.navi_turn_family(7), "")
    self.assertEqual(coord.navi_turn_family(1006), "")
    self.assertTrue(coord.is_consecutive_turns(12, 13, coord.CONSECUTIVE_TURN_NEXT_RANGE_M))
