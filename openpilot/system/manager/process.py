import importlib
import os
import sys
import signal
import time
import subprocess
import traceback
from collections.abc import Callable, ValuesView
from abc import ABC, abstractmethod
from multiprocessing import Process, get_context

from setproctitle import setproctitle

from openpilot.cereal import log
from opendbc.car.structs import car
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.common.watchdog import clear_watchdog, read_watchdog_time, watchdog_timed_out
from openpilot.system.manager.process_crash import enable_fault_handler, flush_crash_reports, report_process_exit


def launcher(proc: str, name: str) -> None:
  enable_fault_handler()
  try:
    # import the process
    mod = importlib.import_module(proc)

    # rename the process
    setproctitle(proc)

    # add daemon name tag to logs
    cloudlog.bind(daemon=name)

    # exec the process
    mod.main()
  except KeyboardInterrupt:
    cloudlog.warning(f"child {proc} got SIGINT")
  except Exception:
    # can't install the crash handler because sys.excepthook doesn't play nice
    # with threads, so catch it here.
    cloudlog.exception("crash")
    # 2026-11-22：cloudlog.exception 的多行 traceback 走 logmessaged 的逐行通道时会
    # 被拆散/丢掉——route 00000045 seg9 850.911 那次 selfdrived 崩溃，rlog 里只剩下
    # 一行 "selfdrived: crash"，栈完全找不回来（process_crashes 也没有当天记录）。
    # 这里把栈压成单行再记一次，保证能进 rlog；万一还是被截断，再落到本地文件。
    try:
      tb = traceback.format_exc().replace("\n", " | ")[-4000:]
      cloudlog.error("CRASH_TRACEBACK daemon=%s %s", name, tb)
      with open(f"/data/local/tmp/crash_{name}.log", "a") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {name}\n{traceback.format_exc()}\n")
    except Exception:
      pass
    raise


def nativelauncher(pargs: list[str], cwd: str, name: str) -> None:
  os.environ['MANAGER_DAEMON'] = name

  # exec the process
  os.chdir(cwd)
  os.execvp(pargs[0], pargs)


def join_process(process: Process, timeout: float) -> None:
  # Process().join(timeout) will hang due to a python 3 bug: https://bugs.python.org/issue28382
  # We have to poll the exitcode instead
  t = time.monotonic()
  while time.monotonic() - t < timeout and process.exitcode is None:
    time.sleep(0.001)


