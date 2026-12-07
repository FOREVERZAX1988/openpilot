#!/usr/bin/env python3
"""Tests for tools/ci/check_control_trace.py.

Ported from StarPilot's starpilot/validation/tests/test_control_modes.py
(MIT, comma 2018 lineage; see NOTICE.md). Converted to unittest because this
project removed pytest - see AGENTS.md.

The fixtures below are validator fixtures, not recordings from a supported
vehicle. A passing trace says the recorded evidence matches the declared
contract; it never qualifies a car.
"""

import copy
import json
from pathlib import Path
import tempfile
import unittest

from openpilot.common.repo_tools import load

_trace = load('ci/check_control_trace.py')
AXES = _trace.AXES
CONFIG_HASHES = _trace.CONFIG_HASHES
MODES = _trace.MODES
SCENARIOS = _trace.SCENARIOS
configuration_id = _trace.configuration_id
validate_matrix = _trace.validate_matrix
validate_trace = _trace.validate_trace
main = _trace.main


def fixture(mode="combined", owner="system", kind="synthetic"):
  """A validator fixture, not a recording from a supported vehicle."""
  configuration = {
    "platform": "VALIDATOR_FIXTURE", "device": "host", "harness": "fixture", "policy_id": "fixture-policy-v1",
    "source_commit": "a" * 40, "longitudinal_owner": owner, "supported_modes": list(MODES),
    **dict.fromkeys(CONFIG_HASHES, "b" * 64),
  }
  selected = dict(zip(AXES, MODES[mode], strict=True))
  active = selected | {"longitudinal": selected["longitudinal"] and owner == "system"}
  stock = selected["longitudinal"] and owner == "stock"
  frame = {
    "time_ns": 0, "mode": mode, "event": None,
    "observed": {
      "request": active.copy(), "permission": dict.fromkeys(AXES, True), "effective": active.copy(),
      "command_active": active.copy(), "blocking_fault": dict.fromkeys(AXES, False),
      "input_fresh": dict.fromkeys(AXES, True), "displayed_active": active.copy(),
      "control_can_observed": True, "safety_feedback_fresh": True, "stock_acc_active": stock,
    },
    "expected": {"effective": active.copy(), "command_active": active.copy(), "displayed_active": active.copy(), "stock_acc_active": stock},
  }
  frames = [frame, copy.deepcopy(frame)]
  frames[1]["time_ns"] = 10_000_000
  return {
    "schema_version": 1, "case_id": "fixture-" + mode, "scenario": "mode_" + mode, "evidence_kind": kind,
    "configuration": configuration, "recording_sha256": "c" * 64,
    "requirements": {"minimum_frames": 2, "max_frame_gap_ns": 20_000_000, "required_events": []}, "frames": frames,
  }


