import builtins
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# On non-Linux dev hosts fcntl (used by openpilot.common.gpio) is absent; the
# probe helpers never call it, so provide a harmless stub for import only.
try:
  import fcntl  # noqa: F401
except ImportError:
  import sys
  import types
  sys.modules['fcntl'] = types.ModuleType('fcntl')

from openpilot.common.hardware.comma import hardware

_REAL_OPEN = builtins.open
_REAL_EXISTS = Path.exists
_REAL_IS_DIR = Path.is_dir


def _fake_exists(path, *_args, **_kwargs):
  if "/dev/input/by-path" in str(path):
    return False
  return _REAL_EXISTS(path)


def _fake_is_dir(path, *_args, **_kwargs):
  if str(path).endswith("panel0-backlight"):
    return True
  return _REAL_IS_DIR(path)

KMSG_246 = "\n".join((
  "[    1.111299] msm-dsi-display:[dsi_display_bind] Successfully bind display panel 'dsi_ss_ea8074_fhd_cmd_display'",
  "[    1.111301] msm-dsi-display:[dsi_display_register_te_irq] Unable to register for TE IRQ",
  "[    1.410653] samsung_i2c_touchpanel: probe of 2-0017 failed with error -1",
)) + "\n"

# 246 clone: dsi_ctrl=42 (below _DSI_IRQ_PANEL_MIN=200), no fts_ts IRQ.
INTERRUPTS_246 = " 1069:   20   22    0    0   msm_drm  4 Edge dsi_ctrl\n"


class DisplayProbeTestCase(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmp.cleanup)
    self.backlight = Path(self.tmp.name) / "panel0-backlight"
    self.backlight.mkdir()
    (self.backlight / "max_brightness").write_text("1023\n")
    (self.backlight / "brightness").write_text("818\n")
    (self.backlight / "actual_brightness").write_text("0\n")
    (self.backlight / "bl_power").write_text("0\n")

    self.interrupts = INTERRUPTS_246
    self.kmsg = ""
    self.kmsg_error: Exception | None = None
    self.dmesg = ""
    self.dmesg_error: Exception | None = None

    self.kmsg_patch = mock.patch.object(hardware, "_read_kmsg", side_effect=self._fake_kmsg)
    self.dmesg_patch = mock.patch.object(hardware, "_read_dmesg", side_effect=self._fake_dmesg)
    self.mock_kmsg = self.kmsg_patch.start()
    self.mock_dmesg = self.dmesg_patch.start()
    self.addCleanup(self.kmsg_patch.stop)
    self.addCleanup(self.dmesg_patch.stop)

    self.patchers = (
      mock.patch.object(hardware, "_PANEL_BACKLIGHT", self.backlight),
      mock.patch("builtins.open", side_effect=self._fake_open),
      mock.patch("pathlib.Path.exists", autospec=True, side_effect=_fake_exists),
    )
    for p in self.patchers:
      p.start()
      self.addCleanup(p.stop)
    hardware.invalidate_display_probe_cache()

  def _fake_open(self, file, *args, **kwargs):
    if str(file) == "/proc/interrupts":
      return mock.mock_open(read_data=self.interrupts)(file, *args, **kwargs)
    return _REAL_OPEN(file, *args, **kwargs)

  def _fake_kmsg(self):
    if self.kmsg_error is not None:
      raise self.kmsg_error
    return self.kmsg

  def _fake_dmesg(self):
    if self.dmesg_error is not None:
      raise self.dmesg_error
    return self.dmesg


