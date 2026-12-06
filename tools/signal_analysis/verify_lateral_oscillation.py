#!/usr/bin/env python3
"""Quantify lateral torque oscillation in an openpilot qlog.

Usage:
  python tools/signal_analysis/verify_lateral_oscillation.py <qlog-path>

The script reports the dominant frequency of the steering torque command, how
often the command is saturated, and the dominant frequency of the planned
curvature.  A high-frequency torque oscillation together with a smooth plan is
the signature of an under-damped torque loop (steering wheel wobble).
"""

from __future__ import annotations

import argparse
import bisect
import math
import os
import sys

import numpy as np

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for path in ('', 'opendbc_repo', 'msgq_repo', 'panda'):
  sys.path.insert(0, os.path.join(REPO_ROOT, path))

from openpilot.cereal import log as cereal_log  # noqa: E402

SATURATION = 0.98
OSCILLATION_HZ = (1.5, 8.0)
PLAN_SMOOTH_HZ = 1.0
MIN_FAST_FRAMES = 30
FAIL_TORQUE_STD = 0.12
FAIL_SATURATION_RATIO = 0.02


def _nearest(times, entries, t, tol=0.12):
  if not len(times):
    return None
  i = bisect.bisect_left(times, t)
  candidates = [j for j in (i - 1, i) if 0 <= j < len(times) and abs(times[j] - t) <= tol]
  if not candidates:
    return None
  return entries[min(candidates, key=lambda j: abs(times[j] - t))]


def _finite(fn, default=float('nan')):
  try:
    value = fn()
    return float(value) if value is not None else default
  except Exception:
    return default


def _dominant_freq(values, dt, band):
  values = np.asarray(values, float)
  values = values[np.isfinite(values)]
  if len(values) < 16:
    return float('nan')
  centered = values - np.mean(values)
  spectrum = np.abs(np.fft.rfft(centered * np.hanning(len(centered))))
  freqs = np.fft.rfftfreq(len(centered), dt)
  mask = (freqs >= band[0]) & (freqs <= band[1])
  if not mask.any():
    return float('nan')
  return float(freqs[mask][int(np.argmax(spectrum[mask]))])


def analyze(path: str, min_speed: float) -> dict:
  with open(path, 'rb') as f:
    events = list(cereal_log.Event.read_multiple_bytes(f.read()))
  if not events:
    raise ValueError('empty qlog')

  streams = {}
  for event in events:
    streams.setdefault(event.which(), []).append(event)

  car_state = streams.get('carState', [])
  car_control = streams.get('carControl', [])
  controls_state = streams.get('controlsState', [])
  t0 = events[0].logMonoTime

  def stamp(event):
    return (event.logMonoTime - t0) / 1e9

  control_times = np.array([stamp(m) for m in car_control])
  controls_times = np.array([stamp(m) for m in controls_state])

  samples = []
  for event in car_state:
    state = event.carState
    t = stamp(event)
    control = _nearest(control_times, car_control, t)
    control_state = _nearest(controls_times, controls_state, t)
    if control is None or control_state is None:
      continue
    if not bool(control.carControl.latActive):
      continue
    speed = _finite(lambda: state.vEgo)
    if speed < min_speed:
      continue
    samples.append(dict(
      t=t,
      speed=speed,
      torque=_finite(lambda: control.carControl.actuators.torque),
      curvature=_finite(lambda: control_state.controlsState.desiredCurvature),
    ))

  if len(samples) < MIN_FAST_FRAMES:
    return dict(frames=len(samples), verdict='INCONCLUSIVE',
                reason=f'only {len(samples)} latActive frames above {min_speed} m/s')

  times = np.array([s['t'] for s in samples])
  dt = float(np.median(np.diff(times)))
  torque = np.array([s['torque'] for s in samples])
  curvature = np.array([s['curvature'] for s in samples])
  torque = torque[np.isfinite(torque)]
  curvature = curvature[np.isfinite(curvature)]

  torque_hz = _dominant_freq(torque, dt, OSCILLATION_HZ)
  plan_hz = _dominant_freq(curvature, dt, (0.1, OSCILLATION_HZ[1]))
  saturation_ratio = float(np.mean(np.abs(torque) >= SATURATION)) if len(torque) else float('nan')
  torque_std = float(np.std(torque)) if len(torque) else float('nan')

  oscillating = (
    math.isfinite(torque_hz) and math.isfinite(torque_std)
    and torque_std > FAIL_TORQUE_STD
    and saturation_ratio > FAIL_SATURATION_RATIO
  )
  smooth_plan = not (math.isfinite(plan_hz) and plan_hz >= PLAN_SMOOTH_HZ)
  verdict = 'FAIL_WOBBLE' if oscillating and smooth_plan else 'PASS'

  return dict(
    frames=len(samples),
    duration_s=float(times[-1] - times[0]),
    dt_s=dt,
    speed_min=float(min(s['speed'] for s in samples)),
    speed_max=float(max(s['speed'] for s in samples)),
    torque_hz=torque_hz,
    torque_std=torque_std,
    saturation_ratio=saturation_ratio,
    plan_hz=plan_hz,
    verdict=verdict,
  )


def main() -> int:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('qlog', help='path to an uncompressed qlog file')
  parser.add_argument('--min-speed', type=float, default=8.0,
                      help='minimum vEgo in m/s (default: 8)')
  args = parser.parse_args()

  result = analyze(args.qlog, args.min_speed)
  for key, value in result.items():
    if isinstance(value, float):
      print(f'{key:20s} {value:.4f}')
    else:
      print(f'{key:20s} {value}')
  return 0 if result.get('verdict') == 'PASS' else 1


if __name__ == '__main__':
  raise SystemExit(main())
