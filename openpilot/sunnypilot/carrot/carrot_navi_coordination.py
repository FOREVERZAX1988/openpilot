#!/usr/bin/env python3
"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""


# Navigation-driven lane-change coordination (P3, constraint-only v1).
#
# This module implements the "导航与超车统一协调" family of the Tencent-probe
# lane fusion feature set. Design constraints (agreed with the safety review):
#
#   * It may only BLOCK lane changes; it never initiates one. Initiating stays
#     with the driver / existing ATC machinery.
#   * Every effect is gated behind the ``CarrotNavLaneCoordination`` param
#     (default off) and silently inert without a live navigation guidance.
#   * The HD lane-match blocking (probe leftBlocked/rightBlocked) already joins
#     the additive pipeline through carrot_navi_fusion.merge_carrot_navi_lanes;
#     this module adds the guidance-side constraints that the lane-availability
#     data cannot express.
#
# Rules (v1):
#   1. "出口前停止超车、提前收敛" — while an exit / fork / turn maneuver is
#      being guided within EXIT_CONSTRAINT_RANGE_M, lane changes AWAY from the
#      exit side are blocked. Lane changes toward the exit side stay allowed
#      (the driver still needs to get onto the ramp lane).
#   2. "路线变化后自动撤销旧任务" — an absent / changed atcType clears the
#      constraint on the next update; no state is retained across maneuvers.
#
# "超车后有条件回到路线所需车道" and "分阶段跨多条车道" are NOT implemented
# here on purpose: both require initiating lane changes from navigation data,
# which is a control-law change that must go through a dedicated safety review.

# The guidance distance at which away-from-exit lane changes start being
# blocked. Beyond this the maneuver is too far to justify constraining the
# driver's overtaking choices.
EXIT_CONSTRAINT_RANGE_M = 800

# Safety review C3: the constraint must die when the navigation stream stalls.
# The publish heartbeat runs at ~2 Hz; this window covers a full heartbeat
# dropout, after which the coordinator goes inert until fresh data arrives.
NAV_COORD_MAX_AGE_S = 2.0

# atcType is published on carrotManSP by carrot_serv (carrot_serv.py
# update_auto_turn): raw types carry a " prepare" suffix while armed-but-not-
# active, and active turns get an "atc " prefix ("atc left" / "atc right").
_ATC_TYPE_SUFFIX = " prepare"
_ATC_TYPE_PREFIX = "atc "


def normalize_atc_direction(atc_type: str) -> str:
  """Reduce an atcType string to 'left' / 'right' / '' (no lateral intent)."""
  text = str(atc_type or "").strip().lower()
  if not text or text in ("none", "straight"):
    return ""
  if text.endswith(_ATC_TYPE_SUFFIX):
    text = text[: -len(_ATC_TYPE_SUFFIX)]
  if text.startswith(_ATC_TYPE_PREFIX):
    text = text[len(_ATC_TYPE_PREFIX):]
  if "left" in text:
    return "left"
  if "right" in text:
    return "right"
  return ""


import time


# P1 ETC lane-guidance overlay. The side constants mirror the fusion-state
# ``etcLaneGuideSide`` encoding (0 none / 1 left blocked / 2 right blocked). The
# caller owns the ``CarrotNavEtcLaneGuideEnabled`` gate and passes 0 while the
# gate is off, so this module never reads a second param (the 1 Hz throttled
# param surface stays exactly ``CarrotNavLaneCoordination``).
ETC_BLOCK_SIDE_NONE = 0
ETC_BLOCK_SIDE_LEFT = 1
ETC_BLOCK_SIDE_RIGHT = 2


def apply_etc_block(block_left: bool, block_right: bool,
                    etc_block_side: int = ETC_BLOCK_SIDE_NONE) -> tuple[bool, bool]:
  """OR an ETC-guided non-ETC-side block onto an existing lane constraint.

  Additive only: it can set a side that was open, never clear one that was
  already blocked. Side 0 / an unknown value returns the input unchanged.
  """
  block_left, block_right = bool(block_left), bool(block_right)
  if isinstance(etc_block_side, bool):
    return block_left, block_right
  try:
    side = int(etc_block_side or ETC_BLOCK_SIDE_NONE)
  except (TypeError, ValueError):
    return block_left, block_right
  if side == ETC_BLOCK_SIDE_LEFT:
    block_left = True
  elif side == ETC_BLOCK_SIDE_RIGHT:
    block_right = True
  return block_left, block_right


