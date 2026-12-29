#!/usr/bin/env python3
"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""


# Index offsets relative to the 1-based currentLane index reported by the
# phone app.  laneCurrent.available is a 0-based List(Int16); a positive value
# means the lane at that index is drivable.
_LEFT_ADJACENT_OFFSET = -1
_RIGHT_ADJACENT_OFFSET = 1

# HD lane match (Tencent probe embedded in `lane_current.value.hd`).
# The lane_current item may keep flowing stale after the app stops refreshing
# it (e.g. guidance ended but the control socket lives on); the HD state is
# only trusted within this window of the publish heartbeat.
HD_LANE_MAX_AGE_S = 2.0
# Below this confidence the probe's own positioning may be on the wrong lane;
# both confidences must clear the bar before the HD state drives anything.
HD_LANE_MIN_CONF = 0.5
# tc-v61 P1 secondary gate: the probe's mRatio (match-confidence ratio) can be
# low even when both confidences pass (e.g. ambiguous lane topology). When the
# App sends lane_ratio and it is below this bar the HD state degrades to the
# plain lane-availability path (advisory-only); a ratio of exactly the bar or
# above keeps full HD blocking. Absent ratio (laneRatioValid False) is the
# pre-P1 App behavior and skips this gate entirely.
HD_LANE_MIN_RATIO = 0.5
# tc-v61 t6-fusion closing check: the probe's HD matched position must agree
# with the vehicle GPS fix, otherwise the probe matched the wrong road/lane
# (tunnel detours, GPS drift). Above this distance the HD state is DROPPED for
# the frame (advisory-only data must never outrun a position contradiction).
HD_MATCH_MAX_DIST_M = 50.0
# Both freshness windows share the lane heartbeat budget: the HD/matched-pos
# and vehicle fixes are only trusted within this window of the publish tick.
HD_MATCH_MAX_AGE_S = HD_LANE_MAX_AGE_S

# Arrow codes used by the App's 7706 `navLaneGuide` array (App field list §2.2).
# Only the left/right family matters for lane blocking: a guide that steers you
# left/right means the opposite adjacent lane is not part of the maneuver.
NAV_LANE_GUIDE_LEFT = frozenset(("L", "SL", "LL"))
NAV_LANE_GUIDE_RIGHT = frozenset(("R", "SR", "RL"))


def _parse_nav_lane_guide(raw) -> list[str]:
  """Decode the 7706 ``navLaneGuide`` payload into arrow codes.

  Accepts a JSON array string (``'["L","SL"]'``) or a comma separated string
  (``"L,SL"``). Anything unparseable yields an empty list, which callers treat
  as "no guidance" (i.e. no blocking) rather than "block everything".
  """
  if raw is None:
    return []
  if isinstance(raw, (bytes, bytearray)):
    try:
      raw = raw.decode("utf-8", errors="ignore")
    except Exception:
      return []
  if isinstance(raw, (list, tuple)):
    items = raw
  else:
    text = str(raw).strip()
    if not text:
      return []
    items = None
    if text[0] == "[":
      try:
        import json
        items = json.loads(text)
      except (TypeError, ValueError):
        items = None
    if items is None:
      items = text.split(",")
  out: list[str] = []
  for item in items:
    code = str(item).strip().strip('"').strip("'").upper()
    if code:
      out.append(code)
  return out


def nav_lane_guide_blocks(nav_lane_guide, declared_count: int = 0) -> tuple[bool, bool]:
  """Derive (left_blocked, right_blocked) from the 7706 ``navLaneGuide`` array.

  Semantics: the array lists the directions the guided lanes allow. When the
  guidance is left-only the right adjacent lane is *not* part of the maneuver,
  and vice versa — so we block the non-guided side. This only ever *adds*
  blocking (a more conservative stance); it never clears a block that the 7714
  lane-availability path already set.

  Returns ``(False, False)`` when there is no usable guidance, so an absent or
  malformed array is a no-op.

  ``declared_count`` is the app's ``navLaneGuideCnt``. A mismatch against the
  decoded length means a truncated payload, which is discarded.
  """
  codes = _parse_nav_lane_guide(nav_lane_guide)
  if not codes:
    return False, False
  if declared_count > 0 and declared_count != len(codes):
    # Truncated / inconsistent payload: trust nothing.
    return False, False

  wants_left = any(c in NAV_LANE_GUIDE_LEFT for c in codes)
  wants_right = any(c in NAV_LANE_GUIDE_RIGHT for c in codes)

  # Straight-only guidance constrains neither side.
  if wants_left == wants_right:
    return False, False

  return (not wants_left, not wants_right)


