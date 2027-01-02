import glob
import operator
import os
import platform
import time
from functools import lru_cache

from opendbc.car.structs import car
from openpilot.cereal import custom
from openpilot.common.params import Params
from openpilot.common.hardware import PC, COMMA_HARDWARE, HARDWARE
from openpilot.system.manager.process import PythonProcess, NativeProcess, DaemonProcess
from openpilot.common.hardware.hw import Paths
from openpilot.common.swaglog import cloudlog

from openpilot.common.dm import is_dm_disabled
from openpilot.sunnypilot.mapd.mapd_manager import MAPD_PATH
from openpilot.sunnypilot import jetlink_adapter

from openpilot.sunnypilot.models.helpers import get_active_model_runner
from openpilot.sunnypilot.sunnylink.utils import sunnylink_need_register, sunnylink_ready, use_sunnylink_uploader
from openpilot.sunnypilot.system.manager.processes import extend_procs

# A process that is alive but has stopped making progress is not caught by
# restart_if_crash. These are the thresholds for the processes that are
# watched. The control chain (the control, selfdrive and planner daemons)
# is never watched: restarting it leaves a gap in the control output.
UI_WATCHDOG_MAX_DT = int(os.getenv("UI_WATCHDOG_MAX_DT", "10"))
CAMERAD_WATCHDOG_MAX_DT = int(os.getenv("CAMERAD_WATCHDOG_MAX_DT", "5"))

WEBCAM = os.getenv("USE_WEBCAM") is not None
LITE = os.getenv("LITE") is not None
# Lets an external launcher own the carrot API/web stack, matching CarrotPilot's
# `enabled=not CARROT_WEB_EXTERNAL` gate on carrot_server.
CARROT_WEB_EXTERNAL = os.getenv("CARROT_WEB_EXTERNAL") == "1"

