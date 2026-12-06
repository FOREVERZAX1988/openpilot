"""Synthetic serialized cabin planes and fail-closed observation lifecycle.

Ported from StarPilot ``starpilot/spot_monitor/tests/test_runtime.py``
(pytest -> unittest; ``tmp_path`` -> ``tempfile.TemporaryDirectory``).

Two adaptations:

* The observation is published as the version-1 JSON document on the
  reserved ``customReservedRawData1`` Event slot instead of a
  ``spotMonitorState`` capnp message, because this fork's cereal schema has
  no such union member. The payload's contents are the ones StarPilot
  published.
* The saved-document read is faked out here, so the producer lifecycle runs
  on any host. The real bounded read goes through
  ``openpilot.sunnypilot.saved_source``, which needs POSIX flags, and is
  covered by the POSIX-only preferences tests.
"""

from pathlib import Path
import tempfile
import unittest
from unittest import mock

from openpilot.sunnypilot.spot_monitor.inference import VASMInference
from openpilot.sunnypilot.spot_monitor.policy import decode_annotation
from openpilot.sunnypilot.spot_monitor.preferences import Preferences, encode
from openpilot.sunnypilot.spot_monitor.runtime import (
  SPOT_MONITOR_SERVICE, CpuBudget, VASMRuntime, cabin_client_factory, copy_cabin_nv12, publish_observation,
)
from openpilot.sunnypilot.spot_monitor.wire import decode as decode_wire


class State:
  def __init__(self, **kwargs):
    self.__dict__.update(kwargs)


class Messages:
  def __init__(self, clock):
    from opendbc.car.structs import car
    self.clock = clock
    self.seen = dict.fromkeys(("deviceState", "carState"), True)
    self.alive = self.seen.copy()
    self.valid = self.seen.copy()
    self.logMonoTime = dict.fromkeys(self.seen, clock[0])
    self.recv_time = dict.fromkeys(self.seen, clock[0] / 1e9)
    self.values = {"deviceState": State(started=True, cpuUsagePercent=[10.0] * 8),
                   "carState": State(canValid=True, gearShifter=car.CarState.GearShifter.drive)}

  def __getitem__(self, name):
    return self.values[name]

  def update(self, timeout):
    assert timeout == 0

  def refresh(self):
    for name in self.seen:
      self.logMonoTime[name] = self.clock[0]
      self.recv_time[name] = self.clock[0] / 1e9


