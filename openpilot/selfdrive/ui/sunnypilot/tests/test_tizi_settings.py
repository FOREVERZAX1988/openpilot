"""
Copyright (c) 2026-, Zeph Leggett.

This file is part of zoompilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

The tizi (comma three / 3X) settings: the top of Cruise owns the alpha switch
(locked while engaged, no status line), which Developer no longer shows, and experimental mode.
Its own module: the big UI is chosen at import, so it cannot share a window with the mici
tests.
"""
import os

from openpilot.common.test import OpenpilotTestCase, approx
from openpilot.common.parameterized import parameterized
SHARED_FIXTURE_MODULES = ('openpilot.selfdrive.ui.sunnypilot.tests.helpers',)

os.environ["BIG"] = "1"
os.environ.setdefault("SCALE", "0.5")  # a full-size 2160x1080 hidden window aborts on macOS


def mazda_car(params, monkeypatch):
  """Put a Mazda on file as the last start left it, with the car's longitudinal settings, and have the UI read
  them as its params pass does. The module shares one params dir, so the settings are cleared after."""
  from openpilot.selfdrive.ui.ui_state import ui_state
  from openpilot.sunnypilot.selfdrive.car.tests.fakes import mazda_cp

  keys = ("MazdaAlphaLong", "MazdaStockCruise", "MazdaRadarMode", "AlphaLongitudinalEnabled")

  def put(settings=None, **car):
    for key in keys:
      params.remove(key)
    for key, value in (settings or {}).items():
      params.put(key, value, block=True)
    # through monkeypatch, so what the params pass derives from the car is put back with it
    for name in ("CP", "long_offer", "has_longitudinal_control"):
      monkeypatch.setattr(ui_state, name, mazda_cp(**car) if name == "CP" else getattr(ui_state, name))
    ui_state.update_long_offer()
    return ui_state.CP

  yield put
  for key in keys:
    params.remove(key)


