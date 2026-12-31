#!/usr/bin/env bash
# openpilot 一键安装/重装脚本（统一版 v2）—— 绕过 AGNOS 安装器 UI，从任意 git 仓库或
# 第三方安装器安装，解析链与 setup 向导（git_installer.build_install_plan）保持一致。
#
# 解析链（目标安装源 TARGET，默认是 Toyota 仓库）：
#   1) "owner/分支" 简写：并行探测各大 git 主机
#        cnb.cool / gitee.com / gitcode.com(.net) / jihulab.com / atomgit.com /
#        codeup.aliyun.com / git.code.tencent.com / gitlvb.teallvbs.xyz /
#        codeberg.org / gitlab.com / gitea.com / bitbucket.org / github.com
#        （github.com 额外走 gh-proxy；最后兜底 gitclone.com 镜像）
#      找到唯一命中即 git clone；都没有则回退 installer.comma.ai/owner/分支
#   2) 完整 git 仓库地址 / 自定义第三方域名：先 git clone（github 直连失败自动走
#      gh-proxy 重试），失败再尝试把该地址当安装器下载；仍失败且能推导出 owner/repo
#      时回退 installer.comma.ai/<owner>/<repo>
#   3) 以上全部走不通：失败并在屏幕/终端列出每一次尝试的原因
#
# 支持的仓库主机（TARGET 填完整地址即可，脚本不关心主机是谁）：
#   github.com / gitlab.com / jihulab.com(极狐) / gitee.com / gitea.com /
#   gitcode.com / atomgit.com / codeup.aliyun.com(云效) / git.code.tencent.com(工蜂) /
#   codeberg.org / bitbucket.org / cnb.cool / 自建仓库（内网 IP / 域名均可）
# gh-proxy 加速仅对 GitHub 生效（含子仓库 insteadOf 重写）；其他主机一律直连。
#
# AGNOS 适配：
#   * 自动识别我们的 AGNOS 21（runit：sv 服务 comma/ssh）与传统 systemd 镜像
#   * 在 AGNOS 21 上安装期间会在设备屏幕弹出中文 loading/进度界面（进度条 + 阶段节点），
#     由 setup zipapp 的 `--install-progress` 模式提供；SSH 断开不影响安装继续
#
# 用法（设备 SSH 可达即可，一条命令完成，不需要先传脚本）：
#   ssh comma@<设备IP> "curl -fsSL https://raw.githubusercontent.com/mouxangithub/openpilot/refs/heads/test/tools/release/install.sh | bash"
#   ssh comma@<设备IP> "curl -fsSL .../install.sh | bash -s -- '"'"'mouxancnb/staging'"'"'"
#   ssh comma@<设备IP> "curl -fsSL .../install.sh | bash -s -- 'https://gitee.com/用户/openpilot.git' '分支名'"
#
# GitHub raw 不可达时，脚本本体走 gh-proxy 反代拉取：
#   ssh comma@<设备IP> "curl -fsSL https://gh-proxy.com/https://raw.githubusercontent.com/mouxangithub/openpilot/refs/heads/test/tools/release/install.sh | bash"
#
# 或 PC 上先落地再管道推送：
#   ssh comma@<设备IP> "bash -s" < tools/release/install.sh
#
# 可选参数/环境变量：
#   第 1 个参数 或 REPO_URL=...  安装源：owner/分支、完整仓库地址、自定义域名
#                                 （都不传则默认 Toyota 仓库 + staging 分支）
#   第 2 个参数 或 BRANCH=...    分支（自定义地址不传则用仓库默认分支）
#   GITHUB_USER=...    SSH 公钥来源（默认 mouxangithub，注入到 GithubSshKeys）
#   GH_PROXY=...       GitHub 反代地址（默认 https://gh-proxy.com，仅 GitHub 生效；
#                     设为 direct 强制直连）
#                      注意：gh-proxy 不代理 LFS batch API，LFS 仍需 GitHub 直连
#
# 脚本跑在设备上（comma 用户）。

DEFAULT_REPO_URL="https://cnb.cool/mouxancnb/openpilot.git"
DEFAULT_BRANCH="staging"

# AGNOS ships git-lfs in /usr/local/venv/bin and symlinks it into git's
# exec-path (/usr/lib/git-core), neither of which is in the default login PATH.
# `git lfs` works but `command -v git-lfs` fails, falsely reporting "git-lfs
# not installed" and aborting the install. Make both locations discoverable.
if command -v git >/dev/null 2>&1; then
  GIT_EXEC_PATH="$(git --exec-path 2>/dev/null || true)"
  [ -n "$GIT_EXEC_PATH" ] && PATH="$PATH:$GIT_EXEC_PATH"
fi
PATH="$PATH:/usr/local/venv/bin"
export PATH

TARGET="${1:-}"
ARG_BRANCH="${2:-}"
# 向后兼容旧变量：REPO_URL / BRANCH
if [ -z "$TARGET" ] && [ -n "${REPO_URL:-}" ]; then
  TARGET="$REPO_URL"
fi
BRANCH_ARG="${ARG_BRANCH:-${BRANCH:-}}"
DEFAULT_INSTALL=""
if [ -z "$TARGET" ]; then
  TARGET="$DEFAULT_REPO_URL"
  BRANCH_ARG="${BRANCH_ARG:-$DEFAULT_BRANCH}"
  DEFAULT_INSTALL=1
fi

