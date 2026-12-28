#!/usr/bin/env python3
from __future__ import annotations

import math
import threading
import time
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
  from openpilot.sunnypilot.carrot.carrot_navi import CarrotNaviReceiver


# sunnypilot publishes the 7714 v2 link under SP-namespaced cereal services so
# it cannot collide with the upstream `carrotNavi` / `carrotNaviMedia` names.
SCHEMA_VERSION = 1
PUBLISH_HEARTBEAT_SECONDS = 0.5
PUBLISH_COALESCE_SECONDS = 0.05
MEDIA_REQUEST_POLL_SECONDS = 0.25
MAX_AHEAD_LANES = 8
MAX_LANE_VALUES = 16
MAX_ROUTE_POINTS = 256
MAX_ROAD_LIMIT_KPH = 200
ROAD_LIMIT_STEP_KPH = 10
WEB_BOOTSTRAP_KIND = "web_render"
WEB_BOOTSTRAP_IMAGE_KIND = "web_image"

SERVICE_NAVI = "carrotNaviSP"
SERVICE_MEDIA = "carrotNaviMediaSP"

# Turn-type namespaces are NOT interchangeable.
# ``NAV_TYPE_MAPPING`` in carrot_serv.py is the Korean TMAP code table; the
# Amap bridge (``1.0.0-amapnavibridge``) forwards ``curManeuverID`` from
# ``com.amap.api.navi.enums.IconType`` verbatim. They collide: Amap 16 is
# ARRIVED_TUNNEL while TMAP 16 is ("turn", "sharp left", 1), which produced
# phantom left turns / emergency braking inside the Fengyishan tunnel on road
# (route 00000004--ce138826f9, 1032 frames).
# Normalise Amap codes at the 7714 ingress into the TMAP namespace before any
# control consumer sees them. Only codes whose meaning was confirmed against a
# recorded drive (every one of them observed on route 00000004--ce138826f9, plus
# the official IconType enum) are mapped; everything else fails closed to -1
# (xTurnInfo<=0: zero lateral desire, zero turn-table deceleration).
TURN_SCHEME_TMAP = "tmap"
TURN_SCHEME_AMAP_ICON = "amap_icon"
# Amap IconType -> TMAP code (see carrot_serv.NAV_TYPE_MAPPING):
#   2  LEFT        左转   -> 12   ("turn", "left", 1)
#   3  RIGHT       右转   -> 13   ("turn", "right", 2)
#   4  LEFT_FRONT  左前方 -> 1000 ("turn", "slight left", 1)
#   5  RIGHT_FRONT 右前方 -> 1001 ("turn", "slight right", 2)
#   4/5 are what the bridge emits for interchanges / off-ramps (泥岗红岭立交桥,
#   深南新洲立交桥, 龙景立交); they drive the same controlled-access adaptive
#   ramp slowdown and arming window as TMAP slight left/right.
# Deliberately NOT mapped (fail-closed):
#   6/7  LEFT_BACK / RIGHT_BACK  fork semantics unverified on road
#   8    LEFT_TURN_AROUND        TMAP 14 -> xTurnInfo 7 (1 km/h stop target)
#   9    STRAIGHT                直行: no maneuver; TMAP has only 201 (stop)
#   10/13/14/15/16 arrivals      (16 was the phantom-left-turn collision)
#   11/12 roundabout enter/exit  not observed on road yet
#   20   SPECIAL_CONTINUE        straight continuation
#   65/66 MERGE_LEFT/RIGHT       汇入主路 hints, not turns (65 -> 3 would blink
#                                left and arm a left lane change)
AMAP_ICON_TO_TMAP: dict[int, int] = {
  2: 12,
  3: 13,
  4: 1000,
  5: 1001,
}


def turn_type_scheme(snapshot: dict[str, Any]) -> str:
  """Resolve the turn-code namespace of a 7714 snapshot."""
  explicit = snapshot.get("turn_type_scheme")
  if explicit in (TURN_SCHEME_TMAP, TURN_SCHEME_AMAP_ICON):
    return explicit
  return TURN_SCHEME_AMAP_ICON if snapshot.get("source_tag") == "amap" else TURN_SCHEME_TMAP


