#!/usr/bin/env python3
# Carrot China build of mici_reset.py (small screen: mici).
#
# 设计要点（Carrot）：
#   * 硬编码简体中文（重置页必须永远中文，不依赖 LanguageSetting，故不用 tr()）
#   * 深蓝渐变 + 青色霓虹 + 危险红警示的科技感深色 UI，与 mici_setup 同一套视觉语言
#   * 状态机：提示/确认 -> 擦除中（spinner + 动态点）-> 失败可重启
#   * 擦除逻辑与超时自动退出行为与原版一致（RECOVER 模式不自动退出）
import math
import subprocess
import sys
import threading
import time
from enum import IntEnum

import raylib_nb as rl

from openpilot.common.hardware import HARDWARE, PC
from openpilot.system.ui.lib.application import gui_app, FontWeight, TextAlignment, TextAlignmentVertical
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import gui_label

USERDATA = "/dev/disk/by-partlabel/userdata"
TIMEOUT = 3*60

# 硬编码中文（见文件头说明）
TEXT_FAILED_TITLE = "重置失败"
TEXT_FAILED_SUBTITLE = "请重启设备以重试。"
TEXT_RESETTING_TITLE = "正在重置设备"
TEXT_RESETTING_SUBTITLE = "最多需要一分钟，请保持供电"
TEXT_RESET_ERASE = "重置并清除"
TEXT_CONFIRM_RESET = "确认重置"
TEXT_CANCEL = "取消"
TEXT_BACK = "返回"
TEXT_REBOOT_DEVICE = "重启设备"
TEXT_FACTORY_RESET = "恢复出厂设置"
TEXT_RESET_ERASE_DESC = "重置将清除所有用户内容与数据"
TEXT_ERASE_NOTICE = "重置会擦除所有用户内容和数据，此操作不可撤销。"
TEXT_UNMOUNTED = "用户数据分区无法挂载"
TEXT_TAP_RESET = "由点按屏幕触发的重置"
TEXT_DEEPER_RESET = "如需彻底重置，请访问 https://flash.comma.ai"
TEXT_CONFIRM_TITLE = "确认重置设备？"
TEXT_CONFIRM_DESC = "此操作将立即清除所有用户数据与设置，且无法恢复。"
TEXT_CONFIRM_HINT = "重置期间请保持供电，不要断电。"

# ---- 配色（与 carrot_mici_setup.py 一致）----
BG_TOP = rl.Color(5, 9, 18, 255)
BG_BOTTOM = rl.Color(11, 20, 40, 255)
CARD = rl.Color(15, 23, 42, 235)
CARD_HI = rl.Color(22, 35, 61, 245)
CARD_PRESSED = rl.Color(28, 45, 78, 250)
BORDER = rl.Color(255, 255, 255, 24)
BORDER_HI = rl.Color(56, 189, 248, 180)
ACCENT = rl.Color(56, 189, 248, 255)
TEXT = rl.Color(241, 245, 249, 255)
TEXT_DIM = rl.Color(148, 163, 184, 255)
TEXT_FAINT = rl.Color(100, 116, 139, 255)
DANGER = rl.Color(248, 113, 113, 255)
DANGER_FILL = rl.Color(239, 68, 68, 255)
DARK_TEXT = rl.Color(4, 12, 24, 255)


def _mix(a: rl.Color, b: rl.Color, t: float) -> rl.Color:
  t = max(0.0, min(1.0, t))
  return rl.Color(int(a.r + (b.r - a.r) * t), int(a.g + (b.g - a.g) * t),
                  int(a.b + (b.b - a.b) * t), int(a.a + (b.a - a.a) * t))


def draw_background(rect: rl.Rectangle):
  bands = 20
  for i in range(bands):
    c = _mix(BG_TOP, BG_BOTTOM, i / max(1, bands - 1))
    y = rect.y + rect.height * i / bands
    rl.draw_rectangle_rec(rl.Rectangle(rect.x, y, rect.width, rect.height / bands + 1), c)

  t = rl.get_time()
  grid = rl.Color(255, 255, 255, 8)
  step = max(36, int(rect.width / 16))
  x = rect.x + step / 2
  while x < rect.x + rect.width:
    rl.draw_line_ex(rl.Vector2(x, rect.y), rl.Vector2(x, rect.y + rect.height), 1.0, grid)
    x += step
  y = rect.y + step / 2
  while y < rect.y + rect.height:
    rl.draw_line_ex(rl.Vector2(rect.x, y), rl.Vector2(rect.x + rect.width, y), 1.0, grid)
    y += step

  pulse = 0.85 + 0.15 * math.sin(t * 0.8)
  for i in range(12):
    r = int((rect.width * 0.34) * (i + 1) / 12)
    alpha = int(4 * pulse * (1 - i / 12))
    rl.draw_circle(rl.Vector2(rect.x + rect.width * 0.88, rect.y + rect.height * 0.04), r, rl.Color(248, 113, 113, alpha))
  for i in range(10):
    r = int((rect.width * 0.28) * (i + 1) / 10)
    alpha = int(3 * pulse * (1 - i / 10))
    rl.draw_circle(rl.Vector2(rect.x + rect.width * 0.08, rect.y + rect.height * 0.96), r, rl.Color(99, 102, 241, alpha))


