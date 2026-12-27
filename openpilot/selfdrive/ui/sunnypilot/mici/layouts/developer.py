"""
Copyright (c) 2026-, Zeph Leggett.

This file is part of zoompilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import os
from pathlib import Path

from openpilot.common.hardware import PC
from openpilot.common.hardware.hw import Paths
from openpilot.selfdrive.ui.mici.layouts.settings.developer import DeveloperLayoutMici
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigParamControl
from openpilot.selfdrive.ui.mici.widgets.dialog import BigDialog, SettingDescriptionDialog
from openpilot.selfdrive.ui.sunnypilot import race_probe_page
from openpilot.selfdrive.ui.sunnypilot.eps_flash_page import PARK_FIRST, is_mazda, page_allowed
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr
# NOTE: there is deliberately no module-level UIStateSP singleton --
# sunnypilot/ui_state.py exposes UIStateSP as a class with staticmethods, and
# callers pass the stock `ui_state` singleton in (see blendful.py / model_renderer.py).

PREBUILT_PATH = os.path.join(Paths.comma_home(), "prebuilt") if PC else "/data/openpilot/prebuilt"


def open_eps_flash():
  """The entry here and the home screen's alerts. Out of park it says so: a grey button would not say why."""
  if not page_allowed():
    gui_app.push_widget(BigDialog(*PARK_FIRST, gui_app.texture("icons_mici/setup/warning.png", 64, 58)))
    return
  from openpilot.selfdrive.ui.sunnypilot.mici.layouts.eps_flash import EpsFlashLayoutMici
  gui_app.push_widget(EpsFlashLayoutMici())


class DeveloperLayoutMiciSP(DeveloperLayoutMici):
  def __init__(self):
    super().__init__()
    # Jetlink holds the USB port that ADB needs
    self._adb_toggle.set_enabled(lambda: ui_state.is_offroad() and not ui_state.adb_blocked)
    # the alpha switch lives in the alpha longitudinal panel
    self._scroller.items.remove(self._alpha_long_toggle)

    self._show_advanced_toggle = BigParamControl(tr("show advanced controls"), "ShowAdvancedControls",
                                                 description=tr("Toggles the visibility of advanced zoompilot controls.\n" +
                                                                "It only changes which toggles are shown, not whether they are enabled."))
    self._github_runner_toggle = BigParamControl(tr("github runner service"), "EnableGithubRunner",
                                                 description=tr("Enables or disables the GitHub runner service."))
    self._copyparty_toggle = BigParamControl(tr("copyparty service"), "EnableCopyparty",
                                             description=tr("copyparty is a file server: download your routes, view your logs and edit files " +
                                                            "from a browser.\n" +
                                                            "Connect to your comma locally via its IP address."))
    self._quickboot_toggle = BigParamControl(tr("quickboot mode"), "QuickBootToggle", toggle_callback=self._on_quickboot_toggled,
                                             description=tr("When toggled on, this creates a prebuilt file to allow accelerated boot times.\n" +
                                                            "When toggled off, it removes the prebuilt file so compilation of " +
                                                            "locally edited cpp files can be made."))

    # insert the advanced group before the debug toggles at the end
    advanced = [self._show_advanced_toggle, self._github_runner_toggle, self._copyparty_toggle, self._quickboot_toggle]
    items = self._scroller.items
    for i, item in enumerate(advanced):
      items.insert(items.index(self._debug_mode_toggle) + i, item)

    self._refresh_toggles = self._refresh_toggles + (
      ("ShowAdvancedControls", self._show_advanced_toggle),
      ("EnableGithubRunner", self._github_runner_toggle),
      ("EnableCopyparty", self._copyparty_toggle),
      ("QuickBootToggle", self._quickboot_toggle),
    )

    self._is_release_branch = ui_state.is_release or ui_state.params.get_bool("IsReleaseSpBranch")
    self._is_development_branch = ui_state.params.get_bool("IsTestedBranch") or ui_state.params.get_bool("IsDevelopmentBranch")

    # mirror the prebuilt file in case it changed outside this panel
    if (prebuilt_file := os.path.exists(PREBUILT_PATH)) != ui_state.params.get_bool("QuickBootToggle"):
      ui_state.params.put_bool("QuickBootToggle", prebuilt_file)
      self._quickboot_toggle.set_checked(prebuilt_file)

    self._update_advanced_visibility()
    self._update_agent_description()

    # Mazda EPS back up / flash / restore (sunnypilot/system/eps_flash); epsflashd runs offroad only, and the page holds
    # the device offroad while it is open
    self._eps_flash_btn = BigButton(tr("EPS firmware"), tr("back up, update, restore"))
    self._eps_flash_btn.set_click_callback(open_eps_flash)
    self._eps_flash_btn.set_visible(is_mazda)
    self._scroller.add_widget(self._eps_flash_btn)

    # Mazda's parked radar race test (sunnypilot/system/race_probe); raceprobed runs offroad only, and the page
    # holds the device offroad while it is open, as the EPS page does
    self._race_probe_btn = BigButton(tr("radar race test"), tr("parked, engine on"))
    self._race_probe_btn.set_click_callback(self._open_race_probe)
    self._race_probe_btn.set_visible(race_probe_page.offered)
    self._race_probe_btn.set_enabled(page_allowed)
    self._scroller.add_widget(self._race_probe_btn)

  def _update_agent_description(self):
    # append the agent web address to the AI agent toggle's long-press description,
    # mirroring Big GUI layouts/settings/developer.py _agent_description
    description = tr("Built-in AI agent, offroad only. Browser access on port 5095; the password is shown below.")
    address = ui_state.params.get("NetworkAddress")
    if address:
      description += "\n" + f"http://{address}:5095"
    self._agent_toggle.set_long_press_callback(
      lambda: gui_app.push_widget(SettingDescriptionDialog(tr("AI agent"), description,
                                                           gui_app.texture("icons_mici/settings/developer/ssh.png", 82, 82))))

  @staticmethod
  def _on_quickboot_toggled(state: bool):
    if state:
      Path(PREBUILT_PATH).touch(exist_ok=True)
    else:
      os.remove(PREBUILT_PATH)
    ui_state.params.put_bool("QuickBootToggle", state)

  def _update_advanced_visibility(self):
    show_advanced = ui_state.params.get_bool("ShowAdvancedControls")
    self._copyparty_toggle.set_visible(show_advanced)
    self._github_runner_toggle.set_visible(show_advanced and not self._is_release_branch)
    self._quickboot_toggle.set_visible(show_advanced and not (self._is_release_branch or self._is_development_branch))
    # quickboot needs the package manager out of the way
    self._quickboot_toggle.set_enabled(ui_state.params.get_bool("DisableUpdates"))

  def _update_toggles(self):
    super()._update_toggles()
    self._update_advanced_visibility()
    self._update_agent_description()

  @staticmethod
  def _open_race_probe():
    from openpilot.selfdrive.ui.sunnypilot.mici.layouts.race_probe import RaceProbeLayoutMici
    gui_app.push_widget(RaceProbeLayoutMici())