class CarrotNaviLaneCoordinator:
  """Pure function object: navigation guidance -> (block_left, block_right).

  ``update`` runs at the modeld DH.update rate (20 Hz, DT_MDL) and must stay
  cheap: it reads at most two capnp attributes plus the cached param state.
  Param refresh is throttled internally to 1 Hz.
  """

  def __init__(self, params=None):
    self._params = params
    self._enabled = False
    self._param_read_t = 0.0
    # Safety review C3: track the navigation stream's publish heartbeat. The
    # publisher emits at ~2 Hz (PUBLISH_HEARTBEAT_SECONDS); if no new publish
    # timestamp is seen for NAV_COORD_MAX_AGE_S the stream is considered dead
    # and the constraint goes inert until fresh data resumes.
    self._last_publish_ns = 0
    self._last_publish_mono = 0.0
    # tc-v61 P3: route-change revocation. A route re-plan / session change
    # (see _route_identity) ends the old maneuver task: the direction armed at
    # the change is suppressed until atcType changes (a new maneuver is armed)
    # or disappears. NOTE: carrotNaviSP.generation is the receiver's state
    # tick (bumped on every App item update), NOT a route generation — keying
    # revocation on it revoked the constraint on every publish (≈3 Hz), which
    # disabled the feature entirely.
    self._last_route_identity = None
    self._revoked_direction = ""

  def _read_param(self) -> bool:
    if self._params is None:
      try:
        from openpilot.common.params import Params
        self._params = Params()
      except Exception:
        return False
    try:
      # Registered default (params_keys.h) wins when the key was never stored,
      # so lateral guidance is on out of the box; an explicit stored "0" wins.
      return bool(self._params.get("CarrotNavLaneCoordination", return_default=True))
    except Exception:
      return False

  def update_params(self) -> None:
    self._enabled = self._read_param()

  def update(self, carrot_navi, atc_type: str, dt: float,
             etc_block_side: int = ETC_BLOCK_SIDE_NONE) -> tuple[bool, bool]:
    """Return (block_left, block_right) for the current guidance state.

    Args:
      carrot_navi: ``carrotNaviSP`` reader (or None) — provides the guidance
        distance used to scope the constraint window.
      atc_type: ``carrotManSP.atcType`` (or "" when carrot_man is absent).
      dt: seconds since the previous update, used to throttle param reads.
      etc_block_side: additive ETC lane-guidance block side (0 none, 1 left
        blocked, 2 right blocked). The caller already applied the
        ``CarrotNavEtcLaneGuideEnabled`` gate; this method only ORs the side
        onto the exit-convergence constraint and never clears a block.
    """
    self._param_read_t += dt
    if self._param_read_t >= 1.0:
      self._param_read_t = 0.0
      self.update_params()
    if not self._enabled:
      return False, False
    block_left, block_right = self._exit_constraint(carrot_navi, atc_type)
    return apply_etc_block(block_left, block_right, etc_block_side)

  def _exit_constraint(self, carrot_navi, atc_type: str) -> tuple[bool, bool]:
    """Exit-convergence lane constraint (v1/P3 rules, unchanged)."""
    direction = normalize_atc_direction(atc_type)

    # P3 route-change revocation: a different route identity while a direction
    # is armed revokes that direction's constraint (route changed → old task
    # dead) until atcType changes or disappears. Fail-safe: revoking only ever
    # *removes* a constraint, it never adds one.
    route_identity = self._route_identity(carrot_navi)
    if self._last_route_identity is None:
      self._last_route_identity = route_identity
    elif route_identity != self._last_route_identity:
      self._last_route_identity = route_identity
      self._revoked_direction = direction
    if not direction:
      self._revoked_direction = ""
      return False, False
    if self._revoked_direction:
      if direction == self._revoked_direction:
        return False, False
      self._revoked_direction = ""  # a different (re-armed) direction ends the revocation

    # C3 freshness gate: a stalled carrotNaviSP publisher must not keep
    # feeding lane-change constraints after its stream died mid-route.
    # Stage 1 note: without any carrotNaviSP publisher (phone/navd-only
    # navigation) there is no heartbeat to watch; the constraint then tracks
    # the carrotManSP atcType, which modeld re-reads every frame, so a stale
    # direction clears itself at the source.
    publish_ns = int(getattr(carrot_navi, "publishMonoTimeNanos", 0) or 0)
    if publish_ns > 0:
      now_mono = time.monotonic()
      if publish_ns != self._last_publish_ns:
        self._last_publish_ns = publish_ns
        self._last_publish_mono = now_mono
      elif now_mono - self._last_publish_mono > NAV_COORD_MAX_AGE_S:
        return False, False

    distance_m = self._guidance_distance(carrot_navi)
    if distance_m is None:
      # Stage 1 (phone/navd-only navigation) has no carrotNaviSP guidance
      # blocks; the exit constraint then scopes itself by the ATC arming
      # lifecycle instead: carrot_serv only keeps a fork/off-ramp atcType
      # armed inside its start window (<= ~550 m, well under
      # EXIT_CONSTRAINT_RANGE_M), and the constraint clears the moment the
      # maneuver disappears, so the block cannot outlive the guidance.
      distance_m = 0.0
    if distance_m > EXIT_CONSTRAINT_RANGE_M:
      return False, False

    # Block the side away from the exit; the exit side stays open.
    return direction == "right", direction == "left"

  @staticmethod
  def _route_identity(carrot_navi) -> tuple[str, bool, int]:
    """Stable identity of the planned route (NOT the per-update state tick).

    ``carrotNaviSP.generation`` is the receiver's state counter and bumps on
    every App item update, so it cannot detect a route change. This identity
    only moves when the map session restarts (``sessionId``), a route
    appears/disappears (``route.meta.present``), or the planned total
    distance changes (a re-plan).
    """
    if carrot_navi is None:
      return "", False, 0
    session = str(getattr(carrot_navi, "sessionId", "") or "")
    route = getattr(carrot_navi, "route", None)
    meta = getattr(route, "meta", None) if route is not None else None
    present = bool(getattr(meta, "present", False)) if meta is not None else False
    total = int(getattr(route, "totalDistanceM", 0) or 0) if route is not None else 0
    return session, present, total

  @staticmethod
  def _guidance_distance(carrot_navi) -> float | None:
    """Closest upcoming guided-maneuver distance, or None when unknown."""
    if carrot_navi is None:
      return None
    distances = []
    for name in ("guidanceNext", "guidanceCurrent"):
      guidance = getattr(carrot_navi, name, None)
      if guidance is None:
        continue
      meta = getattr(guidance, "meta", None)
      if meta is None or not bool(getattr(meta, "present", False)):
        continue
      distance_m = int(getattr(guidance, "distanceM", 0) or 0)
      if distance_m > 0:
        distances.append(distance_m)
    return min(distances) if distances else None


