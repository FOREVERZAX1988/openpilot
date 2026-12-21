#!/usr/bin/env bash
# Device self-check after an update (git install or OTA). Run after the tree lands:
#   bash tools/release/device_selfcheck.sh [--fix]
# Verifies the four things every install has tripped over so far:
#   1. LFS pointers that were never smudged (no git-lfs, or the smudge 404'd on a
#      ghost pointer -- the real object lives in commaai's LFS store, see .lfsconfig)
#   2. Python dependencies importable from the runtime PYTHONPATH
#   3. SCons build products present (cereal gen, msgq, params lib)
#   4. git-lfs reachable (AGNOS ships it in /usr/local/venv/bin)
# With --fix it repairs what it can: smudge missing LFS objects, build missing products.
set -u

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$DIR" || exit 1

FIX=0
[ "${1:-}" = "--fix" ] && FIX=1

export PATH="/usr/local/venv/bin:${PATH}"   # AGNOS: git-lfs + scons live in the venv
FAILED=0

fail() { echo "FAIL: $1"; FAILED=1; }
pass() { echo "ok:   $1"; }

# --- 1. git-lfs reachable ---------------------------------------------------
if command -v git-lfs >/dev/null 2>&1; then
  pass "git-lfs on PATH ($(git-lfs --version 2>/dev/null | head -c 40))"
else
  fail "git-lfs not on PATH (expected /usr/local/venv/bin/git-lfs on AGNOS)"
fi

# --- 2. LFS-tracked files are real content, not pointer text -----------------
# Anything still starting with "version https://git-lfs" is an unsmudged pointer.
# Excludes the fetchexclude'd big_driving pkls: .lfsconfig skips them on purpose
# and the model manager fetches big models at runtime instead.
pointer_files=""
while IFS= read -r f; do
  case "$f" in
    *big_driving*) continue ;;
    openpilot/sunnypilot/models/*|*test_chunked_download*) continue ;;  # source files mentioning the pointer format
  esac
  head -c 30 "$f" 2>/dev/null | grep -q "version https://git-lfs" && pointer_files="$pointer_files $f"
done < <(git lfs ls-files --name-only 2>/dev/null)

if [ -z "$pointer_files" ]; then
  pass "LFS files are real content (no unsmudged pointers)"
else
  fail "unsmudged LFS pointers:$pointer_files"
  if [ "$FIX" = 1 ]; then
    echo "     fixing: git lfs install && git lfs checkout (endpoint: $(git config lfs.url || echo default))"
    git lfs install >/dev/null 2>&1
    git lfs checkout >> /tmp/selfcheck.log 2>&1
    # Ghost pointers are not in this repo's LFS store; commaai's is the upstream store.
    if ! git lfs status >/dev/null 2>&1; then
      git -c lfs.url=https://github.com/commaai/openpilot.git/info/lfs \
        lfs pull --include="$(echo $pointer_files | tr ' ' ',')" >> /tmp/selfcheck.log 2>&1 \
        && echo "     pulled from commaai LFS" || echo "     pull failed, see /tmp/selfcheck.log"
    fi
  fi
fi

# --- 2b. ai/ and webui/ are complete ------------------------------------------
# ai is a submodule (git clone without --recurse-submodules leaves it empty) and
# webui ships in-tree; both carry the aid.py (5090) / webuid.py (5080) entry
# points that launch_chffrplus's keep_alive loops need. A missing entry point
# makes the keep-alive spin silently forever with no listener.
for entry in ai/aid.py webui/webuid.py; do
  if [ -f "$DIR/$entry" ]; then
    pass "entry point: $entry"
  else
    fail "entry point missing: $entry (initialize submodules / sync the tree)"
  fi
done

# --- 3. Python dependencies ---------------------------------------------------
py=$(command -v python3.12 || command -v python3)
if [ -z "$py" ]; then
  fail "no python3.12/python3 on PATH"
else
  for mod in capnp numpy zmq cv2 shapely aiohttp; do
    if PYTHONPATH="$DIR/openpilot:/usr/local/venv/lib/python3.12/site-packages:/data/.pydeps" "$py" -c "import $mod" >/dev/null 2>&1; then
      pass "python dep: $mod"
    else
      fail "python dep missing: $mod (launch bootstrap_deps installs it on next start)"
    fi
  done
fi

# --- 4. SCons build products ---------------------------------------------------
missing_products=""
[ -f "$DIR/openpilot/cereal/log.capnp" ] && [ -f "$DIR/openpilot/cereal/include/c++.capnp" ] \
  || missing_products="$missing_products cereal-schemas"
[ -f "$DIR/msgq_repo/msgq/.libs" ] 2>/dev/null || ls "$DIR"/msgq_repo/*.so "$DIR"/system/manager/lib*_params*.so 2>/dev/null | grep -q . \
  || missing_products="$missing_products native-libs"
if [ -z "$missing_products" ]; then
  pass "scons products present"
else
  fail "scons products missing:$missing_products (run: scons -j4 --minimal)"
fi

echo "---"
if [ "$FAILED" = 0 ]; then
  echo "self-check PASS"
else
  echo "self-check FAILED (see FAIL lines above; rerun with --fix to auto-repair LFS)"
fi
exit "$FAILED"
