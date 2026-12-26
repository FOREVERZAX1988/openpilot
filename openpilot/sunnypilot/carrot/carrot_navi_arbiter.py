#!/usr/bin/env python3
"""Dual-source navigation fusion arbiter (P0) — single publisher of carrotNaviFusionSP.

Why this module exists
----------------------
The 7714 v2 receiver can host two navigation sources at once (Tencent/Carrot and
Amap) when ``CarrotNavDualSourceEnabled`` is on. Exactly one component may
publish ``carrotNaviFusionSP``: if every consumer merged two sources itself, two
consumers could disagree about which source won and about how stale a source is.
This arbiter is that single publisher. It reads the receiver's per-source
snapshots, parses them with the SAME ``build_carrot_navi_payload`` the legacy
``carrotNaviSP`` stream uses, and publishes one ``carrotNaviFusionSP`` at 10 Hz.

Safety invariants (every one of them is asserted in tests/test_navi_arbiter.py)
------------------------------------------------------------------------------
* Speed fields are LOWER CAPS only (0 = absent): ``effectiveRoadLimitKph`` is the
  conservative min over the LIVE sources, ``greenWaveTargetKph`` /
  ``exitSignPreDecelKph`` are never above the arbitrated road limit, and no
  code path may raise a speed target or initiate a lane change.
* Lane / ETC / HD fields are ADDITIVE BLOCKING only (``etcLaneGuideSide`` /
  ``hd*``): they can add a blocked side, never clear one, and default off.
* Freshness: an item older than ``FUSION_ITEM_MAX_AGE_S`` and a source with no
  fresh item for ``FUSION_SOURCE_MAX_AGE_S`` are ignored — stale values are
  never cached. One dead source degrades to single-source arbitration.
* Every P1-P4 field defaults to 0 / "" / False unless its own registered Params
  switch is on (all default "0" in params_keys.h).

Arbitration modes (``NaviArbiterMode``)
---------------------------------------
0 single source (legacy behaviour): the primary source (Tencent-preferred)
  supplies the limit and the TBT.
1 dual-source TBT vote: both sources' ``guidance_current`` are compared; within
  ``TBT_DISTANCE_AGREEMENT_RATIO`` on distance AND the same turn direction the
  frame is ``consensus=True`` and the source with the better HD match wins.
2 dual-source conservative: consensus is evaluated the same way, but the chosen
  TBT is always the nearer maneuver.
``effectiveRoadLimitKph`` is the min over live sources in every mode.
A TBT disagreement longer than ``TBT_CONFLICT_RESOLVE_S`` (~2 TBT periods) tries
to pick the source whose TBT position passes the vehicle-GPS + HD matchedPos
cross-check; if neither (or both) validates, the conservative choice stands.
``conflict=True`` / ``consensus=False`` is kept for as long as the sources
disagree.
"""
from __future__ import annotations

import math
import threading
import time
from typing import Any, Callable

from openpilot.sunnypilot.carrot.carrot_navi_cereal import build_carrot_navi_payload

SERVICE_FUSION = "carrotNaviFusionSP"
PUBLISH_HZ = 10.0
PUBLISH_PERIOD_S = 1.0 / PUBLISH_HZ

# Freshness gates. Mirrors the existing 2 s windows this fork already uses for
# navigation data (carrot_navi_fusion.HD_LANE_MAX_AGE_S,
# carrot_navi_coordination.NAV_COORD_MAX_AGE_S): a stalled source is ignored
# instead of feeding a frozen value.
FUSION_ITEM_MAX_AGE_S = 2.0
FUSION_SOURCE_MAX_AGE_S = 2.0

# TBT vote / conflict window.
TBT_DISTANCE_AGREEMENT_RATIO = 0.15
TBT_CONFLICT_RESOLVE_S = 2.0  # "2 个 TBT 周期（约 2s）"

# GPS + matchedPos cross validation.
HD_MATCH_MAX_DIST_M = 50.0  # mirror carrot_navi_fusion.HD_MATCH_MAX_DIST_M
GPS_TBT_MIN_SLACK_M = 150.0
GPS_TBT_RELATIVE_SLACK = 0.35

# Publish-side bounds (match the capnp field widths).
MAX_ROAD_LIMIT_KPH = 200
GREEN_WAVE_MAX_TARGET_KPH = 300.0
EXIT_SIGN_PRE_DECEL_RANGE_M = 200
CURVE_FEED_MAX_CURVATURE = 0.05
CURVE_FEED_MIN_SEGMENT_M = 0.5
MAX_UINT32 = 2 ** 32 - 1
MAX_UINT8 = 255

SOURCE_TENCENT = "tencent"
SOURCE_AMAP = "amap"
SOURCE_ORDER = (SOURCE_TENCENT, SOURCE_AMAP)
SOURCE_BITS = {SOURCE_TENCENT: 1, SOURCE_AMAP: 2}
SOURCE_NONE = "none"

MODE_SINGLE = 0
MODE_DUAL_VOTE = 1
MODE_DUAL_CONSERVATIVE = 2

