"""Regression tests for native Params registry type validation."""
import shlex
import shutil
import subprocess
import sys
import unittest
from enum import Enum
from pathlib import Path
from types import SimpleNamespace


from openpilot.common.test import OpenpilotTestCase
from openpilot.system.manager import params_check


class FakeParamKeyType(Enum):
  STRING = 0
  BOOL = 1
  INT = 2
  FLOAT = 3
  TIME = 4
  JSON = 5
  BYTES = 6


SOURCE = '''
inline static std::unordered_map<std::string, ParamKeyAttributes> keys = {
  {"AutoGasSyncSpeed", {PERSISTENT | BACKUP, INT}},
  {"ShowPlotMode", {PERSISTENT | BACKUP, BOOL, "0"}},
  {"NavDestination", {PERSISTENT, JSON, "{}"}},
  {"ImuCalibrationRequested", {CLEAR_ON_MANAGER_START, BOOL}},
  // {"Disabled", {PERSISTENT, INT}},
  /* {"DisabledBlock", {PERSISTENT, BOOL}}, */
};
'''

KEYS = ['AutoGasSyncSpeed', 'ShowPlotMode', 'NavDestination', 'ImuCalibrationRequested']


def compiled_types_for(mapping):
  return {key: FakeParamKeyType[type_name] for key, type_name in mapping.items()}


MATCHING_TYPES = compiled_types_for({
  'AutoGasSyncSpeed': 'INT',
  'ShowPlotMode': 'BOOL',
  'NavDestination': 'JSON',
  'ImuCalibrationRequested': 'BOOL',
})


class TestParamsCheckTypes(OpenpilotTestCase):

  def test_accepts_matching_keys_and_types(self):
    params_check.check_keys(SOURCE, [key.encode() for key in KEYS], MATCHING_TYPES)


  def test_type_mismatch_requires_rebuild(self):
    stale = compiled_types_for({
      'AutoGasSyncSpeed': 'BOOL',
      'ShowPlotMode': 'INT',
      'NavDestination': 'JSON',
      'ImuCalibrationRequested': 'BOOL',
    })
    with self.assertRaisesRegex(ValueError, 'Params registry type mismatch') as ctx:
      params_check.check_keys(SOURCE, KEYS, stale)
    msg = str(ctx.exception)
    self.assertIn('AutoGasSyncSpeed: INT->BOOL', msg)
    self.assertIn('ShowPlotMode: BOOL->INT', msg)
    self.assertNotIn('NavDestination', msg)


  def test_name_mismatch_detected_with_types(self):
    with self.assertRaisesRegex(ValueError, 'missing=.*NavDestination'):
      params_check.check_keys(SOURCE, KEYS[:2], MATCHING_TYPES)
    with self.assertRaisesRegex(ValueError, 'obsolete=.*OldBranchKey'):
      params_check.check_keys(SOURCE, [*KEYS, 'OldBranchKey'], MATCHING_TYPES)


  def test_main_checks_compiled_types(self, monkeypatch, tmp_path):
    header = tmp_path / 'params_keys.h'
    header.write_text(SOURCE, encoding='utf-8')
    monkeypatch.setattr(params_check, 'PARAMS_HEADER', header)
    types = dict(MATCHING_TYPES)

    class FakeParams:
      def all_keys(self):
        return list(KEYS)

      def get_type(self, key):
        return types[key]

    monkeypatch.setitem(sys.modules, 'openpilot.common.params',
                        SimpleNamespace(Params=FakeParams))
    self.assertEqual(params_check.main(), 0)
    types['ImuCalibrationRequested'] = FakeParamKeyType.INT
    self.assertEqual(params_check.main(), 1)


  def test_launcher_stamp_tracks_header_hash(self, tmp_path):
    bash = shutil.which('bash')
    if bash is None:
      raise unittest.SkipTest('bash is needed to execute the vehicle launcher function')
    launcher = (Path(__file__).resolve().parents[4] / 'launch_chffrplus.sh').read_text(encoding='utf-8')
    function = launcher.split('function ensure_params_registry {', 1)[1].split('\n}', 1)[0]
    (tmp_path / 'openpilot' / 'common').mkdir(parents=True, exist_ok=True)
    header = tmp_path / 'openpilot' / 'common' / 'params_keys.h'
    header.write_text('// v1\n', encoding='utf-8')
    (tmp_path / 'git_src_commit').write_text('deadbeef\n', encoding='utf-8')
    check_log = tmp_path / 'CHECKS'
    script = f'''
  DIR={shlex.quote(tmp_path.as_posix())}
  PY_PATH=/data/openpilot
  python3() {{ echo check >> "{check_log.as_posix()}"; return 0; }}
  scons() {{ :; }}
  ensure_params_registry() {{{function}
  }}
  ensure_params_registry
  ensure_params_registry
  echo CHANGED > "{header.as_posix()}"
  ensure_params_registry
  '''
    subprocess.run([bash, '-c', script], capture_output=True, text=True, check=True)
    stamp = (tmp_path / '.params_registry_ok').read_text(encoding='utf-8').strip()
    self.assertTrue(stamp.startswith('deadbeef:') and len(stamp.split(':')[1]) == 64, stamp)
    self.assertEqual(len(check_log.read_text(encoding='utf-8').splitlines()), 2)