INSTALL_PATH=/data/openpilot
TMP_PATH=/data/tmppilot
CONTINUE=/data/continue.sh
BACKUP=/data/safe_test/old_openpilot_github_install
MIN_TIME=1735689600   # 2025-01-01，时钟早于它视为无效（git/TLS 会失败）

GH_PROXY="${GH_PROXY:-https://gh-proxy.com}"
GH_PROXY="${GH_PROXY%/}"
STATUS_FILE=/tmp/carrot_install_progress.json
INSTALL_JOB="sh-$$-$(date +%s)"
PROGRESS_PID=""
LAST_GIT_ERROR=""
LAST_INSTALLER_ERROR=""
AGNOS_RUNIT=""

set -u -o pipefail
# SSH 断开不影响正在进行的安装；进度界面会持续更新到结束
trap '' HUP

KNOWN_HOSTS=(cnb.cool gitee.com gitcode.com gitcode.net jihulab.com atomgit.com codeup.aliyun.com \
  git.code.tencent.com gitlvb.teallvbs.xyz codeberg.org gitlab.com gitea.com bitbucket.org github.com)
REPO_NAMES=(openpilot zoompilot sunnypilot dragonpilot FrogPilot StarPilot IQ.Pilot)

# ---------------------------------------------------------------- 进度/状态文件
clean_json() { printf '%s' "$1" | tr -d '\r\n"\\'; }

write_status() {  # phase status progress detail error done
  local phase="${1:-resolving}" status="${2:-}" progress="${3:-0}" detail="${4:-}" error="${5:-}" done="${6:-false}"
  case "$progress" in
    ''|*[!0-9]*) progress=0 ;;
  esac
  [ "$progress" -gt 100 ] && progress=100
  local active="true"
  if [ "$done" = "true" ] || [ -n "$error" ] || [ "$phase" = "error" ]; then
    active="false"
  fi
  # active/pid/job/ts: the web portal (websetup.py) and the screen wizard use
  # these to sync with an SSH-driven install and to reject a second install.
  printf '{"title":"%s","status":"%s","progress":%s,"phase":"%s","detail":"%s","error":"%s","done":%s,"active":%s,"pid":%s,"job":"%s","ts":%s}\n' \
    "正在安装 openpilot" "$(clean_json "$status")" "$progress" "$(clean_json "$phase")" \
    "$(clean_json "$detail")" "$(clean_json "$error")" "$done" "$active" "$$" "$INSTALL_JOB" "$(date +%s)" \
    > "$STATUS_FILE.tmp" 2>/dev/null \
    && mv -f "$STATUS_FILE.tmp" "$STATUS_FILE" 2>/dev/null || true
}

fail() {
  local msg="$1"
  echo "错误：$msg" >&2
  write_status error "安装失败" 0 "$TARGET" "$msg" false
  if [ -n "$PROGRESS_PID" ]; then
    echo "    设备屏幕正在显示失败原因；修复后可重新运行本脚本。" >&2
  fi
  exit 1
}

trap 'write_status error "安装已中断" 0 "$TARGET" "安装被中断" false; echo "安装已中断" >&2; exit 130' INT TERM

# ---------------------------------------------------------------- 工具函数
trim() {
  local t="$1"
  t="${t#"${t%%[![:space:]]*}"}"
  t="${t%"${t##*[![:space:]]}"}"
  printf '%s' "$t"
}

clean_target() {
  local t
  t="$(trim "$1")"
  t="${t#\"}"; t="${t%\"}"
  t="${t#\'}"; t="${t%\'}"
  t="$(trim "$t")"
  t="${t#git clone }"
  t="$(trim "$t")"
  printf '%s' "$t"
}

is_domain_like() {
  local first="${1%%/*}"
  [ -n "$first" ] || return 1
  case "$first" in
    *" "*) return 1 ;;
    localhost*) return 0 ;;
    *.*) return 0 ;;
  esac
  [[ "$first" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] && return 0
  return 1
}

is_shorthand() {
  local t="$1" owner ref
  case "$t" in
    */*) ;;
    *) return 1 ;;
  esac
  owner="${t%%/*}"; ref="${t#*/}"
  [ -n "$owner" ] && [ -n "$ref" ] || return 1
  case "$ref" in
    */*) return 1 ;;
  esac
  case "$owner$ref" in
    *:*|*@*|*" "*) return 1 ;;
  esac
  case "$t" in
    *.git) return 1 ;;
  esac
  is_domain_like "$t" && return 1
  return 0
}

url_host() {
  local u="$1"
  u="${u#*://}"
  u="${u%%/*}"
  u="${u##*@}"
  u="${u%%:*}"
  printf '%s' "${u,,}"
}

host_in_known() {
  local h="$1" k
  for k in "${KNOWN_HOSTS[@]}"; do
    [ "$k" = "$h" ] && return 0
  done
  return 1
}

normalize_repo_url() {
  local t
  t="$(clean_target "$1")"
  # git@host:path
  if [[ "$t" =~ ^[^@[:space:]]+@([^:[:space:]]+):(.+)$ ]]; then
    printf 'https://%s/%s' "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]#/}"
    return 0
  fi
  case "$t" in
    *://*) ;;
    *) t="https://${t#/}" ;;
  esac
  # ssh:// / git:// -> https://（去 user@ 与端口）
  if [[ "$t" =~ ^(ssh|git)://([^/]*@)?([^:/]+)(:[0-9]+)?(/.*)?$ ]]; then
    t="https://${BASH_REMATCH[3]}${BASH_REMATCH[5]}"
  fi
  t="${t%/}"
  printf '%s' "$t"
}

installer_url_from_repo() {
  local u="$1" rest path p1 p2
  rest="${u#*://}"
  case "$rest" in
    */*) ;;
    *) return 1 ;;
  esac
  path="${rest#*/}"
  path="${path%%\?*}"
  path="${path%%#*}"
  p1="${path%%/*}"
  [ "$p1" != "$path" ] || return 1
  rest="${path#*/}"
  p2="${rest%%/*}"
  [ -n "$p1" ] && [ -n "$p2" ] || return 1
  p2="${p2%.git}"
  printf 'https://installer.comma.ai/%s/%s' "$p1" "$p2"
}

