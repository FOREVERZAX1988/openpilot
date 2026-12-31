#!/usr/bin/env python3
"""Virtual touchscreen fallback for comma hardware with missing touch driver.

Some C3 boots leave the Samsung/FTS touchscreen controller unprobed (I2C timeout
or missing firmware). raylib's COMMA platform and /usr/comma/magic.py both
require a working /dev/input/event2 touch device to initialize DRM/EGL. This
module creates a minimal multi-touch input device via /dev/uinput using only the
standard library (ctypes + fcntl.ioctl), so it works even when `evdev` is
missing from the venv. Touch events are not synthesized; the device merely
satisfies the initialization checks.
"""
import ctypes
import fcntl
import glob
import logging
import os
import re
import sys
import time

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# linux/uinput.h + linux/input.h + linux/input-event-codes.h (64-bit ABI)
UINPUT_MAX_NAME_SIZE = 80
UI_SET_EVBIT = 0x40045564     # _IOW('U', 100, int)
UI_SET_KEYBIT = 0x40045565    # _IOW('U', 101, int)
UI_SET_ABSBIT = 0x40045567    # _IOW('U', 103, int)
UI_DEV_SETUP = 0x405C5503     # _IOW('U', 3, struct uinput_setup)   (92 bytes)
UI_ABS_SETUP = 0x401C5504     # _IOW('U', 4, struct uinput_abs_setup) (28 bytes)
UI_DEV_CREATE = 0x5501        # _IO('U', 1)

BUS_USB = 0x03
EV_SYN = 0x00
EV_KEY = 0x01
EV_ABS = 0x03
BTN_TOUCH = 0x14A
ABS_X = 0x00
ABS_Y = 0x01
ABS_MT_SLOT = 0x2F
ABS_MT_TRACKING_ID = 0x39
ABS_MT_POSITION_X = 0x35
ABS_MT_POSITION_Y = 0x36

DEVICE_NAME = "fake-touch"
EXPECTED_EVENT = "/dev/input/event2"


class InputId(ctypes.Structure):
  _fields_ = [
    ("bustype", ctypes.c_uint16),
    ("vendor", ctypes.c_uint16),
    ("product", ctypes.c_uint16),
    ("version", ctypes.c_uint16),
  ]


class InputAbsinfo(ctypes.Structure):
  _fields_ = [
    ("value", ctypes.c_int32),
    ("minimum", ctypes.c_int32),
    ("maximum", ctypes.c_int32),
    ("fuzz", ctypes.c_int32),
    ("flat", ctypes.c_int32),
    ("resolution", ctypes.c_int32),
  ]


class UinputAbsSetup(ctypes.Structure):
  _fields_ = [
    ("code", ctypes.c_uint16),
    ("absinfo", InputAbsinfo),
  ]


class UinputSetup(ctypes.Structure):
  _fields_ = [
    ("id", InputId),
    ("name", ctypes.c_char * UINPUT_MAX_NAME_SIZE),
    ("ff_effects_max", ctypes.c_uint32),
  ]


def find_fake_touch_event() -> str | None:
  """Resolve the /dev/input/eventN node created for our fake-touch device."""
  for entry in sorted(glob.glob("/sys/class/input/event*")):
    name_path = os.path.join(entry, "device", "name")
    try:
      with open(name_path, encoding="utf-8", errors="replace") as f:
        if f.read().strip() == DEVICE_NAME:
          return "/dev/input/" + os.path.basename(entry)
    except OSError:
      continue

  try:
    with open("/proc/bus/input/devices", encoding="utf-8", errors="replace") as f:
      devices = f.read()
  except OSError:
    return None
  for block in devices.split("\n\n"):
    if f'N: Name="{DEVICE_NAME}"' not in block:
      continue
    for line in block.splitlines():
      if line.startswith("H: Handlers="):
        m = re.search(r"\bevent(\d+)\b", line)
        if m:
          return f"/dev/input/event{m.group(1)}"
  return None


def main() -> int:
  try:
    fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
  except OSError as e:
    logging.error("fake_touch: cannot open /dev/uinput: %s", e)
    return 1

  abs_ranges = {
    ABS_X: (0, 1920),
    ABS_Y: (0, 1080),
    ABS_MT_SLOT: (0, 9),
    ABS_MT_TRACKING_ID: (0, 65535),
    ABS_MT_POSITION_X: (0, 1920),
    ABS_MT_POSITION_Y: (0, 1080),
  }

  try:
    for evbit in (EV_SYN, EV_KEY, EV_ABS):
      fcntl.ioctl(fd, UI_SET_EVBIT, evbit)
    fcntl.ioctl(fd, UI_SET_KEYBIT, BTN_TOUCH)
    for axis in abs_ranges:
      fcntl.ioctl(fd, UI_SET_ABSBIT, axis)

    # Absolute axis ranges must be configured with UI_ABS_SETUP after
    # UI_SET_ABSBIT; UI_DEV_SETUP must be issued last before UI_DEV_CREATE.
    for axis, (minimum, maximum) in abs_ranges.items():
      abs_setup = UinputAbsSetup(code=axis)
      abs_setup.absinfo.minimum = minimum
      abs_setup.absinfo.maximum = maximum
      fcntl.ioctl(fd, UI_ABS_SETUP, bytes(abs_setup))

    setup = UinputSetup()
    setup.id.bustype = BUS_USB
    setup.id.vendor = 1
    setup.id.product = 1
    setup.id.version = 1
    setup.name = DEVICE_NAME.encode("ascii")
    fcntl.ioctl(fd, UI_DEV_SETUP, bytes(setup))
    fcntl.ioctl(fd, UI_DEV_CREATE)
  except OSError as e:
    logging.error("fake_touch: /dev/uinput ioctl failed: %s", e)
    os.close(fd)
    return 1

  event_path = find_fake_touch_event()
  if event_path != EXPECTED_EVENT:
    logging.error(
      "fake_touch: expected %s but created %s; exiting non-zero so keep_alive can retry",
      EXPECTED_EVENT, event_path,
    )
    os.close(fd)
    return 1

  try:
    os.chmod(event_path, 0o666)
  except OSError as e:
    logging.warning("fake_touch: chmod 666 %s failed: %s", event_path, e)

  logging.info("fake_touch: created %s", event_path)
  # Keep fd open for the device lifetime (closing it destroys the uinput node)
  # and keep the process alive so the kernel input device stays registered.
  while True:
    time.sleep(60)


if __name__ == "__main__":
  sys.exit(main())
