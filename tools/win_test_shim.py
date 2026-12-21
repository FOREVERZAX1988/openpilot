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
    "LaneTurnDesire": False,
    "LaneTurnValue": 20.0,
    "BlinkerLatchedTurn": 0.0,
  }

  class _Store:
    def __init__(self):
      self.data = dict(DEFAULTS)

    def get(self, key, return_default=False):
      if key in self.data:
        return self.data[key]
      # Real devices have every key registered in params_keys.h; the stub does
      # not carry that table, so hand back a benign default instead of raising.
      return DEFAULTS.get(key, 0)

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

    def get_int(self, key):
      return int(self.get(key))

    def get_float(self, key):
      return float(self.get(key))

    def get_bytes(self, key):
      v = self.get(key)
      return v if isinstance(v, bytes) else str(v).encode()

    def get_param_path(self):
      return str(REPO_ROOT / ".tmp_test_params")

    def put(self, key, value):
      store.put(key, value)

    def put_bool(self, key, value):
      store.put(key, bool(value))

    def put_int(self, key, value):
      store.put(key, int(value))

    def remove(self, key):
      store.remove(key)

  # Re-export the real module's other symbols (ParamKeyFlag, ParamKeyType,
  # UnknownKeyName, ensure_bytes, ...) that manager/other code imports, without
  # running the dlopen path.
  import enum
  import re
  src = (REPO_ROOT / "openpilot/common/params.py").read_text(encoding="utf-8")
  if "class ParamKeyFlag" not in params_mod.__dict__:
    class ParamKeyFlag(enum.IntFlag):
      PERSISTENT = 1
      BACKUP = 2
      CLEAR_ON_MANAGER_START = 4
      CLEAR_ON_PANDA_DISCONNECT = 8
      CLEAR_ON_IGNITION_ON = 16
      CLEAR_ON_IGNITION_OFF = 32
      DONT_LOG = 64
      HIDDEN = 128
    params_mod.ParamKeyFlag = ParamKeyFlag
  if "class ParamKeyType" not in params_mod.__dict__:
    params_mod.ParamKeyType = enum.IntEnum("ParamKeyType", "PERSISTENT BACKUP CLEAR_ON_MANAGER_START")
  if "class UnknownKeyName" not in params_mod.__dict__:
    params_mod.UnknownKeyName = type("UnknownKeyName", (Exception,), {})
  if not hasattr(params_mod, "ensure_bytes"):
    params_mod.ensure_bytes = lambda v: str(v).encode()
  params_mod.Params = Params
  params_mod.lib = None

  # Some test modules import openpilot.common.test -> manager -> cereal.messaging,
  # which needs msgq. Stub it as a no-op so those modules can be collected.
  class _IpcError(Exception):
    pass

  class MultiplePublishersError(Exception):
    pass

  class Poller:
    def __init__(self, *a, **k):
      pass

    def poll(self, *a, **k):
      return []

  def _noop(*a, **k):
    return None

  msgq = types.ModuleType("msgq")
  msgq.IpcError = _IpcError
  msgq.MultiplePublishersError = MultiplePublishersError
  msgq.Poller = Poller
  msgq.SocketEventHandle = type("SocketEventHandle", (), {"__init__": lambda self, *a, **k: None})
  msgq.SubSocket = type("SubSocket", (), {"__init__": lambda self, *a, **k: None})
  msgq.PubSocket = type("PubSocket", (), {"__init__": lambda self, *a, **k: None})
  for _name in ("fake_event_handle", "drain_sock_raw", "toggle_fake_events", "set_fake_prefix",
                "get_fake_prefix", "delete_fake_prefix", "wait_for_one_event"):
    setattr(msgq, _name, _noop)
  sys.modules["msgq"] = msgq

  vi = types.ModuleType("msgq.visionipc")
  vi.VisionIpcClient = type("VisionIpcClient", (), {"__init__": lambda self, *a, **k: None})
  vi.VisionBuf = type("VisionBuf", (), {"__init__": lambda self, *a, **k: None})
  sys.modules["msgq.visionipc"] = vi

def _install_socket_stub():
  """Windows has no AF_UNIX; swaglog and cereal IPC use it at import/call time."""
  import socket
  if not hasattr(socket, "AF_UNIX"):
    socket.AF_UNIX = socket.AF_INET
  if not hasattr(socket, "SOCK_SEQPACKET"):
    socket.SOCK_SEQPACKET = socket.SOCK_STREAM
  if getattr(socket.socket, "_af_unix_patched", False):
    return
  socket.socket._af_unix_patched = True
  for method in ("bind", "connect", "connect_ex", "setsockopt", "setblocking", "sendto"):
    setattr(socket.socket, method, lambda self, *a, **k: None)


_install_fcntl_stub()
_install_params_stub()
_install_socket_stub()
