#!/usr/bin/env python3
"""
Offline unit tests for the P1 extensions of sunnypilot/carrot/carrot_navi_fusion.py
and sunnypilot/carrot/carrot_navi_coordination.py:

  * dual-source HD confidence merge (`merge_hd_lane_states`),
  * ETC lane guidance (`etc_lane_block_side` / `apply_etc_block`),
  * additive-only integration in `merge_carrot_navi_lanes` and
    `CarrotNaviLaneCoordinator.update`,
  * default-off invariance of every gate.

These run WITHOUT building cereal/gen (no pycapnp import), mirroring
test_carrot_navi_fusion.py. Every assertion here is about blocking decisions:
nothing in this tree may ever clear a blocked flag or initiate a lane change.
"""
import importlib.util
import pathlib
import sys
import unittest
from unittest import mock


_HERE = pathlib.Path(__file__).resolve().parent
_CARROT_DIR = _HERE.parent


def _load_module(filename: str, module_name: str):
  src = _CARROT_DIR / filename
  spec = importlib.util.spec_from_file_location(module_name, src)
  module = importlib.util.module_from_spec(spec)
  sys.modules[module_name] = module
  spec.loader.exec_module(module)
  return module


carrot_navi_fusion = _load_module("carrot_navi_fusion.py", "carrot_navi_fusion_p1_under_test")
carrot_navi_coordination = _load_module("carrot_navi_coordination.py", "carrot_navi_coordination_p1_under_test")

PUBLISH_NS = 1_000_000_000 * 10


# ----------------------------------------------------------------------------------
# Fixtures
# ----------------------------------------------------------------------------------

class _FakeCarStateSP:
  def __init__(self):
    self.carrotLaneValid = False
    self.carrotLeftLineBlocked = False
    self.carrotRightLineBlocked = False


class _FakeMeta:
  def __init__(self, present: bool = True, age_s: float = 0.1):
    self.present = present
    self.receivedMonoTimeNanos = PUBLISH_NS - int(age_s * 1e9)


class _FakeLane:
  def __init__(self, count: int, current_lane: int, available, present: bool = True, etc_info=None):
    self.meta = _FakeMeta(present)
    self.count = count
    self.currentLane = current_lane
    self.available = list(available)
    self.etcInfo = list(etc_info or [])


def _make_lane(count: int = 3, current_lane: int = 2, available=(1, 1, 1), present: bool = True, etc_info=None):
  return _FakeLane(count, current_lane, available, present, etc_info)


class _FakeLaneHD:
  def __init__(self, **kw):
    self.available = kw.get("available", True)
    self.hd = kw.get("hd", True)
    self.laneCount = kw.get("laneCount", 3)
    self.totalLaneCntConf = kw.get("totalLaneCntConf", 0.9)
    self.curLaneIdx0 = kw.get("curLaneIdx0", 1)
    self.curLaneNumConf = kw.get("curLaneNumConf", 0.9)
    self.slope = kw.get("slope", 0.0)
    self.leftBlocked = kw.get("leftBlocked", False)
    self.rightBlocked = kw.get("rightBlocked", False)
    self.laneRatio = kw.get("laneRatio", 0.0)
    self.laneRatioValid = kw.get("laneRatioValid", False)
    self.matchedPosValid = kw.get("matchedPosValid", False)
    self.matchedLatitude = kw.get("matchedLatitude", 0.0)
    self.matchedLongitude = kw.get("matchedLongitude", 0.0)


class _FakeNavi:
  def __init__(self, lane=None, lane_hd=None):
    self.laneCurrent = lane
    self.laneHD = lane_hd
    self.laneAhead = []
    self.vehicle = None
    self.publishMonoTimeNanos = PUBLISH_NS
    self.generation = 0


class _FakeFusionState:
  """carrotNaviFusionSP reader stand-in (only the P1 fields are exercised)."""

  def __init__(self, etc_side: int = 0, etc_types=None, hd_merged: bool = False, hd_conf: float = 0.0):
    self.etcLaneGuideSide = etc_side
    self.etcLaneTypes = list(etc_types or [])
    self.hdMerged = hd_merged
    self.hdMergeConfidence = hd_conf


def _state(**kw) -> dict:
  """An hd_lane_state()-shaped dict with usable defaults."""
  base = {
    "usable": True, "hd": True, "laneCount": 3, "curLaneIdx0": 1,
    "curLaneNumConf": 0.9, "totalLaneCntConf": 0.9, "slope": 0.0,
    "leftBlocked": False, "rightBlocked": False,
    "laneRatio": 0.0, "laneRatioValid": False, "ratioGated": False,
    "matchDistM": 0.0, "matchMismatch": False,
  }
  base.update(kw)
  return base


