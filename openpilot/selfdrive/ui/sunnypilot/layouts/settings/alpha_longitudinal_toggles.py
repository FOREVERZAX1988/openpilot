"""
Copyright (c) 2026-, Zeph Leggett.

This file is part of zoompilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

The alpha switch, on a Mazda how alpha long takes the car (radar teardown or radar race), and the
modes that run on openpilot longitudinal control, at the top of the tizi Cruise panel.
Developer drops its copy of the alpha switch (DeveloperLayoutSP) so it appears once.
"""
import types
from opendbc.sunnypilot.car.mazda.long_mode import RADAR_MODE_PARAM, RADAR_MODE_TEARDOWN, race_offered, race_verified
from openpilot.selfdrive.ui.sunnypilot.longitudinal_mode import longitudinal_reachable
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.sunnypilot.widgets.list_view import multiple_button_item_sp, toggle_item_sp
from openpilot.system.ui.widgets import DialogResult
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog, alert_dialog

# upstream's warning (developer.py), with our name; its advice to turn on experimental mode is moot
# now the driving model drives the gas and brakes by default
ALPHA_LONGITUDINAL_DESCRIPTION = tr_noop(
  "<b>WARNING: zoompilot longitudinal control is in alpha for this car and may disable Automatic Emergency Braking (AEB).</b><br><br>" +
  "On this car, zoompilot defaults to the car's built-in ACC instead of zoompilot's longitudinal control. " +
  "Enable this to switch to zoompilot longitudinal control. " +
  "Changing this setting will restart zoompilot if the car is powered on."
)

# Kept for the experimental-mode confirmation dialog (sp's mode-state flow below),
# which upstream deleted along with chill.
LEGACY_CHILL_DESCRIPTION = tr_noop(
  "The older way to drive the gas and brakes: hold your set speed and follow the car ahead. " +
  "It won't stop for red lights or stop signs.<br><br>" +
  "Off, the default, lets the driving model drive the gas and brakes as it thinks a human would, " +
  "including stopping for red lights and stop signs. The set speed is then a maximum."
)


