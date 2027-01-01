import ast
import unittest
from pathlib import Path

from openpilot.selfdrive.selfdrived.selfdrived import OBSERVATIONAL_COMM_IGNORE


class TestPeripheralStateCommIgnore(unittest.TestCase):
  def test_observational_ignore_membership(self):
    self.assertIn('peripheralState', OBSERVATIONAL_COMM_IGNORE)
    self.assertIn('managerState', OBSERVATIONAL_COMM_IGNORE)
    self.assertIn('liveLocationKalman', OBSERVATIONAL_COMM_IGNORE)
    # Controls-path liveness must never be ignored.
    for critical in ('pandaStates', 'carState', 'carControl', 'controlsState', 'modelV2', 'deviceState'):
      self.assertNotIn(critical, OBSERVATIONAL_COMM_IGNORE)

  def test_ignore_constant_is_wired_to_all_submaster_gates(self):
    src = Path(__file__).resolve().parents[1] / 'selfdrived.py'
    tree = ast.parse(src.read_text(encoding='utf-8'))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute) and n.func.attr == 'SubMaster']
    self.assertTrue(calls)
    kwargs = {kw.arg: ast.unparse(kw.value) for kw in calls[0].keywords}
    for gate in ('ignore_alive', 'ignore_avg_freq', 'ignore_valid'):
      self.assertIn('ignore', kwargs.get(gate, ''), f'{gate} must use the ignore list')
    self.assertIn('OBSERVATIONAL_COMM_IGNORE', src.read_text(encoding='utf-8'))


if __name__ == '__main__':
  unittest.main()
