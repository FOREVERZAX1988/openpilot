"""Serialized V-ASM wire and historical compatibility tests.

Ported from StarPilot ``starpilot/spot_monitor/tests/test_observation.py``
(pytest-style asserts -> unittest).

StarPilot read the observation from a ``spotMonitorState`` capnp event.
This fork has no such union member, so the payload is the version-1 JSON
document defined in ``openpilot.sunnypilot/spot_monitor/wire.py``. Every
admission rule the reader applies is the one StarPilot applied; only the
field access changed.
"""

import json
import unittest

from openpilot.sunnypilot.spot_monitor.inference import MODEL_SHA256
from openpilot.sunnypilot.spot_monitor.observation import ObservationReader
from openpilot.sunnypilot.spot_monitor.wire import dumps, encode_observation, encode_side


SESSION = "a" * 32
OTHER_SESSION = "c" * 32
FINGERPRINT = "b" * 64
M = 1_000_000


def packet(*, session=SESSION, sequence=1, frame_id=0, observed=1000*M,
           eof=900*M, side_eof=None, side_frame_id=0, valid=True):
  """Build one observation payload plus the transport's valid flag."""
  warning_side = encode_side("warning", 0.96, True, side_frame_id,
                              eof if side_eof is None else side_eof,
                              eof if side_eof is None else side_eof,
                              (eof if side_eof is None else side_eof) + 3000*M)
  clear_side = encode_side("unknown", 0.0, False, 0, 0, 0, 0)
  payload = encode_observation(
    session=session,
    sequence=sequence,
    model_sha256=MODEL_SHA256,
    settings_fingerprint=FINGERPRINT,
    observed_mono_ns=observed,
    observed_boot_ns=observed,
    source_frame_id=frame_id,
    source_eof_boot_ns=eof,
    valid_until_boot_ns=eof + 500*M,
    left=warning_side,
    right=clear_side,
  )
  return dumps(payload), valid


def read(reader, msg, *, now=1100*M, fingerprint=FINGERPRINT, boot_offset=0):
  raw, valid = msg
  return reader.read(raw, now_mono_ns=now, now_boot_ns=now + boot_offset,
                     settings_fingerprint=fingerprint, valid=valid,
                     envelope_mono_ns=None)