def driverview(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started or params.get_bool("IsDriverViewEnabled")

def dm_process(started: bool, params: Params, CP: car.CarParams) -> bool:
  # A cabin camera recorded MISSING in the layout cache (spectra.cc probed it,
  # every driver failed at the I2C level, hardware absent) cannot feed
  # dmonitoringmodeld any frames: launching it just crash-loops it and pins
  # dmonitoringd without driverStateV2. Auto-degrade: skip the DM chain until
  # the camera comes back (delete CameraSensorLayout or fix the hardware and
  # clear the cache to re-enable).
  if 'cam2:MISSING' in (params.get("CameraSensorLayout") or ''):
    return False
  return driverview(started, params, CP) and not is_dm_disabled(params)

def notcar(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and CP.notCar

def iscar(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and not CP.notCar

def logging(started: bool, params: Params, CP: car.CarParams) -> bool:
  run = (not CP.notCar) or not params.get_bool("DisableLogging")
  return started and run

def ublox_available() -> bool:
  return os.path.exists('/dev/ttyHS0') and not os.path.exists('/persist/comma/use-quectel-gps')

def ublox(started: bool, params: Params, CP: car.CarParams) -> bool:
  use_ublox = ublox_available()
  if use_ublox != params.get_bool("UbloxAvailable"):
    params.put_bool("UbloxAvailable", use_ublox, block=True)
  return started and use_ublox

# HyundaiExtFlags.CHASSIS_YAW_RATE (opendbc/car/hyundai/values.py), kept in sync
# here so process_config does not import an opendbc brand-specific enum.
CHASSIS_YAW_RATE_EXT_FLAG = 2 ** 20

def chassis_yaw(started: bool, params: Params, CP: car.CarParams) -> bool:
  # Mirror the fingerprint-detected chassis yaw capability (CP.extFlags) into
  # Params so locationd (which only subscribes to carState, not CarParams) can
  # enable the chassis yaw KF observation. Evaluated every manager tick like
  # ublox(); always returns True so the hosting process is unaffected.
  available = bool(int(CP.extFlags) & CHASSIS_YAW_RATE_EXT_FLAG)
  if available != params.get_bool("ChassisYawAvailable"):
    params.put_bool("ChassisYawAvailable", available, block=True)
  return True

# --- Virtual sensord (cars without a physical IMU, e.g. C3XL) -----------------
# TODO(device-verify): the sysfs node name "1-006a" is inferred from the LSM6DS3
# address (lsm6ds3_accel.py:32), not confirmed on a real C3XL. A WHO_AM_I probe
# via SMBus is stronger but its AGNOS behaviour is unverified; sysfs presence is
# the conservative first layer. Detection failure -> assume IMU present -> real
# sensord wins, so a healthy car is never switched to synthetic data.
@lru_cache(maxsize=1)
def imu_present() -> bool:
  if PC:
    return True
  try:
    return os.path.isdir('/sys/bus/i2c/devices/1-006a')
  except Exception:
    return True

def _virtual_sensord_wanted(params: Params) -> bool:
  # Before libparams_c.so is rebuilt, the key is unregistered and get_bool
  # raises UnknownKeyName (common/params.py:155-159). Fall back to off so the
  # manager does not crash on gate evaluation.
  try:
    return params.get_bool("VirtualSensordEnabled")
  except Exception:
    return False

def virtual_sensord(started: bool, params: Params, CP: car.CarParams) -> bool:
  return only_onroad(started, params, CP) and not imu_present() and _virtual_sensord_wanted(params)

def real_sensord(started: bool, params: Params, CP: car.CarParams) -> bool:
  # Strictly complementary to virtual_sensord(): exactly one publishing pair.
  return only_onroad(started, params, CP) and (imu_present() or not _virtual_sensord_wanted(params))

def joystick(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and params.get_bool("JoystickDebugMode")

def not_joystick(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and not params.get_bool("JoystickDebugMode")

def long_maneuver(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and params.get_bool("LongitudinalManeuverMode")

def lat_maneuver(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and params.get_bool("LateralManeuverMode")

def lat_excitation(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and params.get_bool("LateralExcitationMode") and not params.get_bool("LateralManeuverMode")

def not_long_maneuver(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and not params.get_bool("LongitudinalManeuverMode")

def qcomgps(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and not ublox_available()

def beep(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and params.get_bool("SpDevBeep")

def always_run(started: bool, params: Params, CP: car.CarParams) -> bool:
  return True

def builtin_display(started: bool, params: Params, CP: car.CarParams) -> bool:
  return HARDWARE.has_builtin_display()

def only_onroad(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started

def navigation(started: bool, params: Params, CP: car.CarParams) -> bool:
  return started and params.get_bool("NavigationEnabled")

def only_offroad(started: bool, params: Params, CP: car.CarParams) -> bool:
  return not started

def sentry_enabled(started: bool, params: Params, CP: car.CarParams) -> bool:
  # Parked watch daemon (StarPilot sentry_mode concept, scope narrowed by the
  # architecture adjudication). It only runs while the device is parked and
  # the user opted in; with the default off it never starts.
  return not started and params.get_bool("SentryEnabled")

def ai_agent_run(started: bool, params: Params, CP: car.CarParams) -> bool:
  # Built-in AI agent (opencode web, port 5095): parked diagnostics and device
  # ops only. Offroad gate here stops the process on the offroad transition,
  # and the agent's MCP layer independently re-checks IsOffroad on every write
  # tool call (narrowing the teardown window, though check-then-write is not
  # atomic). AgentSuspended is written by the agent's idle watchdog so a clean
  # exit is not immediately respawned.
  return not PC and not started and params.get_bool("AgentEnabled") and not params.get_bool("AgentSuspended")

def livestream(started: bool, params: Params, CP: car.CarParams) -> bool:
  # Remote live streaming runs three extra 1280x720 VENC sessions (narrow/wide/
  # cabin) on the SAME msm_vidc encoder core the dashcam recorder uses, plus
  # aiortc CPU/network load. 2026-11-25 C4 evidence: a sunnylink live stream
  # during a morning commute contributed to a managerd stall -> commIssue
  # alert (selfdrived ignore list has that mitigation). To keep the onroad
  # load off the driving path by default, streaming is gated offroad; users
  # can restore the always-on behavior with LiveStreamOnroadEnabled.
  # manager re-evaluates this every loop, so the stream pauses on ignition-on
  # and resumes automatically once parked.
  if not params.get_bool("IsLiveStreaming") or not started:
    return False
  try:
    return params.get_bool("LiveStreamOnroadEnabled")
  except Exception:
    # Older libparams_c.so built before this key was registered.
    return False

def enable_webrtc(started: bool, params: Params, CP: car.CarParams) -> bool:
  # Cluster HUD and Carrot Vision can consume the road camera concurrently.
  # The web encoder remains idle until a Carrot Vision session requests it.
  return params.get_bool("CarrotVisionEnabled")

def cluster_hud_active(params: Params) -> bool:
  try:
    return params.get_int("ClusterHud") == 1
  except Exception:
    return False

def enable_cluster_hud(started: bool, params: Params, CP: car.CarParams) -> bool:
  # Optional external cluster screen (ported from CarrotPilot's cluster
  # subsystem). Off by default; the sunnypilot onroad overlay stays the
  # primary in-cabin presentation and this process only runs when the user
  # explicitly enables the external display. Matches cp: cluster_autorun
  # handles device checks internally.
  return cluster_hud_active(params)

# Latched EnableRadarTracks decision, shared by the complementary
# radar_tracks_enabled / radar_tracks_disabled gates. Re-read only while the
# car is offroad (or on manager boot, before the first started pass): an
# onroad write - server API, settings UI, adb, anything - must NOT re-evaluate
# these gates mid-drive, because the manager would swap radard for
# radard_dpath+radarcan (or back) on its next loop and the replacement's
# python startup blows straight through radarState's 0.5 s alive window,
# raising a spurious commIssue disengage. Latching makes every write path
# lazy: it lands on the next offroad period, by construction, regardless of
# which of the many write surfaces was used.
_RADAR_TRACKS_LATCH: bool | None = None


def _radar_tracks_latched(started: bool, params: Params) -> bool:
  global _RADAR_TRACKS_LATCH
  if not started or _RADAR_TRACKS_LATCH is None:
    _RADAR_TRACKS_LATCH = params.get_bool("EnableRadarTracks")
  return _RADAR_TRACKS_LATCH


def radar_tracks_enabled(started: bool, params: Params, CP: car.CarParams) -> bool:
  """Carrot radar stack: radarcan (CAN -> liveTracks) and the dPath radard.

  Off by default - upstream radard/card keep publishing radarTracks, so the
  stock path is untouched unless EnableRadarTracks is on. The decision is
  latched while started (see _radar_tracks_latched): an onroad write takes
  effect on the next offroad period, never mid-drive.
  """
  # Evaluate the latch unconditionally: `started and _radar_tracks_latched(...)`
  # would short-circuit while offroad and never refresh the latch, so an onroad
  # write would stay frozen until a manager restart instead of the next offroad.
  latched = _radar_tracks_latched(started, params)
  return started and latched

def radar_tracks_disabled(started: bool, params: Params, CP: car.CarParams) -> bool:
  # Complementary gate of radar_tracks_enabled; both MUST consult the same
  # latch so the swap is decided once per offroad period, not per gate.
  latched = _radar_tracks_latched(started, params)
  return started and not latched

def signal_color_observer(started: bool, params: Params, CP: car.CarParams) -> bool:
  """Signal-light observation trial; opt-in through a local artifact install."""
  from openpilot.selfdrive.modeld.signal_color_shadow import requested
  return started and requested()


def signal_yolo_observer(started: bool, params: Params, CP: car.CarParams) -> bool:
  """YOLO traffic-light detector observer; opt-in through a local artifact install.

  This is a second, independent observation producer. It never writes the
  transport the classical observer uses, so the two cannot fight over the same
  file, and it holds no control permission at all.
  """
  from openpilot.selfdrive.modeld.signal_yolo_shadow import requested
  return started and requested()

def onroad_preview(started: bool, params: Params, CP: car.CarParams) -> bool:
  return params.get_bool("IsOnroadPreview")

def onroad_preview_shim(started: bool, params: Params, CP: car.CarParams) -> bool:
  """The parked preview's missing onroad signals (sunnypilot/onroad_preview_shim.py).

  Offroad only. Once the device is started, card publishes the real carState,
  selfdrived/controlsd the real carControl and carControlSP, and calibrationd the
  real calibration: a second publisher of any of them would be a lie on the bus.
  """
  return params.get_bool("IsOnroadPreview") and not started

def use_github_runner(started, params, CP: car.CarParams) -> bool:
  # Restored 2026-10-23: round-23 re-ordering dropped this definition while the
  # call site near the bottom of the file survived, so a fresh compile raised
  # NameError at import and the manager never started (dead boot screen).
  # Semantics are the pre-merge fork version verbatim.
  return not PC and params.get_bool("EnableGithubRunner") and (
    not params.get_bool("NetworkMetered") and not params.get_bool("GithubRunnerSufficientVoltage"))

def use_copyparty(started, params, CP: car.CarParams) -> bool:
  return bool(params.get_bool("EnableCopyparty"))

def speed_limit_vision_enabled(started: bool, params: Params, CP: car.CarParams) -> bool:
  """Vision speed-limit daemon: opt-in through SpeedLimitVisionEnabled (default off).

  Only runs onroad (offroad the daemon idles by itself) and never in dashcam
  mode (passive car params), mirroring the StarPilot run_speed_limit_vision gate.
  """
  return started and params.get_bool("SpeedLimitVisionEnabled") and not CP.passive

def bluetooth_audio_enabled(started: bool, params: Params, CP: car.CarParams) -> bool:
  """Bluetooth audio manager (bluetooth_managerd, ported from StarPilot): opt-in
  through BluetoothAudioEnabled (default off, params_keys.h), which is also the
  daemon's own power switch (StarPilot's BluetoothEnabled is reserved for
  sunnypilot's image radio contract here).

  AGNOS 21 ships bluez/D-Bus and the bluez-alsa plugin, and this fork's image
  provides StarPilot's /usr/comma/bluetooth-radio helper as the runit service
  `bluetooth-radio` (shared with the Carrot HID remote and the BLE phone link).
  The image attaches the radio while /data/params/d/BluetoothEnabled is 1; the
  daemon only raises it through `sv up bluetooth-radio`.
  """
  return params.get_bool("BluetoothAudioEnabled")

def sunnylink_ready_shim(started, params, CP: car.CarParams) -> bool:
  """Shim for sunnylink_ready to match the process manager signature."""
  return sunnylink_ready(params)

def sunnylink_need_register_shim(started, params, CP: car.CarParams) -> bool:
  """Shim for sunnylink_need_register to match the process manager signature."""
  return sunnylink_need_register(params)

def use_sunnylink_uploader_shim(started, params, CP: car.CarParams) -> bool:
  """Shim for use_sunnylink_uploader to match the process manager signature."""
  return use_sunnylink_uploader(params)

def is_tinygrad_model(started, params, CP: car.CarParams) -> bool:
  """Check if the active model runner is tinygrad."""
  return bool(get_active_model_runner(params, not started) == custom.ModelManagerSP.Runner.tinygrad)

def is_stock_model(started, params, CP: car.CarParams) -> bool:
  """Check if the active model runner is stock."""
  return bool(get_active_model_runner(params, not started) == custom.ModelManagerSP.Runner.stock)

def imu_calibration_enabled(started: bool, params: Params, CP: car.CarParams) -> bool:
  return params.get_bool("ImuCalibrationEnabled")

def imu_calibration_disabled(started: bool, params: Params, CP: car.CarParams) -> bool:
  return not params.get_bool("ImuCalibrationEnabled")

def carrot_enabled(started: bool, params: Params, CP: car.CarParams) -> bool:
  # run even offroad: web panel (8088) / UDP / FTP must work while parked;
  # carrot_man gates its own behaviour with the IsOnroad param
  return params.get_bool("CarrotEnabled")

def enable_xiaoge_data(started: bool, params: Params, CP: car.CarParams) -> bool:
  # Keep the current CarrotEnabled gating (ShareData stays opt-in elsewhere);
  # the manager additionally holds xiaoge_data until the onroad startup gate
  # in manager.py (XiaogeStartupGate) reports a healthy onroad session.
  return started and params.get_bool("CarrotEnabled")

def carrot_recovery_enabled(started: bool, params: Params, CP: car.CarParams) -> bool:
  # The 6999 support terminal is an unauthenticated remote shell (plus git-recovery
  # actions), so it is opt-in and off by default. CarrotPilot runs it always; this fork
  # does not. See openpilot/sunnypilot/carrot/recovery/server.py.
  return params.get_bool("CarrotRecoveryEnabled")

def mapd_ready(started: bool, params: Params, CP: car.CarParams) -> bool:
  return bool(os.path.exists(Paths.mapd_root()))

def bluetooth_ready(started: bool, params: Params, CP: car.CarParams) -> bool:
  if not params.get_bool("BluetoothAllowed"):
    # Upstream runs the daemon once more after Bluetooth is turned off so it
    # can clear BluetoothEnabled and release the adapter. The fork keeps that
    # param at 1 from boot for the shared Carrot HID radio, so the shared BLE
    # manager never writes it and there is nothing to release here.
    return False
  # bluetooth_manager moves on in this order, writing the next one before it clears the last: read them in the same order
  return (params.get("SunnylinkLocalConnectPhoneRequest") is not None or
          (params.get("SunnylinkLocalConnectPhoneWindow") or {}).get("state", "closed") != "closed" or
          bool(params.get("SunnylinkLocalBleGrants")))

def uploader_ready(started: bool, params: Params, CP: car.CarParams) -> bool:
  if not params.get_bool("OnroadUploads"):
    return only_offroad(started, params, CP)

  return always_run(started, params, CP)

def or_(*fns):
  return lambda *args: any(fn(*args) for fn in fns)

def and_(*fns):
  return lambda *args: all(fn(*args) for fn in fns)

class RestartingPythonProcess(PythonProcess):
  """A PythonProcess that manager starts again after it dies: start() leaves
  a proc that has exited in place for good. For jetlinkd, which holds the USB
  gadget for as long as the link is on; jetlink's owner adopts what a dead
  one left and holds a crash loop back itself.

  One that dies within QUICK_DEATH of its start never got that far (an
  import error, a raise before the owner's loop, a second owner stepping
  aside for a live one), so the next start waits BACKOFF, doubling to
  BACKOFF_MAX, rather than forking manager twice a second for a whole drive.
  One that ran longer is started again on the next loop."""
  QUICK_DEATH = 10.0
  BACKOFF = 10.0
  BACKOFF_MAX = 300.0

  def __init__(self, *args, **kwargs):
    super().__init__(*args, **kwargs)
    self.started_at = 0.0
    self.backoff = 0.0
    self.next_start = 0.0

  def now(self) -> float:
    return time.monotonic()

  def start(self) -> None:
    now = self.now()
    if self.proc is not None and self.proc.exitcode is not None:
      if now - self.started_at < self.QUICK_DEATH:
        self.backoff = min(self.BACKOFF_MAX, 2 * self.backoff or self.BACKOFF)
        self.next_start = now + self.backoff
        cloudlog.warning(f"{self.name} died {now - self.started_at:.1f} s after it started, starting it again in {self.backoff:.0f} s")
      else:
        self.backoff = 0.0
      self.stop()  # reaps it, logs the exit code and clears proc
    if self.proc is None:
      if now < self.next_start:
        return
      self.started_at = now
    super().start()

class AudioProcess(RestartingPythonProcess):
  """micd and soundd: started once the sound card exists, which a slow boot can
  register 30 s after manager wants them, longer than their stream retry waits.
  Until then, and through a restart's backoff, they report shouldBeRunning with
  nothing running, so processNotRunning keeps openpilot from engaging silently."""
  def __init__(self, *args, **kwargs):
    super().__init__(*args, **kwargs)
    self.wanted = False

  @staticmethod
  def sound_card_present() -> bool:
    return PC or bool(glob.glob("/dev/snd/pcmC*"))

  def start(self) -> None:
    if self.proc is None and not self.sound_card_present():
      self.wanted = True
      return
    super().start()  # its reap of a dead proc goes through stop()
    self.wanted = True

  def stop(self, *args, **kwargs):
    self.wanted = False
    return super().stop(*args, **kwargs)

  def get_process_state_msg(self):
    state = super().get_process_state_msg()
    if self.wanted and self.proc is None:
      state.name = self.name
      state.shouldBeRunning = True
    return state

procs = [
  DaemonProcess("manage_athenad", "openpilot.system.athena.manage_athenad", "AthenadPid", always_run),

  NativeProcess("loggerd", "openpilot/system/loggerd", ["./loggerd"], logging),
  NativeProcess("encoderd", "openpilot/system/loggerd", ["./encoderd"], only_onroad),
  NativeProcess("stream_encoderd", "openpilot/system/loggerd", ["./encoderd", "--stream"], or_(livestream, notcar)),
  # Carrot Vision WebRTC (port 5001, the /stream proxy target on 7000). Runs
  # alongside the generic daemon (below, under debug procs), which keeps its
  # own livestream lifecycle.
  PythonProcess("carrot_webrtcd", "openpilot.system.webrtc.carrot_webrtcd", and_(iscar, enable_webrtc)),
  # Carrot Vision: road-only encoder + WebRTC for the 7000 panel. The encoder
  # stays idle until a viewer session opens (CarrotVisionActive).
  NativeProcess("carrot_vision_encoderd", "openpilot/system/loggerd", ["./encoderd", "--carrot-vision-road"], and_(iscar, enable_webrtc)),
  PythonProcess("logmessaged", "openpilot.system.logmessaged", always_run),
  # Freeze the scene when a fault alert fires. Alerts such as
  # locationdTemporaryError clear on their own inside a few seconds -- faster than
  # anyone can attach a laptop -- so the daemon writes a small JSON snapshot
  # (event, flags, swaglog tail, process table, route/segment) the moment one
  # appears, and a second one when it goes away. Purely read-only.
  # always_run: these faults also happen while parked with the engine off.
  PythonProcess("diag_watchd", "openpilot.system.diag_watchd", always_run,
                enabled=platform.system() != "Darwin"),

  NativeProcess("camerad", "openpilot/system/camerad", ["./camerad"], or_(driverview, livestream, onroad_preview), enabled=not WEBCAM,
                watchdog_max_dt=CAMERAD_WATCHDOG_MAX_DT),
  PythonProcess("webcamerad", "openpilot.system.camerad.webcam.camerad", driverview, enabled=WEBCAM),
  PythonProcess("proclogd", "openpilot.system.proclogd", only_onroad, enabled=platform.system() != "Darwin"),
  PythonProcess("journald", "openpilot.system.journald", only_onroad, platform.system() != "Darwin"),
  AudioProcess("micd", "openpilot.system.micd", iscar, enabled=not LITE),
  PythonProcess("timed", "openpilot.system.timed", always_run, enabled=not PC),

  PythonProcess("modeld", "openpilot.selfdrive.modeld.modeld", and_(or_(only_onroad, onroad_preview), is_stock_model)),
  # The parked preview's stand-in for card, selfdrived and calibrationd, so the
  # driving view draws and jetlink may swap in: see sunnypilot/onroad_preview_shim.py.
  # It publishes no control and writes no parameter, and is stopped the moment the
  # device is started and the real publishers take over.
  PythonProcess("preview_shimd", "openpilot.sunnypilot.onroad_preview_shim", onroad_preview_shim),
  # Signal-light colour observation (camera comparison only, never control).
  PythonProcess("signalcolord", "openpilot.selfdrive.modeld.signal_color_shadow", signal_color_observer, restart_if_crash=True),
  # YOLO traffic-light detector observer (camera comparison only, never control).
  PythonProcess("signalyolod", "openpilot.selfdrive.modeld.signal_yolo_shadow", signal_yolo_observer, restart_if_crash=True),
  PythonProcess("dmonitoringmodeld", "openpilot.selfdrive.modeld.dmonitoringmodeld", dm_process, enabled=(WEBCAM or not PC) and not LITE),
  PythonProcess("navd", "openpilot.selfdrive.navigation.navd", navigation),
  PythonProcess("mapsd", "openpilot.selfdrive.navigation.mapsd", navigation),

  # Real and virtual sensord are strictly complementary gates: exactly one of
  # them publishes accelerometer/gyroscope at any time. Virtual is default-off.
  PythonProcess("sensord", "openpilot.system.sensord.sensord", real_sensord, enabled=not PC),
  PythonProcess("virtualsensord", "openpilot.system.sensord.virtual_sensord", virtual_sensord, enabled=not PC),
  # Parked watch (StarPilot sentry_mode, narrowed scope): offroad only and
  # gated on SentryEnabled (default off => the process never starts).
  PythonProcess("sentryd", "openpilot.sunnypilot.sentry.sentryd", sentry_enabled, enabled=not PC),
  PythonProcess("ui", "openpilot.selfdrive.ui.ui", and_(always_run, builtin_display), restart_if_crash=True,
                watchdog_max_dt=UI_WATCHDOG_MAX_DT),
  AudioProcess("soundd", "openpilot.selfdrive.ui.soundd", driverview, enabled=not LITE),
  PythonProcess("feedbackd", "openpilot.selfdrive.ui.feedback.feedbackd", only_onroad, enabled=not LITE),
  PythonProcess("beepd", "openpilot.sunnypilot.selfdrive.ui.beepd", beep, enabled=LITE),
  # External GPIO42 beeper (self-gated on ExternalBeepEnabled; idle no-op when off).
  # Named "external_beepd" because the LITE UI beeper above already owns "beepd".
  PythonProcess("external_beepd", "openpilot.selfdrive.selfdrived.beep", always_run),
  PythonProcess("locationd", "openpilot.selfdrive.locationd.locationd", only_onroad),
  NativeProcess("_pandad", "openpilot/selfdrive/pandad", ["./pandad"], always_run, enabled=False),
  PythonProcess("calibrationd", "openpilot.selfdrive.locationd.calibrationd", and_(only_onroad, imu_calibration_disabled)),
  PythonProcess("imu_calibrationd", "openpilot.selfdrive.locationd.imu_calibrationd", and_(only_onroad, imu_calibration_enabled)),
  PythonProcess("torqued", "openpilot.selfdrive.locationd.torqued", only_onroad),
  PythonProcess("controlsd", "openpilot.selfdrive.controls.controlsd", and_(not_joystick, iscar)),
  PythonProcess("joystickd", "openpilot.tools.joystick.joystickd", or_(joystick, notcar)),
  PythonProcess("selfdrived", "openpilot.selfdrive.selfdrived.selfdrived", only_onroad),
  PythonProcess("card", "openpilot.selfdrive.car.card", only_onroad),
  PythonProcess("deleter", "openpilot.system.loggerd.deleter", always_run),
  PythonProcess("dmonitoringd", "openpilot.selfdrive.monitoring.dmonitoringd", dm_process, enabled=(WEBCAM or not PC) and not LITE),
  # Restart GPS without forking the running manager's IPC state.
  PythonProcess("qcomgpsd", "openpilot.system.qcomgpsd.qcomgpsd", qcomgps, enabled=COMMA_HARDWARE, spawn=True),
  PythonProcess("pandad", "openpilot.selfdrive.pandad.pandad", always_run),
  PythonProcess("paramsd", "openpilot.selfdrive.locationd.paramsd", only_onroad),
  PythonProcess("lagd", "openpilot.selfdrive.locationd.lagd", only_onroad),
  # FLM analysis daemon (F3): resident worker that watches the
  # FLMAnalysisRequested param and re-runs flm_workspace analysis on a slow
  # offroad cadence. Registered like StarPilot's steerlearnerd
  # (StarPilot process_config.py:217, restart_on_exit=True); the sp equivalent
  # is restart_if_crash=True (manager restarts a dead proc on its next loop,
  # process.py:284). The loop itself is exception-guarded so a bad analysis
  # cycle never kills the daemon or the manager.
  PythonProcess("flmanalysisd", "openpilot.selfdrive.controls.lib.flmanalysisd", always_run, restart_if_crash=True),
  PythonProcess("ubloxd", "openpilot.system.ubloxd.ubloxd", ublox, enabled=COMMA_HARDWARE),
  PythonProcess("pigeond", "openpilot.system.ubloxd.pigeond", ublox, enabled=COMMA_HARDWARE),
  PythonProcess("plannerd", "openpilot.selfdrive.controls.plannerd", not_long_maneuver),
  PythonProcess("maneuversd", "openpilot.tools.longitudinal_maneuvers.maneuversd", long_maneuver),
  PythonProcess("lateral_maneuversd", "openpilot.tools.lateral_maneuvers.lateral_maneuversd", lat_maneuver),
  # EnableRadarTracks swaps in CarrotPilot's CAN-driven radar stack: radarcan
  # publishes liveTracks from raw CAN, radard_dpath selects leads from them.
  PythonProcess("radard", "openpilot.selfdrive.controls.radard", radar_tracks_disabled),
  PythonProcess("radard_dpath", "openpilot.sunnypilot.carrot.radar.radard_dpath", radar_tracks_enabled),
  PythonProcess("radarcan", "openpilot.sunnypilot.carrot.radar.radarcan", radar_tracks_enabled),
  PythonProcess("lateral_excitationd", "openpilot.tools.lateral_excitation.lateral_excitationd", lat_excitation),
  PythonProcess("hardwared", "openpilot.system.hardware.hardwared", always_run),
  PythonProcess("modem", "openpilot.common.hardware.comma.modem", always_run, enabled=COMMA_HARDWARE and not LITE),
  PythonProcess("tombstoned", "openpilot.system.tombstoned", always_run, enabled=not PC),
  PythonProcess("updated", "openpilot.system.updated.updated", only_offroad, enabled=not PC),
  PythonProcess("uploader", "openpilot.system.loggerd.uploader", uploader_ready),
  PythonProcess("statsd", "openpilot.sunnypilot.system.statsd", always_run),

  # debug procs
  PythonProcess("webrtcd", "openpilot.system.webrtc.webrtcd", or_(livestream, notcar)),
  PythonProcess("joystick", "openpilot.tools.joystick.joystick_control", and_(joystick, iscar)),

  # sunnylink <3
  DaemonProcess("manage_sunnylinkd", "openpilot.sunnypilot.sunnylink.athena.manage_sunnylinkd", "SunnylinkdPid", always_run),
  PythonProcess("sunnylink_registration_manager", "openpilot.sunnypilot.sunnylink.registration_manager", sunnylink_need_register_shim),
  PythonProcess("statsd_sp", "openpilot.sunnypilot.sunnylink.statsd", and_(always_run, sunnylink_ready_shim)),
]

# sunnypilot
procs += [
  # Models
  PythonProcess("models_manager", "openpilot.sunnypilot.models.manager", only_offroad),
  # always_run: jetlinkd holds the USB gadget open for as long as the link is
  # enabled, onroad included. A gadget whose owner exits leaves the bus, and
  # that is the unplug at every ignition edge this arrangement removes
  RestartingPythonProcess(jetlink_adapter.OWNER, jetlink_adapter.__name__, and_(always_run, jetlink_adapter.should_run)),
  NativeProcess("modeld_tinygrad", "openpilot/sunnypilot/modeld_v2", ["./modeld"], and_(or_(only_onroad, onroad_preview), is_tinygrad_model)),
  PythonProcess("epsflashd", "openpilot.sunnypilot.system.eps_flash.epsflashd", only_offroad, enabled=not PC),
  # after modeld_tinygrad: warmup spawns a child that loads a model, and both want the tinygrad device
  PythonProcess("modeld_warmup", "openpilot.sunnypilot.modeld_v2.warmup", only_offroad),

  # Backup
  PythonProcess("backup_manager", "openpilot.sunnypilot.sunnylink.backups.manager", and_(only_offroad, sunnylink_ready_shim)),

  # mapd
  NativeProcess("mapd", Paths.mapd_root(), ["bash", "-c", f"{MAPD_PATH} > /dev/null 2>&1"], mapd_ready),
  PythonProcess("mapd_manager", "openpilot.sunnypilot.mapd.mapd_manager", chassis_yaw),

  # Carrot
  # amapNaviSP and AmapMapData (Web API) removed: carrot_man now only produces
  # carrotManSP / navInstructionCarrotSP. OSM remains the map-data provider.
  #
  # always_run, NOT carrot_enabled: carrot_man is the UDP 7705 discovery
  # advertiser and the 7706 listener on this fork, and the phone app must find
  # the unit on 7705 before it can enable anything. CarrotEnabled defaults to
  # "0", so gating the process on it made every default device invisible to the
  # app ("7705 未激活"). CarrotPilot runs every carrot_* process with
  # always_run for the same reason; carrot_man still gates its own rich navi /
  # publish / web work on CarrotEnabled inside tick(), so only the listener and
  # the beacon stay live on a device with the feature switched off.
  #
  # restart_if_crash=True for both: they are the discovery + navi backbone.
  # Without it a crash leaves the unit unfindable until a manual reboot; the
  # manager must auto-relaunch them (mirrors CarrotPilot).
  #
  # carrot_navi (TCP 7714 v2) is always_run exactly like CarrotPilot: it owns
  # 7714 for the lifetime of the unit and only speaks when the app connects.
  # Whether the data it produces reaches the driving stack is a *behaviour*
  # switch (`CarrotNaviV2Enabled`, read by card.py), not a process gate - a
  # gated process cannot come up on demand, because the manager only re-evaluates
  # its gates on its own cycle, so the link would stay dead until a manager pass.
  # spawn: like qcomgpsd, a crash restart must not inherit the manager's IPC
  # state; the web panel / UDP discovery would otherwise revive stale sockets.
  PythonProcess("carrot_man", "openpilot.sunnypilot.carrot.carrot_man", always_run, restart_if_crash=True, spawn=True),
  PythonProcess("carrot_cluster", "openpilot.sunnypilot.carrot.cluster_autorun", enable_cluster_hud, restart_if_crash=True),
  PythonProcess("carrot_navi", "openpilot.sunnypilot.carrot.carrot_navi", always_run, restart_if_crash=True),
  # CarrotPilot-compatible API server on port 7000: the parameter REST API plus, as they
  # are ported, the /ws raw and camera streams. The companion app (navipilot / CP 搭子)
  # treats 7000 as its main channel, so without it the app reports "设备未连接" and its
  # conditional-experiment mode cannot switch. always_run like CarrotPilot's; the gate only
  # exists so an external launcher can take the stack over.
  # restart_if_crash: the app's main channel must come back on its own. Without it the
  # manager leaves the port dead until the next ignition cycle, which the app reports as
  # "设备未连接" with nothing on the device to explain why.
  PythonProcess("carrot_server", "openpilot.sunnypilot.carrot.carrot_server", always_run,
                enabled=not CARROT_WEB_EXTERNAL, restart_if_crash=True),

  # CWeb push reporter (cp parity): keeps a Carrot Web Push endpoint informed of
  # {deviceId, ip, port} so the device web UI (7000) stays reachable remotely.
  # Idles at a low poll rate until a URL is supplied via CWEB_PUSH_REPORT_URL env
  # or the CwebPushReportUrl param - no baked-in third-party endpoint (privacy).
  PythonProcess("cweb_push", "openpilot.sunnypilot.carrot.cweb_push", always_run, enabled=not PC),

  # Support terminal on 6999 (CarrotPilot's recovery/server.py): a standalone, stdlib-only
  # shell that keeps working when the rest of the web stack is broken. Gated on
  # CarrotRecoveryEnabled (default "0") because it is an unauthenticated shell reachable
  # from the car network - see the module docstring before turning it on.
  PythonProcess("carrot_recovery", "openpilot.sunnypilot.carrot.recovery.server",
                carrot_recovery_enabled, restart_if_crash=True),

  # Built-in AI agent: opencode web UI on 5095 (see openpilot/sunnypilot/agent/).
  # restart_if_crash: the web UI must come back on its own; a clean idle exit
  # (AgentSuspended) makes the gate false instead, so no respawn loop.
  PythonProcess("ai_agent", "openpilot.sunnypilot.agent.agent_process",
                ai_agent_run, restart_if_crash=True),

  # Xiaoge ONNX BSD/Lane detection
  # Reads VisionIPC camera buffers, runs ONNX inference, publishes to customReservedRawData0.
  # card.py merges results into carState (blindspot) and carStateSP (lane lines).
  # restart_if_crash=True: xiaoge_data can crash on startup if cameras are temporarily
  # unavailable (e.g. camera stream not yet stable when entering the car). Without this
  # flag the manager waits for the next ensure_running cycle before restarting, causing a
  # spurious "进程未运行" alert to appear briefly.
  PythonProcess("xiaoge_data", "openpilot.sunnypilot.carrot.xiaoge_data", enable_xiaoge_data, restart_if_crash=True),

  # Bluetooth HID remote daemon
  # Reads evdev input events from paired Bluetooth HID remotes (e.g. Yiser J6).
  # Publishes cruise/lane commands to /dev/shm/carrot-bluetooth/{cruise,lane}.json.
  # CommandReader in cruise.py / desire_helper.py consumes these commands.
  #
  # always_run + enabled=COMMA_HARDWARE mirrors CarrotPilot's
  # `always_run, enabled=TICI`: Bluetooth HID remotes only exist on comma
  # hardware (AGNOS exposes the evdev nodes), and the old gate on CarrotEnabled
  # meant a unit with the master switch off could not pair its remote. This fork
  # has no `TICI` symbol - `COMMA_HARDWARE` (AGNOS present) is its equivalent.
  PythonProcess("carrot_bluetooth", "openpilot.sunnypilot.carrot.bluetooth.daemon", always_run, enabled=COMMA_HARDWARE, restart_if_crash=True),

  # Generic external-input daemon (wheel controls): reads /dev/input/event* directly
  # (stdlib only, no evdev package) for USB/Bluetooth HID devices and maps buttons onto
  # favorite slots / the personality cycle / the existing cruise command channel.
  # Opt-in at the config layer ("enabled" in wheel_controls.json), so the process itself
  # is always_run like carrot_bluetooth; a device mapped here must not also be mapped in
  # carrot_bluetooth (both daemons receive every event of a node).
  PythonProcess("wheel_controlsd", "openpilot.sunnypilot.system.wheel_controls.wheel_controlsd",
                always_run, enabled=COMMA_HARDWARE, restart_if_crash=True),

  # locationd
  NativeProcess("locationd_llk", "openpilot/sunnypilot/selfdrive/locationd", ["./locationd"], only_onroad),

  # Vision speed-limit recognition daemon (detector + value classifier + reject
  # classifier ONNX pipeline). Off by default; opt-in through SpeedLimitVisionEnabled.
  # The process renices itself to 19 and throttles on CPU/memory pressure.
  PythonProcess("speed_limit_vision", "openpilot.sunnypilot.system.speed_limit_vision", speed_limit_vision_enabled),

  # Bluetooth audio device manager (bluetooth_managerd), ported from StarPilot's
  # starpilot/system/bluetooth (bluez D-Bus + bluez-alsa A2DP output). Opt-in through
  # BluetoothAudioEnabled (default off). See the note on the gate function above:
  # AGNOS 21 ships bluez + D-Bus and the fork's image provides the shared runit
  # radio service `bluetooth-radio`. Distinct from carrot_bluetooth (HID remotes
  # via evdev) - that one stays always_run.
  PythonProcess("bluetooth_managerd", "openpilot.sunnypilot.system.bluetooth.daemon", bluetooth_audio_enabled),

  # Sunnypilot BLE phone connection (upstream: system/ble/bluetooth_manager). Only runs while a
  # Connect phone window is open or phones are granted; adapted to the AGNOS radio the fork packages.
  PythonProcess("bluetooth_manager", "openpilot.sunnypilot.system.ble.bluetooth_manager", bluetooth_ready, enabled=not PC),
]
procs = extend_procs(procs)

if os.path.exists("./github_runner.sh"):
  procs += [NativeProcess("github_runner_start", "openpilot/system/manager",
                          ["./github_runner.sh", "start"], and_(only_offroad, use_github_runner), sigkill=False)]

if os.path.exists("../../sunnypilot/sunnylink/uploader.py"):
  # restart_if_crash=True: PythonProcess defaults to False -> if this process ever exits it never
  # comes back until the manager itself is restarted (seen 2026-09-20: killed uploader stayed down).
  procs += [PythonProcess("sunnylink_uploader", "openpilot.sunnypilot.sunnylink.uploader",
                          use_sunnylink_uploader_shim, restart_if_crash=True)]

if os.path.exists("../../third_party/copyparty/copyparty-sfx.py"):
  sunnypilot_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
  copyparty_args = [f"-v{Paths.crash_log_root()}:/swaglogs:r"]
  copyparty_args += [f"-v{Paths.log_root()}:/routes:r"]
  copyparty_args += [f"-v{Paths.model_root()}:/models:rw"]
  copyparty_args += [f"-v{sunnypilot_root}:/sunnypilot:rw"]
  copyparty_args += ["-p8080"]
  copyparty_args += ["-z"]
  copyparty_args += ["-q"]
  procs += [NativeProcess("copyparty-sfx", "openpilot/third_party/copyparty", ["./copyparty-sfx.py", *copyparty_args], and_(only_offroad, use_copyparty))]

# sunnyconf — schema-driven config daemon (HTTP + mDNS over WiFi, vendored at openpilot/sunnyconf).
# Runs onroad AND offroad so settings stay reachable on a parked car. Registered only when the
# vendored tree is present, so a stripped/partial checkout never crash-loops the manager.
if os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "sunnyconf", "daemon", "main.py")):
  procs += [PythonProcess("sunnyconf", "openpilot.sunnyconf.daemon.main", always_run, restart_if_crash=True)]

managed_processes = {p.name: p for p in procs}
