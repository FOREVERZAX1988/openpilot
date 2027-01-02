"""
Copyright (c) 2026-, Zeph Leggett.

This file is part of zoompilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
from openpilot.cereal import custom, log
# sp keeps the experimental/chill wheel toggle, whose event lives in the SP enum
EventNameSP = custom.OnroadEventSP.EventName
from opendbc.car import structs
from opendbc.sunnypilot.car.stock_ecu import OWNED
from openpilot.common.params import Params
from openpilot.sunnypilot.selfdrive.car.cruise_ext import update_manual_button_timers
from openpilot.sunnypilot.selfdrive.controls.lib.relc import RoadEdgeMode, read_road_edge_mode

ButtonType = structs.CarState.ButtonEvent.Type
EventName = log.OnroadEvent.EventName
EventNameZP = custom.OnroadEventZP.EventName

# StarPilot's lateral-only experimental allow-list (starpilot/common/lateral_only_experimental.py),
# copied verbatim: stock-ACC platforms that may run Experimental Mode for lateral/model testing
# while the longitudinal actuator gate stays closed. Kept narrow on purpose so stock-ACC
# vehicles do not gain an experimental control path accidentally.
# sp's opendbc does not fingerprint HYUNDAI_PALISADE_2023 as its own platform yet, so the
# allow-list matches nothing today and lights up when the platform is ported.
LATERAL_ONLY_EXPERIMENTAL_CARS = frozenset({
  "HYUNDAI_PALISADE_2023",  # StarPilot CAR.HYUNDAI_PALISADE_2023 (also identifies 2023+ Kia Telluride)
})


def lateral_only_experimental_available(CP) -> bool:
  """Return whether this car may expose Experimental Mode without openpilot long."""
  return (
    not bool(getattr(CP, "openpilotLongitudinalControl", False)) and
    getattr(CP, "carFingerprint", None) in LATERAL_ONLY_EXPERIMENTAL_CARS
  )


# selfdrived runs at 100 Hz
DISTANCE_LONG_PRESS = 50  # frames the distance button is held to switch Set Speed Assist
PARAMS_READ_FRAMES = 50  # also how soon a switch from the UI is announced
SPEED_ASSIST = "ExperimentalModeSetSpeed"
# The personality for each of the stock cruise's distance bars, closest first: the dash has four
# settings and openpilot three, so the two middle ones share standard
STOCK_GAP_PERSONALITY = (0, 1, 1, 2)
# Alerts raised for a moment that end once another alert covers them. AlertManager keeps such an alert for its whole
# duration and shows it again after, chime included: "Big Model Active" chimed twice on 10 of 35 starts (12-30)
SHOWN_ONCE = frozenset({"bigModelReady/permanent", "speedLimitActive/warning", "speedLimitChanged/warning"})


class SelfdrivedZP:
  """zoompilot's additions to selfdrived: Set Speed Assist's switch on a distance button long press
  (upstream's experimental/chill switch, which went with chill) and its alert, the wheel's "farther"
  distance button, the personality following the stock cruise's distance bars where it keeps them,
  ICBM's activation following card, the road edge alert's sound and the alerts shown only once."""

  # Set Speed Assist's state after the last switch, for the alert (one selfdrived per process)
  switched_to: bool = True
  # RoadEdgeLaneChangeEnabled is silent: the road edge alert drops its chime
  road_edge_silent: bool = False

  def __init__(self, CP: structs.CarParams, params: Params | None = None):
    self.CP = CP
    self.params = params or Params()
    self.frame = 0

    # Experimental Mode is valid with openpilot long, or on a lateral-only whitelist car
    # (stock ACC) - StarPilot's experimental_mode_available, see the allow-list above.
    self.experimental_mode_available = self.CP.openpilotLongitudinalControl or lateral_only_experimental_available(self.CP)
    self.experimental_mode = self._read_experimental_mode()
    # zoompilot's Set Speed Assist tracks its own param so UI / sunnylink switches
    # get announced (the gap long press stays sp's experimental-mode toggle).
    self.speed_assist = self.params.get_bool(SPEED_ASSIST)
    self._read_road_edge_silent()
    self.gap_timers = {ButtonType.gapAdjustCruise: 0}
    self.speed_assist_switched = False
    # Latched for the length of one distance-button hold, so the long press flips
    # experimental mode once instead of every frame. update() reads it every frame
    # under experimental_mode_available, but upstream's __init__ stopped defining it
    # when Set Speed Assist took the name speed_assist_switched — leaving it out is
    # an AttributeError on every frame, not only on a press.
    self.experimental_mode_switched = False
    # put_bool writes on a background thread: the next poll may still read the old value
    self.skip_speed_assist_read = False
    # openpilot longitudinal with nothing stock in its way (Mazda's radar before the takeover):
    # until then the buttons change nothing and nothing is announced
    self.long_ready = False
    # upstream steps the personality down on a gapAdjustCruise release, unless it ended a long
    # press or longitudinal is not ready (update() sets it True once a press is seen)
    self.gap_release_steps = False
    self.distance_farther_prev = False
    # the stock cruise follows the wheel's distance buttons itself (carStateSP.zoompilot.stockGapBars
    # seen this session): the dash is the one setting and the buttons step nothing here
    self.stock_gap = False
    self.gap_bars_prev = 0
    self.alert_shown = ""

  def end_covered_alert(self, AM) -> None:
    """Run just after AlertManager.process_alerts."""
    shown = AM.current_alert.alert_type
    if self.alert_shown in SHOWN_ONCE and shown != self.alert_shown:
      AM.alerts[self.alert_shown].end_frame = -1
    self.alert_shown = shown

  def _read_experimental_mode(self) -> bool:
    return self.experimental_mode_available and self.params.get_bool("ExperimentalMode")

  @staticmethod
  def drop_events_after_key_off(CS_SP, events, events_sp) -> None:
    """The car reported key-off and is shutting down; the device follows it offroad within ~0.6 s.
    What is raised in between is the shutdown, not a fault: the car's bus going quiet (canError, in 34 of
    57 recorded key-offs) and our own processes stopping one by one (commIssue, route 00000080). Either
    shows TAKE CONTROL IMMEDIATELY. Gated on the car, not deviceState.started: a device taken offroad
    while the car is on (Force Offroad, the EPS page) still warns."""
    if CS_SP.zoompilot.keyOff:
      events.clear()  # static events stay
      events_sp.clear()

  def _read_road_edge_silent(self) -> None:
    SelfdrivedZP.road_edge_silent = read_road_edge_mode(self.params) == RoadEdgeMode.SILENT

  def update(self, CS, CS_SP, events, events_sp, icbm, personality: int) -> int:
    """Run just before selfdrived's own personality step; returns the personality."""
    self.frame += 1
    self.drop_events_after_key_off(CS_SP, events, events_sp)
    self.long_ready = self.CP.openpilotLongitudinalControl and str(CS_SP.zoompilot.stockEcu) in OWNED
    if self.frame % PARAMS_READ_FRAMES == 0:
      self._read_speed_assist(events_sp)
      self._read_road_edge_silent()

    gap_bars = int(CS_SP.zoompilot.stockGapBars) if self.CP.openpilotLongitudinalControl else 0
    self.stock_gap = self.stock_gap or gap_bars > 0
    self.gap_release_steps = self.long_ready and not self.stock_gap
    if self.experimental_mode_available:
      gap_released = any(not be.pressed and be.type == ButtonType.gapAdjustCruise for be in CS.buttonEvents)
      if CS.cruiseState.available:
        update_manual_button_timers(CS, self.gap_timers)
        # switch experimental mode once per distance button hold (sp keeps this
        # long press; upstream's Set Speed Assist toggle lives in its settings UI)
        if self.gap_timers[ButtonType.gapAdjustCruise] >= DISTANCE_LONG_PRESS and not self.experimental_mode_switched:
          self.experimental_mode = not self.experimental_mode
          self.params.put_bool("ExperimentalMode", self.experimental_mode)
          # A wheel-button long press is the driver's own acknowledgement, so
          # enabling also records the confirmation bit; disabling leaves it alone.
          # (Inherited from the sp CruiseHelper this class replaced.)
          if self.experimental_mode:
            self.params.put_bool("ExperimentalModeConfirmed", True)
          SelfdrivedZP.switched_to = self.experimental_mode
          events_sp.add(EventNameSP.experimentalModeSwitchedDEPRECATED)
          self.experimental_mode_switched = True
      if gap_released:
        self.gap_release_steps = not self.speed_assist_switched and not self.stock_gap
        self.speed_assist_switched = False

      # the farther button steps the personality up, unless upstream's gapAdjustCruise release
      # steps it down this frame. Longitudinal personality has no actuator to act on without
      # openpilot long, so the step stays long-only (lateral-only whitelist cars skip it),
      # and a stock cruise that keeps hearing the wheel never gets the step (stock gap).
      if self.distance_farther_released(CS_SP) and not gap_released and self.CP.openpilotLongitudinalControl and not self.stock_gap:
        personality = (personality + 1) % 3
        self.params.put('LongitudinalPersonality', personality)
        events.add(EventName.personalityChanged)
    else:
      self.gap_timers[ButtonType.gapAdjustCruise] = 0
      self.speed_assist_switched = False
      self.distance_farther_released(CS_SP)

    if 0 < gap_bars <= len(STOCK_GAP_PERSONALITY):
      stock_personality = STOCK_GAP_PERSONALITY[gap_bars - 1]
      if stock_personality != personality:
        personality = stock_personality
        self.params.put('LongitudinalPersonality', personality)
        # announced on a press, not when the bars first show or a setting made elsewhere is undone
        if self.gap_bars_prev not in (0, gap_bars):
          events.add(EventName.personalityChanged)
      self.gap_bars_prev = gap_bars

    icbm.update_activation(CS_SP)
    return personality

  def _read_speed_assist(self, events_sp) -> None:
    """Announces a switch made elsewhere (the UI's quick toggles and settings, sunnylink)."""
    if self.skip_speed_assist_read:
      # a long press just wrote it; a poll before that write lands would switch it back
      self.skip_speed_assist_read = False
      return
    speed_assist = self.params.get_bool(SPEED_ASSIST)
    if speed_assist != self.speed_assist:
      self._switched(speed_assist, events_sp)

  def _switched(self, speed_assist: bool, events_sp) -> None:
    self.speed_assist = speed_assist
    if self.long_ready:
      SelfdrivedZP.switched_to = speed_assist
      events_sp.zp.add(EventNameZP.speedAssistSwitched)

  def distance_farther_released(self, CS_SP) -> bool:
    """The release edge of the wheel's "farther" distance button (carStateSP.zoompilot), the
    opposite direction to upstream's gapAdjustCruise cycle. False on cars without one."""
    pressed = bool(CS_SP.zoompilot.distanceFarther)
    released = self.distance_farther_prev and not pressed
    self.distance_farther_prev = pressed
    return released

  def publish(self, ss_sp) -> None:
    # sp-only consumer pipe: upstream retired the field with chill, but the wheel
    # long press here still toggles ExperimentalMode and the planner/plannerd gate
    # e2e on it, so keep publishing under the renamed (ordinal-stable) member.
    ss_sp.zoompilot.experimentalModeDEPRECATED = self.experimental_mode
