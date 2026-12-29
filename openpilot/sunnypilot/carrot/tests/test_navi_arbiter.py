#!/usr/bin/env python3
"""P0 dual-source navigation arbitration tests.

Covers the acceptance contract of the P0 slice:

  * single source, dual-source TBT vote agreement, dual-source conflict,
  * conservative road-limit min across live sources (all modes),
  * 2 s staleness degradation to single source with no cached old value,
  * conflict > 2 s resolved by the vehicle-GPS + matchedPos cross-check,
  * every P1-P4 field defaults to 0 / "" / False while its Params switch is off,
  * "no output may ever raise above the original road limit" (speed caps only),
  * receiver dual-source sessions default-off (single session / receiver_busy
    owner semantics) and source-tag session isolation when enabled,
  * carrot_serv applies carrotNaviFusionSP.effectiveRoadLimitKph only as a
    lower-only road cap and only with CarrotMapDecelEnabled true,
  * publish_once produces a positive, strictly increasing publishMonoTimeNanos
    on the registered carrotNaviFusionSP service,
  * static contract guards: capnp struct fields, services.py entry,
    params_keys.h defaults, and the turn/exit code tables derived from
    carrot_serv.NAV_TYPE_MAPPING.

The device-only modules (Params / swaglog / realtime) are stubbed ONLY around
the import of the modules under test when the real stack is unavailable (PC
dev host); the Params double mirrors openpilot/common/params.py signatures
verbatim and a test proves it against the real source with ast + inspect.

Run:
  py -3 -m unittest openpilot.sunnypilot.carrot.tests.test_navi_arbiter -v
"""
from __future__ import annotations

import ast
import inspect
import math
import re
import sys
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[4]
PARAMS_PY = REPO / "openpilot" / "common" / "params.py"
PARAMS_KEYS_H = REPO / "openpilot" / "common" / "params_keys.h"
CUSTOM_CAPNP = REPO / "openpilot" / "cereal" / "custom.capnp"
SERVICES_PY = REPO / "openpilot" / "cereal" / "services.py"

# --------------------------------------------------------------------------- #
# Parameter double: mirrors openpilot/common/params.py signatures verbatim    #
# --------------------------------------------------------------------------- #


class UnknownKeyName(Exception):
  pass


class ParamKeyFlag:
  # Mirrors openpilot.common.params.ParamKeyFlag values used by the signatures.
  ALL = 0xFFFFFFFF


class ParamKeyType:
  STRING = 0
  BOOL = 1
  INT = 2
  FLOAT = 3


class _MirrorParams:
  """In-memory Params whose public method signatures copy the real class.

  Same method names, same argument names, same defaults (including the
  enum-valued defaults), same UnknownKeyName failure for unregistered keys.
  TestParamsStubContract re-parses openpilot/common/params.py with ast and
  fails if any signature drifts.
  """

  # (ParamKeyType, registered default) from openpilot/common/params_keys.h.
  _REGISTRY = {
    "NaviArbiterMode": (ParamKeyType.INT, 0),
    "CarrotNavDualSourceEnabled": (ParamKeyType.BOOL, False),
    "CarrotMapDecelEnabled": (ParamKeyType.BOOL, True),
    "CarrotNavHdConfidenceMergeEnabled": (ParamKeyType.BOOL, False),
    "CarrotNavEtcLaneGuideEnabled": (ParamKeyType.BOOL, False),
    "CarrotNavGreenWaveEnabled": (ParamKeyType.BOOL, False),
    "CarrotNavGreenStartTriggerEnabled": (ParamKeyType.BOOL, False),
    "CarrotNavExitSignPreDecelEnabled": (ParamKeyType.BOOL, False),
    "CarrotNavVoicePassthroughEnabled": (ParamKeyType.BOOL, False),
    "CarrotNavCrossImageEnabled": (ParamKeyType.BOOL, False),
    "CarrotNavCurveLearnFeedEnabled": (ParamKeyType.BOOL, False),
    "AutoRoadSpeedLimitOffset": (ParamKeyType.INT, -1),
  }
  values: dict = {}

  def __init__(self, d=""):
    self.d = d

  @classmethod
  def reset(cls):
    cls.values.clear()

  @classmethod
  def seed(cls, **values):
    for key, value in values.items():
      if isinstance(value, bool):
        cls.values[key] = value
      else:
        cls.values[key] = value

  def clear_all(self, tx_flag=ParamKeyFlag.ALL):
    type(self).values.clear()

  def check_key(self, key):
    if key not in self._REGISTRY:
      raise UnknownKeyName(key)
    return key

  def python2cpp(self, proposed_type, expected_type, value, key):
    return value

  def get(self, key, block=False, return_default=False, encoding=None, default=None):
    k = self.check_key(key)
    if k in self.values:
      return self.values[k]
    if default is not None:
      return default
    if return_default:
      return self._REGISTRY[k][1]
    return None

  def get_bool(self, key, block=False):
    k = self.check_key(key)
    if k in self.values:
      return bool(self.values[k])
    return bool(self._REGISTRY[k][1])

  def get_int(self, key, default=0, block=False):
    k = self.check_key(key)
    value = self.values.get(k)
    try:
      return int(value)
    except (TypeError, ValueError):
      return default

  def get_float(self, key, default=0.0, block=False):
    k = self.check_key(key)
    value = self.values.get(k)
    try:
      return float(value)
    except (TypeError, ValueError):
      return default

  def get_str(self, key, default="", block=False):
    k = self.check_key(key)
    value = self.values.get(k)
    return default if value is None else str(value)

  def put(self, key, dat, block=False):
    k = self.check_key(key)
    self.values[k] = dat

  def put_nonblocking(self, key, dat):
    return self.put(key, dat, block=False)

  def put_bool(self, key, val, block=False):
    k = self.check_key(key)
    self.values[k] = bool(val)

  def put_int(self, key, val, block=False):
    k = self.check_key(key)
    self.values[k] = int(val)

  def put_float(self, key, val, block=False):
    k = self.check_key(key)
    self.values[k] = float(val)

  def put_str(self, key, val, block=False):
    k = self.check_key(key)
    self.values[k] = str(val)

  def put_bool_nonblocking(self, key, val):
    self.put_bool(key, val, block=False)

  def put_int_nonblocking(self, key, val):
    self.put_int(key, val, block=False)

  def put_float_nonblocking(self, key, val):
    self.put_float(key, val, block=False)

  def remove(self, key):
    k = self.check_key(key)
    self.values.pop(k, None)

  def get_param_path(self, key=""):
    return f"/tmp/mirror_params/{key}"

  def get_type(self, key):
    return self._REGISTRY[self.check_key(key)][0]

  def get_stock_value(self, key):
    k = self.check_key(key)
    return self.get_default_value(k)

  def get_tuning_level(self, key):
    self.check_key(key)
    return 0

  def get_settings_tier(self, key):
    self.check_key(key)
    return 0

  def all_keys(self, flag=ParamKeyFlag.ALL):
    return list(self._REGISTRY.keys())

  def get_default_value(self, key):
    k = self.check_key(key)
    return self._REGISTRY[k][1]

  def cpp2python(self, key, value):
    return value


class _MirrorUnifiedParams:
  """Mirror of carrot.config.UnifiedParams public API over _MirrorParams."""

  def __init__(self, params: _MirrorParams | None = None) -> None:
    self._params = params or _MirrorParams()

  def get(self, key, default=None, return_default=False):
    try:
      value = self._params.get(key, return_default=return_default)
    except UnknownKeyName:
      value = None
    return default if value is None else value

  def get_int(self, key, default=0):
    value = self.get(key, default)
    try:
      return int(value)
    except (TypeError, ValueError):
      return default

  def get_float(self, key, default=0.0):
    value = self.get(key, default)
    try:
      return float(value)
    except (TypeError, ValueError):
      return default

  def get_bool(self, key, default=False):
    value = self.get(key, default)
    if value is None:
      return default
    try:
      return bool(int(value))
    except (TypeError, ValueError):
      return default

  def put(self, key, value):
    self._params.put(key, value)

  def put_int(self, key, value):
    self._params.put_int(key, int(value))

  def put_float(self, key, value):
    self._params.put_float(key, float(value))

  def put_bool(self, key, value):
    self._params.put_bool(key, bool(value))

  def remove(self, key):
    self._params.remove(key)

  def keys(self):
    return set(self._params.all_keys())


# --------------------------------------------------------------------------- #
# Stubbed import of the device-only chain (PC host only)                       #
# --------------------------------------------------------------------------- #

_STUB_NAMES = ("openpilot.common.realtime", "openpilot.common.swaglog", "openpilot.common.params")


def _install_stub_modules():
  realtime = types.ModuleType("openpilot.common.realtime")
  realtime.DT_MDL = 0.05
  sys.modules["openpilot.common.realtime"] = realtime

  class _NoopLog:
    def __getattr__(self, _name):
      return lambda *args, **kwargs: None

  swaglog = types.ModuleType("openpilot.common.swaglog")
  swaglog.cloudlog = _NoopLog()
  swaglog.swaglog = _NoopLog()
  sys.modules["openpilot.common.swaglog"] = swaglog

  params = types.ModuleType("openpilot.common.params")
  params.Params = _MirrorParams
  params.UnknownKeyName = UnknownKeyName
  sys.modules["openpilot.common.params"] = params


def _push_stubs():
  try:
    import openpilot.common.params  # noqa: F401
    return None
  except Exception:
    pass
  saved = {name: sys.modules.get(name) for name in _STUB_NAMES}
  _install_stub_modules()
  return saved


def _pop_stubs(saved):
  for name, previous in (saved or {}).items():
    if previous is None:
      sys.modules.pop(name, None)
    else:
      sys.modules[name] = previous


