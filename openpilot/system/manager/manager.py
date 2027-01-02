#!/usr/bin/env python3
import datetime
import os
import signal
import sys
import time
import traceback

import openpilot.cereal.messaging as messaging
from openpilot.common.utils import atomic_write
from openpilot.sunnypilot.common.ignition import get_ignition_state
from openpilot.common.params import Params, ParamKeyFlag
from openpilot.common.text_window import TextWindow
from openpilot.common.hardware import HARDWARE, PC, COMMA_HARDWARE
from openpilot.system.manager.helpers import unblock_stdout, save_bootlog
from openpilot.system.manager.process import ensure_running
from openpilot.system.manager.process_config import managed_processes
from openpilot.system.athena.registration import register, UNREGISTERED_DONGLE_ID
from openpilot.common.swaglog import cloudlog, add_file_handler
from openpilot.common.version import get_build_metadata
from openpilot.common.hardware.hw import Paths

from openpilot.sunnypilot.selfdrive.car.stock_ecu_handback import StockEcuHandBackGate
from openpilot.sunnypilot.system.params_migration import run_migration
from openpilot.sunnypilot.system.params_migration_zp import run_migration_zp
from openpilot.common.basedir import BASEDIR
from openpilot.system.manager.update_status import UpdateStatus
from openpilot.system.manager.xiaoge_startup import XiaogeStartupGate
from openpilot.system.manager.camera_config import configure_wide_camera


def _mirror_onroad(params: Params, onroad: bool) -> None:
  """Keep IsOnroad in step with IsOffroad; a store without the key is not fatal.

  Both halves of the road state have to be written together: mode_state refuses a mode
  change on a half-known state, and nothing else wrote IsOnroad, so once the car was moving
  a companion app or the web panel could never change Experimental Mode. params_keys.h is
  compiled into libparams_c.so, so a device whose library predates the key raises
  UnknownKeyName here -- the supervisor must never die for a mirror.
  """
  try:
    params.put_bool("IsOnroad", onroad, block=True)
  except Exception:
    pass


