"""When the gyro<->cameraOdometry yaw-rate cross-check is allowed to lie.

The cross-check compares the IMU yaw rate against the model's yaw rate with a
tolerance of YAWRATE_CROSS_ERR_CHECK_FACTOR times the model's own std. While
driving that catches genuine divergence between IMU and vision. While the car
is parked (or crawling) it does not: the model legitimately reports yaw=0 with
a tiny std, but cranking the steering twists the body and the IMU honestly
reports it. Every such frame then counts as INPUT_INVALID, the gyro sensor
budget (limit 10, ~10 s decay) latches, and inputsOK goes false long enough
for selfdrived to raise locationdTemporaryError -- repeatedly, during
parking-lot driving.

Route 00000003--37ada6fd6a--0 (2026-11-26): 12 cross-check trips in 2.2 s,
all at vEgo=0.00 with ~60 deg of steering (err 0.033 vs threshold 0.030 rad/s);
deviceMotion.inputsOK went false exactly over that window. Below this speed the
cross-check is skipped and the ROTATION_SANITY_CHECK (10 rad/s) magnitude gate
still applies, so a genuinely broken gyro cannot sneak through. Same low-speed
reasoning as the posenetOK `car_speed <= 5.0` gate in locationd.get_msg.

Route 00000015--30103a5e7f--0 (2026-10-12): while driving straight at 10-12 m/s
the IMU picked up body/road vibration on the horizontal axes (|gyro x/y| up to
0.5 rad/s) which leaked into the yaw-rate channel as a +-0.3 rad/s oscillation
while cameraOdometry honestly reported yaw ~= 0 +- 0.005 rad/s. The threshold
30 * 0.010 = 0.30 rad/s sat exactly at the oscillation's peaks, so ~40 frames
in 14 s tripped INPUT_INVALID, spent the 10-frame budget and raised
locationdTemporaryError mid-drive. The vibration is zero-mean jitter on top of
the true yaw rate, which the stateless comparison has no way to distinguish
from a persistent bias/scale divergence.

So the live check (GyroYawrateCrosscheck) runs the comparison on a short
3-sample median of the bias-corrected yaw rate (to reject isolated spikes)
and widens the tolerance with the recent yaw-rate jitter: the RMS deviation of
the last YAWRATE_FILTER_WINDOW samples from their median. A vibrating sensor
raises the jitter and therefore the tolerance well above the oscillation peaks,
while a smooth persistent divergence (bias/scale/mounting mismatch) keeps the
jitter near zero and must still fit the original 30 * camodo_std tolerance. It
also requires the comparison to fail YAWRATE_PERSIST_FRAMES consecutive frames
before reporting INVALID, so a lone glitch cannot spend budget. The stateless
gyro_yawrate_crosscheck_valid stays as the single-sample primitive and for
callers/tests that have no history.
"""
from collections import deque
import math

YAWRATE_CROSS_ERR_CHECK_FACTOR = 30  # tolerance = factor * model yaw-rate std
YAWRATE_CROSSCHECK_MIN_SPEED = 1.0  # m/s; below this the cross-check is skipped

# Live cross-check filtering (gyro runs at 100 Hz in locationd).
YAWRATE_FILTER_WINDOW = 40  # samples; 0.4 s jitter window covers vibration cycles
YAWRATE_SMOOTH_SAMPLES = 3  # short median on the compared sample rejects spikes
YAWRATE_VIBRATION_FACTOR = 2.0  # extra tolerance per rad/s of window jitter
YAWRATE_PERSIST_FRAMES = 3  # consecutive failures before an INVALID is reported


def gyro_yawrate_crosscheck_valid(gyro_yawrate: float, gyro_bias_z: float,
                                  camodo_yawrate_mean: float, camodo_yawrate_std: float,
                                  car_speed: float) -> bool:
  """Would this single gyro yaw rate sample pass the cameraOdometry cross-check?

  Standstill steering (vEgo below YAWRATE_CROSSCHECK_MIN_SPEED) is exempt: the
  camera's yaw-rate ground truth is meaningless there -- the model sees a
  stationary car (yaw=0, high confidence) while the IMU picks up body twist
  from steering drag. While moving, a divergence beyond
  YAWRATE_CROSS_ERR_CHECK_FACTOR * camodo_yawrate_std still trips.
  """
  if car_speed < YAWRATE_CROSSCHECK_MIN_SPEED:
    return True
  err = abs((gyro_yawrate - gyro_bias_z) - camodo_yawrate_mean)
  return err < YAWRATE_CROSS_ERR_CHECK_FACTOR * camodo_yawrate_std


class GyroYawrateCrosscheck:
  """Stateful cross-check: vibration-aware tolerance and persistence gate.

  Feed every gyroscope sample in order with `valid(...)`. Standstill samples
  are appended to the window too (so the filter is already warm when the car
  starts moving) and always pass. While moving, the compared yaw rate is the
  median of the last YAWRATE_SMOOTH_SAMPLES bias-corrected samples; the tolerance
  is

      max(YAWRATE_CROSS_ERR_CHECK_FACTOR * camodo_std,
          YAWRATE_VIBRATION_FACTOR * window_jitter)

  where window_jitter is the RMS deviation of the last YAWRATE_FILTER_WINDOW
  samples from their median. Until the window has filled once, the check is
  skipped (no jitter estimate yet). A failure must persist for
  YAWRATE_PERSIST_FRAMES consecutive samples before this reports False, so
  isolated glitches do not spend the locationd budget.
  """

  def __init__(self, window: int = YAWRATE_FILTER_WINDOW,
               smooth_samples: int = YAWRATE_SMOOTH_SAMPLES,
               persist_frames: int = YAWRATE_PERSIST_FRAMES):
    if window < 1 or smooth_samples < 1 or persist_frames < 1:
      raise ValueError("window, smooth_samples and persist_frames must be >= 1")
    self._window: deque[float] = deque(maxlen=window)
    self._window_size = window
    self._recent: deque[float] = deque(maxlen=smooth_samples)
    self._persist_frames = persist_frames
    self._bad_run = 0

  def reset(self) -> None:
    self._window.clear()
    self._recent.clear()
    self._bad_run = 0

  def valid(self, gyro_yawrate: float, gyro_bias_z: float,
            camodo_yawrate_mean: float, camodo_yawrate_std: float,
            car_speed: float) -> bool:
    rate = gyro_yawrate - gyro_bias_z
    self._window.append(rate)
    self._recent.append(rate)

    if car_speed < YAWRATE_CROSSCHECK_MIN_SPEED:
      self._bad_run = 0
      return True

    if len(self._window) < self._window_size:
      # no jitter estimate yet; stay permissive while the window fills
      self._bad_run = 0
      return True

    recent = sorted(self._recent)
    smoothed = recent[len(recent) // 2]
    ordered = sorted(self._window)
    median = ordered[len(ordered) // 2]
    jitter = math.sqrt(sum((v - median) ** 2 for v in ordered) / len(ordered))
    err = abs(smoothed - camodo_yawrate_mean)
    tolerance = max(YAWRATE_CROSS_ERR_CHECK_FACTOR * camodo_yawrate_std,
                    YAWRATE_VIBRATION_FACTOR * jitter)

    if err < tolerance:
      self._bad_run = 0
      return True

    self._bad_run += 1
    return self._bad_run < self._persist_frames