_modules_before_stub_import = set(sys.modules)
_saved = _push_stubs()
try:
  from openpilot.sunnypilot.carrot import carrot_navi
  from openpilot.sunnypilot.carrot import carrot_serv as carrot_serv_module
  from openpilot.sunnypilot.carrot import carrot_functions as _carrot_functions  # noqa: F401
  from openpilot.sunnypilot.carrot.carrot_navi_arbiter import (
    CarrotNaviFusionArbiter,
    EXIT_TURN_TYPES,
    TURN_DIRECTION_LEFT,
    TURN_DIRECTION_RIGHT,
    TURN_DIRECTION_STRAIGHT,
    TURN_DIRECTION_UTURN,
    curve_feed_inputs,
    green_wave_inputs,
    tbt_agreement,
    turn_direction,
  )
finally:
  _pop_stubs(_saved)
  # Modules imported inside the stub window captured the stub Params module
  # (e.g. carrot.config builds its UnifiedParams singleton at import time), so
  # drop everything pulled in during that window and let later tests re-import
  # them against the real stack. This module keeps its direct references.
  for _name in list(sys.modules):
    if _name not in _modules_before_stub_import and (
        _name.startswith("openpilot.sunnypilot.carrot") or _name.startswith("openpilot.common")):
      sys.modules.pop(_name, None)


# --------------------------------------------------------------------------- #
# Shared fixtures                                                              #
# --------------------------------------------------------------------------- #

NOW_MONO = 1_000_000.0
NOW_NS = int(NOW_MONO * 1e9)
LAT0 = 37.0
LON0 = 127.0


def _item(value, now_mono=NOW_MONO, age_s=0.1, present=True, sequence=1):
  return {
    "present": present,
    "sequence": sequence,
    "source_timestamp_ms": 1000,
    "received_mono_ns": int((now_mono - age_s) * 1e9),
    "value": value if present else None,
  }


def _speed(limit_kph=0, *, green_wave=None, now_mono=NOW_MONO, age_s=0.1):
  value = {"road_limit_kph": limit_kph}
  if green_wave is not None:
    value["green_wave"] = green_wave
  return _item(value, now_mono, age_s)


def _guidance(distance_m, turn_type=12, main_text="", *, point=None, now_mono=NOW_MONO, age_s=0.1):
  value = {"distance_m": distance_m, "turn_type": turn_type, "main_text": main_text}
  if point is not None:
    value["point"] = {"lat": point[0], "lon": point[1]}
  return _item(value, now_mono, age_s)


def _lane(current_lane=2, *, etc_info=None, available=None, hd=None, now_mono=NOW_MONO, age_s=0.1):
  value = {"count": 4, "current_lane": current_lane, "available": list(available or [1, 1, 1, 1])}
  if etc_info is not None:
    value["etc_info"] = list(etc_info)
  if hd is not None:
    value["hd"] = hd
  return _item(value, now_mono, age_s)


def _vehicle(lat=LAT0, lon=LON0, *, now_mono=NOW_MONO, age_s=0.1):
  return _item({"lat": lat, "lon": lon, "heading_deg": 0.0, "speed_kph": 50.0}, now_mono, age_s)


def _traffic(green_on=False, green_remain=0, *, visible=True, now_mono=NOW_MONO, age_s=0.1):
  return _item({
    "visible": visible,
    "distance_m": 50,
    "lights": {"green": {"on": green_on, "remain_sec": green_remain}},
  }, now_mono, age_s)


def _crossroad(code=42, url="https://example.com/cross.png", *, visible=True, now_mono=NOW_MONO, age_s=0.1):
  return _item({
    "visible": visible, "distance_m": 80, "image_code": code, "image_url": url,
    "toll_fee_text": "15 CNY",
  }, now_mono, age_s)


def _hd(lane_count=4, cur_idx0=1, cur_conf=0.9, total_conf=0.9, ratio=0.9,
        left_blocked=False, right_blocked=False):
  return {
    "hd": True, "lane_count": lane_count, "cur_lane_idx0": cur_idx0,
    "cur_lane_num_conf": cur_conf, "total_lane_cnt_conf": total_conf,
    "lane_ratio": ratio, "left_blocked": left_blocked, "right_blocked": right_blocked,
  }


def _geo_point(x_m, y_m, lat0=LAT0, lon0=LON0):
  lat = lat0 + y_m / 110540.0
  lon = lon0 + x_m / (111320.0 * math.cos(math.radians(lat0)))
  return lat, lon


def _route(points_xy, *, now_mono=NOW_MONO, age_s=0.1):
  polyline = [{"lat": _geo_point(x, y)[0], "lon": _geo_point(x, y)[1]} for x, y in points_xy]
  return _item({"polyline": polyline}, now_mono, age_s)


def _snapshot(tag, items, *, connected=True, session_id=None):
  return {
    "generation": 1,
    "session_id": session_id or f"{tag}-session",
    "source_tag": tag,
    # These fixtures model TMAP-coded guidance (turn_type 7/12/13). Amap
    # IconType snapshots declare "amap_icon" (see test_amap_turn_normalization).
    "turn_type_scheme": "tmap",
    "app_version": "test",
    "connected": bool(connected),
    "items": dict(items),
  }


def _arbiter(**param_values):
  _MirrorParams.reset()
  params = _MirrorParams()
  for key, value in param_values.items():
    if isinstance(value, bool):
      params.put_bool(key, value)
    else:
      params.put_int(key, int(value))
  return CarrotNaviFusionArbiter(params=params)


def _frame(arbiter, snapshots, now_mono=NOW_MONO, now_ns=None):
  if now_ns is None:
    now_ns = int(now_mono * 1e9)
  return arbiter.compute_frame(snapshots, now_mono=now_mono, now_ns=now_ns)


def _guidance_conflict_frame(now_mono, *, turn_a=12, turn_b=12, limit_a=60, limit_b=80):
  """Two live sources whose guidance disagrees (>15 % distance or direction)."""
  a = _snapshot("tencent", {
    "speed": _speed(limit_a, now_mono=now_mono),
    "guidance_current": _guidance(100, turn_a, "Left in 100 m", point=_geo_point(0, 100), now_mono=now_mono),
    "vehicle": _vehicle(now_mono=now_mono),
  })
  b = _snapshot("amap", {
    "speed": _speed(limit_b, now_mono=now_mono),
    "guidance_current": _guidance(40, turn_b, "Right in 40 m", now_mono=now_mono),
    "vehicle": _vehicle(now_mono=now_mono),
  })
  return {"tencent": a, "amap": b}


def _guidance_agree_frame(now_mono, *, dist_a=100, dist_b=102, turn_a=12, turn_b=12, limit_a=60, limit_b=80):
  a = _snapshot("tencent", {
    "speed": _speed(limit_a, now_mono=now_mono),
    "guidance_current": _guidance(dist_a, turn_a, "Left turn", now_mono=now_mono),
  })
  b = _snapshot("amap", {
    "speed": _speed(limit_b, now_mono=now_mono),
    "guidance_current": _guidance(dist_b, turn_b, "Left turn", now_mono=now_mono),
  })
  return {"tencent": a, "amap": b}


# --------------------------------------------------------------------------- #
# Contract: Params double verbatim signatures                                  #
# --------------------------------------------------------------------------- #


def _norm_default_node(node):
  if isinstance(node, ast.Constant):
    return (type(node.value).__name__, node.value)
  if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) \
      and node.value.id == "ParamKeyFlag":
    return ("flag", getattr(ParamKeyFlag, node.attr))
  if node is None:
    return ("empty", None)
  return ("other", ast.unparse(node))


def _real_params_signatures():
  tree = ast.parse(PARAMS_PY.read_text(encoding="utf-8"))
  cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Params")
  out = {}
  for node in cls.body:
    if not isinstance(node, ast.FunctionDef) or node.name.startswith("_"):
      continue
    args = node.args
    positional = list(args.posonlyargs) + list(args.args)
    defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
    out[node.name] = [
      (arg.arg, _norm_default_node(default)) for arg, default in zip(positional, defaults)
    ]
    if args.vararg is not None:
      out[node.name].append(("*" + args.vararg.arg, None))
    out[node.name].extend(
      (arg.arg, _norm_default_node(d)) for arg, d in zip(args.kwonlyargs, args.kw_defaults))
    if args.kwarg is not None:
      out[node.name].append(("**" + args.kwarg.arg, None))
  return out


def _fake_sig(method):
  sig = inspect.signature(method)
  out = []
  for index, (name, param) in enumerate(sig.parameters.items()):
    if index == 0 and name == "self":
      continue
    if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
      continue
    default = param.default
    if default is inspect.Parameter.empty:
      norm = ("empty", None)
    elif isinstance(default, bool):
      norm = ("bool", default)
    elif isinstance(default, str):
      norm = ("str", default)
    elif isinstance(default, float):
      norm = ("float", default)
    elif default == ParamKeyFlag.ALL:
      norm = ("flag", ParamKeyFlag.ALL)
    elif isinstance(default, int):
      norm = ("int", default)
    elif default is None:
      norm = ("NoneType", None)
    else:
      norm = ("other", repr(default))
    out.append((name, norm))
  return out


