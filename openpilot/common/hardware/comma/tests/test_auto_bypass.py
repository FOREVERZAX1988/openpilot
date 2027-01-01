import sys
import types
import unittest
from unittest.mock import patch

try:
  import fcntl  # noqa: F401
except ImportError:
  sys.modules['fcntl'] = types.ModuleType('fcntl')

from openpilot.common.hardware.comma import auto_bypass
from openpilot.common.version import (
  sunnylink_consent_declined,
  sunnylink_consent_version,
  terms_version,
  terms_version_sp,
  training_version,
  training_version_sp,
)


class FakeParams:
  def __init__(self, initial=None):
    self.values = dict(initial or {})

  def get(self, key, return_default=False):
    return self.values.get(key)

  def get_bool(self, key):
    v = self.values.get(key)
    if isinstance(v, bytes):
      return v == b"1"
    return str(v) in ("1", "True", "true")

  def put(self, key, value, block=False):
    self.values[key] = value

  def put_bool(self, key, value, block=False):
    self.values[key] = b"1" if value else b"0"


class TestAutoBypass(unittest.TestCase):
  def test_no_touch_device_bypasses_onboarding(self):
    p = FakeParams({"CompletedTrainingVersion": "0", "HasAcceptedTerms": "0", "HasAcceptedTermsSP": "0"})
    with patch.object(auto_bypass, "needs_onboarding_bypass", return_value=True), \
         patch.object(auto_bypass, "cabin_camera_missing", return_value=False):
      changes = auto_bypass.apply_auto_bypass(p)
    self.assertEqual(changes["HasAcceptedTerms"], terms_version)
    self.assertEqual(changes["HasAcceptedTermsSP"], terms_version_sp)
    self.assertEqual(changes["CompletedTrainingVersion"], training_version)
    self.assertEqual(changes["CompletedTrainingVersionSP"], training_version_sp)
    self.assertEqual(changes["CompletedSunnylinkConsentVersion"], sunnylink_consent_declined)
    self.assertEqual(p.get("HasAcceptedTerms"), terms_version)
    self.assertEqual(p.get("HasAcceptedTermsSP"), terms_version_sp)
    self.assertEqual(p.get("CompletedTrainingVersion"), training_version)
    self.assertEqual(p.get("CompletedTrainingVersionSP"), training_version_sp)
    self.assertEqual(p.get("CompletedSunnylinkConsentVersion"), sunnylink_consent_declined)

  def test_no_touch_preserves_explicit_sunnylink_consent(self):
    p = FakeParams({"CompletedSunnylinkConsentVersion": sunnylink_consent_version, "SunnylinkEnabled": b"1"})
    with patch.object(auto_bypass, "needs_onboarding_bypass", return_value=True), \
         patch.object(auto_bypass, "cabin_camera_missing", return_value=False):
      changes = auto_bypass.apply_auto_bypass(p)
    self.assertNotIn("CompletedSunnylinkConsentVersion", changes)
    self.assertNotIn("SunnylinkEnabled", changes)
    self.assertEqual(p.get("CompletedSunnylinkConsentVersion"), sunnylink_consent_version)
    self.assertTrue(p.get_bool("SunnylinkEnabled"))

  def test_normal_device_untouched(self):
    p = FakeParams({"CompletedTrainingVersion": "0"})
    with patch.object(auto_bypass, "needs_onboarding_bypass", return_value=False), \
         patch.object(auto_bypass, "cabin_camera_missing", return_value=False):
      changes = auto_bypass.apply_auto_bypass(p)
    self.assertEqual(changes, {})
    self.assertEqual(p.get("CompletedTrainingVersion"), "0")

  def test_missing_cabin_camera_disables_dm(self):
    p = FakeParams({
      "CameraSensorLayout": "cam0:MISSING,cam1:OX03C10,cam2:MISSING",
      "DisableDM": b"0",
      "DriverMonitoringEnabled": b"1",
      "AlwaysOnDM": b"1",
    })
    with patch.object(auto_bypass, "needs_onboarding_bypass", return_value=False):
      changes = auto_bypass.apply_auto_bypass(p)
    self.assertTrue(p.get_bool("DisableDM"))
    self.assertFalse(p.get_bool("DriverMonitoringEnabled"))
    self.assertFalse(p.get_bool("AlwaysOnDM"))
    self.assertEqual(changes["DisableDM"], "1")
    self.assertEqual(changes["DriverMonitoringEnabled"], "0")
    self.assertEqual(changes["AlwaysOnDM"], "0")

  def test_camera_present_keeps_dm(self):
    p = FakeParams({"CameraSensorLayout": "cam0:OX03C10,cam1:OX03C10,cam2:OX03C10", "DisableDM": b"0"})
    with patch.object(auto_bypass, "needs_onboarding_bypass", return_value=False):
      changes = auto_bypass.apply_auto_bypass(p)
    self.assertEqual(changes, {})
    self.assertFalse(p.get_bool("DisableDM"))

  def test_cabin_camera_missing_detection(self):
    self.assertTrue(auto_bypass.cabin_camera_missing(FakeParams({"CameraSensorLayout": "cam2:MISSING"})))
    self.assertFalse(auto_bypass.cabin_camera_missing(FakeParams({"CameraSensorLayout": "cam2:OX03C10"})))
    self.assertFalse(auto_bypass.cabin_camera_missing(FakeParams({})))

  def test_needs_onboarding_bypass_with_hw_flags(self):
    with patch("openpilot.common.hardware.comma.hardware.probe_builtin_display", return_value=False):
      self.assertTrue(auto_bypass.needs_onboarding_bypass())
    with patch("openpilot.common.hardware.comma.hardware.probe_builtin_display", return_value=True), \
         patch("openpilot.common.hardware.HARDWARE.touch_wake_unavailable", return_value=True, create=True):
      self.assertTrue(auto_bypass.needs_onboarding_bypass())
    with patch("openpilot.common.hardware.comma.hardware.probe_builtin_display", return_value=True), \
         patch("openpilot.common.hardware.HARDWARE.touch_wake_unavailable", return_value=False, create=True):
      self.assertFalse(auto_bypass.needs_onboarding_bypass())


if __name__ == "__main__":
  unittest.main()
