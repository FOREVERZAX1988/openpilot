#!/usr/bin/env bash

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
PYDEPS_DIR="/data/.pydeps"    # outside $DIR so overlay updates do not wipe pip deps
# Offline wheels tracked in the checkout. The device cannot reach pypi.org (TLS dies
# with SSL_ERROR_SYSCALL), so anything the fork needs at runtime ships here and is
# installed with --no-index. Same layout as CarrotPilot's third_party/wheels.
WHEEL_DIR="$DIR/third_party/wheels"
# Progress lines for the boot spinner (see start_boot_spinner): tail -f streams
# every appended line into the spinner's stdin, one per render frame.
BOOT_SPINNER_TEXT="/tmp/.boot_spinner_lines"

# AGNOS updates can drop /usr/local/venv/bin from PATH. Restore it so scons,
# pip and the venv Python wrappers are reachable.
export PATH="/usr/local/venv/bin:${PATH}"

source "$DIR/launch_env.sh"

# ---------------------------------------------------------------------------
# Shared helpers for Python path setup and dependency bootstrapping.
# AGNOS rootfs is read-only; pip deps are installed into $PYDEPS_DIR on first boot.
# ---------------------------------------------------------------------------
find_python() {
  local py="$1"
  command -v "$py" >/dev/null 2>&1 && echo "$py" && return 0
  command -v python3 >/dev/null 2>&1 && echo python3 && return 0
  return 1
}

setup_python_path() {
  local root="$1"
  local venv_site="/usr/local/venv/lib/python3.12/site-packages"
  local py_path="$root"
  [ -d "$venv_site" ] && py_path="$py_path:$venv_site"
  [ -d "$PYDEPS_DIR" ] && py_path="$py_path:$PYDEPS_DIR"
  echo "$py_path"
}

# Ensures pip is available and the requested module is importable.
# Explicitly close the flock fd when leaving a pip-install helper. Without this,
# long-lived children forked while the lock is held (notably updated.updated)
# inherit fd 200 and keep the advisory flock forever, deadlocking every later
# launcher restart on `flock 200`.
close_pip_lock() {
  exec 200>&- 2>/dev/null || true
}

# Installs pip bootstrap + target package into $PYDEPS_DIR if needed.
ensure_pip_dep() {
  local module="$1"
  local pydeps="$PYDEPS_DIR"
  local py=$(find_python python3.12) || return 1
  local py_path=$(setup_python_path "$DIR")
  local lockfile="/tmp/ensure_pip_dep_${module}.lock"

  # Fast path: skip import check if the package directory already exists.
  [ -d "$pydeps/$module" ] && return 0

  # Only one pip install at a time; concurrent calls from keep-alive loops
  # race on the same .pydeps directory and slow each other down.
  exec 200>"$lockfile"
  flock 200 || { close_pip_lock; return 1; }

  # Re-check after acquiring lock in case another instance just installed it.
  [ -d "$pydeps/$module" ] && { close_pip_lock; return 0; }

  if ! PYTHONPATH="$py_path" "$py" -c "import $module" 2>/dev/null; then
    [ -d "$pydeps" ] || mkdir -p "$pydeps" 2>/dev/null || { close_pip_lock; return 1; }
    if ! "$py" -c "import pip" 2>/dev/null; then
      # Device network cannot reach bootstrap.pypa.io, so prefer Aliyun mirror.
      curl -fsSL --max-time 20 "${GET_PIP_URL:-https://mirrors.aliyun.com/pypi/get-pip.py}" -o /tmp/get-pip.py 2>/dev/null && \
        "$py" /tmp/get-pip.py --target="$pydeps" --no-warn-script-location >> /tmp/bootstrap.log 2>&1 || true
    fi
    # The device cannot reach pypi.org (TLS dies with SSL_ERROR_SYSCALL); same reason
    # the get-pip bootstrap above prefers mirrors.aliyun.com. Override with PIP_INDEX_URL.
    local index_url="${PIP_INDEX_URL:-https://mirrors.aliyun.com/pypi/simple/}"
    local tmpdir=$(pip_scratch_dir)
    TMPDIR="$tmpdir" PYTHONPATH="$py_path" "$py" -m pip install --no-cache-dir --timeout 10 --retries 0 --index-url="$index_url" --target="$pydeps" "$module" >> /tmp/bootstrap.log 2>&1 || { close_pip_lock; return 1; }
    rm -rf "$tmpdir"/pip-* 2>/dev/null || true
  fi
  close_pip_lock
}

# Waits up to $1 seconds for a working DNS resolver. Returns 0 as soon as a
# known host resolves, 1 on timeout. Prevents pip install races at early boot
# when systemd-resolved is still populating its cache.
wait_for_dns() {
  local timeout="${1:-60}"
  # Resolve the interpreter the same way the rest of the script does: a bare
  # "python3.12" is not guaranteed to be on PATH at early boot, and a missing
  # command would report DNS failure forever instead of probing it.
  local py="${PY:-}"
  [ -n "$py" ] || py=$(find_python python3.12) || py=python3
  local waited=0
  while [ "$waited" -lt "$timeout" ]; do
    if "$py" -c "import socket; socket.getaddrinfo('mirrors.aliyun.com', None)" 2>/dev/null; then
      return 0
    fi
    sleep 1
    waited=$((waited + 1))
  done
  return 1
}

# Scratch space for pip. AGNOS's $TMPDIR is a 150 MB tmpfs (/tmp), which is too small
# to unpack a wheel like opencv-python-headless (~35 MB packed, ~90 MB unpacked plus
# numpy): the install dies with ENOSPC before a single byte reaches $PYDEPS_DIR - that
# is what kept cv2 uninstalled. Scratch goes next to the target instead, where /data
# has room; fall back to $TMPDIR if that is not writable.
pip_scratch_dir() {
  local dir="${PIP_TMPDIR:-/data/.pip-tmp}"
  if mkdir -p "$dir" 2>/dev/null; then
    echo "$dir"
  else
    echo "${TMPDIR:-/tmp}"
  fi
}

# Maps an import name to a pip requirement. Only needed where the two differ:
# ensure_pip_deps probes with `import <name>` and then hands the same name to pip,
# which works for aiohttp/numpy/... but not for cv2 - the OpenCV wheel is called
# `opencv-python-headless`. Without this, xiaoge's V-ASM vision server never starts
# (see bootstrap_deps) and the failure is invisible.
pip_requirement_for() {
  case "$1" in
    cv2)
      # Single source of truth for the pin: xiaoge/requirements.txt in this repo.
      local pinned
      pinned=$(grep -m1 '^opencv-python-headless' \
        "$DIR/openpilot/sunnypilot/carrot/xiaoge/requirements.txt" 2>/dev/null)
      echo "${pinned:-opencv-python-headless}"
      ;;
    zmq)
      # zmq is the import name; pyzmq is the wheel. Probing with `import pyzmq`
      # always reported "missing", so bootstrap_deps never returned success and
      # the boot-time retry loop spun forever.
      echo "pyzmq"
      ;;
    serial)
      # `serial` is the import name; the wheel is pyserial. The updater's bundled
      # snapshot imports serial at module scope (system/hardware/tici/lpa.py), so a
      # missing pyserial makes the FIRST-BOOT updater die with ModuleNotFoundError
      # before it can install AGNOS. See ensure_updater_deps().
      echo "pyserial"
      ;;
    capnp)
      # `capnp` is the import name; the wheel is pycapnp (pinned: 2.2 leaks via
      # cyclic references, see pyproject.toml). Cereal imports it at module scope,
      # so a missing pycapnp crash-loops manager.py on a git-clone install.
      echo "pycapnp==2.1.0"
      ;;
    eigen)
      # `eigen` is the import name shipped by the comma-deps-eigen wheel
      # (header-only C++ Eigen: SConstruct/SConscripts read eigen.INCLUDE_DIR
      # for the Eigen include path). Missing it kills the very first SCons
      # read: "ModuleNotFoundError: No module named 'eigen'" at SConstruct:11.
      echo "comma-deps-eigen==3.4.0.post103"
      ;;
    shapely)
      # carrot navigation path resampling imports shapely at module scope.
      echo "shapely>=2.0"
      ;;
    *)
      echo "$1"
      ;;
  esac
}

