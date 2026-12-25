"""P0 cruise safety/UX regressions ported from cp's test_carrot_cruise_buttons.py.

(a) A stale nRoadLimitSpeed must NOT raise cruise: only a *live* road limit
(navigation app / KISA / external route, or the car's own CS.speedLimit this
cycle) is trusted. (b) A live route may raise up to live_limit * 1.1. (c) With
openpilot longitudinal control a GAP press cycles LongitudinalPersonality even
when the camera's pcmCruiseGap is stale.

Run on Windows (params/fcntl shims installed by the wrapper):
    python tools/win_test.py openpilot/selfdrive/car/tests/test_cruise_carrot_safety.py
"""
from types import SimpleNamespace

import pytest

from openpilot.selfdrive.car.cruise import ButtonType, VCruiseCarrot


class _Params:
  """Minimal params double: cruise.py reads settings via _param() -> params.get()."""

  def __init__(self, values):
    self.values = dict(values)

  def get(self, key, return_default=False):
    return self.values.get(key, 0)

  def put_nonblocking(self, key, value):
    self.values[key] = value

  def get_int(self, key):
    return int(self.get(key))

  def put_int_nonblocking(self, key, value):
    self.values[key] = value


def make_auto_speed_helper(limit):
  helper = VCruiseCarrot.__new__(VCruiseCarrot)
  helper._add_log = lambda log: None
  helper._pause_auto_speed_up = False
  helper.autoSpeedUptoRoadSpeedLimit, helper.autoRoadSpeedAdjust = 0., 0.
  helper.autoRoadSpeedLimitOffset, helper.autoNaviSpeedSafetyFactor = -1, 1.
  helper.v_lead_kph, helper.d_rel = 0, 0
  helper.nRoadLimitSpeed_last = helper.nRoadLimitSpeed = limit
  return helper


# --- (a) stale limit must not raise; (b) live limit raises up to limit * 1.1 ---

@pytest.mark.parametrize("road, live, car_limit, model_speed, expected", [
  (30, False, 0, 1.1, 20),   # 505 seg 2: stale boot 30 no longer raises (was 33)
  (60, False, 0, 1.1, 20),   # 505 seg 25: stale 60 on a 30 road no longer raises to 66
  (60, False, 30, 1.1, 33),  # stock limit fell before carrotMan refreshed: bounded by car limit
  (30, False, 60, 1.1, 33),  # no premature increase while waiting for confirmation
  (40, True, 0, 1.1, 44),    # live navigation / KISA limit: unchanged
  (40, False, 40, 1.1, 44),  # the car reports a limit this cycle: unchanged
  (60, False, 0, -1.1, 66),  # model-lowers mode keeps carrot_serv's value as before
])
def test_model_speed_up_raises_only_to_a_live_limit(road, live, car_limit, model_speed, expected):
  helper = make_auto_speed_helper(road)
  helper.applyModelSpeed, helper.model_v_kph = model_speed, 100.
  helper._road_limit_live = live
  helper._speed_up_limit = helper._live_road_limit(SimpleNamespace(speedLimit=car_limit))
  assert helper._auto_speed_up(20) == pytest.approx(expected)


@pytest.mark.parametrize("active, external, live", [
  (0, False, False), (1, False, True), (2, False, True),
  (3, False, False), (4, False, False), (5, False, False), (6, False, False),
  (5, True, True),  # external route owns the limit even while a bump event is shown
])
def test_only_navigation_or_kisa_make_carrot_road_limit_live(monkeypatch, active, external, live):
  import openpilot.selfdrive.car.cruise as cruise
  helper = VCruiseCarrot.__new__(VCruiseCarrot)
  # externalRouteActive is added to CarrotManSP by nav-hud-impl (capnp @83).
  monkeypatch.setattr(cruise, "get_carrot_man", lambda sm: SimpleNamespace(
    nRoadLimitSpeed=30, activeCarrot=active, externalRouteActive=external, desiredSpeed=250,
    carrotCmdIndex=0, carrotCmd="", carrotArg=""))
  helper._update_carrot_man(None)
  assert helper._road_limit_live is live


def test_live_route_raises_cruise_up_to_live_limit_times_1_1(monkeypatch):
  """End-to-end: a live route feeds _speed_up_limit and raises cruise up to limit*1.1."""
  import openpilot.selfdrive.car.cruise as cruise
  helper = make_auto_speed_helper(30)
  helper.applyModelSpeed, helper.model_v_kph = 1.1, 100.
  monkeypatch.setattr(cruise, "get_carrot_man", lambda sm: SimpleNamespace(
    nRoadLimitSpeed=40, activeCarrot=1, externalRouteActive=False, desiredSpeed=250,
    carrotCmdIndex=0, carrotCmd="", carrotArg=""))
  helper._update_carrot_man(None)
  helper._speed_up_limit = helper._live_road_limit(SimpleNamespace(speedLimit=0))
  assert helper._speed_up_limit == 40
  assert helper._auto_speed_up(20) == pytest.approx(44)


# --- (c) openpilot long GAP press cycles personality with stale pcmCruiseGap ---

def make_gap_helper():
  helper = VCruiseCarrot.__new__(VCruiseCarrot)
  helper.bluetooth_commands = SimpleNamespace(read=lambda **kwargs: None, is_repeat=False)
  helper._bt_remote = None
  helper._prepare_buttons = lambda CS, v, CS_SP=None, remote=None: (v, ButtonType.gapAdjustCruise, False)
  helper._carrot_command = lambda v, button_type, long_pressed: (v, button_type, long_pressed)
  helper._update_cruise_state = lambda CS, CC, v: v
  helper._add_log = lambda log: None
  helper.carrot_cmd_index_last = helper.carrot_cmd_index = 0
  helper._paddle_mode = 0
  helper._paddle_decel_active = False
  helper.CP = SimpleNamespace(openpilotLongitudinalControl=True)
  helper.params = _Params({
    "LongitudinalPersonalityMax": 4,
    "CruiseGapLevels": 4,
    "LongitudinalPersonality": 3,
  })
  return helper


@pytest.mark.parametrize("pcm_gap, current, expected", [
  (4, 3, 2),  # stale camera gap 4 with personality 3: op long cycles 3 -> 2, press not lost
  (9, 0, 3),  # invalid OEM value cannot create an invalid enum; op long cycles 0 -> 3
])
def test_openpilot_long_gap_cycles_with_stale_pcm_gap(pcm_gap, current, expected):
  helper = make_gap_helper()
  helper.params.values["LongitudinalPersonality"] = current
  CS = SimpleNamespace(pcmCruiseGap=pcm_gap, buttonEvents=[], canValid=True)
  CC = SimpleNamespace(enabled=True)
  helper._update_cruise_buttons(CS, CC, 80)
  assert helper.params.values["LongitudinalPersonality"] == expected
