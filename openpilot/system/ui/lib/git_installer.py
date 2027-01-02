"""Install openpilot from any git repository or installer URL.

Toyota library for the AGNOS setup wizard (also mirrored by
tools/release/install.sh): install arbitrary "owner/branch" targets from real
git repositories, custom/third-party domains, or comma's installer service:

  build_install_plan() — resolve a user supplied target into an ordered list
                         of attempts:
                           * "owner/branch" shorthand -> probe known hosts
                             (cnb/gitee/gitcode/gitlab/.../github) for
                             owner/<repo>@branch, then fall back to
                             https://installer.comma.ai/<owner>/<branch>
                           * full git URL / custom domain -> clone directly
                             (github retries through gh-proxy), then try the
                             same URL as an installer download, then
                             installer.comma.ai/<owner>/<repo> if derivable
  install_from_git()   — git clone --depth=1 → submodules → LFS assets →
                         validate → replace /data/openpilot (old tree backed
                         up) → write /data/continue.sh
  download_installer() — fetch an AGNOS installer ELF (upstream setup flow,
                         https://installer.comma.ai/<owner>/<repo>) into
                         /tmp/installer with gh-proxy redirect rewriting

Pure stdlib; no hardware/UI dependencies so it can run inside the setup
zipapp. The callers own the user-facing status texts; this module reports
phase keys and raises GitInstallError.
"""
import os
import pwd
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

# websetup runs as root with a minimal PATH that does not include the venv bin
# dir, so `git lfs` cannot find git-lfs there. Make it discoverable directly.
# Note: git-lfs is a git subcommand and does NOT accept `-C`, so it is only used
# for presence detection; all LFS calls go through `git -C <dir> lfs ...`.
if not shutil.which("git-lfs") and os.path.isfile("/usr/local/venv/bin/git-lfs"):
  os.environ["PATH"] = os.environ.get("PATH", "") + os.pathsep + "/usr/local/venv/bin"
_GIT_LFS = shutil.which("git-lfs")

# Abort stalled git HTTP transfers (cnb.cool packs, gh-proxy upload-pack hangs)
# instead of blocking forever on a dead connection.
GIT_HTTP_OPTS = ("-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=30")

KNOWN_GIT_HOSTS = (
  "cnb.cool",
  "gitee.com",
  "gitcode.com",
  "gitcode.net",
  "jihulab.com",
  "atomgit.com",
  "codeup.aliyun.com",
  "git.code.tencent.com",
  "gitlvb.teallvbs.xyz",
  "codeberg.org",
  "gitlab.com",
  "gitea.com",
  "bitbucket.org",
  "github.com",
)
GIT_REPO_HOSTS = tuple(f"https://{host}" for host in KNOWN_GIT_HOSTS) + ("https://gitclone.com/github.com",)
# a short "owner/branch" target is probed against every host x repo-name pair;
# first hit wins (host order is the priority). Entries may carry a path
# prefix (gitclone.com is a caching proxy: https://gitclone.com/<host>/...).
GIT_REPO_NAMES = (
  "openpilot",
  "zoompilot",
  "sunnypilot",
  "dragonpilot",
  "FrogPilot",
  "StarPilot",
  "IQ.Pilot",
)
# gh-proxy only mirrors github.com traffic; other hosts are always direct.
GH_PROXY_PREFIX = "https://gh-proxy.com/"
GH_PROXY_HOSTS = ("github.com", "www.github.com")
INSTALLER_BASE_URL = "https://installer.comma.ai/"
SHORTHAND_RE = re.compile(r"^([^/.:@\s]+)/([^/:\s]+)$")

INSTALL_PATH = "/data/openpilot"
TMP_PATH = "/data/tmppilot"
BACKUP_PATH = "/data/safe_test/old_openpilot_git_install"
CONTINUE_PATH = "/data/continue.sh"
PROBE_TIMEOUT = 8.0
# 2025-01-01: git/TLS fail on an invalid RTC (fresh device after power loss).
MIN_VALID_TIME = 1735689600

