"""Stage 2b unit tests for the ported VehicleNaviRouteSynthesizer support code.

Full tile-graph synthesis needs decoded Mapbox tiles, which the Windows test
runner does not fetch; these cover the pure-geometry and status I/O paths
instead: curve extraction (route_curves), ramp-status bookkeeping
(_update_ramp_status), the cp-compatible maneuver parsing, the
sp-RouteTracker pose gate (_RoutePoseTracker.update_pose) and the JSON
ramp/turn status round trip.
"""
import math
import os
import tempfile
from types import SimpleNamespace

import numpy as np

from openpilot.sunnypilot.navigation.vehicle_navi_route import (
  RAMP_CURVE_MAX_RADIUS_M, RAMP_CURVE_MIN_TURN_DEG, RAMP_CURVE_SAMPLE_M, RAMP_CURVE_WINDOW_M,
  GpsPose, VehicleNaviRouteSynthesizer, _extract_primary_maneuver, _RoutePoseTracker,
  read_ramp_status, read_turn_status, route_curves, turn_side, turn_spec,
  write_ramp_status, write_turn_status,
)


def _arc_points(radius: float, total_deg: float, step_m: float = 1.0) -> np.ndarray:
  """ENU polyline (east, north) along a circular arc starting northbound."""
  length = math.radians(total_deg) * radius
  s = np.arange(0.0, length + step_m / 2, step_m)
  theta = s / radius
  return np.column_stack((radius * np.sin(theta), radius * (1.0 - np.cos(theta))))


class TestRouteCurves:
  def test_off_ramp_curve_is_extracted(self):
    # A 90-degree, 40 m radius link-road bend: one apex well inside the window.
    pts = _arc_points(40.0, 90.0)
    curves = route_curves(pts)
    assert len(curves) == 1
    s, radius, apex = curves[0]
    total = float(np.linalg.norm(np.diff(pts, axis=0), axis=1).sum())
    assert 0.0 < s < total
    assert 35.0 < radius < 45.0  # close to the true 40 m radius
    assert np.isfinite(apex).all()

  def test_straight_route_has_no_curves(self):
    pts = np.column_stack((np.arange(0.0, 200.0, 5.0), np.zeros(40)))
    assert route_curves(pts) == []

  def test_gentle_kink_below_min_turn_is_rejected(self):
    # A single 15-degree bend: below RAMP_CURVE_MIN_TURN_DEG, so no curve.
    pts = _arc_points(300.0, 15.0)
    assert route_curves(pts) == []

  def test_too_short_route_has_no_curves(self):
    pts = np.array([[0.0, 0.0], [0.0, 10.0]])
    assert route_curves(pts) == []

  def test_curve_radius_cap(self):
    assert RAMP_CURVE_MAX_RADIUS_M == 600.0
    assert RAMP_CURVE_SAMPLE_M == 5.0 and RAMP_CURVE_WINDOW_M == 30.0
    assert RAMP_CURVE_MIN_TURN_DEG == 25.0


class TestRampStatus:
  def test_update_ramp_status_samples_ahead_curves(self):
    synth = VehicleNaviRouteSynthesizer()
    synth._update_ramp_status([(100.0, 50.0), (200.0, 300.0), (10.0, 40.0)], 80.0, 123.0)
    assert synth.ramp_status == {'mono': 123.0, 'curves': [[20.0, 50.0], [120.0, 300.0]]}

  def test_update_ramp_status_keeps_recently_passed_curves(self):
    synth = VehicleNaviRouteSynthesizer()
    synth._update_ramp_status([(15.0, 60.0), (25.0, 80.0)], 20.0, 5.0)
    assert synth.ramp_status == {'mono': 5.0, 'curves': [[-5.0, 60.0], [5.0, 80.0]]}

  def test_ramp_status_round_trip(self):
    status = {'mono': 42.0, 'curves': [[15.0, 45.0], [60.0, 200.0]]}
    with tempfile.TemporaryDirectory() as tmp:
      path = os.path.join(tmp, 'carrot_navi_ramp.json')
      write_ramp_status(status, path)
      assert read_ramp_status(path) == status
      write_ramp_status(None, path)
      assert read_ramp_status(path) is None  # an empty dict clears the ramp

  def test_turn_status_round_trip(self):
    status = {'type': 'turn', 'modifier': 'right', 'distance': 85.0, 'angle': 42.5, 'mono': 7.0}
    with tempfile.TemporaryDirectory() as tmp:
      path = os.path.join(tmp, 'carrot_navi_turn.json')
      write_turn_status(status, path)
      assert read_turn_status(path) == status
      write_turn_status(None, path)
      assert read_turn_status(path) is None

  def test_read_missing_file_is_none(self):
    assert read_ramp_status(os.path.join(tempfile.gettempdir(), 'no_such_ramp_file.json')) is None


