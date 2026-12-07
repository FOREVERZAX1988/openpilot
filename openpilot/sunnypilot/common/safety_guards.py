"""Safety guards borrowed from StarPilot, as plain logic.

Every function here is deliberately free of openpilot imports so the rules can
be unit tested on a PC. The callers pass in the little state they need.

The rules come from StarPilot's own safety posture:

- A parameter that changes how the car behaves must not be changed while the
  car is moving. StarPilot keeps a blocklist in
  ``starpilot/common/favorite_slots.py``.
- A communication problem that is only "the data is stale" deserves a short
  grace period; a process that is actually dead does not. StarPilot's
  ``selfdrived.evaluate_comm_issue`` draws exactly that line.
- A stale alert must not be able to block later events forever. StarPilot
  clears the longitudinal excessive-actuation alert once the condition is
  gone.
- Capability probing must never enable a feature from a mocked or stale
  fingerprint. StarPilot's ``car_params_capability`` only uses those to
  decide whether a toggle may be *shown*.
"""
from collections.abc import Iterable
from typing import Any

# ---------------------------------------------------------------------------
# 1. Parameters that must not change while the car is moving.
# ---------------------------------------------------------------------------

# Changing any of these alters how the car drives, which fingerprint it
# believes it is, or whether a safety function is active at all. Doing that
# mid-drive means the control loop and the user disagree about the car's
# configuration.
#
# Scope (keep this comment in sync with reality): BLOCKED_ONROAD_KEYS gates
# the carrot server params API (carrot/server/services/params.py), i.e.
# *remote* writes are refused onroad. Deliberate on-UI taps and internal
# functional writes stay writable for most of these keys - the driver may
# switch ExperimentalMode / LongitudinalPersonality mid-drive by design
# (selfdrived.py's gap-adjust button, conditional_experimental_mode), so a
# blanket interception at the params layer or in the UI widgets would break
# those flows. The one exception is a key whose onroad write swaps a running
# daemon: see UI_ONROAD_BLOCKED_KEYS below.
BLOCKED_ONROAD_KEYS: frozenset[str] = frozenset({
  # Which car this is
  "CarMake",
  "CarModel",
  "ForceFingerprint",
  "DisableOpenpilotLongitudinal",
  "SecOCKey",
  # Which model is loaded
  "Model",
  "ModelVersion",
  "DrivingModel",
  "DrivingModelVersion",
  "ActiveBigModel",
  "ActiveBigModelVersion",
  "ActiveSmallModel",
  "ActiveSmallModelVersion",
  # Steering calibration and handling
  "SteerRatio",
  "SteerDelay",
  "SteerKP",
  "SteerFriction",
  "SteerLatAccel",
  "SteerOffset",
  "CameraOffset",
  "ClusterOffset",
  # Toggling this mid-drive makes the manager re-evaluate the radard /
  # radard_dpath+radarcan gates on its next loop (process_config.py) and swap
  # the radarState publisher; the python startup of the replacement blows
  # straight through radarState's 0.5 s alive window and raised a spurious
  # commIssue disengage. Offroad switching is unaffected.
  "EnableRadarTracks",
  # Driving behaviour
  "ExperimentalMode",
  "LongitudinalPersonality",
  "LongitudinalActuatorDelay",
  "StartAccel",
  "StopAccel",
  "VEgoStarting",
  "VEgoStopping",
  "StoppingDecelRate",
})

# A parameter that is not in the blocklist is still not safe if the caller
# says so, so the check takes the blocklist as an argument to stay testable.
#
# Scope of the blocklist (keep this comment in sync with reality): it gates
# the carrot server params API (carrot/server/services/params.py), i.e.
# *remote* changes are refused onroad. Deliberate on-UI taps and internal
# functional writes stay writable for most of these keys - the driver may
# switch ExperimentalMode / LongitudinalPersonality mid-drive by design
# (selfdrived.py gap-adjust button, conditional_experimental_mode), so a
# blanket interception at the params layer would break those flows. The one
# exception is a key whose onroad write swaps a *running daemon*: see
# UI_ONROAD_BLOCKED_KEYS below.

# Keys whose onroad write from the settings UI is refused even though the
# driver is tapping deliberately: toggling EnableRadarTracks mid-drive makes
# the manager re-evaluate the radard / radard_dpath+radarcan gates on its
# next loop and swap the radarState publisher, and the python startup of the
# replacement blows straight through radarState's 0.5 s alive window - a
# spurious commIssue disengage with no real fault. Offroad switching is
# unaffected. Deliberately a *subset* of BLOCKED_ONROAD_KEYS: the UI is the
# driver's own action, so only daemon-swap keys belong here.
UI_ONROAD_BLOCKED_KEYS: frozenset[str] = frozenset({
  "EnableRadarTracks",
})


def is_ui_write_allowed_onroad(key: str | None, is_onroad: bool) -> bool:
  """Whether a settings-UI write to ``key`` may proceed while driving."""
  if not key or key not in UI_ONROAD_BLOCKED_KEYS:
    return True
  return not is_onroad