# Ensures a list of pip packages are importable.
# More efficient than repeated ensure_pip_dep calls because a single pip
# invocation resolves the dependency graph once. Failures are propagated so
# that overlay updates cannot silently leave ai/webui without dependencies.
ensure_pip_deps() {
  local pydeps="$PYDEPS_DIR"
  local py=$(find_python python3.12) || return 1
  local py_path=$(setup_python_path "$DIR")
  local lockfile="/tmp/ensure_pip_deps.lock"
  shift 0

  exec 200>"$lockfile"
  flock 200 || { close_pip_lock; return 1; }

  # Fast path: one interpreter probes every module in a single import. N separate
  # `python -c` startups each pay C3 interpreter+venv init (~0.3s each), which
  # added ~15s to EVERY boot; the combined probe costs one interpreter (~3s, cv2
  # dominated). Only when the batch fails do we fall back to per-module probing
  # to name the culprits, so missing-package reporting is unchanged.
  local joined
  joined=$(printf '%s,' "$@")
  joined="${joined%,}"
  if PYTHONPATH="$py_path" "$py" -c "import $joined" 2>/dev/null; then
    close_pip_lock
    return 0
  fi

  local missing=()
  for module in "$@"; do
    if ! PYTHONPATH="$py_path" "$py" -c "import $module" 2>/dev/null; then
      missing+=("$module")
    fi
  done

  if [ ${#missing[@]} -eq 0 ]; then
    # Batch import failed but every module imports alone (e.g. a conflicting
    # module-level side effect); treat as satisfied rather than reinstalling.
    close_pip_lock
    return 0
  fi

  # pip gets the requirement names, not the import names (cv2 -> opencv-python-headless).
  local requirements=()
  for module in "${missing[@]}"; do
    requirements+=("$(pip_requirement_for "$module")")
  done

  echo "[ensure_pip_deps] missing: ${missing[*]} -> ${requirements[*]}; waiting for DNS..." >> /tmp/bootstrap.log
  if ! wait_for_dns 60; then
    echo "[ensure_pip_deps] DNS not ready after 60s; deferring install" >> /tmp/bootstrap.log
    # Must report failure, not success: the caller uses this status to decide
    # whether to keep retrying. Returning 0 here would look like "deps are fine"
    # and the packages would never be installed, leaving aid/webui crash-looping
    # until someone restarted the device by hand.
    close_pip_lock
    return 1
  fi

  [ -d "$pydeps" ] || mkdir -p "$pydeps" 2>/dev/null || { close_pip_lock; return 1; }
  if ! "$py" -c "import pip" 2>/dev/null; then
    curl -fsSL --max-time 20 "${GET_PIP_URL:-https://mirrors.aliyun.com/pypi/get-pip.py}" -o /tmp/get-pip.py 2>/dev/null && \
      "$py" /tmp/get-pip.py --target="$pydeps" --no-warn-script-location >> /tmp/bootstrap.log 2>&1 || { close_pip_lock; return 1; }
  fi

  # The device cannot reach pypi.org (TLS dies with SSL_ERROR_SYSCALL); same reason
  # the get-pip bootstrap below prefers mirrors.aliyun.com. Override with PIP_INDEX_URL.
  local index_url="${PIP_INDEX_URL:-https://mirrors.aliyun.com/pypi/simple/}"
  # --upgrade makes this a real repair path: a package directory left behind by an
  # interrupted download makes plain install report "already exists" and skip the
  # copy, so the import check would keep failing and the retry loop would spin.
  # --no-cache-dir keeps the wheel cache off the almost-full rootfs (90% used), and
  # TMPDIR moves pip's unpacking off the 150 MB tmpfs.
  local tmpdir=$(pip_scratch_dir)
  if ! TMPDIR="$tmpdir" PYTHONPATH="$py_path" "$py" -m pip install --no-cache-dir --timeout 10 --retries 0 --upgrade --index-url="$index_url" --target="$pydeps" "${requirements[@]}" >> /tmp/bootstrap.log 2>&1; then
    echo "[ensure_pip_deps] install failed; will retry on next keep_alive cycle" >> /tmp/bootstrap.log
    rm -rf "$tmpdir"/pip-* 2>/dev/null || true
    close_pip_lock
    return 1
  fi
  rm -rf "$tmpdir"/pip-* 2>/dev/null || true
  echo "[ensure_pip_deps] installed: ${requirements[*]}" >> /tmp/bootstrap.log
  close_pip_lock
}

# Probe form is "<import>" or "<import>; assert <expr>". The assertion matters: a# present-but-wrong package must count as missing. `import cv2` happily accepts a cv2
# built without dnn.readNetFromONNX, and that build cannot run xiaoge's inference -
# which is exactly how the vision path stayed silently dead. CarrotPilot asserts the
# same two properties.
python_package_ok() {
  local probe="$1"
  local py=$(find_python python3.12) || return 1
  local py_path=$(setup_python_path "$DIR")
  PYTHONPATH="$py_path" "$py" -c "import ${probe}" >/dev/null 2>&1
}

# Boot spinner: the same raylib loading screen manager's build.py uses (glow
# logo + progress bar), started early so the wheel-install phase shows visible
# progress instead of an apparently-frozen comma splash. spinner.py only needs
# pyray (AGNOS venv) and the checkout, so it runs before /data/.pydeps exists.
#
# Transport is `tail -f` on a plain file rather than a FIFO: FIFO opens block
# until both ends exist, which would hang the boot if spinner.py ever failed to
# start (no display, import error). tail keeps the pipe open forever, so the
# spinner's select() never sees EOF and nothing here can block: every step is
# best-effort and boot proceeds identically if the spinner never comes up.
start_boot_spinner() {
  [ -n "$BOOT_SPINNER_PID" ] && return 0
  local py=$(find_python python3.12) || return 0
  : > "$BOOT_SPINNER_TEXT" 2>/dev/null || return 0
  tail -f -n 0 "$BOOT_SPINNER_TEXT" 2>/dev/null | \
    PYTHONPATH="$(setup_python_path "$DIR")" "$py" "$DIR/openpilot/system/ui/spinner.py" \
    > /tmp/spinner.log 2>&1 &
  BOOT_SPINNER_PID=$!
  return 0
}

boot_spinner_text() {  # a message, rendered as wrapped text under the logo
  [ -n "$BOOT_SPINNER_PID" ] || return 0
  echo "$1" >> "$BOOT_SPINNER_TEXT" 2>/dev/null
  return 0
}

boot_spinner_progress() {  # cur/total rendered as the rounded progress bar
  [ -n "$BOOT_SPINNER_PID" ] || return 0
  local cur=$1 total=$2
  [ "$total" -gt 0 ] 2>/dev/null || return 0
  echo $((100 * cur / total)) >> "$BOOT_SPINNER_TEXT" 2>/dev/null
  return 0
}

stop_boot_spinner() {
  [ -n "$BOOT_SPINNER_PID" ] || return 0
  kill "$BOOT_SPINNER_PID" 2>/dev/null
  wait "$BOOT_SPINNER_PID" 2>/dev/null
  # tail exits on its own: the next appended line hits a pipe whose reader is
  # gone (SIGPIPE). No pkill needed - a pattern-based kill here risks catching
  # unrelated processes, which is exactly what a boot script must not do.
  echo "__stop__" >> "$BOOT_SPINNER_TEXT" 2>/dev/null
  rm -f "$BOOT_SPINNER_TEXT" 2>/dev/null
  BOOT_SPINNER_PID=""
  return 0
}

# Last-resort wheel install: unpack the wheel (it is a zip archive) straight
# into the target dir with the stdlib zipfile module - no pip involved. What
# this skips vs pip is only .dist-info metadata and entry-point scripts, which
# imports do not need; binary payloads (.so files) sit at the wheel root and
# land in place. Proven on-device 2026-11-02 when a crash-looping updater
# blocked pip's normal preconditions and zipfile extraction of jeepney revived
# it immediately.
install_wheel_unpacked() {
  local wheel="$1"   # absolute path to a .whl
  local pydeps="$2"  # target dir
  local py=$(find_python python3.12) || py=python3
  mkdir -p "$pydeps" 2>/dev/null || return 1
  "$py" -m zipfile -e "$wheel" "$pydeps/" >> /tmp/bootstrap.log 2>&1
}

# Installs one dependency from $WHEEL_DIR, preferring the bundled wheel over the
# network. Returns non-zero when the probe still fails afterwards, so callers can
# decide whether the package was required.
ensure_wheel_package() {
  local probe="$1"   # e.g. "cv2; assert cv2.__version__ == '4.13.0'"
  local req="$2"     # e.g. "opencv-python-headless==4.13.0.92"
  local pydeps="$PYDEPS_DIR"

  python_package_ok "$probe" && return 0
  [ -d "$WHEEL_DIR" ] || { echo "[wheels] $req: no $WHEEL_DIR; skipping" >> /tmp/bootstrap.log; return 1; }

  local py=$(find_python python3.12) || return 1
  local tmpdir=$(pip_scratch_dir)
  mkdir -p "$pydeps" 2>/dev/null || return 1

  # --no-deps is deliberate: these wheels only need numpy, and numpy must keep coming
  # from AGNOS. Letting pip resolve dependencies would also pull its own numpy into
  # $PYDEPS_DIR (observed: numpy 2.5.3 next to AGNOS's 2.5.1). CarrotPilot installs
  # the same wheels the same way.
  if TMPDIR="$tmpdir" "$py" -m pip install --no-cache-dir --no-index --no-deps --disable-pip-version-check \
       --find-links "$WHEEL_DIR" --target "$pydeps" "$req" >> /tmp/bootstrap.log 2>&1 \
     && python_package_ok "$probe"; then
    rm -rf "$tmpdir"/pip-* 2>/dev/null || true
    echo "[wheels] installed $req" >> /tmp/bootstrap.log
    return 0
  fi
  rm -rf "$tmpdir"/pip-* 2>/dev/null || true

  # pip failed (missing/corrupt pip, TMPDIR trouble, fresh image): unpack the
  # wheel directly. A wrong-but-present package can still pass afterwards, so
  # the probe below stays the arbiter either way. Wheel filenames are lowercase
  # (PEP 427) while req spelling is not (PyJWT), so normalize to lowercase -
  # the device glob is case-sensitive and PyJWT-* would silently miss pyjwt-*.
  local pkg="${req%%==*}" ver="${req##*==}"
  pkg=$(echo "${pkg//-/_}" | tr 'A-Z' 'a-z')
  local fallback
  for fallback in "$WHEEL_DIR"/${pkg}-*"${ver}"*.whl; do
    [ -f "$fallback" ] || continue
    install_wheel_unpacked "$fallback" "$pydeps" && \
      echo "[wheels] $req: pip path failed, unpacked $(basename "$fallback") directly" >> /tmp/bootstrap.log
    break
  done

  if python_package_ok "$probe"; then
    echo "[wheels] installed $req (after fallback)" >> /tmp/bootstrap.log
    return 0
  fi

  echo "[wheels] $req unavailable from $WHEEL_DIR; treated as optional" >> /tmp/bootstrap.log
  return 1
}

start_service() {
  local name="$1"
  local script="$2"
  local nice_level="${3:-0}"
  local logfile="/tmp/${name}.log"
  local root="$DIR"

  [ -f "$root/$script" ] || return 0
  local py="$PY"
  [ -n "$py" ] || py=$(find_python python3.12) || return 1
  local py_path="$PY_PATH"
  [ -n "$py_path" ] || py_path=$(setup_python_path "$root")

  local module="${script%.py}"
  module="${module//\//.}"
  # magic_wrapper.py execv()s /usr/comma/magic.py, so its cmdline no longer
  # contains "scripts.magic_wrapper". Match both names to prevent keep_alive
  # from spawning duplicate magic.py instances that fight for DRM master.
  if [ "$name" = "magic" ]; then
    pgrep -f "[p]ython.*(/usr/comma/magic.py|scripts[.]magic_wrapper)" >/dev/null 2>&1 && return 0
  else
    pgrep -f "[p]ython.*$module" >/dev/null 2>&1 && return 0
  fi
  echo "[$name] starting $(date)" >> "$logfile"
  # WEBUI_TLS 默认关闭（HTTP），避免自签名证书导致浏览器 ERR_SSL_PROTOCOL_ERROR；
  # 需要 HTTPS 时手动 export WEBUI_TLS=1。
  local tls_env=""
  if [ "${WEBUI_TLS:-0}" = "1" ]; then
    tls_env="WEBUI_TLS=1"
  fi
  local nice_cmd=""
  [ "$nice_level" != "0" ] && nice_cmd="nice -n $nice_level"
  (cd "$root" && PYTHONPATH="$py_path" $tls_env $nice_cmd "$py" -m "$module" >> "$logfile" 2>&1 &)
}

# Background keep-alive for a service. Starts immediately, then restarts every
# $interval seconds if it died. Port is kept for readability only.
keep_alive() {
  local name="$1"
  local script="$2"
  local port="$3"
  local interval="${4:-45}"
  local nice_level="${5:-0}"
  start_service "$name" "$script" "$nice_level"
  while true; do
    sleep "$interval"
    start_service "$name" "$script" "$nice_level"
  done
}

# ---------------------------------------------------------------------------
# Hardware detection and initialization
# ---------------------------------------------------------------------------

is_headless_boot() {
  # Only the explicit environment variable disables the native UI. Some C3
  # boots leave the touchscreen controller unprobed while the display panel
  # itself is functional. In that case we still want the native UI to start
  # (with a virtual touch fallback if necessary).
  case "${OPENPILOT_HEADLESS,,}" in 1|true|yes) return 0 ;; esac
  return 1
}

# Return the N: Name= of the /proc/bus/input/devices block owning event2.
_event2_touch_name() {
  awk 'BEGIN { RS=""; FS="\n" } {
    for (i = 1; i <= NF; i++) if ($i ~ /^H: Handlers=/) {
      line = $i; sub(/^H: Handlers=/, "", line)
      n = split(line, tok, /[[:space:]]+/)
      for (j = 1; j <= n; j++) if (tok[j] == "event2") {
        for (k = 1; k <= NF; k++) if ($k ~ /^N: Name=/) { sub(/^N: Name=/, "", $k); print $k; exit }
      }
    }
  }' /proc/bus/input/devices 2>/dev/null
}