def draw_card(rect: rl.Rectangle, radius: float = 0.14, fill: rl.Color = CARD,
              border: rl.Color = BORDER, border_width: float = 1.5, glow: bool = False):
  if glow:
    rl.draw_rectangle_rounded(rl.Rectangle(rect.x - 3, rect.y - 3, rect.width + 6, rect.height + 6),
                              radius, 10, rl.Color(248, 113, 113, 30))
  rl.draw_rectangle_rounded(rect, radius, 10, fill)
  if border_width > 0:
    rl.draw_rectangle_rounded_lines_ex(rect, radius, 10, border_width, border)


def draw_pill(rect: rl.Rectangle, text: str, size: int, bg: rl.Color, fg: rl.Color,
              border: rl.Color | None = None, weight=FontWeight.MEDIUM, pad: int = 10):
  rl.draw_rectangle_rounded(rect, 1.0, 10, bg)
  if border is not None:
    rl.draw_rectangle_rounded_lines_ex(rect, 1.0, 10, 1.5, border)
  gui_label(rl.Rectangle(rect.x + pad, rect.y, rect.width - pad * 2, rect.height), text, size, fg,
            weight, TextAlignment.CENTER, TextAlignmentVertical.MIDDLE, elide_right=False)


class MButton(Widget):
  """Small-screen pill button: primary (accent) / danger (red) / neutral (glass)."""

  def __init__(self, label: str, callback=None, style: str = "neutral", font_size: int = 17):
    super().__init__()
    self._label = label
    self._style = style
    self._font_size = font_size
    if callback is not None:
      self.set_click_callback(callback)

  def _render(self, _):
    r = self._rect
    pressed = self.is_pressed and self.enabled
    if self._style == "primary":
      rl.draw_rectangle_rounded(rl.Rectangle(r.x - 2, r.y - 2, r.width + 4, r.height + 4), 1.0, 10,
                                rl.Color(56, 189, 248, 56 if pressed else 36))
      rl.draw_rectangle_rounded(r, 1.0, 10, rl.Color(125, 211, 252, 255) if pressed else ACCENT)
      fg = DARK_TEXT
    elif self._style == "danger":
      rl.draw_rectangle_rounded(rl.Rectangle(r.x - 2, r.y - 2, r.width + 4, r.height + 4), 1.0, 10,
                                rl.Color(248, 113, 113, 56 if pressed else 32))
      rl.draw_rectangle_rounded(r, 1.0, 10, rl.Color(252, 165, 165, 255) if pressed else DANGER_FILL)
      fg = rl.Color(255, 255, 255, 255)
    else:
      draw_card(r, 1.0, CARD_PRESSED if pressed else CARD_HI, BORDER_HI if pressed else BORDER, 1.5)
      fg = TEXT
    gui_label(r, self._label, self._font_size, fg, FontWeight.BOLD, TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)


class ResetMode(IntEnum):
  USER_RESET = 0  # user initiated a factory reset from openpilot
  RECOVER = 1     # userdata is corrupt for some reason, give a chance to recover
  TAP_RESET = 2   # user initiated a factory reset by tapping the screen during boot


class ResetState(IntEnum):
  NONE = 0
  CONFIRM = 1
  RESETTING = 2
  FAILED = 3


