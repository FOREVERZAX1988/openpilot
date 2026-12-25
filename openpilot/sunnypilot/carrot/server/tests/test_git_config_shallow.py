"""Shallow-safe fetch / branch listing ported from CP server/tests/test_git_config.py.

These exercise the real git_config command generators and the real tool dispatcher
against local bare repos (no network). They are intentionally separate from the
legacy skipped unittest suite in test_git_config.py.
"""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import types

import pytest

# Windows: openpilot.common.gpio imports fcntl at import time. Do not stub socket —
# the git helpers and aiohttp need real ones.
if os.name == "nt":
  sys.modules.setdefault("fcntl", types.SimpleNamespace(
    flock=lambda *args: None, lockf=lambda *args: None,
    LOCK_EX=2, LOCK_NB=4, LOCK_UN=8, LOCK_SH=1,
  ))

from openpilot.sunnypilot.carrot.server.services.git_config import (
  fetch_all_commands, fetch_branch_commands, shallow_remote_refs,
)


def git(repo, *args, check=True):
  proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
  if check:
    assert proc.returncode == 0, proc.stdout + proc.stderr
  return proc.stdout.strip() if check else proc


@pytest.fixture(autouse=True)
def isolated_git(monkeypatch):
  monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
  monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
  monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")


def checkout(tmp_path, branch="carrot-wip"):
  seed, remote, device = (tmp_path / name for name in ("seed", "origin.git", "device"))
  seed.mkdir()
  git(seed, "init", "-b", branch)
  git(seed, "config", "user.name", "Git repair test")
  git(seed, "config", "user.email", "test@example.invalid")
  (seed / "version.txt").write_text("old\n")
  git(seed, "add", "version.txt")
  git(seed, "commit", "-qm", "initial")
  git(tmp_path, "clone", "--bare", str(seed), str(remote))
  git(tmp_path, "clone", "--depth=1", "--branch", branch, remote.as_uri(), str(device))
  (seed / "version.txt").write_text("new\n")
  git(seed, "commit", "-qam", "update")
  git(seed, "push", str(remote), branch)
  return seed, remote, device


