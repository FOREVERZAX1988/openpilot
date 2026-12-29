#!/usr/bin/env python3
import os
import re
import datetime
import subprocess
import shutil
import signal
import fcntl
import threading
from collections import defaultdict
from pathlib import Path

from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.time_helpers import sync_system_time_http, system_time_valid
from openpilot.common.markdown import parse_markdown
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.selfdrived.alertmanager import set_offroad_alert
from openpilot.common.hardware import AGNOS, HARDWARE
from openpilot.common.version import SP_BRANCH_MIGRATIONS

LOCK_FILE = os.getenv("UPDATER_LOCK_FILE", "/tmp/safe_staging_overlay.lock")
STAGING_ROOT = os.getenv("UPDATER_STAGING_ROOT", "/data/safe_staging")

OVERLAY_UPPER = os.path.join(STAGING_ROOT, "upper")
OVERLAY_METADATA = os.path.join(STAGING_ROOT, "metadata")
OVERLAY_MERGED = os.path.join(STAGING_ROOT, "merged")
FINALIZED = os.path.join(STAGING_ROOT, "finalized")

OVERLAY_INIT = Path(os.path.join(BASEDIR, ".overlay_init"))

from openpilot.sunnypilot.system.updated.connectivity import HOURS_NO_CONNECTIVITY_MAX, ROUTES_NO_CONNECTIVITY_MAX
from openpilot.sunnypilot.system.updated.connectivity import HOURS_NO_CONNECTIVITY_PROMPT, ROUTES_NO_CONNECTIVITY_PROMPT
from openpilot.sunnypilot.system.updated import git_proxy
from openpilot.sunnypilot.system.updated import lfs_source


class UserRequest:
  NONE = 0
  CHECK = 1
  FETCH = 2

class WaitTimeHelper:
  def __init__(self):
    self.ready_event = threading.Event()
    self.user_request = UserRequest.NONE
    signal.signal(signal.SIGHUP, self.update_now)
    signal.signal(signal.SIGUSR1, self.check_now)

  def update_now(self, signum: int, frame) -> None:
    cloudlog.info("caught SIGHUP, attempting to downloading update")
    self.user_request = UserRequest.FETCH
    self.ready_event.set()

  def check_now(self, signum: int, frame) -> None:
    cloudlog.info("caught SIGUSR1, checking for updates")
    self.user_request = UserRequest.CHECK
    self.ready_event.set()

  def sleep(self, t: float) -> None:
    self.ready_event.wait(timeout=t)

def write_time_to_param(params, param) -> None:
  t = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
  params.put(param, t, block=True)

def manual_update_loop(params: Params, updater: "Updater") -> None:
  """Serve user-triggered update cycles while DisableUpdates is set.

  Automatic periodic updates stay off, but the software screens must not
  go dead: the UI triggers SIGUSR1 (check) or SIGHUP (check + download)
  and this loop runs exactly one cycle per signal, mirroring the main
  loop's error handling and param writes. Without it the check button
  looks broken and LastUpdateTime freezes at the last automatic cycle.
  """
  wait_helper = WaitTimeHelper()
  failed_count = 0
  while params.get_bool("DisableUpdates"):
    wait_helper.ready_event.clear()
    # Event-based wait: the signal handlers set the event, so a sleeping
    # pass wakes immediately instead of swallowing the signal.
    wait_helper.sleep(10)
    request = wait_helper.user_request
    if request == UserRequest.NONE:
      continue
    wait_helper.user_request = UserRequest.NONE

    exception = None
    try:
      # Write the busy state before any slow work: overlay init can take a
      # while on first use, and the software screens poll this param to show
      # progress — a late write makes the check button look dead again.
      params.put("UpdaterState", "checking...", block=True)

      cleanup_device_tree()
      if not system_time_valid():
        try:
          sync_system_time_http()
        except Exception:
          cloudlog.exception("updated: http time sync failed")

      init_overlay()

      updater.check_for_update()

      if request == UserRequest.FETCH:
        updater.fetch_update_with_retry()
        write_time_to_param(params, "UpdaterLastFetchTime")

      failed_count = 0
    except subprocess.CalledProcessError as e:
      cloudlog.event("update process failed", cmd=e.cmd, output=e.output, returncode=e.returncode)
      exception = f"command failed: {e.cmd}\n{e.output}"
      OVERLAY_INIT.unlink(missing_ok=True)
    except Exception as e:
      cloudlog.exception("uncaught updated exception, shouldn't happen")
      exception = str(e)
      OVERLAY_INIT.unlink(missing_ok=True)

    try:
      params.put("UpdaterState", "idle", block=True)
      updater.set_params(failed_count == 0, failed_count, exception)
    except Exception:
      cloudlog.exception("uncaught updated exception while setting params, shouldn't happen")

def run(cmd: list[str], cwd: str | None = None, timeout: float | None = None) -> str:
  return subprocess.check_output(cmd, cwd=cwd, stderr=subprocess.STDOUT, encoding='utf8', timeout=timeout)


def _git_repo_paths(basedir: str) -> list[str]:
  """The main repo plus every submodule worktree (recursive if possible).

  A broken submodule - a vendored directory from a packaged branch, a
  half-finished clone - makes `git submodule status --recursive` fail
  outright, which would silently skip cleanup for every submodule. Fall
  back to the .gitmodules registry so those paths still get cleaned.
  """
  repos = [basedir]
  try:
    out = run(["git", "submodule", "status", "--recursive"], basedir)
    paths = [line.strip().split()[1] for line in out.splitlines()
             if len(line.strip().split()) >= 2]
  except subprocess.CalledProcessError:
    try:
      paths = _submodule_paths(basedir)
    except Exception:
      paths = []  # stripped tree or not a repo; nothing more to list
  for path in paths:
    path_ = os.path.join(basedir, path)
    if os.path.isdir(path_):
      repos.append(path_)
  return repos


# git state files/dirs an interrupted operation leaves behind; none of them
# can be cleared by `git reset --hard`.
_GIT_STATE_MARKERS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD",
                      "rebase-merge", "rebase-apply", "BISECT_LOG")


