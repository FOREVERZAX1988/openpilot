"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import raylib_nb as rl

from openpilot.selfdrive.ui.mici.onroad.hud_renderer import HudRenderer
from openpilot.selfdrive.ui.sunnypilot.onroad.blind_spot_indicators import BlindSpotIndicators
from openpilot.selfdrive.ui.sunnypilot.onroad.navigation_card import NavigationCardRenderer
from openpilot.selfdrive.ui.ui_state import ui_state


class HudRendererSP(HudRenderer):
  def __init__(self):
    super().__init__()
    self.blind_spot_indicators = BlindSpotIndicators()
    # Same params bridge (NavInstructionState) as the big UI's card; the mici
    # layout variant renders a compact top-left card / top-right chip.
    self.navigation_card = NavigationCardRenderer(layout_variant="mici")
    self._sp_engaged: bool = False

  def _update_state(self) -> None:
    super()._update_state()
    self.blind_spot_indicators.update()

    sp_engaged = ui_state.engaged
    if sp_engaged != self._sp_engaged:
      self._chestnut_fade_time = rl.get_time() if sp_engaged else 0
    self._sp_engaged = sp_engaged

  def _carrot_nav_card_allowed(self) -> bool:
    """Carrot-driven gate on top of the card's own params gating.

    The card's _update_state already honours NavigationCardEnabled /
    NavDestination / NavInstructionState; this adds the live Carrot link
    check so the mici card never draws from a stale param while Carrot
    itself is inactive (mirrors road_name.py's carrot gate).
    """
    sm = ui_state.sm
    if not (sm.valid.get("carrotManSP", False) and sm.alive.get("carrotManSP", False)):
      return False

    cm = sm["carrotManSP"]
    if cm.activeCarrot <= 0:
      return False

    # Any TBT content counts: an upcoming turn, a maneuver road name or the
    # position road name (same trio webui road_lite navInfo() accepts).
    return bool(int(cm.xTurnInfo or 0) > 0 or str(cm.szTBTMainText or "")
                or str(cm.szTBTMainTextNext or "") or str(cm.szPosRoadName or ""))

  def _render(self, rect: rl.Rectangle) -> None:
    super()._render(rect)
    self.blind_spot_indicators.render(rect)
    if self._carrot_nav_card_allowed():
      self.navigation_card.render(rect)

  def left_blind_spot_detected(self) -> bool:
    return self.blind_spot_indicators.left_detected
