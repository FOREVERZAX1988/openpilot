#!/usr/bin/env python3
# Toyota China build of tici_reset.py (big screen: tici / tizi / c3 / c3x).
#
# 设计要点（Toyota）：
#   * 硬编码简体中文（重置页必须永远中文，不依赖 LanguageSetting，故不用 tr()）
#   * 深蓝渐变 + 青色霓虹 + 危险红警示的科技感深色 UI，与 tici_setup 同一套视觉语言
#   * 状态机：初始提示 -> 二次确认 -> 擦除中（spinner）-> 失败可重启
#   * 擦除逻辑与超时自动退出行为与原版一致
import math
import os
import subprocess
import sys
import threading
import time
from enum import IntEnum

import raylib_nb as rl

from openpilot.common.hardware import HARDWARE, PC
from openpilot.system.ui.lib.application import gui_app, FontWeight, TextAlignment, TextAlignmentVertical
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import UnifiedLabel, gui_label

NVME = "/dev/nvme0n1"
USERDATA = "/dev/disk/by-partlabel/userdata"
TIMEOUT = 3*60

# 硬编码中文（见文件头说明）
TEXT_TITLE = "系统重置"
TEXT_MODE_USER = "恢复出厂设置"
TEXT_MODE_RECOVER = "数据分区修复"
TEXT_MODE_CONFIRM = "二次确认"
TEXT_MODE_RESETTING = "正在执行"
TEXT_MODE_FAILED = "重置失败"

TEXT_CONFIRM_TITLE = "确认重置设备？"
TEXT_CONFIRM_BODY = "此操作将立即清除所有用户数据与设置，且无法恢复。"
TEXT_RESETTING_TITLE = "正在重置设备"
TEXT_RESETTING_BODY = "正在擦除用户数据，最多需要一分钟。\n请保持供电，不要断电。"
TEXT_FAILED_TITLE = "重置失败"
TEXT_FAILED_BODY = "重置失败。请重启以重试。"
TEXT_RECOVER_BODY = "无法挂载数据分区，分区可能已损坏。\n按确认以擦除并重置设备。"
TEXT_TRIGGERED_BODY = "已触发系统重置。按确认将清除所有内容和设置。\n按取消可继续启动。"
TEXT_CANCEL = "取消"
TEXT_CONFIRM = "确认"
TEXT_CONFIRM_RESET = "重置并清除"
TEXT_REBOOT = "重启设备"
TEXT_BACK = "返回"

MARGIN = 90
TITLE_FONT_SIZE = 96
BUTTON_HEIGHT = 136
BUTTON_SPACING = 36

# ---- 配色（与 tici setup 一致）----
BG_TOP = rl.Color(5, 9, 18, 255)
BG_BOTTOM = rl.Color(11, 20, 40, 255)
CARD = rl.Color(15, 23, 42, 235)
CARD_HI = rl.Color(22, 35, 61, 245)
CARD_PRESSED = rl.Color(28, 45, 78, 250)
BORDER = rl.Color(255, 255, 255, 24)
BORDER_HI = rl.Color(56, 189, 248, 180)
ACCENT = rl.Color(56, 189, 248, 255)
ACCENT_SOFT = rl.Color(56, 189, 248, 46)
TEXT = rl.Color(241, 245, 249, 255)
TEXT_DIM = rl.Color(148, 163, 184, 255)
TEXT_FAINT = rl.Color(100, 116, 139, 255)
DANGER = rl.Color(248, 113, 113, 255)
DANGER_FILL = rl.Color(239, 68, 68, 255)
DANGER_SOFT = rl.Color(248, 113, 113, 42)
DARK_TEXT = rl.Color(4, 12, 24, 255)


def _mix(a: rl.Color, b: rl.Color, t: float) -> rl.Color:
  t = max(0.0, min(1.0, t))
  return rl.Color(int(a.r + (b.r - a.r) * t), int(a.g + (b.g - a.g) * t),
                  int(a.b + (b.b - a.b) * t), int(a.a + (b.a - a.a) * t))


