"""
Copyright (c) 2026-, Zeph Leggett.

This file is part of zoompilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

The planner hook: off is upstream behaviour, on raises the e2e candidate, and the plan reports it.
"""
import numpy as np

from openpilot.common.test import approx
from openpilot.cereal import log, messaging
from openpilot.selfdrive.controls.lib.accel_boost import AccelBoost
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import T_IDXS as T_IDXS_MPC
from openpilot.selfdrive.controls.lib.accel_boost import AccelBoost
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner, LongitudinalPlanSource
from openpilot.sunnypilot.selfdrive.car.tests.fakes import FakeParams
from openpilot.sunnypilot.selfdrive.controls.lib.tests.test_experimental_gate import build_planner, build_sm
from openpilot.sunnypilot.selfdrive.controls.lib.e2e_set_speed.approach import approach_accel
from openpilot.sunnypilot.selfdrive.controls.lib.e2e_set_speed.controller import E2ESetSpeedController, Inhibit
import unittest

MODEL_ACCEL = 0.


def lead_mpc(mpc, accel: float) -> None:
  """The MPC holding a lead's gap at a steady accel, below the cruise candidate."""
  def update(radarstate, personality=None, **kwargs):
    # planner.update() now passes t_follow=... to the MPC (2026-11-03); this stub only needs to
    # accept it, the solution it plants is fixed.
    mpc.v_solution = mpc.x0[1] + accel * T_IDXS_MPC
    mpc.a_solution = np.full(len(T_IDXS_MPC), accel)
    mpc.j_solution = np.zeros(len(T_IDXS_MPC) - 1)
    mpc.source = LongitudinalPlanSource.lead0
  mpc.update = update


def no_lead_mpc(mpc) -> None:
  """The MPC with no lead chases its synthetic fast lead: the logged candidate sits near +2 m/s^2
  (p50 1.98), far above anything the floor asks for. Stub that rather than depend on the solver."""
  def update(radarstate, personality=None, **kwargs):
    mpc.v_solution = mpc.x0[1] + 2. * T_IDXS_MPC
    mpc.a_solution = np.full(len(T_IDXS_MPC), 2.)
    mpc.j_solution = np.zeros(len(T_IDXS_MPC) - 1)
    mpc.source = LongitudinalPlanSource.lead0
  mpc.update = update


def planner_sm():
  # the experimental gate's fixture: openpilot long, 20 m/s under a 100 km/h set speed; a model holding its pace
  sm = build_sm()
  model = sm['modelV2'].as_builder()
  model.action.desiredAcceleration = MODEL_ACCEL
  sm['modelV2'] = model.as_reader()
  return sm


class FixedBoost(AccelBoost):
  """upstream's boost as a constant on the model's accel"""
  def __init__(self, boost: float):
    super().__init__()
    self.boost = boost

  def reset(self):
    pass

  def update(self, sm, output_a_target_e2e, curve_offset):
    return output_a_target_e2e + self.boost


def run_planner(enabled: bool, frames: int = 200, boost: float = 0.1) -> LongitudinalPlanner:
  planner = build_planner()
  planner.accel_boost = FixedBoost(boost)
  no_lead_mpc(planner.mpc)
  planner.e2e_set_speed = E2ESetSpeedController(params=FakeParams(ExperimentalModeSetSpeed=enabled))
  sm = planner_sm()
  for _ in range(frames):
    planner.update(sm)
  return planner










def gas_pressed_planner(enabled: bool) -> LongitudinalPlanner:
  """Model-limited with the gas held: upstream's boost latches eligibility, then learns."""
  planner = run_planner(enabled, frames=1)  # the first frame installs the gated boost
  # This fixture asserts upstream's gas-boost contract. On a device with
  # AccelBoostSP=True, planner.update() swaps in the fork's probability-driven boost,
  # which has no gas learning at all. Install the upstream object explicitly and stop
  # update_params() from swapping it back out during the 50 gas-pressed frames.
  planner.accel_boost_sp.update_params = lambda: False
  if not enabled:
    planner.accel_boost = AccelBoost()
  planner.accel_boost.total_boost = 0.1
  planner.accel_boost.boost_eligible = True
  sm = planner_sm()
  car_state = sm['carState'].as_builder()
  car_state.gasPressed = True
  sm['carState'] = car_state.as_reader()
  for _ in range(50):
    planner.update(sm)
  return planner


class TestPlannerHook(unittest.TestCase):
  def test_off_is_upstream(self):
    planner = run_planner(False)
    assert planner.mpc.source == LongitudinalPlanSource.e2e
    # upstream's boost starts at its aggressive minimum (the fixture's personality)
    assert planner.output_a_target == approx(MODEL_ACCEL + planner.accel_boost.total_boost)
    assert planner.e2e_set_speed.inhibit == Inhibit.disabled

  def test_on_raises_the_e2e_candidate(self):
    planner = run_planner(True)
    assert planner.e2e_set_speed.inhibit == Inhibit.none
    # the model holding at 0 under the set speed: lifted at the approach pace, below the cruise law's
    approach = approach_accel(planner.v_ego, planner.output_v_target, planner_sm()['selfdriveState'].personality.raw)
    # the floor is the tightest of the MPC, cruise and approach candidates, so the lift may
    # sit below the approach pace; it must still lift the model and never exceed that pace
    assert 0. < planner.e2e_set_speed.lift <= approach
    assert planner.e2e_set_speed.lift == approx(planner.e2e_set_speed.floor)
    assert planner.output_a_target == approx(planner.e2e_set_speed.lift + MODEL_ACCEL)
    assert planner.a_cruise >= planner.output_a_target

  def test_behind_a_lead_follows_as_chill(self):
    # the model hanging back behind a lead the MPC would close on: lifted to the MPC, not past it
    planner = run_planner(True, frames=0)
    lead_mpc(planner.mpc, 0.3)
    sm = planner_sm()
    for _ in range(200):
      planner.update(sm)
    assert planner.e2e_set_speed.lift == approx(0.3)
    assert planner.output_a_target == approx(0.3)

  def test_plan_reports_the_floor(self):
    planner = run_planner(True)
    pm = messaging.PubMaster(['longitudinalPlanSP'])
    sent = {}
    pm.send = lambda service, msg: sent.update({service: msg})
    planner.publish_longitudinal_plan_sp(planner_sm(), pm)
    report = sent['longitudinalPlanSP'].longitudinalPlanSP.zoompilot.e2eSetSpeed
    assert report.inhibit == Inhibit.none
    assert report.boost == approx(planner.e2e_set_speed.lift)
    assert (report.gain, report.fade) == (1., 1.)

  def test_gas_boost_only_without_the_floor(self):
    # the fixture drives on aggressive, where upstream's boost starts at 0.1 without any gas press
    assert planner_sm()['selfdriveState'].personality == log.LongitudinalPersonality.aggressive
    assert gas_pressed_planner(False).accel_boost.total_boost >= 0.1
    on = gas_pressed_planner(True)
    assert (on.accel_boost.total_boost, on.accel_boost.boost_eligible) == (0., False)
    assert on.output_a_target == approx(on.e2e_set_speed.lift + MODEL_ACCEL)