LFS_POINTER_PROBES = (
  "openpilot/selfdrive/assets/fonts/Inter-Regular.ttf",
  "openpilot/selfdrive/assets/fonts/OpFont-Regular.otf",
)
# Transient CDN / smart-HTTP failures are common during LFS downloads. Keep the
# full stderr on disk so the web/screen setup wizard can show a real diagnosis
# even though /data/tmppilot is cleaned up between attempts.
LFS_ERROR_LOG = "/tmp/carrot_lfs_error.log"
LFS_PULL_ATTEMPTS = 3
LFS_SUBMODULE_ATTEMPTS = 2


class GitInstallError(Exception):
  def __init__(self, kind: str, detail: str = ""):
    super().__init__(f"{kind}: {detail}" if detail else kind)
    self.kind = kind
    self.detail = detail


def record_lfs_error(message: str) -> str:
  """Persist full LFS failure details outside /data/tmppilot."""
  text = (message or "").strip()[-8000:]
  try:
    with open(LFS_ERROR_LOG, "w", encoding="utf-8") as f:
      f.write(text + "\n")
  except OSError:
    pass
  return text


def clean_target(target: str) -> str:
  """Strip whitespace, quotes and a pasted `git clone ` prefix."""
  t = (target or "").strip().strip("\"'")
  if t.startswith("git clone "):
    t = t[len("git clone "):].strip()
  return t


def is_domain_like(text: str) -> bool:
  """True for `host.tld...`, `localhost...` or a bare IPv4 host/path."""
  first = text.split("/", 1)[0]
  if not first or " " in first:
    return False
  return "." in first or first == "localhost" or bool(re.match(r"^\d{1,3}(\.\d{1,3}){3}$", first))


def normalize_repo_url(text: str) -> str:
  """Turn a URL / domain/path / git@host:path into an https clone URL."""
  t = clean_target(text)
  m = re.match(r"^[^@\s]+@([^:\s]+):(.+)$", t)
  if m:  # git@github.com:owner/repo.git
    return f"https://{m.group(1)}/{m.group(2).lstrip('/')}"
  if "://" not in t:
    t = "https://" + t.lstrip("/")
  parsed = urlparse(t)
  if parsed.scheme in ("http", "https", "ssh", "git"):
    if parsed.scheme in ("ssh", "git"):
      netloc = parsed.netloc.split("@")[-1].split(":")[0]
      t = f"https://{netloc}{parsed.path}"
    return t.rstrip("/")
  return t


def _host_of(url: str) -> str:
  try:
    return (urlparse(url).hostname or "").lower()
  except ValueError:
    return ""


def _installer_url_from_path(url: str) -> str | None:
  """Derive https://installer.comma.ai/<owner>/<repo> from a repo URL."""
  path = urlparse(url).path.strip("/")
  if not path:
    return None
  parts = [p for p in path.split("/") if p]
  if parts and parts[-1].endswith(".git"):
    parts[-1] = parts[-1][:-4]
  if len(parts) >= 2:
    return f"{INSTALLER_BASE_URL}{parts[0]}/{parts[1]}"
  return None


def _target_to_attempt(target: str, branch: str | None) -> list[tuple[str, str, str | None]]:
  """Resolve a single cleaned target into ordered zero/one-hop attempts."""
  shorthand = SHORTHAND_RE.match(target)
  # `owner/branch` shorthand; if it ends in .git or the first segment is a
  # domain-like host it's a repo URL/domain instead.
  if shorthand and not target.endswith(".git") and not is_domain_like(target):
    owner, ref = shorthand.group(1), shorthand.group(2)
    clone_url = resolve_git_repo(owner, ref)
    plan: list[tuple[str, str, str | None]] = []
    if clone_url:
      plan.append(("git", clone_url, ref))
    plan.append(("installer", f"{INSTALLER_BASE_URL}{owner}/{ref}", None))
    return plan

  if not ("/" in target or is_domain_like(target) or target.endswith(".git")):
    return []

  url = normalize_repo_url(target)
  host = _host_of(url)
  if host == "installer.comma.ai":
    # Explicit installer.comma.ai URL/domain: skip git, download the installer directly.
    return [("installer", url, None)]
  plan = [("git", url, branch)]
  if host not in GH_PROXY_HOSTS and host not in KNOWN_GIT_HOSTS:
    # custom third-party domain: it may serve an installer directly
    plan.append(("installer", url, None))
  fallback = _installer_url_from_path(url)
  if fallback and fallback != url and urlparse(fallback).netloc == "installer.comma.ai":
    plan.append(("installer", fallback, None))
  return plan


