#!/usr/bin/env python3
import json
import re
import subprocess
import sys
import threading
import time

import raylib_nb as rl

from openpilot.common.hardware import HARDWARE, COMMA_HARDWARE
from openpilot.common.realtime import config_realtime_process, set_core_affinity
from openpilot.common.swaglog import cloudlog
from openpilot.system.ui.lib import carrot_texts as txt
from openpilot.system.ui.lib import carrot_ui_kit as ui
from openpilot.system.ui.lib.application import gui_app, FontWeight, TextAlignment, TextAlignmentVertical
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.mici_setup import NetworkSetupPage, NetworkConnectivityMonitor
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import gui_label
from openpilot.system.ui.widgets.nav_widget import NavWidget
from openpilot.system.ui.widgets.scroller import Scroller
from openpilot.selfdrive.ui.mici.widgets.button import GreyBigButton, BigPillButton

# Update stages reported by the updater subprocess ("key:percentage" lines)
STAGE_DOWNLOAD = 0
STAGE_VERIFY = 1
STAGE_WRITE = 2
STAGE_FINISH = 3

_STAGE_KEYWORDS = (
  (STAGE_DOWNLOAD, ("download", "fetch")),
  (STAGE_VERIFY, ("verif", "check", "valid", "hash", "sha", "sign")),
  (STAGE_WRITE, ("writ", "flash", "swap", "instal", "extract", "copy", "deploy")),
  (STAGE_FINISH, ("done", "complete", "finish", "reboot")),
)
# overall progress (0..100) covered by each stage
_STAGE_SPANS = ((0.0, 70.0), (70.0, 80.0), (80.0, 98.0), (98.0, 100.0))


def _phase_from_key(key: str) -> int:
  """Map an updater output key to one of the 4 progress stages (-1 if unknown)."""
  k = (key or "").strip().lower()
  if not k:
    return -1
  for stage, words in _STAGE_KEYWORDS:
    if any(w in k for w in words):
      return stage
  return -1


def _overall_progress(stage: int, pct: float) -> float:
  """Normalize a per-stage percentage into overall 0..100 progress."""
  if stage < 0 or stage >= len(_STAGE_SPANS):
    return 0.0
  lo, hi = _STAGE_SPANS[stage]
  p = max(0.0, min(100.0, float(pct)))
  return lo + (hi - lo) * p / 100.0


_VERSION_RE = re.compile(r"\d+\.\d+\.\d+")


def _find_version(value) -> str | None:
  """Best-effort pull of an X.Y.Z version out of a manifest structure."""
  if isinstance(value, str):
    m = _VERSION_RE.search(value)
    return m.group(0) if m else None
  if isinstance(value, dict):
    for key in ("version", "agnos", "target", "target_version", "os_version", "agnos_version"):
      if key in value:
        found = _find_version(value[key])
        if found:
          return found
    for k, v in value.items():
      kl = str(k).lower()
      if any(tok in kl for tok in ("version", "agnos", "target")):
        found = _find_version(v)
        if found:
          return found
    return None
  if isinstance(value, (list, tuple)):
    for item in value:
      found = _find_version(item)
      if found:
        return found
  return None


def parse_target_version(manifest_path: str) -> str | None:
  """Target AGNOS version advertised by the update manifest, or None if unknown."""
  try:
    if not manifest_path:
      return None
    with open(manifest_path, "r", encoding="utf-8", errors="ignore") as f:
      raw = f.read()
    try:
      data = json.loads(raw)
    except Exception:
      data = None
    if data is not None:
      found = _find_version(data)
      if found:
        return found
    m = _VERSION_RE.search(raw)
    return m.group(0) if m else None
  except Exception:
    return None


class UpdaterNetworkSetupPage(NetworkSetupPage):
  def __init__(self, network_monitor, continue_callback):
    super().__init__(network_monitor, continue_callback, back_callback=None)
    self._continue_button.set_text(tr("download\n& install"))
    self._continue_button.set_green(False)