def normalize_turn_type(turn_type: int, scheme: str) -> int:
  """Map a source-specific turn code into the TMAP namespace (fail-closed)."""
  if scheme != TURN_SCHEME_AMAP_ICON:
    return turn_type
  return AMAP_ICON_TO_TMAP.get(turn_type, -1)


def _is_web_media_stream(kind: str, name: str) -> bool:
  return kind == "image" or (kind == "render" and name == "map_main")


def _dict(value: Any) -> dict[str, Any]:
  return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
  return value if isinstance(value, list) else []


def _finite(value: Any, default: float = 0.0,
            minimum: float | None = None, maximum: float | None = None) -> float:
  try:
    parsed = float(value)
  except (TypeError, ValueError):
    return default
  if not math.isfinite(parsed):
    return default
  if minimum is not None:
    parsed = max(minimum, parsed)
  if maximum is not None:
    parsed = min(maximum, parsed)
  return parsed


def _integer(value: Any, default: int = 0,
             minimum: int | None = None, maximum: int | None = None) -> int:
  parsed = int(_finite(value, float(default)))
  if minimum is not None:
    parsed = max(minimum, parsed)
  if maximum is not None:
    parsed = min(maximum, parsed)
  return parsed


def _valid_road_limit_kph(value: Any) -> int | None:
  if value is None:
    return None
  road_limit = _integer(value)
  return road_limit if (
    0 < road_limit <= MAX_ROAD_LIMIT_KPH
    and road_limit % ROAD_LIMIT_STEP_KPH == 0
  ) else None


def _text(value: Any, maximum: int) -> str:
  return str(value or "")[:maximum]


def _int16_list(value: Any) -> list[int]:
  return [
    _integer(item, minimum=-32768, maximum=32767)
    for item in _list(value)[:MAX_LANE_VALUES]
  ]


def _record(snapshot: dict[str, Any], name: str) -> dict[str, Any]:
  return _dict(_dict(snapshot.get("items")).get(name))


def _meta(record: dict[str, Any]) -> dict[str, Any]:
  return {
    "present": bool(record.get("present", False)),
    "sequence": _integer(record.get("sequence"), minimum=0),
    "sourceTimestampMillis": _integer(record.get("source_timestamp_ms"), minimum=0),
    "receivedMonoTimeNanos": _integer(record.get("received_mono_ns"), minimum=0),
  }


def _guidance(snapshot: dict[str, Any], name: str, scheme: str = TURN_SCHEME_TMAP) -> dict[str, Any]:
  record = _record(snapshot, name)
  value = _dict(record.get("value")) if record.get("present") else {}
  point = _dict(value.get("point"))
  point_valid = point.get("lat") is not None and point.get("lon") is not None
  return {
    "meta": _meta(record),
    "distanceM": _integer(value.get("distance_m"), minimum=0, maximum=2_000_000),
    "timeSec": _integer(value.get("time_sec"), minimum=0, maximum=604_800),
    "turnType": normalize_turn_type(
      _integer(value.get("turn_type"), default=-1, minimum=-1, maximum=100_000), scheme),
    "roadName": _text(value.get("road_name"), 96),
    "mainText": _text(value.get("main_text"), 160),
    "nearDirection": _text(value.get("near_direction"), 96),
    "midDirection": _text(value.get("mid_direction"), 96),
    "farDirection": _text(value.get("far_direction"), 96),
    "pointValid": point_valid,
    "latitude": _finite(point.get("lat"), minimum=-90.0, maximum=90.0),
    "longitude": _finite(point.get("lon"), minimum=-180.0, maximum=180.0),
  }


def _lane(record: dict[str, Any], value: Any) -> dict[str, Any]:
  lane = _dict(value)
  return {
    "meta": _meta(record),
    "count": _integer(lane.get("count"), minimum=0, maximum=16),
    "distanceM": _integer(lane.get("distance_m"), minimum=0, maximum=2_000_000),
    "visible": bool(lane.get("visible", True)),
    "lanePlay": bool(lane.get("lane_play", False)),
    "currentLane": _integer(lane.get("current_lane"), default=-1, minimum=-1, maximum=16),
    "turnCode": _integer(lane.get("turn_code"), default=-1, minimum=-1, maximum=100_000),
    "turnInfo": _int16_list(lane.get("turn_info")),
    "etcInfo": _int16_list(lane.get("etc_info")),
    "available": _int16_list(lane.get("available")),
    "guideLineColor": _integer(lane.get("guide_line_color"), minimum=-32768, maximum=32767),
    "roadCategory": _integer(lane.get("road_category"), minimum=-32768, maximum=32767),
    # cp semantics: an explicit source-validity flag. Without it the motorway
    # suppression in signal_road_policy can never fire (roadCategoryValid
    # stays at its default False and "unset" becomes indistinguishable from
    # "highway").
    "roadCategoryValid": type(lane.get("road_category")) is int and 0 <= lane["road_category"] <= 12,
    "voiceCode": _integer(lane.get("voice_code"), minimum=-32768, maximum=32767),
  }