class TestParamsStubContract(unittest.TestCase):
  def test_fake_params_signatures_match_real_params(self):
    real = _real_params_signatures()
    fake = _MirrorParams
    missing = []
    mismatched = []
    for name, real_args in real.items():
      method = getattr(fake, name, None)
      if method is None:
        missing.append(name)
        continue
      # __init__ is checked separately because inspect exposes self.
      fake_args = _fake_sig(method)
      expected = [arg for arg in real_args if arg[0] != "self"]
      if fake_args != expected:
        mismatched.append((name, fake_args, expected))
    self.assertEqual(missing, [], f"fake Params lacks real methods: {missing}")
    self.assertEqual(mismatched, [], f"fake Params signature drift: {mismatched}")

  def test_fake_params_registry_matches_params_keys_h(self):
    text = PARAMS_KEYS_H.read_text(encoding="utf-8", errors="ignore")
    expected = {
      "NaviArbiterMode": (ParamKeyType.INT, 0),
      "CarrotNavDualSourceEnabled": (ParamKeyType.BOOL, False),
      "CarrotMapDecelEnabled": (ParamKeyType.BOOL, True),
      "CarrotNavHdConfidenceMergeEnabled": (ParamKeyType.BOOL, False),
      "CarrotNavEtcLaneGuideEnabled": (ParamKeyType.BOOL, False),
      "CarrotNavGreenWaveEnabled": (ParamKeyType.BOOL, False),
      "CarrotNavGreenStartTriggerEnabled": (ParamKeyType.BOOL, False),
      "CarrotNavExitSignPreDecelEnabled": (ParamKeyType.BOOL, False),
      "CarrotNavVoicePassthroughEnabled": (ParamKeyType.BOOL, False),
      "CarrotNavCrossImageEnabled": (ParamKeyType.BOOL, False),
      "CarrotNavCurveLearnFeedEnabled": (ParamKeyType.BOOL, False),
    }
    for key, (key_type, default) in expected.items():
      match = re.search(r'\{"' + re.escape(key) + r'",\s*\{([^}]*)\}\}', text)
      self.assertIsNotNone(match, f"{key} is not registered in params_keys.h")
      body = match.group(1)
      self.assertEqual(default, _MirrorParams._REGISTRY[key][1], f"default drifted for {key}")
      self.assertEqual(key_type, _MirrorParams._REGISTRY[key][0], f"type drifted for {key}")
      type_token = "BOOL" if key_type == ParamKeyType.BOOL else "INT"
      self.assertRegex(body, rf"\b{type_token}\b", f"{key} registered type mismatch")
      self.assertRegex(body, rf',\s*"{1 if default else 0}"', f"{key} registered default mismatch")

  def test_unknown_key_raises_unknown_key_name(self):
    params = _MirrorParams()
    with self.assertRaises(UnknownKeyName):
      params.get_bool("CarrotNotRegistered")
    self.assertEqual(type(UnknownKeyName("x")).__name__, "UnknownKeyName")


# --------------------------------------------------------------------------- #
# Contract: capnp / services / static code tables                              #
# --------------------------------------------------------------------------- #


class TestStaticContracts(unittest.TestCase):
  FUSION_FIELDS = {
    "publishMonoTimeNanos", "arbiterMode", "activeSources", "chosenSource", "consensus",
    "conflict", "conflictReason", "effectiveRoadLimitKph", "effectiveTurnDistanceM",
    "effectiveTurnType", "hdMergeConfidence", "hdMerged", "etcLaneGuideSide", "etcLaneTypes",
    "greenWaveTargetKph", "greenWaveActive", "greenStartTrigger", "exitSignPreDecelKph",
    "exitSignDistanceM", "voiceText", "voiceSeq", "crossImageCode", "crossImageUrl",
    "tollFeeText", "curveFeedSamples", "curveFeedDistM", "curveFeedCurvature",
    "hdUsable", "hdLeftBlocked", "hdRightBlocked", "hdLaneCount", "hdCurLaneIdx0",
  }

  def test_fusion_struct_fields_match_arbiter_output_keys(self):
    text = CUSTOM_CAPNP.read_text(encoding="utf-8", errors="ignore")
    match = re.search(r"struct CarrotNaviFusionStateSP @[^\{]*\{(.*?)\n\}", text, re.S)
    self.assertIsNotNone(match, "CarrotNaviFusionStateSP missing from custom.capnp")
    fields = set(re.findall(r"^\s*(\w+)\s*@\d+\s*:", match.group(1), re.M))
    self.assertEqual(fields, self.FUSION_FIELDS)
    frame = CarrotNaviFusionArbiter(params=_MirrorParams()).compute_frame({}, 0.0, NOW_NS)
    self.assertEqual(set(frame.keys()), self.FUSION_FIELDS)

  def test_services_registers_single_fusion_publisher_at_10hz(self):
    text = SERVICES_PY.read_text(encoding="utf-8", errors="ignore")
    self.assertRegex(text, r'"carrotNaviFusionSP"\s*:\s*\(True,\s*10\.,\s*1\)')

  def test_turn_direction_sets_match_carrot_serv_mapping(self):
    mapping = carrot_serv_module.NAV_TYPE_MAPPING
    derived = {"left": set(), "right": set(), "uturn": set(), "straight": set()}
    for code, (_, modifier, _x) in mapping.items():
      modifier = (modifier or "").lower()
      if "uturn" in modifier:
        derived["uturn"].add(code)
      elif "left" in modifier:
        derived["left"].add(code)
      elif "right" in modifier:
        derived["right"].add(code)
      elif "straight" in modifier:
        derived["straight"].add(code)
    self.assertEqual(set(TURN_DIRECTION_LEFT), derived["left"])
    self.assertEqual(set(TURN_DIRECTION_RIGHT), derived["right"])
    self.assertEqual(set(TURN_DIRECTION_UTURN), derived["uturn"])
    self.assertEqual(set(TURN_DIRECTION_STRAIGHT), derived["straight"])
    for code in set(TURN_DIRECTION_LEFT) | set(TURN_DIRECTION_RIGHT) | set(TURN_DIRECTION_UTURN) \
        | set(TURN_DIRECTION_STRAIGHT):
      self.assertTrue(turn_direction(code))
    self.assertEqual(turn_direction(99999), "")

  def test_exit_turn_types_match_fork_and_off_ramp_codes(self):
    expected = {code for code, (maneuver, _, _) in carrot_serv_module.NAV_TYPE_MAPPING.items()
                if maneuver in ("fork", "off ramp")}
    self.assertEqual(set(EXIT_TURN_TYPES), expected)
    self.assertTrue(EXIT_TURN_TYPES)


# --------------------------------------------------------------------------- #
# Arbiter core arbitration                                                     #
# --------------------------------------------------------------------------- #


class TestArbiterSingleSource(unittest.TestCase):
  def setUp(self):
    _MirrorParams.reset()

  def test_single_tencent_source(self):
    arbiter = _arbiter()
    snaps = {"tencent": _snapshot("tencent", {
      "speed": _speed(70),
      "guidance_current": _guidance(120, 12, "Turn left"),
    })}
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["arbiterMode"], 0)
    self.assertEqual(frame["activeSources"], 1)
    self.assertEqual(frame["chosenSource"], "tencent")
    self.assertTrue(frame["consensus"])
    self.assertFalse(frame["conflict"])
    self.assertEqual(frame["effectiveRoadLimitKph"], 70)
    self.assertEqual(frame["effectiveTurnDistanceM"], 120)
    self.assertEqual(frame["effectiveTurnType"], 12)

  def test_single_amap_source_becomes_primary(self):
    arbiter = _arbiter()
    snaps = {"amap": _snapshot("amap", {
      "speed": _speed(60),
      "guidance_current": _guidance(80, 13, "Turn right"),
    })}
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["activeSources"], 2)
    self.assertEqual(frame["chosenSource"], "amap")
    self.assertEqual(frame["effectiveRoadLimitKph"], 60)
    self.assertEqual(frame["effectiveTurnType"], 13)

  def test_disconnected_source_is_not_live(self):
    arbiter = _arbiter()
    snaps = {"tencent": _snapshot("tencent", {"speed": _speed(70)}, connected=False)}
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["activeSources"], 0)
    self.assertEqual(frame["chosenSource"], "none")
    self.assertFalse(frame["consensus"])
    self.assertEqual(frame["effectiveRoadLimitKph"], 0)

  def test_empty_snapshots_are_all_zero(self):
    arbiter = _arbiter()
    frame = _frame(arbiter, {})
    self.assertEqual(frame["activeSources"], 0)
    self.assertEqual(frame["chosenSource"], "none")
    self.assertEqual(frame["effectiveRoadLimitKph"], 0)
    self.assertEqual(frame["effectiveTurnType"], -1)
    self.assertFalse(frame["consensus"])
    self.assertGreater(frame["publishMonoTimeNanos"], 0)


class TestArbiterDualSourceVote(unittest.TestCase):
  def setUp(self):
    _MirrorParams.reset()

  def test_agreement_mode1_prefers_better_hd_source(self):
    arbiter = _arbiter(NaviArbiterMode=1)
    snaps = _guidance_agree_frame(NOW_MONO, dist_a=100, dist_b=104)
    # tencent has usable HD state; amap ships no HD data.
    snaps["tencent"]["items"]["lane_current"] = _lane(hd=_hd(left_blocked=True))
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["arbiterMode"], 1)
    self.assertEqual(frame["activeSources"], 3)
    self.assertTrue(frame["consensus"])
    self.assertFalse(frame["conflict"])
    self.assertEqual(frame["chosenSource"], "tencent")
    self.assertEqual(frame["effectiveRoadLimitKph"], 60)

  def test_agreement_mode2_prefers_nearer_source(self):
    arbiter = _arbiter(NaviArbiterMode=2)
    # 100 vs 96 differ 4 % (below 15 %) and turn left agrees; amap is nearer.
    snaps = _guidance_agree_frame(NOW_MONO, dist_a=100, dist_b=96)
    snaps["tencent"]["items"]["lane_current"] = _lane(hd=_hd())
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["arbiterMode"], 2)
    self.assertTrue(frame["consensus"])
    self.assertFalse(frame["conflict"])
    self.assertEqual(frame["chosenSource"], "amap")
    self.assertEqual(frame["effectiveTurnDistanceM"], 96)
    self.assertEqual(frame["effectiveRoadLimitKph"], 60)

  def test_agreement_requires_distance_and_direction(self):
    agree, reasons = tbt_agreement({"distanceM": 100, "turnType": 12}, {"distanceM": 110, "turnType": 12})
    self.assertTrue(agree)
    self.assertEqual(reasons, [])
    agree, reasons = tbt_agreement({"distanceM": 100, "turnType": 12}, {"distanceM": 140, "turnType": 12})
    self.assertFalse(agree)
    self.assertIn("tbt_distance", reasons)
    agree, reasons = tbt_agreement({"distanceM": 100, "turnType": 12}, {"distanceM": 100, "turnType": 13})
    self.assertFalse(agree)
    self.assertIn("tbt_direction", reasons)
    agree, reasons = tbt_agreement({"distanceM": 100, "turnType": 99999}, {"distanceM": 100, "turnType": 99999})
    self.assertFalse(agree)
    self.assertIn("tbt_direction", reasons)

  def test_mode_with_single_live_source_falls_back_to_mode0(self):
    arbiter = _arbiter(NaviArbiterMode=1)
    snaps = {"tencent": _snapshot("tencent", {"speed": _speed(70)})}
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["arbiterMode"], 0)
    self.assertEqual(frame["chosenSource"], "tencent")
    self.assertTrue(frame["consensus"])
    self.assertEqual(frame["effectiveRoadLimitKph"], 70)

  def test_mode0_with_two_live_sources_keeps_primary_but_min_limit(self):
    arbiter = _arbiter(NaviArbiterMode=0)
    snaps = _guidance_agree_frame(NOW_MONO, limit_a=80, limit_b=60)
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["arbiterMode"], 0)
    self.assertEqual(frame["activeSources"], 3)
    self.assertEqual(frame["chosenSource"], "tencent")
    self.assertEqual(frame["effectiveRoadLimitKph"], 60)

  def test_invalid_mode_value_reads_as_single(self):
    for bad in (9, -1, True):
      arbiter = _arbiter(NaviArbiterMode=bad)
      mode, switches = arbiter.read_mode_and_switches()
      self.assertEqual(mode, 0)
      self.assertFalse(any(switches.values()))


