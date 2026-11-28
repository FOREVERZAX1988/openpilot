"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Onroad lane-guidance arrow band, driven by the structured lanes of
``navInstructionCarrotSP`` (carrot_man mirrors the phone nav's per-lane
directions there; see _copy_lanes in sunnypilot/carrot/carrot_man.py).

Each lane renders as one arrow icon chosen from its directions; the lane the
nav app marked active is drawn bright while the rest stay dimmed.

Params consumed:
- NavLaneGuideEnabled (PERSISTENT): master switch, default off.
"""
from __future__ import annotations

import math
import time
from pathlib import Path

import raylib_nb as rl
import openpilot.system.ui.lib.raylib_compat  # noqa: F401  (pyray-era API shims on raylib_nb)

from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.widgets import Widget

ASSETS_PATH = Path(__file__).resolve().parents[3] / "assets" / "navigation"

LANE_STATE_UPDATE_INTERVAL = 0.1
PARAM_REFRESH_INTERVAL = 0.25

# navInstructionCarrotSP.Direction -> maneuver icon (same asset set the
# navigation card uses; straight is the neutral fallback for unknown codes).
DIRECTION_ICONS = {
  "none": "direction_turn_straight.png",
  "straight": "direction_turn_straight.png",
  "left": "direction_turn_left.png",
  "right": "direction_turn_right.png",
  "slightLeft": "direction_turn_slight_left.png",
  "slightRight": "direction_turn_slight_right.png",
}

LANE_ICON_SIZE = 56
LANE_GAP = 10
LANE_PAD_X = 22
LANE_PAD_Y = 14

# mici OnroadInfoPanel: the road-name row sits at rect.y + rect.height - 44,
# so the band parks just above it.
MICI_ROAD_NAME_ROW_OFFSET = 44
MICI_BOTTOM_MARGIN = 8


class LaneGuideRenderer(Widget):
  def __init__(self, layout_variant: str = "default"):
    """layout_variant: "default" (tici/tizi, below the TBT card) or "mici"
    (strip above the info panel's road-name row)."""
    super().__init__()
    self._layout_variant = layout_variant
    self._icons: dict[str, object] = {}

    self._enabled = False
    self._valid = False
    # per-lane snapshot: (icon filename, active)
    self._lanes: list[tuple[str, bool]] = []
    # big UI only: the parent points this at the navigation card's last hit
    # rect so the band sits directly under the card (expanded or collapsed).
    self.anchor_rect: rl.Rectangle | None = None
    self._last_param_refresh = -math.inf
    self._last_state_update = -math.inf

  def _get_icon(self, icon_name: str):
    if icon_name not in self._icons:
      image = rl.load_image(str(ASSETS_PATH / icon_name))
      texture = rl.load_texture_from_image(image)
      rl.set_texture_filter(texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
      rl.set_texture_wrap(texture, rl.TextureWrap.TEXTURE_WRAP_CLAMP)
      rl.unload_image(image)
      self._icons[icon_name] = texture
    return self._icons[icon_name]

  @staticmethod
  def _lane_icon_name(lane) -> str:
    """Pick the arrow to show for one lane: the active direction on the guided
    lane, otherwise the first direction the phone listed (nav apps order them
    by prominence)."""
    directions = [str(d) for d in (lane.directions or [])]
    if bool(lane.active):
      active_direction = str(lane.activeDirection or "none")
      if active_direction in DIRECTION_ICONS:
        return DIRECTION_ICONS[active_direction]
    for direction in directions:
      if direction in DIRECTION_ICONS:
        return DIRECTION_ICONS[direction]
    return DIRECTION_ICONS["none"]

  def _carrot_lanes(self) -> list:
    """Structured lanes from the live nav link, or []."""
    sm = ui_state.sm
    if not (sm.valid.get("navInstructionCarrotSP", False) and sm.alive.get("navInstructionCarrotSP", False)):
      return []
    return list(getattr(sm["navInstructionCarrotSP"], "lanes", None) or [])

  def update(self) -> None:
    """Throttled state refresh; Widget.render calls this via _update_state."""
    now = time.monotonic()
    if now - self._last_param_refresh >= PARAM_REFRESH_INTERVAL:
      self._last_param_refresh = now
      self._enabled = ui_state.params.get_bool("NavLaneGuideEnabled")

    if not self._enabled:
      self._valid = False
      self._lanes = []
      return

    if now - self._last_state_update >= LANE_STATE_UPDATE_INTERVAL:
      self._last_state_update = now
      lanes = self._carrot_lanes()
      self._lanes = [(self._lane_icon_name(lane), bool(lane.active)) for lane in lanes]
      self._valid = bool(self._lanes)

  def _update_state(self) -> None:
    self.update()

  def _render(self, rect: rl.Rectangle) -> None:
    if not self._valid or not self._lanes:
      return

    if self._layout_variant == "mici":
      icon_size = 40
      pad_x, pad_y = 16, 10
      band_x = rect.x + 16
      band_y = None  # filled below from the road-name row offset
    else:
      icon_size = LANE_ICON_SIZE
      pad_x, pad_y = LANE_PAD_X, LANE_PAD_Y
      band_x = None  # centred below
      anchor = self.anchor_rect
      if anchor is not None and anchor.width > 0:
        band_y = anchor.y + anchor.height + 8
      else:
        band_y = rect.y + 553  # default slot: under the expanded-card area

    band_width = len(self._lanes) * icon_size + max(0, len(self._lanes) - 1) * LANE_GAP + 2 * pad_x
    band_height = icon_size + 2 * pad_y
    if band_x is None:
      band_x = rect.x + (rect.width - band_width) / 2
    if band_y is None:
      band_y = rect.y + rect.height - MICI_ROAD_NAME_ROW_OFFSET - MICI_BOTTOM_MARGIN - band_height

    band_x = max(rect.x, min(band_x, rect.x + rect.width - band_width))
    band = rl.Rectangle(band_x, band_y, band_width, band_height)
    if band.y + band.height > rect.y + rect.height:
      return

    rl.draw_rectangle_rounded(band, 0.28, 10, rl.Color(0, 0, 0, 150))

    icon_y = band.y + pad_y
    icon_x = band.x + pad_x
    for icon_name, active in self._lanes:
      tint = rl.Color(255, 255, 255, 255) if active else rl.Color(255, 255, 255, 110)
      icon = self._get_icon(icon_name)
      rl.draw_texture_pro(
        icon,
        rl.Rectangle(0, 0, icon.width, icon.height),
        rl.Rectangle(icon_x, icon_y, icon_size, icon_size),
        rl.Vector2(0, 0),
        0,
        tint,
      )
      icon_x += icon_size + LANE_GAP
