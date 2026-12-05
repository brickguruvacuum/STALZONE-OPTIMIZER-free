import math
import os
import sys

from PIL import Image, ImageDraw
import customtkinter as ctk

_SUPERSAMPLE = 4
_cache = {}

DEFAULT_COLOR = "#a1a1aa"

_GAP_RATIO = 0.4


def _icons_dir() -> str:
    base = getattr(sys, "_MEIPASS", None)
    if base is None:
        if getattr(sys, "frozen", False):
            base = os.path.dirname(sys.executable)
        else:
            base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "icons_flaticon")


def _hex_to_rgba(color: str):
    r, g, b = _hex_to_rgb(color)
    return (r, g, b, 255)


def _hex_to_rgb(color: str):
    color = color.lstrip("#")
    if len(color) == 3:
        color = "".join(ch * 2 for ch in color)
    try:
        r = int(color[0:2], 16)
        g = int(color[2:4], 16)
        b = int(color[4:6], 16)
    except Exception:
        r, g, b = 161, 161, 170
    return r, g, b

# ==================== drawing helpers ====================

def _line(d, x1, y1, x2, y2, c, w):
    d.line([(x1, y1), (x2, y2)], fill=c, width=w)

def _dot(d, x, y, c, r):
    d.ellipse([x - r, y - r, x + r, y + r], fill=c)

# ==================== icon painters (coords are 0..1 fractions) ====================

def _p_power(d, s, c, w):
    pts = [(0.57, 0.06), (0.28, 0.55), (0.46, 0.55), (0.38, 0.94),
           (0.74, 0.40), (0.54, 0.40), (0.68, 0.06)]
    d.polygon([(x * s, y * s) for x, y in pts], fill=c)