def _rmtree_readonly(path: str) -> None:
  """rmtree that tolerates git's read-only object files (and Windows)."""
  def _onerror(func, p, _exc):
    try:
      os.chmod(p, 0o700)
      func(p)
    except OSError:
      pass
  shutil.rmtree(path, onerror=_onerror)


def _clear_in_progress_git_state(repo: str) -> None:
  """Abort half-finished git operations a killed deploy or power loss left.

  A tree mid-rebase/mid-merge makes `git reset --hard` insufficient: the
  state markers survive and every later git command keeps failing, which
  bricked the update path until now. Aborts are best-effort; the marker
  sweep catches the states whose abort command itself is broken.
  """
  try:
    git_dir = run(["git", "rev-parse", "--absolute-git-dir"], repo).strip()
  except subprocess.CalledProcessError:
    return

  # A stale index.lock from a killed git blocks everything below.
  lock = Path(git_dir) / "index.lock"
  if lock.exists():
    cloudlog.warning(f"removing stale index.lock in {repo}")
    lock.unlink(missing_ok=True)

  for cmd in (["git", "rebase", "--abort"], ["git", "merge", "--abort"],
              ["git", "cherry-pick", "--abort"], ["git", "am", "--abort"]):
    try:
      run(cmd, repo)
      cloudlog.info(f"aborted in-progress git state in {repo}: {' '.join(cmd)}")
    except subprocess.CalledProcessError:
      pass  # nothing in progress, or the abort itself is broken - swept below

  for marker in _GIT_STATE_MARKERS:
    p = Path(git_dir) / marker
    if p.is_dir():
      _rmtree_readonly(str(p))
    elif p.exists():
      p.unlink(missing_ok=True)


def cleanup_device_tree(basedir: str = BASEDIR) -> None:
  """Discard device-local edits so an update can never collide with them.

  scp hot-fix deployments and manual experiments leave tracked changes and
  untracked files behind, in the main repo and inside submodules. In the
  main repo they only dirty GitDiff, but inside a submodule they make
  `git submodule update` fail, which fails the whole fetch.

  Runs only when a worktree is actually dirty, and cleans with -fd rather
  than -x: ignored build artifacts (prebuilt, scons caches) survive, so
  boots stay fast and the running tree keeps its compiled outputs. The
  staging overlay fetch path already runs the full `clean -xdff`; this is
  about bringing the running tree back to a state the next fetch can
  build on.
  """
  for repo in _git_repo_paths(basedir):
    try:
      dirty = run(["git", "status", "--porcelain"], repo)
    except subprocess.CalledProcessError:
      continue  # not a git repo (stripped layout); nothing to clean
    # Stale locks and in-progress markers are invisible to status
    # --porcelain; sweep them even on a clean tree or the next fetch
    # inherits them (observed: a stale .git/modules/<sub>/index.lock from
    # a crashed run failed every later `submodule foreach` forever).
    _clear_in_progress_git_state(repo)
    if not dirty.strip():
      continue
    cloudlog.info(f"cleaning local changes in {repo}: {len(dirty.splitlines())} entries")
    try:
      run(["git", "reset", "--hard"], repo)
      run(["git", "clean", "-fd"], repo)
    except subprocess.CalledProcessError:
      # A corrupt in-progress state can still block the reset; sweep the
      # markers directly and retry once before giving up.
      _clear_in_progress_git_state(repo)
      try:
        run(["git", "reset", "--hard"], repo)
        run(["git", "clean", "-fd"], repo)
      except subprocess.CalledProcessError as e:
        cloudlog.exception(f"cleanup failed in {repo}: {e.output}")


def set_consistent_flag(consistent: bool) -> None:
  os.sync()
  consistent_file = Path(os.path.join(FINALIZED, ".overlay_consistent"))
  if consistent:
    consistent_file.touch()
  elif not consistent:
    consistent_file.unlink(missing_ok=True)
  os.sync()

def parse_release_notes(basedir: str) -> bytes:
  try:
    with open(os.path.join(basedir, "CHANGELOG.md"), "rb") as f:
      r = f.read().split(b'\n\n', 1)[0]  # Slice latest release notes
    try:
      return bytes(parse_markdown(r.decode("utf-8")), encoding="utf-8")
    except Exception:
      return r + b"\n"
  except FileNotFoundError:
    pass
  except Exception:
    cloudlog.exception("failed to parse release notes")
  return b""

def setup_git_options(cwd: str) -> None:
  # We sync FS object atimes (which NEOS doesn't use) and mtimes, but ctimes
  # are outside user control. Make sure Git is set up to ignore system ctimes,
  # because they change when we make hard links during finalize. Otherwise,
  # there is a lot of unnecessary churn. This appears to be a common need on
  # OSX as well: https://www.git-tower.com/blog/make-git-rebase-safe-on-osx/

  # We are using copytree to copy the directory, which also changes
  # inode numbers. Ignore those changes too.

  # Set protocol to the new version (default after git 2.26) to reduce data
  # usage on git fetch --dry-run from about 400KB to 18KB.
  git_cfg = [
    ("core.trustctime", "false"),
    ("core.checkStat", "minimal"),
    ("protocol.version", "2"),
    ("gc.auto", "0"),
    ("gc.autoDetach", "false"),
  ]
  for option, value in git_cfg:
    run(["git", "config", option, value], cwd)


def dismount_overlay() -> None:
  if os.path.ismount(OVERLAY_MERGED):
    cloudlog.info("unmounting existing overlay")
    run(["sudo", "umount", "-l", OVERLAY_MERGED])


