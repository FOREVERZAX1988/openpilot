#!/usr/bin/env python3
"""Toyota AGNOS shared UI kit - single source of truth for the AGNOS look.

Colors, type scale and drawing helpers used by every AGNOS system screen:
  * agnos-builder scripts:  carrot_tici_setup.py, carrot_mici_setup.py
  * sunnypilot (sp):        system/ui/tici_reset.py, mici_reset.py,
                            tici_updater.py, mici_updater.py

The very same file lives at openpilot/system/ui/lib/carrot_ui_kit.py in the
sp checkout and is injected into BOTH the setup and the reset zipapp by
scripts/build_carrot_setup.py. Keep the two copies byte-identical
(scripts/validate_carrot_inputs.sh checks the hash).

Usage:
    from openpilot.system.ui.lib import carrot_ui_kit as ui
    ui.draw_background(rect)                          # brand gradient (cached geometry)
    ui.draw_card(card_rect, glow=ui.GLOW_ACCENT)      # glass card, optional glow color
    ui.draw_pill(chip, "已连接", 26, ui.PILL_BG, ui.SUCCESS, ui.BORDER)
    ui.draw_spinner(cx, cy, 96)                       # indeterminate activity dots
    ui.draw_progress_bar(bar, 42.0)                   # 0..100 or indeterminate=True
    ui.draw_brand(rect, version)                      # TOYOTA AGNOS + version chip
    ui.draw_check(cx, cy, size)                       # vector check mark

Notes
  * Background geometry/colors are cached per (w, h, danger, compact) so the
    per-frame cost is drawing only - no per-frame _mix()/loop-math.
  * Render-texture caching was deliberately NOT used: the device GLES path
    cannot be validated off-device (a silent black FBO would be worse than a
    few dozen extra draw calls).
  * `rl` is resolved from openpilot.system.ui.lib.application so the kit
    always draws with the same raylib binding as the importing app stack
    (pyray in the setup zipapp, raylib_nb in the reset zipapp / sp checkout).
"""
import math

# The kit must draw through the SAME binding as the app stack that imports it:
#   * setup zipapp  -> older pyray stack  (application.py / widgets use pyray)
#   * reset zipapp  * sp checkout (reset / updater) -> raylib_nb stack
# Passing e.g. a pyray Rectangle into a raylib_nb draw call (or vice versa)
# would mix two incompatible bindings, so resolve the module the application
# module itself uses instead of hard-coding one.
from openpilot.system.ui.lib import application as _application

rl = getattr(_application, "rl", None)
if rl is None:  # pragma: no cover - minimal stubs without application.rl
  try:
    import raylib_nb as rl  # type: ignore
  except ImportError:
    import pyray as rl  # type: ignore

from openpilot.system.ui.lib.application import FontWeight, TextAlignment, TextAlignmentVertical
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import gui_label

