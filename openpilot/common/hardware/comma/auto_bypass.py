"""Auto-configure comma devices that cannot complete interactive onboarding or DM.

A C3 with no physical display/touchscreen (or a dead touch IC behind uinput
fake-touch) cannot complete the on-screen training guide or tap through Terms
of Service, and a C3 with no cabin camera (cam2:MISSING in CameraSensorLayout)
cannot feed driver monitoring. Without auto-configuration these devices stay
permanently blocked by startup onboarding gates or DM alerts even though the
driving stack, panda and WebUI are healthy.

Called once from manager_init() on comma hardware. Only sets params when the
hardware condition is actually detected; normal display + cabin camera units
and PC/dev setups are untouched. Users can still change the params afterwards.
"""

import logging
from typing import TYPE_CHECKING

from openpilot.common.version import terms_version, terms_version_sp, training_version

if TYPE_CHECKING:
  from openpilot.common.params import Params

_log = logging.getLogger(__name__)


def needs_onboarding_bypass() -> bool:
  """True when the device has no usable screen or no physical touch input."""
  try:
    from openpilot.common.hardware.comma import hardware as comma_hw
    from openpilot.common.hardware import HARDWARE
    if not comma_hw.probe_builtin_display():
      return True
    # touch_wake_unavailable is a HardwareComma method; probe the singleton
    # (module-level fallback keeps the pure probe testable in isolation).
    probe = getattr(HARDWARE, "touch_wake_unavailable", None) or getattr(comma_hw, "touch_wake_unavailable", None)
    return bool(probe() if probe is not None else False)
  except Exception:
    return False


def cabin_camera_missing(params: "Params") -> bool:
  """True when camerad's layout cache records the cabin camera as absent."""
  try:
    return "cam2:MISSING" in (params.get("CameraSensorLayout") or "")
  except Exception:
    return False


def apply_auto_bypass(params: "Params | None" = None) -> dict[str, str]:
  """Apply hardware-driven onboarding/DM bypasses; return changed params."""
  if params is None:
    from openpilot.common.params import Params
    params = Params()
  p = params
  changes: dict[str, str] = {}

  if needs_onboarding_bypass():
    for key, value in (
      ("HasAcceptedTerms", terms_version),
      ("HasAcceptedTermsSP", terms_version_sp),
      ("CompletedTrainingVersion", training_version),
    ):
      try:
        if p.get(key) != value:
          p.put(key, value, block=True)
          changes[key] = value
      except Exception:
        _log.exception(f"auto_bypass: failed to set {key}")
    _log.info("auto_bypass: no usable display/touch; bypassed onboarding terms and training guide")

  if cabin_camera_missing(p):
    # Close the DM2 engine gate and always-on DM latch, and set the master
    # DisableDM switch consumed by controlsd/selfdrived/modeld.
    for key in ("DriverMonitoringEnabled", "AlwaysOnDM"):
      try:
        if p.get_bool(key):
          p.put_bool(key, False, block=True)
          changes[key] = "0"
      except Exception:
        _log.exception(f"auto_bypass: failed to clear DM param {key}")
    try:
      if not p.get_bool("DisableDM"):
        p.put_bool("DisableDM", True, block=True)
        changes["DisableDM"] = "1"
    except Exception:
      _log.exception("auto_bypass: failed to set DisableDM")
    _log.info("auto_bypass: cam2:MISSING; disabled driver monitoring")

  return changes
