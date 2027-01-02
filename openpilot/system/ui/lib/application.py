import atexit
import faulthandler
import math
import os
import queue
import re
import time
import signal
import platform
import re
import sys
import traceback
import numpy as np
import raylib_nb as rl
import openpilot.system.ui.lib.raylib_compat  # noqa: F401  (pyray-era API shims on raylib_nb)
import threading
import subprocess
from contextlib import contextmanager
from collections.abc import Callable
from collections import deque
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple
from importlib.resources import as_file, files
from openpilot.common.swaglog import cloudlog
from openpilot.common.hardware import HARDWARE, PC
from openpilot.system.ui.lib.multilang import TRANSLATIONS_DIR, multilang
from openpilot.common.realtime import Ratekeeper

from openpilot.system.ui.sunnypilot.lib.application import GuiApplicationExt
if TYPE_CHECKING:
  from openpilot.system.ui.widgets import Widget


# Newer AGNOS images ship a pyray/raylib build without raygui compiled in, so
# the raygui global font/style bindings are absent. This UI draws every string
# through its own widgets with an explicit font (draw_text_ex), so raygui's
# global font and default style are not actually needed. Provide no-op shims so
# startup (_load_fonts/_set_styles) keeps working on both images instead of
# dying with "module 'pyray' has no attribute 'gui_set_font'".
def _raygui_available() -> bool:
  return all(hasattr(rl, name) for name in ("gui_set_font", "gui_get_font", "gui_set_style"))


def gui_set_font(font) -> None:
  fn = getattr(rl, "gui_set_font", None)
  if fn is not None:
    fn(font)


def gui_get_font():
  fn = getattr(rl, "gui_get_font", None)
  return fn() if fn is not None else None


def gui_set_style(control, prop, value) -> None:
  fn = getattr(rl, "gui_set_style", None)
  if fn is not None:
    fn(control, prop, value)


# Some drawing call sites still reference raygui's text-alignment enums
# (rl.GuiTextAlignment / rl.GuiTextAlignmentVertical). Inject the fixed raygui
# enum values into the pyray module when raygui is absent so those call sites
# work unchanged on new AGNOS images. Values are the raygui ABI constants.
if not all(hasattr(rl, name) for name in ("GuiTextAlignment", "GuiTextAlignmentVertical")):
  for _name, _members in (
    ("GuiTextAlignment", (("TEXT_ALIGN_LEFT", 0), ("TEXT_ALIGN_CENTER", 1), ("TEXT_ALIGN_RIGHT", 2))),
    ("GuiTextAlignmentVertical", (("TEXT_ALIGN_TOP", 0), ("TEXT_ALIGN_MIDDLE", 1), ("TEXT_ALIGN_BOTTOM", 2))),
  ):
    if not hasattr(rl, _name):
      setattr(rl, _name, IntEnum(_name, _members))

# Keep the upstream 20 fps target. Lowering it to 17 only hid the warning: the
# panel still measures 12-13, because the frame is not render-bound at all --
# py-spy puts the UI's CPU in its own workers (firehose 40 %, prime_state 20 %,
# params_refresh 16 %, the last rebuilding a CANParser on every refresh) while
# the render thread waits. Trim those before touching this number again.
_DEFAULT_FPS = int(os.getenv("FPS", {'tici': 20, 'tizi': 20}.get(HARDWARE.get_device_type(), 60)))
FPS_LOG_INTERVAL = 5  # Seconds between logging FPS drops
FPS_DROP_THRESHOLD = 0.9  # FPS drop threshold for triggering a warning
FPS_CRITICAL_THRESHOLD = 0.5  # Critical threshold for triggering strict actions
MOUSE_THREAD_RATE = 140  # touch controller runs at 140Hz
MAX_TOUCH_SLOTS = 2
TOUCH_HISTORY_TIMEOUT = 3.0  # Seconds before touch points fade out

BIG_UI = os.getenv("BIG", "0") == "1"
ENABLE_VSYNC = os.getenv("ENABLE_VSYNC", "0") == "1"
SHOW_FPS = os.getenv("SHOW_FPS") == "1"
SHOW_TOUCHES = os.getenv("SHOW_TOUCHES") == "1"
STRICT_MODE = os.getenv("STRICT_MODE") == "1"
SCALE = float(os.getenv("SCALE", "1.0"))
GRID_SIZE = int(os.getenv("GRID", "0"))
# A stall this long, entered from a loop that had already reached its target
# rate, is a frozen screen rather than one slow frame.
FPS_STALL_DUMP_S = int(os.getenv("FPS_STALL_DUMP_S", "15"))
FPS_STALL_DUMP_DIR = os.getenv("FPS_STALL_DUMP_DIR", "/data/log")
PROFILE_RENDER = int(os.getenv("PROFILE_RENDER", "0"))
PROFILE_STATS = int(os.getenv("PROFILE_STATS", "100"))  # Number of functions to show in profile output
RECORD = os.getenv("RECORD") == "1"
RECORD_OUTPUT = str(Path(os.getenv("RECORD_OUTPUT", "output")).with_suffix(".mp4"))
RECORD_QUALITY = int(os.getenv("RECORD_QUALITY", "23"))  # Dynamic bitrate quality level (CRF); 0 is lossless (bigger size), max is 51, default is 23 for x264
RECORD_BITRATE = os.getenv("RECORD_BITRATE", "")  # Target bitrate e.g. "2000k" (overrides RECORD_QUALITY when set)
RECORD_SPEED = int(os.getenv("RECORD_SPEED", "1"))  # Speed multiplier
OFFSCREEN = os.getenv("OFFSCREEN") == "1"  # Disable FPS limiting for fast offline rendering

BURN_IN_MODE = "BURN_IN" in os.environ

GL_VERSION = """
#version 300 es
precision highp float;
"""
if platform.system() == "Darwin":
  GL_VERSION = """
    #version 330 core
  """

BURN_IN_VERTEX_SHADER = GL_VERSION + """
in vec3 vertexPosition;
in vec2 vertexTexCoord;
uniform mat4 mvp;
out vec2 fragTexCoord;
void main() {
  fragTexCoord = vertexTexCoord;
  gl_Position = mvp * vec4(vertexPosition, 1.0);
}
"""
BURN_IN_FRAGMENT_SHADER = GL_VERSION + """
in vec2 fragTexCoord;
uniform sampler2D texture0;
out vec4 fragColor;
void main() {
  vec4 sampled = texture(texture0, fragTexCoord);
  float intensity = sampled.b;
  // Map blue intensity to green -> yellow -> red to highlight burn-in risk.
  vec3 start = vec3(0.0, 1.0, 0.0);
  vec3 middle = vec3(1.0, 1.0, 0.0);
  vec3 end = vec3(1.0, 0.0, 0.0);
  vec3 gradient = mix(start, middle, clamp(intensity * 2.0, 0.0, 1.0));
  gradient = mix(gradient, end, clamp((intensity - 0.5) * 2.0, 0.0, 1.0));
  fragColor = vec4(gradient, sampled.a);
}
"""

# a pixel's burn-in risk by its blue, from green to yellow to red
def _burn_in_colors() -> np.ndarray:
  """each blue value's color: red rising from 0 to 0.5, then green falling from 0.5 to 1"""
  value = np.arange(256) / 255
  colors = np.zeros((256, 4))
  colors[:, 0] = np.clip(value * 2, 0, 1)
  colors[:, 1] = 1 - np.clip((value - 0.5) * 2, 0, 1)
  colors[:, 3] = 1
  return np.round(colors * 255).astype(np.uint8)


BURN_IN_COLORS = _burn_in_colors()


DEFAULT_TEXT_SIZE = 60
DEFAULT_TEXT_COLOR = rl.Color(255, 255, 255, int(255 * 0.9))

# Qt draws fonts accounting for ascent/descent differently, so compensate to match old styles
# The real scales for the fonts below range from 1.212 to 1.266
FONT_SCALE = 1.242 if BIG_UI else 1.16
# CJK fallback 的兜底放大系数：**只在测不出字形宽度时使用**（正常走 Application.fallback_scale
# 的实测值）。历史背景：assets 里的 NotoSansCJK*.otf 是子集字体，字形只有 ~0.68 em
# （实测 size=60 时 '中' advance=41），当初用固定 1.25 硬补，结果连预烘焙 OpFont 图集
# （与 Inter 同度量）也被放大 25% → 中文比拉丁文又粗又大又糊。
FALLBACK_FONT_SCALE = 1.25

# 运行时烘焙的 fallback 字体 → 实测补偿系数（见 Application.fallback_scale）。按 id(font)
# 缓存，字体卸载时必须一起清（raylib 会回收对象地址，见 _apply_pending_language）。
_FALLBACK_SCALE_CACHE: dict[int, float] = {}

ASSETS_DIR = files("openpilot.selfdrive").joinpath("assets")
FONT_DIR = ASSETS_DIR.joinpath("fonts")
# raylib_nb only exposes load_font_ex(); the large CJK BMFont atlases
# (OpFont-*-zh-CHS.fnt, 1780 glyphs) are rejected and load_font_ex returns the
# default font instead. Remember each rejected atlas so a font-cache rebuild
# goes straight to the working on-demand bake instead of retrying the failed
# load and emitting an ERROR every time (378 per day on the zh-CHS device).
_PREBAKED_FONT_FAILURES: set[str] = set()
EXTRA_FONT_CHARS = "–‑✓×°§•X⚙✕◀▶✔⌫⇧␣○●↳çêüñ–‑✓×°§•€£¥"
# fallback_font_key() 的哨兵值：不换字体，保留调用方自己的字体。
PRIMARY_FONT = ""

