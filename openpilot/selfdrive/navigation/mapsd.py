#!/usr/bin/env python3
"""Carrot-style shared CPU map renderer; model, Web and USB reuse the same image.

Ported from cp selfdrive/navigation/mapsd.py, keeping this fork's MapsD class
interface and renderer API. cp mechanisms carried over: demand gating,
adaptive render_interval, the 0.5 s render timeout, the 30 s retry backoff,
the Mapbox/PMTiles archive switch and RuntimeDiagnostics.

cp mechanisms NOT carried over (sp capabilities differ, see port report):
  - ClusterHudScreenMode == 7 demand source (the param is BOOL in sp).
  - navRoute.carrotRouteId heartbeat (sp's NavRoute has no such field; the
    route is deduplicated by geometry comparison instead). The stock-navi
    gate therefore drops cp's route_id != 0 check.
  - cp's map_retry_policy backoff stays a simple 30 s renderer reset here.

Stage 2b (cp mapsd.py:17-39/95/103/124/139/229-236 port): with the
VehicleNaviRouteDrive knob on and no Mapbox route active, stock-navi TBT
(navInstructionCarrotSP) synthesizes a local Mapbox-tile route, publishing
ramp/turn status to /dev/shm/carrot_navi_{ramp,turn}.json for the carrot ATC.
The knob is read defensively (False while the key is unregistered).
The whole-route prefetch TODO (old mapsd.py:43) is resolved cp-style: only
the current view's tiles are fetched during each render.
"""
import os
import time

import numpy as np

import openpilot.cereal.messaging as messaging
from msgq.visionipc import VisionIpcServer
from openpilot.cereal.visionipc import VisionStreamType
from openpilot.common.params import Params, UnknownKeyName
from openpilot.common.realtime import Ratekeeper
from openpilot.common.runtime_diagnostics import RuntimeDiagnostics
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.navigation.helpers import latest_gps_source
from openpilot.selfdrive.navigation.mapbox_tiles import MapboxTiles
from openpilot.selfdrive.navigation.pmtiles import PMTiles
from openpilot.selfdrive.navigation.preview import WEB_DEMAND_PATH, preview_fresh, write_preview
from openpilot.selfdrive.navigation.renderer import SIZE, MapRenderer
from openpilot.selfdrive.navigation.route import RouteTracker
from openpilot.selfdrive.navigation.tiles import RemoteTiles
from openpilot.sunnypilot.navigation.jetlink_demand import jetlink_map_demand
from openpilot.sunnypilot.navigation.vehicle_navi_route import (
  GpsPose, VehicleNaviRouteSynthesizer, write_ramp_status, write_turn_status,
)

ARCHIVE_MAX_AGE = 3600.  # s; a stale Mapbox session is refreshed like cp's
# ATC needs the city-turn angle even when no consumer wants the nav map image (no GPU/Web demand).
TURN_PROBE_INTERVAL_S = .5


def stock_navi_map_active(sm, tracker, fresh_tbt: bool, enabled: bool) -> bool:
  """True when stock-navi TBT should synthesize a local Mapbox-tile route.

  Ported from cp mapsd.py:17 (carrotNavi/carrotMan -> carrotNaviSP/carrotManSP).
  carState.vehicleNaviTurnInfo comes from stage 2a and may be missing until the
  cereal schema lands; getattr keeps this gate False in that case.
  """
  if not (enabled and tracker is None and fresh_tbt):
    return False
  if (sm.alive.get('carrotNaviSP', False) and sm.valid.get('carrotNaviSP', False) and
      getattr(sm['carrotNaviSP'], 'connected', False)):
    return False
  if not sm.valid.get('carrotManSP', False):
    return False
  cm = sm['carrotManSP']
  guidance_only = (
    sm.valid.get('carState', False) and
    getattr(sm['carState'], 'vehicleNaviTurnInfo', -1) in (9, 10)
  )
  if not (cm.vehicleNaviAvailable and (cm.xTurnInfo > 0 or guidance_only)):
    return False
  if cm.nGoPosDist > 0 or cm.nGoPosTime > 0:
    return False
  if hasattr(cm, 'externalRouteActive'):
    return not bool(cm.externalRouteActive)
  if getattr(cm, 'remote', ''):
    return False
  return cm.activeCarrot not in (1, 2, 3)


def render_interval(cpu_seconds):
  # At most 10 Hz / approximately 10% of one CPU. A >40 ms render can cause
  # the model's unchanged 500 ms freshness gate to reject the map.
  return max(.1, cpu_seconds * 10)


def map_demand(params, now):
  """Whether anything outside the onroad UI wants the map rendered.

  cp also gates on Jetlink's fresh nav-model demand; it is included here and
  simply reads False while the carrot-jetlink-model.json status is absent.
  cp's ClusterHudScreenMode == 7 demand is not applicable (BOOL param in sp).
  """
  return (params.get_bool('UsbGpuActive') or jetlink_map_demand(now=now) or
          preview_fresh(WEB_DEMAND_PATH))


