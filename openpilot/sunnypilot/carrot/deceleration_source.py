"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
"""Deceleration-reason taxonomy for the carrot speed sources.

Ported from CarrotPilot's ``selfdrive/carrot/deceleration_source.py``. This fork
publishes ``carrotManSP.desiredSource`` with exactly the same labels upstream uses
(``atc``/``atc2``/``sdi``-family/``hda``/``hda_bump``/``hda_section``/``road``/
``route``/``school``/``vturn``), but had no mapping from those internal labels to
something a driver can read. The webui printed the raw token; these helpers turn
it into a reason plus a colour class.

Kept as a module rather than inline constants so the taxonomy has one home: the
label set is shared by the display, the diagnostics and any future consumer.
"""

# Sources driven by the phone/navigation app rather than the car's own CAN.
EXTERNAL_NAVI_SOURCES = frozenset((
  "cam", "section", "bump", "police", "waze", "road", "atc", "atc2", "route",
  # This fork's alias for the phone's speed-camera advisory; upstream calls it "cam".
  "sdi",
))
# Sources derived from the vehicle's own navigation CAN (Hyundai 0x4BE family).
# hda_curve / hda_ramp / hda_atc are the curve, ramp and turn advisories carried
# on that CAN; they keep the vehicle-navi colour (3) even though their driver
# labels are curve / ramp / turn (cp deceleration_source.py parity).
VEHICLE_NAVI_SOURCES = frozenset(("hda", "hda_section", "hda_bump", "hda_curve", "hda_ramp", "hda_atc", "school"))

DECELERATION_SOURCE_LABELS = {
  "cam": "cam",
  "section": "section",
  "bump": "bump",
  "police": "police",
  "waze": "waze",
  "road": "road",
  "atc": "turn",
  "atc2": "turn",
  "route": "route",
  "hda": "cam",
  "hda_section": "section",
  "hda_bump": "bump",
  # cp's exact label set: maneuver_presentation() refines hda_atc into
  # turn/fork/uturn from xTurnInfo; this table is the coarse fallback for the
  # other consumers (capnp desiredSourceLabel, web bridge).
  "hda_curve": "curve",
  "hda_ramp": "ramp",
  "hda_atc": "atc",
  "school": "school",
  "gas": "gas",
  "vturn": "vturn",
  "model": "model",
  "turn": "turn",
  # This fork's own display-only tokens, assigned directly to `desired_source` in
  # carrot_serv's cruise-advisory chain (sdi -> turn -> limit). Upstream expresses
  # the same three cases through the speed_n_sources labels above, so these names
  # exist only here.
  "sdi": "cam",
  "limit": "road",
}

# Colour modes used by the HUD to distinguish why the car is slowing.
COLOR_APPLY = 2      # normal deceleration (amber)
COLOR_VEHICLE_NAVI = 3   # vehicle CAN navigation (distinct tint)
COLOR_EXTERNAL_NAVI = 4  # phone / external navigation (distinct tint)


def is_vehicle_navigation_source(source: str | None) -> bool:
  # cp parity (deceleration_source.py:32): the ":v" suffixed curve / ramp
  # tokens describe vehicle-navigation curve data applied as a speed source.
  normalized = str(source or "").strip().lower()
  return normalized in VEHICLE_NAVI_SOURCES or normalized in ("cam:v", "bump:v", "curve:v", "ramp:v", "school:v")


