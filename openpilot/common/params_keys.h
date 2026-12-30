#pragma once

#include <string>
#include <unordered_map>

#include "openpilot/cereal/gen/cpp/log.capnp.h"

inline static std::unordered_map<std::string, ParamKeyAttributes> keys = {
    {"AccessToken", {CLEAR_ON_MANAGER_START | DONT_LOG, STRING}},
    {"AdbEnabled", {PERSISTENT | BACKUP, BOOL}},
    {"AdvancedLateralTune", {PERSISTENT | BACKUP, BOOL, "0"}},  // FLM advanced lateral master switch
    {"AlwaysOnDM", {PERSISTENT | BACKUP, BOOL}},
    {"CarrotDMPearlEyes", {PERSISTENT | BACKUP, BOOL, "1"}},  // Pearl cartoon eyes replace the DM camera thumbnail (default on)
    {"ApiCache_Device", {PERSISTENT, STRING}},
    {"AlwaysOnDMLock", {PERSISTENT, BOOL}},
    {"ApiCache_FirehoseStats", {PERSISTENT, JSON}},
    {"AssistNowToken", {PERSISTENT, STRING}},
    {"AthenadPid", {PERSISTENT, INT}},
    {"AthenadUploadQueue", {PERSISTENT, JSON}},
    {"AthenadRecentlyViewedRoutes", {PERSISTENT, STRING}},
    {"BootCount", {PERSISTENT, INT}},
    {"CalibrationParams", {PERSISTENT, BYTES}},
    {"CameraDebugExpGain", {CLEAR_ON_MANAGER_START, STRING}},
    {"CameraDebugExpTime", {CLEAR_ON_MANAGER_START, STRING}},
    {"CameraSensorLayout", {PERSISTENT | BACKUP, STRING}},  // camerad probed sensor layout: "cam0:OX03C10,cam1:..."
    // PERSISTENT | BACKUP so clearAll() does not wipe the probed sensor layout
    // on manager start / ignition -- wiping it re-poisons the road camera on
    // every boot (spectra.cc re-probes and exits).
    {"CarBatteryCapacity", {PERSISTENT, INT}},
    {"CarParams", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, BYTES}},
    {"CarParamsCache", {CLEAR_ON_MANAGER_START, BYTES}},
    {"CarParamsPersistent", {PERSISTENT, BYTES}},
    {"CarParamsPrevRoute", {PERSISTENT, BYTES}},
    {"CompletedTrainingVersion", {PERSISTENT, STRING, "0"}},
    {"ControlsReady", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"CurrentBootlog", {PERSISTENT, STRING}},
    {"CurrentRoute", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, STRING}},
    {"DisableDriverCameraIR", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, BOOL}},
    {"DisableLogging", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, BOOL}},
    {"DisablePowerDown", {PERSISTENT | BACKUP, BOOL}},
    {"DisableUpdates", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"DisengageOnAccelerator", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"DongleId", {PERSISTENT, STRING}},
    {"DoReboot", {CLEAR_ON_MANAGER_START, BOOL}},
    {"DoShutdown", {CLEAR_ON_MANAGER_START, BOOL}},
    {"DoUninstall", {CLEAR_ON_MANAGER_START, BOOL}},
    {"DriverTooDistracted", {CLEAR_ON_MANAGER_START | CLEAR_ON_IGNITION_ON, BOOL}},
    {"DriverLockoutCount", {CLEAR_ON_MANAGER_START | CLEAR_ON_IGNITION_ON, INT, "0"}},
    {"AlphaLongitudinalEnabled", {PERSISTENT | DEVELOPMENT_ONLY | BACKUP, BOOL}},
    {"FirmwareQueryDone", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"ForcePowerDown", {PERSISTENT, BOOL}},
    {"FLMActiveOverrides", {PERSISTENT | BACKUP, JSON}},  // FLM active override blob (friction curves + vehicle knobs)
    {"FLMActiveProfileId", {PERSISTENT | BACKUP, STRING}},  // FLM active trial/saved-tune profile id
    {"FLMSubmittedTune", {PERSISTENT, JSON}},  // Galaxy tune submission handoff payload
    {"FLMTrialApplied", {PERSISTENT | BACKUP, BOOL, "0"}},  // FLM trial profile currently applied
    {"FLMTrialBaseline", {PERSISTENT | BACKUP, JSON}},  // FLM rollback baseline snapshot
    {"FLMAnalysisRequested", {PERSISTENT | BACKUP, BOOL, "0"}},  // F2 trigger: UI sets true; flmanalysisd consumes it (auto-discovers the latest route) and clears it back to false
    {"FLMAnalysisStatus", {PERSISTENT | BACKUP, STRING}},  // F2 status: flmanalysisd writes a short JSON {"state": "idle|collecting|fitting|accepted|rolled_back|error", "detail": "...", "ts": <unix>} on every state change; UI only reads this
    {"ForceAutoTune", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ForceAutoTuneOff", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"GitBranch", {PERSISTENT, STRING}},
    {"GitCommit", {PERSISTENT, STRING}},
    {"GitCommitDate", {PERSISTENT, STRING}},
    {"GitDiff", {PERSISTENT, STRING}},
    {"GithubSshKeys", {PERSISTENT | BACKUP, STRING}},
    {"GithubUsername", {PERSISTENT | BACKUP, STRING}},
    // Timestamp (ms since epoch, as a string) of the last successful "add GitHub SSH
    // keys" fetch. Written and read by carrot/server/services/ssh_keys.py but never
    // declared, so the write raised UnknownKeyName - and because it happens *after*
    // GithubUsername and GithubSshKeys are committed, the flow reported an error with
    // the keys already half-applied. Found by the audit's write-side check.
    {"GithubSshKeysUpdatedAt", {PERSISTENT | BACKUP, STRING}},
    {"GitRemote", {PERSISTENT, STRING}},
    {"GsmApn", {PERSISTENT | BACKUP, STRING}},
    {"GsmMetered", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"GsmRoaming", {PERSISTENT | BACKUP, BOOL}},
    {"HardwareSerial", {PERSISTENT, STRING}},
    {"HasAcceptedTerms", {PERSISTENT, STRING, "0"}},
    {"IcbmDemandMigrated", {PERSISTENT | BACKUP, BOOL}},  // ICBM toggle to ICBM on demand (intelligent_cruise_button_management/migration.py)
    {"InstallDate", {PERSISTENT, TIME}},
    {"IsDriverViewEnabled", {CLEAR_ON_MANAGER_START, BOOL}},
    {"IsEngaged", {PERSISTENT, BOOL}},
    {"IsLdwEnabled", {PERSISTENT | BACKUP, BOOL}},
    {"IsLiveStreaming", {CLEAR_ON_MANAGER_START | CLEAR_ON_IGNITION_ON, BOOL}},
    {"IsMetric", {PERSISTENT | BACKUP, BOOL}},
    {"IsOffroad", {CLEAR_ON_MANAGER_START, BOOL}},
    {"IsTakingSnapshot", {CLEAR_ON_MANAGER_START, BOOL}},  // offroad camera check (carrot vision runner)
    {"ModelManager_CarryOver", {PERSISTENT, JSON}},  // model picks waiting to be re-queued after a selector bump (models/carry_over.py)
    {"OffroadModeRequested", {CLEAR_ON_MANAGER_START, BOOL}},
    {"Offroad_IsTakingSnapshot", {CLEAR_ON_MANAGER_START, JSON}},
    // EPS flash offroad alerts (alerts_offroad.json / epsflashd.py): the UI reads
    // every OFFROAD_ALERTS key on the first frame, so a missing registration here
    // raises UnknownKeyName and crashes the UI in a boot-logo loop.
    {"Offroad_EpsUnfinished", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_EpsUpdate", {CLEAR_ON_MANAGER_START, JSON}},
    // Jetlink (accelerator link): what runs the large model off the device.
    // JetlinkSpec carries whether the engine is built, which must survive a reboot
    // or every ignition cycle would rebuild a multi-minute engine.
    {"AcceleratorProgress", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_AcceleratorUnavailable", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_CarrotAutoUpdateFailed", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_JetlinkUnavailable", {CLEAR_ON_MANAGER_START, JSON}},
    {"JetlinkModelPointers", {PERSISTENT, JSON}},
    // an iPhone on a direct cable charges from the comma; off by default, some
    // lose the link once the comma powers them
    {"JetlinkChargePhone", {PERSISTENT, BOOL, "0"}},
    {"IsRhdDetected", {PERSISTENT, BOOL}},
    {"IsReleaseBranch", {CLEAR_ON_MANAGER_START, BOOL}},
    {"IsTestedBranch", {CLEAR_ON_MANAGER_START, BOOL}},
    // Impact dashcam (collision-triggered footage save + feedback + reboot guard)
    {"ImpactDashcamNotice", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, JSON}},
    {"ImpactDashcamFeedback", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, JSON}},
    {"ImpactDashcamReboot", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, BOOL}},
    {"JoystickDebugMode", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"LanguageSetting", {PERSISTENT | BACKUP, STRING, "zh-CHS"}},
    {"LastAthenaPingTime", {CLEAR_ON_MANAGER_START, INT}},
    {"LastGPSPosition", {PERSISTENT, BYTES}},
    {"LastManagerExitReason", {CLEAR_ON_MANAGER_START, STRING}},
    {"LastOffroadStatusPacket", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, JSON}},
    {"LastAgnosPowerMonitorShutdown", {CLEAR_ON_MANAGER_START, STRING}},
    {"LastPowerDropDetected", {CLEAR_ON_MANAGER_START, STRING}},
    {"LastUpdateException", {CLEAR_ON_MANAGER_START, STRING}},
    {"LastUpdateRouteCount", {PERSISTENT, INT, "0"}},
    {"LastUpdateTime", {PERSISTENT, TIME}},
    {"LastUpdateUptimeOnroad", {PERSISTENT, FLOAT, "0.0"}},
    {"LiveDelay", {PERSISTENT | BACKUP, BYTES}},
    {"LiveDelayAngle", {PERSISTENT | BACKUP, BYTES}},  // lagd's estimate for a car not steered by torque (sunnypilot/livedelay/lag_cache.py)
    {"LiveDelayAngleCarParams", {PERSISTENT, BYTES}},  // the CarParams LiveDelayAngle was written under
    {"LiveDelayAngleFirmware", {PERSISTENT, STRING}},  // the EPS firmware LiveDelayAngle was learnt on (sunnypilot/livedelay/firmware_lag.py)
    {"LiveDelayCarParams", {PERSISTENT, BYTES}},  // the CarParams LiveDelay was written under (lagd keys its restore on it)
    {"LiveDelayFirmware", {PERSISTENT, STRING}},  // the EPS firmware LiveDelay was learnt on
    {"LiveParameters", {PERSISTENT, JSON}},
    {"LiveParametersV2", {PERSISTENT, BYTES}},
    {"LivestreamEncoderBitrate", {CLEAR_ON_MANAGER_START | DONT_LOG, INT}},
    {"LivestreamOnroadEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // allow remote live streaming while the car is onroad (see manager process_config livestream())
    {"LivestreamRequestKeyframe", {CLEAR_ON_MANAGER_START | DONT_LOG, BOOL}},
    {"LiveTorqueParameters", {PERSISTENT | DONT_LOG, BYTES}},
    {"LiveTorqueParametersSP", {PERSISTENT | DONT_LOG, BYTES}},
    {"LocationFilterInitialState", {PERSISTENT, BYTES}},
    {"LateralExcitationMode", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"LateralManeuverMode", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"LongitudinalManeuverMode", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"LongitudinalPersonality", {PERSISTENT | BACKUP, INT, std::to_string(static_cast<int>(cereal::LongitudinalPersonality::STANDARD))}},
    {"NetworkMetered", {PERSISTENT | BACKUP, BOOL}},
    {"ObdMultiplexingChanged", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"ObdMultiplexingEnabled", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"Offroad_CarUnrecognized", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, JSON}},
    {"Offroad_ChestnutBranch", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_ChestnutNotDetected", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, JSON}},
    {"Offroad_ChestnutOverheated", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_ChestnutPcieUnavailable", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_ChestnutUncompiled", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, JSON}},
    {"Offroad_ChestnutUpdateFailed", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, JSON}},
    {"Offroad_ChestnutUsbSlow", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, JSON}},
    {"Offroad_ConnectivityNeeded", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_ConnectivityNeededPrompt", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_ExcessiveActuation", {PERSISTENT, JSON}},
    {"Offroad_NeosUpdate", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_NoFirmware", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, JSON}},
    {"Offroad_Recalibration", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, JSON}},
    {"Offroad_StorageMissing", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_TemperatureTooHigh", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_UnregisteredHardware", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_UpdateFailed", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_DriverMonitoringUncertain", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, JSON}},
    {"Offroad_Sentry", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, JSON}},
    {"OnroadCycleRequested", {CLEAR_ON_MANAGER_START, BOOL}},
    {"OpenpilotEnabledToggle", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"PandaHeartbeatLost", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"PrimeType", {PERSISTENT, INT}},
    {"SentryEnabled", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL, "0"}},
    {"SentryDiscordWebhookUrl", {PERSISTENT | BACKUP, STRING, ""}},  // optional sentry notification webhook; empty = disabled
    {"SentryNtfyUrl", {PERSISTENT | BACKUP, STRING, ""}},  // optional sentry notification ntfy endpoint; empty = disabled
    {"RecordAudio", {PERSISTENT | BACKUP, BOOL}},
    // comma removed the LKAS audio-feedback feature (765d6fff9b, #38401) but left the
    // read behind an `if False` branch in feedback/feedbackd.py. Register it so the
    // static key check stays clean; the default (unset -> false) matches the dead path.
    {"RecordAudioFeedback", {PERSISTENT, BOOL}},
    {"RecordFront", {PERSISTENT | BACKUP, BOOL}},
    {"RecordFrontLock", {PERSISTENT, BOOL}},  // for the internal fleet
    // 0 = disable all recording, 1 = logs only (route files kept, no video), 2 = full (default)
    {"RecordingMode", {PERSISTENT | BACKUP, INT, "2"}},
    {"SecOCKey", {PERSISTENT | DONT_LOG | BACKUP, STRING}},
    {"Notifications", {PERSISTENT, JSON}},
    {"ShowDebugInfo", {PERSISTENT, BOOL}},
    {"RouteCount", {PERSISTENT, INT, "0"}},
    {"SnoozeUpdate", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"SshEnabled", {PERSISTENT | BACKUP, BOOL}},
    // Remote SSH (Tailscale): the AGNOS layer owns the daemon (tailscaled.service +
    // tailscale-manager), openpilot only flips the switch and renders state/QR.
    {"TailscaleEnabled", {PERSISTENT | BACKUP, BOOL}},
    {"TailscaleState", {CLEAR_ON_MANAGER_START, STRING}},  // AGNOS tailscale_manager.py writes: "" / "pairing|<url>" / "joined|<name>|<ip>" / "error|<msg>"
    // Built-in AI agent (opencode web, port 5095, offroad only, manager-hosted).
    {"AgentEnabled", {PERSISTENT | BACKUP, BOOL}},
    {"AgentSuspended", {CLEAR_ON_MANAGER_START, BOOL}},  // written by agent_process on idle expiry so the manager gate stops respawning it
    {"AgentPassword", {PERSISTENT, STRING}},  // opencode web login password, auto-generated on first enable
    {"AgentApiKey", {PERSISTENT | DONT_LOG, STRING}},  // one-way dropbox: agent_process moves it into /data/agent/env (0600) and removes the param on next agent start
    {"AgentModelBase", {PERSISTENT, STRING}},  // OpenAI-compatible base URL; empty = opencode's built-in provider picker
    {"AgentModelId", {PERSISTENT, STRING}},  // model id under the custom provider
    {"AgentOpencodeVersion", {PERSISTENT, STRING}},  // opencode binary version, published by agent_process for update checks
    {"AgentAutoUpdate", {PERSISTENT, BOOL}},  // opt-in: allows the agent's update_opencode MCP tool to replace the opencode binary
    {"AgentWorkshopMode", {PERSISTENT, STRING}},  // opencode permission tier: "" read-only, "edit" edits+ask-shell, "full" shell allowed. SSH-only by design: never on the agent's MCP write whitelist
    {"StockEcuHandBackRequest", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, JSON}},
    {"StockEcuHandBackResult", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, JSON}},
    {"StockEcuHandBackFailed", {CLEAR_ON_IGNITION_ON, BOOL}},  // an onroad cycle went ahead on a failed hand-back: stock cruise is down until ignition
    {"TermsVersion", {PERSISTENT, STRING}},
    {"TorqueBar", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ConfidenceBall", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"TrainingVersion", {PERSISTENT, STRING}},
    {"UbloxAvailable", {PERSISTENT, BOOL}},
    // Chassis yaw-rate availability from fingerprint (Hyundai ESC ESP12 etc).
    // Written by manager from CP.extFlags; consumed by locationd to enable the
    // chassis yaw KF observation. Default off: cars without the signal are unaffected.
    {"ChassisYawAvailable", {PERSISTENT, BOOL, "0"}},
    // Virtual sensord for cars without a physical IMU (e.g. C3XL). Default off.
    // Requires device-side rebuild of libparams_c.so to take effect; before that
    // the manager gate catches UnknownKeyName and falls back to real sensord.
    {"VirtualSensordEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"UpdateAvailable", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, BOOL}},
    {"UpdateFailedCount", {CLEAR_ON_MANAGER_START, INT}},
    {"UpdaterAvailableBranches", {PERSISTENT, STRING}},
    {"UpdaterCurrentDescription", {CLEAR_ON_MANAGER_START, STRING}},
    {"UpdaterCurrentReleaseNotes", {CLEAR_ON_MANAGER_START, BYTES}},
    {"UpdaterFetchAvailable", {CLEAR_ON_MANAGER_START, BOOL}},
    {"UpdaterNewDescription", {CLEAR_ON_MANAGER_START, STRING}},
    {"UpdaterNewReleaseNotes", {CLEAR_ON_MANAGER_START, BYTES}},
    {"UpdaterState", {CLEAR_ON_MANAGER_START, STRING}},
    {"UpdaterTargetBranch", {CLEAR_ON_MANAGER_START, STRING}},
    {"UpdaterLastFetchTime", {PERSISTENT, TIME}},
    {"UptimeOffroad", {PERSISTENT, FLOAT, "0.0"}},
    {"UptimeOnroad", {PERSISTENT, FLOAT, "0.0"}},
    {"ChestnutActive", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION | CLEAR_ON_IGNITION_ON, BOOL}},
    {"ChestnutLoading", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION | CLEAR_ON_IGNITION_ON, BOOL}},
    {"ChestnutRetry", {CLEAR_ON_MANAGER_START | CLEAR_ON_IGNITION_ON, BOOL}},
    {"InitialCruiseSpeedKph", {PERSISTENT, INT, "40"}},
    {"NavigationEnabled", {PERSISTENT, BOOL, "0"}},
    {"Offroad_ChestnutModelError", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_Pairing", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_UploadsIgnored", {CLEAR_ON_MANAGER_START, JSON}},
    {"PairingEmail", {PERSISTENT, STRING}},
    {"PairingProvider", {PERSISTENT, STRING}},
    {"Version", {PERSISTENT, STRING}},

    // --- sunnypilot params --- //
    {"ApiCache_DriveStats", {PERSISTENT, JSON}},
    {"AutoLaneChangeBsmDelay", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"AutoLaneChangeNudgeUnder", {PERSISTENT | BACKUP, BOOL, "0"}},  // zoompilot: nudgeless drops to nudge below the speed
    {"AutoLaneChangeNudgeUnderSpeed", {PERSISTENT | BACKUP, INT, "50"}},  // zoompilot: MPH or km/h
    {"AutoLaneChangeTimer", {PERSISTENT | BACKUP, INT, "0"}},
    {"BlinkerLateralReengageDelay", {PERSISTENT | BACKUP, INT, "0"}},  // seconds
    {"BlinkerMinLateralControlSpeed", {PERSISTENT | BACKUP, INT, "20"}},  // MPH or km/h
    {"BlinkerPauseLateralControl", {PERSISTENT | BACKUP, INT, "0"}},
    {"BluetoothAllowed", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"BluetoothEnabled", {PERSISTENT, BOOL, "0"}},
    {"Brightness", {PERSISTENT | BACKUP, INT, "0"}},
    {"CarList", {PERSISTENT, JSON}},
    {"CarParamsSP", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, BYTES}},
    {"CarParamsSPCache", {CLEAR_ON_MANAGER_START, BYTES}},
    {"CarParamsSPPersistent", {PERSISTENT, BYTES}},
    {"CarPlatformBundle", {PERSISTENT | BACKUP, JSON}},
    {"ChevronInfo", {PERSISTENT | BACKUP, INT, "4"}},
    {"CompletedSunnylinkConsentVersion", {PERSISTENT, STRING, "0"}},
    {"CompletedTrainingVersionSP", {PERSISTENT, STRING, "0"}},
    {"CustomAccIncrementsEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"CustomAccLongPressIncrement", {PERSISTENT | BACKUP, INT, "5"}},
    {"CustomAccShortPressIncrement", {PERSISTENT | BACKUP, INT, "1"}},
    {"DeviceBootMode", {PERSISTENT | BACKUP, INT, "0"}},
    {"DevUIInfo", {PERSISTENT | BACKUP, INT, "0"}},
    {"E2EAlertsWhenEngaged", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"EnableCopyparty", {PERSISTENT | BACKUP, BOOL}},
    {"EnableGithubRunner", {PERSISTENT | BACKUP, BOOL}},
    {"GithubRunnerSufficientVoltage", {CLEAR_ON_MANAGER_START, BOOL}},
    {"GreenLightAlert", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"HasAcceptedTermsSP", {PERSISTENT, STRING, "0"}},
    {"HideVEgoUI", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"HomeShowActiveModel", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"IntelligentCruiseButtonManagement", {PERSISTENT | BACKUP , BOOL}},
    {"InteractivityTimeout", {PERSISTENT | BACKUP, INT, "0"}},
    {"IsDevelopmentBranch", {CLEAR_ON_MANAGER_START, BOOL}},
    {"LastGPSPositionFused", {PERSISTENT, STRING}},
    {"LastGPSPositionLLK", {PERSISTENT, STRING}},  // written by locationd_llk (sunnypilot native localizer)
    {"IsReleaseSpBranch", {CLEAR_ON_MANAGER_START, BOOL}},
    {"LeadDepartAlert", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"MaxTimeOffroad", {PERSISTENT | BACKUP, INT, "1800"}},
    {"ModelRunnerTypeCache", {CLEAR_ON_ONROAD_TRANSITION, INT}},
    {"OffroadMode", {CLEAR_ON_MANAGER_START, BOOL}},
    {"OnroadScreenOffBrightness", {PERSISTENT | BACKUP, INT, "0"}},
    {"OnroadScreenOffBrightnessMigrated", {PERSISTENT | BACKUP, STRING, "0.0"}},
    {"OnroadScreenOffTimer", {PERSISTENT | BACKUP, INT, "15"}},
    {"OnroadScreenOffTimerMigrated", {PERSISTENT | BACKUP, STRING, "0.0"}},
    {"OnroadUploads", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"QuickBootToggle", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"QuietMode", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"RainbowMode", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"RoadEdgeLaneChangeEnabled", {PERSISTENT | BACKUP, INT, "0"}},
    {"RocketFuel", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ScreenSaverEnabled", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"ScreenSaverTimeout", {PERSISTENT | BACKUP, INT, "300"}},
    {"ShowAdvancedControls", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ShowTurnSignals", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"StandstillTimer", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"SunnypilotStoppingController", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"TrueVEgoUI", {PERSISTENT | BACKUP, BOOL, "0"}},

    // toyota specific params
    {"ToyotaAutoHold", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ToyotaBrakeOnset", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ToyotaEnhancedBsm", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ToyotaTSS2Long", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ToyotaDriveMode", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ToyotaVirtualCruiseSpeed", {PERSISTENT | BACKUP, BOOL, "0"}},

    // MADS params
    {"Mads", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"MadsMainCruiseAllowed", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"MadsSteeringMode", {PERSISTENT | BACKUP, INT, "0"}},
    {"MadsUnifiedEngagementMode", {PERSISTENT | BACKUP, BOOL, "1"}},

    // Model Manager params
    {"ModelManager_ActiveBundle", {PERSISTENT, JSON}},
    {"ModelManager_ActiveBundleUSBGPU", {PERSISTENT, JSON}}, //TODO-SP: kept for migration, remove on next sync?
    {"ModelManager_ActiveBundleChestnut", {PERSISTENT, JSON}},
    {"ModelManager_ActiveJson", {CLEAR_ON_MANAGER_START, JSON}},
    {"ModelManager_ClearCache", {CLEAR_ON_MANAGER_START, BOOL}},
    {"ModelManager_DownloadRef", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, STRING}},
    {"ModelManager_Favs", {PERSISTENT | BACKUP, STRING}},
    {"ModelManager_GithubProxy", {PERSISTENT, STRING}},
    {"ModelManager_LastSyncTime", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, INT, "0"}},
    {"ModelManager_LastSyncTime_Chestnut", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, INT, "0"}},
    {"ModelManager_MirrorUrl", {PERSISTENT, STRING}},
    {"ModelManager_ModelsCache", {PERSISTENT | BACKUP, JSON}},
    // one-time marker so the Firehose Model is applied as the default exactly once (see models/default_bootstrap.py)
    {"DefaultModelApplied", {PERSISTENT | BACKUP, BOOL}},
    {"ModelManager_ModelsCache_Chestnut", {PERSISTENT | BACKUP, JSON}},

    // Neural Network Lateral Control
    {"NeuralNetworkLateralControl", {PERSISTENT | BACKUP, BOOL, "0"}},

    // sunnylink params
    {"EnableSunnylinkUploader", {PERSISTENT | BACKUP, BOOL}},
    {"LastSunnylinkPingTime", {CLEAR_ON_MANAGER_START, INT}},
    {"ParamsVersion", {PERSISTENT, INT}},
    {"SunnylinkCache_Roles", {PERSISTENT, STRING}},
    {"SunnylinkCache_Users", {PERSISTENT, STRING}},
    {"SunnylinkDongleId", {PERSISTENT, STRING}},
    {"SunnylinkdPid", {PERSISTENT, INT}},
    {"StarPilotTogglesUpdated", {PERSISTENT, BOOL, "0"}},  // toggle-refresh signal (Galaxy)
    {"SunnylinkEnabled", {PERSISTENT, BOOL, "1"}},
    {"SunnylinkLocalConnectPhoneRequest", {CLEAR_ON_MANAGER_START | DONT_LOG, JSON}},
    {"SunnylinkLocalConnectPhoneWindow", {CLEAR_ON_MANAGER_START | DONT_LOG, JSON}},
    {"SunnylinkLocalBleGrants", {PERSISTENT | DONT_LOG, JSON}},
    {"SunnylinkLocalBleKey", {PERSISTENT | DONT_LOG, BYTES}},
    {"SunnylinkLocalBluetoothStatus", {CLEAR_ON_MANAGER_START | DONT_LOG, JSON}},
    {"SunnylinkTempFault", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL, "0"}},

    {"SunnylinkLocalApps", {PERSISTENT, JSON}},
    {"SunnylinkLocalPairingCode", {CLEAR_ON_MANAGER_START, JSON}},
    {"SunnylinkLocalDiscoveredApp", {CLEAR_ON_MANAGER_START, JSON}},
    {"SunnylinkLocalPairingRequest", {CLEAR_ON_MANAGER_START, BOOL}},

    // Backup Manager params
    {"BackupManager_CreateBackup", {PERSISTENT, BOOL}},
    {"BackupManager_RestoreVersion", {PERSISTENT, STRING}},

    // sunnypilot car specific params
    {"HyundaiLongitudinalTuning", {PERSISTENT | BACKUP, INT, "0"}},
    {"MazdaTjaButton", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"MazdaMovingTakeover", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"SubaruStopAndGo", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"SubaruStopAndGoManualParkingBrake", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"TeslaCoopSteering", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"TeslaMadsScreenButton", {PERSISTENT | BACKUP, INT, "0"}},
    // cp tesla_turn_signals/card add-on: Tesla body-controls lamp sessions; writer card.py,
    // reader card.py (TeslaTurnSignals.from_car_params). No-op until the Tesla actuation port lands.
    {"TeslaAutoTurnSignals", {PERSISTENT | BACKUP, BOOL, "0"}},
    // cp parity: TeslaLaneSignals sources for the card.py graft (manual stalk
    // echo, model desire, model path predictions). All default off.
    {"TeslaManualLaneSignals", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"TeslaModelDesireSignals", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"TeslaModelPathSignals", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ToyotaEnforceStockLongitudinal", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ToyotaStopAndGoHack", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ToyotaTSS2Smooth", {PERSISTENT | BACKUP, BOOL, "0"}},

    {"BlindSpot", {PERSISTENT | BACKUP, BOOL, "0"}},
    // the model's lead forecast as the long MPC's obstacle; on by default, a hidden off switch
    // zoompilot keeps the experimental mode switch (upstream removed it with chill);
    // ExperimentalModeConfirmed is the explicit-acknowledgement bit used by the
    // mode_state runtime (write_plan) and both settings UIs.
    {"ExperimentalMode", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"ExperimentalModeConfirmed", {PERSISTENT | BACKUP, BOOL, "0"}},

    // Accel Controller profiles (Eco / Normal / Sport)
    {"AccelPersonalityEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"AccelPersonality", {PERSISTENT | BACKUP, INT, "1"}},
    {"AccelBoostSP", {PERSISTENT | BACKUP, BOOL, "1"}},

    // sunnypilot model params
    {"CameraOffset", {PERSISTENT | BACKUP, FLOAT, "0.0"}},
    {"LagdToggle", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"LagdToggleDelay", {PERSISTENT | BACKUP, FLOAT, "0.2"}},
    {"LagdValueCache", {PERSISTENT, FLOAT, "0.2"}},
    {"LaneTurnDesire", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"LaneTurnValue", {PERSISTENT | BACKUP, FLOAT, "19.0"}},
    {"Blendful", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"BigModelSmoothing", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"PlanplusControl", {PERSISTENT | BACKUP, FLOAT, "1.0"}},

    // mapd
    {"MapAdvisorySpeedLimit", {CLEAR_ON_ONROAD_TRANSITION, FLOAT}},
    {"Mapd_ClearCache", {CLEAR_ON_MANAGER_START, BOOL}},
    {"MapdVersion", {PERSISTENT, STRING}},
    {"MapSpeedLimit", {CLEAR_ON_ONROAD_TRANSITION, FLOAT, "0.0"}},
    {"NextMapSpeedLimit", {CLEAR_ON_ONROAD_TRANSITION, JSON}},
    {"Offroad_OSMUpdateRequired", {CLEAR_ON_MANAGER_START, JSON}},
    {"OsmDbUpdatesCheck", {CLEAR_ON_MANAGER_START, BOOL}},  // mapd database update happens with device ON, reset on boot
    {"OSMDownloadBounds", {PERSISTENT, STRING}},
    {"OsmDownloadedDate", {PERSISTENT, STRING, "0.0"}},
    {"OSMDownloadLocations", {PERSISTENT, JSON}},
    {"OSMDownloadProgress", {CLEAR_ON_MANAGER_START, JSON}},
    {"OsmLocal", {PERSISTENT, BOOL}},
    {"OsmLocationName", {PERSISTENT, STRING}},
    {"OsmLocationTitle", {PERSISTENT, STRING}},
    {"OsmLocationUrl", {PERSISTENT, STRING}},
    {"OsmStateName", {PERSISTENT, STRING, "All"}},
    {"OsmStateTitle", {PERSISTENT, STRING}},
    {"OsmWayTest", {PERSISTENT, STRING}},
    {"RoadName", {CLEAR_ON_ONROAD_TRANSITION, STRING}},
    {"RoadNameToggle", {PERSISTENT | BACKUP, BOOL, "0"}},

    // Speed Limit
    {"SpeedLimitMode", {PERSISTENT | BACKUP, INT, "1"}},
    {"SpeedLimitOffsetType", {PERSISTENT | BACKUP, INT, "0"}},
    // 4 = combined: take the LOWER of the car and map limits. Default is 4 so a
    // stricter limit from either source wins - the previous default of 3
    // (map_data_priority) ignored the car limit entirely whenever map had one.
    {"SpeedLimitPolicy", {PERSISTENT | BACKUP, INT, "4"}},  // 0=car only, 1=map only, 2=car first, 3=map first, 4=combined (min)
    {"SpeedLimitValueOffset", {PERSISTENT | BACKUP, INT, "0"}},
    {"PreviousSpeedLimit", {PERSISTENT, FLOAT, "0.0"}},  // m/s; last valid limit so the sign survives a reboot
    {"PreviousSpeedLimitDrive", {PERSISTENT | CLEAR_ON_OFFROAD_TRANSITION, FLOAT, "0.0"}},  // m/s; per-drive mirror of PreviousSpeedLimit - what the UI fallback reads, so a stale limit never lingers after parking (offroad transition clears it) while a reboot mid-drive still restores the sign
    {"SpeedLimitChangedAlert", {PERSISTENT | BACKUP, BOOL, "0"}},  // chime + alert whenever the displayed limit changes

    // Ask before taking a new speed limit, by direction. 0 = never, 1 = only
    // when the limit goes down, 2 = only when it goes up, 3 = both. Additive
    // on top of the existing confirm-speed-threshold rule: it can add a prompt,
    // never remove one, so 0 reproduces the previous behaviour.
    {"SpeedLimitConfirmOnChange", {PERSISTENT | BACKUP, INT, "0"}},

    // Tiered speed-limit offsets: one offset per posted-limit band, used when
    // SpeedLimitOffsetType == 3 (tiered). Bands are the posted limit, not the
    // current speed: tier 0 is <=30, then 30-50, 50-60, 60-80, 80-100, 100-120,
    // and the open-ended tier 6 is anything above 120 (all in km/h).
    // The unit follows the IsMetric setting, exactly like SpeedLimitValueOffset.
    {"SpeedLimitTierOffset0", {PERSISTENT | BACKUP, INT, "0"}},
    {"SpeedLimitTierOffset1", {PERSISTENT | BACKUP, INT, "0"}},
    {"SpeedLimitTierOffset2", {PERSISTENT | BACKUP, INT, "0"}},
    {"SpeedLimitTierOffset3", {PERSISTENT | BACKUP, INT, "0"}},
    {"SpeedLimitTierOffset4", {PERSISTENT | BACKUP, INT, "0"}},
    {"SpeedLimitTierOffset5", {PERSISTENT | BACKUP, INT, "0"}},
    {"SpeedLimitTierOffset6", {PERSISTENT | BACKUP, INT, "0"}},

    // Vision speed limit daemon (speed_limit_vision)
    {"SpeedLimitVisionEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // manager gate: run the vision speed-limit daemon onroad
    {"VisionSpeedLimitEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // feed the detected vision limit into the speed-limit resolver (folded into the map source)
    {"VisionSpeedLimitLowLimitFilter", {PERSISTENT | BACKUP, BOOL, "0"}},  // drop vision limits at or below the threshold (usually a misread sign)
    {"VisionSpeedLimitLowLimitThreshold", {PERSISTENT | BACKUP, FLOAT, "0.0"}},  // m/s
    {"VASMEnabled", {PERSISTENT, BOOL, "0"}},  // coexistence mode with the VASM detection stack

    // Visual adjacent-spot monitor (spot_monitor), ported from StarPilot.
    // The saved document is a strict version-1 JSON blob; an absent or
    // invalid document leaves the producer disabled and is never rewritten.
    // Registered as PERSISTENT | DONT_LOG so the annotation (a picture of the
    // car's own windows) is never written into the device log.
    {"VASMPreferences", {PERSISTENT | DONT_LOG, JSON}},

    // Conditional Experimental Mode: auto-switch ExperimentalMode from driving context.
    // All writers go through selfdrived; the flag itself is the existing ExperimentalMode param
    // so planner/UI keep their single consumption path.
    {"ConditionalExperimental", {PERSISTENT | BACKUP, BOOL, "0"}},  // master switch; off = manual-only (stock behaviour)
    {"ConditionalChill", {PERSISTENT | BACKUP, BOOL, "0"}},  // StarPilot CCM: reverse conditional - chill on the open road, experimental in complex scenes; takes precedence over ConditionalExperimental
    {"CECurves", {PERSISTENT | BACKUP, BOOL, "1"}},  // trigger EXP in demanding curves (lat-accel based)
    {"CECurvesLead", {PERSISTENT | BACKUP, BOOL, "1"}},  // allow the curve trigger while following a lead
    {"CELead", {PERSISTENT | BACKUP, BOOL, "1"}},  // trigger EXP when closing on a slower lead
    {"CESignalSpeed", {PERSISTENT | BACKUP, FLOAT, "0.0"}},  // m/s; blinker + speed below this triggers EXP (0 = disabled)
    {"CEStopLights", {PERSISTENT | BACKUP, BOOL, "1"}},  // StarPilot CEStopLights (preferences.py:41): CEM stop trigger from the model-length red-light detector (stop.py)
    {"CESignalLaneWidth", {PERSISTENT | BACKUP, FLOAT, "0.0"}},  // m; blinker-side lane narrower than this qualifies the signal trigger (signal_lane.py); 0 = unqualified stock behaviour
    {"CEChillLaunch", {PERSISTENT | BACKUP, BOOL, "0"}},  // StarPilot ccm_launch default-off (policy.py:130): CCM chill held through a standstill launch
    {"CEStatus", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, INT, "0"}},  // 0=off 1=curves 2=lead 3=signal 4=manual; UI hint of why EXP is on (5-7=CCM, 8=stop, 9=CCM launch)

    // Mapbox speed-limit filler: when car/map/vision/carrot sources are all empty, ask the Mapbox
    // Driving-Match API for the segment maxspeed. Needs a user token; without one it stays inert.
    {"SLCMapboxFiller", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"MapboxSecretKey", {PERSISTENT, STRING}},  // access token; PERSISTENT-only so it survives reinstalls
    {"MapBoxRequests", {PERSISTENT, JSON, "{}"}},  // {total_requests, month} monthly quota bookkeeping

    // StarPilot SLC advance: how many seconds of travel ahead of the braking envelope an upcoming
    // lower map speed limit may already be offered (0-10; 0 = braking distance only).
    {"SLCAdvanceSeconds", {PERSISTENT | BACKUP, INT, "0"}},

    // Fork-gap alignment wave 6 params. Consumers fall back to in-code defaults when a key is
    // unset, so registered defaults only feed UI discovery and stock_value reporting.
    {"HyundaiCameraSccHint", {PERSISTENT | BACKUP, BOOL, "0"}},  // CP-3: hint on CAN error for hyundai cars without camera SCC
    {"BluetoothAudioEnabled", {PERSISTENT, BOOL, "0"}},  // ST-7: bluez-based audio out (bluetooth_managerd); also its own power switch, separate from sunnypilot's image-radio param BluetoothEnabled
    // Carrot Bluetooth daemon keys. The daemon (sunnypilot/system/bluetooth) reads and
    // writes these on every tick, so an unregistered name is not "silently ignored" --
    // Params raises UnknownKeyName and the process dies on its first line of work.
    // BluetoothEnabled is declared with the sunnypilot Bluetooth contract above.
    {"BluetoothAudioAddress", {PERSISTENT, STRING}},  // selected A2DP sink, uppercase MAC
    {"BluetoothAudioTestActive", {CLEAR_ON_MANAGER_START, BOOL, "0"}},  // a test session owns the sink
    {"BluetoothDisconnectControllersOffroad", {PERSISTENT | BACKUP, BOOL, "0"}},  // drop gamepads when parked
    {"TestAlert", {CLEAR_ON_MANAGER_START, STRING}},  // memory param: the bluetooth A2DP test asks for an audible alert
    {"StoppingAccel", {PERSISTENT | BACKUP, FLOAT, "0.0"}},  // CP-4: m/s^2, 0 = per-car default, clamped [-4.0, -0.3]
    {"BlinkerLatchedTurn", {PERSISTENT | BACKUP, FLOAT, "0.0"}},  // CP-1: kph gate for latched-stalk turn intent, 0 = off
    {"AdjustLaneOffsetEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // CP-2: keep-away offset from the adjacent lane
    {"AdjustLaneOffset", {PERSISTENT | BACKUP, FLOAT, "0.20"}},  // CP-2: full offset (m) at >=2.9 m lane width
    {"KeepMinDistanceFromLane", {PERSISTENT | BACKUP, FLOAT, "1.35"}},  // CP-2: min clearance (m) to the offset-side edge line
    {"ScreenBrightnessOnroad", {PERSISTENT | BACKUP, FLOAT}},  // ST-8: unset = ambient auto
    {"ScreenBrightnessOnroadOffset", {PERSISTENT | BACKUP, FLOAT, "0.0"}},  // ST-8: percent, clamped [-30, 30]
    {"ScreenBrightnessOffroad", {PERSISTENT | BACKUP, FLOAT}},  // ST-8: unset = stock offroad brightness
    {"ScreenBrightnessOffroadOffset", {PERSISTENT | BACKUP, FLOAT, "0.0"}},  // ST-8: percent, clamped [-30, 30]
    {"ShowStoppingPoint", {PERSISTENT | BACKUP, BOOL, "0"}},  // ST-10: draw the projected stop point on the path
    {"ShowStoppingPointMetrics", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ShowTorqueBar", {PERSISTENT | BACKUP, BOOL, "0"}},  // ST-10: lateral torque arc
    {"ShowPersonalityButton", {PERSISTENT | BACKUP, BOOL, "0"}},  // ST-10: quick personality cycler under the exp button
    {"ShowSpeedLimitSources", {PERSISTENT | BACKUP, BOOL, "0"}},  // ST-6: per-source limit values drawer next to the sign
    {"DeveloperSidebar", {PERSISTENT | BACKUP, BOOL, "0"}},  // ST-9: onroad metrics sidebar
    {"DeveloperSidebarMetric1", {PERSISTENT | BACKUP, INT, "0"}},  // 0 = slot off, 1..17 = metric id
    {"DeveloperSidebarMetric2", {PERSISTENT | BACKUP, INT, "0"}},
    {"DeveloperSidebarMetric3", {PERSISTENT | BACKUP, INT, "0"}},
    {"DeveloperSidebarMetric4", {PERSISTENT | BACKUP, INT, "0"}},
    {"DeveloperSidebarMetric5", {PERSISTENT | BACKUP, INT, "0"}},
    {"DeveloperSidebarMetric6", {PERSISTENT | BACKUP, INT, "0"}},
    {"DeveloperSidebarMetric7", {PERSISTENT | BACKUP, INT, "0"}},
    {"PIPPreviewEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // ST-10: side-cam PiP; needs the driver camera stream (Lite HW: inert)
    {"PIPPreviewShowOnBlinker", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"PIPPreviewShowOnBSM", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"PIPPreviewInvert", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"PIPPreviewMask", {PERSISTENT, JSON, "{}"}},  // crop polygon for the PiP feed

    {"VisionSpeedLimit", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, FLOAT, "0.0"}},  // latest published vision limit in m/s
    {"VisionSpeedLimitAutoBookmark", {PERSISTENT, BOOL, "0"}},  // capture debug bookmarks on confirmed detections
    {"VisionSpeedLimitAutoPreserveSegment", {PERSISTENT, BOOL, "0"}},
    {"VisionSpeedLimitBookmarkCount", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, INT, "0"}},
    {"VisionSpeedLimitConfidence", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, FLOAT, "0.0"}},
    {"VisionSpeedLimitDebugSession", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, STRING}},
    {"VisionSpeedLimitLastEvent", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, STRING}},
    {"VisionSpeedLimitStatus", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, STRING}},
    {"VisionSpeedLimitStream", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, STRING}},
    {"VisionSpeedLimitSupportCount", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, INT, "0"}},
    {"VisionSpeedLimitSupportSpeed", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, FLOAT, "0.0"}},
    {"VisionSpeedLimitTrainingCollector", {PERSISTENT, BOOL, "1"}},  // capture training candidates by default

    // Smart Cruise Control
    {"MapTargetVelocities", {CLEAR_ON_ONROAD_TRANSITION, STRING}},
    {"SmartCruiseControlMap", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"SmartCruiseControlVision", {PERSISTENT | BACKUP, BOOL, "0"}},

    // Torque lateral control custom params
    {"CustomTorqueParams", {PERSISTENT | BACKUP , BOOL}},
    {"EnforceTorqueControl", {PERSISTENT | BACKUP, BOOL}},
    {"LateralJerkTorqueController", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"LateralCurveCuttingCorrection", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"LaneCentering", {PERSISTENT | BACKUP, BOOL, "0"}},  // FLM requires this to be off while analyzing
    {"LateralLaneCentering", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"LiveTorqueParamsToggle", {PERSISTENT | BACKUP , BOOL}},
    {"LiveTorqueParamsRelaxedToggle", {PERSISTENT | BACKUP , BOOL}},
    {"TorqueControlTune", {PERSISTENT | BACKUP, FLOAT, "0.0"}},
    {"TorqueParamsOverrideEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"TorqueParamsOverrideFriction", {PERSISTENT | BACKUP, FLOAT, "0.1"}},
    {"TorqueParamsOverrideLatAccelFactor", {PERSISTENT | BACKUP, FLOAT, "2.5"}},
    {"CustomKp", {PERSISTENT | BACKUP, FLOAT, "1.0"}},
    {"VehicleTunesEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"FlmRuntimeOverridesEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // FLM runtime injection: apply the friction curve / vehicle knobs from FLMActiveOverrides to the torque controller
    {"FlmShadowEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // FLM Seam A shadow: run evaluate_linear_factor beside native TLS and publish verdicts on CustomReserved19; never gates learning
    {"LongitudinalFollowingProfileEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // StarPilot speed-dependent following profiles: interpolate the follow time over speed instead of using one number per personality
    {"LongitudinalFollowingProfile", {PERSISTENT | BACKUP, STRING}},  // JSON document: {aggressive|standard|relaxed: {preset, curve}} for LongitudinalFollowingProfileEnabled
    {"WeatherOffsetsEnabled", {PERSISTENT | BACKUP, BOOL, "0", std::nullopt, 1, SETTINGS_SIMPLE}},  // StarPilot weather adaptation: lengthen the follow time, widen the stopped gap and lower the accel/lateral-accel ceilings in bad weather
    {"WeatherAutoDetect", {PERSISTENT | BACKUP, BOOL, "1", std::nullopt, 1, SETTINGS_SIMPLE}},  // ask Open-Meteo for the current conditions instead of trusting a hand-written WeatherState
    {"WeatherState", {PERSISTENT | BACKUP, STRING, "clear", std::nullopt, 0, SETTINGS_SIMPLE}},  // clear | rain | rain_storm | snow | low_visibility - written by carrot_server when WeatherAutoDetect is on
    {"WeatherIncreaseFollowing", {PERSISTENT | BACKUP, FLOAT, "0.0", std::nullopt, 2, SETTINGS_ADVANCED}},  // seconds added to the follow time (0..3)
    {"WeatherIncreaseStoppedDistance", {PERSISTENT | BACKUP, FLOAT, "0.0", std::nullopt, 2, SETTINGS_ADVANCED}},  // meters added to the stopped gap (0..20)
    {"WeatherReduceAcceleration", {PERSISTENT | BACKUP, FLOAT, "0.0", std::nullopt, 2, SETTINGS_ADVANCED}},  // fraction by which the acceleration ceiling is reduced (0..1)
    {"WeatherReduceLateralAcceleration", {PERSISTENT | BACKUP, FLOAT, "0.0", std::nullopt, 2, SETTINGS_ADVANCED}},  // fraction by which the lateral-acceleration ceiling is reduced (0..1)
    {"LeadFollowPolicyEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"LeadStopDepartPolicyEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // StarPilot stop/depart policy: vision approach caps, close-stop hold floors, standstill lead depart
    {"UncertaintyPanicBypassEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // StarPilot model-uncertainty panic bypass: entropy+brake-risk gate bypasses comfort smoothing when closing on a lead
    {"LeadDuplicateGuardEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // StarPilot duplicate-lead guard: near-duplicate source hysteresis, identical-radar-track hold, duplicate-vision comfort smoothing
    {"ModelLeadTrajectoryEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // StarPilot model lead trajectory: future-delta comfort path over raw anchor + enhanced planner-FCW gate
    {"StoppingReleaseHysteresisEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // StarPilot stopping-release hysteresis: sustained release request leaves stopping even with stock ACC standstill latched
    {"NegativeTargetCreepGuardEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // StarPilot negative-target creep guard: bleed stale positive integrator and cap positive output on real decel
    {"CscCurvatureLearningEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // StarPilot curve-speed self-learning: learns comfort lateral accel per curvature from the driver's manual driving
    {"CurvatureLearningData", {PERSISTENT | BACKUP, STRING}},  // JSON bucket data for CscCurvatureLearningEnabled
    {"CscVisionEnvelopeEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // StarPilot curve-speed control half: per-point distance envelope + far-field curvature correction replaces the 97th-percentile point estimate
    {"AccelSmoothstepEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // StarPilot smoothstep accel envelope: C2-continuous interpolation of the accel personality curves instead of linear np.interp
    {"LaneChangeCloseGapEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // StarPilot absolute lane-change headway: ramp t_follow toward a shorter absolute gap while signalling out; blindspot / braking-lead gated
    {"LaneChangeMergeAssistEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // StarPilot lane-change merge assist: brake floor + accel bias while merging around a lead we are leaving; blindspot / close-lead / stop gated
    {"NNFFMode", {PERSISTENT | BACKUP, INT, "0"}},  // StarPilot NNFF lateral control: 0=off, 1=lite (jerk friction), 2=full NN feedforward
    {"LaneCenteringEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // StarPilot vision lane-centering: bounded curvature correction toward the lane center (not for use with LateralLaneCentering)
    {"LaneCenterOffset", {PERSISTENT | BACKUP, FLOAT, "0"}},  // Lane centering lateral offset in meters (-0.3..0.3)
    {"LaneCenteringE2EAuthority", {PERSISTENT | BACKUP, BOOL, "0"}},  // Attenuate lane-centering correction on large deliberate path errors unless near a boundary
    {"LoudBlindspotAlert", {PERSISTENT | BACKUP, BOOL, "0"}},  // StarPilot blind-spot advisory: replace the blocked-lane-change alert with a louder blind-spot alert while a lane change is blocked
    {"LoudBlindspotAlertWhenDisengaged", {PERSISTENT | BACKUP, BOOL, "0"}},  // StarPilot blind-spot advisory: chime while lateral control is off and the driver signals toward an occupied blind spot on the same side
    {"LoudBlindspotAlertMuteAtStandstill", {PERSISTENT | BACKUP, BOOL, "0"}},  // StarPilot blind-spot advisory: mute only the disengaged advisory while parked/stopped
    {"WebPushVapidKeys", {PERSISTENT | BACKUP, STRING}},
    {"WebPushSubscriptions", {PERSISTENT | BACKUP, JSON}},
    // Ensures steer-to-zero Mazda torque defaults are seeded once.
    {"MazdaTorqueDefaultsApplied", {PERSISTENT | BACKUP, BOOL}},
    // Tune version last seeded for the steer-to-zero Mazda EPS; a bump re-seeds everyone once.
    {"MazdaTorqueTuneSeeded", {PERSISTENT | BACKUP, FLOAT}},

    {"DistractionDetectionLevel", {PERSISTENT | BACKUP, INT, "1"}},
    {"DisableDM", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"LivestreamActiveCamera", {CLEAR_ON_MANAGER_START | DONT_LOG, STRING}},
    {"LivestreamEncoderLagging", {CLEAR_ON_MANAGER_START | DONT_LOG, BOOL}},
    {"LocalDriveStats", {PERSISTENT, JSON}},
    {"TripsDataSource", {PERSISTENT | BACKUP, STRING, "local"}},
    {"SpDevBeep", {PERSISTENT, BOOL, "0"}},
    {"WebuiHeadlessMode", {PERSISTENT | BACKUP, STRING, "auto"}},
    {"IsOnroadPreview", {CLEAR_ON_MANAGER_START, BOOL}},
    {"IsOnroad", {PERSISTENT, BOOL, "0"}},  // onroad state mirror written for carrot phone-app broadcast
    {"CarName", {PERSISTENT, STRING}},  // user-set car name, sent via carrot FTP export

    {"ImuCalibrationEnabled", {PERSISTENT, BOOL}},
    {"ImuCalibrationMatrix", {PERSISTENT, BYTES}},
    {"ImuCalibrationRequested", {PERSISTENT, BOOL}},
    {"ImuCalibrationStatus", {PERSISTENT, STRING}},
    {"HideFirehosePrompt", {PERSISTENT | BACKUP, BOOL, "0"}},
    // Longitudinal MPC tuning
    {"LongitudinalMpcTuningComfortBrake", {PERSISTENT | BACKUP, FLOAT, "2.5"}},
    {"LongitudinalMpcTuningStopDistance", {PERSISTENT | BACKUP, FLOAT, "6.0"}},
    {"LongitudinalMpcTuningTFollowRelaxed", {PERSISTENT | BACKUP, FLOAT, "1.75"}},
    {"LongitudinalMpcTuningTFollowStandard", {PERSISTENT | BACKUP, FLOAT, "1.45"}},
    {"LongitudinalMpcTuningTFollowAggressive", {PERSISTENT | BACKUP, FLOAT, "1.25"}},
    {"LongitudinalMpcTuningXEgoObstacleCost", {PERSISTENT | BACKUP, FLOAT, "3.0"}},
    {"LongitudinalMpcTuningJEgoCost", {PERSISTENT | BACKUP, FLOAT, "5.0"}},
    {"LongitudinalMpcTuningAChangeCost", {PERSISTENT | BACKUP, FLOAT, "200.0"}},
    {"LongitudinalMpcTuningDangerZoneCost", {PERSISTENT | BACKUP, FLOAT, "100.0"}},
    {"LongitudinalMpcTuningLeadDangerFactor", {PERSISTENT | BACKUP, FLOAT, "0.75"}},

    // Three-channel jerk scaling, per personality. The stock path scales every
    // jerk-related cost with one number, so asking for a gentler acceleration
    // also softened the approach to the lead and the speed changes. These split
    // it: `JerkAccel` scales the acceleration-change cost, `JerkSpeed` scales
    // the jerk cost, and `DangerBias` scales the danger-zone cost on top of
    // the danger channel. 1.0 means "unchanged", so the defaults reproduce the
    // stock tuning exactly. Range 0.25 - 2.0; out-of-range values fall back to 1.0.
    {"LongitudinalMpcTuningAggressiveJerkAccel", {PERSISTENT | BACKUP, FLOAT, "1.0"}},
    {"LongitudinalMpcTuningAggressiveJerkDanger", {PERSISTENT | BACKUP, FLOAT, "1.0"}},
    {"LongitudinalMpcTuningAggressiveJerkSpeed", {PERSISTENT | BACKUP, FLOAT, "1.0"}},
    {"LongitudinalMpcTuningAggressiveDangerBias", {PERSISTENT | BACKUP, FLOAT, "1.0"}},
    {"LongitudinalMpcTuningStandardJerkAccel", {PERSISTENT | BACKUP, FLOAT, "1.0"}},
    {"LongitudinalMpcTuningStandardJerkDanger", {PERSISTENT | BACKUP, FLOAT, "1.0"}},
    {"LongitudinalMpcTuningStandardJerkSpeed", {PERSISTENT | BACKUP, FLOAT, "1.0"}},
    {"LongitudinalMpcTuningStandardDangerBias", {PERSISTENT | BACKUP, FLOAT, "1.0"}},
    {"LongitudinalMpcTuningRelaxedJerkAccel", {PERSISTENT | BACKUP, FLOAT, "1.0"}},
    {"LongitudinalMpcTuningRelaxedJerkDanger", {PERSISTENT | BACKUP, FLOAT, "1.0"}},
    {"LongitudinalMpcTuningRelaxedJerkSpeed", {PERSISTENT | BACKUP, FLOAT, "1.0"}},
    {"LongitudinalMpcTuningRelaxedDangerBias", {PERSISTENT | BACKUP, FLOAT, "1.0"}},

    // Amap / Carrot (phone projection & navigation)
    // CarrotAmapBlindSpotEnabled controls 7706 UDP blind-spot / LiDAR / extBlinker
    // fields and is unrelated to the removed Amap Web map-data provider.
    // OSM offline map data. Off means "do not use the offline map for speed limits
    // or road names", so a user who relies on carrot can silence the offline
    // fallback. Default 1 keeps existing behaviour.
    {"OsmMapDataEnabled", {PERSISTENT | BACKUP, BOOL, "1"}},
    // Parse 7706 UDP blind-spot / LiDAR / extBlinker fields (AmapNaviServ).
    {"CarrotAmapBlindSpotEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    // Tuning metadata, read back through Params.get_tuning_level /
    // get_settings_tier. tuning_level: 0 = not a knob, 1 = everyday,
    // 2 = behaviour you should understand first, 3 = expert. settings_tier
    // decides whether a settings page shows it without searching. Declaring
    // it here is what lets the catalog group these knobs from one source
    // instead of a hand-maintained list that drifts. The stock value is left
    // at std::nullopt: these switches do not exist on any car, so their
    // registered default already is the value to fall back to.
    {"CarrotEnabled", {PERSISTENT | BACKUP, BOOL, "1", std::nullopt, 1, SETTINGS_SIMPLE}},
    // Behaviour switch for the 7714 WebSocket v2 navi stream. When off, card.py
    // consumes only the 7706 navLaneGuide path and ignores the v2 lane data.
    // NOT a process gate: carrot_navi is always_run (mirrors CarrotPilot) so the
    // 7714 endpoint is always reachable; this only decides whether what it
    // produces reaches the driving stack.
    {"CarrotNaviV2Enabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    // Opt-in system time sync from the phone's 7706/7714 epochTime/timezone.
    // Default OFF: modifying the system clock on a running car is dangerous and
    // sunnypilot already keeps time via NTP. Only when explicitly enabled does
    // carrot_serv nudge the clock/timezone, and only within a limited drift.
    {"CarrotNtpTimeSync", {PERSISTENT | BACKUP, BOOL, "0"}},
    // Retired. The listen port is the CARROT_MAN_UDP_PORT constant in carrot_man.py:/n    // the phone app hard-codes 7706 as its fallback in three paths and offers no way
    // to change it, so a configurable value could only cause silent packet loss. Kept
    // registered so params_migration can clear a stale value; not exposed in any UI.
    {"CarrotManUdpPort", {PERSISTENT | BACKUP, INT, "7706"}},
    {"CarrotPanelSide", {PERSISTENT | BACKUP, INT, "0"}},  // carrot nav HUD panel side: 0=left, 1=right
    {"CarrotPanelOpacity", {PERSISTENT | BACKUP, INT, "100"}},  // carrot nav HUD panel opacity percent 0-100
    {"LiDARUdpPort", {PERSISTENT | BACKUP, INT, "4211"}},  // LiDAR/camera direct-UDP listen port; dormant until start_navi_comm() is wired (C3 decision)
    // DrivingMode enum (carrot_functions.py): 1=Eco, 2=Safe, 3=Normal, 4=High.
    // The comment here used to read "0=eco,1=normal,2=sport,3=safe", which matches
    // nothing in the enum, and the default was "1" on that mistaken reading - so the
    // running mode was Eco while config.py, nav_params.json and both UIs said Normal.
    {"MyDrivingMode", {PERSISTENT | BACKUP, INT, "3"}},  // 1=Eco, 2=Safe, 3=Normal, 4=High
    // TFollowGap/CruiseMaxVals use the CarrotPilot int*100 representation so
    // that carrot_functions.py can keep dividing by 100.0 (matching cp).
    {"TFollowGap1", {PERSISTENT | BACKUP, INT, "110"}},
    {"TFollowGap2", {PERSISTENT | BACKUP, INT, "120"}},
    {"TFollowGap3", {PERSISTENT | BACKUP, INT, "140"}},
    {"TFollowGap4", {PERSISTENT | BACKUP, INT, "160"}},
    // cp tuning alignment: params present in CarrotPilot settings but newly
    // registered here so webui read/reset works and defaults match cp.
    {"CruiseGapLevels", {PERSISTENT | BACKUP, INT, "4"}},
    // How many follow-gap levels the vehicle exposes (3 or 4). Read by the
    // carrot server (cruise_gap.py) when the distance button cycles the gap;
    // spans the cluster personality range. Same default as cp.
    {"LongitudinalPersonalityMax", {PERSISTENT | BACKUP, INT, "3"}},
    // Restored with the VCruiseCarrot port (cp L7). These were removed in the dead-key
    // cleanup because nothing read them; VCruiseCarrot is their reader.
    {"AutoCruiseControl", {PERSISTENT | BACKUP, INT, "0"}},
    {"AutoGasCancelSpeed", {PERSISTENT | BACKUP, INT, "30"}},
    {"AutoGasTokSpeed", {PERSISTENT | BACKUP, INT, "0"}},
    {"PaddleMode", {PERSISTENT | BACKUP, INT, "0"}},
    {"SoftHoldOnCancel", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"UseLaneLineSpeed", {PERSISTENT | BACKUP, INT, "0"}},
    // New with L7.
    {"ActivateCruiseAfterBrake", {CLEAR_ON_MANAGER_START, INT, "0"}},
    {"AutoRoadSpeedAdjust", {PERSISTENT | BACKUP, INT, "50"}},
    {"AutoSpeedUptoRoadSpeedLimit", {PERSISTENT | BACKUP, INT, "0"}},
    {"LeadAccelResponseTF1", {PERSISTENT | BACKUP, INT, "-1"}},
    {"LeadAccelResponseTF2", {PERSISTENT | BACKUP, INT, "-1"}},
    {"LeadAccelResponseTF3", {PERSISTENT | BACKUP, INT, "-1"}},
    {"LeadAccelResponseTF4", {PERSISTENT | BACKUP, INT, "-1"}},
    {"AutoNaviRearCameraHoldDistance", {PERSISTENT | BACKUP, INT, "100"}},
    // Removed: carrot keys for opendbc-layer features this fork has not ported.
    // They were registered (and some drawn in a UI) but no code in this tree read them,
    // so the knob advertised a feature that did not exist. See artifacts/carrot_control_audit/
    // cp_sp_opendbc_integration_gaps_2026-09-23.md for what each one would need.
    {"CruiseMaxVals0", {PERSISTENT | BACKUP, INT, "160"}},
    {"CruiseMaxVals1", {PERSISTENT | BACKUP, INT, "160"}},
    {"CruiseMaxVals2", {PERSISTENT | BACKUP, INT, "120"}},
    {"CruiseMaxVals3", {PERSISTENT | BACKUP, INT, "100"}},
    {"CruiseMaxVals4", {PERSISTENT | BACKUP, INT, "80"}},
    {"CruiseMaxVals5", {PERSISTENT | BACKUP, INT, "70"}},
    {"CruiseMaxVals6", {PERSISTENT | BACKUP, INT, "60"}},
    {"TrafficLight", {CLEAR_ON_MANAGER_START, JSON, "{}"}},  // fused/carrot navi traffic-light state
    {"CarrotNaviCrossroad", {CLEAR_ON_MANAGER_START, JSON, "{}"}},  // visible complex-crossroad hint from 7714 v2
    {"CarrotNaviImage", {CLEAR_ON_MANAGER_START, JSON, "{}"}},  // 7714 v2 complex-crossroad base64 image for HUD overlay
    {"CarrotNaviDebug", {CLEAR_ON_MANAGER_START, JSON, "{}"}},  // carrot navi debug state for UI viewer
    {"CarrotNaviWebBootstrapRequest", {CLEAR_ON_MANAGER_START, STRING, ""}},  // web bootstrap request payload from webui
    {"CarrotNaviAppStatus", {CLEAR_ON_MANAGER_START, STRING, ""}},  // 7714 v2 app foreground/focus/map/capture status
    {"CarrotNaviCameraState", {CLEAR_ON_MANAGER_START, STRING, ""}},  // 7714 v2 camera mode/level/tilt/bearing
    {"CarrotNaviCompositionState", {CLEAR_ON_MANAGER_START, STRING, ""}},  // 7714 v2 UI composition active panels
    {"TrafficLightDetectMode", {PERSISTENT | BACKUP, INT, "2"}},  // 0=off, 1=red-stop-only, 2=stop&go (cp default)  // 0=off,1=red stop,2=red stop + green go
    {"CarrotNavCruiseSpeedEnabled", {PERSISTENT | BACKUP, BOOL, "1", std::nullopt, 1, SETTINGS_SIMPLE}},
    {"CarrotWebEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    // Opt-in support terminal on 6999 (CarrotPilot's recovery/server.py). It serves an
    // unauthenticated login shell and git-recovery actions to anyone who can reach the port,
    // so unlike upstream (always_run) it is off by default. Only the manager gate and the
    // server's own startup check read it.
    {"CarrotRecoveryEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    // Unified control killswitches (carrot > Amap > OSM arbitration). Default off/safe.
    {"CarrotLongitudinalSourceEnabled", {PERSISTENT | BACKUP, BOOL, "1", std::nullopt, 2, SETTINGS_ADVANCED}},  // enable CarrotPlanner as a LongitudinalPlanSP source (default ON: the vision traffic-light stop&go chain lives inside it and must not depend on manual opt-in)
    {"CarrotTrafficLightFusionEnabled", {PERSISTENT | BACKUP, BOOL, "0", std::nullopt, 2, SETTINGS_ADVANCED}},  // fuse carrot / Amap / vision traffic lights
    {"SignalAssistMode", {PERSISTENT, INT, "0"}},  // 0 off, 1 red-light shadow only, 2 prepare/start control (experimental)
    {"CarrotTurnAccelEnabled", {PERSISTENT | BACKUP, BOOL, "0", std::nullopt, 2, SETTINGS_ADVANCED}},  // cap positive accel by future model curvature in turns
    {"CarrotCutinPredecelEnabled", {PERSISTENT | BACKUP, BOOL, "0", std::nullopt, 2, SETTINGS_ADVANCED}},  // bounded pre-decel for strong early corner-radar cut-in risk
    {"CarrotLeadPreviewEnabled", {PERSISTENT | BACKUP, BOOL, "0", std::nullopt, 2, SETTINGS_ADVANCED}},  // early-decel preview from radar lead deceleration
    // cp CruiseMaxVals0-6 cruise-acceleration envelope (CarrotPlanner.get_carrot_accel),
    // wired through get_carrot_max_accel as a third only-lowers-the-cap contributor.
    // A comfort/character curve, not a safety gate: keep OFF until device A/B
    // validation. Defaults match stock openpilot's envelope at the endpoints but are
    // stronger mid-range (1.2 vs 0.8 m/s² near 40 kph).
    {"CarrotCruiseAccelEnabled", {PERSISTENT | BACKUP, BOOL, "0", std::nullopt, 2, SETTINGS_ADVANCED}},
    // Traffic Mode (StarPilot port): gesture-toggled low-speed follow profile
    // with dedicated curves. Curve math lives in sunnypilot/carrot/traffic_mode.py;
    // defaults are verbatim StarPilot param defaults.
    {"TrafficModeEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    // StarPilot five-channel MPC jerk split (direction-selected at the planner).
    // A/B-gated: OFF keeps the single-factor carrot path byte-identical.
    {"MPCJerkChannelsEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    // StarPilot Force Stop 2.0 (commitment/hold/release state machine). A/B gate:
    // OFF keeps the planner byte-identical; ON can only lower the cruise target
    // and add a virtual stop obstacle - never raise accel. Needs safety review.
    {"ForceStopEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    // StarPilot ModelThrottleGate (source-timed 250ms throttle comfort hysteresis).
    // A/B gate: OFF keeps the single-frame 0.4 probability threshold untouched.
    {"ModelThrottleGateEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"TrafficFollow", {PERSISTENT | BACKUP, FLOAT, "0.75"}},
    {"RelaxedFollow", {PERSISTENT | BACKUP, FLOAT, "1.6"}},
    {"TrafficJerkAcceleration", {PERSISTENT | BACKUP, FLOAT, "100.0"}},
    {"RelaxedJerkAcceleration", {PERSISTENT | BACKUP, FLOAT, "100.0"}},
    // Display-only overlays. Neither one is read anywhere on the control path.
    {"CarrotRadarPointsEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // draw measured front-radar points in the road view
    {"CarrotSignalHudEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // draw the neural signal evidence ring (needs SignalAssistMode > 0)
    {"LeadBrakeLights", {PERSISTENT, BOOL, "0"}},  // display/log a lead brake-lamp candidate; display+log only, never a control input (needs SignalAssistMode > 0)
    {"CarrotArs510Enabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // opt-in ARS510 receive path for radar-DBC-less Toyota cars (RAV4 TSS2 2022/2023)
    // Carrot longitudinal follow refinements, ported from CarrotPilot. All default
    // off so the stock ACC path is unchanged until each one is validated on road.
    {"CarrotStoppingLeadEnabled", {PERSISTENT | BACKUP, BOOL, "0", std::nullopt, 2, SETTINGS_ADVANCED}},   // require range evidence before a stopped lead counts as departing
    {"CarrotCruiseCoastingEnabled", {PERSISTENT | BACKUP, BOOL, "0", std::nullopt, 2, SETTINGS_ADVANCED}}, // release cruise overspeed brake within a bounded margin
    {"CarrotCruiseCoastingPercent", {PERSISTENT | BACKUP, INT, "10", std::nullopt, 3, SETTINGS_ADVANCED}}, // coasting margin, 0-10 (percent); only read when the toggle is on
    {"CarrotBrakingGapEnabled", {PERSISTENT | BACKUP, BOOL, "0", std::nullopt, 2, SETTINGS_ADVANCED}},     // comfort reserve against the lead braking path
    {"CarrotGapRecoveryEnabled", {PERSISTENT | BACKUP, BOOL, "0", std::nullopt, 2, SETTINGS_ADVANCED}},    // recover the cruise gap after a lead pulls away
    {"CarrotRadarOnlyWarningEnabled", {PERSISTENT | BACKUP, BOOL, "0"}}, // advisory alert for a measured obstacle with no selected lead
    // Written by the settings UI / web; read by selfdrived. Chime-only cut-in
    // alert for a detected CUT-IN promoted to leadTwo (cp parity, alert only).
    {"CarrotCutinAlertEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"CarrotLateralReadinessEnabled", {PERSISTENT | BACKUP, BOOL, "0", std::nullopt, 3, SETTINGS_ADVANCED}}, // block startup steering until lateral inputs and CAN are ready
    {"CarrotFastRadarEnabled", {PERSISTENT | BACKUP, BOOL, "0", std::nullopt, 3, SETTINGS_ADVANCED}},      // refresh a selected lead's kinematics from newer liveTracks (Hyundai only)
    {"CarrotCutoutReliefEnabled", {PERSISTENT | BACKUP, BOOL, "0", std::nullopt, 2, SETTINGS_ADVANCED}},   // ease future following demand for a confirmed lead cut-out
    {"TrafficLightNavCautionOnly", {PERSISTENT | BACKUP, BOOL, "1"}},       // fused red light only warns; set 0 to allow stop assist
    {"DesireArbiterEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},             // lateral lane-change/fork desire from nav
    // Let carrot ATC (auto turn control) synthesise a turn signal from the phone's
    // navigation intent. OFF by default. When on, an ATC/atcType/forkLeft-style packet
    // makes desire_helper treat a blinker as pressed, which reaches the vehicle: the
    // synthetic blinker drives LaneChangeState.preLaneChange -> modelV2 laneChangeState
    // -> controlsd CC.left/rightBlinker -> the car's own turn-signal CAN message. That is
    // Navigation-driven actuation gate (synthetic blinker + ATC auto steering).
    // Product decision 2026-11: default ON to match cp's out-of-the-box behavior;
    // desire_helper also treats a missing key as enabled, so wiping /data/params
    // restores the default. BSD / obstacle / driver-cancel sub-gates stay active.
    {"CarrotAtcBlinkerEnabled", {PERSISTENT | BACKUP, BOOL, "1", std::nullopt, 1, SETTINGS_SIMPLE}},
    // Traffic-light YOLO observer (signalyolod): display-only road-scene reading
    // drawn as boxes + labels on the driving view. Never feeds control; the
    // file-based /data/signal-yolo-shadow opt-in still ORs in for CLI users.
    {"SignalYoloEnabled", {PERSISTENT | BACKUP, BOOL, "0", std::nullopt, 1, SETTINGS_SIMPLE}},
    {"CarrotSourceTimeoutMs", {PERSISTENT | BACKUP, INT, "2000", std::nullopt, 3, SETTINGS_ADVANCED}},          // carrot packet timeout [ms]
    {"CarrotTrafficCongestionEnabled", {PERSISTENT | BACKUP, BOOL, "0", std::nullopt, 1, SETTINGS_SIMPLE}},   // fold phone TMC congestion into SmartCruiseControlMap (only lowers the target)
    // Carrot navigation deceleration for a point ahead: ATC turn speed, the curve
    // speed table, and the route-curvature speed. Folds into SmartCruiseControlMap
    // (which must ALSO be on for it to actuate, same as the congestion cap).
    {"CarrotMapDecelEnabled", {PERSISTENT | BACKUP, BOOL, "1", std::nullopt, 2, SETTINGS_ADVANCED}},  // default ON: carrot navigation deceleration out-of-the-box (user request)
    // One-shot: the first time Carrot navigation is enabled, its map-deceleration
    // sub-features (congestion / map-decel / Amap curve) are seeded ON so the user
    // does not have to find three more switches. Each stays independently offable
    // afterwards - they are killswitches, not prerequisites.
    {"CarrotNavFeaturesSeeded", {PERSISTENT, BOOL, "0"}},
    // One-shot legacy migration: devices that ran carrot before AutoTurnControl
    // was default-on carry config.py's old seeded 0, and the seeding block above
    // cannot fix them (CarrotNavFeaturesSeeded is already set). CarrotServ bumps
    // a stored 0 to full ATC (2) exactly once under this flag; any explicit user
    // choice made afterwards - including 0 - is respected forever.
    {"CarrotAtcMigrated", {PERSISTENT, BOOL, "0"}},
    {"HapticFeedbackWhenSpeedCamera", {PERSISTENT, INT, "0"}},
    // Published by networkd; the Carrot web dialog reads it for the QR link.
    {"NetworkAddress", {CLEAR_ON_MANAGER_START, STRING}},
    // CarrotAssist tools screen-record toggle; written by the voice-assistant
    // tools bridge after an explicit grant. Mirrors CarrotPilot's contract.
    {"ScreenRecord", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    // Destination pushed by the phone (sunnylink athena RPC setNavDestination,
    // and carrot_man's external-navi path). Both wrote it through
    // Params.put() while it was unregistered, so check_key() raised
    // UnknownKeyName: the athena RPC call had no guard around it at all, and
    // carrot's copy only survived because of a broad except.
    // JSON type: writers must pass a dict, not a json.dumps() string.
    {"NavDestination", {PERSISTENT, JSON, "{}"}},
    // Session-scoped Mapbox destination written by the carrot web panel
    // (server/features/navigation.py POST /api/navigation/destination). Lives in
    // the tmpfs store (/dev/shm/params) and is read by navd's recompute_route,
    // which prefers it over the persistent NavDestination while it exists.
    // cp parity: cleared on manager start / offroad transition instead of a
    // manager drive-end hook (this fork's navd has no manager cleanup hook);
    // navd also removes it on arrival. DONT_LOG keeps coordinates out of logs.
    {"NavDestinationTemporary", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION | DONT_LOG, JSON, "{}"}},
    // Optional intermediate waypoints for the Mapbox route request (JSON list of
    // [lon, lat] pairs). Written by the carrot web panel, consumed by navd's
    // route calculation (cp navd parity); cleared with the destination.
    {"NavDestinationWaypoints", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, JSON, "[]"}},
    // Mapbox geocoding public token (pk.*). Written via the carrot web panel's
    // Settings → Network, read by the /api/navigation/search endpoint and navd.
    {"MapboxPublicKey", {PERSISTENT, STRING}},
    // Onroad navigation instruction card (StarPilot port). carrot_man folds navInstructionCarrotSP
    // into this JSON every publish; the card renders it and long-press cancel clears it.
    {"NavigationCardEnabled", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"NavInstructionState", {CLEAR_ON_OFFROAD_TRANSITION, JSON, "{}"}},
    {"NavLaneGuideEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"NavInstructionCollapsed", {PERSISTENT, BOOL, "0"}},

    // Personality profiles: per-personality accel/following/jerk overrides (StarPilot port).
    {"CustomPersonalities", {PERSISTENT | BACKUP, BOOL, "0"}},  // enable the profile overrides below
    {"LongitudinalPersonalityProfiles", {PERSISTENT, JSON, "{}"}},  // {"0": {"accel": ..., ...}, "1": ..., "2": ...}
    // Timezone the phone pushed, plus who set it. carrot_serv writes them after
    // syncing the clock from the app so timed.py does not immediately overwrite
    // the app's value with the device's own guess.
    {"TimezoneName", {PERSISTENT, STRING}},
    {"TimezoneSource", {PERSISTENT, STRING}},
    // Registered after the unregistered-reads audit: these BYD-platform and lateral
    // tuning reads were live code with no registration, so no UI or whitelist could
    // ever reach them. Defaults are 0 - the carcontroller's own per-platform
    // fallbacks keep governing exactly as before; nothing changes until a value is
    // actually written.
    {"BydBsdType2", {PERSISTENT, BOOL, "0"}},
    {"BydLatUseSiglin", {PERSISTENT, BOOL, "0"}},
    {"BydLowSpdLong", {PERSISTENT, BOOL, "0"}},
    {"BydModifiedStockLong", {PERSISTENT, BOOL, "0"}},
    {"BydMpcTsr", {PERSISTENT, BOOL, "0"}},
    {"EnableExtRadar", {PERSISTENT, BOOL, "0"}},
    {"UseRedPanda", {PERSISTENT, BOOL, "0"}},
    {"DualPanda", {PERSISTENT, BOOL, "0"}},
    {"LateralAngleSpdBp1", {PERSISTENT, INT, "0"}},
    {"LateralAngleSpdBp2", {PERSISTENT, INT, "0"}},
    {"LateralAngleSpdDn0", {PERSISTENT, INT, "0"}},
    {"LateralAngleSpdDn1", {PERSISTENT, INT, "0"}},
    {"LateralAngleSpdDn2", {PERSISTENT, INT, "0"}},
    {"LateralAngleSpdUp0", {PERSISTENT, INT, "0"}},
    {"LateralAngleSpdUp1", {PERSISTENT, INT, "0"}},
    {"LateralAngleSpdUp2", {PERSISTENT, INT, "0"}},
    {"LateralAngleTorqCut", {PERSISTENT, INT, "0"}},
    {"LateralAngleTorqMax", {PERSISTENT, INT, "0"}},
    {"SpeedCorrect120", {PERSISTENT, INT, "0"}},
    {"SpeedCorrect30", {PERSISTENT, INT, "0"}},
    {"SpeedCorrect60", {PERSISTENT, INT, "0"}},
    {"SpeedCorrect90", {PERSISTENT, INT, "0"}},
    {"CarrotNavLaneGuideBlockEnabled", {PERSISTENT | BACKUP, BOOL, "1"}},   // let 7706 navLaneGuide block non-guided adjacent lanes (default ON per user: lateral guidance out of the box)
    {"CarrotNavLaneCoordination", {PERSISTENT | BACKUP, BOOL, "1"}},        // block lane changes away from the guided exit within the convergence window (constraint-only; default ON per user)
    // Dual-source navigation fusion P0-P4 (all new features default OFF).
    // Safety invariant: fusion may only lower the speed target or add lane-change
    // blocking; it never raises speed or initiates a lane change.
    {"NaviArbiterMode", {PERSISTENT | BACKUP, INT, "0"}},                       // 0=single source, 1=dual-source TBT vote, 2=dual-source conservative
    {"CarrotNavDualSourceEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},           // allow >1 CNV2 control session (tencent + amap) with separate source tags
    {"CarrotNavHdConfidenceMergeEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},    // P1: merge HD lane confidence across both sources
    {"CarrotNavEtcLaneGuideEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},         // P1: block non-ETC adjacent lane (constraint only)
    {"CarrotNavGreenWaveEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},            // P2: green-wave speed band (lower-bound cap only)
    {"CarrotNavGreenStartTriggerEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},    // P2: map green countdown as traffic-light start trigger source
    {"CarrotNavExitSignPreDecelEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},     // P2: 200 m exit-sign advisory pre-deceleration
    {"CarrotNavVoicePassthroughEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},     // P3: forward nav TTS text to soundd
    {"CarrotNavCrossImageEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},           // P3: expose large crossroad image / toll fee to HUD
    {"CarrotNavCurveLearnFeedEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},       // P4: feed nav route curvature into curve_speed_learning
    // Carrot speed/turn/navi tuning surface. Defaults mirror cp/fp behavior where applicable;
    // keys are registered so UnifiedParams writes land in the cross-process Params store.
    {"AutoCurveSpeedLowerLimit", {PERSISTENT | BACKUP, INT, "30"}},
    {"AutoCurveSpeedFactor", {PERSISTENT | BACKUP, INT, "100"}},
    {"AutoCurveSpeedAggressiveness", {PERSISTENT | BACKUP, INT, "100"}},
    // StarPilot curve_speed learning layer (sunnypilot/carrot/curve_speed_learning/): appended keys only.
    {"CurveSpeedLearning", {PERSISTENT | BACKUP, BOOL, "0"}},    // master switch; off -> carrot curve-speed baseline unchanged
    {"CurveComfortData", {PERSISTENT | BACKUP, STRING, ""}},     // learned v1 JSON document {"version":1,"buckets":{...}}
    {"CurveSpeedFeedback", {PERSISTENT | BACKUP, STRING, ""}},   // driver nudge channel "up"/"down"; consumed+cleared by curve_speed_learning/runtime.py
    {"AutoTurnControl", {PERSISTENT | BACKUP, INT, "2"}},  // cp ATC: 0 off, 1 steering only, 2 speed+steering, 3 speed only; default full
    {"AutoTurnControlRightLaneChange", {PERSISTENT | BACKUP, BOOL, "0"}},  // cp 32ed45b2e: independent right-fork TBT physical-indicator admission
    {"ManualLaneChangeIndicator", {PERSISTENT | BACKUP, BOOL, "0"}},  // cp boundary_indicator add-on: manual lamp feedback isolation
    // cp indicator_observer/manual_turn_indicator add-on: steering-torque + measured-yaw initiated lamp turn;
    // writer settings UI, reader selfdrived/indicator_layer.py (AutoBlinkerControl lamp_mode gated)
    {"ManualTurnIndicator", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ModelDesireIndicator", {PERSISTENT | BACKUP, BOOL, "0"}},  // cp indicator_observer: lamp-only model desire intent observation
    {"ModelPathIndicator", {PERSISTENT | BACKUP, BOOL, "0"}},  // cp indicator_observer: lamp-only model path/curve intent observation
    {"CarrotTrafficStopProfileEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // SunnyPilot StopProfileGenerator: closed-form jerk-limited stop envelope for traffic-light stop&go
    {"ExternalBeepEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},  // SunnyPilot beepd: GPIO buzzer on engage/disengage (no-op when gpio absent)
    {"FavoriteDestinations", {PERSISTENT | BACKUP, STRING, "[]"}},  // StarPilot destination_store: saved navigation favorites (JSON list)
    {"ApiCache_NavDestinations", {PERSISTENT, STRING, "[]"}},  // StarPilot destination_store: recent destinations cache, max 10 (JSON list)
    {"SLCForceCruiseSpeed", {CLEAR_ON_MANAGER_START, FLOAT, "0.0"}},  // StarPilot wheel_controlsd SetSpeed action: forced cruise speed (m/s)
    {"AutoBlinkerControl", {PERSISTENT | BACKUP, INT, "0"}},
    {"CanfdBlinkerControl", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"LaneChangeBsd", {PERSISTENT | BACKUP, INT, "0"}},
    {"LaneChangeLeverWait", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"AutoTurnControlSpeedTurn", {PERSISTENT | BACKUP, INT, "20"}},
    {"AutoTurnControlTurnEnd", {PERSISTENT | BACKUP, INT, "6"}},
    {"AutoTurnMapChange", {PERSISTENT | BACKUP, BOOL, "0"}},
    // stage 3: cp-only carrot navi/tuning params (ATC_VNAVI / VNAVI groups and
    // carrot cruise/vehicle knobs). Type/flags/defaults copied verbatim from cp;
    // consumers land in stages 1-2.
    {"VehicleNaviCurveControl", {PERSISTENT, BOOL, "0"}},
    {"VehicleNaviCurveMppControl", {PERSISTENT, BOOL, "1"}},
    {"VehicleNaviRampCurveControl", {PERSISTENT, BOOL, "1"}},
    {"VehicleNaviCurveSpeedFactor", {PERSISTENT, INT, "100"}},
    {"VehicleNaviCurveCtrlEnd", {PERSISTENT, INT, "3"}},
    {"VehicleNaviJunctionAssist", {PERSISTENT, BOOL, "0"}},
    {"VehicleNaviRouteDrive", {PERSISTENT, BOOL, "0"}},
    {"VehicleNaviAtcSeparateSettings", {PERSISTENT, BOOL, "0"}},
    {"VehicleNaviAtcMode", {PERSISTENT, INT, "0"}},
    {"VehicleNaviAtcTurnSpeed", {PERSISTENT, INT, "20"}},
    {"VehicleNaviAtcHighwaySpeed", {PERSISTENT, INT, "0"}},
    {"VehicleNaviAtcTurnEnd", {PERSISTENT, INT, "6"}},
    {"VehicleNaviAtcMapChange", {PERSISTENT, BOOL, "0"}},
    {"VehicleNaviAtcRightLaneChange", {PERSISTENT, INT, "0"}},
    {"VehicleNaviDecelCancel", {PERSISTENT, BOOL, "0"}},
    {"VehicleNaviDecelCancelBox", {PERSISTENT, BOOL, "1"}},
    {"VehicleNaviDecelCancelMobileZone", {PERSISTENT, BOOL, "1"}},
    {"VehicleNaviDecelCancelBump", {PERSISTENT, BOOL, "1"}},
    {"VehicleNaviDecelCancelUnknown", {PERSISTENT, BOOL, "0"}},
    {"VehicleNaviDecelCancelEarlyWarning", {PERSISTENT, BOOL, "0"}},
    {"CarrotCruiseMode", {PERSISTENT, INT, "0"}},
    {"ParallaxLaneAssist", {PERSISTENT, BOOL, "1"}},
    {"UseHiPass", {PERSISTENT, BOOL, "0"}},
    {"CcncClusterDisplay", {PERSISTENT, INT, "0"}},
    {"CcncTrafficBackground", {PERSISTENT, INT, "0"}},
    {"CommaPedalEnabled", {PERSISTENT, INT, "0"}},
    {"ModelVSignalDecel", {PERSISTENT, BOOL, "0"}},
    {"NNFF", {PERSISTENT, INT, "0"}},
    {"CanfdBlinkerKick", {PERSISTENT, BOOL, "0"}},
    {"CanfdBlinkerKickMode", {PERSISTENT, INT, "1"}},
    {"TeslaAutoSpeedLimit", {PERSISTENT, BOOL, "0"}},
    {"TeslaCanTrafficStop", {PERSISTENT, BOOL, "0"}},
    // cp carrot tuning keys still referenced by carrot_settings.json's menu/params
    // (dropped_undeclared must stay 0); defaults copied from cp.
    {"CruiseButtonTest1", {PERSISTENT, INT, "8"}},
    {"CruiseButtonTest2", {PERSISTENT, INT, "30"}},
    {"CruiseButtonTest3", {PERSISTENT, INT, "1"}},
    {"CruiseCoastingPercent", {PERSISTENT, INT, "0"}},
    {"CarrotCruiseDecel", {PERSISTENT, INT, "-1"}},
    {"CarrotCruiseAtcDecel", {PERSISTENT, INT, "-1"}},
    {"AChangeCostStarting", {PERSISTENT, INT, "10"}},
    {"SpeedTFFactor", {PERSISTENT, INT, "10"}},
    {"CustomSteerMax", {PERSISTENT, INT, "0"}},
    {"CustomSteerDeltaUp", {PERSISTENT, INT, "0"}},
    {"CustomSteerDeltaDown", {PERSISTENT, INT, "0"}},
    {"CustomSteerDeltaUpLC", {PERSISTENT, INT, "0"}},
    {"CustomSteerDeltaDownLC", {PERSISTENT, INT, "0"}},
    {"DisableMinSteerSpeed", {PERSISTENT, INT, "0"}},
    {"MaxAngleFrames", {PERSISTENT, INT, "89"}},
    {"MaxTimeOffroadMin", {PERSISTENT, INT, "60"}},
    {"HDPuse", {PERSISTENT, INT, "0"}},
    {"CanfdDebug", {PERSISTENT, INT, "0"}},
    {"HyundaiCanfdClusterDirectTx", {PERSISTENT, BOOL, "0"}},
    {"IsLdwsCar", {PERSISTENT, INT, "0"}},
    {"HardwareC3xLite", {PERSISTENT, INT, "0"}},
    {"AutoNaviSpeedCtrlEnd", {PERSISTENT | BACKUP, INT, "6"}},
    {"VehicleNaviCanControl", {PERSISTENT | BACKUP, INT, "0"}},
    {"VehicleNaviSchoolZoneControl", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"VehicleNaviSectionAvgControl", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"VehicleNaviSectionAvgMargin", {PERSISTENT | BACKUP, INT, "0"}},
    {"VehicleSpeedCameraControlMode", {PERSISTENT | BACKUP, INT, "1"}},
    // Written by the intro wizard's preset table (server/features/intro/presets.py) and
    // by the web panel's HDA step. Registering them is the fix for the preset endpoint
    // returning 500: set_param_value() re-raises UnknownKeyName when the key is in
    // neither params_keys.h nor the settings catalog, so a preset could never apply.
    // Same remedy as NavDestination above and the Byd* block before it.
    //
    // The consumers for these live in CarrotPilot's opendbc/monitoring layer, which this
    // fork does not carry (sp derives HyundaiFlags.CAMERA_SCC from the fingerprint, and
    // has no monitoring/config.py), so a value written here does not yet change driving
    // behaviour. Defaults match cp; nothing changes until a value is written. Registering
    // them keeps the write readable/backupable and means porting that layer later needs no
    // parameter migration.
    {"HyundaiCameraSCC", {PERSISTENT, INT, "0"}},   // cp: force HyundaiFlags.CAMERA_SCC
    {"CanfdHDA2", {PERSISTENT, INT, "0"}},          // cp: HDA1/HDA2 step (HKG only)
    {"DriverMonitoringMode", {PERSISTENT, INT, "0"}},        // cp: 1 = experimental DM
    {"DriverMonitoringSessionDisabled", {PERSISTENT, BOOL, "0"}},  // cp dm2d: disable gesture latch (consecutive CANCELs)
    {"Dm2EngineEnabled", {PERSISTENT, BOOL, "0"}},           // sp gate: 0 = legacy dmonitoringd engine (default), 1 = cp DM2 engine
    {"DriverMonitoringEnabled", {PERSISTENT, BOOL, "1"}},    // cp: master DM switch
    {"VehicleSpeedCameraDistanceTime", {PERSISTENT | BACKUP, INT, "60"}},
    {"AutoRoadSpeedLimitOffset", {PERSISTENT | BACKUP, INT, "-1"}},
    {"AutoNaviSpeedBumpTime", {PERSISTENT | BACKUP, INT, "1"}},
    {"AutoNaviSpeedBumpSpeed", {PERSISTENT | BACKUP, INT, "35"}},
    {"AutoNaviSpeedBumpEndDistance", {PERSISTENT | BACKUP, INT, "200"}},
    {"LatSuspendAngleDeg", {PERSISTENT | BACKUP, INT, "300"}},
    {"ClusterNaviMapTheme", {PERSISTENT | BACKUP, INT, "1"}},
    {"ClusterNaviMapType", {PERSISTENT | BACKUP, INT, "0"}},
    {"ClusterNaviMapFps", {PERSISTENT | BACKUP, INT, "1"}},
    {"CarrotNaviHudMapProfile", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"AutoNaviCountDownMode", {PERSISTENT | BACKUP, INT, "2"}},
    {"TurnSpeedControlMode", {PERSISTENT | BACKUP, INT, "1"}},
    {"MapTurnSpeedFactor", {PERSISTENT | BACKUP, INT, "100"}},
    // Carrot tuning surface (mirrors _DEFAULT_NAV_PARAMS in sunnypilot/carrot/config.py).
    // Registered so UnifiedParams writes land in the cross-process Params store;
    // nav_params.json remains a read fallback for values tuned before registration.
    {"AutoTurnDistOffset", {PERSISTENT | BACKUP, INT, "0"}},
    {"AutoForkDistOffset", {PERSISTENT | BACKUP, INT, "30"}},
    {"AutoDoForkBlinkerDist", {PERSISTENT | BACKUP, INT, "15"}},
    {"AutoDoForkNavDist", {PERSISTENT | BACKUP, INT, "15"}},
    {"AutoForkDistOffsetH", {PERSISTENT | BACKUP, INT, "1000"}},
    {"AutoDoForkDecalDistH", {PERSISTENT | BACKUP, INT, "50"}},
    {"AutoDoForkDecalDist", {PERSISTENT | BACKUP, INT, "20"}},
    {"AutoDoForkBlinkerDistH", {PERSISTENT | BACKUP, INT, "30"}},
    {"AutoDoForkNavDistH", {PERSISTENT | BACKUP, INT, "50"}},
    {"AutoUpRoadLimit", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"AutoUpRoadLimit40KMH", {PERSISTENT | BACKUP, INT, "15"}},
    {"AutoUpHighwayRoadLimit", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"AutoUpHighwayRoadLimit40KMH", {PERSISTENT | BACKUP, INT, "15"}},
    {"RoadType", {PERSISTENT | BACKUP, INT, "-1"}},
    {"AutoForkDecalRateH", {PERSISTENT | BACKUP, INT, "80"}},
    {"AutoForkSpeedMinH", {PERSISTENT | BACKUP, INT, "60"}},
    {"AutoKeepForkSpeedH", {PERSISTENT | BACKUP, INT, "5"}},
    {"AutoForkDecalRate", {PERSISTENT | BACKUP, INT, "80"}},
    {"AutoForkSpeedMin", {PERSISTENT | BACKUP, INT, "45"}},
    {"AutoKeepForkSpeed", {PERSISTENT | BACKUP, INT, "5"}},
    {"ShowDebugLog", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"AutoCurveSpeedFactorH", {PERSISTENT | BACKUP, INT, "100"}},
    {"AutoCurveSpeedAggressivenessH", {PERSISTENT | BACKUP, INT, "100"}},
    {"SameSpiCamFilter", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"StockBlinkerCtrl", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"DynamicBlindRange", {PERSISTENT | BACKUP, INT, "0"}},
    {"DynamicBlindDistance", {PERSISTENT | BACKUP, INT, "0"}},
    {"DisableBlindSpot", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"BsdDelayTime", {PERSISTENT | BACKUP, INT, "20"}},
    {"SideBsdDelayTime", {PERSISTENT | BACKUP, INT, "20"}},
    {"SideRelDistTime", {PERSISTENT | BACKUP, INT, "10"}},
    {"SidevRelDistTime", {PERSISTENT | BACKUP, INT, "10"}},
    {"SideRadarMinDist", {PERSISTENT | BACKUP, INT, "0"}},
    {"AutoTurnInNotRoadEdge", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"ContinuousLaneChange", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"NewLaneWidthDiff", {PERSISTENT | BACKUP, INT, "8"}},
    {"StopDistanceCarrot", {PERSISTENT | BACKUP, INT, "600"}},
    // One-shot marker for the StopDistanceCarrot -> LongitudinalMpcTuningStopDistance
    // merge. It must be registered: reading an unregistered key raises
    // UnknownKeyName, which the migration's except-block swallows, so the merge
    // would silently never run and the marker would be re-evaluated forever.
    {"CarrotStopDistanceMigrated", {PERSISTENT, STRING}},
    {"CarrotUdpPortMigrated", {PERSISTENT, STRING}},
    {"AutoNaviSpeedCtrlMode", {PERSISTENT | BACKUP, INT, "2"}},
    {"AutoNaviSpeedDecelRate", {PERSISTENT | BACKUP, INT, "120"}},  // 1.2 m/s^2 (cp default)
    {"AutoNaviSpeedSafetyFactor", {PERSISTENT | BACKUP, INT, "105"}},
    {"SoundVolumeAdjust", {PERSISTENT | BACKUP, INT, "100"}},
    {"SoundVolumeAdjustEngage", {PERSISTENT | BACKUP, INT, "100"}},
    {"CarrotException", {PERSISTENT | BACKUP, STRING, ""}},
    // Discord destination for the exception upload chain (carrot_man). Privacy
    // contract: no baked-in URL in this fork; empty until the operator supplies
    // one via param or CARROT_* / DISCORD_WEBHOOK_URL env.
    {"CarrotExceptionDiscordWebhookUrl", {PERSISTENT | BACKUP, STRING, ""}},
    // Hyundai 0x1EA physical blinker hold lease (cp parity). 0=off, 1/2=lease
    // modes; the consumer side (capnp field + hyundaicanfd cluster forward +
    // B1 writer) is a separate hardware-gated port on this fork.
    // Tire-track overlay on the driving view (cp parity): gradient ribbons at
    // +/-0.9 m along the predicted path plus an L/R/C drift readout. Display
    // only; 0 = off.
    {"CarrotTireTrajectory", {PERSISTENT | BACKUP, INT, "0"}},
    // CWeb push (remote reachability beacon). URL sources: CWEB_PUSH_REPORT_URL
    // env, then this param. No baked-in third-party endpoint (privacy-first).
    {"CwebPushReportUrl", {PERSISTENT | BACKUP, STRING, ""}},
    {"CwebPushRecoveryBoot", {PERSISTENT, BOOL, "0"}},
    {"JLeadFactor3", {PERSISTENT | BACKUP, FLOAT, "0"}},
    {"CruiseEcoControl", {PERSISTENT | BACKUP, INT, "2"}},
    // Planner stop threshold in hundredths of m/s (cp stopping_params). cp
    // default 50 (0.5); this fork keeps its historical 0.25 m/s default so the
    // knob changes nothing until tuned. get_stopping_speed repairs values
    // below 10 on read.
    {"MyDrivingModeAuto", {PERSISTENT | BACKUP, INT, "0"}},
    // Integer percent, like TFollowGap*: the consumer divides by 100. It was
    // declared FLOAT, which made the settings row unable to save - an int
    // control writing into a FLOAT key raises TypeMismatch, and the only control
    // that does write a float (use_float_scaling) divides by 100 first, so the
    // value it stores is 1.00 where the consumer expects 100.
    {"DynamicTFollowLC", {PERSISTENT | BACKUP, INT, "100"}},
    // Carrot longitudinal / t_follow tuning surface (webui exposure, mirrors config.py).
    {"LeadAccelResponse", {PERSISTENT | BACKUP, INT, "0"}},
    {"LongActuatorDelay", {PERSISTENT | BACKUP, INT, "20"}},
    {"LongTuningKf", {PERSISTENT | BACKUP, INT, "100"}},
    {"LongTuningKiV", {PERSISTENT | BACKUP, INT, "0"}},
    {"LongTuningKpV", {PERSISTENT | BACKUP, INT, "100"}},
    {"TFollowDecelBoost", {PERSISTENT | BACKUP, INT, "0"}},
    // Carrot cruise / acceleration tuning surface.
    {"CruiseButtonLongDelay", {PERSISTENT | BACKUP, INT, "40"}},
    {"CruiseButtonMode", {PERSISTENT | BACKUP, INT, "0"}},
    {"CruiseOnDist", {PERSISTENT | BACKUP, INT, "0"}},
    {"CruiseSpeed1", {PERSISTENT | BACKUP, INT, "10"}},
    {"CruiseSpeed2", {PERSISTENT | BACKUP, INT, "10"}},
    {"CruiseSpeed3", {PERSISTENT | BACKUP, INT, "10"}},
    {"CruiseSpeed4", {PERSISTENT | BACKUP, INT, "10"}},
    {"CruiseSpeed5", {PERSISTENT | BACKUP, INT, "10"}},
    {"CruiseSpeedUnit", {PERSISTENT | BACKUP, INT, "10"}},
    {"CruiseSpeedUnitBasic", {PERSISTENT | BACKUP, INT, "10"}},
    // Carrot speed limits / road speed tuning surface.
    {"SpeedFromPCM", {PERSISTENT | BACKUP, INT, "0"}},
    // Carrot traffic stop / lights tuning surface.
    {"TrafficStopDistanceAdjust", {PERSISTENT | BACKUP, INT, "-150"}},
    // Carrot lane change / blinker / lane-line tuning surface.
    {"LaneChangeDelay", {PERSISTENT | BACKUP, INT, "0"}},
    {"LaneChangeNeedTorque", {PERSISTENT | BACKUP, INT, "0"}},
    // --- zoompilot params --- //
    {"CurveSpeedProfile", {PERSISTENT | BACKUP, INT, "1"}},  // curve planners' lateral ceiling: 0 Gentle, 1 Normal, 2 Sporty (curve_speed_profile.py)
    {"ExperimentalModeSetSpeed", {PERSISTENT | BACKUP, BOOL, "1"}},
    // Mazda EPS flashing from the developer page (sunnypilot/system/eps_flash): the page's command, epsflashd's
    // status, a session running (pandad: ELM327 offroad; hardwared: no onroad), and the angle-mode lockout that
    // stays until the EPS application reports the expected image again
    {"EpsFlashCommand", {CLEAR_ON_MANAGER_START, JSON}},
    {"EpsFlashListen", {CLEAR_ON_MANAGER_START, BOOL, "0"}},  // the EPS page is open: pandad keeps CAN on with the ignition off
    {"EpsFlashLock", {PERSISTENT, BOOL, "0"}},
    {"EpsFlashPage", {CLEAR_ON_MANAGER_START, FLOAT}},  // time.monotonic() of the EPS page's last frame: holds the device offroad while fresh
    {"EpsFlashSession", {CLEAR_ON_MANAGER_START, BOOL, "0"}},
    {"EpsFlashStatus", {CLEAR_ON_MANAGER_START, JSON}},
    {"LaneCenterUI", {PERSISTENT | BACKUP, BOOL, "1"}},  // lane center assist's gauge on the 3X
    {"LaneChangeSmoothing", {PERSISTENT | BACKUP, INT, "0"}},

    {"LaneLineCheck", {PERSISTENT | BACKUP, INT, "0"}},
    {"OnnxBsdEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"OnnxBsdIntervalMs", {PERSISTENT | BACKUP, INT, "250"}},
    {"OnnxBsdSmoothingMs", {PERSISTENT | BACKUP, INT, "200"}},
    {"OnnxBsdThreshold", {PERSISTENT | BACKUP, INT, "94"}},
    {"UseAutoSteerDelay", {PERSISTENT | BACKUP, BOOL, "1"}},  // FLM: derive steer delay from CP instead of the manual knob
    {"UseLaneLineCurveSpeed", {PERSISTENT | BACKUP, INT, "0", std::nullopt, 2, SETTINGS_ADVANCED}},
    // Carrot steering / lateral tuning surface.
    {"AlwaysLateral", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"CustomSR", {PERSISTENT | BACKUP, INT, "0"}},
    {"LatMpcAccelCost", {PERSISTENT | BACKUP, INT, "100"}},
    {"LatMpcJerkCost", {PERSISTENT | BACKUP, INT, "1"}},
    {"LatMpcMotionCost", {PERSISTENT | BACKUP, INT, "7"}},
    {"LatMpcPathCost", {PERSISTENT | BACKUP, INT, "200"}},
    {"LatMpcSteeringRateCost", {PERSISTENT | BACKUP, INT, "7"}},
    {"LateralTorqueCustom", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"LateralTorqueFriction", {PERSISTENT | BACKUP, INT, "100"}},
    {"LateralTorqueKd", {PERSISTENT | BACKUP, INT, "0"}},
    {"LateralTorqueKf", {PERSISTENT | BACKUP, INT, "100"}},
    {"LateralTorqueKiV", {PERSISTENT | BACKUP, INT, "10"}},
    {"LateralTorqueKpV", {PERSISTENT | BACKUP, INT, "100"}},
    {"PathOffset", {PERSISTENT | BACKUP, INT, "0"}},
    {"CenterToFrontRatio", {PERSISTENT | BACKUP, INT, "0"}},  // CG ratio percent; 0 = vehicle default
    {"SteerActuatorDelay", {PERSISTENT | BACKUP, INT, "30"}},
    {"SteerDelay", {PERSISTENT | BACKUP, FLOAT, "0.0"}},  // FLM advanced lateral knobs
    {"SteerFriction", {PERSISTENT | BACKUP, FLOAT, "0.0"}},
    {"SteerKP", {PERSISTENT | BACKUP, FLOAT, "0.0"}},
    {"SteerLatAccel", {PERSISTENT | BACKUP, FLOAT, "0.0"}},
    {"SteerRatio", {PERSISTENT | BACKUP, FLOAT, "0.0"}},
    {"SteerRatioRate", {PERSISTENT | BACKUP, INT, "100", std::nullopt, 3, SETTINGS_ADVANCED}},
    // Safe Mode: force the driving-related knobs back to a conservative
    // baseline and remember what they were so it can be undone. The stock
    // value a knob returns to is not a separate key: getKeyStockValue falls
    // back to the registered default, and the steer knobs are removed rather
    // than written so every consumer sees its own stock fallback.
    {"SafeMode", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"SafeModeBackup", {PERSISTENT, JSON}},
    // Comfort relaxation of a sudden speed-limit drop while a stable lead is
    // followed. Default off: the veto list is the safety boundary.
    {"SlcLeadDropRelaxationEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    // Carrot vehicle / CAN / buttons tuning surface.
    {"AutoGasSyncSpeed", {PERSISTENT | BACKUP, INT, "0"}},
    {"CancelButtonMode", {PERSISTENT | BACKUP, INT, "0"}},
    {"LfaButtonMode", {PERSISTENT | BACKUP, INT, "0"}},
    // Carrot misc driving tuning surface.
    {"ApplyModelSpeed", {PERSISTENT | BACKUP, INT, "0"}},
    {"AutoEngage", {PERSISTENT | BACKUP, INT, "0"}},
    // Carrot tuning surface: parameters present in config.py but previously
    // unregistered in params_keys.h. Registering them lets UnifiedParams write
    // directly to the cross-process Params store instead of nav_params.json.
    {"CameraYawTrimDeg", {PERSISTENT | BACKUP, INT, "0"}},
    {"CarrotYouTubeLive", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"CarrotYouTubeQuality", {PERSISTENT | BACKUP, INT, "0"}},
    {"CarrotYouTubeTimestamp", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"CarrotVisionEnabled", {PERSISTENT | BACKUP, BOOL, "1"}},  // carrot-app-equivalent onroad WebRTC road viewing: carrot_webrtcd(5001) + road-only encoder, encodes only while a session is active (CarrotVisionActive). Default on to match carrot app behavior; LAN listener, switch off if unwanted.
    {"CarrotVisionActive", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},  // a viewer session is open
    {"ClusterHud", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ClusterHudBrightness", {PERSISTENT | BACKUP, INT, "0"}},
    {"ClusterHudCameraViewMode", {PERSISTENT | BACKUP, INT, "0"}},
    {"ClusterHudCoreMode", {PERSISTENT | BACKUP, INT, "0"}},
    {"ClusterHudDebug", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ClusterHudEncoder", {PERSISTENT | BACKUP, INT, "0"}},
    {"ClusterHudLiveFps", {PERSISTENT | BACKUP, INT, "1"}},
    {"ClusterHudMirror", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ClusterHudOrientation", {PERSISTENT | BACKUP, INT, "0"}},
    {"ClusterHudPanelLayout", {PERSISTENT | BACKUP, INT, "0"}},
    {"ClusterHudPriority", {PERSISTENT | BACKUP, INT, "10"}},
    {"ClusterHudRadarDisplay", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ClusterHudRadarInfo", {PERSISTENT | BACKUP, INT, "4"}},
    {"ClusterHudRadarSourceColor", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ClusterHudScreenMode", {PERSISTENT | BACKUP, INT, "0"}},
    {"ClusterHudTheme", {PERSISTENT | BACKUP, INT, "0"}},
    {"ClusterHudConnected", {CLEAR_ON_MANAGER_START, BOOL}},  // a USB cluster display is attached (carrot cluster autorun)
    {"UsbGpuPresent", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"UsbGpuHardwareSeen", {PERSISTENT, BOOL}},
    {"UsbGpuCompiled", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL}},
    {"UsbGpuLoading", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION | CLEAR_ON_IGNITION_ON, BOOL}},
    {"UsbGpuActive", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION | CLEAR_ON_IGNITION_ON, BOOL}},
    {"UsbGpuStartupFailed", {CLEAR_ON_MANAGER_START | CLEAR_ON_IGNITION_ON, BOOL}},
    {"EnableRadarTracks", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"EnableCornerRadar", {PERSISTENT, INT, "0"}},  // corner-radar object groups (Hyundai)
    {"RadarTrackFlip", {PERSISTENT, BOOL, "0"}},  // invert frontRadar yRel/yvRel once per drive
    {"EnableRadarTracksResult", {PERSISTENT | CLEAR_ON_MANAGER_START, INT}},
    {"EnableSpeedTF", {PERSISTENT | BACKUP, INT, "0"}},
    {"HotspotOnBoot", {PERSISTENT | BACKUP, BOOL, "0", std::nullopt, 1, SETTINGS_SIMPLE}},
    {"LatMpcInputOffset", {PERSISTENT | BACKUP, INT, "4"}},
    {"LatSmoothSec", {PERSISTENT | BACKUP, INT, "13"}},
    {"LateralTorqueAccelFactor", {PERSISTENT | BACKUP, INT, "2500"}},
    {"MapboxStyle", {PERSISTENT | BACKUP, INT, "0"}},
    {"MuteDoor", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"MuteSeatbelt", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"OnnxLaneIntervalMs", {PERSISTENT | BACKUP, INT, "400"}},
    // xiaoge vision master switch. xiaoge_data.start_vision_server() returns before
    // it ever imports v_asm_server when this is unset, so lane/BLIS/YOLO never run
    // and customReservedRawData0 is never published. It was read but never registered
    // here, so every write was rejected and the whole pipeline stayed dark
    // (2026-11-08: YoloObstacleEnabled=1 but 0 messages, xiaoge_data at 3.5 % CPU).
    {"CarrotXiaogeVisionEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"YoloObstacleEnabled", {PERSISTENT | BACKUP, INT, "0"}},  // xiaoge YOLOv8n obstacle head: resident only while on (device-verified before enabling)
    {"OnnxLaneThreshold", {PERSISTENT | BACKUP, INT, "25"}},
    {"RecordRoadCam", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ShareData", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ShowCameraWithCluster", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ShowCustomBrightness", {PERSISTENT | BACKUP, INT, "100"}},
    {"ShowDateTime", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"ShowDebugUI", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"ShowDeviceState", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"ShowLaneInfo", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"ShowModelView", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ShowPathColor", {PERSISTENT | BACKUP, INT, "12"}},
    {"ShowPathColorCruiseOff", {PERSISTENT | BACKUP, INT, "1"}},
    {"ShowPathColorLane", {PERSISTENT | BACKUP, INT, "3"}},
    {"ShowPathEnd", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"ShowPathMode", {PERSISTENT | BACKUP, INT, "9"}},
    {"ShowPathModeLane", {PERSISTENT | BACKUP, INT, "11"}},
    {"ShowPlotMode", {PERSISTENT | BACKUP, BOOL, "0"}},
    // A 0-3 level, not a switch: 0 = off, 1 = speed only, 2 = speed + distance, 3 = every
    // measured point. Declared BOOL until now, which made the level >1 writes in ui_state
    // and the settings page fail the store's type check; every reader already used get_int.
    {"ShowRadarInfo", {PERSISTENT | BACKUP, INT, "0", std::nullopt, 1, SETTINGS_SIMPLE}},
    {"ShowRouteInfo", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"ShowTpms", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"SoftwareMenu", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"SoundLanguageSetting", {PERSISTENT | BACKUP, STRING, "auto"}},
    {"UseWideCamera", {PERSISTENT | BACKUP, BOOL, "1"}},

    {"LeadForecast", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"LeadForecastRadar", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"LiveTorqueCarParams", {PERSISTENT, BYTES}},  // the CarParams LiveTorqueParameters was written under (torqued keys its restore on it)
    {"MazdaEpsAngleMode", {PERSISTENT | BACKUP, BOOL, "1"}},  // angle EPS: steer by angle (1) or by torque as on stock (0), read at car start
    // How longitudinal takes a Mazda, read at car start (opendbc sunnypilot/car/mazda/long_mode.py)
    {"MazdaAlphaLong", {PERSISTENT | BACKUP, INT}},  // a radar race platform held on the alpha long interface: 1 set up so before 1.0 (no longer written), 2 the race failed here
    {"MazdaRaceTrial", {PERSISTENT, JSON}},  // the car's first drives under the radar race: distance and races lost (race_trial.py)
    {"MazdaRadarMode", {PERSISTENT | BACKUP, INT, "0"}},  // alpha long: silence the radar over UDS (0) or race it (1)
    {"MazdaAngleEpsOff", {CLEAR_ON_IGNITION_ON, BOOL}},  // the angle EPS V6 is done steering until the car is switched off (angle_eps_off.py)
    {"MazdaStockCruise", {PERSISTENT | BACKUP, BOOL, "0"}},  // a radar race platform: the car's own MRCC instead of openpilot longitudinal
    // Mazda's parked radar race test from the developer page (sunnypilot/system/race_probe): the page's command and
    // heartbeat, raceprobed's status, a run in progress (pandad: Mazda's probe mode offroad; hardwared: no onroad),
    // and the last result
    {"RaceRead", {PERSISTENT, JSON}},  // where this car's PCM reads the radar's frame, as the panda measured it (race_read.py)
    {"RaceReadSeed", {CLEAR_ON_MANAGER_START, INT}},  // the same for pandad to hand the panda with the safety mode
    {"RaceProbeCommand", {CLEAR_ON_MANAGER_START, JSON}},
    {"RaceProbePage", {CLEAR_ON_MANAGER_START, FLOAT}},  // time.monotonic() of the page's last frame: holds the device offroad while fresh
    {"RaceProbeResult", {PERSISTENT, JSON}},
    {"RaceProbeSession", {CLEAR_ON_MANAGER_START, BOOL, "0"}},
    {"RaceProbeStatus", {CLEAR_ON_MANAGER_START, JSON}},
    {"TorqueControlTuneBig", {PERSISTENT | BACKUP, FLOAT, "1.0"}},  // big-model tune

    // Accelerators: what runs the large model. See sunnypilot/jetlink_adapter/.
    // Fork keeps ChestnutSeen: hardwared_ext latches it and models/manager.py reads it when a chestnut is fitted.
    {"ChestnutSeen", {PERSISTENT, BOOL}},
    {"Offroad_ChestnutModelDownloading", {CLEAR_ON_MANAGER_START, JSON}},
    {"Offroad_ChestnutModelMissing", {CLEAR_ON_MANAGER_START, JSON}},
    // jetlink backend. JetlinkSpec carries whether the engine is built, which must
    // survive a reboot, or every ignition cycle would rebuild a multi-minute engine.
    {"JetlinkLink", {PERSISTENT | BACKUP, INT, "0"}},
    {"JetlinkSpec", {PERSISTENT, JSON}},
    // an iPhone on a direct cable charges from the comma; off by default, some
    // lose the link once the comma powers them
    // the comma's own download of the big-model pick, for the models panel, and
    // the user's say that this download may use cellular (cleared when it ends)
    {"JetlinkFetch", {CLEAR_ON_MANAGER_START, JSON}},
    {"VehicleInfoActive", {CLEAR_ON_MANAGER_START, BOOL}},  // set while the vehicle page is on screen
    {"VehicleTireOrder", {PERSISTENT | BACKUP, JSON}},  // which reading each corner of the vehicle page shows, by car: set there after a tire rotation

    // one-time markers
    {"ExperimentalAssistsDefaultOn", {PERSISTENT | BACKUP, BOOL}},  // Speed/Lead Follow Assist turned on once when they became default (params_migration_zp.py)

    // ---------------------------------------------------------------------
    // macan-long fork additions (must survive every upstream merge).
    // Restored 2026-10-23: the round-23 reorder onto upstream 9e002fb2 replaced
    // this file with upstream's, so none of these keys were registered any more.
    // An unregistered key makes Params.get_bool/get raise UnknownKeyName, which
    // the fork's readers swallow into "feature off" (slope comp / radar fusion /
    // SnG) - i.e. the car silently drives without its Macan tuning - and crashes
    // the readers that have no guard (UI panels, mads helpers).
    // NOTE: the Macan accel-shaping knobs (JerkLimit / AccelDeadzone / CornerLimit /
    // CruiseCoast / AccelLimit) were removed - that domain is owned by upstream
    // "Acceleration Profile" (AccelPersonality[Enabled]) + AccelController.
    // UsbGpu* / ModelManager_*_USBGPU are deliberately NOT restored: upstream
    // renamed them to Chestnut*, which this file already registers.
    // ---------------------------------------------------------------------
    {"CarrotCurveSpeedEnabled", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"CarrotHudInfoEnabled", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"ATCMaxSpeedKph", {PERSISTENT | BACKUP, FLOAT, "35.0"}},               // auto-turn-control speed floor cap
    {"CarrotSectionSpeedEnabled", {PERSISTENT | BACKUP, BOOL, "1"}},        // section/avg-SDI speed enforcement
    {"CarrotRoadWidthTurnEnabled", {PERSISTENT | BACKUP, BOOL, "1"}},       // use nTBTNextRoadWidth for fork turn logic
    {"CarrotTimeSyncEnabled", {PERSISTENT | BACKUP, BOOL, "0"}},            // sync device clock to carrot epochTime
    {"ExtBlinkerCtrlTest", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"BlinkerMode", {PERSISTENT | BACKUP, INT, "1"}},
    {"LaneStabTime", {PERSISTENT | BACKUP, INT, "50"}},
    {"ContinuousLaneChangeCnt", {PERSISTENT | BACKUP, INT, "4"}},
    {"ContinuousLaneChangeInterval", {PERSISTENT | BACKUP, INT, "2"}},
    {"AutoTurnLeft", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"AutoEnTurnNewLaneTimeH", {PERSISTENT | BACKUP, INT, "0"}},
    {"AutoEnTurnNewLaneTime", {PERSISTENT | BACKUP, INT, "0"}},
    {"DynamicTFollow", {PERSISTENT | BACKUP, FLOAT, "0"}},
    {"CarrotCruiseAtcDecel", {PERSISTENT | BACKUP, INT, "-1"}},
    {"CarrotCruiseDecel", {PERSISTENT | BACKUP, INT, "-1"}},
    {"CustomSteerDeltaDown", {PERSISTENT | BACKUP, INT, "0"}},
    {"CustomSteerDeltaDownLC", {PERSISTENT | BACKUP, INT, "0"}},
    {"CustomSteerDeltaUp", {PERSISTENT | BACKUP, INT, "0"}},
    {"CustomSteerDeltaUpLC", {PERSISTENT | BACKUP, INT, "0"}},
    {"CustomSteerMax", {PERSISTENT | BACKUP, INT, "0"}},
    {"VEgoStopping", {PERSISTENT | BACKUP, INT, "50"}},
    {"AChangeCostStarting", {PERSISTENT | BACKUP, INT, "10"}},
    {"CanfdDebug", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"CruiseButtonTest1", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"CruiseButtonTest2", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"CruiseButtonTest3", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"DisableMinSteerSpeed", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"HDPuse", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"HardwareC3xLite", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"IsLdwsCar", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"MaxAngleFrames", {PERSISTENT | BACKUP, INT, "89"}},
    {"MaxTimeOffroadMin", {PERSISTENT | BACKUP, INT, "60"}},
    {"UseKonikServer", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"DpEpsAssistComp", {PERSISTENT | BACKUP, BOOL, "1"}},  // EPS 助力曲线补偿（IQ.Pilot 原理移植，默认开）
    {"DpEpsAssistCompScale", {PERSISTENT | BACKUP, FLOAT, "1.1"}},  // EPS 补偿幅度缩放（1.0=MQB 全量，0.5=半量，路试微调）
    // Carrot web writes this through /api/param_set; an unregistered key makes
    // that write raise UnknownKeyName, so the car-selection page failed.
    // ScreenRecord was registered here too until 2026-11-11 when upstream took
    // ownership of it (session-scoped, cleared on manager start / offroad, per
    // CarrotPilot's contract). Keeping our PERSISTENT copy would have made a
    // duplicate key in this initializer list, where which entry wins is
    // unspecified - so it now lives only in upstream's block.
    {"CarSelected3", {PERSISTENT | BACKUP, STRING}},
    {"MacanStartStop", {PERSISTENT | BACKUP, BOOL, "0"}},  // Macan 起步跟停（视觉决定起步，OP 代发 RESUME）
    {"MacanStartStopDistance", {PERSISTENT | BACKUP, INT, "6"}},  // Macan 起步安全距离（米；3~10，默认6，前保险杠到前车；需雷达ab或视觉>阈值才自动起步，防误起步。2026-10-07 取消 0=Off 语义）
    {"MacanSlopeComp", {PERSISTENT | BACKUP, BOOL, "0"}},          // Macan 坡度补偿开关（下坡刹一脚/上坡加力矩）
    {"MacanSlopeCompUnlimited", {PERSISTENT | BACKUP, BOOL, "0"}}, // 坡度补偿-放开原厂力矩限制（选项2）
    {"MacanRadarFusion", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"MacanVerzBridge", {PERSISTENT | BACKUP, BOOL, "0"}},          // Macan verz桥主闸（开=1.25%百分比渐进缓冲缓急刹/治喘息；关=verz直通一帧到位。深刹<=-1.5与原厂刹车请求无论开关直通保安全）
    {"MacanStartupGapSync", {PERSISTENT | BACKUP, BOOL, "0"}},       // Macan 开机距离档同步（停车+待机时代发 DIST 键，让原厂 ACC 内部档位与记忆对齐）
    {"MacanFusionMode", {PERSISTENT | BACKUP, BOOL, "1"}},            // Macan 融合控制模式（1=原厂ACC与OP纵向融合控制(当前,恒开)；0=纯OP纵向(后续开发,暂不可设)）       // Macan 开机距离档同步（停车+待机时代发 DIST 键，让原厂 ACC 内部档位与记忆对齐）

    // ---- fork-only keys kept out of the block above (registered here so Params never
    // raises UnknownKeyName). DEC keys: upstream retired DEC from the planner, but the fork
    // still reads them; NNFFModelName: read by carrot_param_cache; WebPushVapid: carrot web.
    {"DynamicExperimentalControl", {PERSISTENT | BACKUP, BOOL, "0"}},
    {"DynamicExperimentalTriggerCurve", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"DynamicExperimentalTriggerLead", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"DynamicExperimentalTriggerSignal", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"DynamicExperimentalTriggerStopLight", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"DynamicExperimentalTriggerLowSpeed", {PERSISTENT | BACKUP, BOOL, "1"}},
    {"NNFFModelName", {PERSISTENT | BACKUP, STRING}},  // StarPilot NNFF model name shown in the UI border; was read by carrot_param_cache without being registered, which raises UnknownKeyName on device
    {"WebPushVapid", {PERSISTENT | BACKUP, JSON}},
    {"LaneCenterAssistDefaultOn", {PERSISTENT | BACKUP, BOOL}},  // Lane Center Assist turned on once when it became default (params_migration_zp.py)
    {"MazdaLongDefaultOn", {PERSISTENT | BACKUP, BOOL}},  // every install moved once to openpilot longitudinal on the radar race platforms (params_migration_zp.py)
    {"SmallModelSwitchedTo", {PERSISTENT | BACKUP, STRING}},  // built-in small model every install was last moved to (params_migration_zp.py)

    // sunnyconf (WiFi config daemon — vendored at sunnyconf/, pairs with the sunnyconf Android app)
    {"SunnyconfPairingCode", {PERSISTENT | DONT_LOG, STRING}},
};