is_agnos_runit() {
  [ -x /usr/bin/sv ] && [ -e /usr/comma/comma.sh ] && [ -d /run/service ]
}

start_progress_ui() {
  if [ -n "$AGNOS_RUNIT" ] && [ -x /usr/comma/setup ] && [ -S /tmp/drmfd.sock ]; then
    write_status resolving "正在准备安装…" 0 "$TARGET"
    # On an unconfigured device comma.sh keeps the GUI setup wizard running;
    # it mirrors /tmp/carrot_install_progress.json by itself, don't open a
    # second window on top of it.
    if pgrep -f '/usr/comma/setup$' >/dev/null 2>&1; then
      echo "    设备屏幕上的安装向导会自动同步显示进度"
      return
    fi
    pkill -f 'comma/setup --install-progress' >/dev/null 2>&1 || true
    sleep 0.2
    setsid /usr/comma/setup --install-progress "$STATUS_FILE" >/dev/null 2>&1 < /dev/null &
    PROGRESS_PID=$!
    echo "    已在设备屏幕显示安装进度界面"
  fi
}

run_tracked() {  # phase status_text detail base_progress span cmd...
  local phase="$1" status_text="$2" detail="$3" base="$4" span="$5"
  shift 5
  local logf=/tmp/carrot_install_cmd.log
  : > "$logf"
  write_status "$phase" "$status_text" "$base" "$detail"
  "$@" >>"$logf" 2>&1 &
  local pid=$! pct prog last_pct=""
  while kill -0 "$pid" 2>/dev/null; do
    pct="$(tr '\r' '\n' < "$logf" 2>/dev/null | grep -oE '[0-9]{1,3}%' | tail -1 | tr -d '%')"
    if [ -n "$pct" ] && [ "$pct" != "$last_pct" ]; then
      last_pct="$pct"
      prog=$(( base + pct * span / 100 ))
      [ "$prog" -gt 100 ] && prog=100
      write_status "$phase" "$status_text $pct%" "$prog" "$detail"
    fi
    sleep 0.4
  done
  wait "$pid"
}

# ---------------------------------------------------------------- 解析链
__probe_one() {  # url idx dir ref
  local url="$1" idx="$2" dir="$3" ref="$4"
  if [ -n "$ref" ]; then
    GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=/bin/true timeout 8 git ls-remote --exit-code "$url" "refs/heads/$ref" >/dev/null 2>&1
  else
    GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=/bin/true timeout 8 git ls-remote --exit-code "$url" HEAD >/dev/null 2>&1
  fi
  if [ $? -eq 0 ]; then
    printf '%s' "$url" > "$dir/$(printf '%04d' "$idx")"
  fi
}

