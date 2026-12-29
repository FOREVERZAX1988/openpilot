#!/usr/bin/env python3
import os
import time
import capnp
import numpy as np
from enum import Enum
from collections import defaultdict

from openpilot.cereal import log, messaging
from openpilot.cereal.services import SERVICE_LIST
from openpilot.common.transformations.orientation import rot_from_euler, sensor_to_device_frame
from openpilot.common.realtime import config_realtime_process
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.locationd.helpers import rotate_std
from openpilot.selfdrive.locationd.chassis_yaw import chassis_yaw_to_device, chassis_yaw_R
from openpilot.selfdrive.locationd.gyro_crosscheck import GyroYawrateCrosscheck
from openpilot.selfdrive.locationd.models.pose_kf import PoseKalman, States
from openpilot.selfdrive.locationd.models.constants import ObservationKind, GENERATED_DIR


def load_imu_calibration_matrix(params: Params) -> np.ndarray | None:
  """Load the IMU-to-vehicle rotation matrix from Params if enabled."""
  if not params.get_bool("ImuCalibrationEnabled"):
    return None
  data = params.get("ImuCalibrationMatrix")
  if data is None or len(data) != 36:
    return None
  try:
    R = np.frombuffer(data, dtype=np.float32).reshape(3, 3)
    det = float(np.linalg.det(R))
    if 0.99 < det < 1.01:
      return R
  except Exception:
    pass
  return None

ACCEL_SANITY_CHECK = 100.0  # m/s^2
ROTATION_SANITY_CHECK = 10.0  # rad/s
TRANS_SANITY_CHECK = 200.0  # m/s
CALIB_RPY_SANITY_CHECK = 0.5  # rad (+- 30 deg)
MIN_STD_SANITY_CHECK = 1e-5  # m or rad
# A model that does not produce a pose publishes zeros with a confidence no
# camera can have. Measured 2026-11-18 on route 00000041: while the chestnut
# model drove, rotStd was 0.0010 and |rot| 0.0002 on all 14740 frames, against
# 0.0275 and 0.0246 on the small model's three. Both limits are well clear of a
# real camera odometry in either direction.
#
# Rotation alone cannot be the test, though: a car doing 40 km/h down a straight
# road legitimately reports rot ~ 0, so a rot-only gate throws away good frames.
# What a live camera can never do is deny translation while the car moves --
# cameraOdometry.trans is observed as device velocity (pose_kf's
# h_relative_motion_sym is the velocity state), so at 10 m/s it has to read
# ~10 m/s. Measured 2026-11-21 on routes 00000043/44 (the chestnut drive that
# left calibration at 0%): translation was 0.07 m/s on 231/231 moving frames of
# seg 0, ratio 0.01 of vEgo, while the small model on the same drive (seg 4, 22
# frames) read 1.01 of vEgo. Speed is the one fact the model cannot fake, so it
# is what decides "dead" now.
DEAD_POSE_ROT_STD = 0.005   # rad: the model is confident about its own zero
DEAD_POSE_ROT = 0.01        # rad/s
DEAD_POSE_TRANS_STD = 0.5   # m/s: the zero translation is asserted, not shrugged at
DEAD_POSE_TRANS_REL = 0.35  # real camera odometry reaches at least this much of vEgo
DEAD_POSE_MIN_SPEED = 1.0   # m/s: below this, translation says nothing about motion
MAX_FILTER_REWIND_TIME = 0.8  # s
MAX_SENSOR_TIME_DIFF = 0.1  # s

# Historical note: route 0000003b first showed that a model switch publishes an
# isolated cameraOdometry(valid=false), and that charging the budget for it held
# inputsOK down for ~10 s. Upstream generalized this into update_camodo_drop()
# below (grace = CAM_ODO_DROP_RUN_GRACE), which also covers isolated transport
# drops and sustained outages.
INPUT_INVALID_LIMIT = 2.0 # 1 (camodo) / 9 (sensor) bad input[s] ignored
INPUT_INVALID_RECOVERY = 10.0 # ~10 secs to resume after exceeding allowed bad inputs by one
CAM_ODO_DROP_RUN_GRACE = 2  # consecutive invalid cameraOdometry msgs before the camodo budget is spent
POSENET_STD_INITIAL_VALUE = 10.0
POSENET_STD_HIST_HALF = 20
CAM_ODO_POSE_DELAY = 0.1 # dependent on the vision model context frames and temporal frequency (current model is 5 fps with 2 context frames)
CAM_ODO_ROT_STD_MULT = 10
CAM_ODO_TRANS_STD_MULT = 4


