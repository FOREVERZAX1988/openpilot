"""soundd unit tests (PC-runnable and device-runnable).

Two PC-only hazards have to be stubbed before `soundd` can be imported on a
dev host, and only there: `libparams_c.so` / `msgq._ipc` / `fcntl` do not exist
outside the device build. The stubs below are installed only when the real
backends are missing and are removed again right after the import, so every
later test module in the same process sees the real modules (a leftover stub
replaces "openpilot.common" with a non-package and breaks them; same hazard
documented in test_carrot_man.py).

Run:
  PYTHONPATH=. python -m unittest openpilot.selfdrive.ui.tests.test_soundd -v
"""
import sys
import types
import unittest
from unittest import mock

import numpy as np


_MISSING = object()
_DEV_HOST_STUBS: dict = {}


def _native_backends_missing() -> bool:
  try:
    import fcntl  # noqa: F401
    import msgq  # noqa: F401
  except (ImportError, OSError):
    return True
  return False


def _install_dev_host_stubs():
  """Install the minimum stubs `soundd` needs; returns a restore callback."""
  import importlib

  from openpilot.common.tests import params_pc_stub

  saved_modules = {}
  saved_attrs = {}

  def stash_module(name, module):
    if name not in saved_modules:
      saved_modules[name] = sys.modules.get(name)
    sys.modules[name] = module

  def set_attr(pkg, name, value):
    key = (pkg.__name__, name)
    if key not in saved_attrs:
      saved_attrs[key] = (pkg, name, getattr(pkg, name, _MISSING))
    setattr(pkg, name, value)

  common_pkg = importlib.import_module("openpilot.common")
  cereal_pkg = importlib.import_module("openpilot.cereal")
  system_pkg = importlib.import_module("openpilot.system")

  # --- openpilot.common.params: shared PC stub (same one other suites use) ---
  params_mod = types.ModuleType("openpilot.common.params")
  params_mod.Params = params_pc_stub.Params
  params_mod.UnknownKeyName = type("UnknownKeyName", (Exception,), {})
  stash_module("openpilot.common.params", params_mod)
  set_attr(common_pkg, "params", params_mod)

  # --- openpilot.common.realtime: Ratekeeper is only used inside the thread ---
  realtime_mod = types.ModuleType("openpilot.common.realtime")

  class _Ratekeeper:
    def __init__(self, rate=100):
      self.rate = rate

    def keep_time(self):
      return 0.0

  realtime_mod.Ratekeeper = _Ratekeeper
  realtime_mod.DT_CTRL = 0.01
  stash_module("openpilot.common.realtime", realtime_mod)
  set_attr(common_pkg, "realtime", realtime_mod)

  # --- openpilot.common.swaglog: record lines so tests can assert on them ---
  log_records: list[tuple[str, str]] = []
  swaglog_mod = types.ModuleType("openpilot.common.swaglog")

  class _RecordingCloudLog:
    def _record(self, level, msg, *args, **kwargs):
      log_records.append((level, str(msg)))

    def debug(self, msg, *args, **kwargs):
      self._record("debug", msg)

    def info(self, msg, *args, **kwargs):
      self._record("info", msg)

    def warning(self, msg, *args, **kwargs):
      self._record("warning", msg)

    def error(self, msg, *args, **kwargs):
      self._record("error", msg)

    def exception(self, msg, *args, **kwargs):
      self._record("exception", msg)

  swaglog_mod.cloudlog = _RecordingCloudLog()
  swaglog_mod.records = log_records
  stash_module("openpilot.common.swaglog", swaglog_mod)
  set_attr(common_pkg, "swaglog", swaglog_mod)

  # --- openpilot.common.hardware: device type only decides volume constants ---
  hardware_mod = types.ModuleType("openpilot.common.hardware")

  class _Hardware:
    @staticmethod
    def get_device_type():
      return "pc"

  hardware_mod.HARDWARE = _Hardware()
  hardware_mod.COMMA_HARDWARE = False
  stash_module("openpilot.common.hardware", hardware_mod)
  set_attr(common_pkg, "hardware", hardware_mod)

  # --- openpilot.system.micd: only its constants are read at import time ---
  micd_mod = types.ModuleType("openpilot.system.micd")
  micd_mod.SAMPLE_RATE = 16000
  micd_mod.FFT_SAMPLES = 1600
  micd_mod.STREAM_RETRY_DELAY = 3
  micd_mod.patch_sounddevice = lambda sd: None
  stash_module("openpilot.system.micd", micd_mod)
  set_attr(system_pkg, "micd", micd_mod)

  # --- openpilot.cereal.messaging: SubMaster/PubMaster need msgq._ipc ---
  messaging_mod = types.ModuleType("openpilot.cereal.messaging")

  class _IpcUnavailable:
    def __init__(self, *args, **kwargs):
      raise RuntimeError("msgq is not built on this host")

  messaging_mod.SubMaster = _IpcUnavailable
  messaging_mod.PubMaster = _IpcUnavailable
  stash_module("openpilot.cereal.messaging", messaging_mod)
  set_attr(cereal_pkg, "messaging", messaging_mod)

  _DEV_HOST_STUBS.update({
    "log_records": log_records,
    "swaglog": swaglog_mod,
    "messaging": messaging_mod,
  })

  def restore():
    for name, module in saved_modules.items():
      if module is None:
        sys.modules.pop(name, None)
      else:
        sys.modules[name] = module
    for pkg, name, previous in saved_attrs.values():
      if previous is _MISSING:
        try:
          delattr(pkg, name)
        except AttributeError:
          pass
      else:
        setattr(pkg, name, previous)

  return restore