# ----------------------------------------------------------------------------------
# tc-v61 P2/P3 extensions: route-generation revocation, consecutive-turn and
# arrival advisories. All display/advisory-only or constraint-revoking; nothing
# here initiates a lane change (that stays P4 behind a dedicated safety review).
# ----------------------------------------------------------------------------------

# Consecutive-turn advisory ("连续转弯提前准备"): both the active and the next
# maneuver are turns/rotaries and the next one is within this range, so the
# driver should prepare early instead of reacting to each turn separately.
CONSECUTIVE_TURN_NEXT_RANGE_M = 400

# Arrival advisory ("终点附近到达辅助"): one-shot reminder when the remaining
# route distance first enters this window. Reminder only — no auto slowdown.
ARRIVAL_ADVISE_RANGE_M = 500

# Turn-family maneuver kinds from the carrot turn-code table
# (carrot_serv.NAV_TYPE_MAPPING). Forks / off-ramps are covered by the
# navExitAhead exit-convergence advisory and deliberately excluded here.
TURN_FAMILY = frozenset(("turn", "rotary"))

# The carrot turn-code table lives in carrot_serv (NAV_TYPE_MAPPING). The
# import is guarded so this module stays offline-executable (Windows test
# workstation): without it every code classifies as unknown and the advisory
# is fail-inert instead of wrong.
try:
  from openpilot.sunnypilot.carrot.carrot_serv import NavTypeMapper
except Exception:  # pragma: no cover - offline test workstation only
  NavTypeMapper = None


def navi_turn_family(turn_type: int) -> str:
  """Maneuver kind for a guidance ``turnType`` code ("" when unknown/invalid).

  Forks / off-ramps are excluded (they belong to the navExitAhead advisory);
  unknown codes yield "" so callers degrade to inert, never to wrong.
  """
  if not isinstance(turn_type, (int, float)) or isinstance(turn_type, bool):
    return ""
  if NavTypeMapper is None:
    return ""
  try:
    maneuver, _modifier, _xturn = NavTypeMapper.resolve(int(turn_type))
  except Exception:
    return ""
  return maneuver if maneuver in TURN_FAMILY else ""


