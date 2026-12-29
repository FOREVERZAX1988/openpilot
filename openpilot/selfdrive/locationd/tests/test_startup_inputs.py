#!/usr/bin/env python3
"""inputsOK during locationd bring-up.

Every recorded route from the C3 in question (2026-10-12 boot, 71 segments)
shows deviceMotion.inputsOK=false only while the filter is still uninitialized
(deviceMotion.valid=false), on the first cameraOdometry frames of the drive:
route 0000001d published 6 false frames over 0.23 s (t=5.29-5.51 s),
route 0000001e 3 frames (t=5.59-5.66 s), route 00000015 2 frames
(t=6.83-6.88 s). In each case carState or extrinsicsCalibration had not turned
valid yet and sm.all_valid() dragged inputsOK down -- bring-up is not a sensor
fault. selfdrived's 1 s hold absorbed those, but a slower start (panda/CAN late,
PoseCalibrator still running) would stretch the same window past the hold and
raise locationdTemporaryError for every drive.
"""
import unittest

from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.locationd.locationd import device_motion_inputs_valid


class TestStartupInputsOK(OpenpilotTestCase):
  def test_bring_up_without_car_state_or_extrinsics_stays_valid(self):
    """The exact 0000001d/1e/15 pattern: filter not initialized, one feeding
    service still invalid, critical budgets clean -> inputsOK must stay true."""
    assert device_motion_inputs_valid(False, True, car_state_valid=False, extrinsics_calibration_valid=False)
    assert device_motion_inputs_valid(False, True, car_state_valid=True, extrinsics_calibration_valid=False)
    assert device_motion_inputs_valid(False, True, car_state_valid=False, extrinsics_calibration_valid=True)

  def test_uninitialized_filter_still_reports_critical_budget_trips(self):
    """An invalid gyro/accel/camodo budget is a real fault even before init."""
    assert not device_motion_inputs_valid(False, False, car_state_valid=True, extrinsics_calibration_valid=True)

  def test_initialized_filter_requires_both_feeding_services(self):
    assert device_motion_inputs_valid(True, True, car_state_valid=True, extrinsics_calibration_valid=True)
    assert not device_motion_inputs_valid(True, True, car_state_valid=False, extrinsics_calibration_valid=True)
    assert not device_motion_inputs_valid(True, True, car_state_valid=True, extrinsics_calibration_valid=False)
    assert not device_motion_inputs_valid(True, False, car_state_valid=True, extrinsics_calibration_valid=True)


if __name__ == "__main__":
  unittest.main()
