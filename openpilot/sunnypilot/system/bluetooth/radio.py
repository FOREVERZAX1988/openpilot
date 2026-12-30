"""
Bluetooth radio bring-up through the fork's AGNOS radio helper.

Ported from StarPilot's `starpilot/system/bluetooth/radio.py`. On AGNOS 21 the
helper /usr/comma/bluetooth-radio is the runit service `bluetooth-radio`
(services.sh): `sv up bluetooth-radio` attaches the WCN3990 on ttyHS1 and
powers hci0 on, `sv down bluetooth-radio` detaches it. The radio is shared
with the Carrot HID remote and the BLE phone link, so the service is only torn
down when openpilot no longer wants it (`/data/bluetooth/ENABLED` cleared).
On images without the helper `available` is False and the daemon reports
"Bluetooth radio support is not installed".
"""
import subprocess
import time

from pathlib import Path


RADIO_HELPER = "/usr/comma/bluetooth-radio"
RADIO_SERVICE = "bluetooth-radio"
ENABLED_FLAG = "/data/bluetooth/ENABLED"


class BluetoothRadio:
  def __init__(self, helper: str = RADIO_HELPER, enabled_flag: str = ENABLED_FLAG):
    self.helper = helper
    self.enabled_flag = enabled_flag

  @property
  def available(self) -> bool:
    return Path(self.helper).is_file()

  @property
  def ready(self) -> bool:
    return Path("/sys/class/bluetooth/hci0").exists()

  def start(self, timeout: float = 50.0) -> None:
    if not self.available:
      raise RuntimeError("Bluetooth radio support is not installed")
    subprocess.run(["sudo", "-n", "sv", "up", RADIO_SERVICE], check=True, timeout=timeout)
    deadline = time.monotonic() + timeout
    while not self.ready:
      if time.monotonic() >= deadline:
        raise RuntimeError("Bluetooth radio did not become ready")
      time.sleep(0.1)

  def stop(self, timeout: float = 10.0) -> None:
    # Shared radio: the Carrot HID remote and the BLE phone link keep using it.
    # Only detach when openpilot's opt-in marker is gone (radio toggled off).
    if self.available and not Path(self.enabled_flag).exists():
      subprocess.run(["sudo", "-n", "sv", "down", RADIO_SERVICE], check=True, timeout=timeout)