probe_git_hosts() {  # owner ref -> first hit (priority order) or return 1
  local owner="$1" ref="$2" tmpdir i=0 pending=0 host name url
  local -a pids=()
  tmpdir="$(mktemp -d)" || return 1
  for host in "${KNOWN_HOSTS[@]}"; do
    for name in "${REPO_NAMES[@]}"; do
      url="https://$host/$owner/$name.git"
      __probe_one "$url" "$i" "$tmpdir" "$ref" &
      pids+=($!); i=$((i+1)); pending=$((pending+1))
      if [ "$host" = "github.com" ] && [ "$GH_PROXY" != "direct" ]; then
        url="$GH_PROXY/https://$host/$owner/$name.git"
        __probe_one "$url" "$i" "$tmpdir" "$ref" &
        pids+=($!); i=$((i+1)); pending=$((pending+1))
      fi
      if [ "$pending" -ge 16 ]; then
        wait "${pids[@]}" 2>/dev/null
        pids=(); pending=0
      fi
    done
  done
  # gitclone.com 镜像兜底（最低优先级）
  for name in "${REPO_NAMES[@]}"; do
    url="https://gitclone.com/github.com/$owner/$name.git"
    __probe_one "$url" "$i" "$tmpdir" "$ref" &
    pids+=($!); i=$((i+1)); pending=$((pending+1))
    if [ "$pending" -ge 16 ]; then
      wait "${pids[@]}" 2>/dev/null
      pids=(); pending=0
    fi
  done
  if [ "${#pids[@]}" -gt 0 ]; then
    wait "${pids[@]}" 2>/dev/null
  fi

  local f result=""
  for f in "$tmpdir"/*; do
    [ -f "$f" ] || continue
    result="$(cat "$f")"
    break
  done
  rm -rf "$tmpdir"
  if [ -n "$result" ]; then
    printf '%s' "$result"
    return 0
  fi
  return 1
}

ATTEMPT_KIND=()
ATTEMPT_URL=()
ATTEMPT_BRANCH=()

add_attempt() {  # kind url branch
  local k="$1" u="$2" b="$3" j
  for ((j=0; j<${#ATTEMPT_KIND[@]}; j++)); do
    if [ "${ATTEMPT_KIND[$j]}" = "$k" ] && [ "${ATTEMPT_URL[$j]}" = "$u" ] && [ "${ATTEMPT_BRANCH[$j]}" = "$b" ]; then
      return 0
    fi
  done
  ATTEMPT_KIND+=("$k"); ATTEMPT_URL+=("$u"); ATTEMPT_BRANCH+=("$b")
}

build_plan() {  # target branch
  local target="${1:-}" branch="${2:-}" owner ref hit url host fb
  ATTEMPT_KIND=(); ATTEMPT_URL=(); ATTEMPT_BRANCH=()
  target="$(clean_target "$target")"
  [ -n "$target" ] || return 0

  if is_shorthand "$target"; then
    owner="${target%%/*}"; ref="${target#*/}"
    echo "    简写安装源 $owner/分支 $ref：并行探测各大 git 主机…"
    write_status resolving "正在探测各大 git 仓库…" 0 "$target"
    if hit="$(probe_git_hosts "$owner" "$ref")"; then
      echo "    命中 git 仓库: $hit (分支 $ref)"
      add_attempt git "$hit" "$ref"
    else
      echo "    各大 git 主机均未找到 $owner/openpilot@$ref"
    fi
    add_attempt installer "https://installer.comma.ai/$owner/$ref" ""
    return 0
  fi

  if [[ "$target" != */* ]] && ! is_domain_like "$target" && [[ "$target" != *.git ]]; then
    return 0
  fi

  url="$(normalize_repo_url "$target")"
  host="$(url_host "$url")"
  if [ "$host" = "installer.comma.ai" ]; then
    # 直接输入 installer.comma.ai 安装器地址：不做 git 克隆，直接按安装器下载执行
    add_attempt installer "$url" ""
    return 0
  fi
  add_attempt git "$url" "$branch"
  if [ "$host" != "github.com" ] && [ "$host" != "www.github.com" ] && ! host_in_known "$host"; then
    # 自定义第三方域名：可能是直接提供安装器的地址
    add_attempt installer "$url" ""
  fi
  if fb="$(installer_url_from_repo "$url")" && [ "$fb" != "$url" ]; then
    add_attempt installer "$fb" ""
  fi
  return 0
}

# ---------------------------------------------------------------- 安装执行
install_git_attempt() {  # url branch
  local url="$1" branch="$2" host
  local -a brargs=()
  host="$(url_host "$url")"
  [ -n "$branch" ] && brargs=(-b "$branch")
  sudo rm -rf "$TMP_PATH"

  # 设备未装 git-lfs 时，/home/comma/.gitconfig 的 lfs 过滤器会把 checkout 打挂
  # （git-lfs: command not found → smudge filter lfs failed）。此时 clone 先绕过
  # 过滤器；若仓库真有 LFS 指针，由 finish_git_install 的指针校验报出明确原因。
  local -a lfsargs=()
  if ! command -v git-lfs >/dev/null 2>&1; then
    echo "    注意：设备未安装 git-lfs，先用绕过 LFS 过滤器的方式克隆"
    lfsargs=(-c filter.lfs.smudge= -c filter.lfs.clean= -c filter.lfs.process= -c filter.lfs.required=false)
  fi

  echo "    克隆 $url${branch:+（分支 $branch）}"
  if run_tracked clone "正在克隆仓库…" "$url" 0 55 \
      git "${lfsargs[@]}" clone --progress --depth=1 "${brargs[@]}" "$url" "$TMP_PATH"; then
    return 0
  fi
  if { [ "$host" = "github.com" ] || [ "$host" = "www.github.com" ]; } && [ "$GH_PROXY" != "direct" ]; then
    echo "    GitHub 直连失败，改走代理 $GH_PROXY 重试…"
    write_status clone "直连失败，改走 gh-proxy 加速…" 0 "$url"
    sudo rm -rf "$TMP_PATH"
    if run_tracked clone "正在克隆仓库（gh-proxy）…" "$url" 0 55 \
        git "${lfsargs[@]}" -c "url.$GH_PROXY/https://github.com/.insteadOf=https://github.com/" \
        clone --progress --depth=1 "${brargs[@]}" "$url" "$TMP_PATH"; then
      git -C "$TMP_PATH" config "url.$GH_PROXY/https://github.com/.insteadOf" "https://github.com/" >/dev/null 2>&1 || true
      return 0
    fi
  fi
  LAST_GIT_ERROR="克隆失败（检查网络、仓库地址、分支名，或仓库是否为私有）"
  return 1
}

finish_git_install() {  # url branch
  local url="$1"
  local hdr

  # ---- 子仓库：源码树带 .gitmodules 才需要拉（发布树/第三方并入树没有）----
  if [ -f "$TMP_PATH/.gitmodules" ]; then
    echo "    检测到 .gitmodules，拉取子仓库（浅克隆，可能需要几分钟）..."
    # Submodule fetches hit many hosts (including gh-proxy for GitHub ones), so a
    # single transient TLS/stall error used to abort the whole install. Retry a
    # few times; `submodule update --init` resumes already-checked-out submodules.
    local sub_attempt=1 sub_ok=0
    while [ "$sub_attempt" -le 3 ]; do
      if run_tracked submodules "正在拉取子模块…" "$url" 55 20 \
          git -C "$TMP_PATH" submodule update --init --progress --depth=1 --recursive; then
        sub_ok=1
        break
      fi
      echo "    子模块第 $sub_attempt 次拉取失败，重试…"
      sub_attempt=$((sub_attempt + 1))
      sleep 2
    done
    if [ "$sub_ok" -ne 1 ]; then
      LAST_GIT_ERROR="子模块拉取失败（重试 3 次仍失败），检查网络"
      return 1
    fi
    local nsub
    nsub="$(git -C "$TMP_PATH" submodule status --recursive 2>/dev/null | grep -cv '^-' || true)"
    echo "    子仓库就绪: $nsub 个已 checkout"
  else
    echo "    无 .gitmodules（子仓库已并入或为发布树），跳过子仓库拉取"
  fi

  # ---- LFS 资产 ----
  write_status deps "正在检查 LFS 资源…" 75 "$url"
  if ! command -v git-lfs >/dev/null 2>&1 && \
      grep -rqs "filter=lfs" "$TMP_PATH/.gitattributes" "$TMP_PATH"/*/.gitattributes 2>/dev/null; then
    LAST_GIT_ERROR="设备未安装 git-lfs，仓库的 LFS 资产（字体/模型）无法拉取；把 git-lfs 装到 PATH（如 /usr/local/bin/git-lfs）后重跑"
    return 1
  fi
  git -C "$TMP_PATH" lfs install --local >/dev/null 2>&1 || true
  if git -C "$TMP_PATH" lfs ls-files 2>/dev/null | grep -q .; then
    echo "    检测到 LFS 指针，拉取 LFS 资产..."
    write_status deps "正在拉取 LFS 资源…" 76 "$url"
    if ! git -C "$TMP_PATH" lfs pull >/dev/null 2>&1; then
      LAST_GIT_ERROR="LFS 拉取失败（字体/动画/模型仍是指针占位；gh-proxy 不支持 LFS，需直连 GitHub，可开手机热点重跑）"
      return 1
    fi
    git -C "$TMP_PATH" submodule foreach --recursive git lfs pull >/dev/null 2>&1 || \
      echo "    警告：个别子仓库 LFS 拉取未完成（不影响主程序，ai 模型缺失时相关功能不可用）"
  else
    echo "    无 LFS 指针文件，跳过 LFS 拉取"
  fi

  # ---- 校验 ----
  write_status install "正在校验安装内容…" 90 "$url"
  if [ ! -x "$TMP_PATH/launch_openpilot.sh" ]; then
    LAST_GIT_ERROR="分支内容校验失败（缺 launch_openpilot.sh），不是有效的 openpilot 树"
    return 1
  fi
  local probe="$TMP_PATH/openpilot/selfdrive/assets/fonts/Inter-Regular.ttf"
  if [ -f "$probe" ]; then
    hdr="$(head -c 30 "$probe" 2>/dev/null || true)"
    case "$hdr" in
      *git-lfs*)
        if ! command -v git-lfs >/dev/null 2>&1; then
          LAST_GIT_ERROR="设备未安装 git-lfs，仓库的 LFS 资产（字体/模型）仍是指针占位；把 git-lfs 装到 PATH（如 /usr/local/bin/git-lfs）后重跑"
        else
          LAST_GIT_ERROR="LFS 资产仍是指针占位（字体/UI 资源将损坏）"
        fi
        return 1
        ;;
    esac
  fi
  return 0
}