class ProgressPage(NavWidget):
  def __init__(self):
    super().__init__()
    self._stage = -1
    self._progress_text = ""
    self._stage_pct = 0
    self._target = 0.0
    self._shown = 0.0
    self._started_at: float | None = None
    self._elapsed = 0.0
    self._done = False
    self._done_at: float | None = None
    self._reboot_fired = False
    self._stage_labels = {
      STAGE_DOWNLOAD: tr("Downloading"),
      STAGE_VERIFY: tr("Verifying"),
      STAGE_WRITE: tr("Writing"),
      STAGE_FINISH: tr("Finishing"),
    }

  def _back_enabled(self) -> bool:
    return False

  def show_event(self):
    super().show_event()
    self._nav_bar._alpha = 0.0  # not dismissable
    self.reset()

  def reset(self):
    self._stage = -1
    self._progress_text = ""
    self._stage_pct = 0
    self._target = 0.0
    self._shown = 0.0
    self._started_at = time.monotonic()
    self._elapsed = 0.0
    self._done = False
    self._done_at = None
    self._reboot_fired = False

  def set_progress(self, text: str, value: int, stage: int = -1, target: float = 0.0):
    self._progress_text = text
    self._stage_pct = value
    self._stage = stage
    self._target = target

  def set_done(self):
    if not self._done:
      self._done = True
      self._done_at = time.monotonic()
      self._shown = 100.0

  def _elapsed_text(self) -> str:
    total = int(self._elapsed)
    return f"{total // 60:02d}:{total % 60:02d}"

  def _stage_label(self) -> str:
    if self._stage >= 0:
      return self._stage_labels.get(self._stage, tr("downloading"))
    if self._progress_text:
      return tr(self._progress_text)
    return tr("downloading")

  def _update_state(self):
    super()._update_state()
    if self._done:
      # Hold the success screen briefly, then reboot once
      if self._done_at is not None and not self._reboot_fired and (time.monotonic() - self._done_at) >= 1.5:
        self._reboot_fired = True
        try:
          HARDWARE.reboot()
        except Exception:
          pass
      return
    self._shown += (self._target - self._shown) * 0.15
    if abs(self._target - self._shown) < 0.05:
      self._shown = self._target
    if self._started_at is not None:
      self._elapsed = max(0.0, time.monotonic() - self._started_at)

  def _render_done(self, rect: rl.Rectangle):
    cx = rect.x + rect.width / 2
    cy = rect.y + 84
    rl.draw_circle_v(rl.Vector2(cx, cy), 44, rl.Color(52, 211, 153, 46))
    rl.draw_circle_lines(int(cx), int(cy), 43, ui.with_alpha(ui.SUCCESS, 150))
    ui.draw_check(cx, cy, 44, ui.SUCCESS)
    gui_label(rl.Rectangle(rect.x + 16, rect.y + 138, rect.width - 32, 42), tr("update complete"), ui.M_TITLE,
              ui.TEXT, FontWeight.BOLD, TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)
    gui_label(rl.Rectangle(rect.x + 16, rect.y + 186, rect.width - 32, 28), tr("rebooting soon..."), ui.M_SMALL,
              ui.TEXT_DIM, FontWeight.NORMAL, TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)

  def _render(self, rect: rl.Rectangle):
    ui.draw_background(rect, compact=True)
    if self._done:
      self._render_done(rect)
      return

    x = rect.x + 16
    w = rect.width - 32

    # Short stage label (left) + big percent (right)
    gui_label(rl.Rectangle(x, rect.y + 16, 200, 46), self._stage_label(), ui.M_TITLE, ui.TEXT, FontWeight.BOLD,
              TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)
    gui_label(rl.Rectangle(rect.x + 200, rect.y + 6, rect.width - 216, 100), f"{int(round(self._shown))}%", 84,
              ui.ACCENT, FontWeight.BOLD, TextAlignment.RIGHT, TextAlignmentVertical.MIDDLE)

    # Thin progress bar
    bar = rl.Rectangle(x, rect.y + 126, w, 10)
    ui.draw_progress_bar(bar, self._shown, ui.ACCENT)

    # Tiny elapsed line
    gui_label(rl.Rectangle(x, rect.y + 146, w, 24), tr("Elapsed {time}").format(time=self._elapsed_text()),
              ui.M_MICRO, ui.TEXT_FAINT, FontWeight.NORMAL, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)

    # Keep-power hint at the bottom
    gui_label(rl.Rectangle(x, rect.y + 206, w, 22), txt.UPDATE_PERSIST_NOTE, ui.M_MICRO, ui.TEXT_FAINT,
              FontWeight.NORMAL, TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)


class UpdaterFailedPage(Widget):
  """Compact update failure screen: title, short reason and Retry / Back buttons."""

  def __init__(self, retry_callback, back_callback):
    super().__init__()
    self._retry_button = ui.KitButton(tr("Retry"), retry_callback, style="primary", font_size=19, radius=1.0)
    self._back_button = ui.KitButton(tr("Back"), back_callback, style="neutral", font_size=19, radius=1.0)
    self._detail = ""

  def set_detail(self, detail: str):
    self._detail = (detail or "")[:160]

  def _render(self, rect: rl.Rectangle):
    ui.draw_background(rect, danger=True, compact=True)
    x = rect.x + 18
    w = rect.width - 36

    gui_label(rl.Rectangle(x, rect.y + 22, w, 50), tr("update failed"), ui.M_TITLE, ui.DANGER, FontWeight.BOLD,
              TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)
    gui_label(rl.Rectangle(x, rect.y + 78, w, 30), tr("check your network and retry"), ui.M_SMALL, ui.TEXT,
              FontWeight.NORMAL, TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)
    if self._detail:
      gui_label(rl.Rectangle(x, rect.y + 112, w, 24), self._detail, ui.M_MICRO, ui.TEXT_FAINT,
                FontWeight.NORMAL, TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)

    button_y = rect.y + rect.height - 16 - 46
    gap = 12
    bw = (w - gap) / 2
    self._back_button.render(rl.Rectangle(x, button_y, bw, 46))
    self._retry_button.render(rl.Rectangle(x + bw + gap, button_y, bw, 46))