class ObservationWireTest(unittest.TestCase):
  def test_a_payload_without_the_version_is_not_an_observation(self):
    # The historical StarPilot curvature-only log had no versioned
    # observation at all. A document without version 1 must not become a
    # warning.
    reader = ObservationReader()
    self.assertFalse(reader.read(b'{"producerSessionId":"' + SESSION.encode() + b'"}',
                                 now_mono_ns=1100*M, now_boot_ns=1100*M,
                                 settings_fingerprint=FINGERPRINT).display_left.warning)

  def test_serialized_warning_expires_even_when_cached_event_is_reused(self):
    reader = ObservationReader()
    first = packet()
    self.assertTrue(read(reader, first).display_left.warning)
    self.assertTrue(reader.current_at(now_mono_ns=1200*M, now_boot_ns=1200*M,
                                      settings_fingerprint=FINGERPRINT).display_left.warning)
    # The camera may publish at 1 Hz; validated warnings retain the original
    # 3-second hold even though a new frame must be admitted within 500 ms.
    self.assertTrue(read(reader, first, now=1401*M).display_left.warning)
    self.assertFalse(reader.current_at(now_mono_ns=3901*M, now_boot_ns=3901*M,
                                       settings_fingerprint=FINGERPRINT).display_left.warning)

  def test_new_frame_does_not_renew_other_side_hold(self):
    reader = ObservationReader()
    self.assertTrue(read(reader, packet()).display_left.warning)
    later = packet(sequence=2, frame_id=1, observed=1500*M, eof=1450*M,
                   side_eof=900*M)
    self.assertTrue(read(reader, later, now=1550*M).display_left.warning)
    very_late = packet(sequence=3, frame_id=2, observed=4000*M, eof=3950*M,
                       side_eof=900*M)
    self.assertFalse(read(reader, very_late, now=4050*M).display_left.warning)

  def test_replay_invalid_loss_and_session_retirement(self):
    reader = ObservationReader()
    self.assertTrue(read(reader, packet()).display_left.warning)
    self.assertTrue(read(reader, packet(sequence=1, valid=False)).display_left.warning)
    self.assertFalse(read(reader, packet(sequence=2, frame_id=1, observed=1200*M,
                                         eof=1150*M, valid=False), now=1250*M).display_left.warning)
    self.assertTrue(read(reader, packet(session=OTHER_SESSION, observed=1400*M,
                                        eof=1350*M), now=1450*M).display_left.warning)
    self.assertTrue(read(reader, packet(session=SESSION, observed=1500*M,
                                        eof=1450*M, valid=False), now=1550*M).display_left.warning)

  def test_invalid_reset_retires_old_session_before_delayed_valid_packet(self):
    reader = ObservationReader()
    self.assertTrue(read(reader, packet()).display_left.warning)
    self.assertFalse(read(reader, packet(session=OTHER_SESSION, sequence=0,
                                         observed=1200*M, eof=0, valid=False),
                          now=1250*M).display_left.warning)
    # The old producer's later sequence remains in-flight after its reset.
    self.assertFalse(read(reader, packet(session=SESSION, sequence=2, frame_id=1,
                                         observed=1300*M, eof=1250*M), now=1350*M).display_left.warning)
    self.assertTrue(read(reader, packet(session=OTHER_SESSION, observed=1400*M,
                                        eof=1350*M), now=1450*M).display_left.warning)

  def test_backward_clock_cannot_resurrect_expired_warning(self):
    reader = ObservationReader()
    self.assertTrue(read(reader, packet()).display_left.warning)
    self.assertFalse(reader.current_at(now_mono_ns=3901*M, now_boot_ns=3901*M,
                                       settings_fingerprint=FINGERPRINT).display_left.warning)
    self.assertFalse(reader.current_at(now_mono_ns=1100*M, now_boot_ns=1100*M,
                                       settings_fingerprint=FINGERPRINT).display_left.warning)
    self.assertFalse(read(reader, packet(sequence=2, frame_id=1,
                                         observed=1200*M, eof=1150*M), now=1250*M).display_left.warning)

  def test_bad_source_settings_hash_and_resume_fail_closed(self):
    # Each mutation breaks one admission rule. They are applied to the
    # serialized payload, because a NaN confidence cannot be written into
    # canonical JSON at all - which is itself the point: such a value can
    # only ever arrive as a malformed document.
    base = {
      "version": 1,
      "producerSessionId": SESSION,
      "sequence": 1,
      "modelSha256": MODEL_SHA256,
      "settingsFingerprint": FINGERPRINT,
      "observedMonoTime": 1000 * M,
      "observedBootTime": 1000 * M,
      "sourceFrameId": 0,
      "sourceFrameEofBootTime": 900 * M,
      "validUntilBootTime": 900 * M + 500 * M,
      "left": encode_side("warning", 0.96, True, 0, 900 * M, 900 * M, 900 * M + 3000 * M),
      "right": encode_side("unknown", 0.0, False, 0, 0, 0, 0),
    }
    mutators = (
      ('"modelSha256":"' + MODEL_SHA256 + '"', '"modelSha256":"' + "0" * 64 + '"'),
      ('"settingsFingerprint":"' + FINGERPRINT + '"', '"settingsFingerprint":"' + "0" * 64 + '"'),
      ('"validUntilBootTime":1400000000', '"validUntilBootTime":9000000000'),
      ('"sourceObservedMonoTime":900000000', '"sourceObservedMonoTime":500000000'),
      ('"confidence":0.96', '"confidence":NaN'),
    )
    for old, new in mutators:
      with self.subTest(mutate=new):
        raw = json.dumps(base, sort_keys=True, separators=(",", ":")).encode()
        self.assertIn(old.encode(), raw)
        raw = raw.replace(old.encode(), new.encode(), 1)
        self.assertFalse(read(ObservationReader(), (raw, True)).display_left.warning)
    reader = ObservationReader()
    self.assertTrue(read(reader, packet()).display_left.warning)
    self.assertFalse(reader.current_at(now_mono_ns=1200*M, now_boot_ns=10200*M,
                                       settings_fingerprint=FINGERPRINT).display_left.warning)
    # A queued pre-resume packet cannot claim the new BOOT/MONO epoch.
    self.assertFalse(read(reader, packet(sequence=2, frame_id=1, observed=1150*M,
                                         eof=1100*M), now=1200*M, boot_offset=9000*M).display_left.warning)

  def test_nonzero_boot_offset_and_future_frame_bounds(self):
    def shifted():
      # The boot-domain stamps move with the resume; the side's own
      # MONOTONIC stamp stays, so the clock-pair check still matches.
      warning_side = encode_side("warning", 0.96, True, 0, 900*M + 9000*M, 900*M,
                                 900*M + 9000*M + 3000*M)
      clear_side = encode_side("unknown", 0.0, False, 0, 0, 0, 0)
      payload = encode_observation(
        session=SESSION, sequence=1, model_sha256=MODEL_SHA256,
        settings_fingerprint=FINGERPRINT, observed_mono_ns=1000*M, observed_boot_ns=1000*M + 9000*M,
        source_frame_id=0, source_eof_boot_ns=900*M + 9000*M,
        valid_until_boot_ns=900*M + 9000*M + 500*M,
        left=warning_side, right=clear_side)
      return payload

    self.assertTrue(read(ObservationReader(), (dumps(shifted()), True), now=1100*M,
                         boot_offset=9000*M).display_left.warning)
    future = shifted()
    future["sourceFrameEofBootTime"] = 10150*M
    self.assertFalse(read(ObservationReader(), (dumps(future), True), now=1100*M,
                          boot_offset=9000*M).display_left.warning)

  def test_a_malformed_payload_never_becomes_a_warning(self):
    reader = ObservationReader()
    for raw in (b"", b"not json", b"{}", b'{"version": 2}', b"[1, 2, 3]",
                b'{"version": 1, "producerSessionId": "not-hex"}'):
      with self.subTest(raw=raw[:30]):
        self.assertFalse(reader.read(raw, now_mono_ns=1100*M, now_boot_ns=1100*M,
                                     settings_fingerprint=FINGERPRINT).display_left.warning)


if __name__ == "__main__":
  unittest.main()
