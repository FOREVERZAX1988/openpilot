"""Paired MONOTONIC/BOOTTIME clock sampling for the V-ASM producer.

Ported from StarPilot ``starpilot/speed_limits/vision/observation.py``
(``clock_pair_ns``), which this fork has no equivalent of: sunnypilot keeps
its vision daemons in ``openpilot/sunnypilot/system/`` and none of them needs
a boot-domain clock pair.

The camera's end-of-frame stamp lives in the BOOTTIME domain (camerad writes
it that way), while the process clock is MONOTONIC. The two differ by the time
the device spent suspended, so the producer needs a fresh (mono, boot) pair to
convert a camera stamp into the MONOTONIC domain and to notice a resume when
the offset jumps.

Sampling is deliberately rejected when it takes longer than
``MAX_PAIR_SKEW_NS``: a pair whose two MONOTONIC reads straddle a long
scheduling gap is not a trustworthy conversion, and the producer answers
"stale" rather than guessing.
"""

import time

MAX_PAIR_SKEW_NS = 5_000_000


def clock_pair_ns() -> tuple[int, int] | None:
  """Sample MONOTONIC around BOOTTIME; retry one overlong sampling window."""
  # CLOCK_BOOTTIME is the camera's end-of-frame domain. A host without it
  # (Windows dev machine) has no boot domain, so both halves fall back to
  # MONOTONIC: the offset between them is then zero, which is consistent
  # and keeps the resume detection meaningful (a suspend that shifts
  # MONOTONIC relative to a real BOOTTIME still shows up as a jump).
  boot_clock = getattr(time, "CLOCK_BOOTTIME", None)
  if boot_clock is None:
    boot_clock = getattr(time, "CLOCK_MONOTONIC", None)
  if boot_clock is None:
    # A host that exposes neither clock id (Windows): both halves are the
    # monotonic clock, so the pair carries no independent boot information.
    # Returning None keeps the producer fail-closed (it reports "stale")
    # rather than pretending the boot domain is known.
    return None
  for _ in range(2):
    before = time.monotonic_ns()
    boot = time.clock_gettime_ns(boot_clock)
    after = time.monotonic_ns()
    elapsed = after - before
    if 0 <= elapsed <= MAX_PAIR_SKEW_NS:
      return (before + after) // 2, boot
    if elapsed < 0:
      return None
  return None