def calculate_invalid_input_decay(invalid_limit, recovery_time, frequency):
  return (1 - 1 / (2 * invalid_limit)) ** (1 / (recovery_time * frequency))


def init_xyz_measurement(measurement: capnp._DynamicStructBuilder, values: np.ndarray, stds: np.ndarray, valid: bool):
  assert len(values) == len(stds) == 3
  measurement.x, measurement.y, measurement.z = map(float, values)
  measurement.xStd, measurement.yStd, measurement.zStd = map(float, stds)
  measurement.valid = valid


class HandleLogResult(Enum):
  SUCCESS = 0
  TIMING_INVALID = 1
  INPUT_INVALID = 2
  SENSOR_SOURCE_INVALID = 3


def update_observation_invalid(res, which, observation_input_invalid, timing_run,
                               input_invalid_decay, timing_invalid_grace, input_invalid_limit):
  """How one handle_log result moves the per-service invalid counter.

  A wrong sample (INPUT_INVALID: accel/gyro out of range, camodo std implausible)
  is a fault and counts at once. A frame that only arrived late
  (TIMING_INVALID: its stamp is off logMonoTime) is a transport hiccup and counts
  only once the run of them is long enough to mean the timebase itself is wrong.
  Isolated stalls -- a loaded C3, a poll-thread hiccup -- are dropped without
  pulling inputsOK down, while a genuinely broken timebase still crosses the
  limit. Without the grace a handful of late frames per drive latched
  locationdTemporaryError for the rest of it.

  The counter is capped at input_invalid_limit, matching what the cameraOdometry
  branch already did. INPUT_INVALID_RECOVERY is a promise of "about 10 s after
  going over", and that only holds if the counter cannot pile up: 79 rejected
  gyro samples in one parking manoeuvre took the gyroscope budget to 75 where
  the limit is 10, and decaying 75 -> 9.5 at 104 Hz takes ~395 s. The measured
  outage on route 00000039 was 414 s.
  """
  if res == HandleLogResult.TIMING_INVALID:
    timing_run[which] += 1
    if timing_run[which] >= timing_invalid_grace[which]:
      observation_input_invalid[which] = min(observation_input_invalid[which] + 1, input_invalid_limit[which])
  elif res == HandleLogResult.INPUT_INVALID:
    observation_input_invalid[which] = min(observation_input_invalid[which] + 1, input_invalid_limit[which])
  elif res == HandleLogResult.SUCCESS:
    observation_input_invalid[which] *= input_invalid_decay[which]
    timing_run[which] = 0


def update_camodo_drop(drop_run: int, observation_input_invalid, input_invalid_limit) -> int:
  """How a run of invalid cameraOdometry *messages* spends the camodo budget.

  modeld marks cameraOdometry invalid when a VIPC frame was dropped
  (fill_pose_msg: valid = calibration_seen & dropped_frames < 1). On a loaded
  device that happens as an isolated single frame -- the wide stream stays
  continuous, the next frame is healthy, and the filter simply skips one
  observation at 20 Hz. That is a transport hiccup, the same class as a late
  frame, so it must not reach the budget: two isolated drops 6 s apart (route
  00000014 seg 95: frameId 114404 and 114532, 60 km/h straight) pushed the
  camodo counter to 1.83 >= 1.5 and latched inputsOK=false for 7.0 s, raising
  locationdTemporaryError ("take control immediately") mid-drive. Only a run
  of consecutive invalid frames -- modeld actually starving -- spends budget,
  mirroring the TIMING grace above; reaching the grace charges the whole run at
  once, so a genuine outage latches immediately.
  """
  drop_run += 1
  if drop_run >= CAM_ODO_DROP_RUN_GRACE:
    charge = CAM_ODO_DROP_RUN_GRACE if drop_run == CAM_ODO_DROP_RUN_GRACE else 1
    observation_input_invalid["cameraOdometry"] = min(
      observation_input_invalid["cameraOdometry"] + charge, input_invalid_limit["cameraOdometry"])
  return drop_run


