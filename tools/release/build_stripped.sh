#!/usr/bin/env bash
set -ex

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null && pwd)"

SOURCE_DIR="$(git -C "$DIR" rev-parse --show-toplevel)"
if [ -z "$TARGET_DIR" ]; then
  TARGET_DIR="$(mktemp -d)"
fi

# set git identity
source "$DIR/identity.sh"

echo "[-] Setting up target repo T=$SECONDS"

rm -rf "$TARGET_DIR"
mkdir -p "$TARGET_DIR"
cd "$TARGET_DIR"
cp -r "$SOURCE_DIR/.git" "$TARGET_DIR"

echo "[-] setting up stripped branch sync T=$SECONDS"
cd "$TARGET_DIR"

# tmp branch
git checkout --orphan tmp

# remove everything except .git
echo "[-] erasing old sunnypilot T=$SECONDS"
git submodule deinit -f --all
git rm -rf --cached .
find . -maxdepth 1 -not -path './.git' -not -name '.' -not -name '..' -exec rm -rf '{}' \;

# cleanup before the copy
cd $SOURCE_DIR
git clean -xdff
git submodule foreach --recursive git clean -xdff
# Pull only what the release tree actually ships. release_files.py drops every
# openpilot/selfdrive/modeld/models/big_* file (unless INCLUDE_BIG_MODEL), so
# fetching them is wasted work -- and a plain `git lfs pull` over the whole
# tree failed the packaging step whenever one of those objects was missing
# from the mirror. --exclude keeps the pull aligned with the release set.
git lfs pull --exclude="openpilot/selfdrive/modeld/models/big_*"

# do the files copy
echo "[-] copying files T=$SECONDS"
cd "$SOURCE_DIR"
./tools/release/release_files.py | xargs -0 cp -pR --parents -t "$TARGET_DIR" --

# in the directory
cd "$TARGET_DIR"
rm -rf .git/modules/
# Ship the panda firmware binaries untracked, not as tree content. They stay
# tracked in the panda fork (pandad needs them to flash pandas stuck in
# bootstub), but the device rebuilds them from the checked-out panda sources
# whenever an update invalidates them, and that rebuild never matches the
# packaged bytes: a tracked copy shows up as a permanent `modified` in the
# on-device git status and dirties every update cycle (four conflicts on every
# staging sync). The .gitignore this tree carries covers the paths, so the
# first boot rebuilds them like any other build artifact and the updater
# carries the device build into every later update.
rm -f panda/board/obj/bootstub.panda.bin \
      panda/board/obj/bootstub.panda_h7.bin \
      panda/board/obj/panda.bin.signed \
      panda/board/obj/panda_h7.bin.signed

# Release branch must not contain LFS pointers; strip LFS tracking and commit files as regular content.
# release_files.py deliberately excludes .gitattributes from the stripped tree, so it is
# normally absent here; only edit it when a previous step (e.g. setup_lfs with
# INCLUDE_BIG_MODEL) actually created one. A bare `sed` on a missing file aborts under `set -e`.
if [ -f .gitattributes ]; then
  sed -i '/filter=lfs/d' .gitattributes
fi

# Upstream keeps the big models in LFS; a device without git-lfs chunks them instead.
if command -v git-lfs >/dev/null 2>&1; then
  source "$SOURCE_DIR/tools/release/setup_lfs.sh"
else
  find openpilot/selfdrive/modeld/models -name '*.onnx' -size +95M -exec ./openpilot/common/file_chunker.py {} \;
  find openpilot/selfdrive/modeld/models -name '*.pkl' -size +95M -exec ./openpilot/common/file_chunker.py {} \;
fi

# include source commit hash and build date in commit
GIT_HASH=$(git --git-dir="$SOURCE_DIR/.git" rev-parse HEAD)
GIT_COMMIT_DATE=$(git --git-dir="$SOURCE_DIR/.git" show --no-patch --format='%ct %ci' HEAD)
DATETIME=$(date '+%Y-%m-%dT%H:%M:%S')
VERSION=$(cat "$SOURCE_DIR/openpilot/sunnypilot/common/version.h" | awk -F\" '{print $2}')


echo -n "$GIT_HASH" > git_src_commit
echo -n "$GIT_COMMIT_DATE" > git_src_commit_date

echo "[-] committing version $VERSION T=$SECONDS"
# writing larger objects is faster than compressing them on-device
git -c core.compression=0 add -f .
git status
git -c core.compression=0 commit -a -m "sunnypilot v$VERSION release

date: $DATETIME
master commit: $GIT_HASH
"

# should be no submodules or unexpected LFS files
git submodule status
if [ -z "$INCLUDE_BIG_MODEL" ] && [ -n "$(./lfs.py ls-files)" ]; then
  echo "LFS files detected!"
  exit 1
fi

source "$SOURCE_DIR/tools/release/check_file_sizes.sh"

# SKIP_ORIGIN_PUSH=1: 只产出精简树、不推源仓库 origin（release.yaml 仅发布 CNB 时使用）；
# BRANCH 仍会导出，供下游复用分支名。不设置时保持原有行为（BRANCH 非空即推 origin）。
if [ ! -z "$BRANCH" ] && [ "${SKIP_ORIGIN_PUSH:-0}" != "1" ]; then
  echo "[-] Pushing to $BRANCH T=$SECONDS"
  # uploading the larger pack is faster than spending CPU to optimize it
  # The big model is already published to LFS by the source branch.
  GIT_LFS_SKIP_PUSH=1 git -c pack.window=0 -c pack.depth=0 -c pack.compression=0 push -f origin "tmp:$BRANCH"
fi

echo "[-] done T=$SECONDS, ready at $TARGET_DIR"
