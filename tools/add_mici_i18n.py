#!/usr/bin/env python3
"""Append the missing zh-CHS translations for mici UI strings to app_zh-CHS.po.

Each msgid is emitted with escaped newlines (\\n) so gettext parses it back to
the exact literal the UI passes to tr(). Translations keep the line breaks so
the two-line mici labels stay within the small screen layout.
"""
import json
from pathlib import Path

PO = Path("openpilot/selfdrive/ui/translations/app_zh-CHS.po")

# msgid -> Simplified Chinese. Keep \n at the same positions as the source.
TRANSLATIONS = {
    'Confirm pairing with "{}"?': '确认与"{}"配对？',
    'Forget "{}"?': '忘记"{}"？',
    'Pair with "{}"?': '与"{}"配对？',
    'This will delete ALL downloaded maps\n\nAre you sure you want to delete all maps?':
        '这将删除所有已下载的地图\n\n确定要删除所有地图吗？',
    'accept\nterms': '接受\n条款',
    'active\n(pcm not validated)': '已激活\n（PCM 未验证）',
    'active: {}': '激活中：{}',
    'always\noffroad': '始终\n离路',
    'change\nlanguage': '更改\n语言',
    'claim\nprime trial': '领取\nprime 试用',
    'connect to an\nunmetered network': '连接到\n不限流量网络',
    'decline &\nuninstall': '拒绝并\n卸载',
    'disable\nsunnylink': '禁用\nsunnylink',
    'disabled (default)': '已禁用（默认）',
    'driver\ncamera preview': '驾驶员\n摄像头预览',
    'driver monitoring\ncheck': '驾驶员监控\n检查',
    'enable\nexperimental mode': '启用\n实验模式',
    'enable\nsunnylink': '启用\nsunnylink',
    'enable alpha\nlongitudinal': '启用 alpha\n纵向控制',
    'enabling\nexperimental mode': '正在启用\n实验模式',
    'includes your VIN\nand where you drove': '包含您的 VIN\n和行驶地点',
    'joystick debug\nmode': '摇杆调试\n模式',
    'make sure comma\nfour can see your face': '请确保 comma\nfour 能看到您的脸',
    'no drives': '无行程',
    'nothing recorded yet': '尚未记录任何内容',
    'onroad\npreview': '行车\n预览',
    'radar': '雷达',
    'reset\nsettings': '重置\n设置',
    'reset agent\npassword': '重置代理\n密码',
    'review\ntraining guide': '查看\n培训指南',
    'scan to manage\nprime status': '扫码管理\nprime 状态',
    'scan to open\ndevice prime settings': '扫码打开\n设备 prime 设置',
    'send\ndrive': '发送\n行程',
    'send a drive': '发送行程',
    'slide to\nconfirm reset': '滑动以\n确认重置',
    'slide to\nreboot': '滑动以\n重启',
    'slide to\nreset settings': '滑动以\n重置设置',
    'slide to\n{}': '滑动以\n{}',
    'slide to\n{} always offroad': '滑动以\n{} 始终离路',
    'slide to\n{} safe mode': '滑动以\n{} 安全模式',
    'start the car to\nuse sunnypilot': '启动车辆以\n使用 sunnypilot',
    'steer by angle': '按角度转向',
    'support name': '支持名称',
    'terms &\nconditions': '条款与\n条件',
    'terms of\nservice': '服务\n条款',
    'try prime for\n30 days': '试用 prime\n30 天',
    'update ready\nscroll to install': '更新已就绪\n滑动以安装',
    'updater failed\nto respond': '更新程序\n无响应',
    'upgrade\nto prime': '升级\n至 prime',
    '{} sending': '{} 发送中',
}