def init_overlay() -> None:

  # Re-create the overlay if BASEDIR/.git has changed since we created the overlay
  if OVERLAY_INIT.is_file() and os.path.ismount(OVERLAY_MERGED):
    git_dir_path = os.path.join(BASEDIR, ".git")
    new_files = run(["find", git_dir_path, "-newer", str(OVERLAY_INIT)])
    if not len(new_files.splitlines()):
      # A valid overlay already exists
      return
    else:
      cloudlog.info(".git directory changed, recreating overlay")

  cloudlog.info("preparing new safe staging area")

  params = Params()
  params.put_bool("UpdateAvailable", False, block=True)
  set_consistent_flag(False)
  dismount_overlay()
  run(["sudo", "rm", "-rf", STAGING_ROOT])
  if os.path.isdir(STAGING_ROOT):
    shutil.rmtree(STAGING_ROOT)

  for dirname in [STAGING_ROOT, OVERLAY_UPPER, OVERLAY_METADATA, OVERLAY_MERGED]:
    os.mkdir(dirname, 0o755)

  if os.lstat(BASEDIR).st_dev != os.lstat(OVERLAY_MERGED).st_dev:
    raise RuntimeError("base and overlay merge directories are on different filesystems; not valid for overlay FS!")

  # Leave a timestamped canary in BASEDIR to check at startup. The device clock
  # should be correct by the time we get here. If the init file disappears, or
  # critical mtimes in BASEDIR are newer than .overlay_init, continue.sh can
  # assume that BASEDIR has used for local development or otherwise modified,
  # and skips the update activation attempt.
  consistent_file = Path(os.path.join(BASEDIR, ".overlay_consistent"))
  if consistent_file.is_file():
    consistent_file.unlink()
  OVERLAY_INIT.touch()

  os.sync()
  overlay_opts = f"lowerdir={BASEDIR},upperdir={OVERLAY_UPPER},workdir={OVERLAY_METADATA}"

  mount_cmd = ["mount", "-t", "overlay", "-o", overlay_opts, "none", OVERLAY_MERGED]
  run(["sudo"] + mount_cmd)
  run(["sudo", "chmod", "755", os.path.join(OVERLAY_METADATA, "work")])

  git_diff = run(["git", "diff", "--submodule=diff"], OVERLAY_MERGED)
  params.put("GitDiff", git_diff, block=True)
  cloudlog.info(f"git diff output:\n{git_diff}")


# Untracked build artifacts that must not be carried into a finalized tree.
# `prebuilt` IS carried: the launcher skips build.py entirely when it exists,
# and on C3 even a cache-hot scons pass costs ~50s. The launcher drops a
# carried prebuilt when the update's git_src_commit differs from the running
# tree's, so real code changes still get one rebuild. The overlay canaries
# belong to the updater.
NON_CARRIED_ARTIFACTS = {".overlay_init", ".overlay_consistent"}


def _ignored_paths(root: str) -> list[str]:
  """Untracked+ignored file paths in the git repo at `root`, relative to it.

  -z keeps paths raw (no quoting), which pairs with tar --null below."""
  out = run(["git", "ls-files", "--others", "--ignored", "--exclude-standard", "-z"], root)
  return [p for p in out.split("\0") if p]


def _submodule_paths(basedir: str) -> list[str]:
  """Top-level submodule worktree paths; build outputs inside them are
  invisible to the parent repo's git ls-files."""
  try:
    out = run(["git", "config", "-f", ".gitmodules", "--get-regexp",
               r"^submodule\..+\.path$"], basedir)
  except subprocess.CalledProcessError:
    return []  # no .gitmodules / no submodules
  paths = []
  for line in out.splitlines():
    _, _, value = line.partition(" ")
    value = value.strip()
    if value and os.path.isdir(os.path.join(basedir, value)):
      paths.append(value)
  return paths


def carry_build_artifacts(basedir: str, finalized: str, staging_root: str) -> None:
  """Copy build artifacts from the running tree into the finalized update.

  The staging `git clean -xdff` whiteouts every untracked build artifact in
  the overlay (scons outputs, baked font atlases, .sconsign), so a finalized
  tree swapped in at boot pays a full scons rebuild plus a ~45s font re-bake
  on every update. Carrying the running tree's artifacts over lets the first
  post-update boot rebuild only what the update invalidated, and keeps boots
  fast for DisableUpdates devices from then on.

  Best-effort: any failure here means a slower next boot, never a broken
  update, so exceptions are logged and swallowed.
  """
  try:
    paths: list[str] = list(_ignored_paths(basedir))
    for sm in _submodule_paths(basedir):
      sm_dir = os.path.join(basedir, sm)
      try:
        paths.extend(os.path.join(sm, p) for p in _ignored_paths(sm_dir))
      except subprocess.CalledProcessError:
        cloudlog.exception("skipping uncarriable submodule %s", sm)
    paths = sorted({p for p in paths if p not in NON_CARRIED_ARTIFACTS})
    if not paths:
      cloudlog.info("no build artifacts to carry into the finalized tree")
      return
    list_file = os.path.join(staging_root, "build_artifacts.paths")
    tar_file = os.path.join(staging_root, "build_artifacts.tar")
    try:
      with open(list_file, "w", encoding="utf-8") as f:
        f.write("\0".join(paths))
      run(["tar", "-cf", tar_file, "--null", "-T", list_file], basedir)
      run(["tar", "-xf", tar_file, "-C", finalized])
      cloudlog.info("carried %d build artifacts into the finalized tree", len(paths))
    finally:
      for f in (list_file, tar_file):
        try:
          os.unlink(f)
        except OSError:
          pass
  except Exception:
    cloudlog.exception("failed carrying build artifacts into the finalized tree")


def _prepare_submodule_dirs(repo: str, target: str) -> None:
  """Align the worktree's dependency directories with the target tree's layout.

  Branch switches move submodule paths between vendored directories and
  gitlinks in both directions: packaged/release branches commit the files
  in place, master keeps gitlinks. Git itself handles neither direction -
  a vendored directory has no .git so `submodule update --init` refuses
  to clone into it, and a checked-out submodule blocks the checkout from
  writing regular files over the path (checkout --force and clean -xdff
  deliberately skip submodule paths).

  Remove whichever directory is in the way; the fetch below re-clones
  what the target pins. Idempotent and a no-op on trees whose layout
  already matches.
  """
  def _gitlinks(treeish: str) -> set[str]:
    try:
      out = run(["git", "ls-tree", treeish], repo)
    except subprocess.CalledProcessError:
      return set()
    links = set()
    for line in out.splitlines():
      meta, _, path = line.partition("\t")
      # "<mode> <type> <sha>\t<path>" - mode is the first column
      if meta.split()[0] == "160000":
        links.add(path.strip())
    return links

  current = _gitlinks("HEAD")
  target = _gitlinks(target)
  watch = current | target | set(_submodule_paths(repo))
  for path in sorted(watch):
    d = os.path.join(repo, path)
    if not os.path.isdir(d):
      continue
    is_repo = os.path.exists(os.path.join(d, ".git"))
    if path in target and not is_repo:
      cloudlog.info(f"removing vendored submodule directory {path} (target pins a gitlink)")
      _rmtree_readonly(d)
    elif path not in target and is_repo:
      cloudlog.info(f"removing checked-out submodule directory {path} (target vendors the files)")
      _rmtree_readonly(d)