def build_install_plan(target: str, branch: str | None = None) -> list[tuple[str, str, str | None]]:
  """Return ordered (kind, url, branch) install attempts for a user target.

  kind is "git" (install_from_git) or "installer" (download_installer, the
  upstream installer.comma.ai ELF flow). Returns an empty list only for
  unusable input.
  """
  t = clean_target(target)
  if not t:
    return []
  # Already an explicit installer.comma.ai URL/domain? Keep the user's URL.
  plan: list[tuple[str, str, str | None]] = []
  for attempt in _target_to_attempt(t, branch):
    if attempt not in plan:
      plan.append(attempt)
  return plan


def resolve_git_repo(owner: str, branch: str, repo_names: tuple[str, ...] = GIT_REPO_NAMES) -> str | None:
  """Return a clone URL where owner/<one of repo_names>@branch exists, or None.

  All host x repo-name candidates are probed in parallel; candidate order is
  the priority (see GIT_REPO_HOSTS; the bare github.com entry is also probed
  via gh-proxy).
  """
  # git ls-remote over HTTPS fails certificate validation on an RTC-less
  # device (clock at 1970), which silently made EVERY probe fail. Sync the
  # clock first.
  sync_clock()

  candidates: list[str] = []
  for host in GIT_REPO_HOSTS:
    for name in repo_names:
      url = f"{host}/{owner}/{name}.git"
      candidates.append(url)
      if _host_of(url) in GH_PROXY_HOSTS:
        candidates.append(GH_PROXY_PREFIX + url)

  def probe(url: str) -> bool:
    try:
      result = subprocess.run(
        ["git", "ls-remote", "--exit-code", url, f"refs/heads/{branch}"],
        timeout=PROBE_TIMEOUT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
      return result.returncode == 0
    except Exception:
      return False

  with ThreadPoolExecutor(max_workers=len(candidates)) as pool:
    for url, found in zip(candidates, pool.map(probe, candidates), strict=True):
      if found:
        return url
  return None


def sync_clock() -> None:
  """Best-effort HTTP-date clock sync (HTTPS validation itself needs a valid clock)."""
  if time.time() >= MIN_VALID_TIME:  # noqa: TID251 — wall-clock check is the whole point
    return
  for url in ("http://www.qq.com", "http://www.baidu.com", "http://github.com"):
    try:
      request = urllib.request.Request(url, method="HEAD")
      with urllib.request.urlopen(request, timeout=5) as response:
        http_date = response.headers.get("date")
      if http_date:
        subprocess.run(["sudo", "date", "-s", http_date], capture_output=True, timeout=10)
        if time.time() >= MIN_VALID_TIME:  # noqa: TID251 — wall-clock check is the whole point
          return
    except Exception:
      continue


def _cancelled(cancel) -> bool:
  return cancel is not None and cancel.is_set()


def _check_cancel(cancel) -> None:
  if _cancelled(cancel):
    raise GitInstallError("cancelled", "")


def discard_partial_install() -> None:
  """Remove the staging clone left behind by an aborted / cancelled install."""
  shutil.rmtree(TMP_PATH, ignore_errors=True)


# C3's tici_defconfig has no CONFIG_PROC_CHILDREN, so /proc/<tid>/children cannot
# be used to reach git-remote-https / index-pack / submodule--helper grandchildren.
# Every spawned git process gets its own session (process group), and kill_active_subprocesses
# kills the whole group from websetup's cancel / watchdog path.
_ACTIVE_PROCS: set[subprocess.Popen] = set()
_ACTIVE_PROCS_LOCK = threading.Lock()


def _track_proc(proc: subprocess.Popen) -> None:
  with _ACTIVE_PROCS_LOCK:
    _ACTIVE_PROCS.add(proc)


def _untrack_proc(proc: subprocess.Popen) -> None:
  with _ACTIVE_PROCS_LOCK:
    _ACTIVE_PROCS.discard(proc)


def track_process(proc: subprocess.Popen) -> None:
  """Register an externally spawned Popen (spawned with start_new_session=True)."""
  _track_proc(proc)


def untrack_process(proc: subprocess.Popen) -> None:
  """Unregister a Popen previously registered via track_process()."""
  _untrack_proc(proc)


def _kill_proc_group(proc: subprocess.Popen) -> None:
  try:
    os.killpg(proc.pid, signal.SIGKILL)
  except (OSError, AttributeError):  # AttributeError: no killpg on Windows test hosts
    try:
      proc.kill()
    except OSError:
      pass


def kill_active_subprocesses() -> None:
  """Kill all git subprocesses and their descendants started by this module."""
  with _ACTIVE_PROCS_LOCK:
    procs = list(_ACTIVE_PROCS)
    _ACTIVE_PROCS.clear()
  for proc in procs:
    _kill_proc_group(proc)


def _run_cancellable(cmd: list[str], cancel=None, timeout: float | None = None, env=None):
  """subprocess.run replacement that can be interrupted through `cancel` (Event)."""
  proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, errors="replace", start_new_session=True, env=env)
  _track_proc(proc)
  deadline = None if timeout is None else time.time() + timeout
  try:
    while True:
      try:
        out, err = proc.communicate(timeout=0.2)
        break
      except subprocess.TimeoutExpired:
        if _cancelled(cancel):
          kill_active_subprocesses()
          proc.communicate()
          raise GitInstallError("cancelled", "")
        if deadline is not None and time.time() > deadline:
          _kill_proc_group(proc)
          proc.communicate()
          raise
  finally:
    _untrack_proc(proc)
  _check_cancel(cancel)
  return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def _stream_progress(cmd: list[str], on_progress=None, cancel=None) -> None:
  """Run a git command, parsing its --progress output into percentages."""
  try:
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            text=True, errors="replace", start_new_session=True)
  except FileNotFoundError as e:
    raise GitInstallError("git_missing", str(e)) from e
  assert proc.stderr is not None
  _track_proc(proc)
  if cancel is not None:
    def _watch() -> None:
      while proc.poll() is None:
        if cancel.is_set():
          kill_active_subprocesses()
          return
        cancel.wait(0.2)
    threading.Thread(target=_watch, daemon=True).start()
  err_tail: list[str] = []
  try:
    for line in proc.stderr:
      # "Receiving objects:  34% (1234/3600)" etc. (git rewrites the line with \r)
      if on_progress is not None:
        for token in line.split("\r"):
          m = re.search(r":\s+(\d{1,3})%", token)
          if m:
            on_progress(int(m.group(1)))
      if "fatal:" in line or "error:" in line or "error " in line:
        err_tail.append(line.strip())
        err_tail = err_tail[-6:]
    returncode = proc.wait()
  finally:
    _untrack_proc(proc)
  if _cancelled(cancel):
    raise GitInstallError("cancelled", "")
  if returncode != 0:
    detail = f"exit {returncode}: {' '.join(cmd[-4:])}"
    if err_tail:
      detail += " | " + " / ".join(err_tail)
    raise GitInstallError("git_failed", detail)


