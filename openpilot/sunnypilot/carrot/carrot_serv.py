from __future__ import annotations
"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""

"""
Carrot navigation server (in-process).

Translates the raw navigation fields sent by the Carrot phone app (UDP
packets consumed by :class:`CarrotManager`) into derived state used by the
planner + UI:

* SDI (Speed Limit Camera) -> recommended speed, distance, type
* TBT (Turn-by-Turn) -> next maneuver + curve speed
* ATC (Auto Turn Control) -> active blinker request + dist to turn
* Cruise advisory -> cap on ``v_cruise`` based on phone navi

The implementation only consumes a plain Python dict shaped like the JSON
packets the phone app emits, so the same code path can be unit-tested
without a live cereal stream.
"""

import json
import math
import os
import subprocess
import time
from collections import deque
from enum import IntEnum
from typing import Any

from openpilot.common.realtime import DT_MDL
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.carrot.config import UnifiedParams
from openpilot.sunnypilot.carrot.gps_sources import Fix, select
from openpilot.sunnypilot.carrot.section_average import SectionAverage

try:  # the state machine stays importable (and unit-testable) without cereal
  from openpilot.cereal import log
except ImportError:  # pragma: no cover - host checkout without opendbc
  log = None


# Countdown rearm threshold (meters). A jump larger than this means a new
# target has appeared and the countdown should reset.
COUNTDOWN_NEW_TARGET_MIN_JUMP_M = 20.0

# How long the driver can override a school-zone slowdown before it is suppressed.
SCHOOL_ZONE_GAS_OVERRIDE_TIMEOUT_S = 3.0

# How long cached navigation fields stay trusted after the last packet that
# carried the main navi block. The 7706 stream mixes block types, so only a
# navi-carrying packet refreshes this window; when it lapses (navigation ended,
# app switched away) while heartbeats keep the link alive, the road limit /
# road name / TBT / SDI cache is cleared instead of lingering forever. Matches
# cp's active_count = 80 ticks at ~10 Hz. KISA updates refresh the same window.
NAVI_BLOCK_TIMEOUT_S = 8.0

# _raw keys owned by the navi block; cleared together on navi-block expiry.
NAVI_BLOCK_KEYS = (
  "nRoadLimitSpeed", "szPosRoadName", "szTBTMainText", "szNearDirName",
  "szFarDirName", "szTBTMainTextNext", "nTBTDist", "nTBTTurnType",
  "nTBTDistNext", "nTBTTurnTypeNext", "nGoPosDist", "nGoPosTime",
  "nSdiType", "nSdiSpeedLimit", "nSdiDist", "nSdiBlockType", "nSdiBlockSpeed",
  "nSdiBlockDist", "nSdiPlusType", "nSdiPlusSpeedLimit", "nSdiPlusDist",
  "nSdiPlusBlockType", "nSdiPlusBlockSpeed", "nSdiPlusBlockDist",
  "nSdiSection", "roadcate", "sapaName", "sapaDist", "sapaType", "sapaCnt",
  "tmcTotalDistance", "tmcResidualDistance", "tmcSegmentCount",
  "tmcOverallStatus", "tmcSegmentStatuses", "tmcSegmentDistances",
  "navLaneGuide", "navLaneGuideCnt", "nTBTNextRoadWidth",
)


# Turn type -> (maneuver type, modifier, xTurnInfo). xTurnInfo follows the
# convention used by the carrot UI:
#   1 = left turn, 2 = right turn, 3 = left lane change, 4 = right lane change,
#   5 = rotary, 6 = tg, 7 = uturn, 8 = arrive / straight.
NAV_TYPE_MAPPING: dict[int, tuple[str, str, int]] = {
  12: ("turn", "left", 1),
  16: ("turn", "sharp left", 1),
  1000: ("turn", "slight left", 1),
  1001: ("turn", "slight right", 2),
  1002: ("fork", "slight left", 3),
  1003: ("fork", "slight right", 4),
  1006: ("off ramp", "left", 3),
  1007: ("off ramp", "right", 4),
  13: ("turn", "right", 2),
  19: ("turn", "sharp right", 2),
  102: ("off ramp", "slight left", 3),
  105: ("off ramp", "slight left", 3),
  112: ("off ramp", "slight left", 3),
  115: ("off ramp", "slight left", 3),
  101: ("off ramp", "slight right", 4),
  104: ("off ramp", "slight right", 4),
  111: ("off ramp", "slight right", 4),
  114: ("off ramp", "slight right", 4),
  7: ("fork", "left", 3),
  44: ("fork", "left", 3),
  17: ("fork", "left", 3),
  75: ("fork", "left", 3),
  76: ("fork", "left", 3),
  118: ("fork", "left", 3),
  6: ("fork", "right", 4),
  43: ("fork", "right", 4),
  73: ("fork", "right", 4),
  74: ("fork", "right", 4),
  117: ("fork", "right", 4),
  123: ("fork", "right", 4),
  124: ("fork", "right", 4),
  131: ("rotary", "slight right", 5),
  132: ("rotary", "slight right", 5),
  140: ("rotary", "slight left", 5),
  141: ("rotary", "slight left", 5),
  133: ("rotary", "right", 5),
  134: ("rotary", "sharp right", 5),
  135: ("rotary", "sharp right", 5),
  136: ("rotary", "sharp left", 5),
  137: ("rotary", "sharp left", 5),
  138: ("rotary", "sharp left", 5),
  139: ("rotary", "left", 5),
  142: ("rotary", "straight", 5),
  14: ("turn", "uturn", 7),
  201: ("arrive", "straight", 8),
  51: ("notification", "straight", 0),
  52: ("notification", "straight", 0),
  53: ("notification", "straight", 0),
  54: ("notification", "straight", 0),
  55: ("notification", "straight", 0),
  153: ("", "", 6),
  154: ("", "", 6),
  249: ("", "", 6),
}

# SDI (Speed Limit Camera) type categories that mean "real" speed cameras.
SDI_SPEED_CAMERA_TYPES: frozenset[int] = frozenset({0, 1, 2, 3, 4, 7, 8, 75, 76})

# ---------------------------------------------------------------------------
# vNAVI ATC ramp constants (ported from CarrotPilot carrot_serv.py:100-143).
# ---------------------------------------------------------------------------
ATC_ADAPTIVE_KEEP_RATIO = 0.8        # keep at least 80% of the approach speed through the maneuver
ATC_ADAPTIVE_MIN_KPH = 50.0          # never target below this on controlled-access roads
# The floor also scales with the main road's posted limit seen before the maneuver, so an expressway fork (100-110)
# is taken faster than a motorway-only road fork (70-90): 110 -> 66, 100 -> 60, 90 -> 54, <=83 -> 50 km/h.
ATC_ADAPTIVE_MAIN_LIMIT_RATIO = 0.6
ATC_APPROACH_LATCH_DIST_M = 400.0    # approach speed is frozen inside this distance (before ATC braking starts)
ATC_SLIGHT_TURN_MIN_KPH = 40.0       # stock/CarPlay 0x47/0x0D slight left & 0x42/0x51/0x2C slight right are not 90 deg corners
ATC_SLIGHT_TURN_DISPLAY_TYPES = (0x47, 0x42, 0x51, 0x2C, 0x0D)
ATC_OFF_RAMP_DISPLAY_TYPES = (0xA4, 0x11, 0x51, 0x93, 0x95)  # stock/CarPlay highway off-ramp exits (never raise back to mainline limit)
ATC_EXIT_TAPER_TBT_MAX_GAP_M = 200.0  # Match the vehicle navigation ramp-arm tolerance.
ATC_TURN_SHARP_DEG = 70.0
ATC_TURN_MODERATE_DEG = 30.0
ATC_TURN_SHALLOW_DEG = 15.0
ATC_TURN_MODERATE_KPH = 40.0
ATC_TURN_STATUS_MAX_AGE_S = 2.0
ATC_TURN_STATUS_MAX_DIST_ERR_M = 60.0
ATC_TURN_STATUS_READ_INTERVAL_S = 0.2
# Ramp curves from the road-graph route (mapsd / stage-2b geometry) for exits
# where no vehicle CAN curve data exists. Same radius -> speed table as the
# stock vNAVI curves. Written by the main-repo vehicle_navi_route producer.
MAP_RAMP_STATUS_MAX_AGE_S = 2.0
MAP_RAMP_READ_INTERVAL_S = 0.2
MAP_RAMP_HOLD_M = 150.0  # keep the last fresh curves through short map gaps (not long enough to brake for a skipped exit)
MAP_RAMP_PASSED_M = 10.0
RAMP_TAPER_LEAD_SEC = 2.0  # separate existing lead for a confirmed exit taper; not a camera/bump margin
# Hold an imminent stock speed bump briefly by wheel distance when CAN 0x093 drops out mid-approach.
VEHICLE_BUMP_DROPOUT_HOLD_MAX_DIST = 80.0
VEHICLE_BUMP_DROPOUT_HOLD_SEC = 1.8
VEHICLE_BUMP_DROPOUT_MAX_STEER_DEG = 45.0
CURVE_LOOKUP_BP = (
  0.0, 1.0 / 800.0, 1.0 / 670.0, 1.0 / 560.0, 1.0 / 440.0, 1.0 / 360.0,
  1.0 / 265.0, 1.0 / 190.0, 1.0 / 135.0, 1.0 / 85.0, 1.0 / 55.0, 1.0 / 30.0, 1.0 / 25.0,
)
CURVE_LOOKUP_VALS = (300.0, 150.0, 120.0, 110.0, 100.0, 90.0, 80.0, 70.0, 60.0, 50.0, 40.0, 15.0, 5.0)


def curve_speed_for_radius(radius_m: float) -> float:
  return _interp_table(1.0 / max(radius_m, 1.0), CURVE_LOOKUP_BP, CURVE_LOOKUP_VALS)


def atc_city_turn_speed(angle_deg, turn_speed, road_speed, approach_kph):
  """ATC target for a city turn whose junction angle is angle_deg (None = unknown)."""
  if angle_deg is None or angle_deg >= ATC_TURN_SHARP_DEG:
    return turn_speed
  if angle_deg >= ATC_TURN_MODERATE_DEG:
    target = _interp_table(angle_deg, (ATC_TURN_MODERATE_DEG, ATC_TURN_SHARP_DEG),
                           (ATC_TURN_MODERATE_KPH, turn_speed))
  else:
    near = max(ATC_TURN_MODERATE_KPH, ATC_ADAPTIVE_KEEP_RATIO * approach_kph)
    target = _interp_table(angle_deg, (ATC_TURN_SHALLOW_DEG, ATC_TURN_MODERATE_DEG),
                           (near, ATC_TURN_MODERATE_KPH))
  if road_speed > 0:
    target = min(target, road_speed)
  return max(turn_speed, target)


def turn_side(maneuver_type: str, maneuver_modifier: str) -> int:
  """+1/-1 for a city turn to the right/left, 0 otherwise (cp parity)."""
  if (maneuver_type or '').strip().lower() != 'turn':
    return 0
  mmod = (maneuver_modifier or '').strip().lower()
  if 'uturn' in mmod:
    return 0
  return 1 if 'right' in mmod else -1 if 'left' in mmod else 0


def atc_highway_for(roadcate: int, nav_modifier: str) -> bool:
  """Whether ATC should use the controlled-access (expressway) speed branch.

  ``roadcate <= 1`` is the highway branch of the fork-distance split; ``> 1`` is
  an urban road. ``roadcate == 0`` means the active navigation source never
  published a road class (the Amap 17.05 Horus bridge has no ``lane_current``,
  so a whole Amap drive stays at 0). In that unknown case a full left/right turn
  (modifier ``"left"``/``"right"``, e.g. Amap IconType LEFT/RIGHT at an urban
  intersection) is treated as urban: the expressway adaptive floor is
  ``>= ATC_ADAPTIVE_MIN_KPH`` (50 km/h) and never slows a 30-45 km/h city turn.
  Slight / fork / off-ramp maneuvers keep the ramp handling, and an explicit
  highway class (``roadcate == 1``) is never changed.
  """
  if roadcate > 1:
    return False
  if roadcate <= 0 and (nav_modifier or '').strip().lower() in ('left', 'right'):
    return False
  return True


def _read_status_file(path: str) -> dict | None:
  """Read one of the /dev/shm status JSON files the geometry producers write."""
  try:
    with open(path) as f:
      status = json.load(f)
  except (OSError, ValueError):
    return None
  return status if isinstance(status, dict) and status else None


RAMP_STATUS_PATH = os.environ.get('CARROT_NAVI_RAMP_STATUS', '/dev/shm/carrot_navi_ramp.json')
TURN_STATUS_PATH = os.environ.get('CARROT_NAVI_TURN_STATUS', '/dev/shm/carrot_navi_turn.json')


def read_ramp_status(path: str = RAMP_STATUS_PATH) -> dict | None:
  """Ramp-curve status written by the stage-2b route-geometry producer.

  Protocol (cp MAP_RAMP_*): ``{"mono": <monotonic seconds written>,
  "curves": [[arc_length_m, radius_m], ...]}``. The file may not exist yet
  (stage 2b not deployed) - returning None keeps this consumer inert, not dead.
  """
  return _read_status_file(path)


def read_turn_status(path: str = TURN_STATUS_PATH) -> dict | None:
  return _read_status_file(path)


class Blinker(IntEnum):
  NONE = 0
  LEFT = 1
  RIGHT = 2
  BOTH = 3


def _safe_int(value, default: int = 0) -> int:
  try:
    if value is None:
      return default
    if isinstance(value, bool):
      return int(value)
    return int(value)
  except (TypeError, ValueError):
    return default


def _safe_float(value, default: float = 0.0) -> float:
  try:
    if value is None:
      return default
    return float(value)
  except (TypeError, ValueError):
    return default


def _safe_str(value, default: str = "") -> str:
  if value is None:
    return default
  s = str(value)
  return default if s == "null" else s


def _haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
  """Distance in meters between two GPS coordinates."""
  r = 6371000.0
  phi1 = math.radians(lat1)
  phi2 = math.radians(lat2)
  dphi = math.radians(lat2 - lat1)
  dlambda = math.radians(lon2 - lon1)
  a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
  return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


class NavTypeMapper:
  """Resolves phone navi turn-type codes to (maneuver, modifier, xTurnInfo)."""

  @staticmethod
  def resolve(turn_code: int) -> tuple[str, str, int]:
    return NAV_TYPE_MAPPING.get(int(turn_code), ("invalid", "", -1))


