"""Windows test shim for openpilot.

The upstream test suite is Linux-only: `openpilot.common.params` dlopen()s a
compiled `libparams_c.so`, and `openpilot.common.gpio` imports `fcntl`. This
shim makes both importable on Windows so the pure-Python control tests can be
run locally.

Usage:
    python -m pytest <test files> -p no:cacheprovider

with `PYTHONPATH` including the repo root, or via tools/win_test.py.
"""
import ctypes
import os
import sys
import types
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
  sys.path.insert(0, str(REPO_ROOT))


def _install_fcntl_stub():
  """openpilot.common.gpio imports fcntl, which only exists on Linux."""
  if "fcntl" in sys.modules:
    return
  try:
    import fcntl  # noqa: F401
    return
  except ImportError:
    pass

  mod = types.ModuleType("fcntl")
  mod.F_GETFD = 1
  mod.F_SETFD = 2
  mod.F_GETFL = 3
  mod.F_SETFL = 4
  mod.FD_CLOEXEC = 1
  mod.ioctl = lambda *a, **k: 0
  mod.fcntl = lambda fd, op, arg=0: 0
  sys.modules["fcntl"] = mod


def _install_params_stub():
  """Provide a pure-Python Params when the native lib is unavailable.

  The native library manages a persistent key/value store. The control tests
  only ever read a handful of keys, so an in-memory dict with the upstream
  defaults is enough to exercise the logic.
  """
  try:
    import openpilot.common.params  # noqa: F401
    return
  except OSError:
    pass

  # The failed import above leaves a broken module object behind. Rebuild the
  # module from scratch so the dlopen code never runs again.
  import importlib.util

  spec = importlib.util.find_spec("openpilot.common.params")
  params_mod = importlib.util.module_from_spec(spec)
  sys.modules["openpilot.common.params"] = params_mod

  DEFAULTS = {
    "AutoLaneChangeTimer": 0,
    "AutoLaneChangeBsmDelay": False,
    "AutoLaneChangeNudgeUnder": False,
    "AutoLaneChangeNudgeUnderSpeed": 40,
    "IsMetric": False,
    "LaneChangeSmoothingLevel": 0,
    "BlinkerMinLateralControlSpeed": 13.9,
  }

  class _Store:
    def __init__(self):
      self.data = dict(DEFAULTS)

    def get(self, key, return_default=False):
      if key in self.data:
        return self.data[key]
      if return_default:
        return DEFAULTS.get(key, 0)
      raise KeyError(key)

    def get_bool(self, key):
      return bool(self.get(key))

    def put(self, key, value):
      self.data[key] = value

    def remove(self, key):
      self.data.pop(key, None)

  store = _Store()

  class Params:
    def __init__(self, *a, **kw):
      pass

    def get(self, key, return_default=False):
      return store.get(key, return_default)

    def get_bool(self, key):
      return store.get_bool(key)

    def put(self, key, value):
      store.put(key, value)

    def remove(self, key):
      store.remove(key)

  params_mod.Params = Params
  params_mod.lib = None

_install_fcntl_stub()
_install_params_stub()