def _lfs_git_env() -> dict[str, str]:
  """Propagate git low-speed timeouts to git-lfs and every git child it spawns."""
  env = os.environ.copy()
  try:
    base = max(0, int(env.get("GIT_CONFIG_COUNT", "0")))
  except ValueError:
    base = 0
  for i, (key, value) in enumerate((("http.lowSpeedLimit", "1000"), ("http.lowSpeedTime", "30"))):
    env[f"GIT_CONFIG_KEY_{base + i}"] = key
    env[f"GIT_CONFIG_VALUE_{base + i}"] = value
  env["GIT_CONFIG_COUNT"] = str(base + 2)
  return env


def _run_lfs_with_heartbeat(cmd: list[str], cancel=None, timeout: float = 1800,
                            on_status=None, on_progress=None):
  """Run a long LFS pull with low-speed timeouts and periodic status/progress heartbeats."""
  if on_status is not None:
    on_status("lfs")
  if on_progress is not None:
    on_progress(0)
  done = threading.Event()
  beat_lock = threading.Lock()

  def _beat() -> None:
    pct = 0
    next_at = time.monotonic() + 20
    while not done.is_set():
      if _cancelled(cancel):
        return
      if done.wait(0.2):
        break
      if done.is_set():
        break
      if time.monotonic() >= next_at:
        next_at += 20
        pct = min(90, pct + 5)
        with beat_lock:
          if done.is_set() or _cancelled(cancel):
            break
          if on_status is not None:
            on_status("lfs")
          if on_progress is not None:
            on_progress(pct)

  beat = threading.Thread(target=_beat, daemon=True)
  beat.start()
  try:
    return _run_cancellable(cmd, cancel=cancel, timeout=timeout, env=_lfs_git_env())
  finally:
    done.set()
    beat.join(timeout=2)
    with beat_lock:  # guarantee no callback can write status after this returns
      pass


