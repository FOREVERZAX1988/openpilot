#!/usr/bin/env bash

export OMP_NUM_THREADS=1
export MKL_NUM_THREADS=1
export NUMEXPR_NUM_THREADS=1
export OPENBLAS_NUM_THREADS=1
export VECLIB_MAXIMUM_THREADS=1

# models get lower priority than ui
# - ui is ~5ms
# - modeld is 20ms
# - DM is 10ms
# in order to run ui at 60fps (16.67ms), we need to allow
# it to preempt the model workloads. we have enough
# headroom for this until ui is moved to the CPU.
export QCOM_PRIORITY=12

if [ -z "$AGNOS_VERSION" ]; then
  export AGNOS_VERSION="20.6.18"
fi

# RTC-less clone devices boot at 1970; every TLS operation (pip mirror,
# athena, sunnylink, git) fails certificate validation until the clock is
# sane, and nothing else syncs time this early. HTTP needs no TLS, so pull
# the date from an HTTP response header. This is sourced before WiFi is up,
# so poll briefly for DNS first; bounded and only when the clock is
# actually implausible.
#
# This block runs on EVERY launcher invocation while the clock is bogus
# (the overlay-install boot execs the launcher a second time), and a cold
# python3 startup costs seconds on a freshly swapped tree, so the DNS
# probe uses getent(1) first and only falls back to python3. The comma in
# an HTTP Date header ("Sun, 09 Nov ...") makes `date -s` fail with
# "Invalid argument", which silently kept the clock at 1970 for the whole
# boot - and turned every boot into a ~2min sync timeout. Strip it.
if [ "$(date +%s)" -lt 1735689600 ]; then
  _sync_tries=0
  while [ "$_sync_tries" -lt 6 ]; do
    if ! getent hosts www.baidu.com >/dev/null 2>&1 && \
       ! python3 -c "import socket; socket.getaddrinfo('www.baidu.com', None)" >/dev/null 2>&1; then
      sleep 2
      _sync_tries=$((_sync_tries + 1))
      continue
    fi
    for _sync_url in http://www.baidu.com http://www.qq.com http://github.com; do
      _sync_date=$(curl -fsSI -m 8 "$_sync_url" 2>/dev/null | grep -i '^date:' | cut -d' ' -f2- | tr -d '\r')
      if [ -n "$_sync_date" ]; then
        sudo date -s "${_sync_date/, /}" >/dev/null 2>&1 && break 2
      fi
    done
    break
  done
  unset _sync_tries _sync_url _sync_date
fi

export STAGING_ROOT="/data/safe_staging"

# jetlink asks for a 4 MB SO_SNDBUF per frame stream (jetlink/transport/tcp.py
# _tune), but AGNOS' default net.core.wmem_max (229376 = 224 KB) clamps it
# back. A single lossless/hevc warp frame is ~390 KB, so a clamped socket
# cannot hold one frame: sendmsg blocks waiting for the kernel to drain ~30 KB
# at a time, which shows up as 50-65 ms sends and makes the large model's
# pacer demote to 15/10 Hz. Raise the ceiling so a whole frame fits. /etc is
# read-only on AGNOS, so sysctl must be applied at launcher time; sudo -n is
# passwordless here (same mechanism the clock sync above relies on).
sudo -n sysctl -w net.core.wmem_max=4194304 >/dev/null 2>&1 || true

# jetlink's runtime codec switch: with JETLINK_PARAMS_ROOT set, writing "1"
# to <root>/JetlinkForceHevc opts the next hello into HEVC (for testing a
# hardware-decoder build) without restarting manager. Unset elsewhere, so a
# bare jetlink never reads the machine's params store.
export JETLINK_PARAMS_ROOT="/data/params/d"

# Post-mortem capture for native crashes (e.g. RLSW software-rasterizer
# segfaults in the ui process). Cores land in /data/coredumps with the
# crashing binary name and epoch; /data has tens of GB free and a ui core
# is ~200MB. Best-effort: never block boot if sudo or the filesystem
# refuses. Reset across reboots via core_pattern, so re-applied on every
# launch here.
ulimit -c 2097152 2>/dev/null || true
# 777: the kernel writes the core with the crashing process's uid (comma),
# and a root-owned 755 dir silently swallows every dump.
sudo -n sh -c 'mkdir -p /data/coredumps && chmod 777 /data/coredumps && echo "/data/coredumps/core-%e-%p-%t" > /proc/sys/kernel/core_pattern' 2>/dev/null || true

# NOTE: do not disable the cabin camera by device model here. Clone C3 units
# report model "comma tici" but DO have a working OS04C10 cabin camera; the
# camerad bringup-failure path (sensor_missing) already keeps hardware without
# that camera healthy, so disabling by model string only breaks clones.