def _adjacent_lane_available(lane, offset: int) -> bool:
  """Return True if the adjacent lane (relative to currentLane) is available.

  The semantics match CarrotPilot's HUD renderer:
    * currentLane is 1-based.
    * available is a 0-based List(Int16).
    * available[index] > 0 means that lane index is drivable.

  If the message is malformed or the adjacent index is out of range, we
  conservatively report False (treat it as blocked).
  """
  if lane is None:
    return False

  count = int(getattr(lane, "count", 0))
  current_lane = int(getattr(lane, "currentLane", 0))
  available = getattr(lane, "available", None)

  if count <= 0 or current_lane <= 0 or available is None:
    return False

  adjacent_index = current_lane - 1 + offset
  if adjacent_index < 0 or adjacent_index >= count:
    return False
  if adjacent_index >= len(available):
    return False

  return int(available[adjacent_index]) > 0


def _fresh_ahead_lane(carrot_navi):
  """First usable ``laneAhead`` entry (t6-fusion closing, 2a).

  laneAhead was parsed into ``carrotNaviSP.laneAhead`` by carrot_navi_cereal
  but never consumed. It is a lane-availability snapshot for a position AHEAD
  of the car (the next lane group), so it stands in for laneCurrent whenever
  the current-position item is absent or malformed. The gating matches the
  lane_current path: item present, its receipt within ``HD_LANE_MAX_AGE_S`` of
  the publish heartbeat, and the same count/currentLane sanity checks. The
  ahead entries carry no HD/conf/ratio data, so the confidence gates do not
  apply here; the freshness gate is what keeps a stalled stream from blocking.
  """
  if carrot_navi is None:
    return None
  publish_ns = int(getattr(carrot_navi, "publishMonoTimeNanos", 0) or 0)
  if publish_ns <= 0:
    return None
  for lane in (getattr(carrot_navi, "laneAhead", None) or []):
    if lane is None:
      continue
    meta = getattr(lane, "meta", None)
    if meta is None or not bool(getattr(meta, "present", False)):
      continue
    received_ns = int(getattr(meta, "receivedMonoTimeNanos", 0) or 0)
    if received_ns <= 0:
      continue
    age_s = (publish_ns - received_ns) / 1e9
    if age_s < 0 or age_s > HD_LANE_MAX_AGE_S:
      continue
    if int(getattr(lane, "count", 0)) > 0 and int(getattr(lane, "currentLane", 0)) > 0:
      return lane
  return None


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
  """Great-circle distance in metres between two geodetic points."""
  import math
  r = 6371000.0
  phi1, phi2 = math.radians(lat1), math.radians(lat2)
  dphi = math.radians(lat2 - lat1)
  dlambda = math.radians(lon2 - lon1)
  a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
  return 2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _valid_fix(lat, lon) -> bool:
  try:
    lat = float(lat)
    lon = float(lon)
  except (TypeError, ValueError):
    return False
  import math
  if not (math.isfinite(lat) and math.isfinite(lon)):
    return False
  return -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0 and (lat != 0.0 or lon != 0.0)