def _lane_hd(record: dict[str, Any], value: Any) -> dict[str, Any]:
  """Parse the optional ``hd`` object embedded in the ``lane_current`` value.

  The Tencent-probe bridge (drivingassist app) sends HD lane match data as::

    {"count": 4, "current_lane": 2, "hd": {
        "hd": true, "lane_count": 4, "total_lane_cnt_conf": 0.9,
        "cur_lane_idx0": 1, "cur_lane_num_conf": 0.85, "slope": 0.0,
        "left_blocked": false, "right_blocked": false,
        "free_pos_lane_num": 0, "matched_pos": {"lat": .., "lon": .., "heading": ..},
        "lane_ratio": 0.92, "matched_index": 7, "logo_display_type": 3,
        "loc_lane_types": [1, 1, 2, 1]}}

  Missing or malformed ``hd`` yields ``available: False`` so the fusion layer
  falls back to the 7714 ``available`` array path. Field semantics follow the
  probe's HDLaneMatchResult: ``cur_lane_idx0`` is 0-based (mCurLaneNum - 1);
  ``left_blocked``/``right_blocked`` come from the probe's guidance arrows and
  per-lane detail, and consumers must treat them as additive blocking only.
  """
  if not record.get("present"):
    return {"available": False}
  hd = _dict(value.get("hd") if isinstance(value, dict) else None)
  if not hd:
    return {"available": False}

  # NOTE: deliberately NO "meta" key here — LaneHD has no meta field and capnp
  # dict assignment raises AttributeError on unknown keys, which would kill
  # the whole carrotNaviSP publish loop. Freshness for the HD state is judged
  # off laneCurrent.meta.receivedMonoTimeNanos (see fusion hd_lane_state).

  matched_pos = _dict(hd.get("matched_pos"))
  matched_valid = matched_pos.get("lat") is not None and matched_pos.get("lon") is not None

  # tc-v61 probe extensions (P1). Each optional field carries its own validity
  # flag so an App without the key degrades cleanly: the fusion layer treats a
  # False validity as "absent", never as a zero value.
  raw_ratio = hd.get("lane_ratio")
  ratio = _finite(raw_ratio, default=0.0, minimum=0.0, maximum=1.0)
  ratio_valid = isinstance(raw_ratio, (int, float)) and not isinstance(raw_ratio, bool) \
    and math.isfinite(float(raw_ratio)) and 0.0 <= float(raw_ratio) <= 1.0
  raw_matched_index = hd.get("matched_index")
  matched_index = _integer(raw_matched_index, default=-1, minimum=-1, maximum=1_000_000)
  matched_index_valid = isinstance(raw_matched_index, (int, float)) and not isinstance(raw_matched_index, bool)
  raw_logo = hd.get("logo_display_type")
  logo_display_type = _integer(raw_logo, default=-1, minimum=-1, maximum=100_000)
  loc_lane_types = _int16_list(hd.get("loc_lane_types"))
  return {
    "available": True,
    "hd": bool(hd.get("hd", True)),
    "laneCount": _integer(hd.get("lane_count"), minimum=0, maximum=16),
    "totalLaneCntConf": _finite(hd.get("total_lane_cnt_conf"), minimum=0.0, maximum=1.0),
    "curLaneIdx0": _integer(hd.get("cur_lane_idx0"), default=-1, minimum=-1, maximum=15),
    "curLaneNumConf": _finite(hd.get("cur_lane_num_conf"), minimum=0.0, maximum=1.0),
    "slope": _finite(hd.get("slope"), minimum=-90.0, maximum=90.0),
    "leftBlocked": bool(hd.get("left_blocked", False)),
    "rightBlocked": bool(hd.get("right_blocked", False)),
    "freePosLaneNum": _integer(hd.get("free_pos_lane_num"), minimum=0, maximum=16),
    "matchedPosValid": matched_valid,
    "matchedLatitude": _finite(matched_pos.get("lat"), minimum=-90.0, maximum=90.0),
    "matchedLongitude": _finite(matched_pos.get("lon"), minimum=-180.0, maximum=180.0),
    "matchedHeadingDeg": _finite(matched_pos.get("heading"), minimum=0.0, maximum=360.0),
    "laneRatio": ratio,
    "laneRatioValid": ratio_valid,
    "matchedIndex": matched_index,
    "matchedIndexValid": matched_index_valid,
    "logoDisplayType": logo_display_type,
    "locLaneCount": len(loc_lane_types),
    "locLaneTypes": loc_lane_types,
  }