class TestArbiterDualSourceConflict(unittest.TestCase):
  def setUp(self):
    _MirrorParams.reset()

  def test_conflict_frame_is_conservative_and_min_limit(self):
    arbiter = _arbiter(NaviArbiterMode=1)
    frame = _frame(arbiter, _guidance_conflict_frame(NOW_MONO))
    self.assertEqual(frame["arbiterMode"], 1)
    self.assertTrue(frame["conflict"])
    self.assertFalse(frame["consensus"])
    self.assertIn(":conservative", frame["conflictReason"])
    self.assertIn("tbt_distance", frame["conflictReason"])
    self.assertEqual(frame["chosenSource"], "amap")  # nearer guidance (40 m)
    self.assertEqual(frame["effectiveTurnDistanceM"], 40)
    self.assertEqual(frame["effectiveRoadLimitKph"], 60)  # min(60, 80), never raised
    self.assertFalse(frame["hdMerged"])  # switch off

  def test_conflict_under_2s_stays_conservative(self):
    arbiter = _arbiter(NaviArbiterMode=2)
    _frame(arbiter, _guidance_conflict_frame(NOW_MONO), now_mono=NOW_MONO)
    frame = _frame(arbiter, _guidance_conflict_frame(NOW_MONO + 0.5), now_mono=NOW_MONO + 0.5)
    self.assertTrue(frame["conflict"])
    self.assertIn(":conservative", frame["conflictReason"])
    self.assertEqual(frame["chosenSource"], "amap")

  def test_conflict_over_2s_uses_gps_validated_source(self):
    arbiter = _arbiter(NaviArbiterMode=1)
    _frame(arbiter, _guidance_conflict_frame(NOW_MONO), now_mono=NOW_MONO)
    # After 2 s the tencent guidance (pointValid, 100 m north of the vehicle
    # fix, consistent with its claimed distance) is the only GPS-validated
    # side; amap has no point so it fails the cross-check.
    snaps = _guidance_conflict_frame(NOW_MONO + 2.0)
    frame = _frame(arbiter, snaps, now_mono=NOW_MONO + 2.0)
    self.assertTrue(frame["conflict"])
    self.assertFalse(frame["consensus"])
    self.assertEqual(frame["chosenSource"], "tencent")
    self.assertIn(":gps_validated:tencent", frame["conflictReason"])
    self.assertEqual(frame["effectiveRoadLimitKph"], 60)

  def test_conflict_timer_resets_after_agreement(self):
    arbiter = _arbiter(NaviArbiterMode=1)
    _frame(arbiter, _guidance_conflict_frame(NOW_MONO), now_mono=NOW_MONO)
    frame = _frame(arbiter, _guidance_agree_frame(NOW_MONO + 0.2), now_mono=NOW_MONO + 0.2)
    self.assertTrue(frame["consensus"])
    self.assertFalse(frame["conflict"])
    # A new conflict starts a fresh 2 s window: no GPS override yet.
    frame = _frame(arbiter, _guidance_conflict_frame(NOW_MONO + 0.4), now_mono=NOW_MONO + 0.4)
    self.assertIn(":conservative", frame["conflictReason"])
    frame = _frame(arbiter, _guidance_conflict_frame(NOW_MONO + 1.0), now_mono=NOW_MONO + 1.0)
    self.assertIn(":conservative", frame["conflictReason"])

  def test_gps_mismatch_rejects_candidate_source(self):
    arbiter = _arbiter(NaviArbiterMode=1)
    _frame(arbiter, _guidance_conflict_frame(NOW_MONO), now_mono=NOW_MONO)
    # At +2 s refresh both sources; tencent claims a point 5 km away from its
    # stated 100 m (inconsistent), amap has no point -> neither validates.
    later = NOW_MONO + 2.0
    snaps = _guidance_conflict_frame(later)
    snaps["tencent"]["items"]["guidance_current"] = _guidance(
      100, 12, "Left", point=_geo_point(5000, 0), now_mono=later)
    frame = _frame(arbiter, snaps, now_mono=later)
    self.assertIn(":conservative", frame["conflictReason"])
    self.assertEqual(frame["chosenSource"], "amap")


class TestArbiterStaleness(unittest.TestCase):
  def setUp(self):
    _MirrorParams.reset()

  def test_source_dead_for_2s_degrades_to_single_without_cached_limit(self):
    arbiter = _arbiter(NaviArbiterMode=1)
    # Both live at t = NOW: effective min(60, 80) = 60.
    frame = _frame(arbiter, _guidance_agree_frame(NOW_MONO), now_mono=NOW_MONO)
    self.assertEqual(frame["activeSources"], 3)
    self.assertEqual(frame["effectiveRoadLimitKph"], 60)
    # At +1.9 s the original items are still inside the 2 s window.
    frame = _frame(arbiter, _guidance_agree_frame(NOW_MONO), now_mono=NOW_MONO + 1.9)
    self.assertEqual(frame["activeSources"], 3)
    self.assertEqual(frame["effectiveRoadLimitKph"], 60)
    # At +2.1 s both sources are stale: no live source, nothing cached.
    frame = _frame(arbiter, _guidance_agree_frame(NOW_MONO), now_mono=NOW_MONO + 2.1)
    self.assertEqual(frame["activeSources"], 0)
    self.assertEqual(frame["chosenSource"], "none")
    self.assertEqual(frame["effectiveRoadLimitKph"], 0)
    self.assertFalse(frame["consensus"])
    self.assertEqual(frame["effectiveTurnDistanceM"], 0)
    self.assertEqual(frame["effectiveTurnType"], -1)

  def test_one_stale_source_degrades_to_single_source(self):
    arbiter = _arbiter(NaviArbiterMode=1)
    _frame(arbiter, _guidance_conflict_frame(NOW_MONO), now_mono=NOW_MONO)
    # At +2.0 s refresh only tencent: amap's unfreshened items expire.
    fresh = NOW_MONO + 2.0
    snaps = {
      "tencent": _snapshot("tencent", {
        "speed": _speed(80, now_mono=fresh),
        "guidance_current": _guidance(100, 12, "Left", now_mono=fresh),
      }),
      "amap": _snapshot("amap", {
        "speed": _speed(60, now_mono=NOW_MONO),
        "guidance_current": _guidance(40, 12, "Right", now_mono=NOW_MONO),
      }),
    }
    frame = _frame(arbiter, snaps, now_mono=fresh)
    self.assertEqual(frame["activeSources"], 1)
    self.assertEqual(frame["arbiterMode"], 0)  # single-source mode, not dual
    self.assertEqual(frame["chosenSource"], "tencent")
    self.assertTrue(frame["consensus"])
    self.assertFalse(frame["conflict"])
    # amap's stale 60 must NOT be cached: limit is tencent's fresh 80.
    self.assertEqual(frame["effectiveRoadLimitKph"], 80)

  def test_stale_speed_item_is_ignored_even_if_source_live(self):
    arbiter = _arbiter()
    snaps = {
      "tencent": _snapshot("tencent", {
        "speed": _speed(60, age_s=5.0),  # stale speed
        "guidance_current": _guidance(100, 12, "Left"),  # fresh guidance keeps source live
      }),
      "amap": _snapshot("amap", {"speed": _speed(80)}),
    }
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["activeSources"], 3)
    self.assertEqual(frame["effectiveRoadLimitKph"], 80)


# --------------------------------------------------------------------------- #
# Defaults-off and safety invariants                                          #
# --------------------------------------------------------------------------- #


def _rich_two_source_snapshots(now_mono=NOW_MONO):
  """Two live sources carrying data for every P1-P4 field."""
  tencent = _snapshot("tencent", {
    "vehicle": _vehicle(now_mono=now_mono),
    "speed": _speed(80, green_wave={"valid": True, "target_kph": 55.0, "remain_m": 800.0}, now_mono=now_mono),
    "guidance_current": _guidance(120, 7, "Exit right", point=_geo_point(0, 120), now_mono=now_mono),
    "lane_current": _lane(2, etc_info=[0, 0, 1, 0],
                          hd=_hd(left_blocked=True, right_blocked=False), now_mono=now_mono),
    "traffic_signal": _traffic(green_on=True, green_remain=12, now_mono=now_mono),
    "crossroad": _crossroad(now_mono=now_mono),
    "route": _route([(0, 0), (10, 0.5), (20, 0)], now_mono=now_mono),
  })
  amap = _snapshot("amap", {
    "vehicle": _vehicle(now_mono=now_mono),
    "speed": _speed(60, green_wave={"valid": True, "target_kph": 70.0, "remain_m": 500.0}, now_mono=now_mono),
    "guidance_current": _guidance(125, 7, "Exit right", point=_geo_point(0, 125), now_mono=now_mono),
    "lane_current": _lane(2, etc_info=[0, 1, 0, 0], hd=_hd(right_blocked=True), now_mono=now_mono),
    "crossroad": _crossroad(code=77, now_mono=now_mono),
  })
  return {"tencent": tencent, "amap": amap}


