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
    "CarrotAtcBlinkerEnabled": True,
    "CarrotNavLaneCoordination": True,
    "CarrotNavLaneGuideBlockEnabled": True,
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
    # Keep in sync with openpilot/common/params.py (native libparams is unavailable on Windows).
    class ParamKeyFlag(enum.IntFlag):
      PERSISTENT = 0x02
      CLEAR_ON_MANAGER_START = 0x04
      CLEAR_ON_ONROAD_TRANSITION = 0x08
      CLEAR_ON_OFFROAD_TRANSITION = 0x10
      DEVELOPMENT_ONLY = 0x40
      CLEAR_ON_IGNITION_ON = 0x80
      BACKUP = 0x100
      ALL = 0xFFFFFFFF
    params_mod.ParamKeyFlag = ParamKeyFlag
  if "class ParamKeyType" not in params_mod.__dict__:
    params_mod.ParamKeyType = enum.IntEnum("ParamKeyType", "STRING BOOL INT FLOAT TIME JSON BYTES")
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
  """Windows has no AF_UNIX; stub only those sockets, never real TCP sockets.

  The old implementation monkeypatched bind/connect/setsockopt on *every*
  socket, which broke asyncio/aiohttp (its self-pipe could not be listened on).
  Use a distinct AF_UNIX sentinel and return a lightweight stub only for that
  family; real AF_INET/AF_INET6 sockets keep the stdlib implementation.
  """
  import socket
  if getattr(socket, "_af_unix_patched", False):
    return
  socket._af_unix_patched = True

  # Distinct from AF_INET so a real socket is never mistaken for a Unix one.
  socket.AF_UNIX = -1000
  if not hasattr(socket, "SOCK_SEQPACKET"):
    socket.SOCK_SEQPACKET = socket.SOCK_STREAM

  class _UnixSocketStub:
    def __init__(self, *args, **kwargs):
      self._closed = False

    def __enter__(self):
      return self

    def __exit__(self, *args):
      self.close()

    def bind(self, *args, **kwargs): return None
    def connect(self, *args, **kwargs): return None
    def connect_ex(self, *args, **kwargs): return 0
    def setsockopt(self, *args, **kwargs): return None
    def setblocking(self, *args, **kwargs): return None
    def sendto(self, *args, **kwargs): return 0
    def send(self, *args, **kwargs): return 0
    def recv(self, *args, **kwargs): return b""
    def recvfrom(self, *args, **kwargs): return b"", None
    def fileno(self): return -1
    def close(self): self._closed = True

  _real_socket, _real_socketpair = socket.socket, socket.socketpair

  class _SocketFactory(_real_socket):
    def __new__(cls, family=socket.AF_INET, type=socket.SOCK_STREAM, proto=0, *, fileno=None):
      if family == socket.AF_UNIX:
        return _UnixSocketStub()
      if family == -1:
        family = socket.AF_INET
      if fileno is not None:
        return _real_socket(family, type, proto, fileno=fileno)
      return _real_socket(family, type, proto)

  def _socketpair(family=socket.AF_INET, type=socket.SOCK_STREAM, proto=0):
    if family == socket.AF_UNIX:
      return _UnixSocketStub(), _UnixSocketStub()
    if family == -1:
      family = socket.AF_INET
    return _real_socketpair(family, type, proto)

  socket.socket = _SocketFactory
  socket.socketpair = _socketpair


_install_fcntl_stub()
_install_params_stub()
_install_socket_stub()
