"""Determine which flm files are transitively blocked by unported external deps."""
import os, re, collections, json

SRC = "E:/StarPilot/openpilot/starpilot/flm"
IMPORT_RE = re.compile(r"^\s*(?:from\s+([\w.]+)\s+import\s+(.+)|import\s+([\w.]+))")

# external modules that do NOT exist in sp
BLOCKED = {
    "openpilot.starpilot.aol.runtime",
    "openpilot.starpilot.aol.transport_pause",
    "openpilot.starpilot.aol.wire",
    "openpilot.starpilot.drive_state.evidence",
    "openpilot.starpilot.drive_state.owner",
    "openpilot.starpilot.galaxy.drive_analysis",
    "openpilot.starpilot.galaxy.drive_history",
    "openpilot.starpilot.storage",
    "openpilot.starpilot.vehicle_preferences",
    "openpilot.starpilot.lateral.bolt_policy",
    "openpilot.starpilot.lateral.delay_preferences",
    "openpilot.starpilot.lateral.gain_runtime",
    "openpilot.starpilot.lateral.ioniq6_policy",
    "openpilot.starpilot.lateral.torque_extension",
    "openpilot.starpilot.lateral.torque_runtime",
}
# available in sp (mapped)
AVAILABLE = {
    "openpilot.starpilot.lateral.controller_selection",
    "openpilot.starpilot.lateral.bolt_shaping",
    "openpilot.starpilot.lateral.gm_geometry_runtime",
    "openpilot.starpilot.lateral.learning_preferences",
    "openpilot.starpilot.lateral.torque_settings",
    "openpilot.starpilot.lateral.torque_supported",
    "openpilot.starpilot.lateral.torque_tuning",
    "openpilot.starpilot.saved_document",
    "openpilot.starpilot.saved_source",
    "openpilot.starpilot.lateral",
}

files = sorted(f for f in os.listdir(SRC) if f.endswith(".py"))
direct = collections.defaultdict(set)
for fn in files:
    for line in open(os.path.join(SRC, fn), encoding="utf-8"):
        m = IMPORT_RE.match(line)
        if not m:
            continue
        mod = m.group(1) or m.group(3)
        if mod.startswith("openpilot.starpilot.flm."):
            direct[fn].add(mod.rsplit(".", 1)[-1] + ".py")
        elif mod in BLOCKED:
            direct[fn].add("!" + mod)
        elif mod in AVAILABLE:
            direct[fn].add("~" + mod)

# transitive closure over flm-internal edges
ALL = set(files)
def closure(seed):
    seen, stack = set(), list(seed)
    while stack:
        f = stack.pop()
        for d in direct.get(f, ()):
            if d.startswith("~") or d.startswith("!"):
                continue
            if d in ALL and d not in seen:
                seen.add(d)
                stack.append(d)
    return seen

# For each file compute: does it (transitively) reach a blocked module?
blocked_dep = {}
for fn in files:
    for d in direct.get(fn, ()):
        if d.startswith("!"):
            blocked_dep[fn] = d[1:]
            continue
    if fn in blocked_dep:
        continue
    # transitive
    stack = list(direct.get(fn, ()))
    visited = set()
    while stack:
        d = stack.pop()
        if d.startswith("!"):
            blocked_dep[fn] = d[1:]
            break
        if d.startswith("~") or d in visited or d not in ALL:
            continue
        visited.add(d)
        stack.extend(direct.get(d, ()))

clean = [f for f in files if f not in blocked_dep]
dirty = {f: b for f, b in blocked_dep.items()}
print(f"total flm .py files: {len(files)}")
print(f"CLEAN (no blocked dep): {len(clean)}")
print(f"BLOCKED (transitively): {len(dirty)}")
print("\n--- blocked by external module ---")
byext = collections.defaultdict(list)
for f, b in dirty.items():
    byext[b].append(f)
for b in sorted(byext):
    print(f"\n{b}  ({len(byext[b])} files)")
    for f in sorted(byext[b]):
        print(f"    {f}")

# which blocked modules have NO files depending on them
print("\n--- blocked modules never imported by flm/ ---")
used = {b for b in blocked_dep.values()}
for b in sorted(BLOCKED - used):
    print("  ", b)

json.dump({"clean": sorted(clean), "blocked": dirty},
          open("E:/sp/tools/flm_port_blocked.json", "w"), indent=1)
