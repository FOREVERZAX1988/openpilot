"""Version-1 wire codec for the V-ASM camera observation.

StarPilot carried this observation in a custom ``spotMonitorState`` cereal
message (capnp ``Custom.SpotMonitorState`` at Event slot 136, with the
versioned ``Observation`` inside it). This fork's cereal schema has no such
union member, and changing ``openpilot/cereal`` is out of scope for this
port, so the same payload travels as a self-contained JSON document
instead.

The field names, the version number and the semantics are exactly the ones
the capnp struct carried:

  * ``version`` is 1. A payload without it is not a V-ASM observation.
  * ``producerSessionId`` is a 32-hex-digit producer session.
  * ``sequence`` is 0 for a producer reset envelope and >= 1 for a real
    observation.
  * ``modelSha256`` and ``settingsFingerprint`` are the identity of the
    exact model bytes and of the saved settings the observation was made
    under.
  * The two sides are the *display* sides: camera-left appears on
    display-right and vice versa. Each side carries its own source frame
    identity and its own expiry, so a frame from one side can never renew
    the other side's hold.

The codec is intentionally strict: a payload that does not decode into
exactly this shape is rejected, so a malformed document can never be
mistaken for a valid observation.
"""

import json
import math
from typing import Any

VERSION = 1

# The side status values the capnp enum carried.
STATUS_UNKNOWN = "unknown"
STATUS_CLEAR = "clear"
STATUS_WARNING = "warning"
STATUSES = (STATUS_UNKNOWN, STATUS_CLEAR, STATUS_WARNING)

FIELD_NAMES = (
  "version", "producerSessionId", "sequence", "modelSha256", "settingsFingerprint",
  "observedMonoTime", "observedBootTime", "sourceFrameId", "sourceFrameEofBootTime",
  "validUntilBootTime", "left", "right",
)

SIDE_FIELD_NAMES = (
  "status", "confidence", "warning", "sourceFrameId", "sourceFrameEofBootTime",
  "sourceObservedMonoTime", "validUntilBootTime",
)

MAX_PAYLOAD_BYTES = 4096


def _uint(value: Any) -> bool:
  return type(value) is int and 0 <= value <= 0xffffffffffffffff


def _float(value: Any) -> bool:
  return (type(value) is float or type(value) is int) and math.isfinite(value)


def encode_side(status: str, confidence: float, warning: bool, source_frame_id: int,
                eof_boot_ns: int, observed_mono_ns: int, valid_until_boot_ns: int) -> dict[str, Any]:
  """Build one display side."""
  if status not in STATUSES:
    raise ValueError("Unknown V-ASM side status")
  if not _float(confidence) or not 0.0 <= confidence <= 1.0:
    raise ValueError("Invalid V-ASM side confidence")
  if type(warning) is not bool:
    raise ValueError("Invalid V-ASM side warning")
  for value in (source_frame_id, eof_boot_ns, observed_mono_ns, valid_until_boot_ns):
    if not _uint(value):
      raise ValueError("Invalid V-ASM side timestamp")
  return {
    "status": status,
    "confidence": float(confidence),
    "warning": warning,
    "sourceFrameId": source_frame_id,
    "sourceFrameEofBootTime": eof_boot_ns,
    "sourceObservedMonoTime": observed_mono_ns,
    "validUntilBootTime": valid_until_boot_ns,
  }


def encode_observation(*, session: str, sequence: int, model_sha256: str, settings_fingerprint: str,
                       observed_mono_ns: int, observed_boot_ns: int, source_frame_id: int,
                       source_eof_boot_ns: int, valid_until_boot_ns: int,
                       left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
  """Build the whole version-1 observation document."""
  if type(session) is not str or not session:
    raise ValueError("Invalid V-ASM producer session")
  if type(sequence) is not int or sequence < 0:
    raise ValueError("Invalid V-ASM sequence")
  for value in (observed_mono_ns, observed_boot_ns, source_frame_id, source_eof_boot_ns, valid_until_boot_ns):
    if not _uint(value):
      raise ValueError("Invalid V-ASM observation timestamp")
  if set(left) != set(SIDE_FIELD_NAMES) or set(right) != set(SIDE_FIELD_NAMES):
    raise ValueError("Invalid V-ASM side fields")
  return {
    "version": VERSION,
    "producerSessionId": session,
    "sequence": sequence,
    "modelSha256": model_sha256,
    "settingsFingerprint": settings_fingerprint,
    "observedMonoTime": observed_mono_ns,
    "observedBootTime": observed_boot_ns,
    "sourceFrameId": source_frame_id,
    "sourceFrameEofBootTime": source_eof_boot_ns,
    "validUntilBootTime": valid_until_boot_ns,
    "left": dict(left),
    "right": dict(right),
  }


def decode(raw: bytes | str) -> dict[str, Any] | None:
  """Decode one payload; None when it is not a valid version-1 observation."""
  if type(raw) is bytes:
    if len(raw) > MAX_PAYLOAD_BYTES:
      return None
    try:
      raw = raw.decode("utf-8")
    except UnicodeDecodeError:
      return None
  elif type(raw) is not str:
    return None
  try:
    value = json.loads(raw)
  except (ValueError, TypeError):
    return None
  if type(value) is not dict or set(value) != set(FIELD_NAMES):
    return None
  if type(value["version"]) is not int or value["version"] != VERSION:
    return None
  for name in ("producerSessionId", "modelSha256", "settingsFingerprint"):
    if type(value[name]) is not str:
      return None
  for name in ("sequence", "observedMonoTime", "observedBootTime", "sourceFrameId",
               "sourceFrameEofBootTime", "validUntilBootTime"):
    if not _uint(value[name]):
      return None
  for name in ("left", "right"):
    side = value[name]
    if type(side) is not dict or set(side) != set(SIDE_FIELD_NAMES):
      return None
    if side["status"] not in STATUSES:
      return None
    if not _float(side["confidence"]) or not 0.0 <= side["confidence"] <= 1.0:
      return None
    if type(side["warning"]) is not bool:
      return None
    for stamp in ("sourceFrameId", "sourceFrameEofBootTime", "sourceObservedMonoTime", "validUntilBootTime"):
      if not _uint(side[stamp]):
        return None
  return value


def dumps(payload: dict[str, Any]) -> bytes:
  """Serialize one observation into its canonical wire bytes."""
  raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
  if len(raw) > MAX_PAYLOAD_BYTES:
    raise ValueError("Oversized V-ASM observation")
  return raw
