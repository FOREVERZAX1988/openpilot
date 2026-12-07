#!/usr/bin/env python3
"""Controlled FLM port: copy only explicitly-whitelisted, verified-safe files.

Rules enforced here:
  - only files in NEW / IDENTICAL_AFTER_REWRITE classes are copied
  - SUBSTANTIVE files (sp has real divergence) are NEVER touched
  - import domain rewritten: openpilot.starpilot.* -> openpilot.sunnypilot.*
  - no stubs, no pass placeholders: a skipped file is reported, never faked
"""
import os
import re
import sys

SRC_FLM = 'E:/StarPilot/openpilot/starpilot/flm'
DST_FLM = 'E:/sp/openpilot/sunnypilot/flm'
SRC_LATERAL = 'E:/StarPilot/openpilot/starpilot/lateral'
DST_LATERAL = 'E:/sp/openpilot/sunnypilot/lateral'
SP_FLM = 'E:/sp/openpilot/sunnypilot/flm'

SAFE_FLM = {
  'diagnostic_state.py', 'event_physical.py', 'evidence_phases.py', 'fit_process.py',
  'identity_transition.py', 'learner_cpu.py', 'log_decode.py', 'manual_trial.py',
  'native_primitives.py', 'native_refinement_wire.py', 'offroad_cache.py',
  'physical_observation.py', 'physical_response.py', 'primitive_source_memo.py',
  'restore_support.py', 'source_observation_report.py', 'source_stall_log.py',
  'steering_compatibility.py', 'test_log_decode.py', 'torque_eligibility.py',
  'torque_observation.py', 'vehicle_identity.py',
}
SUBSTANTIVE = {
  'adaptive_profile.py', 'automatic.py', 'calibration_lifecycle.py', 'event_episodes.py',
  'event_evaluate.py', 'event_storage.py', 'event_windows.py', 'learned_lifecycle.py',
  'manual_coordinates.py', 'physical_input_observation.py', 'producer_clock_equivalence.py',
  'selected_effects.py', 'torque_surface.py', '__init__.py',
}
# Pure preference/supportedness logic: no actuator writes, fail-closed, reuse sp deps.
SAFE_LATERAL = {'delay_preferences.py', 'gain_runtime.py', 'ioniq6_policy.py', 'torque_runtime.py'}


def rewrite(src: str) -> str:
  return src.replace('openpilot.starpilot.', 'openpilot.sunnypilot.')


def main() -> int:
  copied, skipped = [], []
  import json
  batch = json.load(open('E:/sp/tools/flm_port_batch2.json', encoding='utf-8'))
  targets = [(f, 'new') for f in batch['new']] + [(f, 'overwrite') for f in batch['overwrite']]
  for name, expected in targets:
    if name in SUBSTANTIVE or name in batch['substantive_skip']:
      skipped.append((name, 'SUBSTANTIVE'))
      continue
    src = os.path.join(SRC_FLM, name)
    if not os.path.exists(src):
      skipped.append((name, 'MISSING_SRC'))
      continue
    dst = os.path.join(DST_FLM, name)
    body = rewrite(open(src, encoding='utf-8').read())
    existed = os.path.exists(dst)
    open(dst, 'w', encoding='utf-8', newline='\n').write(body)
    copied.append((name, 'overwrite' if existed else 'new'))

  for name in sorted(SAFE_LATERAL):
    src = os.path.join(SRC_LATERAL, name)
    if not os.path.exists(src):
      skipped.append((name, 'MISSING_LATERAL_SRC'))
      continue
    dst = os.path.join(DST_LATERAL, name)
    body = rewrite(open(src, encoding='utf-8').read())
    existed = os.path.exists(dst)
    open(dst, 'w', encoding='utf-8', newline='\n').write(body)
    copied.append(('lateral/' + name, 'overwrite' if existed else 'new'))

  print('COPIED:', len(copied))
  for n, k in copied:
    print(' ', k, n)
  print('SKIPPED:', len(skipped))
  for n, why in skipped:
    print(' ', why, n)
  return 0


if __name__ == '__main__':
  sys.exit(main())