def draw_background(rect: rl.Rectangle):
  bands = 36
  for i in range(bands):
    c = _mix(BG_TOP, BG_BOTTOM, i / max(1, bands - 1))
    y = rect.y + rect.height * i / bands
    rl.draw_rectangle_rec(rl.Rectangle(rect.x, y, rect.width, rect.height / bands + 1), c)

  t = rl.get_time()
  grid = rl.Color(255, 255, 255, 9)
  step = max(64, int(rect.width / 24))
  x = rect.x + step / 2
  while x < rect.x + rect.width:
    rl.draw_line_ex(rl.Vector2(x, rect.y), rl.Vector2(x, rect.y + rect.height), 1.0, grid)
    x += step
  y = rect.y + step / 2
  while y < rect.y + rect.height:
    rl.draw_line_ex(rl.Vector2(rect.x, y), rl.Vector2(rect.x + rect.width, y), 1.0, grid)
    y += step

  pulse = 0.85 + 0.15 * math.sin(t * 0.8)
  for i in range(18):
    r = int((rect.width * 0.34) * (i + 1) / 18)
    alpha = int(5 * pulse * (1 - i / 18))
    rl.draw_circle_v(rl.Vector2(rect.x + rect.width * 0.86, rect.y + rect.height * 0.05), r, rl.Color(248, 113, 113, alpha))
  for i in range(16):
    r = int((rect.width * 0.30) * (i + 1) / 16)
    alpha = int(4 * pulse * (1 - i / 16))
    rl.draw_circle_v(rl.Vector2(rect.x + rect.width * 0.08, rect.y + rect.height * 0.95), r, rl.Color(99, 102, 241, alpha))


def draw_card(rect: rl.Rectangle, radius: float = 0.06, fill: rl.Color = CARD,
              border: rl.Color = BORDER, border_width: float = 2.0, glow: rl.Color = None):
  if glow is not None:
    rl.draw_rectangle_rounded(rl.Rectangle(rect.x - 6, rect.y - 6, rect.width + 12, rect.height + 12),
                              radius, 12, glow)
  rl.draw_rectangle_rounded(rect, radius, 12, fill)
  if border_width > 0:
    rl.draw_rectangle_rounded_lines_ex(rect, radius, 12, border_width, border)


def draw_pill(rect: rl.Rectangle, text: str, size: int, bg: rl.Color, fg: rl.Color,
              border: rl.Color = None, weight=FontWeight.MEDIUM, pad: int = 28):
  rl.draw_rectangle_rounded(rect, 1.0, 12, bg)
  if border is not None:
    rl.draw_rectangle_rounded_lines_ex(rect, 1.0, 12, 2.0, border)
  gui_label(rl.Rectangle(rect.x + pad, rect.y, rect.width - pad * 2, rect.height), text, size, fg,
            weight, TextAlignment.CENTER, TextAlignmentVertical.MIDDLE, elide_right=False)


