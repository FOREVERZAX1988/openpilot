"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

AGNOS radio bridge for the BLE phone-connection manager.

Upstream's AGNOS attaches the Bluetooth adapter when the `BluetoothEnabled` param flips
and detaches it when the param clears, so upstream's manager can power the adapter off on
teardown. The AGNOS image this fork packages is different: the WCN3990 radio is brought up
at boot by `carrot-bluetooth-radio.service` (btattach on ttyHS1 + bluetoothd + power on),
gated on the `/data/bluetooth/ENABLED` marker, and that single adapter is shared with the
Carrot Bluetooth HID remote feature (carrot_server `/api/bluetooth`, carrot_bluetooth
daemon). `launch_chffrplus.sh::ensure_bluez` creates the marker and starts the units.

`AgnosRadio` detects that image and can bring the image's own Bluetooth service back up if
something stopped it (e.g. the Carrot Bluetooth panel's radio toggle stops
`bluetooth.service`), so the BLE manager always finds the adapter it needs.
"""
import subprocess
from pathlib import Path

from openpilot.common.swaglog import cloudlog


RADIO_HELPER = Path("/usr/comma/bluetooth-radio")
ENABLED_FLAG = Path("/data/bluetooth/ENABLED")
HCI0 = Path("/sys/class/bluetooth/hci0")
UART = Path("/dev/ttyHS1")
BTPOWER = Path("/dev/btpower")
START_TIMEOUT = 25.0  # seconds: one firmware download attempt plus the unit's ready probe


class AgnosRadio:
  def __init__(self, helper: Path = RADIO_HELPER, enabled_flag: Path = ENABLED_FLAG, hci0: Path = HCI0,
               uart: Path = UART, btpower: Path = BTPOWER, runner=None):
    self._helper = Path(helper)
    self._enabled_flag = Path(enabled_flag)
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

  def _service_active(self, unit: str) -> bool:
    ok, _ = self._run_cmd(["systemctl", "is-active", "--quiet", unit], 5.0)
    return ok

  def ensure(self) -> bool:
    """Bring AGNOS's Bluetooth service up if needed. Idempotent; blocking, call from a worker thread."""
    if not self.available:
      return False
    if self.ready and self._service_active("bluetooth"):
      return True

    if not self.ready:
      # the unit's ExecCondition tests this marker before it will btattach the radio
      if not self._enabled_flag.exists():
        # same as launch_chffrplus.sh::ensure_bluez: the flag wakes carrot-bluetooth-radio.service
        self._run_cmd(["sudo", "-n", "mkdir", "-p", str(self._enabled_flag.parent)], 5.0)
        self._run_cmd(["sudo", "-n", "chmod", "777", str(self._enabled_flag.parent)], 5.0)
        self._run_cmd(["sudo", "-n", "touch", str(self._enabled_flag)], 5.0)
        self._run_cmd(["sudo", "-n", "chmod", "666", str(self._enabled_flag)], 5.0)
      ok, err = self._run_cmd(["sudo", "-n", "systemctl", "start", "carrot-bluetooth-radio"], START_TIMEOUT)
      if not ok:
        cloudlog.warning(f"bluetooth: carrot-bluetooth-radio start failed: {err[:200]}")

    ok, err = self._run_cmd(["sudo", "-n", "systemctl", "start", "bluetooth"], 10.0)
    if not ok:
      cloudlog.warning(f"bluetooth: bluetooth.service start failed: {err[:200]}")
    return self.ready and self._service_active("bluetooth")