# ----------------------------------------------------------------------------------
# merge_hd_lane_states
# ----------------------------------------------------------------------------------

class TestMergeHdLaneStates(unittest.TestCase):
  def _merge(self, states):
    return carrot_navi_fusion.merge_hd_lane_states(states)

  def test_max_confidence_source_wins(self):
    high = _state(curLaneNumConf=0.9, totalLaneCntConf=0.9, laneCount=4, curLaneIdx0=2, slope=0.02)
    low = _state(curLaneNumConf=0.7, totalLaneCntConf=0.8, laneCount=3, curLaneIdx0=0, slope=-0.01)
    merged = self._merge([low, high])
    self.assertTrue(merged["usable"])
    self.assertEqual(merged["laneCount"], 4)
    self.assertEqual(merged["curLaneIdx0"], 2)
    self.assertAlmostEqual(merged["slope"], 0.02)
    self.assertAlmostEqual(merged["confidence"], 0.9 * 0.9)
    self.assertEqual(merged["sourceCount"], 2)

  def test_ratio_factor_only_applies_when_valid(self):
    # Valid ratio 0.5 halves an otherwise stronger source: 0.9*0.9*0.5 = 0.405.
    ratio_valid = _state(curLaneNumConf=0.9, totalLaneCntConf=0.9, laneCount=4, curLaneIdx0=2,
                         laneRatio=0.5, laneRatioValid=True)
    # Absent ratio is neutral (factor 1.0): 0.7*0.9 = 0.63 -> wins.
    ratio_absent = _state(curLaneNumConf=0.7, totalLaneCntConf=0.9, laneCount=3, curLaneIdx0=0,
                          laneRatio=0.1, laneRatioValid=False)
    merged = self._merge([ratio_valid, ratio_absent])
    self.assertEqual(merged["laneCount"], 3)
    self.assertEqual(merged["curLaneIdx0"], 0)
    self.assertAlmostEqual(merged["confidence"], 0.7 * 0.9)

    # A valid ratio at 0.9 keeps the stronger source on top: 0.9*0.9*0.9 = 0.729.
    ratio_valid_high = _state(curLaneNumConf=0.9, totalLaneCntConf=0.9, laneCount=4, curLaneIdx0=2,
                              laneRatio=0.9, laneRatioValid=True)
    merged = self._merge([ratio_valid_high, ratio_absent])
    self.assertEqual(merged["laneCount"], 4)
    self.assertAlmostEqual(merged["confidence"], 0.9 * 0.9 * 0.9)

  def test_blocked_flags_or_across_sources(self):
    winner = _state(curLaneNumConf=0.95, totalLaneCntConf=0.95, laneCount=4, curLaneIdx0=2,
                    leftBlocked=False, rightBlocked=False)
    loser = _state(curLaneNumConf=0.6, totalLaneCntConf=0.6, laneCount=3, curLaneIdx0=0,
                   leftBlocked=False, rightBlocked=True)
    merged = self._merge([winner, loser])
    self.assertEqual(merged["laneCount"], 4, "max-conf source still owns the lane geometry")
    self.assertFalse(merged["leftBlocked"])
    self.assertTrue(merged["rightBlocked"], "lower-conf source's block must survive the merge")

  def test_blocked_or_is_never_cleared_by_any_combination(self):
    for win_left in (False, True):
      for win_right in (False, True):
        for lose_left in (False, True):
          for lose_right in (False, True):
            winner = _state(curLaneNumConf=0.99, totalLaneCntConf=0.99,
                            leftBlocked=win_left, rightBlocked=win_right)
            loser = _state(curLaneNumConf=0.5, totalLaneCntConf=0.5,
                           leftBlocked=lose_left, rightBlocked=lose_right)
            merged = self._merge([winner, loser])
            self.assertEqual(merged["leftBlocked"], win_left or lose_left)
            self.assertEqual(merged["rightBlocked"], win_right or lose_right)
            # Additive invariant: the merge is a superset of every participant.
            self.assertGreaterEqual(int(merged["leftBlocked"]), int(win_left))
            self.assertGreaterEqual(int(merged["leftBlocked"]), int(lose_left))
            self.assertGreaterEqual(int(merged["rightBlocked"]), int(win_right))
            self.assertGreaterEqual(int(merged["rightBlocked"]), int(lose_right))

  def test_unusable_source_is_dropped_entirely(self):
    broken = _state(usable=False, curLaneNumConf=1.0, totalLaneCntConf=1.0,
                    leftBlocked=True, rightBlocked=True)
    good = _state(curLaneNumConf=0.6, totalLaneCntConf=0.6, laneCount=3, curLaneIdx0=1)
    merged = self._merge([broken, good])
    self.assertTrue(merged["usable"])
    self.assertEqual(merged["sourceCount"], 1)
    self.assertFalse(merged["leftBlocked"])
    self.assertFalse(merged["rightBlocked"])

  def test_match_mismatch_source_is_dropped(self):
    mismatched = _state(matchMismatch=True, curLaneNumConf=1.0, totalLaneCntConf=1.0,
                        laneCount=5, curLaneIdx0=3, leftBlocked=True, rightBlocked=True)
    good = _state(curLaneNumConf=0.8, totalLaneCntConf=0.9, laneCount=3, curLaneIdx0=1,
                  leftBlocked=True, rightBlocked=False)
    merged = self._merge([mismatched, good])
    self.assertTrue(merged["usable"])
    self.assertEqual(merged["sourceCount"], 1)
    self.assertEqual(merged["laneCount"], 3)
    self.assertEqual(merged["curLaneIdx0"], 1)
    self.assertTrue(merged["leftBlocked"])
    self.assertFalse(merged["rightBlocked"], "position-contradicted source must not add blocks")

  def test_ratio_gated_source_is_dropped(self):
    gated = _state(ratioGated=True, curLaneNumConf=1.0, totalLaneCntConf=1.0,
                   laneCount=5, curLaneIdx0=3, leftBlocked=True)
    good = _state(curLaneNumConf=0.7, totalLaneCntConf=0.7, laneCount=3, curLaneIdx0=1)
    merged = self._merge([gated, good])
    self.assertEqual(merged["sourceCount"], 1)
    self.assertEqual(merged["laneCount"], 3)
    self.assertFalse(merged["leftBlocked"])

  def test_only_contradicted_sources_yield_unusable(self):
    mismatched = _state(matchMismatch=True, leftBlocked=True, rightBlocked=True)
    gated = _state(ratioGated=True, leftBlocked=True)
    merged = self._merge([mismatched, gated])
    self.assertFalse(merged["usable"])
    self.assertFalse(merged["leftBlocked"])
    self.assertFalse(merged["rightBlocked"])
    self.assertEqual(merged["sourceCount"], 0)
    self.assertEqual(merged["confidence"], 0.0)

  def test_low_confidence_source_is_dropped(self):
    # hd_lane_state already flags these unusable; re-checked defensively for
    # hand-built dicts so a low-confidence claim can never drive the merge.
    low_cur = _state(curLaneNumConf=0.2, totalLaneCntConf=0.9, leftBlocked=True)
    low_total = _state(curLaneNumConf=0.9, totalLaneCntConf=0.1, leftBlocked=True)
    merged = self._merge([low_cur, low_total])
    self.assertFalse(merged["usable"])
    self.assertFalse(merged["leftBlocked"])
    self.assertEqual(merged["sourceCount"], 0)

  def test_invalid_lane_geometry_source_is_dropped(self):
    for bad in (_state(laneCount=0, curLaneIdx0=0, leftBlocked=True),
                _state(laneCount=3, curLaneIdx0=-1, leftBlocked=True),
                _state(laneCount=3, curLaneIdx0=3, leftBlocked=True)):
      merged = self._merge([bad])
      self.assertFalse(merged["usable"], bad)
      self.assertFalse(merged["leftBlocked"])

  def test_empty_and_malformed_inputs_are_inert(self):
    for states in ([], None, [None, "x", 3, {}]):
      merged = self._merge(states)
      self.assertFalse(merged["usable"])
      self.assertFalse(merged["leftBlocked"])
      self.assertFalse(merged["rightBlocked"])
      self.assertEqual(merged["sourceCount"], 0)

  def test_single_source_preserves_its_fields(self):
    src = _state(hd=True, laneCount=4, curLaneIdx0=2, slope=-0.03,
                 leftBlocked=True, rightBlocked=False, curLaneNumConf=0.85, totalLaneCntConf=0.8)
    merged = self._merge([src])
    self.assertTrue(merged["usable"])
    self.assertTrue(merged["hd"])
    self.assertEqual(merged["laneCount"], 4)
    self.assertEqual(merged["curLaneIdx0"], 2)
    self.assertAlmostEqual(merged["slope"], -0.03)
    self.assertTrue(merged["leftBlocked"])
    self.assertFalse(merged["rightBlocked"])
    self.assertAlmostEqual(merged["confidence"], 0.85 * 0.8)
    self.assertEqual(merged["sourceCount"], 1)

  def test_tie_prefers_first_source_deterministically(self):
    first = _state(curLaneNumConf=0.8, totalLaneCntConf=0.8, laneCount=4, curLaneIdx0=2)
    second = _state(curLaneNumConf=0.8, totalLaneCntConf=0.8, laneCount=3, curLaneIdx0=0)
    merged = self._merge([first, second])
    self.assertEqual(merged["laneCount"], 4)
    self.assertEqual(merged["curLaneIdx0"], 2)


