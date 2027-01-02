#!/usr/bin/env python3
import os
import time
import threading

import openpilot.cereal.messaging as messaging

from openpilot.cereal import log, custom
from opendbc.car.structs import car
from openpilot.cereal.visionipc import VisionStreamType
from msgq.visionipc import VisionIpcClient


from openpilot.common.impact_dashcam import ImpactDashcam
from openpilot.common.dm import is_dm_disabled
from openpilot.common.params import Params
from openpilot.common.realtime import config_realtime_process, Priority, Ratekeeper, DT_CTRL
from openpilot.common.swaglog import cloudlog
from openpilot.common.gps import get_gps_location_service

from openpilot.selfdrive.car.car_events import CarEvents
from openpilot.selfdrive.locationd.helpers import PoseCalibrator, Pose
from openpilot.selfdrive.selfdrived.events import Events, ET
from openpilot.selfdrive.selfdrived.modeld_lag import ModeldLagMonitor
from openpilot.selfdrive.selfdrived.helpers import ExcessiveActuationCheck
from openpilot.selfdrive.selfdrived.impact_detector import ImpactDetector
from openpilot.selfdrive.selfdrived.camera_config import get_camera_packets
from openpilot.selfdrive.selfdrived.indicator_layer import IndicatorLayer
from openpilot.selfdrive.selfdrived.state import StateMachine
from openpilot.selfdrive.selfdrived.alertmanager import AlertManager, set_offroad_alert
from openpilot.sunnypilot.selfdrive.selfdrived.events_base import EmptyAlert
from openpilot.sunnypilot.common.safety_guards import CommIssueGrace
from openpilot.sunnypilot.common.mode_state_runtime import experimental_mode_requested

from openpilot.common.version import get_build_metadata
from openpilot.common.hardware import HARDWARE

from openpilot.sunnypilot.mads.mads import ModularAssistiveDrivingSystem
from openpilot.sunnypilot import get_sanitize_int_param
from openpilot.sunnypilot.common.param_read import read_bool
from openpilot.sunnypilot.selfdrive.car.car_specific import CarSpecificEventsSP
from openpilot.sunnypilot.selfdrive.car.intelligent_cruise_button_management.controller import IntelligentCruiseButtonManagement
from openpilot.sunnypilot.selfdrive.selfdrived.button_state_tracker import ButtonStateTracker
from openpilot.sunnypilot.selfdrive.selfdrived.blindspot_alert import blindspot_alert
from openpilot.sunnypilot.selfdrive.selfdrived.events import EventsSP
from openpilot.sunnypilot.selfdrive.selfdrived.events_zp import EngagementEvents
from openpilot.sunnypilot.selfdrive.selfdrived.model_events import ModelEventsSP
from openpilot.sunnypilot.selfdrive.controls.lib.radar_only_warning import RadarOnlyWarning
from openpilot.sunnypilot.carrot.radar_motion.cutin_alert import (
  CutinAlertCandidate,
  CutinAlertTracker,
  promoted_cutin_candidates,
)
from openpilot.sunnypilot.carrot.carrot_navi_coordination import (
  CarrotNaviLaneCoordinator,
  NavAdvisoryLatch,
  normalize_atc_direction,
)
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_resolver import SpeedLimitChangedAlertTracker
from openpilot.sunnypilot.selfdrive.selfdrived.conditional_experimental_mode import ConditionalExperimentalMode
from openpilot.sunnypilot.selfdrive.selfdrived.selfdrived_zp import SelfdrivedZP, lateral_only_experimental_available

REPLAY = "REPLAY" in os.environ
SIMULATION = "SIMULATION" in os.environ or os.getenv("LITE") is not None
TESTING_CLOSET = "TESTING_CLOSET" in os.environ

# deviceMotion.inputsOK must read false this long before locationdTemporaryError
# fires; rides out the same brief stall (locationd already debounces upstream).
# The modeld frame-drop tiering (thresholds + hold times) lives in modeld_lag.py.
LOCATIOND_ERROR_HOLD_S = 1.0

LONGITUDINAL_PERSONALITY_MAP = {v: k for k, v in log.LongitudinalPersonality.schema.enumerants.items()}

ThermalStatus = log.DeviceState.ThermalStatus
State = log.SelfdriveState.OpenpilotState
PandaType = log.PandaState.PandaType
LaneChangeState = log.LaneChangeState
LaneChangeDirection = log.LaneChangeDirection
EventName = log.OnroadEvent.EventName
ButtonType = car.CarState.ButtonEvent.Type
SafetyModel = car.CarParams.SafetyModel
AlertLevel = log.DriverMonitoringState.AlertLevel
MonitoringPolicy = log.DriverMonitoringState.MonitoringPolicy
TurnDirection = custom.ModelDataV2SP.TurnDirection

IGNORED_SAFETY_MODES = (SafetyModel.silent, SafetyModel.noOutput)

# Observational feeds whose timing/validity must never gate commIssue.
# Controls-path liveness is enforced by pandaStates, carState and carControl.
OBSERVATIONAL_COMM_IGNORE = ('driverMonitoringState', 'managerState', 'peripheralState', 'liveLocationKalman')


