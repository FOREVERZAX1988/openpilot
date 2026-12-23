"""Import-probe for the openpilot UI tree on a non-AGNOS host.

`raylib_nb` and `msgq` are AGNOS/Linux-only native modules. The UI modules
import them at module scope, so on a dev box every UI import fails before any
of our own code runs. This probe stubs just those two so the *real* import
graph of the UI package is exercised, which is what actually breaks a device.

Usage:
    python tools/ui_import_probe.py [module ...]
"""
import sys
import types
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
  sys.path.insert(0, str(REPO_ROOT))


def _stub_raylib_nb():
  """Minimal raylib_nb surface: enough for module-level attribute access."""
  if "raylib_nb" in sys.modules:
    return
  try:
    import raylib_nb  # noqa: F401
    return
  except ImportError:
    pass

  rl = types.ModuleType("raylib_nb")

  class _Any:
    """Permissive placeholder: any attribute is callable and returns itself."""
    def __init__(self, *a, **k):
      pass

    def __getattr__(self, name):
      return _Any()

    def __call__(self, *a, **k):
      return _Any()

    def __iter__(self):
      return iter(())

    def __int__(self):
      return 0

    def __float__(self):
      return 0.0

    def __bool__(self):
      return False

    def __ge__(self, other):
      return False

    def __le__(self, other):
      return False

    def __gt__(self, other):
      return False

    def __lt__(self, other):
      return False

    def __eq__(self, other):
      return False

    def __hash__(self):
      return 0

    def __truediv__(self, other):
      return 0.0

    def __floordiv__(self, other):
      return 0

    def __mul__(self, other):
      return 0.0

    def __add__(self, other):
      return 0.0

    def __sub__(self, other):
      return 0.0

    def __rtruediv__(self, other):
      return 0.0

    def __rmul__(self, other):
      return 0.0

    def __radd__(self, other):
      return 0.0

    def __or__(self, other):
      return 0

    def __ror__(self, other):
      return 0

    def __getitem__(self, key):
      return _Any()

    def __len__(self):
      return 0

  rl.__getattr__ = lambda name: _Any()
  sys.modules["raylib_nb"] = rl

  # openpilot.system.ui.lib.raylib_compat patches raylib_nb; let it run.
  try:
    import openpilot.system.ui.lib.raylib_compat  # noqa: F401
  except Exception:
    pass


def _stub_msgq():
  """Stub msgq so cereal.messaging can be imported off-device."""
  if "msgq" in sys.modules:
    return
  try:
    import msgq  # noqa: F401
    return
  except ImportError:
    pass

  m = types.ModuleType("msgq")

  class _IpcError(Exception):
    pass

  class MultiplePublishersError(Exception):
    pass

  class Poller:
    def __init__(self, *a, **k):
      pass

    def poll(self, *a, **k):
      return None

    def drain(self, *a, **k):
      return None

  def _noop(*a, **k):
    return None

  m.IpcError = _IpcError
  m.MultiplePublishersError = MultiplePublishersError
  m.fake_event_handle = _noop
  m.drain_sock_raw = _noop
  m.fake_event = _noop
  m.event_handle = _noop
  m.get_ipc_pipes = _noop
  class SocketEventHandle:
    def __init__(self, *a, **k):
      pass

    def __getattr__(self, name):
      return lambda *a, **k: None

  m.Poller = Poller
  m.SocketEventHandle = SocketEventHandle
  for _name in ("toggle_fake_events", "fake_publish", "fake_subscribe", "clear_fake_events",
                "set_fake_prefix", "get_fake_prefix", "delete_fake_prefix", "wait_for_one_event"):
    setattr(m, _name, _noop)
  # Any other msgq symbol used by imports resolves to a no-op.
  m.__getattr__ = lambda name: _noop
  m.SubSocket = type("SubSocket", (), {"__init__": lambda self, *a, **k: None})
  m.PubSocket = type("PubSocket", (), {"__init__": lambda self, *a, **k: None})
  m.Context = type("Context", (), {"__init__": lambda self, *a, **k: None})
  sys.modules["msgq"] = m

  # msgq.visionipc is a native submodule imported by camera views.
  vi = types.ModuleType("msgq.visionipc")
  vi.VisionIpcClient = type("VisionIpcClient", (), {"__init__": lambda self, *a, **k: None})
  vi.VisionBuf = type("VisionBuf", (), {"__init__": lambda self, *a, **k: None})
  vi.VisionIpcServer = type("VisionIpcServer", (), {"__init__": lambda self, *a, **k: None})
  vi.__getattr__ = lambda name: _noop
  sys.modules["msgq.visionipc"] = vi