if _native_backends_missing():
  _restore_stubs = _install_dev_host_stubs()
  try:
    from openpilot.selfdrive.ui import soundd as _soundd
  finally:
    _restore_stubs()
else:
  from openpilot.selfdrive.ui import soundd as _soundd

Soundd = _soundd.Soundd
VOICE_PASSTHROUGH_PARAM = _soundd.VOICE_PASSTHROUGH_PARAM
VOICE_FUSION_SERVICE = _soundd.VOICE_FUSION_SERVICE
VOICE_PROMPT_ALERT = _soundd.VOICE_PROMPT_ALERT
SELFDRIVE_STATE_TIMEOUT = _soundd.SELFDRIVE_STATE_TIMEOUT
check_selfdrive_timeout_alert = _soundd.check_selfdrive_timeout_alert
soundd_service_list = _soundd.soundd_service_list


class _FakeView:
  """Attribute bag standing in for a capnp struct reader."""

  def __init__(self, **fields):
    self.__dict__.update(fields)


class _FakeSM:
  """The slice of SubMaster soundd reads, without any IPC."""

  def __init__(self, services=(), data=None, updated=None, recv_time=None):
    self.services = list(services)
    self.data = dict(data or {})
    self.updated = dict.fromkeys(self.services, False)
    self.updated.update(updated or {})
    self.recv_time = dict.fromkeys(self.services, 0.0)
    self.recv_time.update(recv_time or {})
    self.alive = dict.fromkeys(self.services, True)

  def __getitem__(self, service):
    return self.data[service]


class _FakeParams:
  """Params stand-in with the two reads soundd uses (no device store writes)."""

  def __init__(self, values=None):
    self.values = dict(values or {})

  def get_bool(self, key, block=False):
    return bool(self.values.get(key, False))

  def get(self, key, block=False, return_default=False):
    if key in self.values:
      return self.values[key]
    return False if return_default else None


def _fusion(text="", seq=0):
  return _FakeView(voiceText=text, voiceSeq=seq)


def _voice_sm(text="", seq=0, updated=True, services=(VOICE_FUSION_SERVICE,)):
  return _FakeSM(
    services=services,
    data={VOICE_FUSION_SERVICE: _fusion(text, seq)},
    updated={VOICE_FUSION_SERVICE: updated},
  )