class SelfdriveD:
  def __init__(self, CP=None, CP_SP=None):
    self.params = Params()

    # Impact dashcam (cp parity): IMU-impact detected here, UI handshake runs
    # through /dev/shm/params so a committed countdown disables openpilot and
    # reboots the device. The UI prompt renders and can cancel the countdown.
    self.impact_dashcam = ImpactDashcam(self.params, Params("/dev/shm/params"))
    self.impact_detector = ImpactDetector()

    # Ensure the current branch is cached, otherwise the first cycle lags
    get_build_metadata()

    if CP is None:
      cloudlog.info("selfdrived is waiting for CarParams")
      self.CP = messaging.log_from_bytes(self.params.get("CarParams", block=True), car.CarParams)
      cloudlog.info("selfdrived got CarParams")
    else:
      self.CP = CP

    if CP_SP is None:
      cloudlog.info("selfdrived is waiting for CarParamsSP")
      self.CP_SP = messaging.log_from_bytes(self.params.get("CarParamsSP", block=True), custom.CarParamsSP)
      cloudlog.info("selfdrived got CarParamsSP")
    else:
      self.CP_SP = CP_SP

    self.car_events = CarEvents(self.CP)

    self.pose_calibrator = PoseCalibrator()
    self.calibrated_pose: Pose | None = None
    self.excessive_actuation_check = ExcessiveActuationCheck()
    self.excessive_actuation = self.params.get("Offroad_ExcessiveActuation") is not None
    self.big_model_loading = False
    self.big_model_active = False
    self.big_model_failed = False
    self.big_model_running = False
    self.big_model_ready_t = 0.

    # Setup sockets
    self.pm = messaging.PubMaster(['selfdriveState', 'onroadEvents'] + ['selfdriveStateSP', 'onroadEventsSP'])

    self.gps_location_service = get_gps_location_service(self.params)
    self.gps_packets = [self.gps_location_service]
    self.sensor_packets = ["accelerometer", "gyroscope"]
    self.use_wide_camera = bool(self.params.get("UseWideCamera", return_default=True))
    self.camera_packets = get_camera_packets(self.use_wide_camera)

    # TODO: de-couple selfdrived with card/conflate on carState without introducing controls mismatches
    self.car_state_sock = messaging.sub_sock('carState', timeout=20)

    # carrotManSP is an observational-only input here (indicator layer's ATC
    # mirror); controlsd/ui already treat it as optional. A transient msgq
    # scheduling blip otherwise makes all_checks() fail on a live 10 Hz feed and
    # raises the spurious "进程间通信问题: carrotManSP" comm issue mid-drive.
    # driverMonitoringState is read-only here (DM lockout/alert fields); its
    # valid flag mirrors dmonitoringd's own sm.all_checks() over its 6 core inputs,
    # so a momentary cabin-camera or radar hiccup downstream publishes an
    # invalid DM state and selfdrived raised "进程间通信问题" (SOFT_DISABLE)
    # for it 334 times in one 14-minute drive on the C4. Upstream does not
    # subscribe to driverMonitoringState in selfdrived at all; ignoring its
    # health checks keeps the field reads working without gating commIssue
    # on a feed that is not on the controls critical path.
    # managerState is supervisory only and must never gate commIssue. On the
    # 2026-11-25 C4 commute a sunnylink webrtc stream session wedged the shared
    # qcom_vidc encoder node (selfdrive recording + webcast both poll the same
    # /dev/v4l/by-path/platform-aa00000.qcom_vidc-video-index1); the stuck
    # stream_encoderd ignored SIGINT for 5 s and lingered ~2 s in kernel D-state
    # after SIGKILL, which froze managerd's main loop for 7.6 s. managerState
    # was the only non-ignored feed, so selfdrived raised commIssue
    # SOFT_DISABLE ("立即接管控制") for 19 s mid-drive. Staleness of a
    # supervisory feed must not disengage the driver: a real manager death
    # still surfaces via the control-path feeds dying, and dead processes are
    # still caught via processNotRunning below (message content, not aliveness)
    # - though that net is normally unreachable, since manager reaps and
    # restarts a dead process before its managerState pass publishes, so the
    # published frame already reflects the restarted process.
    # peripheralState is pandad's 2Hz power/fan telemetry (voltage, current,
    # fanSpeedRpm), not a controls-path input. On a C3 with dual pandas or a
    # marginal 11-12V supply, one dropped USB health control transfer or an
    # aux-panda reconnect stalls this 2Hz stream for >0.5s and selfdrived raised
    # "进程间通信问题 peripheralState" (SOFT_DISABLE) with no CAN/control fault.
    # A real panda outage is still caught by the 10Hz pandaStates feed,
    # carState.canValid/canTimeout, and processNotRunning; voltage and fan
    # readings below keep working since ignore only affects all_checks().
    ignore = self.sensor_packets + self.gps_packets + ['alertDebug', 'lateralManeuverPlan', 'liveTracks'] \
             + ['modelDataV2SP', 'longitudinalPlanSP', 'carStateSP', 'carrotManSP', 'carrotNaviSP'] \
             + list(OBSERVATIONAL_COMM_IGNORE)
    # liveLocationKalman serves the impact-dashcam advisory only; it must not
    # gate controls readiness. Its msg.valid derives from locationd's *entire*
    # input set (cameraOdometry, GPS sanity, IMU, carState via allValid()) plus
    # filter init, so a GPS glitch or cameraOdometry blip on any car used to
    # raise commIssue ~10 s later with no controls-path fault at all. The
    # dashcam path re-checks the raw self.sm.valid flag plus in-message
    # inputsOK/sensorsOK and a 0.2 s freshness window, which survives ignoring.
    disable_dm = is_dm_disabled(self.params)
    if SIMULATION or disable_dm:
      ignore += ['cabinCameraState']
    if disable_dm:
      # driverStateV2 is NOT in the SubMaster list above (dmonitoringmodeld's
      # output is consumed by dmonitoringd only), so ignoring it here would be
      # a dead entry. DM-stack outages never gate commIssue: driverMonitoringState
      # is ignore_valid below and dmonitoringd stops publishing it when the
      # model feed stalls (dmonitoringd.py `if not sm.updated['driverStateV2']:
      # continue`). A real dmonitoringd/modeld death does not disengage either:
      # the manager reaps and restarts it within one loop, before managerState
      # is published, so processNotRunning is unreachable in the common
      # timeline - the DM stack self-heals with no dedicated alert. Accepted
      # posture: DM is not on the controls critical path.
      ignore += ['driverMonitoringState']
    # A cabin camera recorded MISSING in the layout cache (spectra.cc probed it,
    # every driver failed, hardware absent) can never deliver cabinCameraState.
    # Demote it to ignore -- same posture as disable_dm -- so its outage does
    # not raise commIssue on every drive. This is an automated degradation: no
    # DM frames exist to monitor, and the rest of the driving stack is
    # unaffected.
    self.cabin_camera_missing = 'cam2:MISSING' in (self.params.get("CameraSensorLayout") or '')
    if self.cabin_camera_missing and not disable_dm:
      ignore += ['cabinCameraState']
    if REPLAY:
      # no vipc in replay will make them ignored anyways
      ignore += ['narrowRoadCameraState', 'wideRoadCameraState']
    # Tap-coupled slow-parameter feeds: lagd/torqued/calibrationd publish on
    # every 5th deviceMotion/cameraOdometry frame (frame % 5) and paramsd on
    # every deviceMotion frame, so one upstream sensord/camerad hiccup coupled
    # into all four frequency windows at once (<16 Hz trips the 0.8x bound) and
    # raised a spurious "进程间通信问题" with zero controls-path fault (the same
    # mechanism as the radarcan/radard runqueue-starvation windows). These are
    # slow-varying parameters with no rate-safety dependency in their consumers,
    # so only the frequency gate is waived: alive (2.5 s at 4 Hz, 0.5 s at 20 Hz)
    # and valid (1 s CommIssueGrace) stay armed, so a real publisher death or a
    # persistently-invalid feed still raises commIssue on the immediate path.
    ignore_freq_only = ['lateralDelay', 'lateralTorqueParameters', 'extrinsicsCalibration', 'vehicleParameters']
    self.sm = messaging.SubMaster(['deviceState', 'pandaStates', 'peripheralState', 'modelV2', 'extrinsicsCalibration',
                                   'carOutput', 'driverMonitoringState', 'longitudinalPlan', 'deviceMotion', 'lateralDelay',
                                   'liveLocationKalman',
                                   'managerState', 'vehicleParameters', 'radarState', 'lateralTorqueParameters',
                                   'controlsState', 'carControl', 'driverAssistance', 'alertDebug', 'userBookmark',
                                   'lateralManeuverPlan', 'modelDataV2SP', 'longitudinalPlanSP', 'carStateSP',
                                   # 灯效观测层（selfdrived/indicator_layer.py）的输入：模型帧 + 导航帽。
                                   # No 'carState' here: CS comes from car_state_sock above (upstream
                                   # parity — conflate/health gating on carState.valid is exactly the
                                   # coupling the upstream TODO avoids), and CS.canValid must never
                                   # reach the commIssue gate through SubMaster health checks.
                                   'carrotManSP',
                                   # carrot navigation lane fusion: exit-convergence advisory source.
                                   'carrotNaviSP',
                                   # ManualTurnIndicator 的实测横摆角速度源（cp modeld 同源 angularVelocityDevice.z）。
                                   'liveTracks'] + \
                                   self.camera_packets + self.sensor_packets + self.gps_packets,
                                  ignore_alive=ignore, ignore_avg_freq=ignore + ignore_freq_only,
                                  ignore_valid=ignore, frequency=int(1/DT_CTRL))

    # read params
    self.is_metric = self.params.get_bool("IsMetric")
    self.is_ldw_enabled = self.params.get_bool("IsLdwEnabled")
    self.disengage_on_accelerator = self.params.get_bool("DisengageOnAccelerator")
    self.chestnut_loading = self.params.get_bool("ChestnutLoading")
    self.chestnut_active = self.params.get("ChestnutActive")
    openpilot_enabled = self.params.get_bool("OpenpilotEnabledToggle")

    car_recognized = self.CP.brand != 'mock'

    # cleanup old params
    if not self.CP.alphaLongitudinalAvailable:
      self.params.remove("AlphaLongitudinalEnabled")
    # NOTE: the "wipe ExperimentalMode when longitudinal is unavailable" cleanup that used
    # to live here is gone upstream (ConditionalExperimentalMode owns the mode now), so the
    # alpha-longitudinal wipe this branch guarded against cannot happen at all.

    self.CS_prev = car.CarState.new_message()

    # 转向灯观测层（cp 四件套移植）：SelfdriveState 新字段的填充源，默认全关时零旁路输出。
    self.indicator_layer = IndicatorLayer(self.params, tesla_brand=self.CP.brand == 'tesla')
    self.AM = AlertManager()
    self.events = Events()

    # Carrot radar-only advisory (default off, alert only).
    self.radar_only_warning = RadarOnlyWarning()
    self.radar_only_warning_enabled = self.params.get_bool("CarrotRadarOnlyWarningEnabled")

    # Blind-spot audible advisory (StarPilot port, default off). A tuple so
    # update_alerts reads it defensively even before params_thread's first pass.
    self.blindspot_alert_settings = (self.params.get_bool("LoudBlindspotAlert"),
                                     self.params.get_bool("LoudBlindspotAlertWhenDisengaged"),
                                     self.params.get_bool("LoudBlindspotAlertMuteAtStandstill"))
    # carState socket message stamp (ns) — the advisory's freshness source, set in data_sample.
    self.car_state_log_ns = 0

    # Carrot cut-in audio alert (default off, chime only; cp selfdrived parity).
    self.cutin_audio_tracker = CutinAlertTracker()
    self.cutin_alert_enabled = self.params.get_bool("CarrotCutinAlertEnabled")

    self.initialized = False
    self.enabled = False
    self.active = False
    self.nnff_alerted = False
    self.mismatch_counter = 0
    self.cruise_mismatch_counter = 0
    self.last_steering_pressed_frame = 0
    self.distance_traveled = 0
    # consecutive frames the model's filtered drop rate has been over the
    # lagging thresholds; a brief scheduler/IO hiccup pushes the low-pass past
    # its floor for a moment, which must not flash the no-entry the way a
    # sustained slow model does
    self.modeld_lag_monitor = ModeldLagMonitor()
    self.locationd_error_counter = 0
    self.last_functional_fan_frame = 0
    self.events_prev = []
    self.logged_comm_issue = None
    # Data that is present but stale gets a short grace period before it is
    # called a communication issue. A publisher that is dead or slow is
    # reported immediately.
    self.comm_issue_grace = CommIssueGrace()
    self.not_running_prev = None
    # Not read on the update path any more (ConditionalExperimentalMode / SelfdrivedZP own
    # it), but kept as a defined attribute so any external reader before the first
    # params_thread tick sees False instead of AttributeError.
    self.experimental_mode = False
    # 车距档位自跟踪（与 carstate.stock_zeitluecke 同源：值1=拉近-1/值2=拉远+1，默认3格）
    self._zeitluecke = 3
    # 原厂档位真值缓存：carstate 写成 /data/params/d/MacanStockGap（Params key 表是编译进
    # C++ 扩展的，设备上没法加 key）。每 10 帧读一次，够快也够便宜。
    self._stock_gap_cached = None
    self._stock_gap_frame = -10
    # Macan(MLB) only: 车距档 ↔ LongitudinalPersonality 双向同步。其他车保持上游
    # "按车距键循环递减" 的语义，避免我们的 Macan 行为改写别人的车。
    self.macan_personality_sync = (getattr(self.CP, "carFingerprint", None) == "PORSCHE_MACAN_MK1")
    # _personality_param mirrors the params copy; params_thread only overwrites
    # self.personality when the on-disk param differs from this cache. Every fork
    # write to self.personality must update both, or the Macan gap-sync value is
    # rolled back within 100 ms.
    self.personality = self._personality_param = get_sanitize_int_param(
      "LongitudinalPersonality",
      min(log.LongitudinalPersonality.schema.enumerants.values()),
      max(log.LongitudinalPersonality.schema.enumerants.values()),
      self.params
    )
    # 车距档与 personality 双向同步（MacanStartupGapSync 决定方向）：
    # 开（OP主导）：记忆风格 → 车距档（4格→从容/3格→标准/1格→激进），保持首次
    #   按键渐进，并代发 DIST 脉冲让原厂 ACC 内部档位对齐（StopAndGo/StartupGapSync）。
    # 关（车辆主导）：跟随原厂点火默认 3 格 → OP 风格重置为标准并写回 param——
    #   否则 params_thread 每 100ms 把旧记忆拉回，车辆主导被覆盖。
    _gap_sync = False
    try:
      _gap_sync = self.params.get_bool("MacanStartupGapSync")
    except Exception:
      pass
    if self.macan_personality_sync:
      if _gap_sync:
        self._zeitluecke = {2: 4, 1: 3, 0: 1}.get(self.personality, 3)
      else:
        self._zeitluecke = 3
        if self.personality != 1:
          self.personality = self._personality_param = 1
          self.params.put("LongitudinalPersonality", 1)

    self.recalibrating_seen = False
    self.startup_cruise_checked = False
    self.dm_lockout_set = False
    self.dm_uncertain_alerted = False
    self.state_machine = StateMachine()
    self.rk = Ratekeeper(100, print_delay_threshold=None)

    self.ignored_processes = {'mapd', *ModelEventsSP.OPTIONAL_PROCESSES}
    # some comma three with NVMe experience NVMe dropouts mid-drive that
    # cause loggerd to crash on write, so ignore it only on that platform
    nvme_expected = os.path.exists('/dev/nvme0n1') or (not os.path.isfile("/persist/comma/living-in-the-moment"))
    if HARDWARE.get_device_type() == 'tici' and nvme_expected:
      self.ignored_processes.add('loggerd')
    self.model_events = ModelEventsSP()

    # Determine startup event
    self.startup_event = EventName.startup
    if HARDWARE.get_device_type() == 'mici':
      self.startup_event = None
    if not car_recognized:
      self.startup_event = EventName.startupNoCar
    elif car_recognized and self.CP.passive:
      self.startup_event = EventName.startupNoControl
    elif self.CP.secOcRequired and not self.CP.secOcKeyAvailable:
      self.startup_event = EventName.startupNoSecOcKey

    set_offroad_alert("Offroad_CarUnrecognized", not car_recognized)
    if not car_recognized and openpilot_enabled:
      self.events.add(EventName.carUnrecognized, static=True)
    elif self.CP.passive:
      self.events.add(EventName.dashcamMode, static=True)

    self.events_sp = EventsSP()
    # tc-v61 P1/P2 navigation advisories: rising-edge latches (exit-convergence,
    # consecutive turns, arrival, HD downgrade). All inert unless the
    # CarrotNavLaneCoordination param gate below is on. Re-arming is
    # level-driven inside NavAdvisoryLatch — NOT keyed on carrotNaviSP.generation,
    # which is the receiver's per-update state tick (~3 Hz on device) and used
    # to re-fire navArrivalSoon continuously while sitting at the destination.
    self._nav_latches = NavAdvisoryLatch()
    # carrot navigation exit-convergence advisory: same latch object, one-shot
    # per approach; re-announces after the direction clears / leaves the window.
    self.nav_lane_coordination_enabled = False
    self.engagement_events = EngagementEvents(self.events, self.events_sp)
    self.events_sp_prev = []

    self.mads = ModularAssistiveDrivingSystem(self)
    self.icbm = IntelligentCruiseButtonManagement(self.CP, self.CP_SP)

    self.car_events_sp = CarSpecificEventsSP(self.CP, self.CP_SP)

    self.button_state_tracker = ButtonStateTracker()
    self.selfdrived_zp = SelfdrivedZP(self.CP, self.params)
    self.conditional_experimental = ConditionalExperimentalMode(self.CP, self.params)

    # Speed limit change announcement (default off): selfdrived owns the detection because the
    # resolver's speedLimitLast is what moved, but the resolver has no events wire of its own
    # and the SLA session machine is split between the planner (pcm) and card's arbiter
    # (stock ACC). Reading the published speedLimitLast here covers every car the same way.
    self._speed_limit_change_tracker = SpeedLimitChangedAlertTracker()
    self.speed_limit_changed_alert_enabled = read_bool(self.params, "SpeedLimitChangedAlert")

  def update_events(self, CS):
    """Compute onroadEvents from carState"""

    self.events.clear()
    self.events_sp.clear()

    if self.sm['controlsState'].lateralControlState.which() == 'debugState':
      self.events.add(EventName.joystickDebug)
      self.startup_event = None

    loading = self.chestnut_loading
    if self.big_model_loading and not loading:
      self.big_model_ready_t = time.monotonic()
    self.big_model_loading = loading
    if self.big_model_loading:
      self.events.add(EventName.bigModelLoading)

    big_active = self.chestnut_active
    chestnut_present = self.sm['deviceState'].chestnutPresent
    model_unavailable = big_active is True and self.sm.seen['modelV2'] and not self.sm.alive['modelV2']
    big_failed = big_active is False or model_unavailable or (self.big_model_active and not chestnut_present)
    if big_failed and not self.big_model_failed:
      self.events.add(EventName.bigModelFailed)
      self.big_model_ready_t = time.monotonic()
    self.big_model_failed = big_failed

    # soft disable if the big model fails
    if big_active:
      self.big_model_active = True
    if not self.enabled and not model_unavailable:
      self.big_model_active = False

    if self.sm.recv_frame['lateralManeuverPlan'] > 0:
      self.events.add(EventName.lateralManeuver)
      self.startup_event = None
    elif self.sm.recv_frame['alertDebug'] > 0:
      self.events.add(EventName.longitudinalManeuver)
      self.startup_event = None

    # Add startup event
    if self.startup_event is not None:
      self.events.add(self.startup_event)
      self.startup_event = None

    self.model_events.update(self.sm, self.enabled or self.mads.enabled, self.initialized, self.big_model_loading, self.events, self.events_sp)

    # Don't add any more events if not initialized
    if not self.initialized:
      self.events.add(EventName.selfdriveInitializing)
      if CS.canValid:
        self.car_events_sp.update_stock_ecu(CS, self.sm['carStateSP'], self.events_sp)
      return

    # Check for user bookmark press
    if self.sm.updated['userBookmark']:
      prime_type = self.params.get("PrimeType")
      paired = prime_type is not None and int(prime_type) >= 0
      self.events.add(EventName.userBookmark if paired else EventName.userBookmarkNotPaired)

    # Don't add any more events while in dashcam mode
    if self.CP.passive:
      return

    # Block resume if cruise never previously enabled
    resume_pressed = any(be.type in (ButtonType.accelCruise, ButtonType.resumeCruise) for be in CS.buttonEvents)
    if not self.CP.pcmCruise and CS.vCruise > 250 and resume_pressed:
      self.events.add(EventName.resumeBlocked)

    # Handle DM
    if not self.CP.notCar and not is_dm_disabled(self.params):
      # Block engaging until lockout times out or ignition reset
      if self.sm['driverMonitoringState'].lockout and not self.dm_lockout_set:
        self.params.put_bool("DriverTooDistracted", True)
        self.dm_lockout_set = True
      elif not self.sm['driverMonitoringState'].lockout and self.dm_lockout_set:
        self.params.remove("DriverTooDistracted")
        self.dm_lockout_set = False
      # No entry conditions
      if self.sm['driverMonitoringState'].lockout or self.sm['driverMonitoringState'].alwaysOnLockout:
        self.events.add(EventName.tooDistracted)
      # Alerts
      if self.sm.updated['driverMonitoringState'] and self.sm['driverMonitoringState'].visionPolicyState.alwaysOnSleep.warning and \
         self.sm['driverMonitoringState'].alertLevel == AlertLevel.none:
        self.events.add(EventName.sleepWarning)
      vision_dm = self.sm['driverMonitoringState'].activePolicy == MonitoringPolicy.vision
      if self.sm['driverMonitoringState'].alertLevel == AlertLevel.one:
        self.events.add(EventName.driverDistracted1 if vision_dm else EventName.driverUnresponsive1)
      elif self.sm['driverMonitoringState'].alertLevel == AlertLevel.two:
        self.events.add(EventName.driverDistracted2 if vision_dm else EventName.driverUnresponsive2)
      elif self.sm['driverMonitoringState'].alertLevel == AlertLevel.three:
        self.events.add(EventName.driverDistracted3 if vision_dm else EventName.driverUnresponsive3)
      # Warn consistent DM uncertainty
      if self.sm['driverMonitoringState'].visionPolicyState.uncertainOffroadAlertPercent >= 100 and not self.dm_uncertain_alerted:
        set_offroad_alert("Offroad_DriverMonitoringUncertain", True)
        self.dm_uncertain_alerted = True
      self.events_sp.add_from_msg(self.sm['longitudinalPlanSP'].events)

    # Add car events, ignore if CAN isn't valid
    if CS.canValid:
      car_events = self.car_events.update(CS, self.CS_prev, self.sm['carControl']).to_msg()
      self.events.add_from_msg(car_events)

      car_events_sp = self.car_events_sp.update(CS, self.events, self.sm['carStateSP'], self.mads.enabled_toggle,
                                               self.mads.enabled).to_msg()
      self.events_sp.add_from_msg(car_events_sp)

      if self.CP.notCar:
        # wait for everything to init first
        if self.sm.frame > int(2. / DT_CTRL) and self.initialized:
          # body always wants to enable
          self.events.add(EventName.pcmEnable)

      # Disable on rising edge of accelerator or brake. Also disable on brake when speed > 0
      if (CS.gasPressed and not self.CS_prev.gasPressed and self.disengage_on_accelerator) or \
        (CS.brakePressed and (not self.CS_prev.brakePressed or not CS.standstill)) or \
        (CS.regenBraking and (not self.CS_prev.regenBraking or not CS.standstill)):
        self.events.add(EventName.pedalPressed)

      # Audible alert when stock cruise was already on at startup, since openpilot will cancel it
      if not self.startup_cruise_checked:
        self.startup_cruise_checked = True
        if CS.cruiseState.enabled and not self.events.contains(ET.ENABLE) and not REPLAY:
          self.events.add(EventName.startupCruiseCanceled)

    # Create events for temperature, disk space, and memory
    if self.sm['deviceState'].thermalStatus >= ThermalStatus.overheated:
      self.events.add(EventName.overheat)
    if self.sm['deviceState'].freeSpacePercent < 7 and not SIMULATION:
      self.events.add(EventName.outOfSpace)
    if self.sm['deviceState'].memoryUsagePercent > 90 and not SIMULATION:
      self.events.add(EventName.lowMemory)

    # Alert if fan isn't spinning for 5 seconds
    if self.sm['peripheralState'].pandaType != log.PandaState.PandaType.unknown:
      if self.sm['peripheralState'].fanSpeedRpm < 500 and self.sm['deviceState'].fanSpeedPercentDesired > 50:
        # allow enough time for the fan controller in the panda to recover from stalls
        if (self.sm.frame - self.last_functional_fan_frame) * DT_CTRL > 15.0:
          self.events.add(EventName.fanMalfunction)
      else:
        self.last_functional_fan_frame = self.sm.frame

    # Handle calibration status
    cal_status = self.sm['extrinsicsCalibration'].calStatus
    if cal_status != log.ExtrinsicsCalibration.Status.calibrated:
      if cal_status == log.ExtrinsicsCalibration.Status.uncalibrated:
        self.events.add(EventName.calibrationIncomplete)
      elif cal_status == log.ExtrinsicsCalibration.Status.recalibrating:
        if not self.recalibrating_seen:
          set_offroad_alert("Offroad_Recalibration", True)
        self.recalibrating_seen = True
        self.events.add(EventName.calibrationRecalibrating)
      else:
        self.events.add(EventName.calibrationInvalid)

    # Lane departure warning
    if self.is_ldw_enabled and self.sm.valid['driverAssistance']:
      if self.sm['driverAssistance'].leftLaneDeparture or self.sm['driverAssistance'].rightLaneDeparture:
        self.events.add(EventName.ldw)

    # ******************************************************************************************
    #  NOTE: To fork maintainers.
    #  Disabling or nerfing safety features will get you and your users banned from our servers.
    #  We recommend that you do not change these numbers from the defaults.
    if self.sm.updated['extrinsicsCalibration']:
      self.pose_calibrator.feed_extrinsics_calibration(self.sm['extrinsicsCalibration'])
    if self.sm.updated['deviceMotion']:
      device_motion = Pose.from_device_motion(self.sm['deviceMotion'])
      self.calibrated_pose = self.pose_calibrator.build_calibrated_pose(device_motion)

    if self.calibrated_pose is not None and not self.CP.notCar:
      excessive_actuation = self.excessive_actuation_check.update(self.sm, CS, self.calibrated_pose)
      if not self.excessive_actuation and excessive_actuation is not None:
        set_offroad_alert("Offroad_ExcessiveActuation", True, extra_text=str(excessive_actuation))
        self.excessive_actuation = True
      elif self.excessive_actuation and excessive_actuation is None:
        # The condition is gone. The alert has to be cleared, or it stays on
        # screen and keeps blocking whatever reads it.
        set_offroad_alert("Offroad_ExcessiveActuation", False)
        self.excessive_actuation = False

    if self.excessive_actuation:
      self.events.add(EventName.excessiveActuation)
    # ******************************************************************************************

    # Carrot navigation exit-convergence advisory (one-shot per approach).
    # Gated by CarrotNavLaneCoordination (safety review C2): with the param
    # off this branch is inert, matching the constraint's default-off stance.
    if self.nav_lane_coordination_enabled and (self.sm.updated['carrotNaviSP'] or self.sm.updated['carrotManSP']):
      carrot_navi_msg = self.sm['carrotNaviSP'] if self.sm.valid.get('carrotNaviSP', False) else None
      atc_type = str(getattr(self.sm['carrotManSP'], 'atcType', '') or '')
      nav_direction = normalize_atc_direction(atc_type)
      nav_distance = CarrotNaviLaneCoordinator._guidance_distance(carrot_navi_msg)
      if self._nav_latches.update_exit(nav_direction, nav_distance):
        self.events_sp.add(custom.OnroadEventSP.EventName.navExitAhead)

      if carrot_navi_msg is not None:
        # 连续转弯提前准备: active AND next maneuver are turns/rotaries with the
        # next one close. Unknown turn codes keep the advisory off (fail-inert).
        guidance_cur = getattr(carrot_navi_msg, 'guidanceCurrent', None)
        guidance_nxt = getattr(carrot_navi_msg, 'guidanceNext', None)
        cur_present = bool(getattr(getattr(guidance_cur, 'meta', None), 'present', False))
        nxt_present = bool(getattr(getattr(guidance_nxt, 'meta', None), 'present', False))
        if self._nav_latches.update_turns(
            cur_present, nxt_present,
            int(getattr(guidance_cur, 'turnType', -1) or -1),
            int(getattr(guidance_nxt, 'turnType', -1) or -1),
            int(getattr(guidance_nxt, 'distanceM', 0) or 0)):
          self.events_sp.add(custom.OnroadEventSP.EventName.navConsecutiveTurns)

        # 终点附近到达辅助: remaining route distance first enters the arrival
        # window while guidance is active. Reminder only — no auto slowdown.
        route = getattr(carrot_navi_msg, 'route', None)
        route_present = bool(getattr(getattr(route, 'meta', None), 'present', False))
        remaining_m = int(getattr(route, 'remainingDistanceM', 0) or 0)
        guidance_active = bool(getattr(getattr(carrot_navi_msg, 'navigationStatus', None), 'guidanceActive', False))
        if self._nav_latches.update_arrival(guidance_active, route_present, remaining_m):
          self.events_sp.add(custom.OnroadEventSP.EventName.navArrivalSoon)

        # 定位差时自动降级 (P1): the probe's workMode flipped HD→SD. One-shot
        # per HD spell; recovers silently when HD comes back.
        lane_hd = getattr(carrot_navi_msg, 'laneHD', None)
        hd_available = bool(getattr(lane_hd, 'available', False)) if lane_hd is not None else False
        hd_now = bool(getattr(lane_hd, 'hd', False)) if hd_available else False
        if self._nav_latches.update_lane_hd(hd_available, hd_now):
          self.events_sp.add(custom.OnroadEventSP.EventName.navLaneDowngrade)

    # Handle lane change
    if self.sm['modelV2'].meta.laneChangeState == LaneChangeState.preLaneChange:
      direction = self.sm['modelV2'].meta.laneChangeDirection
      mdv2sp = self.sm['modelDataV2SP']
      cs_sp = self.sm['carStateSP']
      carrot_left_blocked = cs_sp.carrotLaneValid and cs_sp.carrotLeftLineBlocked
      carrot_right_blocked = cs_sp.carrotLaneValid and cs_sp.carrotRightLineBlocked

      if (CS.leftBlindspot and direction == LaneChangeDirection.left) or \
         (CS.rightBlindspot and direction == LaneChangeDirection.right):
        self.events.add(EventName.laneChangeBlocked)

      elif (carrot_left_blocked and direction == LaneChangeDirection.left) or \
           (carrot_right_blocked and direction == LaneChangeDirection.right):
        self.events.add(EventName.laneChangeBlocked)

      elif (mdv2sp.leftLaneChangeEdgeBlock and direction == LaneChangeDirection.left) or \
           (mdv2sp.rightLaneChangeEdgeBlock and direction == LaneChangeDirection.right):
        self.events_sp.add(custom.OnroadEventSP.EventName.laneChangeRoadEdge)

      else:
        if direction == LaneChangeDirection.left:
          self.events.add(EventName.preLaneChangeLeft)
        else:
          self.events.add(EventName.preLaneChangeRight)
    elif self.sm['modelV2'].meta.laneChangeState in (LaneChangeState.laneChangeStarting,
                                                    LaneChangeState.laneChangeFinishing):
      self.events.add(EventName.laneChange)

    # Handle lane turn
    lane_turn_direction = self.sm['modelDataV2SP'].laneTurnDirection
    if lane_turn_direction == TurnDirection.turnLeft:
      self.events_sp.add(custom.OnroadEventSP.EventName.laneTurnLeft)
    elif lane_turn_direction == TurnDirection.turnRight:
      self.events_sp.add(custom.OnroadEventSP.EventName.laneTurnRight)

    # Speed limit change announcement (default off): the tracker consumes the resolver's
    # published speedLimitLast and confirms the change only after the hold-time debounce,
    # so a flickering source never reaches the driver.
    if self.speed_limit_changed_alert_enabled:
      limit_last = self.sm['longitudinalPlanSP'].speedLimit.resolver.speedLimitLast
      if self._speed_limit_change_tracker.update(limit_last, DT_CTRL):
        self.events_sp.add(custom.OnroadEventSP.EventName.speedLimitChangedAlert)

    for i, pandaState in enumerate(self.sm['pandaStates']):
      # All pandas must match the list of safetyConfigs, and if outside this list, must be silent or noOutput
      if i < len(self.CP.safetyConfigs):
        safety_mismatch = pandaState.safetyModel != self.CP.safetyConfigs[i].safetyModel or \
                          pandaState.safetyParam != self.CP.safetyConfigs[i].safetyParam or \
                          pandaState.alternativeExperience != self.CP.alternativeExperience
      else:
        safety_mismatch = pandaState.safetyModel not in IGNORED_SAFETY_MODES

      # safety mismatch allows some time for pandad to set the safety mode and publish it back from panda
      if (safety_mismatch and self.sm.frame*DT_CTRL > 10.) or pandaState.safetyRxChecksInvalid or self.mismatch_counter >= 200:
        self.events.add(EventName.controlsMismatch)

      if log.PandaState.FaultType.relayMalfunction in pandaState.faults:
        self.events.add(EventName.relayMalfunction)

    # Handle HW and system malfunctions
    # Order is very intentional here. Be careful when modifying this.
    # All events here should at least have NO_ENTRY and SOFT_DISABLE.
    num_events = len(self.events)

    if self.big_model_active and big_failed:
      self.events.add(EventName.bigModelFailed)

    not_running = {p.name for p in self.sm['managerState'].processes if not p.running and p.shouldBeRunning}
    if self.sm.recv_frame['managerState'] and len(not_running):
      if not_running != self.not_running_prev:
        cloudlog.event("process_not_running", not_running=not_running, error=True)
      self.not_running_prev = not_running
    if self.sm.recv_frame['managerState'] and (not_running - self.ignored_processes):
      self.events.add(EventName.processNotRunning)
    else:
      if not SIMULATION and not self.rk.lagging:
        if not self.sm.all_alive(self.camera_packets):
          self.events.add(EventName.cameraMalfunction)
        elif not self.sm.all_freq_ok(self.camera_packets):
          self.events.add(EventName.cameraFrameRate)
    if not REPLAY and self.rk.lagging:
      self.events.add(EventName.selfdrivedLagging)
    if self.CP.openpilotLongitudinalControl:
      if self.sm['radarState'].radarErrors.canError:
        self.events.add(EventName.canError)
      elif self.sm['radarState'].radarErrors.radarUnavailableTemporary:
        self.events.add(EventName.radarTempUnavailable)
      elif any(self.sm['radarState'].radarErrors.to_dict().values()):
        self.events.add(EventName.radarFault)
    # Carrot advisory (default off): a measured front/corner obstacle with no
    # selected lead. Alert only; never changes radar selection or targets.
    if self.radar_only_warning_enabled and self.radar_only_warning.update_live(
      time.monotonic(), CS, self.sm,
      self.enabled and self.CP.openpilotLongitudinalControl,
    ):
      self.events.add(EventName.radarStationaryLead)

    # Carrot cut-in audio alert (default off): only a detected CUT-IN that was
    # actually promoted to leadTwo triggers the chime; cp parity.
    cutin_enabled = self.enabled and self.cutin_alert_enabled and self.sm.valid['radarState']
    radar_state = self.sm['radarState']
    cutin_candidates = tuple(
      CutinAlertCandidate(
        int(lead.radarTrackId),
        float(lead.dRel),
        float(lead.yRel),
        float(lead.vRel),
      )
      for lead in radar_state.leadsCutIn
    ) if cutin_enabled else ()
    lead_two = radar_state.leadTwo
    promoted_lead = CutinAlertCandidate(
      int(lead_two.radarTrackId),
      float(lead_two.dRel),
      float(lead_two.yRel),
      float(lead_two.vRel),
    ) if cutin_enabled and lead_two.present else None
    if self.cutin_audio_tracker.update(promoted_cutin_candidates(cutin_candidates, promoted_lead), cutin_enabled):
      self.events.add(EventName.radarCutin)
    if CS.canTimeout:
      self.events.add(EventName.canBusMissing)
    elif not CS.canValid:
      self.events.add(EventName.canError)

    # generic catch-all. ideally, a more specific event should be added above instead
    has_disable_events = self.events.contains(ET.NO_ENTRY) and (self.events.contains(ET.SOFT_DISABLE) or self.events.contains(ET.IMMEDIATE_DISABLE))
    no_system_errors = (not has_disable_events) or (len(self.events) == num_events)
    warmup_sec = 5.
    big_model_settling = self.big_model_loading or time.monotonic() < self.big_model_ready_t + warmup_sec or self.model_events.settling
    if not self.sm.all_checks() and no_system_errors and not big_model_settling:  # the load holds modelV2 and friends back on purpose
      all_alive = self.sm.all_alive()
      all_freq_ok = self.sm.all_freq_ok()
      # A dead or slow publisher is a real fault and is reported at once.
      # Data that is merely stale gets a short grace period first.
      comm_issue = self.comm_issue_grace.update(
        all_checks=False, all_alive=all_alive, all_freq_ok=all_freq_ok)
      if comm_issue:
        if not all_alive:
          self.events.add(EventName.commIssue)
        elif not all_freq_ok:
          self.events.add(EventName.commIssueAvgFreq)
        else:
          self.events.add(EventName.commIssue)

        # Only services that actually participate in all_checks() belong in this
        # report. The raw dicts also include ignore_alive / ignore_avg_freq /
        # ignore_valid entries (alertDebug, lateralManeuverPlan, liveTracks, ...),
        # which made a transient startup blip look like a system-wide IPC failure.
        # Record why the check failed too: "not_alive" is a dead publisher,
        # "invalid_only" is merely stale data that the grace period tolerated.
        logs = {
          'reason': 'not_alive' if not all_alive else ('not_freq_ok' if not all_freq_ok else 'invalid_only'),
          'invalid': [s for s, valid in self.sm.valid.items()
                      if not valid and s not in self.sm.ignore_valid],
          'not_alive': [s for s, alive in self.sm.alive.items()
                        if not alive and s not in self.sm.ignore_alive],
          'not_freq_ok': [s for s, freq_ok in self.sm.freq_ok.items()
                          if not freq_ok and s not in self.sm.ignore_alive
                          and s not in self.sm.ignore_average_freq
                          and messaging.SERVICE_LIST[s].frequency > 0.99],
        }
        if logs != self.logged_comm_issue:
          cloudlog.event("commIssue", error=True, **logs)
          self.logged_comm_issue = logs
    else:
      self.logged_comm_issue = None
      self.comm_issue_grace.reset()

    if not self.CP.notCar and not big_model_settling:  # localization has nothing to work with during the load
      # the defaults of a message that was never received are not a localizer failure
      if self.sm.seen['deviceMotion'] and not self.sm['deviceMotion'].posenetOK:
        self.events.add(EventName.posenetInvalid)
      # de-glitch: a brief scheduler/IO stall makes locationd miss frames and
      # report inputsOK=false for a control cycle or two; require it to persist
      # before flashing the no-entry, the same way modeldLagging is held.
      # Only fresh frames count: if locationd stops publishing altogether the
      # stale last value must not latch this alert forever (commIssue already
      # reports the dead/stale publisher).
      dm_fresh = (self.sm.frame - self.sm.recv_frame['deviceMotion']) * DT_CTRL <= LOCATIOND_ERROR_HOLD_S
      if self.sm.seen['deviceMotion'] and dm_fresh and not self.sm['deviceMotion'].inputsOK:
        self.locationd_error_counter += 1
      else:
        self.locationd_error_counter = 0
      if self.locationd_error_counter > int(LOCATIOND_ERROR_HOLD_S / DT_CTRL):
        self.events.add(EventName.locationdTemporaryError)
      if (self.sm.seen['vehicleParameters'] and not self.sm['vehicleParameters'].valid and cal_status == log.ExtrinsicsCalibration.Status.calibrated and
          not TESTING_CLOSET and (not SIMULATION or REPLAY)):
        self.events.add(EventName.paramsdTemporaryError)

    # conservative HW alert. if the data or frequency are off, locationd will throw an error
    if any((self.sm.frame - self.sm.recv_frame[s])*DT_CTRL > 10. for s in self.sensor_packets):
      self.events.add(EventName.sensorDataInvalid)

    if not REPLAY:
      # Check for mismatch between openpilot and car's PCM.
      # Macan 适配：原条件 `CS.cruiseState.enabled and (not enabled or not pcmCruise)` 是 pcm 语义，
      # 非 pcm 车（Macan）`not pcmCruise` 恒真 → 车辆 TSK_04 回声=1 时永远满足 → 激活 6 秒后持续
      # 误报 cruiseMismatch（0000003e seg3/5/6 各 54/83/68 次实锤）。恢复标准语义：
      # 非 pcm 且 OP enabled 但车辆未激活（TSK_04=0）才算真异常（如 seg4 停车误激活场景）。
      cruise_mismatch = not self.CP.pcmCruise and self.enabled and not CS.cruiseState.enabled
      self.cruise_mismatch_counter = self.cruise_mismatch_counter + 1 if cruise_mismatch else 0
      # 2026-08-12 00000041 实锤：6s 阈值 > panda pcm_cruise_check 撤控后 mismatch_counter 2s
      # 触发 controlsMismatch——OP 从不跟随原厂退出（events.py cruiseMismatch 曾为空实现）。
      # 缩到 1s（<2s）：原厂巡航退出后 OP 立即跟随退出，mismatch_counter 只数 <100 帧不触发。
      if self.cruise_mismatch_counter > int(1. / DT_CTRL):
        self.events.add(EventName.cruiseMismatch)

    # Send a "steering required alert" if saturation count has reached the limit
    if CS.steeringPressed:
      self.last_steering_pressed_frame = self.sm.frame
    recent_steer_pressed = (self.sm.frame - self.last_steering_pressed_frame)*DT_CTRL < 2.0
    controlstate = self.sm['controlsState']
    lac = getattr(controlstate.lateralControlState, controlstate.lateralControlState.which())
    if lac.active and not recent_steer_pressed and not self.CP.notCar:
      clipped_speed = max(CS.vEgo, 0.3)
      actual_lateral_accel = controlstate.curvature * (clipped_speed**2)
      desired_lateral_accel = self.sm['modelV2'].action.desiredCurvature * (clipped_speed**2)
      undershooting = abs(desired_lateral_accel) / abs(1e-3 + actual_lateral_accel) > 1.2
      turning = abs(desired_lateral_accel) > 1.0
      # TODO: lac.saturated includes speed and other checks, should be pulled out
      if undershooting and turning and lac.saturated:
        self.events.add(EventName.steerSaturated)

    # Check for FCW
    stock_long_is_braking = self.enabled and not self.CP.openpilotLongitudinalControl and CS.aEgo < -1.25
    model_fcw = self.sm['modelV2'].meta.hardBrakePredicted and not CS.brakePressed and not stock_long_is_braking
    planner_fcw = self.sm['longitudinalPlan'].fcw and self.enabled
    if (planner_fcw or model_fcw) and not self.CP.notCar:
      self.events.add(EventName.fcw)

    # GPS checks
    gps_ok = self.sm.recv_frame[self.gps_location_service] > 0 and (self.sm.frame - self.sm.recv_frame[self.gps_location_service]) * DT_CTRL < 2.0
    if not gps_ok and self.sm['deviceMotion'].inputsOK and (self.distance_traveled > 1500):
      self.events.add(EventName.noGps)
    if gps_ok:
      self.distance_traveled = 0
    self.distance_traveled += abs(CS.vEgo) * DT_CTRL

    # TODO: fix simulator
    if not SIMULATION or REPLAY:
      # frameDropPerc = 100 * x / (1 + x), where x is a 2 s low-pass of the
      # dropped-frame count. A SINGLE dropped frame therefore spikes the value
      # to ~2.4%, and clustered one-frame resyncs (loop phase drift over the
      # 50 ms budget, one frame lost every 5-8 loops for a few seconds) read
      # 5-12% - all invisible to the controller, so they only earn the
      # informational modeldLaggingMild alert. A genuinely starved controller
      # climbs past MODEL_LAG_PERC within a second and soft-disables via
      # modeldLagging. See modeld_lag.py for the on-device measurements.
      severe, mild = self.modeld_lag_monitor.update(self.sm['modelV2'].frameDropPerc)
      if severe and not big_model_settling:
        self.events.add(EventName.modeldLagging)
      if mild:
        self.events.add(EventName.modeldLaggingMild)

    # mute canBusMissing event if in Park, as it sometimes may trigger a false alarm with MADS in Paused state
    if CS.gearShifter == car.CarState.GearShifter.park and self.mads.enabled:
      self.events.remove(EventName.canBusMissing)

    # Conditional experimental mode: may write the ExperimentalMode param when its master
    # switch is on. Runs before selfdrived_zp so its 1 s param re-read picks the new value up.
    self.conditional_experimental.update(CS, self.sm)

    zp_personality = self.selfdrived_zp.update(CS, self.sm['carStateSP'], self.events, self.events_sp, self.icbm, self.personality)
    if zp_personality != self.personality:
      self.personality = self._personality_param = zp_personality

    # Decrement personality on distance button press
    if self.CP.openpilotLongitudinalControl:
      new_personality = None
      if self.macan_personality_sync:
        # Macan(MLB): Longitudinal personality is bound to stock ACC distance bars
        # (zeitluecke, VW/MLB): 4 bars (farthest) -> relaxed(2), 3/2 -> standard(1),
        # 1 (closest) -> aggressive(0).
        # 2026-11-22：改成读原厂**真值**（carstate 的 stock_zeitluecke，含按键自跟踪 +
        # ACC_02.ACC_Gesetzte_Zeitluecke 纠偏的合并结果），不再自己数按键。
        # 数按键的旧路径有两个错位：司机在原厂界面/拨杆改档但事件漏掉就永久错一格；
        # 按键丢帧或被 create_button_events 过滤时格数与仪表不一致（11-16 route 00000020
        # 已经踩过一次「一按跳 2 格」）。真值读不到时才退回按键推导。
        gap = self._read_stock_gap()
        if gap is not None:
          self._zeitluecke = gap
        else:
          for be in CS.buttonEvents:
            if be.pressed and be.type == ButtonType.gapAdjustCruise:
              self._zeitluecke = max(1, self._zeitluecke - 1)
            elif be.pressed and be.type == ButtonType.altButton2:
              self._zeitluecke = min(4, self._zeitluecke + 1)
        new_personality = {4: 2, 3: 1, 2: 1, 1: 0}.get(self._zeitluecke)
      elif any(not be.pressed and be.type == ButtonType.gapAdjustCruise for be in CS.buttonEvents) and self.selfdrived_zp.gap_release_steps:
        new_personality = (self.personality - 1) % 3
      if new_personality is not None and new_personality != self.personality:
        self.personality = self._personality_param = new_personality
        self.params.put('LongitudinalPersonality', self.personality)
        self.events.add(EventName.personalityChanged)

    self.icbm.run(CS, self.sm['carControl'], self.sm['longitudinalPlanSP'], self.is_metric)

  def _read_stock_gap(self):
    """原厂跟车档真值（1-4 格），由 opendbc 的 carstate 写在 /data/params/d/MacanStockGap。

    走文件而不是 Params：Params 的 key 表白名单编译进 C++ 扩展，设备上没有 scons，
    新增 key 需要重刷才能用。每 10 帧（约 100ms）重读一次，够跟手也够便宜。
    读到合法值返回 1-4，文件缺失/内容异常返回 None，调用方退回按键推导。
    """
    frame = self.sm.frame
    if frame - self._stock_gap_frame >= 10:
      self._stock_gap_frame = frame
      try:
        with open("/data/params/d/MacanStockGap") as f:
          gap = int(f.read().strip())
        self._stock_gap_cached = gap if 1 <= gap <= 4 else None
      except (OSError, ValueError):
        self._stock_gap_cached = None
    return self._stock_gap_cached

  def data_sample(self):
    _car_state = messaging.recv_one(self.car_state_sock)
    CS = _car_state.carState if _car_state else self.CS_prev
    # Age source for the blind-spot advisory (StarPilot parity): a stale or
    # missing carState frame mutes the advisory instead of alerting on old data.
    self.car_state_log_ns = _car_state.logMonoTime if _car_state else 0

    self.sm.update(0)

    if not self.initialized:
      all_valid = CS.canValid and self.sm.all_checks()
      # On a cold boot (notably a fresh first install on a 3X) model load and
      # camera bring-up can exceed the old 6 s budget. Match upstream cp
      # (26c6fa54b): healthy services still finish immediately; this only
      # widens the finite escape before missing camera streams are ignored.
      timed_out = self.sm.frame * DT_CTRL > 10.
      if all_valid or timed_out or (SIMULATION and not REPLAY):
        available_streams = VisionIpcClient.available_streams("camerad", block=False)
        if VisionStreamType.VISION_STREAM_NARROW_ROAD not in available_streams:
          self.sm.ignore_alive.append('narrowRoadCameraState')
          self.sm.ignore_valid.append('narrowRoadCameraState')
        if VisionStreamType.VISION_STREAM_WIDE_ROAD not in available_streams:
          self.sm.ignore_alive.append('wideRoadCameraState')
          self.sm.ignore_valid.append('wideRoadCameraState')

        if REPLAY and any(ps.controlsAllowed for ps in self.sm['pandaStates']):
          self.state_machine.state = State.enabled

        self.initialized = True
        cloudlog.event(
          "selfdrived.initialized",
          dt=self.sm.frame*DT_CTRL,
          timeout=timed_out,
          canValid=CS.canValid,
          invalid=[s for s, valid in self.sm.valid.items() if not valid],
          not_alive=[s for s, alive in self.sm.alive.items() if not alive],
          not_freq_ok=[s for s, freq_ok in self.sm.freq_ok.items() if not freq_ok],
          error=True,
        )

    # When the panda and selfdrived do not agree on controls_allowed
    # we want to disengage openpilot. However the status from the panda goes through
    # another socket other than the CAN messages and one can arrive earlier than the other.
    # Therefore we allow a mismatch for two samples, then we trigger the disengagement.
    if not self.enabled:
      self.mismatch_counter = 0

    # All pandas not in silent mode must have controlsAllowed when openpilot is enabled
    if self.enabled and any(not ps.controlsAllowed for ps in self.sm['pandaStates']
           if ps.safetyModel not in IGNORED_SAFETY_MODES):
      self.mismatch_counter += 1

    return CS

  def update_impact_dashcam(self, CS):
    """Impact dashcam (cp parity, sp service names): accelerometer IMU impulse
    detection with liveLocationKalman orientation and extrinsicsCalibration.
    On a committed countdown the dashcam handshake disables openpilot and
    reboots; the UI prompt can cancel within the 10s window."""
    if REPLAY or SIMULATION or self.CP.notCar:
      return
    now = time.monotonic()
    trigger, quiet, accel = False, None, None
    if self.sm.updated['accelerometer']:
      sample = self.sm['accelerometer']
      pose = self.sm['liveLocationKalman']
      calibration = self.sm['extrinsicsCalibration']
      valid = (self.sm.valid['accelerometer'] and self.sm.alive['accelerometer']
               and sample.which() == 'acceleration'
               and sample.source in (log.SensorEventData.SensorSource.lsm6ds3,
                                     log.SensorEventData.SensorSource.lsm6ds3trc)
               and self.sm.all_checks(['liveLocationKalman', 'extrinsicsCalibration'])
               # liveLocationKalman sits in ALL of this SubMaster's ignore
               # lists (ignore_alive/ignore_avg_freq/ignore_valid), so
               # all_checks above silently skips it and only really checks
               # extrinsicsCalibration. The two explicit checks below are
               # therefore NOT duplicates of all_checks — they are the only
               # checks actually applied to liveLocationKalman: sm.valid is
               # the raw per-message flag and sm.alive the local receive
               # window, neither of which the ignore lists touch.
               and self.sm.valid['liveLocationKalman']
               and pose.orientationNED.valid and pose.inputsOK and pose.sensorsOK
               and self.sm.alive['liveLocationKalman']
               and 0 <= now - self.sm.logMonoTime['liveLocationKalman'] / 1e9 < 0.2
               and calibration.calStatus == log.ExtrinsicsCalibration.Status.calibrated)
      orientation = list(pose.orientationNED.value)[:3]
      trigger, quiet, accel = self.impact_detector.update(
        now=now, timestamp=sample.timestamp / 1e9,
        sensor=list(sample.acceleration.v) if sample.which() == 'acceleration' else [],
        orientation=orientation, calibration=list(calibration.rpyCalib), valid=valid)
    elif not self.sm.alive['accelerometer']:
      self.impact_detector.above = False
      quiet = False
    was_pending, was_committed = self.impact_dashcam.pending, self.impact_dashcam.committed
    try:
      self.impact_dashcam.update(now=now,
        allowed=self.initialized and not self.CP.passive and self.sm['deviceState'].started,
        trigger=trigger, quiet=quiet, details={'acceleration': accel, 'aEgo': CS.aEgo})
    except OSError:
      self.impact_dashcam.cancel()
      cloudlog.exception("Impact dashcam parameter write failed")
    if self.impact_dashcam.pending and not was_pending:
      cloudlog.warning(f"Impact suspected: acceleration={accel}, aEgo={CS.aEgo}")
    if self.impact_dashcam.committed and not was_committed:
      cloudlog.warning("Impact dashcam countdown completed; openpilot disabled, reboot requested")

  def update_nnff_alert(self, CS):
    """Name the NNFF torque model once per onroad session, after startup alerts.

    Polled at 2 Hz from 11 s on rather than fired on the first frame, so a slow
    initialization or a late CarParamsSP load cannot lose the only notice.
    """
    if self.nnff_alerted or self.sm.frame < 550 or self.sm.frame % 50:
      return
    if (not self.initialized or self.CP.passive or not self.sm['deviceState'].started
        or not CS.canValid or CS.canTimeout or not self.sm.all_checks()
        or self.events.contains(ET.NO_ENTRY) or self.AM.current_alert is not EmptyAlert):
      return
    if not self.params.get_bool("NeuralNetworkLateralControl"):
      return
    nnlc = self.CP_SP.neuralNetworkLateralControl
    if not nnlc.model.name or nnlc.model.name == "MOCK":
      return
    # Added after this frame's alert selection, then alerts are re-resolved so
    # neither an existing warning nor the readiness chime can consume it.
    self.events.bind_nnff_notice(nnlc.model.name, nnlc.fuzzyFingerprint)
    self.events.add(EventName.torqueNNLoad)
    self.update_alerts(CS)
    self.nnff_alerted = True

  def update_alerts(self, CS):
    clear_event_types = set()
    if ET.WARNING not in self.state_machine.current_alert_types:
      clear_event_types.add(ET.WARNING)
    if self.enabled or (ET.NO_ENTRY not in (c := self.state_machine.current_alert_types) and (ET.ENABLE in c or ET.USER_DISABLE in c)):
      clear_event_types.add(ET.NO_ENTRY)

    pers = LONGITUDINAL_PERSONALITY_MAP[self.personality]
    callback_args = [self.CP, CS, self.sm, self.is_metric,
                     self.state_machine.soft_disable_timer, pers]

    alerts = self.events.create_alerts(self.state_machine.current_alert_types, callback_args)
    alerts_sp = self.events_sp.create_alerts(self.state_machine.current_alert_types, callback_args)

    # Blind-spot audible advisory (StarPilot port, default off): replaces the
    # blocked-lane-change alert while engaged and stands alone while lateral is
    # off. Injected here rather than through the events map because it must
    # reach the driver independent of the engagement WARNING filter, and the SP
    # event-name enum (custom.capnp) is frozen. See
    # sunnypilot/selfdrive/selfdrived/blindspot_alert.py for the gates.
    loud, without_lateral, mute_at_standstill = getattr(self, 'blindspot_alert_settings', (False, False, False))
    if loud or without_lateral:
      blindspot = blindspot_alert(CS, self.sm, loud=loud, without_lateral=without_lateral,
                                  lane_change_blocked=EventName.laneChangeBlocked in self.events.names,
                                  mute_at_standstill=mute_at_standstill,
                                  now_ns=time.monotonic_ns(), car_ns=getattr(self, 'car_state_log_ns', 0))
      if blindspot is not None:
        alerts = [alert for alert in alerts if alert.alert_type != 'laneChangeBlocked/warning']
        alerts.append(blindspot)

    self.AM.add_many(self.sm.frame, alerts + alerts_sp)
    self.AM.process_alerts(self.sm.frame, clear_event_types)
    self.selfdrived_zp.end_covered_alert(self.AM)

  def publish_selfdriveState(self, CS):
    # selfdriveState
    ss_msg = messaging.new_message('selfdriveState')
    ss_msg.valid = True
    ss = ss_msg.selfdriveState
    ss.enabled = self.enabled
    ss.active = self.active
    ss.state = self.state_machine.state
    ss.engageable = not self.engagement_events.contains(ET.NO_ENTRY)
    ss.personality = self.personality

    ss.alertText1 = self.AM.current_alert.alert_text_1
    ss.alertText2 = self.AM.current_alert.alert_text_2
    ss.alertSize = self.AM.current_alert.alert_size
    ss.alertStatus = self.AM.current_alert.alert_status
    ss.alertType = self.AM.current_alert.alert_type
    ss.alertSound = self.AM.current_alert.audible_alert
    ss.alertHudVisual = self.AM.current_alert.visual_alert

    # 转向灯观测层字段（cp modeld.py 594-608 的 SelfdriveState 对应物）。
    # 纯灯效遥测，不参与任何 desire/actuation/转向准入；参数全关时全部为缺省值。
    ind = getattr(self, 'indicator_layer', None)  # SimpleNamespace test mocks bypass __init__
    if ind is not None:
      ss.manualLaneIndicator = ind.manual_lane_indicator
      ss.manualLaneIndicatorMonoTime = ind.manual_lane_indicator_monotime
      ss.observedIndicator = ind.observed_indicator
      ss.observedIndicatorMonoTime = ind.observed_indicator_monotime
      ss.observedIndicatorSource = ind.observed_indicator_source
      ss.indicatorIsolationMask = ind.indicator_isolation_mask
      ss.indicatorJournalMonoTime = ind.indicator_journal_monotime
      ss.indicatorPrepareDirection = ind.indicator_prepare_direction
      ss.indicatorPrepareSource = ind.indicator_prepare_source
      ss.autoTurnSignal = ind.auto_turn_signal
      ss.autoTurnSignalLaneChange = ind.auto_turn_signal_lane_change
      ss.autoTurnSignalDirection = ind.auto_signal_direction
      ss.autoTurnSignalRequestId = ind.auto_signal_request_id

    self.pm.send('selfdriveState', ss_msg)

    # onroadEvents - logged every second or on change
    if (self.sm.frame % int(1. / DT_CTRL) == 0) or (self.events.names != self.events_prev):
      ce_send = messaging.new_message('onroadEvents', len(self.events))
      ce_send.valid = True
      ce_send.onroadEvents = self.events.to_msg()
      self.pm.send('onroadEvents', ce_send)
    self.events_prev = self.events.names.copy()

    # selfdriveStateSP
    ss_sp_msg = messaging.new_message('selfdriveStateSP')
    ss_sp_msg.valid = True
    ss_sp = ss_sp_msg.selfdriveStateSP
    mads = ss_sp.mads
    mads.state = self.mads.state_machine.state
    mads.enabled = self.mads.enabled
    mads.active = self.mads.active
    mads.available = self.mads.enabled_toggle
    mads.lateralHeld = self.mads.lateral_held
    ss_sp.zoompilot.madsLateralHeld = self.mads.lateral_held
    ss_sp.zoompilot.icbmHold = self.icbm.fast_active

    icbm = ss_sp.intelligentCruiseButtonManagement
    icbm.state = self.icbm.state
    icbm.sendButton = self.icbm.cruise_button
    icbm.vTarget = self.icbm.v_target

    self.button_state_tracker.publish(ss_sp)
    # sp keeps the ExperimentalMode pipe alive: the wheel long press (selfdrived_zp)
    # still toggles it and the planner/plannerd gate e2e on it. Upstream renamed the
    # capnp member with a DEPRECATED suffix (chill removal); ordinal is unchanged.
    self.selfdrived_zp.publish(ss_sp)

    self.pm.send('selfdriveStateSP', ss_sp_msg)

    # onroadEventsSP - logged every second or on change
    if (self.sm.frame % int(1. / DT_CTRL) == 0) or (self.events_sp.names != self.events_sp_prev):
      ce_send_sp = messaging.new_message('onroadEventsSP')
      ce_send_sp.valid = True
      ce_send_sp.onroadEventsSP.events = self.events_sp.to_msg()
      ce_send_sp.onroadEventsSP.zoompilot.events = self.events_sp.zp.to_msg()
      self.pm.send('onroadEventsSP', ce_send_sp)
    self.events_sp_prev = self.events_sp.names.copy()

  def step(self):
    CS = self.data_sample()
    self.update_impact_dashcam(CS)
    self.update_events(CS)
    # cp impact dashcam: a pending countdown raises the silent notice the UI
    # renders as a cancellable countdown; a committed countdown immediately
    # disables openpilot (impactDashcamReboot carries ET.IMMEDIATE_DISABLE).
    if self.impact_dashcam.pending:
      self.events.add(EventName.impactDetected)
    if self.impact_dashcam.committed:
      self.events.add(EventName.impactDashcamReboot)
    if not self.CP.passive and self.initialized:
      self.enabled, self.active = self.state_machine.update(self.engagement_events)
    if not self.CP.notCar:
      self.mads.update(CS)
    self.update_alerts(CS)
    self.update_nnff_alert(CS)

    self.button_state_tracker.update(CS)
    # 灯效观测层：按模型帧节奏推进，结果随 selfdriveState 发布（publish_selfdriveState 读取）。
    if (layer := getattr(self, 'indicator_layer', None)) is not None:  # SimpleNamespace mocks bypass __init__
      layer.update(self.sm, CS)
    self.publish_selfdriveState(CS)

    self.CS_prev = CS

  # file reads can block for 100+ ms when the disk is busy, so keep them off the 100 Hz loop
  def params_thread(self, evt):
    while not evt.is_set():
      self.chestnut_loading = self.params.get_bool("ChestnutLoading")
      self.chestnut_active = self.params.get("ChestnutActive")
      self.is_metric = self.params.get_bool("IsMetric")
      self.is_ldw_enabled = self.params.get_bool("IsLdwEnabled")
      self.disengage_on_accelerator = self.params.get_bool("DisengageOnAccelerator")
      # The switch alone is not a request: the confirmation bit is part of it,
      # so a writer that skipped the dialog cannot turn the mode on by itself.
      self.experimental_mode = experimental_mode_requested(self.params) and self.experimental_mode_available()
      self.speed_limit_changed_alert_enabled = read_bool(self.params, "SpeedLimitChangedAlert")
      self.blindspot_alert_settings = (read_bool(self.params, "LoudBlindspotAlert"),
                                       read_bool(self.params, "LoudBlindspotAlertWhenDisengaged"),
                                       read_bool(self.params, "LoudBlindspotAlertMuteAtStandstill"))
      # Safety review C2: the navExitAhead advisory is gated by the same param
      # as the coordination constraint, so an off param means zero behavior
      # change — no alert, no constraint.
      # Registered default ON (params_keys.h); read_bool's fallback keeps the
      # param contract for stores where the key is unregistered.
      self.nav_lane_coordination_enabled = read_bool(self.params, "CarrotNavLaneCoordination", default=True)
      personality = self.params.get("LongitudinalPersonality", return_default=True)
      if personality != self._personality_param:
        self.personality = self._personality_param = personality

      self.mads.read_params()
      time.sleep(0.1)

  def experimental_mode_available(self) -> bool:
    """Whether Experimental Mode is valid for this car: openpilot long, or a
    lateral-only whitelist car (selfdrived_zp.lateral_only_experimental_available)."""
    return self.CP.openpilotLongitudinalControl or lateral_only_experimental_available(self.CP)

  def run(self):
    e = threading.Event()
    t = threading.Thread(target=self.params_thread, args=(e, ))
    try:
      t.start()
      while True:
        self.step()
        self.rk.monitor_time()
    finally:
      e.set()
      t.join()


def main():
  # Control-state machine. Lives on core 6 with controlsd (CarrotPilot's layout);
  # all three control processes used to share core 4 at ~99% utilization, so any
  # GC/scheduler hiccup pushed this Ratekeeper past its 11.1ms average budget and
  # the UI warned "系统滞后". Core 4 is now free for other work.
  config_realtime_process(6, Priority.CTRL_HIGH)
  s = SelfdriveD()
  s.run()

if __name__ == "__main__":
  main()
