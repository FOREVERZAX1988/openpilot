#!/usr/bin/env python3
"""Virtual touchscreen fallback for comma hardware with missing touch driver.

Some C3 boots leave the Samsung/FTS touchscreen controller unprobed (I2C timeout
or missing firmware). raylib's COMMA platform and /usr/comma/magic.py both
require a working /dev/input/event2 touch device to initialize DRM/EGL. This
module creates a minimal multi-touch input device via /dev/uinput using only the
standard library (ctypes + fcntl.ioctl), so it works even when `evdev` is
missing from the venv. When no real physical touch device exists, a wake proxy
thread translates key presses (power key / qbt1000) and /tmp/.wake_screen into
a synthetic light tap on the created /dev/input/event2 so raylib's
PollInputEvents produces mouse_events and wakes the UI.
"""
import ctypes
import fcntl
import glob
import logging
import os
import re
import struct
import subprocess
import sys
import threading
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
SYN_REPORT = 0x00
BTN_TOUCH = 0x14A
ABS_X = 0x00
ABS_Y = 0x01
ABS_MT_SLOT = 0x2F
ABS_MT_TRACKING_ID = 0x39
ABS_MT_POSITION_X = 0x35
ABS_MT_POSITION_Y = 0x36

# linux/input.h: struct input_event { timeval; __u16 type, code; __s32 value; }
INPUT_EVENT_FMT = "<qqHHi"
INPUT_EVENT_SIZE = struct.calcsize(INPUT_EVENT_FMT)  # 24 bytes on 64-bit

DEVICE_NAME = "fake-touch"
EXPECTED_EVENT = "/dev/input/event2"
WAKE_TRIGGER = "/tmp/.wake_screen"
WAKE_EVENT_SOURCES = ("/dev/input/event0", "/dev/input/event1")  # qpnp_pon, qbt1000_key_input
WAKE_X = 960   # within fake-touch ABS_MT_POSITION_X range 0..1920
WAKE_Y = 540   # within fake-touch ABS_MT_POSITION_Y range 0..1080
WAKE_DEBOUNCE_S = 0.5
WAKE_POLL_S = 0.2
WAKE_HOLD_S = 0.08
REAL_TOUCH_BY_PATH = "/dev/input/by-path/platform-894000.i2c-event"
REAL_TOUCH_NAME_RE = re.compile(
  r"touch|samsung|fts_ts|synaptics|goodix|ilitek|atmel", re.IGNORECASE
)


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


def input_event(ev_type: int, code: int, value: int, tv_sec: int = 0, tv_usec: int = 0) -> bytes:
  return struct.pack(INPUT_EVENT_FMT, tv_sec, tv_usec, ev_type, code, value)


def parse_input_events(data: bytes) -> list[tuple[int, int, int]]:
  """Return (type, code, value) for every complete 24-byte input_event in data."""
  events = []
  for off in range(0, len(data) - INPUT_EVENT_SIZE + 1, INPUT_EVENT_SIZE):
    _, _, ev_type, code, value = struct.unpack_from(INPUT_EVENT_FMT, data, off)
    events.append((ev_type, code, value))
  return events


def has_key_press(data: bytes) -> bool:
  """True on EV_KEY value=1 (key down), ignoring key-up and non-key events."""
  return any(ev_type == EV_KEY and value == 1 for ev_type, _, value in parse_input_events(data))


def wake_tap_press(x: int = WAKE_X, y: int = WAKE_Y) -> bytes:
  """MT touch-down frame; every event is 24 bytes and the frame ends with EV_SYN."""
  return b"".join(input_event(*e) for e in (
    (EV_ABS, ABS_MT_SLOT, 0),
    (EV_ABS, ABS_MT_TRACKING_ID, 1),
    (EV_ABS, ABS_MT_POSITION_X, x),
    (EV_ABS, ABS_MT_POSITION_Y, y),
    (EV_KEY, BTN_TOUCH, 1),
    (EV_SYN, SYN_REPORT, 0),
  ))


def wake_tap_release() -> bytes:
  """MT touch-up frame; ends with EV_SYN."""
  return b"".join(input_event(*e) for e in (
    (EV_KEY, BTN_TOUCH, 0),
    (EV_ABS, ABS_MT_SLOT, 0),
    (EV_ABS, ABS_MT_TRACKING_ID, -1),
    (EV_SYN, SYN_REPORT, 0),
  ))