replace_install() {  # url branch
  local url="$1" branch="$2" src_commit
  write_status install "正在写入安装…" 94 "$url"
  src_commit="$(git -C "$TMP_PATH" rev-parse --short=12 HEAD 2>/dev/null || echo unknown)"
  # /data/openpilot 与 /data/safe_test 可能属 root（旧门户以 root 安装过），
  # comma 用户 rename 进 root 属主的目录会 EACCES，所以备份/替换统一走 sudo。
  sudo mkdir -p /data/safe_test
  sudo rm -rf "$BACKUP"
  if [ -d "$INSTALL_PATH" ]; then
    echo "    旧安装备份到 $BACKUP"
    if ! sudo mv "$INSTALL_PATH" "$BACKUP"; then
      echo "错误：备份旧安装失败（$INSTALL_PATH -> $BACKUP）" >&2
      exit 1
    fi
  fi
  if ! sudo mv "$TMP_PATH" "$INSTALL_PATH"; then
    echo "错误：写入新安装失败（$TMP_PATH -> $INSTALL_PATH）" >&2
    exit 1
  fi
  sudo chown -R comma:comma "$INSTALL_PATH" 2>/dev/null || true
  chmod +x "$INSTALL_PATH"/launch_*.sh 2>/dev/null || true
  echo "    已安装版本: ${branch:-默认分支} @ $src_commit"
  if [ -f "$INSTALL_PATH/.gitmodules" ]; then
    echo "    提示：源码树首次启动会 scons 现场编译，进入主界面约需 3-5 分钟，属正常现象"
  fi
}