def hd_lane_state(carrot_navi) -> dict:
  """Extract a validated HD lane-match state from ``carrotNaviSP``.

  Returns a plain dict with ``usable`` plus the raw HD fields, or a dict with
  ``usable: False`` when the HD state is absent, stale, or below the
  confidence bar. Consumers must treat ``leftBlocked``/``rightBlocked`` as
  additive-only blocking; nothing in this tree may clear a block based on HD
  data.

  Freshness: the lane_current item's received time must be within
  ``HD_LANE_MAX_AGE_S`` of the publish heartbeat, so a stalled app item cannot
  keep feeding HD claims after its stream died mid-route. A present-but-low
  ``laneRatio`` (< HD_LANE_MIN_RATIO) additionally downgrades the state to the
  plain availability path; ``ratioGated`` reports that outcome.

  Position cross-check (t6-fusion closing): when the probe reports a matched
  position AND the 7714 vehicle fix is fresh, the two must agree within
  ``HD_MATCH_MAX_DIST_M``. A larger gap means the probe matched the wrong
  road/lane, and the HD state is dropped for the frame (``matchMismatch``).
  An absent/unfresh vehicle fix or ``matchedPosValid=False`` skips the check.
  """
  out = {
    "usable": False, "hd": False, "laneCount": 0, "curLaneIdx0": -1,
    "curLaneNumConf": 0.0, "totalLaneCntConf": 0.0, "slope": 0.0,
    "leftBlocked": False, "rightBlocked": False,
    "laneRatio": 0.0, "laneRatioValid": False, "ratioGated": False,
    "matchDistM": 0.0, "matchMismatch": False,
  }
  if carrot_navi is None:
    return out

  lane_hd = getattr(carrot_navi, "laneHD", None)
  if lane_hd is None or not bool(getattr(lane_hd, "available", False)):
    return out

  # Item-level freshness against the publish heartbeat.
  lane = getattr(carrot_navi, "laneCurrent", None)
  meta = getattr(lane, "meta", None)
  publish_ns = int(getattr(carrot_navi, "publishMonoTimeNanos", 0) or 0)
  received_ns = int(getattr(meta, "receivedMonoTimeNanos", 0) or 0) if meta is not None else 0
  if publish_ns <= 0 or received_ns <= 0:
    return out
  age_s = (publish_ns - received_ns) / 1e9
  if age_s < 0 or age_s > HD_LANE_MAX_AGE_S:
    return out

  lane_count = int(getattr(lane_hd, "laneCount", 0))
  cur_idx = int(getattr(lane_hd, "curLaneIdx0", -1))
  cur_conf = float(getattr(lane_hd, "curLaneNumConf", 0.0))
  total_conf = float(getattr(lane_hd, "totalLaneCntConf", 0.0))
  if lane_count <= 0 or cur_idx < 0 or cur_idx >= lane_count:
    return out
  if cur_conf < HD_LANE_MIN_CONF or total_conf < HD_LANE_MIN_CONF:
    return out

  ratio = float(getattr(lane_hd, "laneRatio", 0.0) or 0.0)
  ratio_valid = bool(getattr(lane_hd, "laneRatioValid", False))
  out["laneRatio"] = ratio
  out["laneRatioValid"] = ratio_valid
  # P1 secondary gate: a present-but-low ratio downgrades the HD state to the
  # plain availability path (advisory-only). Missing ratio never gates.
  if ratio_valid and ratio < HD_LANE_MIN_RATIO:
    out["ratioGated"] = True
    return out

  # t6-fusion closing: matched position vs vehicle GPS consistency. The check
  # runs only when BOTH sides carry a fresh, plausible fix; otherwise it is
  # skipped (absence of evidence never drops the HD state).
  vehicle = getattr(carrot_navi, "vehicle", None)
  vehicle_meta = getattr(vehicle, "meta", None) if vehicle is not None else None
  matched_valid = bool(getattr(lane_hd, "matchedPosValid", False))
  if matched_valid and vehicle is not None and vehicle_meta is not None and \
      bool(getattr(vehicle_meta, "present", False)):
    v_received_ns = int(getattr(vehicle_meta, "receivedMonoTimeNanos", 0) or 0)
    v_age_s = (publish_ns - v_received_ns) / 1e9 if v_received_ns > 0 else -1.0
    matched_lat = getattr(lane_hd, "matchedLatitude", 0.0)
    matched_lon = getattr(lane_hd, "matchedLongitude", 0.0)
    v_lat = getattr(vehicle, "latitude", 0.0)
    v_lon = getattr(vehicle, "longitude", 0.0)
    if 0.0 <= v_age_s <= HD_MATCH_MAX_AGE_S and _valid_fix(v_lat, v_lon) and \
        _valid_fix(matched_lat, matched_lon):
      dist_m = _haversine_m(float(v_lat), float(v_lon), float(matched_lat), float(matched_lon))
      out["matchDistM"] = dist_m
      if dist_m > HD_MATCH_MAX_DIST_M:
        out["matchMismatch"] = True
        return out

  out.update({
    "usable": True,
    "hd": bool(getattr(lane_hd, "hd", False)),
    "laneCount": lane_count,
    "curLaneIdx0": cur_idx,
    "curLaneNumConf": cur_conf,
    "totalLaneCntConf": total_conf,
    "slope": float(getattr(lane_hd, "slope", 0.0)),
    "leftBlocked": bool(getattr(lane_hd, "leftBlocked", False)),
    "rightBlocked": bool(getattr(lane_hd, "rightBlocked", False)),
  })
  return out