class MapsD:
  def __init__(self, params=None, diagnostics=None):
    self.params = params if params is not None else Params()
    self.renderer = None
    self.tracker = None
    self.route = np.empty((0, 2))
    self.retry_at = 0.0
    self.next_render = 0.0
    self.next_preview = 0.0
    self.demand_checked = 0.0
    self.demand = False
    self.was_ready = False
    self.vehicle_navi_route_drive = False
    self.stock_navi_mode = False
    self.synthesizer = VehicleNaviRouteSynthesizer()
    self.next_turn_probe = 0.
    self.last_turn_status = None
    self.last_ramp_status = None
    self.mapbox_token = ''
    self.archive_created = 0.
    self.frame = np.zeros((SIZE, SIZE), dtype=np.uint8)  # last published frame, replayed between renders
    self.timestamp = 0
    self.diagnostics = diagnostics if diagnostics is not None else RuntimeDiagnostics('mapsd', cloudlog.event, interval=5.)

  def update(self, sm) -> tuple[np.ndarray, int]:
    """The map frame for the latest messages: black with a zero timestamp without a usable map, never stale."""
    if sm.updated['navRoute']:
      route = np.array([(c.longitude, c.latitude) for c in sm['navRoute'].coordinates], dtype=np.float64).reshape((-1, 2))
      if not np.array_equal(route, self.route):  # cp deduplicates by carrotRouteId; sp's NavRoute has none
        self.route = route
        self.tracker = RouteTracker(route) if 2 <= len(route) <= 4096 and np.isfinite(route).all() else None  # progress along the route starts over
        self.next_render = 0.
    now = time.monotonic()
    source = latest_gps_source(sm)
    gps = None
    if source is not None:
      fix = sm[source]
      gps = GpsPose(longitude=float(fix.longitude), latitude=float(fix.latitude),
                    bearing=float(fix.bearingDeg), speed=float(fix.speed), time=sm.recv_time[source])
    if now >= self.demand_checked:
      self.demand = map_demand(self.params, now)
      try:
        self.vehicle_navi_route_drive = self.params.get_bool('VehicleNaviRouteDrive')
      except UnknownKeyName:
        self.vehicle_navi_route_drive = False  # the knob is registered by the tuning/params stage
      token = os.environ.get('MAPBOX_TOKEN') or self.params.get('MapboxPublicKey') or ''
      if isinstance(token, bytes):
        token = token.decode('utf-8')
      if token != self.mapbox_token or (self.renderer is not None and now - self.archive_created >= ARCHIVE_MAX_AGE):
        self.close()
        self.synthesizer.reset()  # cp resets the synthesizer with the archive
        self.retry_at = self.next_render = 0.
        self.mapbox_token = token
      self.demand_checked = now + 1.
    fresh_tbt = sm.valid.get('navInstruction', False) and 0 <= now - sm.recv_time['navInstruction'] < 2.
    # Stock-navi TBT (stage 2a/1: carState.vehicleNavi* via carrotManSP, TBT via navInstructionCarrotSP).
    fresh_tbt_stock = (sm.valid.get('navInstructionCarrotSP', False) and
                       0 <= now - sm.recv_time['navInstructionCarrotSP'] < 2.)
    self.stock_navi_mode = stock_navi_map_active(sm, self.tracker, fresh_tbt_stock, self.vehicle_navi_route_drive)
    if not self.stock_navi_mode:
      self.synthesizer.reset()
    ready = self.demand and (self.tracker is not None or self.stock_navi_mode) and gps is not None and \
      (fresh_tbt if self.tracker is not None else fresh_tbt_stock)
    # Probe the road graph for the imminent turn angle even with no map consumer (cp mapsd.py:143-161).
    if self.stock_navi_mode and not ready and gps is not None and now >= self.next_turn_probe and now >= self.retry_at:
      self.next_turn_probe = now + TURN_PROBE_INTERVAL_S
      try:
        if self.renderer is None:
          archive = MapboxTiles(self.mapbox_token) if self.mapbox_token else PMTiles(RemoteTiles())
          self.archive_created = now
          self.renderer = MapRenderer(archive)
        self.synthesizer.synthesize(gps, sm['navInstructionCarrotSP'], self.renderer, now=now)
      except (OSError, ValueError, RuntimeError):
        cloudlog.warning('mapsd: stock-navi turn probe map unavailable; retry in 30 seconds')
        self.close()  # a changed archive needs a fresh reader
        self.retry_at = time.monotonic() + 30.
    self._write_navi_status()
    # Between renders the last frame is replayed unchanged (same timestamp), so the
    # consumer's freshness gate keeps passing; a lost route/fix publishes black instead.
    if now < self.next_render and not (self.was_ready and not ready):
      return self.frame, self.timestamp
    started, cpu_started = time.monotonic(), time.process_time()
    image = np.zeros((SIZE, SIZE), dtype=np.uint8)
    valid = False
    tbt_fresh = fresh_tbt if self.tracker is not None else fresh_tbt_stock
    reason = ('idle' if not self.demand else
              'route' if (self.tracker is None and not self.stock_navi_mode) else
              'position' if gps is None else 'instruction' if not tbt_fresh else 'tiles')
    try:
      if ready and now >= self.retry_at:
        if self.renderer is None:
          archive = MapboxTiles(self.mapbox_token) if self.mapbox_token else PMTiles(RemoteTiles())
          self.archive_created = now
          self.renderer = MapRenderer(archive)
        if self.tracker is not None:
          pose = self.tracker.snap(gps.longitude, gps.latitude)
          render_route = self.route
        else:
          synthesized = self.synthesizer.synthesize(gps, sm['navInstructionCarrotSP'], self.renderer, now=started)
          render_route, pose = synthesized if synthesized is not None else (None, None)
        # Fetch only the current view; do not prefetch a whole route (resolves the old prefetch TODO cp-style).
        if pose is not None and render_route is not None:
          image, valid = self.renderer.render(pose[0], pose[1], pose[2], render_route)
        reason = 'ready' if valid else 'route_match' if (self.tracker is None and pose is None) else 'tiles'
    except (OSError, ValueError, RuntimeError):
      cloudlog.warning('mapsd: map unavailable; retry in 30 seconds')
      self.close()  # a changed archive needs a fresh reader
      self.retry_at = time.monotonic() + 30.
    finished = time.monotonic()
    if finished - started >= .5:
      image.fill(0)
      valid = False
      reason = 'slow'
    cpu = time.process_time() - cpu_started
    self.next_render = finished + (render_interval(cpu) if valid else max(1., render_interval(cpu)))
    self.diagnostics.record(render_ms=(finished - started) * 1000, cpu_ms=cpu * 1000,
                            context={'map_valid': valid, 'route_points': len(self.route),
                                     'interval': render_interval(cpu), 'reason': reason,
                                     'stock_navi_route': self.stock_navi_mode,
                                     'synth_failure': self.synthesizer.last_failure if self.stock_navi_mode else None})
    if valid:
      self.frame, self.timestamp = image, sm.logMonoTime[source]
    else:
      self.frame, self.timestamp = np.zeros((SIZE, SIZE), dtype=np.uint8), 0
    if finished >= self.next_preview:
      write_preview(self.frame, reason=reason)
      self.next_preview = finished + .5
    self.was_ready = ready
    self._write_navi_status()
    return self.frame, self.timestamp

  def _write_navi_status(self):
    """Publish synthesizer ramp/turn status changes (cp mapsd.py:229-236); writes clear them off stock-navi mode."""
    turn_status = self.synthesizer.turn_status if self.stock_navi_mode else None
    if turn_status != self.last_turn_status:
      write_turn_status(turn_status)
      self.last_turn_status = turn_status
    ramp_status = self.synthesizer.ramp_status if self.stock_navi_mode else None
    if ramp_status != self.last_ramp_status:
      write_ramp_status(ramp_status)
      self.last_ramp_status = ramp_status

  def close(self):
    if self.renderer is not None:
      self.renderer.archive.close()
    self.renderer = None


