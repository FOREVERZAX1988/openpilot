#!/usr/bin/env python3
"""The standstill exemption of the gyro<->camodo yaw-rate cross-check.

Route 00000003--37ada6fd6a--0 (C3, staging 07634dda): while the friend's car
sat at vEgo=0.00 with ~60 deg of steering in a parking lot, the IMU honestly
reported body twist (|gyro z| ~ 0.025 rad/s) while the model reported yaw=0
with a tiny std. The cross-check tripped 12 times in 2.2 s, the gyro budget
latched, inputsOK went false and locationdTemporaryError soft-disabled
repeatedly while engaged. Below walking speed the check must be exempt; while
moving it must still catch genuine IMU/vision divergence.

Route 00000015--30103a5e7f--0: while driving straight at 10-12 m/s body/road
vibration leaked +-0.3 rad/s into the yaw-rate channel against camodo yaw
0 +- 0.005, sitting exactly on the 30*std threshold. The live check must filter
that vibration out while still catching a smooth persistent divergence.
"""
import unittest

from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.locationd.gyro_crosscheck import (
  GyroYawrateCrosscheck,
  YAWRATE_CROSSCHECK_MIN_SPEED,
  YAWRATE_CROSS_ERR_CHECK_FACTOR,
  YAWRATE_FILTER_WINDOW,
  YAWRATE_PERSIST_FRAMES,
  YAWRATE_VIBRATION_FACTOR,
  gyro_yawrate_crosscheck_valid)

# Route 00000003 worst trip: gyro z=-0.0254, KF bias=0, camodo mean=0.0094,
# camodo yaw std=0.00101 -> err 0.0348 vs threshold 0.0303 rad/s.
TRIP_GYRO = -0.0254
TRIP_BIAS = 0.0
TRIP_MEAN = 0.0094
TRIP_STD = 0.00101


def _valid(gyro, bias, mean, std, speed):
  return gyro_yawrate_crosscheck_valid(gyro, bias, mean, std, speed)


class TestStandstillExemption(OpenpilotTestCase):
  def test_route_00000003_standstill_steering_trip_is_exempt(self):
    """The exact route condition (vEgo=0, steering 60 deg) no longer trips."""
    assert _valid(TRIP_GYRO, TRIP_BIAS, TRIP_MEAN, TRIP_STD, 0.0)

  def test_a_wild_standstill_reading_is_still_exempt_here(self):
    """Even a large standstill mismatch passes: the magnitude sanity gate
    (ROTATION_SANITY_CHECK, applied by the caller) is what catches garbage."""
    assert _valid(-1.0, 0.0, 0.0, TRIP_STD, 0.0)

  def test_exemption_boundary_is_the_min_speed(self):
    """0.99 m/s exempt, exactly MIN_SPEED (crawling) the check applies."""
    assert _valid(TRIP_GYRO, TRIP_BIAS, TRIP_MEAN, TRIP_STD, YAWRATE_CROSSCHECK_MIN_SPEED - 0.01)
    assert not _valid(TRIP_GYRO, TRIP_BIAS, TRIP_MEAN, TRIP_STD, YAWRATE_CROSSCHECK_MIN_SPEED)


class TestMovingStillChecked(OpenpilotTestCase):
  def test_same_divergence_while_moving_still_trips(self):
    """Low-speed exemption must not weaken the check while actually driving."""
    assert not _valid(TRIP_GYRO, TRIP_BIAS, TRIP_MEAN, TRIP_STD, 2.0)

  def test_agreement_while_moving_passes(self):
    assert _valid(0.0100, 0.0005, 0.0090, TRIP_STD, 2.0)

  def test_tolerance_is_factor_times_std(self):
    """err just under/over factor*std: the tripwire keeps its calibration."""
    std = 0.004
    mean, bias, gyro = 0.05, 0.0, 0.05 + YAWRATE_CROSS_ERR_CHECK_FACTOR * std
    assert not _valid(gyro + 1e-6, bias, mean, std, 10.0)
    assert _valid(gyro - 1e-6, bias, mean, std, 10.0)

  def test_bias_is_subtracted_before_comparison(self):
    std, mean = 0.004, 0.0
    bias = -0.02
    gyro = bias  # sensor reads exactly the bias: zero true yaw
    assert _valid(gyro, bias, mean, std, 10.0)