def device_motion_inputs_valid(filter_initialized: bool, critical_service_inputs_valid: bool,
                               car_state_valid: bool, extrinsics_calibration_valid: bool) -> bool:
  """The inputsOK flag published on deviceMotion.

  Before the filter initializes, only the critical observation budgets
  (accelerometer / gyroscope / cameraOdometry) may pull inputsOK down.
  Requiring sm.all_valid() over every subscription instead made inputsOK read
  false on the first cameraOdometry frames of a cold start, simply because
  carState and extrinsicsCalibration had not turned valid yet:
  route 0000001d (2026-10-12) published 6 false frames over 0.23 s
  (t=5.29-5.51 s), 0000001e 3 frames (t=5.59-5.66 s) and 00000015 2 frames
  (t=6.83-6.88 s) -- all with deviceMotion.valid=false. selfdrived's 1 s hold
  absorbed them, but a slower bring-up (panda/CAN late, PoseCalibrator still
  starting) stretches the same window past that hold and raises
  locationdTemporaryError at drive start. Once the filter is running both
  feeding services must still be valid, as before.
  """
  if not filter_initialized:
    return critical_service_inputs_valid
  return critical_service_inputs_valid and car_state_valid and extrinsics_calibration_valid


class LocationEstimator:
  def __init__(self, debug: bool, params: Params | None = None):
    self.kf = PoseKalman(GENERATED_DIR, MAX_FILTER_REWIND_TIME)

    self.debug = debug

    self.posenet_stds = np.array([POSENET_STD_INITIAL_VALUE] * (POSENET_STD_HIST_HALF * 2))
    self.car_speed = 0.0
    self.camodo_yawrate_distribution = np.array([0.0, 10.0])  # mean, std
    # when the dead-pose warning last went out, so it is not per frame
    self._dead_pose_logged = 0.0
    # how many frames the dead-pose gate has taken, split by whether the car was
    # moving: the moving count is the one that means the model's motion channel
    # is out (see the gate in handle_log), the still count is a car standing.
    self._dead_pose_moving = 0
    self._dead_pose_still = 0
    # last raw gyro sample in device axes, kept even when it is rejected, so the
    # inputsOK transition log can say what the sample looked like
    self.last_gyro_meas = np.zeros(3, dtype=np.float64)
    self.gyro_yawrate_crosscheck = GyroYawrateCrosscheck()
    self.device_from_calib = np.eye(3)
    params = params or Params()
    self.imu_calib_matrix = load_imu_calibration_matrix(params)
    self.use_imu_calib = self.imu_calib_matrix is not None
    # IMU calibration is what allows arbitrary mount angles in the first place:
    # while it is enabled, paramsd's rpyCalib legitimately sits far outside the
    # legacy +-30 deg window (a horizontally mounted C3 reads ~90 deg pitch), so
    # the legacy sanity gate must not reject those frames — before the IMU matrix
    # lands, every one of them counted INPUT_INVALID and cameraOdometry only
    # tolerates two, which flipped inputsOK and raised the sunnypilot-unavailable
    # alert while driving.
    self._imu_calibration_enabled = params.get_bool("ImuCalibrationEnabled")
    if self.use_imu_calib:
      self.device_from_calib = self.imu_calib_matrix
    # Set once the calibrated IMU matrix takes over; afterwards camera rpyCalib
    # frames must not flip device_from_calib back to the camera mounting
    # (same dual-publisher issue as PoseCalibrator).
    self._imu_calibrated = self.use_imu_calib
    # Chassis yaw capability (Params) is read per carState frame, not snapshotted
    # here: manager writes it from CP.extFlags which is only available after the
    # first carParams frame (onroad), so a constructor-time read would capture a
    # stale false on cold start. Default off: non-capable cars are untouched.
    self.params = params

    obs_kinds = [ObservationKind.PHONE_ACCEL, ObservationKind.PHONE_GYRO, ObservationKind.CAMERA_ODO_ROTATION, ObservationKind.CAMERA_ODO_TRANSLATION]
    self.observations = {kind: np.zeros(3, dtype=np.float32) for kind in obs_kinds}
    self.observation_errors = {kind: np.zeros(3, dtype=np.float32) for kind in obs_kinds}

  def reset(self, t: float | None, x_initial: np.ndarray = PoseKalman.initial_x, P_initial: np.ndarray = PoseKalman.initial_P):
    self.kf.init_state(x_initial, covs=P_initial, filter_time=t)
    self.gyro_yawrate_crosscheck.reset()

  def _validate_sensor_source(self, source: log.SensorEventData.SensorSource):
    # some segments have two IMUs, ignore the second one
    return source != log.SensorEventData.SensorSource.bmx055

  def _validate_sensor_time(self, sensor_time: float, t: float):
    """Is this sample usable now: its event stamp close to the publish time.

    A frame that arrives late (poll-thread stall, a wall-clock guard gap) fails
    here and is dropped. That is a transport hiccup, not a broken sensor, so it
    does not by itself mean the timebase is wrong -- update_observation_invalid
    is what tells the two apart before anything counts toward inputsOK.
    """
    # ignore empty readings
    if sensor_time == 0:
      return False

    # sensor time and log time should be close
    sensor_time_invalid = abs(sensor_time - t) > MAX_SENSOR_TIME_DIFF
    if sensor_time_invalid:
      cloudlog.warning("Sensor reading ignored, sensor timestamp more than 100ms off from log time")
    return not sensor_time_invalid

  def _validate_timestamp(self, t: float):
    kf_t = self.kf.t
    invalid = not np.isnan(kf_t) and (kf_t - t) > MAX_FILTER_REWIND_TIME
    if invalid:
      cloudlog.warning("Observation timestamp is older than the max rewind threshold of the filter")
    return not invalid

  def _finite_check(self, t: float, new_x: np.ndarray, new_P: np.ndarray):
    all_finite = np.isfinite(new_x).all() and np.isfinite(new_P).all()
    if not all_finite:
      cloudlog.error("Non-finite values detected, kalman reset")
      self.reset(t)

  def handle_log(self, t: float, which: str, msg: capnp._DynamicStructReader) -> HandleLogResult:
    new_x, new_P = None, None
    if which == "accelerometer" and msg.which() == "acceleration":
      sensor_time = msg.timestamp * 1e-9

      if not self._validate_sensor_time(sensor_time, t) or not self._validate_timestamp(sensor_time):
        return HandleLogResult.TIMING_INVALID

      if not self._validate_sensor_source(msg.source):
        return HandleLogResult.SENSOR_SOURCE_INVALID

      meas = sensor_to_device_frame(msg.acceleration.v)
      if np.linalg.norm(meas) >= ACCEL_SANITY_CHECK:
        return HandleLogResult.INPUT_INVALID

      acc_res = self.kf.predict_and_observe(sensor_time, ObservationKind.PHONE_ACCEL, meas)
      if acc_res is not None:
        _, new_x, _, new_P, _, _, (acc_err,), _, _ = acc_res
        self.observation_errors[ObservationKind.PHONE_ACCEL] = np.array(acc_err)
        self.observations[ObservationKind.PHONE_ACCEL] = meas

    elif which == "gyroscope" and msg.which() == "gyroUncalibrated":
      sensor_time = msg.timestamp * 1e-9

      if not self._validate_sensor_time(sensor_time, t) or not self._validate_timestamp(sensor_time):
        return HandleLogResult.TIMING_INVALID

      if not self._validate_sensor_source(msg.source):
        return HandleLogResult.SENSOR_SOURCE_INVALID

      meas = sensor_to_device_frame(msg.gyroUncalibrated.v)
      self.last_gyro_meas = meas

      gyro_bias = self.kf.x[States.GYRO_BIAS]
      # Cross-check the IMU yaw rate against cameraOdometry, skipping the check
      # at near-standstill: steering while parked twists the body (the IMU
      # honestly reports it) while the model reports yaw=0 with tiny std, so
      # every such frame counted INPUT_INVALID and latched inputsOK=false
      # (route 00000003: repeated locationdTemporaryError in a parking lot).
      # See gyro_crosscheck.py for the route evidence and rationale. The live
      # check median-filters the yaw rate and widens the tolerance with the
      # window's own jitter so road/body vibration does not trip it (route
      # 00000015: +-0.3 rad/s vibration on a straight at 10 m/s sat exactly
      # on the 30*std threshold and latched inputsOK=false mid-drive).
      gyro_valid = self.gyro_yawrate_crosscheck.valid(
        float(meas[2]), float(gyro_bias[2]),
        float(self.camodo_yawrate_distribution[0]), float(self.camodo_yawrate_distribution[1]),
        self.car_speed)

      if np.linalg.norm(meas) >= ROTATION_SANITY_CHECK or not gyro_valid:
        return HandleLogResult.INPUT_INVALID

      gyro_res = self.kf.predict_and_observe(sensor_time, ObservationKind.PHONE_GYRO, meas)
      if gyro_res is not None:
        _, new_x, _, new_P, _, _, (gyro_err,), _, _ = gyro_res
        self.observation_errors[ObservationKind.PHONE_GYRO] = np.array(gyro_err)
        self.observations[ObservationKind.PHONE_GYRO] = meas

    elif which == "carState":
      self.car_speed = abs(msg.vEgo)

      # Chassis yaw rate (ESC, vehicle-frame yaw-up, rad/s). Inject as a
      # yaw-only PHONE_GYRO observation: rotate the vehicle yaw axis into the
      # device frame via device_from_calib, then per-call R masks roll/pitch so
      # this source only constrains angular_velocity[2]. No new ObservationKind
      # and no pose_kf equation change: PHONE_GYRO maps 1:1 to ang. velocity.
      # Re-read each frame: the capability param is written by manager only
      # after carParams arrives, which can be after this estimator is built.
      if self.params.get_bool("ChassisYawAvailable") and np.isfinite(msg.yawRate):
        yaw_rate_device = chassis_yaw_to_device(msg.yawRate, self.device_from_calib)
        if np.linalg.norm(yaw_rate_device) < ROTATION_SANITY_CHECK:
          self.kf.predict_and_observe(t, ObservationKind.PHONE_GYRO, yaw_rate_device,
                                      np.array([chassis_yaw_R()]))

    elif which == "extrinsicsCalibration":
      # cameraOdometry is published in the calibration frame defined by
      # rpyCalib, so locationd must follow rpyCalib to correctly transform
      # camera motion into the device frame. A full IMU calibration matrix is
      # only applied when the calibration is explicitly marked complete; during
      # dynamic collecting the incremental rpyCalib is used instead.
      if len(msg.imuCalibMatrix) == 9 and msg.calStatus == log.ExtrinsicsCalibration.Status.calibrated:
        R = np.array(msg.imuCalibMatrix, dtype=np.float64).reshape(3, 3)
        det = float(np.linalg.det(R))
        if 0.99 < det < 1.01:
          self.device_from_calib = R
          self.use_imu_calib = True
          self._imu_calibrated = True
        else:
          return HandleLogResult.INPUT_INVALID

      if len(msg.rpyCalib) > 0 and not self._imu_calibrated:
        calib = np.array(msg.rpyCalib)
        # When IMU calibration is enabled the device can be mounted at large
        # angles (e.g. horizontal), so the stock rpyCalib sanity limits do not
        # apply — not even while the IMU matrix is still being collected.
        # Only enforce them in the legacy non-IMU-calibration path.
        if not self._imu_calibration_enabled and not self.use_imu_calib and (calib.min() < -CALIB_RPY_SANITY_CHECK or calib.max() > CALIB_RPY_SANITY_CHECK):
          return HandleLogResult.INPUT_INVALID
        self.device_from_calib = rot_from_euler(calib)

    elif which == "cameraOdometry":
      # camera odometry is delayed depending on the model context frames and temporal frequency
      t = msg.timestampEof * 1e-9 - CAM_ODO_POSE_DELAY
      if not self._validate_timestamp(t):
        return HandleLogResult.TIMING_INVALID

      rot_device = np.matmul(self.device_from_calib, np.array(msg.rot))
      trans_device = np.matmul(self.device_from_calib, np.array(msg.trans))

      if np.linalg.norm(rot_device) > ROTATION_SANITY_CHECK or np.linalg.norm(trans_device) > TRANS_SANITY_CHECK:
        return HandleLogResult.INPUT_INVALID

      rot_calib_std = np.array(msg.rotStd)
      trans_calib_std = np.array(msg.transStd)

      # A pose of zero carrying 0.001 rad of confidence is not a measurement, it
      # is a model that does not produce pose at all -- the chestnut link does
      # exactly this. Feeding it to the filter bends GYRO_BIAS onto a car that
      # never turns (bias_z reached 0.13 rad/s, 7.5 deg/s), and the gyro/camera
      # cross-check then throws away the real turn, spending the gyroscope's
      # budget and latching inputsOK for the length of a drive. Not a fault and
      # not a timing hiccup: a frame that says nothing, charged as a success so
      # the budgets keep decaying.
      #
      # The evidence for "says nothing" is speed, not rotation. A straight road
      # at 40 km/h has rot ~ 0 and a live camera, and translation is the part of
      # the pose a model cannot fake: observed as device velocity, it has to
      # read vEgo. So the frame is dropped when the model asserts a zero
      # translation at a speed where that is provably false, or when the pose is
      # zeros in both components at a standstill (where a live pose and a dead
      # one are indistinguishable, so the frame carries nothing either way).
      # Rotation is never the deciding evidence, which is what stops a straight
      # road from being thrown away.
      rot_is_zero = rot_calib_std.max() < DEAD_POSE_ROT_STD and np.abs(rot_device).max() < DEAD_POSE_ROT
      trans_is_zero = (trans_calib_std.max() < DEAD_POSE_TRANS_STD and
                       np.linalg.norm(trans_device) < max(DEAD_POSE_TRANS_REL * self.car_speed,
                                                          DEAD_POSE_TRANS_REL))
      moving = self.car_speed > DEAD_POSE_MIN_SPEED

      if moving and trans_is_zero:
        # The model is blind to motion, not merely quiet on rotation: its whole
        # motion channel is out (routes 00000043/44 also had modelV2.velocity at
        # 0.0 m/s while the car did 10). Rotation from the same head is worth no
        # more than translation, so the frame goes whole. This is the one line
        # that says why calibration cannot move on a big-model drive -- it is
        # logged at WARNING because it is the fault, not a filter decision.
        self._dead_pose_moving += 1
        if time.monotonic() - self._dead_pose_logged > 10.0:
          self._dead_pose_logged = time.monotonic()
          cloudlog.warning('camodo pose is dead while moving: v=%.2f m/s but the model reports '
                           '|trans|=%.3f m/s (%.0f%% of v, transStd=%.3f, |rot|=%.5f rotStd=%.5f); '
                           'motion channel blind, frame not fed [%d such frames]'
                           % (self.car_speed, np.linalg.norm(trans_device),
                              100.0 * np.linalg.norm(trans_device) / max(self.car_speed, 1e-3),
                              trans_calib_std.max(), np.linalg.norm(rot_device), rot_calib_std.max(),
                              self._dead_pose_moving))
        return HandleLogResult.SUCCESS

      if rot_is_zero and trans_is_zero:
        # Standing still: zeros are what a working pose says too. Nothing to
        # learn from the frame, nothing to charge for it.
        self._dead_pose_still += 1
        if time.monotonic() - self._dead_pose_logged > 60.0:
          self._dead_pose_logged = time.monotonic()
          cloudlog.debug('camodo pose is all zeros at v=%.2f m/s; not fed [%d moving / %d still]'
                         % (self.car_speed, self._dead_pose_moving, self._dead_pose_still))
        return HandleLogResult.SUCCESS

      if rot_calib_std.min() <= MIN_STD_SANITY_CHECK or trans_calib_std.min() <= MIN_STD_SANITY_CHECK:
        return HandleLogResult.INPUT_INVALID

      if np.linalg.norm(rot_calib_std) > 10 * ROTATION_SANITY_CHECK or np.linalg.norm(trans_calib_std) > 10 * TRANS_SANITY_CHECK:
        return HandleLogResult.INPUT_INVALID

      self.posenet_stds = np.roll(self.posenet_stds, -1)
      self.posenet_stds[-1] = trans_calib_std[0]

      # Multiply by N to avoid to high certainty in kalman filter because of temporally correlated noise
      rot_calib_std *= CAM_ODO_ROT_STD_MULT
      trans_calib_std *= CAM_ODO_TRANS_STD_MULT

      rot_device_std = rotate_std(self.device_from_calib, rot_calib_std)
      trans_device_std = rotate_std(self.device_from_calib, trans_calib_std)
      rot_device_noise = rot_device_std ** 2
      trans_device_noise = trans_device_std ** 2

      cam_odo_rot_res = self.kf.predict_and_observe(t, ObservationKind.CAMERA_ODO_ROTATION, rot_device, np.array([np.diag(rot_device_noise)]))
      cam_odo_trans_res = self.kf.predict_and_observe(t, ObservationKind.CAMERA_ODO_TRANSLATION, trans_device, np.array([np.diag(trans_device_noise)]))
      self.camodo_yawrate_distribution =  np.array([rot_device[2], rot_device_std[2]])
      if cam_odo_rot_res is not None:
        _, new_x, _, new_P, _, _, (cam_odo_rot_err,), _, _ = cam_odo_rot_res
        self.observation_errors[ObservationKind.CAMERA_ODO_ROTATION] = np.array(cam_odo_rot_err)
        self.observations[ObservationKind.CAMERA_ODO_ROTATION] = rot_device
      if cam_odo_trans_res is not None:
        _, new_x, _, new_P, _, _, (cam_odo_trans_err,), _, _ = cam_odo_trans_res
        self.observation_errors[ObservationKind.CAMERA_ODO_TRANSLATION] = np.array(cam_odo_trans_err)
        self.observations[ObservationKind.CAMERA_ODO_TRANSLATION] = trans_device

    if new_x is not None and new_P is not None:
      self._finite_check(t, new_x, new_P)
    return HandleLogResult.SUCCESS

  def get_msg(self, sensors_valid: bool, inputs_valid: bool, filter_initialized: bool):
    state, cov = self.kf.x, self.kf.P
    std = np.sqrt(np.diag(cov))
    filter_time_valid = bool(np.isfinite(self.kf.t))
    filter_valid = filter_initialized and filter_time_valid

    orientation_ned, orientation_ned_std = state[States.NED_ORIENTATION], std[States.NED_ORIENTATION]
    velocity_device, velocity_device_std = state[States.DEVICE_VELOCITY], std[States.DEVICE_VELOCITY]
    angular_velocity_device, angular_velocity_device_std = state[States.ANGULAR_VELOCITY], std[States.ANGULAR_VELOCITY]
    acceleration_device, acceleration_device_std = state[States.ACCELERATION], std[States.ACCELERATION]

    msg = messaging.new_message("deviceMotion")
    msg.valid = filter_valid

    deviceMotion = msg.deviceMotion
    init_xyz_measurement(deviceMotion.orientationNED, orientation_ned, orientation_ned_std, filter_valid)
    init_xyz_measurement(deviceMotion.velocityDevice, velocity_device, velocity_device_std, filter_valid)
    init_xyz_measurement(deviceMotion.angularVelocityDevice, angular_velocity_device, angular_velocity_device_std, filter_valid)
    init_xyz_measurement(deviceMotion.accelerationDevice, acceleration_device, acceleration_device_std, filter_valid)
    if self.debug:
      deviceMotion.debugFilterState.value = state.tolist()
      deviceMotion.debugFilterState.std = std.tolist()
      deviceMotion.debugFilterState.valid = filter_valid
      deviceMotion.debugFilterState.observations = [
        {'kind': k, 'value': self.observations[k].tolist(), 'error': self.observation_errors[k].tolist()}
        for k in self.observations.keys()
      ]

    old_mean = np.mean(self.posenet_stds[:POSENET_STD_HIST_HALF])
    new_mean = np.mean(self.posenet_stds[POSENET_STD_HIST_HALF:])
    std_spike = (new_mean / old_mean) > 4.0 and new_mean > 7.0

    deviceMotion.inputsOK = inputs_valid
    deviceMotion.posenetOK = not std_spike or self.car_speed <= 5.0
    deviceMotion.sensorsOK = sensors_valid
    deviceMotion.timestamp = int(np.nan_to_num(self.kf.t) * 1e9)

    return msg