class Updater(Scroller):
  def __init__(self, updater_path, manifest_path):
    super().__init__()
    self.updater = updater_path
    self.manifest = manifest_path

    self.progress_value = 0
    self.progress_text = "downloading"
    self.process = None
    self.update_thread = None
    self._stage = -1
    self._target = 0.0
    self._result: int | None = None      # None: running, 0: success, -1: failure
    self._handled_result: int | None = None
    self._last_line = ""

    self._network_monitor = NetworkConnectivityMonitor()
    self._network_monitor.start()

    self._network_setup_page = UpdaterNetworkSetupPage(self._network_monitor, self._network_setup_continue_callback)

    self._progress_page = ProgressPage()

    self._failed_page = UpdaterFailedPage(self._retry, self._back_to_prompt)

    self._continue_button = BigPillButton(tr("next"))
    self._continue_button.set_click_callback(lambda: gui_app.push_widget(self._network_setup_page))

    self._scroller.add_widgets([
      GreyBigButton(tr("update required"), self._prompt_subtitle(),
                    gui_app.texture("icons_mici/offroad_alerts/green_wheel.png", 64, 64)),
      self._continue_button,
    ])

    gui_app.add_nav_stack_tick(self._nav_stack_tick)

  def _prompt_subtitle(self) -> str:
    try:
      current = HARDWARE.get_os_version() or ""
    except Exception:
      current = ""
    target = parse_target_version(self.manifest)
    if target:
      head = f"{current} -> {target}" if current else f"-> {target}"
      return f"{head}\n{tr('approx. 1 GB')}"
    return tr("the download size\nis approximately 1 GB")

  def _render(self, rect: rl.Rectangle):
    ui.draw_background(rect, compact=True)
    super()._render(rect)

  def _network_setup_continue_callback(self, _):
    self.install_update()

  def _retry(self):
    gui_app.pop_widgets_to(self, self.install_update)

  def _back_to_prompt(self):
    gui_app.pop_widgets_to(self)

  def _show_failed(self):
    self._failed_page.set_detail(self._last_line)
    self.show_event()
    gui_app.pop_widgets_to(self, lambda: gui_app.push_widget(self._failed_page))

  def _nav_stack_tick(self):
    self._progress_page.set_progress(self.progress_text, self.progress_value, self._stage, self._target)

    if self._result is not None and self._result != self._handled_result:
      self._handled_result = self._result
      if self._result == 0:
        self._progress_page.set_done()
      else:
        self._show_failed()

  def install_update(self):
    self.progress_value = 0
    self.progress_text = "downloading"
    self._stage = -1
    self._target = 0.0
    self._last_line = ""
    self._result = None
    self._handled_result = None

    def start_update():
      self.update_thread = threading.Thread(target=self._run_update_process, daemon=True)
      self.update_thread.start()

    # Start the update process in a separate thread *after* show animation completes
    self._progress_page.set_shown_callback(start_update)
    gui_app.push_widget(self._progress_page)

  def _run_update_process(self):
    # TODO: just import it and run in a thread without a subprocess
    try:
      cmd = [self.updater, "--swap", self.manifest]
      self.process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True, bufsize=1, universal_newlines=True)
    except Exception as e:
      self._last_line = str(e)[:160]
      self._result = -1
      return

    if self.process.stdout is not None:
      for line in self.process.stdout:
        raw = line.strip()
        if not raw:
          continue
        parts = raw.split(":")
        pct = None
        if len(parts) == 2:
          try:
            pct = max(0.0, min(100.0, float(parts[1].strip())))
          except ValueError:
            pct = None
        if pct is None:
          # Not a "key:percentage" line: keep it around as a failure detail
          self._last_line = raw[:160]
          continue
        key = parts[0].strip()
        self.progress_text = key.lower()
        self.progress_value = int(pct)
        stage = _phase_from_key(key)
        if stage >= 0:
          self._stage = stage
        if self._stage >= 0:
          self._target = _overall_progress(self._stage, pct)

    exit_code = self.process.wait()
    if exit_code == 0:
      self._result = 0
    else:
      if not self._last_line:
        self._last_line = f"exit code {exit_code}"
      self._result = -1

  def close(self):
    self._network_monitor.stop()


def main():
  config_realtime_process(0, 51)
  # attempt to affine. AGNOS will start setup with all cores, should only fail when manually launching with screen off
  if COMMA_HARDWARE:
    try:
      set_core_affinity([5])
    except OSError:
      cloudlog.exception("Failed to set core affinity for updater process")

  if len(sys.argv) < 3:
    print("Usage: updater.py <updater_path> <manifest_path>")
    sys.exit(1)

  updater_path = sys.argv[1]
  manifest_path = sys.argv[2]

  try:
    gui_app.init_window("System Update")
    updater = Updater(updater_path, manifest_path)
    gui_app.push_widget(updater)
    for _ in gui_app.render():
      pass
    updater.close()
  except Exception as e:
    print(f"Updater error: {e}")
  finally:
    gui_app.close()


if __name__ == "__main__":
  main()