# ----------------------------------------------------------------------------------
# tc-v61 P1: dual-source HD confidence merge + ETC lane guidance.
# Everything below is additive-only blocking: it may set a blocked flag, never
# clear one, and never initiates a lane change.
# ----------------------------------------------------------------------------------

ETC_GUIDE_SIDE_NONE = 0
ETC_GUIDE_SIDE_LEFT_BLOCKED = 1
ETC_GUIDE_SIDE_RIGHT_BLOCKED = 2
# A positive per-lane Int16 code in etcInfo / etcLaneTypes marks an ETC lane.
# NOTE (pending verification against live probe data): the exact code table is
# not documented in this tree, so only "positive == ETC" is assumed and any
# non-positive or non-integer entry counts as "not ETC". The code table is
# UNVERIFIED: if real hardware used a different encoding (e.g. 1 = non-ETC),
# this guidance would block the opposite side. Worst case is one extra
# conservative block (never a cleared block, never a lane change), and the
# gate is default-off until the table is confirmed on live data.
ETC_LANE_MIN_CODE = 1


def _int16_items(raw) -> list[int]:
  """Coerce a capnp ``List(Int16)`` reader or Python sequence into plain ints."""
  if raw is None or isinstance(raw, (str, bytes, bytearray)):
    return []
  try:
    items = list(raw)
  except TypeError:
    return []
  out: list[int] = []
  for item in items:
    if isinstance(item, bool):
      out.append(0)
      continue
    try:
      out.append(int(item))
    except (TypeError, ValueError):
      out.append(0)
  return out


def _etc_lane_flags(raw) -> list[bool]:
  """Per-lane ETC designation: True when that lane's code marks an ETC lane."""
  return [code >= ETC_LANE_MIN_CODE for code in _int16_items(raw)]


def etc_lane_block_side(etc_info, current_lane, etc_lane_types=None) -> int:
  """Return the non-ETC side to block: 0 none, 1 left blocked, 2 right blocked.

  ``etc_info`` is the 7714 ``laneCurrent.etcInfo`` per-lane code array and
  ``etc_lane_types`` the fusion-state ``etcLaneTypes`` equivalent (taken first
  when it carries entries). ``current_lane`` is the **1-based**
  ``laneCurrent.currentLane`` index (same convention as
  ``_adjacent_lane_available``), not the 0-based HD ``curLaneIdx0``.

  Semantics mirror ``nav_lane_guide_blocks``: when the ETC lane sits on one side
  of the current lane, the opposite (non-ETC) side is the side we must not
  change into. Anything ambiguous — already on an ETC lane, ETC lanes on both
  sides, no ETC lane at all, index out of range, missing data — yields 0 so the
  guidance stays inert instead of guessing.
  """
  flags = _etc_lane_flags(etc_lane_types)
  if not flags:
    flags = _etc_lane_flags(etc_info)
  if not flags:
    return ETC_GUIDE_SIDE_NONE
  if isinstance(current_lane, bool):
    return ETC_GUIDE_SIDE_NONE
  try:
    lane_1based = int(current_lane)
  except (TypeError, ValueError):
    return ETC_GUIDE_SIDE_NONE
  if lane_1based <= 0 or lane_1based > len(flags):
    return ETC_GUIDE_SIDE_NONE
  cur_idx0 = lane_1based - 1
  if flags[cur_idx0]:
    # Already on an ETC lane: staying put is the guided maneuver.
    return ETC_GUIDE_SIDE_NONE
  etc_left = any(flags[:cur_idx0])
  etc_right = any(flags[cur_idx0 + 1:])
  if etc_left == etc_right:
    # Either no ETC lane at all, or ETC lanes on both sides (no single side).
    return ETC_GUIDE_SIDE_NONE
  # ETC lane on the right -> block the left (non-ETC) side, and vice versa.
  return ETC_GUIDE_SIDE_LEFT_BLOCKED if etc_right else ETC_GUIDE_SIDE_RIGHT_BLOCKED