# ---------------------------------------------------------------------------
# Palette
# ---------------------------------------------------------------------------
BG_TOP = rl.Color(5, 9, 18, 255)
BG_BOTTOM = rl.Color(11, 20, 40, 255)
CARD = rl.Color(15, 23, 42, 235)
CARD_HI = rl.Color(22, 35, 61, 245)
CARD_PRESSED = rl.Color(28, 45, 78, 250)
CARD_SUNK = rl.Color(10, 16, 30, 220)
BORDER = rl.Color(255, 255, 255, 24)
BORDER_HI = rl.Color(56, 189, 248, 180)
ACCENT = rl.Color(56, 189, 248, 255)
ACCENT2 = rl.Color(59, 130, 246, 255)
ACCENT_FILL = rl.Color(125, 211, 252, 255)
ACCENT_SOFT = rl.Color(56, 189, 248, 46)
ACCENT_EDGE = rl.Color(186, 230, 253, 180)
TEXT = rl.Color(241, 245, 249, 255)
TEXT_DIM = rl.Color(148, 163, 184, 255)
TEXT_FAINT = rl.Color(100, 116, 139, 255)
SUCCESS = rl.Color(52, 211, 153, 255)
SUCCESS_FILL = rl.Color(16, 185, 129, 255)
SUCCESS_EDGE = rl.Color(167, 243, 208, 160)
AMBER = rl.Color(251, 191, 36, 255)
AMBER_SOFT = rl.Color(251, 191, 36, 36)
DANGER = rl.Color(248, 113, 113, 255)
DANGER_FILL = rl.Color(239, 68, 68, 255)
DANGER_EDGE = rl.Color(254, 202, 202, 140)
DANGER_SOFT = rl.Color(248, 113, 113, 42)
DANGER_CARD = rl.Color(60, 24, 30, 240)
DARK_TEXT = rl.Color(4, 12, 24, 255)
TRACK = rl.Color(255, 255, 255, 24)
PILL_BG = rl.Color(255, 255, 255, 16)
PILL_BG_SOFT = rl.Color(255, 255, 255, 14)
DISABLED_BG = rl.Color(30, 41, 59, 220)

# Glow colors (pass to draw_card(glow=...) / KitButton)
GLOW_ACCENT = rl.Color(56, 189, 248, 28)
GLOW_CARD = rl.Color(56, 189, 248, 32)
GLOW_DANGER = rl.Color(248, 113, 113, 26)
GLOW_RED = rl.Color(248, 113, 113, 30)

# ---------------------------------------------------------------------------
# Type scale - big screen (tici / tizi / c3, 2160x1080)
# ---------------------------------------------------------------------------
FS_DISPLAY = 104
FS_H1 = 76
FS_H2 = 50
FS_H3 = 42
FS_BODY = 33
FS_SMALL = 29
FS_CAPTION = 25
FS_MICRO = 22

# Type scale - compact screen (mici, 536x240)
M_TITLE = 32
M_H2 = 26
M_H3 = 22
M_BODY = 18
M_SMALL = 15
M_CAPTION = 13
M_MICRO = 11


def mix(a: rl.Color, b: rl.Color, t: float) -> rl.Color:
  """Linear blend a -> b (t clamped to 0..1)."""
  t = max(0.0, min(1.0, t))
  return rl.Color(int(a.r + (b.r - a.r) * t), int(a.g + (b.g - a.g) * t),
                  int(a.b + (b.b - a.b) * t), int(a.a + (b.a - a.a) * t))


def with_alpha(c: rl.Color, alpha: int) -> rl.Color:
  return rl.Color(c.r, c.g, c.b, max(0, min(255, int(alpha))))


def inflate(rect: rl.Rectangle, pad: float) -> rl.Rectangle:
  return rl.Rectangle(rect.x - pad, rect.y - pad, rect.width + pad * 2, rect.height + pad * 2)


# ---------------------------------------------------------------------------
# Background: deep navy vertical gradient + faint grid + soft corner glows.
# Geometry & band colors are cached; only the glow pulse needs per-frame math.
# ---------------------------------------------------------------------------
_BG_CACHE: dict[tuple, dict] = {}