class CarrotServ:
  """Service-side glue that turns raw phone packets into a derived state object.

  The class is stateful so that it can:

  * Reuse parameters via :class:`UnifiedParams`.
  * Track the last seen packet so the CarrotManager can detect timeouts.
  * Compute the highest-priority cruise speed cap (turn / SDI / road limit)
    that the planner should respect.
  """

  # Explicit zeros (not absent keys) for the GPS fallback fields: a reported
  # gps_source='none' must agree with the data path consumers read.
  _RAW_GPS_DEFAULTS = {"vpPosPointLat": 0.0, "vpPosPointLon": 0.0, "nPosAngle": 0.0}


  def __init__(self, params: UnifiedParams | None = None) -> None:
    self._params = params or UnifiedParams()

    # Cached navi state. GPS keys start at explicit zeros so consumers reading
    # raw before any accepted fix see "no position", not a missing key (the
    # reported gps_source='none' must agree with the data path).
    self._raw: dict[str, object] = dict(self._RAW_GPS_DEFAULTS)
    self._last_packet_mono: float = 0.0
    self._last_seq: int | None = None
    self._remote_addr: str = ""
    # Navigation-block tracking: 7706 packets mix block types (GPS / cmd / SDI
    # events ride the same socket as the main navi block, which arrives at a
    # lower rate), so only a packet that actually carried navi fields refreshes
    # how long the cached navi state stays trustworthy.
    self._last_navi_block_mono: float = 0.0
    self._navi_expired: bool = False

    # Derived state.
    self.nav_type: str = "invalid"
    self.nav_modifier: str = ""
    self.nav_type_next: str = "invalid"
    self.nav_modifier_next: str = ""
    self.x_turn_info: int = -1
    self.x_dist_to_turn: int = 0
    self.x_turn_info_next: int = -1
    self.x_dist_to_turn_next: int = 0
    self.x_spd_type: int = -1
    self.x_spd_limit: int = 0
    self.x_spd_dist: int = 0
    # Section (point-to-point average) state, set by derive() from the SDI stream.
    # x_section_cap_kph is refreshed every tick in update() and published via
    # carrotManSP.xSection*; SLA folds it into the map source while active.
    self.x_section_active: bool = False
    self.x_section_limit_kph: int = 0
    self.x_section_cap_kph: float = 0.0
    self.x_section_allowance_kph: float = 0.0
    self.section_average = SectionAverage()
    self.v_turn_speed: int = 0
    # Metres to the point the vision curve envelope is sized for, pushed in with the
    # curve speed itself. 0.0 = no usable geometry.
    self.v_turn_speed_dist: float = 0.0
    self.sz_sdi_descr: str = ""
    self.active_carrot: int = 0
    self.desired_speed: int = 0
    self.desired_source: str = ""
    self.atc_type: str = ""

    # ATC's speed target and its distance, kept so they can be published and merged
    # into SLA. They were local (`_atc_speed` / `_atc_dist`) and therefore discarded,
    # which is why ATC's speed half had no effect on the car - only `atc_type` (the
    # direction string, used for the blinker) ever escaped this module.
    self.atc_desired_speed: float = 0.0
    self.atc_desired_dist: float = 0.0

    # Route-curvature speed from carrot_navi_route(), in m/s. It was only ever a local
    # popped into speed_n_sources, so it reached the display-only desiredSpeed and could
    # not be acted on. Kept here so it can be published for SCC-M.
    self.route_speed: float = 0.0
    self.route_speed_dist: float = 0.0
    self.roadcate: int = 8
    self.goal_pos_x: float = 0.0
    self.goal_pos_y: float = 0.0
    self.sz_goal_name: str = ""

    # Road / position state (read back by carrot_man and the UI).
    self.n_road_limit_speed: int = 0
    self._n_road_limit_speed_last: int = 0
    self._n_road_limit_speed_counter: int = 0
    self.vp_pos_point_lat: float = 0.0
    self.vp_pos_point_lon: float = 0.0

    # Extended 7706 phone-packet fields (carrot > Amap > OSM arbitration).
    self.n_sdi_section: int = -1
    self.gps_speed: float = 0.0
    self.epoch_time: int = 0
    self.timezone: str = "Asia/Seoul"
    self.n_tbt_next_road_width: int = 0

    # Multi-source GPS state (7706 UDP / 7714 vehicle / phone GPS fallback).
    self._navi_gps_lat: float = 0.0
    self._navi_gps_lon: float = 0.0
    self._phone_gps_lat: float = 0.0
    self._phone_gps_lon: float = 0.0
    self._phone_gps_heading: float = 0.0
    self._phone_gps_accuracy: float = 0.0
    self._phone_gps_frame: int = 0
    self._last_update_gps_time_navi: float = 0.0
    self._last_update_gps_time_phone: float = 0.0
    # Sequence of the last 7714 v2 vehicle fix applied to the external_navi
    # source (cp semantics: a repeated sequence is a cereal heartbeat, not a
    # new GPS fix). -1 = nothing seen yet.
    self._navi_vehicle_sequence: int = -1
    # Heading of the phone/navi GPS, in degrees. Written by update_raw from the
    # 7706 packet and refreshed from the cached raw packet in derive(), so the
    # 7714 v2 vehicle stream feeds it too. Read by carrot_navi_route() to rotate
    # the route polyline into the car frame.
    self._navi_gps_angle: float = 0.0
    # Last fused fix from the device's own localizer. Lowest-priority source:
    # it only ever fills the position when every external producer is stale,
    # where the alternative is leaving the route anchored at (0, 0).
    self._device_gps: Fix = Fix()

    # Navi speed-control tuning (from UnifiedParams; safe defaults).
    self.auto_navi_speed_decel_rate: float = 0.8
    self.auto_navi_speed_ctrl_end: float = 7.0


    # Traffic light history (2 seconds at 10 Hz).
    self._traffic_history: deque[int] = deque(maxlen=20)
    self._traffic_state: int = 0

    # --- CarrotPilot feature state (ported) ------------------------------- #
    # Traffic-light DETECT state machine (phone app sends camera detections).
    self._traffic_light_q: deque[tuple[float, float, str, float]] = deque(maxlen=20)
    self._traffic_light_count: int = -1
    # Map-based traffic light (from the nav app, takes priority when fresh).
    self.map_traffic_state: int = 0
    self.map_traffic_countdown: int = 0
    # Rear speed-camera hold events: each is {"target": wheel_distance_m, "speed": kph}.
    self.rear_camera_events: list[dict[str, float]] = []

    # Distance travelled, integrated from vEgo*DT (upstream dropped
    # selfdriveState.distanceTraveled). Wheel-distance clock for the rear-camera hold.
    self.total_distance: float = 0.0
    # True while an external (phone) navigation source is connected. The rear-camera
    # hold is meaningless without one, since SDI 75/76 can only arrive from it.
    self.external_navigation_active: bool = False
    # True when the phone reports the car has left the route.
    self.carrot_navi_off_route: bool = False
    self.map_traffic_time: float = 0.0

    # ATC (auto turn control) state.
    self.atc_paused: bool = False
    self.atc_activate_count: int = 0
    self.atc_speed_decal: float = 0.0
    self.fork_speed_keep_time: int = -1
    self.gas_override_speed: int = 0
    self.gas_pressed_state: bool = False
    self.speed_event_gas_pressed: bool = False
    self.source_last: str = "none"
    self.school_zone_gas_override_started_at: float | None = None
    self.school_zone_suppressed: bool = False

    # vNAVI ATC ramp state (ported from CarrotPilot carrot_serv.py:262-304).
    # In this fork TBT comes from the phone/navd stream (no stock vehicle CAN
    # TBT yet), so vehicle_navi_tbt_active means "a lateral TBT maneuver is
    # armed from the active route source" and is refreshed in update_navi().
    self.vehicle_navi_tbt_active: bool = False
    self.vehicle_navi_tbt_display_type: int = 0
    self.atc_approach: list | None = None   # [x_turn_info, x_dist_to_turn, approach kph, road limit]
    self.atc_turn_angle: list | None = None  # [x_turn_info, x_dist_to_turn, angle or None]
    self.atc_ramp_fork: list | None = None   # [x_turn_info, x_dist_to_turn, fork speed from the ramp curve]
    self.atc_keep_mainline: list | None = None  # [x_turn_info, x_dist_to_turn, latched]
    self.map_ramp_odo: float = 0.0
    self.map_ramp_time: float | None = None
    self.map_ramp_read: float = 0.0
    self.map_ramp_status: dict | None = None
    self.map_ramp_apexes: list = []  # [(odometer of apex, radius)]
    self.map_ramp_fresh_odo: float | None = None
    self.map_ramp_curves: list = []  # active [(distance ahead m, target kph)]
    self.atc_turn_status: dict | None = None
    self.atc_turn_status_read: float = 0.0
    # Vehicle-navigation curve display state for CarrotManSP publishing.
    self.vehicle_navi_junction_type: int = 0
    self.vehicle_navi_junction_side: int = 0
    self.vehicle_navi_junction_distance: int = 0
    self.vehicle_navi_curve_display_speed: float = 0.0
    self.vehicle_navi_curve_is_ramp: bool = False

    # Countdown state.
    self.left_spd_sec: int = 100
    self.left_tbt_sec: int = 100
    self.speed_countdown_distance_last: float = 0.0
    self.turn_countdown_distance_last: float = 0.0
    self.left_sec: int = 100
    self.max_left_sec: int = 100
    self.carrot_left_sec: int = 100
    self.sdi_inform: bool = False

    # Same-SDI cache: when SameSpiCamFilter is enabled, skip recomputing
    # xSpd* if the phone SDI fields have not changed since the last derive().
    # This suppresses stale/repeated speed-camera announcements.
    self.same_spi_cam_filter: bool = True
    self._last_sdi_type: int = -2
    self._last_sdi_speed_limit: int = -1
    self._last_sdi_dist: int = -1
    self._last_sdi_plus_type: int = -2
    self._last_sdi_ctrl_mode: int = -1
    self._last_sdi_safety_factor: float = -1.0

    # Kisa (crowdsourced nav data) activity counter.
    self.active_kisa_count: int = 0
    self._param_frame: int = 0
    self._last_cmd_index: int = -1
    self.navi_paths: str = ""

    # UI language for SDI descriptions.
    self.lang: str = "en"

    # Tuning cache (refreshed by update_params(); safe defaults here so the
    # class never crashes even if update_params() has not run yet).
    self.auto_navi_speed_safety_factor: float = 1.05
    self.auto_navi_speed_bump_speed: float = 35.0
    self.auto_navi_speed_bump_time: float = 1.0
    self.auto_navi_speed_ctrl_mode: int = 0
    self.auto_navi_count_down_mode: int = 0
    self.turn_speed_control_mode: int = 1
    self.map_turn_speed_factor: float = 1.0
    self.auto_turn_control: int = 2
    self.auto_turn_control_speed_turn: int = 20
    self.auto_turn_control_turn_end: int = 6
    self.auto_turn_map_change: int = 0
    self.auto_curve_speed_lower_limit: int = 30
    self.auto_road_speed_limit_offset: int = -1
    self.auto_turn_dist_offset: int = 0
    self.auto_fork_dist_offset: int = 30
    self.auto_fork_dist_offset_h: int = 1000
    self.auto_do_fork_blinker_dist: int = 15
    self.auto_do_fork_nav_dist: int = 15
    self.auto_do_fork_blinker_dist_h: int = 30
    self.auto_do_fork_nav_dist_h: int = 50
    self.auto_do_fork_decal_dist: int = 20
    self.auto_do_fork_decal_dist_h: int = 50
    self.auto_fork_decal_rate: float = 0.8
    self.auto_fork_decal_rate_h: float = 0.8
    self.auto_fork_speed_min: int = 45
    self.auto_fork_speed_min_h: int = 60
    self.auto_keep_fork_speed: int = 5
    self.auto_keep_fork_speed_h: int = 5
    self.auto_up_road_limit: int = 0
    self.auto_up_highway_road_limit: int = 0
    self.auto_up_road_limit_40kmh: int = 15
    self.auto_up_highway_road_limit_40kmh: int = 15
    self.road_type: int = -1
    self.show_debug_log: int = 0
    self.is_metric: bool = True

    # Vehicle CAN speed arbitration tuning (safe defaults; update_params()
    # overwrites these from params when it runs).
    self.vehicle_speed_camera_control_mode: int = 0
    # Seconds used to synthesise a camera distance when the car sends only an
    # enforcement speed. The param stores 0.1 s units; 6.0 matches its default 60.
    self.vehicle_speed_camera_distance_time: float = 6.0
    self.vehicle_navi_can_control: int = 0
    self.vehicle_navi_school_zone_control: bool = False
    self.auto_navi_speed_bump_end_distance: float = 0.0

    # vNAVI ATC separate-settings / curve-control tuning (cp carrot_serv.py:
    # 360-388 defaults). update_params() overwrites these when it runs; the
    # keys are carrot-only and are resolved through UnifiedParams, so an
    # unregistered key falls back to its cp default instead of raising.
    self.vehicle_navi_curve_control: bool = False
    self.vehicle_navi_curve_mpp_control: bool = True
    self.vehicle_navi_ramp_curve_control: bool = True
    self.vehicle_navi_curve_speed_factor: float = 1.0
    self.vehicle_navi_curve_control_end: float = 3.0
    self.vehicle_navi_atc_separate_settings: bool = False
    self.vehicle_navi_atc_mode: int = 0
    self.vehicle_navi_atc_turn_speed: int = 20
    self.vehicle_navi_atc_turn_end: int = 6
    self.vehicle_navi_atc_highway_speed: int = 0
    self.vehicle_navi_atc_map_change: bool = False
    self.use_hi_pass: bool = False

  # ---- packet ingestion -------------------------------------------------- #

  def update_raw(self, msg: dict, recv_mono: float = 0.0) -> None:
    """Apply a single phone-packet dict to the cached state.

    The 7706 stream mixes block types: GPS / cmd / heartbeat packets share the
    socket with the main navi block (road limit, TBT, SDI, road names), which
    arrives at a lower rate. A packet therefore only overwrites the fields it
    actually carries - absent fields keep the last known value (cp semantics:
    navi state is persistent until a newer packet or the navi-block timeout in
    derive() replaces it). Rebuilding the whole cache from every packet made
    the road limit and road name oscillate between blocks, blinking the UI
    speed-limit sign and the webui road name roughly once a second.
    """
    if not isinstance(msg, dict):
      return
    self._last_packet_mono = recv_mono

    seq = _safe_int(msg.get("carrotIndex"), -1)
    if seq >= 0 and self._last_seq is not None and seq < self._last_seq:
      return  # ignore out-of-order packets
    self._last_seq = seq

    prev = self._raw

    # Road-type override (independent of the limit block; the navi block
    # carries both, but a roadcate-only packet must still update it).
    if "roadcate" in msg:
      roadcate = _safe_int(msg.get("roadcate"), 0)
      if self.road_type >= 0:
        roadcate = self.road_type
      prev["roadcate"] = roadcate

    # Road limit: decode + low-limit boost + jitter filter, only when the
    # packet actually carries the field. Feeding the filter on packets without
    # the key used to reset its state through the 0 branch.
    if "nRoadLimitSpeed" in msg:
      raw_limit = _safe_int(msg.get("nRoadLimitSpeed"), 0)
      if raw_limit > 0:
        if raw_limit > 200:
          raw_limit = int((raw_limit - 20) / 10)
        elif raw_limit == 120:
          raw_limit = 115
      # A zero is "no limit data", not a road change: it passes through the
      # same confirmation filter as any other value (see the filter docstring).
      raw_limit = self._apply_road_limit_filter(raw_limit)

      roadcate = _safe_int(prev.get("roadcate"), 0)
      if 0 < raw_limit < 60:
        if roadcate <= 1 and self.auto_up_highway_road_limit:
          max_add = self.auto_up_highway_road_limit_40kmh
        elif roadcate > 1 and self.auto_up_road_limit:
          max_add = self.auto_up_road_limit_40kmh
        else:
          max_add = 0
        if max_add > 0:
          if raw_limit <= 40:
            add_val = float(max_add)
          else:
            add_val = float(max_add) * (60 - raw_limit) / 20.0
          raw_limit = int(min(raw_limit + add_val, 60))
      prev["nRoadLimitSpeed"] = raw_limit

    new_raw = {
      "nSdiType": _safe_int(msg.get("nSdiType"), -1),
      "nSdiSpeedLimit": _safe_int(msg.get("nSdiSpeedLimit"), 0),
      "nSdiDist": _safe_int(msg.get("nSdiDist"), 0),
      "nSdiBlockType": _safe_int(msg.get("nSdiBlockType"), -1),
      "nSdiBlockSpeed": _safe_int(msg.get("nSdiBlockSpeed"), 0),
      "nSdiBlockDist": _safe_int(msg.get("nSdiBlockDist"), 0),
      "nSdiPlusType": _safe_int(msg.get("nSdiPlusType"), -1),
      "nSdiPlusSpeedLimit": _safe_int(msg.get("nSdiPlusSpeedLimit"), 0),
      "nSdiPlusDist": _safe_int(msg.get("nSdiPlusDist"), 0),
      "nSdiPlusBlockType": _safe_int(msg.get("nSdiPlusBlockType"), -1),
      "nSdiPlusBlockSpeed": _safe_int(msg.get("nSdiPlusBlockSpeed"), 0),
      "nSdiPlusBlockDist": _safe_int(msg.get("nSdiPlusBlockDist"), 0),
      "nTBTDist": _safe_int(msg.get("nTBTDist"), 0),
      "nTBTTurnType": _safe_int(msg.get("nTBTTurnType"), -1),
      "szTBTMainText": _safe_str(msg.get("szTBTMainText"), ""),
      "szNearDirName": _safe_str(msg.get("szNearDirName"), ""),
      "szFarDirName": _safe_str(msg.get("szFarDirName"), ""),
      "nTBTDistNext": _safe_int(msg.get("nTBTDistNext"), 0),
      "nTBTTurnTypeNext": _safe_int(msg.get("nTBTTurnTypeNext"), -1),
      "szTBTMainTextNext": _safe_str(msg.get("szTBTMainTextNext"), ""),
      "nGoPosDist": _safe_int(msg.get("nGoPosDist"), 0),
      "nGoPosTime": _safe_int(msg.get("nGoPosTime"), 0),
      "szPosRoadName": _safe_str(msg.get("szPosRoadName"), ""),
      # Carried through from the packet: derive() reads these to populate
      # vp_pos_point_*, which carrot_navi_route() uses to locate the car on the
      # route. Hardcoding 0.0 here left the route anchored at (0, 0).
      "vpPosPointLat": _safe_float(msg.get("vpPosPointLat"), 0.0),
      "vpPosPointLon": _safe_float(msg.get("vpPosPointLon"), 0.0),
      "nPosAngle": _safe_float(msg.get("nPosAngle"), 0.0),
      "nPosSpeed": _safe_float(msg.get("nPosSpeed"), 0.0),
      "carrotCmdIndex": seq,
      "carrotCmd": _safe_str(msg.get("carrotCmd"), ""),
      "carrotArg": _safe_str(msg.get("carrotArg"), ""),
      "nSdiSection": _safe_int(msg.get("nSdiSection"), -1),
      # navipilot sends snake_case "gps_speed"; cp sends camelCase "gpsSpeed".
      "gpsSpeed": _safe_float(msg.get("gpsSpeed") if "gpsSpeed" in msg else msg.get("gps_speed"), 0.0),
      "epochTime": _safe_int(msg.get("epochTime"), 0),
      "timezone": _safe_str(msg.get("timezone"), "Asia/Seoul"),
      "nTBTNextRoadWidth": _safe_int(msg.get("nTBTNextRoadWidth"), 0),
      "goalPosX": _safe_float(msg.get("goalPosX"), 0.0),
      "goalPosY": _safe_float(msg.get("goalPosY"), 0.0),
      "szGoalName": _safe_str(msg.get("szGoalName"), ""),
      # Service area / toll gate hints (App §2.3 SAPA_* group, KEY_TYPE 10001).
      # SAPA_TYPE: 0=service/parking area, 1=toll gate, 2=checkpoint.
      "sapaName": _safe_str(msg.get("sapaName"), ""),
      "sapaDist": _safe_int(msg.get("sapaDist"), 0),   # -1 = invalid
      "sapaType": _safe_int(msg.get("sapaType"), 0),
      "sapaCnt": _safe_int(msg.get("sapaCnt"), 0),
      # TMC live traffic congestion (App §2.5, KEY_TYPE 13011). Overall status
      # is a scalar; per-segment statuses/distances are packed into compact
      # JSON strings so the array survives pycapnp without per-element List
      # management. Consumers (webui / OP assistant) json.loads() them.
      "tmcTotalDistance": _safe_int(msg.get("tmcTotalDistance"), 0),
      "tmcResidualDistance": _safe_int(msg.get("tmcResidualDistance"), 0),
      "tmcSegmentCount": _safe_int(msg.get("tmcSegmentCount"), 0),
      "tmcOverallStatus": _safe_int(msg.get("tmcOverallStatus"), 0),
      "tmcSegmentStatuses": _safe_str(msg.get("tmcSegmentStatuses"), ""),
      "tmcSegmentDistances": _safe_str(msg.get("tmcSegmentDistances"), ""),
      # Lane guidance arrow codes (App §2.2 navLaneGuide / navLaneGuideCnt).
      "navLaneGuide": _safe_str(msg.get("navLaneGuide"), ""),
      "navLaneGuideCnt": _safe_int(msg.get("navLaneGuideCnt"), 0),
    }

    # Keep every field this packet did not carry at its last known value: the
    # decoded defaults above are only meaningful when the key is present.
    for key, value in new_raw.items():
      if key == "gpsSpeed":
        # navipilot sends snake_case "gps_speed"; cp sends camelCase.
        if "gpsSpeed" in msg or "gps_speed" in msg:
          prev[key] = value
      elif key in msg:
        prev[key] = value
    self._raw = prev

    # A packet that carried (part of) the main navi block refreshes the
    # trust window for all cached navi fields.
    if "nRoadLimitSpeed" in msg or "nGoPosDist" in msg:
      self._last_navi_block_mono = recv_mono
      self._navi_expired = False

    if "carrotCmd" in msg:
      self._raw["carrotCmdIndex"] = seq
      self._raw["carrotCmd"] = _safe_str(msg.get("carrotCmd"), "")
      self._raw["carrotArg"] = _safe_str(msg.get("carrotArg"), "")

    # Phone GPS fallback fields (sent outside the main navi block).
    self._update_phone_gps_from_packet(msg)
    # 7706 navi GPS is authoritative while it is fresh.
    lat = _safe_float(msg.get("vpPosPointLat"), 0.0)
    lon = _safe_float(msg.get("vpPosPointLon"), 0.0)
    navi_gps_present = -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0 and (lat != 0.0 or lon != 0.0)
    if navi_gps_present:
      self._navi_gps_lat = lat
      self._navi_gps_lon = lon
      self._navi_gps_angle = _safe_float(msg.get("nPosAngle"), 0.0) % 360.0
      self._last_update_gps_time_navi = time.monotonic()
    else:
      # Same decision the `gps_source` property reports, so the UI can never
      # claim a source the data layer refused.
      _source, fix = select(self._gps_fixes(), time.monotonic())
      if fix is not None:
        self._raw["vpPosPointLat"] = fix.lat
        self._raw["vpPosPointLon"] = fix.lon
        if fix.heading is not None:
          self._raw["nPosAngle"] = fix.heading
    # Periodic system time sync from the phone's epochTime/timezone.
    if "epochTime" in msg and seq % 60 == 0:
      self._maybe_sync_system_time(_safe_int(msg.get("epochTime"), 0),
                                   _safe_str(msg.get("timezone"), "Asia/Seoul"))

  def update_navi_vehicle_position(self, latitude: float, longitude: float, heading_deg: float,
                                   speed_kph: float, road_name: str,
                                   received_mono_time_ns: int, sequence: int) -> None:
    """Feed one 7714 v2 vehicle fix into the external_navi GPS source.

    cp semantics (carrot_serv._apply_carrot_navi_vehicle): a repeated sequence
    is a cereal heartbeat, not a GPS fix — skip it entirely so dead reckoning
    and map freshness cannot restart on repeated data. The original local
    receipt time is retained; senders without receipt metadata fall back to
    their first observation here.
    """
    if sequence == self._navi_vehicle_sequence:
      return
    now = time.monotonic()
    received = received_mono_time_ns / 1e9 if received_mono_time_ns else now
    if received > now:
      # Clock misbehaviour: refuse to stamp the future.
      return
    self._navi_vehicle_sequence = sequence
    self._navi_gps_lat = latitude
    self._navi_gps_lon = longitude
    self._navi_gps_angle = heading_deg % 360.0
    self._last_update_gps_time_navi = received
    # Keep the cached raw packet in sync so the UI / road-name consumers and
    # the derive()-time heading refresh see the same fix.
    self._raw["vpPosPointLat"] = latitude
    self._raw["vpPosPointLon"] = longitude
    self._raw["nPosAngle"] = self._navi_gps_angle
    self._raw["nPosSpeed"] = speed_kph
    if road_name:
      self._raw["szPosRoadName"] = road_name

  def navi_vehicle_disconnected(self) -> None:
    """Expire the 7714 vehicle contribution to external_navi (cp semantics).

    Zeroing the freshness stamp makes select() reject the source after its
    window lapses; the 7706 UDP path can still re-arm it at any time. The
    sequence tracking is kept so a late re-appear is still deduplicated.
    """
    self._last_update_gps_time_navi = 0.0
    self._raw["szPosRoadName"] = ""

  def _apply_road_limit_filter(self, raw_limit: int) -> int:
    """5-packet confirmation filter to avoid jitter in road limit speed.

    Only fed by packets that carry ``nRoadLimitSpeed``. Any change - including
    a drop to 0 - must hold for more than 5 carrying packets before it is
    applied; in between, the previous value is kept. A transient zero between
    valid blocks therefore cannot snap the published limit to 0 and blink the
    sign. (cp maps a 0 to 30 before this filter; here 0 stays a candidate so
    "no limit" can still win eventually.)
    """
    if raw_limit != self._n_road_limit_speed_last:
      self._n_road_limit_speed_counter += 1
      if self._n_road_limit_speed_counter > 5:
        self._n_road_limit_speed_last = raw_limit
        self._n_road_limit_speed_counter = 0
      else:
        # During the confirmation window, keep reporting the previous value.
        return self.n_road_limit_speed
    else:
      self._n_road_limit_speed_counter = 0
    self._n_road_limit_speed_last = raw_limit
    return raw_limit

  # ---- P0 dual-source fusion cap ---------------------------------------- #

  FUSION_ROAD_LIMIT_MAX_KPH = 200.0

  def _fusion_road_limit_cap_kph(self, sm) -> float:
    """carrotNaviFusionSP.effectiveRoadLimitKph as a LOWER-ONLY road cap.

    Returns 0.0 ("no cap") unless ALL of the following hold:

      * ``CarrotMapDecelEnabled`` is true (the map-deceleration gate; any
        param read error fails closed),
      * the fusion publisher really delivered a fresh frame: the read goes
        through ``carrot_functions.get_carrot_navi_fusion``, which requires
        the SubMaster seen/alive/valid/recv_time gate (a missing service, an
        unsubscribed stand-in or a stale frame returns None),
      * ``effectiveRoadLimitKph`` is finite and > 0, clamped to 200 kph.

    Callers use the result with ``min()`` against the existing road channel,
    so this can only slow down, never raise, and never overrides the existing
    7714 > 7706 > stock source priority already baked into
    ``n_road_limit_speed``. Never raises.
    """
    if sm is None:
      return 0.0
    try:
      if not bool(self._params.get_bool("CarrotMapDecelEnabled", False)):
        return 0.0
    except Exception:
      return 0.0
    try:
      from openpilot.sunnypilot.carrot.carrot_functions import get_carrot_navi_fusion
    except Exception:
      return 0.0
    try:
      fusion = get_carrot_navi_fusion(sm)
    except Exception:
      return 0.0
    if fusion is None:
      return 0.0
    try:
      value = float(getattr(fusion, "effectiveRoadLimitKph", 0.0) or 0.0)
    except Exception:
      return 0.0
    if not math.isfinite(value) or value <= 0.0:
      return 0.0
    return float(min(value, self.FUSION_ROAD_LIMIT_MAX_KPH))

  def _update_phone_gps_from_packet(self, msg: dict) -> None:
    """Cache standalone phone GPS fields for the multi-source GPS fusion."""
    if "latitude" in msg:
      lat = _safe_float(msg.get("latitude"), 0.0)
      lon = _safe_float(msg.get("longitude"), 0.0)
      heading = _safe_float(msg.get("heading"), 0.0)
      accuracy = _safe_float(msg.get("accuracy"), 0.0)
      if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
        self._phone_gps_lat = lat
        self._phone_gps_lon = lon
        self._phone_gps_heading = heading % 360.0
        self._phone_gps_accuracy = accuracy
        # The freshness timestamp used to be set only by the (unused) GPS
        # fusion step, so gps_source always reported the phone as stale.
        self._last_update_gps_time_phone = time.monotonic()
        if accuracy < 15.0:
          self._phone_gps_frame += 1

  def _gps_fixes(self) -> dict[str, Fix]:
    """Snapshot every producer's latest fix; freshness is judged per source."""
    return {
      'external_navi': Fix(self._navi_gps_lat, self._navi_gps_lon, self._navi_gps_angle,
                           stamp=self._last_update_gps_time_navi),
      'phone': Fix(self._phone_gps_lat, self._phone_gps_lon, self._phone_gps_heading,
                   accuracy=self._phone_gps_accuracy, stamp=self._last_update_gps_time_phone),
      'device': self._device_gps,
    }

  def update_device_gps(self, sm) -> None:
    """Record the device's own fused position as the lowest-priority source.

    Gated on the localizer reporting a valid geodetic fix, the same predicate
    mapd already uses. Position units are degrees; no accuracy claim is made
    because this measurement's std is in the same units as its value, and it is
    only ever used when no external producer has a fresh fix.
    """
    if log is None:
      return
    try:
      llk = sm['liveLocationKalman']
      geodetic = llk.positionGeodetic
      if llk.status != log.LiveLocationKalman.Status.valid or not geodetic.valid or not llk.gpsOK:
        return
      values = list(geodetic.value)
    except (KeyError, AttributeError, TypeError, ValueError):
      # A missing or unpopulated service must never disturb navigation.
      return
    if len(values) < 2:
      return
    self._device_gps = Fix(float(values[0]), float(values[1]), stamp=time.monotonic())

  # System clock is only nudged when drift is within this window and the
  # target year is plausible. Guardrails prevent a malformed phone timestamp
  # (e.g. 1970 or 2050) from corrupting logs / route timestamps.
  _TIME_SYNC_MIN_YEAR = 2015
  _TIME_SYNC_MAX_YEAR = 2035

  def _maybe_sync_system_time(self, epoch_time: int, timezone: str) -> None:
    """Opt-in system clock/timezone sync from the phone's 7706/7714 epochTime.

    Guarded by the ``CarrotNtpTimeSync`` killswitch (default OFF) because
    modifying the system clock on a running car is dangerous and sunnypilot
    already keeps time via NTP. When enabled, the clock is only nudged when:
      * the killswitch param is on, AND
      * running on-device (not PC), AND
      * |drift| > 60s (limited drift threshold), AND
      * the target year is within a sane 2015..2035 window.
    """
    # Killswitch: must be explicitly enabled. Default-off for safety.
    if not self._params.get_bool("CarrotNtpTimeSync", False):
      return
    if epoch_time <= 0:
      return
    try:
      import openpilot.system.hardware as hardware
      PC = getattr(hardware, "PC", False)
    except Exception:
      PC = True
    if PC:
      return
    # Sanity cap: reject absurd target timestamps before touching the clock.
    try:
      target_year = time.localtime(epoch_time).tm_year
    except (ValueError, OSError):
      cloudlog.warning(f"carrot_serv: refusing time sync, bad epoch {epoch_time}")
      return
    if not (self._TIME_SYNC_MIN_YEAR <= target_year <= self._TIME_SYNC_MAX_YEAR):
      cloudlog.warning(f"carrot_serv: refusing time sync, year {target_year} out of range")
      return
    now_epoch = int(time.time())  # noqa: TID251
    offset = epoch_time - now_epoch
    if abs(offset) <= 60:
      return
    try:
      localtime_path = "/data/etc/localtime"
      zoneinfo_path = f"/usr/share/zoneinfo/{timezone}"
      if os.path.exists(localtime_path) or os.path.islink(localtime_path):
        subprocess.run(["sudo", "rm", "-f", localtime_path], check=True)
      subprocess.run(["sudo", "ln", "-s", zoneinfo_path, localtime_path], check=True)
      formatted = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch_time))
      subprocess.run(["sudo", "date", "-s", formatted], check=True)
      # Persist the phone-supplied timezone as the authoritative source so the
      # device's own time-setting logic (timed.py) does not overwrite it.
      self._params.put("TimezoneName", timezone)
      self._params.put("TimezoneSource", "app")
    except Exception as e:
      cloudlog.error(f"carrot_serv: failed to sync system time: {e}")

  def update_keepalive(self, recv_mono: float = 0.0) -> None:
    """Refresh the last-seen timestamp without overwriting cached state.

    Used for heartbeat packets that only exist to keep the link alive.
    """
    self._last_packet_mono = recv_mono

  @property
  def bearing(self) -> float:
    """Heading in degrees, used to rotate the route into the car frame.

    Sourced from the phone/navi GPS heading. This used to return a value that
    only the removed GPS-fusion step ever wrote, so it was always 0.0.
    """
    return self._navi_gps_angle

  def is_stale(self, now_mono: float, timeout: float = 3.0) -> bool:
    return self._last_packet_mono > 0.0 and (now_mono - self._last_packet_mono) > timeout

  def raw_update(self, key: str, value: Any) -> None:
    """Update a single key in the cached raw packet (used by 7714 v2 merges)."""
    self._raw[key] = value

  @property
  def raw(self) -> dict:
    return dict(self._raw)

  @property
  def last_packet_mono(self) -> float:
    return self._last_packet_mono

  @property
  def gps_source(self) -> str:
    """Which navigation GPS source is currently usable ("navi"/"phone"/"device"/"none").

    Delegates to the same selector the data layer uses, so a source the
    fallback refused (stale, implausible, or too inaccurate) is never reported
    as active here.
    """
    return select(self._gps_fixes(), time.monotonic())[0]

  def navigation_position_state(self) -> tuple[str, Fix | None, float]:
    """(source label, selected fix, selection mono time) for CarrotManSP position fusion.

    Mirrors carrot carrot_serv.py:147-148,1151-1160 semantics: fix.stamp is the
    ORIGINAL fix receipt in monotonic seconds (never renewed by dead reckoning),
    and the selection time acts as the fused-position refresh stamp. Consumed by
    carrot_man.py when filling CarrotManSP.position* fields; the freshness gates
    live in selfdrive/navigation/helpers.py navigation_position().
    """
    now = time.monotonic()
    source, fix = select(self._gps_fixes(), now)
    return source, fix, now

  def vehicle_speed_camera_active(self, cs: Any | None) -> bool:
    """True when vehicle CAN reports an active speed-camera zone."""
    return cs is not None and self._vehicle_speed_camera_enabled(cs)

  def vehicle_speed_bump_active(self, cs: Any | None) -> bool:
    """True when vehicle CAN reports an active speed-bump zone."""
    return cs is not None and self._vehicle_speed_bump_enabled(cs)

  def vehicle_school_zone_active(self, cs: Any | None) -> bool:
    """True when vehicle CAN reports an active school zone."""
    return cs is not None and self._vehicle_school_zone_enabled(cs)

  def vehicle_section_zone_active(self, cs: Any | None) -> bool:
    """True when vehicle CAN reports an active section-speed zone."""
    return cs is not None and self._vehicle_section_zone_enabled(cs)

  @property
  def traffic_state(self) -> int:
    """Current traffic-light state: 0=none, 1=red, 2=green, 3=left-turn."""
    return self._traffic_state

  def reset(self) -> None:
    """Reset all cached + derived state (e.g. after a packet timeout)."""
    self._raw = dict(self._RAW_GPS_DEFAULTS)
    self._last_packet_mono = 0.0
    self._last_seq = None
    self._last_navi_block_mono = 0.0
    self._navi_expired = False
    self._reset_derived()
    # A packet timeout also ends any running section: the SDI stream is the
    # only section source, so its silence must not leave a stale bank open.
    self.section_average.reset()
    self._traffic_history.clear()
    self._traffic_state = 0
    self._traffic_light_q.clear()
    self._traffic_light_count = -1
    self.map_traffic_state = 0
    self.map_traffic_countdown = 0
    self.map_traffic_time = 0.0
    self.atc_paused = False
    self.atc_activate_count = 0
    self.atc_speed_decal = 0.0
    self.fork_speed_keep_time = -1
    # vNAVI ATC ramp state (see __init__ for field meanings).
    self.vehicle_navi_tbt_active = False
    self.vehicle_navi_tbt_display_type = 0
    self.atc_approach = None
    self.atc_turn_angle = None
    self.atc_ramp_fork = None
    self.atc_keep_mainline = None
    self.map_ramp_odo = 0.0
    self.map_ramp_time = None
    self.map_ramp_status = None
    self.map_ramp_apexes = []
    self.map_ramp_fresh_odo = None
    self.map_ramp_curves = []
    self.atc_turn_status = None
    self.atc_turn_status_read = 0.0
    self.vehicle_navi_junction_type = 0
    self.vehicle_navi_junction_side = 0
    self.vehicle_navi_junction_distance = 0
    self.vehicle_navi_curve_display_speed = 0.0
    self.vehicle_navi_curve_is_ramp = False
    self.gas_override_speed = 0
    self.gas_pressed_state = False
    self.speed_event_gas_pressed = False
    self.source_last = "none"
    self.school_zone_gas_override_started_at = None
    self.school_zone_suppressed = False
    self._n_road_limit_speed_last = 0
    self._n_road_limit_speed_counter = 0
    self.left_spd_sec = 100
    self.left_tbt_sec = 100
    self.speed_countdown_distance_last = 0.0
    self.turn_countdown_distance_last = 0.0
    self.left_sec = 100
    self.max_left_sec = 100
    self.carrot_left_sec = 100
    self.sdi_inform = False
    self.active_kisa_count = 0
    self._last_x_spd_dist = 0
    self._last_x_dist_to_turn = 0
    self.n_sdi_section = -1
    self.gps_speed = 0.0
    self.epoch_time = 0
    self.timezone = "Asia/Seoul"
    self.n_tbt_next_road_width = 0
    self.goal_pos_x = 0.0
    self.goal_pos_y = 0.0
    self.sz_goal_name = ""

    self._navi_gps_lat = 0.0
    self._navi_gps_lon = 0.0
    self._phone_gps_lat = 0.0
    self._phone_gps_lon = 0.0
    self._phone_gps_heading = 0.0
    self._phone_gps_accuracy = 0.0
    self._phone_gps_frame = 0
    self._last_update_gps_time_navi = 0.0
    self._last_update_gps_time_phone = 0.0
    self._navi_gps_angle = 0.0
    self._navi_vehicle_sequence = -1

  # ---- derived state ----------------------------------------------------- #

  def derive(self, v_ego_kph: float = 0.0) -> None:
    """Recompute the derived state from the cached raw packet."""
    r = self._raw
    if not r:
      self._reset_derived()
      return

    # --- navi-block expiry -----------------------------------------------
    # When the main navi block stops arriving (navigation ended, app switched
    # away) while heartbeats keep the link alive, the cached navi fields must
    # not linger forever: the road limit would keep feeding SLA/display and
    # the road name would stay on the HUD after the route is gone. Clear them
    # once, then wait for the next navi-carrying packet to repopulate.
    if not self._navi_expired and self._last_navi_block_mono > 0.0 and \
        (time.monotonic() - self._last_navi_block_mono) > NAVI_BLOCK_TIMEOUT_S:
      self._navi_expired = True
      for key in NAVI_BLOCK_KEYS:
        r.pop(key, None)
      self._n_road_limit_speed_last = 0
      self._n_road_limit_speed_counter = 0

    # --- TBT turn mapping ------------------------------------------------
    self.nav_type, self.nav_modifier, self.x_turn_info = NavTypeMapper.resolve(
      _safe_int(r.get("nTBTTurnType"), -1)
    )
    self.nav_type_next, self.nav_modifier_next, self.x_turn_info_next = NavTypeMapper.resolve(
      _safe_int(r.get("nTBTTurnTypeNext"), -1)
    )
    n_tbt_dist = _safe_int(r.get("nTBTDist"), 0)
    n_tbt_dist_next = _safe_int(r.get("nTBTDistNext"), 0)
    self.x_dist_to_turn = n_tbt_dist if self.x_turn_info > 0 else 0
    if self.x_turn_info_next > 0:
      self.x_dist_to_turn_next = n_tbt_dist + n_tbt_dist_next
    else:
      self.x_dist_to_turn_next = 0

    # --- heading ---------------------------------------------------------
    # Refresh from the cache so the 7714 v2 vehicle stream (which writes
    # _raw["nPosAngle"]) updates it as well as the 7706 packet path.
    self._navi_gps_angle = _safe_float(r.get("nPosAngle"), 0.0) % 360.0

    # --- SDI -> xSpd* ----------------------------------------------------
    sdi_type = _safe_int(r.get("nSdiType"), -1)
    sdi_speed_limit = _safe_int(r.get("nSdiSpeedLimit"), 0)
    sdi_dist = _safe_int(r.get("nSdiDist"), 0)
    sdi_block_type = _safe_int(r.get("nSdiBlockType"), -1)
    sdi_block_dist = _safe_int(r.get("nSdiBlockDist"), 0)
    # Section limit carried in the block fields (carrot_man writes it while a
    # navigation section is active; the phone SDI stream mirrors that shape).
    sdi_block_speed = _safe_int(r.get("nSdiBlockSpeed"), 0)
    sdi_plus_type = _safe_int(r.get("nSdiPlusType"), -1)
    sdi_plus_dist = _safe_int(r.get("nSdiPlusDist"), 0)
    sdi_plus_speed_limit = _safe_int(r.get("nSdiPlusSpeedLimit"), 0)
    sdi_plus_block_type = _safe_int(r.get("nSdiPlusBlockType"), -1)
    sdi_plus_block_dist = _safe_int(r.get("nSdiPlusBlockDist"), 0)
    roadcate = _safe_int(r.get("roadcate"), 0)

    # Primary SDI active: a real speed camera/bump alert is in progress.
    primary_sdi_active = (
      sdi_type in SDI_SPEED_CAMERA_TYPES and sdi_speed_limit > 0 and
      not (sdi_type == 7 and self.auto_navi_speed_ctrl_mode < 3)
    ) or ((sdi_plus_type == 22 or sdi_type == 22) and roadcate > 1)

    self.sz_sdi_descr = ""
    sdi_unchanged = (
      self.same_spi_cam_filter and
      self._last_sdi_type == sdi_type and
      self._last_sdi_speed_limit == sdi_speed_limit and
      self._last_sdi_dist == sdi_dist and
      self._last_sdi_plus_type == sdi_plus_type and
      self._last_sdi_ctrl_mode == self.auto_navi_speed_ctrl_mode and
      abs(self._last_sdi_safety_factor - self.auto_navi_speed_safety_factor) < 1e-6
    )

    if not sdi_unchanged:
      self._last_sdi_type = sdi_type
      self._last_sdi_speed_limit = sdi_speed_limit
      self._last_sdi_dist = sdi_dist
      self._last_sdi_plus_type = sdi_plus_type
      self._last_sdi_ctrl_mode = self.auto_navi_speed_ctrl_mode
      self._last_sdi_safety_factor = self.auto_navi_speed_safety_factor

      if primary_sdi_active:
        if sdi_type in SDI_SPEED_CAMERA_TYPES and sdi_speed_limit > 0:
          self.x_spd_limit = int(round(sdi_speed_limit * self.auto_navi_speed_safety_factor))
          self.x_spd_dist = sdi_dist
          self.x_spd_type = sdi_type
          if sdi_block_type in (2, 3):
            self.x_spd_dist = sdi_block_dist
            self.x_spd_type = 4
        elif (sdi_plus_type == 22 or sdi_type == 22) and roadcate > 1:
          # Speed bump on non-highway road.
          self.x_spd_limit = int(round(self.auto_navi_speed_bump_speed * self.auto_navi_speed_safety_factor))
          self.x_spd_dist = sdi_plus_dist if sdi_plus_type == 22 else sdi_dist
          self.x_spd_type = 22
      elif sdi_plus_type in SDI_SPEED_CAMERA_TYPES and sdi_plus_speed_limit > 0:
        # Secondary SDI applies only when primary is absent (cp P1 gap).
        self.x_spd_limit = int(round(sdi_plus_speed_limit * self.auto_navi_speed_safety_factor))
        self.x_spd_dist = sdi_plus_dist
        self.x_spd_type = sdi_plus_type
        if sdi_plus_block_type in (2, 3):
          self.x_spd_dist = sdi_plus_block_dist
          self.x_spd_type = 4
      else:
        self.x_spd_limit = 0
        self.x_spd_type = -1
        self.x_spd_dist = 0

    # --- Section (point-to-point average) flag -----------------------------
    # carrot_man writes nSdiType=4 + nSdiBlockType=2 (+ nSdiBlockSpeed as the
    # section limit) while a navigation section is active; the phone's own SDI
    # stream uses the same type-4 + block-2 shape for its section cameras.
    # Both sources mean "point-to-point average enforcement ahead", so both
    # feed SectionAverage with the block speed as the section limit. When the
    # flag drops, SectionAverage debounces 3 s before ending the section.
    self.x_section_active = sdi_type == 4 and sdi_block_type == 2
    self.x_section_limit_kph = sdi_block_speed if self.x_section_active else 0

    if self.x_spd_type >= 0:
      self.sz_sdi_descr = self._get_sdi_descr(self.x_spd_type)

    # --- Curve speed (turn) ---------------------------------------------
    if self.x_turn_info > 0 and self.x_dist_to_turn > 0:
      self.v_turn_speed = self._interp_turn_speed(self.x_turn_info, self.x_dist_to_turn)
    else:
      self.v_turn_speed = 0

    # --- Road limit / phone position --------------------------------------
    self.n_road_limit_speed = _safe_int(r.get("nRoadLimitSpeed"), 0)
    self.vp_pos_point_lat = _safe_float(r.get("vpPosPointLat"), 0.0)
    self.vp_pos_point_lon = _safe_float(r.get("vpPosPointLon"), 0.0)

    # --- Extended 7706 fields (exported to cereal for control/UI) ----------
    self.n_sdi_section = _safe_int(r.get("nSdiSection"), -1)
    self.gps_speed = _safe_float(r.get("gpsSpeed"), 0.0)
    self.epoch_time = _safe_int(r.get("epochTime"), 0)
    self.timezone = _safe_str(r.get("timezone"), "Asia/Seoul")
    self.n_tbt_next_road_width = _safe_int(r.get("nTBTNextRoadWidth"), 0)
    self.goal_pos_x = _safe_float(r.get("goalPosX"), 0.0)
    self.goal_pos_y = _safe_float(r.get("goalPosY"), 0.0)
    self.sz_goal_name = _safe_str(r.get("szGoalName"), "")

    # --- Cruise advisory -------------------------------------------------
    n_road_limit = self.n_road_limit_speed
    self.desired_speed = 0
    self.desired_source = ""
    if self.x_spd_type >= 0 and (self.x_spd_dist > 0 or self.x_spd_type in (100, 101)):
      self.desired_speed = self.x_spd_limit
      self.desired_source = "sdi"
    elif self.v_turn_speed > 0 and self.x_dist_to_turn < 300:
      self.desired_speed = self.v_turn_speed
      self.desired_source = "turn"
    elif n_road_limit >= 30 and v_ego_kph > n_road_limit + 5:
      self.desired_speed = n_road_limit
      self.desired_source = "limit"

    # --- Activity flag ---------------------------------------------------
    self.active_carrot = 0
    if self.x_spd_type >= 0 or self.x_turn_info > 0 or _safe_int(r.get("nGoPosDist"), 0) > 0:
      self.active_carrot = 1  # 0=off, 1=enabled, 2=active advisory event
    if self.desired_speed > 0:
      self.active_carrot = 2

    # --- ATC type --------------------------------------------------------
    self.atc_type = _safe_str(r.get("atcType"), "")
    self.roadcate = roadcate

    # --- Traffic light smoothing ----------------------------------------
    self._traffic_history.append(_safe_int(r.get("trafficState"), 0))
    self._traffic_state = max(set(self._traffic_history), key=self._traffic_history.count) if self._traffic_history else 0

  def update_map_traffic(self, state: int, countdown: int = 0) -> None:
    """Apply map/app traffic-light state (takes priority over camera detect).

    State: 0=none, 1=red, 2=green, 3=left-turn.
    """
    self.map_traffic_state = max(0, _safe_int(state, 0))
    self.map_traffic_countdown = max(0, _safe_int(countdown, 0))
    self.map_traffic_time = time.time()  # noqa: TID251
    # Immediately update the published state while fresh.
    self._traffic_state = self.map_traffic_state

  def _reset_derived(self) -> None:
    self.nav_type = "invalid"
    self.nav_modifier = ""
    self.nav_type_next = "invalid"
    self.nav_modifier_next = ""
    self.x_turn_info = -1
    self.x_dist_to_turn = 0
    self.x_turn_info_next = -1
    self.x_dist_to_turn_next = 0
    self.x_spd_type = -1
    self.x_spd_limit = 0
    self.x_spd_dist = 0
    self.x_section_active = False
    self.x_section_limit_kph = 0
    self.x_section_cap_kph = 0.0
    self.x_section_allowance_kph = 0.0
    self.v_turn_speed = 0
    self.sz_sdi_descr = ""
    self.active_carrot = 0
    self.desired_speed = 0
    self.desired_source = ""
    self.atc_type = ""
    self.atc_desired_speed = 0.0
    self.atc_desired_dist = 0.0
    self.roadcate = 8
    self.n_road_limit_speed = 0
    self.vp_pos_point_lat = 0.0
    self.vp_pos_point_lon = 0.0
    self.n_sdi_section = -1
    self.gps_speed = 0.0
    self.epoch_time = 0
    self.timezone = "Asia/Seoul"
    self.n_tbt_next_road_width = 0
    self.goal_pos_x = 0.0
    self.goal_pos_y = 0.0
    self.sz_goal_name = ""
    # Invalidate the SDI cache so the next derive() recomputes fresh.
    self._last_sdi_type = -2
    self._last_sdi_speed_limit = -1
    self._last_sdi_dist = -1
    self._last_sdi_plus_type = -2
    self._last_sdi_ctrl_mode = -1
    self._last_sdi_safety_factor = -1.0

  # ---- parameter refresh -------------------------------------------------- #

  def update_params(self) -> None:
    # First-enable seeding: turning Carrot navigation on is the one action a user
    # should have to take. Its map-deceleration sub-features default OFF (killswitch
    # contract), so seed them ON exactly once here; each stays independently offable
    # afterwards. Without this, enabling carrot silently did nothing until the user
    # found and flipped three more switches.
    #
    # ATC (navigation-steered ramps / intersection turns) is seeded ON too: it is the
    # behavior cp shipped by default and the one users report as "navigation used to
    # steer". Seeding only fires before CarrotNavFeaturesSeeded exists, so an explicit
    # later change wins; the desire_helper read side additionally defaults a missing
    # key to enabled, covering devices seeded before ATC was added here.
    if (self._params.get_bool("CarrotEnabled")
        and not self._params.get_bool("CarrotNavFeaturesSeeded")):
      try:
        for _p in ("CarrotTrafficCongestionEnabled", "CarrotMapDecelEnabled",
                   "CarrotAtcBlinkerEnabled"):
          self._params.put_bool(_p, True)
        if self._params.get("AutoTurnControl") is None:
          self._params.put_int("AutoTurnControl", 2)  # cp full ATC: steering + turn-speed control
        self._params.put_bool("CarrotNavFeaturesSeeded", True)
      except Exception:
        # Seeding is a convenience; a store that cannot write (tests, read-only
        # mounts) must not take down the control loop. The flag stays unset, so the
        # next run retries.
        pass

    # One-shot legacy migration: devices that ran carrot before AutoTurnControl was
    # default-on carry config.py's old seeded 0 (ATC fully off), and the seeding block
    # above cannot fix them - CarrotNavFeaturesSeeded is already set, so it never
    # re-fires. Bump a stored 0 to full ATC exactly once under CarrotAtcMigrated; any
    # explicit user choice made afterwards (including 0 via the tuning UI) wins forever.
    if (self._params.get_bool("CarrotEnabled")
        and not self._params.get_bool("CarrotAtcMigrated")):
      try:
        if self._params.get("AutoTurnControl") is None or self._params.get_int("AutoTurnControl") == 0:
          self._params.put_int("AutoTurnControl", 2)  # cp full ATC: steering + turn-speed control
        self._params.put_bool("CarrotAtcMigrated", True)
      except Exception:
        pass

    """Refresh tuning parameters from UnifiedParams (throttled to 10 Hz)."""
    if (self._param_frame % 10) != 0:
      self._param_frame += 1
      return
    self._param_frame += 1

    p = self._params
    self.auto_navi_speed_decel_rate = float(p.get_int("AutoNaviSpeedDecelRate", 120)) * 0.01
    self.auto_navi_speed_ctrl_end = float(p.get_int("AutoNaviSpeedCtrlEnd", 7))
    self.auto_navi_speed_safety_factor = float(p.get_int("AutoNaviSpeedSafetyFactor", 105)) * 0.01
    self.auto_navi_speed_bump_speed = float(p.get_int("AutoNaviSpeedBumpSpeed", 35))
    self.auto_navi_speed_bump_time = float(p.get_int("AutoNaviSpeedBumpTime", 1))
    self.auto_navi_speed_ctrl_mode = p.get_int("AutoNaviSpeedCtrlMode", 2)  # keys default 2 (cp); a missing key must not read as "off"
    self.auto_navi_count_down_mode = p.get_int("AutoNaviCountDownMode", 0)
    self.turn_speed_control_mode = p.get_int("TurnSpeedControlMode", 1)
    self.map_turn_speed_factor = float(p.get_int("MapTurnSpeedFactor", 90)) * 0.01
    self.auto_turn_control = p.get_int("AutoTurnControl", 2)
    self.auto_turn_control_speed_turn = p.get_int("AutoTurnControlSpeedTurn", 20)
    self.auto_turn_control_turn_end = p.get_int("AutoTurnControlTurnEnd", 6)
    self.auto_turn_map_change = p.get_int("AutoTurnMapChange", 0)
    self.auto_curve_speed_lower_limit = p.get_int("AutoCurveSpeedLowerLimit", 30)
    self.auto_road_speed_limit_offset = p.get_int("AutoRoadSpeedLimitOffset", -1)
    self.auto_turn_dist_offset = p.get_int("AutoTurnDistOffset", 0)
    self.auto_fork_dist_offset = p.get_int("AutoForkDistOffset", 30)
    self.auto_fork_dist_offset_h = p.get_int("AutoForkDistOffsetH", 1000)
    self.auto_do_fork_blinker_dist = p.get_int("AutoDoForkBlinkerDist", 15)
    self.auto_do_fork_nav_dist = p.get_int("AutoDoForkNavDist", 15)
    self.auto_do_fork_blinker_dist_h = p.get_int("AutoDoForkBlinkerDistH", 30)
    self.auto_do_fork_nav_dist_h = p.get_int("AutoDoForkNavDistH", 50)
    self.auto_do_fork_decal_dist = p.get_int("AutoDoForkDecalDist", 20)
    self.auto_do_fork_decal_dist_h = p.get_int("AutoDoForkDecalDistH", 50)
    self.auto_fork_decal_rate = float(p.get_int("AutoForkDecalRate", 80)) * 0.01
    self.auto_fork_decal_rate_h = float(p.get_int("AutoForkDecalRateH", 80)) * 0.01
    self.auto_fork_speed_min = p.get_int("AutoForkSpeedMin", 45)
    self.auto_fork_speed_min_h = p.get_int("AutoForkSpeedMinH", 60)
    self.auto_keep_fork_speed = p.get_int("AutoKeepForkSpeed", 5)
    self.auto_keep_fork_speed_h = p.get_int("AutoKeepForkSpeedH", 5)
    self.auto_up_road_limit = p.get_int("AutoUpRoadLimit", 0)
    self.auto_up_highway_road_limit = p.get_int("AutoUpHighwayRoadLimit", 0)
    self.auto_up_road_limit_40kmh = p.get_int("AutoUpRoadLimit40KMH", 15)
    self.auto_up_highway_road_limit_40kmh = p.get_int("AutoUpHighwayRoadLimit40KMH", 15)
    self.road_type = p.get_int("RoadType", -1)
    self.show_debug_log = p.get_int("ShowDebugLog", 0)
    self.same_spi_cam_filter = p.get_bool("SameSpiCamFilter", True)
    self.is_metric = p.get_bool("IsMetric", True)

    lang = str(p.get("LanguageSetting") or "en").strip().removeprefix("main_")
    self.lang = {"ko": "ko", "zh": "zh", "zh-CHS": "zh", "zh-CHT": "zh"}.get(lang, "en")

    # Vehicle CAN speed arbitration tuning (safe defaults for unregistered keys).
    self.vehicle_speed_camera_control_mode = min(3, max(0, p.get_int("VehicleSpeedCameraControlMode", 0)))
    # 0.1 s units, clamped to the registered range (10-200 -> 1.0-20.0 s).
    self.vehicle_speed_camera_distance_time = float(
      min(200, max(10, p.get_int("VehicleSpeedCameraDistanceTime", 60)))) * 0.1
    self.vehicle_navi_can_control = min(3, max(0, p.get_int("VehicleNaviCanControl", 0)))
    self.vehicle_navi_school_zone_control = p.get_bool("VehicleNaviSchoolZoneControl", False)
    # Section (point-to-point average) control, ported from cp speedcam branch.
    # Margin is kph subtracted from the section limit to build the target the
    # running average must stay under; the bank spends that headroom later.
    self.vehicle_navi_section_avg_control = p.get_bool("VehicleNaviSectionAvgControl", False)
    self.vehicle_navi_section_avg_margin = float(min(10, max(0, p.get_int("VehicleNaviSectionAvgMargin", 0))))
    self.auto_navi_speed_bump_end_distance = float(min(5000, max(0, p.get_int("AutoNaviSpeedBumpEndDistance", 0)))) * 0.01
    # Rear speed-camera hold (TMAP EDC SDI 75/76). Stored in cm by the UI, used in
    # metres. cp clamps to 300 units; the registered default is 100 (= 1.00 m).
    self.auto_navi_rear_camera_hold_distance = float(
      min(300, max(0, p.get_int("AutoNaviRearCameraHoldDistance", 0)))) * 0.01

    # vNAVI ATC separate settings + curve-control tuning (cp carrot_serv.py:
    # 360-388 semantics; unregistered keys resolve to the cp defaults below).
    self.vehicle_navi_curve_control = p.get_bool("VehicleNaviCurveControl", False)
    self.vehicle_navi_curve_mpp_control = p.get_bool("VehicleNaviCurveMppControl", True)
    self.vehicle_navi_ramp_curve_control = p.get_bool("VehicleNaviRampCurveControl", True)
    raw_curve_factor = p.get_int("VehicleNaviCurveSpeedFactor", 100)
    if raw_curve_factor <= 0:
      raw_curve_factor = 100
    self.vehicle_navi_curve_speed_factor = min(3.0, max(0.5, raw_curve_factor * 0.01))
    self.vehicle_navi_curve_control_end = max(0.0, float(p.get_int("VehicleNaviCurveCtrlEnd", 3)))
    self.vehicle_navi_atc_separate_settings = p.get_bool("VehicleNaviAtcSeparateSettings", False)
    self.vehicle_navi_atc_mode = p.get_int("VehicleNaviAtcMode", 0)
    self.vehicle_navi_atc_turn_speed = p.get_int("VehicleNaviAtcTurnSpeed", 20)
    self.vehicle_navi_atc_turn_end = p.get_int("VehicleNaviAtcTurnEnd", 6)
    self.vehicle_navi_atc_highway_speed = min(120, max(0, p.get_int("VehicleNaviAtcHighwaySpeed", 0)))
    self.vehicle_navi_atc_map_change = p.get_bool("VehicleNaviAtcMapChange", False)
    self.use_hi_pass = p.get_bool("UseHiPass", False)

  def calculate_current_speed(self, left_dist: float, safe_speed_kph: float,
                              safe_time: float, safe_decel_rate: float) -> float:
    """Deceleration-aware speed target (km/h)."""
    safe_speed = safe_speed_kph / 3.6
    safe_dist = safe_speed * safe_time
    decel_dist = left_dist - safe_dist
    if decel_dist <= 0:
      return safe_speed_kph
    temp = safe_speed ** 2 + 2 * safe_decel_rate * decel_dist
    if temp < 0:
      return safe_speed_kph
    speed_mps = math.sqrt(temp)
    return max(safe_speed_kph, min(250.0, speed_mps * 3.6))

  # ---- vehicle CAN speed arbitration helpers ----------------------------- #

  def _vehicle_speed_camera_distance(self, cs: Any) -> float:
    """Distance to the speed camera, synthesising one when the car omits it.

    Some CAN-FD vehicles report only the enforcement speed. The configured
    ``VehicleSpeedCameraDistanceTime`` (0.1 s units) converts that speed into a
    virtual distance, matching CarrotPilot:

        distance (m) = enforcement speed (km/h) * configured time (s)

    Skipped while phone navigation supplies its own distance, so the two sources
    cannot disagree (cp gates the virtual distance the same way).
    """
    distance = float(cs.speedLimitDistance)
    if distance > 0:
      return distance
    speed_kph = float(getattr(cs, "speedLimit", 0.0) or 0.0)
    if speed_kph <= 0 or self.x_spd_dist > 0:
      return 0.0
    return speed_kph * self.vehicle_speed_camera_distance_time

  def _vehicle_speed_camera_enabled(self, cs: Any) -> bool:
    """True when the vehicle CAN reports an active speed-limit camera."""
    return bool(
      self.vehicle_speed_camera_control_mode > 0 and
      getattr(cs, "speedLimit", 0.0) > 0 and
      self._vehicle_speed_camera_distance(cs) > 0 and
      not (getattr(cs, "schoolZoneActive", False) and self.school_zone_suppressed) and
      not (self.vehicle_speed_camera_control_mode == 3 and getattr(cs, "gasPressed", False))
    )

  def _speed_bump_control_active(self, distance: float) -> bool:
    """True when the phone's speed-bump alert is still inside the configured end zone."""
    return float(distance) > self.auto_navi_speed_bump_end_distance

  def _vehicle_speed_bump_enabled(self, cs: Any) -> bool:
    """True when the vehicle CAN reports a speed bump we should slow for."""
    return bool(
      self.vehicle_navi_can_control > 0 and
      self.auto_navi_speed_ctrl_mode >= 2 and
      self._speed_bump_control_active(getattr(cs, "speedBumpDistance", 0.0))
    )

  def _vehicle_school_zone_enabled(self, cs: Any) -> bool:
    """True when the vehicle CAN reports an active school zone and we have not suppressed it."""
    if not getattr(cs, "schoolZoneActive", False):
      self.school_zone_gas_override_started_at = None
      self.school_zone_suppressed = False
      return False
    return bool(
      self.vehicle_navi_school_zone_control and
      self.vehicle_speed_camera_control_mode > 0 and
      not self.school_zone_suppressed and
      not (self.vehicle_speed_camera_control_mode == 3 and getattr(cs, "gasPressed", False))
    )

  def _vehicle_school_zone_speed(self, cs: Any) -> float:
    """Target speed (km/h) for an active school zone, or 250 when inactive."""
    return 30.0 if self._vehicle_school_zone_enabled(cs) else 250.0

  def _vehicle_section_zone_enabled(self, cs: Any) -> bool:
    """True when the vehicle CAN reports an active section-speed zone."""
    return bool(
      self.vehicle_navi_can_control > 0 and
      self.vehicle_speed_camera_control_mode > 0 and
      getattr(cs, "vehicleNaviSectionActive", False) and
      getattr(cs, "vehicleNaviSpeed", 0.0) > 0 and
      not (self.vehicle_speed_camera_control_mode == 3 and getattr(cs, "gasPressed", False))
    )

  def _vehicle_navigation_display(self, cs: Any | None) -> tuple[bool, int, bool]:
    """Compute cluster/UI display values from vehicle CAN navi state."""
    if (
      cs is None or
      self.vehicle_navi_can_control <= 0 or
      not getattr(cs, "vehicleNaviActive", False)
    ):
      return False, 0, False
    if getattr(cs, "schoolZoneActive", False):
      speed = 30
    elif getattr(cs, "vehicleNaviSpeed", 0.0) > 0:
      speed = int(getattr(cs, "vehicleNaviSpeed", 0.0) * self.auto_navi_speed_safety_factor)
    elif self._speed_bump_control_active(getattr(cs, "speedBumpDistance", 0.0)):
      speed = int(self.auto_navi_speed_bump_speed)
    else:
      speed = 0
    return speed > 0, speed, bool(getattr(cs, "vehicleNaviSectionActive", False))

  @staticmethod
  def _legacy_sdi_suppressed(x_spd_type: int, vehicle_camera_active: bool,
                              vehicle_bump_active: bool) -> bool:
    """Suppress phone SDI when the vehicle CAN already reports the same hazard.

    Keeps independent KISA/Waze hazards (100/101); only replaces navigation
    camera/section candidates that can describe the same physical alert.
    """
    same_camera = vehicle_camera_active and x_spd_type in SDI_SPEED_CAMERA_TYPES
    same_bump = vehicle_bump_active and x_spd_type == 22
    return same_camera or same_bump

  def _update_school_zone_gas_override(self, override_active: bool) -> None:
    """Track how long the driver has been overriding a school-zone slowdown."""
    if not override_active:
      self.school_zone_gas_override_started_at = None
      return
    now = time.monotonic()
    if self.school_zone_gas_override_started_at is None:
      self.school_zone_gas_override_started_at = now
    elif now - self.school_zone_gas_override_started_at >= SCHOOL_ZONE_GAS_OVERRIDE_TIMEOUT_S:
      self.school_zone_suppressed = True

  def _speed_countdown_distance(self, cs: Any | None) -> float:
    """Return the closest countdown distance from phone navi + vehicle CAN."""
    distances: list[float] = []
    legacy_bump_suppressed = self.x_spd_type == 22 and self.auto_navi_count_down_mode == 1
    if self.x_spd_dist > 0 and not legacy_bump_suppressed:
      distances.append(float(self.x_spd_dist))

    vehicle_navi_active = (
      cs is not None and self.vehicle_navi_can_control > 0 and
      getattr(cs, "vehicleNaviActive", False)
    )
    if vehicle_navi_active:
      camera_distance = cs.speedLimitDistance
      if camera_distance > 0:
        distances.append(float(camera_distance))
      bump_distance = getattr(cs, "speedBumpDistance", 0.0)
      if self.auto_navi_count_down_mode >= 2 and bump_distance > 0:
        distances.append(float(bump_distance))

    return min(distances, default=0.0)

  @staticmethod
  def _countdown_channel(distance: float, previous_distance: float,
                         previous_left_sec: int, v_ego: float) -> tuple[int, float, bool]:
    """Compute one countdown channel, handling new-target rearm."""
    if distance <= 0:
      return 100, 0.0, False

    calculated = int(max(distance - v_ego, 1) / max(1, v_ego) + 0.5)
    new_target = (
      previous_distance > 0 and
      distance - previous_distance > max(COUNTDOWN_NEW_TARGET_MIN_JUMP_M, v_ego * 2.0)
    )
    rearmed = new_target and previous_left_sec <= 11
    left_sec = calculated if new_target else min(previous_left_sec, calculated)
    return (100 if rearmed else left_sec), float(distance), rearmed

  def _update_countdown_alert(self, left_sec: int, source: str, v_ego_kph: float) -> None:
    """Update the cluster-facing countdown alert state."""
    if left_sec > 11:
      self.left_sec = 100
      self.max_left_sec = 100
      self.carrot_left_sec = 100
      self.sdi_inform = False
      return

    self.sdi_inform = source in ("sdi", "cam", "hda")
    self.max_left_sec = min(11, max(6, int(v_ego_kph / 10) + 1))
    if left_sec != self.left_sec:
      if left_sec == self.max_left_sec and self.sdi_inform:
        self.carrot_left_sec = 11
      elif 1 <= left_sec < self.max_left_sec:
        self.carrot_left_sec = left_sec
      elif left_sec == 0 and self.left_sec == 1:
        self.carrot_left_sec = left_sec

      self.left_sec = left_sec

  def _get_sdi_descr(self, n_sdi_type: int) -> str:
    """Return a human-readable SDI description in the user's language."""
    sdi_ko = {
      0: "신호과속", 1: "과속 (고정식)", 2: "구간단속 시작", 3: "구간단속 끝",
      4: "구간단속중", 5: "꼬리물기단속칩", 6: "신호 단속", 7: "과속 (이동식)",
      8: "고정식 과속위험 구간(박스형)", 9: "버스전용차로구간", 10: "가변 차로 단속",
      11: "갓길 감시 지점", 12: "끼어들기 금지", 13: "교통정보 수집지점",
      14: "방범용cctv", 15: "과적차량 위험구간", 16: "적재 불량 단속",
      17: "주차단속 지점", 18: "일방통행도로", 19: "철길 건실목",
      20: "어린이 보호구역(스쿨존 시작 구간)", 21: "어린이 보호구역(스쿨존 끝 구간)",
      22: "과속방지턱", 23: "lpg충전소", 24: "터널 구간", 25: "휴게소",
      26: "톨게이트", 27: "안개주의 지역", 28: "유핍물질 지역", 29: "사고다발",
      30: "급커브지역", 31: "급커브구간1", 32: "급경사구간",
      33: "야생동물 교통사고 잦은 구간", 34: "우측시야불량지점", 35: "시야불량지점",
      36: "좌측시야불량지점", 37: "신호위반다발구간", 38: "과속운행다발구간",
      39: "교통혼잡지역", 40: "방향별차로선택지점", 41: "무단횡단사고다발지점",
      42: "갓길 사고 다발 지점", 43: "과속 사발 다발 지점", 44: "졸음 사고 다발 지점",
      45: "사고다발지점", 46: "보행자 사고다발지점", 47: "차량도난사고 상습발생지점",
      48: "낙석주의지역", 49: "결빙주의지역", 50: "병목지점", 51: "합류 도로",
      52: "추락주의지역", 53: "지하차도 구간", 54: "주택밀집지역(교통진정지역)",
      55: "인터체인지", 56: "분기점", 57: "휴게소(lpg충전가능)", 58: "교량",
      59: "제동장치사고다발지점", 60: "중앙선침범사고다발지점",
      61: "통행위반사고다발지점", 62: "목적지 건실편 안내", 63: "졸음 쉼터 안내",
      64: "노후경유차단속", 65: "터널내 차로변경단속", 66: "",
    }
    sdi_en = {
      0: "Signal speed enforcement", 1: "Speed camera (fixed)", 2: "Section control start",
      3: "Section control end", 4: "Under section control", 5: "Block-the-box camera",
      6: "Signal violation enforcement", 7: "Speed camera (mobile)",
      8: "Fixed speed camera zone (box)", 9: "Bus-only lane zone",
      10: "Reversible/variable lane enforcement", 11: "Shoulder surveillance point",
      12: "No cut-in", 13: "Traffic data collection point", 14: "Security CCTV",
      15: "Overloaded vehicle risk zone", 16: "Improper loading enforcement",
      17: "Parking enforcement point", 18: "One-way road", 19: "Railroad crossing",
      20: "School zone start", 21: "School zone end", 22: "Speed bump",
      23: "LPG station", 24: "Tunnel section", 25: "Rest area", 26: "Toll gate",
      27: "Fog caution area", 28: "Hazardous materials area", 29: "Accident-prone section",
      30: "Sharp curve area", 31: "Sharp curve section 1", 32: "Steep slope section",
      33: "Wild animal crossing area", 34: "Poor visibility (right)", 35: "Poor visibility",
      36: "Poor visibility (left)", 37: "Frequent signal violations", 38: "Frequent speeding",
      39: "Traffic congestion area", 40: "Lane selection by direction",
      41: "Frequent jaywalking accidents", 42: "Frequent shoulder accidents",
      43: "Frequent speeding accidents", 44: "Frequent drowsy driving accidents",
      45: "Accident-prone spot", 46: "Frequent pedestrian accidents",
      47: "Frequent vehicle theft", 48: "Falling rock caution area",
      49: "Icy road caution area", 50: "Bottleneck point", 51: "Merging road",
      52: "Cliff/Drop caution area", 53: "Underpass section",
      54: "Residential area (traffic calming)", 55: "Interchange", 56: "Junction",
      57: "Rest area (LPG available)", 58: "Bridge", 59: "Frequent brake failure accidents",
      60: "Center line invasion accidents", 61: "Violation-of-passage accidents",
      62: "Destination on opposite side", 63: "Drowsy rest area", 64: "Old diesel control",
      65: "Lane change enforcement in tunnel", 66: "",
    }
    sdi_zh = {
      0: "信号测速/闯灯拍照", 1: "固定测速摄像头", 2: "区间测速开始", 3: "区间测速结束",
      4: "区间测速中", 5: "路口压线摄像头", 6: "闯红灯拍照", 7: "流动测速摄像头",
      8: "测速拍照", 9: "公交专用车道区间", 10: "可变/潮汐车道拍照", 11: "应急车道拍照",
      12: "禁止加塞", 13: "交通信息采集点", 14: "治安监控", 15: "超载车辆风险区",
      16: "装载不当拍照", 17: "违停拍照点", 18: "单行道", 19: "铁路道口",
      20: "学校区域开始", 21: "学校区域结束", 22: "减速带", 23: "LPG加气站",
      24: "隧道区间", 25: "服务区", 26: "ETC计费拍照", 27: "多雾路段",
      28: "危险品区域", 29: "事故多发路段", 30: "急弯路段", 31: "急弯区段1",
      32: "陡坡路段", 33: "野生动物出没路段", 34: "右侧视野不良点", 35: "视野不良点",
      36: "左侧视野不良点", 37: "闯红灯多发", 38: "超速多发", 39: "交通拥堵区域",
      40: "按方向选择车道点", 41: "行人乱穿马路多发处", 42: "应急车道事故多发",
      43: "超速事故多发", 44: "疲劳驾驶事故多发", 45: "事故多发点",
      46: "行人事故多发点", 47: "车辆盗窃多发点", 48: "落石危险路段",
      49: "路面结冰危险", 50: "瓶颈路段", 51: "汇入道路", 52: "坠落危险路段",
      53: "地下车道区间", 54: "居民区（交通缓和）", 55: "立交", 56: "分岔点",
      57: "服务区（可加气）", 58: "桥梁", 59: "制动故障事故多发点",
      60: "越线事故多发点", 61: "违法通行事故多发点", 62: "目的地在对面",
      63: "瞌睡停车区", 64: "老旧柴油车管制", 65: "隧道内变道拍照", 66: "",
    }
    sdi_map = {"ko": sdi_ko, "zh": sdi_zh}.get(self.lang, sdi_en)
    return sdi_map.get(n_sdi_type, "")

  def _apply_speed_source_gas_floor(self, cs: Any, desired_speed: float, source: str,
                                     v_ego_kph: float,
                                     road_speed_limit_changed: bool) -> tuple[float, str]:
    """Apply driver accelerator override to the chosen speed source.

    Vehicle CAN sources (hda, hda_section, hda_bump, school) have configurable
    gas floors.  Other sources preserve the existing override semantics so road
    limits and curves are not silently disabled by vehicle-camera modes.
    """
    speed_event_gas_rising = getattr(cs, "gasPressed", False) and not self.speed_event_gas_pressed
    self.speed_event_gas_pressed = bool(getattr(cs, "gasPressed", False))

    if source in ("hda", "hda_section", "hda_bump", "school"):
      # Vehicle speed bumps always allow an intentional accelerator override.
      # Camera, section, and school sources follow mode 2 only after their
      # target has fallen below the current speed and actual deceleration is
      # requested.
      gas_floor_active = source == "hda_bump" or self.vehicle_speed_camera_control_mode == 2
      if not gas_floor_active:
        self.gas_override_speed = 0
      else:
        reset_floor = (
          source != self.source_last or
          getattr(cs, "vEgo", 0.0) < 0.1 or
          desired_speed > 150 or
          getattr(cs, "brakePressed", False) or
          road_speed_limit_changed
        )
        if reset_floor:
          self.gas_override_speed = 0
        if self.gas_override_speed <= 0:
          if (
            speed_event_gas_rising and
            not getattr(cs, "brakePressed", False) and
            getattr(cs, "vEgo", 0.0) >= 0.1 and
            desired_speed <= 150 and
            desired_speed < v_ego_kph
          ):
            # A new accelerator input during active event deceleration means
            # the driver wants to ignore the remaining slowdown.
            self.gas_override_speed = v_ego_kph
        elif getattr(cs, "gasPressed", False):
          # Keep the highest speed reached while overriding this event.
          self.gas_override_speed = max(v_ego_kph, self.gas_override_speed)

      self.source_last = source
      override_active = gas_floor_active and desired_speed < self.gas_override_speed
      if source == "school":
        self._update_school_zone_gas_override(override_active)
      elif not self.school_zone_suppressed:
        self.school_zone_gas_override_started_at = None
      if override_active:
        return self.gas_override_speed, "gas"
      return desired_speed, source

    # Vehicle speed-camera modes must not change the existing accelerator
    # override behavior for road limits, curves, or other navigation sources.
    if source != self.source_last:
      self.gas_override_speed = 0
      self.gas_pressed_state = bool(getattr(cs, "gasPressed", False))

    reset_floor = (
      getattr(cs, "vEgo", 0.0) < 0.1 or
      desired_speed > 150 or
      source in ("cam", "section", "police") or
      getattr(cs, "brakePressed", False) or
      road_speed_limit_changed
    )
    if reset_floor:
      self.gas_override_speed = 0
    elif source == "bump":
      if self.gas_override_speed <= 0:
        if speed_event_gas_rising and desired_speed < v_ego_kph:
          self.gas_override_speed = v_ego_kph
      elif getattr(cs, "gasPressed", False):
        self.gas_override_speed = max(v_ego_kph, self.gas_override_speed)
    elif getattr(cs, "gasPressed", False) and not self.gas_pressed_state:
      self.gas_override_speed = max(v_ego_kph, self.gas_override_speed)
    else:
      self.gas_pressed_state = False

    self.source_last = source
    if desired_speed < self.gas_override_speed:
      return self.gas_override_speed, "gas"
    return desired_speed, source

  # ---- traffic light DETECT state machine -------------------------------- #

  def _update_cmd(self) -> None:
    """Handle remote commands (e.g. DETECT) and decay the traffic-light state."""
    carrot_cmd = _safe_str(self._raw.get("carrotCmd"), "")
    carrot_arg = _safe_str(self._raw.get("carrotArg"), "")
    cmd_index = _safe_int(self._raw.get("carrotCmdIndex"), 0)
    if cmd_index != self._last_cmd_index:
      self._last_cmd_index = cmd_index
      if carrot_cmd == "DETECT":
        self._handle_detect_command(carrot_arg)

    self._traffic_light_q.append((-1.0, -1.0, "none", 0.0))
    self._traffic_light_count -= 1
    if self._traffic_light_count < 0:
      self._traffic_light_count = -1
      self._traffic_state = 0

  def _handle_detect_command(self, x_arg: str) -> None:
    elements = [e.strip() for e in x_arg.split(",")]
    if len(elements) >= 4:
      try:
        state = elements[0]
        value1 = float(elements[1])
        value2 = float(elements[2])
        value3 = float(elements[3])
        self.traffic_light(value1, value2, state, value3)
        self._traffic_light_count = int(0.5 / 0.1)
      except ValueError:
        pass

  def traffic_light(self, x: float, y: float, color: str, cnf: float) -> None:
    """Incremental traffic-light detection: accumulate confidence per color."""
    traffic_red = traffic_green = traffic_left = 0.0
    traffic_red_trig = traffic_green_trig = traffic_left_trig = 0.0
    for px, py, pcolor, _pcnf in self._traffic_light_q:
      if abs(x - px) < 0.2 and abs(y - py) < 0.2:
        if pcolor in ("Green Light", "Left turn"):
          if color in ("Red Light", "Yellow Light"):
            traffic_red_trig += cnf
            traffic_red += cnf
          elif color in ("Green Light", "Left turn"):
            traffic_green += cnf
        elif pcolor in ("Red Light", "Yellow Light"):
          if color == "Green Light":
            traffic_green_trig += cnf
            traffic_green += cnf
          elif color == "Left turn":
            traffic_left_trig += cnf
            traffic_left += cnf
          elif color in ("Red Light", "Yellow Light"):
            traffic_red += cnf

    if traffic_red_trig > 0:
      self._traffic_state = 1
    elif traffic_green_trig > 0 and traffic_green > traffic_red:
      self._traffic_state = 2
    elif traffic_left_trig > 0:
      self._traffic_state = 3
    elif traffic_red > 0:
      self._traffic_state = 1
    elif traffic_green > 0:
      self._traffic_state = 2
    else:
      self._traffic_state = 0

    self._traffic_light_q.append((x, y, color, cnf))

  # ---- vNAVI ATC helpers (ported from CarrotPilot carrot_serv.py) --------- #

  def _use_vehicle_navi_atc_settings(self) -> bool:
    return self.vehicle_navi_tbt_active and self.vehicle_navi_atc_separate_settings

  def _atc_approach_speed(self, x_turn_info, x_dist_to_turn, v_ego_kph, latch):
    """Speed the car carried into the maneuver, frozen once it is close enough
    that ATC braking may have begun, so the target does not chase the car's own
    deceleration down to the floor. The main road's posted limit is latched the
    same way (it changes to the ramp's sign once the car exits)."""
    road = float(self.n_road_limit_speed)
    if not latch:
      return v_ego_kph, road
    prev = self.atc_approach
    if prev is None or prev[0] != x_turn_info or x_dist_to_turn <= 0 or x_dist_to_turn > prev[1] + 50.0:
      self.atc_approach = [x_turn_info, x_dist_to_turn, v_ego_kph, road]
    else:
      prev[1] = x_dist_to_turn
      if x_dist_to_turn > ATC_APPROACH_LATCH_DIST_M:
        prev[2] = v_ego_kph
        prev[3] = max(prev[3], road)
      else:
        # Never chase deceleration downward once inside the latch distance, but still track acceleration
        # (e.g., accelerating out of an IC tollgate into a fork that first appears < 350 m ahead).
        prev[2] = max(prev[2], v_ego_kph)
        prev[3] = max(prev[3], road)
    return self.atc_approach[2], self.atc_approach[3]

  def _atc_city_turn_angle(self, x_turn_info, x_dist_to_turn, now=None):
    """Sharpest junction angle the turn-status producer measured for the current
    city turn, latched for the approach. Inert while no producer writes the
    status file (stage 2b)."""
    now = time.monotonic() if now is None else now
    if now - self.atc_turn_status_read >= ATC_TURN_STATUS_READ_INTERVAL_S or now < self.atc_turn_status_read:
      self.atc_turn_status = read_turn_status()
      self.atc_turn_status_read = now
    prev = self.atc_turn_angle
    if prev is None or prev[0] != x_turn_info or x_dist_to_turn > prev[1] + 50.0:
      prev = self.atc_turn_angle = [x_turn_info, x_dist_to_turn, None]
    prev[1] = x_dist_to_turn
    status = self.atc_turn_status
    try:
      fresh = (status is not None and status.get('angle') is not None and
               0 <= now - float(status['mono']) <= ATC_TURN_STATUS_MAX_AGE_S and
               turn_side(status.get('type', ''), status.get('modifier', '')) == (1 if x_turn_info == 2 else -1) and
               abs(float(status['distance']) - x_dist_to_turn) <= ATC_TURN_STATUS_MAX_DIST_ERR_M)
      angle = float(status['angle']) if fresh else None
    except (KeyError, TypeError, ValueError):
      angle = None
    if angle is not None and math.isfinite(angle):
      prev[2] = angle if prev[2] is None else max(prev[2], angle)
    return prev[2]

  def _update_map_ramp_curves(self, cs, v_ego, now=None):
    """Track the road-graph ramp curves from the stage-2b producer on this
    process's odometer; active only without vehicle CAN curve data.

    Protocol (openpilot/sunnypilot/navigation/vehicle_navi_route.py, aligned
    with cp MAP_RAMP_*): ``{"mono": <monotonic seconds written>, "curves":
    [[ahead_m, radius_m], ...]}`` where ahead_m is the arc length AHEAD of the
    car's matched position at write time. The read is throttled to
    MAP_RAMP_READ_INTERVAL_S and the payload expires after
    MAP_RAMP_STATUS_MAX_AGE_S (staleness compensated with the wheel distance
    the car travelled since it was written). The file may not exist yet
    (producer not running) - returning nothing keeps this consumer inert, not
    dead."""
    now = time.monotonic() if now is None else now
    v_ego = max(0.0, float(v_ego))
    if self.map_ramp_time is not None:
      self.map_ramp_odo += v_ego * min(max(0.0, now - self.map_ramp_time), 1.0)
    self.map_ramp_time = now
    if now - self.map_ramp_read >= MAP_RAMP_READ_INTERVAL_S or now < self.map_ramp_read:
      self.map_ramp_status = read_ramp_status()
      self.map_ramp_read = now
    status = self.map_ramp_status
    try:
      age = now - float(status['mono']) if status is not None else math.inf
      if 0 <= age <= MAP_RAMP_STATUS_MAX_AGE_S:
        # ahead_m is relative to the car's position when written; the odometer
        # anchor plus the age-compensated travel distance reproduces it.
        self.map_ramp_apexes = [(self.map_ramp_odo + float(d) - v_ego * age, float(r)) for d, r in status['curves']]
        self.map_ramp_fresh_odo = self.map_ramp_odo
    except (KeyError, TypeError, ValueError):
      pass
    # Steering away from the fork (ATC canceled) means the exit is not taken: drop its ramp curves.
    if (self.map_ramp_fresh_odo is None or self.map_ramp_odo - self.map_ramp_fresh_odo > MAP_RAMP_HOLD_M or
        getattr(self, "atc_paused", False)):
      self.map_ramp_apexes = []
    self.map_ramp_apexes = [(odo, r) for odo, r in self.map_ramp_apexes if odo >= self.map_ramp_odo - MAP_RAMP_PASSED_M]
    # No vehicle CAN "road allowed" requirement here: the road-graph ramps come
    # from mapsd's own route synthesis (stage 2b), not from the stock vNAVI CAN
    # profile - requiring a CAN field would keep the path permanently inert in
    # this fork until stage 2a's carStateSP mirror is wired into this reader.
    enabled = (self.vehicle_navi_ramp_curve_control and not self.external_navigation_active and
               self.vehicle_navi_tbt_active and
               (cs is None or not self._vehicle_navi_curve_available(cs)))
    self.map_ramp_curves = [
      (max(0.0, odo - self.map_ramp_odo), max(self.auto_curve_speed_lower_limit,
                                              curve_speed_for_radius(r) * self.vehicle_navi_curve_speed_factor))
      for odo, r in self.map_ramp_apexes] if enabled else []
    return self.map_ramp_curves

  def _map_ramp_curve_speed(self) -> float:
    speeds = [self.calculate_current_speed(dist, target, self.vehicle_navi_curve_control_end,
                                           self.auto_navi_speed_decel_rate)
              for dist, target in getattr(self, "map_ramp_curves", [])]
    return min(speeds) if speeds else 250.0

  def _vehicle_navi_curve_available(self, cs) -> bool:
    if cs is None:
      return False
    road_allowed = bool(getattr(cs, "vehicleNaviCurveRoadAllowed", False))
    reference_speed = float(getattr(cs, "vehicleNaviCurveSpeed", 0.0) or 0.0)
    curvature = float(getattr(cs, "vehicleNaviCurveCurvature", 0.0) or 0.0)
    route_active = bool(getattr(cs, "vehicleNaviCurveRouteActive", False))
    route_state = int(getattr(cs, "vehicleNaviCurveRouteState", 1 if route_active else 3))
    handed_off_ramp = route_state == 2 and bool(getattr(cs, "vehicleNaviCurveIsRamp", False))
    return road_allowed and (route_active or route_state in (0, 1) or handed_off_ramp) and \
        reference_speed > 0.0 and abs(curvature) >= 1e-7

  def _vehicle_navi_curve_enabled(self, cs) -> bool:
    if self.external_navigation_active or not self._vehicle_navi_curve_available(cs):
      return False
    is_ramp = bool(getattr(cs, "vehicleNaviCurveIsRamp", False))
    if is_ramp:
      if not self.vehicle_navi_ramp_curve_control:
        return False
    elif not self.vehicle_navi_curve_control:
      return False
    route_active = bool(getattr(cs, "vehicleNaviCurveRouteActive", False))
    route_state = int(getattr(cs, "vehicleNaviCurveRouteState", 1 if route_active else 3))
    return route_active or (self.vehicle_navi_curve_mpp_control and (route_state == 0 or (is_ramp and route_state == 2)))

  def _vehicle_navi_curve_calculated_speed(self, cs) -> float:
    if self.external_navigation_active or not self._vehicle_navi_curve_available(cs):
      return 0.0
    if bool(getattr(cs, "vehicleNaviCurveIsRamp", False)) and not self.vehicle_navi_ramp_curve_control:
      return 0.0
    reference_speed = float(getattr(cs, "vehicleNaviCurveSpeed", 0.0) or 0.0)
    target_speed = max(self.auto_curve_speed_lower_limit, reference_speed * self.vehicle_navi_curve_speed_factor)
    return self.calculate_current_speed(float(getattr(cs, "vehicleNaviCurveDistance", 0.0) or 0.0),
                                        target_speed, self.vehicle_navi_curve_control_end,
                                        self.auto_navi_speed_decel_rate)

  def _vehicle_navi_curve_speed(self, cs) -> float:
    if not self._vehicle_navi_curve_enabled(cs):
      return 250.0
    return self._vehicle_navi_curve_calculated_speed(cs)

  def _vehicle_navi_curve_display_speed(self, cs) -> float:
    speed = min(250.0, max(0.0, self._vehicle_navi_curve_calculated_speed(cs)))
    if speed <= 0.0 or speed >= 250.0:
      return 0.0
    v_ego_kph = max(0.0, float(getattr(cs, "vEgo", 0.0) or 0.0) * 3.6)
    cruise_state = getattr(cs, "cruiseState", None)
    cruise_kph = max(0.0, float(getattr(cruise_state, "speedCluster", 0.0) or 0.0) * 3.6)
    if v_ego_kph > 5.0 and speed > max(v_ego_kph, cruise_kph) + 20.0:
      return 0.0
    return speed

  def _vehicle_navi_junction_display(self, cs) -> tuple[int, int, int]:
    """(junction type, side, distance) for CarrotManSP publishing.

    cp carrot_serv.py:688-696 semantics for the vehicle CAN fields, extended
    with a phone-navi fallback so stage 1 works without vehicle CAN: a fork /
    off-ramp TBT maneuver (xTurnInfo 3/4) maps to junction type 1 (fork) on the
    matching side with the maneuver distance. Stage 2a's CAN fields win when
    they are present and non-zero.
    """
    if self.external_navigation_active or cs is None:
      jtype = jside = jdist = 0
    else:
      jtype = int(getattr(cs, "vehicleNaviJunctionType", 0) or 0)
      jside = int(getattr(cs, "vehicleNaviJunctionSide", 0) or 0)
      jdist = max(0, int(round(float(getattr(cs, "vehicleNaviJunctionDistance", 0.0) or 0.0))))
    if jtype not in (1, 2) and self.x_turn_info in (3, 4):
      # Phone TBT fork: type 1 = fork, side 1 = left / 2 = right.
      return 1, self.x_turn_info - 2, max(0, int(self.x_dist_to_turn))
    if jtype not in (1, 2):
      return 0, 0, 0
    return jtype, jside, jdist

  def _atc_ramp_fork_speed(self, sm, x_turn_info, x_dist_to_turn, approach_kph, *, highway=False):
    """Speed at a freeway fork that still reaches the exit ramp's curve target.

    Ported from cp carrot_serv.py:1573-1612. A gentle ramp keeps the approach
    speed through the fork, a loop right behind it slows the car before the
    fork. Once known for this maneuver it is kept if the ramp profile drops
    out, so the target does not jump back to the fixed/adaptive fork speed.
    None when there is no armed ramp curve for this exit (or ramp control is
    off). Falls back to the road-graph ramp curves (stage-2b JSON) when the
    vehicle CAN ramp profile is unavailable.
    """
    prev = self.atc_ramp_fork
    if prev is None or prev[0] != x_turn_info or x_dist_to_turn <= 0 or x_dist_to_turn > prev[1] + 50.0:
      prev = self.atc_ramp_fork = [x_turn_info, x_dist_to_turn, None]
    prev[1] = x_dist_to_turn
    cs = sm["carState"] if sm is not None and getattr(sm, "alive", None) and sm.alive.get("carState", False) else None
    curve_dist = max(0.0, float(getattr(cs, "vehicleNaviCurveDistance", 0.0) or 0.0)) if cs is not None else 0.0
    curve_speed = float(getattr(cs, "vehicleNaviCurveSpeed", 0.0) or 0.0) if cs is not None else 0.0
    is_ramp_curve = bool(getattr(cs, "vehicleNaviCurveIsRamp", False)) if cs is not None else False
    route_active_curve = bool(getattr(cs, "vehicleNaviCurveRouteActive", False)) if cs is not None else False
    upcoming_path8_curve = ((not highway or route_active_curve) and not is_ramp_curve and
                            curve_speed > 0.0 and curve_dist > x_dist_to_turn)
    curve_ok = cs is not None and self._vehicle_navi_curve_enabled(cs)
    if (self.vehicle_navi_tbt_active and x_dist_to_turn > 0 and (is_ramp_curve or upcoming_path8_curve) and
        curve_ok):
      target = max(self.auto_curve_speed_lower_limit, curve_speed * self.vehicle_navi_curve_speed_factor)
      at_fork = self.calculate_current_speed(max(0.0, curve_dist - x_dist_to_turn), target,
                                             self.vehicle_navi_curve_control_end, self.auto_navi_speed_decel_rate)
      prev[2] = min(max(approach_kph, target), at_fork)
    elif self.vehicle_navi_tbt_active and x_dist_to_turn > 0 and getattr(self, "map_ramp_curves", []):
      # No vehicle ramp profile: the road-graph ramp curves (link roads on the
      # route through this fork) stand in.
      targets = [target for _, target in self.map_ramp_curves]
      at_fork = min(self.calculate_current_speed(max(0.0, dist - x_dist_to_turn), target,
                                                 self.vehicle_navi_curve_control_end,
                                                 self.auto_navi_speed_decel_rate)
                    for dist, target in self.map_ramp_curves)
      prev[2] = min(max(approach_kph, min(targets)), at_fork)
    return prev[2]

  def _atc_confirmed_exit_taper(self, cs, x_turn_info, tbt_distance) -> bool:
    """cp carrot_serv.py:1614-1629: a confirmed approach to a confirmed exit
    taper allows the controller's response lead ahead of the TBT point."""
    if (cs is None or not getattr(cs, "canValid", False) or x_turn_info not in (3, 4) or
        not getattr(cs, "vehicleNaviCurveIsRamp", False) or not self._vehicle_navi_curve_enabled(cs) or
        int(getattr(cs, "vehicleNaviJunctionType", 0) or 0) != 1 or
        int(getattr(cs, "vehicleNaviJunctionSide", 0) or 0) != x_turn_info - 2):
      return False
    taper_dist = float(getattr(cs, "vehicleNaviJunctionDistance", -1e9))
    if not (0 <= tbt_distance - taper_dist <= ATC_EXIT_TAPER_TBT_MAX_GAP_M and
            0 <= taper_dist < float(getattr(cs, "vehicleNaviCurveDistance", 0.0) or 0.0)):
      return False
    lane = int(getattr(cs, "vehicleNaviCurrentLane", 0) or 0)
    count = int(getattr(cs, "vehicleNaviLaneCount", 0) or 0)
    exit_lane = int(getattr(cs, "vehicleNaviJunctionLane", 0) or 0)
    if not 1 <= lane <= count < 15:
      return False
    if x_turn_info == 3:
      return lane <= 2 and exit_lane == 1
    return exit_lane in (count, count + 1) and exit_lane - lane <= 1

  def _atc_keep_left_mainline(self, cs, x_turn_info, x_dist_to_turn, on_mainline) -> bool:
    """cp carrot_serv.py:1631-1651: freeway fork left while the navi reports the
    diverging road on the right, near this TBT point - the route stays on the
    mainline, so only a ramp would need the fork slowdown. Latched for this
    guidance so a later unknown junction side does not brake at the gore."""
    latch = self.atc_keep_mainline
    if latch is None or latch[0] != x_turn_info or x_dist_to_turn <= 0 or x_dist_to_turn > latch[1] + 50.0:
      latch = self.atc_keep_mainline = [x_turn_info, x_dist_to_turn, False]
    latch[1] = x_dist_to_turn
    if x_turn_info != 3 or not on_mainline or cs is None or not getattr(cs, "canValid", False):
      latch[2] = False
      return False
    jtype = int(getattr(cs, "vehicleNaviJunctionType", 0) or 0)
    jside = int(getattr(cs, "vehicleNaviJunctionSide", 0) or 0)
    if jtype == 1 and jside == 1:
      latch[2] = False  # the diverging road turned out to be on our side
    elif (not latch[2] and jtype == 1 and jside == 2 and not getattr(cs, "vehicleNaviCurveIsRamp", False) and
          0 <= x_dist_to_turn - float(getattr(cs, "vehicleNaviJunctionDistance", -1e9) or -1e9) <= ATC_EXIT_TAPER_TBT_MAX_GAP_M):
      latch[2] = True
    return latch[2]

  # ---- ATC (auto turn control) ------------------------------------------- #

  def update_auto_turn(self, v_ego_kph: float, sm, x_turn_info: int, x_dist_to_turn: float,
                       check_steer: bool = False, *, highway: bool = False,
                       controlled_access: bool | None = None) -> tuple[float, str, float, float]:
    """Decide the auto-turn action (type / target speed / decel distance).

    Upgraded to CarrotPilot semantics (cp carrot_serv.py:1653-1769): fork speed
    comes from the armed ramp curve when one exists (vehicle CAN 0x098 profile
    or the road-graph ramp JSON), otherwise an adaptive keep-ratio target that
    an off-ramp exit takes below the mainline limit. A freeway fork-left that
    stays on the mainline (keep-left latch) cancels the slowdown entirely, and
    a confirmed exit taper pulls the braking point forward by the controller's
    response time.

    Returns:
      (desired_speed_kmh, atc_type, atc_speed, atc_dist)
    """
    use_stock_settings = self._use_vehicle_navi_atc_settings()
    turn_speed = float(self.vehicle_navi_atc_turn_speed if use_stock_settings else self.auto_turn_control_speed_turn)
    turn_end = float(self.vehicle_navi_atc_turn_end if use_stock_settings else self.auto_turn_control_turn_end)
    road_speed = float(self.n_road_limit_speed)
    fork_speed = road_speed
    controlled_access = highway if controlled_access is None else (controlled_access or highway)
    highway_speed = (self.vehicle_navi_atc_highway_speed if use_stock_settings else 0)
    ramp_fork_speed = None
    if controlled_access and x_turn_info in (1, 2, 3, 4) and check_steer:
      approach, _ = self._atc_approach_speed(x_turn_info, x_dist_to_turn, v_ego_kph, True)
      ramp_fork_speed = self._atc_ramp_fork_speed(sm, x_turn_info, x_dist_to_turn, approach, highway=highway)
    if ramp_fork_speed is not None:
      turn_speed = fork_speed = ramp_fork_speed
    elif highway and highway_speed > 0:
      turn_speed = fork_speed = float(highway_speed)
    elif controlled_access and x_turn_info in (1, 2, 3, 4):
      approach, main_limit = self._atc_approach_speed(x_turn_info, x_dist_to_turn, v_ego_kph, check_steer)
      floor = max(ATC_ADAPTIVE_MIN_KPH, ATC_ADAPTIVE_MAIN_LIMIT_RATIO * main_limit)
      adaptive = max(floor, ATC_ADAPTIVE_KEEP_RATIO * approach)
      disp_type = self.vehicle_navi_tbt_display_type
      # Phone/navd guidance has no numeric display type; its off-ramp maneuvers
      # map to xTurnInfo 3/4 with nav_type "off ramp", so recognise them there.
      is_off_ramp_exit = (
        self.vehicle_navi_tbt_active
        and (disp_type in ATC_OFF_RAMP_DISPLAY_TYPES or
             (disp_type == 0x2C and x_turn_info in (2, 4)) or
             (disp_type == 0 and self.nav_type == "off ramp"))
      )
      turn_speed = fork_speed = adaptive if is_off_ramp_exit else max(road_speed, adaptive)
    elif x_turn_info in (1, 2) and self.vehicle_navi_tbt_active:
      configured = turn_speed
      if self.vehicle_navi_tbt_display_type in ATC_SLIGHT_TURN_DISPLAY_TYPES:
        turn_speed = max(turn_speed, min(road_speed, ATC_SLIGHT_TURN_MIN_KPH))
      if check_steer:
        approach, _ = self._atc_approach_speed(x_turn_info, x_dist_to_turn, v_ego_kph, True)
        angle = self._atc_city_turn_angle(x_turn_info, x_dist_to_turn)
        if angle is not None:
          turn_speed = max(turn_speed, atc_city_turn_speed(angle, configured, road_speed, approach))
    stop_speed = 1.0
    tg_speed = 0.0 if self.use_hi_pass else road_speed
    turn_dist_for_speed = turn_end * turn_speed / 3.6
    fork_dist_for_speed = turn_end * fork_speed / 3.6
    stop_dist_for_speed = 5.0

    if self.roadcate > 1:
      fork_dist_offset = float(self.auto_fork_dist_offset)
      start_fork_dist = _interp_table(self.n_road_limit_speed, (30, 50, 100), (160, 200, 350)) + fork_dist_offset
      do_fork_dist = fork_dist_for_speed + self.auto_do_fork_blinker_dist
      do_speed_decal_dist = fork_dist_for_speed + self.auto_do_fork_decal_dist
      auto_decel_rate = self.auto_fork_decal_rate
      decel_speed_min = float(self.auto_fork_speed_min)
      do_fork_nav_dist = float(self.auto_do_fork_nav_dist)
      fork_speed_keep_time = float(self.auto_keep_fork_speed)
    else:
      fork_dist_offset = float(self.auto_fork_dist_offset_h)
      start_fork_dist = _interp_table(self.n_road_limit_speed, (30, 50, 100), (160, 200, 350)) + fork_dist_offset
      do_fork_dist = fork_dist_for_speed + self.auto_do_fork_blinker_dist_h
      do_speed_decal_dist = fork_dist_for_speed + self.auto_do_fork_decal_dist_h
      auto_decel_rate = self.auto_fork_decal_rate_h
      decel_speed_min = float(self.auto_fork_speed_min_h)
      do_fork_nav_dist = float(self.auto_do_fork_nav_dist_h)
      fork_speed_keep_time = float(self.auto_keep_fork_speed_h)

    if do_fork_nav_dist > 0:
      do_fork_dist = max(do_fork_dist, do_fork_nav_dist)

    max_dist = float(self.x_dist_to_turn) * 0.8
    if do_fork_dist > max_dist:
      do_fork_dist = max_dist
    # NOTE: start_fork_dist is deliberately NOT capped here (cp semantics).
    # A previous cap at 0.8 * x_dist_to_turn made x_dist_to_turn always exceed
    # the start distance, so fork types never left their " prepare" suffix -
    # which DesireHelper never matches, silently killing the fork auto-blinker
    # and the exit-side lane constraint for the whole maneuver.

    start_turn_dist = _interp_table(7.5, (5, 10), (43, 60)) + self.auto_turn_dist_offset
    turn_info_mapping: dict[int, dict[str, object]] = {
      1: {"type": "turn left", "speed": turn_speed, "dist": turn_dist_for_speed, "start": start_fork_dist},
      2: {"type": "turn right", "speed": turn_speed, "dist": turn_dist_for_speed, "start": start_fork_dist},
      5: {"type": "straight", "speed": turn_speed, "dist": turn_dist_for_speed, "start": start_turn_dist},
      3: {"type": "fork left", "speed": fork_speed, "dist": do_fork_dist, "start": start_fork_dist},
      4: {"type": "fork right", "speed": fork_speed, "dist": do_fork_dist, "start": start_fork_dist},
      6: {"type": "straight", "speed": fork_speed, "dist": fork_dist_for_speed, "start": start_fork_dist},
      7: {"type": "straight", "speed": stop_speed, "dist": stop_dist_for_speed, "start": 1000.0},
      8: {"type": "straight", "speed": stop_speed, "dist": stop_dist_for_speed, "start": 1000.0},
    }
    default_mapping = {"type": "none", "speed": 0.0, "dist": 0.0, "start": 1000.0}
    mapping = turn_info_mapping.get(x_turn_info, default_mapping)

    atc_type = str(mapping["type"])
    atc_speed = float(mapping["speed"])
    atc_dist = float(mapping["dist"])
    atc_start_dist = float(mapping["start"])
    atc_type_org = atc_type

    if x_dist_to_turn > atc_start_dist:
      atc_type += " prepare"
      if check_steer:
        self.atc_activate_count = min(0, self.atc_activate_count - 1)
    else:
      if check_steer:
        self.atc_activate_count = max(0, self.atc_activate_count + 1)

      if atc_type in ("turn left", "turn right") and x_dist_to_turn > start_turn_dist:
        atc_type = "atc left" if "left" in atc_type else "atc right"
      elif atc_type in ("fork left", "fork right"):
        if fork_dist_offset > 0 and x_dist_to_turn > do_fork_dist:
          atc_type = "atc left" if "left" in atc_type else "atc right"
        elif do_fork_nav_dist > 0 and x_dist_to_turn <= do_fork_nav_dist:
          atc_type += " now"
        if x_dist_to_turn < do_speed_decal_dist:
          if auto_decel_rate > 0:
            if atc_speed > decel_speed_min:
              atc_speed = max(decel_speed_min, atc_speed * auto_decel_rate)
          if check_steer:
            self.atc_speed_decal = atc_speed
            self.fork_speed_keep_time = int(fork_speed_keep_time / DT_MDL)

    if check_steer:
      if atc_type_org in ("fork left", "fork right") and self.atc_speed_decal > 0:
        self.fork_speed_keep_time = min(-1, self.fork_speed_keep_time - 1)
        if self.fork_speed_keep_time > 0:
          atc_speed = min(atc_speed, self.atc_speed_decal)
        if self.fork_speed_keep_time == 0:
          self.atc_speed_decal = 0.0
      else:
        self.fork_speed_keep_time = -1
        self.atc_speed_decal = 0.0

    if self.auto_turn_map_change > 0 and check_steer:
      if self.atc_activate_count == 2:
        self._raw["carrotCmdIndex"] = _safe_int(self._raw.get("carrotCmdIndex"), 0) + 100
        self._raw["carrotCmd"] = "DISPLAY"
        self._raw["carrotArg"] = "MAP"
      elif self.atc_activate_count == -50:
        self._raw["carrotCmdIndex"] = _safe_int(self._raw.get("carrotCmdIndex"), 0) + 100
        self._raw["carrotCmd"] = "DISPLAY"
        self._raw["carrotArg"] = "ROAD"

    if check_steer:
      if 0 <= x_dist_to_turn < atc_start_dist and atc_type in ("fork left", "fork right"):
        if not self.atc_paused:
          try:
            steering_pressed = sm["carState"].steeringPressed
            steering_torque = sm["carState"].steeringTorque
            if steering_pressed and steering_torque < 0 and atc_type in ("fork left", "atc left"):
              self.atc_paused = True
            elif steering_pressed and steering_torque > 0 and atc_type in ("fork right", "atc right"):
              self.atc_paused = True
          except (KeyError, AttributeError):
            pass
      else:
        self.atc_paused = False

      if self.atc_paused:
        atc_type += " canceled"

    atc_desired = 250.0
    keep_mainline = check_steer and self._atc_keep_left_mainline(
      sm["carState"] if sm is not None and getattr(sm, "alive", None) and sm.alive.get("carState", False) else None,
      x_turn_info, x_dist_to_turn, highway)
    if atc_speed > 0 and x_dist_to_turn > 0 and not keep_mainline:
      decel = self.auto_navi_speed_decel_rate
      safe_sec = 2.0
      approach_dist = x_dist_to_turn - atc_dist
      if (check_steer and ramp_fork_speed is not None and sm is not None and
          getattr(sm, "alive", None) and sm.alive.get("carState", False) and
          self._atc_confirmed_exit_taper(sm["carState"], x_turn_info, x_dist_to_turn)):
        # The TBT point is after the exit lane opens. Allow for the speed
        # controller's response time on the confirmed approach to the taper.
        approach_dist -= max(0.0, v_ego_kph / 3.6) * RAMP_TAPER_LEAD_SEC
      atc_desired = min(atc_desired, self.calculate_current_speed(approach_dist, atc_speed, safe_sec, decel))

    return atc_desired, atc_type, atc_speed, atc_dist

  # ---- main per-packet navigation update ---------------------------------- #

  def _external_navigation_connected(self) -> bool:
    """True while a phone/app navigation source is actually feeding us.

    Intent from cp carrot_serv.py:367-369 ("connection freshness, not the presence of
    a camera/bump or active guidance"), expressed with the signals sp already has:
    a recent 7706/7714 packet, a live KISA feed, or carrot reporting itself active.
    cp's own signals (carrot_navi_active / active_count) do not exist in this fork.
    """
    now = time.monotonic()
    packet_fresh = self._last_packet_mono > 0.0 and (now - self._last_packet_mono) <= 3.0
    return bool(packet_fresh or self.active_kisa_count > 0 or self.active_carrot > 0)

  def _external_route_connected(self) -> bool:
    """True while an external app OWNS the route / turn-by-turn guidance.

    Ported from cp carrot_serv.py:516-518 (``_external_route_connected``): a live
    carrot TBT session or an active guidance count, but NOT the speed-only KISA
    feed. KISA (Waze-style) supplies speed/hazard data without route geometry,
    so it must not suppress navd's stock route. Deliberately separate from
    _external_navigation_connected(), which includes active_kisa_count.

    SP signals: a fresh 7706/7714 packet (the phone route stream) or carrot
    reporting itself active. active_kisa_count is intentionally excluded.
    """
    now = time.monotonic()
    packet_fresh = self._last_packet_mono > 0.0 and (now - self._last_packet_mono) <= 3.0
    return bool(packet_fresh or self.active_carrot > 0)

  def update_navigation_source(self) -> None:
    """Refresh external_navigation_active; clear hold state on a transition.

    cp carrot_serv.py:371-380. Clearing on the edge matters: a stale hold event must
    not survive a disconnect and keep a limit alive with no source behind it.
    """
    external_active = self._external_navigation_connected()
    if external_active != self.external_navigation_active:
      self.external_navigation_active = external_active
      self.rear_camera_events = []
      self.left_spd_sec = 100
      self.left_tbt_sec = 100

  def _update_section_state(self, now: float, delta_dist: float) -> None:
    """Refresh the section (point-to-point average) cap for this tick.

    Called once per update_navi tick with the monotonic clock and the distance
    travelled this frame. Uses SectionAverage (ported from cp speedcam) on top
    of our wheel-integrated total_distance, so no vehicle CAN cooperation is
    required. The cap never lowers what the plain section limit permits:
    inside a section it is max(limit * safety factor, bank allowance); outside
    it is 0 and the consumer falls back to the road/point sources.
    """
    self.section_average.update(self.vehicle_navi_section_avg_control and self.x_section_active,
                                float(self.x_section_limit_kph), now, self.total_distance)
    self.x_section_allowance_kph = self.section_average.allowance_kph(
      now, self.total_distance, self.vehicle_navi_section_avg_margin)
    if self.section_average.active:
      self.x_section_cap_kph = max(
        self.x_section_limit_kph * self.auto_navi_speed_safety_factor, self.x_section_allowance_kph)
    else:
      self.x_section_cap_kph = 0.0

  def rear_camera_speed(self, cs: Any | None, delta_dist: float) -> tuple[float, float]:
    """TMAP EDC SDI 75/76: rear speed / rear signal-and-speed camera hold.

    Ported from CarrotPilot's carrot_serv.py:384-409. The app drops the SDI event
    exactly when the camera passes, so without a hold the limit disappears while the
    car is still approaching it and the controller would speed back up - a false
    acceleration. This keeps the event alive until the wheel distance reaches the
    camera plus ``AutoNaviRearCameraHoldDistance``.

    Returns (speed_kph, remaining_m); (250.0, 0.0) means "no hold active".
    """
    hold_distance = self.auto_navi_rear_camera_hold_distance
    if (cs is None or delta_dist < 0 or not self.external_navigation_active or
        self.auto_navi_speed_ctrl_mode <= 0 or hold_distance <= 0 or self.carrot_navi_off_route):
      self.rear_camera_events = []
      return 250.0, 0.0

    # Drop events whose hold window has already passed.
    self.rear_camera_events = [event for event in self.rear_camera_events
                               if event["target"] + hold_distance > self.total_distance]

    if (self.active_carrot > 1 and self.x_spd_type in (75, 76) and
        0 < self.x_spd_dist <= 50 and self.x_spd_limit > 0):
      target = self.total_distance + self.x_spd_dist
      matching = next((event for event in self.rear_camera_events
                       if abs(event["target"] - target) <= 40), None)
      if matching is None:
        self.rear_camera_events.append({"target": target, "speed": self.x_spd_limit})
      else:
        # Repeated zero/near-zero reports must not move the hold endpoint.
        matching["speed"] = min(matching["speed"], self.x_spd_limit)

    if not self.rear_camera_events:
      return 250.0, 0.0
    event = min(self.rear_camera_events, key=lambda e: e["speed"])
    return float(event["speed"]), max(0.0, event["target"] + hold_distance - self.total_distance)

  def update_nav_instruction(self, sm) -> None:
    """Fill this object's navigation state from the STOCK navInstruction service.

    Ported from CarrotPilot's carrot_serv.py:1265-1283. This is the fallback that
    makes carrot's navigation usable with no phone app connected: the phone's 7706 /
    7714 streams overwrite xDistToTurn / szTBTMainText / xTurnInfo when they arrive,
    but with nothing connected these fields had no source at all in sp.

    The one that matters most is nRoadLimitSpeed - it is the only route by which the
    stock navd speed limit reaches carrot, and therefore SLA. sp used to have no
    equivalent: it only copied stock fields into navInstructionCarrotSP, a service
    that has no consumer (see the note where that message is built), so carrot_serv's
    own state stayed empty.

    Every field is guarded: a malformed or absent navInstruction must leave the
    previous state alone rather than raise inside tick().
    """
    try:
      if not (sm.alive["navInstruction"] and sm.valid["navInstruction"]):
        return
      msg_nav = sm["navInstruction"]

      # Remaining distance/time are carried in _raw, matching how the 7706 packet
      # path feeds them (derive() reads nGoPosDist / nGoPosTime from there).
      self._raw["nGoPosDist"] = int(msg_nav.distanceRemaining)
      self._raw["nGoPosTime"] = int(msg_nav.timeRemaining)

      # Turn distance and instruction text also live in _raw, so the phone packet
      # legitimately overwrites them when it arrives later in update_navi().
      self._raw["nTBTDist"] = int(msg_nav.maneuverDistance)
      self._raw["szTBTMainText"] = str(msg_nav.maneuverPrimaryText)

      # The road limit is the important one: this is the only path by which the
      # stock navd limit reaches carrot, and from there SLA. Guarded on
      # active_kisa_count because KISA is a higher-priority in-vehicle source.
      if self.active_kisa_count <= 0 and msg_nav.speedLimit > 0:
        # 3.6 is the conversion used elsewhere in this module; importing CV would add a
        # dependency the carrot tests do not stub.
        self.n_road_limit_speed = max(30, int(round(msg_nav.speedLimit * 3.6)))

      # Reverse-lookup the turn code from (type, modifier), same as cp.
      for value in NAV_TYPE_MAPPING.values():
        if value[0] == msg_nav.maneuverType and value[1] == msg_nav.maneuverModifier:
          self._raw["xTurnInfo"] = value[2]
          break
    except Exception as e:
      # Never let a navInstruction problem abort tick(); this runs every frame.
      cloudlog.warning(f"carrot_serv: failed to read stock navInstruction: {e}")

  def update_navi(self, remote_ip: str, sm, pm, vturn_speed: float,
                  coords: list, distances: list, route_speed: float,
                  vturn_dist: float = 0.0) -> None:
    """Full navigation update (reference-carrot semantics, no publish).

    ``pm`` is accepted for API compatibility; the caller owns publishing.
    ``vturn_dist`` is the model distance the vision curve envelope was sized for;
    it rides along with ``vturn_speed`` so SmartCruiseControlMap can place the
    curve constraint instead of borrowing the phone's maneuver distance.
    """
    self.update_params()

    # Publish-side state for the map-deceleration sources. `route_speed` arrives as an
    # argument; `v_turn_speed` is already computed in derive(). Record them in m/s so
    # carrot_man can publish them for SmartCruiseControlMap.
    self.route_speed = float(route_speed) if route_speed and route_speed > 0.0 else 0.0
    self.route_speed_dist = float(self.x_dist_to_turn) if self.route_speed > 0.0 else 0.0

    # The vision curve envelope's own distance, carried alongside its speed. Pairing
    # it with xDistToTurn (the phone's turn-by-turn maneuver distance) instead meant a
    # purely visual curve decel was dropped whenever no maneuver was queued, because
    # SCC-M skips any candidate whose distance is not positive.
    self.v_turn_speed_dist = float(vturn_dist) if vturn_dist and vturn_dist > 0.0 else 0.0

    # Distance-travelled clock for the rear-camera hold. upstream removed the
    # selfdriveState.distanceTraveled field, so integrate it from vEgo*DT below
    # (the same source selfdrived uses); delta_dist is computed once vEgo is known.
    self.update_device_gps(sm)
    self.update_navigation_source()

    # Stock navd fallback first, so a phone-app packet later in this method still
    # wins (the phone streams are the authoritative source when connected).
    if self.active_carrot <= 1 or self.active_kisa_count > 0:
      self.update_nav_instruction(sm)
    cs = sm["carState"] if sm.alive["carState"] else None
    if cs is not None:
      v_ego = cs.vEgo
      v_ego_kph = v_ego * 3.6
    else:
      v_ego = 0.0
      v_ego_kph = 0.0

    # Re-derive TBT/SDI from the cached packet, then apply time-based decay.
    self.derive(v_ego_kph)
    road_speed_limit_changed = self.n_road_limit_speed != getattr(self, "_n_road_limit_speed_last", 0)
    self._n_road_limit_speed_last = self.n_road_limit_speed
    delta_dist = v_ego * DT_MDL
    self.total_distance += max(delta_dist, 0.0)
    self.x_spd_dist = max(self.x_spd_dist - int(delta_dist), -1000)
    self.x_dist_to_turn = int(self.x_dist_to_turn - delta_dist)
    self.x_dist_to_turn_next = int(self.x_dist_to_turn_next - delta_dist)
    self.active_kisa_count = max(self.active_kisa_count - 1, 0)

    # Section (point-to-point average) cap. SectionAverage tracks the bank with
    # our own wheel-speed distance integration, so it works with any SDI source
    # and needs no vehicle CAN cooperation. The cap NEVER lowers what the plain
    # section limit already permits: inside the section it is
    # max(limit * safety factor, time-bank allowance); outside it is 0.
    self._update_section_state(time.monotonic(), delta_dist)

    if self.x_spd_type < 0 or (self.x_spd_type not in (100, 101) and self.x_spd_dist <= 0) or \
       (self.x_spd_type in (100, 101) and self.x_spd_dist < -250):
      self.x_spd_type = -1
      self.x_spd_dist = self.x_spd_limit = 0
    if self.x_turn_info < 0 or self.x_dist_to_turn < -50:
      if self.x_dist_to_turn > 0:
        self.x_dist_to_turn = 0
      self.x_turn_info = -1
      self.x_dist_to_turn_next = 0
      self.x_turn_info_next = -1

    # ATC decision. In this fork TBT is armed from the active route source
    # (phone/navd); the stock vehicle CAN TBT signal does not exist yet, so
    # "vehicle navi TBT active" means a lateral maneuver is armed. The map
    # ramp curve tracker must see this state before update_auto_turn runs.
    self.vehicle_navi_tbt_active = self.x_turn_info in (1, 2, 3, 4)
    # cp carrot_serv.py:2092-2100: controlled-access roads slow ATC targets.
    # roadcate <= 1 is the highway branch of the fork-distance split above;
    # unknown road class (0, Amap 17.05 has no lane_current) + a full left/right
    # turn keeps the urban turn target (see atc_highway_for).
    atc_highway = atc_highway_for(self.roadcate, self.nav_modifier)
    atc_controlled_access = atc_highway
    atc_desired, self.atc_type, atc_speed, atc_dist = self.update_auto_turn(
      v_ego_kph, sm, self.x_turn_info, float(self.x_dist_to_turn), True,
      highway=atc_highway, controlled_access=atc_controlled_access)
    atc_desired_next, _, _, _ = self.update_auto_turn(
      v_ego_kph, sm, self.x_turn_info_next, float(self.x_dist_to_turn_next), False,
      highway=atc_highway, controlled_access=atc_controlled_access)
    atc_mode = self.vehicle_navi_atc_mode if self._use_vehicle_navi_atc_settings() else self.auto_turn_control
    if atc_mode not in (2, 3):
      atc_desired = atc_desired_next = 250.0
    if atc_mode not in (1, 2):
      self.atc_type = "none"

    # Publish the ATC speed target for the resolver. `atc_desired` is already a
    # deceleration-aware "speed permitted right now for the turn ahead" (see
    # update_auto_turn), which is the same shape as the SDI camera limit the resolver
    # already folds into `map`. 250.0 is the "no limit" sentinel and is filtered below.
    # auto_turn_control 0 disables ATC entirely, so nothing is published then.
    if self.auto_turn_control > 0 and 0.0 < atc_desired < 250.0:
      self.atc_desired_speed = float(atc_desired)
      self.atc_desired_dist = float(max(0.0, self.x_dist_to_turn))
    else:
      self.atc_desired_speed = 0.0
      self.atc_desired_dist = 0.0

    # Speed-source synthesis (turn / SDI / road / curve).
    sdi_speed = 250.0
    if (self.x_spd_dist > 0 or self.x_spd_type in (100, 101)) and self.active_carrot > 0:
      safe_sec = self.auto_navi_speed_bump_time if self.x_spd_type == 22 else self.auto_navi_speed_ctrl_end
      sdi_speed = min(sdi_speed, self.calculate_current_speed(self.x_spd_dist, self.x_spd_limit,
                                                              safe_sec, self.auto_navi_speed_decel_rate))
    limit_speed = 200.0
    if self.auto_road_speed_limit_offset >= 0 and self.active_carrot >= 2:
      if self.n_road_limit_speed >= 30:
        limit_speed = self.n_road_limit_speed + self.auto_road_speed_limit_offset
      elif self.n_road_limit_speed > 0:
        limit_speed = 30.0
      # P0 dual-source arbitration cap: effectiveRoadLimitKph can only LOWER the
      # road channel (min, never raise). Gated on CarrotMapDecelEnabled inside
      # the helper; the existing 7714 > 7706 > stock source priority already
      # shaped n_road_limit_speed above and is left untouched.
      fusion_road_limit_kph = self._fusion_road_limit_cap_kph(sm)
      if fusion_road_limit_kph > 0.0:
        limit_speed = min(limit_speed, fusion_road_limit_kph)

    # Vehicle CAN speed sources (speed camera / school zone / speed bump / section speed).
    vehicle_camera_speed = 250.0
    vehicle_bump_speed = 250.0
    vehicle_school_speed = 250.0
    vehicle_section_speed = 250.0
    vehicle_speed_camera_active = cs is not None and self._vehicle_speed_camera_enabled(cs)
    vehicle_bump_active = cs is not None and self._vehicle_speed_bump_enabled(cs)
    if cs is not None:
      speed_bump_distance = float(getattr(cs, "speedBumpDistance", 0.0) or 0.0)
      car_speed_limit = float(getattr(cs, "speedLimit", 0.0) or 0.0)

      if vehicle_speed_camera_active:
        vehicle_camera_speed = self.calculate_current_speed(
          self._vehicle_speed_camera_distance(cs),
          car_speed_limit * self.auto_navi_speed_safety_factor,
          self.auto_navi_speed_ctrl_end,
          self.auto_navi_speed_decel_rate,
        )
      if vehicle_bump_active:
        vehicle_bump_speed = self.calculate_current_speed(
          speed_bump_distance, self.auto_navi_speed_bump_speed,
          self.auto_navi_speed_bump_time, self.auto_navi_speed_decel_rate,
        )
        self.active_carrot = 5

      vehicle_school_speed = self._vehicle_school_zone_speed(cs)
      if vehicle_school_speed < 250.0:
        self.active_carrot = 6
      if self._vehicle_section_zone_enabled(cs):
        vehicle_section_speed = float(getattr(cs, "vehicleNaviSpeed", 0.0) or 0.0) * self.auto_navi_speed_safety_factor
        self.active_carrot = 4

      # NOTE: this used to mirror the car's own CAN limit into n_road_limit_speed when
      # the phone sent none:
      #
      #     if car_speed_limit > 0.0 and self.n_road_limit_speed <= 0:
      #       self.n_road_limit_speed = int(car_speed_limit * 3.6 + 0.5)
      #
      # That was removed because it put a `car`-source value into what the
      # SpeedLimitResolver merges as the `map` source. The resolver already reads the
      # car's limit independently (carStateSP.speedLimit -> _get_from_car_state), so the
      # mirror duplicated one value under two source labels. With SpeedLimitPolicy set to
      # combined (which takes the minimum of map and car) that made the car limit compete
      # with itself and quietly overrode the map priority, so a stricter map limit could
      # not win on its own merits. nRoadLimitSpeed now carries map-side data only:
      # the phone's road limit, SDI, or the stock navd fallback.

    # Legacy phone SDI is suppressed when the vehicle CAN already reports the same hazard.
    legacy_sdi_active = (self.x_spd_limit > 0 and (self.x_spd_dist > 0 or self.x_spd_type in (100, 101)) and
                         self.active_carrot > 0 and
                         (self.x_spd_type != 22 or self._speed_bump_control_active(self.x_spd_dist)) and
                         not self._legacy_sdi_suppressed(self.x_spd_type, vehicle_speed_camera_active, vehicle_bump_active))
    if legacy_sdi_active:
      safe_sec = self.auto_navi_speed_bump_time if self.x_spd_type == 22 else self.auto_navi_speed_ctrl_end
      sdi_speed = min(sdi_speed, self.calculate_current_speed(self.x_spd_dist, self.x_spd_limit, safe_sec,
                                                              self.auto_navi_speed_decel_rate))
      self.active_carrot = 5 if self.x_spd_type == 22 else 3
      if self.x_spd_type == 4 or (self.x_spd_type in (100, 101) and self.x_spd_dist <= 0):
        sdi_speed = self.x_spd_limit
        self.active_carrot = 4

    # Rear speed-camera hold (TMAP EDC SDI 75/76). The app drops the SDI event at the
    # camera, so without this the limit vanishes mid-approach and the controller
    # speeds back up while still at the camera. Ported from cp carrot_serv.py:1461-1467:
    # fold it into sdi_speed (never raise it) and take over the source label.
    rear_camera_speed, rear_camera_remaining = self.rear_camera_speed(cs, delta_dist)
    rear_camera_holding = rear_camera_speed < 250 and rear_camera_speed <= sdi_speed
    sdi_speed = min(sdi_speed, rear_camera_speed)
    if rear_camera_holding:
      self.active_carrot = 3
    sdi_source = ("cam" if rear_camera_holding else "bump" if self.x_spd_type == 22 else
                  "section" if self.x_spd_type == 4 else
                  "police" if self.x_spd_type == 100 else
                  "waze" if self.x_spd_type == 101 else "cam")

    # Vehicle-navigation curve speed + road-graph ramp curves (cp carrot_serv.py:
    # 2072-2086). The ramp JSON producer (stage 2b) may not exist yet: both
    # paths are guarded and stay inert (250.0 = "no limit") without their data.
    self._update_map_ramp_curves(cs, v_ego)
    vehicle_curve_speed = 250.0
    vehicle_curve_is_ramp = False
    if cs is not None:
      vehicle_curve_speed = self._vehicle_navi_curve_speed(cs)
      vehicle_curve_is_ramp = bool(getattr(cs, "vehicleNaviCurveIsRamp", False))
      map_ramp_speed = self._map_ramp_curve_speed()
      if map_ramp_speed < vehicle_curve_speed:
        vehicle_curve_speed, vehicle_curve_is_ramp = map_ramp_speed, True
      # NOTE: cp raises active_carrot to 6 here, but in this fork
      # active_carrot > 0 also marks the PHONE stream as connected
      # (_external_navigation_connected), and vehicle-navigation curve data
      # must not count as an external navigation source - that would disable
      # the curve path itself on the next tick.
    self.vehicle_navi_curve_display_speed = self._vehicle_navi_curve_display_speed(cs) if cs is not None else 0.0
    self.vehicle_navi_curve_is_ramp = bool(vehicle_curve_is_ramp and self.vehicle_navi_curve_display_speed > 0.0)
    # Junction display state for CarrotManSP (fork/merge guidance, HUD + lateral).
    jtype, jside, jdist = self._vehicle_navi_junction_display(cs)
    self.vehicle_navi_junction_type = jtype
    self.vehicle_navi_junction_side = jside
    self.vehicle_navi_junction_distance = jdist

    speed_n_sources = [
      (atc_desired, "atc"),
      (atc_desired_next, "atc2"),
      (sdi_speed, sdi_source),
      (vehicle_camera_speed, "hda"),
      (vehicle_bump_speed, "hda_bump"),
      (vehicle_school_speed, "school"),
      (vehicle_section_speed, "hda_section"),
      (vehicle_curve_speed, "hda_ramp" if vehicle_curve_is_ramp else "hda_curve"),
      (limit_speed, "road"),
    ]
    if self.turn_speed_control_mode in (1, 2):
      speed_n_sources.append((max(abs(vturn_speed), self.auto_curve_speed_lower_limit), "vturn"))

    if self.turn_speed_control_mode == 2 and -500 < self.x_dist_to_turn < 500:
      speed_n_sources.append((max(route_speed * self.map_turn_speed_factor,
                                  self.auto_curve_speed_lower_limit), "route"))
    elif self.turn_speed_control_mode in (3, 4):
      # Parity with CarrotPilot: mode 4 is an internal/legacy alias for "route always"
      # (same branch as 3); the exposed range stays 0-3, but a stale value 4 still decelerates.
      speed_n_sources.append((max(route_speed * self.map_turn_speed_factor,
                                  self.auto_curve_speed_lower_limit), "route"))

    desired_speed, source = min(speed_n_sources, key=lambda x: x[0])

    if cs is not None:
      desired_speed, source = self._apply_speed_source_gas_floor(
        cs, desired_speed, source, v_ego_kph, road_speed_limit_changed,
      )

    self.desired_speed = int(desired_speed)
    self.desired_source = source

    # Countdowns.
    left_spd_sec = 100
    left_tbt_sec = 100
    speed_countdown_rearmed = False
    turn_countdown_rearmed = False
    if self.auto_navi_count_down_mode > 0:
      speed_countdown_distance = self._speed_countdown_distance(cs)
      left_spd_sec, self.speed_countdown_distance_last, speed_countdown_rearmed = self._countdown_channel(
        speed_countdown_distance, self.speed_countdown_distance_last, self.left_spd_sec, v_ego,
      )
      left_tbt_sec, self.turn_countdown_distance_last, turn_countdown_rearmed = self._countdown_channel(
        self.x_dist_to_turn, self.turn_countdown_distance_last, self.left_tbt_sec, v_ego,
      )
    else:
      self.speed_countdown_distance_last = 0.0
      self.turn_countdown_distance_last = 0.0

    self.left_spd_sec = left_spd_sec
    self.left_tbt_sec = left_tbt_sec

    left_sec = 100 if speed_countdown_rearmed or turn_countdown_rearmed else min(left_spd_sec, left_tbt_sec)
    self._update_countdown_alert(left_sec, source, v_ego_kph)

    # Traffic light state machine.
    self._update_cmd()
    if self.map_traffic_state > 0 and time.time() - self.map_traffic_time < 5.0:  # noqa: TID251
      self._traffic_state = self.map_traffic_state

    # Store navi path for the publisher.
    if coords and distances:
      self.navi_paths = ";".join(
        f"{x:.2f},{y:.2f},{d:.2f}" for (x, y), d in zip(coords, distances, strict=False)
      )
    else:
      self.navi_paths = ""

  # ---- Kisa (crowdsourced nav data) -------------------------------------- #

  def update_kisa(self, data: dict) -> None:
    """Apply Kisa (waze-like) crowdsourced data from the phone app.

    Accepts both JSON objects and the legacy ``key:value/key:value``
    string produced by older Kisa transmitters.
    """
    self.active_kisa_count = 100
    # KISA carries the same road-limit / road-name fields as the navi block, so
    # it refreshes the same trust window (cp keeps a separate 100-tick KISA
    # counter; sharing the window is close enough and keeps expiry uniform).
    self._last_navi_block_mono = time.monotonic()
    self._navi_expired = False
    if "kisawazecurrentspd" in data:
      pass
    if "kisawazeroadspdlimit" in data:
      road_limit_speed = _safe_int(data["kisawazeroadspdlimit"], 0)
      if road_limit_speed > 0:
        if not self.is_metric:
          road_limit_speed = int(road_limit_speed * 1.609344)
        self.n_road_limit_speed = road_limit_speed
        self._raw["nRoadLimitSpeed"] = road_limit_speed
    if "kisawazealert" in data or "kisawazeendalert" in data:
      pass
    if "kisawazeroadname" in data:
      self._raw["szPosRoadName"] = _safe_str(data["kisawazeroadname"], "")

    report_id = data.get("kisawazereportid")
    alert_dist = data.get("kisawazealertdist")
    if report_id is not None and alert_dist is not None:
      import re
      match = re.search(r"(\d+)", str(alert_dist).lower())
      distance = int(match.group(1)) if match else 0
      if not self.is_metric:
        distance = int(distance * 0.3048)
      x_spd_type = -1
      if "camera" in str(report_id):
        x_spd_type = 101
      elif "police" in str(report_id):
        x_spd_type = 100
      if x_spd_type >= 0:
        self.x_spd_type = x_spd_type
        self.x_spd_limit = int((self.n_road_limit_speed + 5) * self.auto_navi_speed_safety_factor) if self.n_road_limit_speed > 0 else 0
        self.x_spd_dist = distance
        self.active_carrot = 2

  def _interp_turn_speed(self, x_turn_info: int, distance_m: float) -> int:
    """Pick a safe curve speed for a turn of the given xTurnInfo class."""
    # Conservative table: tighter for sharper maneuvers, looser as we approach.
    table = {
      1: [(200.0, 55.0), (100.0, 40.0), (50.0, 25.0), (0.0, 15.0)],  # left turn
      2: [(200.0, 55.0), (100.0, 40.0), (50.0, 25.0), (0.0, 15.0)],  # right turn
      3: [(200.0, 70.0), (100.0, 55.0), (50.0, 40.0), (0.0, 30.0)],  # left lane change
      4: [(200.0, 70.0), (100.0, 55.0), (50.0, 40.0), (0.0, 30.0)],  # right lane change
      5: [(300.0, 40.0), (150.0, 30.0), (75.0, 20.0), (0.0, 12.0)],   # rotary
      6: [(200.0, 60.0), (100.0, 45.0), (50.0, 30.0), (0.0, 20.0)],   # tg
      7: [(100.0, 30.0), (0.0, 20.0)],                              # uturn
      8: [(100.0, 80.0), (0.0, 80.0)],                              # arrive/straight
    }
    speeds = table.get(x_turn_info, [])
    for d, s in speeds:
      if distance_m <= d:
        return int(s)
    return 0

def _interp_table(x: float, bp: tuple[float, ...], vals: tuple[float, ...]) -> float:
  """Plain 1-D table lookup. ``bp`` must be sorted ascending."""
  if not bp or not vals:
    return 0.0
  if x <= bp[0]:
    return float(vals[0])
  if x >= bp[-1]:
    return float(vals[-1])
  for i in range(len(bp) - 1):
    if bp[i] <= x <= bp[i + 1]:
      span = bp[i + 1] - bp[i]
      if span <= 0:
        return float(vals[i])
      ratio = (x - bp[i]) / span
      return float(vals[i] + ratio * (vals[i + 1] - vals[i]))
  return float(vals[-1])