class ActionButton(Widget):
  """Large action button: primary (accent) / danger (red) / neutral (glass)."""

  def __init__(self, label: str, callback=None, style: str = "neutral"):
    super().__init__()
    self._label = label
    self._style = style
    if callback is not None:
      self.set_click_callback(callback)

  def _render(self, _):
    r = self._rect
    pressed = self.is_pressed and self.enabled
    if self._style == "primary":
      rl.draw_rectangle_rounded(rl.Rectangle(r.x - 6, r.y - 6, r.width + 12, r.height + 12), 0.28, 12,
                                rl.Color(56, 189, 248, 48 if pressed else 28))
      rl.draw_rectangle_rounded(r, 0.28, 12, rl.Color(125, 211, 252, 255) if pressed else ACCENT)
      rl.draw_rectangle_rounded_lines_ex(r, 0.28, 12, 2.0, rl.Color(186, 230, 253, 180))
      fg = DARK_TEXT
    elif self._style == "danger":
      rl.draw_rectangle_rounded(rl.Rectangle(r.x - 6, r.y - 6, r.width + 12, r.height + 12), 0.28, 12,
                                rl.Color(248, 113, 113, 54 if pressed else 30))
      rl.draw_rectangle_rounded(r, 0.28, 12, rl.Color(252, 165, 165, 255) if pressed else DANGER_FILL)
      rl.draw_rectangle_rounded_lines_ex(r, 0.28, 12, 2.0, rl.Color(254, 202, 202, 140))
      fg = rl.Color(255, 255, 255, 255)
    else:
      draw_card(r, 0.28, CARD_PRESSED if pressed else CARD_HI, BORDER_HI if pressed else BORDER, 2.0)
      fg = TEXT
    gui_label(r, self._label, 48, fg, FontWeight.BOLD, TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)


class ResetMode(IntEnum):
  USER_RESET = 0  # user initiated a factory reset from openpilot
  RECOVER = 1     # userdata is corrupt for some reason, give a chance to recover


class ResetState(IntEnum):
  NONE = 0
  CONFIRM = 1
  RESETTING = 2
  FAILED = 3


