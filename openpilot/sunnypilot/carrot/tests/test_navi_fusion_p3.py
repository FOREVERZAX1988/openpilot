"""P3 information layer tests: big-crossroad image + toll fee exposure.

The P3 slice of ``carrotNaviFusionSP`` (``crossImageCode`` / ``crossImageUrl`` /
``tollFeeText``) is exposed through ``carrot_navi_control`` under the default-off
``CarrotNavCrossImageEnabled`` gate. These tests lock:

  * the gate defaults to off and hides every field (no exposure at all),
  * an enabled gate passes the three fields through with the key names the
    existing HUD exits already use (``CarrotNaviCrossroad`` JSON /
    ``CarrotNaviImage`` payload),
  * malformed / absent input never produces a payload (no invented values),
  * the existing 7714 control parse behaviour is untouched,
  * the registered contract (params_keys.h default "0", cereal ordinals) is
    actually present in the source tree (libparams_c.so / capnp regeneration is
    a device-side step, so the text contract is checked here).

Run:
  PYTHONPATH=. python -m unittest openpilot.sunnypilot.carrot.tests.test_navi_fusion_p3 -v
"""
import re
import unittest
from pathlib import Path
from types import SimpleNamespace

from openpilot.sunnypilot.carrot.carrot_navi_control import (
  CROSS_IMAGE_GATE_PARAM,
  CROSS_IMAGE_URL_MAX_CHARS,
  TOLL_FEE_TEXT_MAX_CHARS,
  NaviCrossImageControl,
  cross_image_control_from_fusion,
  parse_carrot_navi_control,
  parse_navi_cross_image_control,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
PARAMS_KEYS_H = REPO_ROOT / "openpilot" / "common" / "params_keys.h"
LOG_CAPNP = REPO_ROOT / "openpilot" / "cereal" / "log.capnp"
CUSTOM_CAPNP = REPO_ROOT / "openpilot" / "cereal" / "custom.capnp"

FUSION_STATE = {
  "crossImageCode": 42,
  "crossImageUrl": "https://example.com/cross.png",
  "tollFeeText": "15 元",
}


class _FakeParams:
  """Params stand-in for the gate read (``read_bool`` only uses get_bool)."""

  def __init__(self, values=None, *, missing=()):
    self.values = dict(values or {})
    self.missing = set(missing)

  def get_bool(self, key, block=False):
    if key in self.missing:
      raise type("UnknownKeyName", (Exception,), {})(key)
    return bool(self.values.get(key, False))

  def get(self, key, block=False, return_default=False):
    if key in self.missing:
      raise type("UnknownKeyName", (Exception,), {})(key)
    if key in self.values:
      return self.values[key]
    return False if return_default else None


class TestNaviCrossImageGate(unittest.TestCase):
  def test_gate_parameter_name_matches_the_registered_key(self):
    self.assertEqual(CROSS_IMAGE_GATE_PARAM, "CarrotNavCrossImageEnabled")

  def test_gate_off_is_the_default_and_exposes_nothing(self):
    ctrl = parse_navi_cross_image_control(FUSION_STATE)
    self.assertFalse(ctrl.enabled)
    self.assertFalse(ctrl.available)
    self.assertEqual(ctrl, NaviCrossImageControl())
    self.assertEqual(ctrl.cross_image_code, 0)
    self.assertEqual(ctrl.cross_image_url, "")
    self.assertEqual(ctrl.toll_fee_text, "")
    self.assertIsNone(ctrl.as_crossroad_payload())
    self.assertIsNone(ctrl.as_navi_image_patch())

  def test_gate_on_exposes_code_url_and_toll_fee(self):
    ctrl = parse_navi_cross_image_control(FUSION_STATE, enabled=True)
    self.assertTrue(ctrl.enabled)
    self.assertTrue(ctrl.available)
    self.assertEqual(ctrl.cross_image_code, 42)
    self.assertEqual(ctrl.cross_image_url, "https://example.com/cross.png")
    self.assertEqual(ctrl.toll_fee_text, "15 元")

  def test_gate_resolved_from_params_defaults_off(self):
    # Unset key (registered default "0"): nothing exposed.
    ctrl = cross_image_control_from_fusion(FUSION_STATE, params=_FakeParams())
    self.assertFalse(ctrl.enabled)
    self.assertIsNone(ctrl.as_crossroad_payload())

    # Registered key still missing from an older libparams_c.so: also off.
    stale = _FakeParams(missing=(CROSS_IMAGE_GATE_PARAM,))
    ctrl = cross_image_control_from_fusion(FUSION_STATE, params=stale)
    self.assertFalse(ctrl.enabled)
    self.assertIsNone(ctrl.as_crossroad_payload())

    # No params handle at all: off rather than "assume enabled".
    self.assertFalse(cross_image_control_from_fusion(FUSION_STATE).enabled)

  def test_gate_on_from_params_exposes_the_three_fields(self):
    params = _FakeParams({CROSS_IMAGE_GATE_PARAM: True})
    ctrl = cross_image_control_from_fusion(FUSION_STATE, params=params)
    self.assertTrue(ctrl.enabled)
    self.assertEqual(ctrl.cross_image_code, 42)
    self.assertEqual(ctrl.cross_image_url, "https://example.com/cross.png")
    self.assertEqual(ctrl.toll_fee_text, "15 元")

    # Explicit gate wins over params (caller already resolved it).
    off = cross_image_control_from_fusion(FUSION_STATE, params=params, enabled=False)
    self.assertFalse(off.enabled)
    self.assertIsNone(off.as_crossroad_payload())

  def test_disabled_control_builders_stay_empty_even_with_data(self):
    ctrl = NaviCrossImageControl(
      enabled=False, cross_image_code=42,
      cross_image_url="https://example.com/cross.png", toll_fee_text="15 元",
    )
    self.assertFalse(ctrl.available)
    self.assertIsNone(ctrl.as_crossroad_payload())
    self.assertIsNone(ctrl.as_navi_image_patch())


class TestNaviCrossImagePayloads(unittest.TestCase):
  def test_crossroad_payload_uses_the_existing_hud_param_keys(self):
    # carrot_man writes CarrotNaviCrossroad with imageCode / imageUrl
    # (carrot_man.py:2430-2437); the P3 hint reuses those names so a consumer of
    # that JSON can read it unchanged, and adds tollFeeText.
    ctrl = parse_navi_cross_image_control(FUSION_STATE, enabled=True)
    self.assertEqual(ctrl.as_crossroad_payload(), {
      "imageCode": 42,
      "imageUrl": "https://example.com/cross.png",
      "tollFeeText": "15 元",
    })
    # distanceM is not carried by the fusion struct and is not invented.
    self.assertNotIn("distanceM", ctrl.as_crossroad_payload())

  def test_crossroad_payload_omits_the_toll_field_when_absent(self):
    ctrl = parse_navi_cross_image_control(
      {"crossImageCode": 7, "crossImageUrl": "https://example.com/a.png"}, enabled=True,
    )
    self.assertEqual(ctrl.as_crossroad_payload(), {
      "imageCode": 7,
      "imageUrl": "https://example.com/a.png",
    })

  def test_toll_fee_alone_is_an_available_hint(self):
    ctrl = parse_navi_cross_image_control({"tollFeeText": "20 元"}, enabled=True)
    self.assertTrue(ctrl.available)
    self.assertEqual(ctrl.as_crossroad_payload(), {"imageCode": 0, "imageUrl": "", "tollFeeText": "20 元"})
    # Without a URL the image payload has nothing to patch.
    self.assertIsNone(ctrl.as_navi_image_patch())

  def test_navi_image_patch_is_url_only(self):
    ctrl = parse_navi_cross_image_control(FUSION_STATE, enabled=True)
    patch = ctrl.as_navi_image_patch()
    self.assertEqual(patch, {"imageUrl": "https://example.com/cross.png"})
    # The bytes path of CarrotNaviImage (imageBase64 / imageHash) is not faked.
    self.assertNotIn("imageBase64", patch)
    self.assertNotIn("imageHash", patch)

  def test_empty_state_is_never_available(self):
    empty = parse_navi_cross_image_control({}, enabled=True)
    self.assertTrue(empty.enabled)
    self.assertFalse(empty.available)
    self.assertIsNone(empty.as_crossroad_payload())
    self.assertIsNone(empty.as_navi_image_patch())


class TestNaviCrossImageTolerance(unittest.TestCase):
  def test_absent_or_wrong_type_state_stays_empty(self):
    for data in (None, {}, "text", 17, [], [1, 2]):
      ctrl = parse_navi_cross_image_control(data, enabled=True)
      self.assertFalse(ctrl.available, data)
      self.assertEqual(ctrl.cross_image_code, 0)
      self.assertEqual(ctrl.cross_image_url, "")
      self.assertEqual(ctrl.toll_fee_text, "")
      self.assertIsNone(ctrl.as_crossroad_payload())

  def test_malformed_fields_are_clamped_not_passed_through(self):
    ctrl = parse_navi_cross_image_control(
      {"crossImageCode": -9, "crossImageUrl": "  https://x/y.png  ", "tollFeeText": "  15 元  "},
      enabled=True,
    )
    self.assertEqual(ctrl.cross_image_code, 0)  # negative code never forwarded
    self.assertEqual(ctrl.cross_image_url, "https://x/y.png")
    self.assertEqual(ctrl.toll_fee_text, "15 元")
    self.assertTrue(ctrl.available)  # url still makes it usable

    garbage = parse_navi_cross_image_control(
      {"crossImageCode": "abc", "crossImageUrl": None, "tollFeeText": None}, enabled=True,
    )
    self.assertEqual(garbage.cross_image_code, 0)
    self.assertEqual(garbage.cross_image_url, "")
    self.assertEqual(garbage.toll_fee_text, "")
    self.assertFalse(garbage.available)
    self.assertIsNone(garbage.as_crossroad_payload())

    # A non-string toll fee is stringified rather than dropped (same coercion
    # the rest of this module uses for text fields).
    numeric_fee = parse_navi_cross_image_control({"tollFeeText": 3}, enabled=True)
    self.assertEqual(numeric_fee.toll_fee_text, "3")
    self.assertTrue(numeric_fee.available)

  def test_oversized_fields_are_truncated(self):
    long_url = "https://example.com/" + "a" * (CROSS_IMAGE_URL_MAX_CHARS * 2)
    long_fee = "费" * (TOLL_FEE_TEXT_MAX_CHARS * 2)
    ctrl = parse_navi_cross_image_control(
      {"crossImageUrl": long_url, "tollFeeText": long_fee}, enabled=True,
    )
    self.assertEqual(len(ctrl.cross_image_url), CROSS_IMAGE_URL_MAX_CHARS)
    self.assertEqual(len(ctrl.toll_fee_text), TOLL_FEE_TEXT_MAX_CHARS)

  def test_reads_a_capnp_style_reader_as_well_as_a_dict(self):
    reader = SimpleNamespace(crossImageCode=5, crossImageUrl="https://e/x.png", tollFeeText="3 元")
    ctrl = parse_navi_cross_image_control(reader, enabled=True)
    self.assertEqual(
      (ctrl.cross_image_code, ctrl.cross_image_url, ctrl.toll_fee_text),
      (5, "https://e/x.png", "3 元"),
    )

    class _Broken:
      @property
      def crossImageUrl(self):
        raise RuntimeError("boom")

    broken = parse_navi_cross_image_control(_Broken(), enabled=True)
    self.assertFalse(broken.available)


class TestExistingControlParseUnchanged(unittest.TestCase):
  """carrot_navi_control's 7714 gating predates P3 and must behave the same."""

  def test_schema_or_connection_gate_still_rejects(self):
    self.assertIsNone(parse_carrot_navi_control({"schemaVersion": 2, "connected": True}))
    self.assertIsNone(parse_carrot_navi_control({"schemaVersion": 1, "connected": False}))
    self.assertIsNone(parse_carrot_navi_control({}))

  def test_minimal_valid_payload_still_parses(self):
    control = parse_carrot_navi_control({"schemaVersion": 1, "connected": True, "sessionId": "s1"})
    self.assertIsNotNone(control)
    self.assertEqual(control.session_id, "s1")
    self.assertFalse(control.off_route)
    self.assertFalse(control.guidance_active)
    self.assertIsNone(control.speed.road_limit_kph)
    self.assertIsNone(control.road_category)


class TestP3ContractInSource(unittest.TestCase):
  """Text-level contract checks (no capnp / libparams build needed)."""

  def test_p3_params_are_registered_default_off(self):
    source = PARAMS_KEYS_H.read_text(encoding="utf-8")
    for key in ("CarrotNavVoicePassthroughEnabled", "CarrotNavCrossImageEnabled"):
      match = re.search(r'\{"' + key + r'",\s*\{[^}]*\bBOOL,\s*"0"\}\}', source)
      self.assertIsNotNone(match, f"{key} must be registered as BOOL default 0")
      self.assertIn("PERSISTENT", match.group(0))

  def test_fusion_state_is_an_event_member(self):
    source = LOG_CAPNP.read_text(encoding="utf-8")
    self.assertRegex(source, r"carrotNaviFusionSP\s+@\d+\s*:\s*Custom\.CarrotNaviFusionStateSP\s*;")

  def test_fusion_state_carries_the_p3_fields(self):
    source = CUSTOM_CAPNP.read_text(encoding="utf-8")
    start = source.find("struct CarrotNaviFusionStateSP")
    self.assertNotEqual(start, -1)
    block = source[start:]
    for field, ordinal, typ in (
      ("voiceText", 19, "Text"),
      ("voiceSeq", 20, "UInt32"),
      ("crossImageCode", 21, "Int32"),
      ("crossImageUrl", 22, "Text"),
      ("tollFeeText", 23, "Text"),
    ):
      self.assertRegex(
        block, rf"{field}\s+@{ordinal}\s*:\s*{typ}\s*;",
        f"{field} @{ordinal} :{typ} missing from CarrotNaviFusionStateSP",
      )


if __name__ == "__main__":
  unittest.main()