def _stub_socket():
  """Windows has no working AF_UNIX here; openpilot's IPC creates sockets at import.

  Replace socket.socket so module-level SubMaster/PubMaster construction cannot
  raise WinError 10047. This is only to exercise our own import graph.
  """
  import socket

  # ssl defines `class SSLSocket(socket)`, so socket.socket must stay a class.
  # Patch the methods that fail on Windows for AF_UNIX (bind/connect) to no-ops
  # instead of replacing the class.
  if getattr(socket.socket, "_af_unix_patched", False):
    return

  socket.socket._af_unix_patched = True
  for method in ("bind", "connect", "connect_ex", "setsockopt", "setblocking", "sendto", "send", "recv", "recvfrom"):
    setattr(socket.socket, method, lambda self, *a, **k: None)

  # Point AF_UNIX at AF_INET so socket() construction succeeds on Windows.
  socket.AF_UNIX = socket.AF_INET
  if not hasattr(socket, "SOCK_SEQPACKET"):
    socket.SOCK_SEQPACKET = socket.SOCK_STREAM
  if not hasattr(socket, "SOCK_DGRAM"):
    socket.SOCK_DGRAM = 2


def _stub_fcntl():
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


def _stub_params():
  """Pure-Python Params replacing the native libparams_c."""
  try:
    import openpilot.common.params  # noqa: F401
    return
  except OSError:
    pass

  import importlib.util
  spec = importlib.util.find_spec("openpilot.common.params")
  mod = importlib.util.module_from_spec(spec)
  sys.modules["openpilot.common.params"] = mod

  DEFAULTS = {
    "AutoLaneChangeTimer": 0,
    "AutoLaneChangeBsmDelay": False,
    "AutoLaneChangeNudgeUnder": False,
    "AutoLaneChangeNudgeUnderSpeed": 40,
    "IsMetric": False,
    "LaneChangeSmoothingLevel": 0,
    "LaneChangeNeedTorque": 0,
    "BlinkerMinLateralControlSpeed": 13.9,
    "CarrotEnabled": True,
    "CarrotNaviV2Enabled": False,
    "CarrotNavLaneGuideBlockEnabled": False,
    "LanguageSetting": "main_chs",
    "ShowDebug": False,
    "DashingMode": 0,
    "ShowDebugBorder": False,
  }

  class Params:
    def __init__(self, *a, **k):
      pass

    def get(self, key, return_default=False):
      if key in DEFAULTS:
        return DEFAULTS[key]
      # On a real device every key exists in params_keys.h. In this probe we
      # don't have the compiled key table, so any unknown key just gets a
      # benign default instead of raising.
      return 0

    def get_bool(self, key):
      return bool(self.get(key))

    def get_int(self, key):
      return int(self.get(key))

    def put(self, key, value):
      DEFAULTS[key] = value

    def remove(self, key):
      DEFAULTS.pop(key, None)

  mod.Params = Params
  mod.lib = None

  # The real module exposes UnknownKeyName; some UI code imports it.
  class UnknownKeyName(KeyError):
    pass

  mod.UnknownKeyName = UnknownKeyName


def _stub_jeepney():
  """D-Bus is Linux-only, but the UI imports jeepney at module scope."""
  try:
    import jeepney  # noqa: F401
    return
  except ImportError:
    pass

  class DBusAddress:
    def __init__(self, *a, **k):
      pass

  def new_method_call(*a, **k):
    return None

  class MatchRule:
    def __init__(self, *a, **k):
      pass

  message_bus = None

  class DBusConnection:
    def __init__(self, *a, **k):
      pass

  def open_dbus_connection(*a, **k):
    return DBusConnection()

  class DBusRouter:
    def __init__(self, *a, **k):
      pass

  class MessageType:
    method_return = 1
    method_call = 2
    error = 3
    signal = 4

  class Properties:
    def __init__(self, *a, **k):
      pass

  def _make_module(name: str, attrs: dict):
    mod = types.ModuleType(name)
    for attr, value in attrs.items():
      setattr(mod, attr, value)
    sys.modules[name] = mod
    return mod

  _make_module("jeepney", {"DBusAddress": DBusAddress, "new_method_call": new_method_call})
  _make_module("jeepney.bus_messages", {"MatchRule": MatchRule, "message_bus": message_bus})
  _make_module("jeepney.io", {})
  _make_module("jeepney.io.blocking", {"DBusConnection": DBusConnection, "open_dbus_connection": open_dbus_connection})
  _make_module("jeepney.io.threading", {"DBusRouter": DBusRouter, "open_dbus_connection": open_dbus_connection})
  _make_module("jeepney.low_level", {"MessageType": MessageType})
  _make_module("jeepney.wrappers", {"Properties": Properties})