def main():
  # Auxiliary work shares only the little cores. Never compete at FIFO priority
  # with camera/control, radar, driving model or DM on cores 4..7.
  if hasattr(os, 'sched_setaffinity'):
    os.sched_setscheduler(0, os.SCHED_OTHER, os.sched_param(0))
    allowed = os.sched_getaffinity(0) & {0, 1, 2, 3}
    if allowed:
      os.sched_setaffinity(0, allowed)
    os.nice(15)
  rk = Ratekeeper(10., print_delay_threshold=None)
  sm = messaging.SubMaster(['gpsLocation', 'gpsLocationExternal', 'navRoute', 'navInstruction',
                            'carrotManSP', 'carrotNaviSP', 'navInstructionCarrotSP', 'carState'])
  server = VisionIpcServer('mapsd')
  server.create_buffers_with_sizes(VisionStreamType.VISION_STREAM_MAP, 4, SIZE, SIZE, SIZE * SIZE, SIZE, SIZE * SIZE)
  server.start_listener()
  mapsd = MapsD()
  try:
    while True:
      sm.update(0)
      image, timestamp = mapsd.update(sm)
      server.send(VisionStreamType.VISION_STREAM_MAP, image.tobytes(), rk.frame, timestamp, time.monotonic_ns())
      rk.keep_time()
  finally:
    mapsd.close()


if __name__ == '__main__':
  main()