# 注意：openpilot assets 里的 NotoSansCJK*.otf 是子集字体（仅含 po 出现字形，~460 字形），
# 合并新翻译后新字缺字形会渲染为 "?"。AGNOS 系统字体为完整版（~2万 CJK 字形），优先使用。

NOTO_FONTS = {
  "ja": "OpFont-Regular.otf",
  "ko": "OpFont-Regular.otf",
  "th": "NotoSansThai-Regular.ttf",
  "zh-CHS": "OpFont-Regular.otf",
  "zh-CHT": "OpFont-Regular.otf",
}

# 语言菜单里会同时列出多种脚本的语言名（"한국어" / "ไทย" …）。当前 UI 语言的 CJK
# fallback 字体（zh-CHS 用 NotoSansSC、ja 用 NotoSansJP）都不含 Hangul/Thai 字形，
# raylib 找不到字形就退回默认字符，菜单里就显示成 "???"。所以按文本实际脚本挑字体。
SCRIPT_FALLBACK_FONTS = (
  (re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]"), "ko"),  # Hangul
  (re.compile(r"[\u0e00-\u0e7f]"), "th"),  # Thai
  # 拉丁/西里尔（含 Inter 覆盖的标点、货币符）：本地 CJK 字体都有 у 但都没有 ї，
  # "Українська" 就缺字；主字体 Inter 有完整西里尔，所以这类文本原样留在 Inter 上。
  (re.compile(r"^[\u0020-\u007e\u00a0-\u024f\u0400-\u04ff\u2000-\u206f\u20a0-\u20bf\s]*$"), PRIMARY_FONT),
)

# 界面语言本身就带 CJK 字体的这几种：汉字/假名交给它自己的字体（日语需要日文字形）。
_CJK_FONT_LANGUAGES = frozenset({"ja", "ko", "zh-CHS", "zh-CHT"})
_HAN_KANA_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\u3040-\u30ff]")


def fallback_font_key(language: str, text: str | None = None) -> str:
  """Which fallback font to use for ``text``.

  Normally the UI ``language``; ``ko``/``th`` when the text is written in a
  script that language's font does not cover, ``PRIMARY_FONT`` when it must
  stay on the caller's own font (Latin/Cyrillic), and the simplified-Chinese
  font for Han text in a UI language that has no CJK font at all (the language
  picker lists 日本語 / 中文（简体）whatever the current language is, and
  NotoSansSC carries Han + kana + full-width punctuation).
  """
  if text:
    for pattern, key in SCRIPT_FALLBACK_FONTS:
      if key == language or not pattern.search(text):
        continue
      if key == PRIMARY_FONT:
        return PRIMARY_FONT
      if key in NOTO_FONTS:
        return key
    if _HAN_KANA_RE.search(text) and language not in _CJK_FONT_LANGUAGES:
      return "zh-CHS"
  return language


def _translation_codepoints(language: str) -> list[int]:
  chars = set(map(chr, range(32, 127))) | set(EXTRA_FONT_CHARS)
  po_path = TRANSLATIONS_DIR.joinpath(f"app_{language}.po")
  if po_path.is_file():
    try:
      from openpilot.selfdrive.ui.translations.potools import parse_po

      _, entries = parse_po(po_path)
      for entry in entries:
        if entry.msgstr:
          chars.update(entry.msgstr)
        for plural in entry.msgstr_plural.values():
          chars.update(plural)
    except Exception:
      chars.update(po_path.read_text(encoding="utf-8"))
  return sorted(map(ord, chars))


class FontWeight(StrEnum):
  NORMAL = "Inter-Regular.ttf" if BIG_UI else "Inter-Medium.ttf"
  MEDIUM = "Inter-Medium.ttf"
  BOLD = "Inter-Bold.ttf"
  SEMI_BOLD = "Inter-SemiBold.ttf"
  UNIFONT = "OpFont-Regular-Labels.fnt"
  AUDIOWIDE = "Audiowide-Regular.ttf"

  # Small UI fonts
  DISPLAY_REGULAR = "Inter-Regular.ttf"
  ROMAN = "Inter-Regular.ttf"
  DISPLAY = "Inter-Bold.ttf"

_NON_LATIN_RE = re.compile(r"[\u0e00-\u0e7f\u1100-\u11ff\u2e80-\u318f\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff\ufe30-\ufe4f\uff00-\uffef]")
FALLBACK_ATLAS_MAX_CODEPOINTS = 2000

# Keyed by font stem (no extension): FontWeight values are .ttf files, but the same
# weight must resolve for .fnt/.otf names too.
_OPFONT_WEIGHT = {
  "Inter-Light": "Regular",
  "Inter-Regular": "Regular",
  "Inter-Medium": "Medium",
  "Inter-SemiBold": "SemiBold",
  "Inter-Bold": "Bold",
}


def _opfont_filename(inter_filename: str, lang_code: str) -> str:
  """Map an Inter font filename to the equivalent OpFont filename for a language."""
  stem = inter_filename.rsplit(".", 1)[0]
  weight_name = _OPFONT_WEIGHT.get(stem, "Regular")
  return f"OpFont-{weight_name}-{lang_code}.fnt"


def font_fallback(font: rl.Font, text: str = "") -> rl.Font:
  """Use a Noto fallback for languages not covered by Inter."""
  # A widget may have cached a Font whose atlas was unloaded by a language switch; resolve it
  # to the live font of the same weight first, otherwise the stale object renders nothing.
  font = gui_app.current_font(font)
  if multilang.requires_font_fallback():
    if text and not _NON_LATIN_RE.search(text):
      return font
    return gui_app.fallback_font()
  return font


_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\u3040-\u30ff\uac00-\ud7af\u0e00-\u0e7f]")
FALLBACK_ATLAS_MAX_CODEPOINTS = 2000


def _text_requires_font_fallback(text: str) -> bool:
  """True if ``text`` contains CJK/Thai/Korean characters needing Noto."""
  return bool(_CJK_RE.search(text))



class MousePos(NamedTuple):
  x: float
  y: float


class MousePosWithTime(NamedTuple):
  x: float
  y: float
  t: float


class MouseEvent(NamedTuple):
  pos: MousePos
  slot: int
  left_pressed: bool
  left_released: bool
  left_down: bool
  t: float


class MouseState:
  def __init__(self, scale: float = 1.0):
    self._scale = scale
    self._events: deque[MouseEvent] = deque(maxlen=MOUSE_THREAD_RATE)  # bound event list
    self._prev_mouse_event: list[MouseEvent | None] = [None] * MAX_TOUCH_SLOTS

    self._rk = Ratekeeper(MOUSE_THREAD_RATE, print_delay_threshold=None)
    self._lock = threading.Lock()
    self._exit_event = threading.Event()
    self._thread = None

  def get_events(self) -> list[MouseEvent]:
    with self._lock:
      events = list(self._events)
      self._events.clear()
    return events

  def start(self):
    self._exit_event.clear()
    if self._thread is None or not self._thread.is_alive():
      self._thread = threading.Thread(target=self._run_thread, daemon=True)
      self._thread.start()

  def stop(self):
    self._exit_event.set()
    if self._thread is not None and self._thread.is_alive():
      self._thread.join()

  def _run_thread(self):
    while not self._exit_event.is_set():
      rl.poll_input_events()
      self._handle_mouse_event()
      self._rk.keep_time()

  def _handle_mouse_event(self):
    # TODO: read touch events from evdev directly to get real kernel timestamps.
    #  Polling at 140Hz with time.monotonic() causes timing jitter that makes scroll
    #  velocity oscillate (alternating high/low). Real timestamps would also let us
    #  detect swipe-stop-lift via event gaps instead of the fragile decel heuristic.
    for slot in range(MAX_TOUCH_SLOTS):
      mouse_pos = rl.get_touch_position(slot)
      x = mouse_pos.x / self._scale if self._scale != 1.0 else mouse_pos.x
      y = mouse_pos.y / self._scale if self._scale != 1.0 else mouse_pos.y
      ev = MouseEvent(
        MousePos(x, y),
        slot,
        rl.is_mouse_button_pressed(slot),  # noqa: TID251
        rl.is_mouse_button_released(slot),  # noqa: TID251
        rl.is_mouse_button_down(slot),
        time.monotonic(),
      )
      # Only add changes
      prev = self._prev_mouse_event[slot]
      if prev is None or ev[:-1] != prev[:-1]:
        with self._lock:
          self._events.append(ev)
        self._prev_mouse_event[slot] = ev