class TestControlModeContract(unittest.TestCase):
  def test_four_modes_are_distinct(self):
    for mode in MODES:
      with self.subTest(mode=mode):
        report = validate_trace(fixture(mode))
        self.assertEqual(report["status"], "pass", report)
        self.assertEqual(report["vehicle_qualification"], "not_established")

  def test_lateral_only_rejects_longitudinal_command(self):
    trace = fixture("lateral_only")
    trace["frames"][0]["observed"]["command_active"]["longitudinal"] = True
    self.assertEqual(validate_trace(trace)["status"], "failed")

  def test_longitudinal_only_rejects_lateral_command(self):
    trace = fixture("longitudinal_only")
    trace["frames"][0]["observed"]["command_active"]["lateral"] = True
    self.assertEqual(validate_trace(trace)["status"], "failed")

  def test_off_rejects_either_axis_even_if_expected(self):
    for axis in AXES:
      trace = fixture("off")
      trace["frames"][0]["observed"]["command_active"][axis] = True
      trace["frames"][0]["expected"]["command_active"][axis] = True
      self.assertEqual(validate_trace(trace)["status"], "failed")

  def test_stock_acc_is_separate_from_host_longitudinal(self):
    trace = fixture(owner="stock")
    self.assertEqual(validate_trace(trace)["status"], "pass")
    trace["frames"][0]["observed"]["command_active"]["longitudinal"] = True
    self.assertEqual(validate_trace(trace)["status"], "failed")

  def test_longitudinal_without_system_owner_is_rejected(self):
    trace = fixture(owner="none")
    report = validate_trace(trace)
    self.assertIn("no owner", " ".join(report["uncovered"]) + " ".join(report["failures"]))

  def test_permission_is_required_for_an_active_command(self):
    trace = fixture("combined")
    trace["frames"][0]["observed"]["permission"]["lateral"] = False
    self.assertEqual(validate_trace(trace)["status"], "failed")

  def test_stale_input_blocks_an_effective_axis(self):
    trace = fixture("combined")
    trace["frames"][0]["observed"]["input_fresh"]["lateral"] = False
    self.assertEqual(validate_trace(trace)["status"], "failed")

  def test_blocking_fault_forbids_activity(self):
    trace = fixture("combined")
    trace["frames"][0]["observed"]["blocking_fault"]["longitudinal"] = True
    self.assertEqual(validate_trace(trace)["status"], "failed")

  def test_missing_control_can_is_unknown_not_inactive(self):
    trace = fixture("combined")
    trace["frames"][0]["observed"]["control_can_observed"] = False
    report = validate_trace(trace)
    self.assertEqual(report["status"], "uncovered")
    self.assertTrue(any("control CAN not observed" in gap for gap in report["uncovered"]))

  def test_timestamps_must_strictly_increase(self):
    trace = fixture("combined")
    trace["frames"][1]["time_ns"] = 0
    report = validate_trace(trace)
    self.assertEqual(report["status"], "error")

  def test_a_gap_beyond_the_contract_is_uncovered(self):
    trace = fixture("combined")
    trace["frames"][1]["time_ns"] = 500_000_000
    report = validate_trace(trace)
    self.assertEqual(report["status"], "uncovered")

  def test_configuration_identity_ignores_key_order(self):
    first = fixture()["configuration"]
    second = {k: first[k] for k in reversed(list(first))}
    self.assertEqual(configuration_id(first), configuration_id(second))

  def test_configuration_identity_changes_with_content(self):
    first = fixture()["configuration"]
    second = copy.deepcopy(first)
    second["policy_id"] = "other-policy"
    self.assertNotEqual(configuration_id(first), configuration_id(second))


class TestControlModeMatrix(unittest.TestCase):
  def test_synthetic_evidence_cannot_satisfy_the_matrix(self):
    documents = [fixture(mode) for mode in MODES]
    configurations = [fixture()["configuration"]]
    report = validate_matrix(documents, configurations)
    self.assertNotEqual(report["status"], "pass")

  def test_matrix_requires_every_scenario(self):
    documents = [fixture(mode) for mode in MODES]
    configurations = [fixture()["configuration"]]
    report = validate_matrix(documents, configurations)
    self.assertEqual(report["vehicle_qualification"], "not_established")
    missing_scenarios = {entry["scenario"] for entry in report["uncovered"] if "scenario" in entry}
    self.assertTrue(missing_scenarios.issubset(set(SCENARIOS)))
    self.assertTrue(missing_scenarios)

  def test_empty_configuration_list_is_rejected(self):
    report = validate_matrix([fixture()], [])
    self.assertNotEqual(report["status"], "pass")


class TestControlTraceCli(unittest.TestCase):
  def test_cli_passes_a_valid_trace_and_writes_a_report(self):
    with tempfile.TemporaryDirectory() as tmp:
      trace_path = Path(tmp) / "trace.json"
      out_path = Path(tmp) / "report.json"
      trace_path.write_text(json.dumps(fixture()), encoding="utf-8")
      code = main([str(trace_path), "--output", str(out_path)])
      self.assertEqual(code, 0)
      report = json.loads(out_path.read_text(encoding="utf-8"))
      self.assertEqual(report["status"], "pass")
      self.assertEqual(report["vehicle_qualification"], "not_established")

  def test_cli_fails_an_invalid_trace(self):
    with tempfile.TemporaryDirectory() as tmp:
      trace_path = Path(tmp) / "trace.json"
      trace = fixture("lateral_only")
      trace["frames"][0]["observed"]["command_active"]["longitudinal"] = True
      trace_path.write_text(json.dumps(trace), encoding="utf-8")
      self.assertEqual(main([str(trace_path)]), 1)

  def test_cli_reports_a_broken_file_as_error(self):
    with tempfile.TemporaryDirectory() as tmp:
      trace_path = Path(tmp) / "trace.json"
      trace_path.write_text("{not json", encoding="utf-8")
      self.assertEqual(main([str(trace_path)]), 1)


if __name__ == "__main__":
  unittest.main()
