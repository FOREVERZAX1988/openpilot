"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""

import time

import raylib_nb as rl

from openpilot.selfdrive.ui.sunnypilot.layouts.settings.bluetooth_settings import CarrotBluetoothLayout
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.connect_phone import ConnectPhoneLayout
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.system.ble import grants
from openpilot.sunnypilot.system.ble.connect_phone import remove_phone
from openpilot.system.ui.lib.application import FontWeight, TextAlignment, TextAlignmentVertical, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.sunnypilot.widgets.list_view import button_item_sp, simple_button_item_sp, toggle_item_sp
from openpilot.system.ui.widgets import DialogResult, Widget
from openpilot.system.ui.widgets.button import Button, ButtonStyle
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
from openpilot.system.ui.widgets.label import gui_label
from openpilot.system.ui.widgets.list_view import ITEM_TEXT_FONT_SIZE
from openpilot.system.ui.widgets.scroller_tici import Scroller

POLL_INTERVAL = 1.0
NAME_MAX_WIDTH = 1000  # px at the list font: leaves room for REMOVE in the settings panel


def _fit_name(name: str) -> str:
  # a phone name is up to 80 bytes; list titles are single line and never elided by stock
  font = gui_app.font(FontWeight.NORMAL)
  if measure_text_cached(font, name, ITEM_TEXT_FONT_SIZE).x <= NAME_MAX_WIDTH:
    return name
  while name and measure_text_cached(font, name + "...", ITEM_TEXT_FONT_SIZE).x > NAME_MAX_WIDTH:
    name = name[:-1]
  return name.rstrip() + "..."


class CarrotBluetoothPage(Widget):
  """Full-screen page hosting the fork's Bluetooth HID remote panel.

  The remote panel is written as a settings panel (it expects the rect the
  sidebar leaves free and has no back button of its own), so pushing it needs
  a thin host that paints the background and offers a way back.
  """

  BACK_H = 140

  def __init__(self):
    super().__init__()
    self._inner = CarrotBluetoothLayout()
    self._back_btn = Button(tr("Back"), lambda: gui_app.pop_widget(), button_style=ButtonStyle.NORMAL,
                            font_size=46, border_radius=15)

  def show_event(self):
    self._inner.show_event()

  def hide_event(self):
    self._inner.hide_event()

  def _render(self, rect):
    rl.draw_rectangle_rec(rect, rl.Color(10, 10, 10, 255))
    self._back_btn.render(rl.Rectangle(rect.x + 40, rect.y + 30, 260, 80))
    gui_label(rl.Rectangle(rect.x + 340, rect.y + 30, rect.width - 680, 80), tr("Bluetooth remote"), 54,
              rl.WHITE, FontWeight.MEDIUM, TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)
    self._inner.render(rl.Rectangle(rect.x, rect.y + self.BACK_H, rect.width, rect.height - self.BACK_H))


class BluetoothLayout(Widget):
  def __init__(self):
    super().__init__()
    self._bluetooth_toggle = toggle_item_sp(
      title=lambda: tr("Bluetooth"),
      description=lambda: tr("Allow phones to connect to this device over Bluetooth."),
      param="BluetoothAllowed",
    )
    self._connect_phone_button = simple_button_item_sp(
      button_text=lambda: tr("Connect phone"),
      callback=lambda: gui_app.push_widget(ConnectPhoneLayout()),
      enabled=lambda: self._bluetooth_toggle.action_item.get_state(),
    )

    self._phone_items = []
    self._grants: list[dict] | None = None
    self._last_poll = float("-inf")

    # The fork's Bluetooth HID remote (pair + button mapping) lives one level down from
    # this page: one "Bluetooth" entry in the settings sidebar, not two.
    self._remote_button = button_item_sp(
      title=lambda: tr("Bluetooth remote"),
      description=lambda: tr("Pair a Bluetooth remote and map its buttons."),
      button_text=lambda: tr("Open"),
      callback=lambda: gui_app.push_widget(CarrotBluetoothPage()),
    )

    self._scroller = Scroller([self._bluetooth_toggle, self._connect_phone_button, self._remote_button],
                              line_separator=True, spacing=0)

  def _update_state(self):
    now = time.monotonic()
    if now - self._last_poll < POLL_INTERVAL:
      return
    self._last_poll = now
    phones = grants.load(ui_state.params)
    if phones != self._grants:
      self._grants = phones
      self._rebuild_phone_items()

  def _rebuild_phone_items(self):
    for item in self._phone_items:
      self._scroller._items.remove(item)
    self._phone_items = [self._phone_item(phone) for phone in self._grants or []]
    for item in self._phone_items:
      self._scroller.add_widget(item)
    # phone rows sit above the remote entry; add_widget only appends
    self._scroller._items.remove(self._remote_button)
    self._scroller.add_widget(self._remote_button)

  def _phone_item(self, phone: dict):
    spki, name = phone["spki"], _fit_name(phone["name"])
    return button_item_sp(title=name, button_text=lambda: tr("REMOVE"), callback=lambda: self._remove(spki, name))

  def _remove(self, spki: str, name: str):
    def done(result: DialogResult):
      if result == DialogResult.CONFIRM:
        remove_phone(ui_state.params, spki)
    gui_app.push_widget(ConfirmDialog(tr("Remove \"{}\"?").format(name), tr("Remove"), tr("Cancel"), callback=done))

  def _render(self, rect):
    self._scroller.render(rect)