class TestTiziSettingsTests(OpenpilotTestCase):
  SHARED_FIXTURE_MODULES = ('openpilot.selfdrive.ui.sunnypilot.tests.helpers',)

  @parameterized.expand([True, False], names=('offroad',))
  def test_alpha_toggle_locks_only_while_offroad(self, params, monkeypatch, offroad):
    # This fork refuses alpha longitudinal changes unless the car is offroad
    # (update_state gates on ui_state.is_offroad(), which is `not started`). Upstream's
    # version of this test mocks `engaged` instead -- but engaged never feeds is_offroad,
    # so mocking it proves nothing. Mock the input the guard actually reads.
    from types import SimpleNamespace
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.alpha_longitudinal_toggles import AlphaLongitudinalToggles
    from openpilot.selfdrive.ui.ui_state import ui_state
    # enabled = alpha_available AND is_offroad(). alpha_available is False while CP is None
    # (nothing fingerprinted), so the offroad half alone can never make it True.
    # CP lives on the ui_state *instance*, not on UIState, hence raising=False + the singleton.
    monkeypatch.setattr(ui_state, "CP", SimpleNamespace(alphaLongitudinalAvailable=True), raising=False)
    # started is an instance attribute too (is_offroad() reads it), not a UIState class attr.
    monkeypatch.setattr(ui_state, "started", not offroad, raising=False)
    assert AlphaLongitudinalToggles()._alpha_long_toggle.action_item.enabled == offroad


  def test_moved_switches_appear_once(self, params):
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.alpha_longitudinal_toggles import AlphaLongitudinalToggles
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.developer import DeveloperLayoutSP

    developer = DeveloperLayoutSP()
    assert developer._alpha_long_toggle not in developer._scroller._items

    alpha = AlphaLongitudinalToggles()
    assert [key for key, _ in alpha._refresh_toggles] == ["AlphaLongitudinalEnabled", "MazdaStockCruise", "ExperimentalModeSetSpeed"]
    # a car shows the Mazda cruise switch or the alpha switch, never both; the Mazda radar method sits right under
    # the alpha switch it belongs to
    assert alpha.items == [alpha._stock_cruise_toggle, alpha._alpha_long_toggle, alpha._radar_mode, alpha._set_speed_toggle]

  @parameterized.expand([
    ({}, {}, True, False, False, None),   # a radar race platform: longitudinal with no alpha switch, and the way back to the car's own cruise
    ({}, {"MazdaAlphaLong": 2}, False, True, True, "did not work"),      # held on the alpha interface after the race failed here
    ({"platform": "MAZDA_CX5"}, {}, False, True, True, "not tested"),    # an older body: alpha long, the race untested
    ({"pcm": b'DENY-188K2-A'}, {}, False, True, False, None),           # a part the race fails on: alpha long by the teardown only
    ({"long_capable": False}, {}, False, False, False, None),           # a stock older EPS
    ({"brand": "toyota", "long_capable": False}, {}, False, False, False, None),  # another brand: no longitudinal
  ], names=('car', 'settings', 'stock_cruise', 'alpha', 'radar', 'note'))
  def test_mazda_rows_follow_how_longitudinal_is_offered(self, params, mazda_car, monkeypatch, car, settings, stock_cruise, alpha, radar, note):
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.alpha_longitudinal_toggles import AlphaLongitudinalToggles

    monkeypatch.setattr("opendbc.car.mazda.values.RACE_DENIED_PCM_PREFIXES", (b'DENY-',))
    mazda_car(settings, **car)
    rows = AlphaLongitudinalToggles()
    rows.update_state()
    assert rows._stock_cruise_toggle.is_visible == stock_cruise
    assert rows._alpha_long_toggle.is_visible == alpha
    assert rows._radar_mode.is_visible == radar
    if radar:
      # what is known of the race on this car leads the description
      assert rows._radar_mode.description.startswith("Radar Active") and note in rows._radar_mode.description

  def test_mazda_cruise_switch_sets_longitudinal_and_cycles_onroad(self, params, mazda_car, monkeypatch):
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.alpha_longitudinal_toggles import AlphaLongitudinalToggles
    from openpilot.selfdrive.ui.ui_state import ui_state

    mazda_car()
    monkeypatch.setattr(ui_state, "started", True)
    rows = AlphaLongitudinalToggles()
    rows.update_state()
    assert ui_state.has_longitudinal_control
    rows._stock_cruise_toggle.action_item.toggle._callback(True)
    assert params.get_bool("MazdaStockCruise") and params.get_bool("OnroadCycleRequested")
    # the rows that need longitudinal follow on this frame
    assert not ui_state.has_longitudinal_control
    rows.update_state()
    assert rows._set_speed_toggle.is_visible and not rows._set_speed_toggle.action_item.enabled
    rows._stock_cruise_toggle.action_item.toggle._callback(False)
    assert not params.get_bool("MazdaStockCruise") and ui_state.has_longitudinal_control
    params.remove("OnroadCycleRequested")

  @parameterized.expand([True, False], names=('has_long',))
  def test_driving_personality_is_in_cruise(self, params, monkeypatch, has_long):
    from opendbc.car.structs import car
    from openpilot.cereal import custom
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.cruise import CruiseLayout
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.toggles import TogglesLayoutSP
    from openpilot.selfdrive.ui.ui_state import ui_state

    toggles = TogglesLayoutSP()
    toggles.show_event()   # upstream still refreshes its own row
    assert toggles._long_personality_setting not in toggles._scroller._items
    assert toggles._initial_cruise_speed in toggles._scroller._items

    monkeypatch.setattr(ui_state, "CP", car.CarParams.new_message(openpilotLongitudinalControl=has_long))
    monkeypatch.setattr(ui_state, "CP_SP", custom.CarParamsSP.new_message())
    monkeypatch.setattr(ui_state, "has_longitudinal_control", has_long)
    cruise = CruiseLayout()
    assert cruise._scroller._items.index(cruise.personality) == len(cruise._alpha_long.items)
    cruise._update_state()
    assert cruise.personality.action_item.enabled == has_long

  def test_steer_by_angle_leads_the_torque_settings(self, params):
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.steering import SteeringLayout
    layout = SteeringLayout()
    items = layout._scroller._items
    assert items.index(layout._angle_mode_toggle) == items.index(layout._torque_control_toggle) - 1

  def test_a_car_taken_off_the_race_keeps_its_alpha_switch(self, params, mazda_car):
    """The race trial turns the alpha switch on for the next start: the params pass must leave it."""
    from openpilot.selfdrive.ui.ui_state import ui_state

    mazda_car({"MazdaAlphaLong": 2, "AlphaLongitudinalEnabled": True})
    ui_state.update_params()
    assert params.get_bool("AlphaLongitudinalEnabled")
    assert ui_state.long_offer.alpha_switch and ui_state.has_longitudinal_control

  def test_radar_method_follows_the_alpha_switch_and_cycles_onroad(self, params, monkeypatch):
    from opendbc.car.structs import car
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.alpha_longitudinal_toggles import AlphaLongitudinalToggles
    from openpilot.selfdrive.ui.ui_state import ui_state

    monkeypatch.setattr(ui_state, "CP", car.CarParams.new_message(brand="mazda", alphaLongitudinalAvailable=True,
                                                                  carFw=[{'ecu': 'engine', 'fwVersion': b'PX2G-188K2-H'}]))
    monkeypatch.setattr(ui_state, "started", False)
    alpha = AlphaLongitudinalToggles()
    for on in (False, True):
      ui_state.set_alpha_longitudinal(on)
      assert alpha._radar_mode.action_item.enabled == on
    monkeypatch.setattr(ui_state, "started", True)
    alpha._radar_mode.action_item.callback(1)
    assert params.get("MazdaRadarMode") == 1
    assert params.get_bool("OnroadCycleRequested")

  def test_alpha_longitudinal_heads_cruise(self, params, monkeypatch):
    from opendbc.car.structs import car
    from opendbc.sunnypilot.car.mazda.long_mode import LongOffer
    from openpilot.cereal import custom
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.cruise import CruiseLayout
    from openpilot.selfdrive.ui.ui_state import ui_state

    monkeypatch.setattr(ui_state, "CP", car.CarParams.new_message(alphaLongitudinalAvailable=True, openpilotLongitudinalControl=True))
    monkeypatch.setattr(ui_state, "CP_SP", custom.CarParamsSP.new_message())
    monkeypatch.setattr(ui_state, "has_longitudinal_control", True)
    monkeypatch.setattr(ui_state, "long_offer", LongOffer(alpha_switch=True, on=True))
    params.put_bool("ExperimentalModeSetSpeed", True, block=True)
    cruise = CruiseLayout()
    # plain toggles, no sub-panel
    assert cruise._scroller._items[:len(cruise._alpha_long.items)] == cruise._alpha_long.items
    cruise.show_event()
    cruise._update_state()
    assert cruise._alpha_long._alpha_long_toggle.is_visible
    assert cruise._alpha_long._set_speed_toggle.action_item.get_state()
    params.remove("ExperimentalModeSetSpeed")

  def test_assists_grey_out_without_long(self, params, monkeypatch):
    from opendbc.car.structs import car
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.alpha_longitudinal_toggles import AlphaLongitudinalToggles
    from openpilot.selfdrive.ui.ui_state import ui_state

    monkeypatch.setattr(ui_state, "CP", car.CarParams.new_message(alphaLongitudinalAvailable=True, openpilotLongitudinalControl=True))
    params.put_bool("ExperimentalModeSetSpeed", True, block=True)
    layout = AlphaLongitudinalToggles()
    for has_long in (True, False):
      monkeypatch.setattr(ui_state, "has_longitudinal_control", has_long)
      layout.update_state()
      assert layout._set_speed_toggle.action_item.enabled == has_long
    assert params.get_bool("ExperimentalModeSetSpeed")  # locked, not cleared
    params.remove("ExperimentalModeSetSpeed")

  @parameterized.expand([
    (True, False, True),
    (False, True, True),
    (False, False, False),  # stock ACC only
  ], names=('alpha', 'has_long', 'visible'))
  def test_speed_assist_hidden_without_any_long(self, params, monkeypatch, alpha, has_long, visible):
    from opendbc.car.structs import car
    from opendbc.sunnypilot.car.mazda.long_mode import LongOffer
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.alpha_longitudinal_toggles import AlphaLongitudinalToggles
    from openpilot.selfdrive.ui.ui_state import ui_state

    monkeypatch.setattr(ui_state, "CP", car.CarParams.new_message(alphaLongitudinalAvailable=alpha, openpilotLongitudinalControl=has_long))
    monkeypatch.setattr(ui_state, "has_longitudinal_control", has_long)
    monkeypatch.setattr(ui_state, "long_offer", LongOffer(alpha_switch=alpha, on=has_long))
    layout = AlphaLongitudinalToggles()
    layout.update_state()
    assert layout._set_speed_toggle.is_visible == visible

  def test_onroad_button_switches_speed_assist(self, params, monkeypatch):
    from openpilot.selfdrive.ui.sunnypilot.onroad.speed_assist_button import SpeedAssistButton
    from openpilot.selfdrive.ui.ui_state import ui_state

    button = SpeedAssistButton(192)
    monkeypatch.setattr(ui_state, "has_longitudinal_control", True)
    try:
      for start in (True, False):
        ui_state.set_speed_assist(start)
        button._handle_mouse_release(None)
        assert params.get_bool("ExperimentalModeSetSpeed") is (not start)
        assert ui_state.speed_assist is (not start)

      monkeypatch.setattr(ui_state, "has_longitudinal_control", False)
      ui_state.set_speed_assist(True)
      button._handle_mouse_release(None)
      assert params.get_bool("ExperimentalModeSetSpeed") is True
    finally:
      params.remove("ExperimentalModeSetSpeed")


  @parameterized.expand([True, False], names=('speed_assist',))
  def test_onroad_button_draws(self, params, monkeypatch, speed_assist):
    import raylib_nb as rl
    from openpilot.selfdrive.ui.sunnypilot.onroad.speed_assist_button import SpeedAssistButton
    from openpilot.selfdrive.ui.ui_state import ui_state

    monkeypatch.setattr(ui_state, "speed_assist", speed_assist)
    button = SpeedAssistButton(192)
    button.render(rl.Rectangle(0, 0, 192, 192))


  def test_onroad_button_tap_leaves_the_sidebar(self, params, monkeypatch):
    from openpilot.selfdrive.ui.sunnypilot.onroad.augmented_road_view import AugmentedRoadViewSP
    from openpilot.selfdrive.ui.sunnypilot.onroad.hud_renderer import HudRendererSP
    from openpilot.system.ui.widgets import Widget

    class View(Widget, AugmentedRoadViewSP):
      def __init__(self):
        Widget.__init__(self)
        AugmentedRoadViewSP.__init__(self)
        self._hud_renderer = HudRendererSP()

      def _render(self, rect):
        pass

    view = View()
    assert view._touch_valid()
    monkeypatch.setattr(type(view._hud_renderer._speed_assist_button), "is_pressed", property(lambda self: True))
    assert not view._touch_valid()


  @parameterized.expand([(False, 0), (True, 0), (False, 3), (True, 3)], names=('rhd', 'dev_ui'))
  def test_long_indicator_stacks_on_the_driver_monitor(self, params, monkeypatch, rhd, dev_ui):
    from types import SimpleNamespace

    import raylib_nb as rl
    from openpilot.selfdrive.ui.sunnypilot.onroad import long_indicator
    from openpilot.selfdrive.ui.sunnypilot.onroad.driver_state import driver_monitor_rect
    from openpilot.selfdrive.ui.ui_state import ui_state

    monkeypatch.setattr(ui_state, "sm", {"driverMonitoringState": SimpleNamespace(isRHD=rhd)})
    monkeypatch.setattr(ui_state, "developer_ui", dev_ui)
    drawn = []
    monkeypatch.setattr(long_indicator.rl, "draw_texture_ex", lambda tex, pos, *_: drawn.append((tex, pos)))
    indicator = long_indicator.LongIndicatorTizi()
    rect = rl.Rectangle(0, 0, 2160, 1080)
    last_bar = indicator._txt_distance[2][0]
    indicator._draw_centered(last_bar, rect, 152, 1.0)
    _, pos = drawn[-1]

    monitor = driver_monitor_rect(rect, rhd)
    assert (monitor.x < rect.width / 2) != rhd  # the driver's side
    assert pos.x + last_bar.width / 2 == approx(monitor.x + monitor.width / 2, abs=1)
    # mici's bar-to-wheel gap, doubled
    assert monitor.y - (pos.y + last_bar.height) == approx(2 * 18.5, abs=1.5)


  @parameterized.expand([False, True], names=('rhd',))
  def test_confidence_ball_rides_above_the_stack_on_the_drivers_side(self, params, monkeypatch, rhd):
    from types import SimpleNamespace

    import raylib_nb as rl
    from openpilot.selfdrive.ui.onroad.hud_renderer import UI_CONFIG
    from openpilot.selfdrive.ui.sunnypilot.onroad import confidence_ball
    from openpilot.selfdrive.ui.sunnypilot.onroad.driver_state import driver_monitor_rect
    from openpilot.selfdrive.ui.sunnypilot.onroad.long_indicator import STACK_GAP, long_indicator_top
    from openpilot.selfdrive.ui.ui_state import UIStatus, ui_state

    monkeypatch.setattr(ui_state, "sm", {"driverMonitoringState": SimpleNamespace(isRHD=rhd)})
    monkeypatch.setattr(ui_state, "status", UIStatus.ENGAGED)
    for name in ("draw_rectangle_rounded", "draw_rectangle_rounded_lines_ex"):
      monkeypatch.setattr(confidence_ball.rl, name, lambda *a: None)
    drawn = []
    monkeypatch.setattr(confidence_ball, "draw_ball", lambda cx, cy, *a: drawn.append((cx, cy)))
    ball = confidence_ball.ConfidenceBallTizi()
    rect = rl.Rectangle(0, 0, 2160, 1080)
    monitor = driver_monitor_rect(rect, rhd)
    half = confidence_ball.RADIUS + confidence_ball.FRAME_PAD

    def render_at(confidence):
      ball._confidence_filter.x = confidence
      drawn.clear()
      ball._render(rect)
      return drawn

    assert render_at(1.0) == [(monitor.x + monitor.width / 2, UI_CONFIG.header_height + half)]  # sure: top, in the monitor's column
    assert render_at(0.0)[0][1] == approx(long_indicator_top(rect, rhd) - STACK_GAP - half)  # down to the car and bars
    assert render_at(-0.5) == []  # disengaged: faded out


  def test_confidence_ball_is_a_visuals_toggle(self, params):
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.visuals import VisualsLayout

    assert "ConfidenceBall" in VisualsLayout()._toggle_defs
    assert params.get_bool("ConfidenceBall") is False  # off by default


  def test_multi_button_follows_its_param(self, params, monkeypatch):
    """The buttons read their param at construction: a change made elsewhere (the ICBM
    migration, the availability check, sunnylink) must show, or the next tap on the row writes
    the stale value back."""
    from openpilot.sunnypilot.carrot.config import unified_params
    from openpilot.system.ui.sunnypilot.widgets.list_view import MultipleButtonActionSP
    monkeypatch.setattr(unified_params, "_system_params", params)
    from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.common import Mode

    params.put("SpeedLimitMode", int(Mode.assist), block=True)
    buttons = MultipleButtonActionSP(["off", "info", "warn", "assist"], 100, param="SpeedLimitMode")
    assert buttons.selected_button == Mode.assist
    params.put("SpeedLimitMode", int(Mode.information), block=True)
    buttons._update_state()
    assert buttons.selected_button == Mode.assist  # read on a period, not every frame
    buttons._param_read_t -= buttons.PARAM_READ_PERIOD
    buttons._update_state()
    assert buttons.selected_button == Mode.information

  @parameterized.expand([False, True], names=('lane_center',))
  def test_lane_center_ui_sits_after_the_steering_arc(self, params, monkeypatch, lane_center):
    """A toggle after the steering arc's; greyed out with lane center assist off."""
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.visuals import VisualsLayout
    from openpilot.selfdrive.ui.ui_state import ui_state

    monkeypatch.setattr(ui_state, "lane_center", lane_center)
    params.put_bool("LaneCenterUI", True, block=True)
    layout = VisualsLayout()
    layout._update_state()
    row = layout._lane_center_ui.item
    items = layout._scroller._items
    assert items.index(row) == items.index(layout._toggles["TorqueBar"]) + 1
    assert row.action_item.get_state()
    assert row.action_item.enabled == lane_center

  def test_lane_center_assist_is_off_on(self, params):
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.models import ModelsLayout

    layout = ModelsLayout()
    assert len(layout.blendful_toggle.action_item.buttons) == 2
    for on in (True, False):
      layout.blendful_toggle.action_item.callback(int(on))
      assert params.get_bool("Blendful") is on

  @parameterized.expand([
    (False, True, False), (True, False, False), (True, True, True),
  ], names=('lane_center', 'gauge', 'shown'))
  def test_lane_center_gauge_needs_lane_center(self, monkeypatch, lane_center, gauge, shown):
    """The 3X's gauge shows with LaneCenterUI and lane center assist both on."""
    from types import SimpleNamespace

    from openpilot.selfdrive.ui.sunnypilot.onroad import blendful_zp
    from openpilot.selfdrive.ui.ui_state import ui_state

    monkeypatch.setattr(ui_state, "sm", _SM(modelDataV2SP=SimpleNamespace(blendfulTrust=1.0)))
    monkeypatch.setattr(ui_state, "lane_center", lane_center)
    monkeypatch.setattr(blendful_zp.UIStateSP, "lateral_active", staticmethod(lambda _: True))
    bar = blendful_zp.TorqueBarZP(show_bar=lambda: False, show_gauge=lambda: gauge)
    bar._update_state()
    assert bar._active == shown

  @parameterized.expand([
    (True, True, False, True),
    (True, False, True, True),
    (True, False, False, False),  # nothing reads it with both curve features off
    (False, True, True, False),
  ], names=('has_long', 'vision', 'map_on', 'enabled'))
  def test_curve_speed_follows_slow_for_curves(self, params, monkeypatch, has_long, vision, map_on, enabled):
    from openpilot.sunnypilot.carrot.config import unified_params
    from opendbc.car.structs import car
    monkeypatch.setattr(unified_params, "_system_params", params)
    from openpilot.cereal import custom
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.cruise import CruiseLayout
    from openpilot.selfdrive.ui.ui_state import ui_state

    monkeypatch.setattr(ui_state, "CP", car.CarParams.new_message(openpilotLongitudinalControl=has_long))
    monkeypatch.setattr(ui_state, "CP_SP", custom.CarParamsSP.new_message())
    monkeypatch.setattr(ui_state, "has_longitudinal_control", has_long)
    monkeypatch.setattr(ui_state, "has_icbm", False)
    params.put_bool("SmartCruiseControlVision", vision, block=True)
    params.put_bool("SmartCruiseControlMap", map_on, block=True)
    params.put("CurveSpeedProfile", 2, block=True)
    try:
      cruise = CruiseLayout()
      items = cruise._scroller._items
      assert items.index(cruise.curve_speed.item) == items.index(cruise.scc_m_toggle) + 1 == items.index(cruise.scc_v_toggle) + 2
      cruise.show_event()
      cruise._update_state()
      assert cruise.curve_speed.item.action_item.enabled == enabled
      assert cruise.curve_speed.item.action_item.selected_button == 2
    finally:
      for key in ("SmartCruiseControlVision", "SmartCruiseControlMap", "CurveSpeedProfile"):
        params.remove(key)