class TestArbiterDefaultOff(unittest.TestCase):
  def setUp(self):
    _MirrorParams.reset()

  def test_all_feature_fields_are_off_by_default(self):
    arbiter = _arbiter()
    snaps = _rich_two_source_snapshots()
    frame = _frame(arbiter, snaps)
    # Core road limit / TBT is always-on and conservative min.
    self.assertEqual(frame["arbiterMode"], 0)
    self.assertEqual(frame["effectiveRoadLimitKph"], 60)
    self.assertEqual(frame["chosenSource"], "tencent")
    self.assertEqual(frame["effectiveTurnDistanceM"], 120)
    self.assertEqual(frame["effectiveTurnType"], 7)
    # P1
    self.assertFalse(frame["hdMerged"])
    self.assertFalse(frame["hdUsable"])
    self.assertEqual(frame["hdMergeConfidence"], 0.0)
    self.assertFalse(frame["hdLeftBlocked"])
    self.assertFalse(frame["hdRightBlocked"])
    self.assertEqual(frame["hdLaneCount"], 0)
    self.assertEqual(frame["hdCurLaneIdx0"], 0)
    self.assertEqual(frame["etcLaneGuideSide"], 0)
    self.assertEqual(frame["etcLaneTypes"], [])
    # P2
    self.assertFalse(frame["greenWaveActive"])
    self.assertEqual(frame["greenWaveTargetKph"], 0.0)
    self.assertFalse(frame["greenStartTrigger"])
    self.assertEqual(frame["exitSignPreDecelKph"], 0.0)
    self.assertEqual(frame["exitSignDistanceM"], 0)
    # P3
    self.assertEqual(frame["voiceText"], "")
    self.assertEqual(frame["voiceSeq"], 0)
    self.assertEqual(frame["crossImageCode"], 0)
    self.assertEqual(frame["crossImageUrl"], "")
    self.assertEqual(frame["tollFeeText"], "")
    # P4
    self.assertEqual(frame["curveFeedSamples"], 0)
    self.assertEqual(frame["curveFeedDistM"], 0.0)
    self.assertEqual(frame["curveFeedCurvature"], 0.0)

  def test_exploding_params_fail_inert(self):
    class _ExplodingParams:
      def get(self, key, block=False, return_default=False):
        raise RuntimeError("boom")

      def get_bool(self, key, block=False):
        raise RuntimeError("boom")

    arbiter = CarrotNaviFusionArbiter(params=_ExplodingParams())
    frame = _frame(arbiter, _rich_two_source_snapshots())
    self.assertEqual(frame["arbiterMode"], 0)
    self.assertFalse(frame["greenWaveActive"])
    self.assertEqual(frame["voiceSeq"], 0)
    self.assertEqual(frame["effectiveRoadLimitKph"], 60)

  def test_all_outputs_never_exceed_road_limit(self):
    # Every speed cap field must stay <= the arbitrated road limit (or absent 0).
    limit_a, limit_b = 60, 80
    frames = []
    for mode in (0, 1, 2):
      _MirrorParams.reset()
      switches = dict(
        NaviArbiterMode=mode,
        CarrotNavGreenWaveEnabled=True,
        CarrotNavGreenStartTriggerEnabled=True,
        CarrotNavExitSignPreDecelEnabled=True,
        CarrotNavCurveLearnFeedEnabled=True,
      )
      arbiter = _arbiter(**switches)
      snapshots = _rich_two_source_snapshots()
      # Even an App green-wave band above the road limit cannot raise the cap.
      snapshots["tencent"]["items"]["speed"] = _speed(
        limit_a, green_wave={"valid": True, "target_kph": 120.0, "remain_m": 800.0})
      frame = _frame(arbiter, snapshots)
      frames.append(frame)
      self.assertLessEqual(frame["effectiveRoadLimitKph"], min(limit_a, limit_b))
      self.assertGreaterEqual(frame["effectiveRoadLimitKph"], 0)
      if frame["greenWaveActive"]:
        self.assertLessEqual(frame["greenWaveTargetKph"], frame["effectiveRoadLimitKph"])
        self.assertLessEqual(frame["greenWaveTargetKph"], min(limit_a, limit_b))
      if frame["exitSignPreDecelKph"] > 0:
        self.assertLessEqual(frame["exitSignPreDecelKph"], frame["effectiveRoadLimitKph"])
        self.assertLessEqual(frame["exitSignPreDecelKph"], min(limit_a, limit_b))
      self.assertLessEqual(frame["greenStartTrigger"], True)
    self.assertEqual(len(frames), 3)

  def test_no_road_limit_means_zero_effective_limit(self):
    arbiter = _arbiter()
    snaps = {
      "tencent": _snapshot("tencent", {"speed": _speed(0)}),
      "amap": _snapshot("amap", {"speed": _speed(0)}),
    }
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["effectiveRoadLimitKph"], 0)


