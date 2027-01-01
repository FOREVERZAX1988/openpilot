#!/usr/bin/env python3
import os
import tempfile
import unittest
from pathlib import Path

from scripts import magic_wrapper as mw


class TestMagicWrapperSingleOwner(unittest.TestCase):
  def test_magic_pids_detects_other_magic_instances(self):
    with tempfile.TemporaryDirectory() as proc:
      for pid, cmd in (
        ("101", b"/usr/local/venv/bin/python3.12\x00-u\x00/usr/comma/magic.py\x00"),
        ("102", b"python3\x00-u\x00scripts/magic_wrapper.py\x00"),
        ("103", b"python3\x00-m\x00openpilot.selfdrive.ui.ui\x00"),
        ("104", b"/usr/local/venv/bin/python3.12\x00-u\x00/usr/comma/magic.py\x00"),
      ):
        d = Path(proc) / pid
        d.mkdir()
        (d / "cmdline").write_bytes(cmd)
      self.assertEqual(mw.magic_pids(proc, self_pid=101), [104])

  def test_magic_pids_missing_proc_is_empty(self):
    self.assertEqual(mw.magic_pids("/nonexistent/proc/root/xyz", self_pid=999999), [])

  def test_drmfd_is_serving_false_when_socket_missing(self):
    old = mw.DRMFD_SOCK
    mw.DRMFD_SOCK = "/nonexistent/drmfd/socket/path"
    try:
      self.assertFalse(mw.drmfd_is_serving(0.1))
    finally:
      mw.DRMFD_SOCK = old

  def test_stop_magic_processes_handles_dead_pids(self):
    # A dead PID must not raise; this is the common case for stale /proc scans.
    mw.stop_magic_processes([999999], timeout_s=0.05)


if __name__ == "__main__":
  unittest.main()
