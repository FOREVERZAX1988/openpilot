"""
Copyright (c) 2026-, sunnypilot and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
"""Session-local learning runtime for the carrot curve-speed baseline.

Adapted from StarPilot ``starpilot/curve_speed/runtime.py`` + ``preferences.py`` to this fork's
layering: the carrot ``curve_speed`` envelope stays the baseline and the learned comfort curve
is applied only as a *per-point lateral-acceleration budget* through ``comfort_fn()``. When the
master switch is off, the saved document is invalid, or no sample has been collected yet,
``comfort_fn()`` returns ``None`` and the caller runs the baseline byte-for-byte unchanged
(baseline invariance).

Numeric anchors are starpilot/curve_speed line numbers ("/e/StarPilot/openpilot/starpilot/"):
runtime.py:11 TRAINING_QUIET_NS 5 s, :12 TRAINING_SETTLE_NS 2 s, :13 LEAD_CLEAR_NS 1 s,
:16 PERSIST_INTERVAL_NS 30 s, :17 CRUISING_SPEED 5 m/s, :20 IN_CURVE_ACCEL 1.3, :21 NUDGE 0.15,
runtime.py:347-352 trainable gate, :354-359 observe, :336-339 brake nudge; target.py:19
MAX_STEP_SECONDS 0.2; learning.py:160-163 nudge clamp [1.2, 3.2] weight 20.

