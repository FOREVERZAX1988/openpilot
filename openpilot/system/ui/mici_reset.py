#!/usr/bin/env python3
# Toyota China build of mici_reset.py (small screen: mici).
#
# 设计要点（Toyota）：
#   * 硬编码简体中文（重置页必须永远中文，不依赖 LanguageSetting，故不用 tr()）
#   * 深蓝渐变 + 青色霓虹 + 危险红警示的科技感深色 UI；配色/背景/卡片/药丸/按钮
#     统一取自 system/ui/lib/carrot_ui_kit.py（注入重置 zipapp 的共享组件），通用短文案
#     取自 carrot_texts.py；小屏 chrome（品牌标 + 版本药丸）仍用紧凑尺寸自绘
#   * 状态机：提示/确认 -> 擦除中（spinner + 进度条 + 已用秒数）-> 失败可重启
#   * 擦除逻辑与原版一致；自动退出（3 分钟）仅在 NONE / FAILED 页生效
#     （RECOVER 模式不自动退出，CONFIRM 确认页冻结计时）
import subprocess
import sys
import threading
import time
from enum import IntEnum

import raylib_nb as rl

from openpilot.common.hardware import HARDWARE, PC
from openpilot.system.ui.lib import carrot_texts as txt
from openpilot.system.ui.lib import carrot_ui_kit as ui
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
TEXT_RECOVER_ACTION = "格式化并恢复"
TEXT_CONFIRM_RESET = "确认重置"
TEXT_CANCEL = txt.CANCEL
TEXT_BACK = txt.BACK
TEXT_REBOOT_DEVICE = txt.REBOOT
TEXT_FACTORY_RESET = "恢复出厂设置"
TEXT_RESET_ERASE_DESC = "重置将清除所有用户内容与数据"
TEXT_ERASE_NOTICE = "重置会擦除所有用户内容和数据，此操作不可撤销。"
TEXT_UNMOUNTED = "用户数据分区无法挂载"
TEXT_TAP_RESET = "由点按屏幕触发的重置"
TEXT_DEEPER_RESET = "如需彻底重置，请访问 https://flash.comma.ai"
TEXT_CONFIRM_TITLE = "确认重置设备？"
# 小屏 17px：卡片文字宽度 = 500 - 32 = 468px；本行实测约 415px，单行不截断
TEXT_CONFIRM_DESC = "将清除 openpilot 与全部设置、Wi-Fi/蓝牙配对"
TEXT_CONFIRM_HINT = "重置期间请保持供电，不要断电。"
TEXT_KEEP_POWER_ELAPSED = "请勿断电 · 已用 {n} 秒"


def draw_background(rect: rl.Rectangle):
  # 小屏紧凑危险主题（右上角红色辉光）
  ui.draw_background(rect, danger=True, compact=True)


def draw_card(rect: rl.Rectangle, radius: float = 0.14, fill: rl.Color = None,
              border: rl.Color = None, border_width: float = 1.5, glow: bool = False):
  ui.draw_card(rect, radius=radius, fill=ui.CARD if fill is None else fill,
               border=ui.BORDER if border is None else border, border_width=border_width,
               glow=ui.GLOW_RED if glow else None, segments=10)


def draw_pill(rect: rl.Rectangle, text: str, size: int, bg: rl.Color, fg: rl.Color,
              border: rl.Color = None, weight=FontWeight.MEDIUM, pad: int = 10):
  ui.draw_pill(rect, text, size, bg, fg, border=border, weight=weight, pad=pad, border_width=1.5, segments=10)