# ----------------------------------------------------------------------------------
# etc_lane_block_side
# ----------------------------------------------------------------------------------

class TestEtcLaneBlockSide(unittest.TestCase):
  """ETC lane is the guided target; the opposite (non-ETC) side gets blocked."""

  def test_etc_lane_on_right_blocks_left(self):
    side = carrot_navi_fusion.etc_lane_block_side([0, 0, 1], 2)
    self.assertEqual(side, carrot_navi_fusion.ETC_GUIDE_SIDE_LEFT_BLOCKED)

  def test_etc_lane_on_left_blocks_right(self):
    side = carrot_navi_fusion.etc_lane_block_side([1, 0, 0], 2)
    self.assertEqual(side, carrot_navi_fusion.ETC_GUIDE_SIDE_RIGHT_BLOCKED)

  def test_already_on_etc_lane_is_inert(self):
    side = carrot_navi_fusion.etc_lane_block_side([0, 1, 0], 2)
    self.assertEqual(side, carrot_navi_fusion.ETC_GUIDE_SIDE_NONE)

  def test_etc_lanes_on_both_sides_are_ambiguous(self):
    side = carrot_navi_fusion.etc_lane_block_side([1, 0, 1], 2)
    self.assertEqual(side, carrot_navi_fusion.ETC_GUIDE_SIDE_NONE)

  def test_no_etc_lane_is_inert(self):
    side = carrot_navi_fusion.etc_lane_block_side([0, 0, 0], 2)
    self.assertEqual(side, carrot_navi_fusion.ETC_GUIDE_SIDE_NONE)

  def test_missing_or_malformed_data_is_inert(self):
    for etc_info in (None, [], "", "0,0,1", [None, "x", {}], (1,)):
      self.assertEqual(carrot_navi_fusion.etc_lane_block_side(etc_info, 1),
                       carrot_navi_fusion.ETC_GUIDE_SIDE_NONE)

  def test_out_of_range_current_lane_is_inert(self):
    for current_lane in (0, -1, 4, None, "x", True):
      self.assertEqual(carrot_navi_fusion.etc_lane_block_side([1, 0, 0], current_lane),
                       carrot_navi_fusion.ETC_GUIDE_SIDE_NONE)

  def test_etc_lane_types_override_etc_info(self):
    side = carrot_navi_fusion.etc_lane_block_side([0, 0, 0], 2, etc_lane_types=[0, 0, 1])
    self.assertEqual(side, carrot_navi_fusion.ETC_GUIDE_SIDE_LEFT_BLOCKED)

  def test_empty_etc_lane_types_falls_back_to_etc_info(self):
    side = carrot_navi_fusion.etc_lane_block_side([1, 0, 0], 2, etc_lane_types=[])
    self.assertEqual(side, carrot_navi_fusion.ETC_GUIDE_SIDE_RIGHT_BLOCKED)

  def test_boolean_entries_do_not_mark_etc_lanes(self):
    side = carrot_navi_fusion.etc_lane_block_side([True, 0, False], 2)
    self.assertEqual(side, carrot_navi_fusion.ETC_GUIDE_SIDE_NONE)

  def test_first_lane_and_last_lane_edge_cases(self):
    # Current lane is lane 1 (no left side exists); ETC lane to the right.
    self.assertEqual(carrot_navi_fusion.etc_lane_block_side([0, 1], 1),
                     carrot_navi_fusion.ETC_GUIDE_SIDE_LEFT_BLOCKED)
    # Current lane is the last lane; ETC lane to the left.
    self.assertEqual(carrot_navi_fusion.etc_lane_block_side([1, 0], 2),
                     carrot_navi_fusion.ETC_GUIDE_SIDE_RIGHT_BLOCKED)


