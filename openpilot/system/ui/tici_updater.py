#!/usr/bin/env python3
import json
import math
import re
import subprocess
import sys
import threading
import time
from enum import IntEnum

import raylib_nb as rl

from openpilot.cereal import log
from openpilot.common.hardware import HARDWARE
from openpilot.system.ui.lib import carrot_texts as txt
from openpilot.system.ui.lib import carrot_ui_kit as ui
from openpilot.system.ui.lib.application import gui_app, FontWeight, TextAlignment, TextAlignmentVertical
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.lib.wifi_manager import WifiManager
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import gui_label
from openpilot.system.ui.widgets.network import WifiManagerUI

NetworkType = log.DeviceState.NetworkType

# Constants
MARGIN = 90
BUTTON_HEIGHT = 136
BUTTON_SPACING = 36
# Seconds to wait on the prompt screen before automatically starting the
# install, so unattended devices (e.g. the update loop) never stall forever.
AUTO_INSTALL_DELAY = 20

# Update stages reported by the updater subprocess ("key:percentage" lines)
STAGE_DOWNLOAD = 0
STAGE_VERIFY = 1
STAGE_WRITE = 2
STAGE_FINISH = 3
STAGE_COUNT = 4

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


def _text_width(text: str, size: int, weight=FontWeight.MEDIUM) -> float:
  try:
    return measure_text_cached(gui_app.font(weight), text, size).x
  except Exception:
    return sum(size * (1.0 if ord(c) > 127 else 0.58) for c in text)


class Screen(IntEnum):
  PROMPT = 0
  WIFI = 1
  PROGRESS = 2
  DONE = 3
  FAILED = 4


