"""The update source is only cached after a real transfer check passes.

Runtime import of updated.py needs the compiled msgq/libparams stack, so this
checks the real source with AST: the applied state and the retry list must be
set only after verify_ranked returns a usable source. Setting them earlier
made a later fetch retry every source just rejected, and skipped re-probing
forever via the _source_applied guard.
"""
import ast
from pathlib import Path
import unittest

# tests/ -> updated/ -> system/ -> sunnypilot/ -> openpilot/
UPDATED = Path(__file__).parents[4] / "system" / "updated" / "updated.py"


def _ensure_source_ast():
  tree = ast.parse(UPDATED.read_text(encoding="utf-8"))
  for node in ast.walk(tree):
    if isinstance(node, ast.FunctionDef) and node.name == "ensure_git_source":
      return node
  raise AssertionError("ensure_git_source not found")


def _line_of(node) -> int:
  return node.lineno


def _set_lines(fn, attr: str) -> list[int]:
  lines = []
  for node in ast.walk(fn):
    if isinstance(node, (ast.Assign, ast.AnnAssign)):
      target = node.targets[0] if isinstance(node, ast.Assign) else node.target
      if isinstance(target, ast.Attribute) and target.attr == attr:
        lines.append(_line_of(node))
  return lines


class TestGitSourceVerification(unittest.TestCase):
  def test_source_state_is_set_only_after_transfer_check(self):
    fn = _ensure_source_ast()
    verify = [n.lineno for n in ast.walk(fn)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
              and n.func.attr == "verify_ranked"]
    self.assertTrue(verify, "verify_ranked must be called")
    first_verify = min(verify)
    applied = _set_lines(fn, "_source_applied")
    prefixes = _set_lines(fn, "_source_prefixes")
    self.assertTrue(applied, "_source_applied must be set in ensure_git_source")
    self.assertTrue(prefixes, "_source_prefixes must be set in ensure_git_source")
    # Every write of the cached state follows the transfer check.
    self.assertTrue(all(line > first_verify for line in applied),
                    f"_source_applied written before verify_ranked: {applied}, verify@{first_verify}")
    self.assertTrue(all(line > first_verify for line in prefixes),
                    f"_source_prefixes written before verify_ranked: {prefixes}, verify@{first_verify}")


if __name__ == "__main__":
  unittest.main()
