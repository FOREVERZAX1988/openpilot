"""Classify each external import as TOPLEVEL (module scope) vs LAZY (inside function)."""
import os, re, json, collections

SRC = "E:/StarPilot/openpilot/starpilot/flm"
IMPORT_RE = re.compile(r"^\s*(?:from\s+([\w.]+)\s+import\s+(.+)|import\s+([\w.]+))")

MISSING_SP = {
    "openpilot.starpilot.aol.runtime", "openpilot.starpilot.aol.transport_pause",
    "openpilot.starpilot.aol.wire",
    "openpilot.starpilot.drive_state.evidence", "openpilot.starpilot.drive_state.owner",
    "openpilot.starpilot.galaxy.drive_analysis", "openpilot.starpilot.galaxy.drive_history",
    "openpilot.starpilot.storage", "openpilot.starpilot.vehicle_preferences",
    "openpilot.starpilot.lateral.bolt_policy", "openpilot.starpilot.lateral.delay_preferences",
    "openpilot.starpilot.lateral.gain_runtime", "openpilot.starpilot.lateral.ioniq6_policy",
    "openpilot.starpilot.lateral.torque_extension", "openpilot.starpilot.lateral.torque_runtime",
}

rows = []
for fn in sorted(f for f in os.listdir(SRC) if f.endswith(".py")):
    src = open(os.path.join(SRC, fn), encoding="utf-8").read()
    # find module-level import lines: those not indented
    toplevel = []
    lazy = []
    for i, line in enumerate(src.splitlines(), 1):
        m = IMPORT_RE.match(line)
        if not m:
            continue
        mod = m.group(1) or m.group(3)
        names = (m.group(2) or "").strip()
        indent = len(line) - len(line.lstrip())
        rec = (i, mod, names)
        if indent == 0:
            toplevel.append(rec)
        else:
            lazy.append(rec)
    miss_t = [r for r in toplevel if r[1] in MISSING_SP]
    miss_l = [r for r in lazy if r[1] in MISSING_SP]
    if miss_t or miss_l:
        rows.append({"file": fn, "toplevel_missing": miss_t, "lazy_missing": miss_l})

print("=== files importing MISSING sp modules ===")
for r in rows:
    tag = "BLOCKED-TOPLEVEL" if r["toplevel_missing"] else "lazy-only"
    print(f"\n{tag}  {r['file']}")
    for i, m, n in r["toplevel_missing"]:
        print(f"    TOPLEVEL L{i}: {m} -> {n[:80]}")
    for i, m, n in r["lazy_missing"]:
        print(f"    lazy     L{i}: {m} -> {n[:80]}")

json.dump(rows, open("E:/sp/tools/flm_port_missing_imports.json", "w"), indent=1)
print(f"\ntotal files touching missing modules: {len(rows)}")
print(f"  hard-blocked (toplevel): {sum(1 for r in rows if r['toplevel_missing'])}")
print(f"  lazy-only: {sum(1 for r in rows if not r['toplevel_missing'])}")