class AlphaLongitudinalToggles:
  """Not a panel: CruiseLayout lists `items` in its own scroller and drives the two hooks."""
  def __init__(self):
    self._alpha_long_toggle = toggle_item_sp(
      title=lambda: tr("Alpha Longitudinal"),
      description=lambda: tr(ALPHA_LONGITUDINAL_DESCRIPTION),
      callback=self._on_alpha_long,
      enabled=ui_state.is_offroad,
      sync_param="AlphaLongitudinalEnabled")

    # Mazda, wherever the race is offered (long_mode.race_offered): radar teardown (the default) or the race, read at
    # the car start; onroad a change cycles onroad after any radar hand-back. Live only with alpha long on.
    self._radar_mode = multiple_button_item_sp(
      title=lambda: tr("Radar Method"),
      description=lambda: tr("Radar Disabled: the default, tested method. Vision only.<br>" +
                             "Radar Active: keeps the radar on for leads.") + self._unverified_note() +
                          "<br>" + tr("Changes only while disengaged."),
      buttons=[lambda: tr("Radar Disabled"), lambda: tr("Radar Active")], button_width=500,
      selected_index=RADAR_MODE_TEARDOWN, param=RADAR_MODE_PARAM, inline=False,
      # buttons in RADAR_MODE_* order: the index is the stored value
      callback=lambda i: ui_state.set_car_setup_param(RADAR_MODE_PARAM, i))
    self._radar_mode.action_item.set_enabled(lambda: not ui_state.engaged and ui_state.has_longitudinal_control)

    self._set_speed_toggle = toggle_item_sp(
      title=lambda: tr("Set Speed Assist"),
      description=lambda: tr("Drive toward your set speed and following distance whenever the driving model " +
                             "holds back. The model still makes every slowdown. The onroad button and a long press " +
                             "of the distance button switch it too."),
      param="ExperimentalModeSetSpeed")

    self._refresh_toggles = (
      ("AlphaLongitudinalEnabled", self._alpha_long_toggle),
      ("ExperimentalModeSetSpeed", self._set_speed_toggle),
    )
    self.items = [self._alpha_long_toggle, self._radar_mode, self._set_speed_toggle]

    ui_state.add_offroad_transition_callback(self.refresh)
    ui_state.add_engaged_transition_callback(self.refresh)

  def update_state(self):
    CP = ui_state.CP
    has_long = CP is not None and ui_state.has_longitudinal_control
    # CP is None means nothing has fingerprinted this car yet (fresh install, or /data
    # rebuilt after a factory reset). Hiding the row then reads as "the feature is gone",
    # which is exactly how it looked after the rebuild, while the car may well support it.
    # Keep it on screen and dead until a drive fills CP in; hide it only when a car we
    # have actually seen does not offer alpha longitudinal.
    alpha_available = CP is not None and CP.alphaLongitudinalAvailable
    self._alpha_long_toggle.set_visible(alpha_available or CP is None)
    self._alpha_long_toggle.action_item.set_enabled(alpha_available and ui_state.is_offroad())
    self._radar_mode.set_visible(CP is not None and race_offered(CP))
    self._set_speed_toggle.set_visible(longitudinal_reachable(ui_state))
    # alpha off: locked, keeping its value
    self._set_speed_toggle.action_item.set_enabled(has_long)

  def refresh(self):
    for key, item in self._refresh_toggles:
      item.action_item.set_state(ui_state.params.get_bool(key))

  @staticmethod
  def _unverified_note() -> str:
    CP = ui_state.CP
    if CP is None or race_verified(CP):
      return ""
    return "<br>" + tr("Radar Active is not validated on this car's PCM.")

  @staticmethod
  def _confirm(item, callback) -> None:
    content = f"<h1>{item.title}</h1><br><p>{item.description}</p>"
    # The store still holds the old value until the driver answers, so a switch that
    # follows the store would flip back behind the dialog. Paused for the dialog's life,
    # then re-read through the callback's own set_state/refresh path.
    #
    # Since the zp chill rework there is no toggle row behind every confirm: the
    # experimental-mode path passes a bare title/description stand-in. Pause only when
    # there really is a switch to pause (upstream fed that stand-in to this function
    # unconditionally and AttributeError'd on `item.action_item`).
    toggle = item.action_item.toggle if hasattr(item, "action_item") else None
    if toggle is not None:
      toggle.set_sync_paused(True)

    def on_result(result: DialogResult):
      if toggle is not None:
        toggle.set_sync_paused(False)
      callback(result)

    gui_app.push_widget(ConfirmDialog(content, tr("Enable"), rich=True, callback=on_result))

  def _on_alpha_long(self, state: bool):
    if not state:
      ui_state.set_alpha_longitudinal(False)
      return

    def on_result(result: DialogResult):
      if result == DialogResult.CONFIRM:
        ui_state.set_alpha_longitudinal(True)
      else:
        self._alpha_long_toggle.action_item.set_state(False)

    self._confirm(self._alpha_long_toggle, on_result)

  def _on_experimental_mode(self, state: bool):
    # No toggle row in the panel since the zp chill rework: the entry points are
    # the wheel buttons, carrot_server and the mici panel, which run the same
    # mode-state machine. The confirm flow and the Safe Mode refusal dialog
    # still live here for those callers and the click-flow smoke test.
    if not state or ui_state.params.get_bool("ExperimentalModeConfirmed"):
      self._apply_experimental_mode(state)
      return

    def on_result(result: DialogResult):
      if result == DialogResult.CONFIRM:
        self._apply_experimental_mode(True, acknowledged=True)

    # no toggle row since the chill rework - a stand-in carries the dialog's
    # title and description (turning the model on is what confirmation means)
    stand_in = types.SimpleNamespace(title=tr("Experimental Mode"), description=tr(LEGACY_CHILL_DESCRIPTION))
    self._confirm(stand_in, on_result)

  def _apply_experimental_mode(self, enabled: bool, *, acknowledged: bool = False):
    """Write through the mode state machine, like the wheel buttons and
    carrot_server: Safe Mode lock, road-state prerequisite, read-back check."""
    from openpilot.sunnypilot.common.mode_state_runtime import ModeStateError, set_experimental_mode

    try:
      set_experimental_mode(ui_state.params, enabled, acknowledged=acknowledged)
    except ModeStateError as exc:
      gui_app.push_widget(alert_dialog(str(exc)))
      return
    ui_state.set_experimental_mode(enabled)  # syncs the offroad cache