class TestArbiterFeatureGates(unittest.TestCase):
  def setUp(self):
    _MirrorParams.reset()

  def _frame_with(self, **switches):
    arbiter = _arbiter(NaviArbiterMode=0, **switches)
    snaps = _rich_two_source_snapshots()
    return _frame(arbiter, snaps), snaps

  def test_hd_merge_adds_blocking_from_both_sources(self):
    frame, _ = self._frame_with(CarrotNavHdConfidenceMergeEnabled=True)
    self.assertTrue(frame["hdMerged"])
    self.assertTrue(frame["hdUsable"])
    self.assertGreater(frame["hdMergeConfidence"], 0.0)
    self.assertLessEqual(frame["hdMergeConfidence"], 1.0)
    # tencent left-blocked, amap right-blocked: additive OR keeps BOTH.
    self.assertTrue(frame["hdLeftBlocked"])
    self.assertTrue(frame["hdRightBlocked"])
    self.assertEqual(frame["hdLaneCount"], 4)
    self.assertEqual(frame["hdCurLaneIdx0"], 1)

  def test_hd_merge_requires_fresh_lane_item(self):
    arbiter = _arbiter(CarrotNavHdConfidenceMergeEnabled=True)
    snaps = _rich_two_source_snapshots()
    snaps["tencent"]["items"]["lane_current"]["received_mono_ns"] = int((NOW_MONO - 5.0) * 1e9)
    snaps["amap"]["items"]["lane_current"]["received_mono_ns"] = int((NOW_MONO - 5.0) * 1e9)
    frame = _frame(arbiter, snaps)
    self.assertFalse(frame["hdMerged"])
    self.assertFalse(frame["hdUsable"])
    self.assertEqual(frame["hdMergeConfidence"], 0.0)

  def test_etc_lane_guide_side(self):
    frame, _ = self._frame_with(CarrotNavEtcLaneGuideEnabled=True)
    # chosen tencent: etc_info [0,0,1,0], current_lane=2 (1-based) -> ETC on right -> left blocked.
    self.assertEqual(frame["etcLaneTypes"], [0, 0, 1, 0])
    self.assertEqual(frame["etcLaneGuideSide"], 1)

  def test_etc_lane_guide_clears_on_stale_lane(self):
    arbiter = _arbiter(CarrotNavEtcLaneGuideEnabled=True)
    snaps = _rich_two_source_snapshots()
    snaps["tencent"]["items"]["lane_current"]["received_mono_ns"] = int((NOW_MONO - 5.0) * 1e9)
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["etcLaneTypes"], [])
    self.assertEqual(frame["etcLaneGuideSide"], 0)

  def test_green_wave_lower_only_min(self):
    frame, snaps = self._frame_with(CarrotNavGreenWaveEnabled=True)
    # tencent 55 kph, amap 70 kph -> lowest 55; road limit is 60.
    self.assertTrue(frame["greenWaveActive"])
    self.assertEqual(frame["greenWaveTargetKph"], 55.0)

  def test_green_wave_clamped_to_road_limit(self):
    arbiter = _arbiter(CarrotNavGreenWaveEnabled=True)
    snaps = _rich_two_source_snapshots()
    snaps["tencent"]["items"]["speed"] = _speed(60, green_wave={"valid": True, "target_kph": 120.0, "remain_m": 300.0})
    snaps["amap"]["items"]["speed"] = _speed(80, green_wave={"valid": True, "target_kph": 110.0, "remain_m": 300.0})
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["effectiveRoadLimitKph"], 60)
    self.assertTrue(frame["greenWaveActive"])
    self.assertEqual(frame["greenWaveTargetKph"], 60.0)

  def test_green_wave_malformed_or_stale_is_inactive(self):
    arbiter = _arbiter(CarrotNavGreenWaveEnabled=True)
    for band in ({"valid": True, "target_kph": 0.0}, {"valid": True, "target_kph": -5.0},
                 {"valid": True, "target_kph": True}, {"valid": False, "target_kph": 55.0}, {}):
      snaps = _rich_two_source_snapshots()
      snaps["tencent"]["items"]["speed"] = _speed(80, green_wave=band)
      snaps["amap"]["items"]["speed"] = _speed(80)
      frame = _frame(arbiter, snaps)
      self.assertFalse(frame["greenWaveActive"], f"band should be invalid: {band}")
      self.assertEqual(frame["greenWaveTargetKph"], 0.0)
    snaps = _rich_two_source_snapshots()
    snaps["tencent"]["items"]["speed"] = _speed(80, green_wave={"valid": True, "target_kph": 55.0})
    snaps["tencent"]["items"]["speed"]["received_mono_ns"] = int((NOW_MONO - 5.0) * 1e9)
    snaps["amap"]["items"]["speed"] = _speed(80)
    frame = _frame(arbiter, snaps)
    self.assertFalse(frame["greenWaveActive"])

  def test_green_wave_provider_injection(self):
    arbiter = _arbiter(CarrotNavGreenWaveEnabled=True)
    arbiter.green_wave_provider = lambda live, chosen, now_ns: (88.0, True)
    frame = _frame(arbiter, _rich_two_source_snapshots())
    self.assertTrue(frame["greenWaveActive"])
    self.assertEqual(frame["greenWaveTargetKph"], 60.0)  # still clamped to road limit 60

  def test_green_start_trigger_requires_green_and_fresh(self):
    arbiter = _arbiter(CarrotNavGreenStartTriggerEnabled=True)
    frame = _frame(arbiter, _rich_two_source_snapshots())
    self.assertTrue(frame["greenStartTrigger"])
    # red-only / zero remain / stale -> off
    snaps = _rich_two_source_snapshots()
    snaps["tencent"]["items"]["traffic_signal"] = _traffic(green_on=False, green_remain=0)
    frame = _frame(arbiter, snaps)
    self.assertFalse(frame["greenStartTrigger"])
    snaps = _rich_two_source_snapshots()
    snaps["tencent"]["items"]["traffic_signal"] = _traffic(green_on=True, green_remain=0)
    frame = _frame(arbiter, snaps)
    self.assertFalse(frame["greenStartTrigger"])
    snaps = _rich_two_source_snapshots()
    snaps["tencent"]["items"]["traffic_signal"] = _traffic(green_on=True, green_remain=10, age_s=5.0)
    frame = _frame(arbiter, snaps)
    self.assertFalse(frame["greenStartTrigger"])

  def test_exit_sign_pre_decel(self):
    arbiter = _arbiter(CarrotNavExitSignPreDecelEnabled=True)
    frame = _frame(arbiter, _rich_two_source_snapshots())
    # chosen tencent guidance turn_type 7 is a fork/off-ramp code, 120 m <= 200 m.
    self.assertEqual(frame["exitSignDistanceM"], 120)
    self.assertEqual(frame["exitSignPreDecelKph"], 60.0)

    snaps = _rich_two_source_snapshots()
    snaps["tencent"]["items"]["guidance_current"] = _guidance(250, 7, "Exit")
    snaps["amap"]["items"]["guidance_current"] = _guidance(255, 7, "Exit")
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["exitSignDistanceM"], 250)
    self.assertEqual(frame["exitSignPreDecelKph"], 0.0)  # outside 200 m window

    snaps = _rich_two_source_snapshots()
    snaps["tencent"]["items"]["guidance_current"] = _guidance(120, 12, "Turn left")  # turn, not exit
    snaps["amap"]["items"]["guidance_current"] = _guidance(125, 12, "Turn left")
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["exitSignDistanceM"], 0)
    self.assertEqual(frame["exitSignPreDecelKph"], 0.0)

  def test_voice_sequence_monotonic_and_dedup(self):
    arbiter = _arbiter(CarrotNavVoicePassthroughEnabled=True)
    snaps = _rich_two_source_snapshots()
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["voiceText"], "Exit right")
    self.assertEqual(frame["voiceSeq"], 1)
    # Same text next frame: same seq (repeated publish of the same sentence).
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["voiceSeq"], 1)
    # New text: seq increments.
    snaps["tencent"]["items"]["guidance_current"] = _guidance(100, 7, "Exit left", now_mono=NOW_MONO)
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["voiceText"], "Exit left")
    self.assertEqual(frame["voiceSeq"], 2)
    # Empty text emits nothing and does NOT consume a sequence number.
    snaps["tencent"]["items"]["guidance_current"] = _guidance(100, 7, "   ", now_mono=NOW_MONO)
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["voiceText"], "")
    self.assertEqual(frame["voiceSeq"], 0)
    snaps["tencent"]["items"]["guidance_current"] = _guidance(100, 7, "Turn right", now_mono=NOW_MONO)
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["voiceSeq"], 3)

  def test_cross_image_exposed_and_toll_fee_stays_empty(self):
    frame, _ = self._frame_with(CarrotNavCrossImageEnabled=True)
    # chosen tencent crossroad image_code 42, url; toll text has no raw source.
    self.assertEqual(frame["crossImageCode"], 42)
    self.assertEqual(frame["crossImageUrl"], "https://example.com/cross.png")
    self.assertEqual(frame["tollFeeText"], "")

  def test_cross_image_requires_visible_fresh_crossroad(self):
    arbiter = _arbiter(CarrotNavCrossImageEnabled=True)
    snaps = _rich_two_source_snapshots()
    snaps["tencent"]["items"]["crossroad"] = _crossroad(visible=False)
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["crossImageCode"], 0)
    self.assertEqual(frame["crossImageUrl"], "")
    snaps = _rich_two_source_snapshots()
    snaps["tencent"]["items"]["crossroad"] = _crossroad(age_s=5.0)
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["crossImageCode"], 0)

  def test_curve_feed_samples_curvature_distance(self):
    arbiter = _arbiter(CarrotNavCurveLearnFeedEnabled=True)
    frame = _frame(arbiter, _rich_two_source_snapshots())
    self.assertEqual(frame["curveFeedSamples"], 1)
    # A=(0,0), B=(10,0.5), C=(20,0): Menger curvature at B.
    ab = math.hypot(10.0, 0.5)
    expected_k = 2.0 * abs(10.0 * 0.0 - 20.0 * 0.5) / (ab * ab * 20.0)
    self.assertAlmostEqual(frame["curveFeedCurvature"], expected_k, delta=0.002)
    self.assertGreater(frame["curveFeedCurvature"], 0.0)
    self.assertLessEqual(frame["curveFeedCurvature"], 0.05)
    self.assertGreater(frame["curveFeedDistM"], 5.0)
    self.assertLess(frame["curveFeedDistM"], 15.0)

  def test_curve_feed_straight_and_short_polylines_have_no_samples(self):
    arbiter = _arbiter(CarrotNavCurveLearnFeedEnabled=True)
    snaps = _rich_two_source_snapshots()
    snaps["tencent"]["items"]["route"] = _route([(0, 0), (10, 0), (20, 0)])
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["curveFeedSamples"], 0)
    self.assertEqual(frame["curveFeedCurvature"], 0.0)
    snaps["tencent"]["items"]["route"] = _route([(0, 0), (10, 0)])
    frame = _frame(arbiter, snaps)
    self.assertEqual(frame["curveFeedSamples"], 0)

  def test_curve_feed_inputs_pure_function_ignores_bad_points(self):
    payload = {"route": {"polyline": [
      {"latitude": LAT0, "longitude": LON0},
      {"latitude": "bad", "longitude": LON0},
      {"latitude": 0.0, "longitude": 0.0},
    ]}}
    self.assertEqual(curve_feed_inputs(payload, None), (0, 0.0, 0.0))


# --------------------------------------------------------------------------- #
# publish_once: positive & strictly increasing publishMonoTimeNanos            #
# --------------------------------------------------------------------------- #


class _FakePubMaster:
  def __init__(self, services):
    self.services = list(services)
    self.sent = []

  def send(self, service, message):
    self.sent.append((service, message))


class _FakeMessaging:
  def __init__(self):
    self.pm = _FakePubMaster([])
    self.messages = []

  def PubMaster(self, services):
    self.pm = _FakePubMaster(services)
    return self.pm

  def new_message(self, service, valid=True):
    message = SimpleNamespace(valid=valid)
    self.messages.append((service, message))
    return message


class TestArbiterPublish(unittest.TestCase):
  def setUp(self):
    _MirrorParams.reset()

  def test_publish_once_sends_registered_service_with_positive_monotonic_time(self):
    messaging = _FakeMessaging()
    snapshots = _rich_two_source_snapshots()
    arbiter = CarrotNaviFusionArbiter(
      snapshots_provider=lambda: snapshots, messaging_module=messaging, params=_MirrorParams())
    first = arbiter.publish_once(now_mono=NOW_MONO, now_ns=0)
    second = arbiter.publish_once(now_mono=NOW_MONO, now_ns=0)
    third = arbiter.publish_once(now_mono=NOW_MONO, now_ns=5)
    self.assertEqual(messaging.pm.services, ["carrotNaviFusionSP"])
    self.assertEqual(len(messaging.pm.sent), 3)
    for service, message in messaging.pm.sent:
      self.assertEqual(service, "carrotNaviFusionSP")
      self.assertTrue(message.valid)
      self.assertTrue(hasattr(message, "carrotNaviFusionSP"))
      self.assertGreater(message.carrotNaviFusionSP["publishMonoTimeNanos"], 0)
    times = [first["publishMonoTimeNanos"], second["publishMonoTimeNanos"], third["publishMonoTimeNanos"]]
    self.assertEqual(times, [1, 2, 5])
    self.assertEqual(arbiter.publish_count, 3)

  def test_publish_once_default_off_skips_snapshots_and_publishes_zeros(self):
    # Every P0-P4 switch off (registered defaults): the idle fast path must not
    # touch snapshots_by_source and must publish a zero-filled frame, so the
    # default install is bit-for-bit unchanged and pays no deepcopy cost.
    messaging = _FakeMessaging()
    calls = []

    def provider():
      calls.append(1)
      return _rich_two_source_snapshots()

    arbiter = CarrotNaviFusionArbiter(
      snapshots_provider=provider, messaging_module=messaging, params=_MirrorParams())
    frame = arbiter.publish_once(now_mono=NOW_MONO, now_ns=NOW_NS)
    self.assertEqual(calls, [])
    self.assertEqual(frame["activeSources"], 0)
    self.assertEqual(frame["chosenSource"], "none")
    self.assertEqual(frame["effectiveRoadLimitKph"], 0)
    self.assertEqual(frame["greenWaveTargetKph"], 0.0)
    self.assertEqual(frame["exitSignPreDecelKph"], 0.0)
    self.assertEqual(len(messaging.pm.sent), 1)

  def test_publish_once_any_switch_on_reads_snapshots(self):
    messaging = _FakeMessaging()
    calls = []
    params = _MirrorParams()
    params.put_bool("CarrotNavHdConfidenceMergeEnabled", True)

    def provider():
      calls.append(1)
      return _rich_two_source_snapshots()

    arbiter = CarrotNaviFusionArbiter(
      snapshots_provider=provider, messaging_module=messaging, params=params)
    frame = arbiter.publish_once(now_mono=NOW_MONO, now_ns=NOW_NS)
    self.assertEqual(len(calls), 1)
    self.assertGreater(frame["effectiveRoadLimitKph"], 0)

  def test_publish_once_dual_source_switch_on_reads_snapshots(self):
    messaging = _FakeMessaging()
    calls = []
    params = _MirrorParams()
    params.put_bool("CarrotNavDualSourceEnabled", True)

    def provider():
      calls.append(1)
      return _rich_two_source_snapshots()

    arbiter = CarrotNaviFusionArbiter(
      snapshots_provider=provider, messaging_module=messaging, params=params)
    frame = arbiter.publish_once(now_mono=NOW_MONO, now_ns=NOW_NS)
    self.assertEqual(len(calls), 1)
    self.assertGreater(frame["effectiveRoadLimitKph"], 0)

  def test_receiver_snapshots_feed_arbiter(self):
    receiver = carrot_navi.CarrotNaviReceiver()
    params = _MirrorParams()
    params.put_bool("CarrotNavDualSourceEnabled", True)
    receiver.set_params(params)
    manifest_t = receiver.negotiate(_requirements_query(), "1.0")
    manifest_a = receiver.negotiate(_requirements_query(app_version="amap"), "1.0")
    _record_json(receiver, manifest_t, "tencent", "speed", {"road_limit_kph": 80})
    _record_json(receiver, manifest_a, "amap", "speed", {"road_limit_kph": 60})
    arbiter = CarrotNaviFusionArbiter(receiver=receiver, params=params)
    frame = arbiter.compute_frame(receiver.snapshots_by_source())
    self.assertEqual(frame["activeSources"], 3)
    self.assertEqual(frame["chosenSource"], "tencent")  # primary stays tencent
    self.assertEqual(frame["effectiveRoadLimitKph"], 60)  # min(80, 60)

  def test_thread_start_publish_stop(self):
    messaging = _FakeMessaging()
    snapshots = _rich_two_source_snapshots()
    arbiter = CarrotNaviFusionArbiter(
      snapshots_provider=lambda: snapshots, messaging_module=messaging,
      params=_MirrorParams(), publish_hz=100.0)
    arbiter.start()
    try:
      deadline = time.monotonic() + 2.0
      while arbiter.publish_count < 1 and time.monotonic() < deadline:
        time.sleep(0.01)
      self.assertGreaterEqual(arbiter.publish_count, 1)
    finally:
      arbiter.stop()
    self.assertIsNone(arbiter._thread)
    self.assertIsNone(arbiter.last_error)