def _clone_cmd(clone_url: str, branch: str | None, use_proxy: bool) -> list[str]:
  cmd = ["git", *GIT_HTTP_OPTS]
  if use_proxy:
    cmd += ["-c", f"url.{GH_PROXY_PREFIX}https://github.com/.insteadOf=https://github.com/"]
  cmd += ["clone", "--progress", clone_url, "--depth=1"]
  if branch:
    cmd += ["-b", branch]
  cmd.append(TMP_PATH)
  return cmd


def install_from_git(clone_url: str, branch: str | None = None, on_status=None, on_progress=None,
                     cancel=None) -> None:
  """Clone + submodules + LFS + validate + replace /data/openpilot + continue.sh.

  Raises GitInstallError(kind, detail) on failure. on_status receives phase
  keys ("clone" | "submodules" | "lfs" | "install"); on_progress receives 0-100.
  `cancel` is an optional threading.Event: when set, running git children are
  killed and GitInstallError("cancelled") is raised. The install directory is
  never touched once cancelled (call discard_partial_install() to clean up).
  """
  _check_cancel(cancel)
  sync_clock()
  _check_cancel(cancel)
  try:
    os.unlink(LFS_ERROR_LOG)
  except OSError:
    pass

  if on_status is not None:
    on_status("clone")
  if on_progress is not None:
    on_progress(0)
  github = _host_of(clone_url) in GH_PROXY_HOSTS
  # Smart-HTTP servers (cnb.cool in particular) occasionally drop a large pack
  # stream mid-transfer (invalid index-pack output / HTTP EOF / low speed).
  # Retry from a clean TMP_PATH so users do not have to mirror repos manually.
  last_err: GitInstallError | None = None
  for attempt in range(1 if github else 3):
    if attempt and on_progress is not None:
      on_progress(0)
    shutil.rmtree(TMP_PATH, ignore_errors=True)
    try:
      _stream_progress(_clone_cmd(clone_url, branch, use_proxy=False), on_progress, cancel=cancel)
      last_err = None
      break
    except GitInstallError as e:
      if e.kind == "cancelled":
        raise
      last_err = e
  if last_err is not None:
    if not github:
      raise GitInstallError("clone_failed", last_err.detail) from last_err
    # GitHub direct failed: retry through gh-proxy and persist the rewrite
    # for submodules inside the repo.
    if on_status is not None:
      on_status("proxy")
    shutil.rmtree(TMP_PATH, ignore_errors=True)
    try:
      _stream_progress(_clone_cmd(clone_url, branch, use_proxy=True), on_progress, cancel=cancel)
    except GitInstallError as e2:
      if e2.kind == "cancelled":
        raise
      raise GitInstallError("clone_failed", e2.detail) from e2
    _run_cancellable(["git", "-C", TMP_PATH, "config",
                      f"url.{GH_PROXY_PREFIX}https://github.com/.insteadOf", "https://github.com/"],
                     cancel=cancel)

  _check_cancel(cancel)
  if os.path.isfile(os.path.join(TMP_PATH, ".gitmodules")):
    if on_status is not None:
      on_status("submodules")
    if on_progress is not None:
      on_progress(0)
    submodule_cmd = ["git", *GIT_HTTP_OPTS, "-C", TMP_PATH, "submodule", "update", "--init",
                     "--progress", "--depth=1", "--recursive"]
    for attempt in range(3):
      if attempt > 0 and on_progress is not None:
        on_progress(0)
      try:
        _stream_progress(submodule_cmd, on_progress, cancel=cancel)
        break
      except GitInstallError as e:
        if e.kind == "cancelled":
          raise
        if attempt == 2:
          raise GitInstallError("submodule_failed", e.detail) from e

  _check_cancel(cancel)
  # LFS assets: fonts/models are pointer files until pulled (submodules too).
  # `git-lfs` is a git subcommand and rejects `-C`; always invoke via `git -C`.
  has_pointers = any(os.path.isfile(os.path.join(TMP_PATH, probe)) for probe in LFS_POINTER_PROBES)
  if not _GIT_LFS:
    if has_pointers:
      raise GitInstallError("lfs_failed", "未检测到 git-lfs，无法拉取 LFS 资源，请安装 git-lfs 后重试")
  else:
    lfs_files = ""
    lfs_error = ""
    try:
      _run_cancellable(["git", "-C", TMP_PATH, "lfs", "install", "--local"], cancel=cancel)
      result = _run_cancellable(["git", "-C", TMP_PATH, "lfs", "ls-files"], cancel=cancel, timeout=60)
      if result.returncode != 0:
        lfs_error = (result.stderr or "").strip()[-200:] or f"exit {result.returncode}"
      else:
        lfs_files = result.stdout.strip()
    except Exception as e:
      _check_cancel(cancel)
      lfs_error = str(e)[:200]
    if lfs_error and has_pointers:
      record_lfs_error(lfs_error)
      raise GitInstallError("lfs_failed", f"未检测到 git-lfs，无法拉取 LFS 资源：{lfs_error}")
    if lfs_files:
      def _lfs_pull(step: str, cmd: list[str], attempts: int) -> None:
        detail = ""
        for attempt in range(attempts):
          _check_cancel(cancel)
          if attempt and on_progress is not None:
            on_progress(0)
          try:
            result = _run_lfs_with_heartbeat(cmd, cancel=cancel, timeout=1800,
                                             on_status=on_status, on_progress=on_progress)
          except GitInstallError as e:
            if e.kind == "cancelled":
              raise
            detail = e.detail
            continue
          except Exception as e:
            _check_cancel(cancel)
            detail = str(e)
            continue
          if result.returncode == 0:
            return
          detail = (result.stderr or "").strip() or f"exit {result.returncode}"
        record_lfs_error(f"{step} failed after {attempts} attempts:\n{detail}")
        raise GitInstallError("lfs_failed",
                              f"{step} 失败（重试 {attempts} 次）：{detail[-400:]}；详见 {LFS_ERROR_LOG}")

      _lfs_pull("git lfs pull", ["git", "-C", TMP_PATH, "lfs", "pull"], LFS_PULL_ATTEMPTS)
      # submodule LFS pull used to ignore its return code, silently leaving
      # submodule fonts/models as pointer files.
      _lfs_pull("submodule git lfs pull", ["git", "-C", TMP_PATH, "submodule", "foreach", "--recursive",
                                           "git", "lfs", "pull"], LFS_SUBMODULE_ATTEMPTS)

  _check_cancel(cancel)
  # validate the tree before touching the current install
  if not os.path.isfile(os.path.join(TMP_PATH, "launch_openpilot.sh")):
    raise GitInstallError("not_openpilot", "launch_openpilot.sh missing")
  for probe in LFS_POINTER_PROBES:
    probe_path = os.path.join(TMP_PATH, probe)
    if os.path.isfile(probe_path):
      with open(probe_path, "rb") as f:
        if f.read(30).startswith(b"version https://git-lfs"):
          msg = f"{probe} is still a pointer file"
          record_lfs_error(msg)
          raise GitInstallError("lfs_failed", msg)

  # point of no return: from here the live install is replaced
  _check_cancel(cancel)
  if on_status is not None:
    on_status("install")
  if on_progress is not None:
    on_progress(0)
  try:
    os.makedirs(os.path.dirname(BACKUP_PATH), exist_ok=True)
    if os.path.isdir(INSTALL_PATH):
      shutil.rmtree(BACKUP_PATH, ignore_errors=True)
      os.rename(INSTALL_PATH, BACKUP_PATH)
    os.rename(TMP_PATH, INSTALL_PATH)
    for name in os.listdir(INSTALL_PATH):
      if name.startswith("launch_") and name.endswith(".sh"):
        os.chmod(os.path.join(INSTALL_PATH, name), 0o755)
    # websetup runs as root, but launch_chffrplus.sh / scons / manager run as
    # comma. Leave the installed tree owned by comma, otherwise the launch
    # script cannot create submodule symlinks (ModuleNotFoundError: opendbc)
    # and scons cannot write build artifacts (PermissionError: board/obj/version).
    _chown_for_comma(INSTALL_PATH)
  except OSError as e:
    raise GitInstallError("install_failed", str(e)) from e

  write_continue_sh()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
  def redirect_request(self, req, fp, code, msg, headers, newurl):
    return None


