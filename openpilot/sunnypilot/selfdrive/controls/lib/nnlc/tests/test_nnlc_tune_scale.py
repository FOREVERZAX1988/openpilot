"""
Copyright (c) 2026-, Zeph Leggett.

This file is part of zoompilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

NNLC's models were trained on upstream's STEER_MAX in request counts; a Mazda commands 1200
delivered counts, so their torque is scaled by 800 x 0.94 (the EPS's highway gain) / 1200.
"""
import unittest

from opendbc.car.car_helpers import interfaces
from opendbc.car.mazda.values import CAR as MAZDA
from opendbc.car.structs import car
from opendbc.car.toyota.values import CAR as TOYOTA
from opendbc.car.vehicle_model import VehicleModel
from openpilot.cereal import log
from openpilot.common.mock.generators import generate_deviceMotion
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.car.helpers import convert_to_capnp
from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque
from openpilot.selfdrive.locationd.helpers import Pose
from openpilot.sunnypilot.selfdrive.car import interfaces as sunnypilot_interfaces
from openpilot.sunnypilot.selfdrive.controls.lib.nnlc.tests.test_nnlc import generate_modelV2

NN_TORQUE = 0.3


def nnlc_controller(car_name):
  params = Params()
  params.put_bool("NeuralNetworkLateralControl", True, block=True)
  CarInterface = interfaces[car_name]
  CP = CarInterface.get_non_essential_params(car_name)
  CP_SP = CarInterface.get_non_essential_params_sp(CP, car_name)
  CI = CarInterface(CP, CP_SP)
  sunnypilot_interfaces.setup_interfaces(CI, params)
  controller = LatControlTorque(CP.as_reader(), convert_to_capnp(CP_SP).as_reader(), CI, DT_CTRL)
  return CP, controller


class TestNnlcTuneScale(unittest.TestCase):

  def test_nn_feedforward_on_steer_max(self):
    for car_name, scale in [(MAZDA.MAZDA_CX5_2022, 800 / 1200), (TOYOTA.TOYOTA_RAV4, 1.0)]:
      with self.subTest(car_name=car_name):
        with OpenpilotPrefix():
          CP, controller = nnlc_controller(car_name)
          ext = controller.extension
          self.assertFalse(ext._nnlc_enabled)  # no model yet
          ext.update_model_v2(generate_modelV2().modelV2)
          self.assertTrue(ext._nnlc_enabled)
          ext.model.evaluate = lambda _: NN_TORQUE
          ext.model.friction_override = False

          CS = car.CarState.new_message(vEgo=30.0)
          pose = Pose.from_device_motion(generate_deviceMotion().deviceMotion)
          controller.update(True, CS, VehicleModel(CP), log.VehicleParameters.new_message(), False, 0.0, pose, False, 0.2)
          self.assertAlmostEqual(ext._ff, NN_TORQUE * scale)