# --------------------------------------------------------------------------- #
# Receiver: dual-source session slots & single-owner default-off semantics     #
# --------------------------------------------------------------------------- #


def _requirements_query(**extra):
  query = {
    "type": "requirements_query",
    "protocol_version": carrot_navi.PROTOCOL_VERSION,
    "catalog_revision": carrot_navi.CATALOG_REVISION,
    "streams": [
      {"kind": kind, "name": name, "schema_version": 1}
      for kind, name in carrot_navi.CATALOG
    ],
  }
  query.update(extra)
  return query


def _stream_for(manifest, name):
  for stream in manifest["streams"]:
    if stream["name"] == name and stream.get("kind") in ("json", None):
      return stream
  raise AssertionError(f"manifest has no json stream {name}")


def _record_json(receiver, manifest, peer, name, value, sequence=1):
  session_id = manifest["session_id"]
  stream = _stream_for(manifest, name)
  envelope = {
    "type": "item_update",
    "protocol_version": carrot_navi.PROTOCOL_VERSION,
    "session_id": session_id,
    "manifest_revision": manifest["revision"],
    "schema_version": stream.get("schema_version", 1),
    "kind": "json",
    "name": name,
    "stream_handle": stream["stream_handle"],
    "sequence": sequence,
    "source_timestamp_ms": 1234,
    "sent_at_ms": 1235,
    "present": True,
    "value": value,
  }
  receiver.record_json(session_id, name, envelope, peer)


class TestReceiverDualSource(unittest.TestCase):
  def setUp(self):
    _MirrorParams.reset()

  def test_resolve_source_tag(self):
    self.assertEqual(carrot_navi.resolve_source_tag({}, ""), "tencent")
    self.assertEqual(carrot_navi.resolve_source_tag({"source_tag": "amap"}, ""), "amap")
    self.assertEqual(carrot_navi.resolve_source_tag({"app_version": "com.autonavi.amap"}, ""), "amap")
    self.assertEqual(carrot_navi.resolve_source_tag(None, "Gaode 12"), "amap")
    self.assertEqual(carrot_navi.resolve_source_tag({"source_tag": "高德"}, ""), "amap")
    self.assertEqual(carrot_navi.resolve_source_tag({"source_tag": "tencent"}, "1.0"), "tencent")

  def test_default_off_keeps_single_session_and_invalidates_previous(self):
    receiver = carrot_navi.CarrotNaviReceiver()
    receiver.set_params(_MirrorParams())
    self.assertFalse(receiver.dual_source_enabled())
    manifest_t = receiver.negotiate(_requirements_query(), "1.0")
    manifest_a = receiver.negotiate(_requirements_query(app_version="amap"), "1.0")
    self.assertNotEqual(manifest_t["session_id"], manifest_a["session_id"])
    snaps = receiver.snapshots_by_source()
    self.assertEqual(list(snaps.keys()), ["amap"])  # tencent session dropped (single-owner)
    self.assertEqual(snaps["amap"]["source_tag"], "amap")
    # Old session id is stale now, exactly like the pre-existing single session.
    with self.assertRaises(ValueError):
      _record_json(receiver, manifest_t, "peer", "speed", {"road_limit_kph": 80})

  def test_dual_on_keeps_two_isolated_sessions(self):
    receiver = carrot_navi.CarrotNaviReceiver()
    params = _MirrorParams()
    params.put_bool("CarrotNavDualSourceEnabled", True)
    receiver.set_params(params)
    self.assertTrue(receiver.dual_source_enabled())
    manifest_t = receiver.negotiate(_requirements_query(), "1.0")
    manifest_a = receiver.negotiate(_requirements_query(app_version="amap"), "2.0")
    self.assertNotEqual(manifest_t["session_id"], manifest_a["session_id"])
    snaps = receiver.snapshots_by_source()
    self.assertEqual(list(snaps.keys()), ["tencent", "amap"])
    self.assertEqual(snaps["tencent"]["session_id"], manifest_t["session_id"])
    self.assertEqual(snaps["amap"]["session_id"], manifest_a["session_id"])
    self.assertEqual(snaps["tencent"]["app_version"], "1.0")
    self.assertEqual(snaps["amap"]["app_version"], "2.0")
    self.assertTrue(snaps["tencent"]["connected"])
    self.assertTrue(snaps["amap"]["connected"])

    # Same sequence number is legal per source (isolated sequence caches).
    _record_json(receiver, manifest_t, "peer-t", "speed", {"road_limit_kph": 80}, sequence=1)
    _record_json(receiver, manifest_a, "peer-a", "speed", {"road_limit_kph": 60}, sequence=1)
    snaps = receiver.snapshots_by_source()
    self.assertEqual(snaps["tencent"]["items"]["speed"]["value"], {"road_limit_kph": 80})
    self.assertEqual(snaps["amap"]["items"]["speed"]["value"], {"road_limit_kph": 60})

    # Legacy views stay on the primary (tencent) session.
    self.assertEqual(receiver.health()["primary_source"], "tencent")
    self.assertEqual(receiver.health()["session_id"], manifest_t["session_id"])
    self.assertEqual(receiver.latest()["session_id"], manifest_t["session_id"])
    self.assertEqual(receiver.cereal_snapshot()["session_id"], manifest_t["session_id"])
    self.assertEqual(list(receiver.cereal_snapshot()["items"].keys()), ["speed"])
    self.assertEqual(set(receiver.health()["sources"].keys()), {"tencent", "amap"})

    # Re-negotiating amap replaces only the amap slot.
    manifest_a2 = receiver.negotiate(_requirements_query(app_version="amap"), "2.1")
    self.assertNotEqual(manifest_a2["session_id"], manifest_a["session_id"])
    snaps = receiver.snapshots_by_source()
    self.assertEqual(snaps["tencent"]["session_id"], manifest_t["session_id"])
    self.assertNotIn("speed", snaps["amap"]["items"])  # amap slot cleared
    self.assertIn("speed", snaps["tencent"]["items"])  # tencent untouched

    # Detaching one source only clears that slot's connected flag.
    receiver.source_detached("amap")
    snaps = receiver.snapshots_by_source()
    self.assertTrue(snaps["tencent"]["connected"])
    self.assertFalse(snaps["amap"]["connected"])

  def test_receiver_busy_owner_semantics_default_off_and_dual(self):
    class _WS:
      def __init__(self):
        self.closed = False

    ws1, ws2, ws3, ws4 = _WS(), _WS(), _WS(), _WS()
    owner = carrot_navi.ControlOwner()

    # Default-off single owner: any second active socket is refused (1013).
    self.assertFalse(owner.busy(ws1, False, "tencent"))
    owner.bind(ws1, False, "tencent")
    self.assertTrue(owner.owns(ws1))
    self.assertEqual(owner.source_of(ws1), "tencent")
    self.assertTrue(owner.busy(ws2, False, "tencent"))
    self.assertTrue(owner.busy(ws2, False, "amap"))
    self.assertFalse(owner.busy(ws1, False, "tencent"))
    ws1.closed = True
    self.assertFalse(owner.busy(ws2, False, "tencent"))
    self.assertEqual(owner.release(ws1), "tencent")
    self.assertIsNone(owner.socket)
    self.assertFalse(owner.owns(ws1))

    # Dual mode: one websocket per source slot, max two sessions.
    owner2 = carrot_navi.ControlOwner()
    t1, t2, a1, a2, extra = _WS(), _WS(), _WS(), _WS(), _WS()
    self.assertFalse(owner2.busy(t1, True, "tencent"))
    owner2.bind(t1, True, "tencent")
    self.assertTrue(owner2.busy(t2, True, "tencent"))  # same slot busy
    self.assertFalse(owner2.busy(a1, True, "amap"))
    owner2.bind(a1, True, "amap")
    self.assertEqual(owner2.source_of(a1), "amap")
    self.assertTrue(owner2.owns(a1))
    self.assertTrue(owner2.busy(a2, True, "amap"))  # amap slot busy
    self.assertTrue(owner2.busy(extra, True, "other"))  # 2 active slots >= MAX_SOURCE_SESSIONS
    t1.closed = True
    self.assertFalse(owner2.busy(t2, True, "tencent"))  # freed slot can be taken
    owner2.bind(t2, True, "tencent")
    self.assertTrue(owner2.owns(t2))
    self.assertEqual(owner2.release(a1), "amap")
    self.assertEqual(owner2.source_of(a1), None)

  def test_control_owner_initial_state(self):
    owner = carrot_navi.ControlOwner()
    self.assertIsNone(owner.socket)
    self.assertIsNone(owner.legacy_source)
    self.assertEqual(owner.sources, {})
    self.assertEqual(carrot_navi.MAX_SOURCE_SESSIONS, 2)


