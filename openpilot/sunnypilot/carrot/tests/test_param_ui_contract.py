"""Carrot tuning controls and their registered Params type must agree.

Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.


A slider writes an integer (or a scaled float) and reads it back with
``get_int``/``get``; a toggle writes a bool. When ``params_keys.h`` registers the
opposite type the value is silently corrupted on read: ``CPP_2_PYTHON[BOOL]`` is
``v == b"1"``, so a slider value of 50 comes back as ``False`` and any consumer
sees 0. The reverse (a toggle registered INT) makes ``put_bool`` raise
``TypeError``. Neither failure is obvious at the call site, so this test reads
the three tables statically and fails the moment they drift.

Covers the two native settings trees (Big UI and mici, which must stay in
lock-step) and the webui ``CARROT_TUNING_DEFAULTS`` kind table. The exact-signature
fake at the bottom is the same contract the ``params-contract`` skill requires:
a loose ``**kwargs`` fake would hide the very ``TypeError`` this test is about.
"""
from __future__ import annotations

import ast
import os
import re
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
  os.path.abspath(__file__))))))

PARAMS_KEYS = os.path.join(REPO, 'openpilot', 'common', 'params_keys.h')
BIG_UI = os.path.join(REPO, 'openpilot', 'selfdrive', 'ui', 'sunnypilot',
                      'layouts', 'settings', 'carrot_tuning_items.py')
MICI_UI = os.path.join(REPO, 'openpilot', 'selfdrive', 'ui', 'sunnypilot', 'mici',
                       'layouts', 'settings', 'carrot_items.py')
WEBUI_API = os.path.join(REPO, 'webui', 'server', 'bridge', 'carrot_tuning_api.py')

_TYPE_TOKENS = ('BOOL', 'INT', 'FLOAT', 'STRING', 'JSON', 'BYTES', 'TIME')
# Control domains: a slider is INT unless it uses float scaling, a toggle is BOOL.
_DOMAIN_BY_KIND = {'multi': 'INT', 'float': 'FLOAT', 'toggle': 'BOOL', 'buttons': 'INT'}
_WEBUI_KIND_TO_TYPE = {'bool': 'BOOL', 'int': 'INT', 'float': 'FLOAT', 'str': 'STRING'}


def _read(path: str) -> str:
  with open(path, encoding='utf-8') as f:
    return f.read()


def registered_types() -> dict[str, str]:
  """name -> registered ParamKeyType, parsed from params_keys.h."""
  out: dict[str, str] = {}
  pat = re.compile(r'\{"([A-Za-z_][A-Za-z0-9_]*)",\s*\{[^}]*?\b(' +
                   '|'.join(_TYPE_TOKENS) + r')\b', re.S)
  for m in pat.finditer(_read(PARAMS_KEYS)):
    out[m.group(1)] = m.group(2)
  return out


def _kwarg(call: ast.Call, name: str):
  for kw in call.keywords:
    if kw.arg == name:
      try:
        return ast.literal_eval(kw.value)
      except Exception:
        return None
  return None


def big_ui_controls() -> dict[str, str]:
  """param -> control domain for the Big UI settings tree."""
  tree = ast.parse(_read(BIG_UI))
  out: dict[str, str] = {}
  for node in ast.walk(tree):
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
      continue
    if node.func.id == 'option_item_sp':
      param = _kwarg(node, 'param')
      if param:
        out[param] = 'float' if _kwarg(node, 'use_float_scaling') else 'multi'
    elif node.func.id == 'toggle_item_sp':
      param = _kwarg(node, 'param')
      if param:
        out[param] = 'toggle'
    elif node.func.id == 'multiple_button_item_sp':
      param = _kwarg(node, 'param')
      if param:
        out[param] = 'buttons'
  return out


def mici_controls() -> dict[str, str]:
  """param -> control domain for the mici settings tree (the Big UI mirror)."""
  tree = ast.parse(_read(MICI_UI))
  out: dict[str, str] = {}
  for node in ast.walk(tree):
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
      continue
    fn = node.func.id
    if fn not in ('_v', '_t'):
      continue
    if not node.args or not isinstance(node.args[0], ast.Constant):
      continue
    param = node.args[0].value
    out[param] = 'multi' if fn == '_v' else 'toggle'
  return out


def webui_kinds() -> dict[str, str]:
  """param -> webui kind from CARROT_TUNING_DEFAULTS, including its annotation."""
  tree = ast.parse(_read(WEBUI_API))
  for node in ast.walk(tree):
    targets = node.targets if isinstance(node, ast.Assign) else (
      [node.target] if isinstance(node, ast.AnnAssign) else [])
    for t in targets:
      if isinstance(t, ast.Name) and t.id == 'CARROT_TUNING_DEFAULTS' and node.value is not None:
        table = ast.literal_eval(node.value)
        return {k: v[0] for k, v in table.items()}
  return {}