def _hd_source_confidence(state: dict) -> float:
  """Per-source HD confidence: curLaneNumConf * totalLaneCntConf * ratio.

  The laneRatio factor only applies when the App actually sent a valid ratio
  (``laneRatioValid``); an absent ratio is neutral (1.0), matching the
  ``hd_lane_state`` ratio gate.
  """
  cur_conf = float(state.get("curLaneNumConf", 0.0) or 0.0)
  total_conf = float(state.get("totalLaneCntConf", 0.0) or 0.0)
  if bool(state.get("laneRatioValid", False)):
    ratio = max(0.0, min(1.0, float(state.get("laneRatio", 0.0) or 0.0)))
  else:
    ratio = 1.0
  return cur_conf * total_conf * ratio


def _hd_source_participates(state) -> bool:
  """True when an ``hd_lane_state()`` result may join the HD merge."""
  if not isinstance(state, dict):
    return False
  if not bool(state.get("usable", False)):
    return False
  # A position contradiction or a ratio-gated probe reading never feeds the
  # merged HD state.
  if bool(state.get("matchMismatch", False)) or bool(state.get("ratioGated", False)):
    return False
  lane_count = int(state.get("laneCount", 0) or 0)
  cur_idx = int(state.get("curLaneIdx0", -1))
  if lane_count <= 0 or cur_idx < 0 or cur_idx >= lane_count:
    return False
  # Defensive re-check of the confidence bar for hand-built state dicts.
  if float(state.get("curLaneNumConf", 0.0) or 0.0) < HD_LANE_MIN_CONF:
    return False
  if float(state.get("totalLaneCntConf", 0.0) or 0.0) < HD_LANE_MIN_CONF:
    return False
  return True


def merge_hd_lane_states(states: list[dict]) -> dict:
  """Merge several ``hd_lane_state()`` results into a single HD lane state.

  Per-source confidence is
  ``curLaneNumConf * totalLaneCntConf * (laneRatio if laneRatioValid else 1.0)``.
  The highest-confidence participating source supplies ``laneCount`` /
  ``curLaneIdx0`` / ``slope``, while ``leftBlocked`` / ``rightBlocked`` are
  OR-ed across ALL participating sources: the merge may only add blocking, it
  can never clear a block that a lower-confidence source reported.

  Sources that are unusable, carry ``matchMismatch`` (probe matched position
  contradicted the vehicle fix) or ``ratioGated`` (present-but-low laneRatio)
  are dropped from the merge entirely. Returns the same key shape as
  ``hd_lane_state()`` plus ``confidence`` (winning source confidence; 0.0 when
  nothing participates) and ``sourceCount``.
  """
  out = {
    "usable": False, "hd": False, "laneCount": 0, "curLaneIdx0": -1,
    "curLaneNumConf": 0.0, "totalLaneCntConf": 0.0, "slope": 0.0,
    "leftBlocked": False, "rightBlocked": False,
    "laneRatio": 0.0, "laneRatioValid": False, "ratioGated": False,
    "matchDistM": 0.0, "matchMismatch": False,
    "confidence": 0.0, "sourceCount": 0,
  }
  participating: list[tuple[float, dict]] = []
  for state in (states or ()):
    if _hd_source_participates(state):
      participating.append((_hd_source_confidence(state), state))
  if not participating:
    return out

  # Additive-only: every participating source's blocks survive the merge.
  left_blocked = any(bool(state.get("leftBlocked", False)) for _, state in participating)
  right_blocked = any(bool(state.get("rightBlocked", False)) for _, state in participating)
  best_conf, best = max(participating, key=lambda item: item[0])

  out.update({
    "usable": True,
    "hd": bool(best.get("hd", False)),
    "laneCount": int(best.get("laneCount", 0)),
    "curLaneIdx0": int(best.get("curLaneIdx0", -1)),
    "curLaneNumConf": float(best.get("curLaneNumConf", 0.0) or 0.0),
    "totalLaneCntConf": float(best.get("totalLaneCntConf", 0.0) or 0.0),
    "slope": float(best.get("slope", 0.0) or 0.0),
    "leftBlocked": left_blocked,
    "rightBlocked": right_blocked,
    "laneRatio": float(best.get("laneRatio", 0.0) or 0.0),
    "laneRatioValid": bool(best.get("laneRatioValid", False)),
    "confidence": best_conf,
    "sourceCount": len(participating),
  })
  return out