def _signal_light(value: Any) -> tuple[bool, bool, int]:
  light = _dict(value)
  if not light:
    return False, False, 0
  return True, bool(light.get("on", False)), _integer(light.get("remain_sec"), minimum=0, maximum=999)


# P2 green-wave band (optional ``speed.green_wave`` object):
#   {"valid": true, "target_kph": 55.0, "remain_m": 800.0}
# It is only a *cap* candidate: the fusion arbiter maps it to
# greenWaveActive / greenWaveTargetKph behind CarrotNavGreenWaveEnabled and
# consumers may only lower the speed target with it. An absent or malformed
# object stays invalid, so an App that does not publish the field keeps the
# registered default-off behaviour instead of feeding a fabricated band.
GREEN_WAVE_MAX_TARGET_KPH = 300.0


def _green_wave(value: Any) -> tuple[bool, float, float]:
  band = _dict(value)
  if not band or band.get("valid") is not True:
    return False, 0.0, 0.0
  raw_target = band.get("target_kph")
  if isinstance(raw_target, bool) or not isinstance(raw_target, (int, float)):
    return False, 0.0, 0.0
  target = _finite(raw_target, default=0.0, minimum=0.0, maximum=GREEN_WAVE_MAX_TARGET_KPH)
  if target <= 0.0:
    return False, 0.0, 0.0
  remain = _finite(band.get("remain_m"), default=0.0, minimum=0.0, maximum=2_000_000.0)
  return True, target, remain