class TestManeuverParsing:
  def test_primary_maneuver_from_flat_fields(self):
    nav = SimpleNamespace(maneuverType='off ramp', maneuverModifier='right', maneuverDistance=120.0)
    assert _extract_primary_maneuver(nav) == ('off ramp', 'right', 120.0)

  def test_primary_maneuver_prefers_all_maneuvers(self):
    nav = SimpleNamespace(
      allManeuvers=[SimpleNamespace(type='fork', modifier='left', distance=60.0)],
      maneuverType='turn', maneuverModifier='right', maneuverDistance=999.0)
    assert _extract_primary_maneuver(nav) == ('fork', 'left', 60.0)

  def test_primary_maneuver_rejects_invalid(self):
    assert _extract_primary_maneuver(None) is None
    nav = SimpleNamespace(maneuverType='invalid', maneuverModifier='', maneuverDistance=10.0)
    assert _extract_primary_maneuver(nav) is None
    nav = SimpleNamespace(maneuverType='turn', maneuverModifier='left', maneuverDistance=float('nan'))
    assert _extract_primary_maneuver(nav) is None

  def test_turn_spec_off_ramp(self):
    spec = turn_spec('off ramp', 'right')
    assert spec is not None and spec.prefer_link
    assert spec.min_angle == 5.0 and spec.max_angle == 110.0 and spec.ideal_angle == 30.0
    assert turn_spec('off ramp', '').prefer_link
    assert turn_spec('off ramp', '') is not None

  def test_turn_spec_ignores_non_maneuvers(self):
    for mtype in ('', 'invalid', 'notification', 'arrive', 'depart'):
      assert turn_spec(mtype, 'right') is None

  def test_turn_side(self):
    assert turn_side('turn', 'right') == 1
    assert turn_side('turn', 'slight left') == -1
    assert turn_side('turn', 'uturn') == 0
    assert turn_side('off ramp', 'right') == 0


class TestRoutePoseTracker:
  ROUTE = np.array([[lon, 0.0] for lon in np.arange(0.0, 0.01, 0.0001)], dtype=np.float64)  # ~1.1 km east

  def test_update_pose_tracks_the_fix(self):
    tracker = _RoutePoseTracker(self.ROUTE)
    pose = tracker.update_pose(0.002, 0.0, advance=0.0, max_distance=50.0)
    assert pose is not None
    lon, lat, bearing = pose
    assert abs(lon - 0.002) < 1e-6 and abs(lat) < 1e-6 and abs(bearing - 90.0) < 1.0

  def test_update_pose_gate_rejects_and_reverts_progress(self):
    tracker = _RoutePoseTracker(self.ROUTE)
    assert tracker.update_pose(0.002, 0.0, max_distance=50.0) is not None
    progress = tracker.progress
    # A fix 500 m off the route must be rejected and the progress rolled back.
    assert tracker.update_pose(0.002, 0.0045, max_distance=50.0) is None
    assert tracker.progress == progress


class TestGpsPose:
  def test_attributes(self):
    gps = GpsPose(longitude=127.0, latitude=37.5, bearing=45.0, speed=20.0, time=100.0)
    assert (gps.longitude, gps.latitude, gps.bearing, gps.speed, gps.time) == (127.0, 37.5, 45.0, 20.0, 100.0)
