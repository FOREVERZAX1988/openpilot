"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
"""eGPU model library/diagnostics/retry endpoints (cp `features/egpu_model.py` parity).

CarrotPilot serves `/api/egpu/model/{library,diagnostics,retry-verification}` off its
big-model download/compile pipeline. This fork has no such pipeline - the eGPU (Chestnut)
is reported through `deviceState.chestnutPresent` + `chestnutState` (see `egpu.py`) - so
the routes are registered with the same paths but answer honestly: the diagnostics route
reports that no saved failure report exists, and the mutating routes refuse with 501
instead of pretending to queue work that nothing will pick up. The web panel hides these
controls (`WEB_CAPABILITIES["egpuCompile"]` is False); the routes exist so clients that
probe the CarrotPilot surface get a structured answer rather than a 404.
"""
import logging

from aiohttp import web

logger = logging.getLogger("openpilot.carrot.server.egpu_model")

NO_PIPELINE_NOTE = "no big-model download/compile pipeline in this fork (eGPU state comes from chestnutState)"


async def api_library(request: web.Request) -> web.Response:
  """cp: POST /api/egpu/model/library - select/retire models from the big-model catalog."""
  try:
    body = await request.json()
  except Exception:
    body = None
  if not isinstance(body, dict) or set(body) != {"action", "model"}:
    return web.json_response({"ok": False, "error": "invalid model action"}, status=400)
  return web.json_response({"ok": False, "error": NO_PIPELINE_NOTE}, status=501)


async def api_diagnostics(_request: web.Request) -> web.Response:
  """cp: GET /api/egpu/model/diagnostics - download the last saved eGPU failure report.

  No failure reports are written here, so the answer is the same 404 cp gives when no
  report matches the active model."""
  return web.json_response({"ok": False, "error": "No matching saved eGPU failure report."}, status=404)


async def api_retry_verification(_request: web.Request) -> web.Response:
  """cp: POST /api/egpu/model/retry-verification - re-verify a rejected precompiled model."""
  return web.json_response({"ok": False, "error": f"retry-verification unavailable: {NO_PIPELINE_NOTE}",
                            "reboot_required": False}, status=501)


def register(app: web.Application) -> None:
  app.router.add_post("/api/egpu/model/library", api_library)
  app.router.add_get("/api/egpu/model/diagnostics", api_diagnostics)
  app.router.add_post("/api/egpu/model/retry-verification", api_retry_verification)
