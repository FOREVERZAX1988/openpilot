"""Scan external (non-flm) imports across StarPilot flm files."""
import os, re, collections, json

SRC = "E:/StarPilot/openpilot/starpilot/flm"

IMPORT_RE = re.compile(r"^\s*(?:from\s+([\w.]+)\s+import\s+(.+)|import\s+([\w.]+))")

ext = collections.defaultdict(list)      # external module -> [file]
internal = collections.defaultdict(list)
rel_imports = collections.Counter()

for fn in sorted(os.listdir(SRC)):
    if not fn.endswith(".py"):
        continue
    path = os.path.join(SRC, fn)
    for i, line in enumerate(open(path, encoding="utf-8"), 1):
        m = IMPORT_RE.match(line)
        if not m:
            continue
        mod = m.group(1) or m.group(3)
        names = m.group(2) or ""
        if mod.startswith("openpilot.starpilot.flm"):
            internal[mod].append((fn, i))
            continue
        if mod.startswith("openpilot.starpilot"):
            ext[mod].append((fn, i, names.strip()))
            continue
        if mod.startswith("openpilot"):
            ext[mod].append((fn, i, names.strip()))
            continue
        if mod.startswith("."):
            rel_imports[mod] += 1
            continue

print("=== EXTERNAL openpilot.* deps used by flm/ ===")
for mod, uses in sorted(ext.items()):
    files = sorted({u[0] for u in uses})
    print(f"\n{mod}   ({len(files)} files)")
    for f in files:
        lines = [u for u in uses if u[0] == f]
        print(f"    {f}: " + "; ".join(f"L{u[1]} {u[2][:70]}" for u in lines))

print("\n=== relative imports ===")
for k, v in rel_imports.most_common():
    print(f"  {k}: {v}")

# starlm -> starlm internal dependency edges
print("\n=== flm-internal import edges (file -> deps) ===")
edges = collections.defaultdict(set)
for mod, uses in internal.items():
    tgt = mod.rsplit(".", 1)[-1]
    for f, i in uses:
        edges[f].add(tgt)
json.dump({k: sorted(v) for k, v in edges.items()},
          open("E:/sp/tools/flm_port_internal_edges.json", "w"), indent=1)
print(f"{len(edges)} files have flm-internal imports")