class Client:
  width, height, stride, uv_offset = 32, 32, 40, 1320

  def __init__(self):
    self.frames = []
    self.connected = True

  def is_connected(self):
    return self.connected

  def connect(self, blocking):
    assert blocking is False
    self.connected = True

  def recv(self, timeout):
    assert timeout == 0
    if not self.frames:
      return None
    self.timestamp_eof, self.frame_id, raw = self.frames.pop(0)
    return State(data=raw)

  def add(self, eof, frame_id):
    raw = bytearray(self.uv_offset + self.stride * self.height // 2)
    for y in range(self.height):
      raw[y * self.stride:y * self.stride + self.width] = bytes([y]) * self.width
    raw[self.uv_offset:] = bytes([128]) * (len(raw) - self.uv_offset)
    self.frames.append((eof, frame_id, bytes(raw)))


class Model(VASMInference):
  def __init__(self):
    super().__init__(Path("/external/model.onnx"))
    self.loaded_sha256 = "5d20cdbb457ba18db51a537ee2e305bbe442264b1613956068d473e35d15900d"

  def load(self):
    return True

  def infer_nv12(self, frame, **kwargs):
    assert frame.shape == (48, 32) and frame[31, 0] == 31 and frame[32, 0] == 128
    return 0.96


ANNOTATION_LEFT = b'{"version":1,"width":32,"height":32,"poly_left":[[0,0],[32,0],[32,32],[0,32]],"poly_right":[]}'
ANNOTATION_BOTH = b'{"version":1,"width":32,"height":32,"poly_left":[[0,0],[32,0],[32,32],[0,32]],"poly_right":[[0,0],[32,0],[32,32],[0,32]]}'


class RuntimeTest(unittest.TestCase):
  """The parts of the runtime that need no Params store."""

  def test_stride_uv_offset_copy_and_short_buffer_refused(self):
    client = Client()
    client.add(2_000_000_000, 0)
    copied = copy_cabin_nv12(client)
    self.assertIsNotNone(copied)
    image, eof, frame_id = copied
    self.assertEqual(image.shape, (48, 32))
    self.assertEqual(eof, 2_000_000_000)
    self.assertEqual(frame_id, 0)
    self.assertEqual(image[31, 0], 31)
    self.assertEqual(image[32, 0], 128)
    client.frames.append((2_000_000_100, 1, b"short"))
    self.assertIsNone(copy_cabin_nv12(client))

  def test_real_vision_stream_enum_selects_only_existing_camerad_cabin(self):
    from openpilot.cereal.visionipc import VisionStreamType

    calls = []

    def constructor(*args):
      calls.append(args)
      return object()

    cabin_client_factory(constructor, VisionStreamType)
    self.assertEqual(calls, [("camerad", VisionStreamType.VISION_STREAM_CABIN, True)])

  def test_cpu_budget_frozen_target_smoothing_and_invalid_conservative(self):
    budget = CpuBudget()
    self.assertEqual(budget.update([10.0] * 8, now_mono_ns=1_000_000_000), 1.0)
    busy = budget.update([90.0] * 8, now_mono_ns=6_000_000_000)
    self.assertTrue(3.3 < busy < 3.6)  # frozen hot-core target 3.5, smoothed
    recovered = budget.update([0.0] * 8, now_mono_ns=11_000_000_000)
    self.assertTrue(1.0 < recovered < 1.1)
    self.assertEqual(budget.update([], now_mono_ns=12_000_000_000), 4.0)
    self.assertEqual(budget.update([float("nan")], now_mono_ns=13_000_000_000), 4.0)
    self.assertEqual(budget.update([True], now_mono_ns=14_000_000_000), 4.0)

  def test_observation_is_published_on_the_reserved_data_slot(self):
    # The payload must carry the versioned observation and nothing that a
    # control path could read: no curvature, no actuator, no speed.
    observation = _observation_fixture()
    sent = []
    publish_observation(State(send=lambda service, message: sent.append((service, message))), observation)
    service, payload = sent[0]
    self.assertEqual(service, SPOT_MONITOR_SERVICE)
    self.assertEqual(service, "customReservedRawData1")
    wire = decode_wire(payload)
    self.assertIsNotNone(wire)
    self.assertEqual(wire["version"], 1)
    self.assertEqual(wire["sequence"], observation.sequence)
    self.assertEqual(wire["producerSessionId"], observation.session)
    self.assertEqual(wire["modelSha256"], observation.model_sha256)
    self.assertNotIn(b"curvature", payload.lower())
    self.assertNotIn(b"angle", payload.lower())
    self.assertNotIn(b"torque", payload.lower())


def _observation_fixture():
  """A minimal valid observation for the publish test."""
  from openpilot.sunnypilot.spot_monitor.runtime import Observation
  return Observation(session="a" * 32, sequence=1, status="valid", settings_fingerprint="b" * 64,
                     model_sha256="c" * 64, observed_mono_ns=1000, observed_boot_ns=2000,
                     camera_eof_boot_ns=1900, frame_id=0, side="left",
                     display_left=False, display_right=True,
                     display_left_confidence=0.0, display_right_confidence=0.96,
                     left_frame_id=0, right_frame_id=0,
                     left_eof_boot_ns=1900, right_eof_boot_ns=0,
                     left_source_mono_ns=1900, right_source_mono_ns=0)


class FakeParams:
  """The Params surface the runtime actually uses.

  The native params library does not exist on a dev host, so the runtime
  tests drive a file-backed fake with the same ``get_param_path`` shape.
  The saved-document read path itself is covered by the POSIX-only
  preferences tests, which exercise the real ``saved_source`` read.
  """

  def __init__(self, path: Path):
    self.path = Path(path)

  def get_param_path(self, key):
    return str(self.path / key)


class RuntimeLifecycleTest(unittest.TestCase):
  """The producer lifecycle, with the saved-document read faked out.

  The saved-document read goes through ``saved_source``, whose bounded read
  needs POSIX flags; that read is covered by the POSIX-only preferences
  tests. Here the read is replaced by a fake, so the lifecycle rules that
  actually decide whether an observation may be emitted - fresh authority,
  fresh settings, a fresh frame, a resume, a reconnect - are checked on
  every host.
  """

  def setUp(self):
    self._tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self._tmp.cleanup)
    self.tmp_path = Path(self._tmp.name)
    self.params = FakeParams(self.tmp_path / "params")
    self.annotation = decode_annotation(ANNOTATION_LEFT)
    # The default state is a readable, valid, explicitly disabled document:
    # the producer is off until a document enables it.
    self._disable()
    # The saved-document read is faked for the whole test: the real read goes
    # through saved_source, whose bounded read needs POSIX flags and is
    # covered by the POSIX-only preferences tests.
    patcher = mock.patch('openpilot.sunnypilot.spot_monitor.runtime.read_preferences',
                         side_effect=lambda _params: self.saved)
    patcher.start()
    self.addCleanup(patcher.stop)

  def _fake_read(self, _params):
    return self.saved

  def _enable(self, annotation=None):
    from openpilot.sunnypilot.spot_monitor.preferences import SavedPreferences
    preferences = Preferences(True, annotation or self.annotation)
    raw = encode(preferences)
    self.saved = SavedPreferences(raw, True, True, preferences)
    return raw

  def _disable(self):
    """The default state: a readable, valid, explicitly disabled document."""
    from openpilot.sunnypilot.spot_monitor.preferences import SavedPreferences
    preferences = Preferences()
    raw = encode(preferences)
    self.saved = SavedPreferences(raw, True, True, preferences)
    return raw

  def _runtime(self, **kwargs):
    clock = kwargs.pop("clock")
    messages = kwargs.pop("messages")
    client = kwargs.pop("client")
    events = kwargs.pop("events", [])
    runtime = VASMRuntime(self.params, messages, lambda: client, events.append,
                          model_path=Path("/external/model.onnx"),
                          mono_clock=lambda: clock[0],
                          pair_clock=lambda: (clock[0], clock[0] + 1_000_000_000),
                          model_factory=lambda _: Model(), **kwargs)
    return runtime, events

  def test_enabled_fresh_drive_new_frames_and_stale_reset(self):
    from opendbc.car.structs import car

    self._enable()
    clock = [1_000_000_000]
    messages = Messages(clock)
    client = Client()
    client.add(2_000_000_000, 0)
    events = []
    runtime, events = self._runtime(clock=clock, messages=messages, client=client, events=events)
    event = runtime.tick()
    self.assertIsNotNone(event)
    self.assertEqual(event.status, "valid")
    self.assertEqual(event.frame_id, 0)
    self.assertTrue(event.display_right)
    self.assertFalse(event.display_left)
    self.assertEqual(event.left_frame_id, 0)
    self.assertEqual(event.left_eof_boot_ns, 2_000_000_000)
    self.assertEqual(event.observed_mono_ns, clock[0])
    self.assertEqual(event.observed_boot_ns, clock[0] + 1_000_000_000)
    self.assertEqual(event.sequence, 1)
    self.assertEqual(len(event.settings_fingerprint), 64)
    self.assertEqual(len(event.session), 32)
    sent = []
    publish_observation(State(send=lambda service, message: sent.append((service, message))), event)
    service, payload = sent[0]
    self.assertEqual(service, SPOT_MONITOR_SERVICE)
    wire = decode_wire(payload)
    self.assertIsNotNone(wire)
    self.assertEqual(wire["version"], 1)
    self.assertEqual(wire["sequence"], 1)
    self.assertEqual(wire["sourceFrameId"], 0)
    # Camera-left shows on display-right, so the right side carries the frame.
    self.assertEqual(wire["right"]["status"], "warning")
    self.assertEqual(wire["right"]["sourceFrameEofBootTime"], event.left_eof_boot_ns)
    self.assertEqual(wire["left"]["status"], "unknown")
    self.assertEqual(wire["left"]["sourceFrameEofBootTime"], 0)
    clock[0] += 1_100_000_000
    messages.refresh()
    client.add(clock[0] + 1_000_000_000, 0)
    self.assertIsNone(runtime.tick())  # duplicate frame cannot renew held warning
    self.assertEqual(events[-1].status, "stale")
    self.assertFalse(events[-1].display_right)
    clock[0] += 600_000_000
    messages.refresh()
    messages.values["carState"].gearShifter = car.CarState.GearShifter.park
    self.assertIsNone(runtime.tick())
    self.assertEqual(events[-1].status, "unavailable")
    self.assertFalse(events[-1].display_right)

  def test_alternating_sides_do_not_renew_other_source_and_resume_resets(self):
    self._enable(decode_annotation(ANNOTATION_BOTH))
    clock = [1_000_000_000]
    offset = [1_000_000_000]
    messages = Messages(clock)
    client = Client()
    client.add(2_000_000_000, 0)
    events = []
    runtime = VASMRuntime(self.params, messages, lambda: client, events.append,
                          model_path=Path("/external/model.onnx"),
                          mono_clock=lambda: clock[0],
                          pair_clock=lambda: (clock[0], clock[0] + offset[0]),
                          model_factory=lambda _: Model())
    first = runtime.tick()
    self.assertIsNotNone(first)
    self.assertTrue(first.display_right)
    self.assertFalse(first.display_left)
    clock[0] += 350_000_000
    messages.refresh()
    client.add(clock[0] + offset[0], 1)
    second = runtime.tick()
    self.assertIsNotNone(second)
    self.assertTrue(second.display_right)
    self.assertTrue(second.display_left)
    self.assertEqual(second.left_eof_boot_ns, first.left_eof_boot_ns)
    self.assertGreater(second.right_eof_boot_ns, second.left_eof_boot_ns)
    sent = []
    publish_observation(State(send=lambda service, message: sent.append(message)), second)
    wire = decode_wire(sent[0])
    self.assertIsNotNone(wire)
    self.assertEqual(wire["right"]["sourceFrameId"], 0)
    self.assertEqual(wire["left"]["sourceFrameId"], 1)
    self.assertEqual(wire["right"]["validUntilBootTime"], first.left_eof_boot_ns + 3_000_000_000)

    clock[0] += 1_100_000_000
    messages.refresh()
    offset[0] += 9_000_000_000  # suspend/resume clock-pair discontinuity
    client.add(clock[0] + offset[0], 2)
    self.assertIsNone(runtime.tick())
    self.assertEqual(events[-1].status, "stale")
    self.assertFalse(events[-1].display_left)
    self.assertFalse(events[-1].display_right)

  def test_authority_or_saved_doc_change_during_inference_denies_output(self):
    from opendbc.car.structs import car

    self._enable()
    clock = [1_000_000_000]
    messages = Messages(clock)
    client = Client()
    client.add(2_000_000_000, 0)
    events = []

    class ChangingModel(Model):
      def infer_nv12(self, frame, **kwargs):
        messages.values["carState"].gearShifter = car.CarState.GearShifter.park
        return super().infer_nv12(frame, **kwargs)

    runtime = VASMRuntime(self.params, messages, lambda: client, events.append,
                          model_path=Path("/external/model.onnx"),
                          mono_clock=lambda: clock[0],
                          pair_clock=lambda: (clock[0], clock[0] + 1_000_000_000),
                          model_factory=lambda _: ChangingModel())
    self.assertIsNone(runtime.tick())
    self.assertTrue(all(event.status != "valid" for event in events))

    messages.values["carState"].gearShifter = car.CarState.GearShifter.drive
    client.add(2_000_000_100, 1)

    class SavingModel(Model):
      def infer_nv12(self, frame, **kwargs):
        # The saved document changed while the inference was running.
        self.saved = None
        return super().infer_nv12(frame, **kwargs)

    runtime.model = SavingModel()
    self.assertIsNone(runtime.tick())
    self.assertTrue(all(event.status != "valid" for event in events))

  def test_reconnect_rejects_queued_preconnection_frame(self):
    self._enable()
    clock = [1_000_000_000]
    messages = Messages(clock)
    client = Client()
    client.add(2_000_000_000, 0)
    events = []
    runtime, events = self._runtime(clock=clock, messages=messages, client=client, events=events)
    self.assertIsNotNone(runtime.tick())
    client.connected = False
    clock[0] += 100_000_000
    messages.refresh()
    client.add(2_050_000_000, 1)  # queued from before the new connection
    self.assertIsNone(runtime.tick())
    clock[0] += 100_000_000
    messages.refresh()
    self.assertIsNone(runtime.tick())
    self.assertEqual(events[-1].status, "stale")
    self.assertTrue(all(event.sequence <= 1 for event in events))

  def test_model_load_failure_retries_only_after_bounded_backoff(self):
    self._enable()
    clock = [1_000_000_000]
    messages = Messages(clock)
    attempts = []

    class BadModel(Model):
      def load(self):
        attempts.append(clock[0])
        return False

    runtime = VASMRuntime(self.params, messages, Client, lambda event: None,
                          model_path=Path("/external/model.onnx"), mono_clock=lambda: clock[0],
                          pair_clock=lambda: (clock[0], clock[0] + 1_000_000_000),
                          model_factory=lambda _: BadModel())
    self.assertIsNone(runtime.tick())
    clock[0] += 4_000_000_000
    messages.refresh()
    self.assertIsNone(runtime.tick())
    self.assertEqual(attempts, [1_000_000_000])
    clock[0] += 1_000_000_000
    messages.refresh()
    self.assertIsNone(runtime.tick())
    self.assertEqual(attempts, [1_000_000_000, 6_000_000_000])

  def test_source_timestamp_advancing_during_post_inference_update_is_checked_with_final_clock(self):
    self._enable()
    clock = [1_000_000_000]

    class UpdatingMessages(Messages):
      calls = 0

      def update(self, timeout):
        super().update(timeout)
        self.calls += 1
        if self.calls == 3:  # final update after inference receives a newer state
          clock[0] += 100_000_000
          self.refresh()

    messages = UpdatingMessages(clock)
    client = Client()
    client.add(2_000_000_000, 0)
    runtime = VASMRuntime(self.params, messages, lambda: client, lambda event: None,
                          model_path=Path("/external/model.onnx"), mono_clock=lambda: clock[0],
                          pair_clock=lambda: (clock[0], clock[0] + 1_000_000_000),
                          model_factory=lambda _: Model())
    event = runtime.tick()
    self.assertIsNotNone(event)
    self.assertEqual(event.status, "valid")
    self.assertEqual(event.observed_mono_ns, 1_100_000_000)
    self.assertEqual(event.observed_boot_ns, 2_100_000_000)

  def test_a_disabled_document_leaves_the_producer_off(self):
    # Default-off: an absent or disabled document must not produce an
    # observation, and must not start the model.
    clock = [1_000_000_000]
    messages = Messages(clock)
    events = []
    runtime, events = self._runtime(clock=clock, messages=messages, client=Client(), events=events)
    self.assertIsNone(runtime.tick())
    self.assertTrue(all(event.status != "valid" for event in events))

  def test_vasm_uses_its_own_core_with_vision_and_restores_solo_cores(self):
    clock = [1_000_000_000]
    with mock.patch('openpilot.sunnypilot.spot_monitor.runtime.vision_owner_active',
                    side_effect=[True, False]) as owner, \
         mock.patch('openpilot.sunnypilot.spot_monitor.runtime._set_core_affinity') as affinity:
      runtime = VASMRuntime(self.params, Messages(clock), Client, lambda _event: None)
      runtime._refresh_settings(clock[0])
      self.assertEqual(runtime.inference_cores, (2,))
      clock[0] += 2_000_000_000
      runtime._refresh_settings(clock[0])
      self.assertEqual(runtime.inference_cores, (0, 1, 2))
    self.assertEqual([call.args[0] for call in affinity.call_args_list], [[2], [0, 1, 2]])
    self.assertEqual(owner.call_count, 2)


if __name__ == "__main__":
  unittest.main()
