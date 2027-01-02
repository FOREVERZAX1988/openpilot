#!/usr/bin/env python3
"""Toyota AGNOS shared UI wording (Simplified Chinese).

One place for the labels the AGNOS system screens have in common so the
setup wizard, reset screen and updater never drift apart ("下一步" vs "继续",
"返回" vs "上一步"...). Screens that hardcode Simplified Chinese (the resets)
and the zipapp wizards both import this module.

The same file lives at openpilot/system/ui/lib/carrot_texts.py in the sp
checkout and is injected into BOTH the setup and the reset zipapp by
scripts/build_carrot_setup.py. Keep the two copies byte-identical
(scripts/validate_carrot_inputs.sh checks the hash).
"""

# ---- generic navigation / actions ----
CANCEL = "取消"
CONFIRM = "确认"
BACK = "返回"
NEXT = "下一步"
CONTINUE = "继续"
RETRY = "重试"
REBOOT = "重启设备"
REBOOT_NOW = "立即重启"
SHUTDOWN = "关机"

# ---- setup: install progress / result ----
INSTALL_CANCEL = "取消安装"
INSTALL_CANCELLED = "已取消安装"
INSTALL_RETRY = "重试"
INSTALL_EDIT_SOURCE = "修改安装源"
INSTALL_RECHECK_NET = "重新检测网络"
INSTALL_DETAILS_SHOW = "查看详情"
INSTALL_DETAILS_HIDE = "收起详情"
INSTALL_DONE_TITLE = "安装完成"
INSTALL_DONE_SUFFIX = "即将重启并进入 openpilot…"
INSTALL_FAILED_TITLE = "安装失败"
INSTALL_KEEP_POWER = "安装过程中请保持设备供电，不要断电或拔出存储设备。"

# ---- setup: network ----
NET_NOT_CONNECTED = "未连接网络"
NET_WIFI_CONNECTED = "已连接 Wi-Fi"
NET_ETHERNET_CONNECTED = "已连接有线网络"
NET_CONTINUE_WAIT = "等待网络连接"

# ---- updater ----
UPDATE_TITLE = "系统更新"
UPDATE_PERSIST_NOTE = "更新过程中请保持供电，不要断电。"
UPDATE_DONE_TITLE = "更新完成"
UPDATE_DONE_BODY = "即将重启并进入新版本…"

# ---- reset (shared short labels) ----
RESET_DONE_REBOOT_HINT = "请勿断电"
