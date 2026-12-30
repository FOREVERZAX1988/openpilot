"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import tempfile
from pathlib import Path

from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot.system.ble.agnos_radio import AgnosRadio


class TestAgnosRadio(OpenpilotTestCase):
  def _paths(self):
    root = Path(tempfile.mkdtemp())
    (root / "usr/comma").mkdir(parents=True)
    helper = root / "usr/comma/bluetooth-radio"
    helper.write_text("#!/bin/bash\n")
    (root / "dev").mkdir()
    uart = root / "dev/ttyHS1"
    btpower = root / "dev/btpower"
    uart.write_text("")
    btpower.write_text("")
    param = root / "data/params/d/BluetoothEnabled"
    param.parent.mkdir(parents=True)
    hci0 = root / "sys/class/bluetooth/hci0"
    return root, helper, param, hci0, uart, btpower

  def test_unavailable_without_agnos_radio_helper(self):
    root, helper, param, hci0, uart, btpower = self._paths()
    helper.unlink()
    radio = AgnosRadio(helper=helper, param=param, hci0=hci0, uart=uart, btpower=btpower)
    assert not radio.available
    assert not radio.ensure()

  def test_ensure_writes_the_upstream_param_and_raises_the_radio(self):
    _, helper, param, hci0, uart, btpower = self._paths()
    calls = []

    def runner(argv, timeout):
      calls.append(argv)
      if argv == ["sudo", "-n", "sv", "up", "bluetooth-radio"]:
        hci0.parent.mkdir(parents=True, exist_ok=True)
        hci0.write_text("")
      if argv == ["sudo", "-n", "sv", "status", "bluetooth"]:
        return True, "run: bluetooth: (pid 100) 1s; run: log: (pid 101) 1s"
      return True, ""

    radio = AgnosRadio(helper=helper, param=param, hci0=hci0, uart=uart, btpower=btpower, runner=runner)
    assert radio.available
    assert not radio.ready
    assert not radio.wanted
    assert radio.ensure()
    assert radio.ready
    assert radio.wanted
    assert param.read_text() == "1"
    assert ["sudo", "-n", "sv", "up", "bluetooth-radio"] in calls
    assert ["sudo", "-n", "sv", "up", "bluetooth"] in calls

  def test_ensure_is_a_noop_when_the_radio_is_already_up(self):
    _, helper, param, hci0, uart, btpower = self._paths()
    param.write_text("1")
    hci0.parent.mkdir(parents=True, exist_ok=True)
    hci0.write_text("")
    calls = []

    def runner(argv, timeout):
      calls.append(argv)
      return True, "run: bluetooth: (pid 100) 1s; run: log: (pid 101) 1s"

    radio = AgnosRadio(helper=helper, param=param, hci0=hci0, uart=uart, btpower=btpower, runner=runner)
    assert radio.ensure()
    assert calls == [["sudo", "-n", "sv", "status", "bluetooth"]]
