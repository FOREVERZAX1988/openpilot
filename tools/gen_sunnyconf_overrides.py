#!/usr/bin/env python3
"""Generate sunnyconf/daemon/config/schema_overrides.json from the fork's carrot catalog.

The sunnyconf daemon derives its settings menu from sunnypilot/sunnylink/settings_ui.json
(the SDUI) plus config/schema_overrides.json. This fork's ~400 carrot params live in
openpilot/sunnypilot/carrot_settings_sp.json (the 7000 web catalog, which already carries
Chinese titles/descriptions and a menu tree) — not in the SDUI. This script converts that
catalog into daemon overrides so the sunnyconf app renders the same panels with the same
Chinese labels, without hand-maintaining a second copy.

Mapping:
  - one group per top menu (DRIVING/VEHICLE/DISPLAY/SYSTEM/SUNNYPILOT) with zh titles;
    groups get explicit "order" so they sort after the SDUI panels (schema_gen checks
    overrides["groups"][gid]["order"] first).
  - each param: title=ctitle, description=cdescr (English fallbacks), section=leaf group
    zh label, section_description=parent group zh label (or the top menu), and the numeric
    domain (min/max/step/unit/default) + enum options straight from the catalog.
  - params not registered in common/params_keys.h are skipped (schema_gen drops them anyway).

Usage:  python tools/gen_sunnyconf_overrides.py   (from the repo root)
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "openpilot" / "sunnypilot" / "carrot_settings_sp.json"
PARAMS_KEYS = ROOT / "openpilot" / "common" / "params_keys.h"
OUT = ROOT / "openpilot" / "sunnyconf" / "daemon" / "config" / "schema_overrides_fork.json"

# top menu id -> daemon group id (must not collide with SDUI panel ids) + zh title
GROUPS = {
  "DRIVING": ("carrot-drive", "驾驶控制"),
  "VEHICLE": ("carrot-vehicle", "车辆与硬件"),
  "DISPLAY": ("carrot-display", "显示"),
  "SYSTEM": ("carrot-system", "系统"),
  "SUNNYPILOT": ("carrot-sp", "Carrot 扩展"),
}
# sort after every SDUI panel (SDUI panels have explicit small orders)
GROUP_BASE_ORDER = 100


def _header_keys() -> set:
  import re
  entry = re.compile(r'\{\s*"(\w+)"\s*,\s*\{[^}]*\}\s*\}')
  return set(entry.findall(PARAMS_KEYS.read_text(encoding="utf-8", errors="replace")))


def _menu_paths(menu):
  """yield (top_menu, [chain of group dicts]) for every leaf group."""
  for top in menu:
    def walk(groups, chain):
      for g in groups:
        subs = g.get("groups") or []
        if subs:
          yield from walk(subs, chain + [g])
        elif g.get("params"):
          yield top, chain + [g]
    yield from walk(top.get("groups") or [], [])


def _sdui_keys() -> set:
  """Keys already covered by the fork's SDUI (settings_ui.json) — they render in their own
  panels with curated placement; overriding their group would reshuffle the stock panels."""
  import re
  sdui = ROOT / "openpilot" / "sunnypilot" / "sunnylink" / "settings_ui.json"
  try:
    data = json.loads(sdui.read_text(encoding="utf-8"))
  except (OSError, json.JSONDecodeError):
    return set()
  keys = set()

  def walk(node):
    for it in node.get("items") or []:
      if isinstance(it.get("key"), str):
        keys.add(it["key"])
    for sec in node.get("sections") or []:
      walk(sec)
    for sp in node.get("sub_panels") or []:
      walk(sp)

  for panel in data.get("panels") or []:
    walk(panel)
  for spec in (data.get("vehicle_settings") or {}).values():
    if isinstance(spec, dict):
      walk(spec)
  return keys


def main():
  catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
  registered = _header_keys()
  sdui_keys = _sdui_keys()

  # param name -> (top menu, leaf chain)
  where = {}
  for top, chain in _menu_paths(catalog.get("menu", [])):
    for name in chain[-1].get("params", []):
      # first occurrence wins (a param listed twice keeps its first menu position)
      where.setdefault(name, (top, chain))

  ov_groups = {}
  ov_params = {}
  skipped = []
  order = 0
  for p in catalog.get("params", []):
    name = p.get("name")
    if not name:
      continue
    if name not in registered:
      skipped.append(name)
      continue
    if name in sdui_keys:
      skipped.append(name + " (already in SDUI)")
      continue
    if name not in where:
      skipped.append(name + " (no menu slot)")
      continue
    top, chain = where[name]
    gid, gtitle = GROUPS[top["id"]]
    if gid not in ov_groups:
      ov_groups[gid] = {"title": gtitle, "order": GROUP_BASE_ORDER + list(GROUPS).index(top["id"]),
                        "description": top.get("zh", "")}
      ov_groups[gid]["description"] = ""
    order += 1
    leaf = chain[-1]
    parent = chain[-2] if len(chain) >= 2 else top

    entry = {
      "group": gid,
      "title": p.get("ctitle") or p.get("etitle") or p.get("title") or name,
      "description": p.get("cdescr") or p.get("edescr") or p.get("descr") or "",
      "section": leaf.get("zh") or leaf.get("en") or "",
      "section_description": parent.get("zh") or parent.get("en") or "",
      "order": order,
    }
    if p.get("min") is not None:
      entry["min"] = p["min"]
    if p.get("max") is not None:
      entry["max"] = p["max"]
    if p.get("default") is not None:
      entry["default"] = p["default"]
    if p.get("display_unit"):
      entry["unit"] = str(p["display_unit"])
    opts = p.get("options")
    if opts:
      norm = []
      for o in opts:
        if isinstance(o, dict) and "value" in o:
          norm.append([str(o["value"]), str(o.get("label", o.get("zh", o.get("en", o["value"]))))])
        elif isinstance(o, (list, tuple)) and len(o) >= 2:
          norm.append([str(o[0]), str(o[1])])
      if norm:
        entry["type"] = "enum"
        entry["options"] = norm
    # ranged scalars: omit "type" — the registry token (INT/FLOAT) resolves int vs float.
    # "number" is not a valid schema type (contract: bool/enum/float/int/string).
    ov_params[name] = entry

  # Write ONLY the generated carrot entries to the dedicated fork file. The daemon merges it under
  # the shipped schema_overrides.json (schema_gen._load_overrides), so regenerating is fully
  # idempotent and the upstream-curated fixes are never touched.
  out = {"groups": ov_groups, "params": ov_params}
  OUT.parent.mkdir(parents=True, exist_ok=True)
  OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
  print(f"wrote {OUT}: {len(ov_params)} params in {len(ov_groups)} groups; skipped {len(skipped)}")
  if "--verbose" in sys.argv:
    for s in skipped:
      print("  skip:", s)


if __name__ == "__main__":
  main()
