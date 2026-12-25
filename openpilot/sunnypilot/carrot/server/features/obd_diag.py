"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
"""Carrot Web > Tools > OBD diagnostics (beta): HTTP front of obdd's file queue.

Ported from CarrotPilot `features/obd_diag.py`. obdd owns the BLE dongle (one central
only), so this never opens it: requests go to DIAG_DIR and obdd answers between its
polls. Allowed requests (reads only) are diag.check()-ed here and again in obdd/Elm.

This fork does not ship the `selfdrive/carrot/obd` stack yet, so the module imports
`diag` defensively: both routes still answer (with a clear "stack not available"
message and an empty ECU list) instead of 500-ing, so the panel page renders and
explains itself, exactly like a device with no dongle picked.
"""
import asyncio
import json
import os
import secrets
import time
from urllib.parse import urlsplit

from aiohttp import web

try:
  from openpilot.selfdrive.carrot.obd import diag
  HAS_OBD = True
except Exception:  # pragma: no cover - the obd stack is absent on this fork
  diag = None
  HAS_OBD = False

from ..services.params import HAS_PARAMS, Params

LIVE_STALE_S = 5.
TIMEOUT_S = 20.
LOCK = web.AppKey('obd_diag_lock', asyncio.Lock)
NOT_AVAILABLE = 'OBD diagnostics stack is not available in this fork'
META = ({
  'ecus': [{'ecu': '%03X' % a, 'name': n, 'desc': d, 'dids': ['%04X' % x for x in diag.DIDS.get(a, ())]}
           for a, (n, d) in diag.ECUS.items()],
  'ident': {'%04X' % k: v for k, v in diag.IDENT_DIDS.items()},
  'quickIdent': ['%04X' % k for k in diag.QUICK_DIDS],
  'mode01Ecu': '%03X' % diag.MODE01_ECU,
} if HAS_OBD else {
  'ecus': [], 'ident': {}, 'quickIdent': [], 'mode01Ecu': None,
})


def read_json(path, default):
  try:
    with open(path, encoding='utf-8') as f:
      return json.load(f)
  except (OSError, ValueError):
    return default


def write_json(path, obj):
  tmp = f'{path}.tmp'
  with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(obj, f, ensure_ascii=False)
  os.replace(tmp, path)


def parse_ecu(value):
  if not HAS_OBD:
    return None
  try:
    ecu = int(str(value), 16)
  except (TypeError, ValueError):
    return None
  return ecu if ecu in diag.ECUS else None


def guard(request):
  origin = request.headers.get('Origin')
  if (origin and urlsplit(origin).netloc != request.host) or request.headers.get('Sec-Fetch-Site') == 'cross-site':
    raise web.HTTPForbidden(text='same-origin requests only')


def state():
  enabled = onroad = False
  if HAS_PARAMS:
    try:
      params = Params()
      enabled, onroad = bool(params.get('ObdBleAddress')), bool(params.get_bool('IsOnroad'))  # a dongle picked = OBD on
    except Exception:
      pass
  live = read_json(os.path.join(diag.DIAG_DIR, 'live.json'), {}) if HAS_OBD else {}
  stamp = live.get('time') if isinstance(live, dict) else None
  running = HAS_OBD and isinstance(stamp, (int, float)) and 0 <= time.time() - stamp < LIVE_STALE_S  # noqa: TID251 obdd writes wall time
  message = (NOT_AVAILABLE if not HAS_OBD else
             '도구 › 블루투스 연결에서 동글을 "OBD2 동글로 사용"으로 고르세요' if not enabled else
             '시동을 켜세요' if not onroad else 'obdd 시작 대기 중')
  return {'enabled': enabled, 'onroad': onroad, 'running': running, 'message': message, 'live': live if running else {}}


async def ask(ecu, req, timeout=TIMEOUT_S):
  """Queue one request for obdd and wait for its result (+ 'decoded' when diag.decode() knows the reply)."""
  diag.check(ecu, req)
  s = state()
  if not s['running']:
    raise web.HTTPConflict(text=s['message'])
  rid = '%016x%s' % (time.time_ns(), secrets.token_hex(2))  # sortable: obdd serves the oldest first
  req_path, res_path = (os.path.join(diag.DIAG_DIR, f'{kind}_{rid}.json') for kind in ('req', 'res'))
  write_json(req_path, {'ecu': ecu, 'req': req})
  end = time.monotonic() + timeout
  while (res := read_json(res_path, None)) is None:
    if time.monotonic() > end:
      try:
        os.unlink(req_path)
      except FileNotFoundError:  # obdd already took it: a late result file stays in /dev/shm (tiny)
        pass
      raise web.HTTPGatewayTimeout(text='obdd 응답 시간 초과')
    await asyncio.sleep(0.1)
  os.unlink(res_path)
  if res.get('ok'):
    res['decoded'] = diag.decode(ecu, req, bytes.fromhex(res.get('hex', '')))
  return res


async def live(request):
  # The watch heartbeat changes which ECU the dongle polls.
  guard(request)
  ecu = parse_ecu(request.query.get('watch'))
  s = state()
  watch = os.path.join(diag.DIAG_DIR, 'watch.json') if HAS_OBD else None
  if s['running'] and ecu in diag.DIDS:
    write_json(watch, {'ecu': ecu})  # heartbeat: obdd drops it after obdd.WATCH_TTL_S without a rewrite
    dids = s['live'].get('dids', {})
    rows = []
    for did in diag.DIDS[ecu]:
      hx, age = dids.get('%03X:%04X' % (ecu, did), (None, None))
      decoded = diag.decode(ecu, '22%04X' % did, bytes.fromhex(hx)) if hx else None
      rows.append({'did': '%04X' % did, 'hex': hx, 'age': age, 'decoded': decoded})
    s['ecuData'] = rows
  elif watch is not None:
    try:
      os.unlink(watch)
    except OSError:
      pass
  s['live'].pop('dids', None)
  s['meta'] = META
  return web.json_response(s)


async def body_of(request):
  guard(request)
  try:
    body = await request.json()
  except Exception:
    raise web.HTTPBadRequest(text='invalid json') from None
  if not isinstance(body, dict):
    raise web.HTTPBadRequest(text='object required')
  return body


async def request_one(request):
  if not HAS_OBD:
    raise web.HTTPNotImplemented(text=NOT_AVAILABLE)
  body = await body_of(request)
  ecu, req = parse_ecu(body.get('ecu')), str(body.get('req') or '').upper()
  try:
    diag.check(ecu, req)
  except ValueError as e:
    raise web.HTTPBadRequest(text=str(e)) from None
  async with request.app[LOCK]:
    return web.json_response(await ask(ecu, req))


def register(app):
  app[LOCK] = asyncio.Lock()
  app.router.add_get('/api/obd/live', live)
  app.router.add_post('/api/obd/request', request_one)