def _bg_geometry(w: int, h: int, danger: bool, compact: bool) -> dict:
  key = (w, h, bool(danger), bool(compact))
  geo = _BG_CACHE.get(key)
  if geo is not None:
    return geo

  bands = 20 if compact else 36
  band_h = h / bands + 1
  band_colors = [mix(BG_TOP, BG_BOTTOM, i / max(1, bands - 1)) for i in range(bands)]

  grid_step = max(36, int(w / 16)) if compact else max(64, int(w / 24))
  xs, ys = [], []
  x = grid_step / 2
  while x < w:
    xs.append(x)
    x += grid_step
  y = grid_step / 2
  while y < h:
    ys.append(y)
    y += grid_step

  if compact:
    g1_pos, g2_pos = (w * 0.88, h * 0.04), (w * 0.08, h * 0.96)
    n1, n2, base1, base2 = 12, 10, 4, 3
    g1_span, g2_span = w * 0.34, w * 0.28
  else:
    g1_pos, g2_pos = (w * 0.86, h * 0.05), (w * 0.08, h * 0.95)
    n1, n2, base1, base2 = 18, 16, 5, 4
    g1_span, g2_span = w * 0.34, w * 0.30
  glows1 = [(int(g1_span * (i + 1) / n1), base1, 1 - i / n1) for i in range(n1)]
  glows2 = [(int(g2_span * (i + 1) / n2), base2, 1 - i / n2) for i in range(n2)]

  geo = {
    "band_h": band_h,
    "band_colors": band_colors,
    "grid": rl.Color(255, 255, 255, 8 if compact else 9),
    "xs": xs,
    "ys": ys,
    "glow1": (glows1, g1_pos, DANGER if danger else ACCENT),
    "glow2": (glows2, g2_pos, rl.Color(99, 102, 241, 255)),
  }
  if len(_BG_CACHE) > 24:
    _BG_CACHE.clear()
  _BG_CACHE[key] = geo
  return geo


def draw_background(rect: rl.Rectangle, danger: bool = False, compact: bool = False):
  """Brand background. danger=True swaps the top-right glow to red (reset)."""
  w, h = int(rect.width), int(rect.height)
  if w <= 0 or h <= 0:
    return
  geo = _bg_geometry(w, h, danger, compact)
  ox, oy = rect.x, rect.y

  for i, c in enumerate(geo["band_colors"]):
    rl.draw_rectangle_rec(rl.Rectangle(ox, oy + h * i / len(geo["band_colors"]), w, geo["band_h"]), c)

  grid = geo["grid"]
  for gx in geo["xs"]:
    rl.draw_line_ex(rl.Vector2(ox + gx, oy), rl.Vector2(ox + gx, oy + h), 1.0, grid)
  for gy in geo["ys"]:
    rl.draw_line_ex(rl.Vector2(ox, oy + gy), rl.Vector2(ox + w, oy + gy), 1.0, grid)

  pulse = 0.85 + 0.15 * math.sin(rl.get_time() * 0.8)
  for glows, (gx, gy), color in (geo["glow1"], geo["glow2"]):
    for r, alpha_base, frac in glows:
      alpha = int(alpha_base * pulse * frac)
      if alpha > 0:
        rl.draw_circle_v(rl.Vector2(ox + gx, oy + gy), r, rl.Color(color.r, color.g, color.b, alpha))


# ---------------------------------------------------------------------------
# Surfaces & bits
# ---------------------------------------------------------------------------
def draw_card(rect: rl.Rectangle, radius: float = 0.08, fill: rl.Color = CARD,
              border: rl.Color = BORDER, border_width: float = 2.0, glow: rl.Color = None,
              segments: int = 12):
  """Rounded card. glow is an optional rl.Color halo drawn behind the card."""
  if glow is not None:
    rl.draw_rectangle_rounded(inflate(rect, 6), radius, segments, glow)
  rl.draw_rectangle_rounded(rect, radius, segments, fill)
  if border_width > 0:
    rl.draw_rectangle_rounded_lines_ex(rect, radius, segments, border_width, border)


def draw_pill(rect: rl.Rectangle, text: str, size: int, bg: rl.Color, fg: rl.Color,
              border: rl.Color = None, weight=FontWeight.MEDIUM, pad: int = 28,
              border_width: float = 2.0, segments: int = 12):
  rl.draw_rectangle_rounded(rect, 1.0, segments, bg)
  if border is not None:
    rl.draw_rectangle_rounded_lines_ex(rect, 1.0, segments, border_width, border)
  gui_label(rl.Rectangle(rect.x + pad, rect.y, rect.width - pad * 2, rect.height), text, size, fg,
            weight, TextAlignment.CENTER, TextAlignmentVertical.MIDDLE, elide_right=False)