def finalize_update() -> None:
  """Take the current OverlayFS merged view and finalize a copy outside of
  OverlayFS, ready to be swapped-in at BASEDIR. Copy using shutil.copytree"""

  # Remove the update ready flag and any old updates
  cloudlog.info("creating finalized version of the overlay")
  set_consistent_flag(False)

  # Copy the merged overlay view and set the update ready flag
  if os.path.exists(FINALIZED):
    shutil.rmtree(FINALIZED)
  shutil.copytree(OVERLAY_MERGED, FINALIZED, symlinks=True)

  run(["git", "reset", "--hard"], FINALIZED)
  run(["git", "submodule", "foreach", "--recursive", "git", "reset", "--hard"], FINALIZED)

  # The staging git clean whiteouts all untracked build artifacts; restore
  # them from the running tree so the swapped-in boot doesn't rebuild from
  # scratch. Must happen before the consistent flag goes up.
  carry_build_artifacts(BASEDIR, FINALIZED, STAGING_ROOT)

  set_consistent_flag(True)
  cloudlog.info("done finalizing overlay")


def handle_agnos_update() -> None:
  from openpilot.common.hardware.comma.agnos import (
    AGNOS_TICI_MANIFEST_FILE, default_agnos_manifest_path,
    flash_agnos_update, get_target_slot_number,
  )

  cur_version = HARDWARE.get_os_version()
  updated_version = run(["bash", "-c", r"unset AGNOS_VERSION && source launch_env.sh && \
                          echo -n $AGNOS_VERSION"], OVERLAY_MERGED).strip()

  cloudlog.info(f"AGNOS version check: {cur_version} vs {updated_version}")
  if cur_version == updated_version:
    return

  # prevent an openpilot getting swapped in with a mismatched or partially downloaded agnos
  set_consistent_flag(False)

  cloudlog.info(f"Beginning background installation for AGNOS {updated_version}")

  if HARDWARE.get_device_type() == "tici":
    manifest_path = os.path.join(OVERLAY_MERGED, AGNOS_TICI_MANIFEST_FILE)
    if not os.path.isfile(manifest_path):  # releases before the openpilot/ move
      manifest_path = os.path.join(OVERLAY_MERGED, "system/hardware/tici/agnos.json")
  else:
    manifest_path = default_agnos_manifest_path(OVERLAY_MERGED)
  target_slot_number = get_target_slot_number()
  flash_agnos_update(manifest_path, target_slot_number, cloudlog)