def _stub_tzdata():
  """Windows Python may have no tzdata; the UI uses ZoneInfo('UTC')."""
  try:
    from zoneinfo import ZoneInfo
    ZoneInfo("UTC")
    return
  except Exception:
    pass
  try:
    import tzdata  # noqa: F401
    return
  except ImportError:
    pass
  # Install a permissive ZoneInfo fallback via backports if available.
  try:
    from backports.zoneinfo import ZoneInfo as BZoneInfo
    import zoneinfo
    zoneinfo.ZoneInfo = BZoneInfo
  except ImportError:
    # Some modules call ZoneInfo("UTC") at import time and annotate the result
    # as ZoneInfo | None. The import probe only needs modules to load, so a
    # real tz database is not required on Windows.
    import datetime
    import zoneinfo

    class _FallbackZoneInfo(datetime.tzinfo):
      def utcoffset(self, dt=None):
        return datetime.timedelta(0)

      def dst(self, dt=None):
        return datetime.timedelta(0)

      def tzname(self, dt=None):
        return "UTC"

      def __repr__(self):
        return "zoneinfo.ZoneInfo(key='UTC')"

    zoneinfo.ZoneInfo = _FallbackZoneInfo


def _stub_linux_only():
  """termios / os.register_at_fork are Linux-only and used by serial/SSH code."""
  import os
  if not hasattr(os, "register_at_fork"):
    os.register_at_fork = lambda *a, **k: None
  if "termios" not in sys.modules:
    try:
      import termios  # noqa: F401
    except ImportError:
      t = types.ModuleType("termios")
      for name in ("TCSANOW", "TCSADRAIN", "TCSAFLUSH", "ICANON", "ECHO", "ISIG",
                   "VMIN", "VTIME", "B9600", "B115200", "CS8", "CLOCAL", "CREAD"):
        setattr(t, name, 0)
      t.tcgetattr = lambda *a, **k: [0] * 7
      t.tcsetattr = lambda *a, **k: None
      t.tcflush = lambda *a, **k: None
      sys.modules["termios"] = t
  if "pty" not in sys.modules:
    try:
      import pty  # noqa: F401
    except ImportError:
      p = types.ModuleType("pty")
      p.openpty = lambda *a, **k: (0, 0)
      sys.modules["pty"] = p


def install():
  # Pre-import stdlib that would otherwise load *after* our socket patches.
  import concurrent.futures
  import concurrent.futures.thread
  import ssl
  import asyncio

  _stub_fcntl()
  _stub_socket()
  _stub_params()
  _stub_msgq()
  _stub_raylib_nb()
  _stub_tzdata()
  _stub_jeepney()
  _stub_linux_only()


def probe(modules):
  import importlib
  import traceback

  ok = 0
  failures = []
  for name in modules:
    try:
      importlib.import_module(name)
      ok += 1
      print(f"  OK    {name}")
    except Exception as exc:
      tb = traceback.format_exc()
      failures.append((name, exc, tb))
      print(f"  FAIL  {name}: {type(exc).__name__}: {exc}")

  print(f"\n{ok} ok, {len(failures)} failed")
  for name, exc, tb in failures:
    print(f"\n--- {name} ---")
    print(tb)
  return 1 if failures else 0


if __name__ == "__main__":
  install()
  args = sys.argv[1:]
  if not args:
    root = REPO_ROOT / "openpilot/selfdrive/ui"
    args = []
    for f in sorted(root.rglob("*.py")):
      if "tests" in f.parts:
        continue
      rel = f.relative_to(REPO_ROOT).with_suffix("")
      parts = list(rel.parts)
      if parts[-1] == "__init__":
        parts = parts[:-1]
      args.append(".".join(parts))
  sys.exit(probe(args))