class Updater(Widget):
  def __init__(self, updater_path, manifest_path):
    super().__init__()
    self.updater = updater_path
    self.manifest = manifest_path
    self.current_screen = Screen.PROMPT

    # Progress / result state shared with the updater thread (guarded by _lock)
    self._lock = threading.Lock()
    self.progress_value = 0
    self.progress_text = tr("Downloading...")
    self._stage = -1
    self._target_progress = 0.0
    self._result: int | None = None  # None: running, 0: success, -1: failure
    self._fail_stage = -1
    self._fail_reason = ""
    self._last_line = ""
    self.process = None
    self.update_thread = None

    # Display state (UI thread only)
    self._shown_progress = 0.0
    self._started_at: float | None = None
    self._done_at: float | None = None
    self._reboot_fired = False

    self._wifi_manager = WifiManager()
    self.wifi_manager_ui = WifiManagerUI(self._wifi_manager)

    self._stage_labels = {
      STAGE_DOWNLOAD: tr("Downloading system image"),
      STAGE_VERIFY: tr("Verifying image"),
      STAGE_WRITE: tr("Writing system partition"),
      STAGE_FINISH: tr("Finishing up, rebooting soon"),
    }
    self._step_labels = [tr("Download"), tr("Verify"), tr("Write"), tr("Finish")]

    self._version_text = self._build_version_text()
    self._countdown_remaining = AUTO_INSTALL_DELAY
    self._auto_install_deadline: float | None = time.monotonic() + AUTO_INSTALL_DELAY

    # Buttons
    self._wifi_button = ui.KitButton(tr("Connect to Wi-Fi"), lambda: self.set_current_screen(Screen.WIFI),
                                     style="neutral", font_size=46)
    self._install_button = ui.KitButton(tr("Install"), self.install_update, style="primary", font_size=52)
    self._back_button = ui.KitButton(tr("Back"), lambda: self.set_current_screen(Screen.PROMPT),
                                     style="neutral", font_size=46)
    self._retry_button = ui.KitButton(tr("Retry"), self.install_update, style="primary", font_size=48)
    self._reboot_button = ui.KitButton(tr("Reboot"), self._reboot, style="danger", font_size=48)

  # ------------------------------------------------------------------ state
  def _build_version_text(self) -> str:
    try:
      current = HARDWARE.get_os_version() or ""
    except Exception:
      current = ""
    target = parse_target_version(self.manifest)
    if target and current:
      return tr("Current version: {from} -> {to}").format(**{"from": current, "to": target})
    if target:
      return f"-> {target}"
    if current:
      return tr("Current version: {from}").format(**{"from": current})
    return ""

  def _network_chip(self) -> tuple[str, rl.Color, rl.Color, rl.Color]:
    """(text, fg, bg, border) for the connectivity chip. Never raises."""
    try:
      if HARDWARE.get_network_type() == NetworkType.none:
        return tr("Not connected"), ui.TEXT_DIM, ui.PILL_BG, ui.BORDER
      ssid = getattr(self._wifi_manager, "connected_ssid", "") or ""
      bg, border = ui.with_alpha(ui.SUCCESS, 34), ui.with_alpha(ui.SUCCESS, 110)
      if ssid:
        return tr("Connected: {ssid}").format(ssid=ssid), ui.SUCCESS, bg, border
      return tr("Connected"), ui.SUCCESS, bg, border
    except Exception:
      return tr("Not connected"), ui.TEXT_DIM, ui.PILL_BG, ui.BORDER

  def _reboot(self):
    try:
      HARDWARE.reboot()
    except Exception:
      pass

  def set_current_screen(self, screen: Screen):
    if screen == Screen.PROMPT:
      # Restart the auto-install countdown every time the prompt is shown
      self._auto_install_deadline = time.monotonic() + AUTO_INSTALL_DELAY
    else:
      self._auto_install_deadline = None
    self.current_screen = screen

  def _handle_auto_install_countdown(self):
    if self._auto_install_deadline is None:
      return
    remaining = max(0, int(math.ceil(self._auto_install_deadline - time.monotonic())))
    self._countdown_remaining = remaining
    if remaining <= 0:
      self._auto_install_deadline = None
      self.install_update()

  def install_update(self):
    self._auto_install_deadline = None
    with self._lock:
      self.progress_value = 0
      self.progress_text = tr("Downloading...")
      self._stage = -1
      self._target_progress = 0.0
      self._result = None
      self._fail_stage = -1
      self._fail_reason = ""
      self._last_line = ""
    self._shown_progress = 0.0
    self._started_at = time.monotonic()
    self._done_at = None
    self._reboot_fired = False
    self.current_screen = Screen.PROGRESS

    # Start the update process in a separate thread
    self.update_thread = threading.Thread(target=self._run_update_process, daemon=True)
    self.update_thread.start()

  def _run_update_process(self):
    # TODO: just import it and run in a thread without a subprocess
    try:
      cmd = [self.updater, "--swap", self.manifest]
      self.process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True, bufsize=1, universal_newlines=True)
    except Exception as e:
      with self._lock:
        self._result = -1
        self._fail_stage = self._stage
        self._fail_reason = str(e)[:160]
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
          with self._lock:
            self._last_line = raw[:160]
          continue
        key = parts[0].strip()
        stage = _phase_from_key(key)
        with self._lock:
          if stage >= 0:
            self._stage = stage
          self.progress_text = key
          self.progress_value = int(pct)
          if self._stage >= 0:
            self._target_progress = _overall_progress(self._stage, pct)

    try:
      exit_code = self.process.wait()
    except Exception:
      exit_code = -1
    with self._lock:
      if exit_code == 0:
        self._result = 0
      else:
        self._result = -1
        self._fail_stage = self._stage
        self._fail_reason = self._last_line or f"exit code {exit_code}"

  def _update_state(self):
    super()._update_state()
    with self._lock:
      target = self._target_progress
      result = self._result
      fail_stage = self._fail_stage
      fail_reason = self._fail_reason

    if self.current_screen == Screen.PROGRESS:
      # Ease the displayed progress toward the target
      self._shown_progress += (target - self._shown_progress) * 0.12
      if abs(target - self._shown_progress) < 0.05:
        self._shown_progress = target
      if result == 0:
        self._shown_progress = 100.0
        self._stage = STAGE_FINISH
        self._done_at = time.monotonic()
        self.current_screen = Screen.DONE
      elif result == -1:
        self._fail_stage = fail_stage
        self._fail_reason = fail_reason
        self.current_screen = Screen.FAILED
    elif self.current_screen == Screen.DONE:
      if self._done_at is not None and not self._reboot_fired and (time.monotonic() - self._done_at) >= 1.5:
        self._reboot_fired = True
        self._reboot()
    elif self.current_screen == Screen.PROMPT:
      # Keep the Wi-Fi state fresh for the connectivity chip
      try:
        self._wifi_manager.process_callbacks()
      except Exception:
        pass

  # ---------------------------------------------------------------- helpers
  def _draw_chrome(self, rect: rl.Rectangle, danger: bool = False):
    ui.draw_background(rect, danger=danger)
    try:
      version = HARDWARE.get_os_version()
    except Exception:
      version = None
    ui.draw_brand(rect, version or "", margin=MARGIN, danger=danger)

  def _elapsed_text(self) -> str:
    if self._started_at is None:
      return "00:00"
    total = max(0, int(time.monotonic() - self._started_at))
    return f"{total // 60:02d}:{total % 60:02d}"

  # ----------------------------------------------------------------- render
  def render_prompt_screen(self, rect: rl.Rectangle):
    # Auto-install countdown (caption "Starting automatically in 20s" ... 0s)
    self._handle_auto_install_countdown()

    self._draw_chrome(rect)
    x = rect.x + MARGIN
    content_w = rect.width - MARGIN * 2

    # Title
    gui_label(rl.Rectangle(x, 244, content_w, 96), tr("System update available"), ui.FS_H1, ui.TEXT,
              FontWeight.BOLD, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)

    # Version pill + connectivity chip
    row_y = 354
    pill_h = 62
    chip_x = x
    if self._version_text:
      vw = _text_width(self._version_text, ui.FS_SMALL) + 64
      vw = min(vw, content_w)
      ui.draw_pill(rl.Rectangle(x, row_y, vw, pill_h), self._version_text, ui.FS_SMALL, ui.ACCENT_SOFT, ui.TEXT,
                   ui.with_alpha(ui.ACCENT, 120), FontWeight.MEDIUM, 28)
      chip_x = x + vw + 24
    chip_text, chip_fg, chip_bg, chip_border = self._network_chip()
    cw = min(_text_width(chip_text, ui.FS_SMALL) + 64, rect.x + rect.width - MARGIN - chip_x)
    if cw > 140:
      ui.draw_pill(rl.Rectangle(chip_x, row_y, cw, pill_h), chip_text, ui.FS_SMALL, chip_bg, chip_fg,
                   chip_border, FontWeight.MEDIUM, 28)

    # Info card
    card = rl.Rectangle(x, 456, content_w, 280)
    ui.draw_card(card, 0.08, ui.CARD, ui.BORDER, 2.0, ui.GLOW_CARD)
    pad = 48
    tx = card.x + pad
    tw = card.width - pad * 2
    gui_label(rl.Rectangle(tx, card.y + 40, tw, 54),
              tr("An operating system update is required. Connect your device to Wi-Fi for the fastest update experience."),
              ui.FS_BODY, ui.TEXT, FontWeight.NORMAL, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)
    gui_label(rl.Rectangle(tx, card.y + 100, tw, 54),
              tr("Download size is about 1 GB. Wi-Fi is recommended."),
              ui.FS_BODY, ui.TEXT_DIM, FontWeight.NORMAL, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)
    ui.draw_divider(tx, card.y + 178, card.x + card.width - pad, 24, 2.0)
    gui_label(rl.Rectangle(tx, card.y + 196, tw, 48), txt.UPDATE_PERSIST_NOTE, ui.FS_SMALL, ui.TEXT_FAINT,
              FontWeight.NORMAL, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)

    # Buttons at the bottom
    button_y = rect.height - MARGIN - BUTTON_HEIGHT
    button_width = (content_w - BUTTON_SPACING) / 2
    self._wifi_button.render(rl.Rectangle(x, button_y, button_width, BUTTON_HEIGHT))
    self._install_button.render(rl.Rectangle(x + button_width + BUTTON_SPACING, button_y, button_width, BUTTON_HEIGHT))

    # Countdown caption under the buttons
    if self._auto_install_deadline is not None:
      remaining = max(0, int(math.ceil(self._auto_install_deadline - time.monotonic())))
      gui_label(rl.Rectangle(x, button_y + BUTTON_HEIGHT + 14, content_w, 40),
                tr("Starting automatically in {n}s").format(n=remaining), ui.FS_SMALL, ui.TEXT_FAINT,
                FontWeight.NORMAL, TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)

  def render_wifi_screen(self, rect: rl.Rectangle):
    self._draw_chrome(rect)
    x = rect.x + MARGIN
    content_w = rect.width - MARGIN * 2

    gui_label(rl.Rectangle(x, 128, content_w, 96), tr("Connect to Wi-Fi"), ui.FS_H1, ui.TEXT,
              FontWeight.BOLD, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)

    button_y = rect.height - MARGIN - BUTTON_HEIGHT
    card = rl.Rectangle(x, 244, content_w, button_y - 244 - 28)
    ui.draw_card(card, 0.05, ui.CARD, ui.BORDER, 2.0, ui.GLOW_CARD)
    pad_x, pad_y = 30, 12
    wifi_content_rect = rl.Rectangle(card.x + pad_x, card.y + pad_y, card.width - pad_x * 2, card.height - pad_y * 2)
    self.wifi_manager_ui.render(wifi_content_rect)

    self._back_button.render(rl.Rectangle(x, button_y, 560, BUTTON_HEIGHT))

  def render_progress_screen(self, rect: rl.Rectangle):
    self._draw_chrome(rect)
    x = rect.x + MARGIN
    content_w = rect.width - MARGIN * 2

    # Stage label (mapped once a stage key has been seen, raw progress text before)
    if self._stage >= 0:
      label = self._stage_labels.get(self._stage, tr("Downloading..."))
    else:
      label = tr(self.progress_text) if self.progress_text else tr("Downloading...")
    gui_label(rl.Rectangle(x, 286, content_w * 0.62, 76), label, ui.FS_H2, ui.TEXT, FontWeight.BOLD,
              TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)

    # Huge percent, right aligned
    pct_text = f"{int(round(self._shown_progress))}%"
    gui_label(rl.Rectangle(x + content_w * 0.62, 246, content_w * 0.38, 140), pct_text, ui.FS_DISPLAY, ui.ACCENT,
              FontWeight.BOLD, TextAlignment.RIGHT, TextAlignmentVertical.MIDDLE)

    # Progress bar
    bar_w = rect.width * 0.56
    bar = rl.Rectangle(rect.x + (rect.width - bar_w) / 2, 462, bar_w, 28)
    ui.draw_progress_bar(bar, self._shown_progress, ui.ACCENT)

    # Elapsed time
    gui_label(rl.Rectangle(bar.x, bar.y + 50, bar.width, 44),
              tr("Elapsed {time}").format(time=self._elapsed_text()), ui.FS_SMALL, ui.TEXT_FAINT,
              FontWeight.NORMAL, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)

    # 4 stage nodes
    self._draw_stage_nodes(rect)

    # Bottom persist note
    gui_label(rl.Rectangle(x, rect.height - MARGIN - 48, content_w, 48), txt.UPDATE_PERSIST_NOTE, ui.FS_SMALL,
              ui.TEXT_FAINT, FontWeight.NORMAL, TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)

  def _draw_stage_nodes(self, rect: rl.Rectangle):
    x0 = rect.x + MARGIN + 180
    x1 = rect.x + rect.width - MARGIN - 180
    node_y = 766.0
    spacing = (x1 - x0) / (STAGE_COUNT - 1)
    current = self._stage if 0 <= self._stage < STAGE_COUNT else -1

    # Connecting lines under the dots
    for i in range(STAGE_COUNT - 1):
      ax = x0 + spacing * i
      bx = x0 + spacing * (i + 1)
      color = ui.ACCENT if current > i else ui.TRACK
      rl.draw_line_ex(rl.Vector2(ax, node_y), rl.Vector2(bx, node_y), 4.0, color)

    for i in range(STAGE_COUNT):
      cx = x0 + spacing * i
      if current < 0:
        color, label_color, filled = ui.TEXT_FAINT, ui.TEXT_FAINT, False
      elif i < current:
        color, label_color, filled = ui.SUCCESS, ui.TEXT_DIM, True
      elif i == current:
        color, label_color, filled = ui.ACCENT, ui.TEXT, True
      else:
        color, label_color, filled = ui.TEXT_FAINT, ui.TEXT_FAINT, False

      if i == current:
        rl.draw_circle_v(rl.Vector2(cx, node_y), 34, ui.ACCENT_SOFT)
        rl.draw_circle_v(rl.Vector2(cx, node_y), 16, color)
      elif filled:
        rl.draw_circle_v(rl.Vector2(cx, node_y), 16, color)
      else:
        rl.draw_circle_v(rl.Vector2(cx, node_y), 16, ui.TRACK)
        rl.draw_circle_lines(int(cx), int(node_y), 15, ui.with_alpha(ui.TEXT_FAINT, 160))

      gui_label(rl.Rectangle(cx - spacing / 2, node_y + 44, spacing, 48), self._step_labels[i], ui.FS_SMALL,
                label_color, FontWeight.BOLD if i == current else FontWeight.MEDIUM,
                TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)

  def render_done_screen(self, rect: rl.Rectangle):
    self._draw_chrome(rect)
    cx = rect.x + rect.width / 2
    cy = rect.y + rect.height / 2 - 70
    rl.draw_circle_v(rl.Vector2(cx, cy), 120, rl.Color(52, 211, 153, 46))
    rl.draw_circle_lines(int(cx), int(cy), 118, ui.with_alpha(ui.SUCCESS, 150))
    ui.draw_check(cx, cy, 120, ui.SUCCESS)
    gui_label(rl.Rectangle(rect.x + MARGIN, cy + 190, rect.width - MARGIN * 2, 96), tr("Update complete"),
              ui.FS_H1, ui.TEXT, FontWeight.BOLD, TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)
    gui_label(rl.Rectangle(rect.x + MARGIN, cy + 300, rect.width - MARGIN * 2, 52), txt.UPDATE_DONE_BODY,
              ui.FS_BODY, ui.TEXT_DIM, FontWeight.NORMAL, TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)

  def render_failed_screen(self, rect: rl.Rectangle):
    self._draw_chrome(rect, danger=True)
    x = rect.x + MARGIN
    content_w = rect.width - MARGIN * 2

    card = rl.Rectangle(x, 220, content_w, 540)
    ui.draw_card(card, 0.05, rl.Color(15, 23, 42, 235), ui.DANGER, 2.5, ui.GLOW_DANGER)
    pad = 56
    tx = card.x + pad
    tw = card.width - pad * 2

    gui_label(rl.Rectangle(tx, card.y + 40, tw, 96), tr("Update failed"), ui.FS_H1, ui.DANGER, FontWeight.BOLD,
              TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)

    y = card.y + 164
    if 0 <= self._fail_stage < STAGE_COUNT:
      stage_label = self._stage_labels.get(self._fail_stage, "")
      gui_label(rl.Rectangle(tx, y, tw, 56), tr("Failed during: {stage}").format(stage=stage_label),
                ui.FS_H3, ui.AMBER, FontWeight.MEDIUM, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)
      y += 66
    gui_label(rl.Rectangle(tx, y, tw, 52), tr("Check your network connection and try again."), ui.FS_BODY,
              ui.TEXT, FontWeight.NORMAL, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)

    if self._fail_reason:
      ui.draw_divider(tx, card.y + card.height - 110, card.x + card.width - pad, 24, 2.0)
      gui_label(rl.Rectangle(tx, card.y + card.height - 92, tw, 48), self._fail_reason, ui.FS_CAPTION,
                ui.TEXT_FAINT, FontWeight.NORMAL, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)

    # Three equal-width buttons across the bottom
    button_y = rect.height - MARGIN - BUTTON_HEIGHT
    bw = (content_w - BUTTON_SPACING * 2) / 3
    self._back_button.render(rl.Rectangle(x, button_y, bw, BUTTON_HEIGHT))
    self._reboot_button.render(rl.Rectangle(x + bw + BUTTON_SPACING, button_y, bw, BUTTON_HEIGHT))
    self._retry_button.render(rl.Rectangle(x + (bw + BUTTON_SPACING) * 2, button_y, bw, BUTTON_HEIGHT))

  def _render(self, rect: rl.Rectangle):
    if self.current_screen == Screen.PROMPT:
      self.render_prompt_screen(rect)
    elif self.current_screen == Screen.WIFI:
      self.render_wifi_screen(rect)
    elif self.current_screen == Screen.PROGRESS:
      self.render_progress_screen(rect)
    elif self.current_screen == Screen.DONE:
      self.render_done_screen(rect)
    elif self.current_screen == Screen.FAILED:
      self.render_failed_screen(rect)


def main():
  if len(sys.argv) < 3:
    print("Usage: updater.py <updater_path> <manifest_path>")
    sys.exit(1)

  updater_path = sys.argv[1]
  manifest_path = sys.argv[2]

  try:
    gui_app.init_window("System Update")
    gui_app.push_widget(Updater(updater_path, manifest_path))
    for _ in gui_app.render():
      pass
  finally:
    # Make sure we clean up even if there's an error
    gui_app.close()


if __name__ == "__main__":
  main()
