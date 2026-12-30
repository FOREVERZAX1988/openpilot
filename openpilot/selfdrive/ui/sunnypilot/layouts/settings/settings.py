"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
from dataclasses import dataclass
from enum import IntEnum

import raylib_nb as rl
from openpilot.selfdrive.ui.layouts.settings import settings as OP
from openpilot.selfdrive.ui.layouts.settings.imu_calibration import ImuCalibrationLayout
from openpilot.selfdrive.ui.layouts.settings.toggles import TogglesLayout
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.bluetooth import BluetoothLayout
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.cruise import CruiseLayout
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.developer import DeveloperLayoutSP
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.device import DeviceLayoutSP
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.display import DisplayLayout
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.models import ModelsLayout
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.bluetooth_settings import CarrotBluetoothLayout
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.carrot_tuning import CarrotTuningLayout
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.cloud import CloudLayout
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.navigation import NavigationLayout
from openpilot.system.ui.widgets.network import NetworkUI
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.osm import OSMLayout
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.software import SoftwareLayoutSP
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.storage import StorageLayout
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.steering import SteeringLayout
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.trips import TripsLayout
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.vehicle import VehicleLayout
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.visuals import VisualsLayout
from openpilot.system.ui.lib.application import gui_app, MousePos
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.lib.wifi_manager import WifiManager
from openpilot.system.ui.sunnypilot.lib.styles import style
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.scroller_tici import Scroller

OP.PANEL_COLOR = rl.Color(10, 10, 10, 255)
ICON_SIZE = 70
PANEL_FRAME = 40  # the black around the panel, past its rounded corners

# Upstream now ships its own BLUETOOTH panel (base PanelType.BLUETOOTH = 2) and this
# fork used to append "BLUETOOTH" on top of it. enum.IntEnum raises TypeError on a
# duplicate member name, and this module is imported by the ui entrypoint, so the
# whole UI died at import and the manager restart-looped it once a second (dead boot
# screen). Append only names upstream does not already provide: upstream panels keep
# their order and values, and BLUETOOTH still maps to CarrotBluetoothLayout below.
_BASE_PANEL_NAMES = [es.name for es in OP.PanelType]
_EXTRA_PANEL_NAMES = [
    "BLUETOOTH",
    "SUNNYLINK",
    "MODELS",
    "STORAGE",
    "STEERING",
    "CRUISE",
    "VISUALS",
    "DISPLAY",
    "OSM",
    "NAVIGATION",
    "CARROT",
    "TRIPS",
    "VEHICLE",
    # OP.PanelType already carries BLUETOOTH; this is the fork's Bluetooth HID remote page,
    # kept as its own entry next to upstream's phone-connection page
    "BLUETOOTH_REMOTE",
]
PanelType = IntEnum(  # type: ignore[assignment] # ty: ignore[invalid-assignment]
  "PanelType",
  _BASE_PANEL_NAMES + [n for n in _EXTRA_PANEL_NAMES if n not in _BASE_PANEL_NAMES],
  start=0,
)
OP.PanelType = PanelType  # type: ignore[assignment] # ty: ignore[invalid-assignment]


@dataclass
class PanelInfo(OP.PanelInfo):
  icon: str = ""


class NavButton(Widget):
  def __init__(self, parent, p_type, p_info):
    super().__init__()
    self.parent = parent
    self.panel_type = p_type
    self.panel_info = p_info
    # Activate ourselves instead of leaving hit testing to SettingsLayoutSP, which used to
    # scan the panel_info.button_rect rects filled in below. The sidebar is a Scroller and
    # Scroller skips the render of rows outside its viewport, so those rects keep the
    # position the row had the last time it was on screen; a tap landing on a visible row
    # could match the stale rect of a row that had already scrolled off (the parent took
    # the first match in panel order) and switched to a panel that was not on screen at
    # all. Going through the widget means the rect is the one the row is drawn at, and a
    # row that is not rendered cannot be touched.
    self.set_click_callback(self._activate)

  def _activate(self) -> None:
    self.parent.set_current_panel(self.panel_type)

  def _render(self, rect):
    is_selected = self.panel_type == self.parent._current_panel
    text_color = OP.TEXT_SELECTED if is_selected else OP.TEXT_NORMAL
    content_x = rect.x + 90
    panel_name = tr(self.panel_info.name)
    text_size = measure_text_cached(self.parent._font_medium, panel_name, 65)

    # Draw background if selected
    if is_selected:
      self.container_rect = rl.Rectangle(
        content_x - 50, rect.y, OP.SIDEBAR_WIDTH - 50, OP.NAV_BTN_HEIGHT
      )
      rl.draw_rectangle_rounded(self.container_rect, 0.2, 5, OP.CLOSE_BTN_COLOR)

    if self.panel_info.icon:
      icon_texture = gui_app.texture(self.panel_info.icon, ICON_SIZE, ICON_SIZE, keep_aspect_ratio=True)
      rl.draw_texture_ex(icon_texture, rl.Vector2(content_x, rect.y + (OP.NAV_BTN_HEIGHT - icon_texture.height) / 2), 0.0, 1.0, rl.WHITE)
      content_x += ICON_SIZE + 20

    # Draw button text (right-aligned)
    text_pos = rl.Vector2(
      content_x,
      rect.y + (OP.NAV_BTN_HEIGHT - text_size.y) / 2
    )
    rl.draw_text_ex(self.parent._font_medium, panel_name, text_pos, 55, 0, text_color)


