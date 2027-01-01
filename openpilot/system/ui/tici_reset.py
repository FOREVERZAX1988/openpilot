#!/usr/bin/env python3
# Toyota China build of tici_reset.py (big screen: tici / tizi / c3 / c3x).
#
# 设计要点（Toyota）：
#   * 硬编码简体中文（重置页必须永远中文，不依赖 LanguageSetting，故不用 tr()）
#   * 深蓝渐变 + 青色霓虹 + 危险红警示的科技感深色 UI；配色、背景、卡片、药丸、按钮
#     统一取自 system/ui/lib/carrot_ui_kit.py（注入重置 zipapp 的共享组件），通用短文案
#     取自 carrot_texts.py
#   * 状态机：初始提示 -> 二次确认 -> 擦除中（spinner + 进度条 + 已用秒数）-> 失败可重启
#   * 擦除逻辑与原版一致；超时自动退出仅在 USER_RESET 初始页与失败页生效
#     （RECOVER 模式不自动退出，CONFIRM 确认页冻结计时）
import os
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
TEXT_CLEAR_LIST = "将清除以下内容：\n• openpilot 程序与所有参数设置\n• 已保存的 Wi-Fi 与蓝牙配对\n• 行车记录与录屏文件\n• 其他应用与个人数据"
TEXT_CLEAR_NOTE = "清除后需重新安装 openpilot，AGNOS 系统保留。"
TEXT_RESETTING_TITLE = "正在重置设备"
TEXT_RESETTING_BODY = "正在清除用户数据，并格式化数据分区…\n最多需要一分钟，请保持供电，不要断电。"
TEXT_FAILED_TITLE = "重置失败"
TEXT_FAILED_BODY = "重置失败，数据可能未完全清除。请重启设备后重试。"
TEXT_RECOVER_BODY = "无法挂载数据分区，分区可能已损坏。\n按「格式化并恢复」以擦除并重置设备。"
TEXT_RECOVER_ACTION = "格式化并恢复"
TEXT_TRIGGERED_BODY = "已触发系统重置。按取消可继续启动。"
TEXT_COUNTDOWN_SUFFIX = "后自动返回"
TEXT_ELAPSED = "已用 {n} 秒"
TEXT_CANCEL = txt.CANCEL
TEXT_CONFIRM = txt.CONFIRM
TEXT_CONFIRM_RESET = "重置并清除"
TEXT_REBOOT = txt.REBOOT
TEXT_BACK = txt.BACK

MARGIN = 90
TITLE_FONT_SIZE = 96
BUTTON_HEIGHT = 136
BUTTON_SPACING = 36

# 主卡片（2160x1080）：y=330..842，按钮行 854..990；卡片辉光外扩 6px 到 848，与按钮辉光上沿 848 恰好相接不重叠
CARD_Y = 330
CARD_HEIGHT = 512
CARD_RADIUS = 0.05
BODY_FONT_SIZE = 40
BODY_LINE_HEIGHT = 1.1
# 卡片内排版：标题 364..458（字号 76），正文 462..828（高 366），擦除态正文只占 462..652
TITLE_TOP = 34
TITLE_H = 94
BODY_TOP = 132
BODY_H = 366
BODY_H_RESETTING = 190
BAR_TOP = CARD_HEIGHT - 132   # 进度条 y=710..724
BAR_HEIGHT = 14
ELAPSED_TOP = CARD_HEIGHT - 104  # 已用秒数 y=738..782


def draw_background(rect: rl.Rectangle):
  # 危险主题：右上角红色辉光
  ui.draw_background(rect, danger=True)