def deceleration_source_presentation(source: str | None, *, vehicle_navi_active: bool = False) -> tuple[str, int]:
  """Return the actual deceleration reason and its source colour mode.

  cp parity (deceleration_source.py:35). ``vehicle_navi_active`` upgrades a
  ``gas`` release to the vehicle-navigation colour: the throttle pass-through
  belongs to the car's own navigation deceleration profile when that is the
  active constraint chain.
  """
  normalized = str(source or "").strip().lower()
  if not normalized:
    return "apply", COLOR_APPLY
  if normalized == "gas" and vehicle_navi_active:
    return "gas", COLOR_VEHICLE_NAVI
  if is_vehicle_navigation_source(normalized):
    base = normalized.removesuffix(":v")
    return DECELERATION_SOURCE_LABELS.get(base, base[:8]), COLOR_VEHICLE_NAVI
  if normalized in EXTERNAL_NAVI_SOURCES or normalized.endswith(":n"):
    base = normalized.removesuffix(":n")
    return DECELERATION_SOURCE_LABELS.get(base, base[:8]), COLOR_EXTERNAL_NAVI
  if normalized.endswith(":v"):
    base = normalized.removesuffix(":v")
    # cp parity (deceleration_source.py:54): curve/ramp ":v" sources are the
    # vehicle-navigation curve family and keep the lavender tint.
    mode = COLOR_VEHICLE_NAVI if base in ("cam", "section", "bump", "curve", "ramp", "school") else COLOR_APPLY
    return DECELERATION_SOURCE_LABELS.get(base, base[:8]), mode
  if normalized.endswith(":c"):
    base = normalized.removesuffix(":c")
    return DECELERATION_SOURCE_LABELS.get(base, base[:8]), COLOR_APPLY
  return DECELERATION_SOURCE_LABELS.get(normalized, normalized[:8]), COLOR_APPLY


def maneuver_presentation(source: str, turn_info: int | None, atc_type: str = "") -> tuple[str, int] | None:
  """Match the web HUD, using only the winning speed constraint for the reason.

  Ported verbatim from cp selfdrive/carrot/deceleration_source.py:62-84. The
  coarse ``deceleration_source_presentation`` mapping loses the maneuver kind
  (turn / fork / uturn) and the vehicle-CAN vs external-navi tint for ATC; this
  refines the winning source with xTurnInfo (or the atc_type words when the
  sync message has not provided xTurnInfo yet). Returns None for sources with
  no maneuver refinement so callers can fall back to the coarse presentation.

  Colour modes: 3 = vehicle CAN navigation, 4 = external/phone navigation,
  2 = normal deceleration (the module constants COLOR_VEHICLE_NAVI,
  COLOR_EXTERNAL_NAVI, COLOR_APPLY).
  """
  source = str(source or "").strip().lower()
  base = source[:-2] if source.endswith((":n", ":v", ":c")) else source
  mode = COLOR_VEHICLE_NAVI if source.endswith(":v") else COLOR_EXTERNAL_NAVI if source.endswith(":n") else COLOR_APPLY
  if base in ("atc", "hda_atc"):
    label = {1: "turn", 2: "turn", 3: "fork", 4: "fork", 7: "uturn"}.get(turn_info, "atc")
    if turn_info is None:
      parts = str(atc_type or "").lower().split()
      if parts[:1] == ["uturn"]:
        label = "uturn"
      elif len(parts) >= 2 and parts[1] in ("left", "right"):
        label = {"turn": "turn", "atc": "turn", "fork": "fork"}.get(parts[0], "atc")
    return label, COLOR_VEHICLE_NAVI if base == "hda_atc" else COLOR_EXTERNAL_NAVI if source == "atc" else mode
  if base == "atc2":  # xTurnInfo describes only the current maneuver.
    return "atc2", COLOR_EXTERNAL_NAVI
  if base in ("stock_turn", "stock_ramp", "hda_curve", "hda_ramp"):
    return base.split("_", 1)[1], COLOR_VEHICLE_NAVI
  if base in ("vturn", "model"):
    return base, COLOR_APPLY
  if base in ("curve", "ramp", "turn", "route"):
    return base, COLOR_EXTERNAL_NAVI if source == "route" else mode
  return None


def navigation_status_presentation(vehicle_available: bool, external_active: bool) -> tuple[str, int] | None:
  """Return the navigation availability badge, independent of speed control."""
  if external_active:
    return "NAVI", COLOR_EXTERNAL_NAVI
  if vehicle_available:
    return "vNAVI", COLOR_VEHICLE_NAVI
  return None


def external_navigation_connected(legacy_remote: str | None, carrot_navi_connected: bool) -> bool:
  """Return external-navigation connectivity without consulting speed-control state."""
  return bool(str(legacy_remote or "").strip()) or bool(carrot_navi_connected)