def is_consecutive_turns(current_turn_type: int, next_turn_type: int,
                         next_distance_m: int) -> bool:
  """True when the active AND the upcoming maneuver are both turns/rotaries
  and the upcoming one is close enough to warrant early preparation.

  Pure function: unknown turn codes (custom App, future probe semantics)
  yield False, so the advisory simply stays off instead of misfiring.
  """
  if not navi_turn_family(current_turn_type):
    return False
  if not navi_turn_family(next_turn_type):
    return False
  return 0 < int(next_distance_m) <= CONSECUTIVE_TURN_NEXT_RANGE_M


# Hysteresis on the advisory range gates: a one-shot advisory re-arms only
# once its condition clears past the range by this margin, so GNSS jitter
# around the boundary cannot flap the alert on and off.
EXIT_REARM_MARGIN_M = 100
CONSECUTIVE_TURN_REARM_MARGIN_M = 100
ARRIVAL_REARM_MARGIN_M = 100


class NavAdvisoryLatch:
  """Rising-edge latches for the four display-only navigation advisories.

  Each ``update_*`` returns True only on the rising edge of its condition
  (the caller adds the corresponding event). One-shot semantics are
  level-driven: the latch re-arms when the condition clears (with a small
  hysteresis margin on range gates).

  IMPORTANT: this deliberately does NOT use ``carrotNaviSP.generation``.
  That field is the receiver's state tick — it bumps on every App item update
  (~3 Hz on device), so treating a flip as "route changed" re-armed every
  advisory on every publish and made e.g. navArrivalSoon re-fire for as long
  as the car sat at the destination.
  """

  def __init__(self):
    self._exit_alerted = False
    self._turns_alerted = False
    self._arrival_alerted = False
    self._hd_prev = False
    self._downgrade_alerted = False

  def update_exit(self, nav_direction: str, nav_distance: float | None) -> bool:
    """Exit-convergence advisory (navExitAhead), one-shot per approach."""
    exit_soon = bool(nav_direction) and nav_distance is not None and nav_distance <= EXIT_CONSTRAINT_RANGE_M
    if exit_soon:
      if self._exit_alerted:
        return False
      self._exit_alerted = True
      return True
    if not nav_direction or (nav_distance is not None and nav_distance > EXIT_CONSTRAINT_RANGE_M + EXIT_REARM_MARGIN_M):
      self._exit_alerted = False
    return False

  def update_turns(self, cur_present: bool, nxt_present: bool,
                   cur_turn_type: int, nxt_turn_type: int, next_distance_m: int) -> bool:
    """Consecutive-turns advisory (navConsecutiveTurns), one-shot per pair."""
    consecutive = (cur_present and nxt_present and is_consecutive_turns(
      cur_turn_type, nxt_turn_type, next_distance_m))
    if consecutive:
      if self._turns_alerted:
        return False
      self._turns_alerted = True
      return True
    pair_clear = (
      not (cur_present and nxt_present)
      or next_distance_m <= 0
      or next_distance_m > CONSECUTIVE_TURN_NEXT_RANGE_M + CONSECUTIVE_TURN_REARM_MARGIN_M
      or not navi_turn_family(cur_turn_type)
      or not navi_turn_family(nxt_turn_type)
    )
    if pair_clear:
      self._turns_alerted = False
    return False

  def update_arrival(self, guidance_active: bool, route_present: bool, remaining_m: int) -> bool:
    """Arrival advisory (navArrivalSoon), one-shot per approach."""
    remaining = int(remaining_m or 0)
    arrival_soon = bool(guidance_active) and bool(route_present) and 0 < remaining <= ARRIVAL_ADVISE_RANGE_M
    if arrival_soon:
      if self._arrival_alerted:
        return False
      self._arrival_alerted = True
      return True
    if (not guidance_active) or (not route_present) or remaining <= 0 \
        or remaining > ARRIVAL_ADVISE_RANGE_M + ARRIVAL_REARM_MARGIN_M:
      self._arrival_alerted = False
    return False

  def update_lane_hd(self, hd_available: bool, hd: bool) -> bool:
    """HD→SD downgrade advisory (navLaneDowngrade), one-shot per HD spell."""
    if not hd_available:
      self._hd_prev = False
      self._downgrade_alerted = False
      return False
    fired = False
    if self._hd_prev and not hd and not self._downgrade_alerted:
      self._downgrade_alerted = True
      fired = True
    elif hd:
      self._downgrade_alerted = False
    self._hd_prev = bool(hd)
    return fired