class ActionButton(ui.KitButton):
  """Large action button: primary (accent) / danger (red) / neutral (glass).

  Thin subclass of the shared kit button with reset-screen defaults (font 48, radius 0.28).
  """

  def __init__(self, label: str, callback=None, style: str = "neutral"):
    super().__init__(label, callback, style=style, font_size=48, radius=0.28)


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
    self._resetting_since = time.monotonic()

    self._warning_texture = gui_app.texture("icons/warning.png", 150, 150)
    self._body_label = UnifiedLabel(self._get_body_text, BODY_FONT_SIZE, text_color=ui.TEXT_DIM,
                                    font_weight=FontWeight.NORMAL, alignment=TextAlignment.LEFT,
                                    alignment_vertical=TextAlignmentVertical.TOP,
                                    wrap_text=True, line_height=BODY_LINE_HEIGHT)

    self._cancel_button = ActionButton(TEXT_CANCEL, self._cancel, "neutral")
    # 入口按钮走危险色：不可逆路径从第一次点击起就以红色示警（RECOVER 时文字改为「格式化并恢复」）
    self._confirm_button = ActionButton(TEXT_CONFIRM, self._confirm, "danger")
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

    # Best effort to wipe NVMe. Never mkfs a still-mounted device: deleter /
    # uploader can hold files on /data/media and make a plain umount fail.
    if HARDWARE.get_device_type() == "tici" and os.path.exists(NVME):
      umount = subprocess.run(f"sudo umount {NVME}", shell=True)
      if umount.returncode != 0:
        subprocess.run(f"sudo umount -l {NVME}", shell=True)
      with open("/proc/mounts", encoding="utf-8") as f:
        still_mounted = NVME in f.read()
      if not still_mounted:
        subprocess.run(f"yes | sudo mkfs.ext4 {NVME}", shell=True)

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
    self._resetting_since = time.monotonic()
    self._reset_state = ResetState.RESETTING
    threading.Timer(0.1, self._do_erase).start()

  def _auto_exit_active(self) -> bool:
    # 自动退出只在「用户重置的初始页」与「失败页」生效：
    #   * RECOVER 初始页不自动退出（数据分区损坏时用户可能正在思考/等救援）
    #   * CONFIRM 页冻结计时（用户正在阅读确认信息）
    #   * RESETTING 页不退出
    if self._reset_state == ResetState.NONE:
      return self._mode != ResetMode.RECOVER
    return self._reset_state == ResetState.FAILED

  def _update_state(self):
    super()._update_state()
    if self._reset_state != self._previous_reset_state:
      self._previous_reset_state = self._reset_state
      self._timeout_st = time.monotonic()
    elif self._auto_exit_active() and (time.monotonic() - self._timeout_st) > TIMEOUT:
      sys.exit(0)

  def _countdown_text(self) -> str:
    remaining = max(0, int(TIMEOUT - (time.monotonic() - self._timeout_st)))
    return f"{remaining // 60}:{remaining % 60:02d} {TEXT_COUNTDOWN_SUFFIX}"

  def _confirm(self):
    if self._reset_state == ResetState.CONFIRM:
      self._start_reset()
    else:
      self._reset_state = ResetState.CONFIRM

  def _get_body_text(self):
    if self._reset_state == ResetState.CONFIRM:
      return TEXT_CONFIRM_BODY + "\n" + TEXT_CLEAR_NOTE
    if self._reset_state == ResetState.RESETTING:
      return TEXT_RESETTING_BODY
    if self._reset_state == ResetState.FAILED:
      return TEXT_FAILED_BODY
    if self._mode == ResetMode.RECOVER:
      return TEXT_RECOVER_BODY
    return TEXT_TRIGGERED_BODY + "\n" + TEXT_CLEAR_LIST + "\n" + TEXT_CLEAR_NOTE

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
      return TEXT_MODE_RESETTING, ui.ACCENT
    if self._reset_state == ResetState.FAILED:
      return TEXT_MODE_FAILED, ui.DANGER
    if self._reset_state == ResetState.CONFIRM:
      return TEXT_MODE_CONFIRM, ui.DANGER
    if self._mode == ResetMode.RECOVER:
      return TEXT_MODE_RECOVER, ui.ACCENT
    return TEXT_MODE_USER, ui.DANGER

  def _render(self, _):
    rect = rl.Rectangle(0, 0, gui_app.width, gui_app.height)
    draw_background(rect)

    # chrome: brand lockup + version chip（共享 kit）
    ui.draw_brand(rect, HARDWARE.get_os_version(), margin=MARGIN, danger=True)

    # page title + mode chip
    gui_label(rl.Rectangle(rect.x + MARGIN, rect.y + 150, 900, 130), TEXT_TITLE, TITLE_FONT_SIZE, ui.TEXT,
              FontWeight.BOLD, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)
    chip_text, chip_color = self._mode_chip()
    chip_w = max(220, len(chip_text) * 44 + 72)
    chip = rl.Rectangle(rect.x + rect.width - MARGIN - chip_w, rect.y + 190, chip_w, 64)
    ui.draw_pill(chip, chip_text, 32, ui.mix(ui.CARD, chip_color, 0.14), chip_color,
                 ui.mix(ui.BORDER, chip_color, 0.45), FontWeight.MEDIUM, 24)

    # 自动退出倒计时（仅 USER_RESET 初始页 / 失败页显示；位于页面标题与卡片之间，y=284..320）
    if self._auto_exit_active():
      gui_label(rl.Rectangle(rect.x + MARGIN, rect.y + 284, 720, 36), self._countdown_text(), 27, ui.TEXT_FAINT,
                FontWeight.NORMAL, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE, elide_right=False)

    # main card
    card = rl.Rectangle(rect.x + MARGIN, rect.y + CARD_Y, rect.width - MARGIN * 2, CARD_HEIGHT)
    border = ui.mix(ui.BORDER, ui.DANGER, 0.55) if self._reset_state in (ResetState.CONFIRM, ResetState.FAILED) else ui.BORDER
    ui.draw_card(card, CARD_RADIUS, ui.CARD, border, 2.5, glow=ui.GLOW_DANGER)
    rl.draw_rectangle_rounded(rl.Rectangle(card.x, card.y + 30, 10, card.height - 60), 1.0, 10, ui.DANGER)

    icon_cx, icon_cy = card.x + 150, card.y + card.height / 2
    if self._reset_state == ResetState.RESETTING:
      ui.draw_spinner(icon_cx, icon_cy, 62, color=ui.DANGER, dots=12, base=10, grow=8, alpha0=40, speed=2.6)
    else:
      rl.draw_texture_ex(self._warning_texture, rl.Vector2(icon_cx - 75, icon_cy - 75), 0.0, 1.0,
                         rl.Color(255, 255, 255, 255))

    tx = card.x + 290
    tw = card.width - 360
    title = self._state_title()
    title_color = ui.DANGER if self._reset_state == ResetState.FAILED else ui.TEXT
    gui_label(rl.Rectangle(tx, card.y + TITLE_TOP, tw, TITLE_H), title, 76, title_color, FontWeight.BOLD,
              TextAlignment.LEFT, TextAlignmentVertical.MIDDLE, elide_right=True)
    res = self._reset_state == ResetState.RESETTING
    body_h = BODY_H_RESETTING if res else BODY_H
    self._body_label.render(rl.Rectangle(tx, card.y + BODY_TOP, tw, body_h))

    # 擦除中：卡片内正文下方 = 不定进度条 + 已用秒数
    if res:
      bar = rl.Rectangle(tx, card.y + BAR_TOP, tw, BAR_HEIGHT)
      ui.draw_progress_bar(bar, indeterminate=True, color=ui.DANGER)
      elapsed = int(max(0.0, time.monotonic() - self._resetting_since))
      gui_label(rl.Rectangle(tx, card.y + ELAPSED_TOP, tw, 44), TEXT_ELAPSED.format(n=elapsed), 30, ui.TEXT_DIM,
                FontWeight.MEDIUM, TextAlignment.LEFT, TextAlignmentVertical.MIDDLE, elide_right=False)

    # buttons
    button_y = rect.y + rect.height - MARGIN - BUTTON_HEIGHT
    if res:
      # 擦除进行中：无按钮，卡片内 spinner + 进度条 + 提示文字已足够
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
        self._confirm_button.set_text(TEXT_RECOVER_ACTION)
      else:
        self._cancel_button.render(rl.Rectangle(rect.x + MARGIN, button_y, bw, BUTTON_HEIGHT))
        self._confirm_button.set_text(TEXT_CONFIRM)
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