def build_carrot_navi_payload(snapshot: dict[str, Any], publish_mono_ns: int | None = None) -> dict[str, Any]:
  scheme = turn_type_scheme(snapshot)
  vehicle_record = _record(snapshot, "vehicle")
  vehicle = _dict(vehicle_record.get("value")) if vehicle_record.get("present") else {}

  lane_record = _record(snapshot, "lane_current")
  lane_value = lane_record.get("value") if lane_record.get("present") else None
  ahead_record = _record(snapshot, "lane_ahead")
  ahead_values = _list(ahead_record.get("value")) if ahead_record.get("present") else []

  speed_record = _record(snapshot, "speed")
  speed = _dict(speed_record.get("value")) if speed_record.get("present") else {}
  sdi = _dict(speed.get("sdi"))
  secondary_sdi = _dict(speed.get("sdi_secondary"))
  section = _dict(speed.get("section"))
  road_limit_kph = _valid_road_limit_kph(speed.get("road_limit_kph"))
  road_limit_valid = road_limit_kph is not None
  green_wave_valid, green_wave_target_kph, green_wave_remain_m = _green_wave(speed.get("green_wave"))

  traffic_record = _record(snapshot, "traffic_signal")
  traffic = _dict(traffic_record.get("value")) if traffic_record.get("present") else {}
  lights = _dict(traffic.get("lights"))
  red_valid, red_on, red_remain = _signal_light(lights.get("red"))
  left_valid, left_on, left_remain = _signal_light(lights.get("left"))
  green_valid, green_on, green_remain = _signal_light(lights.get("green"))
  right_valid, right_on, right_remain = _signal_light(lights.get("right"))
  uturn_valid, uturn_on, uturn_remain = _signal_light(lights.get("uturn"))
  ui_counter = _dict(traffic.get("ui_counter"))

  crossroad_record = _record(snapshot, "crossroad")
  crossroad = _dict(crossroad_record.get("value")) if crossroad_record.get("present") else {}

  route_record = _record(snapshot, "route")
  route = _dict(route_record.get("value")) if route_record.get("present") else {}
  polyline = []
  for point_value in _list(route.get("polyline"))[:MAX_ROUTE_POINTS]:
    point = _dict(point_value)
    if point.get("lat") is None or point.get("lon") is None:
      continue
    polyline.append({
      "latitude": _finite(point.get("lat"), minimum=-90.0, maximum=90.0),
      "longitude": _finite(point.get("lon"), minimum=-180.0, maximum=180.0),
    })

  status_record = _record(snapshot, "navigation_status")
  status = _dict(status_record.get("value")) if status_record.get("present") else {}

  return {
    "schemaVersion": SCHEMA_VERSION,
    "generation": _integer(snapshot.get("generation"), minimum=0),
    "sessionId": _text(snapshot.get("session_id"), 32),
    "publishMonoTimeNanos": publish_mono_ns if publish_mono_ns is not None else time.monotonic_ns(),
    "connected": bool(snapshot.get("connected", False)),
    "vehicle": {
      "meta": _meta(vehicle_record),
      "latitude": _finite(vehicle.get("lat"), minimum=-90.0, maximum=90.0),
      "longitude": _finite(vehicle.get("lon"), minimum=-180.0, maximum=180.0),
      "headingDeg": _finite(vehicle.get("heading_deg"), minimum=0.0, maximum=360.0),
      "speedKph": _finite(vehicle.get("speed_kph"), minimum=0.0, maximum=300.0),
      "roadName": _text(vehicle.get("road_name"), 96),
      "virtualGps": bool(vehicle.get("virtual_gps", False)),
    },
    "guidanceCurrent": _guidance(snapshot, "guidance_current", scheme),
    "guidanceNext": _guidance(snapshot, "guidance_next", scheme),
    "laneCurrent": _lane(lane_record, lane_value),
    "laneHD": _lane_hd(lane_record, lane_value),
    "laneAhead": [
      _lane(ahead_record, value)
      for value in ahead_values[:MAX_AHEAD_LANES]
    ],
    "speed": {
      "meta": _meta(speed_record),
      "currentKph": _finite(speed.get("current_kph"), minimum=0.0, maximum=300.0),
      "roadLimitValid": road_limit_valid,
      "roadLimitKph": _integer(road_limit_kph, minimum=0, maximum=MAX_ROAD_LIMIT_KPH),
      "sdiPresent": bool(sdi),
      "sdiType": _integer(sdi.get("type"), default=-1, minimum=-1, maximum=100_000),
      "sdiDistanceM": _integer(sdi.get("distance_m"), minimum=0, maximum=2_000_000),
      "sdiSpeedLimitKph": _integer(sdi.get("speed_limit_kph"), minimum=0, maximum=300),
      "sdiSectionType": _integer(sdi.get("section_type"), default=-1, minimum=-1, maximum=100_000),
      "sdiBlockType": _integer(sdi.get("block_type"), default=-1, minimum=-1, maximum=100_000),
      "sdiBlockSpeedKph": _integer(sdi.get("block_speed_kph"), minimum=0, maximum=300),
      "sdiBlockDistanceM": _integer(sdi.get("block_distance_m"), minimum=0, maximum=2_000_000),
      "secondarySdiPresent": bool(secondary_sdi),
      "secondarySdiType": _integer(secondary_sdi.get("type"), default=-1, minimum=-1, maximum=100_000),
      "secondarySdiDistanceM": _integer(secondary_sdi.get("distance_m"), minimum=0, maximum=2_000_000),
      "secondarySdiSpeedLimitKph": _integer(secondary_sdi.get("speed_limit_kph"), minimum=0, maximum=300),
      "secondarySdiSectionType": _integer(secondary_sdi.get("section_type"), default=-1, minimum=-1, maximum=100_000),
      "secondarySdiBlockType": _integer(secondary_sdi.get("block_type"), default=-1, minimum=-1, maximum=100_000),
      "secondarySdiBlockSpeedKph": _integer(secondary_sdi.get("block_speed_kph"), minimum=0, maximum=300),
      "secondarySdiBlockDistanceM": _integer(secondary_sdi.get("block_distance_m"), minimum=0, maximum=2_000_000),
      "sectionPresent": bool(section),
      "sectionActive": bool(section.get("active", False)),
      "sectionSpeedLimitKph": _integer(section.get("speed_limit_kph"), minimum=0, maximum=300),
      "sectionAverageKph": _finite(section.get("average_kph"), minimum=0.0, maximum=300.0),
      "sectionOverallAverageKph": _finite(section.get("overall_average_kph"), minimum=0.0, maximum=300.0),
      "sectionRemainingDistanceM": _finite(section.get("remaining_distance_m"), minimum=0.0, maximum=2_000_000.0),
      "sectionRemainingTimeSec": _integer(section.get("remaining_time_sec"), minimum=0, maximum=604_800),
      "sectionProgress": _finite(section.get("progress"), minimum=0.0, maximum=1.0),
      "sectionSuspended": bool(section.get("suspended", False)),
      "sectionOffRoute": bool(section.get("off_route", False)),
      # P2 optional green-wave band (valid=False while the App omits it).
      "greenWaveValid": green_wave_valid,
      "greenWaveTargetKph": green_wave_target_kph,
      "greenWaveRemainM": green_wave_remain_m,
    },
    "trafficSignal": {
      "meta": _meta(traffic_record),
      "visible": bool(traffic.get("visible", False)),
      "distanceM": _integer(traffic.get("distance_m"), minimum=0, maximum=100_000),
      "source": _text(traffic.get("source"), 32),
      "redValid": red_valid,
      "redOn": red_on,
      "redRemainSec": red_remain,
      "leftValid": left_valid,
      "leftOn": left_on,
      "leftRemainSec": left_remain,
      "greenValid": green_valid,
      "greenOn": green_on,
      "greenRemainSec": green_remain,
      "rightValid": right_valid,
      "rightOn": right_on,
      "rightRemainSec": right_remain,
      "uturnValid": uturn_valid,
      "uturnOn": uturn_on,
      "uturnRemainSec": uturn_remain,
      "uiCounterValid": ui_counter.get("remain_sec") is not None,
      "uiCounterRemainSec": _integer(ui_counter.get("remain_sec"), minimum=0, maximum=999),
    },
    "crossroad": {
      "meta": _meta(crossroad_record),
      "visible": bool(crossroad.get("visible", False)),
      "distanceM": _integer(crossroad.get("distance_m"), minimum=0, maximum=100_000),
      "imageCode": _integer(crossroad.get("image_code"), minimum=0, maximum=2_147_483_647),
      "imageUrl": _text(crossroad.get("image_url"), 512),
    },
    "route": {
      "meta": _meta(route_record),
      "remainingDistanceM": _integer(route.get("remain_distance_m"), minimum=0, maximum=2_000_000),
      "remainingTimeSec": _integer(route.get("remain_time_sec"), minimum=0, maximum=604_800),
      "movedDistanceM": _integer(route.get("moved_distance_m"), minimum=0, maximum=2_000_000),
      "movedTimeSec": _integer(route.get("moved_time_sec"), minimum=0, maximum=604_800),
      "totalDistanceM": _integer(route.get("total_distance_m"), minimum=0, maximum=2_000_000),
      "polyline": polyline,
    },
    "navigationStatus": {
      "meta": _meta(status_record),
      "mode": _text(status.get("mode"), 32),
      "guidanceActive": bool(status.get("guidance_active", False)),
      "offRoute": bool(status.get("off_route", False)),
      "routePresent": bool(status.get("route_present", False)),
    },
  }


