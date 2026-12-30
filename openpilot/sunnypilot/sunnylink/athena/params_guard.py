"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
# Parameters that should never be remotely modified
BLOCKED_PARAMS = {
  "AdbEnabled",
  "AthenadUploadQueue",  # athenad uploads any path listed here
  "BluetoothAllowed",
  "BluetoothEnabled",
  "CompletedSunnylinkConsentVersion",
  "CompletedTrainingVersion",
  "CompletedTrainingVersionSP",
  "DoReboot",  # manager exits at once, even onroad
  "DoShutdown",
  "DoUninstall",
  "EpsFlashCommand",  # EPS flashing is started from the device's own page only (sunnypilot/system/eps_flash)
  "EpsFlashLock",
  "EpsFlashPage",
  "EpsFlashSession",  # set, it holds the device offroad and manager's shutdown waits on it
  "EpsFlashStatus",
  "GithubUsername",  # Could grant SSH access
  "GithubSshKeys",   # Direct SSH key injection
  "HasAcceptedTerms",
  "HasAcceptedTermsSP",
  "LateralExcitationMode",  # developer test modes: offroad-only on the device, manager stops their daemon mid-run
  "LateralManeuverMode",
  "OnroadCycleRequested",      # Prevent remote cycle trigger
  "ParamsVersion",         # Device-managed version counter
  "RaceProbeCommand",  # the parked radar race test is started from the device's own page only (sunnypilot/system/race_probe)
  "RaceProbePage",
  "RaceProbeResult",
  "RaceProbeSession",  # set, it holds the device offroad and pandad puts the panda in Mazda's probe mode
  "RaceProbeStatus",
}


def is_local_param(key: str) -> bool:
  return key.startswith("SunnylinkLocal")
