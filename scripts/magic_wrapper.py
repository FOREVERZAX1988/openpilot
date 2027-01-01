#!/usr/bin/env python3
"""Keep /usr/comma/magic.py running if the system magic.service has failed.

magic.py provides the /tmp/drmfd.sock Unix socket that passes a DRM master file
descriptor to the openpilot UI. On devices where the touchscreen driver did not
probe, magic.service fails during boot because raylib's COMMA platform cannot
open /dev/input/event2. This wrapper waits for the fake_touch fallback device to
appear, then execs the system magic.py so the DRM socket is created.
"""
import fcntl
import os
import signal
import socket
import struct
import sys
import time

MAGIC_PY = "/usr/comma/magic.py"
DRMFD_SOCK = "/tmp/drmfd.sock"
TOUCH_EVENT = "/dev/input/event2"
MAGIC_LOCK = "/tmp/magic_wrapper.lock"


def magic_pids(proc_root: str = "/proc", self_pid: int | None = None) -> list[int]:
  """Live /usr/comma/magic.py processes (excluding this process).

  Both the AGNOS runit magic.service and launch_chffrplus's magic_wrapper run
  the same script. Only one may be DRM master at a time.
  """
  if not os.path.isdir(proc_root):
    return []
  if self_pid is None:
    self_pid = os.getpid()
  pids = []
  for entry in os.listdir(proc_root):
    if not entry.isdigit():
      continue
    pid = int(entry)
    if pid == self_pid:
      continue
    try:
      with open(f"{proc_root}/{pid}/cmdline", "rb") as f:
        cmd = f.read().replace(b"\x00", b" ")
      if MAGIC_PY.encode() in cmd:
        pids.append(pid)
    except OSError:
      pass
  return sorted(pids)


def stop_magic_processes(pids: list[int], timeout_s: float = 2.0) -> None:
  """Terminate stale magic.py contenders before taking DRM master."""
  for pid in pids:
    try:
      os.kill(pid, signal.SIGTERM)
    except OSError:
      pass
  deadline = time.monotonic() + timeout_s
  while time.monotonic() < deadline:
    alive = [pid for pid in pids if os.path.exists(f"/proc/{pid}")]
    if not alive:
      return
    time.sleep(0.1)
  for pid in pids:
    try:
      os.kill(pid, signal.SIGKILL)
    except OSError:
      pass


def wait_for_touch(timeout_s: float = 30.0) -> bool:
  deadline = time.monotonic() + timeout_s
  while time.monotonic() < deadline:
    if os.path.exists(TOUCH_EVENT):
      return True
    time.sleep(0.5)
  return os.path.exists(TOUCH_EVENT)


def drmfd_is_serving(timeout: float = 1.0) -> bool:
  """Return True only if the socket actually serves a DRM master fd.

  magic.py's handle_client() sends b"x" plus an SCM_RIGHTS fd and then waits
  for one byte back. A stale socket file (or a magic.py still initializing EGL)
  can accept() a connection and never send the fd, which makes raylib block
  forever in connect/recvmsg. Probe with a short timeout and require SCM_RIGHTS.
  """
  if not os.path.exists(DRMFD_SOCK):
    return False
  try:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
      s.settimeout(timeout)
      s.connect(DRMFD_SOCK)
      msg, ancdata, _, _ = s.recvmsg(1, socket.CMSG_SPACE(4))
      fds = []
      for level, ctype, data in ancdata:
        if level == socket.SOL_SOCKET and ctype == socket.SCM_RIGHTS:
          count = len(data) // 4
          fds.extend(struct.unpack(f"{count}i", data[:count * 4]))
      if not msg or not fds:
        return False
      for fd in fds:
        os.close(fd)
      try:
        s.sendall(b"x")
      except OSError:
        pass
      return True
  except OSError:
    return False


def wait_for_drmfd(timeout_s: float = 30.0) -> bool:
  """Wait until /tmp/drmfd.sock serves a real DRM master fd."""
  deadline = time.monotonic() + timeout_s
  while time.monotonic() < deadline:
    if drmfd_is_serving(0.5):
      return True
    time.sleep(0.2)
  return drmfd_is_serving(0.5)


def main() -> int:
  # Serialize check-and-takeover across all magic_wrapper instances. Without
  # this lock, two wrappers can both unlink /tmp/drmfd.sock and exec magic.py;
  # the loser fails drmSetMaster but still steals the socket path from the
  # winner, so raylib's UI loops on "Failed to connect to magic" / DRM init.
  lock_fp = None
  if os.path.isdir("/tmp"):
    lock_fp = open(MAGIC_LOCK, "w")
    fcntl.flock(lock_fp, fcntl.LOCK_EX)

  try:
    if drmfd_is_serving():
      # magic.py is already serving; nothing to do.
      return 0

    # A live magic.py that is not serving is stuck or has lost its socket path.
    # Take over cleanly instead of letting two instances fight for DRM master.
    stale = magic_pids()
    if stale:
      print(f"magic_wrapper: stopping stale magic.py pids={stale}", file=sys.stderr)
      stop_magic_processes(stale)

    # Remove a stale socket file left by a dead magic.py/systemd instance so the
    # new instance can bind the path.
    try:
      os.unlink(DRMFD_SOCK)
    except FileNotFoundError:
      pass
    except OSError as e:
      print(f"magic_wrapper: failed to remove stale {DRMFD_SOCK}: {e}", file=sys.stderr)
      return 1

    if not wait_for_touch():
      print(f"magic_wrapper: {TOUCH_EVENT} did not appear", file=sys.stderr)
      return 1

    if not os.path.isfile(MAGIC_PY):
      print(f"magic_wrapper: {MAGIC_PY} not found", file=sys.stderr)
      return 1

    # Replace this process with magic.py; launch_chffrplus keep_alive will restart
    # us if it exits.
    py = sys.executable
    os.execv(py, [py, "-u", MAGIC_PY])
    return 1
  finally:
    if lock_fp is not None:
      fcntl.flock(lock_fp, fcntl.LOCK_UN)
      lock_fp.close()


if __name__ == "__main__":
  sys.exit(main())