class TestSounddVoicePassthrough(unittest.TestCase):
  """P3: carrotNaviFusionSP.voiceText/voiceSeq -> soundd alert channel."""

  @classmethod
  def setUpClass(cls):
    cls.soundd = Soundd()

  def setUp(self):
    self.s = self.soundd
    # Fresh gate/state per test; the params backend is a fake so the suite never
    # writes a real device parameter.
    self.params = _FakeParams()
    self.s.params = self.params
    self.s.voice_passthrough_enabled = False
    self.s.voice_seq_prev = 0
    self.s.last_voice_text = ""
    self.s.voice_play_count = 0
    self.s.current_alert = _soundd.AudibleAlert.none
    self.s.current_sound = _soundd.AudibleAlert.none
    self.s.current_sound_frame = 0
    self.s.pending_stop = False

  def _enable(self):
    self.params.values[VOICE_PASSTHROUGH_PARAM] = True
    self.s._refresh_voice_passthrough()
    self.assertTrue(self.s.voice_passthrough_enabled)

  def test_gate_is_off_by_default_and_follows_the_registered_switch(self):
    self.assertEqual(VOICE_PASSTHROUGH_PARAM, "CarrotNavVoicePassthroughEnabled")
    # Unset / absent key reads as off (registered default is "0").
    self.s._refresh_voice_passthrough()
    self.assertFalse(self.s.voice_passthrough_enabled)
    # A params backend that raises for an unregistered key must also read off.
    self.s.params = _FakeParams()
    self.params = self.s.params

    class _MissingKeyParams(_FakeParams):
      def get_bool(self, key, block=False):
        raise type("UnknownKeyName", (Exception,), {})(key)

    self.s.params = _MissingKeyParams()
    self.s._refresh_voice_passthrough()
    self.assertFalse(self.s.voice_passthrough_enabled)

    self.params = _FakeParams({VOICE_PASSTHROUGH_PARAM: True})
    self.s.params = self.params
    self.s._refresh_voice_passthrough()
    self.assertTrue(self.s.voice_passthrough_enabled)

    self.params.values[VOICE_PASSTHROUGH_PARAM] = False
    self.s._refresh_voice_passthrough()
    self.assertFalse(self.s.voice_passthrough_enabled)

  def test_gate_off_ignores_the_fusion_text(self):
    sm = _voice_sm("前方路口右转", 1)
    for _ in range(5):
      self.s.get_carrot_voice(sm)
    self.assertEqual(self.s.voice_play_count, 0)
    self.assertEqual(self.s.voice_seq_prev, 0)
    self.assertEqual(self.s.last_voice_text, "")
    self.assertEqual(self.s.current_alert, _soundd.AudibleAlert.none)

  def test_new_voice_seq_plays_once_and_repeats_are_deduped(self):
    self._enable()
    sm = _voice_sm("前方三百米右转", 1)
    for _ in range(10):  # 10 Hz republish of the same utterance
      self.s.get_carrot_voice(sm)
    self.assertEqual(self.s.voice_play_count, 1)
    self.assertEqual(self.s.voice_seq_prev, 1)
    self.assertEqual(self.s.last_voice_text, "前方三百米右转")
    self.assertEqual(self.s.current_alert, VOICE_PROMPT_ALERT)

  def test_critical_alert_is_not_interrupted_by_voice_prompt(self):
    self._enable()
    critical = next(iter(_soundd.critical_max_sounds))
    self.s.current_alert = critical
    self.s.get_carrot_voice(_voice_sm("前方三百米右转", 1))
    # Critical selfdrive alert keeps the channel; the utterance is recorded so
    # the same sequence can never replay later.
    self.assertEqual(self.s.current_alert, critical)
    self.assertEqual(self.s.voice_play_count, 0)
    self.assertEqual(self.s.voice_seq_prev, 1)
    self.assertEqual(self.s.last_voice_text, "前方三百米右转")

  def test_next_voice_seq_plays_again(self):
    self._enable()
    self.s.get_carrot_voice(_voice_sm("前方三百米右转", 1))
    self.s.get_carrot_voice(_voice_sm("进入环岛", 2))
    self.assertEqual(self.s.voice_play_count, 2)
    self.assertEqual(self.s.voice_seq_prev, 2)
    self.assertEqual(self.s.last_voice_text, "进入环岛")

  def test_same_text_with_a_new_seq_still_plays(self):
    self._enable()
    self.s.get_carrot_voice(_voice_sm("请直行", 3))
    self.s.get_carrot_voice(_voice_sm("请直行", 4))
    self.assertEqual(self.s.voice_play_count, 2)

  def test_empty_text_never_plays_and_keeps_the_sequence_unconsumed(self):
    self._enable()
    for text in ("", "   ", "\n"):
      self.s.get_carrot_voice(_voice_sm(text, 7))
    self.assertEqual(self.s.voice_play_count, 0)
    self.assertEqual(self.s.voice_seq_prev, 0)
    # The same sequence arriving with real text must still play.
    self.s.get_carrot_voice(_voice_sm("靠右行驶", 7))
    self.assertEqual(self.s.voice_play_count, 1)
    self.assertEqual(self.s.voice_seq_prev, 7)

  def test_zero_or_absent_voice_seq_never_plays(self):
    self._enable()
    self.s.get_carrot_voice(_voice_sm("前方路口左转", 0))
    self.s.get_carrot_voice(_voice_sm("前方路口左转", -1))
    self.s.get_carrot_voice(_voice_sm("缺字段"))  # voiceSeq defaults to 0
    no_seq = _FakeSM(services=[VOICE_FUSION_SERVICE],
                     data={VOICE_FUSION_SERVICE: _FakeView(voiceText="没有序号")},
                     updated={VOICE_FUSION_SERVICE: True})
    self.s.get_carrot_voice(no_seq)
    self.assertEqual(self.s.voice_play_count, 0)
    self.assertEqual(self.s.voice_seq_prev, 0)

  def test_message_not_updated_this_tick_is_ignored(self):
    self._enable()
    self.s.get_carrot_voice(_voice_sm("第一条", 1, updated=False))
    self.assertEqual(self.s.voice_play_count, 0)
    self.s.get_carrot_voice(_voice_sm("第一条", 1, updated=True))
    self.assertEqual(self.s.voice_play_count, 1)

  def test_unsubscribed_fusion_service_does_not_raise(self):
    self._enable()
    sm = _FakeSM(services=["carrotManSP"], data={}, updated={})
    self.s.get_carrot_voice(sm)
    self.assertEqual(self.s.voice_play_count, 0)

  def test_publisher_restart_back_to_seq_1_plays_once(self):
    self._enable()
    self.s.get_carrot_voice(_voice_sm("旧会话", 500))
    self.assertEqual(self.s.voice_seq_prev, 500)
    self.s.get_carrot_voice(_voice_sm("新会话第一句", 1))
    self.assertEqual(self.s.voice_play_count, 2)
    self.assertEqual(self.s.voice_seq_prev, 1)
    self.assertEqual(self.s.last_voice_text, "新会话第一句")
    # The restarted publisher repeats seq 1 at 10 Hz: no second play.
    for _ in range(5):
      self.s.get_carrot_voice(_voice_sm("新会话第一句", 1))
    self.assertEqual(self.s.voice_play_count, 2)

  def test_older_sequence_after_a_newer_one_is_ignored(self):
    self._enable()
    self.s.get_carrot_voice(_voice_sm("第三句", 3))
    self.s.get_carrot_voice(_voice_sm("第二句", 2))
    self.assertEqual(self.s.voice_play_count, 1)
    self.assertEqual(self.s.voice_seq_prev, 3)

  def test_prompt_uses_the_existing_one_shot_alert_channel(self):
    # soundd has no TTS engine: the prompt tone must be a registered one-shot
    # asset on the existing AudibleAlert channel, and it must actually render
    # audio through get_sound_data.
    filename, play_count, _volume = _soundd.sound_list[VOICE_PROMPT_ALERT]
    self.assertEqual(filename, "prompt_single_high.wav")
    self.assertEqual(play_count, 1)

    self._enable()
    self.s.current_volume = _soundd.MAX_VOLUME
    self.s.get_carrot_voice(_voice_sm("前方汇入主路", 1))
    self.assertEqual(self.s.current_alert, VOICE_PROMPT_ALERT)

    rendered = np.concatenate([self.s.get_sound_data(1024) for _ in range(50)])
    self.assertGreater(float(np.abs(rendered).max()), 0.0)

  def test_voice_play_is_observable_in_the_log(self):
    self._enable()
    self.s.get_carrot_voice(_voice_sm("走左侧车道", 9))
    records = _DEV_HOST_STUBS.get("log_records")
    if records is not None:  # dev-host stub log; the device writes to swaglog
      self.assertTrue(
        any("carrot navi voice passthrough seq=9 text=走左侧车道" in msg for _lvl, msg in records),
        records[-5:],
      )

  def test_service_list_only_subscribes_to_a_registered_fusion_service(self):
    base = ["selfdriveState", "selfdriveStateSP", "soundPressure", "carrotManSP"]
    registered = types.SimpleNamespace(SERVICE_LIST={VOICE_FUSION_SERVICE: (True, 10., 1)})
    self.assertEqual(soundd_service_list(registered), base + [VOICE_FUSION_SERVICE])

    unregistered = types.SimpleNamespace(SERVICE_LIST={"carrotManSP": (True, 10., 1)})
    self.assertEqual(soundd_service_list(unregistered), base)
    self.assertEqual(soundd_service_list(types.SimpleNamespace()), base)

  def test_fusion_service_is_registered_and_actually_subscribed(self):
    # The service table entry is what makes soundd pick the stream up on the
    # device; without it the runtime service list is the pre-P3 one.
    from openpilot.cereal.services import SERVICE_LIST
    self.assertIn(VOICE_FUSION_SERVICE, SERVICE_LIST)
    self.assertIn(
      VOICE_FUSION_SERVICE,
      soundd_service_list(types.SimpleNamespace(SERVICE_LIST=SERVICE_LIST)),
    )