class TestFilteredCrosscheck(OpenpilotTestCase):
  """The live check filters gyro yaw rate so vibration is not a fault."""

  def _warm(self, check, gyro, mean=0.0, std=TRIP_STD, speed=10.0):
    for _ in range(YAWRATE_FILTER_WINDOW - 1):
      assert check.valid(gyro, 0.0, mean, std, speed)

  def test_route_00000015_vibration_does_not_trip(self):
    """Straight driving at 10-12 m/s with +-0.31 rad/s gyro yaw oscillation
    against camodo yaw ~= 0 +- 0.005 must never report INVALID."""
    check = GyroYawrateCrosscheck()
    for i in range(300):
      gyro = 0.31 * (1 if (i // 10) % 2 == 0 else -1)
      assert check.valid(gyro, 0.0, 0.0, 0.005, 11.0), f"tripped at sample {i}"

  def test_smooth_persistent_divergence_still_trips(self):
    """A constant diverging gyro against smooth vision keeps the original
    threshold and latches after the persistence window."""
    check = GyroYawrateCrosscheck()
    self._warm(check, TRIP_GYRO, mean=TRIP_MEAN, speed=2.0)
    for _ in range(YAWRATE_PERSIST_FRAMES - 1):
      assert check.valid(TRIP_GYRO, TRIP_BIAS, TRIP_MEAN, TRIP_STD, 2.0)
    for _ in range(10):
      assert not check.valid(TRIP_GYRO, TRIP_BIAS, TRIP_MEAN, TRIP_STD, 2.0)

  def test_isolated_glitch_is_ignored(self):
    """One outlier sample must not trip and must not latch a bad run."""
    check = GyroYawrateCrosscheck()
    for _ in range(YAWRATE_FILTER_WINDOW + 10):
      assert check.valid(0.0100, 0.0005, 0.0090, TRIP_STD, 2.0)
    assert check.valid(-0.5, 0.0005, 0.0090, TRIP_STD, 2.0)
    for _ in range(10):
      assert check.valid(0.0100, 0.0005, 0.0090, TRIP_STD, 2.0)

  def test_standstill_is_exempt_and_warms_the_filter(self):
    check = GyroYawrateCrosscheck()
    for i in range(YAWRATE_FILTER_WINDOW + 5):
      assert check.valid(0.03 * (1 if i % 2 else -1), 0.0, 0.0, TRIP_STD, 0.0)

  def test_constant_divergence_above_tolerance_trips(self):
    """With no jitter the base 30*std tolerance still applies."""
    check = GyroYawrateCrosscheck()
    self._warm(check, 0.13, mean=0.0, std=0.004, speed=10.0)
    for _ in range(YAWRATE_PERSIST_FRAMES - 1):
      assert check.valid(0.13, 0.0, 0.0, 0.004, 10.0)
    assert not check.valid(0.13, 0.0, 0.0, 0.004, 10.0)

  def test_vibration_widens_tolerance_by_factor_times_jitter(self):
    """Oscillation of amplitude A has RMS jitter ~A; tolerance becomes factor*A."""
    check = GyroYawrateCrosscheck()
    amplitude = 0.10
    for i in range(80):
      gyro = amplitude * (1 if i % 2 == 0 else -1)
      assert check.valid(gyro, 0.0, 0.0, 0.004, 10.0), f"tripped at {i}"
    assert YAWRATE_VIBRATION_FACTOR * amplitude > YAWRATE_CROSS_ERR_CHECK_FACTOR * 0.004

  def test_reset_clears_history(self):
    check = GyroYawrateCrosscheck()
    for _ in range(YAWRATE_FILTER_WINDOW + 5):
      check.valid(1.0, 0.0, 0.0, 0.001, 10.0)
    check.reset()
    assert check.valid(0.0100, 0.0, 0.0090, TRIP_STD, 2.0)


if __name__ == "__main__":
  unittest.main()
