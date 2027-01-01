import os
import sys
import subprocess

from openpilot.system.manager import manager


def test_singleton_lock_blocks_second_manager(tmp_path):
  """A live manager still rejects a second instance."""
  lock_path = str(tmp_path / "manager.lock")
  old_path = manager._SINGLETON_LOCK_PATH
  manager._SINGLETON_LOCK_PATH = lock_path
  try:
    assert manager._acquire_singleton_lock() is True
    # close_fds=False emulates fork+exec inheriting open fds.
    child = subprocess.run(
      [sys.executable, "-c",
       f"from openpilot.system.manager import manager; manager._SINGLETON_LOCK_PATH = {lock_path!r}; "
       "print('acquired=', manager._acquire_singleton_lock())"],
      capture_output=True, text=True, close_fds=False,
    )
    assert child.returncode == 0, child.stderr
    assert "acquired= False" in child.stdout
  finally:
    manager._SINGLETON_LOCK_PATH = old_path


def test_singleton_lock_not_inherited_by_exec_child(tmp_path):
  """An exec'd child outliving manager must not keep holding the flock.

  Regression for manager spawning `updated` without O_CLOEXEC: the orphaned
  `updated` inherited fd 11 and held /dev/shm/openpilot_manager.lock forever,
  making every subsequent manager exit with "another instance is already running".
  """
  lock_path = str(tmp_path / "manager.lock")
  holder_script = f"""
import subprocess, sys
from openpilot.system.manager import manager
manager._SINGLETON_LOCK_PATH = {lock_path!r}
assert manager._acquire_singleton_lock() is True
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3)"], close_fds=False)
"""
  holder = subprocess.run([sys.executable, "-c", holder_script], capture_output=True, text=True)
  assert holder.returncode == 0, holder.stderr

  old_path = manager._SINGLETON_LOCK_PATH
  manager._SINGLETON_LOCK_PATH = lock_path
  try:
    assert manager._acquire_singleton_lock() is True
  finally:
    manager._SINGLETON_LOCK_PATH = old_path


def test_singleton_lock_not_inherited_by_forked_daemon(tmp_path):
  """A fork-without-exec daemon (PythonProcess) must not keep the flock alive."""
  lock_path = str(tmp_path / "manager_fork.lock")
  script = f"""
import os, sys, time
from openpilot.system.manager import manager
manager._SINGLETON_LOCK_PATH = {lock_path!r}
assert manager._acquire_singleton_lock() is True
pid = os.fork()
if pid == 0:
  time.sleep(3)
  os._exit(0)
"""
  holder = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
  assert holder.returncode == 0, holder.stderr

  old_path = manager._SINGLETON_LOCK_PATH
  manager._SINGLETON_LOCK_PATH = lock_path
  try:
    assert manager._acquire_singleton_lock() is True
  finally:
    manager._SINGLETON_LOCK_PATH = old_path