P4 navigation curve feed contract: reads `carrotNaviFusionSP` fields curveFeedCurvature /
curveFeedDistM / curveFeedSamples (custom.capnp @26/@25/@24) through
`nav_curve_feed_sample()`. Both `CurveSpeedLearning` and `CarrotNavCurveLearnFeedEnabled`
must be on; feeding only tightens the learned lateral-acceleration budget (a sample is
recorded only when the 24-point fit does not rise anywhere), and comfort_fn() still
returns only the budget, never a speed command.
"""
from openpilot.common.params import Params
from openpilot.selfdrive.controls.lib.curve_speed_persistence import LearningPersistence

from openpilot.sunnypilot.carrot.curve_speed_learning.learning import CURVATURES, LearnedCurve, finite_number

DOCUMENT_KEY = 'CurveComfortData'       # starpilot/curve_speed/preferences.py:17
MASTER_KEY = 'CurveSpeedLearning'       # this fork's master switch (default off -> baseline)
FEEDBACK_KEY = 'CurveSpeedFeedback'     # driver nudge channel; consumed and cleared by refresh_params()
NAV_FEED_KEY = 'CarrotNavCurveLearnFeedEnabled'  # P4 nav curvature feed switch (default off)
FEEDBACK_VALUES = ('up', 'down')

TRAINING_QUIET_S = 5.0      # runtime.py:11 TRAINING_QUIET_NS
TRAINING_SETTLE_S = 2.0     # runtime.py:12 TRAINING_SETTLE_NS
LEAD_CLEAR_S = 1.0          # runtime.py:13 LEAD_CLEAR_NS
PERSIST_INTERVAL_S = 30.0   # runtime.py:16 PERSIST_INTERVAL_NS
CRUISING_SPEED = 5.0        # runtime.py:17 CRUISING_SPEED
IN_CURVE_ACCEL = 1.3        # runtime.py:20 IN_CURVE_ACCEL
NUDGE = 0.15                # runtime.py:21 NUDGE
MAX_STEP_S = 0.2            # target.py:19 MAX_STEP_SECONDS
PARAMS_REFRESH_S = 1.0      # matches ConditionalExperimentalMode.PARAMS_READ_PERIOD cadence
NAV_FEED_MAX_CURVATURE = 0.05  # 1/m plausibility ceiling for a nav curve sample (P4 contract)
NAV_FEED_BUDGET_EPS = 1e-12    # float rounding slack for the tighten-only budget check


def nav_curve_feed_sample(fusion, v_ego: float, measured_accel: float):
  """Plausibility gate for a P4 navigation-curvature sample (pure, never raises).

  Reads curveFeedCurvature / curveFeedDistM / curveFeedSamples from the fusion message
  (or a duck-typed stub) and returns ``(|curvature|, measured_accel)`` or ``None``.
  Accepted only when curvature is finite with ``0 < |curvature| < 0.05 1/m``, distance is
  finite and ``>= 0``, sample count is finite and ``> 0`` (0 means no samples this frame),
  ``v_ego > CRUISING_SPEED`` and ``measured_accel >= IN_CURVE_ACCEL``.
  """
  try:
    curvature = float(fusion.curveFeedCurvature)
    distance = float(fusion.curveFeedDistM)
    samples = float(fusion.curveFeedSamples)
  except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
    return None
  if not finite_number(v_ego) or not finite_number(measured_accel):
    return None
  if not all(finite_number(value) for value in (curvature, distance, samples)):
    return None
  curvature = abs(curvature)
  if not 0.0 < curvature < NAV_FEED_MAX_CURVATURE:
    return None
  if distance < 0.0 or samples <= 0.0:
    return None
  if v_ego <= CRUISING_SPEED or measured_accel < IN_CURVE_ACCEL:
    return None
  return curvature, float(measured_accel)


class CurveSpeedLearningRuntime:
  """Owns permission to learn and persist; the learned curve never reaches a planner directly."""

  def __init__(self, params: Params | None = None):
    self.params = params or Params()
    # A params backend without get_param_path (PC stubs, exotic hosts) cannot own the
    # learning document: degrade to a sample-less, unpersisted runtime, which keeps
    # comfort_fn() None and the caller on the baseline.
    try:
      self.persistence = LearningPersistence(self.params, key=DOCUMENT_KEY)
      loaded = LearnedCurve.load(self._wrap_v1(self.persistence.load_data()))
      self.document_valid = loaded.valid
      self.document_reason = loaded.reason
    except (AttributeError, OSError, ValueError):
      self.persistence = None
      loaded = LearnedCurve.load(None)
      self.document_valid = False
      self.document_reason = 'unavailable_params'
    self.curve: LearnedCurve = loaded.curve
    self.enabled = False
    self.nav_feed_enabled = False
    self._last_refresh = None
    self._last_now = None
    self._training_timer = 0.0
    self._quiet_until = 0.0
    self._last_lead_seen = None
    self._last_persist = None
    self._pending = None  # (persistence revision, LearnedCurve revision) in flight
    self._has_samples = bool(self.curve.document()['buckets'])
    self._was_brake = False
    self._last_scene = (0.0, 0.0, False)  # (|curvature|, v_ego, in_curve) for the feedback channel
    self._last_nav_feed_ns = 0            # P4: last consumed publishMonoTimeNanos (frame dedup)
    self._nav_feed_count = 0              # P4: accepted navigation-curve feed samples

  @staticmethod
  def _wrap_v1(buckets) -> dict | None:
    """LearningPersistence yields the raw bucket dict of a v1/legacy document; rewrap for LearnedCurve.load()."""
    if not isinstance(buckets, dict) or not buckets:
      return None
    return {'version': 1, 'buckets': buckets}

  # ---- permission ---------------------------------------------------------

  def refresh_params(self, now: float) -> None:
    """1 s cadence caller-side; also drains the driver feedback channel."""
    if self._last_refresh is not None and 0.0 <= now - self._last_refresh < PARAMS_REFRESH_S:
      return
    self._last_refresh = now
    self.enabled = self.params.get_bool(MASTER_KEY)
    # Only read the P4 switch when the master is on: with either switch off the
    # baseline path must stay byte-for-byte unchanged. The read goes through
    # param_read.read_bool so a libparams_c.so that predates the key (or any
    # failed read) yields False instead of raising out of the planner tick.
    self.nav_feed_enabled = False
    if self.enabled:
      try:
        from openpilot.sunnypilot.common.param_read import read_bool
        self.nav_feed_enabled = bool(read_bool(self.params, NAV_FEED_KEY, False))
      except Exception:
        self.nav_feed_enabled = False
    self._poll_persistence()
    self._poll_feedback()

  @property
  def nav_feed_count(self) -> int:
    """Accepted navigation-curve feed observations since start (P4 diagnostics)."""
    return self._nav_feed_count

  def _poll_persistence(self) -> None:
    if self.persistence is None:
      return
    for revision, status in self.persistence.poll():
      if status == 'saved' and self._pending is not None and revision == self._pending[0]:
        try:
          self.curve.acknowledge_saved(self._pending[1])
        except ValueError:
          pass
        self._pending = None

  def _poll_feedback(self) -> None:
    """Driver nudge via Params (no UI wiring in this change; see report).

    'up' raises the learned comfort at the current curvature, 'down' lowers it -
    the starpilot curve_speed/actions.py button semantics reduced to the one
    channel a Params key can carry. Consumed on read: the key is cleared so a
    stale value cannot repeat every refresh.
    """
    try:
      raw = self.params.get(FEEDBACK_KEY)
    except Exception:
      return
    if raw not in FEEDBACK_VALUES:
      return
    self.params.put(FEEDBACK_KEY, '')
    if not self.enabled or not self.document_valid:
      return
    curvature, v_ego, in_curve = self._last_scene
    if not in_curve or not finite_number(curvature) or v_ego <= CRUISING_SPEED:
      return
    base = self.curve.comfort(abs(curvature))
    sample = base + NUDGE if raw == 'up' else base - NUDGE
    try:
      self.curve.nudge(abs(curvature), sample)
      self._has_samples = True
    except ValueError:
      pass

  # ---- correction ---------------------------------------------------------

  def comfort_fn(self):
    """Per-point lateral-acceleration budget for ``curve_speed()``, or None for baseline.

    None when disabled, the document is invalid, or no sample exists yet: an
    unlearned fit is prior-only (1.5..2.9 m/s^2) and would silently retune the
    baseline, so readiness requires at least one observed sample.
    """
    if not self.enabled or not self.document_valid or not self._has_samples:
      return None
    curve = self.curve

    def budget(curvature: float):
      try:
        value = curve.comfort(curvature)
      except ValueError:
        return None
      return value if finite_number(value) and value > 0.0 else None

    return budget

  # ---- sampling -----------------------------------------------------------

  def update(self, sm, cs, now: float) -> None:
    """One planner tick of sampling + persistence. Defensive: bad inputs only pause learning."""
    self.refresh_params(now)
    if not self.enabled:
      self._session_reset()
      return
    dt = 0.0
    if self._last_now is not None:
      dt = now - self._last_now
      if not 0.0 < dt <= MAX_STEP_S:
        self._session_reset()
        dt = 0.0
    self._last_now = now

    try:
      v_ego = float(cs.vEgo)
      blinker = bool(cs.leftBlinker) or bool(cs.rightBlinker)
      gas_pressed = bool(cs.gasPressed)
      brake_pressed = bool(cs.brakePressed)
      long_active = bool(sm['selfdriveState'].active)
      curvature = float(sm['controlsState'].desiredCurvature)
      tracking_lead = bool(sm['radarState'].leadOne.present)
    except (AttributeError, KeyError, TypeError, ValueError):
      self._last_scene = (0.0, 0.0, False)
      return
    if not finite_number(v_ego) or v_ego < 0.0 or not finite_number(curvature):
      self._last_scene = (0.0, 0.0, False)
      return
    curvature = abs(curvature)
    measured_accel = curvature * v_ego * v_ego
    in_curve = measured_accel >= IN_CURVE_ACCEL
    self._last_scene = (curvature, v_ego, in_curve)

    if long_active:
      # Openpilot owning the speed silences sampling for TRAINING_QUIET_S after it ends
      # (starpilot runtime.py:301, 348 via the manual/quiet gates; sp's
      # selfdrive/controls/lib/curve_speed_learning.py:229-230 uses the same shape).
      self._quiet_until = now + TRAINING_QUIET_S
    if tracking_lead:
      self._last_lead_seen = now
    last_lead = self._last_lead_seen if self._last_lead_seen is not None else now

    manual = (not long_active) or gas_pressed or brake_pressed  # runtime.py:347
    trainable = (manual and v_ego > CRUISING_SPEED and not tracking_lead and
                 now - last_lead >= LEAD_CLEAR_S and not blinker and now >= self._quiet_until)  # runtime.py:348-352
    if trainable:
      self._training_timer += dt
      if self._training_timer >= TRAINING_SETTLE_S:
        if in_curve:  # runtime.py:354-359
          try:
            self.curve.observe(curvature, measured_accel)
            self._has_samples = True
          except ValueError:
            pass
        # P4 navigation curvature feed: same trainable gate and the same learned
        # budget as the visual samples; rejected unless the fit only tightens.
        if self.nav_feed_enabled:
          self._feed_navigation_curve(sm, v_ego)
    else:
      self._training_timer = 0.0

    if brake_pressed and not self._was_brake and in_curve and trainable:  # runtime.py:336-339
      try:
        self.curve.nudge(curvature, self.curve.comfort(curvature) - NUDGE)
        self._has_samples = True
      except ValueError:
        pass
    self._was_brake = brake_pressed

    self._maybe_persist(now)

  def _feed_navigation_curve(self, sm, v_ego: float) -> bool:
    """P4: feed one navigation-curve observation into the shared learned budget.

    Consumes each carrotNaviFusionSP publish frame at most once (publishMonoTimeNanos
    dedup), derives the implied lateral acceleration from curveFeedCurvature * v_ego^2
    and records the sample only through the tighten-only path below. Missing or
    malformed fusion data only skips the feed.
    """
    try:
      fusion = sm['carrotNaviFusionSP']
    except (AttributeError, KeyError, TypeError):
      return False
    if fusion is None:
      return False
    try:
      publish_ns = int(getattr(fusion, 'publishMonoTimeNanos', 0) or 0)
      raw_curvature = float(getattr(fusion, 'curveFeedCurvature', 0.0))
    except (AttributeError, TypeError, ValueError, OverflowError):
      return False
    if publish_ns <= 0:
      return False
    if publish_ns == self._last_nav_feed_ns:
      return False
    if not finite_number(raw_curvature) or not finite_number(v_ego):
      return False
    nav_accel = abs(raw_curvature) * v_ego * v_ego
    sample = nav_curve_feed_sample(fusion, v_ego, nav_accel)
    if sample is None:
      return False
    curvature, acceleration = sample
    if not self._observe_nav_tighten_only(curvature, acceleration):
      return False
    self._last_nav_feed_ns = publish_ns
    self._nav_feed_count += 1
    self._has_samples = True
    return True

  def _observe_nav_tighten_only(self, curvature: float, acceleration: float) -> bool:
    """Record a nav observation only when the 24-point budget rises nowhere.

    The sample is first clamped to the current budget at that curvature and then
    tried on a clone of the learned curve: if any grid point's comfort would
    increase, nothing is written. Nav feed therefore can only tighten the
    lateral-acceleration budget and never stacks a second, looser source.
    """
    try:
      budget = self.curve.comfort(curvature)
    except ValueError:
      return False
    if not finite_number(budget) or budget <= 0.0:
      return False
    sample = min(acceleration, budget)
    before = tuple(self.curve.comfort(k) for k in CURVATURES)
    trial = LearnedCurve.load(self.curve.document())
    if not trial.valid:
      return False
    try:
      trial.curve.observe(curvature, sample)
    except ValueError:
      return False
    after = tuple(trial.curve.comfort(k) for k in CURVATURES)
    if any(a > b + NAV_FEED_BUDGET_EPS for a, b in zip(after, before)):
      return False
    try:
      self.curve.observe(curvature, sample)
    except ValueError:
      return False
    return True

  def _maybe_persist(self, now: float) -> None:
    """Throttled async write; at most one in flight, retried on the next cadence when rejected."""
    if self.persistence is None or not self.curve.dirty or self._pending is not None or not self.document_valid:
      return
    if self._last_persist is not None and now - self._last_persist < PERSIST_INTERVAL_S:
      return
    curve_revision = self.curve.revision
    revision = self.persistence.submit(self.curve.document()['buckets'])
    if revision is not None:
      self._pending = (revision, curve_revision)
      self._last_persist = now

  def _session_reset(self) -> None:
    self._last_now = None
    self._training_timer = 0.0
    self._was_brake = False

  def close(self) -> None:
    if self.persistence is not None:
      self.persistence.close()