def draw_divider(x1: float, y: float, x2: float, alpha: int = 20, thickness: float = 2.0):
  rl.draw_line_ex(rl.Vector2(x1, y), rl.Vector2(x2, y), thickness, rl.Color(255, 255, 255, alpha))


def draw_spinner(cx: float, cy: float, radius: float, color: rl.Color = ACCENT, dots: int = 10,
                 base: float = 9.0, grow: float = 5.0, alpha0: int = 60, speed: float = 2.8):
  """Indeterminate activity indicator: a ring of dots fading around the circle."""
  t = rl.get_time()
  for i in range(dots):
    frac = (i + 1) / dots
    angle = t * speed + i * (math.tau / dots)
    px = cx + math.cos(angle) * radius
    py = cy + math.sin(angle) * radius
    alpha = int(alpha0 + (255 - alpha0) * frac)
    r = base + grow * frac
    rl.draw_circle_v(rl.Vector2(px, py), r, rl.Color(color.r, color.g, color.b, alpha))


def draw_progress_bar(rect: rl.Rectangle, value: float | None = None, color: rl.Color = ACCENT,
                      indeterminate: bool = False, segments: int = 12):
  """Rounded progress track. value is 0..100; None/indeterminate shows a sliding segment."""
  rl.draw_rectangle_rounded(rect, 1.0, segments, TRACK)
  if indeterminate or value is None:
    seg = rect.width * 0.26
    off = (rl.get_time() * 0.42) % 1.0
    rl.draw_rectangle_rounded(rl.Rectangle(rect.x + (rect.width - seg) * off, rect.y, seg, rect.height),
                              1.0, segments, color)
    return
  v = max(0.0, min(100.0, float(value)))
  if v <= 0:
    return
  width = max(rect.width * v / 100.0, 10)
  rl.draw_rectangle_rounded(rl.Rectangle(rect.x, rect.y, max(width, 18), rect.height), 1.0, segments,
                            rl.Color(color.r, color.g, color.b, 50))
  rl.draw_rectangle_rounded(rl.Rectangle(rect.x, rect.y, width, rect.height), 1.0, segments, color)


def draw_check(cx: float, cy: float, size: float, color: rl.Color = SUCCESS, thickness: float = None):
  """Vector check mark centered on (cx, cy); size is roughly the mark's bounding box."""
  th = thickness if thickness is not None else max(4.0, size * 0.13)
  p1 = rl.Vector2(cx - size * 0.34, cy + size * 0.02)
  p2 = rl.Vector2(cx - size * 0.08, cy + size * 0.28)
  p3 = rl.Vector2(cx + size * 0.38, cy - size * 0.26)
  rl.draw_line_ex(p1, p2, th, color)
  rl.draw_line_ex(p2, p3, th, color)


def draw_brand(rect: rl.Rectangle, version: str, margin: float = 80, danger: bool = False):
  """Top-left TOYOTA AGNOS lockup + top-right 'AGNOS <version>' chip (big screen)."""
  glow = DANGER if danger else ACCENT
  dot_x, dot_y = rect.x + margin + 12, rect.y + 54
  for i in range(5):
    rl.draw_circle_v(rl.Vector2(dot_x, dot_y), 20 - i * 4, rl.Color(glow.r, glow.g, glow.b, 40 + i * 36))
  rl.draw_circle_v(rl.Vector2(dot_x, dot_y), 8, TEXT)
  gui_label(rl.Rectangle(rect.x + margin + 42, rect.y + 26, 260, 56), "TOYOTA", 38, TEXT, FontWeight.BOLD,
            TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)
  gui_label(rl.Rectangle(rect.x + margin + 206, rect.y + 26, 240, 56), "AGNOS", 38, ACCENT, FontWeight.MEDIUM,
            TextAlignment.LEFT, TextAlignmentVertical.MIDDLE)
  ver = f"AGNOS {version}" if version else "AGNOS"
  chip_w = max(184, len(ver) * 18 + 52)
  chip = rl.Rectangle(rect.x + rect.width - margin - chip_w, rect.y + 30, chip_w, 48)
  draw_pill(chip, ver, 26, PILL_BG, TEXT_DIM, BORDER, FontWeight.MEDIUM, 20)