# ----------------------------------------------------------------------------------
# merge_carrot_navi_lanes P1 integration
# ----------------------------------------------------------------------------------

class TestMergeCarrotNaviLanesP1(unittest.TestCase):
  def _merge(self, cs_sp, navi, **kw):
    carrot_navi_fusion.merge_carrot_navi_lanes(cs_sp, navi, **kw)
    return cs_sp

  def _open_lane_navi(self, **hd_kw):
    lane = _make_lane(count=4, current_lane=3, available=[1, 1, 1, 1])
    return _FakeNavi(lane=lane, lane_hd=_FakeLaneHD(available=True, laneCount=4, curLaneIdx0=2, **hd_kw))

  def test_default_gates_are_off_and_unchanged(self):
    # The param reader failing (offline) / returning the registered "0" must
    # leave the pre-P1 behaviour bit-for-bit identical.
    navi = self._open_lane_navi(leftBlocked=False, rightBlocked=False)
    extra = _state(curLaneNumConf=0.99, totalLaneCntConf=0.99, rightBlocked=True)
    fs = _FakeFusionState(etc_side=2)

    legacy = _FakeCarStateSP()
    carrot_navi_fusion.merge_carrot_navi_lanes(legacy, navi)

    with mock.patch.object(carrot_navi_fusion, "_read_bool_param", return_value=False) as reader:
      gated = self._merge(_FakeCarStateSP(), navi, fusion_state=fs, hd_states=[extra])
      self.assertEqual(reader.call_count, 2)
      self.assertEqual(sorted(call.args[0] for call in reader.call_args_list),
                       ["CarrotNavEtcLaneGuideEnabled", "CarrotNavHdConfidenceMergeEnabled"])

    for field in ("carrotLaneValid", "carrotLeftLineBlocked", "carrotRightLineBlocked"):
      self.assertEqual(getattr(gated, field), getattr(legacy, field), field)
    self.assertTrue(gated.carrotLaneValid)
    self.assertFalse(gated.carrotLeftLineBlocked)
    self.assertFalse(gated.carrotRightLineBlocked)

  def test_default_gates_off_without_param_access_still_inert(self):
    # The module-level fail-safe path: unreadable Params -> both gates False.
    navi = self._open_lane_navi(leftBlocked=False, rightBlocked=False)
    extra = _state(curLaneNumConf=0.99, totalLaneCntConf=0.99, leftBlocked=True)
    fs = _FakeFusionState(etc_side=1)

    class _BrokenParams:
      def get_bool(self, key, block=False):
        raise RuntimeError("params unavailable")

    with mock.patch.object(carrot_navi_fusion, "_PARAMS_HANDLE", _BrokenParams()):
      cs_sp = self._merge(_FakeCarStateSP(), navi, fusion_state=fs, hd_states=[extra])
    self.assertFalse(cs_sp.carrotLeftLineBlocked)
    self.assertFalse(cs_sp.carrotRightLineBlocked)

  def test_param_read_failure_is_not_latched(self):
    # A transient Params failure only disables the gates for that call; once
    # Params works again the switch can still turn the feature on.
    class _FlakyParams:
      def __init__(self):
        self.calls = 0

      def get_bool(self, key, block=False):
        self.calls += 1
        if self.calls == 1:
          raise RuntimeError("transient params failure")
        return key == "CarrotNavHdConfidenceMergeEnabled"

    flaky = _FlakyParams()
    with mock.patch.object(carrot_navi_fusion, "_PARAMS_HANDLE", flaky):
      self.assertFalse(carrot_navi_fusion._read_bool_param("CarrotNavHdConfidenceMergeEnabled"))
      self.assertTrue(carrot_navi_fusion._read_bool_param("CarrotNavHdConfidenceMergeEnabled"))
    self.assertEqual(flaky.calls, 2)

  def test_hd_confidence_merge_switched_on_adds_blocks_and_geometry(self):
    # Primary HD: left open, right blocked, conf 0.7*0.8*0.9 = 0.504.
    navi = self._open_lane_navi(leftBlocked=False, rightBlocked=True,
                                curLaneNumConf=0.7, totalLaneCntConf=0.8,
                                laneRatio=0.9, laneRatioValid=True)
    # Extra source: higher conf 0.9*0.9 = 0.81, left blocked.
    extra = _state(curLaneNumConf=0.9, totalLaneCntConf=0.9, laneCount=4, curLaneIdx0=1,
                   leftBlocked=True, rightBlocked=False)

    off = self._merge(_FakeCarStateSP(), navi, hd_states=[extra], hd_confidence_merge=False)
    self.assertFalse(off.carrotLeftLineBlocked)
    self.assertTrue(off.carrotRightLineBlocked)

    on = self._merge(_FakeCarStateSP(), navi, hd_states=[extra], hd_confidence_merge=True)
    self.assertTrue(on.carrotLaneValid)
    self.assertTrue(on.carrotLeftLineBlocked, "extra source block must be OR-ed in")
    self.assertTrue(on.carrotRightLineBlocked, "primary source block must survive the merge")

  def test_hd_merge_without_extra_states_matches_single_hd_state(self):
    navi = self._open_lane_navi(leftBlocked=True, rightBlocked=False)
    off = self._merge(_FakeCarStateSP(), navi, hd_confidence_merge=False)
    on = self._merge(_FakeCarStateSP(), navi, hd_confidence_merge=True)
    self.assertEqual(
      (on.carrotLaneValid, on.carrotLeftLineBlocked, on.carrotRightLineBlocked),
      (off.carrotLaneValid, off.carrotLeftLineBlocked, off.carrotRightLineBlocked))

  def test_hd_merge_never_clears_7714_block(self):
    # 7714 says the right lane is unavailable; a high-conf "open" extra state
    # and an open primary HD must not clear it.
    lane = _make_lane(count=3, current_lane=2, available=[1, 1, 0])
    navi = _FakeNavi(lane=lane, lane_hd=_FakeLaneHD(available=True, laneCount=3, curLaneIdx0=1,
                                                     leftBlocked=False, rightBlocked=False))
    extra = _state(curLaneNumConf=0.99, totalLaneCntConf=0.99, laneCount=3, curLaneIdx0=1,
                   leftBlocked=False, rightBlocked=False)
    cs_sp = self._merge(_FakeCarStateSP(), navi, hd_states=[extra], hd_confidence_merge=True)
    self.assertTrue(cs_sp.carrotRightLineBlocked)
    self.assertFalse(cs_sp.carrotLeftLineBlocked)

  def test_hd_merge_keeps_primary_block_against_open_extra(self):
    # 7714 open everywhere; primary HD blocks left, high-conf extra blocks
    # nothing -> left must stay blocked.
    navi = self._open_lane_navi(leftBlocked=True, rightBlocked=False,
                                curLaneNumConf=0.6, totalLaneCntConf=0.6)
    extra = _state(curLaneNumConf=0.99, totalLaneCntConf=0.99, laneCount=4, curLaneIdx0=2,
                   leftBlocked=False, rightBlocked=False)
    cs_sp = self._merge(_FakeCarStateSP(), navi, hd_states=[extra], hd_confidence_merge=True)
    self.assertTrue(cs_sp.carrotLeftLineBlocked)
    self.assertFalse(cs_sp.carrotRightLineBlocked)

  def test_hd_merge_drops_mismatched_extra_source(self):
    navi = _FakeNavi(lane=_make_lane(count=3, current_lane=2, available=[1, 1, 1]),
                     lane_hd=_FakeLaneHD(available=False))
    mismatched = _state(matchMismatch=True, curLaneNumConf=1.0, totalLaneCntConf=1.0,
                        leftBlocked=True, rightBlocked=True)
    cs_sp = self._merge(_FakeCarStateSP(), navi, hd_states=[mismatched], hd_confidence_merge=True)
    self.assertTrue(cs_sp.carrotLaneValid)  # 7714 availability path still valid
    self.assertFalse(cs_sp.carrotLeftLineBlocked)
    self.assertFalse(cs_sp.carrotRightLineBlocked)

  def test_etc_gate_off_ignores_fusion_side(self):
    for etc_side in (1, 2):
      cs_sp = self._merge(_FakeCarStateSP(), None, fusion_state=_FakeFusionState(etc_side=etc_side),
                          etc_lane_guide=False)
      self.assertFalse(cs_sp.carrotLaneValid)
      self.assertFalse(cs_sp.carrotLeftLineBlocked)
      self.assertFalse(cs_sp.carrotRightLineBlocked)

  def test_etc_gate_on_without_fusion_state_is_inert(self):
    cs_sp = self._merge(_FakeCarStateSP(), None, etc_lane_guide=True)
    self.assertFalse(cs_sp.carrotLaneValid)
    self.assertFalse(cs_sp.carrotLeftLineBlocked)
    self.assertFalse(cs_sp.carrotRightLineBlocked)

  def test_etc_gate_on_side_zero_or_unknown_is_inert(self):
    for etc_side in (0, 3, 255, None, "x"):
      cs_sp = self._merge(_FakeCarStateSP(), None, fusion_state=_FakeFusionState(etc_side=etc_side),
                          etc_lane_guide=True)
      self.assertFalse(cs_sp.carrotLaneValid, etc_side)
      self.assertFalse(cs_sp.carrotLeftLineBlocked)
      self.assertFalse(cs_sp.carrotRightLineBlocked)

  def test_etc_gate_on_left_side_blocks_left_only(self):
    cs_sp = self._merge(_FakeCarStateSP(), None, fusion_state=_FakeFusionState(etc_side=1),
                        etc_lane_guide=True)
    self.assertTrue(cs_sp.carrotLaneValid)
    self.assertTrue(cs_sp.carrotLeftLineBlocked)
    self.assertFalse(cs_sp.carrotRightLineBlocked)

  def test_etc_gate_on_right_side_blocks_right_only(self):
    cs_sp = self._merge(_FakeCarStateSP(), None, fusion_state=_FakeFusionState(etc_side=2),
                        etc_lane_guide=True)
    self.assertTrue(cs_sp.carrotLaneValid)
    self.assertFalse(cs_sp.carrotLeftLineBlocked)
    self.assertTrue(cs_sp.carrotRightLineBlocked)

  def test_etc_side_never_clears_existing_blocks(self):
    # 7714 blocks the right lane; the open left must be blocked by ETC side 1,
    # while the already-blocked right must survive a side-2 "duplicate".
    lane = _make_lane(count=3, current_lane=2, available=[1, 1, 0])
    navi = _FakeNavi(lane=lane, lane_hd=_FakeLaneHD(available=False))
    cs_left = self._merge(_FakeCarStateSP(), navi, fusion_state=_FakeFusionState(etc_side=1),
                          etc_lane_guide=True)
    self.assertTrue(cs_left.carrotRightLineBlocked)
    self.assertTrue(cs_left.carrotLeftLineBlocked)

    cs_right = self._merge(_FakeCarStateSP(), navi, fusion_state=_FakeFusionState(etc_side=2),
                           etc_lane_guide=True)
    self.assertTrue(cs_right.carrotRightLineBlocked)
    self.assertFalse(cs_right.carrotLeftLineBlocked)

  def test_etc_and_guide_and_hd_all_or_together(self):
    # 7706 guide steers left (blocks right), HD blocks left, ETC blocks left.
    lane = _make_lane(count=3, current_lane=2, available=[1, 1, 1])
    navi = _FakeNavi(lane=lane, lane_hd=_FakeLaneHD(available=True, laneCount=3, curLaneIdx0=1,
                                                     leftBlocked=True, rightBlocked=False))
    cs_sp = _FakeCarStateSP()
    carrot_navi_fusion.merge_carrot_navi_lanes(
      cs_sp, navi, "L", 1, True, fusion_state=_FakeFusionState(etc_side=1), etc_lane_guide=True)
    self.assertTrue(cs_sp.carrotLaneValid)
    self.assertTrue(cs_sp.carrotLeftLineBlocked)
    self.assertTrue(cs_sp.carrotRightLineBlocked)

  def test_param_reader_enables_both_gates(self):
    navi = self._open_lane_navi(leftBlocked=False, rightBlocked=False)
    extra = _state(curLaneNumConf=0.99, totalLaneCntConf=0.99, leftBlocked=True)
    fs = _FakeFusionState(etc_side=2)
    requested = []

    def fake_reader(key):
      requested.append(key)
      return True

    with mock.patch.object(carrot_navi_fusion, "_read_bool_param", side_effect=fake_reader):
      cs_sp = self._merge(_FakeCarStateSP(), navi, fusion_state=fs, hd_states=[extra])
    self.assertEqual(requested, ["CarrotNavHdConfidenceMergeEnabled", "CarrotNavEtcLaneGuideEnabled"])
    self.assertTrue(cs_sp.carrotLeftLineBlocked)
    self.assertTrue(cs_sp.carrotRightLineBlocked)

  def test_any_path_never_clears_a_true_block(self):
    # Exhaustive: for every source combination the output block flags are the
    # OR of the contributing sources, never a cleared flag.
    combos = []
    for lane_cfg in (([1, 1, 1], 2), ([0, 1, 1], 2), ([1, 1, 0], 2)):
      available, current = lane_cfg
      lane = _make_lane(count=3, current_lane=current, available=available)
      for hd_left in (False, True):
        for hd_right in (False, True):
          for extra_left in (False, True):
            for extra_right in (False, True):
              for etc_side in (0, 1, 2):
                navi = _FakeNavi(lane=lane, lane_hd=_FakeLaneHD(
                  available=True, laneCount=3, curLaneIdx0=1, leftBlocked=hd_left, rightBlocked=hd_right))
                extra = _state(curLaneNumConf=0.95, totalLaneCntConf=0.95, laneCount=3, curLaneIdx0=1,
                               leftBlocked=extra_left, rightBlocked=extra_right)
                cs_sp = self._merge(_FakeCarStateSP(), navi, hd_states=[extra],
                                    hd_confidence_merge=True,
                                    fusion_state=_FakeFusionState(etc_side=etc_side),
                                    etc_lane_guide=True)
                base_left = available[0] == 0  # 7714 left adjacency (index 0) unavailable
                base_right = available[2] == 0
                expected_left = base_left or hd_left or extra_left or (etc_side == 1)
                expected_right = base_right or hd_right or extra_right or (etc_side == 2)
                self.assertEqual(cs_sp.carrotLeftLineBlocked, expected_left,
                                 (available, hd_left, extra_left, etc_side))
                self.assertEqual(cs_sp.carrotRightLineBlocked, expected_right,
                                 (available, hd_right, extra_right, etc_side))


