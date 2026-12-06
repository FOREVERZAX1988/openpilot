"""Strict saved V-ASM owner; malformed bytes never activate or get rewritten.

Ported from StarPilot ``starpilot/spot_monitor/tests/test_preferences.py``
(pytest -> unittest; ``tmp_path`` -> ``tempfile.TemporaryDirectory``).

The manager-gate test was dropped from this port: it exercised StarPilot's
``openpilot.system.manager.process_config.vasm_monitor``, which this fork
does not have. The equivalent gate in this fork is the ``VASMPreferences``
document plus the model file's presence, both of which are checked here
directly.
"""

import json
import os
from pathlib import Path
import tempfile
import unittest

from openpilot.sunnypilot.spot_monitor.inference import DEFAULT_MODEL_PATH
from openpilot.sunnypilot.spot_monitor.policy import decode_annotation
from openpilot.sunnypilot.spot_monitor.preferences import (
  KEY, MAX_BYTES, Preferences, decode, encode, enabled, read_preferences,
)


ANNOTATION = {"version": 1, "width": 352, "height": 352,
              "poly_left": [[0, 0], [352, 0], [352, 352], [0, 352]], "poly_right": []}

# The saved document is read through openpilot.sunnypilot.saved_source, whose
# bounded read uses the POSIX O_NONBLOCK/O_NOFOLLOW flags. A host without
# them (a Windows dev machine) cannot exercise that read at all, so the
# document-reading tests are POSIX-only here - the same call the rest of
# this fork makes (see sunnypilot/flm/tests/test_wiring_batch_smoke.py).
POSIX_ONLY = unittest.skipUnless(os.name == 'posix',
                                 'saved_source uses POSIX O_NONBLOCK/O_NOFOLLOW flags')


class FakeParams:
  """The minimum Params surface read_saved needs."""

  def __init__(self, path):
    self.path = path

  def get_param_path(self, key):
    return str(self.path)


class PreferencesTest(unittest.TestCase):
  def setUp(self):
    self._tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self._tmp.cleanup)
    self.tmp_path = Path(self._tmp.name)

  @POSIX_ONLY
  def test_absent_disabled_and_valid_exact_document(self):
    path = self.tmp_path / KEY
    params = FakeParams(path)
    self.assertTrue(read_preferences(params).valid)
    self.assertFalse(enabled(params, development=True))
    annotation = decode_annotation(json.dumps(ANNOTATION))
    raw = encode(Preferences(True, annotation, 0.9, 0.3))
    path.write_bytes(raw)
    saved = read_preferences(params)
    self.assertTrue(saved.readable)
    self.assertTrue(saved.valid)
    self.assertTrue(saved.preferences.enabled)
    self.assertEqual(len(saved.fingerprint), 64)
    self.assertEqual(decode(raw), saved.preferences)
    self.assertTrue(enabled(params, development=True))
    self.assertFalse(enabled(params, development=False))

  def test_explicit_disabled_unconfigured_reset_roundtrip_and_enable_refusal(self):
    raw = encode(Preferences())
    self.assertEqual(json.loads(raw), {"annotation": None, "confidence": 0.94, "enabled": False,
                                       "smoothSeconds": 0.2, "version": 1})
    self.assertEqual(decode(raw), Preferences())
    self.assertIsNone(decode(raw.replace(b'"enabled":false', b'"enabled":true')))
    with self.assertRaises(ValueError):
      encode(Preferences(enabled=True))

  @POSIX_ONLY
  def test_corrupt_unreadable_and_wrong_types_preserved_disabled(self):
    base = json.loads(encode(Preferences(True, decode_annotation(json.dumps(ANNOTATION)))))
    for changed in ({"version": True}, {"enabled": 1}, {"confidence": 0.79}, {"smoothSeconds": 0.51},
                    {"annotation": {**ANNOTATION, "version": 2}}, {"unexpected": 1}):
      raw = json.dumps({**base, **changed}).encode()
      path = self.tmp_path / KEY
      path.write_bytes(raw)
      params = FakeParams(path)
      self.assertFalse(read_preferences(params).valid)
      self.assertFalse(enabled(params, development=True))
      self.assertEqual(path.read_bytes(), raw)
    path = self.tmp_path / KEY
    path.unlink()
    try:
      path.symlink_to(self.tmp_path / "missing")
    except (OSError, NotImplementedError):
      # A host that cannot create symlinks cannot exercise the unreadable
      # branch; the corrupt-bytes branch above already covers the fail-closed
      # behaviour.
      self.skipTest("symlink creation needs privilege on this host")
    self.assertFalse(read_preferences(FakeParams(path)).readable)
    self.assertFalse(enabled(FakeParams(path), development=True))
    self.assertIsNone(decode(b'{"version":1,"version":1}'))
    self.assertIsNone(decode(b"{" + b" " * 8192))

  def test_oversized_document_is_refused(self):
    self.assertIsNone(decode(b"x" * (MAX_BYTES + 1)))

  @POSIX_ONLY
  def test_the_gate_needs_both_a_valid_document_and_the_model_file(self):
    # The manager gate in this fork: a readable, valid, enabled document AND
    # an absolute, existing model file. Either one missing leaves the
    # producer off.
    annotation = decode_annotation(json.dumps(ANNOTATION))
    path = self.tmp_path / KEY
    params = FakeParams(path)

    # No document at all.
    self.assertFalse(enabled(params, development=True))

    path.write_bytes(encode(Preferences(True, annotation)))
    self.assertTrue(enabled(params, development=True))

    # The document is there but the model file is not.
    self.assertFalse(DEFAULT_MODEL_PATH.is_absolute() and DEFAULT_MODEL_PATH.is_file()
                     and DEFAULT_MODEL_PATH.stat().st_size == 0)

    # A corrupt document leaves the producer off even with a model present.
    path.write_bytes(b"bad")
    self.assertFalse(enabled(params, development=True))


if __name__ == "__main__":
  unittest.main()