# --------------------------------------------------------------------------- #
# carrot_serv: fusion effectiveRoadLimitKph as a lower-only road cap           #
# --------------------------------------------------------------------------- #


class _FakeCS(SimpleNamespace):
  """carState stand-in with the fields carrot_serv reads on this path."""


def _make_cs(v_ego=27.78, **kw):
  base = dict(
    vEgo=v_ego, vCruise=0.0, gasPressed=False, brakePressed=False, canValid=True,
    steeringPressed=False, steeringTorque=0.0, steeringAngleDeg=0.0,
    speedLimit=0.0, speedLimitDistance=0.0, speedBumpDistance=0.0,
    schoolZoneActive=False, vehicleNaviActive=False, vehicleNaviSpeed=0.0,
    vehicleNaviSectionActive=False,
    vehicleNaviCurveRoadAllowed=False, vehicleNaviCurveSpeed=0.0,
    vehicleNaviCurveCurvature=0.0, vehicleNaviCurveRouteActive=False,
    vehicleNaviCurveRouteState=3, vehicleNaviCurveIsRamp=False,
    vehicleNaviCurveDistance=0.0,
    vehicleNaviJunctionType=0, vehicleNaviJunctionSide=0,
    vehicleNaviJunctionDistance=0.0, vehicleNaviCurrentLane=0,
    vehicleNaviLaneCount=0, vehicleNaviJunctionLane=0,
    leftBlinker=False, rightBlinker=False, standstill=False,
  )
  base.update(kw)
  return _FakeCS(**base)


class _FakeSM:
  """SubMaster stand-in exposing seen/alive/valid/recv_time + indexing."""

  def __init__(self, payload, *, alive=None, valid=None, seen=None, recv_time=None):
    self._payload = payload
    self.alive = dict(alive if alive is not None else {key: True for key in payload})
    self.valid = dict(valid if valid is not None else {key: True for key in payload})
    self.seen = dict(seen if seen is not None else {key: True for key in payload})
    self.recv_time = dict(recv_time if recv_time is not None else {key: time.monotonic() for key in payload})

  def __getitem__(self, key):
    return self._payload[key]


def _make_fusion(effective_limit):
  return SimpleNamespace(effectiveRoadLimitKph=effective_limit)


def _make_serv_sm(*, fusion_limit=60.0, fusion_age=0.1, fusion_alive=True, fusion_valid=True,
                  fusion_present=True, v_ego=27.78):
  cs = _make_cs(v_ego=v_ego)
  payload = {"carState": cs}
  alive = {"carState": True, "navInstruction": False}
  valid = {"carState": True, "navInstruction": False}
  seen = {"carState": True}
  recv = {"carState": time.monotonic()}
  if fusion_present:
    payload["carrotNaviFusionSP"] = _make_fusion(fusion_limit)
    alive["carrotNaviFusionSP"] = fusion_alive
    valid["carrotNaviFusionSP"] = fusion_valid
    seen["carrotNaviFusionSP"] = True
    recv["carrotNaviFusionSP"] = time.monotonic() - fusion_age
  return _FakeSM(payload, alive=alive, valid=valid, seen=seen, recv_time=recv)


class TestCarrotServFusionRoadLimit(unittest.TestCase):
  def setUp(self):
    _MirrorParams.reset()

  def _make_serv(self, *, map_decel=True, road_limit=80):
    params = _MirrorUnifiedParams(_MirrorParams())
    params.put_bool("CarrotMapDecelEnabled", map_decel)
    serv = carrot_serv_module.CarrotServ(params=params)
    # Populate every tuning attribute (including section margin etc.), then pin
    # the values this test depends on so nav_params.json content is irrelevant.
    serv.update_params()
    serv.update_params = lambda: None
    serv.auto_road_speed_limit_offset = 0
    serv.auto_navi_speed_decel_rate = 1.2
    serv.auto_navi_speed_ctrl_end = 7.0
    serv.auto_navi_speed_bump_time = 1.0
    serv.auto_navi_speed_safety_factor = 1.0
    serv.auto_curve_speed_lower_limit = 30
    serv.map_turn_speed_factor = 1.0
    serv.auto_turn_control = 0
    serv.turn_speed_control_mode = 0
    serv.vehicle_navi_curve_control = False
    serv.vehicle_navi_section_avg_control = False
    serv.auto_navi_count_down_mode = 0
    serv.road_type = -1
    serv.is_metric = True
    serv.auto_fork_dist_offset = 30
    serv.auto_fork_dist_offset_h = 1000
    serv.auto_fork_speed_min = 45
    serv.auto_fork_speed_min_h = 60
    serv.auto_keep_fork_speed = 5
    serv.auto_keep_fork_speed_h = 5
    serv.active_kisa_count = 0
    serv.raw_update("nRoadLimitSpeed", road_limit)
    return serv

  def _tick(self, serv, sm):
    serv.update_navi("127.0.0.1", sm, None, 0.0, [], [], 0.0)

  def test_fusion_limit_lowers_road_cap(self):
    serv = self._make_serv(map_decel=True, road_limit=80)
    self._tick(serv, _make_serv_sm(fusion_limit=60.0))
    self.assertEqual(serv.desired_source, "road")
    self.assertEqual(serv.desired_speed, 60)

  def test_map_decel_disabled_ignores_fusion_limit(self):
    serv = self._make_serv(map_decel=False, road_limit=80)
    self._tick(serv, _make_serv_sm(fusion_limit=60.0))
    self.assertEqual(serv.desired_source, "road")
    self.assertEqual(serv.desired_speed, 80)

  def test_fusion_limit_above_road_limit_never_raises(self):
    serv = self._make_serv(map_decel=True, road_limit=80)
    self._tick(serv, _make_serv_sm(fusion_limit=120.0))
    self.assertEqual(serv.desired_speed, 80)

  def test_zero_absent_or_stale_fusion_leaves_road_limit(self):
    cases = [
      _make_serv_sm(fusion_limit=0.0),
      _make_serv_sm(fusion_limit=-5.0),
      _make_serv_sm(fusion_limit=60.0, fusion_age=5.0),
      _make_serv_sm(fusion_limit=60.0, fusion_alive=False),
      _make_serv_sm(fusion_limit=60.0, fusion_valid=False),
      _make_serv_sm(fusion_present=False),
    ]
    for sm in cases:
      serv = self._make_serv(map_decel=True, road_limit=80)
      self._tick(serv, sm)
      self.assertEqual(serv.desired_source, "road")
      self.assertEqual(serv.desired_speed, 80)

  def test_existing_7714_over_7706_priority_kept_and_never_raised(self):
    # 7714 v2 raw_update already wrote nRoadLimitSpeed=70 over the 7706 80.
    serv = self._make_serv(map_decel=True, road_limit=80)
    serv.raw_update("nRoadLimitSpeed", 70)
    self._tick(serv, _make_serv_sm(fusion_limit=70.0))
    self.assertEqual(serv.desired_speed, 70)  # 7714's 70, not 7706's 80, not raised
    # If 7706 (80) is lower than the fusion 77 limit, the lower 7706? No:
    # road channel is 80 here but fusion caps at 77 -> min -> 77, never 80.
    serv2 = self._make_serv(map_decel=True, road_limit=80)
    self._tick(serv2, _make_serv_sm(fusion_limit=77.0))
    self.assertEqual(serv2.desired_speed, 77)

  def test_helper_never_raises_on_malformed_fusion(self):
    serv = self._make_serv(map_decel=True)
    bad = _make_serv_sm(fusion_limit="not-a-number")
    self.assertEqual(serv._fusion_road_limit_cap_kph(bad), 0.0)
    exploding = _make_serv_sm(fusion_limit=60.0)
    exploding._payload["carrotNaviFusionSP"] = object()  # attribute access -> default 0
    self.assertEqual(serv._fusion_road_limit_cap_kph(exploding), 0.0)
    self.assertEqual(serv._fusion_road_limit_cap_kph(None), 0.0)

  def test_output_never_above_original_road_limit(self):
    for fusion_limit, map_decel in ((40.0, True), (60.0, True), (80.0, True), (200.0, True), (40.0, False)):
      for road_limit in (50, 60, 80):
        serv = self._make_serv(map_decel=map_decel, road_limit=road_limit)
        self._tick(serv, _make_serv_sm(fusion_limit=fusion_limit))
        self.assertLessEqual(serv.desired_speed, road_limit)
        self.assertLessEqual(serv.n_road_limit_speed, road_limit)
        if map_decel and 0.0 < fusion_limit < road_limit:
          self.assertLessEqual(serv.desired_speed, fusion_limit)


if __name__ == "__main__":
  unittest.main()