@pytest.fixture
def web_dispatcher(tmp_path, monkeypatch):
  """Load the real tool dispatcher without starting vehicle-only feature imports."""
  from openpilot.common import repo_update
  monkeypatch.setattr(repo_update, "LOCK_PATH", str(tmp_path / "repo.lock"))
  _, _, device = checkout(tmp_path)
  server_dir = Path(__file__).parents[1]
  base = "openpilot.sunnypilot.carrot.server.features"
  for name, directory in [(base, server_dir / "features"), (base + ".tools", server_dir / "features/tools")]:
    package = types.ModuleType(name)
    package.__path__ = [str(directory)]
    monkeypatch.setitem(sys.modules, name, package)
  hardware = types.ModuleType("openpilot.common.hardware")
  hardware.HARDWARE = types.SimpleNamespace(get_device_type=lambda: "tici")
  monkeypatch.setitem(sys.modules, hardware.__name__, hardware)
  loaded = {}
  for name in ("jobs", "actions", "dispatcher"):
    module_name = f"{base}.tools.{name}"
    spec = importlib.util.spec_from_file_location(module_name, server_dir / f"features/tools/{name}.py")
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, module_name, module)
    spec.loader.exec_module(module)
    loaded[name] = module
  dispatcher = loaded["dispatcher"]
  monkeypatch.setattr(dispatcher.jobs, "persist_changed", lambda: None)
  monkeypatch.setattr(dispatcher, "write_git_pull_time", lambda: None)
  monkeypatch.setattr(dispatcher, "clear_recovered_git_ref_error", lambda: None)
  real_run = subprocess.run
  commands = []

  def run(argv, **kwargs):
    if kwargs.get("cwd") == "/data/openpilot":
      kwargs["cwd"] = str(device)
      commands.append(argv)
    return real_run(argv, **kwargs)

  async def capture(argv, *, cwd, **kwargs):
    result = run(argv, cwd=cwd, timeout=kwargs["timeout"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return result.returncode, result.stdout + result.stderr

  async def stream(job, argv, *, cwd, **kwargs):
    rc, out = await capture(argv, cwd=cwd, **kwargs)
    dispatcher.jobs.append(job, out)
    return rc

  monkeypatch.setattr(subprocess, "run", run)
  monkeypatch.setattr(dispatcher.jobs, "capture_exec", capture)
  monkeypatch.setattr(dispatcher.jobs, "stream_exec", stream)
  return dispatcher, device, commands


def dispatch(dispatcher, api, action, **payload):
  if api == "job" and os.name == "nt":
    pytest.skip("job path runs bash -lc; Windows security policy blocks wsl.exe from that shell")
  if api == "job":
    job = {"id": "git-repair-test", "action": action, "payload": payload}
    asyncio.run(dispatcher.run_tool_job(job))
    return job["result"]
  response = asyncio.run(dispatcher.dispatch_sync(None, {"action": action, **payload}))
  return json.loads(response.text)


FETCH_ALL = ["git", "fetch", "--all", "--prune"]


def shallow_layout(device):
  """Depth-1 device on carrot-wip; upstream then adds a merge, a long side line and branches on/ahead of the new tip."""
  seed, remote = device.parent / "seed", device.parent / "origin.git"
  git(device, "config", "--replace-all", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")

  def commit(name):
    (seed / f"{name}.txt").write_text(f"{name}\n")
    git(seed, "add", f"{name}.txt")
    git(seed, "commit", "-qm", name)

  git(seed, "checkout", "-q", "-b", "long-line", "HEAD~1")
  for i in range(30):
    commit(f"long{i}")
  git(seed, "checkout", "-q", "-b", "feature", "carrot-wip")
  commit("feature")
  git(seed, "checkout", "-q", "carrot-wip")
  git(seed, "merge", "-q", "--no-ff", "-m", "merge feature", "feature")
  git(seed, "branch", "same-as-tip")
  git(seed, "branch", "mid", "HEAD~1")
  git(seed, "checkout", "-q", "-b", "ahead")
  commit("ahead")
  git(seed, "checkout", "-q", "carrot-wip")
  git(seed, "push", "-q", str(remote), "--all")
  fork = device.parent / "fork.git"
  git(device.parent, "clone", "-q", "--bare", str(remote), str(fork))
  git(device, "remote", "add", "fork", fork.as_uri())
  return seed, {"origin": remote, "fork": fork}, device


def run_steps(device, steps):
  for argv in steps:
    proc = subprocess.run(argv, cwd=device, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, (argv, proc.stdout + proc.stderr)


def has_ref(device, ref):
  return git(device, "rev-parse", "--verify", "--quiet", ref, check=False).returncode == 0


def missing_objects(device, seed, *branches):
  shas = "".join(git(seed, "rev-parse", branch) + "\n" for branch in branches)
  proc = subprocess.run(["git", "cat-file", "--batch-check"], cwd=device, input=shas, capture_output=True, text=True)
  return all(line.endswith(" missing") for line in proc.stdout.splitlines())


def push_commit(seed, remote, name):
  (seed / f"{name}.txt").write_text(f"{name}\n")
  git(seed, "add", f"{name}.txt")
  git(seed, "commit", "-qm", name)
  git(seed, "push", "-q", str(remote), "carrot-wip")


FOREIGN = ("long-line", "feature", "same-as-tip", "mid", "ahead")


def test_fetch_all_commands_keep_full_clone_command(tmp_path):
  _, remote, _ = checkout(tmp_path)
  full = tmp_path / "full"
  git(tmp_path, "clone", "-q", remote.as_uri(), str(full))
  for command in (FETCH_ALL, ["git", "fetch", "origin", "--prune", "--force"]):
    assert list(fetch_all_commands(str(full), command)) == [command]
  assert list(fetch_branch_commands(str(full), "origin", "never-fetched")) == []
  assert shallow_remote_refs(str(full)) is None


@pytest.mark.parametrize("upstream", ["origin", "fork", "detached"])
def test_fetch_all_commands_shallow_clone_fetches_only_tracked_upstreams(tmp_path, upstream):
  _, _, device = checkout(tmp_path)
  seed, remotes, _ = shallow_layout(device)
  head = git(device, "rev-parse", "HEAD")
  for name in remotes:
    git(device, "update-ref", f"refs/remotes/{name}/gone", head)
  if upstream == "detached":
    git(device, "checkout", "-q", "--detach")
  else:
    git(device, "config", "branch.carrot-wip.remote", upstream)

  run_steps(device, fetch_all_commands(str(device), FETCH_ALL))

  for name in remotes:
    assert not has_ref(device, f"refs/remotes/{name}/gone")
    assert not any(has_ref(device, f"refs/remotes/{name}/{foreign}") for foreign in FOREIGN)
  assert missing_objects(device, seed, "long-line", "ahead")
  tracked = "origin" if upstream == "detached" else upstream
  assert git(device, "rev-parse", f"refs/remotes/{tracked}/carrot-wip") == git(seed, "rev-parse", "carrot-wip")
  if upstream == "detached":
    assert git(device, "rev-parse", "HEAD") == head
    return
  git(device, "merge", "-q", "--ff-only", "@{upstream}")
  assert git(device, "rev-parse", "HEAD") == git(seed, "rev-parse", "carrot-wip")
  push_commit(seed, remotes[upstream], "next")
  git(device, "pull", "-q", "--ff-only")
  assert git(device, "rev-parse", "HEAD") == git(seed, "rev-parse", "carrot-wip")


@pytest.mark.parametrize("api", ["job", "sync"])
def test_web_branch_list_on_shallow_clone_lists_ls_remote_without_download(web_dispatcher, api):
  dispatcher, device, commands = web_dispatcher
  seed, remotes, _ = shallow_layout(device)
  result = dispatch(dispatcher, api, "git_branch_list")
  assert result["ok"], result
  assert FETCH_ALL not in commands
  advertised = {f"{name}/{line.split(chr(9))[1].removeprefix('refs/heads/')}"
                for name in remotes for line in git(device, "ls-remote", "--heads", name).splitlines()}
  assert len(advertised) == 12
  assert set(result["branches"]) == advertised | {"carrot-wip"}
  assert not has_ref(device, "refs/remotes/origin/long-line") and not has_ref(device, "refs/remotes/fork/ahead")
  assert missing_objects(device, seed, "long-line", "ahead")
  result = dispatch(dispatcher, api, "git_pull")
  assert result["ok"], result
  assert git(device, "rev-parse", "HEAD") == git(seed, "rev-parse", "carrot-wip")


@pytest.mark.parametrize("api", ["job", "sync"])
@pytest.mark.parametrize("branch", ["ahead", "same-as-tip"])
def test_web_checkout_never_fetched_branch_on_shallow_clone(web_dispatcher, api, branch):
  dispatcher, device, _ = web_dispatcher
  seed, remotes, _ = shallow_layout(device)
  result = dispatch(dispatcher, api, "git_checkout", branch=f"origin/{branch}", kind="remote", remote="origin", name=branch)
  assert result["ok"], result
  assert git(device, "branch", "--show-current") == branch
  assert git(device, "rev-parse", "HEAD") == git(seed, "rev-parse", branch)
  assert git(device, "rev-parse", "--abbrev-ref", "@{upstream}") == f"origin/{branch}"
  assert missing_objects(device, seed, "long-line")
  shallow = (device / ".git/shallow").read_text()
  if branch == "ahead":
    assert git(device, "rev-list", "--count", "HEAD") == "1"
  else:
    assert git(device, "rev-parse", "HEAD") not in shallow

  push_commit(seed, remotes["origin"], "while-away")
  result = dispatch(dispatcher, api, "git_checkout", branch="carrot-wip", kind="local", name="carrot-wip")
  assert result["ok"], result
  result = dispatch(dispatcher, api, "git_pull")
  assert result["ok"], result
  assert git(device, "rev-parse", "HEAD") == git(seed, "rev-parse", "carrot-wip")


@pytest.mark.parametrize("api", ["job", "sync"])
def test_web_repo_fetch_on_shallow_clone_restores_tracked_upstream(web_dispatcher, api):
  dispatcher, device, _ = web_dispatcher
  seed, remotes, _ = shallow_layout(device)
  git(device, "config", f"url.{remotes['origin'].as_uri()}.insteadOf", "https://github.com/ajouatom/openpilot.git")
  git(device, "update-ref", "-d", "refs/remotes/origin/carrot-wip")
  git(device, "update-ref", "refs/remotes/origin/gone", "HEAD")
  result = dispatch(dispatcher, api, "git_reset_repo_fetch")
  assert result["ok"], result
  assert git(device, "rev-parse", "refs/remotes/origin/carrot-wip") == git(seed, "rev-parse", "carrot-wip")
  assert not has_ref(device, "refs/remotes/origin/gone") and not has_ref(device, "refs/remotes/origin/long-line")
  assert missing_objects(device, seed, "long-line", "ahead")
  result = dispatch(dispatcher, api, "git_pull")
  assert result["ok"], result
  assert git(device, "rev-parse", "HEAD") == git(seed, "rev-parse", "carrot-wip")


def test_fetch_all_commands_switch_away_and_back_keeps_pull_working(tmp_path):
  seed, remote, device = checkout(tmp_path)
  git(device, "config", "--replace-all", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
  git(seed, "checkout", "-q", "-b", "X")
  (seed / "x.txt").write_text("x\n")
  git(seed, "add", "x.txt")
  git(seed, "commit", "-qm", "x")
  git(seed, "push", "-q", str(remote), "X")
  git(seed, "checkout", "-q", "carrot-wip")

  run_steps(device, fetch_all_commands(str(device), FETCH_ALL))
  assert not has_ref(device, "refs/remotes/origin/X")
  git(device, "merge", "-q", "--ff-only", "origin/carrot-wip")
  run_steps(device, fetch_branch_commands(str(device), "origin", "X"))
  git(device, "switch", "-q", "-c", "X", "--track", "origin/X")
  (seed / "version.txt").write_text("newer\n")
  git(seed, "commit", "-qam", "upstream moves while the device is on X")
  git(seed, "push", "-q", str(remote), "carrot-wip")
  run_steps(device, fetch_all_commands(str(device), FETCH_ALL))
  git(device, "switch", "-q", "carrot-wip")
  git(device, "merge", "-q", "--ff-only", "origin/carrot-wip")
  assert git(device, "rev-parse", "HEAD") == git(seed, "rev-parse", "carrot-wip")


@pytest.mark.parametrize("api", ["job", "sync"])
def test_web_repo_reset_on_shallow_clone_lists_server_branches_and_uses_current_tips(web_dispatcher, api):
  dispatcher, device, _ = web_dispatcher
  seed, remotes, _ = shallow_layout(device)
  git(device, "config", f"url.{remotes['origin'].as_uri()}.insteadOf", "https://github.com/ajouatom/openpilot.git")
  result = dispatch(dispatcher, api, "git_reset_repo_fetch")
  assert result["ok"], result
  server = {line.split("\t")[1].removeprefix("refs/heads/") for line in git(device, "ls-remote", "--heads", "origin").splitlines()}
  assert set(result["branches"]) == server
  git(device, "update-ref", "refs/remotes/origin/mid", git(device, "rev-parse", "HEAD"))
  for branch in ("ahead", "mid"):
    result = dispatch(dispatcher, api, "git_reset_repo_checkout", branch=branch)
    assert result["ok"], result
    assert git(device, "rev-parse", "HEAD") == git(seed, "rev-parse", branch)