def _proxied_url(url: str) -> str:
  host = _host_of(url)
  if host in ("raw.githubusercontent.com", "objects.githubusercontent.com",
              "codeload.github.com", "gist.githubusercontent.com"):
    return GH_PROXY_PREFIX + url
  return url


def download_installer(url: str, dest_path: str, headers: dict | None = None,
                       on_progress=None, timeout: float = 30.0, cancel=None) -> None:
  """Download an AGNOS installer ELF (upstream installer.comma.ai flow).

  Follows redirects manually so GitHub asset redirects go through gh-proxy;
  verifies the ELF magic before atomically replacing dest_path.
  Raises GitInstallError("download_failed" | "not_elf", detail).
  """
  sync_clock()
  headers = dict(headers or {})
  opener = urllib.request.build_opener(_NoRedirect)
  current = url
  tmp_path = dest_path + ".part"
  try:
    for _ in range(10):
      _check_cancel(cancel)
      req = urllib.request.Request(_proxied_url(current), headers=headers)
      try:
        response = opener.open(req, timeout=timeout)
        break
      except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308):
          location = e.headers.get("Location")
          if not location:
            raise
          current = urljoin(current, location)
          continue
        if e.code == 409:
          try:
            detail = e.read().decode("utf-8", "replace").strip()
          except Exception:
            detail = ""
          raise GitInstallError("download_failed", detail or "HTTP 409") from e
        raise GitInstallError("download_failed", f"HTTP {e.code}") from e
    else:
      raise GitInstallError("download_failed", "too many redirects")

    with response, open(tmp_path, "wb") as f:
      total = int(response.headers.get("content-length", 0) or 0)
      downloaded = 0
      while True:
        if _cancelled(cancel):
          raise GitInstallError("cancelled", "")
        chunk = response.read(65536)
        if not chunk:
          break
        f.write(chunk)
        downloaded += len(chunk)
        if total and on_progress is not None:
          on_progress(min(100, int(downloaded * 100 / total)))
      f.flush()
      os.fsync(f.fileno())
    with open(tmp_path, "rb") as f:
      if f.read(4) != b"\x7fELF":
        raise GitInstallError("not_elf", "")
    os.replace(tmp_path, dest_path)
    if on_progress is not None:
      on_progress(100)
  except GitInstallError:
    try:
      os.unlink(tmp_path)
    except OSError:
      pass
    raise
  except Exception as e:
    try:
      os.unlink(tmp_path)
    except OSError:
      pass
    raise GitInstallError("download_failed", str(e)[:200]) from e


def _chown_for_comma(path: str) -> None:
  """Best-effort recursive chown to the comma user (installer runs as root)."""
  try:
    pw = pwd.getpwnam("comma")
  except KeyError:
    return
  uid, gid = pw.pw_uid, pw.pw_gid
  if os.path.islink(path) or os.path.isfile(path):
    try:
      os.lchown(path, uid, gid)
    except OSError:
      pass
    return
  for root, dirs, files in os.walk(path, followlinks=False):
    for name in dirs + files:
      try:
        os.lchown(os.path.join(root, name), uid, gid)
      except OSError:
        pass
    try:
      os.lchown(root, uid, gid)
    except OSError:
      pass


def write_continue_sh() -> None:
  content = "#!/usr/bin/env bash\ncd /data/openpilot\nexec ./launch_openpilot.sh\n"
  tmp = CONTINUE_PATH + ".new"
  with open(tmp, "w", encoding="utf-8") as f:
    f.write(content)
  os.chmod(tmp, 0o755)
  os.replace(tmp, CONTINUE_PATH)
  _chown_for_comma(CONTINUE_PATH)