# ---------------------------------------------------------------------------
# Shared action button (setup / reset / updater)
# ---------------------------------------------------------------------------
class KitButton(Widget):
  """AGNOS pill button.

  style: "primary" (cyan accent) | "danger" (red) | "success" (green) |
         "neutral" (glass card) | "ghost" (outline only)
  """

  def __init__(self, label: str, callback=None, style: str = "primary", font_size: int = 52,
               radius: float = 0.28, segments: int = 12, ghost_border: float = 2.0):
    super().__init__()
    self._label = label
    self._style = style
    self._font_size = font_size
    self._radius = radius
    self._segments = segments
    self._ghost_border = ghost_border
    if callback is not None:
      self.set_click_callback(callback)

  def set_text(self, label: str):
    self._label = label

  def _render(self, _):
    r = self._rect
    enabled = self.enabled
    pressed = self.is_pressed and enabled
    radius = self._radius
    seg = self._segments

    if not enabled:
      draw_card(r, radius, DISABLED_BG, BORDER, self._ghost_border, segments=seg)
      fg, weight = TEXT_FAINT, FontWeight.BOLD
    elif self._style == "primary":
      rl.draw_rectangle_rounded(inflate(r, 6), radius, seg, with_alpha(ACCENT, 48 if pressed else 28))
      rl.draw_rectangle_rounded(r, radius, seg, ACCENT_FILL if pressed else ACCENT)
      rl.draw_rectangle_rounded_lines_ex(r, radius, seg, self._ghost_border, ACCENT_EDGE)
      fg, weight = DARK_TEXT, FontWeight.BOLD
    elif self._style == "danger":
      rl.draw_rectangle_rounded(inflate(r, 6), radius, seg, with_alpha(DANGER, 54 if pressed else 30))
      rl.draw_rectangle_rounded(r, radius, seg, rl.Color(252, 165, 165, 255) if pressed else DANGER_FILL)
      rl.draw_rectangle_rounded_lines_ex(r, radius, seg, self._ghost_border, DANGER_EDGE)
      fg, weight = rl.Color(255, 255, 255, 255), FontWeight.BOLD
    elif self._style == "success":
      rl.draw_rectangle_rounded(inflate(r, 6), radius, seg, with_alpha(SUCCESS, 54 if pressed else 30))
      rl.draw_rectangle_rounded(r, radius, seg, SUCCESS if pressed else SUCCESS_FILL)
      rl.draw_rectangle_rounded_lines_ex(r, radius, seg, self._ghost_border, SUCCESS_EDGE)
      fg, weight = DARK_TEXT, FontWeight.BOLD
    elif self._style == "ghost":
      if pressed:
        rl.draw_rectangle_rounded(r, radius, seg, rl.Color(56, 189, 248, 36))
      rl.draw_rectangle_rounded_lines_ex(r, radius, seg, self._ghost_border, BORDER_HI if pressed else rl.Color(255, 255, 255, 70))
      fg, weight = TEXT if pressed else TEXT_DIM, FontWeight.MEDIUM
    else:  # neutral
      draw_card(r, radius, CARD_PRESSED if pressed else CARD_HI, BORDER_HI if pressed else BORDER,
                self._ghost_border, segments=seg)
      fg, weight = TEXT, FontWeight.BOLD

    gui_label(r, self._label, self._font_size, fg, weight, TextAlignment.CENTER, TextAlignmentVertical.MIDDLE)