class TestDisplayProbe(DisplayProbeTestCase):

  def test_246_samsung_cmd_clone_without_te_irq(self):
    """bind + TE IRQ failure + low dsi_ctrl count + no touch -> native UI."""
    self.kmsg = KMSG_246
    self.assertTrue(hardware._panel_te_irq_unavailable())
    self.assertTrue(hardware._samsung_clone_panel_bound())
    # Low IRQ count alone is unusable once TE IRQ registration failed.
    self.assertIsNone(hardware._panel_pipeline_active())
    self.assertTrue(hardware.probe_builtin_display())
    self.mock_kmsg.assert_called()
    self.mock_dmesg.assert_not_called()

  def test_246_dmesg_fallback_when_kmsg_unreadable(self):
    """Fallback to dmesg when /dev/kmsg cannot be read (e.g. permission denied)."""
    self.kmsg_error = OSError("Permission denied")
    self.dmesg = KMSG_246
    self.assertTrue(hardware.probe_builtin_display())
    self.mock_dmesg.assert_called()

  def test_true_headless_c3_low_irq_no_te_failure_no_bind(self):
    """Physically removed panel: low dsi_ctrl count, no TE failure, no bind -> headless."""
    self.interrupts = " 1069:    6    7    0    0   msm_drm  4 Edge dsi_ctrl\n"
    self.kmsg = "[    1.000000] msm-dsi-display: display panel not bound\n"
    self.assertFalse(hardware._panel_te_irq_unavailable())
    self.assertFalse(hardware._samsung_clone_panel_bound())
    self.assertFalse(hardware._panel_pipeline_active())
    self.assertFalse(hardware.probe_builtin_display())

  def test_bind_alone_does_not_override_headless_dsi_check(self):
    """Historical baseline: bind logs exist even with the panel flex detached."""
    self.interrupts = " 1069:    6    7    0    0   msm_drm  4 Edge dsi_ctrl\n"
    self.kmsg = (
      "[    1.111299] msm-dsi-display:[dsi_display_bind] Successfully bind display panel 'dsi_ss_ea8074_fhd_cmd_display'\n"
    )
    self.assertTrue(hardware._samsung_clone_panel_bound())
    self.assertFalse(hardware._panel_te_irq_unavailable())
    self.assertFalse(hardware.probe_builtin_display())

  def test_te_irq_failure_alone_fails_safe(self):
    """TE IRQ failure without the Samsung bind marker still must not lock headless."""
    self.kmsg = "[    1.111301] msm-dsi-display: Unable to register for TE IRQ\n"
    self.assertTrue(hardware._panel_te_irq_unavailable())
    self.assertFalse(hardware._samsung_clone_panel_bound())
    self.assertTrue(hardware.probe_builtin_display())

  def test_normal_c3_panel_high_dsi_irq(self):
    """Original DSI IRQ >= 200 criterion unchanged."""
    self.interrupts = " 1069:  120  130    0    0   msm_drm  4 Edge dsi_ctrl\n"
    self.kmsg = "[    1.000000] msm-dsi-display: normal panel bound\n"
    self.assertTrue(hardware._panel_pipeline_active())
    self.assertTrue(hardware.probe_builtin_display())

  def test_unreadable_kernel_log_does_not_break_has_panel(self):
    """Unreadable logs must never cause a has-panel device to be judged headless."""
    self.kmsg_error = OSError("No such file or directory")
    self.dmesg_error = subprocess.TimeoutExpired(["dmesg"], 2)
    self.interrupts = " 1069:  120  130    0    0   msm_drm  4 Edge dsi_ctrl\n"
    self.assertEqual(hardware._kernel_log(), "")
    self.assertFalse(hardware._panel_te_irq_unavailable())
    self.assertFalse(hardware._samsung_clone_panel_bound())
    self.assertTrue(hardware.probe_builtin_display())

  def test_unreadable_kernel_log_degrades_gracefully(self):
    """Unreadable logs silently fall back to the original DSI IRQ check."""
    self.kmsg_error = OSError("Permission denied")
    self.dmesg_error = FileNotFoundError("dmesg")
    self.assertFalse(hardware._panel_te_irq_unavailable())
    self.assertFalse(hardware._samsung_clone_panel_bound())
    self.assertFalse(hardware.probe_builtin_display())

  def test_backlight_necessary_condition_unchanged(self):
    (self.backlight / "max_brightness").write_text("0\n")
    self.kmsg = KMSG_246
    self.assertFalse(hardware.probe_builtin_display())


