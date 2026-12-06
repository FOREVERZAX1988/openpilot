"""FLM port diff analyzer: classify StarPilot flm files vs sp flm files."""
import os, re, sys, difflib, json

SRC = "E:/StarPilot/openpilot/starpilot/flm"
DST = "E:/sp/openpilot/sunnypilot/flm"

def rewrite(text):
    t = text.replace("openpilot.starpilot.", "openpilot.sunnypilot.")
    t = re.sub(r"(?m)^\s*from\s+openpilot\.starpilot\b", "from openpilot.sunnypilot", t)
    t = re.sub(r"(?m)^\s*import\s+openpilot\.starpilot\b", "import openpilot.sunnypilot", t)
    return t

IMPORT_LINE = re.compile(
    r"^\s*(from\s+openpilot\.(starpilot|sunnypilot)[\w.]*\s+import\s+.+|"
    r"import\s+openpilot\.(starpilot|sunnypilot)[\w.]*\s*$|"
    r"from\s+openpilot\.(starpilot|sunnypilot)\s+import\s+.+)")

def is_importish(line):
    s = line.strip()
    if s.startswith("#"):
        return False
    return bool(IMPORT_LINE.match(line))

def analyze(name):
    sp_path = os.path.join(DST, name)
    st_path = os.path.join(SRC, name)
    src = open(st_path, encoding="utf-8").read()
    if not os.path.exists(sp_path):
        return {"name": name, "cls": "NEW", "diffstat": None, "detail": ""}
    dst = open(sp_path, encoding="utf-8").read()
    rw = rewrite(src)
    if rw == dst:
        return {"name": name, "cls": "IDENTICAL_AFTER_REWRITE", "diffstat": (0,0), "detail": ""}
    d = list(difflib.unified_diff(rw.splitlines(), dst.splitlines(),
                                  "starpilot(rewritten)", "sp", lineterm="", n=0))
    changed = [l for l in d if (l.startswith("+") or l.startswith("-"))
               and not l.startswith(("+++", "---"))]
    nonimport = [l for l in changed if not is_importish(l)]
    hunks = sum(1 for l in d if l.startswith("@@"))
    if not nonimport:
        return {"name": name, "cls": "IMPORT_ONLY", "diffstat": (hunks, len(changed)),
                "detail": "only import-statement differences remain"}
    return {"name": name, "cls": "SUBSTANTIVE", "diffstat": (hunks, len(changed)),
            "detail": f"{len(nonimport)} non-import changed lines"}

names = sorted(f for f in os.listdir(SRC) if f.endswith(".py") and f != "__init__.py")
results = [analyze(n) for n in names]
counts = {}
for r in results:
    counts[r["cls"]] = counts.get(r["cls"], 0) + 1

print(f"total top-level .py (excl __init__): {len(results)}")
for k, v in sorted(counts.items()):
    print(f"  {k}: {v}")
print()
for r in results:
    if r["cls"] == "SUBSTANTIVE":
        print(f"SUBSTANTIVE {r['name']}: hunks={r['diffstat'][0]} changedlines={r['diffstat'][1]}")
print()
for r in results:
    if r["cls"] == "NEW":
        print(f"NEW {r['name']}")

json.dump(results, open("E:/sp/tools/flm_port_classification.json", "w", encoding="utf-8"),
          indent=1, ensure_ascii=False)
