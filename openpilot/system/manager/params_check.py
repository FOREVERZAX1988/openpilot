"""Check the native Params registry before trusting a prebuilt checkout."""
import re
from pathlib import Path


PARAMS_HEADER = Path(__file__).resolve().parents[2] / 'common' / 'params_keys.h'
PARAM_TYPES = ('STRING', 'BOOL', 'INT', 'FLOAT', 'TIME', 'JSON', 'BYTES')
# Entries look like {"Key", {FLAGS..., TYPE[, default]}}; quoted defaults may
# contain braces (e.g. "{}"), so allow quoted strings inside the inner braces.
_ENTRY_RE = re.compile(
  r'^\s*\{\s*"([^"]+)"\s*,\s*\{((?:[^"{}]|"(?:\\.|[^"\\])*")*)\}\s*,?\s*\}\s*,?',
  flags=re.MULTILINE,
)
_QUOTED_RE = re.compile(r'"(?:\\.|[^"\\])*"')
_TYPE_RE = re.compile(r'\b(' + '|'.join(PARAM_TYPES) + r')\b')


def _normalize_key(key):
  return key.decode('utf-8') if isinstance(key, bytes) else key


def _parse_header(source: str) -> dict[str, str]:
  # Ignore disabled declarations, including multiline block comments.
  source = re.sub(r'/\*.*?\*/|//[^\n]*', '', source, flags=re.DOTALL)
  expected: dict[str, str] = {}
  for key, attributes in _ENTRY_RE.findall(source):
    # Only the bare type token counts; defaults are quoted string literals.
    match = _TYPE_RE.search(_QUOTED_RE.sub('', attributes))
    if match:
      expected[key] = match.group(1)
  if not expected:
    raise ValueError('No Params keys found in source header')
  return expected


def check_keys(source: str, compiled_keys, compiled_types=None) -> None:
  expected_types = _parse_header(source)
  expected = set(expected_types)
  actual = {_normalize_key(key) for key in compiled_keys}
  if actual != expected:
    raise ValueError(f'Params registry mismatch: missing={sorted(expected - actual)}, obsolete={sorted(actual - expected)}')
  if compiled_types is not None:
    actual_types = {_normalize_key(key): getattr(t, 'name', t) for key, t in compiled_types.items()}
    mismatched = sorted(
      f'{key}: {expected_types[key]}->{actual_types.get(key)}'
      for key in expected if actual_types.get(key) != expected_types[key]
    )
    if mismatched:
      raise ValueError(f'Params registry type mismatch: {", ".join(mismatched)}')


def main() -> int:
  try:
    # Import in this fresh process: the old extension must not stay loaded after
    # SCons rebuilds it. Missing/unloadable bindings also require a rebuild.
    from openpilot.common.params import Params
    p = Params()
    keys = p.all_keys()
    check_keys(PARAMS_HEADER.read_text(encoding='utf-8'), keys,
               {key: p.get_type(key).name for key in keys})
  except Exception as exc:
    print(f'Native Params validation failed: {exc}', flush=True)
    return 1
  return 0


if __name__ == '__main__':
  raise SystemExit(main())