def manager_init() -> None:
  save_bootlog()

  build_metadata = get_build_metadata()

  params = Params()
  # Latch the wide-camera setting before camerad starts (cp parity): flipping
  # UseWideCamera mid-session must not race the native camera configuration.
  configure_wide_camera(params)
  params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)
  params.clear_all(ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION)
  params.clear_all(ParamKeyFlag.CLEAR_ON_OFFROAD_TRANSITION)
  params.clear_all(ParamKeyFlag.CLEAR_ON_IGNITION_ON)
  # if build_metadata.release_channel:
  #   params.clear_all(ParamKeyFlag.DEVELOPMENT_ONLY)

  # device boot mode
  if params.get("DeviceBootMode") == 1:  # start in Always Offroad mode
    # the preference; hardwared applies it on its first loop, before it can go onroad
    params.put_bool("OffroadModeRequested", True, block=True)

  # quick boot
  if params.get_bool("QuickBootToggle") and not PC:
    prebuilt_path = "/data/openpilot/prebuilt"
    if not os.path.exists(prebuilt_path):
      open(prebuilt_path, 'x').close()

  if params.get_bool("RecordFrontLock"):
    params.put_bool("RecordFront", True, block=True)

  # RecordingMode 0 (disable all): there is nothing to upload, so keep the
  # onroad-uploads switch off no matter how it was toggled externally.
  # default=2 matters: get_int falls back to 0, not to params_keys.h's "2", so a
  # bare get_int on a key that has not been written yet (first boot after this
  # param landed) reads as "disable all" and would switch OnroadUploads off for
  # a user who never asked for it.
  if params.get_int("RecordingMode", default=2) == 0 and params.get_bool("OnroadUploads"):
    params.put_bool("OnroadUploads", False, block=True)

  if not PC:
    run_migration(params)
    run_migration_zp(params)

  if params.get_bool("AlwaysOnDMLock"):
    params.put_bool("AlwaysOnDM", True, block=True)
  # First install (param never written): default always-on DM on so the
  # onboarding training guide's driver-monitoring calibration sees a live
  # monitor and the device starts monitored from day one. Units without a
  # driver camera flip DisableDM during boot (dmonitoringmodeld cabin-stream
  # timeout), which stops both DM processes and disables monitoring anyway.
  # Never overrides a user's own off choice: once the param exists we leave it.
  if params.get("AlwaysOnDM") is None and not params.get_bool("DisableDM"):
    params.put_bool("AlwaysOnDM", True, block=True)
  if COMMA_HARDWARE:
    # Headless / no-touch / no-cabin-camera devices cannot complete the
    # interactive onboarding guide or run driver monitoring. Apply the
    # hardware-driven bypasses before defaults and process startup so
    # startup_blockers clears and DM-dependent alerts stay off.
    try:
      from openpilot.common.hardware.comma.auto_bypass import apply_auto_bypass
      if bypassed := apply_auto_bypass(params):
        cloudlog.info(f"auto_bypass: applied {bypassed}")
    except Exception:
      cloudlog.exception("auto_bypass: failed to apply hardware bypasses")

    headless_override = os.getenv("OPENPILOT_HEADLESS", "").strip().lower()
    if headless_override in ("1", "true", "yes"):
      try:
        from openpilot.common.hardware.comma.hardware import invalidate_display_probe_cache
        invalidate_display_probe_cache()
      except Exception:
        pass
    if headless_override in ("0", "false", "no"):
      try:
        from openpilot.common.hardware.comma.hardware import probe_builtin_display
        if not probe_builtin_display():
          cloudlog.warning(
            "OPENPILOT_HEADLESS=0 but no builtin panel detected — native ui may fail; use WebUI or unset override"
          )
      except Exception:
        pass
    if HARDWARE.has_builtin_display():
      cloudlog.info("Display detected — native ui enabled")
    else:
      cloudlog.warning("Headless mode — no builtin display; native ui disabled (use WebUI)")
      if params.get_bool("IsDriverViewEnabled"):
        params.put_bool("IsDriverViewEnabled", False, block=True)
        cloudlog.warning("Headless mode: cleared IsDriverViewEnabled (blocks onroad)")

  # set unset params to their default value
  for k in params.all_keys():
    default_value = params.get_default_value(k)
    if default_value is not None and params.get(k) is None:
      params.put(k, default_value, block=True)

  # Create folders needed for msgq
  try:
    os.mkdir(Paths.shm_path())
  except FileExistsError:
    pass
  except PermissionError:
    print(f"WARNING: failed to make {Paths.shm_path()}")

  # Heartbeat files of processes that no longer exist would otherwise pile up
  # in /dev/shm across restarts: the manager only reads the pids it watches,
  # so nothing else would ever remove them.
  from openpilot.common.watchdog import sweep_stale_heartbeats
  if swept := sweep_stale_heartbeats():
    cloudlog.info(f"removed {swept} stale watchdog heartbeat file(s)")

  # set params
  serial = HARDWARE.get_serial()
  params.put("Version", build_metadata.openpilot.version, block=True)
  params.put("GitCommit", build_metadata.openpilot.git_commit, block=True)
  params.put("GitCommitDate", build_metadata.openpilot.git_commit_date, block=True)
  params.put("GitBranch", build_metadata.channel, block=True)
  params.put("GitRemote", build_metadata.openpilot.git_origin, block=True)
  params.put_bool("IsDevelopmentBranch", build_metadata.development_channel, block=True)
  params.put_bool("IsTestedBranch", build_metadata.tested_channel, block=True)
  params.put_bool("IsReleaseBranch", build_metadata.release_channel, block=True)
  params.put_bool("IsReleaseSpBranch", build_metadata.release_sp_channel, block=True)
  params.put("HardwareSerial", serial, block=True)

  # set dongle id
  reg_res = register(show_spinner=True)
  if reg_res:
    dongle_id = reg_res
  else:
    raise Exception(f"Registration failed for device {serial}")
  os.environ['DONGLE_ID'] = dongle_id  # Needed for swaglog
  os.environ['GIT_ORIGIN'] = build_metadata.openpilot.git_normalized_origin # Needed for swaglog
  os.environ['GIT_BRANCH'] = build_metadata.channel # Needed for swaglog
  os.environ['GIT_COMMIT'] = build_metadata.openpilot.git_commit # Needed for swaglog

  if not build_metadata.openpilot.is_dirty:
    os.environ['CLEAN'] = '1'

  # init logging
  cloudlog.bind_global(dongle_id=dongle_id,
                       version=build_metadata.openpilot.version,
                       origin=build_metadata.openpilot.git_normalized_origin,
                       branch=build_metadata.channel,
                       commit=build_metadata.openpilot.git_commit,
                       dirty=build_metadata.openpilot.is_dirty,
                       device=HARDWARE.get_device_type())