class Reset(Widget):
  def __init__(self, mode):
    super().__init__()
    self._mode = mode
    self._reset_state = ResetState.NONE
    self._previous_reset_state = None
    self._timeout_st = time.monotonic()

    self._cancel_button = MButton(TEXT_CANCEL, self._cancel, "neutral")
    self._reboot_button = MButton(TEXT_REBOOT_DEVICE, self._reboot, "neutral")
    self._reset_button = MButton(TEXT_RESET_ERASE, self._to_confirm, "danger")
    self._back_button = MButton(TEXT_BACK, self._back, "neutral")
    self._confirm_button = MButton(TEXT_CONFIRM_RESET, self._start_reset, "danger")
    self._failed_reboot_button = MButton(TEXT_REBOOT_DEVICE, self._reboot, "primary", 18)

  def _reboot(self):
    self._timeout_st = time.monotonic()
    HARDWARE.reboot()

  def _cancel(self):
    self._timeout_st = time.monotonic()
    gui_app.request_close()

  def _to_confirm(self):
    self._timeout_st = time.monotonic()
    self._reset_state = ResetState.CONFIRM

  def _back(self):
    self._timeout_st = time.monotonic()
    self._reset_state = ResetState.NONE

  def _do_erase(self):
    if PC:
      return

    # Removing data and formatting
    rm = subprocess.run("sudo rm -rf /data/*", shell=True).returncode
    subprocess.run(f"sudo umount {USERDATA}", shell=True)
    fmt = subprocess.run(f"yes | sudo mkfs.ext4 {USERDATA}", shell=True).returncode

    if rm == 0 or fmt == 0:
      subprocess.run("sudo reboot", shell=True)
    else:
      self._reset_state = ResetState.FAILED

  def _start_reset(self):
    self._timeout_st = time.monotonic()
    self._reset_state = ResetState.RESETTING
    threading.Timer(0.1, self._do_erase).start()

  def _update_state(self):
    super()._update_state()
    if self._reset_state != self._previous_reset_state:
      self._previous_reset_state = self._reset_state
      self._timeout_st = time.monotonic()
    elif self._mode != ResetMode.RECOVER and self._reset_state != ResetState.RESETTING and \
        (time.monotonic() - self._timeout_st) > TIMEOUT:
      sys.exit(0)

  # ---------- rendering ----------
  def _render_chrome(self, rect: rl.Rectangle):
    dot_x, dot_y = rect.x + 22, rect.y + 18
    for i in range(4):
      rl.draw_circle(rl.Vector2(dot_x, dot_y), 10 - i * 2.4, rl.Color(248, 113, 113, 50 + i * 50))
    rl.draw_circle(rl.Vector2(dot_x, dot_y), 3.2, TEXT)
    gui_label(rl.Rectangle(rect.x + 36, rect.y + 6, 110, 24), "CARROT", 16, TEXT, FontWeight.BOLD,
              TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)
    gui_label(rl.Rectangle(rect.x + 116, rect.y + 6, 90, 24), "AGNOS", 16, ACCENT, FontWeight.MEDIUM,
              TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)

    ver = f"AGNOS {HARDWARE.get_os_version()}"
    chip_w = max(92, len(ver) * 8 + 24)
    draw_pill(rl.Rectangle(rect.x + rect.width - 16 - chip_w, rect.y + 9, chip_w, 20), ver, 11,
              rl.Color(255, 255, 255, 14), TEXT_DIM, BORDER, FontWeight.MEDIUM, 6)

  def _draw_spinner(self, center: rl.Vector2, radius: float):
    t = rl.get_time()
    for i in range(10):
      angle = t * 2.8 + i * (math.tau / 10)
      px = center.x + math.cos(angle) * radius
      py = center.y + math.sin(angle) * radius
      alpha = int(50 + 205 * ((i + 1) / 10))
      r = 3.0 + 2.4 * ((i + 1) / 10)
      rl.draw_circle(rl.Vector2(px, py), r, rl.Color(248, 113, 113, alpha))

  def _render(self, _):
    rect = rl.Rectangle(0, 0, gui_app.width, gui_app.height)
    draw_background(rect)
    self._render_chrome(rect)

    m = 18
    x = rect.x + m
    w = rect.width - m * 2
    st = self._reset_state

    if st == ResetState.RESETTING:
      cx = rect.x + rect.width / 2
      self._draw_spinner(rl.Vector2(cx, rect.y + 82), 18)
      t = rl.get_time()
      dots = "." * (1 + int(t * 2.5) % 3)
      gui_label(rl.Rectangle(x, rect.y + 110, w, 30), TEXT_RESETTING_TITLE + dots, 22, TEXT, FontWeight.BOLD,
                TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)
      gui_label(rl.Rectangle(x, rect.y + 144, w, 20), TEXT_RESETTING_SUBTITLE, 13, TEXT_DIM, FontWeight.NORMAL,
                TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)
      # indeterminate sliding bar
      bar = rl.Rectangle(cx - 130, rect.y + 180, 260, 8)
      rl.draw_rectangle_rounded(bar, 1.0, 10, rl.Color(255, 255, 255, 24))
      seg = bar.width * 0.28
      off = (rl.get_time() * 0.5) % 1.0
      rl.draw_rectangle_rounded(rl.Rectangle(bar.x + (bar.width - seg) * off, bar.y, seg, bar.height),
                                1.0, 10, DANGER)
      gui_label(rl.Rectangle(x, rect.y + 200, w, 18), "请勿断电", 11, TEXT_FAINT, FontWeight.NORMAL,
                TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)
      return

    if st == ResetState.FAILED:
      gui_label(rl.Rectangle(x, rect.y + 56, w, 36), TEXT_FAILED_TITLE, 30, DANGER, FontWeight.BOLD,
                TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)
      gui_label(rl.Rectangle(x, rect.y + 98, w, 22), TEXT_FAILED_SUBTITLE, 14, TEXT_DIM, FontWeight.NORMAL,
                TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)
      self._failed_reboot_button.render(rl.Rectangle(x, rect.y + 156, w, 46))
      return

    if st == ResetState.CONFIRM:
      gui_label(rl.Rectangle(x, rect.y + 40, w, 36), TEXT_CONFIRM_TITLE, 26, DANGER, FontWeight.BOLD,
                TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)
      card = rl.Rectangle(x, rect.y + 84, w, 92)
      draw_card(card, 0.18, CARD, _mix(BORDER, DANGER, 0.55), 1.5, glow=True)
      rl.draw_rectangle_rounded(rl.Rectangle(card.x, card.y + 10, 4, card.height - 20), 1.0, 6, DANGER)
      gui_label(rl.Rectangle(card.x + 18, card.y + 12, card.width - 32, 26), TEXT_CONFIRM_DESC, 17, TEXT,
                FontWeight.BOLD, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE, elide_right=True)
      gui_label(rl.Rectangle(card.x + 18, card.y + 42, card.width - 32, 20), TEXT_CONFIRM_HINT, 12, TEXT_DIM,
                FontWeight.NORMAL, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE, elide_right=True)
      gui_label(rl.Rectangle(card.x + 18, card.y + 64, card.width - 32, 18), TEXT_ERASE_NOTICE, 11, TEXT_FAINT,
                FontWeight.NORMAL, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE, elide_right=True)
      btn_y = rect.y + 192
      self._back_button.render(rl.Rectangle(x, btn_y, 140, 34))
      self._confirm_button.render(rl.Rectangle(x + w - 190, btn_y, 190, 34))
      return

    # NONE: initial page
    if self._mode == ResetMode.RECOVER:
      title, line1 = "数据分区异常", TEXT_UNMOUNTED
    elif self._mode == ResetMode.TAP_RESET:
      title, line1 = "系统重置", TEXT_TAP_RESET
    else:
      title, line1 = TEXT_FACTORY_RESET, TEXT_RESET_ERASE_DESC

    gui_label(rl.Rectangle(x, rect.y + 40, w, 36), title, 26, TEXT, FontWeight.BOLD,
              TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)
    card = rl.Rectangle(x, rect.y + 84, w, 92)
    draw_card(card, 0.18, CARD, BORDER, 1.5, glow=False)
    rl.draw_rectangle_rounded(rl.Rectangle(card.x, card.y + 10, 4, card.height - 20), 1.0, 6, DANGER)
    gui_label(rl.Rectangle(card.x + 18, card.y + 12, card.width - 32, 26), line1, 18, TEXT, FontWeight.BOLD,
              TextAlignment.LEFT, TextAlignmentVertical.MIDDLE, elide_right=True)
    gui_label(rl.Rectangle(card.x + 18, card.y + 42, card.width - 32, 20), TEXT_ERASE_NOTICE, 12, TEXT_DIM,
              FontWeight.NORMAL, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE, elide_right=True)
    gui_label(rl.Rectangle(card.x + 18, card.y + 64, card.width - 32, 18), TEXT_DEEPER_RESET, 11, TEXT_FAINT,
              FontWeight.NORMAL, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE, elide_right=True)

    btn_y = rect.y + 192
    gap = 10
    bw = (w - gap) / 2
    if self._mode == ResetMode.RECOVER:
      self._reboot_button.render(rl.Rectangle(x, btn_y, bw, 34))
    else:
      self._cancel_button.render(rl.Rectangle(x, btn_y, bw, 34))
    self._reset_button.render(rl.Rectangle(x + bw + gap, btn_y, bw, 34))


def main():
  mode = ResetMode.USER_RESET
  if len(sys.argv) > 1:
    if sys.argv[1] == '--recover':
      mode = ResetMode.RECOVER
    elif sys.argv[1] == '--tap-reset':
      mode = ResetMode.TAP_RESET

  # 界面文案硬编码中文：切到 zh-CHS 运行时语言（不写回参数）以启用中文字体回退
  try:
    from openpilot.system.ui.lib.multilang import multilang
    multilang._language = "zh-CHS"
  except Exception:
    pass

  gui_app.init_window("系统重置")
  reset = Reset(mode)
  gui_app.push_widget(reset)

  for _ in gui_app.render():
    pass


if __name__ == "__main__":
  main()