class Reset(Widget):
  def __init__(self, mode):
    super().__init__()
    self._mode = mode
    self._previous_reset_state = None
    self._reset_state = ResetState.NONE
    self._timeout_st = time.monotonic()

    self._warning_texture = gui_app.texture("icons/warning.png", 150, 150)
    self._body_label = UnifiedLabel(self._get_body_text, 46, text_color=TEXT_DIM,
                                    font_weight=FontWeight.NORMAL, alignment=TextAlignment.LEFT,
                                    alignment_vertical=TextAlignmentVertical.TOP,
                                    wrap_text=True, line_height=1.25)

    self._cancel_button = ActionButton(TEXT_CANCEL, self._cancel, "neutral")
    self._confirm_button = ActionButton(TEXT_CONFIRM, self._confirm, "primary")
    self._confirm_reset_button = ActionButton(TEXT_CONFIRM_RESET, self._confirm_reset, "danger")
    self._back_button = ActionButton(TEXT_BACK, self._back, "neutral")
    self._reboot_button = ActionButton(TEXT_REBOOT, self._reboot, "primary")

  @staticmethod
  def _reboot() -> None:
    subprocess.run("sudo reboot", shell=True)

  def _cancel(self):
    if self._reset_state == ResetState.CONFIRM:
      self._reset_state = ResetState.NONE
    else:
      gui_app.request_close()

  def _back(self):
    self._reset_state = ResetState.NONE

  def _confirm_reset(self):
    if self._reset_state == ResetState.CONFIRM:
      self._start_reset()

  def _do_erase(self):
    if PC:
      return

    # Best effort to wipe NVMe
    if HARDWARE.get_device_type() == "tici" and os.path.exists(NVME):
      subprocess.run(f"sudo umount {NVME}", shell=True)
      subprocess.run(f"yes | sudo mkfs.ext4 {NVME}", shell=True)

    # Removing data and formatting
    rm = subprocess.run("sudo rm -rf /data/*", shell=True).returncode
    subprocess.run(f"sudo umount {USERDATA}", shell=True)
    fmt = subprocess.run(f"yes | sudo mkfs.ext4 {USERDATA}", shell=True).returncode

    if rm == 0 or fmt == 0:
      subprocess.run("sudo reboot", shell=True)
    else:
      self._reset_state = ResetState.FAILED

  def _start_reset(self):
    self._reset_state = ResetState.RESETTING
    threading.Timer(0.1, self._do_erase).start()

  def _update_state(self):
    super()._update_state()
    if self._reset_state != self._previous_reset_state:
      self._previous_reset_state = self._reset_state
      self._timeout_st = time.monotonic()
    elif self._reset_state != ResetState.RESETTING and (time.monotonic() - self._timeout_st) > TIMEOUT:
      sys.exit(0)

  def _confirm(self):
    if self._reset_state == ResetState.CONFIRM:
      self._start_reset()
    else:
      self._reset_state = ResetState.CONFIRM

  def _get_body_text(self):
    if self._reset_state == ResetState.CONFIRM:
      return TEXT_CONFIRM_BODY
    if self._reset_state == ResetState.RESETTING:
      return TEXT_RESETTING_BODY
    if self._reset_state == ResetState.FAILED:
      return TEXT_FAILED_BODY
    if self._mode == ResetMode.RECOVER:
      return TEXT_RECOVER_BODY
    return TEXT_TRIGGERED_BODY

  def _state_title(self) -> str:
    if self._reset_state == ResetState.RESETTING:
      return TEXT_RESETTING_TITLE
    if self._reset_state == ResetState.FAILED:
      return TEXT_FAILED_TITLE
    if self._reset_state == ResetState.CONFIRM:
      return TEXT_CONFIRM_TITLE
    return "清除所有内容与设置"

  def _mode_chip(self) -> tuple[str, rl.Color]:
    if self._reset_state == ResetState.RESETTING:
      return TEXT_MODE_RESETTING, ACCENT
    if self._reset_state == ResetState.FAILED:
      return TEXT_MODE_FAILED, DANGER
    if self._reset_state == ResetState.CONFIRM:
      return TEXT_MODE_CONFIRM, DANGER
    if self._mode == ResetMode.RECOVER:
      return TEXT_MODE_RECOVER, ACCENT
    return TEXT_MODE_USER, DANGER

  def _draw_spinner(self, cx: float, cy: float, radius: float):
    t = rl.get_time()
    for i in range(12):
      angle = t * 2.6 + i * (math.tau / 12)
      px = cx + math.cos(angle) * radius
      py = cy + math.sin(angle) * radius
      alpha = int(40 + 215 * ((i + 1) / 12))
      r = 10 + 8 * ((i + 1) / 12)
      rl.draw_circle_v(rl.Vector2(px, py), r, rl.Color(248, 113, 113, alpha))

  def _render(self, _):
    rect = rl.Rectangle(0, 0, gui_app.width, gui_app.height)
    draw_background(rect)

    # chrome: brand lockup + version chip
    dot_x, dot_y = rect.x + MARGIN + 12, rect.y + 62
    for i in range(5):
      rl.draw_circle_v(rl.Vector2(dot_x, dot_y), 22 - i * 4, rl.Color(248, 113, 113, 40 + i * 36))
    rl.draw_circle_v(rl.Vector2(dot_x, dot_y), 8, TEXT)
    gui_label(rl.Rectangle(rect.x + MARGIN + 42, rect.y + 32, 260, 56), "TOYOTA", 40, TEXT, FontWeight.BOLD,
              TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)
    gui_label(rl.Rectangle(rect.x + MARGIN + 214, rect.y + 32, 240, 56), "AGNOS", 40, ACCENT, FontWeight.MEDIUM,
              TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)
    ver = f"AGNOS {HARDWARE.get_os_version()}"
    chip_w = max(196, len(ver) * 20 + 56)
    draw_pill(rl.Rectangle(rect.x + rect.width - MARGIN - chip_w, rect.y + 38, chip_w, 54), ver, 28,
              rl.Color(255, 255, 255, 16), TEXT_DIM, BORDER, FontWeight.MEDIUM, 20)

    # page title + mode chip
    gui_label(rl.Rectangle(rect.x + MARGIN, rect.y + 150, 900, 130), TEXT_TITLE, TITLE_FONT_SIZE, TEXT,
              FontWeight.BOLD, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)
    chip_text, chip_color = self._mode_chip()
    chip_w = max(220, len(chip_text) * 44 + 72)
    chip = rl.Rectangle(rect.x + rect.width - MARGIN - chip_w, rect.y + 190, chip_w, 64)
    draw_pill(chip, chip_text, 32, _mix(CARD, chip_color, 0.14), chip_color, _mix(BORDER, chip_color, 0.45),
              FontWeight.MEDIUM, 24)

    # main card
    card = rl.Rectangle(rect.x + MARGIN, rect.y + 330, rect.width - MARGIN * 2, 440)
    border = _mix(BORDER, DANGER, 0.55) if self._reset_state in (ResetState.CONFIRM, ResetState.FAILED) else BORDER
    draw_card(card, 0.05, CARD, border, 2.5, glow=rl.Color(248, 113, 113, 26))
    rl.draw_rectangle_rounded(rl.Rectangle(card.x, card.y + 30, 10, card.height - 60), 1.0, 10, DANGER)

    icon_cx, icon_cy = card.x + 150, card.y + card.height / 2
    if self._reset_state == ResetState.RESETTING:
      self._draw_spinner(icon_cx, icon_cy, 62)
    else:
      rl.draw_texture_ex(self._warning_texture, rl.Vector2(icon_cx - 75, icon_cy - 75), 0.0, 1.0,
                         rl.Color(255, 255, 255, 255))

    tx = card.x + 290
    tw = card.width - 290 - 70
    title = self._state_title()
    title_color = DANGER if self._reset_state == ResetState.FAILED else TEXT
    gui_label(rl.Rectangle(tx, card.y + 70, tw, 100), title, 76, title_color, FontWeight.BOLD,
              TextAlignment.LEFT, TextAlignmentVertical.MIDDLE, elide_right=True)
    self._body_label.render(rl.Rectangle(tx, card.y + 190, tw, card.height - 190 - 60))

    # buttons
    button_y = rect.y + rect.height - MARGIN - BUTTON_HEIGHT
    if self._reset_state == ResetState.RESETTING:
      # 擦除进行中：无按钮，卡片内 spinner + 提示文字已足够
      pass
    elif self._reset_state == ResetState.FAILED:
      self._reboot_button.render(rl.Rectangle(rect.x + MARGIN, button_y, rect.width - MARGIN * 2, BUTTON_HEIGHT))
    elif self._reset_state == ResetState.CONFIRM:
      bw = (rect.width - MARGIN * 2 - BUTTON_SPACING) / 2
      self._back_button.render(rl.Rectangle(rect.x + MARGIN, button_y, bw, BUTTON_HEIGHT))
      self._confirm_reset_button.render(rl.Rectangle(rect.x + MARGIN + bw + BUTTON_SPACING, button_y, bw, BUTTON_HEIGHT))
    else:
      bw = (rect.width - MARGIN * 2 - BUTTON_SPACING) / 2
      if self._mode == ResetMode.RECOVER:
        self._reboot_button.render(rl.Rectangle(rect.x + MARGIN, button_y, bw, BUTTON_HEIGHT))
      else:
        self._cancel_button.render(rl.Rectangle(rect.x + MARGIN, button_y, bw, BUTTON_HEIGHT))
      self._confirm_button.render(rl.Rectangle(rect.x + MARGIN + bw + BUTTON_SPACING, button_y, bw, BUTTON_HEIGHT))


def main():
  mode = ResetMode.USER_RESET
  if len(sys.argv) > 1:
    if sys.argv[1] == '--recover':
      mode = ResetMode.RECOVER

  # 界面文案硬编码中文：切到 zh-CHS 运行时语言（不写回参数）以启用中文字体回退
  try:
    from openpilot.system.ui.lib.multilang import multilang
    multilang._language = "zh-CHS"
  except Exception:
    pass

  gui_app.init_window("系统重置", 20)
  reset = Reset(mode)

  gui_app.push_widget(reset)

  for _ in gui_app.render():
    pass


if __name__ == "__main__":
  main()
