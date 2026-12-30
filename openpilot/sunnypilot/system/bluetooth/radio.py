"""
Bluetooth radio bring-up through the fork's AGNOS radio helper.

Ported from StarPilot's `starpilot/system/bluetooth/radio.py`. On AGNOS 21 the
helper /usr/comma/bluetooth-radio is the runit service `bluetooth-radio`
(services.sh), and the image's bluetooth-param-watcher attaches/detaches it
from upstream sunnypilot's radio contract: `/data/params/d/BluetoothEnabled`
== 1 means "radio wanted". This daemon's own on/off state lives in
`BluetoothAudioEnabled`; it never clears the image-wide BluetoothEnabled lease,
which the fork holds for the shared Carrot HID remote and the BLE phone link.
`start()` only re-asserts the lease and raises the service; `stop()` is
deliberate no-op because the image owns radio power.

On images without the helper `available` is False and the daemon reports
"Bluetooth radio support is not installed".
"""
import subprocess
import time

from pathlib import Path


RADIO_HELPER = "/usr/comma/bluetooth-radio"
RADIO_SERVICE = "bluetooth-radio"
RADIO_PARAM = "/data/params/d/BluetoothEnabled"


class BluetoothRadio:
  def __init__(self, helper: str = RADIO_HELPER, param: str = RADIO_PARAM):
    self.helper = helper
    self.param = param

  @property
  def available(self) -> bool:
    return Path(self.helper).is_file()

  @property
  def ready(self) -> bool:
    return Path("/sys/class/bluetooth/hci0").exists()

  def _request_radio(self) -> None:
    param = Path(self.param)
    try:
      if param.read_text().strip() == "1":
        return
      param.write_text("1")
    except OSError:
      # On a dev PC there is no /data; on the device the param directory exists.
      pass

  def start(self, timeout: float = 50.0) -> None:
    if not self.available:
      raise RuntimeError("Bluetooth radio support is not installed")
    self._request_radio()
    subprocess.run(["sudo", "-n", "sv", "up", RADIO_SERVICE], check=True, timeout=timeout)
    deadline = time.monotonic() + timeout
    while not self.ready:
      if time.monotonic() >= deadline:
        raise RuntimeError("Bluetooth radio did not become ready")
      time.sleep(0.1)

  def stop(self, timeout: float = 10.0) -> None:
    # Shared radio: the image's bluetooth-param-watcher owns power through
    # BluetoothEnabled; turning this audio feature off must not detach the
    # adapter the Carrot HID remote and the BLE phone link rely on.
    pass