def manager_cleanup() -> None:
  # send signals to kill all procs
  for p in managed_processes.values():
    p.stop(block=False)

  # ensure all are killed
  for p in managed_processes.values():
    p.stop(block=True)

  cloudlog.info("everything is dead")


def manager_thread() -> None:
  cloudlog.bind(daemon="manager")
  cloudlog.info("manager start")
  # unblock_stdout() forks: the pty shim parent only drains stdout while this
  # pid owns the singleton lock and supervises the process set. Logging both
  # makes it possible to tell a real duplicate manager from log-pid mixups.
  cloudlog.info(f"manager identity pid={os.getpid()} ppid={os.getppid()} lock={_SINGLETON_LOCK_PATH}")
  cloudlog.info({"environ": os.environ})

  params = Params()

  ignore: list[str] = []
  if params.get("DongleId") in (None, UNREGISTERED_DONGLE_ID):
    ignore += ["manage_athenad", "uploader"]
  if os.getenv("NOBOARD") is not None:
    ignore.append("pandad")
  ignore += [x for x in os.getenv("BLOCK", "").split(",") if len(x) > 0]

  # selfdriveState/modelV2/carState feed the XiaogeStartupGate (cp parity):
  # optional xiaoge inference must not compete with onroad startup.
  sm = messaging.SubMaster(['deviceState', 'carParams', 'pandaStates', 'selfdriveState', 'modelV2', 'carState'], poll='deviceState')
  pm = messaging.PubMaster(['managerState'])

  # Detect a changed checkout (e.g. an update landed while driving) without
  # replacing the manager's startup identity. surfaced as a cloudlog warning
  # until a managerState.rebootRequired field is added to cereal.
  update_status = UpdateStatus(BASEDIR)
  xiaoge_startup = XiaogeStartupGate()

  params.put_bool("IsOffroad", True, block=True)
  _mirror_onroad(params, False)
  ensure_running(managed_processes.values(), False, params=params, CP=sm['carParams'], not_run=ignore)

  started_prev = False
  ignition_prev = False
  # print only when the running-set changes: a per-second print floods the
  # launcher's startup-output capture (and with it the serial console and the
  # 64 KiB startup-failure ring), wiping real startup diagnostics within a
  # minute of boot.
  running_prev = None
  # a stop with no cancel: proceeds on any hand-back answer, or after the bound with none
  stop_gate = StockEcuHandBackGate(params)
  eps_flash_hold_logged = False

  while True:
    sm.update(1000)

    started = sm['deviceState'].started

    if started and not started_prev:
      params.clear_all(ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION)
    elif not started and started_prev:
      params.clear_all(ParamKeyFlag.CLEAR_ON_OFFROAD_TRANSITION)

    ignition = get_ignition_state(sm['pandaStates'])
    if ignition and not ignition_prev:
      params.clear_all(ParamKeyFlag.CLEAR_ON_IGNITION_ON)

    # update offroad state for services that don't subscribe to deviceState
    if started != started_prev:
      params.put_bool("IsOffroad", not started, block=True)
      _mirror_onroad(params, started)

    started_prev = started
    ignition_prev = ignition

    # XiaogeStartupGate (cp parity): hold xiaoge_data out of the process set
    # until onroad services are fresh, safety matches and controls are ready.
    now = time.monotonic()
    xiaoge_ready = xiaoge_startup.update(started, sm, sm['carParams'], params.get_bool('ControlsReady'), now)
    not_run = ignore if xiaoge_ready else [*ignore, 'xiaoge_data']

    ensure_running(managed_processes.values(), started, params=params, CP=sm['carParams'], not_run=not_run)

    if update_status.update(now):
      cloudlog.warning("Checkout changed since boot; reboot required to run the new code")

    running = ' '.join("{}{}\u001b[0m".format("\u001b[32m" if p.proc.is_alive() else "\u001b[31m", p.name)
                       for p in managed_processes.values() if p.proc)
    if running != running_prev:
      print(running)
      cloudlog.debug(running)
      running_prev = running

    # send managerState
    msg = messaging.new_message('managerState', valid=True)
    msg.managerState.processes = [p.get_process_state_msg() for p in managed_processes.values()]
    pm.send('managerState', msg)

    # kick AGNOS power monitoring watchdog
    try:
      if sm.all_checks(['deviceState']):
        with atomic_write("/var/tmp/power_watchdog", "w", overwrite=True) as f:
          f.write(str(time.monotonic()))
    except Exception:
      pass

    # Exit main loop when uninstall/shutdown/reboot is needed
    shutdown = False
    for param in ("DoUninstall", "DoShutdown", "DoReboot"):
      if params.get_bool(param):
        shutdown = True
        params.put("LastManagerExitReason", f"{param} {datetime.datetime.now()}", block=True)
        cloudlog.warning(f"Shutting down manager - {param} set")

    # an EPS flash session must not be cut by a reboot or power-off: the EPS could be left without its application
    if shutdown and params.get_bool("EpsFlashSession"):
      if not eps_flash_hold_logged:
        cloudlog.warning("EPS flash session running: shutdown waits for it to end")
        eps_flash_hold_logged = True
      continue

    # a stop taken while onroad waits for the stock ECU hand-back, bounded
    if shutdown and stop_gate.ready(started):
      break