def build_carrot_navi_media_payload(record: Any, session_id: str) -> dict[str, Any]:
  return {
    "schemaVersion": SCHEMA_VERSION,
    "sessionId": _text(session_id, 32),
    "kind": _text(record.kind, 16),
    "name": _text(record.name, 64),
    "sequence": _integer(record.sequence, minimum=0),
    "sourceTimestampMillis": _integer(record.source_timestamp_ms, minimum=0),
    "receivedMonoTimeNanos": _integer(record.received_mono_ns, minimum=0),
    "present": bool(record.present),
    "messageType": _integer(record.message_type, minimum=0, maximum=255),
    "formatOrReason": _integer(record.format_or_reason, minimum=0, maximum=255),
    "flags": _integer(record.flags, minimum=0, maximum=65535),
    "width": _integer(record.width, minimum=0, maximum=65535),
    "height": _integer(record.height, minimum=0, maximum=65535),
    "reason": _text(record.reason, 64),
    "payload": record.payload or b"",
  }


class CarrotNaviCerealPublisher:
  def __init__(self, receiver: CarrotNaviReceiver, messaging_module: Any | None = None,
               params: Any | None = None) -> None:
    if messaging_module is None:
      import openpilot.cereal.messaging as messaging_module

    self.receiver = receiver
    self.messaging = messaging_module
    self.pm = messaging_module.PubMaster([SERVICE_NAVI, SERVICE_MEDIA])
    if params is None:
      try:
        from openpilot.common.params import Params
        params = Params()
      except Exception:
        params = None
    self.params = params
    self._stop = threading.Event()
    self._thread: threading.Thread | None = None
    self._media_request = ""
    self._next_media_request_poll = 0.0

  def start(self) -> None:
    if self._thread is not None:
      return
    self._thread = threading.Thread(target=self._run, name="carrot_navi_cereal", daemon=True)
    self._thread.start()

  def stop(self) -> None:
    self._stop.set()
    thread = self._thread
    if thread is not None:
      thread.join(timeout=1.0)
    self._thread = None

  def publish_once(self, snapshot: dict[str, Any] | None = None) -> int:
    if snapshot is None:
      snapshot = self.receiver.cereal_snapshot()
    message = self.messaging.new_message(SERVICE_NAVI, valid=True)
    message.carrotNaviSP = build_carrot_navi_payload(snapshot)
    self.pm.send(SERVICE_NAVI, message)
    self.receiver.record_cereal_publish()
    return _integer(snapshot.get("generation"), minimum=0)

  def publish_media(self, record: Any, session_id: str, kind_override: str | None = None) -> None:
    message = self.messaging.new_message(SERVICE_MEDIA, valid=True)
    payload = build_carrot_navi_media_payload(record, session_id)
    if kind_override is not None:
      payload["kind"] = kind_override
    message.carrotNaviMediaSP = payload
    self.pm.send(SERVICE_MEDIA, message)
    self.receiver.record_cereal_publish()

  def _media_web_request(self) -> str:
    now = time.monotonic()
    if now < self._next_media_request_poll:
      return self._media_request
    self._next_media_request_poll = now + MEDIA_REQUEST_POLL_SECONDS
    try:
      value = self.params.get("CarrotNaviWebBootstrapRequest") if self.params is not None else None
      if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
      self._media_request = str(value or "")
    except Exception:
      pass
    return self._media_request

  def _run(self) -> None:
    last_generation = -1
    last_publish = 0.0
    while not self._stop.is_set():
      elapsed = time.monotonic() - last_publish
      self.receiver.wait_for_state_change(max(0.0, PUBLISH_HEARTBEAT_SECONDS - elapsed))
      if self._stop.is_set():
        return

      elapsed = time.monotonic() - last_publish
      if elapsed < PUBLISH_COALESCE_SECONDS and self._stop.wait(PUBLISH_COALESCE_SECONDS - elapsed):
        return

      snapshot = self.receiver.cereal_snapshot()
      media_updates = self.receiver.drain_media_updates()
      try:
        media_request_before = self._media_request
        media_request = self._media_web_request()
        if media_request and media_request != media_request_before:
          bootstrap = [
            record for record in self.receiver.media_bootstrap()
            if _is_web_media_stream(record.kind, record.name)
          ]
          media_update_ids = {(record.kind, record.name, record.sequence) for record in media_updates}
          for record in bootstrap:
            if (record.kind, record.name, record.sequence) in media_update_ids:
              continue
            kind_override = WEB_BOOTSTRAP_IMAGE_KIND if record.kind == "image" else WEB_BOOTSTRAP_KIND
            self.publish_media(record, str(snapshot.get("session_id", "")), kind_override=kind_override)
        for record in media_updates:
          self.publish_media(record, str(snapshot.get("session_id", "")))
      except Exception as exc:
        self.receiver.record_cereal_publish(str(exc))

      generation = _integer(snapshot.get("generation"), minimum=0)
      elapsed = time.monotonic() - last_publish
      if generation == last_generation and elapsed < PUBLISH_HEARTBEAT_SECONDS:
        continue

      try:
        last_generation = self.publish_once(snapshot)
        last_publish = time.monotonic()
      except Exception as exc:
        self.receiver.record_cereal_publish(str(exc))
        last_publish = time.monotonic()