class _SM(dict):
  """SubMaster stand-in: nothing newly updated."""
  updated = {"modelDataV2SP": False}


class TestTiziUpstreamTests(OpenpilotTestCase):
  """Upstream zoompilot tests ported to the fork's unittest harness."""
  SHARED_FIXTURE_MODULES = ('openpilot.selfdrive.ui.sunnypilot.tests.helpers',)

  def test_multi_button_with_an_unset_param_keeps_its_selection(self, params, monkeypatch):
    from openpilot.system.ui.sunnypilot.widgets.list_view import MultipleButtonActionSP

    buttons = MultipleButtonActionSP(["a", "b"], 100, selected_index=1, param="SpeedLimitMode")
    monkeypatch.setattr(buttons.params, "get", lambda key, return_default=False: None)
    buttons._param_read_t -= buttons.PARAM_READ_PERIOD
    buttons._update_state()
    assert buttons.selected_button == 1

  def test_lane_center_line_follows_the_push(self, monkeypatch):
    """BlendfulRendererZP colors the line by its own filtered push: blendful.py dropped the
    readout filter it used to read (sunnypilot #2172), which crashed the onroad UI."""
    from types import SimpleNamespace

    import numpy as np

    from openpilot.selfdrive.ui.sunnypilot.onroad import blendful_zp
    from openpilot.selfdrive.ui.ui_state import ui_state

    class SM(dict):
      updated = {"modelDataV2SP": True}

    blendful = SimpleNamespace(blendfulTrust=1.0, blendfulCurvature=0.002, blendfulLeftProb=0.9, blendfulRightProb=0.9,
                               blendfulLaneWidth=3.6)
    monkeypatch.setattr(ui_state, "sm", SM(modelDataV2SP=blendful, carState=SimpleNamespace(vEgo=25.0),
                                           modelV2=SimpleNamespace(laneLineStds=[0.1, 0.1, 0.1, 0.1])))
    xs = np.linspace(0, 50, 10)
    lanes = [SimpleNamespace(raw_points=np.stack([xs, np.full_like(xs, y), np.zeros_like(xs)], axis=1)) for y in (-5.4, -1.8, 1.8, 5.4)]
    renderer = SimpleNamespace(_lane_lines=lanes, _map_line_to_polygon=lambda line, *_: np.ones((4, 2), dtype=np.float32))
    line = blendful_zp.BlendfulRendererZP()
    for _ in range(100):
      line.update(renderer, 10)
    assert line._center_points.size
    assert line._pull_display.x > 0.1
    assert line._line_color.b > line._line_color.r  # blue, not the idle grey

  @parameterized.expand([False, True], names=('sponsor',))
  def test_sunnylink_pairing_qr_is_sunnylinks(self, monkeypatch, sponsor):
    """PairingDialog now draws comma connect's QR from prime_state (openpilot #39621); the
    sunnylink dialog keeps its own."""
    from openpilot.system.ui.sunnypilot.widgets import sunnylink_pairing_dialog as dialog
    from openpilot.selfdrive.ui.ui_state import ui_state

    urls = []
    monkeypatch.setattr(dialog, "make_texture", lambda url: urls.append(url))
    monkeypatch.setattr(dialog.SunnylinkApi, "get_token", lambda self: "token")
    monkeypatch.setattr(ui_state.prime_state, "get_pairing_url", lambda: "https://connect.comma.ai/?pair=x")
    dialog.SunnylinkPairingDialog(sponsor_pairing=sponsor)._generate_qr_code()
    assert len(urls) == 1 and "connect.comma.ai" not in urls[0]
    assert ("/sso?state=" in urls[0]) == sponsor

  @parameterized.expand([
    ("mazda", True, True),
    ("mazda", False, False),  # stock EPS image
    ("toyota", True, False),
  ], names=('brand', 'plus', 'visible'))
  def test_steer_by_angle_shows_on_a_mazda_angle_eps(self, params, monkeypatch, brand, plus, visible):
    from opendbc.car.mazda.values import ANGLE_EPS_FW
    from opendbc.car.structs import car
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.steering import SteeringLayout
    from openpilot.selfdrive.ui.ui_state import ui_state

    angle = sorted(ANGLE_EPS_FW)[0]
    eps = angle if plus else angle.replace(b"+", b"-")
    monkeypatch.setattr(ui_state, "CP", car.CarParams.new_message(brand=brand, carFw=[{'ecu': 'eps', 'fwVersion': eps}]))
    layout = SteeringLayout()
    layout._update_state()
    assert layout._angle_mode_toggle.is_visible == visible

  @parameterized.expand([False, True], names=('started',))
  def test_steer_by_angle_locks_while_engaged_and_cycles_onroad(self, params, monkeypatch, started):
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.steering import SteeringLayout
    from openpilot.selfdrive.ui.ui_state import UIState, ui_state

    params.put_bool("MazdaEpsAngleMode", True, block=True)
    params.put_bool("OnroadCycleRequested", False, block=True)
    monkeypatch.setattr(ui_state, "started", started)
    layout = SteeringLayout()
    item = layout._angle_mode_toggle.action_item
    assert item.get_state()
    monkeypatch.setattr(UIState, "engaged", property(lambda _: True))
    assert not item.enabled
    monkeypatch.setattr(UIState, "engaged", property(lambda _: False))
    assert item.enabled

    item.toggle._callback(False)
    assert not params.get_bool("MazdaEpsAngleMode")
    assert params.get_bool("OnroadCycleRequested") == started

  @parameterized.expand([False, True], names=('needed',))
  def test_an_uninstall_says_first_that_it_deletes_the_eps_backup(self, gui, params, monkeypatch, needed):
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings import software
    from openpilot.selfdrive.ui.sunnypilot.tests import helpers
    from openpilot.system.ui.widgets import DialogResult
    monkeypatch.setattr(software, "needs_its_backup", lambda: needed)
    pushed, asked = [], []
    monkeypatch.setattr(gui, "push_widget", lambda w: pushed.append(w))
    real = software.ConfirmDialog
    monkeypatch.setattr(software, "ConfirmDialog", lambda text, *a, **kw: (asked.append(text), real(text, *a, **kw))[1])
    software.SoftwareLayoutSP._on_uninstall(software.SoftwareLayoutSP.__new__(software.SoftwareLayoutSP))
    assert len(pushed) == 1 and bool(asked) == needed
    if needed:
      assert "Restore the stock EPS firmware first" in asked[0]
      drawn = helpers.Drawn(monkeypatch)
      helpers.render(pushed[0], 2160, 1080)
      assert drawn.wrong(lambda: helpers.render(pushed[0], 2160, 1080), asked, (0, 0, 2160, 1080)) == []
      pushed[0]._callback(DialogResult.CANCEL)
      assert not params.get_bool("DoUninstall")
      pushed[0]._callback(DialogResult.CONFIRM)
      assert params.get_bool("DoUninstall")
      params.remove("DoUninstall")

  def test_the_torque_settings_open_with_the_steer_by_angle_switch(self, params, monkeypatch):
    # at once, not from the next car start: CarParams is the last start's
    from opendbc.car.mazda.values import V6_EPS_FW
    from opendbc.car.structs import car
    from openpilot.selfdrive.ui.sunnypilot.layouts.settings.steering import SteeringLayout
    from openpilot.selfdrive.ui.ui_state import ui_state

    CP = car.CarParams.new_message(brand="mazda", steerControlType="angle", carFw=[{'ecu': 'eps', 'fwVersion': V6_EPS_FW}])
    monkeypatch.setattr(ui_state, "CP", CP)
    monkeypatch.setattr(ui_state, "started", False)
    for key in ("EnforceTorqueControl", "NeuralNetworkLateralControl", "LateralJerkTorqueController"):
      params.put_bool(key, False, block=True)
    layout = SteeringLayout()
    for angle in (True, False, True):
      params.put_bool("MazdaEpsAngleMode", angle, block=True)
      layout._update_state()
      assert layout._torque_control_toggle.action_item.enabled is not angle
      assert layout._nnlc_toggle.action_item.enabled is not angle

  @parameterized.expand([
    (100, 100, True),
    (95, 100, False),     # left of the scissor
    (2110, 100, False),   # past the screen's right edge, inside the scissor
    (100, 1060, False),   # past the bottom
  ], names=('x', 'y', 'drawn'))
  def test_unit_label_is_only_rasterized_whole(self, monkeypatch, x, y, drawn):
    """The unit label is copied off the screen once and cached: a clipped first draw would cache it blank."""
    from types import SimpleNamespace

    import raylib_nb as rl
    from openpilot.selfdrive.ui.sunnypilot.onroad import developer_ui

    class Rasterized(Exception):
      pass

    def screen():
      raise Rasterized

    monkeypatch.setattr(developer_ui, "measure_text_cached", lambda *a: rl.Vector2(60, 30))
    monkeypatch.setattr(developer_ui, "gui_app", SimpleNamespace(width=2160, height=1080))
    monkeypatch.setattr(developer_ui.rl, "cpu", SimpleNamespace(screen=screen))
    clip = rl.Rectangle(100, 20, 2200, 1060)
    if drawn:
      with self.assertRaises(Rasterized):
        developer_ui.load_text_texture(None, "km/h", 28, x, y, clip)
    else:
      assert developer_ui.load_text_texture(None, "km/h", 28, x, y, clip) is None