# Return the B: EV= hex mask of the /proc/bus/input/devices block owning event2.
_event2_ev_mask() {
  awk 'BEGIN { RS=""; FS="\n" } {
    found = 0
    for (i = 1; i <= NF; i++) if ($i ~ /^H: Handlers=/) {
      line = $i; sub(/^H: Handlers=/, "", line)
      n = split(line, tok, /[[:space:]]+/)
      for (j = 1; j <= n; j++) if (tok[j] == "event2") { found = 1; break }
      if (found) break
    }
    if (!found) next
    for (i = 1; i <= NF; i++) if ($i ~ /^B: EV=/) {
      v = $i; sub(/^B: EV=/, "", v); gsub(/[^0-9a-fA-F]/, "", v); print "0x" v; exit
    }
  }' /proc/bus/input/devices 2>/dev/null
}

# True only when /dev/input/event2 is readable and bound to an absolute
# pointing/touch device (real panel or our fake-touch uinput device).
_event2_is_touch() {
  [ -e /dev/input/event2 ] || return 1
  # uinput creates the node root:input 0660; chmod 666 unconditionally so the
  # comma-owned fake_touch wake proxy can open it O_WRONLY and inject events.
  sudo -n chmod 666 /dev/input/event2 2>/dev/null || true
  [ -r /dev/input/event2 ] || return 1
  local name ev
  name="$(_event2_touch_name)"
  [ -n "$name" ] || return 1
  [[ "${name,,}" == *fake-touch* ]] && return 0
  ev="$(_event2_ev_mask)"
  [ -n "$ev" ] && (( ev & 8 )) || return 1  # EV_ABS (bit 3)
  [[ "${name,,}" =~ touch|synaptics|goodix|fts|ilitek|atmel|samsung ]]
}

# The COMMA raylib platform and /usr/comma/magic.py require /dev/input/event2.
# When the real touch driver failed to probe, create a minimal virtual device
# via /dev/uinput so DRM/EGL initialization can succeed.
ensure_touch_input() {
  if [ -e /dev/input/event2 ] && ! _event2_is_touch; then
    echo "[ensure_touch_input] warning: /dev/input/event2 exists but is not a touch device (name=$(_event2_touch_name))" >> /tmp/bootstrap.log
  elif _event2_is_touch; then
    return 0
  fi
  sudo -n modprobe uinput 2>/dev/null || true
  sudo chmod 666 /dev/uinput 2>/dev/null || true
  keep_alive fake_touch openpilot/system/ui/lib/fake_touch.py 0 &
  local n=0
  while ! _event2_is_touch && [ $n -lt 150 ]; do
    sleep 0.2
    n=$((n+1))
  done
  if ! _event2_is_touch; then
    echo "[ensure_touch_input] timeout: no readable touch /dev/input/event2 after 30s" >> /tmp/bootstrap.log
    return 1
  fi
  echo "[ensure_touch_input] ready: $(_event2_touch_name) on /dev/input/event2" >> /tmp/bootstrap.log
  return 0
}

# magic.py serves /tmp/drmfd.sock, which passes a DRM master fd to the UI.
# A stale socket file can accept() connections without ever sending the fd,
# which makes raylib block forever in recvmsg. Wait for an actual SCM_RIGHTS fd
# (magic_wrapper.drmfd_is_serving) before letting the UI start.
ensure_magic_service() {
  # Idempotent: bootstrap_deps() and the native UI launch both call this.
  # Starting two keep_alive loops makes multiple magic.py processes race for
  # DRM master and /tmp/drmfd.sock, which crashes the UI in a DRM loop.
  local probe_mw="import sys; sys.path.insert(0, '$DIR/scripts'); import magic_wrapper as mw; sys.exit(0 if mw.drmfd_is_serving(0.5) else 1)"
  local wait_mw="import sys; sys.path.insert(0, '$DIR/scripts'); import magic_wrapper as mw; sys.exit(0 if mw.wait_for_drmfd(30.0) else 1)"
  local ka_pid=""
  [ -f /tmp/.magic_keep_alive.pid ] && ka_pid="$(cat /tmp/.magic_keep_alive.pid 2>/dev/null)"
  if [ -n "$ka_pid" ] && kill -0 "$ka_pid" 2>/dev/null && \
     [ "$(awk '{print $3}' "/proc/$ka_pid/stat" 2>/dev/null)" != "Z" ]; then
    python3 -c "$wait_mw" >/dev/null 2>&1 || true
    return 0
  fi
  if ! python3 -c "$probe_mw" 2>/dev/null; then
    # Give the AGNOS runit magic.service a short chance first; if it cannot
    # serve a DRM fd, stop it so it does not contend with our fallback.
    if sudo -n sv status magic 2>/dev/null | grep -q '^run:'; then
      for _ in $(seq 1 20); do
        python3 -c "$probe_mw" 2>/dev/null && break
        sleep 0.5
      done
    fi
  fi
  if ! python3 -c "$probe_mw" 2>/dev/null; then
    sudo -n sv down magic 2>/dev/null || true
    sleep 0.5
    ( keep_alive magic scripts/magic_wrapper.py 0 & echo $! > /tmp/.magic_keep_alive.pid )
  fi
  if ! python3 -c "$wait_mw" >> /tmp/bootstrap.log 2>&1; then
    echo "[ensure_magic_service] timeout: /tmp/drmfd.sock did not serve a DRM fd within 30s" >> /tmp/bootstrap.log
    return 1
  fi
  return 0
}

# This device renders through the qcom Adreno blob: /usr/lib/aarch64-linux-gnu/dri/
# only ships the generic libdril stub, so mesa's EGL can never get a display here.
# If anything ever repoints libEGL.so.1 / libGLESv2.so.2 at mesa (a stray package
# install, a debug session), magic.py and the UI both fail EGL init and the device
# boots into a permanent splash loop. Self-heal the vendor symlinks on boot.
ensure_egl_vendor() {
  local lib="/usr/lib/aarch64-linux-gnu"
  local gles_target
  # EGL: force the Adreno blob (mesa can never get a display here, see above).
  # GLESv2: the 20.2-carrot-bt2 graphics rework ships a standalone
  # libGLESv2_adreno.so and the image expects libGLESv2.so.2 -> libGLESv2_adreno.so
  # (mesa's .so.2.1.0 sits next to it). Pointing that symlink at mesa instead of
  # the blob makes glGetString return NULL inside raylib's rlLoadExtensions and
  # magic.py SIGSEGVs before it can serve /tmp/drmfd.sock - the UI then cannot
  # get a DRM master fd and the device boots into a permanent splash loop.
  # Prefer the blob whenever the image has one; on older images, heal only when
  # dangling and never hardcode the version.
  if [ -f "$lib/libGLESv2_adreno.so" ]; then
    gles_target="libGLESv2_adreno.so"
  else
    [ "$(readlink "$lib/libEGL.so.1" 2>/dev/null)" = "libEGL_adreno.so" ] && \
      [ -e "$lib/libGLESv2.so.2" ] && return 0
    gles_target="$(ls "$lib"/libGLESv2.so.2.* 2>/dev/null | head -1)"
    gles_target="$(basename "$gles_target" 2>/dev/null)"
    [ -n "$gles_target" ] || return 0
  fi
  [ "$(readlink "$lib/libEGL.so.1" 2>/dev/null)" = "libEGL_adreno.so" ] && \
    [ "$(readlink "$lib/libGLESv2.so.2" 2>/dev/null)" = "$gles_target" ] && return 0
  sudo -n mount -o remount,rw / || return 0
  sudo -n ln -sfn libEGL_adreno.so "$lib/libEGL.so.1"
  sudo -n ln -sfn "$gles_target" "$lib/libGLESv2.so.2"
  sudo -n mount -o remount,ro /
  echo "egl: restored Adreno vendor symlinks (libGLESv2.so.2 -> $gles_target)"
}

comma_device_slug() {
  tr -d '\0' < /sys/firmware/devicetree/base/model 2>/dev/null | awk '{print $NF}'
}

is_comma_big_hw() {
  case "$(comma_device_slug)" in tici|tizi) return 0 ;; esac
  return 1
}

set_tici_hw() {
  is_comma_big_hw || return 0
  export TICI_HW=1

  local cache="/persist/sp_dev_panda_mcu_type"
  local legacy_cache="/persist/dp_dev_panda_mcu_type"
  local attempts=15 confirm=3 mcu="" count=0 last="" cur cached

  # Fast path: check sp cache, then dragonpilot legacy cache
  for c in "$cache" "$legacy_cache"; do
    cached=$(cat "$c" 2>/dev/null)
    case "$cached" in F4|H7)
      mcu="$cached"; echo "panda MCU $mcu [cached]"
      break
    esac
  done

  # Slow path: detect panda MCU, requiring $confirm consecutive identical reads
  if [ -z "$mcu" ]; then
    echo "Querying panda MCU type..."
    for _ in $(seq 1 "$attempts"); do
      [ -n "$last" ] && sleep 1 || sleep 3
      case "$(${PY:-python3} -c "from panda import Panda; p = Panda(cli=False); print(p.get_mcu_type()); p.close()" 2>/dev/null)" in
        *McuType.F4*) cur="F4" ;;
        *McuType.H7*) cur="H7" ;;
        *)            cur="" ;;
      esac
      if [ -n "$cur" ] && [ "$cur" = "$last" ]; then
        ((++count))
      else
        count=1; last="$cur"
      fi
      [ -n "$cur" ] && [ "$count" -ge "$confirm" ] && mcu="$cur" && break
      echo "panda MCU read='${cur:-UNKNOWN}' (confirmed $count/$confirm)"
    done

    if [ -z "$mcu" ]; then
      echo "[warn] TICI (UNKNOWN) detected after $attempts attempts, continuing without panda MCU detection"
      # 不退出：允许 panda 未连接/固件不兼容的设备继续启动 webui/manager，便于调试和首次安装
    fi

    # Persist to /persist (read-only partition — remount rw for one write)
    if sudo mount -o remount,rw /persist 2>/dev/null; then
      echo "$mcu" | sudo tee "$cache" "$legacy_cache" >/dev/null 2>&1
      sudo mount -o remount,ro /persist 2>/dev/null
    fi
  fi

  if [ "$mcu" = "F4" ]; then
    echo "TICI (DOS) detected"; mount_nvme; export TICI_DOS=1; set_aux_panda &
  else
    echo "TICI (TRES) detected"; export TICI_TRES=1
  fi
}

set_aux_panda() {
  local mode="/sys/devices/platform/soc/a600000.ssusb/mode"
  [ -e "$mode" ] || return 0
  echo "Checking for aux panda (switching USB-C port to host mode)..."
  echo host | sudo tee "$mode" >/dev/null 2>&1
  for _ in $(seq 1 6); do
    sleep 0.5
    [ "$(lsusb 2>/dev/null | grep -c 'comma.ai panda')" -ge 2 ] && \
      echo "aux panda detected" && return 0
  done
  echo "no aux panda found; reverting USB-C port to device mode"
  echo none | sudo tee "$mode" >/dev/null 2>&1
}


mount_nvme() {
  for i in $(seq 1 10); do
    [ -b /dev/nvme0n1p1 ] && break
    sleep 1
  done
  [ ! -b /dev/nvme0n1p1 ] && return 0

  if ! mountpoint -q /data/media/0/realdata; then
    mount /dev/nvme0n1p1 /data/media/0/realdata
  fi

  if mountpoint -q /data/media/0/realdata; then
    OWNER="$(stat -c '%U' /data/media/0/realdata)"
    GROUP="$(stat -c '%G' /data/media/0/realdata)"
    PERM="$(stat -c '%a' /data/media/0/realdata)"
    [ "$OWNER" != "comma" ] || [ "$GROUP" != "comma" ] && chown comma:comma /data/media/0/realdata
    [ "$PERM" != "755" ] && chmod 755 /data/media/0/realdata
  fi
}