install_via_installer() {  # url
  local url="$1" dest=/tmp/carrot_installer tmp=/tmp/carrot_installer.part
  local fetch host magic body rc
  echo "    尝试作为安装器下载：$url"
  write_status installer "正在下载安装器…" 10 "$url"
  rm -f "$tmp" "$dest"
  fetch="$url"
  host="$(url_host "$url")"
  if [ "$GH_PROXY" != "direct" ]; then
    case "$host" in
      raw.githubusercontent.com|objects.githubusercontent.com|codeload.github.com|gist.githubusercontent.com)
        fetch="$GH_PROXY/$url" ;;
    esac
  fi
  if ! curl -fsSL --connect-timeout 15 --max-time 300 -o "$tmp" "$fetch"; then
    rm -f "$tmp"
    LAST_INSTALLER_ERROR="下载失败（网络错误或 HTTP 404/409 等）"
    return 1
  fi
  magic="$(od -An -tx1 -N4 "$tmp" 2>/dev/null | tr -d ' \n')"
  if [ "$magic" != "7f454c46" ]; then
    body="$(head -c 160 "$tmp" 2>/dev/null | tr '\r\n' '  ')"
    rm -f "$tmp"
    LAST_INSTALLER_ERROR="返回内容不是有效的安装器${body:+（$body）}"
    return 1
  fi
  chmod +x "$tmp"
  mv -f "$tmp" "$dest"
  write_status install "正在运行安装器…" 50 "$url"
  echo "    安装器已下载，正在运行（输出如下）..."
  "$dest"
  rc=$?
  if [ "$rc" -ne 0 ] || [ ! -s "$CONTINUE" ]; then
    LAST_INSTALLER_ERROR="安装器执行失败（退出码 $rc${rc:+，未生成 continue.sh}）"
    return 1
  fi
  return 0
}

write_continue_sh() {
  cat > /data/continue.sh.new <<'EOF'
#!/usr/bin/env bash
cd /data/openpilot
exec ./launch_openpilot.sh
EOF
  chmod +x /data/continue.sh.new
  mv /data/continue.sh.new "$CONTINUE"
}

inject_ssh_keys() {
  mkdir -p /data/params/d
  GITHUB_USER="${GITHUB_USER:-mouxangithub}"
  local keys_tmp=/data/params/d/GithubSshKeys.new
  local keys_path_raw="mouxangithub/openpilot/refs/heads/test/tools/release/github_keys.txt"
  rm -f "$keys_tmp"
  fetch_keys() {
    if [ "$GITHUB_USER" = "mouxangithub" ]; then
      curl -fsSL -m 20 "https://cnb.cool/mouxancnb/openpilot/-/git/raw/test/tools/release/github_keys.txt" -o "$keys_tmp" 2>/dev/null && [ -s "$keys_tmp" ] && return 0
      curl -fsSL -m 20 "https://cnb.cool/mouxancnb/openpilot/-/git/raw/master/tools/release/github_keys.txt" -o "$keys_tmp" 2>/dev/null && [ -s "$keys_tmp" ] && return 0
      curl -fsSL -m 20 "https://raw.githubusercontent.com/$keys_path_raw" -o "$keys_tmp" 2>/dev/null && [ -s "$keys_tmp" ] && return 0
      [ "$GH_PROXY" != "direct" ] && curl -fsSL -m 20 "$GH_PROXY/https://raw.githubusercontent.com/$keys_path_raw" -o "$keys_tmp" 2>/dev/null && [ -s "$keys_tmp" ] && return 0
    fi
    curl -fsSL -m 20 "https://github.com/${GITHUB_USER}.keys" -o "$keys_tmp" 2>/dev/null && [ -s "$keys_tmp" ] && return 0
    [ "$GH_PROXY" != "direct" ] && curl -fsSL -m 20 "$GH_PROXY/https://github.com/${GITHUB_USER}.keys" -o "$keys_tmp" 2>/dev/null && [ -s "$keys_tmp" ] && return 0
    return 1
  }
  if fetch_keys && grep -qE '^(ssh-|ecdsa-|sk-)' "$keys_tmp"; then
    local keys_dst=/data/params/d/GithubSshKeys
    # 合并而不是覆盖：保留设备上原有的公钥，只追加新拉到的，避免把正在用的登录钥匙挤掉
    if [ -s "$keys_dst" ]; then
      while IFS= read -r old_key; do
        [ -n "$old_key" ] || continue
        grep -qxF "$old_key" "$keys_tmp" || printf '%s\n' "$old_key" >> "$keys_tmp"
      done < "$keys_dst"
    fi
    mv "$keys_tmp" "$keys_dst"
    echo "    已注入 SSH 公钥（$(grep -cE '^(ssh-|ecdsa-|sk-)' "$keys_dst") 把，来源 $GITHUB_USER，已保留原有公钥）"
  else
    rm -f "$keys_tmp"
    echo "    警告：所有通道拉取公钥失败，SSH 可能无法登录；可稍后手动写入 /data/params/d/GithubSshKeys" >&2
  fi
  echo -n "1" | sudo tee /data/params/d/SshEnabled >/dev/null 2>&1 || echo "    警告：写入 SshEnabled 失败" >&2
  cp /data/params/d/GithubSshKeys /tmp/authorized_keys 2>/dev/null || true
  sudo ssh-keygen -A -f /data >/dev/null 2>&1 || true
}

