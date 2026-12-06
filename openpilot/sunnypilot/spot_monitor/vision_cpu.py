"""Little-core placement shared by the optional V-ASM vision inference process.

Ported from StarPilot ``starpilot/vision_cpu.py``.

This fork has no separate speed-limit-vision core budget: the carrot xiaoge
blind-spot stack owns the shared vision cores and the sunnypilot
speed-limit-vision daemon pins ``[0, 1, 2]`` (``SPEED_LIMIT_VISION_AFFINITY_CORES``)
while its coexistence mode pins ``[0, 1]``. The V-ASM producer therefore stays
on the same little cores and never takes a core away from another owner:
``LITTLE_CORES`` is the idle set, ``VASM_WITH_VISION`` is the set kept when a
cooperating vision owner is active and this producer must not share its cores.

The values mirror the daemon's own constants so the two owners cannot
disagree about which cores are busy.
"""

# Idle little cores: used when no other vision owner is active.
LITTLE_CORES = (0, 1, 2)

# Kept when a cooperating vision owner is active: this producer drops to the
# core the other owner does not use (see sunnypilot/system/speed_limit_vision.py
# SPEED_LIMIT_VISION_AFFINITY_CORES = [0, 1, 2] and
# SPEED_LIMIT_VISION_COEXISTENCE_AFFINITY_CORES = [0, 1]).
VASM_WITH_VISION = (2,)

# The complementary set: the other vision owner takes these while this
# producer is resident.
VISION_WITH_VASM = (0, 1)
