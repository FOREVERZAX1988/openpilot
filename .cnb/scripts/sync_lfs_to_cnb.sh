#!/usr/bin/env bash
# Sync the LFS objects referenced by master's HEAD into our own CNB LFS server.
#
# Why: git metadata and LFS pointers come from cnb.cool, but a large part of the
# objects still live only in sunnypilot's public HuggingFace LFS store. CNB's
# clone smudges LFS by default, so a missing object fails the checkout (and the
# staging build). Mirroring HEAD's objects into CNB makes clones self-contained
# for mainland-China links that cannot reach huggingface.co.
#
# Design decisions (see .github/workflows/lfs-maintenance.yaml and commit
# badf48e874 for the history):
#   * HEAD only. The full history is ~24 GB and a hosted runner cannot push it
#     in a daily job. A one-time full seed (5880 objects) was already done from
#     a machine that had the objects cached; checkout of old commits may still
#     need HF directly.
#   * Push by explicit OID list (--object-id --stdin), never `push --all`:
#     --all walks all reachable history and fails on any object absent locally.
#   * Two fetch sources. HEAD contains fork-only objects (training PNGs, mici
#     icons) that HF does not have, and upstream objects that our CNB may not
#     have yet. Fetch CNB first (owns the fork-only ones), then HF (best effort:
#     a partial 404 makes `git lfs fetch` exit 2), then verify every target
#     object is present locally before pushing anything.
#   * The three big_driving* objects are served by HuggingFace (verified with
#     the LFS batch API) and are fetched and pushed to CNB like any other
#     object. An earlier revision treated them as ghosts and skipped them;
#     that left them 404 on CNB and broke `git lfs pull` in the packaging
#     step. The release tree still excludes the big_* files themselves
#     (release_files.py), so they never ship in an image.
#   * Credentials: CNB_TOKEN is injected only via GIT_CONFIG_* environment
#     variables so it never lands in .git/config or on the command line. Do not
#     run `git lfs env` or enable xtrace after injection - both echo the token.

set -euo pipefail

: "${CNB_TOKEN:?CNB_TOKEN missing}"
: "${CNB_REPO:?CNB_REPO missing}"

CNB_URL="https://cnb.cool/${CNB_REPO}.git"
HF_URL="${HF_LFS_URL:-https://huggingface.co/sunnypilot/sunnypilot-lfs.git/info/lfs}"
WORK="${WORKDIR:-/tmp/lfs-sync}"

# The three big_* objects below are NOT ghosts: HuggingFace serves all three
# (verified through the LFS batch API -- they come back with download
# actions), only our CNB mirror did not have them yet. An earlier version of
# this script called them ghosts and skipped them, which left them 404 on CNB
# and broke `git lfs pull` in the stripped-tree packaging step. They are
# fetched from HF and pushed to CNB like every other object now; the release
# tree still excludes the big_* files themselves (release_files.py).
BIG_MODEL_OIDS='8891809d3904cdce68359235bfeea8ac853fae4758e20d08a75ccb02c035ab8d
03e239d1ab9775c3e329a181199b0f9e5b0e905c0e891c67e86722827308c879
1e8b4e7be07b2b3040a33c0abdd9798b55514ee9bae2069c9babdec506cdd360'

echo "[lfs-sync] start $(date -u +%FT%TZ)"
rm -rf "$WORK"
GIT_LFS_SKIP_SMUDGE=1 git clone --filter=blob:limit=1k -b master "$CNB_URL" "$WORK"
cd "$WORK"

git config lfs.activitytimeout 120
git config lfs.dialtimeout 30
git config lfs.concurrenttransfers 8
git config lfs.fetchrecentcommitsdays 0
git config lfs.fetchrecentrefsdays 0

# (1) CNB first: this is where fork-only objects (25 OIDs not in sp/master)
# live. Anonymous read needs no token.
echo "[lfs-sync] fetch from CNB (fork-only objects)"
git config lfs.url "$CNB_URL/info/lfs"
for attempt in 1 2 3; do
  echo "[lfs-sync] CNB fetch attempt $attempt"
  if git lfs fetch origin master; then break; fi
  [ "$attempt" -eq 3 ] && { echo "[lfs-sync] FATAL: CNB fetch failed"; exit 1; }
  sleep 30
done

# (2) HF second, best effort: HEAD has ~300 objects; any OID HF does not have
# (fork-only ones) produces a structured 404 and makes fetch exit 2 - that is
# expected, the verification in step (3) is authoritative.
echo "[lfs-sync] fetch from HuggingFace (upstream objects; partial 404 expected)"
git config lfs.url "$HF_URL"
for attempt in 1 2 3; do
  echo "[lfs-sync] HF fetch attempt $attempt"
  git lfs fetch origin master && break || true
  [ "$attempt" -eq 3 ] && echo "[lfs-sync] WARN: HF fetch still partial, continuing to verification"
  sleep 30
done

# (3) Target = every OID HEAD points at, deduplicated. 304 pointer entries
# contain 303 unique OIDs (one OID maps to two paths). The three big_model
# OIDs are included: HF serves them, and CNB needs them for `git lfs pull`
# to succeed in the packaging step.
git lfs ls-files -l HEAD | awk '{sub("sha256:", "", $1); print $1}' | sort -u > "$WORK/target.oids"
target_n=$(wc -l < "$WORK/target.oids")
echo "[lfs-sync] target OIDs: $target_n unique"

missing=0
while read -r oid; do
  obj=".git/lfs/objects/${oid:0:2}/${oid:2:2}/$oid"
  if [ ! -s "$obj" ]; then
    echo "[lfs-sync] MISSING OID $oid"
    missing=$((missing + 1))
  fi
done < "$WORK/target.oids"
if [ "$missing" -ne 0 ]; then
  echo "[lfs-sync] FATAL: $missing objects missing from both CNB and HF"
  exit 1
fi

# (4) Push to CNB. Token only via GIT_CONFIG_* - never write .git/config,
# never print `git lfs env`, never enable xtrace from here on.
export GIT_CONFIG_COUNT=4
export GIT_CONFIG_KEY_0=lfs.url
export GIT_CONFIG_VALUE_0="https://cnb:${CNB_TOKEN}@cnb.cool/${CNB_REPO}.git/info/lfs"
export GIT_CONFIG_KEY_1=lfs.locksverify
export GIT_CONFIG_VALUE_1=false
export GIT_CONFIG_KEY_2=lfs.activitytimeout
export GIT_CONFIG_VALUE_2=120
export GIT_CONFIG_KEY_3=lfs.concurrenttransfers
export GIT_CONFIG_VALUE_3=8
for attempt in 1 2 3; do
  echo "[lfs-sync] CNB push attempt $attempt"
  if git lfs push --object-id origin --stdin < "$WORK/target.oids"; then break; fi
  [ "$attempt" -eq 3 ] && { echo "[lfs-sync] FATAL: CNB push failed"; exit 1; }
  sleep 30
done
echo "[lfs-sync] DONE: $target_n unique objects verified and pushed to CNB"
