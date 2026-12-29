import unittest

from openpilot.common.utils import retry


class TestRetry(unittest.TestCase):
  def test_retry_succeeds_on_second_attempt(self):
    calls = 0

    @retry(attempts=3, delay=0)
    def flaky():
      nonlocal calls
      calls += 1
      if calls < 2:
        raise ValueError("not yet")
      return "ok"

    self.assertEqual(flaky(), "ok")
    self.assertEqual(calls, 2)

  def test_retry_exhausts_and_chains_exception(self):
    calls = 0

    @retry(attempts=2, delay=0)
    def always_fails():
      nonlocal calls
      calls += 1
      raise ValueError("boom")

    with self.assertRaises(Exception) as ctx:
      always_fails()
    self.assertEqual(calls, 2)
    self.assertIsInstance(ctx.exception.__cause__, ValueError)

  def test_retry_ignore_failure(self):
    calls = 0

    @retry(attempts=2, delay=0, ignore_failure=True)
    def always_fails():
      nonlocal calls
      calls += 1
      raise ValueError("boom")

    self.assertIsNone(always_fails())
    self.assertEqual(calls, 2)


if __name__ == "__main__":
  unittest.main()