class Updater:
  def __init__(self):
    self.params = Params()
    self.branches = defaultdict(str)
    self._has_internet: bool = False
    # The proxy prefix in use, empty when the official origin is reachable.
    self._proxy_prefix: str = ""
    # Whether a source has already been selected and applied this run.
    self._source_applied: bool = False
    # Healthy sources from the last probe, quickest first; empty string is
    # the official origin. A fetch walks down this list when one dies.
    self._source_prefixes: list[str] = []
    # LFS endpoint selection is independent of the github proxies and only
    # needs to run once per update attempt, not on each source retry.
    self._lfs_endpoint_applied: bool = False

  @property
  def has_internet(self) -> bool:
    return self._has_internet

  @property
  def requested_branch(self) -> str:
    """The branch the device asked for, before any device-specific mapping.

    This is what the UpdaterTargetBranch param holds and what the
    settings page shows. It is kept separate from target_branch so the
    param never records a branch the remote does not have: a mapping that
    points at a missing branch would otherwise be written back and lock
    the device out of updating.
    """
    b: str | None = self.params.get("UpdaterTargetBranch")
    if b is None:
      b = self.get_branch(BASEDIR)
    return b

  @property
  def target_branch(self) -> str:
    return self._migrate_branch(self.requested_branch)

  def _migrate_branch(self, branch: str) -> str:
    """Map a branch onto the one this device's channel is served from.

    Upstream sunnypilot serves a device-specific branch per hardware, so a
    comma three on "master" tracks "master-tici" there. A fork whose
    remote does not publish those names has nothing to migrate to, so the
    mapping only applies when the remote actually has the branch: without
    that check the lookup below would fail on a branch that does not
    exist.
    """
    device_type = HARDWARE.get_device_type()
    migrated = SP_BRANCH_MIGRATIONS.get((device_type, branch))
    if migrated is None or migrated == branch:
      return branch

    if self.branches and migrated not in self.branches:
      cloudlog.info(f"branch migration {branch} -> {migrated} skipped: the remote has no {migrated}")
      return branch

    cloudlog.info(f"branch migration {branch} -> {migrated}")
    return migrated

  def _target_commit(self) -> str | None:
    """The remote commit the target branch points at, if it is known.

    None when the remote has not been listed yet or does not carry the
    branch: the branch list is filled in by check_for_update, and a
    branch that is not on the remote cannot be compared against.
    """
    return self.branches.get(self.target_branch)

  @property
  def update_ready(self) -> bool:
    consistent_file = Path(os.path.join(FINALIZED, ".overlay_consistent"))
    target_commit = self._target_commit()
    if consistent_file.is_file() and target_commit is not None:
      hash_mismatch = self.get_commit_hash(BASEDIR) != target_commit
      branch_mismatch = self.get_branch(BASEDIR) != self.target_branch
      on_target_branch = self.get_branch(FINALIZED) == self.target_branch
      # A fetch stages a copy even when up to date, so a new remote commit alone doesn't mean it was downloaded
      staged_mismatch = self.get_commit_hash(BASEDIR) != self.get_commit_hash(FINALIZED)
      return (((hash_mismatch and staged_mismatch) or branch_mismatch) and on_target_branch)
    return False

  @property
  def update_available(self) -> bool:
    target_commit = self._target_commit()
    if os.path.isdir(OVERLAY_MERGED) and target_commit is not None:
      hash_mismatch = self.get_commit_hash(OVERLAY_MERGED) != target_commit
      branch_mismatch = self.get_branch(OVERLAY_MERGED) != self.target_branch
      return hash_mismatch or branch_mismatch
    return False

  def get_branch(self, path: str) -> str:
    return run(["git", "rev-parse", "--abbrev-ref", "HEAD"], path).rstrip()

  def get_commit_hash(self, path: str = OVERLAY_MERGED) -> str:
    return run(["git", "rev-parse", "HEAD"], path).rstrip()

  def set_params(self, update_success: bool, failed_count: int, exception: str | None) -> None:
    self.params.put("UpdateFailedCount", failed_count, block=True)
    # The requested branch, not the migrated one: writing the migrated name
    # back would pin the device to a branch the fork's remote may not have.
    self.params.put("UpdaterTargetBranch", self.requested_branch, block=True)

    self.params.put_bool("UpdaterFetchAvailable", self.update_available, block=True)
    if len(self.branches):
      self.params.put("UpdaterAvailableBranches", ','.join(self.branches.keys()), block=True)

    last_uptime_onroad = self.params.get("UptimeOnroad", return_default=True)
    last_route_count = self.params.get("RouteCount", return_default=True)
    if update_success:
      self.params.put("LastUpdateTime", datetime.datetime.now(datetime.UTC).replace(tzinfo=None), block=True)
      self.params.put("LastUpdateUptimeOnroad", last_uptime_onroad, block=True)
      self.params.put("LastUpdateRouteCount", last_route_count, block=True)
    else:
      last_uptime_onroad = self.params.get("LastUpdateUptimeOnroad", return_default=True)
      last_route_count = self.params.get("LastUpdateRouteCount", return_default=True)

    if exception is None:
      self.params.remove("LastUpdateException")
    else:
      self.params.put("LastUpdateException", exception, block=True)

    # Write out current and new version info
    def get_description(basedir: str) -> str:
      if not os.path.exists(basedir):
        return ""

      version = ""
      branch = ""
      commit = ""
      commit_date = ""
      try:
        branch = self.get_branch(basedir)
        commit = self.get_commit_hash(basedir)[:7]
        with open(os.path.join(basedir, "openpilot", "sunnypilot", "common", "version.h")) as f:
          version = f.read().split('"')[1]

        commit_unix_ts = run(["git", "show", "-s", "--format=%ct", "HEAD"], basedir).rstrip()
        dt = datetime.datetime.fromtimestamp(int(commit_unix_ts))
        commit_date = dt.strftime("%b %d")
      except Exception:
        cloudlog.exception("updater.get_description")
      return f"{version} / {branch} / {commit} / {commit_date}"
    self.params.put("UpdaterCurrentDescription", get_description(BASEDIR), block=True)
    self.params.put("UpdaterCurrentReleaseNotes", parse_release_notes(BASEDIR), block=True)
    self.params.put("UpdaterNewDescription", get_description(FINALIZED), block=True)
    self.params.put("UpdaterNewReleaseNotes", parse_release_notes(FINALIZED), block=True)
    self.params.put_bool("UpdateAvailable", self.update_ready, block=True)

    # Handle user prompt
    for alert in ("Offroad_UpdateFailed", "Offroad_ConnectivityNeeded", "Offroad_ConnectivityNeededPrompt"):
      set_offroad_alert(alert, False)

    dt_uptime_onroad = (self.params.get("UptimeOnroad", return_default=True) - last_uptime_onroad) / (60*60)
    dt_route_count = self.params.get("RouteCount", return_default=True) - last_route_count
    if failed_count > 15 and exception is not None and self.has_internet:
      set_offroad_alert("Offroad_UpdateFailed", True)
    elif failed_count > 0:
      if dt_uptime_onroad > HOURS_NO_CONNECTIVITY_MAX and dt_route_count > ROUTES_NO_CONNECTIVITY_MAX:
        set_offroad_alert("Offroad_ConnectivityNeeded", True)
      elif dt_uptime_onroad > HOURS_NO_CONNECTIVITY_PROMPT and dt_route_count > ROUTES_NO_CONNECTIVITY_PROMPT:
        remaining = max(round(HOURS_NO_CONNECTIVITY_MAX - dt_uptime_onroad), 1)
        set_offroad_alert("Offroad_ConnectivityNeededPrompt", True, extra_text=f"{remaining} hour{'' if remaining == 1 else 's'}")

  def ensure_git_source(self) -> bool:
    """Point the repo and its submodules at whichever source answers fastest.

    GitHub is unreachable from some networks, so the official origin is
    measured against read-through proxies and the quickest one is used for
    the main repo and every submodule. The official origin wins ties, so a
    working github is never displaced by a proxy.

    The whole ranked list is kept: a source that measures well can still
    fail mid-fetch, and the fetch then walks down the list instead of
    having to re-probe. Returns whether a usable source was found.
    """
    if self._source_applied:
      return True

    upstream = self._origin_url(OVERLAY_MERGED)
    if not upstream:
      cloudlog.warning("git_proxy: no origin url found, keeping the current remotes")
      return False

    try:
      ranked = git_proxy.measure_and_rank(OVERLAY_MERGED, upstream,
                                          extra_prefixes=self._extra_proxy_prefixes())
    except Exception as e:
      cloudlog.exception(f"git_proxy: probe failed: {e}")
      return False

    if not ranked:
      cloudlog.warning("git_proxy: no source answered, keeping the current remotes")
      return False

    # A latency winner can still trickle bytes at 11KB/s and stall the
    # fetch for hours; require the winner to survive a bounded real
    # transfer before rewriting every remote to it. Keep the applied state
    # and the retry list unset until that transfer check passes: caching the
    # unranked prefixes here made a later fetch retry every source that had
    # just been rejected, and _source_applied skipped re-probing forever.
    verified = git_proxy.verify_ranked(ranked, OVERLAY_MERGED)
    if verified is None:
      cloudlog.warning("git_proxy: no source could move real bytes; keeping the current remotes")
      return False

    self._source_prefixes = [prefix for _, prefix in ranked]
    self._source_applied = True

    best, best_prefix = verified
    if best_prefix:
      reserve = len(ranked) - 1
      cloudlog.info(f"git_proxy: using proxy {best_prefix} ({best.median_ms}ms), {reserve} more source(s) in reserve")
    else:
      cloudlog.info(f"git_proxy: using the official origin ({best.median_ms}ms)")

    return self._apply_prefix(best_prefix)

  def _extra_proxy_prefixes(self) -> tuple[str, ...]:
    """User-added proxies from the GitProxyPrefixes param.

    The built-in list is frozen in the release; this lets the user add a
    proxy that is reachable on their network without waiting for an
    update. Comma separated, each an http(s) origin; a trailing slash is
    added if missing since the prefix is prepended verbatim.

    The key is deliberately not registered in params_keys.h and is read
    straight from the params directory: an unregistered key makes both
    Params.get and Params.put raise UnknownKeyName, and tying this read
    to a rebuilt libparams_c.so would leave devices that have not been
    rebuilt with the whole source selection failing on the exception.
    Set it with `echo "https://.../" | sudo tee /data/params/d/GitProxyPrefixes`.
    """
    path = Path("/data/params/d") / "GitProxyPrefixes"
    try:
      raw = path.read_text(encoding="utf-8").strip()
    except OSError:
      return ()
    prefixes = []
    for part in raw.split(","):
      prefix = part.strip()
      if not prefix.startswith("http"):
        continue
      if not prefix.endswith("/"):
        prefix += "/"
      if prefix not in git_proxy.PROXY_PREFIXES:
        prefixes.append(prefix)
    return tuple(prefixes)

  def _apply_prefix(self, prefix: str) -> bool:
    """Point the repo and its submodules at the source this prefix wraps.

    An empty prefix means the official origin: whatever remotes currently
    say, they are restored to the real upstream. Returns whether the
    rewrite succeeded.
    """
    upstream = self._origin_url(OVERLAY_MERGED)
    if not upstream:
      return False
    try:
      if prefix:
        changed = git_proxy.apply_source(OVERLAY_MERGED, upstream, prefix)
        cloudlog.info(f"git_proxy: rewrote {changed} remotes to {prefix}")
      else:
        git_proxy.restore_source(OVERLAY_MERGED, upstream)
        cloudlog.info("git_proxy: remotes restored to the official origin")
    except Exception as e:
      cloudlog.exception(f"git_proxy: failed to apply source: {e}")
      return False
    self._proxy_prefix = prefix
    return True

  def _configured_lfs_url(self) -> str:
    """The tracked LFS endpoint from .lfsconfig, ignoring a local override.

    Probing must always compare against the shipped default, not the mirror a
    previous run wrote into local config - otherwise the direct endpoint drops
    out of the candidate list and the device can never move back to it.
    """
    try:
      return run(["git", "config", "-f", ".lfsconfig", "--get", "lfs.url"], OVERLAY_MERGED).strip()
    except subprocess.CalledProcessError:
      return ""

  def _apply_lfs_endpoint(self) -> None:
    """Point git-lfs at the fastest endpoint that serves the model objects.

    Independent of the github proxies: LFS objects come from huggingface, not
    github. The batch API is measured; a mirror that wins is written to local
    lfs.url, which overrides .lfsconfig without touching the tracked file (its
    fetchexclude and locksverify still apply).

    A previous run's local override is cleared first so the probe always
    compares against the shipped direct endpoint: otherwise a mirror that was
    fastest once and then went down would stay pinned, with no way back. When
    the probe fails or the direct endpoint wins, no override is set and
    .lfsconfig's default applies.
    """
    configured = self._configured_lfs_url()
    if not configured:
      return
    # Drop any earlier local selection, ignoring "key not present".
    try:
      run(["git", "config", "--unset", "lfs.url"], OVERLAY_MERGED)
    except subprocess.CalledProcessError:
      pass
    try:
      best = lfs_source.select_endpoint(configured)
    except Exception as e:
      cloudlog.warning(f"lfs_source: probe failed, keeping direct endpoint: {e}")
      return
    if not best:
      cloudlog.warning("lfs_source: no endpoint answered, keeping direct endpoint")
      return
    if best.rstrip("/") == configured.rstrip("/"):
      cloudlog.info("lfs_source: direct endpoint is fastest")
      return
    try:
      run(["git", "config", "lfs.url", best], OVERLAY_MERGED)
      cloudlog.info(f"lfs_source: using mirror {best}")
    except subprocess.CalledProcessError as e:
      cloudlog.warning(f"lfs_source: failed to set lfs.url: {e}")

  def fetch_update_with_retry(self) -> None:
    """Fetch, trying each healthy source in latency order.

    A source that measures well can still fail mid-fetch: a proxy that
    rate-limits a large transfer looks fine to an ls-remote and then dies
    under load, and the official origin can be unreachable outright. The
    next source on the ranked list is tried before the attempt is given
    up on; the last error is raised when nothing worked.
    """
    prefixes = self._source_prefixes or [""]
    last_error: Exception | None = None
    if not self._lfs_endpoint_applied:
      # LFS objects come from huggingface, independent of the github proxies;
      # choose that endpoint once before the first fetch smudges any objects.
      self._apply_lfs_endpoint()
      self._lfs_endpoint_applied = True
    for prefix in prefixes:
      if prefix:
        cloudlog.info(f"git_proxy: fetching from {prefix}")
      if not self._apply_prefix(prefix):
        continue
      try:
        self.fetch_update()
        return
      except Exception as e:
        last_error = e
        cloudlog.warning(f"git_proxy: fetch failed from {prefix or 'the official origin'}: {e}")
    if last_error is not None:
      raise last_error

  def _validate_gitlink_layout(self, repo: str) -> None:
    """The staged tree's gitlink set must match .gitmodules exactly.

    A stripped release tree has neither .gitmodules nor any gitlink, which
    is a valid layout: expected and staged are both empty. Only a mismatch
    between the two sets is an error.
    """
    expected: set[str] = set()
    if os.path.exists(os.path.join(repo, ".gitmodules")):
      try:
        out = run(["git", "config", "-f", ".gitmodules", "--get-regexp", r"submodule\..*\.path"], repo)
      except subprocess.CalledProcessError as e:
        # exit code 1 with no output means the file has no submodule sections
        if e.returncode == 1 and not (e.output or "").strip():
          out = ""
        else:
          raise
      for line in out.splitlines():
        value = line.split("=", 1)[1] if "=" in line else line.split(None, 1)[1]
        expected.add(value.strip())

    staged: dict[str, str] = {}
    for entry in run(["git", "ls-files", "--stage", "-z"], repo).split("\0"):
      if not entry:
        continue
      metadata, tracked_file = entry.split("\t", 1)
      mode, _, _stage = metadata.split()
      if mode == "160000":
        staged[tracked_file] = mode

    missing = expected - set(staged)
    if missing:
      raise RuntimeError(f"update dropped gitlink(s) for registered submodule(s): {sorted(missing)}; refusing to stage")
    extra = set(staged) - expected
    if extra:
      raise RuntimeError(f"update injected unregistered gitlink(s): {sorted(extra)}; refusing to stage")

  def _origin_url(self, path: str) -> str:
    """The repo's origin url, without any proxy prefix already applied."""
    try:
      url = run(["git", "config", "--get", "remote.origin.url"], path).strip()
    except subprocess.CalledProcessError:
      return ""

    # Strip a proxy prefix left by an earlier attempt so the probe always
    # compares against the true upstream.
    for prefix in git_proxy.PROXY_PREFIXES:
      if url.startswith(prefix):
        return url[len(prefix):]
    return url

  def check_for_update(self) -> None:
    cloudlog.info("checking for updates")

    excluded_branches = ('release2', 'release2-staging')

    # Pick a reachable source before probing refs; github may be blocked here.
    self.ensure_git_source()

    try:
      run(["git", "ls-remote", "origin", "HEAD"], OVERLAY_MERGED, timeout=30)
      self._has_internet = True
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
      self._has_internet = False

    setup_git_options(OVERLAY_MERGED)
    # A flaky network or a rate-limiting proxy fails the listing once and
    # then works; the check button should not make the user retry for it.
    output = None
    for attempt in range(2):
      try:
        output = run(["git", "ls-remote", "--heads"], OVERLAY_MERGED, timeout=60)
        break
      except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        if attempt == 1:
          raise
        cloudlog.warning(f"ls-remote --heads failed ({e!r}), retrying once")

    self.branches.clear()
    for line in output.split('\n'):
      ls_remotes_re = r'(?P<commit_sha>\b[0-9a-f]{5,40}\b)(\s+)(refs\/heads\/)(?P<branch_name>.*$)'
      x = re.fullmatch(ls_remotes_re, line.strip())
      if x is not None and x.group('branch_name') not in excluded_branches:
        self.branches[x.group('branch_name')] = x.group('commit_sha')

    cur_branch = self.get_branch(OVERLAY_MERGED)
    cur_commit = self.get_commit_hash(OVERLAY_MERGED)
    new_branch = self.target_branch
    new_commit = self.branches.get(new_branch)
    if new_commit is None:
      cloudlog.warning(f"the remote has no branch {new_branch}, available: {', '.join(self.branches.keys())}")
      return
    if (cur_branch, cur_commit) != (new_branch, new_commit):
      cloudlog.info(f"update available, {cur_branch} ({str(cur_commit)[:7]}) -> {new_branch} ({str(new_commit)[:7]})")
    else:
      cloudlog.info(f"up to date on {cur_branch} ({str(cur_commit)[:7]})")

  def fetch_update(self) -> None:
    cloudlog.info("attempting git fetch inside staging overlay")

    self.params.put("UpdaterState", "downloading...", block=True)

    # TODO: cleanly interrupt this and invalidate old update
    set_consistent_flag(False)
    self.params.put_bool("UpdateAvailable", False, block=True)

    setup_git_options(OVERLAY_MERGED)

    run(["git", "config", "--replace-all", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"], OVERLAY_MERGED)

    branch = self.target_branch
    git_fetch_output = run(["git", "fetch", "origin", branch], OVERLAY_MERGED)
    cloudlog.info("git fetch success: %s", git_fetch_output)

    cloudlog.info("git reset in progress")
    # Check out without running the installed LFS client, the new checkout installs its own below
    nolfs = ["-c", "filter.lfs.process=", "-c", "filter.lfs.required=false", "-c", "core.hooksPath=/dev/null"]
    cmds = [
      ["git", *nolfs, "checkout", "--force", "--no-recurse-submodules", "-B", branch, "FETCH_HEAD"],
      ["git", "branch", "--set-upstream-to", f"origin/{branch}"],
      ["git", *nolfs, "reset", "--hard"],
      ["git", "clean", "-xdff"],
      ["git", "submodule", "sync"],
      # Shallow, so a switch from a prebuilt (no submodules) doesn't clone their full history
      ["git", "submodule", "update", "--init", "--recursive", "--depth", "1"],
      ["git", "submodule", "foreach", "--recursive", "git", "reset", "--hard"],
    ]
    r = [run(cmd, OVERLAY_MERGED) for cmd in cmds]
    cloudlog.info("git reset success: %s", '\n'.join(r))

    # Branch switches between packaged (vendored) trees and master (gitlinks)
    # need the submodule directories cleared before git touches them - see
    # _prepare_submodule_dirs. No-op when the layout already matches.
    _prepare_submodule_dirs(OVERLAY_MERGED, branch)

    # The staged tree must keep the dependency layout this fork ships: every
    # submodule registered in .gitmodules still a gitlink pointer, and no
    # unregistered gitlink injected. A layout mutation means the branch was
    # rewritten (vendored, pointer dropped, or a dependency swapped) and must
    # not be activated silently.
    self._validate_gitlink_layout(OVERLAY_MERGED)

    # `git submodule sync` copies the .gitmodules urls into
    # submodule.<name>.url, so the proxy has to be written after it or the
    # sync puts github back. This must also precede the update below, which
    # clones any submodule that is not present yet using that url.
    upstream = self._origin_url(OVERLAY_MERGED)
    if self._proxy_prefix and upstream:
      try:
        changed = git_proxy.apply_submodules(OVERLAY_MERGED, self._proxy_prefix)
        cloudlog.info(f"git_proxy: rewrote {changed} submodule urls to the proxy")
      except Exception as e:
        cloudlog.exception(f"git_proxy: failed to apply the proxy to submodules: {e}")

    # A crashed git run anywhere in the shared .git leaves an index.lock
    # that outlives overlay recreation - the overlay's .git IS the running
    # tree's .git - and `submodule foreach` then fails forever (observed:
    # repeated "Unable to create .../modules/ai/index.lock: File exists").
    for repo in [OVERLAY_MERGED] + [os.path.join(OVERLAY_MERGED, p)
                                    for p in _submodule_paths(OVERLAY_MERGED)]:
      if os.path.isdir(repo):
        _clear_in_progress_git_state(repo)

    r = [
      run(cmd, OVERLAY_MERGED) for cmd in [
        # Submodules arrive here as copies of the dirty running tree; a
        # plain `submodule update` refuses to checkout over local changes
        # and untracked files, so force every submodule back to a clean
        # state first, then move it onto the commit the main repo pins.
        ["git", "submodule", "foreach", "--recursive", "git", "reset", "--hard"],
        ["git", "submodule", "foreach", "--recursive", "git", "clean", "-fd"],
        ["git", "submodule", "update", "--init", "--recursive", "--force"],
        ["git", "submodule", "foreach", "--recursive", "git", "reset", "--hard"],
      ]
    ]
    cloudlog.info("git submodule update success: %s", '\n'.join(r))

    # Only checkouts with LFS files need a client, so release updates don't depend on git-lfs
    if run(["git", "ls-files", ":(attr:filter=lfs)"], OVERLAY_MERGED):
      lfs = os.path.join(OVERLAY_MERGED, "tools/lfs.sh")
      run([lfs, "pull"] if os.path.isfile(lfs) else ["git", "lfs", "pull"], OVERLAY_MERGED)


    # TODO: show agnos download progress
    if AGNOS:
      handle_agnos_update()

    # Create the finalized, ready-to-swap update
    self.params.put("UpdaterState", "finalizing update...", block=True)
    finalize_update()
    cloudlog.info("finalize success!")


def main() -> None:
  # own process group, so manager also stops git gc's children
  os.setpgrp()
  params = Params()

  if params.get_bool("DisableUpdates"):
    cloudlog.warning("updates are disabled by the DisableUpdates param")
    # Stay resident instead of exiting: manager respawns us within a second
    # otherwise, and every respawn is a full interpreter start that burns CPU
    # (observed ~2 respawns/s pinning multiple cores on mici offroad).
    # Automatic periodic updates stay off, but user-triggered cycles from the
    # software screens still work (see manual_update_loop). UpdaterCurrent-
    # Description/UpdaterTargetBranch are CLEAR_ON_MANAGER_START, so populate
    # them once here or the panel shows empty values until first check.
    try:
      updater = Updater()
      updater.set_params(False, 0, None)
    except Exception:
      cloudlog.exception("failed to populate updater display params")
      updater = Updater()
    manual_update_loop(params, updater)
    cloudlog.info("updates re-enabled, continuing startup")

  with open(LOCK_FILE, 'w') as ov_lock_fd:
    try:
      fcntl.flock(ov_lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
      raise RuntimeError("couldn't get overlay lock; is another instance running?") from e

    # Check if we just performed an update
    if Path(os.path.join(STAGING_ROOT, "old_openpilot")).is_dir():
      cloudlog.event("update installed")

    if not params.get("InstallDate"):
      t = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
      params.put("InstallDate", t, block=True)

    updater = Updater()
    update_failed_count = 0 # TODO: Load from param?
    wait_helper = WaitTimeHelper()

    # invalidate old finalized update
    set_consistent_flag(False)

    # set initial state
    params.put("UpdaterState", "idle", block=True)

    # Run the update loop
    first_run = True
    while True:
      wait_helper.ready_event.clear()

      # Attempt an update
      exception = None
      try:
        # TODO: reuse overlay from previous updated instance if it looks clean
        cleanup_device_tree()
        init_overlay()

        # ensure we have some params written soon after startup
        updater.set_params(False, update_failed_count, exception)

        # A cold boot has no RTC battery and NTP can be unreachable on a
        # walled network. Bootstrap the clock from HTTP Date headers so the
        # gate below is not skipped and TLS against github works.
        try:
          sync_system_time_http()
        except Exception:
          cloudlog.exception("updated: http time sync failed")

        if not system_time_valid() or first_run:
          first_run = False
          wait_helper.sleep(60)
          continue

        update_failed_count += 1

        # check for update
        params.put("UpdaterState", "checking...", block=True)
        updater.check_for_update()

        # download update
        last_fetch = params.get("UpdaterLastFetchTime")
        timed_out = last_fetch is None or (datetime.datetime.now(datetime.UTC).replace(tzinfo=None) - last_fetch > datetime.timedelta(days=3))
        user_requested_fetch = wait_helper.user_request == UserRequest.FETCH
        if params.get_bool("NetworkMetered") and not timed_out and not user_requested_fetch:
          cloudlog.info("skipping fetch, connection metered")
        elif wait_helper.user_request == UserRequest.CHECK:
          cloudlog.info("skipping fetch, only checking")
        else:
          updater.fetch_update_with_retry()
          write_time_to_param(params, "UpdaterLastFetchTime")
        update_failed_count = 0
      except subprocess.CalledProcessError as e:
        cloudlog.event(
          "update process failed",
          cmd=e.cmd,
          output=e.output,
          returncode=e.returncode
        )
        exception = f"command failed: {e.cmd}\n{e.output}"
        OVERLAY_INIT.unlink(missing_ok=True)
      except Exception as e:
        cloudlog.exception("uncaught updated exception, shouldn't happen")
        exception = str(e)
        OVERLAY_INIT.unlink(missing_ok=True)

      try:
        params.put("UpdaterState", "idle", block=True)
        update_successful = (update_failed_count == 0)
        updater.set_params(update_successful, update_failed_count, exception)
      except Exception:
        cloudlog.exception("uncaught updated exception while setting params, shouldn't happen")

      # infrequent attempts if we successfully updated recently
      wait_helper.user_request = UserRequest.NONE
      wait_helper.sleep(5*60 if update_failed_count > 0 else 1.5*60*60)


if __name__ == "__main__":
  main()
