"""
Copyright (c) 2026-, Zeph Leggett.

This file is part of zoompilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""

# The torque bar and lane lines reach full scale at the EPS rail, where a torque tune saturates.

from types import SimpleNamespace

import numpy as np


from opendbc.car import structs
from opendbc.car.mazda.values import CAR, MazdaFlags
from opendbc.sunnypilot.car.lateral_tune import get_steer_rail_schedule
from openpilot.selfdrive.ui.mici.onroad.torque_bar import TorqueBar
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.common.parameterized import parameterized
from openpilot.common.test import OpenpilotTestCase, approx

MAZDA = structs.CarParams(brand='mazda', carFingerprint=CAR.MAZDA_CX5_2022, flags=int(MazdaFlags.GEN1 | MazdaFlags.STEER_TO_ZERO_EPS))
# the angle EPS: carOutput's torque is 0x241 LKAS_EFFECTIVE on the same scale, the bar its share of the ceiling
MAZDA_ANGLE = structs.CarParams(brand='mazda', carFingerprint=CAR.MAZDA_CX5_2022, steerControlType=structs.CarParams.SteerControlType.angle,
                                flags=int(MazdaFlags.GEN1 | MazdaFlags.STEER_TO_ZERO_EPS | MazdaFlags.ANGLE_EPS))


def _rail(v_ego):
  return float(np.interp(v_ego, *get_steer_rail_schedule(MAZDA)))


def _utilization(monkeypatch, CP, torque, v_ego, lateral_state='torqueState'):
  monkeypatch.setattr(ui_state, '_steer_rail_schedule', get_steer_rail_schedule(CP))
  monkeypatch.setattr(ui_state, 'sm', {
    'controlsState': SimpleNamespace(lateralControlState=SimpleNamespace(which=lambda: lateral_state)),
    'carOutput': SimpleNamespace(actuatorsOutput=SimpleNamespace(torque=torque)),
    'carState': SimpleNamespace(vEgo=v_ego),
  })
  ui_state._update_torque_utilization()
  return ui_state.torque_utilization


class TestTorqueUtilization(OpenpilotTestCase):
  # route 21d103861daeed11/000003db--f4124f0aa8/8, t=10.39: 620 counts at 19.7 m/s, pinned there
  # 0.7 s before steerSaturated; the upstream bar read 0.775 of that build's 800 scale
  @parameterized.expand([(19.69, 620 / 1200), (13.9, 676 / 1200), (10.3, 1048 / 1200)], names=('v_ego', 'torque'))
  def test_rail_is_full_scale(self, monkeypatch, v_ego, torque):
    assert _utilization(monkeypatch, MAZDA, torque, v_ego) == approx(1.0, abs=1e-3)

  def test_below_rail_is_proportional(self, monkeypatch):
    assert _utilization(monkeypatch, MAZDA, -310 / 1200, 20.0) == approx(-0.5, abs=1e-3)

  def test_no_ceiling_is_applied_torque(self, monkeypatch):
    assert _utilization(monkeypatch, structs.CarParams(brand='toyota'), 0.6, 20.0) == 0.6

  def test_torque_bar_reads_it(self, monkeypatch):
    _utilization(monkeypatch, MAZDA, _rail(19.69), 19.69)
    bar = TorqueBar()
    for _ in range(200):
      bar._update_state()
    assert bar._torque_filter.x == approx(-1.0, abs=1e-3)