def is_param_action_safe_onroad(name: str, is_onroad: bool,
                                blocked_keys: Iterable[str] = BLOCKED_ONROAD_KEYS) -> bool:
  """Whether ``name`` may be written while the car is moving.

  ``True`` means the write is allowed. A parameter that is not in the
  blocklist is always allowed; the blocklist only contains parameters that
  change how the car drives.
  """
  if not is_onroad:
    return True
  return name not in blocked_keys


def blocked_onroad_reason(name: str, is_onroad: bool,
                          blocked_keys: Iterable[str] = BLOCKED_ONROAD_KEYS) -> str | None:
  """A human-readable reason when the write is refused, else ``None``."""
  if is_param_action_safe_onroad(name, is_onroad, blocked_keys):
    return None
  return f"{name} cannot be changed while the car is moving"


# ---------------------------------------------------------------------------
# 2. Communication issue grace period.
# ---------------------------------------------------------------------------

# How long stale-but-present data is tolerated before it is called a
# communication issue. A single dropped frame is not a fault.
# Route 00000013--a659907557--95 (C3, 2026-11-26): a 350 ms radard scheduling
# stall made radard publish one valid=False radarState; plannerd mirrored it
# into one invalid longitudinalPlan + driverAssistance frame. The union of the
# cascade's invalid window at the selfdrived subscriber was 88 ms (~9 frames at
# 100 Hz) — over the old 5-frame grace, so a stop-and-go disengage at 15-40
# km/h raised a spurious commIssue SOFT_DISABLE ("立即接管控制/进程间通信问题").
# A 1 s persistence requirement (same threshold class as the >1 s
# locationdTemporaryError rule) keeps the immediate-raise behaviour for dead
# and slow publishers while absorbing single-frame publisher blips and their
# downstream cascades; a genuinely broken feed still trips within 1 s.
VALID_ONLY_COMM_ISSUE_GRACE_FRAMES = 100  # 1 s at 100 Hz


class CommIssueGrace:
  """Counts consecutive frames where the data is present but not valid.

  The distinction matters: a dead publisher is a real fault and is reported
  immediately, while a publisher that is alive and updating but whose last
  message was not decodable gets a short grace period.
  """

  def __init__(self, grace_frames: int = VALID_ONLY_COMM_ISSUE_GRACE_FRAMES):
    self.grace_frames = max(1, int(grace_frames))
    self.frames = 0

  def reset(self) -> None:
    self.frames = 0

  def update(self, *, all_checks: bool, all_alive: bool, all_freq_ok: bool) -> bool:
    """Update the counter and report whether a communication issue exists.

    Returns ``True`` when the caller should raise a communication issue.
    """
    if all_checks:
      self.reset()
      return False

    # A publisher that is not alive, or not publishing at the right rate, has
    # actually failed. Those are never given a grace period.
    if not all_alive or not all_freq_ok:
      self.reset()
      return True

    # The data is arriving but the last frame was not valid. Tolerate a
    # short run of these.
    self.frames += 1
    return self.frames >= self.grace_frames


# ---------------------------------------------------------------------------
# 3. Stale alert cleanup.
# ---------------------------------------------------------------------------

# The offroad alert payload carries the kind of excessive actuation that was
# detected. Once the condition is gone the alert has to be cleared, or it
# stays on screen and keeps blocking whatever reads it.
EXCESSIVE_ACTUATION_LATERAL = "lateral"
EXCESSIVE_ACTUATION_LONGITUDINAL = "longitudinal"


def clear_longitudinal_excessive_actuation(payload: Any) -> bool:
  """Whether a stored excessive-actuation alert should be cleared.

  Only the longitudinal kind is cleared: the lateral one is a different
  condition with a different remedy, and StarPilot leaves it alone.
  """
  if payload is None:
    return False
  if isinstance(payload, bytes):
    try:
      payload = payload.decode("utf-8")
    except UnicodeDecodeError:
      return False
  if isinstance(payload, str):
    try:
      import json
      payload = json.loads(payload)
    except (TypeError, ValueError):
      return False
  if not isinstance(payload, dict):
    return False
  return payload.get("extra") == EXCESSIVE_ACTUATION_LONGITUDINAL


# ---------------------------------------------------------------------------
# 4. Vehicle capability probing.
# ---------------------------------------------------------------------------

# Fingerprints that are only used for testing. A mocked fingerprint must
# never make a feature look available.
MOCK_FINGERPRINT_MARKERS: tuple[str, ...] = ("MOCK",)


def is_mock_fingerprint(fingerprint: Any) -> bool:
  """Whether a fingerprint looks like a mock/test one."""
  if not isinstance(fingerprint, str) or not fingerprint:
    return False
  return any(marker in fingerprint for marker in MOCK_FINGERPRINT_MARKERS)


def capability_fingerprint_is_usable(fingerprint: Any, *, forced: bool = False) -> bool:
  """Whether a fingerprint may be used to decide that a feature is available.

  A mocked fingerprint is never usable. When the fingerprint was forced by
  the user it is usable even if it does not match the connected car, because
  the user asked for that car specifically.
  """
  if is_mock_fingerprint(fingerprint):
    return False
  return True