# Lazy module-level Params handle for the two P1 gates. Fail-safe: when Params
# cannot be imported (offline workstation / stripped checkout) both gates read
# as False, i.e. the registered default-off behavior.
_PARAMS_HANDLE = None


def _read_bool_param(key: str) -> bool:
  """Read a registered BOOL param; any failure yields False (feature off).

  No permanent failure latch: a transient Params error only disables the gate
  for this call, so a later successful read can still turn the feature on.
  """
  global _PARAMS_HANDLE
  from openpilot.sunnypilot.common.param_read import read_bool
  try:
    if _PARAMS_HANDLE is None:
      from openpilot.common.params import Params
      _PARAMS_HANDLE = Params()
    return read_bool(_PARAMS_HANDLE, key, False)
  except Exception:
    return False


def merge_carrot_navi_lanes(CS_SP, carrot_navi, nav_lane_guide=None, nav_lane_guide_cnt: int = 0,
                            use_nav_lane_guide: bool = False, fusion_state=None,
                            hd_states: list[dict] | None = None,
                            hd_confidence_merge: bool | None = None,
                            etc_lane_guide: bool | None = None) -> None:
  """Merge Carrot navigation lane hints into carStateSP.

  Three Carrot sources feed the SAME pair of flags, so there is only one lane
  blocking decision in the tree:

    * **7714** ``carrotNaviSP.laneCurrent.available`` — per-lane availability.
    * **7714 HD** ``carrotNaviSP.laneHD`` — Tencent-probe HD lane match
      (embedded in the ``lane_current`` JSON as ``hd``); additive-only.
    * **7706** ``navLaneGuide`` / ``navLaneGuideCnt`` — the guided-lane arrow
      codes (App field list §2.2), folded in only when
      ``CarrotNavLaneGuideBlockEnabled`` is on.

  A blocked adjacent lane means we should not initiate a lane change toward that
  side based on navigation data alone.

  Every source may only *add* blocking. The 7706 guidance, the merged HD state
  and the P1 ETC side are OR-ed on top of the 7714 result, so none of them can
  ever clear a block another source reported.

  P1 extensions (both default off; ``None`` reads the registered param):

    * ``hd_confidence_merge`` (``CarrotNavHdConfidenceMergeEnabled``): replace
      the single ``hd_lane_state`` with ``merge_hd_lane_states`` over the
      primary state plus ``hd_states`` (other sources' ``hd_lane_state()``
      results).
    * ``etc_lane_guide`` (``CarrotNavEtcLaneGuideEnabled``) together with
      ``fusion_state`` exposing ``etcLaneGuideSide``: OR that side's block onto
      the non-ETC lane.

  Args:
    CS_SP: Mutable carStateSP struct (``Custom.CarStateSP``).
    carrot_navi: ``carrotNaviSP`` struct (``Custom.CarrotNaviStateSP``), or None.
    nav_lane_guide: raw 7706 ``navLaneGuide`` payload (JSON array or CSV string).
    nav_lane_guide_cnt: 7706 ``navLaneGuideCnt``; used to reject truncated arrays.
    use_nav_lane_guide: gate for the 7706 contribution (killswitch, default off).
    fusion_state: ``carrotNaviFusionSP`` reader (or None); adds ``etcLaneGuideSide``.
    hd_states: additional per-source ``hd_lane_state()`` results to merge with the
      primary state when ``hd_confidence_merge`` is on.
    hd_confidence_merge: gate for the dual-source HD confidence merge.
    etc_lane_guide: gate for the ETC lane-guidance block.
  """
  guide_left = guide_right = False
  if use_nav_lane_guide:
    guide_left, guide_right = nav_lane_guide_blocks(nav_lane_guide, nav_lane_guide_cnt)

  # P1 gates default to the registered (off) params so existing callers behave
  # exactly as before when they pass nothing.
  if hd_confidence_merge is None:
    hd_confidence_merge = _read_bool_param("CarrotNavHdConfidenceMergeEnabled")
  if etc_lane_guide is None:
    etc_lane_guide = _read_bool_param("CarrotNavEtcLaneGuideEnabled")

  hd_state = hd_lane_state(carrot_navi)
  if hd_confidence_merge:
    # Primary carrot_navi HD state plus any extra per-source states.
    hd_state = merge_hd_lane_states([hd_state] + list(hd_states or ()))
  hd_usable = bool(hd_state["usable"])
  hd_left = bool(hd_state["leftBlocked"]) if hd_usable else False
  hd_right = bool(hd_state["rightBlocked"]) if hd_usable else False

  # P1 ETC lane guidance (constraint only): the fusion arbiter publishes which
  # side the non-ETC lane is on; consumed only while its gate is on.
  etc_left = etc_right = False
  if etc_lane_guide and fusion_state is not None:
    try:
      etc_side = int(getattr(fusion_state, "etcLaneGuideSide", ETC_GUIDE_SIDE_NONE) or 0)
    except (TypeError, ValueError):
      etc_side = ETC_GUIDE_SIDE_NONE
    etc_left = etc_side == ETC_GUIDE_SIDE_LEFT_BLOCKED
    etc_right = etc_side == ETC_GUIDE_SIDE_RIGHT_BLOCKED

  guide_block = guide_left or guide_right or etc_left or etc_right

  if carrot_navi is None:
    CS_SP.carrotLaneValid = guide_block
    CS_SP.carrotLeftLineBlocked = guide_left or etc_left
    CS_SP.carrotRightLineBlocked = guide_right or etc_right
    return

  lane = getattr(carrot_navi, "laneCurrent", None)
  meta = getattr(lane, "meta", None)
  present = bool(getattr(meta, "present", False)) if meta is not None else False
  count = int(getattr(lane, "count", 0)) if lane is not None else 0
  current_lane = int(getattr(lane, "currentLane", 0)) if lane is not None else 0

  valid = present and count > 0 and current_lane > 0
  # t6-fusion closing (2a): when the current-position lane item is absent or
  # malformed, the laneAhead snapshot (next lane group, same freshness gate)
  # stands in for the availability lookup. Purely additive: if laneCurrent is
  # valid it stays authoritative and laneAhead is ignored.
  if not valid:
    ahead = _fresh_ahead_lane(carrot_navi)
    if ahead is not None:
      lane = ahead
      valid = True
  # The guide path has no lane-count data, so it counts as valid on its own when
  # it produced a block; otherwise consumers would ignore the flags entirely.
  # The HD path has explicit blocking claims of its own and joins the same
  # additive rule: HD may only add blocking, never clear one.
  CS_SP.carrotLaneValid = valid or guide_block or hd_usable

  left_blocked = False
  right_blocked = False
  if valid:
    left_blocked = not _adjacent_lane_available(lane, _LEFT_ADJACENT_OFFSET)
    right_blocked = not _adjacent_lane_available(lane, _RIGHT_ADJACENT_OFFSET)

  CS_SP.carrotLeftLineBlocked = left_blocked or guide_left or hd_left or etc_left
  CS_SP.carrotRightLineBlocked = right_blocked or guide_right or hd_right or etc_right