_SINGLETON_LOCK_PATH = "/dev/shm/openpilot_manager.lock"
_SINGLETON_LOCK_FD: int | None = None


def _close_singleton_lock_in_child() -> None:
  """Drop the inherited flock fd in forked daemons.

  O_CLOEXEC only closes fds across exec, but PythonProcess and NativeProcess
  start via multiprocessing's fork. A forked daemon that outlives manager keeps
  the shared flock open file description alive and blocks every future manager
  even though the recorded holder pid is dead.
  """
  global _SINGLETON_LOCK_FD
  fd = _SINGLETON_LOCK_FD
  _SINGLETON_LOCK_FD = None
  if fd is not None:
    try:
      os.close(fd)
    except OSError:
      pass


if hasattr(os, "register_at_fork"):
  os.register_at_fork(after_in_child=_close_singleton_lock_in_child)


def _lock_holder_pid(fd: int) -> int | None:
  """Pid recorded in the lock file by whoever holds the flock (diagnostics only)."""
  try:
    os.lseek(fd, 0, os.SEEK_SET)
    raw = os.read(fd, 32).decode("ascii", "ignore").strip()
    return int(raw) if raw else None
  except (OSError, ValueError):
    return None


def _acquire_singleton_lock() -> bool:
  """Refuse to start when another manager instance is already running.

  Double managers fight over msgq publisher endpoints: the losers die with
  MultiplePublishersError, loggers interleave (corrupt rlogs), and onroad this
  shows up as the "进程间通信问题" disengage cascade with modelV2 dead. Every
  second entry point (systemd restart racing, the AI agent's manager_control
  tool, a stray manual launch) must lose here instead of taking down the stack.

  The loser must also leave a trace: the old build only printed to the pty, so
  a boot with dozens of managers racing left no evidence in swaglog or in the
  params store - only a storm of loggerd/encoderd start/kill pairs from each
  loser's ensure_running() run.

  Uses an flock on /dev/shm so the kernel releases it even on SIGKILL. PC/dev
  machines without fcntl just skip the check.
  """
  try:
    import fcntl
  except ImportError:
    return True
  lock_path = _SINGLETON_LOCK_PATH
  holder = None
  try:
    # O_CLOEXEC is essential: manager spawns long-lived children (updated, loggerd,
    # etc.). Without it, an orphaned child inherits the flock fd and keeps holding
    # the singleton lock forever after manager dies, blocking every future manager.
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
  except OSError:
    try:
      holder = _lock_holder_pid(fd)
    except (OSError, UnboundLocalError):
      holder = None
    msg = "manager: another instance is already running (singleton lock held"
    msg += f" by pid {holder}), exiting" if holder is not None else "), exiting"
    print(msg, flush=True)
    try:
      cloudlog.warning(msg)
    except Exception:
      pass
    try:
      reject_log = "/tmp/manager_singleton_reject.log"
      if not os.path.exists(reject_log) or os.path.getsize(reject_log) < 64 * 1024:
        with open(reject_log, "a", encoding="utf-8") as f:
          f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} pid={os.getpid()} ppid={os.getppid()} {msg}\n")
    except OSError:
      pass
    return False
  # Record our pid so a rejected sibling can name the holder in its log.
  try:
    os.ftruncate(fd, 0)
    os.lseek(fd, 0, os.SEEK_SET)
    os.write(fd, f"{os.getpid()}\n".encode())
  except OSError:
    pass
  # fd intentionally never closed in manager itself: the lock lives for the
  # process lifetime, while forked children drop it via register_at_fork.
  global _SINGLETON_LOCK_FD
  _SINGLETON_LOCK_FD = fd
  return True