check_and_start_sshd() {
  sleep 2
  if [ -n "$AGNOS_RUNIT" ]; then
    if sudo sv status ssh 2>/dev/null | grep -q '^run:' || pgrep -x sshd >/dev/null 2>&1; then
      echo "    sshd 运行中，监听 22 端口。设备 IP: $(hostname -I 2>/dev/null || ip -4 addr show 2>/dev/null | grep -oE 'inet 192[0-9.]*' | awk '{print $2}' | tr '\n' ' ')"
    else
      echo "    警告：sshd 未运行，尝试手动拉起..." >&2
      if sudo sv up ssh 2>/dev/null; then
        sleep 1
        echo "    sshd 已拉起，设备 IP: $(hostname -I 2>/dev/null)"
      else
        echo "    错误：sshd 拉起失败，请串口执行 'sudo sv up ssh' 排查" >&2
      fi
    fi
    return
  fi
  if sudo systemctl is-active --quiet ssh; then
    echo "    sshd 运行中，监听 22 端口。设备 IP: $(hostname -I 2>/dev/null || ip -4 addr show 2>/dev/null | grep -oE 'inet 192[0-9.]*' | awk '{print $2}' | tr '\n' ' ')"
  else
    echo "    警告：sshd 未运行，尝试手动拉起..." >&2
    sudo systemctl start ssh && echo "    sshd 已拉起，设备 IP: $(hostname -I 2>/dev/null)" || echo "    错误：sshd 拉起失败，请串口执行 'sudo systemctl start ssh' 排查" >&2
  fi
}

restart_openpilot() {
  if [ -n "$AGNOS_RUNIT" ]; then
    sudo sv up comma 2>/dev/null || sudo sv start comma 2>/dev/null || true
    sleep 1
    if sudo sv status comma 2>/dev/null | grep -q '^run:'; then
      echo "完成！openpilot 已重启（AGNOS runit 服务 comma）。"
    else
      echo "完成！但 comma 服务启动失败，10 秒后重启设备..."
      sleep 10
      sudo reboot
    fi
    return
  fi
  if sudo systemctl start comma.service 2>/dev/null; then
    echo "完成！openpilot 已重启（comma.service），屏幕将在 1-2 分钟内进入主界面。"
  else
    echo "完成！但 comma.service 启动失败，10 秒后重启设备..."
    sleep 10
    sudo reboot
  fi
}

# ================================================================ main
# AGNOS puts sshd in /background/ssh with a 128M cgroup v2 memory.max (parent
# /background is 512M). `curl | bash` inherits that cgroup, so git index-pack
# on the openpilot clone gets OOM-killed ("fatal: write error: Cannot allocate
# memory") even when the device has GBs of free RAM. Raise the limits for the
# install on older images; no-op once AGNOS ships the 2G limits.
ensure_cgroup_memory() {
  local parent=/sys/fs/cgroup/background
  local ssh_cg="$parent/ssh"
  [ -f "$ssh_cg/memory.max" ] || return 0
  local lim
  lim="$(cat "$ssh_cg/memory.max" 2>/dev/null || true)"
  case "$lim" in
    max) return 0 ;;
    ''|*[!0-9]*) return 0 ;;
  esac
  if [ "$lim" -lt 1073741824 ]; then
    echo "    SSH cgroup 内存上限仅 $((lim / 1048576))MB，提升至 2GB 以避免 git clone OOM"
    sudo -n sh -c "echo 2G > $parent/memory.max 2>/dev/null; echo 2G > $ssh_cg/memory.max 2>/dev/null; echo 2048 > $parent/pids.max 2>/dev/null" || \
      echo "    警告：无法提升 cgroup 上限（缺少 sudo 权限），克隆大仓库可能 OOM" >&2
  fi
}

echo "==> [1/6] 检查运行环境"
if [ "$(id -u)" = "0" ]; then
  echo "错误：请以 comma 用户运行（不要用 sudo bash）" >&2
  exit 1
fi
for bin in git curl; do
  command -v "$bin" >/dev/null 2>&1 || { echo "错误：缺少命令 $bin" >&2; exit 1; }
done
AVAIL_KB=$(df -Pk /data | awk 'NR==2 {print $4}')
echo "    /data 可用空间: $((AVAIL_KB / 1024)) MB"
if [ -n "$DEFAULT_INSTALL" ]; then
  MIN_KB=7340032
else
  MIN_KB=5242880
fi
if [ "$AVAIL_KB" -lt "$MIN_KB" ]; then
  echo "错误：/data 可用空间不足 $((MIN_KB / 1048576))GB。" >&2
  echo "      先清理旧安装：ls /data/safe_test/ /data/safe_staging/ 再删旧目录" >&2
  exit 1
fi
if is_agnos_runit; then
  AGNOS_RUNIT=1
  echo "    检测到 Toyota AGNOS（runit 服务管理），安装期间屏幕将显示进度界面"
  ensure_cgroup_memory
else
  echo "    未检测到 AGNOS 21 runit 环境，按传统 systemd 镜像处理"
fi

echo "==> [2/6] 停止 openpilot"
if [ -n "$AGNOS_RUNIT" ]; then
  sudo sv stop comma 2>/dev/null || sudo sv down comma 2>/dev/null || true
else
  sudo systemctl stop comma.service 2>/dev/null || true
fi
tmux kill-session -t comma 2>/dev/null || true
pkill -f launch_chffrplus 2>/dev/null || true
pkill -f launch_openpilot 2>/dev/null || true
pkill -f 'python3.*manager.py' 2>/dev/null || true
sleep 2
echo "    已停止"

echo "==> [3/6] 等待系统时钟就绪"
for _ in $(seq 1 30); do
  [ "$(date +%s)" -ge "$MIN_TIME" ] && break
  sleep 2