def _p_cpu(d, s, c, w):
    d.rounded_rectangle([0.20 * s, 0.20 * s, 0.80 * s, 0.80 * s], radius=w, outline=c, width=w)
    d.rectangle([0.36 * s, 0.36 * s, 0.64 * s, 0.64 * s], outline=c, width=max(1, w // 2))
    for t in (0.32, 0.50, 0.68):
        _line(d, t * s, 0.06 * s, t * s, 0.20 * s, c, w)
        _line(d, t * s, 0.80 * s, t * s, 0.94 * s, c, w)
        _line(d, 0.06 * s, t * s, 0.20 * s, t * s, c, w)
        _line(d, 0.80 * s, t * s, 0.94 * s, t * s, c, w)

def _p_memory(d, s, c, w):
    d.rounded_rectangle([0.04 * s, 0.28 * s, 0.96 * s, 0.66 * s], radius=w, outline=c, width=w)
    for i in range(3):
        x = 0.16 * s + i * 0.18 * s
        d.rectangle([x, 0.40 * s, x + 0.09 * s, 0.54 * s], fill=c)
    d.line([(0.74 * s, 0.40 * s), (0.88 * s, 0.40 * s)], fill=c, width=max(1, w // 2))
    for t in (0.18, 0.38, 0.58, 0.78):
        _line(d, t * s, 0.66 * s, t * s, 0.86 * s, c, w)

def _p_gpu(d, s, c, w):
    d.rounded_rectangle([0.04 * s, 0.12 * s, 0.96 * s, 0.62 * s], radius=w, outline=c, width=w)
    cx, cy, r = 0.34 * s, 0.37 * s, 0.15 * s
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=c, width=max(1, int(w * 0.8)))
    _dot(d, cx, cy, c, max(2, w // 2))
    for t in (0.26, 0.46):
        _line(d, 0.74 * s, t * s, 0.90 * s, t * s, c, max(1, w // 2))
    _line(d, 0.5 * s, 0.62 * s, 0.5 * s, 0.82 * s, c, w)
    _line(d, 0.26 * s, 0.82 * s, 0.74 * s, 0.82 * s, c, w)

def _p_network(d, s, c, w):
    cx, cy, r = 0.5 * s, 0.5 * s, 0.42 * s
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=c, width=w)
    for ty in (0.5, 0.335, 0.665):
        dy = (ty - 0.5) * s
        half = math.sqrt(max(r * r - dy * dy, 0.0))
        _line(d, cx - half, ty * s, cx + half, ty * s, c, max(1, int(w * 0.8)))
    ex = 0.17 * s
    d.arc([cx - ex, cy - r, cx + ex, cy + r], start=90, end=270, fill=c, width=max(1, int(w * 0.8)))
    d.arc([cx - ex, cy - r, cx + ex, cy + r], start=-90, end=90, fill=c, width=max(1, int(w * 0.8)))

def _p_disk(d, s, c, w):
    d.rounded_rectangle([0.04 * s, 0.20 * s, 0.96 * s, 0.80 * s], radius=w, outline=c, width=w)
    cx, cy, r = 0.34 * s, 0.5 * s, 0.17 * s
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=c, width=max(1, int(w * 0.8)))
    _dot(d, cx, cy, c, max(2, w // 2))
    _line(d, 0.62 * s, 0.36 * s, 0.86 * s, 0.36 * s, c, max(1, w // 2))
    _dot(d, 0.84 * s, 0.60 * s, c, max(2, w // 2))

def _p_services(d, s, c, w):
    cx, cy = 0.5 * s, 0.5 * s
    d.ellipse([cx - 0.29 * s, cy - 0.29 * s, cx + 0.29 * s, cy + 0.29 * s], outline=c, width=w)
    d.ellipse([cx - 0.105 * s, cy - 0.105 * s, cx + 0.105 * s, cy + 0.105 * s], outline=c, width=max(1, int(w * 0.8)))
    for i in range(8):
        a = math.radians(i * 45)
        _line(d,
              cx + math.cos(a) * 0.31 * s, cy + math.sin(a) * 0.31 * s,
              cx + math.cos(a) * 0.45 * s, cy + math.sin(a) * 0.45 * s,
              c, int(w * 1.5))

def _p_visual(d, s, c, w):
    d.ellipse([0.06 * s, 0.28 * s, 0.94 * s, 0.72 * s], outline=c, width=w)
    d.ellipse([0.36 * s, 0.33 * s, 0.64 * s, 0.67 * s], fill=c)

def _p_game(d, s, c, w):
    cx, cy, r = 0.5 * s, 0.5 * s, 0.34 * s
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=c, width=w)
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        _line(d, cx + dx * 0.20 * s, cy + dy * 0.20 * s,
              cx + dx * 0.46 * s, cy + dy * 0.46 * s, c, w)
    _dot(d, cx, cy, c, max(2, w // 2))

def _p_processes(d, s, c, w):
    for ty in (0.25, 0.5, 0.75):
        y = ty * s
        _dot(d, 0.12 * s, y, c, max(2, int(w * 0.9)))
        _line(d, 0.28 * s, y, 0.88 * s, y, c, max(1, int(w * 0.9)))

def _p_system(d, s, c, w):
    for tx, ky in ((0.30, 0.36), (0.55, 0.62), (0.80, 0.42)):
        _line(d, tx * s, 0.14 * s, tx * s, 0.86 * s, c, w)
        _dot(d, tx * s, ky * s, c, int(w * 1.6))

def _p_server(d, s, c, w):
    d.rounded_rectangle([0.14 * s, 0.08 * s, 0.86 * s, 0.92 * s], radius=w, outline=c, width=w)
    for ty in (0.36, 0.64):
        _line(d, 0.14 * s, ty * s, 0.86 * s, ty * s, c, max(1, int(w * 0.9)))
    for ty in (0.22, 0.5, 0.78):
        _dot(d, 0.26 * s, ty * s, c, max(2, int(w * 0.8)))
        _line(d, 0.40 * s, ty * s, 0.72 * s, ty * s, c, max(1, int(w * 0.7)))

def _p_crosshair(d, s, c, w):
    cx, cy = 0.5 * s, 0.5 * s
    _line(d, 0.08 * s, cy, 0.92 * s, cy, c, w)
    _line(d, cx, 0.08 * s, cx, 0.92 * s, c, w)
    r = 0.30 * s
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=c, width=w)
    _dot(d, cx, cy, c, max(2, w // 2))

def _p_check(d, s, c, w):
    _line(d, 0.16 * s, 0.52 * s, 0.42 * s, 0.80 * s, c, int(w * 1.4))
    _line(d, 0.42 * s, 0.80 * s, 0.84 * s, 0.20 * s, c, int(w * 1.4))

def _p_x(d, s, c, w):
    w2 = int(w * 1.4)
    _line(d, 0.22 * s, 0.22 * s, 0.78 * s, 0.78 * s, c, w2)
    _line(d, 0.78 * s, 0.22 * s, 0.22 * s, 0.78 * s, c, w2)

def _p_warning(d, s, c, w):
    d.polygon([(0.5 * s, 0.10 * s), (0.92 * s, 0.86 * s), (0.08 * s, 0.86 * s)],
              outline=c, width=w)
    _line(d, 0.5 * s, 0.36 * s, 0.5 * s, 0.60 * s, c, int(w * 1.2))
    _dot(d, 0.5 * s, 0.72 * s, c, max(2, int(w * 0.8)))

def _p_dot(d, s, c, w):
    d.ellipse([0.08 * s, 0.08 * s, 0.92 * s, 0.92 * s], fill=c)

def _p_save(d, s, c, w):
    d.rounded_rectangle([0.08 * s, 0.08 * s, 0.92 * s, 0.92 * s], radius=w, outline=c, width=w)
    d.rectangle([0.34 * s, 0.10 * s, 0.80 * s, 0.38 * s], fill=c)
    d.rectangle([0.44 * s, 0.14 * s, 0.58 * s, 0.34 * s], fill=_hex_to_rgba("#0B1026"))
    d.rectangle([0.28 * s, 0.54 * s, 0.72 * s, 0.88 * s], outline=c, width=max(1, int(w * 0.8)))
    _line(d, 0.38 * s, 0.68 * s, 0.62 * s, 0.68 * s, c, max(1, int(w * 0.7)))

def _p_trash(d, s, c, w):
    _line(d, 0.16 * s, 0.26 * s, 0.84 * s, 0.26 * s, c, w)
    _line(d, 0.40 * s, 0.26 * s, 0.40 * s, 0.14 * s, c, w)
    _line(d, 0.40 * s, 0.14 * s, 0.60 * s, 0.14 * s, c, w)
    _line(d, 0.60 * s, 0.14 * s, 0.60 * s, 0.26 * s, c, w)
    _line(d, 0.28 * s, 0.26 * s, 0.33 * s, 0.90 * s, c, w)
    _line(d, 0.72 * s, 0.26 * s, 0.67 * s, 0.90 * s, c, w)
    _line(d, 0.33 * s, 0.90 * s, 0.67 * s, 0.90 * s, c, w)
    _line(d, 0.46 * s, 0.40 * s, 0.47 * s, 0.78 * s, c, max(1, int(w * 0.7)))
    _line(d, 0.54 * s, 0.40 * s, 0.53 * s, 0.78 * s, c, max(1, int(w * 0.7)))

def _p_terminal(d, s, c, w):
    d.rounded_rectangle([0.06 * s, 0.12 * s, 0.94 * s, 0.88 * s], radius=w, outline=c, width=w)
    _line(d, 0.20 * s, 0.32 * s, 0.36 * s, 0.5 * s, c, w)
    _line(d, 0.36 * s, 0.5 * s, 0.20 * s, 0.68 * s, c, w)
    _line(d, 0.44 * s, 0.68 * s, 0.74 * s, 0.68 * s, c, w)

def _p_ram(d, s, c, w):  # alias
    _p_memory(d, s, c, w)

def _p_info(d, s, c, w):
    cx, cy = 0.5 * s, 0.5 * s
    d.ellipse([0.08 * s, 0.08 * s, 0.92 * s, 0.92 * s], outline=c, width=w)
    _dot(d, cx, 0.28 * s, c, max(2, w // 2))
    _line(d, cx, 0.44 * s, cx, 0.74 * s, c, w)

def _p_clock(d, s, c, w):
    cx, cy = 0.5 * s, 0.5 * s
    d.ellipse([0.08 * s, 0.08 * s, 0.92 * s, 0.92 * s], outline=c, width=w)
    _line(d, cx, cy, cx, 0.26 * s, c, w)
    _line(d, cx, cy, 0.70 * s, 0.62 * s, c, w)


_PAINTERS = {
    "power": _p_power, "cpu": _p_cpu, "memory": _p_memory, "ram": _p_ram,
    "gpu": _p_gpu, "network": _p_network, "disk": _p_disk,
    "services": _p_services, "visual": _p_visual, "game": _p_game,
    "processes": _p_processes, "system": _p_system, "server": _p_server,
    "crosshair": _p_crosshair, "check": _p_check, "x": _p_x,
    "warning": _p_warning, "dot": _p_dot, "save": _p_save, "trash": _p_trash,
    "terminal": _p_terminal, "info": _p_info, "clock": _p_clock,
}


def get_icon(name: str, color: str = DEFAULT_COLOR, size: int = 16):
    gap = max(3, round(size * _GAP_RATIO))
    key = (name, color, size)
    if key in _cache:
        return _cache[key]

    hi = 3
    img = _load_flaticon(name, color, size * hi)
    if img is None:
        img = _draw_painter(name, color, size * hi)

    canvas = Image.new("RGBA", ((size + gap) * hi, size * hi), (0, 0, 0, 0))
    canvas.paste(img, (0, 0), img)
    icon = ctk.CTkImage(light_image=canvas, dark_image=canvas,
                        size=(size + gap, size))
    _cache[key] = icon
    return icon


def _load_flaticon(name: str, color: str, size: int):
    path = os.path.join(_icons_dir(), f"{name}.png")
    if not os.path.isfile(path):
        return None
    try:
        src = Image.open(path).convert("RGBA")
        if src.width != size or src.height != size:
            scale = min(size / src.width, size / src.height)
            nw, nh = max(1, round(src.width * scale)), max(1, round(src.height * scale))
            src = src.resize((nw, nh), Image.LANCZOS)
            field = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            field.paste(src, ((size - nw) // 2, (size - nh) // 2), src)
            src = field
        r, g, b = _hex_to_rgb(color)
        tinted = Image.new("RGBA", (size, size), (r, g, b, 0))
        alpha = src.split()[3]
        tinted.putalpha(alpha)
        return tinted
    except Exception:
        return None


def _draw_painter(name: str, color: str, size: int):
    painter = _PAINTERS.get(name)
    if painter is None:
        painter = _p_info
    s = size * _SUPERSAMPLE
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    c = _hex_to_rgba(color)
    w = max(2, int(round(s / 9.0)))
    try:
        painter(draw, s, c, w)
    except Exception:
        pass
    return img.resize((size, size), Image.LANCZOS)

_gauge_cache = {}


def get_core_gauge(percent: float, color: str, size: int = 30):
    pct = max(0.0, min(100.0, float(percent)))
    bucket = int(round(pct / 2.0)) * 2
    key = (bucket, color, size)
    if key in _gauge_cache:
        return _gauge_cache[key]

    s = size * _SUPERSAMPLE
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    bg = _hex_to_rgba("#3a3a52") 
    fg = _hex_to_rgba(color)
    lw = max(3, int(round(s / 8.0)))
    pad = lw // 2 + max(1, s // 64)
    box = [pad, pad, s - pad - 1, s - pad - 1]
    d.ellipse(box, outline=bg, width=lw)
    if bucket > 0:
        sweep = int(360.0 * bucket / 100.0)
        d.arc(box, start=-90, end=-90 + sweep, fill=fg, width=lw)
    img = img.resize((size, size), Image.LANCZOS)
    icon = ctk.CTkImage(light_image=img, dark_image=img, size=(size, size))
    _gauge_cache[key] = icon
    return icon


def icon_for_category(category: str, color: str = DEFAULT_COLOR, size: int = 16):
    from src.theme import CATEGORY_ICONS
    name = CATEGORY_ICONS.get(category, "info")
    return get_icon(name, color, size)