# Registered Params keys this publisher reads (params_keys.h).
PARAM_ARBITER_MODE = "NaviArbiterMode"
PARAM_DUAL_SOURCE = "CarrotNavDualSourceEnabled"
PARAM_HD_MERGE = "CarrotNavHdConfidenceMergeEnabled"
PARAM_ETC_GUIDE = "CarrotNavEtcLaneGuideEnabled"
PARAM_GREEN_WAVE = "CarrotNavGreenWaveEnabled"
PARAM_GREEN_START = "CarrotNavGreenStartTriggerEnabled"
PARAM_EXIT_SIGN = "CarrotNavExitSignPreDecelEnabled"
PARAM_VOICE = "CarrotNavVoicePassthroughEnabled"
PARAM_CROSS_IMAGE = "CarrotNavCrossImageEnabled"
PARAM_CURVE_FEED = "CarrotNavCurveLearnFeedEnabled"
FEATURE_PARAMS = (
  PARAM_HD_MERGE, PARAM_ETC_GUIDE, PARAM_GREEN_WAVE, PARAM_GREEN_START,
  PARAM_EXIT_SIGN, PARAM_VOICE, PARAM_CROSS_IMAGE, PARAM_CURVE_FEED,
)

# Turn direction classes. Derived from carrot_serv.NAV_TYPE_MAPPING (the
# authority for the App turn codes). Duplicated here because carrot_serv pulls
# the device-only params/swaglog chain and cannot be imported on a PC;
# tests/test_navi_arbiter.py statically re-derives both tables from the
# carrot_serv source text so a drift fails the suite.
TURN_DIRECTION_LEFT = frozenset((
  7, 12, 16, 17, 44, 75, 76, 102, 105, 112, 115, 118, 136, 137, 138, 139, 140,
  141, 1000, 1002, 1006,
))
TURN_DIRECTION_RIGHT = frozenset((
  6, 13, 19, 43, 73, 74, 101, 104, 111, 114, 117, 123, 124, 131, 132, 133, 134,
  135, 1001, 1003, 1007,
))
TURN_DIRECTION_UTURN = frozenset((14,))
TURN_DIRECTION_STRAIGHT = frozenset((51, 52, 53, 54, 55, 142, 201))
# Off-ramp / fork family from NAV_TYPE_MAPPING: the "exit" maneuvers an exit
# sign describes. Used for the P2 200 m exit-sign advisory distance.
EXIT_TURN_TYPES = frozenset((
  6, 7, 17, 43, 44, 73, 74, 75, 76, 101, 102, 104, 105, 111, 112, 114, 115, 117,
  118, 123, 124, 1002, 1003, 1006, 1007,
))


# --------------------------------------------------------------------------- #
# Small numeric / geometry helpers
# --------------------------------------------------------------------------- #

def _finite(value: Any, default: float = 0.0) -> float:
  try:
    parsed = float(value)
  except (TypeError, ValueError):
    return default
  return parsed if math.isfinite(parsed) else default


def _clamp_int(value: Any, minimum: int, maximum: int, default: int = 0) -> int:
  try:
    parsed = int(value)
  except (TypeError, ValueError):
    return default
  return max(minimum, min(maximum, parsed))


def _valid_fix(lat: Any, lon: Any) -> bool:
  """A plausible WGS84 fix (the (0, 0) null island is not a position)."""
  lat_v, lon_v = _finite(lat, float("nan")), _finite(lon, float("nan"))
  if not (math.isfinite(lat_v) and math.isfinite(lon_v)):
    return False
  return -90.0 <= lat_v <= 90.0 and -180.0 <= lon_v <= 180.0 and (lat_v != 0.0 or lon_v != 0.0)


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
  """Great-circle distance in metres (mirror carrot_navi_fusion._haversine_m)."""
  r = 6371000.0
  phi1, phi2 = math.radians(lat1), math.radians(lat2)
  dphi = math.radians(lat2 - lat1)
  dlambda = math.radians(lon2 - lon1)
  a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
  return 2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


class _AttrView:
  """Attribute view over a payload dict.

  Lets the shared readers in carrot_navi_fusion (``hd_lane_state`` /
  ``merge_hd_lane_states`` / ``etc_lane_block_side``) consume the payload dicts
  built for this publisher exactly like a capnp struct, without a second
  parser and without a cereal round trip.
  """

  __slots__ = ("_value",)

  def __init__(self, value: dict[str, Any]) -> None:
    self._value = value

  def __getattr__(self, name: str) -> Any:
    if name.startswith("__"):
      raise AttributeError(name)
    value = self._value
    if not isinstance(value, dict) or name not in value:
      raise AttributeError(name)
    item = value[name]
    if isinstance(item, dict):
      return _AttrView(item)
    if isinstance(item, list):
      return [_AttrView(entry) if isinstance(entry, dict) else entry for entry in item]
    return item


def _attr_view(payload: dict[str, Any]) -> _AttrView:
  return _AttrView(payload if isinstance(payload, dict) else {})


# --------------------------------------------------------------------------- #
# carrot_navi_fusion reuse (P1 helpers), guarded for a partial checkout
# --------------------------------------------------------------------------- #

_FUSION_MODULE: Any = None
_FUSION_IMPORT_FAILED = False


def _fusion_module() -> Any:
  global _FUSION_MODULE, _FUSION_IMPORT_FAILED
  if _FUSION_MODULE is not None:
    return _FUSION_MODULE
  if _FUSION_IMPORT_FAILED:
    return None
  try:
    from openpilot.sunnypilot.carrot import carrot_navi_fusion as module
  except Exception:
    _FUSION_IMPORT_FAILED = True
    return None
  _FUSION_MODULE = module
  return module


def hd_state_for_payload(payload: dict[str, Any]) -> dict[str, Any]:
  """``hd_lane_state`` of one source payload (``usable: False`` when absent)."""
  module = _fusion_module()
  if module is None or not hasattr(module, "hd_lane_state"):
    return {"usable": False, "leftBlocked": False, "rightBlocked": False}
  try:
    return module.hd_lane_state(_attr_view(payload))
  except Exception:
    return {"usable": False, "leftBlocked": False, "rightBlocked": False}


