import os
import sys
import subprocess
import pytest

from openpilot.system.manager import manager


def test_singleton_lock_fd_is_cloexec(tmp_path):
  """The flock fd must not survive exec into long-lived children like updated."""
  lock_path = str(tmp_path / "manager.lock")
  old_path = manager._SINGLETON_LOCK_PATH
  manager._SINGLETON_LOCK_PATH = lock_path
  try:
    assert manager._acquire_singleton_lock() is True

    lock_fd = None
    for fd in os.listdir("/proc/self/fd"):
      try:
        if os.readlink(f"/proc/self/fd/{fd}") == lock_path:
          lock_fd = fd
          break
      except OSError:
        continue
    assert lock_fd is not None
    with open(f"/proc/self/fdinfo/{lock_fd}") as f:
      fdinfo = f.read()
    assert "cloexec:\t1" in fdinfo

    # A second process in the same session is still rejected (singleton works).
    # close_fds=False emulates fork+exec inheriting the fd (the actual leak path).
    child = subprocess.run(
      [sys.executable, "-c", "from openpilot.system.manager import manager; print(manager._acquire_singleton_lock())"],
      capture_output=True, text=True, close_fds=False,
    )
    assert child.returncode == 0
    assert "False" in child.stdout
  finally:
    manager._SINGLETON_LOCK_PATH = old_path


def test_singleton_lock_released_after_exec_child_outlives_parent(tmp_path):
  """An exec'd child that outlives manager must not hold the flock."""
  lock_path = str(tmp_path / "manager.lock")
  script = f"""
import os, subprocess, sys, time
from openpilot.system.manager import manager
manager._SINGLETON_LOCK_PATH = {lock_path!r}
assert manager._acquire_singleton_lock() is True
p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3)"], close_fds=False)
"""
  # Parent acquires lock, starts a sleeping grandchild, then exits.
  holder = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
  assert holder.returncode == 0, holder.stderr

  old_path = manager._SINGLETON_LOCK_PATH
  manager._SINGLETON_LOCK_PATH = lock_path
  try:
    assert manager._acquire_singleton_lock() is True
  finally:
    manager._SINGLETON_LOCK_PATH = old_path
