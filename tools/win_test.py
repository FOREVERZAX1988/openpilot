#!/usr/bin/env python3
"""Run the openpilot test suite on Windows.

The suite is Linux-only upstream (compiled `libparams_c.so`, `fcntl`), so this
wrapper installs the pure-Python shims from `tools/win_test_shim.py` before
handing over to pytest.

Usage:
    python tools/win_test.py openpilot/sunnypilot/selfdrive/controls/lib/tests/test_auto_lane_change.py
    python tools/win_test.py -q openpilot/selfdrive/controls/lib/tests/
"""
import asyncio
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "tools"))

# The shim replaces socket.socketpair() with a plain AF_INET pair, which the
# Windows ProactorEventLoop cannot listen() on. aiohttp tests need a real loop.
if sys.platform == "win32":
  asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import win_test_shim  # noqa: F401,E402  (installs the stubs on import)

import pytest  # noqa: E402


def main() -> int:
  args = sys.argv[1:]
  if not args:
    args = ["-q"]
  if not any(a.startswith("-") for a in args):
    args = ["-q", *args]
  return pytest.main([*args, "-p", "no:cacheprovider"])


if __name__ == "__main__":
  sys.exit(main())
