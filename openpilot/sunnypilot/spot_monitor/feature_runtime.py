"""Which other vision owners are active, for core budgeting only.

Ported from StarPilot ``starpilot/feature_runtime.py`` (``requested``), which
this fork has no equivalent of: StarPilot gates several optional vision
features through one startup-admission helper, while sunnypilot keeps each
feature's gate next to its own owner.

Only the core budget needs this: when another vision owner already runs on
the little cores, the V-ASM producer must not take them. This module
therefore answers a single narrow question - "is another vision owner
active right now?" - and deliberately grants no capability of its own. It
never starts a daemon, never touches a control path, and reads only
registered Params keys.
"""

from typing import Any


def _read_bool(params: Any, key: str) -> bool:
  """Read one BOOL param; an absent or unreadable key is False."""
  try:
    return bool(params.get_bool(key))
  except (AttributeError, KeyError, TypeError, ValueError, OSError):
    return False


def vision_owner_active(params: Any) -> bool:
  """True when another vision owner is running and holds the little cores.

  The two owners this fork actually has:

  * ``SpeedLimitVisionEnabled`` - the sunnypilot vision speed-limit daemon
    (``openpilot/sunnypilot/system/speed_limit_vision.py``), which pins
    ``[0, 1, 2]`` and, in coexistence mode, ``[0, 1]``.
  * ``CarrotXiaogeVisionEnabled`` - the carrot xiaoge vision server, which
    pins ``[0, 1, 2, 3]`` and already runs the same frozen V-ASM model.

  Both default to off, so on an unmodified device this is False and the
  V-ASM producer keeps the whole little-core set.
  """
  return _read_bool(params, "SpeedLimitVisionEnabled") or _read_bool(params, "CarrotXiaogeVisionEnabled")


def requested(params: Any, feature: str) -> bool:
  """StarPilot-compatible shim for the two features this port consulted.

  ``vision`` maps to "the sunnypilot vision speed-limit daemon is on" and
  ``vision_stop`` has no counterpart in this fork (StarPilot used it for its
  stop-sign vision feature), so it is always False here.
  """
  if feature == "vision":
    return _read_bool(params, "SpeedLimitVisionEnabled")
  if feature == "vision_stop":
    return False
  raise ValueError(f"unknown optional feature: {feature}")