def main() -> None:
  if not _acquire_singleton_lock():
    return
  manager_init()
  if os.getenv("PREPAREONLY") is not None:
    return

  # SystemExit on sigterm
  signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(1))

  try:
    manager_thread()
  except Exception:
    traceback.print_exc()
    cloudlog.exception("crash")
    # Queue the carrot exception-upload chain (tmux + web + Discord webhook, see
    # sunnypilot/carrot/carrot_man.py). cp did this from its per-process sentry
    # hook; this fork dropped sentry, so the manager-level crash is the hook
    # point. carrot_man only sends when the network is up and clears the flag
    # once one destination accepts, so a failed upload retries on its loop.
    try:
      Params().put("CarrotException", "exception")
    except Exception:
      pass
  finally:
    manager_cleanup()

  params = Params()
  if params.get_bool("DoUninstall"):
    cloudlog.warning("uninstalling")
    HARDWARE.uninstall()
  elif params.get_bool("DoReboot"):
    cloudlog.warning("reboot")
    HARDWARE.reboot()
  elif params.get_bool("DoShutdown"):
    cloudlog.warning("shutdown")
    HARDWARE.shutdown()


if __name__ == "__main__":
  unblock_stdout()

  try:
    main()
  except KeyboardInterrupt:
    print("got CTRL-C, exiting")
  except Exception:
    add_file_handler(cloudlog)
    cloudlog.exception("Manager failed to start")

    try:
      managed_processes['ui'].stop()
    except Exception:
      pass

    # Show last 3 lines of traceback
    error = traceback.format_exc(-3)
    error = "Manager failed to start\n\n" + error
    if COMMA_HARDWARE and not HARDWARE.has_builtin_display():
      try:
        with open("/tmp/manager_last_error.txt", "w", encoding="utf-8") as f:
          f.write(error)
      except Exception:
        pass
    else:
      with TextWindow(error) as t:
        t.wait_for_exit()

    raise

  # manual exit because we are forked
  sys.exit(0)