class SettingsLayoutSP(OP.SettingsLayout):
  paints_background = True

  def __init__(self):
    OP.SettingsLayout.__init__(self)
    self._nav_items: list[Widget] = []

    # Create sidebar scroller
    self._sidebar_scroller = Scroller([], spacing=0, line_separator=False, pad_end=False)

    # Panel configuration
    self._wifi_manager = WifiManager()
    self._wifi_manager.set_active(False)

    self._build_panels()

    # 面板在构造期直接求值 tr()（非 lambda），切换语言后旧文案会一直显示到重启。
    # 注册重建回调：语言切换应用后（帧间、字体已重建）整体重建面板，
    # 所有构造期 tr() 用新语言的翻译字典重新求值。
    gui_app.add_language_change_listener(self._rebuild_panels)

  def _build_panels(self):
    self._panels = {
      OP.PanelType.DEVICE: PanelInfo(tr_noop("Device"), DeviceLayoutSP(), icon="../../sunnypilot/selfdrive/assets/offroad/icon_home.png"),
      OP.PanelType.NETWORK: PanelInfo(tr_noop("Network"), NetworkUI(self._wifi_manager), icon="icons/network.png"),
      OP.PanelType.BLUETOOTH: PanelInfo(tr_noop("Bluetooth"), BluetoothLayout(), icon="../../sunnypilot/selfdrive/assets/offroad/icon_bluetooth.png"),
      OP.PanelType.BLUETOOTH_REMOTE: PanelInfo(tr_noop("Bluetooth Remote"), CarrotBluetoothLayout(), icon="icons/bluetooth.png"),
      # zoompilot: Cloud holds Send a Drive (zoomlink), sunnylink and Firehose (settings/cloud.py)
      OP.PanelType.SUNNYLINK: PanelInfo(tr_noop("Cloud"), CloudLayout(), icon="../../sunnypilot/selfdrive/assets/offroad/icon_cloud.png"),
      OP.PanelType.TOGGLES: PanelInfo(tr_noop("Toggles"), TogglesLayout(), icon="../../sunnypilot/selfdrive/assets/offroad/icon_toggle.png"),
      OP.PanelType.SOFTWARE: PanelInfo(tr_noop("Software"), SoftwareLayoutSP(), icon="../../sunnypilot/selfdrive/assets/offroad/icon_software.png"),
      OP.PanelType.MODELS: PanelInfo(tr_noop("Models"), ModelsLayout(), icon="../../sunnypilot/selfdrive/assets/offroad/icon_models.png"),
      OP.PanelType.STORAGE: PanelInfo(tr_noop("Storage"), StorageLayout(), icon="../../sunnypilot/selfdrive/assets/offroad/icon_models.png"),
      OP.PanelType.STEERING: PanelInfo(tr_noop("Steering"), SteeringLayout(), icon="../../sunnypilot/selfdrive/assets/offroad/icon_lateral.png"),
      OP.PanelType.CRUISE: PanelInfo(tr_noop("Cruise"), CruiseLayout(), icon="icons/speed_limit.png"),
      OP.PanelType.VISUALS: PanelInfo(tr_noop("Visuals"), VisualsLayout(), icon="../../sunnypilot/selfdrive/assets/offroad/icon_visuals.png"),
      OP.PanelType.DISPLAY: PanelInfo(tr_noop("Display"), DisplayLayout(), icon="../../sunnypilot/selfdrive/assets/offroad/icon_display.png"),
      OP.PanelType.OSM: PanelInfo(tr_noop("OSM"), OSMLayout(), icon="../../sunnypilot/selfdrive/assets/offroad/icon_map.png"),
      OP.PanelType.NAVIGATION: PanelInfo(tr_noop("Navigation"), NavigationLayout(), icon="../../sunnypilot/selfdrive/assets/offroad/icon_map.png"),
      # Carrot is its own subsystem (tuning, its own web panel, nav fusion), not a
      # sub-page of Navigation - so it gets a top-level entry instead of living at the
      # bottom of the Navigation list.
      OP.PanelType.CARROT: PanelInfo(tr_noop("Carrot"), CarrotTuningLayout(None), icon="../../sunnypilot/selfdrive/assets/offroad/icon_map.png"),
      OP.PanelType.TRIPS: PanelInfo(tr_noop("Trips"), TripsLayout(), icon="../../sunnypilot/selfdrive/assets/offroad/icon_trips.png"),
      OP.PanelType.VEHICLE: PanelInfo(tr_noop("Vehicle"), VehicleLayout(), icon="../../sunnypilot/selfdrive/assets/offroad/icon_vehicle.png"),
      OP.PanelType.IMU_CALIBRATION: PanelInfo(tr_noop("IMU Calibration"), ImuCalibrationLayout(), icon="icons/shell.png"),
      OP.PanelType.DEVELOPER: PanelInfo(tr_noop("Developer"), DeveloperLayoutSP(), icon="icons/shell.png"),
    }

    device_layout = self._panels[OP.PanelType.DEVICE].instance
    device_layout.set_preview_callback(self._enter_onroad_preview)

  def _rebuild_panels(self):
    # 切换语言后由 gui_app 在帧间调用：销毁旧面板实例并以当前语言重建。
    # 保留当前面板选择与 WifiManager（网络扫描状态不丢）。
    try:
      self._panels[self._current_panel].instance.hide_event()
    except Exception:
      pass
    self._build_panels()
    # 侧边栏 NavButton 在首次绘制时一次性创建，持有旧 PanelInfo 的引用并把点击
    # 热区写进 panel_info.button_rect（旧对象）；_handle_mouse_release 遍历的是
    # 新 _panels 字典，新 PanelInfo 的 button_rect 永远是零矩形 → 侧边栏全部
    # 点不动。这里同步重建导航按钮与滚动容器，让热区写回新 PanelInfo。
    self._nav_items = []
    self._sidebar_scroller = Scroller([], spacing=0, line_separator=False, pad_end=False)
    try:
      self._panels[self._current_panel].instance.show_event()
    except Exception:
      pass

  def set_current_panel(self, panel_type):
    # zoompilot: Firehose is a page inside Cloud; the home screen's Firehose prompt still opens it
    if panel_type == PanelType.FIREHOSE or panel_type == OP.PanelType.FIREHOSE:
      super().set_current_panel(OP.PanelType.SUNNYLINK)
      self._panels[OP.PanelType.SUNNYLINK].instance.open_page("firehose")
      return
    super().set_current_panel(panel_type)

  def _draw_current_panel(self, rect: rl.Rectangle):
    # only the edges, as the panel covers the rest (MainLayout does not clear the screen for settings)
    rl.draw_rectangle_lines_ex(rect, PANEL_FRAME, rl.BLACK)
    super()._draw_current_panel(rect)

  def _draw_sidebar(self, rect: rl.Rectangle):
    rl.draw_rectangle_rec(rect, OP.SIDEBAR_COLOR)

    # Close button
    close_btn_rect = rl.Rectangle(
      rect.x + style.ITEM_PADDING * 3, rect.y + style.ITEM_PADDING * 2, style.CLOSE_BTN_SIZE, style.CLOSE_BTN_SIZE
    )

    pressed = (rl.is_mouse_button_down(rl.MouseButton.MOUSE_BUTTON_LEFT) and
               rl.check_collision_point_rec(rl.get_mouse_position(), close_btn_rect))
    close_color = OP.CLOSE_BTN_PRESSED if pressed else OP.CLOSE_BTN_COLOR
    rl.draw_rectangle_rounded(close_btn_rect, 1.0, 20, close_color)

    icon_color = rl.Color(255, 255, 255, 255) if not pressed else rl.Color(220, 220, 220, 255)
    icon_dest = rl.Rectangle(
      close_btn_rect.x + (close_btn_rect.width - self._close_icon.width) / 2,
      close_btn_rect.y + (close_btn_rect.height - self._close_icon.height) / 2,
      self._close_icon.width,
      self._close_icon.height,
    )
    rl.draw_texture_pro(
      self._close_icon,
      rl.Rectangle(0, 0, self._close_icon.width, self._close_icon.height),
      icon_dest,
      rl.Vector2(0, 0),
      0,
      icon_color,
    )

    # Store close button rect for click detection
    self._close_btn_rect = close_btn_rect

    # Navigation buttons with scroller
    if not self._nav_items:
      for panel_type, panel_info in self._panels.items():
        nav_button = NavButton(self, panel_type, panel_info)
        nav_button.rect.width = rect.width - 100  # Full width minus padding
        nav_button.rect.height = OP.NAV_BTN_HEIGHT
        self._nav_items.append(nav_button)
        self._sidebar_scroller.add_widget(nav_button)

    # Draw navigation section with scroller
    nav_rect = rl.Rectangle(
      rect.x,
      self._close_btn_rect.height + style.ITEM_PADDING * 4,  # Starting Y position for nav items
      rect.width,
      rect.height - 300  # Remaining height after close button
    )

    if self._nav_items:
      self._sidebar_scroller.render(nav_rect)
      return

  def _handle_mouse_release(self, mouse_pos: MousePos) -> None:
    # Check close button: it is drawn inline on every frame, so its rect is never stale.
    if rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self._close_btn_rect):
      if self._close_callback:
        self._close_callback()
    # The sidebar rows are not checked here: NavButton clicks itself, so a tap can only
    # ever resolve against the row that is actually drawn under the finger.

  def show_event(self):
    super().show_event()
    self._panels[self._current_panel].instance.show_event()
    self._sidebar_scroller.show_event()