class ManagerProcess(ABC):
  daemon = False
  should_run: Callable[[bool, Params, car.CarParams], bool]
  proc: Process | None = None
  enabled = True
  name = ""
  shutting_down = False
  restart_if_crash = False
  # How long the process may go without reporting progress before it is
  # considered hung. None means it is not watched.
  watchdog_max_dt: int | None = None
  # Set once the process has reported in at least once, so a process that
  # never started is not restarted in a loop.
  watchdog_seen = False
  # Restart-storm guard: a daemon that keeps dying right after start (missing
  # binary, bad config, resource exhaustion) would otherwise be re-forked on
  # every manager tick. First quick death restarts immediately; from the second
  # consecutive one the restart is delayed, exponentially up to the cap.
  # Intentional stops (should_run False, cleanup, restart) clear the streak.
  CRASH_BACKOFF_THRESHOLD_S = 5.0
  CRASH_BACKOFF_INITIAL_S = 2.0
  CRASH_BACKOFF_MAX_S = 60.0

  def _note_exit(self) -> None:
    """Account for a process that exited on its own (not a stop() we asked for)."""
    if self.shutting_down:
      return
    started = getattr(self, "_start_time", 0.0)
    if not started:
      return
    lived = time.monotonic() - started
    if lived >= self.CRASH_BACKOFF_THRESHOLD_S:
      # Ran long enough to count as healthy: forget any earlier crash streak
      # and stale backoff so its replacement starts right away.
      self._quick_deaths = 0
      self._restart_blocked_until = 0.0
      return
    self._quick_deaths = getattr(self, "_quick_deaths", 0) + 1
    if self._quick_deaths < 2:
      return
    backoff = min(self.CRASH_BACKOFF_INITIAL_S * (2 ** (self._quick_deaths - 2)), self.CRASH_BACKOFF_MAX_S)
    self._restart_blocked_until = time.monotonic() + backoff
    cloudlog.error(f"{self.name} exited {lived:.1f}s after start "
                   f"({self._quick_deaths} quick deaths in a row); delaying restart {backoff:.0f}s")

  def restart_blocked(self) -> bool:
    return time.monotonic() < getattr(self, "_restart_blocked_until", 0.0)

  @abstractmethod
  def start(self) -> None:
    pass

  def check_watchdog(self) -> None:
    """Restart the process when it stopped making progress.

    A process that is alive but stuck is not caught by restart_if_crash. The
    daemon writes a heartbeat file while it works, and this compares the
    timestamp in that file against the wall clock.
    """
    if self.watchdog_max_dt is None or self.proc is None or self.proc.pid is None:
      return

    dt = watchdog_timed_out(self.proc.pid, self.watchdog_max_dt)
    if dt is None:
      # No heartbeat yet. The first one may not have been written; only give
      # up on a process that has reported before and then stopped.
      if read_watchdog_time(self.proc.pid) is None:
        self.watchdog_seen = False
        return
      self.watchdog_seen = True
      return

    cloudlog.error(f"Watchdog timeout for {self.name} ({dt:.1f}s without progress), restarting")
    clear_watchdog(self.proc.pid)
    self.watchdog_seen = False
    self.restart()

  def restart(self) -> None:
    self.stop()
    self.start()
    if self.proc is not None:
      self._start_time = time.monotonic()

  def stop(self, retry: bool = True, block: bool = True, sig: signal.Signals | None = None) -> int | None:
    if self.proc is None:
      return None

    if self.proc.exitcode is None:
      if not self.shutting_down:
        cloudlog.info(f"killing {self.name}")
        # Deliberate stop: forget any crash-loop streak so the next intended
        # start is immediate.
        self._quick_deaths = 0
        self._restart_blocked_until = 0.0
        if sig is None:
          sig = signal.SIGINT
        self.signal(sig)
        self.shutting_down = True

        if not block:
          return None

      join_process(self.proc, 5)

      # If process failed to die send SIGKILL
      if self.proc.exitcode is None and retry:
        cloudlog.info(f"killing {self.name} with SIGKILL")
        self.signal(signal.SIGKILL)
        # Bound this join: a process wedged in an uninterruptible kernel call
        # (e.g. a stuck qcom_vidc encoder ioctl) stays in D-state past SIGKILL,
        # and the 2026-11-25 C4 commute incident showed an unbounded join here
        # can freeze the whole manager loop for seconds - managerState goes
        # stale and selfdrived raised a spurious commIssue mid-drive. The
        # kernel reaps the D-state process in the background; a later
        # ensure_running / stop pass finishes the bookkeeping.
        join_process(self.proc, 5)
        if self.proc.exitcode is None:
          cloudlog.warning(f"{self.name} still not reaped 5 s after SIGKILL (D-state?); continuing")

    ret = self.proc.exitcode
    if ret not in (None, 0) and not self.shutting_down:
      report_process_exit(self.name, self.proc.pid, ret)
    if ret is None:
      cloudlog.warning(f"{self.name} not reaped when stop() returned; bookkeeping deferred to the next pass")
    else:
      cloudlog.info(f"{self.name} is dead with {ret}")

    if self.proc.exitcode is not None:
      # Drop the heartbeat file together with the process it belonged to, so
      # a restart does not leave a ghost in /dev/shm. Best effort: a cleanup
      # failure must never turn a successful stop into an error.
      if self.proc.pid is not None:
        clear_watchdog(self.proc.pid)
      self.shutting_down = False
      self.proc = None

    return ret

  def signal(self, sig: int) -> None:
    if self.proc is None:
      return

    # Don't signal if already exited
    if self.proc.exitcode is not None and self.proc.pid is not None:
      return

    # Can't signal if we don't have a pid
    if self.proc.pid is None:
      return

    cloudlog.info(f"sending signal {sig} to {self.name}")
    if os.getpgid(self.proc.pid) == self.proc.pid:
      os.killpg(self.proc.pid, sig)
    else:
      os.kill(self.proc.pid, sig)

  def get_process_state_msg(self):
    state = log.ManagerState.ProcessState.new_message()
    state.name = self.name
    if self.proc:
      state.running = self.proc.is_alive()
      state.shouldBeRunning = self.proc is not None and not self.shutting_down
      state.pid = self.proc.pid or 0
      state.exitCode = self.proc.exitcode or 0
    return state