class StrictParams:
  """Exact-signature stand-in for Params (no ``**kwargs``).

  Mirrors ``CPP_2_PYTHON``/``PYTHON_2_CPP`` from ``openpilot/common/params.py`` so
  the test exercises the real type contract: a BOOL key converts ``b"50"`` to
  ``False`` while an INT key converts it to ``50``. Loose fakes accept illegal
  keywords and let a signature bug stay green forever.
  """

  CPP_2_PYTHON = {
    'BOOL': lambda v: v == b'1',
    'INT': int,
    'FLOAT': float,
    'STRING': lambda v: v.decode('utf-8'),
  }

  def __init__(self, types: dict[str, str], values: dict[str, str] | None = None):
    self.types = dict(types)
    self.values = dict(values or {})

  def check_key(self, key: str) -> bytes:
    return key.encode() if key in self.types else (_ for _ in ()).throw(KeyError(key))

  def get_type(self, key: str) -> str:
    self.check_key(key)
    return self.types[key]

  def get(self, key, block=False, return_default=False):
    k = self.check_key(key)
    raw = self.values.get(k.decode(), b'')
    if not raw:
      return None
    return self.CPP_2_PYTHON[self.types[k.decode()]](raw)

  def get_bool(self, key, block=False):
    return bool(self.get(key, block=block))

  def get_int(self, key, default=0):
    try:
      return int(self.get(key))
    except (TypeError, ValueError):
      return default

  def get_float(self, key, default=0.0):
    try:
      return float(self.get(key))
    except (TypeError, ValueError):
      return default

  def get_str(self, key, default=""):
    return self.get(key) or default

  def put(self, key, val, block=False):
    self.check_key(key)
    self.values[key] = str(val).encode()

  def put_bool(self, key, val, block=False):
    self.put(key, '1' if bool(val) else '0', block=block)

  def put_int(self, key, val, block=False):
    self.put(key, str(int(val)), block=block)

  def put_float(self, key, val, block=False):
    self.put(key, str(float(val)), block=block)

  def put_str(self, key, val, block=False):
    self.put(key, str(val), block=block)


class TestParamUiContract(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.types = registered_types()
    cls.big = big_ui_controls()
    cls.mici = mici_controls()
    cls.web = webui_kinds()

  def test_big_ui_and_mici_stay_in_lockstep(self):
    only_big = sorted(set(self.big) - set(self.mici))
    only_mici = sorted(set(self.mici) - set(self.big))
    # Both frontends express x100 float sliders differently (Big UI uses
    # use_float_scaling, mici uses a fmt callback), so compare the toggle-vs-numeric
    # decision; the INT/FLOAT/BOOL decision is checked against params_keys.h below.
    def category(kind: str) -> str:
      return 'toggle' if kind == 'toggle' else 'numeric'
    diverged = sorted(k for k in set(self.big) & set(self.mici)
                      if category(self.big[k]) != category(self.mici[k]))
    self.assertEqual([], only_big, 'Big UI controls missing from mici: ' + repr(only_big))
    self.assertEqual([], only_mici, 'mici controls missing from Big UI: ' + repr(only_mici))
    self.assertEqual([], diverged, 'control type differs between Big UI and mici: ' + repr(diverged))

  def test_no_multi_value_control_is_registered_bool(self):
    """A slider/option must be INT (or FLOAT with scaling), never BOOL."""
    bad = []
    for source in (self.big, self.mici):
      for name, kind in source.items():
        if kind in ('multi', 'buttons', 'float'):
          t = self.types.get(name)
          if t not in ('INT', 'FLOAT'):
            bad.append((name, kind, t))
    self.assertEqual([], bad, 'slider/option registered as non-numeric: ' + repr(sorted(set(bad))))

  def test_no_toggle_only_control_is_registered_int(self):
    """A toggle writes a bool; INT registration makes put_bool raise TypeError."""
    domains = dict(self.big)
    domains.update(self.mici)
    # webui-only toggles still declare their domain through the kind table.
    for name, kind in self.web.items():
      if kind == 'bool':
        domains.setdefault(name, 'toggle')
    bad = []
    for name, kind in domains.items():
      if kind == 'toggle' and self.types.get(name) not in (None, 'BOOL'):
        bad.append((name, self.types.get(name)))
    self.assertEqual([], bad, 'toggle registered as non-BOOL: ' + repr(sorted(set(bad))))

  def test_webui_kinds_match_registered_types(self):
    bad = []
    for name, kind in self.web.items():
      expected = _WEBUI_KIND_TO_TYPE.get(kind)
      t = self.types.get(name)
      if expected and t and t != expected:
        bad.append((name, kind, t))
    self.assertEqual([], bad, 'webui kind disagrees with registration: ' + repr(sorted(set(bad))))

  def test_exact_signature_fake_exposes_bool_corruption(self):
    """The reason for the rule: BOOL registration turns a slider value into False."""
    bool_reg = StrictParams({'AutoGasSyncSpeed': 'BOOL'}, {'AutoGasSyncSpeed': b'50'})
    int_reg = StrictParams({'AutoGasSyncSpeed': 'INT'}, {'AutoGasSyncSpeed': b'50'})
    self.assertIs(bool(bool_reg.get('AutoGasSyncSpeed')), False)
    self.assertEqual(0, bool_reg.get_int('AutoGasSyncSpeed'))
    self.assertEqual(50, int_reg.get_int('AutoGasSyncSpeed'))
    # get_int/get_bool have no return_default keyword; a loose fake would accept it.
    with self.assertRaises(TypeError):
      int_reg.get_int('AutoGasSyncSpeed', return_default=True)
    with self.assertRaises(TypeError):
      bool_reg.get_bool('AutoGasSyncSpeed', return_default=True)


if __name__ == '__main__':
  unittest.main()