def sensor_all_checks(acc_msgs, gyro_msgs, sensor_valid, sensor_recv_time, sensor_alive, simulation):
  cur_time = time.monotonic()
  for which, msgs in [("accelerometer", acc_msgs), ("gyroscope", gyro_msgs)]:
    if len(msgs) > 0:
      sensor_valid[which] = msgs[-1].valid
      sensor_recv_time[which] = cur_time

    if not simulation:
      sensor_alive[which] = (cur_time - sensor_recv_time[which]) < 0.1
    else:
      sensor_alive[which] = len(msgs) > 0

  return all(sensor_alive.values()) and all(sensor_valid.values())


def main():
  config_realtime_process([0, 1, 2, 3], 5)

  DEBUG = bool(int(os.getenv("DEBUG", "0")))
  SIMULATION = bool(int(os.getenv("SIMULATION", "0")))

  pm = messaging.PubMaster(['deviceMotion'])
  sm = messaging.SubMaster(['carState', 'extrinsicsCalibration', 'cameraOdometry'], poll='cameraOdometry')
  # separate sensor sockets for efficiency
  sensor_sockets = [messaging.sub_sock(which, timeout=20) for which in ['accelerometer', 'gyroscope']]
  sensor_alive, sensor_valid, sensor_recv_time = defaultdict(bool), defaultdict(bool), defaultdict(float)

  params = Params()

  estimator = LocationEstimator(DEBUG, params)

  filter_initialized = False
  critical_services = ["accelerometer", "gyroscope", "cameraOdometry"]
  observation_input_invalid = defaultdict(int)
  last_inputs_valid = None

  input_invalid_limit = {s: round(INPUT_INVALID_LIMIT * (SERVICE_LIST[s].frequency / 20.)) for s in critical_services}
  input_invalid_threshold = {s: input_invalid_limit[s] - 0.5 for s in critical_services}
  input_invalid_decay = {s: calculate_invalid_input_decay(input_invalid_limit[s], INPUT_INVALID_RECOVERY, SERVICE_LIST[s].frequency) for s in critical_services}

  # Half a second of *continuous* late frames is a timebase fault; fewer is a hiccup.
  timing_run = defaultdict(int)
  timing_invalid_grace = {s: max(1, round(0.5 * SERVICE_LIST[s].frequency)) for s in critical_services}
  camodo_drop_run = 0

  initial_pose_data = params.get("LocationFilterInitialState")
  if initial_pose_data is not None:
    with log.Event.from_bytes(initial_pose_data) as lp_msg:
      filter_state = lp_msg.deviceMotion.debugFilterState
      x_initial = np.array(filter_state.value, dtype=np.float64) if len(filter_state.value) != 0 else PoseKalman.initial_x
      P_initial = np.diag(np.array(filter_state.std, dtype=np.float64)) if len(filter_state.std) != 0 else PoseKalman.initial_P
      estimator.reset(None, x_initial, P_initial)

  while True:
    sm.update()

    acc_msgs, gyro_msgs = (messaging.drain_sock(sock) for sock in sensor_sockets)

    if filter_initialized:
      msgs = []
      for msg in acc_msgs + gyro_msgs:
        t, valid, which, data = msg.logMonoTime, msg.valid, msg.which(), getattr(msg, msg.which())
        msgs.append((t, valid, which, data))
      for which, updated in sm.updated.items():
        if not updated:
          continue
        t, valid, data = sm.logMonoTime[which], sm.valid[which], sm[which]
        msgs.append((t, valid, which, data))

      for log_mono_time, valid, which, msg in sorted(msgs, key=lambda x: x[0]):
        if valid:
          t = log_mono_time * 1e-9
          res = estimator.handle_log(t, which, msg)
          if which == "cameraOdometry":
            camodo_drop_run = 0  # a healthy frame ends any drop run
          if which not in critical_services:
            continue

          if res != HandleLogResult.SUCCESS:
            cloudlog.warning(f"Observation {which} ignored ({res.name.lower()})")
          update_observation_invalid(res, which, observation_input_invalid, timing_run,
                                     input_invalid_decay, timing_invalid_grace, input_invalid_limit)
        elif which == "cameraOdometry":
          # a missed observation (modeld dropped a frame) spends the same budget as a rejected one,
          # capped so a long outage recovers as fast as a short one; isolated single-frame drops
          # are transport hiccups and are exempted by the run grace (see update_camodo_drop)
          camodo_drop_run = update_camodo_drop(camodo_drop_run, observation_input_invalid, input_invalid_limit)
    else:
      filter_initialized = sm.all_checks() and sensor_all_checks(acc_msgs, gyro_msgs, sensor_valid, sensor_recv_time, sensor_alive, SIMULATION)

    if sm.updated["cameraOdometry"]:
      critical_service_inputs_valid = all(observation_input_invalid[s] < input_invalid_threshold[s] for s in critical_services)
      # once the filter runs, cameraOdometry validity is judged by the budget above, not message by message;
      # before it initializes, carState / extrinsicsCalibration may still be coming up (see device_motion_inputs_valid)
      inputs_valid = device_motion_inputs_valid(
        filter_initialized, critical_service_inputs_valid,
        sm.valid["carState"], sm.valid["extrinsicsCalibration"])
      sensors_valid = sensor_all_checks(acc_msgs, gyro_msgs, sensor_valid, sensor_recv_time, sensor_alive, SIMULATION)

      msg = estimator.get_msg(sensors_valid, inputs_valid, filter_initialized)
      pm.send("deviceMotion", msg)

      # One line per transition, so a locationd fault explains itself in the
      # swaglog even when nobody is attached to the car. Before this, diagnosing
      # the 2026-11-18 parking-speed outage meant replaying the route offline with
      # a copy of this file just to learn which service had spent its budget.
      if filter_initialized and inputs_valid != last_inputs_valid:
        last_inputs_valid = inputs_valid
        sm_inputs_valid = sm.all_valid(["carState", "extrinsicsCalibration"]) if filter_initialized else sm.all_valid()
        # A single WARNING line rather than a structured event: it lands in the
        # swaglog that diag_watchd already snapshots, and grep is enough to read
        # it. Order: acc/gyro/camodo for both budget and threshold.
        cloudlog.warning(
          'locdInputs ok=%d sm_ok=%d budget=%.2f/%.2f/%.2f thr=%.1f/%.1f/%.1f '
          'v=%.2f gyro_z=%+.4f bias_z=%+.4f camo_yaw=%+.4f camo_std=%.5f sensors=%d' % (
            int(inputs_valid), int(sm_inputs_valid),
            observation_input_invalid['accelerometer'], observation_input_invalid['gyroscope'],
            observation_input_invalid['cameraOdometry'],
            input_invalid_threshold['accelerometer'], input_invalid_threshold['gyroscope'],
            input_invalid_threshold['cameraOdometry'],
            estimator.car_speed, estimator.last_gyro_meas[2], estimator.kf.x[States.GYRO_BIAS][2],
            estimator.camodo_yawrate_distribution[0], estimator.camodo_yawrate_distribution[1],
            int(sensors_valid)))


if __name__ == "__main__":
  main()