# ----------------------------------------------------------------------------------
# carrot_navi_coordination additive ETC overlay
# ----------------------------------------------------------------------------------

class _FakeGuidance:
  def __init__(self, present: bool, distance_m: int):
    self.present = present
    self.distanceM = distance_m

    class _Meta:
      def __init__(self, present_flag):
        self.present = present_flag

    self.meta = _Meta(present)


class _FakeNaviForCoord:
  def __init__(self, distance_m: int = 300, present: bool = True):
    self.guidanceNext = _FakeGuidance(present, distance_m)
    self.guidanceCurrent = _FakeGuidance(False, 0)
    self.publishMonoTimeNanos = PUBLISH_NS
    self.generation = 0


class _FakeParams:
  def __init__(self, enabled: bool):
    self.enabled = enabled

  def get(self, key: str, return_default: bool = False) -> bool:
    assert key == "CarrotNavLaneCoordination", key
    return self.enabled


class TestCoordinationEtcOverlay(unittest.TestCase):
  _DT = 0.01

  def _coordinator(self, enabled: bool = True, etc_enabled: bool = True):
    coordinator = carrot_navi_coordination.CarrotNaviLaneCoordinator(_FakeParams(enabled))
    coordinator._enabled = enabled
    return coordinator

  def test_apply_etc_block_is_additive_only(self):
    apply_etc = carrot_navi_coordination.apply_etc_block
    self.assertEqual(apply_etc(False, False, 0), (False, False))
    self.assertEqual(apply_etc(False, False, 1), (True, False))
    self.assertEqual(apply_etc(False, False, 2), (False, True))
    # Never clears an existing block, only ORs the ETC side on top.
    self.assertEqual(apply_etc(True, False, 1), (True, False))
    self.assertEqual(apply_etc(True, False, 2), (True, True))
    self.assertEqual(apply_etc(False, True, 1), (True, True))
    self.assertEqual(apply_etc(True, True, 0), (True, True))
    self.assertEqual(apply_etc(True, True, 2), (True, True))

  def test_apply_etc_block_ignores_unknown_or_malformed_side(self):
    apply_etc = carrot_navi_coordination.apply_etc_block
    for side in (3, 255, -1, None, "x", True):
      self.assertEqual(apply_etc(False, False, side), (False, False), side)
      self.assertEqual(apply_etc(True, False, side), (True, False), side)

  def test_exhaustive_overlay_never_clears(self):
    apply_etc = carrot_navi_coordination.apply_etc_block
    for left in (False, True):
      for right in (False, True):
        for side in (0, 1, 2):
          out_left, out_right = apply_etc(left, right, side)
          self.assertGreaterEqual(int(out_left), int(left))
          self.assertGreaterEqual(int(out_right), int(right))

  def test_default_update_unchanged(self):
    coordinator = self._coordinator()
    navi = _FakeNaviForCoord(300)
    self.assertEqual(coordinator.update(navi, "fork right", self._DT), (True, False))
    self.assertEqual(coordinator.update(navi, "fork left", self._DT), (False, True))

  def test_etc_side_ors_onto_exit_constraint(self):
    coordinator = self._coordinator()
    navi = _FakeNaviForCoord(300)
    # Exit right already blocks left; an ETC side-2 (right) block adds the other side.
    self.assertEqual(coordinator.update(navi, "fork right", self._DT, etc_block_side=2), (True, True))
    # Exit left blocks right; ETC side 1 adds left.
    self.assertEqual(coordinator.update(navi, "fork left", self._DT, etc_block_side=1), (True, True))

  def test_etc_side_alone_carries_without_lateral_guidance(self):
    coordinator = self._coordinator()
    navi = _FakeNaviForCoord(300)
    self.assertEqual(coordinator.update(navi, "straight", self._DT, etc_block_side=1), (True, False))
    self.assertEqual(coordinator.update(navi, "", self._DT, etc_block_side=2), (False, True))

  def test_etc_side_applies_outside_exit_window(self):
    coordinator = self._coordinator()
    navi = _FakeNaviForCoord(carrot_navi_coordination.EXIT_CONSTRAINT_RANGE_M + 500)
    self.assertEqual(coordinator.update(navi, "fork right", self._DT), (False, False))
    self.assertEqual(coordinator.update(navi, "fork right", self._DT, etc_block_side=1), (True, False))

  def test_disabled_coordinator_ignores_etc_side(self):
    coordinator = self._coordinator(enabled=False)
    navi = _FakeNaviForCoord(300)
    self.assertEqual(coordinator.update(navi, "fork right", self._DT, etc_block_side=1), (False, False))

  def test_etc_overlay_keeps_param_surface_unchanged(self):
    # Reading a second param here would break the 1 Hz throttled single-key
    # surface (and the existing _FakeParams contract); the caller gates ETC.
    coordinator = self._coordinator()
    navi = _FakeNaviForCoord(300)
    for _ in range(5):
      coordinator.update(navi, "fork right", self._DT, etc_block_side=1)
    self.assertTrue(coordinator._enabled)


if __name__ == "__main__":
  unittest.main()
