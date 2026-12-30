"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

AGNOS radio bridge for the BLE phone-connection manager.

AGNOS 21 runs the Bluetooth stack as runit services from services.sh: dbus,
bluetooth (bluetoothd -P battery, always on), bluealsa (always on),
bluetooth-radio (the WCN3990 attach helper, down until requested) and
bluetooth-param-watcher. The watcher implements the same contract as upstream
sunnypilot's AGNOS image: `/data/params/d/BluetoothEnabled == "1"` attaches the
adapter (sv up bluetooth-radio) and anything else detaches it.

Upstream's BluetoothManager writes that param itself and lets the image attach
and detach the adapter. This fork shares the single adapter with the always-on
Carrot Bluetooth HID remote; its manager therefore leaves the param alone (the
fork holds BluetoothEnabled=1 from boot) and only needs a helper that can
re-assert the radio if something stopped it (e.g. the Carrot panel's radio
switch cleared the param and took bluetooth-radio down).
"""
import subprocess
from pathlib import Path

from openpilot.common.swaglog import cloudlog


RADIO_HELPER = Path("/usr/comma/bluetooth-radio")
RADIO_PARAM = Path("/data/params/d/BluetoothEnabled")  # upstream sunnypilot's radio contract
HCI0 = Path("/sys/class/bluetooth/hci0")
UART = Path("/dev/ttyHS1")
BTPOWER = Path("/dev/btpower")
START_TIMEOUT = 25.0  # seconds: one firmware download attempt


class AgnosRadio:
  def __init__(self, helper: Path = RADIO_HELPER, param: Path = RADIO_PARAM, hci0: Path = HCI0,
               uart: Path = UART, btpower: Path = BTPOWER, runner=None):
    self._helper = Path(helper)
    self._param = Path(param)
    self._hci0 = Path(hci0)
    self._uart = Path(uart)
    self._btpower = Path(btpower)
    self._run_cmd = runner or self._default_run

  @staticmethod
  def _default_run(argv: list[str], timeout: float) -> tuple[bool, str]:
    try:
      result = subprocess.run(argv, capture_output=True, timeout=timeout, text=True, check=False)
    except (OSError, subprocess.SubprocessError) as e:
      return False, str(e)
    return result.returncode == 0, (result.stderr or result.stdout or "").strip()

  @property
  def available(self) -> bool:
    """True on the AGNOS image this fork packages (radio helper and hardware nodes present)."""
    return self._helper.is_file() and self._uart.exists() and self._btpower.exists()

  @property
  def ready(self) -> bool:
    return self._hci0.exists()

  @property
  def wanted(self) -> bool:
    try:
      return self._param.read_text().strip() == "1"
    except OSError:
      return False

  def _request_radio(self) -> None:
    # Same flag upstream's manager writes: the image's bluetooth-param-watcher
    # raises bluetooth-radio for BluetoothEnabled=1.
    if self.wanted:
      return
    self._param.parent.mkdir(parents=True, exist_ok=True)
    self._param.write_text("1")

  def _service_active(self, name: str) -> bool:
    # runit: `sv status` prints "run: <name>: ..." for a running service and
    # exits 0 as long as the command reached runsv, so look at the state prefix.
    ok, out = self._run_cmd(["sudo", "-n", "sv", "status", name], 5.0)
    return ok and out.startswith("run:")

  def ensure(self) -> bool:
    """Bring AGNOS's Bluetooth services up if needed. Idempotent; blocking, call from a worker thread."""
    if not self.available:
      return False
    if self.ready and self._service_active("bluetooth"):
      return True

    if not self.ready:
      try:
        self._request_radio()
      except OSError as e:
        cloudlog.warning(f"bluetooth: could not set BluetoothEnabled: {e}")
      # raise the runit service: bluetooth-radio attaches the WCN3990 and powers hci0 on
      ok, err = self._run_cmd(["sudo", "-n", "sv", "up", "bluetooth-radio"], START_TIMEOUT)
      if not ok:
        cloudlog.warning(f"bluetooth: bluetooth-radio up failed: {err[:200]}")

    ok, err = self._run_cmd(["sudo", "-n", "sv", "up", "bluetooth"], 10.0)
    if not ok:
      cloudlog.warning(f"bluetooth: bluetooth service up failed: {err[:200]}")
    return self.ready and self._service_active("bluetooth")