class NativeProcess(ManagerProcess):
  def __init__(self, name, cwd, cmdline, should_run, enabled=True, sigkill=False, watchdog_max_dt=None):
    self.name = name
    self.cwd = cwd
    self.cmdline = cmdline
    self.should_run = should_run
    self.enabled = enabled
    self.sigkill = sigkill
    self.watchdog_max_dt = watchdog_max_dt
    self.launcher = nativelauncher

  def start(self) -> None:
    # In case we only tried a non blocking stop we need to stop it before restarting
    if self.shutting_down:
      self.stop()

    if self.proc is not None:
      return

    cwd = os.path.join(BASEDIR, self.cwd)
    cloudlog.info(f"starting process {self.name}")
    self.proc = Process(name=self.name, target=self.launcher, args=(self.cmdline, cwd, self.name))
    self.proc.start()
    self.shutting_down = False


class PythonProcess(ManagerProcess):
  def __init__(self, name, module, should_run, enabled=True, sigkill=False, restart_if_crash=False, watchdog_max_dt=None, spawn=False):
    self.name = name
    self.module = module
    self.should_run = should_run
    self.enabled = enabled
    self.sigkill = sigkill
    self.restart_if_crash = restart_if_crash
    self.watchdog_max_dt = watchdog_max_dt
    self.launcher = launcher
    # 'spawn' starts the module in a fresh interpreter instead of forking the
    # manager, so restarts don't inherit the manager's IPC/file-descriptor state.
    self.process_factory = get_context('spawn').Process if spawn else Process

  def start(self) -> None:
    # In case we only tried a non blocking stop we need to stop it before restarting
    if self.shutting_down:
      self.stop()

    if self.proc is not None:
      return

    cloudlog.info(f"starting python {self.module}")
    self.proc = self.process_factory(name=self.name, target=self.launcher, args=(self.module, self.name))
    self.proc.start()
    self.shutting_down = False


class DaemonProcess(ManagerProcess):
  """Python process that has to stay running across manager restart.
  This is used for athena so you don't lose SSH access when restarting manager."""
  def __init__(self, name, module, param_name, should_run, enabled=True):
    self.name = name
    self.module = module
    self.param_name = param_name
    self.enabled = enabled
    self.params = None
    self.should_run = should_run

  def start(self) -> None:
    if self.params is None:
      self.params = Params()

    pid = self.params.get(self.param_name)
    if pid is not None:
      try:
        os.kill(int(pid), 0)
        with open(f'/proc/{pid}/cmdline') as f:
          if self.module in f.read():
            # daemon is running
            return
      except (OSError, FileNotFoundError):
        # process is dead
        pass

    cloudlog.info(f"starting daemon {self.name}")
    # sys.executable instead of a bare 'python': AGNOS images may not provide the
    # unversioned name, and the daemons must run under the same interpreter the
    # manager verified (PYTHONPATH is inherited either way).
    proc = subprocess.Popen([sys.executable, '-m', self.module],
                               stdin=open('/dev/null'),
                               stdout=open('/dev/null', 'w'),
                               stderr=open('/dev/null', 'w'),
                               process_group=0)

    self.params.put(self.param_name, proc.pid, block=True)

  def stop(self, retry=True, block=True, sig=None) -> None:
    pass


def ensure_running(procs: ValuesView[ManagerProcess], started: bool, params: Params, CP: car.CarParams,
                   not_run: list[str] | None=None) -> list[ManagerProcess]:
  flush_crash_reports()
  if not_run is None:
    not_run = []

  running = []
  for p in procs:
    # Reap dead processes so start() can launch a replacement; without this a
    # crashed process without restart_if_crash would never come back.
    if p.proc is not None and p.proc.exitcode is not None:
      p._note_exit()
      p.stop(block=False)

    if p.enabled and p.name not in not_run and p.should_run(started, params, CP):
      if p.restart_if_crash and p.proc is not None and not p.proc.is_alive():
        cloudlog.error(f"Restarting {p.name} (exitcode {p.proc.exitcode})")
        p.restart()
      elif p.proc is not None and p.proc.is_alive():
        # The process is alive but may have stopped making progress.
        p.check_watchdog()
      elif p.proc is None and p.restart_blocked():
        # Crash-loop backoff: skip this pass instead of re-forking a process
        # that just died seconds after start. It is retried once the delay ends.
        continue
      running.append(p)
    else:
      p.stop(block=False)

  for p in running:
    prev_pid = p.proc.pid if p.proc is not None else None
    p.start()
    # Stamp the launch time so quick deaths can be told apart from long-lived
    # processes that merely crashed once, and from the manager loop restarting
    # something every tick.
    if p.proc is not None and p.proc.pid != prev_pid:
      p._start_time = time.monotonic()

  return running
