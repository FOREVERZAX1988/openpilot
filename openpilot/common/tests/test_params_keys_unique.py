import collections
import re
from pathlib import Path

from openpilot.common.test import OpenpilotTestCase


class TestParamsKeysUnique(OpenpilotTestCase):
  def test_params_keys_have_no_duplicates(self):
    """params_keys.h 里同名键只允许出现一次。

    C++ 的 unordered_map 初始化取第一个同名项，params_check.py 解析源码时取最后一个，
    重复且类型/默认值不同的键会让启动校验永久报 mismatch，launch 每启动一次就删库重编；
    若 scons 失败（AGNOS 21 缺 eigen/sympy），libparams_c.so 缺失会让 Params 进 mock 模式，
    manager 在 save_bootlog() 读 /mock/params 时崩溃（Manager failed to start）。
    """
    header = Path(__file__).resolve().parents[1] / "params_keys.h"
    src = header.read_text(encoding="utf-8")
    src = re.sub(r"/\*.*?\*/|//[^\n]*", "", src, flags=re.DOTALL)
    names = re.findall(r'^\s*\{\s*"([^"]+)"\s*,', src, flags=re.M)
    self.assertTrue(names, "params_keys.h did not parse any keys")
    dups = sorted(k for k, n in collections.Counter(names).items() if n > 1)
    self.assertEqual(dups, [], f"duplicate params keys (C++ keeps first, params_check keeps last): {dups}")