def _elf_symbol_offset(lib_path: str, name: bytes) -> int | None:
  """Return st_value of `name` from an ELF64 .so's .symtab.

  dlsym() only sees DYNAMIC symbols; RLSW is a LOCAL (static BSS) symbol in
  the comma raylib wheel (readelf: 'OBJECT LOCAL DEFAULT 23 RLSW'), so the
  address must be recovered from the full symbol table instead. The value
  is stable per wheel build and is relative to the library load base.
  """
  import struct
  try:
    with open(lib_path, 'rb') as f:
      data = f.read()
    if data[:4] != b'\x7fELF' or data[4] != 2 or data[5] != 1:  # ELF64 LE only
      return None
    e_shoff = struct.unpack_from('<Q', data, 0x28)[0]
    e_shentsize = struct.unpack_from('<H', data, 0x3A)[0]
    e_shnum = struct.unpack_from('<H', data, 0x3C)[0]
    sections = []
    for i in range(e_shnum):
      off = e_shoff + i * e_shentsize
      fields = struct.unpack_from('<IIQQQQIIQQ', data, off)
      sections.append((fields[1], fields[4], fields[5], fields[6]))  # type, offset, size, link
    # SHT_SYMTAB (2); its sh_link indexes the associated SHT_STRTAB (3)
    for sh_type, sh_off, sh_size, sh_link in sections:
      if sh_type != 2:
        continue
      _, str_off, str_size, _ = sections[sh_link]
      strtab = data[str_off:str_off + str_size]
      entsize = 24  # sizeof(Elf64_Sym)
      for i in range(sh_size // entsize):
        st_name, _info, _other, _shndx, st_value = struct.unpack_from('<IBBHQQ', data, sh_off + i * entsize)[:5]
        if not st_name or st_name >= len(strtab):
          continue
        end = strtab.find(b'\x00', st_name)
        if strtab[st_name:end] == name:
          return st_value
  except Exception:
    return None
  return None


def _elf_load_base(lib_path: str) -> int | None:
  """Lowest mapping address of lib_path in the current process (= load bias)."""
  try:
    with open('/proc/self/maps') as f:
      for line in f:
        if lib_path in line:
          return int(line.split('-')[0], 16)
  except Exception:
    pass
  return None


class _RLSWSentinel:
  """Watches the RLSW software-rasterizer context of the comma raylib wheel.

  Forensics on the recurring ui segfault showed the whole RLSW struct zeroed
  at crash time (swClose), while the render loop kept drawing: the COMMA
  backend reports the window as ready regardless, so the context itself is
  the only reliable health signal. RLSW is a LOCAL symbol that dlsym cannot
  see, so its address is recovered from the .so symbol table + load base,
  then its matrix-stack counters are checked directly from ctypes each frame:
  swInit leaves every counter at 1 and an identity matrix in slot 0, and
  swClose zeroes everything. Drawing against a zeroed context segfaults in
  swTexCoord2f (counter-1 underflow), so the render loop must exit instead
  of drawing whenever this reports unhealthy.
  """

  # Layout validated against core dumps: three matrix stacks (64 B each per
  # slot), then the three counters, then more state. proj=2, mv=8, tex=2 slots.
  _OFF_PROJ_COUNTER = 0x668
  _OFF_MV_COUNTER = 0x66C
  _OFF_TEX_COUNTER = 0x670
  _STACK_BASES = {"proj": (0x5E8, 2), "mv": (0x3E8, 8), "tex": (0x368, 2)}

  def __init__(self, lib_path: str):
    import ctypes
    self._ctypes = ctypes
    self._lib = ctypes.CDLL(lib_path)  # keeps the backing .so pinned
    libc = ctypes.CDLL("libc.so.6")
    libc.dlsym.restype = ctypes.c_void_p
    libc.dlsym.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    addr = libc.dlsym(self._lib._handle, b"RLSW")
    if addr:
      self._addr = int(addr)
    else:
      # RLSW is a LOCAL symbol: recover it from the ELF symtab + load base.
      st_value = _elf_symbol_offset(lib_path, b"RLSW")
      base = _elf_load_base(lib_path)
      if st_value is None or base is None:
        raise RuntimeError(f"RLSW not locatable (symtab={st_value}, base={base})")
      self._addr = base + st_value
    # Validate before gating anything on this address: right after init_window
    # swInit has counters at 1; a wrong address would read garbage and could
    # otherwise cause false-positive restarts.
    ctr = self._counters()
    if not all(1 <= v <= cap for v, cap in zip(ctr, (2, 8, 2), strict=False)):
      raise RuntimeError(f"RLSW address validation failed (counters={ctr}, addr={self._addr:#x})")
    self._dead_logged = False
    global _rlsw_state_addr
    _rlsw_state_addr = self._addr

  def _counters(self) -> tuple:
    c = self._ctypes.c_uint32.from_address
    return (c(self._addr + self._OFF_PROJ_COUNTER).value,
            c(self._addr + self._OFF_MV_COUNTER).value,
            c(self._addr + self._OFF_TEX_COUNTER).value)

  def healthy(self) -> bool:
    c = self._ctypes.c_uint32.from_address
    f = self._ctypes.c_float.from_address
    try:
      for off, cap in ((self._OFF_PROJ_COUNTER, 2), (self._OFF_MV_COUNTER, 8), (self._OFF_TEX_COUNTER, 2)):
        ctr = c(self._addr + off).value
        if not 1 <= ctr <= cap:
          return False
      for base, _cap in self._STACK_BASES.values():
        # slot 0 is a real matrix while alive (identity or ortho): m[0] nonzero.
        # A torn-down context is all zeros, including every slot.
        if f(self._addr + base).value == 0.0:
          return False
      return True
    except Exception:
      return True  # unreadable: don't gate rendering on the watchdog itself

  def record_death(self, frame: int) -> bool:
    """Log the alive->dead transition once; returns True only the first time."""
    if self._dead_logged:
      return False
    self._dead_logged = True
    return True


def _make_rlsw_sentinel() -> _RLSWSentinel | None:
  """Build a sentinel for the comma raylib backend; None elsewhere."""
  try:
    lib_path = Path(rl.__file__).parent / "_raylib_cffi_comma.abi3.so"
    if not lib_path.exists():
      return None
    return _RLSWSentinel(str(lib_path))
  except Exception:
    cloudlog.warning("RLSW sentinel unavailable", exc_info=True)
    return None


_segfault_bailout_cb = None  # module-level ref: the ctypes callback must outlive the handler
_rlsw_state_addr: int | None = None  # set by _RLSWSentinel when armed


def _install_segfault_bailout() -> None:
  """Last-resort guard: a hard SIGSEGV in this process must not leave a dead
  renderer on screen. The faulthandler handler installed at process start
  only dumps stacks and then re-raises, leaving manager to notice a corpse;
  instead we dump the thread stacks ourselves (faulthandler.dump_traceback
  is signal-safe) and exit immediately so manager restarts ui in seconds.
  Runs on the faulting thread, which holds the GIL in the cffi call.
  Also snapshots the RLSW counters at fault time: the sentinel only checks
  at frame start, so a mid-frame zeroing is invisible to it and this dump
  is the only way to tell a torn-down context (swClose) from a different
  fault under the same draw call.
  """
  global _segfault_bailout_cb
  if _segfault_bailout_cb is not None:
    return
  import ctypes
  import faulthandler

  handler_t = ctypes.CFUNCTYPE(None, ctypes.c_int)

  def _on_segv(_sig):
    state = ""
    addr = _rlsw_state_addr
    if addr is not None:
      try:
        c = ctypes.c_uint32.from_address
        ready = rl.is_window_ready()
        ctrs = (c(addr + 0x668).value, c(addr + 0x66c).value, c(addr + 0x670).value)
        state = f" RLSW counters proj={ctrs[0]} mv={ctrs[1]} tex={ctrs[2]} window_ready={ready}"
      except Exception:
        state = " RLSW unreadable"
    try:
      faulthandler.dump_traceback()  # signal-safe per docs
    except Exception:
      pass
    os.write(2, f"\nui: SIGSEGV in renderer;{state} exiting so manager can restart\n".encode())
    os._exit(1)

  _segfault_bailout_cb = handler_t(_on_segv)
  libc = ctypes.CDLL("libc.so.6")
  libc.signal(11, _segfault_bailout_cb)  # SIGSEGV


class GuiApplication(GuiApplicationExt):
  def __init__(self, width: int | None = None, height: int | None = None):
    self._set_log_callback()

    self._fonts: dict[FontWeight, rl.Font] = {}
    # Python object id -> weight for every Font handed to a widget. Widgets cache the Font
    # object at construction time (self._font = gui_app.font(...)); after a language switch
    # the old atlas is unloaded, so those cached objects go stale. current_font() resolves a
    # stale font back to the *live* font of the same weight via this map.
    self._weight_by_object: dict[int, FontWeight] = {}
    self._fallback_fonts: dict[str, rl.Font] = {}
    self._fallback_chars: dict[str, set[str]] = {}
    self._fallback_pending: set[str] = set()
    # language switch is requested from a click callback *during* a draw, but swapping
    # font atlases mid-draw invalidates the bound GL textures (black / blank text until
    # a restart). Defer the actual font rebuild to between frames.
    self._pending_language: str | None = None
    # Widgets whose texts are evaluated at construction time (not per-frame tr()) need to
    # rebuild after a language switch; they register callbacks here, invoked from
    # _apply_pending_language once the new font atlases are live.
    self._language_change_listeners: list[Callable[[], None]] = []
    # Baking an atlas costs 108-233 ms on tizi against a 50 ms frame budget, so it is only
    # ever allowed off-road. Onroad the queue just accumulates and unbaked glyphs draw as '?'.
    self.allow_font_rebake: bool = True
    self._rlsw_sentinel: _RLSWSentinel | None = None
    self._width = width if width is not None else GuiApplication._default_width()
    self._height = height if height is not None else GuiApplication._default_height()

    if PC and os.getenv("SCALE") is None:
      self._scale = self._calculate_auto_scale()
    else:
      self._scale = SCALE

    # Scale, then ensure dimensions are even
    self._scaled_width = int(self._width * self._scale)
    self._scaled_height = int(self._height * self._scale)
    self._scaled_width += self._scaled_width % 2
    self._scaled_height += self._scaled_height % 2

    self._render_texture: rl.RenderTexture | None = None
    self._burn_in_shader: rl.Shader | None = None
    self._ffmpeg_proc: subprocess.Popen | None = None
    self._ffmpeg_queue: queue.Queue | None = None
    self._ffmpeg_thread: threading.Thread | None = None
    self._ffmpeg_stop_event: threading.Event | None = None
    self._textures: dict[str, rl.Texture] = {}
    self._target_fps: int = _DEFAULT_FPS
    self._last_fps_log_time: float = time.monotonic()
    # FPS is measured here, not read from rl.get_fps(): raylib only advances its
    # own counter while set_target_fps() has a target, so with the limiter off
    # (init_window) the value freezes at whatever it was -- 13 on tizi -- and
    # every FPS_LOG_INTERVAL turned that stale number into a fresh "drop".
    self._fps_window_start: float = time.monotonic()
    self._fps_window_frames = 0
    self._fps_measured: float = float(_DEFAULT_FPS)
    # Render-stall tracking; see _watch_for_render_stall.
    self._render_stall_since: float | None = None
    self._fps_healthy = False
    self._frame = 0
    self._window_close_requested = False
    self._nav_stack: list[Widget] = []
    self._nav_stack_ticks: list[Callable[[], None]] = []
    self._nav_stack_widgets_to_render = 1 if self.big_ui() else 2

    self._mouse = MouseState(self._scale)
    self._mouse_events: list[MouseEvent] = []
    self._last_mouse_event: MouseEvent = MouseEvent(MousePos(0, 0), 0, False, False, False, 0.0)

    self._should_render = True

    # Debug variables
    self._mouse_history: deque[MousePosWithTime] = deque(maxlen=MOUSE_THREAD_RATE)
    self._show_touches = SHOW_TOUCHES
    self._show_fps = SHOW_FPS
    self._dim_color = rl.BLANK
    self._grid_size = GRID_SIZE
    self._profile_render_frames = PROFILE_RENDER
    self._render_profiler = None
    self._render_profile_start_time = None

    GuiApplicationExt.__init__(self)

  @property
  def frame(self):
    return self._frame

  def set_show_touches(self, show: bool):
    self._show_touches = show

  def set_show_fps(self, show: bool):
    self._show_fps = show

  def set_dim(self, dim: float):
    """darken the whole screen, from 0 to 1"""
    self._dim_color = rl.Color(0, 0, 0, round(255 * min(max(dim, 0.0), 1.0)))

  @property
  def show_touches(self) -> bool:
    return self._show_touches

  @property
  def target_fps(self):
    return self._target_fps

  def request_close(self):
    self._window_close_requested = True

  def init_window(self, title: str, fps: int = _DEFAULT_FPS):
    with self._startup_profile_context():
      self._closing = False
      def _close(sig, frame):
        # Do NOT close the raylib window here: on the COMMA backend closing
        # zeroes the RLSW software-rasterizer state, and any draw call after
        # that segfaults inside swTexCoord2f (stackTextureCounter underflow).
        # Just ask the render loop to exit; atexit(self.close) runs after the
        # loop is dead, so no frame can render against a torn-down renderer.
        self.request_close()
        sys.exit(0)
      for stop_signal in (signal.SIGINT, signal.SIGTERM, getattr(signal, 'SIGHUP', None)):
        if stop_signal is not None:
          signal.signal(stop_signal, _close)
      atexit.register(self.close)
      _install_segfault_bailout()

      if ENABLE_VSYNC:
        rl.set_config_flags(rl.ConfigFlags.FLAG_VSYNC_HINT)

      rl.init_window(self._scaled_width, self._scaled_height, title)
      # past window setup, raylib logs every file, image and texture it loads at INFO (~450 lines, 330 kB per UI start).
      # keep the setup lines, forward only warnings and errors from here on
      rl.set_trace_log_level(rl.TraceLogLevel.LOG_WARNING)

      # raylib55's COMMA backend ignores InitPlatform()'s return value: when
      # DRM/EGL init fails (stale /tmp/drmfd.sock, missing touch, wrong EGL
      # vendor), the GL function pointers stay NULL while is_window_ready() is
      # False. Continuing into _load_fonts() then dereferences NULL and
      # SIGSEGVs. Fail fast so manager restarts us once magic/touch are ready.
      ready = rl.is_window_ready()
      get_width = getattr(rl, "get_screen_width", None)
      get_height = getattr(rl, "get_screen_height", None)
      width = get_width() if get_width is not None else -1
      height = get_height() if get_height is not None else -1
      if not ready or (width >= 0 and width <= 0) or (height >= 0 and height <= 0):
        cloudlog.error(
          f"gui_app: raylib window not ready after init_window: "
          f"ready={ready} size={width}x{height}; aborting before _load_fonts"
        )
        raise RuntimeError("raylib window initialization failed")

      # Watch the software-rasterizer context for out-of-band teardown (see
      # _RLSWSentinel): this is the only reliable dead-renderer signal on the
      # COMMA backend, where window_should_close() is hardcoded to False.
      self._rlsw_sentinel = _make_rlsw_sentinel()

      needs_render_texture = self._scale != 1.0 or BURN_IN_MODE or RECORD
      if self._scale != 1.0:
        rl.set_mouse_scale(1 / self._scale, 1 / self._scale)
      if needs_render_texture:
        self._render_texture = rl.load_render_texture(self._scaled_width, self._scaled_height)  # noqa: TID251
        rl.set_texture_filter(self._render_texture.texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)

      if BURN_IN_MODE and self._burn_in_shader is None:
        self._burn_in_shader = rl.load_shader_from_memory(BURN_IN_VERTEX_SHADER, BURN_IN_FRAGMENT_SHADER)  # noqa: TID251

      if RECORD:
        output_fps = fps * RECORD_SPEED
        ffmpeg_args = [
          'ffmpeg',
          '-v', 'warning',          # Reduce ffmpeg log spam
          '-nostats',               # Suppress encoding progress
          '-f', 'rawvideo',         # Input format
          '-pix_fmt', 'rgba',       # Input pixel format
          '-s', 'x'.join(map(str, rl.cpu.screen().shape[1::-1])),  # Input resolution
          '-r', str(fps),           # Input frame rate
          '-i', 'pipe:0',           # Input from stdin
          '-vf', 'vflip,format=yuv420p',  # The screen's rows are bottom up: flip vertically and convert to yuv420p
          '-r', str(output_fps),    # Output frame rate (for speed multiplier)
          '-c:v', 'libx264',
          '-preset', 'veryfast',
          '-crf', str(RECORD_QUALITY)
        ]
        if RECORD_BITRATE:
          # NOTE: custom bitrate overrides crf setting
          ffmpeg_args += ['-b:v', RECORD_BITRATE, '-maxrate', RECORD_BITRATE, '-bufsize', RECORD_BITRATE]
        ffmpeg_args += [
          '-y',                     # Overwrite existing file
          '-f', 'mp4',              # Output format
          RECORD_OUTPUT,            # Output file path
        ]
        self._ffmpeg_proc = subprocess.Popen(ffmpeg_args, stdin=subprocess.PIPE)
        self._ffmpeg_queue = queue.Queue(maxsize=60)  # Buffer up to 60 frames
        self._ffmpeg_stop_event = threading.Event()
        self._ffmpeg_thread = threading.Thread(target=self._ffmpeg_writer_thread, daemon=True)
        self._ffmpeg_thread.start()

      # raylib's own limiter sleeps a whole period *after* the frame instead of
      # aiming at a period boundary: a 20 fps target measured 13 fps on tizi
      # (77 ms/frame = 27 ms draw + 50 ms sleep; 877 "FPS dropped" entries since
      # 2026-11-05). Leave it off and pace against frame_start in render().
      vblank_control = HARDWARE.get_device_type() == 'mici'
      rl.set_target_fps(0)

      self._target_fps = fps
      self._set_styles()
      self._load_fonts()
      self._patch_text_functions()
      self._patch_scissor_mode()

      if not PC:
        self._mouse.start()

  @contextmanager
  def _startup_profile_context(self):
    if "PROFILE_STARTUP" not in os.environ:
      yield
      return

    import cProfile
    import io
    import pstats

    profiler = cProfile.Profile()
    start_time = time.monotonic()
    profiler.enable()

    # do the init
    yield

    profiler.disable()
    elapsed_ms = (time.monotonic() - start_time) * 1e3

    stats_stream = io.StringIO()
    pstats.Stats(profiler, stream=stats_stream).sort_stats("cumtime").print_stats(25)
    print("\n=== Startup profile ===")
    print(stats_stream.getvalue().rstrip())

    green = "\033[92m"
    reset = "\033[0m"
    print(f"{green}UI window ready in {elapsed_ms:.1f} ms{reset}")
    sys.exit(0)

  def _ffmpeg_writer_thread(self):
    """Background thread that writes frames to ffmpeg."""
    assert self._ffmpeg_queue is not None and self._ffmpeg_stop_event is not None
    assert self._ffmpeg_proc is not None and self._ffmpeg_proc.stdin is not None
    while True:
      try:
        data = self._ffmpeg_queue.get(timeout=1.0)
        if data is None:  # Sentinel to stop
          break
        self._ffmpeg_proc.stdin.write(data)
      except queue.Empty:
        if self._ffmpeg_stop_event.is_set():
          break
        continue
      except Exception:
        break

  def push_widget(self, widget: "Widget"):
    if widget in self._nav_stack:
      cloudlog.warning("Widget already in stack, cannot push again!")
      return

    # disable previous widget to prevent input processing
    if len(self._nav_stack) > 0:
      prev_widget = self._nav_stack[-1]
      # TODO: change these to touch_valid
      prev_widget.set_enabled(False)

    self._nav_stack.append(widget)
    widget.show_event()
    widget.set_enabled(True)

  def pop_widget(self, idx: int | None = None):
    # Pops widget instantly without animation
    if len(self._nav_stack) < 2:
      cloudlog.warning("At least one widget should remain on the stack, ignoring pop!")
      return

    idx_to_pop = len(self._nav_stack) - 1 if idx is None else idx
    if idx_to_pop <= 0 or idx_to_pop >= len(self._nav_stack):
      cloudlog.warning(f"Invalid index {idx_to_pop} to pop, ignoring!")
      return

    # only re-enable previous widget if popping top widget
    if idx_to_pop == len(self._nav_stack) - 1:
      prev_widget = self._nav_stack[idx_to_pop - 1]
      prev_widget.set_enabled(True)

    widget = self._nav_stack.pop(idx_to_pop)
    widget.hide_event()

  def pop_widgets_to(self, widget: object, callback: Callable[[], None] | None = None, instant: bool = False):
    # Pops middle widgets instantly without animation then dismisses top, animated out if NavWidget
    if widget not in self._nav_stack:
      cloudlog.warning("Widget not in stack, cannot pop to it!")
      return

    # Nothing to pop, ensure we still run callback
    top_widget = self._nav_stack[-1]
    if top_widget == widget:
      if callback:
        callback()
      return

    # instantly pop widgets in between, then dismiss top widget for animation
    while len(self._nav_stack) > 1 and self._nav_stack[-2] != widget:
      self.pop_widget(len(self._nav_stack) - 2)

    if not instant:
      top_widget.dismiss(callback)
    else:
      self.pop_widget()

  def get_active_widget(self):
    if len(self._nav_stack) > 0:
      return self._nav_stack[-1]
    return None

  def widget_in_stack(self, widget: object) -> bool:
    return widget in self._nav_stack

  def add_nav_stack_tick(self, tick_function: Callable[[], None]):
    if tick_function not in self._nav_stack_ticks:
      self._nav_stack_ticks.append(tick_function)

  def remove_nav_stack_tick(self, tick_function: Callable[[], None]):
    if tick_function in self._nav_stack_ticks:
      self._nav_stack_ticks.remove(tick_function)

  def set_should_render(self, should_render: bool):
    self._should_render = should_render

  def texture(self, asset_path: str, width: float | None = None, height: float | None = None,
              alpha_premultiply=False, keep_aspect_ratio=True, flip_x: bool = False) -> rl.Texture:
    if width is not None:
      width = round(width)
    if height is not None:
      height = round(height)

    cache_key = f"{asset_path}_{width}_{height}_{alpha_premultiply}_{keep_aspect_ratio}_{flip_x}"
    if cache_key in self._textures:
      return self._textures[cache_key]

    with as_file(ASSETS_DIR.joinpath(asset_path)) as fspath:
      image_obj = self._load_image_from_path(fspath.as_posix(), width, height, alpha_premultiply, keep_aspect_ratio, flip_x)
      texture_obj = self._load_texture_from_image(image_obj)

    # Set logical size so widget layout math stays at 1x coordinates
    if self._scale != 1.0 and width is not None and height is not None:
      texture_obj.width = width
      texture_obj.height = height

    self._textures[cache_key] = texture_obj
    return texture_obj

  def _load_image_from_path(self, image_path: str, width: int | None = None, height: int | None = None,
                            alpha_premultiply: bool = False, keep_aspect_ratio: bool = True, flip_x: bool = False) -> rl.Image:
    """Load and resize an image, storing it for later automatic unloading."""
    image = rl.load_image(image_path)

    # A missing/failed asset load returns a zero-sized image; dividing by its
    # width below would ZeroDivisionError and take the whole ui down. Log it
    # and hand back a blank 1x1 so the widget renders without the icon.
    if image.width == 0 or image.height == 0:
      cloudlog.error(f"failed to load asset image: {image_path}")
      return rl.gen_image_color(1, 1, rl.BLANK)

    if alpha_premultiply:
      rl.image_alpha_premultiply(image)

    # Scale up load size for sharper rendering, capped at source resolution
    if self._scale != 1.0 and width is not None and height is not None:
      width = min(int(width * self._scale), image.width)
      height = min(int(height * self._scale), image.height)

    if width is not None and height is not None:
      same_dimensions = image.width == width and image.height == height

      # Resize with aspect ratio preservation if requested
      if not same_dimensions:
        if keep_aspect_ratio:
          orig_width = image.width
          orig_height = image.height

          scale_width = width / orig_width
          scale_height = height / orig_height

          # Calculate new dimensions
          scale = min(scale_width, scale_height)
          new_width = int(orig_width * scale)
          new_height = int(orig_height * scale)

          rl.image_resize(image, new_width, new_height)
        else:
          rl.image_resize(image, width, height)
    else:
      assert keep_aspect_ratio, "Cannot resize without specifying width and height"

    if flip_x:
      rl.image_flip_horizontal(image)

    return image

  def _load_texture_from_image(self, image: rl.Image) -> rl.Texture:
    """Make a texture from the image and unload the image."""
    texture = rl.load_texture_from_image(image)
    # Set texture filtering to smooth the result
    rl.set_texture_filter(texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
    # prevent artifacts from wrapping coordinates
    rl.set_texture_wrap(texture, rl.TextureWrap.TEXTURE_WRAP_CLAMP)

    rl.unload_image(image)
    return texture

  def close_ffmpeg(self):
    if self._ffmpeg_thread is not None:
      # Signal thread to stop, send sentinel, then wait for it to drain
      assert self._ffmpeg_stop_event is not None and self._ffmpeg_queue is not None
      self._ffmpeg_stop_event.set()
      self._ffmpeg_queue.put(None)
      self._ffmpeg_thread.join(timeout=30)

    if self._ffmpeg_proc is not None:
      assert self._ffmpeg_proc.stdin is not None
      self._ffmpeg_proc.stdin.flush()
      self._ffmpeg_proc.stdin.close()
      try:
        self._ffmpeg_proc.wait(timeout=30)
      except subprocess.TimeoutExpired:
        self._ffmpeg_proc.terminate()
        self._ffmpeg_proc.wait()

  def close(self):
    if getattr(self, '_closing', False) or not rl.is_window_ready():
      return
    self._closing = True
    # Diagnostics for the RLSW segfault: a window close that lands while any
    # code path still renders is fatal on the COMMA backend, so leave a
    # timestamped marker with the caller in swaglog.
    cloudlog.warning("gui_app: closing raylib window",
                     extra={"caller": "".join(traceback.format_stack(limit=8))})

    # EGL imports are not owned by the window's GL context. Widget reference
    # cycles can keep their destructors from running before CloseWindow.
    from openpilot.system.ui.lib.egl import destroy_all_egl_images
    destroy_all_egl_images()

    for texture in self._textures.values():
      rl.unload_texture(texture)
    self._textures = {}

    for font in self._fonts.values():
      rl.unload_font(font)
    self._fonts = {}
    for font in self._fallback_fonts.values():
      rl.unload_font(font)
    self._fallback_fonts = {}
    self._fallback_chars = {}
    self._fallback_pending = set()

    if self._render_texture is not None:
      rl.unload_render_texture(self._render_texture)
      self._render_texture = None

    if self._burn_in_shader:
      rl.unload_shader(self._burn_in_shader)
      self._burn_in_shader = None

    if not PC:
      self._mouse.stop()

    self.close_ffmpeg()

    rl.close_window()

  @property
  def mouse_events(self) -> list[MouseEvent]:
    return self._mouse_events

  @property
  def last_mouse_event(self) -> MouseEvent:
    return self._last_mouse_event

  def render(self):
    try:
      if self._profile_render_frames > 0:
        import cProfile
        self._render_profiler = cProfile.Profile()
        self._render_profile_start_time = time.monotonic()
        self._render_profiler.enable()

      while not (self._window_close_requested or rl.window_should_close()):
        frame_start = time.monotonic()

        # The COMMA backend hardcodes window_should_close() to False, so a
        # window torn down underneath us (signal handler, external close) is
        # otherwise invisible to this loop. Never draw against a dead window.
        if not rl.is_window_ready():
          time.sleep(1 / self._target_fps)
          yield False, 0.0, 0.0
          continue

        # Same for the RLSW context being zeroed out-of-band: any draw would
        # segfault inside swTexCoord2f, and window_should_close() cannot see
        # it. Log the transition once (frame count + wall clock identify the
        # trigger event), then exit so manager restarts us with a fresh
        # renderer instead of freezing on a black screen forever.
        if self._rlsw_sentinel is not None and not self._rlsw_sentinel.healthy():
          if self._rlsw_sentinel.record_death(self._frame):
            cloudlog.error("RLSW context zeroed by an out-of-band teardown; exiting for restart",
                           extra={"frame": self._frame})
            print(f"gui_app: RLSW context zeroed out-of-band at frame {self._frame}; exiting for restart", flush=True)
            os._exit(1)

        if PC:
          # Thread is not used on PC, need to manually add mouse events
          self._mouse._handle_mouse_event()

        # Store all mouse events for the current frame
        self._mouse_events = self._mouse.get_events()
        # ignore additional fingers to avoid jumping
        for mouse_event in self._mouse_events:
          if mouse_event.slot == 0:
            self._last_mouse_event = mouse_event

        # Skip rendering when screen is off
        if not self._should_render:
          if PC:
            rl.poll_input_events()
          # _monitor_fps does not run on this path, so an idle (screen-off)
          # stretch would leave the last low reading in place and keep tripping
          # the drop warning every FPS_LOG_INTERVAL. Reset the window instead.
          self._fps_window_start = time.monotonic()
          self._fps_window_frames = 0
          self._fps_measured = float(self._target_fps)
          time.sleep(1 / min(self._target_fps, _DEFAULT_FPS))
          yield False, 0.0, 0.0
          continue

        # Between frames only: swapping the atlas mid-draw would invalidate a bound texture.
        self._apply_pending_language()
        self._rebake_pending_fallback()

        if self._render_texture:
          rl.begin_texture_mode(self._render_texture)
        else:
          rl.begin_drawing()

        if self._scale != 1.0:
          rl.rl_push_matrix()
          rl.rl_scalef(self._scale, self._scale, 1.0)

        # Allow a Widget to still run a function regardless of the stack depth
        for tick in self._nav_stack_ticks:
          tick()

        # Only render top widgets, and none under one covering the screen
        widgets = self._nav_stack[-self._nav_stack_widgets_to_render:]
        if widgets and widgets[-1].covers_screen:
          widgets = widgets[-1:]
        if not (widgets and widgets[0].paints_background):
          rl.clear_background(rl.BLACK)
        for widget in widgets:
          widget.render(rl.Rectangle(0, 0, self.width, self.height))

        frame_time = rl.get_frame_time()
        cpu_time = time.monotonic() - frame_start
        yield True, frame_time, cpu_time

        if self._scale != 1.0:
          rl.rl_pop_matrix()

        if self._dim_color.a > 0:
          rl.draw_rectangle(0, 0, self._scaled_width, self._scaled_height, self._dim_color)

        if self._render_texture:
          rl.end_texture_mode()
          rl.begin_drawing()
          rl.clear_background(rl.BLACK)
          src_rect = rl.Rectangle(0, 0, float(self._scaled_width), -float(self._scaled_height))
          dst_rect = rl.Rectangle(0, 0, float(self._scaled_width), float(self._scaled_height))
          texture = self._render_texture.texture
          if texture:
            if BURN_IN_MODE and self._burn_in_shader:
              rl.begin_shader_mode(self._burn_in_shader)
              rl.draw_texture_pro(texture, src_rect, dst_rect, rl.Vector2(0, 0), 0.0, rl.WHITE)
              rl.end_shader_mode()
            else:
              rl.draw_texture_pro(texture, src_rect, dst_rect, rl.Vector2(0, 0), 0.0, rl.WHITE)

        if self._show_fps:
          rl.draw_fps(10, 10)

        if self._show_touches:
          self._draw_touch_points()

        if self._show_mouse_coords:
          self._draw_mouse_coordinates(gui_app.font(FontWeight.SEMI_BOLD))

        if self._grid_size > 0:
          self._draw_grid()

        if BURN_IN_MODE and self._render_texture is None:
          screen = rl.cpu.screen()
          screen[:] = BURN_IN_COLORS[screen[..., 2]]

        rl.end_drawing()

        if RECORD:
          if self._render_texture is not None:
            image = rl.load_image_from_texture(self._render_texture.texture)
            data_size = image.width * image.height * 4
            data = image.to_bytes(data_size)
            self._ffmpeg_queue.put(data)  # Async write via background thread
            rl.unload_image(image)
          else:
            self._ffmpeg_queue.put(rl.cpu.screen().tobytes())  # Async write via background thread

        self._monitor_fps()
        self._frame += 1

        # Compensated pacing (see set_target_fps above): aim each frame at the
        # period boundary measured from its own start, so draw time is charged
        # against the period instead of being added on top of a full sleep.
        # A busy-wait tail was tried and made things worse (13 fps): it competed
        # with the UI's own worker threads for the CPU it was trying to save.
        if not PC and not OFFSCREEN:
          remaining = (1.0 / self._target_fps) - (time.monotonic() - frame_start)
          if remaining > 0:
            time.sleep(remaining)

        if self._profile_render_frames > 0 and self._frame >= self._profile_render_frames:
          self._output_render_profile()
    except KeyboardInterrupt:
      pass

  def font(self, font_weight: FontWeight = FontWeight.NORMAL) -> rl.Font:
    if font_weight not in self._fonts:
      # For languages need unifont, load OpFont instead of Inter (except labels font)
      active_lang = getattr(self, "_active_lang_code", multilang.language)
      if multilang.requires_font_fallback() and font_weight != FontWeight.UNIFONT:
        filename = _opfont_filename(font_weight.value, active_lang)
      else:
        filename = font_weight.value
      with as_file(FONT_DIR) as fspath:
        fnt_path = fspath / filename
        # Fall back to Regular weight if requested weight doesn't exist
        if not fnt_path.exists() and multilang.requires_font_fallback():
          filename = f"OpFont-Regular-{active_lang}.fnt"
          fnt_path = fspath / filename
        # raylib_nb's load_font_ex has no BMFont (.fnt) path: for the pre-baked
        # CJK atlases it always returns GetFontDefault(). Upstream keeps trying
        # and logging an ERROR on every font-cache rebuild; we know up front
        # that this loader cannot use them, so skip the doomed attempt and go
        # straight to the OTF + codepoints bake. The resulting font is exactly
        # the old fallback, minus one failed load and one ERROR per weight.
        # Revisit only if raylib_nb ever exposes LoadBMFont.
        # UNIFONT is OpFont-Regular-Labels.fnt too, but that small labels atlas
        # loads fine and must keep its own path.
        if multilang.requires_font_fallback() and font_weight != FontWeight.UNIFONT and filename.endswith(".fnt"):
          _PREBAKED_FONT_FAILURES.add(filename)
        if fnt_path.exists() and filename not in _PREBAKED_FONT_FAILURES:
          # raylib_nb has no load_font shim; LoadFontEx with no codepoints is
          # the C LoadFont() equivalent (fontSize is ignored for .fnt atlases)
          font = rl.load_font_ex(fnt_path.as_posix(), 200, None, 0)
          # Detect LoadFontEx failure (raylib returns GetFontDefault() on
          # failure). Texture ids get recycled by the GL driver, so id
          # equality with the default font false-positives on loaded atlases;
          # compare identity features instead (default font: 95 glyphs @ 10px,
          # pre-baked OpFont atlases carry ~1000 glyphs).
          default_font = rl.get_font_default()
          if font.texture.id <= 0 or (font.glyphCount == default_font.glyphCount and font.baseSize == default_font.baseSize):
            # The atlas exists but this loader cannot use it. Record the failure
            # once per atlas: every later font-cache rebuild bakes directly.
            _PREBAKED_FONT_FAILURES.add(filename)
            cloudlog.error(f"Failed to load pre-baked font {filename}; texture id={font.texture.id}")
            if multilang.requires_font_fallback():
              cloudlog.warning(f"Baking CJK fallback for {active_lang} from {NOTO_FONTS[active_lang]}")
              font = self._load_or_bake_cjk_font(active_lang)
        elif multilang.requires_font_fallback():
          # Atlas missing, or already known to be unloadable on this build.
          # Bake on-demand from the source TTF/OTF so the UI remains usable.
          if not fnt_path.exists():
            cloudlog.warning(f"OpFont atlas missing for {active_lang}; baking fallback from {NOTO_FONTS[active_lang]}")
          font = self._load_or_bake_cjk_font(active_lang)
        else:
          font = rl.load_font_ex(fnt_path.as_posix(), 200, None, 0)
        rl.set_texture_filter(font.texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
        self._fonts[font_weight] = font
        self._weight_by_object[id(font)] = font_weight
    return self._fonts[font_weight]

  def current_font(self, font: rl.Font) -> rl.Font:
    """Resolve a possibly stale Font (cached by a widget before a language switch) to the
    live font of the same weight. Old atlases are unloaded on switch, so drawing/measuring
    with a cached object renders nothing; this keeps those references valid transparently."""
    weight = self._weight_by_object.get(id(font))
    if weight is None:
      return font  # not one of our weight fonts (e.g. a baked CJK fallback)
    return self._fonts.get(weight, font)

  def _load_or_bake_cjk_font(self, language: str) -> rl.Font:
    """Return a ready-to-use CJK font when the pre-baked OpFont atlas is absent.

    The atlas is built from the language's .po translation plus ASCII and common
    UI symbols, matching the character set used by the normal fallback path.
    """
    chars = set(map(chr, range(32, 127))) | set(EXTRA_FONT_CHARS)
    try:
      chars.update(TRANSLATIONS_DIR.joinpath(f"app_{language}.po").read_text(encoding="utf-8"))
    except FileNotFoundError:
      cloudlog.error(f"No translation file found for language: {language}")
    return self._bake_fallback_font(language, chars)

  def _bake_fallback_font(self, language: str, chars: set[str]) -> rl.Font:
    codepoints = sorted(map(ord, chars))
    codepoint_buffer = rl.ffi.new("int[]", codepoints)
    with as_file(FONT_DIR) as fspath:
      font = rl.load_font_ex((fspath / NOTO_FONTS[language]).as_posix(), 48,
                             rl.ffi.cast("int *", codepoint_buffer), len(codepoints))
    rl.gen_texture_mipmaps(font.texture)
    rl.set_texture_filter(font.texture, rl.TextureFilter.TEXTURE_FILTER_TRILINEAR)
    return font

  def fallback_scale(self, font: rl.Font) -> float:
    """Size compensation for a non-primary font, measured from its own metrics.

    A well-formed CJK font renders a full-width ideograph/syllable with advance == font_size
    (1 em), so no compensation is needed. The stripped `.otf` subsets shipped in
    `selfdrive/assets/fonts` are only ~0.68 em wide, which is what the old blanket
    FALLBACK_FONT_SCALE = 1.25 was papering over -- and that constant also hit the pre-baked
    OpFont atlases, making every CJK string 25% larger (and blurrier) than the Latin text
    beside it. Measure instead of hardcoding: probe full-width glyphs only, ignore fonts that
    have none (Thai is narrow by design).
    """
    key = id(font)
    cached = _FALLBACK_SCALE_CACHE.get(key)
    if cached is not None:
      return cached

    scale = FALLBACK_FONT_SCALE
    probe_size = 100.0
    for probe in ("中", "あ", "한"):
      try:
        width = float(rl.measure_text_ex(font, probe, probe_size, 0).x)  # noqa: TID251
      except Exception:
        width = 0.0
      if width > 1.0:
        scale = min(1.5, max(1.0, probe_size / width))
        break
    else:
      # 没有全宽字形（泰文/拉丁等）：按原样绘制
      scale = 1.0

    _FALLBACK_SCALE_CACHE[key] = scale
    return scale

  def fallback_font(self, text: str = "") -> rl.Font:
    language = multilang.language
    # 缓存键用「字体所属 locale」而不是 UI 语言本身：同一次渲染里中文界面也要画
    # 한국어 / ไทย，那两串必须走 ko / th 字体（见 fallback_font_key）。
    font_key = fallback_font_key(language, text)
    if font_key == PRIMARY_FONT:
      # 不改字体（西里尔等由 Inter 覆盖）；GUI 路径需要一个具体字体，给主字体。
      return self.font()
    if font_key not in NOTO_FONTS:
      # 该语言压根没有 Noto fallback（en/de/fr/es…）。text=None 时 fallback_font_key
      # 直接返回语言本身，于是这里会拿到 "en" —— 之前会 NOTO_FONTS["en"] KeyError
      # 直接打死 UI 线程。没有"另一种字体"可用就交回主字体。
      return self.font()
    if font_key not in self._fallback_fonts:
      chars = set(map(chr, range(32, 127))) | set(EXTRA_FONT_CHARS)
      chars.update(TRANSLATIONS_DIR.joinpath(f"app_{language}.po").read_text(encoding="utf-8"))
      self._fallback_chars[language] = chars
      self._fallback_fonts[language] = self._bake_fallback_font(language, chars)

    baked = self._fallback_chars[language]
    for char in text:
      if char not in baked:
        self._fallback_pending.add(char)

    return self._fallback_fonts[language]

  def _rebake_pending_fallback(self) -> None:
    # imported here: both modules import font_fallback from this one
    from openpilot.system.ui.lib import text_measure, wrap_text

    if not self._fallback_pending or not self.allow_font_rebake:
      # Onroad: leave the queue alone so these glyphs get baked next time we are parked.
      return

    pending, self._fallback_pending = self._fallback_pending, set()
    language = multilang.language
    baked = self._fallback_chars.get(language)
    if baked is None:
      return

    # Record every queued codepoint as seen even when it cannot be baked, otherwise a
    # character the font has no glyph for re-queues itself on every frame.
    chars = baked | pending
    self._fallback_chars[language] = chars
    if len(chars) > FALLBACK_ATLAS_MAX_CODEPOINTS:
      cloudlog.warning(f"fallback atlas at ceiling ({len(baked)} codepoints), not baking {len(pending)} new ones")
      return

    old_font = self._fallback_fonts[language]
    try:
      font = self._bake_fallback_font(language, chars)
    except Exception:
      # Keep drawing with the old atlas; manager does not restart a crashed ui.
      cloudlog.exception("failed to grow fallback atlas")
      return

    # load_font_ex hands back the default font instead of raising when it cannot load,
    # so a bare try/except would swap in that stub and free the atlas that still works.
    default_id = rl.get_font_default().texture.id
    if font.texture.id <= 0 or font.texture.id == default_id:
      cloudlog.error("fallback atlas bake produced an invalid font, keeping the old one")
      if font.texture.id > 0 and font.texture.id != default_id:
        rl.unload_font(font)
      return

    # raygui stores the Font by value, so a copy of old_font outlives the unload below.
    # Without raygui (new AGNOS) there is no global font to keep in sync; widgets set
    # their own font explicitly on every draw_text_ex, so just skip the global swap.
    current_gui_font = gui_get_font()
    if current_gui_font is not None and current_gui_font.texture.id == old_font.texture.id:
      gui_set_font(font)

    self._fallback_fonts[language] = font
    rl.unload_font(old_font)

    # Both caches key on font.texture.id, which raylib recycles: stale entries from a freed
    # atlas would collide with the new one and hand back widths measured against '?' glyphs.
    text_measure.clear_cache()
    wrap_text.clear_cache()

    cloudlog.debug(f"fallback atlas grew to {len(chars)} codepoints (+{len(pending)})")

  @property
  def width(self):
    return self._width

  @property
  def height(self):
    return self._height

  def _load_fonts(self):
    # Lazy, language-aware font loading. Set the active language then load
    # the NORMAL weight via font(), which picks OpFont (CJK-capable) over Inter
    # when the current language requires unifont. Loading all weights eagerly
    # here would bypass font()'s OpFont selection and render tofu for non-Latin
    # languages at startup.
    self._active_lang_code = multilang.language
    gui_set_font(self.font(FontWeight.NORMAL))

  def on_language_changed(self, lang_code: str):
    # Called from a click callback while a frame is being drawn. Only record the request;
    # the font atlases are rebuilt between frames (_apply_pending_language) to avoid
    # swapping GL font textures mid-draw, which leaves the screen black / textless until reboot.
    self._pending_language = lang_code

  def add_language_change_listener(self, callback: Callable[[], None]) -> None:
    """Register a callback invoked after a language switch has been applied
    (fonts rebuilt, between frames). Used by layouts whose widget texts were
    evaluated at construction time so they can rebuild with the new language."""
    if callback not in self._language_change_listeners:  # bound methods compare by (self, func)
      self._language_change_listeners.append(callback)

  def _apply_pending_language(self) -> None:
    lang_code = self._pending_language
    if lang_code is None:
      return
    self._pending_language = None

    # Reload the same weights for the new language
    old_weights = list(self._fonts.keys())
    old_fonts = list(self._fonts.values())
    self._fonts = {}
    self._active_lang_code = lang_code
    for weight in old_weights:
      self.font(weight)
    # Now safe to unload old fonts. Any widget still holding one of these objects is
    # transparently remapped to the new same-weight font via current_font()/font_fallback().
    for f in old_fonts:
      rl.unload_font(f)
    gui_set_font(self.font(FontWeight.NORMAL))
    from openpilot.system.ui.lib import text_measure, wrap_text
    text_measure._cache.clear()
    wrap_text._cache.clear()
    # Fonts are live again; now let construction-time texts rebuild themselves.
    for callback in self._language_change_listeners:
      try:
        callback()
      except Exception:
        cloudlog.exception(f"language change listener failed: {callback}")

  def _set_styles(self):
    # raygui only; no-op on AGNOS images whose pyray has no raygui compiled in.
    if not _raygui_available():
      return
    rl.gui_set_style(rl.GuiControl.DEFAULT, rl.GuiControlProperty.BORDER_WIDTH, 0)
    rl.gui_set_style(rl.GuiControl.DEFAULT, rl.GuiDefaultProperty.TEXT_SIZE, DEFAULT_TEXT_SIZE)
    rl.gui_set_style(rl.GuiControl.DEFAULT, rl.GuiDefaultProperty.BACKGROUND_COLOR, rl.color_to_int(rl.BLACK))
    rl.gui_set_style(rl.GuiControl.DEFAULT, rl.GuiControlProperty.TEXT_COLOR_NORMAL, rl.color_to_int(DEFAULT_TEXT_COLOR))
    rl.gui_set_style(rl.GuiControl.DEFAULT, rl.GuiControlProperty.BASE_COLOR_NORMAL, rl.color_to_int(rl.Color(50, 50, 50, 255)))

  def _patch_text_functions(self):
    # Wrap pyray text APIs to apply a global text size scale so our px sizes match Qt,
    # and to render any emoji codepoints from a separate color font atlas.
    if not hasattr(rl, "_orig_draw_text_ex"):
      rl._orig_draw_text_ex = rl.draw_text_ex

    def _draw_text_ex_scaled(font, text, position, font_size, spacing, tint):
      font = font_fallback(font, text)
      from openpilot.system.ui.lib.emoji import draw_text_with_emojis
      return draw_text_with_emojis(font, text, position, font_size, spacing, tint)

    vars(rl).update(draw_text_ex=_draw_text_ex_scaled)

  def _patch_scissor_mode(self):
    if self._scale == 1.0:
      return

    orig_begin_scissor_mode = vars(rl).setdefault("_orig_begin_scissor_mode", rl.begin_scissor_mode)

    def _begin_scissor_mode_scaled(x, y, width, height):
      return orig_begin_scissor_mode(
        int(x * self._scale), int(y * self._scale),
        int(math.ceil(width * self._scale)), int(math.ceil(height * self._scale)))

    vars(rl).update(begin_scissor_mode=_begin_scissor_mode_scaled)

  def _set_log_callback(self):
    def trace_log_callback(log_level, text_str):
      if log_level == rl.TraceLogLevel.LOG_ERROR:
        cloudlog.error(f"raylib: {text_str}")
      elif log_level == rl.TraceLogLevel.LOG_WARNING:
        cloudlog.warning(f"raylib: {text_str}")
      elif log_level == rl.TraceLogLevel.LOG_INFO:
        cloudlog.info(f"raylib: {text_str}")
      elif log_level == rl.TraceLogLevel.LOG_DEBUG:
        cloudlog.debug(f"raylib: {text_str}")
      elif log_level == rl.TraceLogLevel.LOG_FATAL:
        cloudlog.error(f"raylib: FATAL: {text_str}")
      else:
        cloudlog.error(f"raylib: Unknown level {log_level}: {text_str}")

    # ensure we get all the logs forwarded to us
    rl.set_trace_log_level(rl.TraceLogLevel.LOG_DEBUG)

    # Store callback reference
    self._trace_log_callback = trace_log_callback
    rl.set_trace_log_callback(self._trace_log_callback)

  def _monitor_fps(self):
    # Measured over a 1 s window (see __init__); rl.get_fps() is not usable
    # while the frame limiter is off.
    now = time.monotonic()
    self._fps_window_frames += 1
    elapsed = now - self._fps_window_start
    if elapsed >= 1.0:
      self._fps_measured = self._fps_window_frames / elapsed
      self._fps_window_frames = 0
      self._fps_window_start = now
    fps = self._fps_measured

    # Log FPS drop below threshold at regular intervals
    if fps < self._target_fps * FPS_DROP_THRESHOLD:
      current_time = time.monotonic()
      if current_time - self._last_fps_log_time >= FPS_LOG_INTERVAL:
        cloudlog.warning(f"FPS dropped below {self._target_fps}: {fps}")
        self._last_fps_log_time = current_time

    # Strict mode: terminate UI if FPS drops too much
    if STRICT_MODE and fps < self._target_fps * FPS_CRITICAL_THRESHOLD:
      cloudlog.error(f"FPS dropped critically below {fps}. Shutting down UI.")
      self.close_ffmpeg()
      os._exit(1)

    self._watch_for_render_stall(fps)

  def _watch_for_render_stall(self, fps: float):
    """Turn a frozen screen into a restart instead of a power cycle.

    This loop keeps iterating while it draws nothing, so the kick_watchdog() in
    ui.py stays fresh and restart_if_crash never sees a death: the panel holds
    the last frame it managed to swap and every watchdog believes the UI is
    healthy. The frame rate read here is the only thing that knows otherwise.

    The stall clock only starts once this loop has been healthy at least once,
    so a first boot that is slow to bake fonts and load models is not mistaken
    for a freeze and turned into a restart loop.
    """
    healthy = fps >= self._target_fps * FPS_DROP_THRESHOLD
    frozen = fps < self._target_fps * FPS_CRITICAL_THRESHOLD
    if healthy:
      self._fps_healthy = True

    if not (self._fps_healthy and frozen):
      # Recovered, merely slow, or never got going: nothing is stalled.
      self._render_stall_since = None
      return

    now = time.monotonic()
    if self._render_stall_since is None:
      self._render_stall_since = now
      return

    stalled_s = now - self._render_stall_since
    if stalled_s < FPS_STALL_DUMP_S:
      return

    dump_path = self._dump_stall_stacks(fps, stalled_s)
    cloudlog.error(f"render stalled at {fps} fps for {stalled_s:.0f}s, stacks in {dump_path}; exiting for a restart")
    self.close_ffmpeg()
    os._exit(1)

  def _dump_stall_stacks(self, fps: float, stalled_s: float) -> str:
    """Write every thread's stack to the log dir; the next freeze is then readable."""
    path = f"{FPS_STALL_DUMP_DIR}/ui_render_stall_{os.getpid()}_{int(time.monotonic())}.log"
    try:
      with open(path, 'w') as f:
        f.write(f"render stall: {stalled_s:.1f}s at {fps} fps (target {self._target_fps})\n")
        f.write(f"frame {self._frame}, should_render {self._should_render}, scale {self._scale}\n")
        faulthandler.dump_traceback(file=f, all_threads=True)
    except OSError:
      return "(could not be written)"
    return path

  def _draw_touch_points(self):
    current_time = time.monotonic()

    for mouse_event in self._mouse_events:
      if mouse_event.left_pressed:
        self._mouse_history.clear()
      self._mouse_history.append(MousePosWithTime(mouse_event.pos.x * self._scale, mouse_event.pos.y * self._scale, current_time))

    # Remove old touch points that exceed the timeout
    while self._mouse_history and (current_time - self._mouse_history[0].t) > TOUCH_HISTORY_TIMEOUT:
      self._mouse_history.popleft()

    if self._mouse_history:
      mouse_pos = self._mouse_history[-1]
      rl.draw_circle(int(mouse_pos.x), int(mouse_pos.y), 15, rl.RED)
      for idx, mouse_pos in enumerate(self._mouse_history):
        perc = idx / len(self._mouse_history)
        color = rl.Color(min(int(255 * (1.5 - perc)), 255), int(min(255 * (perc + 0.5), 255)), 50, 255)
        rl.draw_circle(int(mouse_pos.x), int(mouse_pos.y), 5, color)

  def _draw_grid(self):
    grid_color = rl.Color(60, 60, 60, 255)
    # Draw vertical lines
    x = 0
    while x <= self._scaled_width:
      rl.draw_line(x, 0, x, self._scaled_height, grid_color)
      x += self._grid_size
    # Draw horizontal lines
    y = 0
    while y <= self._scaled_height:
      rl.draw_line(0, y, self._scaled_width, y, grid_color)
      y += self._grid_size

  def _output_render_profile(self):
    import io
    import pstats

    assert self._render_profiler is not None
    self._render_profiler.disable()
    assert self._render_profile_start_time is not None
    elapsed_ms = (time.monotonic() - self._render_profile_start_time) * 1e3
    avg_frame_time = elapsed_ms / self._frame if self._frame > 0 else 0

    stats_stream = io.StringIO()
    pstats.Stats(self._render_profiler, stream=stats_stream).sort_stats("cumtime").print_stats(PROFILE_STATS)
    print("\n=== Render loop profile ===")
    print(stats_stream.getvalue().rstrip())

    green = "\033[92m"
    reset = "\033[0m"
    print(f"\n{green}Rendered {self._frame} frames in {elapsed_ms:.1f} ms{reset}")
    print(f"{green}Average frame time: {avg_frame_time:.2f} ms ({1000/avg_frame_time:.1f} FPS){reset}")
    sys.exit(0)

  def _calculate_auto_scale(self) -> float:
     # Create temporary window to query monitor info
    rl.init_window(1, 1, "")
    w, h = rl.get_monitor_width(0), rl.get_monitor_height(0)
    rl.close_window()

    if w == 0 or h == 0 or (w >= self._width and h >= self._height):
      return 1.0

    # Apply 0.95 factor for window decorations/taskbar margin
    return max(0.3, min(w / self._width, h / self._height) * 0.95)

  @staticmethod
  def _default_width() -> int:
    return 2160 if GuiApplication.big_ui() else 536

  @staticmethod
  def _default_height() -> int:
    return 1080 if GuiApplication.big_ui() else 240

  @staticmethod
  def big_ui() -> bool:
    return HARDWARE.get_device_type() in ('tici', 'tizi') or BIG_UI


gui_app = GuiApplication()


# ---------------------------------------------------------------------------
# Backward-compat shim: upstream master-c3 refactored the text-alignment
# enums into rl.GuiTextAlignment / rl.GuiTextAlignmentVertical (with
# TEXT_ALIGN_* member names). Local UI widgets (sunnypilot/system/ui) were
# written against the older TextAlignment / TextAlignmentVertical enums.
# Values are identical, so re-export them here so the merge does not break
# the UI on startup (ImportError: cannot import name 'TextAlignment').
# ---------------------------------------------------------------------------
from enum import IntEnum


class TextAlignment(IntEnum):
  LEFT = 0
  CENTER = 1
  RIGHT = 2


class TextAlignmentVertical(IntEnum):
  TOP = 0
  MIDDLE = 1
  BOTTOM = 2