done
# 校时必须走 HTTP(80)：HTTPS 的证书校验本身依赖有效时钟（鸡生蛋）。
# 不能只判断"早于 MIN_TIME"：无 RTC 的克隆机冷启动会停在过去的某个日期（仍大于
# MIN_TIME），新签发的证书会报 "certificate is not yet valid"（git 显示为
# "server certificate verification failed. CAfile: none"，例如 gh-proxy）。
# 所以与 HTTP Date 响应比对，偏差超过 120s 即校正。
http_date_epoch() { [ -n "$1" ] && date -d "${1/,/ }" +%s 2>/dev/null || true; }
for TSYNC_URL in http://github.com http://www.qq.com http://www.baidu.com; do
  HTTP_DATE=$(curl -fsSI -m 10 "$TSYNC_URL" 2>/dev/null | grep -i '^date:' | cut -d' ' -f2- | tr -d '\r')
  [ -n "$HTTP_DATE" ] || continue
  HTTP_EPOCH=$(http_date_epoch "$HTTP_DATE")
  if [ -n "$HTTP_EPOCH" ] && [ "$HTTP_EPOCH" -ge "$MIN_TIME" ]; then
    NOW_EPOCH=$(date +%s)
    DRIFT=$(( NOW_EPOCH - HTTP_EPOCH ))
    [ "$DRIFT" -lt 0 ] && DRIFT=$(( -DRIFT ))
    if [ "$DRIFT" -gt 120 ]; then
      echo "    设备时钟 $(date) 与 $TSYNC_URL 偏差 ${DRIFT}s，按 HTTP Date 校正: $HTTP_DATE"
      sudo date -s "${HTTP_DATE/,/ }" >/dev/null || true
    fi
    break
  fi
done
if [ "$(date +%s)" -lt "$MIN_TIME" ]; then
  echo "错误：系统时钟无效且校时失败，git 克隆 TLS 校验会失败。车辆上电让 GPS/NTP 同步后重试。" >&2
  exit 1
fi
echo "    时钟 OK: $(date)"

start_progress_ui

echo "==> [4/6] 解析安装源并安装：$TARGET"
write_status resolving "正在解析安装源…" 0 "$TARGET"
build_plan "$TARGET" "$BRANCH_ARG"
if [ "${#ATTEMPT_KIND[@]}" -eq 0 ]; then
  fail "无法识别的安装源。请输入 owner/分支、Git 仓库地址或域名。"
fi
echo "    安装计划（按顺序尝试 ${#ATTEMPT_KIND[@]} 个源）："
for ((j=0; j<${#ATTEMPT_KIND[@]}; j++)); do
  echo "      $((j+1)). [${ATTEMPT_KIND[$j]}] ${ATTEMPT_URL[$j]}${ATTEMPT_BRANCH[$j]:+ (分支 ${ATTEMPT_BRANCH[$j]})}"
done

SUCCESS_MODE=""
INSTALLED_URL=""
INSTALLED_BRANCH=""
ATTEMPT_ERRORS=()
for ((idx=0; idx<${#ATTEMPT_KIND[@]}; idx++)); do
  kind="${ATTEMPT_KIND[$idx]}"
  url="${ATTEMPT_URL[$idx]}"
  br="${ATTEMPT_BRANCH[$idx]}"
  if [ "$kind" = "git" ]; then
    if install_git_attempt "$url" "$br" && finish_git_install "$url" "$br"; then
      SUCCESS_MODE="git"; INSTALLED_URL="$url"; INSTALLED_BRANCH="$br"
      break
    fi
    err="Git 源失败（$url）：${LAST_GIT_ERROR:-安装失败}"
    ATTEMPT_ERRORS+=("$err")
    echo "    ✗ $err"
  else
    if install_via_installer "$url"; then
      SUCCESS_MODE="installer"; INSTALLED_URL="$url"; INSTALLED_BRANCH=""
      break
    fi
    err="安装源失败（$url）：${LAST_INSTALLER_ERROR:-下载失败}"
    ATTEMPT_ERRORS+=("$err")
    echo "    ✗ $err"
  fi
done

if [ -z "$SUCCESS_MODE" ]; then
  n=${#ATTEMPT_ERRORS[@]}
  start=$(( n > 3 ? n - 3 : 0 ))
  reason="所有安装源均不可用："
  for ((j=start; j<n; j++)); do
    [ "$j" -gt "$start" ] && reason="$reason | "
    reason="$reason${ATTEMPT_ERRORS[$j]}"
  done
  fail "$reason"
fi

echo "==> [5/6] 校验并替换安装"
if [ "$SUCCESS_MODE" = "git" ]; then
  replace_install "$INSTALLED_URL" "$INSTALLED_BRANCH"
elif [ "$SUCCESS_MODE" = "installer" ]; then
  echo "    安装器已完成安装并写入 $CONTINUE"
fi

echo "==> [6/6] 写入 continue.sh、注入 SSH 公钥并重启 openpilot"
if [ "$SUCCESS_MODE" = "git" ]; then
  write_continue_sh
fi
inject_ssh_keys
sync
check_and_start_sshd

write_status done "安装完成，正在启动…" 100 "$INSTALLED_URL" "" true
sleep 2
if [ -n "$PROGRESS_PID" ]; then
  kill "$PROGRESS_PID" 2>/dev/null || true
fi

restart_openpilot

echo "回滚方法（如需恢复旧版本）："
echo "  ssh comma@<设备IP> 'mv $BACKUP $INSTALL_PATH && sudo reboot'"