class MButton(ui.KitButton):
  """Small-screen pill button: primary (accent) / danger (red) / neutral (glass).

  Thin subclass of the shared kit button with compact-screen defaults.
  """

  def __init__(self, label: str, callback=None, style: str = "neutral", font_size: int = 17):
    super().__init__(label, callback, style=style, font_size=font_size, radius=1.0, segments=10, ghost_border=1.5)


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
    self._resetting_since = time.monotonic()

    self._cancel_button = MButton(TEXT_CANCEL, self._cancel, "neutral")
    self._reboot_button = MButton(TEXT_REBOOT_DEVICE, self._reboot, "neutral")
    self._reset_button = MButton(TEXT_RESET_ERASE, self._to_confirm, "danger")
    self._recover_button = MButton(TEXT_RECOVER_ACTION, self._to_confirm, "danger")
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
    umount = subprocess.run(f"sudo umount {USERDATA}", shell=True)
    if umount.returncode != 0:
      subprocess.run(f"sudo umount -l {USERDATA}", shell=True)
    with open("/proc/mounts", encoding="utf-8") as f:
      userdata_mounted = USERDATA in f.read()
    fmt = 1 if userdata_mounted else subprocess.run(f"yes | sudo mkfs.ext4 {USERDATA}", shell=True).returncode

    if rm == 0 or fmt == 0:
      subprocess.run("sudo reboot", shell=True)
    else:
      self._reset_state = ResetState.FAILED

  def _start_reset(self):
    self._timeout_st = time.monotonic()
    self._resetting_since = time.monotonic()
    self._reset_state = ResetState.RESETTING
    threading.Timer(0.1, self._do_erase).start()

  def _update_state(self):
    super()._update_state()
    if self._reset_state != self._previous_reset_state:
      self._previous_reset_state = self._reset_state
      self._timeout_st = time.monotonic()
    elif self._mode != ResetMode.RECOVER and self._reset_state in (ResetState.NONE, ResetState.FAILED) and \
        (time.monotonic() - self._timeout_st) > TIMEOUT:
      sys.exit(0)

  # ---------- rendering ----------
  def _render_chrome(self, rect: rl.Rectangle):
    dot_x, dot_y = rect.x + 22, rect.y + 18
    for i in range(4):
      rl.draw_circle_v(rl.Vector2(dot_x, dot_y), 10 - i * 2.4, ui.with_alpha(ui.DANGER, 50 + i * 50))
    rl.draw_circle_v(rl.Vector2(dot_x, dot_y), 3.2, ui.TEXT)
    gui_label(rl.Rectangle(rect.x + 36, rect.y + 6, 110, 24), "TOYOTA", 16, ui.TEXT, FontWeight.BOLD,
              TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)
    gui_label(rl.Rectangle(rect.x + 116, rect.y + 6, 90, 24), "AGNOS", 16, ui.ACCENT, FontWeight.MEDIUM,
              TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)

    ver = f"AGNOS {HARDWARE.get_os_version()}"
    chip_w = max(92, len(ver) * 8 + 24)
    draw_pill(rl.Rectangle(rect.x + rect.width - 16 - chip_w, rect.y + 9, chip_w, 20), ver, 11,
              ui.PILL_BG_SOFT, ui.TEXT_DIM, ui.BORDER, FontWeight.MEDIUM, 6)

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
      ui.draw_spinner(cx, rect.y + 82, 18, color=ui.DANGER, dots=10, base=3.0, grow=2.4, alpha0=50, speed=2.8)
      t = rl.get_time()
      dots = "." * (1 + int(t * 2.5) % 3)
      gui_label(rl.Rectangle(x, rect.y + 110, w, 30), TEXT_RESETTING_TITLE + dots, 22, ui.TEXT, FontWeight.BOLD,
                TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)
      gui_label(rl.Rectangle(x, rect.y + 144, w, 20), TEXT_RESETTING_SUBTITLE, 13, ui.TEXT_DIM, FontWeight.NORMAL,
                TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)
      # indeterminate sliding bar（共享 kit 进度条）
      bar = rl.Rectangle(cx - 130, rect.y + 180, 260, 8)
      ui.draw_progress_bar(bar, indeterminate=True, color=ui.DANGER, segments=10)
      elapsed = int(max(0.0, time.monotonic() - self._resetting_since))
      gui_label(rl.Rectangle(x, rect.y + 200, w, 18), TEXT_KEEP_POWER_ELAPSED.format(n=elapsed), 11, ui.TEXT_FAINT,
                FontWeight.NORMAL, TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)
      return

    if st == ResetState.FAILED:
      gui_label(rl.Rectangle(x, rect.y + 56, w, 36), TEXT_FAILED_TITLE, 30, ui.DANGER, FontWeight.BOLD,
                TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)
      gui_label(rl.Rectangle(x, rect.y + 98, w, 22), TEXT_FAILED_SUBTITLE, 14, ui.TEXT_DIM, FontWeight.NORMAL,
                TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)
      self._failed_reboot_button.render(rl.Rectangle(x, rect.y + 156, w, 46))
      return

    if st == ResetState.CONFIRM:
      gui_label(rl.Rectangle(x, rect.y + 40, w, 36), TEXT_CONFIRM_TITLE, 26, ui.DANGER, FontWeight.BOLD,
                TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)
      card = rl.Rectangle(x, rect.y + 84, w, 92)
      draw_card(card, 0.18, ui.CARD, ui.mix(ui.BORDER, ui.DANGER, 0.55), 1.5, glow=True)
      rl.draw_rectangle_rounded(rl.Rectangle(card.x, card.y + 10, 4, card.height - 20), 1.0, 6, ui.DANGER)
      gui_label(rl.Rectangle(card.x + 18, card.y + 12, card.width - 32, 26), TEXT_CONFIRM_DESC, 17, ui.TEXT,
                FontWeight.BOLD, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE, elide_right=True)
      gui_label(rl.Rectangle(card.x + 18, card.y + 42, card.width - 32, 20), TEXT_CONFIRM_HINT, 12, ui.TEXT_DIM,
                FontWeight.NORMAL, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE, elide_right=True)
      gui_label(rl.Rectangle(card.x + 18, card.y + 64, card.width - 32, 18), TEXT_ERASE_NOTICE, 11, ui.TEXT_FAINT,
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

    gui_label(rl.Rectangle(x, rect.y + 40, w, 36), title, 26, ui.TEXT, FontWeight.BOLD,
              TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)
    card = rl.Rectangle(x, rect.y + 84, w, 92)
    draw_card(card, 0.18, ui.CARD, ui.BORDER, 1.5, glow=False)
    rl.draw_rectangle_rounded(rl.Rectangle(card.x, card.y + 10, 4, card.height - 20), 1.0, 6, ui.DANGER)
    gui_label(rl.Rectangle(card.x + 18, card.y + 12, card.width - 32, 26), line1, 18, ui.TEXT, FontWeight.BOLD,
              TextAlignment.LEFT, TextAlignmentVertical.MIDDLE, elide_right=True)
    gui_label(rl.Rectangle(card.x + 18, card.y + 42, card.width - 32, 20), TEXT_ERASE_NOTICE, 12, ui.TEXT_DIM,
              FontWeight.NORMAL, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE, elide_right=True)
    gui_label(rl.Rectangle(card.x + 18, card.y + 64, card.width - 32, 18), TEXT_DEEPER_RESET, 11, ui.TEXT_FAINT,
              FontWeight.NORMAL, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE, elide_right=True)

    btn_y = rect.y + 192
    gap = 10
    bw = (w - gap) / 2
    if self._mode == ResetMode.RECOVER:
      # 数据分区异常：只提供「重启设备」与「格式化并恢复」，不显示取消
      self._reboot_button.render(rl.Rectangle(x, btn_y, bw, 34))
      self._recover_button.render(rl.Rectangle(x + bw + gap, btn_y, bw, 34))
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
