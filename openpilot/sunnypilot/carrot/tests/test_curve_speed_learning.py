"""
Copyright (c) 2026-, sunnypilot and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
"""
Tests for the StarPilot curve-speed learning port (sunnypilot/carrot/curve_speed_learning/).

Pure logic and a Params-free runtime shell, so these run without cereal. Run with:

    cd /e/sp && PYTHONPATH=. python -m pytest \\
      openpilot/sunnypilot/carrot/tests/test_curve_speed_learning.py -q

Properties anchored on starpilot/curve_speed/learning.py:
  * an empty curve returns the prior fit and never leaves the baseline (invariance),
  * 24 log-spaced buckets, history weight capped at 600 (:9-20),
  * the monotone fit never falls as curvature tightens (:54-66),
  * v1 JSON documents round-trip; corrupt ones load as invalid, never partially (:93-128),
  * nudges clamp to [1.2, 3.2] with weight 20 (:18-19, 23, 160-163),
  * the runtime's comfort_fn is None while disabled or sample-less (baseline invariance),
  * P4 nav feed gate (0 < |k| < 0.05 1/m, dist >= 0, samples > 0, v > 5 m/s, accel >= 1.3)
    defaults off and records only samples that never raise the 24-point budget.
"""
import os
import sys
import tempfile
import types
import unittest

from openpilot.sunnypilot.carrot.curve_speed_learning.learning import (
  BUCKET_COUNT,
  CURVATURES,
  MAX_COMFORT,
  MIN_COMFORT,
  LearnedCurve,
  bucket_index,
  interpolate,
)

# openpilot.common.params pulls swaglog -> hardware -> gpio -> fcntl at import time,
# and loads libparams_c.so on device builds; neither exists on a Windows/PC host.
# Keep the runtime importable with a stub module so the runtime tests run (skip=0);
# every runtime here is built with the dict-backed _FakeParams below.
_params_saved = sys.modules.get('openpilot.common.params')
_params_temp = False
try:
  from openpilot.common.params import Params  # noqa: F401
except (ImportError, OSError):
  _params_mod = types.ModuleType('openpilot.common.params')

  class _ParamsStub:
    # Permissive: sibling tests in the same interpreter may construct a
    # runtime without an explicit params argument after this module imported
    # the runtime class against this stub. Every test here injects its own
    # _FakeParams for real assertions.
    def __init__(self, *args, **kwargs):
      pass

    def get(self, *args, **kwargs):
      return None

    def get_bool(self, *args, **kwargs):
      return False

    def get_int(self, *args, **kwargs):
      return 0

    def get_float(self, *args, **kwargs):
      return 0.0

    def put(self, *args, **kwargs):
      return None

  _params_mod.Params = _ParamsStub
  sys.modules['openpilot.common.params'] = _params_mod
  _params_temp = True

try:
  from openpilot.sunnypilot.carrot.curve_speed_learning.runtime import (
    CurveSpeedLearningRuntime,
    nav_curve_feed_sample,
  )
  _RUNTIME_AVAILABLE = True
except (ImportError, OSError):
  CurveSpeedLearningRuntime = None
  nav_curve_feed_sample = None
  _RUNTIME_AVAILABLE = False
finally:
  # Never leave the raising stub in sys.modules: sibling nav-fusion tests
  # import real-ish params stubs of their own and a poisoned module here makes
  # them see a fake "real Params" and fail at construction.
  if _params_temp:
    if _params_saved is None:
      sys.modules.pop('openpilot.common.params', None)
    else:
      sys.modules['openpilot.common.params'] = _params_saved


class TestLearnedCurve(unittest.TestCase):
  def test_grid_has_24_log_buckets(self):
    self.assertEqual(BUCKET_COUNT, 24)
    self.assertEqual(len(CURVATURES), 24)
    ratios = [b / a for a, b in zip(CURVATURES, CURVATURES[1:], strict=False)]
    # grid values are rounded to 6 decimals (KEYS), so the log spacing is equal only to ~3e-4
    self.assertTrue(all(abs(r - ratios[0]) < 1e-3 for r in ratios), "log-spaced grid")

  def test_bucket_index_nearest_log(self):
    self.assertEqual(bucket_index(0.0005), 0)
    self.assertEqual(bucket_index(0.02), 23)
    self.assertEqual(bucket_index(-0.0015), bucket_index(0.0015), "sign ignored")

  def test_empty_curve_comfort_is_the_prior(self):
    curve = LearnedCurve()
    prior = interpolate(0.003, (0.001, 0.003, 0.01, 0.03, 0.1), (1.5, 1.8, 2.2, 2.6, 2.9))
    # comfort interpolates the prior across the 24-point fit grid, so 0.003 sits between
    # grid nodes; assert it tracks the prior within a node width.
    self.assertAlmostEqual(curve.comfort(0.003), prior, delta=0.05)

  def test_observe_pulls_comfort_toward_samples(self):
    curve = LearnedCurve()
    for _ in range(500):
      curve.observe(0.01, 1.5)
    self.assertLess(curve.comfort(0.01), 2.2, "500 samples at 1.5 must drag the fit below the 2.2 prior")
    self.assertGreaterEqual(curve.comfort(0.01), 1.2)

  def test_fit_is_monotone_in_curvature(self):
    curve = LearnedCurve()
    for k, a in ((0.002, 1.3), (0.006, 2.8), (0.015, 1.4)):
      for _ in range(300):
        curve.observe(k, a)
    values = [curve.comfort(k) for k in CURVATURES]
    self.assertTrue(all(b >= a - 1e-9 for a, b in zip(values, values[1:], strict=False)), "isotonic fit never falls")

  def test_history_weight_cap(self):
    curve = LearnedCurve()
    for _ in range(5000):
      curve.observe(0.01, 1.5)
    curve.observe(0.01, 3.0)
    # effective history capped at HISTORY_WEIGHT=600: one new sample moves the average by 1/601
    self.assertLess(curve.comfort(0.01), 1.6)

  def test_nudge_clamps_and_weights(self):
    curve = LearnedCurve()
    curve.nudge(0.01, 99.0)
    doc = curve.document()["buckets"]
    self.assertEqual(list(doc.values())[0]["count"], 20, "NUDGE_WEIGHT=20")
    self.assertAlmostEqual(list(doc.values())[0]["average"], 3.2, places=9, msg="clamped to MAX_COMFORT")

  def test_document_roundtrip(self):
    curve = LearnedCurve()
    curve.observe(0.008, 2.1)
    reloaded = LearnedCurve.load(curve.document())
    self.assertTrue(reloaded.valid)
    self.assertAlmostEqual(reloaded.curve.comfort(0.008), curve.comfort(0.008), places=12)

  def test_corrupt_document_never_partial(self):
    bad = {"version": 1, "buckets": {"0.008": {"average": "x", "count": 1}}}
    result = LearnedCurve.load(bad)
    self.assertFalse(result.valid)
    self.assertFalse(result.curve.dirty)

  def test_legacy_document_loads(self):
    result = LearnedCurve.load({"0.008": {"average": 2.0, "count": 5}})
    self.assertTrue(result.valid)
    self.assertTrue(result.migrated)


class _FakeParams:
  """Params-shaped stub over a temp dir: get_bool/get/put plus the get_param_path the
  persistence writer needs (curve_speed_persistence.read_saved)."""

  def __init__(self):
    self.data = {}
    self._dir = os.path.join(tempfile.mkdtemp(prefix="curve_learning_test_"), "params", "d")
    os.makedirs(self._dir, exist_ok=True)

  def get_param_path(self, key):
    return os.path.join(self._dir, key)

  def get_bool(self, key, default=False):
    value = self.data.get(key, default)
    if isinstance(value, str):
      return value.lower() in ('1', 'true', 'yes')
    return bool(value)

  def get(self, key, default=None):
    return self.data.get(key, default)

  def put(self, key, value):
    self.data[key] = str(value)


def _fusion(curvature=0.01, dist=30.0, samples=2, publish_ns=1_000_000_000):
  """carrotNaviFusionSP stub carrying the P4 curveFeed fields (custom.capnp @24-26)."""
  return types.SimpleNamespace(
    publishMonoTimeNanos=publish_ns,
    curveFeedCurvature=curvature,
    curveFeedDistM=dist,
    curveFeedSamples=samples,
  )


def _sm(curvature=0.0, fusion=None, active=False, lead=False, with_fusion=True):
  state = {
    'controlsState': types.SimpleNamespace(desiredCurvature=curvature),
    'selfdriveState': types.SimpleNamespace(active=active),
    'radarState': types.SimpleNamespace(leadOne=types.SimpleNamespace(present=lead)),
  }
  if with_fusion:
    state['carrotNaviFusionSP'] = fusion
  return state


def _cs(v_ego=12.0):
  return types.SimpleNamespace(vEgo=v_ego, leftBlinker=False, rightBlinker=False, gasPressed=False, brakePressed=False)


@unittest.skipUnless(_RUNTIME_AVAILABLE, "openpilot.common.params native lib unavailable on this host")
class TestRuntimeBaselineInvariance(unittest.TestCase):
  def _runtime(self, params):
    return CurveSpeedLearningRuntime(params)

  def test_comfort_fn_none_when_disabled_or_unlearned(self):
    params = _FakeParams()
    runtime = self._runtime(params)
    self.assertIsNone(runtime.comfort_fn(), "disabled -> baseline")
    params.data["CurveSpeedLearning"] = "1"
    runtime.refresh_params(0.0)
    self.assertIsNone(runtime.comfort_fn(), "enabled but sample-less -> baseline")

  def test_comfort_fn_appears_after_a_sample(self):
    params = _FakeParams()
    params.data["CurveSpeedLearning"] = "1"
    runtime = self._runtime(params)
    runtime.refresh_params(0.0)
    runtime.curve.observe(0.01, 2.0)
    runtime._has_samples = True
    fn = runtime.comfort_fn()
    self.assertIsNotNone(fn)
    self.assertAlmostEqual(fn(0.01), runtime.curve.comfort(0.01), places=12)

  def test_feedback_key_consumed_and_cleared(self):
    params = _FakeParams()
    params.data["CurveSpeedLearning"] = "1"
    params.data["CurveSpeedFeedback"] = "up"
    runtime = self._runtime(params)
    runtime.refresh_params(0.0)
    self.assertEqual(params.data["CurveSpeedFeedback"], "", "feedback consumed on read")
    # no scene yet -> no nudge recorded, key still cleared
    self.assertFalse(runtime.curve.dirty)


@unittest.skipUnless(_RUNTIME_AVAILABLE, "openpilot.common.params native lib unavailable on this host")
class TestNavCurveFeedSample(unittest.TestCase):
  """P4 pure gate: carrotNaviFusionSP curveFeed* -> (|curvature|, measured_accel) or None."""

  def test_accepts_plausible_sample(self):
    self.assertEqual(nav_curve_feed_sample(_fusion(curvature=-0.01), 10.0, 1.5), (0.01, 1.5))
    # exact gates: dist 0 allowed, v above 5 m/s, accel >= 1.3, curvature below 0.05
    self.assertEqual(nav_curve_feed_sample(_fusion(curvature=0.04, dist=0.0, samples=1), 5.0001, 1.3), (0.04, 1.3))

  def test_rejects_curvature_out_of_range(self):
    for curvature in (0.0, 0.05, 0.050001, 0.2, -0.2, float('nan'), float('inf'), float('-inf')):
      with self.subTest(curvature=curvature):
        self.assertIsNone(nav_curve_feed_sample(_fusion(curvature=curvature), 10.0, 1.5))

  def test_rejects_bad_distance_samples_speed_accel(self):
    cases = (
      (_fusion(dist=-0.01), 10.0, 1.5),
      (_fusion(dist=float('nan')), 10.0, 1.5),
      (_fusion(dist=float('inf')), 10.0, 1.5),
      (_fusion(samples=0), 10.0, 1.5),
      (_fusion(samples=-1), 10.0, 1.5),
      (_fusion(samples=float('nan')), 10.0, 1.5),
      (_fusion(), 5.0, 1.5),
      (_fusion(), 4.9, 1.5),
      (_fusion(), float('nan'), 1.5),
      (_fusion(), 10.0, 1.29),
      (_fusion(), 10.0, float('nan')),
      (_fusion(), 10.0, -2.0),
    )
    for fusion, v_ego, measured_accel in cases:
      with self.subTest(v_ego=v_ego, measured_accel=measured_accel):
        self.assertIsNone(nav_curve_feed_sample(fusion, v_ego, measured_accel))

  def test_rejects_missing_or_malformed_fusion(self):
    self.assertIsNone(nav_curve_feed_sample(None, 10.0, 1.5))
    self.assertIsNone(nav_curve_feed_sample(types.SimpleNamespace(), 10.0, 1.5))
    self.assertIsNone(nav_curve_feed_sample(_fusion(curvature='nan'), 10.0, 1.5))
    self.assertIsNone(nav_curve_feed_sample(_fusion(curvature='not-a-number'), 10.0, 1.5))


@unittest.skipUnless(_RUNTIME_AVAILABLE, "openpilot.common.params native lib unavailable on this host")
class TestNavCurveFeedRuntime(unittest.TestCase):
  """P4 runtime wiring: opt-in nav feed into the same learned budget, tighten-only."""

  def _runtime(self, params):
    runtime = CurveSpeedLearningRuntime(params)
    self.addCleanup(runtime.close)
    return runtime

  def _drive_trainable(self, runtime, fusion_at, ticks=33, v_ego=12.0, start=0.0, curvature=0.0):
    """Seed a seen lead, clear it for > LEAD_CLEAR_S, then hold > TRAINING_SETTLE_S.

    Uses a 0.1 s planner tick: 0.2 s ticks hit float rounding above MAX_STEP_S=0.2
    (e.g. 0.4 - 0.2) and would reset the session on PC.
    """
    cs = _cs(v_ego)
    for i in range(ticks):
      now = start + i * 0.1
      fusion = fusion_at(i, now) if callable(fusion_at) else fusion_at
      runtime.update(_sm(curvature=curvature, fusion=fusion, lead=(i == 0)), cs, now)

  def test_both_switches_default_off(self):
    params = _FakeParams()
    params.data['CarrotNavCurveLearnFeedEnabled'] = '1'  # nav key alone must not enable anything
    runtime = self._runtime(params)
    runtime.refresh_params(0.0)
    self.assertFalse(runtime.enabled)
    self.assertFalse(runtime.nav_feed_enabled)
    self._drive_trainable(runtime, lambda i, now: _fusion(publish_ns=1_000 + i))
    self.assertEqual(runtime.nav_feed_count, 0)
    self.assertEqual(runtime.curve.document()['buckets'], {})
    self.assertIsNone(runtime.comfort_fn())

  def test_nav_switch_off_keeps_visual_baseline(self):
    params = _FakeParams()
    params.data['CurveSpeedLearning'] = '1'
    runtime = self._runtime(params)
    runtime.refresh_params(0.0)
    self.assertTrue(runtime.enabled)
    self.assertFalse(runtime.nav_feed_enabled)
    before = tuple(runtime.curve.comfort(k) for k in CURVATURES)
    self._drive_trainable(runtime, lambda i, now: _fusion(curvature=0.01, publish_ns=2_000 + i))
    self.assertEqual(runtime.nav_feed_count, 0)
    self.assertEqual(runtime.curve.document()['buckets'], {})
    self.assertEqual(tuple(runtime.curve.comfort(k) for k in CURVATURES), before)
    self.assertIsNone(runtime.comfort_fn(), "nav feed off -> no new sample -> baseline")

  def test_visual_sampling_unchanged_when_nav_off(self):
    params = _FakeParams()
    params.data['CurveSpeedLearning'] = '1'
    runtime = self._runtime(params)
    # visual-only in-curve sample (v=12 m/s, desiredCurvature=0.01 -> 1.44 m/s^2)
    self._drive_trainable(runtime, lambda i, now: _fusion(curvature=0.01, publish_ns=3_000 + i), curvature=0.01)
    self.assertTrue(runtime._has_samples, "visual observe path still records samples with nav feed off")
    self.assertTrue(runtime.curve.document()['buckets'])
    self.assertEqual(runtime.nav_feed_count, 0)
    self.assertIsNotNone(runtime.comfort_fn())

  def test_stale_or_unpublished_fusion_frame_is_ignored(self):
    params = _FakeParams()
    params.data['CurveSpeedLearning'] = '1'
    params.data['CarrotNavCurveLearnFeedEnabled'] = '1'
    runtime = self._runtime(params)
    # publishMonoTimeNanos == 0 means the publisher has not stamped a frame
    self._drive_trainable(runtime, lambda i, now: _fusion(curvature=0.01, publish_ns=0))
    self.assertEqual(runtime.nav_feed_count, 0)
    self.assertEqual(runtime.curve.document()['buckets'], {})
    self.assertIsNone(runtime.comfort_fn())

  def test_nav_feed_records_a_tightening_sample(self):
    params = _FakeParams()
    params.data['CurveSpeedLearning'] = '1'
    params.data['CarrotNavCurveLearnFeedEnabled'] = '1'
    runtime = self._runtime(params)
    before = tuple(runtime.curve.comfort(k) for k in CURVATURES)
    # v=12 m/s, k=0.01 -> 1.44 m/s^2: in-curve (>=1.3) and below the prior budget (~2.2)
    self._drive_trainable(runtime, lambda i, now: _fusion(curvature=0.01, dist=30.0, samples=2, publish_ns=1_000_000_000 + i * 50_000_000))
    self.assertGreaterEqual(runtime.nav_feed_count, 1, "distinct publish frames each feed once after settle")
    self.assertLessEqual(runtime.nav_feed_count, 33)
    self.assertTrue(runtime.curve.document()['buckets'], "nav sample lands in the shared learned buckets")
    self.assertTrue(runtime.curve.dirty, "nav sample is persistable through the existing channel")
    after = tuple(runtime.curve.comfort(k) for k in CURVATURES)
    for b, a in zip(before, after):
      self.assertLessEqual(a, b + 1e-9, "feed may only tighten the budget")
    self.assertTrue(any(a < b - 1e-9 for b, a in zip(before, after)), "accepted sample measurably tightens")
    fn = runtime.comfort_fn()
    self.assertIsNotNone(fn)
    for k in CURVATURES:
      self.assertGreaterEqual(fn(k), MIN_COMFORT)
      self.assertLessEqual(fn(k), MAX_COMFORT)

  def test_nav_feed_dedups_same_publish_frame(self):
    params = _FakeParams()
    params.data['CurveSpeedLearning'] = '1'
    params.data['CarrotNavCurveLearnFeedEnabled'] = '1'
    runtime = self._runtime(params)
    frame = _fusion(curvature=0.01, dist=30.0, samples=2, publish_ns=4242)
    self._drive_trainable(runtime, frame)
    self.assertEqual(runtime.nav_feed_count, 1)
    for j in range(1, 4):
      runtime.update(_sm(fusion=frame), _cs(), 3.3 + (j - 1) * 0.1)
    self.assertEqual(runtime.nav_feed_count, 1, "same publish frame is consumed once")
    newer = _fusion(curvature=0.012, dist=25.0, samples=1, publish_ns=4243)
    runtime.update(_sm(fusion=newer), _cs(), 3.6)
    self.assertEqual(runtime.nav_feed_count, 2, "a newer publish frame feeds once more")

  def test_nav_feed_rejects_invalid_fusion_without_touching_budget(self):
    params = _FakeParams()
    params.data['CurveSpeedLearning'] = '1'
    params.data['CarrotNavCurveLearnFeedEnabled'] = '1'
    runtime = self._runtime(params)
    runtime.update(_sm(with_fusion=False, lead=True), _cs(), 0.0)  # service key absent
    malformed = types.SimpleNamespace(publishMonoTimeNanos=5, curveFeedCurvature='x', curveFeedDistM=0.0, curveFeedSamples=1)
    runtime.update(_sm(fusion=malformed), _cs(), 0.2)
    self._drive_trainable(runtime, lambda i, now: _fusion(samples=0, publish_ns=500 + i), start=0.4)
    self.assertEqual(runtime.nav_feed_count, 0)
    self.assertEqual(runtime.curve.document()['buckets'], {})
    self.assertIsNone(runtime.comfort_fn())

  def test_nav_feed_cannot_raise_budget_on_learned_curve(self):
    params = _FakeParams()
    params.data['CurveSpeedLearning'] = '1'
    params.data['CarrotNavCurveLearnFeedEnabled'] = '1'
    runtime = self._runtime(params)
    # pre-seed a non-prior curve with a pooled violation (high accel at low curvature)
    for _ in range(30):
      runtime.curve.observe(0.0015, 2.9)
      runtime.curve.observe(0.015, 1.3)
    runtime._has_samples = True
    before = tuple(runtime.curve.comfort(k) for k in CURVATURES)
    # v=25 m/s, k=0.015 -> 9.375 m/s^2 implied accel: a loosening feed attempt
    self._drive_trainable(runtime, lambda i, now: _fusion(curvature=0.015, dist=10.0, samples=3, publish_ns=9_000 + i), v_ego=25.0)
    after = tuple(runtime.curve.comfort(k) for k in CURVATURES)
    for b, a in zip(before, after):
      self.assertLessEqual(a, b + 1e-9, "high-accel nav frame must not loosen the budget")
    fn = runtime.comfort_fn()
    self.assertIsNotNone(fn)
    for k in CURVATURES:
      self.assertLessEqual(fn(k), MAX_COMFORT)


if __name__ == "__main__":
  unittest.main()
