"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

AGNOS radio bridge for the BLE phone-connection manager.

Upstream's AGNOS attaches the Bluetooth adapter when the `BluetoothEnabled` param flips
and detaches it when the param clears, so upstream's manager can power the adapter off on
teardown. The AGNOS 21 image this fork packages is different: it runs the Bluetooth stack
as runit services from services.sh (dbus, bluetooth, bluealsa, bluetooth-radio) and the
WCN3990 radio is attached by `bluetooth-radio` (btattach on ttyHS1, bluetoothd with
battery plugin, power on), raised on demand with `sv up bluetooth-radio`. That single
adapter is shared with the Carrot Bluetooth HID remote feature (carrot_server
`/api/bluetooth`, carrot_bluetooth daemon). `/data/bluetooth/ENABLED` is openpilot's
opt-in marker for the radio; `launch_chffrplus.sh::ensure_bluez` creates it and raises
the services.

`AgnosRadio` detects that image and can bring the image's own Bluetooth services back up
if something stopped them (e.g. the Carrot Bluetooth panel's radio toggle stops
`bluetooth`), so the BLE manager always finds the adapter it needs.
"""
import subprocess
from pathlib import Path

from openpilot.common.swaglog import cloudlog


RADIO_HELPER = Path("/usr/comma/bluetooth-radio")
ENABLED_FLAG = Path("/data/bluetooth/ENABLED")
HCI0 = Path("/sys/class/bluetooth/hci0")
UART = Path("/dev/ttyHS1")
BTPOWER = Path("/dev/btpower")
START_TIMEOUT = 25.0  # seconds: one firmware download attempt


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
      # openpilot's opt-in marker, same as launch_chffrplus.sh::ensure_bluez
      if not self._enabled_flag.exists():
        self._run_cmd(["sudo", "-n", "mkdir", "-p", str(self._enabled_flag.parent)], 5.0)
        self._run_cmd(["sudo", "-n", "chmod", "777", str(self._enabled_flag.parent)], 5.0)
        self._run_cmd(["sudo", "-n", "touch", str(self._enabled_flag)], 5.0)
        self._run_cmd(["sudo", "-n", "chmod", "666", str(self._enabled_flag)], 5.0)
      # raise the runit service: bluetooth-radio attaches the WCN3990 and powers hci0 on
      ok, err = self._run_cmd(["sudo", "-n", "sv", "up", "bluetooth-radio"], START_TIMEOUT)
      if not ok:
        cloudlog.warning(f"bluetooth: bluetooth-radio up failed: {err[:200]}")

    ok, err = self._run_cmd(["sudo", "-n", "sv", "up", "bluetooth"], 10.0)
    if not ok:
      cloudlog.warning(f"bluetooth: bluetooth service up failed: {err[:200]}")
    return self.ready and self._service_active("bluetooth")