def inject_wake_tap(event_fd: int, x: int = WAKE_X, y: int = WAKE_Y) -> None:
  """Write one press/hold/release tap to /dev/input/event2 (never /dev/uinput)."""
  os.write(event_fd, wake_tap_press(x, y))
  time.sleep(WAKE_HOLD_S)
  os.write(event_fd, wake_tap_release())


def has_real_touch() -> bool:
  """True only if a physical (non-uinput) touch device exists, excluding fake-touch."""
  if os.path.exists(REAL_TOUCH_BY_PATH):
    return True
  for entry in sorted(glob.glob("/sys/class/input/event*")):
    try:
      with open(os.path.join(entry, "device", "name"), encoding="utf-8", errors="replace") as f:
        name = f.read().strip()
    except OSError:
      continue
    if name == DEVICE_NAME or "uinput" in name.lower():
      continue
    try:
      with open(os.path.join(entry, "device", "uevent"), encoding="utf-8", errors="replace") as f:
        if "DRIVER=uinput" in f.read():
          continue
    except OSError:
      pass
    if REAL_TOUCH_NAME_RE.search(name):
      return True
  try:
    with open("/proc/bus/input/devices", encoding="utf-8", errors="replace") as f:
      devices = f.read()
  except OSError:
    return False
  for block in devices.split("\n\n"):
    if f'N: Name="{DEVICE_NAME}"' in block or "uinput" in block.lower():
      continue
    m = re.search(r'^N: Name="([^"]+)"', block, re.M)
    if m and REAL_TOUCH_NAME_RE.search(m.group(1)):
      return True
  return False


def wake_proxy(event_path: str) -> None:
  """Inject a synthetic tap on key press or /tmp/.wake_screen, silently degrading on error."""
  if has_real_touch():
    logging.info("fake_touch: physical touch present; wake proxy disabled")
    return
  try:
    out_fd = os.open(event_path, os.O_WRONLY | os.O_NONBLOCK)
  except OSError as e:
    logging.warning("fake_touch: wake proxy cannot open %s: %s", event_path, e)
    return

  key_fds = []
  try:
    for src in WAKE_EVENT_SOURCES:
      try:
        key_fds.append(os.open(src, os.O_RDONLY | os.O_NONBLOCK))
      except OSError:
        continue
    logging.info("fake_touch: wake proxy enabled on %s (%s)", event_path, WAKE_TRIGGER)
    last_inject = 0.0
    while True:
      now = time.monotonic()
      # External trigger from WebUI/SSH: delete and inject once (no repeat).
      try:
        os.unlink(WAKE_TRIGGER)
        inject_wake_tap(out_fd)
        last_inject = time.monotonic()
      except FileNotFoundError:
        pass
      except OSError as e:
        logging.warning("fake_touch: wake trigger failed: %s", e)

      # Debounced key-down from qpnp_pon / qbt1000_key_input.
      if now - last_inject >= WAKE_DEBOUNCE_S:
        for fd in key_fds:
          try:
            data = os.read(fd, 4096)
          except OSError:
            continue
          if has_key_press(data):
            try:
              inject_wake_tap(out_fd)
              last_inject = time.monotonic()
            except OSError as e:
              logging.warning("fake_touch: key wake injection failed: %s", e)
            break
      time.sleep(WAKE_POLL_S)
  except Exception as e:
    # Never let the wake proxy take down the main keepalive loop.
    logging.warning("fake_touch: wake proxy stopped: %s", e)
  finally:
    for fd in key_fds:
      try:
        os.close(fd)
      except OSError:
        pass
    try:
      os.close(out_fd)
    except OSError:
      pass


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
    # uinput creates /dev/input/eventN as root:input 0660; comma cannot chmod
    # it directly, but the wake proxy needs O_WRONLY to inject events.
    try:
      subprocess.run(["sudo", "-n", "chmod", "666", event_path], check=False, capture_output=True, timeout=3)
    except (OSError, subprocess.SubprocessError) as se:
      logging.warning("fake_touch: chmod 666 %s failed: %s / sudo: %s", event_path, e, se)

  logging.info("fake_touch: created %s", event_path)
  try:
    threading.Thread(target=wake_proxy, args=(event_path,), daemon=True, name="fake-touch-wake").start()
  except Exception as e:
    logging.warning("fake_touch: failed to start wake proxy: %s", e)
  # Keep fd open for the device lifetime (closing it destroys the uinput node)
  # and keep the process alive so the kernel input device stays registered.
  while True:
    time.sleep(60)


if __name__ == "__main__":
  sys.exit(main())