class TestSounddTimeoutAlert(unittest.TestCase):
  """Regression for the original SubMaster-driven timeout checks, driven by a
  fake state object so they no longer need IPC (or a 5 s sleep)."""

  def _sm(self, enabled=True, mads=False, recv_time=0.0):
    data = {
      "selfdriveState": _FakeView(enabled=enabled),
      "selfdriveStateSP": _FakeView(mads=_FakeView(enabled=mads)),
    }
    return _FakeSM(
      services=("selfdriveState", "selfdriveStateSP"),
      data=data,
      recv_time={"selfdriveState": recv_time},
    )

  def test_check_selfdrive_timeout_alert(self):
    sm = self._sm(enabled=True)
    with mock.patch.object(_soundd.time, "monotonic", return_value=SELFDRIVE_STATE_TIMEOUT):
      self.assertFalse(check_selfdrive_timeout_alert(sm))

    with mock.patch.object(_soundd.time, "monotonic", return_value=SELFDRIVE_STATE_TIMEOUT + 0.1):
      self.assertTrue(check_selfdrive_timeout_alert(sm))

    with mock.patch.object(_soundd.time, "monotonic", return_value=SELFDRIVE_STATE_TIMEOUT + 10):
      self.assertFalse(check_selfdrive_timeout_alert(sm))

  def test_check_selfdrive_timeout_alert_requires_an_engaged_state(self):
    idle = self._sm(enabled=False, mads=False)
    with mock.patch.object(_soundd.time, "monotonic", return_value=SELFDRIVE_STATE_TIMEOUT + 1):
      self.assertFalse(check_selfdrive_timeout_alert(idle))

  def test_check_selfdrive_timeout_alert_mads_lateral_only(self):
    # MADS engaged while selfdriveState.enabled is False is still an engaged
    # state for the timeout alert: fresh stream -> no alert, stale -> alert.
    sm = self._sm(enabled=False, mads=True)
    now = 1000.0
    with mock.patch.object(_soundd.time, "monotonic", return_value=now):
      sm.recv_time["selfdriveState"] = now
      self.assertFalse(check_selfdrive_timeout_alert(sm))

      sm.recv_time["selfdriveState"] = now - (SELFDRIVE_STATE_TIMEOUT + 0.5)
      self.assertTrue(check_selfdrive_timeout_alert(sm))

      # Past the 10 s grace window the alert is dropped again.
      sm.recv_time["selfdriveState"] = now - (SELFDRIVE_STATE_TIMEOUT + 10.5)
      self.assertFalse(check_selfdrive_timeout_alert(sm))


if __name__ == "__main__":
  unittest.main()