# Big UI strings still missing from zh-CHS.
BIG_ZH_CHS = {
    'Blind spot status was not detected on this vehicle. If it has blind spot monitors, turn this on to use them.':
        '未在车辆上检测到盲区状态。如果有盲区监测器，请打开此选项以使用。',
    "Both steering and distance to the lead car will be managed by openpilot until you press the brake pedal or your car's cancel button.":
        '在您踩下刹车踏板或按下车辆的取消按钮之前，转向和跟车距离都将由 openpilot 管理。',
    'Full log saved on the comma, in eps_flash/logs.': '完整日志保存在 comma 上的 eps_flash/logs 中。',
    'Read more at docs.comma.ai/limitations.': '了解更多：docs.comma.ai/limitations。',
    'Steps': '步骤',
    'This vehicle already reports blind spot status. Not needed.': '该车辆已报告盲区状态，无需开启。',
    'What happened': '发生了什么',
    "While openpilot is engaged, disengage at any time by pressing the brake pedal or your car's cancel button.":
        'openpilot 激活时，可随时踩下刹车踏板或按下车辆的取消按钮来退出。',
    'While openpilot is engaged, you can override the accelerator and steering at any time.':
        'openpilot 激活时，您可以随时接管油门和转向。',
    'connecting': '连接中',
    'installing': '安装中',
    'installs when device is on': '设备开启时安装',
    'installs when parked': '驻车时安装',
    'next try in {}': '{} 后重试',
    'paused': '已暂停',
    're-engage to switch': '重新激活以切换',
    'ready': '就绪',
    'ready on device': '设备已就绪',
    'reconnecting': '重新连接中',
    'retrying': '重试中',
    'retrying soon': '即将重试',
    'sending': '发送中',
    'sends to device next': '下次发送到设备',
    'starting on device': '设备启动中',
    'to device': '到设备',
    'turn on the device': '请打开设备',
    'waiting': '等待中',
    '{} left': '剩余 {}',
    '{} min': '{} 分钟',
    '{} | {} drops': '{} | {} 丢帧',
}

# mici UI strings still missing from zh-CHT (Traditional Chinese).
MICI_ZH_CHT = {
    'Settings for lane changes without a push.': '無需輕推的自動變道設定。',
    'active\n(pcm not validated)': '已啟用\n（PCM 未驗證）',
    'active: {}': '啟動中：{}',
    'bsm': '盲點偵測',
    'disabled (default)': '已停用（預設）',
    'driver detected': '已偵測到駕駛',
    'includes your VIN\nand where you drove': '包含您的 VIN\n及行駛地點',
    'instant': '即時',
    'no drives': '無行程',
    'nothing recorded yet': '尚未記錄任何內容',
    'nudge <{}': '輕推 <{}',
    'nudge under': '低速需輕推',
    'nudge-under': '低速輕推',
    'radar': '雷達',
    'resuming...': '恢復中...',
    'send\ndrive': '傳送\n行程',
    'send a drive': '傳送行程',
    'steer by angle': '按角度轉向',
    'steering excitation': '轉向激勵',
    'support name': '支援名稱',
    '{} sending': '{} 傳送中',
}


def po_quote(s: str) -> str:
    """Escape a string for a PO msgid/msgstr on one line."""
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def append(path: Path, translations: dict[str, str]) -> int:
    """Append only genuinely missing msgids; return the number added."""
    import re
    text = path.read_text(encoding="utf-8")
    existing = set()
    # Recognise escaped quotes inside msgids too.
    for m in re.finditer(r'^msgid "(.*)"$', text, re.M):
        raw = m.group(1)
        existing.add(raw.replace("\\n", "\n").replace('\\"', '"'))
    missing = {k: v for k, v in translations.items() if k not in existing}
    if not missing:
        print(f"nothing to add to {path}")
        return 0
    block = []
    for msgid, msgstr in sorted(missing.items()):
        block.append(f'msgid "{po_quote(msgid)}"')
        block.append(f'msgstr "{po_quote(msgstr)}"')
        block.append("")
    with path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(block) + "\n")
    print(f"appended {len(missing)} translations to {path}")
    return len(missing)


def main() -> None:
    append(PO, TRANSLATIONS)
    append(
        PO.parent / "app_zh-CHT.po",
        MICI_ZH_CHT,
    )
    # Big UI zh-CHS lives in the same app_zh-CHS.po.
    append(PO, BIG_ZH_CHS)


if __name__ == "__main__":
    main()
