"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
"""Stage-4 param-write safety tests: internal-key 403, range clamp, backup filtering.

Covers the three P0 gaps on the 7000 write paths:
- /api/param_set (and every other writer through `params_typed.set_param_value`)
  refuses internal session keys, AGNOS-owned keys and onroad-blocked keys;
- numeric writes are clamped to the catalog's min/max/nonzero_min and the
  adjusted value is what gets stored *and* returned;
- backup export leaves internal keys out, and restore skips them (plus
  BACKUP_EXCLUDED_PARAMS and onroad-blocked keys) without failing.
"""
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from openpilot.sunnypilot.carrot.server.features import params as params_feature
from openpilot.sunnypilot.carrot.server.services import params_backup
from openpilot.sunnypilot.carrot.server.services.params import INTERNAL_SESSION_PARAMS
from openpilot.sunnypilot.carrot.server.services.params_typed import (
  ParamForbiddenError,
  set_param_value,
)


class FakeKeyType:
  def __init__(self, name: str) -> None:
    self.name = name


INT, BOOL, STRING, FLOAT = (FakeKeyType(n) for n in ("INT", "BOOL", "STRING", "FLOAT"))


class FakeParams:
  """Just enough of `Params` for the write paths: no compiled store needed."""

  def __init__(self, keys, onroad=False):
    self.types = keys
    self.values = {}
    self.onroad = onroad

  def check_key(self, key):
    if key not in self.types:
      raise KeyError(key)

  def get_type(self, key):
    return self.types[key]

  def put(self, key, value):
    self.values[key] = value

  def get(self, key, block=False, return_default=False):
    return self.values.get(key)

  def get_bool(self, key):
    if key == "IsOnroad":
      return self.onroad
    return bool(self.values.get(key))

  def all_keys(self):
    return list(self.types)

  def get_default_value(self, key):
    return 0


def int_params(extra_keys=None, onroad=False):
  keys = {"SomeSetting": INT, "PlainInt": INT, "SomeFloat": FLOAT, "CarMake": STRING,
          "DriverMonitoringEnabled": BOOL, "DriverMonitoringSessionDisabled": BOOL,
          "TailscaleState": STRING}
  keys.update(extra_keys or {})
  return FakeParams(keys, onroad=onroad)


CLAMP_SETTING = {"min": 0, "max": 60, "default": 5}


class TestParamWriteGuards(unittest.TestCase):

  def test_internal_key_write_raises_forbidden(self):
    params = int_params()
    for key in INTERNAL_SESSION_PARAMS:
      with self.assertRaises(ParamForbiddenError):
        set_param_value(params, key, 1)
    self.assertNotIn("DriverMonitoringSessionDisabled", params.values)

  def test_agnos_owned_key_write_raises_forbidden(self):
    params = int_params()
    with self.assertRaises(ParamForbiddenError):
      set_param_value(params, "TailscaleState", "1")

  def test_blocked_onroad_key_write_raises_forbidden(self):
    params = int_params(onroad=True)
    with self.assertRaises(ParamForbiddenError):
      set_param_value(params, "CarMake", "toyota")

  def test_blocked_key_write_allowed_offroad(self):
    params = int_params(onroad=False)
    stored = set_param_value(params, "CarMake", "toyota")
    self.assertEqual(params.values["CarMake"], "toyota")
    self.assertEqual(stored, "toyota")

  @mock.patch("openpilot.sunnypilot.carrot.server.services.params_typed._catalog_setting",
              return_value=CLAMP_SETTING)
  def test_over_range_write_is_clamped(self, _catalog):
    params = int_params()
    stored = set_param_value(params, "SomeSetting", 100)
    self.assertEqual(stored, 60)
    self.assertEqual(params.values["SomeSetting"], 60)

  @mock.patch("openpilot.sunnypilot.carrot.server.services.params_typed._catalog_setting",
              return_value=CLAMP_SETTING)
  def test_under_range_write_is_clamped(self, _catalog):
    params = int_params()
    stored = set_param_value(params, "SomeSetting", -5)
    self.assertEqual(stored, 0)
    self.assertEqual(params.values["SomeSetting"], 0)

  @mock.patch("openpilot.sunnypilot.carrot.server.services.params_typed._catalog_setting",
              return_value={"min": 0, "max": 60, "default": 5, "nonzero_min": 5})
  def test_nonzero_min_lifts_small_values(self, _catalog):
    params = int_params()
    stored = set_param_value(params, "SomeSetting", 2)
    self.assertEqual(stored, 5)
    self.assertEqual(params.values["SomeSetting"], 5)

  @mock.patch("openpilot.sunnypilot.carrot.server.services.params_typed._catalog_setting",
              return_value=CLAMP_SETTING)
  def test_in_range_write_untouched(self, _catalog):
    params = int_params()
    stored = set_param_value(params, "SomeSetting", 42)
    self.assertEqual(stored, 42)