set_lite_hw() {
  [ "$(comma_device_slug)" = "tici" ] || return 0
  # the probe needs i2c-tools; AGNOS images without it would read as "Lite HW"
  # on every full-fat C3 and disable DM (dmonitoringd) for good. A missing
  # probe must not count as a missing chip.
  command -v i2cget >/dev/null 2>&1 || return 0
  [ -z "$(i2cget -y 0 0x10 0x00 2>/dev/null)" ] && echo "Lite HW" && export LITE=1
}

sync_clock_if_drifted() {
  # Fetch a plain-HTTP Date header and apply it when local clock drifts >60s.
  # HTTP itself needs no TLS, so this works even when the clock is so stale
  # that every HTTPS handshake fails certificate validation ("not yet valid").
  # Applies to BOTH directions (behind AND ahead) so a half-stale RTC that
  # passes the old "pre-2025" epoch guard can no longer wedge the updater.
  local d remote_ts diff
  for d in http://www.baidu.com http://www.qq.com http://github.com; do
    local hdr
    hdr=$(curl -fsSI -m 10 "$d" 2>/dev/null | grep -i '^date:' | cut -d' ' -f2- | tr -d '\r')
    [ -z "$hdr" ] && continue
    # strip the comma: `date -s "Sun, 09 Nov ..."` fails with Invalid argument
    remote_ts=$(date -d "${hdr/, /}" +%s 2>/dev/null) || continue
    [ -z "$remote_ts" ] && continue
    diff=$(( $(date +%s) - remote_ts ))
    if [ ${diff#-} -gt 60 ]; then
      sudo date -s "${hdr/, /}" >/dev/null 2>&1 || continue
      echo "[agnos] clock synced from $d: $hdr (drift ${diff}s)" | tee -a /tmp/agnos_pending.log
    fi
    return 0
  done
  return 1
}

agnos_init() {
  sudo rm -f /data/etc/NetworkManager/system-connections/*.nmmeta
  rm -f /data/scons_cache/config.lock
  sudo abctl --set_success
  sudo chgrp gpu /dev/adsprpc-smd /dev/ion /dev/kgsl-3d0
  sudo chmod 660 /dev/adsprpc-smd /dev/ion /dev/kgsl-3d0
  sudo chgrp audio /dev/snd/*C* 2>/dev/null
  sudo chmod 660 /dev/snd/*C* 2>/dev/null

  [ "$(< /VERSION)" = "$AGNOS_VERSION" ] && return 0

  local agnos_py="$DIR/openpilot/common/hardware/comma/agnos.py"
  local manifest="$DIR/openpilot/system/hardware/comma/agnos.json"
  # comma three has its own bootloaders and AGNOS image; never flash the
  # comma 3X/four manifest on it (upstream [TICI] Restore comma three support)
  if grep -q "comma tici" /sys/firmware/devicetree/base/model 2>/dev/null; then
    manifest="$DIR/openpilot/common/hardware/comma/agnos_tici.json"
  fi

  # 另一槽已经刷好目标镜像时，切槽是零风险的（不下载、不刷写），直接完成。
  # 原来 stock 分支排在 --verify 之前就 return，于是「另一槽明明已就绪」也只能
  # 去 WebUI -> Software -> AGNOS 手动点一次。mici 2026-10-29 就卡在这里：
  # /VERSION=19.9、system_b=20.2-carrot-bt2 早已校验通过，却始终不切槽。
  # 注意 --verify 成功时 agnos.py 内部已经做过 swap，这里只补 reboot。
  if $agnos_py --verify "$manifest"; then
    echo "[agnos] target slot already verified; swapped, rebooting into $AGNOS_VERSION" | tee -a /tmp/agnos_pending.log
    sudo reboot
  fi

  # 走到这里说明另一槽没有可用镜像，需要下载 + 刷写 —— 这时才由屏幕上的
  # updater 界面（openpilot/system/ui/mici_updater.py 的 "download & install"）
  # 让用户滑动确认，确认后才真正刷写。这就是正常流程：装完 openpilot、
  # 编译之前发现 AGNOS 落后，弹界面，用户确认，刷完重启，回来继续编译。
  #
  # stock → carrot 属于跨体系刷写：agnos.json 里 boot/system 来自 cnb.cool，
  # 其余 5 个分区（xbl/xbl_config/abl/aop/devcfg）仍是 comma 的 stock 引导链，
  # 历史上有刷完回到 installer 界面的记录。真要回到「stock 设备一律不动、
  # 只走 WebUI 手动刷」，设 AGNOS_SKIP_STOCK_FLASH=1。
  if [ "${AGNOS_SKIP_STOCK_FLASH:-0}" = "1" ]; then
    case "$(< /VERSION)" in
      *carrot*) ;;
      *)
        echo "[agnos] stock OS $(cat /VERSION) left alone (wanted $AGNOS_VERSION); AGNOS_SKIP_STOCK_FLASH=1. Flash it from WebUI -> Software -> AGNOS" | tee -a /tmp/agnos_pending.log
        return 0
        ;;
    esac
  fi

  # The updater is a self-contained zipapp that runs with THIS interpreter and its
  # environment. Its bundled snapshot of system/hardware/tici/lpa.py imports serial
  # at module scope, which reaches the crash chain
  #   updater -> ui/updater -> ui/lib/application -> common/swaglog
  #           -> system/hardware/__init__ -> tici/hardware -> tici/lpa -> import serial
  # so a missing pyserial aborts the updater before it can install AGNOS and the
  # device loops on ModuleNotFoundError forever. Make pyserial importable first.
  ensure_updater_deps

  # RTC-less clones boot with a 1970 clock; every TLS download the updater
  # makes (the AGNOS CDN) fails certificate validation until the clock is
  # sane, and the updater UI loop hides the cause behind generic failures.
  # Sync from an HTTP Date header (HTTP itself needs no TLS) BEFORE the
  # updater ever runs, not only in the headless fallback below
  # (observed 2026-11-07: bt2 -> bt3 on a clone reboot-looped for ~1h;
  #  observed 2026-11-14: RTC stuck at 2026-07-28 passed the "pre-2025"
  #  guard and the cnb.cool release TLS failed with "not yet valid" for
  #  hours. So the guard is drift-based, not epoch-based.)
  sync_clock_if_drifted || true

  if is_headless_boot; then
    echo "[agnos] headless: OS update required ($(cat /VERSION) -> $AGNOS_VERSION). Use WebUI Software → AGNOS, or SSH: $agnos_py --swap $manifest" | tee -a /tmp/agnos_pending.log
    return 0
  fi

  # Try the updater a bounded number of times, then boot anyway.
  #
  # The old `while true` is right when AGNOS_VERSION is a stock comma version: the
  # updater flashes the partitions, reboots, and the next boot matches. It never
  # returns when the required version is a CUSTOM image the manifest cannot
  # produce -- which is this fork: launch_env.sh asks for 19.8-carrot-bt2 while
  # agnos.json carries comma's stock partitions, so the updater installs stock
  # AGNOS, /VERSION stays stock, the check fails again, and manager/ui are never
  # started. The screen then just sits on the comma logo with no update or build
  # screen, which is indistinguishable from a bricked device.
  #
  # So: AGNOS_UPDATE_ATTEMPTS tries (default 2), then log loudly and continue
  # booting. Set AGNOS_UPDATE_BLOCKING=1 to get the old "never boot without the
  # matching AGNOS" behaviour back.
  #
  # Upstream's crash-loop guard rides along in the same loop. The zipapp bundles a
  # snapshot of the system/ui source, so an AGNOS image whose pyray wheel dropped
  # an API that snapshot uses makes it die at import (observed bt4->bt5:
  # rl.GuiTextAlignment gone, stale zipapp crashed, and the loop spun on the comma
  # screen forever). Same visible symptom as the case above, different cause, so
  # give the headless flash one shot -- on the last UI attempt, or after
  # AGNOS_UI_FALLBACK_FAILS consecutive failures, whichever comes first.
  # `--swap` flashes until verify passes and only then swaps, so it really is a
  # fallback update and not a bare slot switch.
  local attempts="${AGNOS_UPDATE_ATTEMPTS:-2}"
  local ui_fallback="${AGNOS_UI_FALLBACK_FAILS:-3}"
  local updater_fails=0
  local headless_tried=0
  local i=1
  while :; do
    # PYTHONPATH must explicitly carry $PYDEPS_DIR: the updater inherits this
    # environment, and the deps installed by bootstrap_deps (notably pyserial,
    # needed by the bundled snapshot above) live there.
    PYTHONPATH="$PY_PATH" "$PY" "$DIR/openpilot/common/hardware/comma/updater" "$agnos_py" "$manifest" \
      || echo "[agnos] updater exited $? (attempt $i/$attempts)" | tee -a /tmp/agnos_pending.log

    # A successful flash normally reboots inside the updater. Reaching here means
    # it did not, so re-check before deciding anything.
    [ "$(< /VERSION)" = "$AGNOS_VERSION" ] && return 0

    updater_fails=$((updater_fails + 1))
    if [ "$headless_tried" = "0" ] && { [ "$updater_fails" -ge "$ui_fallback" ] || [ "$i" -ge "$attempts" ]; }; then
      headless_tried=1
      echo "[agnos] updater UI failed $updater_fails times, falling back to headless flash" | tee -a /tmp/agnos_pending.log
      # HTTPS needs a sane clock; RTC resets can leave 1970. Sync via HTTP(80)
      # first: TLS certificate validation itself requires a valid clock.
      sync_clock_if_drifted || true
      sudo env PYTHONPATH="$PY_PATH" "$PY" "$agnos_py" --swap "$manifest" && sudo reboot
      # swap failed too (network etc.); keep retrying via the UI loop
      updater_fails=0
      [ "$(< /VERSION)" = "$AGNOS_VERSION" ] && return 0
    fi

    if [ "${AGNOS_UPDATE_BLOCKING:-0}" = "1" ]; then
      echo "[agnos] blocking: /VERSION $(cat /VERSION) != $AGNOS_VERSION, retrying" | tee -a /tmp/agnos_pending.log
      i=$((i + 1))
      continue
    fi

    [ "$i" -ge "$attempts" ] && break
    i=$((i + 1))
    sleep 20
  done

  echo "[agnos] WARNING: /VERSION is still $(cat /VERSION), wanted $AGNOS_VERSION." | tee -a /tmp/agnos_pending.log
  echo "[agnos] WARNING: booting anyway; OS features that need that AGNOS (bluetooth HID) stay off." | tee -a /tmp/agnos_pending.log
  return 0
}

# Guarantees the AGNOS updater can start on a FIRST BOOT. The updater is a
# self-contained zipapp but has NO bundled site-packages: `#!/usr/bin/env python3`
# resolves to the system interpreter, so it needs pyserial from the environment.
# Its bundled system/hardware/tici/lpa.py imports serial at module scope and the
# very first thing the updater does is pull in that chain, so without pyserial the
# updater dies immediately and its `while true` loop in agnos_init never recovers.
#
# Prefers the bundled offline wheel (third_party/wheels/pyserial-*.whl) since a
# fresh install may have no network yet; falls back to the pip mirror.
ensure_updater_deps() {
  local pydeps="$PYDEPS_DIR"
  local py=$(find_python python3.12) || py=python3
  local py_path=$(setup_python_path "$DIR")

  # Jeepney check MUST come before the pyserial fast path below. The updater's
  # wifi_manager imports jeepney at module scope, and the fast path returns as
  # soon as pyserial is importable - which it is on every image that ships it
  # in the venv. That early return used to skip this block entirely, leaving
  # jeepney uninstalled and the updater crash-looping on ModuleNotFoundError
  # (observed on a freshly imaged 12.8 device, 2026-11-02).
  if ! PYTHONPATH="$py_path" "$py" -c "import jeepney" >/dev/null 2>&1; then
    local jwheel=""
    for w in "$WHEEL_DIR"/jeepney-*.whl; do
      [ -f "$w" ] && jwheel="$w" && break
    done
    if [ -n "$jwheel" ]; then
      mkdir -p "$pydeps" 2>/dev/null || true
      local jtmp=$(pip_scratch_dir)
      if TMPDIR="$jtmp" "$py" -m pip install --no-cache-dir --no-index --no-deps \
           --disable-pip-version-check --target "$pydeps" "$jwheel" >> /tmp/bootstrap.log 2>&1; then
        echo "[ensure_updater_deps] installed jeepney from bundled wheel" >> /tmp/bootstrap.log
      else
        # pip itself failed (fresh image, broken pip): unpack directly. The
        # updater crash-loops without jeepney, so this fallback is required,
        # not optional - same technique used to hand-rescue the 2026-11-02
        # freshly-imaged device over serial.
        if install_wheel_unpacked "$jwheel" "$pydeps"; then
          echo "[ensure_updater_deps] jeepney: pip failed, unpacked $(basename "$jwheel") directly" >> /tmp/bootstrap.log
        fi
      fi
      rm -rf "$jtmp"/pip-* 2>/dev/null || true
      # Re-probe with the exact PYTHONPATH the updater will use; a silent
      # failed install here reproduced as an infinite updater crash-loop.
      if ! PYTHONPATH="$py_path" "$py" -c "import jeepney" >/dev/null 2>&1; then
        echo "[ensure_updater_deps] WARNING: jeepney still missing after install attempts; updater will crash-loop" >> /tmp/bootstrap.log
      fi
    else
      echo "[ensure_updater_deps] WARNING: jeepney missing and no bundled wheel found" >> /tmp/bootstrap.log
    fi
  fi

  # Fast path: pyserial already importable with the same path the updater will
  # use (it ships in the AGNOS venv on many images).
  if PYTHONPATH="$py_path" "$py" -c "import serial" >/dev/null 2>&1; then
    return 0
  fi

  echo "[ensure_updater_deps] pyserial missing; installing for the AGNOS updater" >> /tmp/bootstrap.log
  mkdir -p "$pydeps" 2>/dev/null || true

  local tmpdir=$(pip_scratch_dir)
  local wheel=""
  for w in "$WHEEL_DIR"/pyserial-*.whl; do
    [ -f "$w" ] && wheel="$w" && break
  done

  # 1) Offline wheel first (no network needed).
  if [ -n "$wheel" ]; then
    if TMPDIR="$tmpdir" "$py" -m pip install --no-cache-dir --no-index --no-deps \
         --disable-pip-version-check --target "$pydeps" "$wheel" >> /tmp/bootstrap.log 2>&1 \
       && PYTHONPATH="$py_path" "$py" -c "import serial" >/dev/null 2>&1; then
      echo "[ensure_updater_deps] installed pyserial from bundled wheel" >> /tmp/bootstrap.log
      rm -rf "$tmpdir"/pip-* 2>/dev/null || true
      return 0
    fi
  fi

  # 2) Network fallback via the pip mirror.
  if wait_for_dns 30; then
    if ! "$py" -c "import pip" >/dev/null 2>&1; then
      curl -fsSL --max-time 20 "${GET_PIP_URL:-https://mirrors.aliyun.com/pypi/get-pip.py}" -o /tmp/get-pip.py 2>/dev/null && \
        "$py" /tmp/get-pip.py --target="$pydeps" --no-warn-script-location >> /tmp/bootstrap.log 2>&1 || true
    fi
    local index_url="${PIP_INDEX_URL:-https://mirrors.aliyun.com/pypi/simple/}"
    TMPDIR="$tmpdir" PYTHONPATH="$py_path" "$py" -m pip install --no-cache-dir --timeout 10 --retries 0 --upgrade \
      --index-url="$index_url" --target="$pydeps" pyserial >> /tmp/bootstrap.log 2>&1 || true
  fi

  rm -rf "$tmpdir"/pip-* 2>/dev/null || true

  if PYTHONPATH="$py_path" "$py" -c "import serial" >/dev/null 2>&1; then
    echo "[ensure_updater_deps] pyserial ready" >> /tmp/bootstrap.log
    return 0
  fi

  # Non-fatal: if the updater is truly needed and pyserial is still absent it will
  # log its own traceback. Returning 0 keeps agnos_init's flow intact rather than
  # aborting the whole boot.
  echo "[ensure_updater_deps] WARNING: pyserial still missing; updater may fail" >> /tmp/bootstrap.log
  return 0
}

link_repos() {
  for repo in msgq opendbc rednose teleoprtc tinygrad jetlink; do
    ln -sfn "${repo}_repo/$repo" "$repo"
  done
}

# Every wheel bundled in third_party/wheels, as "probe|requirement" pairs.
# This is the single source of truth: ensure_bundled_wheels installs the lot
# offline (bootstrap_deps calls it before agnos_init, so the network pip path
# below never has to save a boot), and the pip-group call at the bottom of
# bootstrap_deps stays as a fuse for anything a future dependency forgets to
# add here.
#
# Why each one rides along - ranked by what dies without it:
#
#   eigen        - SConstruct:11 does `import eigen` for the Eigen include path
#                  and both sunnypilot SConscripts (common/transformations,
#                  selfdrive/locationd) import it too. Missing it aborts scons
#                  before a single file compiles ("ModuleNotFoundError: No module
#                  named 'eigen'"), so manager's build.py can never produce
#                  /data/openpilot/prebuilt and the device is stuck on the
#                  "openpilot failed to build" screen forever. AGNOS 21.1.7
#                  images ship no eigen in /usr/local/venv (their uv lock
#                  resolved rednose from PyPI instead of rednose_repo, whose
#                  comma-deps-eigen dependency is what used to pull it in), and
#                  / is mounted read-only so the venv cannot be repaired in
#                  place: /data/.pydeps + this wheel is the only healing path.
#   sympy,       - the scons codegen steps for the locationd Kalman filters do
#   mpmath         `import sympy` at module scope (models/car_kf.py:15,
#                  models/pose_kf.py:11, sunnypilot .../live_kf.py:9) and fail
#                  the build with "No module named 'sympy'". Same root cause as
#                  eigen: sympy used to ride in as a rednose_repo dependency
#                  and vanished when the image lock resolved rednose from PyPI.
#   setproctitle - manager's process.py imports it at module scope: no manager,
#                  no boot at all.
#   pyzmq        - common/swaglog.py imports it at module scope; cloudlog backs
#                  every daemon, so nothing starts without it either.
#   jeepney      - the AGNOS updater's wifi_manager imports it at module scope,
#                  and bootstrap_deps runs before agnos_init. Learned the hard
#                  way 2026-11-01: a pending OS update sat on the splash screen
#                  forever because jeepney only existed on the network path.
#   pyserial     - the updater's bundled snapshot imports serial at module scope
#                  (ensure_updater_deps also carries it for a wiped .pydeps).
#   tqdm         - module-scope import in opendbc's fw_versions: the
#                  fingerprinting card dies before it caches anything.
#   cv2          - xiaoge's V-ASM vision server (carrot/xiaoge/v_asm_server.py)
#                  needs cv2.dnn.readNetFromONNX to load the lane/BSM models and
#                  publish on customReservedRawData0 for card.py. While it was
#                  missing the thread died silently (xiaoge_data stayed "healthy"
#                  on the manager) - measured 2026-09-27: 16 segments, zero
#                  customReservedRawData0.
#   shapely      - carrot_man resamples the 7714 route with LineString for
#                  curvature/curve speed; guarded by SHAPELY_AVAILABLE, so its
#                  absence degrades silently instead of raising.
#   psutil       - carrot_man's UDP 7705 broadcast address lookup and carrot_navi's
#                  discovery beacon enumerate interfaces with net_if_addrs().
#   qrcode       - the Carrot Web pairing dialog.
#   PyJWT        - athena and sunnylink import it at module scope; missing it only
#                  takes down their own daemons, but it is 33 KB of insurance.
#   requests / aiohttp / jinja2 / zstandard - the ai/, webui and carrot server
#                  stacks (aid.py, webuid.py, carrot_man/navi, carrot/server).
#                  These only matter after the network stage, but the fork ships
#                  to cars that may never see a mirror, so the whole runtime is
#                  bundled rather than downloaded on first boot.
BUNDLED_WHEELS=(
  "eigen; assert __import__('os').path.isdir(eigen.INCLUDE_DIR)|comma-deps-eigen==3.4.0.post103"
  "sympy|sympy==1.14.0"
  "mpmath|mpmath==1.3.0"
  "setproctitle|setproctitle==1.3.8"
  "zmq|pyzmq==26.4.0"
  "jeepney|jeepney==0.9.0"
  "serial|pyserial==3.5"
  "tqdm|tqdm==4.70.1"
  "cv2; assert cv2.__version__ == '4.13.0'; assert hasattr(cv2.dnn, 'readNetFromONNX')|opencv-python-headless==4.13.0.92"
  "shapely|shapely==2.1.2"
  "psutil|psutil==7.2.2"
  "qrcode|qrcode==8.2"
  "jwt|PyJWT==2.15.1"
  "requests|requests==2.34.2"
  "urllib3|urllib3==2.8.0"
  "charset_normalizer|charset-normalizer==3.5.2"
  "idna|idna==3.20"
  "certifi|certifi==2026.10.23"
  "aiohttp|aiohttp==3.14.5"
  "multidict|multidict==7.2.1"
  "yarl|yarl==1.25.1"
  "aiosignal|aiosignal==1.4.0"
  "frozenlist|frozenlist==1.8.0"
  "attrs|attrs==26.1.0"
  "propcache|propcache==0.5.4"
  "aiohappyeyeballs|aiohappyeyeballs==2.7.1"
  "jinja2|jinja2==3.1.6"
  "markupsafe|markupsafe==3.0.4"
  "zstandard|zstandard==0.25.0"
)

ensure_bundled_wheels() {
  local entry probe req
  local missing=()

  # Fast path: verify all probes in ONE interpreter. 29 separate `python -c`
  # startups cost ~0.3-0.5s each on the C3 (~10s every boot); a single combined
  # import costs ~3s (cv2 dominates). The cv2 probe's asserts are valid python
  # statements, so they fold into the same -c body via ';'. Only when the
  # combined probe fails do we drop to the per-package loop below, which
  # individually identifies and repairs whatever is missing - identical
  # verification strength, one interpreter instead of 29.
  local probe_stmts=()
  for entry in "${BUNDLED_WHEELS[@]}"; do
    probe="${entry%%|*}"
    probe_stmts+=("import ${probe%%;*}")
    local rest="${probe#*;}"
    [ "$rest" != "$probe" ] && probe_stmts+=("$rest")
  done
  local combined_probe
  combined_probe=$(printf '%s; ' "${probe_stmts[@]}")
  if python_package_ok "$combined_probe"; then
    return 0
  fi

  for entry in "${BUNDLED_WHEELS[@]}"; do
    probe="${entry%%|*}"
    req="${entry#*|}"
    python_package_ok "$probe" || missing+=("$req")
  done

  # One pip invocation for everything missing. 29 separate pip calls each pay
  # interpreter startup, wheel discovery and per-package pyc compilation on the
  # C3, which made a fresh boot sit on the splash for several minutes; batched
  # with --no-compile it is roughly an order of magnitude faster (pyc files are
  # then produced lazily on first import, which /data/.pydeps persists).
  if [ ${#missing[@]} -gt 0 ]; then
    local py=$(find_python python3.12) || return 1
    local tmpdir=$(pip_scratch_dir)
    mkdir -p "$PYDEPS_DIR" 2>/dev/null || return 1
    boot_spinner_text "Installing offline packages (${#missing[@]} remaining)"
    TMPDIR="$tmpdir" "$py" -m pip install --no-cache-dir --no-index --no-deps --no-compile \
      --disable-pip-version-check --find-links "$WHEEL_DIR" --target "$PYDEPS_DIR" \
      "${missing[@]}" >> /tmp/bootstrap.log 2>&1 || true
    rm -rf "$tmpdir"/pip-* 2>/dev/null || true
  fi

  # Per-package verification; ensure_wheel_package's probe passes immediately
  # for everything the batch install satisfied and runs the zipfile fallback
  # for whatever pip missed, so nothing loses the robustness added 2026-11-02.
  local done_count=0
  local total=${#BUNDLED_WHEELS[@]}
  for entry in "${BUNDLED_WHEELS[@]}"; do
    probe="${entry%%|*}"
    req="${entry#*|}"
    ensure_wheel_package "$probe" "$req" || true
    done_count=$((done_count + 1))
    boot_spinner_progress "$done_count" "$total"
  done
}

# AGNOS images built before 21.1.10 installed pandacan's legacy `pycrypto`
# dependency into /usr/local/venv, whose Python-2-only Crypto/ files overwrite
# pycryptodome's namespace. opendbc.car.secoc imports Crypto.Hash.CMAC, so
# card/controlsd/selfdrived/modeld all crash with "SyntaxError: invalid decimal
# literal" (Crypto/Util/number.py, "2L"), CarParams is never written, and IMU
# calibration can never start. The image fix excludes pycrypto; this probe heals
# devices still running older AGNOS images without requiring a full reflash.
ensure_crypto_namespace() {
  local venv_py=/usr/local/venv/bin/python
  [ -x "$venv_py" ] || return 0
  local probe='from Crypto.Hash import CMAC; from Crypto.Cipher import AES; from Crypto.Util.number import bytes_to_long; assert bytes_to_long(b"\x01\x02") == 258'
  if "$venv_py" -c "$probe" 2>/dev/null; then
    return 0
  fi
  echo "[ensure_crypto_namespace] pycrypto clobbered Crypto/; repairing venv" >> /tmp/bootstrap.log
  wait_for_dns 60 || return 1
  local was_ro=0
  if ! mount | grep -qE 'on / type [^ ]+ \(rw'; then
    sudo -n mount -o remount,rw / 2>/dev/null || return 1
    was_ro=1
  fi
  sudo -n /usr/bin/uv pip uninstall --python "$venv_py" pycrypto >> /tmp/bootstrap.log 2>&1 || true
  sudo -n /usr/bin/uv pip install --python "$venv_py" --no-deps --force-reinstall pycryptodome==4.2.0 >> /tmp/bootstrap.log 2>&1
  local rc=$?
  [ "$was_ro" -eq 1 ] && sudo -n mount -o remount,ro / 2>/dev/null
  if [ "$rc" -eq 0 ] && "$venv_py" -c "$probe" 2>/dev/null; then
    echo "[ensure_crypto_namespace] repaired" >> /tmp/bootstrap.log
    return 0
  fi
  echo "[ensure_crypto_namespace] repair failed; reflash AGNOS >= 21.1.10" >> /tmp/bootstrap.log
  return 1
}

bootstrap_deps() {
  # The boot spinner and magic.py both need EGL vendor symlinks, a readable
  # /dev/input/event2 touch device and a live DRM master fd socket before they
  # initialize. Start them BEFORE start_boot_spinner to close the 246 startup
  # race (spinner TLS/DRM init failing while the UI later SIGSEGVs). Idempotent:
  # the same trio is called again before the native UI launch.
  is_comma_big_hw && { ensure_egl_vendor; ensure_touch_input; ensure_magic_service; }

  # Visible feedback for a phase that used to look like a frozen splash
  # (several minutes of 29-wheel pip churn on a fresh image).
  start_boot_spinner

  # All bundled, all offline: see BUNDLED_WHEELS above for the per-wheel
  # rationale and the ranking by what dies without them.
  ensure_bundled_wheels

  ensure_crypto_namespace

  boot_spinner_text "Finishing up"

  # Fuse, not a path: every entry above is bundled, so these probes pass and
  # the network install never runs. It only fires if a future dependency
  # forgets its wheel entry - and even then the retry loop can self-heal over
  # the pip mirror, which is exactly what did not exist during the 2026-11-01
  # jeepney boot hang.
  # typing_extensions: aiohttp >= 3.13 imports it at module scope, but the
  # bundled aiohttp wheel is installed --no-deps, so the probe for aiohttp can
  # pass while `import aiohttp` still dies later. Probing it directly makes the
  # retry loop install it from the mirror; without this, aid (5090) and webui
  # (5080) crash-loop with ModuleNotFoundError: typing_extensions.
  # pycapnp: cereal imports it first thing (manager.py -> cereal/__init__.py -> import capnp);
  # without this probe a git-clone install that skipped the bundled wheels crash-loops manager
  # with "No module named 'capnp'" before bootstrap_deps ever reports satisfied.
  # eigen: SConstruct imports it before any compilation, so without the bundled wheel (or
  # this mirror fallback) scons dies at SConstruct:11 and build.py never touches `prebuilt`.
  # sympy/mpmath: the locationd Kalman-filter codegen imports sympy mid-build; missing it
  # aborts scons at ~12% every boot, same as the eigen failure before it.
  ensure_pip_deps eigen sympy mpmath numpy aiohttp jinja2 zstandard requests typing_extensions capnp zmq setproctitle shapely

  stop_boot_spinner
}

# Retries bootstrap_deps() until it succeeds, because a single attempt at boot is
# not enough on a fresh install: DNS and the network are often not ready yet, and
# the pip mirror can fail transiently. Without this loop the deps would stay
# missing until the next manual restart and aid/webui would crash-loop the whole
# time. Exits as soon as the deps import, so there is no steady-state cost.
bootstrap_deps_retry() {
  local fast_interval=15 fast_attempts=40 slow_interval=300
  local attempt=0
  while true; do
    if bootstrap_deps; then
      echo "[bootstrap_deps_retry] dependencies satisfied (attempt $((attempt + 1)))" >> /tmp/bootstrap.log
      return 0
    fi
    attempt=$((attempt + 1))
    if [ "$attempt" -lt "$fast_attempts" ]; then
      sleep "$fast_interval"
    else
      # Keep retrying at a slow cadence so a device that boots offline still
      # heals on its own once a connection appears.
      [ "$attempt" -eq "$fast_attempts" ] && \
        echo "[bootstrap_deps_retry] still missing after $fast_attempts attempts; backing off to ${slow_interval}s" >> /tmp/bootstrap.log
      sleep "$slow_interval"
    fi
  done
}

# Build the minimal Params shared library before starting services that need it.
# After an overlay update the compiled .so is missing; building it here avoids
# webui falling back to dev/mock mode.
ensure_params_build() {
  local so="$DIR/openpilot/common/libparams_c.so"
  local hdr="$DIR/openpilot/common/params_keys.h"
  # 不要只判断 .so 存不存在。参数键表是编译期 ABI：合并或更新后 params_keys.h
  # 会带来新的键（这次是 Blendful / StockEcuHandBackFailed），而旧的 .so 不认识
  # 它们 —— 第一次被读取就 UnknownKeyName 崩掉，而且报错点在读取方，看起来
  # 跟我们毫无关系。header 比 .so 新就必须重编。
  if [ -f "$so" ] && { [ ! -f "$hdr" ] || [ "$so" -nt "$hdr" ]; }; then
    return 0
  fi
  # nproc counts CPUs in the CURRENT affinity mask with ONLINE status. Early in
  # AGNOS boot secondary CPUs are not yet hotplugged, so nproc can return 1 and
  # this build crawls at -j1 (minutes). /proc/cpuinfo lists all present CPUs.
  local jobs=$(grep -c '^processor' /proc/cpuinfo 2>/dev/null)
  [ "$jobs" -ge 1 ] 2>/dev/null || jobs=4
  echo "[ensure_params_build] building libparams_c.so ($jobs jobs)..."
  local backup="$so.bak.$$"
  [ -f "$so" ] && cp -p "$so" "$backup" 2>/dev/null || true
  if ! (cd "$DIR" && PYTHONPATH="$PY_PATH" scons -j"$jobs" openpilot/common/libparams_c.so >> /tmp/params_build.log 2>&1); then
    # Surface the tail so a broken schema/toolchain is visible on the boot
    # screen instead of a silent fall-back to dev/mock mode (the full log is
    # in /tmp/params_build.log). Keep the previous working library: if scons
    # removed or truncated it before failing, mock params would crash manager.
    echo "[warn] ensure_params_build failed, keeping previous libparams_c.so if present"
    tail -5 /tmp/params_build.log
    if [ -f "$backup" ]; then mv -f "$backup" "$so"; fi
  else
    rm -f "$backup" 2>/dev/null || true
    # scons restores a cache hit with the cache entry's original mtime (this box
    # ends up with 1970-01-04), so the `-nt` test above keeps firing on every
    # boot even though the .so is current -- a full scons pass on each start.
    # Stamp the result with a real timestamp: the next boot compares against it
    # and skips, while a later params_keys.h change still wins because its mtime
    # moves past the stamp. A failed build skips the touch, so it is retried.
    touch "$so"
  fi
}

# Params registry guard (cp parity): a prebuilt checkout can retain
# libparams_c.so compiled from an older params_keys.h. Verify the loaded
# native registry against the checkout header; on mismatch rebuild the
# params library (stale scons-cache objects included) before manager starts.
# Best-effort: if the rebuild fails we boot anyway, loudly, like the old flow.
# Capture the bounded startup failure log around a launcher command (cp parity).
# Passive tee only: never reboots, never changes exit semantics. The interactive
# recovery display (system/ui/startup_recovery.py) and --repo auto-recovery stay
# available for manual use but are not wired into the boot path yet.
function run_startup_command {
  "$@" 2>&1 | python3 -m openpilot.common.startup_recovery --capture-log /tmp/carrot_startup_failure.log
  return "${PIPESTATUS[0]}"
}

function ensure_params_registry {
  # Per-boot skip: the check spawns a python that imports capnp+params (~3-5s
  # on the C3) EVERY boot. The registry can only disagree with the checkout
  # when the checkout or libparams_c.so changed, so cache a pass keyed by the
  # packaged source commit AND the params_keys.h content hash (git_src_commit
  # is written by build_stripped.sh; dev checkouts without it always re-check,
  # keeping dev behavior identical). A header change alone (e.g. a BOOL<->INT
  # fix) must invalidate the stamp even when git_src_commit is unchanged.
  local stamp="$DIR/.params_registry_ok"
  local src_commit=""
  [ -f "$DIR/git_src_commit" ] && src_commit="$(cat "$DIR/git_src_commit" 2>/dev/null)"
  local header_hash=""
  if command -v sha256sum >/dev/null 2>&1; then
    header_hash="$(sha256sum "$DIR/openpilot/common/params_keys.h" 2>/dev/null | awk '{print $1}')"
  fi
  # Without a hash we cannot detect header-only changes, so never skip.
  [ -n "$header_hash" ] || src_commit=""
  local stamp_value="$src_commit:$header_hash"
  if [ -n "$src_commit" ] && [ -f "$stamp" ] && [ "$(cat "$stamp" 2>/dev/null)" = "$stamp_value" ]; then
    return 0
  fi
  if ! PYTHONPATH="$PY_PATH" python3 "$DIR/openpilot/system/manager/params_check.py"; then
    echo "[warn] Native Params do not match this checkout; rebuilding libparams_c.so"
    local so="$DIR/openpilot/common/libparams_c.so"
    local backup="$so.bak.$$"
    [ -f "$so" ] && cp -p "$so" "$backup" 2>/dev/null || true
    rm -f "$DIR"/openpilot/common/params.*.os "$DIR"/openpilot/common/params_pyx.*.os \
          "$DIR"/openpilot/common/libparams_c.so "$DIR"/openpilot/common/libparams_c.a \
          "$stamp"
    if ! (cd "$DIR" && PYTHONPATH="$PY_PATH" scons -j"$(grep -c '^processor' /proc/cpuinfo 2>/dev/null || echo 4)" openpilot/common/libparams_c.so >> /tmp/params_build.log 2>&1); then
      echo "[warn] libparams_c.so rebuild failed; restoring previous library (see /tmp/params_build.log)"
      if [ -f "$backup" ]; then mv -f "$backup" "$so"; fi
      return 0
    fi
    rm -f "$backup" 2>/dev/null || true
  fi
  [ -n "$src_commit" ] && echo "$stamp_value" > "$stamp"
  return 0
}

# AGNOS 21 ships BlueZ and D-Bus and runs the Bluetooth stack under runit
# (services.sh): dbus, bluetooth (bluetoothd -P battery), bluealsa,
# bluetooth-radio (the WCN3990 bring-up helper) and bluetooth-param-watcher.
#
# Radio contract (same one upstream sunnypilot's AGNOS image uses):
#   /data/params/d/BluetoothEnabled == "1"  -> bluetooth-param-watcher raises
#                                              bluetooth-radio (adapter attaches)
#   cleared / anything else                 -> the watcher detaches the radio
# Upstream's BLE phone manager writes that param itself; this fork keeps it at
# 1 from boot because the Carrot Bluetooth HID remote needs the adapter even
# when sunnypilot's phone connection is off (the Carrot panel's radio switch
# can still clear it). The watcher and the radio helper need /dev/btpower and
# /dev/ttyHS1; without them the watcher leaves the radio down instead of
# letting runsv crash-loop it.
#
# BlueZ and D-Bus are part of the image; the apt fallback below only exists for
# older AGNOS images that still boot this checkout without the package.
ensure_bluez() {
  local param=/data/params/d/BluetoothEnabled
  local log=/tmp/bluez_install.log

  # Hold the image radio lease: the param watcher translates BluetoothEnabled=1
  # into `sv up bluetooth-radio`, exactly like upstream's set_bluetooth.sh did
  # for btattach.service.
  hold_radio_lease() {
    sudo mkdir -p /data/bluetooth >> "$log" 2>&1 || true
    if [ "$(cat "$param" 2>/dev/null)" != "1" ]; then
      printf '1' > "$param" 2>/dev/null || sudo sh -c "printf 1 > '$param'" 2>/dev/null || true
    fi
  }

  # bluetoothd and bluealsa are always-on runit services; recover them if
  # something (e.g. the Carrot panel's stop button) took them down.
  start_bluez_services() {
    sudo sv up bluetooth bluealsa >> "$log" 2>&1 || true
  }

  # Raise the radio service right away instead of waiting for the watcher's
  # next poll. Keep it down when the radio hardware is missing: the helper's
  # EDL probe fails there and runsv would restart it forever.
  start_carrot_bt_radio() {
    if [ ! -e /dev/ttyHS1 ] || [ ! -e /dev/btpower ]; then
      local missing=""
      [ ! -e /dev/ttyHS1 ] && missing="/dev/ttyHS1"
      [ ! -e /dev/btpower ] && missing="${missing}${missing:+, }/dev/btpower"
      echo "[ensure_bluez] ${missing} missing; this device/AGNOS lacks Bluetooth radio hardware, leaving bluetooth-radio down" >> "$log"
      sudo sv down bluetooth-radio >> "$log" 2>&1 || true
      return 0
    fi
    sudo sv up bluetooth-radio >> "$log" 2>&1 || true
  }

  hold_radio_lease

  if command -v bluetoothctl >/dev/null 2>&1 && command -v bluetoothd >/dev/null 2>&1; then
    # Fast path: BlueZ is in the image - hold the lease and raise the services now.
    echo "[ensure_bluez] bluez already present; BluetoothEnabled=1, raising radio" >> "$log"
    start_bluez_services
    start_carrot_bt_radio
    return 0
  fi

  # Fallback for images without bluez: hold the lease, then install the package
  # in the background; the param watcher raises the radio once bluetoothd and
  # the hardware nodes exist (and start_carrot_bt_radio runs again here).
  echo "[ensure_bluez] bluez missing; BluetoothEnabled=1, installing in background" >> "$log"

  # If a previous install attempt already ran (and failed), do NOT retry here.
  # If BlueZ eventually gets installed later, a subsequent call to ensure_bluez()
  # picks it up via the fast path above.
  [ -f /tmp/.bluez_install_attempted ] && return 0
  touch /tmp/.bluez_install_attempted

  (
    if sudo apt-get update >> "$log" 2>&1; then
      if sudo apt-get install -y bluez >> "$log" 2>&1; then
        start_bluez_services
        start_carrot_bt_radio
        echo "[ensure_bluez] installed and started" >> "$log"
      else
        echo "[ensure_bluez] install failed" >> "$log"
      fi
    else
      echo "[ensure_bluez] apt-get update failed" >> "$log"
    fi
  ) &
}

# Per-stage boot timing: append "HH:MM:SS.nanos stage" lines to /tmp/launch_ts.log
# so a slow boot can be attributed to its exact stage over serial/ssh without
# re-running anything. Cost is one date(1) spawn per stage, ~1ms.
launch_stage() {
  echo "$(date '+%H:%M:%S.%N') $*" >> /tmp/launch_ts.log 2>/dev/null
  return 0
}

# Stock AGNOS runs /usr/comma/comma.sh in the unrestricted `app` tier. When
# openpilot is launched manually from SSH/tmux (e.g. install.sh or a recovery
# restart), it inherits /dev/cpusets/background (cpuset.cpus=0-1,
# cpu.rt_runtime_us=0) and /sys/fs/cgroup/background/ssh. In that tier even root
# gets EPERM from SCHED_FIFO and CPU 3 affinity, so pandad's
# `assert(set_realtime_priority(54) == 0)` / `assert(set_core_affinity({3}) == 0)`
# crash-loops forever and the whole control stack never starts. Move the launcher
# into the app/root cgroups before spawning any managed process.
ensure_app_cgroup() {
  local pid="$$"
  local v1=/dev/cpusets
  local v2=/sys/fs/cgroup
  [ -f "$v1/cgroup.procs" ] && {
    echo "$pid" 2>/dev/null > "$v1/cgroup.procs" || \
      sudo -n sh -c "echo $pid > $v1/cgroup.procs" 2>/dev/null || true
  }
  [ -f "$v2/cgroup.procs" ] && {
    echo "$pid" 2>/dev/null > "$v2/cgroup.procs" || \
      sudo -n sh -c "echo $pid > $v2/cgroup.procs" 2>/dev/null || true
  }
}

launch() {
  : > /tmp/launch_ts.log 2>/dev/null
  launch_stage "launch enter"
  ensure_app_cgroup
  # AGNOS invokes this script from /data/openpilot; a manual SSH/tmux restart
  # may start from /home/comma, which breaks every relative `cd` and `./manager.py`.
  cd "$DIR" 2>/dev/null || true
  [ -f "$DIR/.git/index.lock" ] && rm -f "$DIR/.git/index.lock"

  if [ -f "${DIR}/.overlay_init" ]; then
    # 用 git 自己判断，而不是文件 mtime。旧写法 `find "${DIR}/.git" -newer
    # .overlay_init` 有两个坑：updater 每轮 `git fetch` 都会刷新 .git/FETCH_HEAD
    # 和 .git/objects（→ 永远判定「本地已修改」），而换成年月日的 mtime 比对又会被
    # 目录自身的 mtime 带上（建/删文件都会动它）。后果一样：下载好的更新死活装不上，
    # 版本停在旧的 → updater 又看到新更新 → 再下载 → 再跳过，无限循环。
    # 2026-10-29 在 tizi 上实测：finalized 已是新 commit、git status 干净，但
    # .git/FETCH_HEAD 比 .overlay_init 新 6 分钟，每轮都被跳过。
    # --untracked-files=no：build 产物（prebuilt 等）不算「用户修改」。
    # --ignore-submodules=all：子模块里的编译产物同样不算。scons 会重写 panda 的
    # 4 个 board/obj 固件（bootstub/panda.bin.signed 等），父仓随即显示
    # `panda 948072db...-dirty`，旧判据每轮启动都判成「本地已修改」→ finalized
    # 永远装不上 → updater 又看到远端更新 → 再下载 → 再跳过，形成「一直提示
    # 更新、一直跳更新」的死循环（2026-11-08 在 tizi 上实测：finalized 已是
    # 9fc35f63a、.overlay_consistent 齐全、old_openpilot 不存在，只差这行）。
    if [ -n "$(git -C "${DIR}" status --porcelain --untracked-files=no --ignore-submodules=all 2>/dev/null)" ]; then
      echo "${DIR} has been modified, skipping overlay update installation"
    elif [ -f "${STAGING_ROOT}/finalized/.overlay_consistent" ] && [ ! -d /data/safe_staging/old_openpilot ]; then
      echo "Valid overlay update found, installing"
      local launcher="${BASH_SOURCE[0]}"
      # The finalized tree carries a prebuilt from the running tree. It is
      # only valid for the same source commit: when the update actually
      # changes code, drop it so build.py runs once against the new tree.
      # Same-version swaps keep it and skip the build entirely.
      if ! cmp -s "${STAGING_ROOT}/finalized/git_src_commit" "$DIR/git_src_commit"; then
        echo "overlay update changes the source commit; dropping carried prebuilt"
        rm -f "${STAGING_ROOT}/finalized/prebuilt"
      fi
      mv "$DIR" /data/safe_staging/old_openpilot
      mv "${STAGING_ROOT}/finalized" "$DIR"
      cd "$DIR"
      launch_stage "overlay update swapped in"
      echo "Restarting launch script ${launcher}"
      unset AGNOS_VERSION
      exec "${launcher}"
    fi
  fi

  # The installer checks the submodules out as part of clone. When that clone is
  # cut short (factory reset, power loss, timeout) the directories still exist
  # but are empty, and the index can lose its gitlinks too. build.py then dies on
  # a bare `import opendbc`, and on a fresh install there is no SSH yet, so all
  # the user gets is a black screen. Say what is wrong and try to repair it here.
  local empty_subs=()
  for sub in msgq_repo opendbc_repo rednose_repo teleoprtc_repo tinygrad_repo jetlink_repo; do
    [ -d "$sub" ] && [ -n "$(ls -A "$sub" 2>/dev/null)" ] || empty_subs+=("$sub")
  done
  if [ ${#empty_subs[@]} -gt 0 ]; then
    echo "[warn] submodules not checked out: ${empty_subs[*]}"
    # Bounded: a slow or blocked network must not hold the boot forever. The
    # full set of submodules takes a few minutes on a C3X over wifi.
    GIT_LFS_SKIP_SMUDGE=1 timeout 240 git submodule update --init "${empty_subs[@]}" >/dev/null 2>&1
    local still_empty=()
    for sub in "${empty_subs[@]}"; do
      [ -n "$(ls -A "$sub" 2>/dev/null)" ] || still_empty+=("$sub")
    done
    if [ ${#still_empty[@]} -eq 0 ]; then
      echo "[warn] submodules recovered"
    else
      echo "[error] submodules still empty: ${still_empty[*]}"
      echo "[error] from a shell: cd $DIR && GIT_LFS_SKIP_SMUDGE=1 git submodule update --init --recursive"
      echo "[error] if that reports no submodule mapping, the index lost its gitlinks:"
      echo "[error]   git reset --mixed HEAD && git submodule update --init --recursive"
    fi
  fi

  ln -sfn "$(pwd)" /data/pythonpath

  # submodule package symlinks for bare `import opendbc`/`import jetlink` on device;
  # PY_PATH below also carries the explicit submodule dirs. On PC these come from editable installs.
  ln -sfn msgq_repo/msgq msgq
  ln -sfn opendbc_repo/opendbc opendbc
  ln -sfn rednose_repo/rednose rednose
  ln -sfn teleoprtc_repo/teleoprtc teleoprtc
  ln -sfn tinygrad_repo/tinygrad tinygrad
  ln -sfn jetlink_repo/jetlink jetlink
  # Resolve Python interpreter and path once, then reuse in service loops.
  # Create .pydeps early so PY_PATH already includes it and does not need
  # to be recomputed after pip install.
  mkdir -p "$PYDEPS_DIR"
  PY=$(find_python python3.12) || PY=python3
  PY_PATH=$(setup_python_path "$DIR")
  export PY PY_PATH
  launch_stage "env ready"

  # hardware specific init
  if [ -f /AGNOS ]; then
    # with Jetlink on, draw nothing from its USB-C port from boot (docs/porting.md in jetlink)
    sudo -n bash jetlink/comma/jetlink-root.sh boot /data/params/d/JetlinkLink &
    agnos_init
    # after agnos_init, the AGNOS updater needs NetworkManager. systemd-cat: errors go to the journal
    until setsid -w systemd-cat -t networkd python3 "$DIR/openpilot/system/networkd.py" < /dev/null; do sleep 1; done &
    launch_stage "agnos_init done"

    # PYTHONPATH must be the SAME set as PY_PATH, not just $PWD.
    #
    # manager.py is started later with `./manager.py` and inherits PYTHONPATH, and
    # openpilot/system/manager/process.py launches every daemon via
    # subprocess.Popen(...) with no env= argument, so every daemon inherits it too.
    # With PYTHONPATH=$PWD alone, /data/.pydeps was on PY_PATH but NOT on the
    # environment, so daemons could not import the pip deps that bootstrap_deps()
    # installs there. The concrete symptom on a C3 was carrot_navi printing
    # "aiohttp is not installed; 7714 v2 WebSocket receiver cannot start" and then
    # idling forever, so port 7714 never listened while the process looked healthy.
    #
    # aid/webui were unaffected only because keep_alive passes PYTHONPATH="$py_path"
    # explicitly; manager's children get no such help.
    export PYTHONPATH="$PY_PATH"
    link_repos

    # Use a PyPI mirror by default; the device's network currently cannot reach
    # pypi.org (it resolves to a placeholder IP), so Aliyun mirror is used.
    export PIP_INDEX_URL="${PIP_INDEX_URL:-https://mirrors.aliyun.com/pypi/simple/}"

    # Bootstrap shared Python deps. The first attempt runs inline so the common
    # case (deps already installed) costs one import check. If it is not satisfied
    # yet, a background loop keeps retrying until the deps import so aid/webui
    # recover without a manual restart.
    if bootstrap_deps; then
      echo "[bootstrap_deps] satisfied at boot" >> /tmp/bootstrap.log
    else
      echo "[bootstrap_deps] not satisfied at boot; retrying in background" >> /tmp/bootstrap.log
      bootstrap_deps_retry >> /tmp/bootstrap.log 2>&1 &
    fi
    launch_stage "bootstrap_deps done"
  fi

  sudo mkdir -p /cache/tsk
  sudo chown comma:comma /cache/tsk

  # AGNOS-specific hardware detection (slow on first boot, cached afterwards)
  [ -f /AGNOS ] && { set_tici_hw; set_lite_hw; }
  launch_stage "hw detection done"

  # Build Params .so before services need it; after an overlay update it is
  # missing and would cause webui to fall back to dev/mock mode.
  ensure_params_build
  launch_stage "params .so ready"

  # Hold the image's Bluetooth radio lease (BluetoothEnabled=1, upstream
  # sunnypilot's contract) and raise bluetoothd/bluetooth-radio for the Carrot
  # Bluetooth HID remote. Falls back to installing bluez on older images.
  ensure_bluez

  # The AGNOS updater needs pyserial before agnos_init ever runs (see
  # ensure_updater_deps). Do it here too so the dependency is satisfied even when
  # AGNOS is already current and agnos_init returns early.
  ensure_updater_deps
  launch_stage "bluez/updater deps done"

  # Start AI and WebUI before the AGNOS OS update so they stay reachable even
  # if the updater loops waiting for user confirmation. Both are niced down:
  # they are network conveniences, not the driving stack. On mici (8 cores)
  # webuid alone averaged ~23% CPU lifetime; at load ~13 during a drive every
  # runnable task competes with camerad/modeld, whose frame gaps cascade into
  # commIssue / locationdTemporaryError alerts. nice only bites under
  # contention - offroad the driving stack is idle and these still get CPU.
  keep_alive aid ai/aid.py 5090 45 10 &
  keep_alive webui webui/webuid.py 5080 45 10 &

  # Ensure DRM fd socket is available for the native UI. On devices where the
  # panel backlight is present but the touch controller did not probe, the
  # system magic.service fails; we fall back to a virtual touch device and a
  # userspace magic.py instance.
  # EGL vendor symlinks must point at the Adreno blob on every comma device:
  # a stale overlay/upper symlink at mesa (e.g. left by a previous image's
  # self-heal) SIGSEGVs magic.py before it can serve /tmp/drmfd.sock, and the
  # UI splash-loops for lack of a DRM master fd. Idempotent, fails safe.
  ensure_egl_vendor
  is_comma_big_hw && { ensure_touch_input; ensure_magic_service; }
  launch_stage "egl/touch/magic ready"

  # sshd boot guarantee. On AGNOS 21 ssh and adbd are runit services that are
  # down by default; param_watcher.sh raises them from SshEnabled/AdbEnabled,
  # but this guarantees ssh is up before agnos_init even on the very first boot
  # (or if the parameter watcher is still catching up), so the device stays
  # reachable while headless-waiting for an AGNOS update. Idempotent.
  if [ -f /data/params/d/SshEnabled ] && [ "$(< /data/params/d/SshEnabled)" = "1" ]; then
    sudo sv up ssh 2>/dev/null || true
  fi

  # AGNOS OS update (may loop updater)
  [ -f /AGNOS ] && agnos_init

  tmux capture-pane -pq -S-1000 > /tmp/launch_log
  launch_stage "pre-build stages done"

  # Font atlases are produced by the ui SConscript, but with prebuilt present
  # scons is skipped entirely. An overlay-update swap replaces the tree with a
  # copy whose untracked atlases were whiteouted by the updater's git clean,
  # leaving no pre-baked fonts: every boot then re-bakes CJK fallbacks and
  # crawls through startup. Regenerate just the atlases in that case.
  #
  # Upstream master 736fcd0951. PYTHONPATH is explicit here because $PY resolves
  # to the system python3.12 on AGNOS, while pyray lives in /usr/local/venv.
  #
  # The bake is pure-CPU raylib rasterization with no shared state with the
  # scons build below, so on an OTA-install boot the two run CONCURRENTLY:
  # ~40s of font baking hides inside the ~50s build instead of stacking in
  # front of it (fonts only matter once the UI renders, after both finish).
  local font_pid=""
  if ! ls "$DIR"/openpilot/selfdrive/assets/fonts/OpFont-*-*.* >/dev/null 2>&1; then
    echo "[fonts] font atlases missing, regenerating (parallel with build)"
    (cd "$DIR" && PYTHONPATH="$PY_PATH" "$PY" openpilot/selfdrive/assets/fonts/process.py >> /tmp/font_bake.log 2>&1) &
    font_pid=$!
  fi

  cd openpilot/system/manager
  # The prebuilt marker only means "the last build succeeded". If an OTA
  # artifact carry only half-landed (marker kept, pandad binary whiteouted),
  # pandad.py crashloops with FileNotFoundError './pandad' and the car cannot
  # engage. Verify the essential artifact before trusting the marker.
  if [ -f "$DIR/prebuilt" ] && [ ! -x "$DIR/openpilot/selfdrive/pandad/pandad" ]; then
    echo "[build] prebuilt marker present but pandad binary missing, forcing rebuild"
    rm -f "$DIR/prebuilt"
  fi
  if [ ! -f "$DIR/prebuilt" ]; then
    # scons writes its objects and temporary output under TMPDIR, which defaults
    # to /tmp on the root partition. On a C3X that partition is ~4.3G and has
    # well under 500M free after an install, so a full build can die halfway
    # through with "No space left on device". /data has tens of GB, and AGNOS's
    # comma.sh has already recreated /data/tmp for us by this point.
    if mountpoint -q /data; then
      export TMPDIR=/data/tmp
      mkdir -p "$TMPDIR"
    fi
    # Keep the build log on /data. A fresh install has no SSH, and the old
    # one-line warning then left a black screen with no way to find out why.
    # tee, not a redirect: build.py draws the 0-100% progress bar on the screen
    # and swallowing it would leave the user staring at a frozen frame.
    BUILD_LOG=/data/build.log
    ./build.py 2>&1 | tee "$BUILD_LOG"
    build_rc=${PIPESTATUS[0]}
    if [ "$build_rc" -eq 0 ]; then
      touch "$DIR/prebuilt"
    else
      echo "[error] build.py failed (exit $build_rc), log: $BUILD_LOG"
      tail -n 20 "$BUILD_LOG" 2>/dev/null | sed 's/^/[error] /'
    fi
  fi
  if [ -n "$font_pid" ]; then
    if ! wait "$font_pid"; then
      echo "[warn] font atlas regeneration failed; UI will bake fallbacks at startup"
    fi
  fi
  launch_stage "fonts+build done"
  ensure_params_registry
  launch_stage "params registry ok"
  run_startup_command ./manager.py
  launch_stage "manager exited"

  while true; do sleep 1; done
}

launch