def merged_hd_state(payloads: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
  """``merge_hd_lane_states`` over per-source HD states (None when unavailable)."""
  module = _fusion_module()
  if module is None or not hasattr(module, "merge_hd_lane_states"):
    return None
  states = [hd_state_for_payload(payloads[tag]) for tag in _ordered(payloads)]
  try:
    merged = module.merge_hd_lane_states(states)
  except Exception:
    return None
  return merged if isinstance(merged, dict) else None


def etc_lane_guide_side(payload: dict[str, Any], etc_types: list[int]) -> int:
  """ETC lane-guide side (0 none, 1 left blocked, 2 right blocked).

  Delegates to carrot_navi_fusion.etc_lane_block_side so the ETC code-table
  semantics live in exactly one place. Any failure stays 0 (fail-inert: no
  block is added).
  """
  module = _fusion_module()
  if module is None or not hasattr(module, "etc_lane_block_side"):
    return 0
  lane = payload.get("laneCurrent") or {}
  try:
    side = int(module.etc_lane_block_side(list(lane.get("etcInfo") or []),
                                          int(lane.get("currentLane") or 0),
                                          etc_types))
  except Exception:
    return 0
  return side if side in (0, 1, 2) else 0


# --------------------------------------------------------------------------- #
# Payload readers (freshness gated, never cache stale values)
# --------------------------------------------------------------------------- #

def _max_received_mono_ns(value: Any) -> int:
  """Newest ``receivedMonoTimeNanos`` anywhere in a payload dict."""
  newest = 0
  stack = [value]
  while stack:
    node = stack.pop()
    if isinstance(node, dict):
      received = node.get("receivedMonoTimeNanos")
      if isinstance(received, int) and received > newest:
        newest = received
      stack.extend(node.values())
    elif isinstance(node, list):
      stack.extend(node)
  return newest


def _item_fresh(meta: Any, now_ns: int) -> bool:
  """True when an item's receipt is within the freshness window of ``now_ns``."""
  if not isinstance(meta, dict):
    return False
  received = meta.get("receivedMonoTimeNanos")
  if not isinstance(received, int) or received <= 0:
    return False
  return abs(int(now_ns) - received) <= int(FUSION_ITEM_MAX_AGE_S * 1e9)


def _ordered(mapping: dict[str, Any]) -> list[str]:
  """Keys in the deterministic source order (tencent, amap, then the rest)."""
  tags = [tag for tag in SOURCE_ORDER if tag in mapping]
  tags.extend(tag for tag in mapping if tag not in SOURCE_ORDER)
  return tags


def _primary_source(tags: list[str]) -> str:
  for tag in SOURCE_ORDER:
    if tag in tags:
      return tag
  return tags[0] if tags else SOURCE_NONE


def source_live(payload: dict[str, Any], now_ns: int) -> bool:
  """A source is live while attached AND its newest item is fresh (<= 2 s)."""
  if not isinstance(payload, dict) or not bool(payload.get("connected", False)):
    return False
  newest = _max_received_mono_ns(payload)
  if newest <= 0:
    return False
  return abs(int(now_ns) - newest) <= int(FUSION_SOURCE_MAX_AGE_S * 1e9)


def source_road_limit_kph(payload: dict[str, Any], now_ns: int) -> int:
  """Fresh valid road limit of one source (0 = absent)."""
  speed = payload.get("speed") or {}
  if not bool(speed.get("roadLimitValid", False)):
    return 0
  if not _item_fresh(speed.get("meta"), now_ns):
    return 0
  limit = _clamp_int(speed.get("roadLimitKph"), 0, MAX_ROAD_LIMIT_KPH)
  return limit if limit > 0 else 0


def source_guidance(payload: dict[str, Any], now_ns: int) -> dict[str, Any] | None:
  """Fresh ``guidance_current`` of one source, or None when absent/stale."""
  guidance = payload.get("guidanceCurrent") or {}
  meta = guidance.get("meta") or {}
  if not bool(meta.get("present", False)) or not _item_fresh(meta, now_ns):
    return None
  distance = _clamp_int(guidance.get("distanceM"), 0, 2_000_000)
  if distance <= 0:
    return None
  return {
    "distanceM": distance,
    "turnType": _clamp_int(guidance.get("turnType"), -1, 100_000, default=-1),
    "pointValid": bool(guidance.get("pointValid", False)),
    "latitude": _finite(guidance.get("latitude"), 0.0),
    "longitude": _finite(guidance.get("longitude"), 0.0),
    "mainText": str(guidance.get("mainText", "") or "")[:160],
  }


def _vehicle_fix(payloads: dict[str, dict[str, Any]], now_ns: int) -> dict[str, Any] | None:
  """Newest fresh, plausible vehicle fix across the live sources."""
  best: dict[str, Any] | None = None
  for tag in _ordered(payloads):
    vehicle = payloads[tag].get("vehicle") or {}
    meta = vehicle.get("meta") or {}
    if not bool(meta.get("present", False)) or not _item_fresh(meta, now_ns):
      continue
    lat, lon = vehicle.get("latitude"), vehicle.get("longitude")
    if not _valid_fix(lat, lon):
      continue
    received = int(meta.get("receivedMonoTimeNanos") or 0)
    if best is None or received > best["receivedMonoTimeNanos"]:
      best = {
        "latitude": float(lat), "longitude": float(lon),
        "receivedMonoTimeNanos": received, "source": tag,
      }
  return best


# --------------------------------------------------------------------------- #
# TBT vote helpers
# --------------------------------------------------------------------------- #

def turn_direction(turn_type: Any) -> str:
  """"left" / "right" / "uturn" / "straight" / "" (unknown) for a turn code."""
  code = turn_type if isinstance(turn_type, int) and not isinstance(turn_type, bool) else None
  if code is None:
    try:
      code = int(turn_type)
    except (TypeError, ValueError):
      return ""
  if code in TURN_DIRECTION_LEFT:
    return "left"
  if code in TURN_DIRECTION_RIGHT:
    return "right"
  if code in TURN_DIRECTION_UTURN:
    return "uturn"
  if code in TURN_DIRECTION_STRAIGHT:
    return "straight"
  return ""


def tbt_agreement(guidance_a: dict[str, Any], guidance_b: dict[str, Any]) -> tuple[bool, list[str]]:
  """Consensus test for two fresh ``guidance_current`` records.

  Agreement needs BOTH:
    * distance difference below ``TBT_DISTANCE_AGREEMENT_RATIO`` of the larger
      distance ("差 < 15%"),
    * the same turn direction ("turn_type 同向"). An unknown direction class (a
      code this fork cannot classify) never agrees — the frame stays a
      conflict rather than silently trusting one side.
  """
  reasons: list[str] = []
  d_a = int(guidance_a.get("distanceM", 0) or 0)
  d_b = int(guidance_b.get("distanceM", 0) or 0)
  larger = max(d_a, d_b)
  if larger <= 0 or abs(d_a - d_b) >= TBT_DISTANCE_AGREEMENT_RATIO * larger:
    reasons.append("tbt_distance")
  dir_a = turn_direction(guidance_a.get("turnType"))
  dir_b = turn_direction(guidance_b.get("turnType"))
  if not dir_a or dir_a != dir_b:
    reasons.append("tbt_direction")
  return (not reasons), reasons


def _hd_quality(payload: dict[str, Any]) -> float:
  """Per-source HD match quality: curLaneNumConf * totalLaneCntConf * ratio."""
  state = hd_state_for_payload(payload)
  if not bool(state.get("usable", False)):
    return 0.0
  cur = _finite(state.get("curLaneNumConf"), 0.0)
  total = _finite(state.get("totalLaneCntConf"), 0.0)
  ratio = _finite(state.get("laneRatio"), 1.0) if bool(state.get("laneRatioValid", False)) else 1.0
  quality = cur * total * ratio
  return quality if quality > 0.0 else 0.0


def _nearer_source(guidances: dict[str, dict[str, Any]]) -> str:
  """Source with the nearer TBT (ties resolved by the source order)."""
  order = _ordered(guidances)
  return min(order, key=lambda tag: (int(guidances[tag].get("distanceM", 0) or 0), order.index(tag)))


def _better_hd_source(guidances: dict[str, dict[str, Any]],
                      payloads: dict[str, dict[str, Any]]) -> str:
  """Source with the better HD match; then nearer TBT; then source order."""
  order = _ordered(guidances)
  return min(order, key=lambda tag: (
    -_hd_quality(payloads.get(tag, {})),
    int(guidances[tag].get("distanceM", 0) or 0),
    order.index(tag),
  ))


def _source_position_consistent(payload: dict[str, Any], guidance: dict[str, Any],
                                vehicle_fix: dict[str, Any], now_ns: int) -> bool:
  """True when a source's TBT geometry agrees with the vehicle GPS fix.

  Two independent checks:
    * TBT geometry: the guidance point must be a valid fix whose great-circle
      distance from the vehicle fix approximates the claimed maneuver distance
      (``max(150 m, 35 %)`` slack — the App's distance is along the route).
    * HD matchedPos: when the source carries a FRESH matched position it must be
      within ``HD_MATCH_MAX_DIST_M`` of the vehicle fix; a larger gap is a
      position contradiction and fails validation.
  """
  if vehicle_fix is None:
    return False
  if not bool(guidance.get("pointValid", False)):
    return False
  lat, lon = guidance.get("latitude"), guidance.get("longitude")
  if not _valid_fix(lat, lon):
    return False
  v_lat, v_lon = vehicle_fix["latitude"], vehicle_fix["longitude"]
  geo_m = _haversine_m(v_lat, v_lon, float(lat), float(lon))
  claimed_m = float(int(guidance.get("distanceM", 0) or 0))
  slack_m = max(GPS_TBT_MIN_SLACK_M, GPS_TBT_RELATIVE_SLACK * claimed_m)
  if abs(geo_m - claimed_m) > slack_m:
    return False
  lane = payload.get("laneCurrent") or {}
  lane_meta = lane.get("meta") or {}
  lane_hd = payload.get("laneHD") or {}
  if bool(lane_hd.get("available", False)) and bool(lane_hd.get("matchedPosValid", False)) \
      and bool(lane_meta.get("present", False)) and _item_fresh(lane_meta, now_ns):
    m_lat, m_lon = lane_hd.get("matchedLatitude"), lane_hd.get("matchedLongitude")
    if _valid_fix(m_lat, m_lon):
      if _haversine_m(v_lat, v_lon, float(m_lat), float(m_lon)) > HD_MATCH_MAX_DIST_M:
        return False
  return True


def gps_validated_source(guidances: dict[str, dict[str, Any]],
                         payloads: dict[str, dict[str, Any]],
                         vehicle_fix: dict[str, Any] | None,
                         now_ns: int) -> str | None:
  """The single source whose TBT passes the GPS + matchedPos cross-check."""
  validated = [
    tag for tag in _ordered(guidances)
    if _source_position_consistent(payloads.get(tag, {}), guidances[tag], vehicle_fix, now_ns)
  ]
  return validated[0] if len(validated) == 1 else None


# --------------------------------------------------------------------------- #
# P2 / P4 pure input extractors (injectable, lower-only)
# --------------------------------------------------------------------------- #

def green_wave_inputs(payloads_live: dict[str, dict[str, Any]], chosen_source: str,
                      now_ns: int) -> tuple[float, bool]:
  """Default P2 green-wave extractor: ``(target_kph, active)``.

  Reads the optional ``speed.green_wave`` band (parsed into
  ``speed.greenWaveValid`` / ``speed.greenWaveTargetKph`` by
  build_carrot_navi_payload) of every LIVE source and keeps the LOWEST valid
  target (a lower-only cap). A stale speed item contributes nothing; no valid
  band returns ``(0.0, False)``.

  This is a module-level pure function so a future App-side green-wave source
  can be plugged in through ``CarrotNaviFusionArbiter(green_wave_provider=...)``
  without touching the arbitration logic.
  """
  targets: list[float] = []
  for tag in _ordered(payloads_live):
    speed = payloads_live[tag].get("speed") or {}
    if not bool(speed.get("greenWaveValid", False)):
      continue
    if not _item_fresh(speed.get("meta"), now_ns):
      continue
    target = _finite(speed.get("greenWaveTargetKph"), 0.0)
    if 0.0 < target <= GREEN_WAVE_MAX_TARGET_KPH:
      targets.append(target)
  if not targets:
    return 0.0, False
  return min(targets), True


def curve_feed_inputs(payload: dict[str, Any], vehicle_fix: dict[str, Any] | None) -> tuple[int, float, float]:
  """P4 raw curvature feed from the route polyline: ``(samples, dist_m, |k|)``.

  ``samples`` counts the interior polyline vertices with a plausible curvature
  (finite, ``0 < |k| <= CURVE_FEED_MAX_CURVATURE``) — 0 means "no usable
  sample this frame". ``dist_m`` is the non-negative great-circle distance from
  the vehicle fix to the nearest such vertex (0.0 when no fix is available) and
  ``|k|`` is that vertex's Menger curvature in 1/m. The route polyline of 7714
  v2 is sparse, so this is an approximation of the upcoming curve, never a
  precise road model; consumers gate it again (see curve_speed_learning).
  """
  route = payload.get("route") or {}
  polyline = route.get("polyline") or []
  points: list[tuple[float, float]] = []
  for entry in polyline:
    if not isinstance(entry, dict):
      continue
    lat, lon = entry.get("latitude"), entry.get("longitude")
    if _valid_fix(lat, lon):
      points.append((float(lat), float(lon)))
  if len(points) < 3:
    return 0, 0.0, 0.0

  lat0, lon0 = points[0]
  cos_lat0 = math.cos(math.radians(lat0))
  local = [((lon - lon0) * 111320.0 * cos_lat0, (lat - lat0) * 110540.0) for lat, lon in points]

  candidates: list[tuple[float, float]] = []
  for index in range(1, len(local) - 1):
    ax, ay = local[index - 1]
    bx, by = local[index]
    cx, cy = local[index + 1]
    ab = math.hypot(bx - ax, by - ay)
    bc = math.hypot(cx - bx, cy - by)
    ca = math.hypot(ax - cx, ay - cy)
    if min(ab, bc, ca) < CURVE_FEED_MIN_SEGMENT_M:
      continue
    double_area = abs((bx - ax) * (cy - ay) - (cx - ax) * (by - ay))
    curvature = 2.0 * double_area / (ab * bc * ca)
    if not math.isfinite(curvature) or not 0.0 < curvature <= CURVE_FEED_MAX_CURVATURE:
      continue
    candidates.append((points[index][0], points[index][1], curvature))
  if not candidates:
    return 0, 0.0, 0.0

  samples = len(candidates)
  if vehicle_fix is None:
    return samples, 0.0, float(candidates[0][2])
  v_lat, v_lon = vehicle_fix["latitude"], vehicle_fix["longitude"]
  nearest = min(candidates, key=lambda item: _haversine_m(v_lat, v_lon, item[0], item[1]))
  distance_m = max(0.0, _haversine_m(v_lat, v_lon, nearest[0], nearest[1]))
  return samples, float(distance_m), float(nearest[2])


# --------------------------------------------------------------------------- #
# The arbiter
# --------------------------------------------------------------------------- #

class CarrotNaviFusionArbiter:
  """Reads per-source 7714 snapshots and publishes carrotNaviFusionSP at 10 Hz."""

  def __init__(self, receiver: Any | None = None, params: Any | None = None,
               snapshots_provider: Callable[[], dict[str, dict[str, Any]]] | None = None,
               messaging_module: Any | None = None,
               green_wave_provider: Callable[[dict[str, dict[str, Any]], str, int], tuple[float, bool]] | None = None,
               publish_hz: float = PUBLISH_HZ) -> None:
    self.receiver = receiver
    self._params = params
    self._snapshots_provider = snapshots_provider
    self.messaging = messaging_module
    self._pm: Any | None = None
    self.green_wave_provider = green_wave_provider or green_wave_inputs
    self._period_s = 1.0 / max(1.0, float(publish_hz))
    self._stop = threading.Event()
    self._thread: threading.Thread | None = None
    # Conflict timer (monotonic seconds) for the 2 s GPS-validation window.
    self._conflict_since: float | None = None
    # P3 voice dedup state: same text keeps its sequence, empty text uses 0.
    self._voice_text_last = ""
    self._voice_seq = 0
    self._last_publish_ns = 0
    self.publish_count = 0
    self.last_error: str | None = None

  # ---- parameter reads ---------------------------------------------------- #

  def _params_handle(self) -> Any | None:
    if self._params is not None:
      return self._params
    try:
      from openpilot.common.params import Params

      self._params = Params()
    except Exception:
      return None
    return self._params

  def read_mode_and_switches(self) -> tuple[int, dict[str, bool]]:
    """Read ``NaviArbiterMode`` + every P1-P4 switch (all default off)."""
    switches = {key: False for key in FEATURE_PARAMS}
    params = self._params_handle()
    if params is None:
      return MODE_SINGLE, switches
    try:
      from openpilot.sunnypilot.common.param_read import read_bool
    except Exception:
      return MODE_SINGLE, switches
    mode = MODE_SINGLE
    try:
      raw_mode = params.get(PARAM_ARBITER_MODE, return_default=True)
      if not isinstance(raw_mode, bool):
        parsed = int(raw_mode)
        if parsed in (MODE_DUAL_VOTE, MODE_DUAL_CONSERVATIVE):
          mode = parsed
    except Exception:
      mode = MODE_SINGLE
    for key in FEATURE_PARAMS:
      try:
        switches[key] = bool(read_bool(params, key, False))
      except Exception:
        switches[key] = False
    return mode, switches

  def _all_switches_off(self) -> bool:
    """True when every P0-P4 switch is at its registered default (all off).

    Idle fast path: with nothing switched on, the publisher emits a
    zero-filled frame (publishMonoTimeNanos still ticks, keeping SubMaster
    alive) and never touches ``snapshots_by_source()``, so the default-off
    install pays no per-frame deepcopy or payload build.
    """
    mode, switches = self.read_mode_and_switches()
    if mode != MODE_SINGLE or any(switches.values()):
      return False
    try:
      from openpilot.sunnypilot.common.param_read import read_bool
      params = self._params_handle()
      if params is None:
        return True
      return not bool(read_bool(params, PARAM_DUAL_SOURCE, False))
    except Exception:
      return True

  def _snapshots(self) -> dict[str, dict[str, Any]]:
    if self._snapshots_provider is not None:
      try:
        return dict(self._snapshots_provider() or {})
      except Exception:
        return {}
    if self.receiver is None:
      return {}
    try:
      provider = getattr(self.receiver, "snapshots_by_source", None)
      if callable(provider):
        return dict(provider() or {})
      legacy = getattr(self.receiver, "cereal_snapshot", None)
      if callable(legacy):
        return {SOURCE_TENCENT: dict(legacy() or {})}
    except Exception:
      return {}
    return {}

  # ---- arbitration -------------------------------------------------------- #

  def compute_frame(self, snapshots: dict[str, dict[str, Any]] | None,
                    now_mono: float | None = None,
                    now_ns: int | None = None) -> dict[str, Any]:
    """Arbitrate one frame from per-source snapshots into a fusion payload."""
    now_mono = time.monotonic() if now_mono is None else float(now_mono)
    now_ns = time.monotonic_ns() if now_ns is None else int(now_ns)
    mode, switches = self.read_mode_and_switches()

    payloads: dict[str, dict[str, Any]] = {}
    for source, snapshot in (snapshots or {}).items():
      if not isinstance(snapshot, dict):
        continue
      tag = str(snapshot.get("source_tag") or source)
      try:
        payloads[tag] = build_carrot_navi_payload(snapshot, publish_mono_ns=now_ns)
      except Exception:
        continue
    payloads = {tag: payloads[tag] for tag in _ordered(payloads)}

    live = {tag: payload for tag, payload in payloads.items() if source_live(payload, now_ns)}
    active_sources = 0
    for tag in live:
      active_sources |= SOURCE_BITS.get(tag, 0)

    # Conservative road limit: min over the LIVE sources (0 = absent). This is
    # the same value in every arbitration mode.
    limits = [source_road_limit_kph(payload, now_ns) for payload in live.values()]
    valid_limits = [limit for limit in limits if limit > 0]
    effective_limit = min(valid_limits) if valid_limits else 0

    guidances: dict[str, dict[str, Any]] = {}
    for tag in live:
      guidance = source_guidance(live[tag], now_ns)
      if guidance is not None:
        guidances[tag] = guidance

    primary = _primary_source(list(live))
    effective_mode = MODE_SINGLE
    chosen_source = SOURCE_NONE
    consensus = False
    conflict = False
    conflict_reason = ""
    conflict_since_next = self._conflict_since

    if mode in (MODE_DUAL_VOTE, MODE_DUAL_CONSERVATIVE) and len(live) >= 2:
      effective_mode = mode
      guidance_tags = _ordered(guidances)
      if len(guidance_tags) >= 2:
        tag_a, tag_b = guidance_tags[0], guidance_tags[1]
        agree, reasons = tbt_agreement(guidances[tag_a], guidances[tag_b])
        if agree:
          conflict_since_next = None
          consensus = True
          if mode == MODE_DUAL_VOTE:
            chosen_source = _better_hd_source(guidances, live)
          else:
            chosen_source = _nearer_source(guidances)
        else:
          if self._conflict_since is None:
            conflict_since_next = now_mono
            elapsed = 0.0
          else:
            conflict_since_next = self._conflict_since
            elapsed = max(0.0, now_mono - self._conflict_since)
          conflict = True
          consensus = False
          validated = None
          if elapsed >= TBT_CONFLICT_RESOLVE_S:
            validated = gps_validated_source(guidances, live, _vehicle_fix(live, now_ns), now_ns)
          if validated is not None:
            chosen_source = validated
            suffix = f":gps_validated:{validated}"
          else:
            # Conservative fallback: nearer maneuver, min limit (already taken).
            chosen_source = _nearer_source(guidances)
            suffix = ":conservative"
          conflict_reason = f"{'+'.join(reasons) or 'tbt'}{suffix}"
      elif len(guidance_tags) == 1:
        # Only one source offers a fresh TBT: single-source TBT, no conflict.
        conflict_since_next = None
        consensus = True
        chosen_source = guidance_tags[0]
      else:
        conflict_since_next = None
        consensus = True
        chosen_source = primary
    elif live:
      conflict_since_next = None
      consensus = True
      chosen_source = primary
    else:
      conflict_since_next = None
      consensus = False
      chosen_source = SOURCE_NONE
    self._conflict_since = conflict_since_next

    turn_distance = 0
    turn_type = -1
    if chosen_source in guidances:
      turn_distance = int(guidances[chosen_source]["distanceM"])
      turn_type = int(guidances[chosen_source]["turnType"])

    # ---- P1: merged HD lane state (additive blocking only) ---------------- #
    hd_merge_confidence = 0.0
    hd_merged = False
    hd_usable = False
    hd_left_blocked = False
    hd_right_blocked = False
    hd_lane_count = 0
    hd_cur_lane_idx0 = 0
    if switches[PARAM_HD_MERGE] and live:
      merged = merged_hd_state(live)
      if merged is not None:
        hd_merged = bool(merged.get("usable", False))
        hd_usable = hd_merged
        hd_merge_confidence = max(0.0, min(1.0, _finite(merged.get("confidence"), 0.0)))
        hd_left_blocked = bool(merged.get("leftBlocked", False)) if hd_merged else False
        hd_right_blocked = bool(merged.get("rightBlocked", False)) if hd_merged else False
        hd_lane_count = _clamp_int(merged.get("laneCount", 0), 0, 32767)
        hd_cur_lane_idx0 = _clamp_int(merged.get("curLaneIdx0", 0), -32768, 32767)

    # ---- P1: ETC lane guidance (constraint only) -------------------------- #
    etc_side = 0
    etc_types: list[int] = []
    etc_payload = live.get(chosen_source) if chosen_source != SOURCE_NONE else None
    if switches[PARAM_ETC_GUIDE] and etc_payload is not None:
      lane = etc_payload.get("laneCurrent") or {}
      if _item_fresh(lane.get("meta"), now_ns):
        etc_types = [
          _clamp_int(value, -32768, 32767)
          for value in list(lane.get("etcInfo") or [])[:16]
        ]
        if etc_types:
          etc_side = etc_lane_guide_side(etc_payload, etc_types)

    # ---- P2: green wave (lower-only cap), green start, exit sign ---------- #
    green_wave_target_kph = 0.0
    green_wave_active = False
    if switches[PARAM_GREEN_WAVE] and live:
      try:
        gw_target, gw_active = self.green_wave_provider(live, chosen_source, now_ns)
      except Exception:
        gw_target, gw_active = 0.0, False
      gw_target = _finite(gw_target, 0.0)
      if bool(gw_active) and 0.0 < gw_target <= GREEN_WAVE_MAX_TARGET_KPH:
        green_wave_active = True
        green_wave_target_kph = gw_target
        # Lower-only invariant: when an arbitrated road limit exists, no speed
        # cap field may be published above it.
        if effective_limit > 0:
          green_wave_target_kph = min(green_wave_target_kph, float(effective_limit))

    green_start_trigger = False
    if switches[PARAM_GREEN_START] and chosen_source != SOURCE_NONE:
      traffic = (live.get(chosen_source) or {}).get("trafficSignal") or {}
      meta = traffic.get("meta") or {}
      if bool(meta.get("present", False)) and _item_fresh(meta, now_ns) \
          and bool(traffic.get("visible", False)) \
          and bool(traffic.get("greenValid", False)) and bool(traffic.get("greenOn", False)) \
          and _clamp_int(traffic.get("greenRemainSec"), 0, 999) > 0:
        green_start_trigger = True

    exit_sign_distance_m = 0
    exit_sign_pre_decel_kph = 0.0
    chosen_guidance = guidances.get(chosen_source)
    if switches[PARAM_EXIT_SIGN] and chosen_guidance is not None \
        and int(chosen_guidance["turnType"]) in EXIT_TURN_TYPES:
      exit_sign_distance_m = int(chosen_guidance["distanceM"])
      # The advisory cap is anchored on the arbitrated road limit (never above
      # it, 0 = absent) and only inside the 200 m exit-sign window.
      if 0 < exit_sign_distance_m <= EXIT_SIGN_PRE_DECEL_RANGE_M and effective_limit > 0:
        exit_sign_pre_decel_kph = float(effective_limit)

    # ---- P3: voice text passthrough + crossroad image / toll fee ---------- #
    voice_text = ""
    voice_seq = 0
    if switches[PARAM_VOICE] and chosen_guidance is not None:
      text = str(chosen_guidance.get("mainText", "") or "").strip()[:160]
      if text:
        if text != self._voice_text_last:
          self._voice_text_last = text
          self._voice_seq = 1 if self._voice_seq >= MAX_UINT32 else self._voice_seq + 1
        voice_text = text
        voice_seq = self._voice_seq

    cross_image_code = 0
    cross_image_url = ""
    toll_fee_text = ""
    if switches[PARAM_CROSS_IMAGE] and chosen_source != SOURCE_NONE:
      crossroad = (live.get(chosen_source) or {}).get("crossroad") or {}
      meta = crossroad.get("meta") or {}
      if bool(meta.get("present", False)) and _item_fresh(meta, now_ns) \
          and bool(crossroad.get("visible", False)):
        code = _clamp_int(crossroad.get("imageCode"), 0, 2_147_483_647)
        cross_image_code = code if code > 0 else 0
        cross_image_url = str(crossroad.get("imageUrl", "") or "")[:512]
      # toll_fee_text: no raw field exists in 7714 v2 or 7706 today, so the
      # field deliberately stays empty instead of inventing a fee string.

    # ---- P4: curve learning feed ------------------------------------------ #
    curve_samples = 0
    curve_dist_m = 0.0
    curve_curvature = 0.0
    if switches[PARAM_CURVE_FEED] and chosen_source != SOURCE_NONE:
      curve_samples, curve_dist_m, curve_curvature = curve_feed_inputs(
        live.get(chosen_source) or {}, _vehicle_fix(live, now_ns),
      )

    return {
      "publishMonoTimeNanos": max(0, int(now_ns)),
      "arbiterMode": int(effective_mode),
      "activeSources": int(active_sources & MAX_UINT8),
      "chosenSource": str(chosen_source),
      "consensus": bool(consensus),
      "conflict": bool(conflict),
      "conflictReason": str(conflict_reason)[:96],
      "effectiveRoadLimitKph": _clamp_int(effective_limit, 0, MAX_ROAD_LIMIT_KPH),
      "effectiveTurnDistanceM": _clamp_int(turn_distance, 0, 2_000_000),
      "effectiveTurnType": _clamp_int(turn_type, -1, 100_000, default=-1),
      "hdMergeConfidence": float(hd_merge_confidence),
      "hdMerged": bool(hd_merged),
      "etcLaneGuideSide": int(etc_side),
      "etcLaneTypes": [int(value) for value in etc_types],
      "greenWaveTargetKph": float(green_wave_target_kph),
      "greenWaveActive": bool(green_wave_active),
      "greenStartTrigger": bool(green_start_trigger),
      "exitSignPreDecelKph": float(exit_sign_pre_decel_kph),
      "exitSignDistanceM": _clamp_int(exit_sign_distance_m, 0, 2_000_000),
      "voiceText": voice_text,
      "voiceSeq": int(voice_seq),
      "crossImageCode": int(cross_image_code),
      "crossImageUrl": cross_image_url,
      "tollFeeText": toll_fee_text,
      "curveFeedSamples": _clamp_int(curve_samples, 0, MAX_UINT32),
      "curveFeedDistM": float(max(0.0, curve_dist_m)),
      "curveFeedCurvature": float(max(0.0, min(CURVE_FEED_MAX_CURVATURE, curve_curvature))),
      "hdUsable": bool(hd_usable),
      "hdLeftBlocked": bool(hd_left_blocked),
      "hdRightBlocked": bool(hd_right_blocked),
      "hdLaneCount": int(hd_lane_count),
      "hdCurLaneIdx0": int(hd_cur_lane_idx0),
    }

  # ---- publishing --------------------------------------------------------- #

  def _ensure_pubmaster(self) -> Any:
    if self._pm is not None:
      return self._pm
    if self.messaging is None:
      import openpilot.cereal.messaging as messaging_module

      self.messaging = messaging_module
    self._pm = self.messaging.PubMaster([SERVICE_FUSION])
    return self._pm

  def publish_once(self, now_mono: float | None = None,
                   now_ns: int | None = None) -> dict[str, Any]:
    """Arbitrate and publish one frame; returns the published payload dict."""
    if self._all_switches_off():
      # Default-off zero-impact path: no snapshot read, no payload build.
      payload = self.compute_frame({}, now_mono=now_mono, now_ns=now_ns)
    else:
      payload = self.compute_frame(self._snapshots(), now_mono=now_mono, now_ns=now_ns)
    # publishMonoTimeNanos must be positive and strictly increasing so frame
    # consumers (P4 nav feed) can dedupe on it.
    if payload["publishMonoTimeNanos"] <= self._last_publish_ns:
      payload["publishMonoTimeNanos"] = self._last_publish_ns + 1
    pm = self._ensure_pubmaster()
    message = self.messaging.new_message(SERVICE_FUSION, valid=True)
    message.carrotNaviFusionSP = payload
    pm.send(SERVICE_FUSION, message)
    self._last_publish_ns = int(payload["publishMonoTimeNanos"])
    self.publish_count += 1
    return payload

  def start(self) -> None:
    if self._thread is not None:
      return
    self._stop.clear()
    self._thread = threading.Thread(target=self._run, name="carrot_navi_arbiter", daemon=True)
    self._thread.start()

  def stop(self) -> None:
    self._stop.set()
    thread = self._thread
    if thread is not None:
      thread.join(timeout=1.0)
    self._thread = None

  def _run(self) -> None:
    while not self._stop.is_set():
      started = time.monotonic()
      try:
        self.publish_once()
        self.last_error = None
      except Exception as exc:  # the loop must survive a transient failure
        self.last_error = str(exc)[:256]
      elapsed = time.monotonic() - started
      if self._stop.wait(max(0.0, self._period_s - elapsed)):
        return