class TestParamBackupFiltering(unittest.TestCase):

  def test_backup_export_excludes_internal_keys(self):
    params = int_params()
    values = params_backup.get_all_param_values_for_backup(params)
    self.assertNotIn("DriverMonitoringSessionDisabled", values)   # INTERNAL_SESSION_PARAMS
    self.assertNotIn("TailscaleState", values)                   # AGNOS_OWNED_PARAMS
    self.assertNotIn("DriverMonitoringEnabled", values)          # BACKUP_EXCLUDED_PARAMS
    self.assertIn("PlainInt", values)

  def test_backup_param_names_exclude_internal_keys(self):
    names = params_backup._backup_param_names(int_params())
    self.assertNotIn("DriverMonitoringSessionDisabled", names)
    self.assertNotIn("TailscaleState", names)
    self.assertNotIn("DriverMonitoringEnabled", names)

  def test_restore_skips_internal_keys(self):
    params = int_params()
    values = {"PlainInt": 7, "DriverMonitoringSessionDisabled": 1, "TailscaleState": "1",
              "DriverMonitoringEnabled": 0}
    result = params_backup.restore_param_values_from_backup(params, values)
    self.assertEqual(result["ok_cnt"], 1)
    self.assertEqual(result["fail_cnt"], 0)
    self.assertEqual(params.values.get("PlainInt"), 7)
    self.assertNotIn("DriverMonitoringSessionDisabled", params.values)
    self.assertNotIn("TailscaleState", params.values)
    self.assertNotIn("DriverMonitoringEnabled", params.values)

  def test_restore_refuses_blocked_key_onroad(self):
    params = int_params(onroad=True)
    result = params_backup.restore_param_values_from_backup(params, {"CarMake": "toyota"})
    self.assertEqual(result["ok_cnt"], 0)
    self.assertEqual(result["fail_cnt"], 1)
    self.assertNotIn("CarMake", params.values)

  def test_restore_preview_marks_internal_keys_invalid(self):
    params = int_params()
    preview = params_backup.preview_param_restore_values(
      params, {"DriverMonitoringSessionDisabled": 1, "PlainInt": 3})
    by_key = {entry["key"]: entry for entry in preview["entries"]}
    self.assertEqual(by_key["DriverMonitoringSessionDisabled"]["status"], "invalid")
    self.assertFalse(by_key["DriverMonitoringSessionDisabled"]["apply"])
    self.assertEqual(by_key["PlainInt"]["status"], "changed")


class TestParamSetHttp(unittest.IsolatedAsyncioTestCase):

  async def test_internal_key_answers_403(self):
    params = int_params()
    app = web.Application()
    params_feature.register(app)
    app[params_feature.PARAMS_KEY] = params
    client = TestClient(TestServer(app))
    await client.start_server()
    self.addAsyncCleanup(client.close)

    response = await client.post("/api/param_set", json={"name": "DriverMonitoringSessionDisabled", "value": 1})
    self.assertEqual(response.status, 403)
    body = await response.json()
    self.assertFalse(body["ok"])
    self.assertNotIn("DriverMonitoringSessionDisabled", params.values)

  @mock.patch("openpilot.sunnypilot.carrot.server.services.params_typed._catalog_setting",
              return_value=CLAMP_SETTING)
  async def test_over_range_http_write_returns_adjusted_value(self, _catalog):
    params = int_params()
    app = web.Application()
    params_feature.register(app)
    app[params_feature.PARAMS_KEY] = params
    client = TestClient(TestServer(app))
    await client.start_server()
    self.addAsyncCleanup(client.close)

    response = await client.post("/api/param_set", json={"name": "SomeSetting", "value": 100})
    self.assertEqual(response.status, 200)
    body = await response.json()
    self.assertTrue(body["ok"])
    self.assertEqual(body["value"], 60)
    self.assertEqual(params.values["SomeSetting"], 60)


if __name__ == "__main__":
  unittest.main()