class TestKernelLogReaders(unittest.TestCase):

  def test_read_kmsg_is_readonly_nonblocking(self):
    records = [b"[1.0] first\n", b"[1.1] Unable to register for TE IRQ\n"]
    fd = 4321
    with mock.patch.object(hardware.os, "open", return_value=fd) as m_open, \
         mock.patch.object(hardware.os, "read", side_effect=records + [BlockingIOError()]) as m_read, \
         mock.patch.object(hardware.os, "close") as m_close:
      text = hardware._read_kmsg()
    m_open.assert_called_once_with("/dev/kmsg", os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    self.assertNotIn("O_WRONLY", str(m_open.call_args))
    self.assertGreaterEqual(m_read.call_count, 3)
    m_close.assert_called_once_with(fd)
    self.assertIn("Unable to register for TE IRQ", text)

  def test_read_kmsg_handles_oserror(self):
    with mock.patch.object(hardware.os, "open", side_effect=OSError("denied")):
      self.assertEqual(hardware._read_kmsg(), "")

  def test_read_dmesg_uses_short_timeout(self):
    completed = subprocess.CompletedProcess(["dmesg"], 0, stdout=KMSG_246, stderr="")
    with mock.patch.object(hardware.subprocess, "run", return_value=completed) as m_run:
      self.assertEqual(hardware._read_dmesg(), KMSG_246)
    args, kwargs = m_run.call_args
    self.assertEqual(args[0], ["dmesg"])
    self.assertLessEqual(kwargs["timeout"], 2)

  def test_read_dmesg_swallows_timeout(self):
    with mock.patch.object(hardware.subprocess, "run", side_effect=subprocess.TimeoutExpired(["dmesg"], 2)):
      self.assertEqual(hardware._read_dmesg(), "")


class TestInitializeHardwareBlankGuard(DisplayProbeTestCase):

  def _run_headless_branch(self):
    hw = hardware.HardwareComma()
    with mock.patch.object(hw, "has_builtin_display", return_value=False), \
         mock.patch.object(hw, "get_device_type", return_value="tici"), \
         mock.patch.object(hardware.HardwareComma, "amplifier", None), \
         mock.patch.object(hardware, "gpio_init"), \
         mock.patch.object(hardware, "gpio_set"), \
         mock.patch.object(hardware, "affine_irq"), \
         mock.patch.object(hardware, "sudo_write") as m_write, \
         mock.patch.object(hardware.subprocess, "run"), \
         mock.patch.object(hardware.subprocess, "check_output", return_value=""), \
         mock.patch.object(hardware.subprocess, "call"), \
         mock.patch("pathlib.Path.is_dir", autospec=True, side_effect=_fake_is_dir):
      hw.initialize_hardware()
    return m_write

  def test_samsung_cmd_clone_never_blanked_in_headless_branch(self):
    self.kmsg = KMSG_246
    m_write = self._run_headless_branch()
    for call in m_write.call_args_list:
      self.assertNotIn("bl_power", call.args[-1])
      self.assertNotIn("brightness", call.args[-1])

  def test_true_headless_c3_still_blanked_via_brightness_only(self):
    self.kmsg = "[    1.000000] msm-dsi-display: display panel not bound\n"
    m_write = self._run_headless_branch()
    blank_calls = [c for c in m_write.call_args_list if c.args and "panel0-backlight" in str(c.args[-1])]
    self.assertEqual(len(blank_calls), 1)
    self.assertEqual(blank_calls[0].args[0], "0")
    for call in m_write.call_args_list:
      self.assertNotIn("bl_power", call.args[-1])


if __name__ == "__main__":
  unittest.main()
