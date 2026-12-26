"""
OpenMixer Potato - Clean Pro-Audio Voicemeeter Potato Custom Console Widgets (v0.7 Scalable)
True rounded-pill buttons with glowing borders, matte slate-blue studio palette,
sleek rotary knobs, glassy glowing faders, flicker-free segmented LED meters,
live Windows app slider rows, and animated cassette deck — all proportionally
scalable via `scale` for 100% / 115% / 125% / 140% resolution presets.
"""

import math
import time
import tkinter as tk
from typing import Callable, Optional


def sc(val: float, scale: float = 1.0) -> int:
    """Scales a pixel dimension cleanly."""
    return max(1, int(round(val * scale)))


def sf(pt: float, scale: float = 1.0) -> int:
    """Scales a font point size cleanly (minimum 6pt for crisp readability)."""
    return max(6, int(round(pt * scale)))


# Authentic VB Voicemeeter Potato Clean Matte Slate Palette
VM_BG_CHASSIS   = "#2c3b49"
VM_BG_TOPBAR    = "#273543"
VM_BG_PANEL     = "#2b3a48"
VM_BG_WELL      = "#16202a"
VM_BG_DARK      = "#121a22"
VM_HAIRLINE     = "#1d2833"
VM_HILITE       = "#3f5366"
VM_TEXT_LIGHT   = "#dce7f2"
VM_TEXT_SOFT    = "#a9bfd4"
VM_TEXT_DIM     = "#7f96ad"

# Illuminated Pro-Audio Accent Palette (Soft Glowing Borders + Clean Fill)
VM_MINT         = "#62dfa7"
VM_MINT_TEXT    = "#8af2c2"
VM_MINT_BG      = "#203d37"

VM_CORAL        = "#ef5e52"
VM_CORAL_TEXT   = "#ff948a"
VM_CORAL_BG     = "#482428"

VM_CYAN         = "#4dd4ec"
VM_CYAN_TEXT    = "#86e7f7"
VM_CYAN_BG      = "#1d3847"

VM_AMBER        = "#f0b44c"
VM_AMBER_TEXT   = "#fbd180"
VM_AMBER_BG     = "#403420"

VM_BTN_IDLE_BG  = "#253341"
VM_BTN_IDLE_BD  = "#475d73"
VM_BTN_HOVER_BG = "#2f4052"


def linear_to_db_norm(linear: float) -> float:
    if linear <= 1e-4:
        return 0.0
    db = 20.0 * math.log10(linear)
    return max(0.0, min(1.0, (db + 60.0) / 60.0))


def draw_rounded_rect(cv: tk.Canvas, x1: float, y1: float, x2: float, y2: float,
                      r: float, fill: str, outline: str, width: float = 1.0):
    """Draws a crisp rounded rectangle on a Tkinter Canvas."""
    r = min(r, (x2 - x1) / 2.0, (y2 - y1) / 2.0)
    pts = [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]
    return cv.create_polygon(pts, smooth=True, splinesteps=12, fill=fill, outline=outline, width=width)


class PillButton(tk.Canvas):
    """
    Signature Voicemeeter Potato Rounded Pill Toggle / Action Button.
    Expects already-scaled `width`, `height`, `font_size`, `radius`.
    """
    STYLES = {
        "mint":  (VM_MINT_BG,  VM_MINT,  VM_MINT_TEXT),
        "cyan":  (VM_CYAN_BG,  VM_CYAN,  VM_CYAN_TEXT),
        "amber": (VM_AMBER_BG, VM_AMBER, VM_AMBER_TEXT),
        "red":   (VM_CORAL_BG, VM_CORAL, VM_CORAL_TEXT),
        "light": ("#334659",   "#7592ad", "#eef5fc"),
    }

    def __init__(self, parent, width: int, height: int, text: str,
                 command: Optional[Callable[[], None]] = None,
                 on_right_click: Optional[Callable[[], None]] = None,
                 active: bool = False, style: str = "mint",
                 font_size: int = 7, bold: bool = True, radius: int = 4,
                 bg: str = VM_BG_PANEL, idle_fg: str = VM_TEXT_DIM,
                 scale: float = 1.0):
        super().__init__(parent, width=width, height=height, bg=bg,
                         highlightthickness=0, cursor="hand2")
        self.w = width
        self.h = height
        self.text = text
        self.command = command
        self.on_right_click = on_right_click
        self.active = active
        self.style = style
        self.font_size = font_size
        self.bold = bold
        self.radius = radius
        self.idle_fg = idle_fg
        self.scale = scale
        self._hover = False

        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_click)
        if on_right_click:
            self.bind("<Button-3>", lambda e: self.on_right_click())
        self._redraw()

    def set_state(self, active: Optional[bool] = None, text: Optional[str] = None,
                  style: Optional[str] = None, idle_fg: Optional[str] = None):
        if active is not None:
            self.active = bool(active)
        if text is not None:
            self.text = text
        if style is not None:
            self.style = style
        if idle_fg is not None:
            self.idle_fg = idle_fg
        self._redraw()

    def _on_enter(self, _):
        self._hover = True
        self._redraw()

    def _on_leave(self, _):
        self._hover = False
        self._redraw()

    def _on_click(self, _):
        if self.command:
            self.command()

    def _redraw(self):
        self.delete("all")
        if self.active:
            fill, outline, fg = self.STYLES.get(self.style, self.STYLES["mint"])
            bw = max(1.2, 1.4 * self.scale)
        else:
            fill = VM_BTN_HOVER_BG if self._hover else VM_BTN_IDLE_BG
            outline = "#5d7791" if self._hover else VM_BTN_IDLE_BD
            fg = VM_TEXT_LIGHT if self._hover else self.idle_fg
            bw = max(1.0, 1.0 * self.scale)

        pad = max(1.0, self.scale)
        draw_rounded_rect(self, pad, pad, self.w - 1.5 * pad, self.h - 1.5 * pad, self.radius,
                          fill=fill, outline=outline, width=bw)
        weight = "bold" if self.bold else "normal"
        self.create_text(self.w / 2.0, self.h / 2.0, text=self.text, fill=fg,
                         font=("Segoe UI", self.font_size, weight), justify=tk.CENTER)


class RotaryKnob(tk.Canvas):
    """Clean VB Voicemeeter matte circular rotary dial with soft glowing arc."""
    def __init__(self, parent, size: int, min_val: float, max_val: float, initial: float,
                 on_change: Callable[[float], None], default_val: float = 0.0,
                 show_value: bool = True, bipolar: bool = False,
                 bg: str = VM_BG_PANEL, precision: int = 1, scale: float = 1.0):
        super().__init__(parent, width=size, height=size, bg=bg,
                         highlightthickness=0, cursor="sb_v_double_arrow")
        self.size = size
        self.scale = scale
        self.min_val = float(min_val)
        self.max_val = float(max_val)
        self.default_val = float(default_val)
        self.value = max(self.min_val, min(self.max_val, float(initial)))
        self.on_change = on_change
        self.show_value = show_value
        self.bipolar = bipolar
        self.precision = precision
        self._drag_y = 0
        self._drag_start_val = self.value

        self.bind("<Button-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<Double-Button-1>", self._on_double)
        self.bind("<MouseWheel>", self._on_wheel)
        self._redraw()

    def set_value(self, val: float, notify: bool = False):
        val = max(self.min_val, min(self.max_val, round(float(val), self.precision)))
        self.value = val
        self._redraw()
        if notify:
            self.on_change(self.value)

    def _on_press(self, event):
        self._drag_y = event.y
        self._drag_start_val = self.value

    def _on_drag(self, event):
        dy = self._drag_y - event.y
        span = self.max_val - self.min_val
        raw = self._drag_start_val + (dy / (88.0 * self.scale)) * span
        if self.bipolar and abs(raw) < span * 0.025:
            raw = 0.0
        new_val = max(self.min_val, min(self.max_val, round(raw, self.precision)))
        if new_val != self.value:
            self.value = new_val
            self._redraw()
            self.on_change(self.value)

    def _on_double(self, _):
        self.set_value(self.default_val, notify=True)

    def _on_wheel(self, event):
        step = max(0.1, round((self.max_val - self.min_val) / 40.0, 1))
        self.set_value(self.value + (step if event.delta > 0 else -step), notify=True)

    def _redraw(self):
        self.delete("all")
        s = self.size
        k = self.scale
        cx = cy = s / 2.0
        base_s = s / max(0.5, k)
        m = 2.0 * k
        r = (s / 2.0) - m

        span = self.max_val - self.min_val
        norm = (self.value - self.min_val) / span if span > 0 else 0.0
        is_active = abs(self.value - self.default_val) >= 0.05

        ring_col = VM_MINT if is_active else "#4c6278"
        self.create_oval(m, m, s - m, s - m, fill="#22303d", outline=ring_col,
                         width=(1.2 if is_active else 1.0) * max(1.0, k * 0.9))

        pad = 2.5 * k
        if is_active:
            arc_w = max(2.0, s / 12.0)
            if self.bipolar:
                center_norm = (0.0 - self.min_val) / span
                extent = -(norm - center_norm) * 270.0
                start_ang = 225.0 - center_norm * 270.0
                self.create_arc(pad, pad, s - pad, s - pad, start=start_ang, extent=extent,
                                style=tk.ARC, outline=VM_MINT, width=arc_w)
            else:
                self.create_arc(pad, pad, s - pad, s - pad, start=225, extent=-norm * 270.0,
                                style=tk.ARC, outline=VM_MINT, width=arc_w)

        ang_rad = math.radians(225.0 - norm * 270.0)
        dot_r = r * 0.72 if not self.show_value else r * 0.78
        dx = cx + math.cos(ang_rad) * dot_r
        dy = cy - math.sin(ang_rad) * dot_r
        pr = (1.6 if base_s >= 24 else 1.1) * k
        self.create_oval(dx - pr, dy - pr, dx + pr, dy + pr,
                         fill=VM_MINT_TEXT if is_active else "#859cb3", outline="")

        if self.show_value and base_s >= 22:
            txt = "0" if abs(self.value) < 0.05 else f"{self.value:.1f}"
            fsz = sf(7 if base_s >= 28 else 6, k)
            self.create_text(cx, cy, text=txt,
                             fill="#eef5fc" if is_active else "#8aa1b8",
                             font=("Segoe UI", fsz, "bold" if is_active else "normal"))


class IntelliPanPad(tk.Canvas):
    """Clean VB Voicemeeter 2D XY IntelliPan Touch Pad (Color Panel / Position / Modulation)."""
    MODES = [("color", "VOICE", "Color Panel", "Lo", "Hi", "fx echo\nbrightness"),
             ("position", "PAN", "Position", "L", "R", "stereo\nfield"),
             ("mod", "MOD", "Modulation", "Slow", "Fast", "chorus\ndepth")]

    def __init__(self, parent, width: int, height: int, x_val: float, y_val: float,
                 mode: str, on_change: Callable[[float, float, str], None], scale: float = 1.0):
        super().__init__(parent, width=width, height=height, bg=VM_BG_PANEL,
                         highlightthickness=0, cursor="crosshair")
        self.w = width
        self.h = height
        self.scale = scale
        self.px = max(-1.0, min(1.0, float(x_val)))
        self.py = max(-1.0, min(1.0, float(y_val)))
        self.mode = mode if mode in ("color", "position", "mod") else "color"
        self.on_change = on_change

        self.bind("<Button-1>", self._on_mouse)
        self.bind("<B1-Motion>", self._on_mouse)
        self.bind("<Double-Button-1>", self._on_double)
        self.bind("<Button-3>", self._on_right_click)
        self._redraw()

    def set_state(self, x_val: float, y_val: float, mode: Optional[str] = None):
        self.px = max(-1.0, min(1.0, float(x_val)))
        self.py = max(-1.0, min(1.0, float(y_val)))
        if mode:
            self.mode = mode
        self._redraw()

    def _on_mouse(self, event):
        pad = 7 * self.scale
        nx = ((max(pad, min(self.w - pad, event.x)) - pad) / max(1.0, self.w - 2 * pad)) * 2.0 - 1.0
        ny = 1.0 - ((max(pad, min(self.h - pad, event.y)) - pad) / max(1.0, self.h - 2 * pad)) * 2.0
        self.px = round(nx, 2)
        self.py = round(ny, 2)
        self._redraw()
        self.on_change(self.px, self.py, self.mode)

    def _on_double(self, _):
        self.px = self.py = 0.0
        self._redraw()
        self.on_change(0.0, 0.0, self.mode)

    def _on_right_click(self, _):
        order = ["color", "position", "mod"]
        self.mode = order[(order.index(self.mode) + 1) % len(order)]
        self._redraw()
        self.on_change(self.px, self.py, self.mode)

    def _redraw(self):
        self.delete("all")
        w, h, k = self.w, self.h, self.scale
        cx, cy = w / 2.0, h / 2.0
        info = next(m for m in self.MODES if m[0] == self.mode)
        _, left_hdr, right_hdr, lbl_lo, lbl_hi, lbl_mid = info

        draw_rounded_rect(self, 1, 1, w - 1, h - 1, 4 * k, fill=VM_BG_WELL, outline="#394c5f", width=1)
        self.create_line(5 * k, cy, w - 5 * k, cy, fill="#223140", width=1)
        self.create_line(cx, 13 * k, cx, h - 5 * k, fill="#223140", width=1)

        fs = sf(6, k)
        self.create_text(6 * k, 8 * k, text=left_hdr, anchor="w", fill="#5b7791", font=("Segoe UI", fs, "bold"))
        self.create_text(w - 5 * k, 8 * k, text=right_hdr, anchor="e", fill="#8aa3bc", font=("Segoe UI", fs))
        self.create_text(cx, cy - 11 * k, text=lbl_mid, fill="#4e6880", font=("Segoe UI", fs), justify=tk.CENTER)
        self.create_text(6 * k, h - 7 * k, text=lbl_lo, anchor="w", fill="#5b7791", font=("Segoe UI", fs))
        self.create_text(w - 6 * k, h - 7 * k, text=lbl_hi, anchor="e", fill="#5b7791", font=("Segoe UI", fs))

        pad = 8 * k
        dx = pad + ((self.px + 1.0) * 0.5) * (w - 2 * pad)
        dy = pad + ((1.0 - self.py) * 0.5) * (h - 2 * pad)
        active = abs(self.px) > 0.04 or abs(self.py) > 0.04

        if active:
            hr = 9 * k
            self.create_oval(dx - hr, dy - hr, dx + hr, dy + hr, fill="", outline=VM_CYAN, width=max(1.0, k))
        br = 4.5 * k
        draw_rounded_rect(self, dx - br, dy - br, dx + br, dy + br, 2 * k,
                          fill=VM_MINT if active else "#8eb3cf",
                          outline="#e4f3fc", width=1)


class SurroundPanPad(tk.Canvas):
    """Clean VB Potato Virtual Strip Front/Rear/L/R Panner with glowing red dot."""
    def __init__(self, parent, width: int, height: int, px: float, py: float,
                 on_change: Callable[[float, float], None], scale: float = 1.0):
        super().__init__(parent, width=width, height=height, bg=VM_BG_PANEL,
                         highlightthickness=0, cursor="crosshair")
        self.w = width
        self.h = height
        self.scale = scale
        self.px = max(-1.0, min(1.0, float(px)))
        self.py = max(-1.0, min(1.0, float(py)))
        self.on_change = on_change
        self.bind("<Button-1>", self._on_mouse)
        self.bind("<B1-Motion>", self._on_mouse)
        self.bind("<Double-Button-1>", self._on_double)
        self._redraw()

    def set_state(self, px: float, py: float):
        self.px = max(-1.0, min(1.0, float(px)))
        self.py = max(-1.0, min(1.0, float(py)))
        self._redraw()

    def _on_mouse(self, event):
        pad = 7 * self.scale
        nx = ((max(pad, min(self.w - pad, event.x)) - pad) / max(1.0, self.w - 2 * pad)) * 2.0 - 1.0
        ny = 1.0 - ((max(pad, min(self.h - pad, event.y)) - pad) / max(1.0, self.h - 2 * pad)) * 2.0
        self.px = round(nx, 2)
        self.py = round(ny, 2)
        self._redraw()
        self.on_change(self.px, self.py)

    def _on_double(self, _):
        self.px = self.py = 0.0
        self._redraw()
        self.on_change(0.0, 0.0)

    def _redraw(self):
        self.delete("all")
        w, h, k = self.w, self.h, self.scale
        cx, cy = w / 2.0, h / 2.0
        draw_rounded_rect(self, 1, 1, w - 1, h - 1, 4 * k, fill=VM_BG_WELL, outline="#394c5f", width=1)
        self.create_line(5 * k, cy, w - 5 * k, cy, fill="#223140", width=1)
        self.create_line(cx, 5 * k, cx, h - 5 * k, fill="#223140", width=1)

        sq = 4 * k
        for sx, sy in [(4 * k, 4 * k), (w - 8 * k, 4 * k), (4 * k, h - 8 * k), (w - 8 * k, h - 8 * k)]:
            self.create_rectangle(sx, sy, sx + sq, sy + sq, fill="#4e657a", outline="")

        fs = sf(6, k)
        self.create_text(cx, 8 * k, text="Front", fill="#8aa3bc", font=("Segoe UI", fs))
        self.create_text(cx, h - 7 * k, text="Rear", fill="#6b849c", font=("Segoe UI", fs))
        self.create_text(8 * k, cy, text="L", fill="#8aa3bc", font=("Segoe UI", fs))
        self.create_text(w - 8 * k, cy, text="R", fill="#8aa3bc", font=("Segoe UI", fs))

        pad = 9 * k
        dx = pad + ((self.px + 1.0) * 0.5) * (w - 2 * pad)
        dy = pad + ((1.0 - self.py) * 0.5) * (h - 2 * pad)
        r_out = 5 * k
        r_in = 3.5 * k
        self.create_oval(dx - r_out, dy - r_out, dx + r_out, dy + r_out, fill="#6e2320", outline="")
        self.create_oval(dx - r_in, dy - r_in, dx + r_in, dy + r_in, fill=VM_CORAL, outline="#ffb0a8", width=1)


class MiniWidthSlider(tk.Canvas):
    """Clean slim vertical FX/Width bar next to SurroundPanPad."""
    def __init__(self, parent, width: int, height: int, initial: float,
                 on_change: Callable[[float], None], scale: float = 1.0):
        super().__init__(parent, width=width, height=height, bg=VM_BG_PANEL,
                         highlightthickness=0, cursor="hand2")
        self.w = width
        self.h = height
        self.scale = scale
        self.val = max(0.0, min(1.0, float(initial)))
        self.on_change = on_change
        self.bind("<Button-1>", self._on_mouse)
        self.bind("<B1-Motion>", self._on_mouse)
        self.bind("<Double-Button-1>", lambda e: self.set_value(0.5, True))
        self._redraw()

    def set_value(self, v: float, notify: bool = False):
        self.val = max(0.0, min(1.0, float(v)))
        self._redraw()
        if notify:
            self.on_change(self.val)

    def _on_mouse(self, event):
        pad = 4 * self.scale
        yc = max(pad, min(self.h - pad, event.y))
        nv = round(1.0 - (yc - pad) / max(1.0, self.h - 2 * pad), 2)
        if nv != self.val:
            self.val = nv
            self._redraw()
            self.on_change(self.val)

    def _redraw(self):
        self.delete("all")
        k = self.scale
        m = 2 * k
        draw_rounded_rect(self, m, 1, self.w - m, self.h - 1, 2 * k, fill=VM_BG_WELL, outline="#394c5f")
        pad = 4 * k
        y_val = pad + (1.0 - self.val) * (self.h - 2 * pad)
        self.create_rectangle(3.5 * k, y_val, self.w - 3.5 * k, self.h - 3 * k, fill=VM_MINT, outline="")
        self.create_rectangle(m, y_val - 2 * k, self.w - m, y_val + 2 * k, fill="#dce7f2", outline="#1e2934")


class MiniAppRow(tk.Canvas):
    """Clean single-Canvas Windows Per-App Volume Row with proportional scaling."""
    def __init__(self, parent, width: int, height: int, app_name: str, proc_name: str,
                 volume: float, muted: bool,
                 on_volume: Callable[[float], None],
                 on_mute: Callable[[bool], None],
                 scale: float = 1.0):
        super().__init__(parent, width=width, height=height, bg=VM_BG_PANEL,
                         highlightthickness=0, cursor="hand2")
        self.w = width
        self.h = height
        self.scale = scale
        self.app_name = app_name[:14]
        self.proc_name = proc_name.lower()
        self.volume = max(0.0, min(1.0, float(volume)))
        self.muted = bool(muted)
        self.on_volume = on_volume
        self.on_mute = on_mute
        self._dragging = False

        self.bind("<Button-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<ButtonRelease-1>", lambda e: setattr(self, "_dragging", False))
        self._redraw()

    def _dot_color(self) -> str:
        if "steam" in self.proc_name:
            return "#4cc9f0"
        if "discord" in self.proc_name:
            return "#818cf8"
        if "opera" in self.proc_name:
            return "#f43f5e"
        if "edge" in self.proc_name:
            return "#38bdf8"
        if "viber" in self.proc_name:
            return "#a78bfa"
        if "spotify" in self.proc_name:
            return "#22c55e"
        return VM_MINT

    def _in_mute_box(self, x: float, y: float) -> bool:
        return x >= self.w - 17 * self.scale and y >= 10 * self.scale

    def _on_press(self, event):
        if self._in_mute_box(event.x, event.y):
            self.muted = not self.muted
            self._redraw()
            self.on_mute(self.muted)
        else:
            if event.y < 11 * self.scale:
                return
            self._dragging = True
            self._update_vol_from_x(event.x)

    def _on_drag(self, event):
        if self._dragging:
            self._update_vol_from_x(event.x)

    def _update_vol_from_x(self, x: float):
        x0, x1 = 4.0 * self.scale, self.w - 22.0 * self.scale
        nv = round(max(0.0, min(1.0, (x - x0) / max(1.0, x1 - x0))), 2)
        if nv != self.volume:
            self.volume = nv
            self._redraw()
            self.on_volume(self.volume)

    def _redraw(self):
        self.delete("all")
        w, k = self.w, self.scale
        fs = sf(6, k)
        draw_rounded_rect(self, 2 * k, 2 * k, 10 * k, 10 * k, 2 * k, fill=self._dot_color(), outline="")
        self.create_text(13 * k, 6 * k, text=self.app_name, anchor="w",
                         fill="#c8d9ea" if not self.muted else "#6b8096",
                         font=("Segoe UI", fs, "bold"))

        x0, x1, ty = 4 * k, w - 22 * k, 18 * k
        self.create_line(x0, ty, x1, ty, fill="#16202a", width=max(2, int(round(3 * k))))
        vx = x0 + self.volume * (x1 - x0)
        if self.volume > 0.01:
            self.create_line(x0, ty, vx, ty, fill="#4c647a" if self.muted else VM_MINT,
                             width=max(2, int(round(2 * k))))
        hw = 2.5 * k
        hh = 4 * k
        draw_rounded_rect(self, vx - hw, ty - hh, vx + hw, ty + hh, 1.5 * k,
                          fill="#cbd8e6", outline="#202c38", width=1)

        m_bg = VM_CORAL_BG if self.muted else "#212e3b"
        m_bd = VM_CORAL if self.muted else "#485e73"
        m_fg = VM_CORAL_TEXT if self.muted else "#8aa1b8"
        draw_rounded_rect(self, w - 16 * k, 11 * k, w - 2 * k, 24 * k, 2.5 * k, fill=m_bg, outline=m_bd, width=1)
        self.create_text(w - 9 * k, 17.5 * k, text="M", fill=m_fg, font=("Segoe UI", fs, "bold"))


class VoicemeeterFader(tk.Canvas):
    """Signature Clean Voicemeeter Potato Glowing Vertical Fader (Proportionally Scalable)."""
    def __init__(self, parent, width: int, height: int, initial_db: float, label: str,
                 on_change: Callable[[float], None], on_rename: Optional[Callable[[], None]] = None,
                 bg: str = VM_BG_PANEL, scale: float = 1.0):
        super().__init__(parent, width=width, height=height, bg=bg,
                         highlightthickness=0, cursor="hand2")
        self.w = width
        self.h = height
        self.scale = scale
        self.min_db = -60.0
        self.max_db = 12.0
        self.value_db = max(self.min_db, min(self.max_db, float(initial_db)))
        self.label = label
        self.on_change = on_change
        self.on_rename = on_rename
        self.pad_y = sc(14, scale)

        self.bind("<Button-1>", self._on_mouse)
        self.bind("<B1-Motion>", self._on_mouse)
        self.bind("<Double-Button-1>", self._on_double)
        self.bind("<MouseWheel>", self._on_wheel)
        if on_rename:
            self.bind("<Button-3>", lambda e: self.on_rename())
        self._redraw()

    def set_value(self, db: float, notify: bool = False):
        self.value_db = max(self.min_db, min(self.max_db, round(float(db) * 2.0) / 2.0))
        self._redraw()
        if notify:
            self.on_change(self.value_db)

    def set_label(self, label: str):
        self.label = label
        self._redraw()

    def _db_to_y(self, db: float) -> float:
        usable = self.h - 2 * self.pad_y
        return self.h - self.pad_y - ((db - self.min_db) / (self.max_db - self.min_db)) * usable

    def _y_to_db(self, y: float) -> float:
        usable = max(1.0, self.h - 2 * self.pad_y)
        yc = max(self.pad_y, min(self.h - self.pad_y, y))
        raw = self.min_db + ((self.h - self.pad_y - yc) / usable) * (self.max_db - self.min_db)
        if abs(raw) < 0.7:
            return 0.0
        return round(raw * 2.0) / 2.0

    def _on_mouse(self, event):
        new_db = self._y_to_db(event.y)
        if new_db != self.value_db:
            self.value_db = new_db
            self._redraw()
            self.on_change(self.value_db)

    def _on_double(self, _):
        self.set_value(0.0, notify=True)

    def _on_wheel(self, event):
        self.set_value(self.value_db + (1.0 if event.delta > 0 else -1.0), notify=True)

    def _redraw(self):
        self.delete("all")
        k = self.scale
        cx = self.w / 2.0
        y_top = self.pad_y
        y_bot = self.h - self.pad_y
        y_val = self._db_to_y(self.value_db)
        y_zero = self._db_to_y(0.0)
        bar_half = min(8.0 * k, self.w * 0.23)

        self.create_line(3 * k, y_zero, self.w - 3 * k, y_zero, fill="#475d73", width=1)
        draw_rounded_rect(self, cx - bar_half, y_top, cx + bar_half, y_bot, 5 * k,
                          fill=VM_BG_WELL, outline="#212e3b", width=1)

        boosted = self.value_db > 0.05
        accent = VM_CORAL if boosted else VM_MINT
        if self.value_db > self.min_db + 0.5:
            draw_rounded_rect(self, cx - bar_half + 1, y_val, cx + bar_half - 1, y_bot - 1, 4 * k,
                              fill=accent, outline="")

        lbl_txt = self.label[:11]
        lbl_col = "#122920" if (self.value_db > -38.0 and not boosted) else (
            "#2d1210" if boosted else "#8199b0"
        )
        self.create_text(cx, y_bot - 7 * k, text=lbl_txt, anchor="w", angle=90,
                         fill=lbl_col, font=("Segoe UI", sf(7, k), "bold"))

        r = min(13.5 * k, (self.w / 2.0) - 1.5 * k)
        halo_w = max(1.3, 1.6 * k)
        self.create_oval(cx - r - k, y_val - r - k, cx + r + k, y_val + r + k,
                         fill="", outline=accent, width=halo_w)
        self.create_oval(cx - r + k, y_val - r + k, cx + r - k, y_val + r - k,
                         fill="#3b4f62", outline="#7c97b0", width=1)

        if abs(self.value_db) < 0.05:
            db_txt = "0dB"
        elif self.value_db <= -59.5:
            db_txt = "-inf"
        else:
            db_txt = f"{self.value_db:.1f}"
        base_r = r / max(0.5, k)
        fsz = sf(6 if (len(db_txt) >= 4 or base_r < 12) else 7, k)
        self.create_text(cx, y_val, text=db_txt, fill="#f8fafc", font=("Segoe UI", fsz, "bold"))


class SegmentedLedMeter(tk.Canvas):
    """Crisp flicker-free discrete LED bar meter matching VB Voicemeeter Potato."""
    def __init__(self, parent, width: int, height: int, segments: int = 26):
        super().__init__(parent, width=width, height=height, bg=VM_BG_DARK,
                         highlightthickness=1, highlightbackground="#1c2732")
        self.segments = segments
        self.rects_l = []
        self.rects_r = []
        self._last_l = -1
        self._last_r = -1

        mid = width // 2
        seg_h = (height - 4) / float(segments)
        for i in range(segments):
            y1 = height - 2 - i * seg_h
            y0 = y1 - max(1.8, seg_h - max(1.4, height / 180.0))
            self.rects_l.append(self.create_rectangle(2, y0, mid - 1, y1, fill="#1a242e", outline=""))
            self.rects_r.append(self.create_rectangle(mid + 1, y0, width - 2, y1, fill="#1a242e", outline=""))

    def _seg_color(self, idx: int) -> str:
        frac = (idx + 1) / float(self.segments)
        if frac > 0.90:
            return "#ef4444"
        if frac > 0.78:
            return "#22c55e"
        if frac > 0.62:
            return "#4ade80"
        return "#b2d8cc"

    def set_levels(self, peak_l: float, peak_r: float, clip_l: bool, clip_r: bool):
        lit_l = self.segments if clip_l else int(round(linear_to_db_norm(peak_l) * self.segments))
        lit_r = self.segments if clip_r else int(round(linear_to_db_norm(peak_r) * self.segments))
        if lit_l != self._last_l:
            for i, rid in enumerate(self.rects_l):
                self.itemconfig(rid, fill=self._seg_color(i) if i < lit_l else "#1a242e")
            self._last_l = lit_l
        if lit_r != self._last_r:
            for i, rid in enumerate(self.rects_r):
                self.itemconfig(rid, fill=self._seg_color(i) if i < lit_r else "#1a242e")
            self._last_r = lit_r


class CassetteDeckWidget(tk.Frame):
    """Clean VB Potato Integrated Cassette Tape Deck & LIVE Windows Media Controller (Scalable)."""
    def __init__(self, parent, width: int, height: int,
                 on_select_file: Callable[[], None],
                 on_rewind: Callable[[], None],
                 on_ff: Callable[[], None],
                 on_play: Callable[[], None],
                 on_stop: Callable[[], None],
                 on_record: Callable[[], None],
                 on_cycle_rec_bus: Callable[[], None],
                 on_toggle_mode: Optional[Callable[[], None]] = None,
                 scale: float = 1.0):
        super().__init__(parent, width=width, height=height, bg="#111820", bd=0)
        self.pack_propagate(False)
        self.scale = scale
        self.on_select_file = on_select_file
        self.on_cycle_rec_bus = on_cycle_rec_bus
        self.on_toggle_mode = on_toggle_mode
        self._reel_angle = 0.0
        self._last_reel_draw = 0.0
        self._showing_media = False
        self._last_render_sig = None

        bar_h = sc(26, scale)
        cv_h = height - bar_h
        self.cv = tk.Canvas(self, width=width, height=cv_h, bg=VM_BG_PANEL,
                            highlightthickness=0, cursor="hand2")
        self.cv.pack(fill=tk.BOTH, expand=True)
        self.cv.bind("<Button-1>", self._on_canvas_click)

        bar = tk.Frame(self, bg="#141d26", height=bar_h)
        bar.pack(fill=tk.X, side=tk.BOTTOM)
        bar.pack_propagate(False)

        specs = [
            ("◀◀", on_rewind, "light"),
            ("▶▶", on_ff, "light"),
            ("▶",  on_play, "mint"),
            ("■",  on_stop, "light"),
            ("●",  on_record, "red"),
        ]
        self.transport_btns = {}
        bw = (width - sc(12, scale)) // 5
        bh = sc(22, scale)
        for sym, cmd, sty in specs:
            pb = PillButton(
                bar, width=bw, height=bh, text=sym, command=cmd,
                style=sty, font_size=sf(8, scale), radius=max(2, sc(3, scale)), bg="#141d26",
                idle_fg="#ef4444" if sym == "●" else ("#8af2c2" if sym == "▶" else "#dce7f2"),
                scale=scale,
            )
            pb.pack(side=tk.LEFT, padx=max(1, sc(1, scale)), pady=max(1, sc(2, scale)))
            self.transport_btns[sym] = pb

        self.update_display("", "00:00", False, False, "B1", 0.0)

    def _on_canvas_click(self, event):
        w = self.cv.winfo_width()
        k = self.scale
        if event.x > w - 56 * k and 36 * k <= event.y <= 68 * k:
            if self._showing_media and self.on_toggle_mode:
                self.on_toggle_mode()
            else:
                self.on_cycle_rec_bus()
        elif event.y <= 35 * k:
            if self._showing_media and self.on_toggle_mode:
                self.on_toggle_mode()
            else:
                self.on_select_file()
        else:
            if self.on_toggle_mode:
                self.on_toggle_mode()

    def _draw_reel(self, cx: float, cy: float, r: float, angle: float, active: bool):
        k = self.scale
        self.cv.create_oval(cx - r, cy - r, cx + r, cy + r, fill="#0e141b", outline="#6c8094", width=1.6 * k)
        self.cv.create_oval(cx - r * 0.42, cy - r * 0.42, cx + r * 0.42, cy + r * 0.42,
                            fill="#d6e0ea" if active else "#8ea3b8", outline="")
        for idx in range(3):
            a = math.radians(angle + idx * 120.0)
            self.cv.create_line(
                cx + math.cos(a) * r * 0.42, cy + math.sin(a) * r * 0.42,
                cx + math.cos(a) * r * 0.90, cy + math.sin(a) * r * 0.90,
                fill="#e2ecf5" if active else "#667a8f", width=1.8 * k
            )

    def update_display(self, filename: str, time_str: str, playing: bool,
                       recording: bool, rec_bus_code: str, progress: float,
                       media_mode: bool = False, media_title: str = "",
                       media_artist: str = "", media_app: str = "",
                       media_playing: bool = False, media_dur_str: str = ""):
        self._showing_media = media_mode and not recording
        spinning = (media_playing if self._showing_media else playing) or recording
        sig = (
            filename, time_str, playing, recording, rec_bus_code,
            round(float(progress), 3), bool(self._showing_media),
            media_title, media_artist, media_app, bool(media_playing), media_dur_str,
        )
        if not spinning and sig == self._last_render_sig:
            return
        now_m = time.monotonic()
        if spinning and sig == self._last_render_sig and (now_m - self._last_reel_draw) < 0.18:
            return
        self._last_render_sig = sig
        self._last_reel_draw = now_m

        self.cv.delete("all")
        w = int(self.cv["width"])
        h = int(self.cv["height"])
        k = self.scale

        if spinning:
            self._reel_angle = (self._reel_angle + 11.0) % 360.0

        draw_rounded_rect(self.cv, 1, 1, w - 1, h - 1, 5 * k, fill="#161f29", outline="#3f5366", width=1)

        if recording:
            draw_rounded_rect(self.cv, 7 * k, 6 * k, w - 7 * k, 34 * k, 3 * k, fill="#efe7d2", outline="#8c3333", width=1)
            l1 = f"● RECORDING Bus {rec_bus_code}..."
            l2 = filename or "Saving WAV to Recordings/"
            c1, c2 = "#c81e1e", "#475569"
        elif self._showing_media:
            draw_rounded_rect(self.cv, 7 * k, 6 * k, w - 7 * k, 34 * k, 3 * k, fill="#192c33",
                              outline=VM_MINT if media_playing else "#476075", width=1)
            icon = "♪ " if media_playing else "❚❚ "
            l1 = f"{icon}{(media_title or 'Media Active')[:26]}"
            artist_part = (media_artist[:18] if media_artist else "Playing")
            app_part = f" · {media_app}" if media_app else ""
            l2 = f"{artist_part}{app_part}"[:32]
            c1 = VM_MINT_TEXT if media_playing else "#d4e3f0"
            c2 = "#88b8cc"
        elif filename:
            draw_rounded_rect(self.cv, 7 * k, 6 * k, w - 7 * k, 34 * k, 3 * k, fill="#efe7d2", outline="#586a7d", width=1)
            l1, l2 = f"{'▶ ' if playing else ''}{filename[:26]}", "Click label to load another WAV"
            c1, c2 = "#111827", "#475569"
        else:
            draw_rounded_rect(self.cv, 7 * k, 6 * k, w - 7 * k, 34 * k, 3 * k, fill="#efe7d2", outline="#586a7d", width=1)
            l1, l2 = "Click to Select Audio file for Playback", "Or play Spotify/YouTube for Live Media"
            c1, c2 = "#1e293b", "#475569"

        self.cv.create_text(11 * k, 14 * k, text=l1, anchor="w", fill=c1, font=("Segoe UI", sf(7, k), "bold"))
        self.cv.create_text(11 * k, 26 * k, text=l2, anchor="w", fill=c2, font=("Segoe UI", sf(6, k)))

        draw_rounded_rect(self.cv, 10 * k, 39 * k, w - 10 * k, 70 * k, 3 * k, fill="#0e141c", outline="#384b5e", width=1)
        for idx, stripe_col in enumerate(("#3b82f6", "#22d3ee", "#4ade80", "#facc15", "#f97316", "#ef4444")):
            sy = (43 + idx * 4) * k
            self.cv.create_line(14 * k, sy, 32 * k, sy, fill=stripe_col, width=max(1.5, 2 * k))

        self._draw_reel(52 * k, 54.5 * k, 10.5 * k, self._reel_angle, spinning)
        self._draw_reel(w - 66 * k, 54.5 * k, 10.5 * k, self._reel_angle, spinning)

        draw_rounded_rect(self.cv, 70 * k, 44 * k, w - 84 * k, 65 * k, 2 * k, fill="#1a242e", outline="#2e3f50", width=1)
        timer_col = VM_CORAL if recording else (VM_MINT if spinning else "#dce7f2")
        self.cv.create_text((70 * k + w - 84 * k) / 2.0, 54.5 * k, text=time_str,
                            fill=timer_col, font=("Consolas", sf(9, k), "bold"))

        if self._showing_media:
            draw_rounded_rect(self.cv, w - 48 * k, 44 * k, w - 14 * k, 65 * k, 2 * k,
                              fill="#16333d", outline=VM_CYAN, width=1)
            self.cv.create_text(w - 31 * k, 49.5 * k, text="LIVE", fill=VM_CYAN_TEXT, font=("Segoe UI", sf(5, k), "bold"))
            self.cv.create_text(w - 31 * k, 59 * k, text=(media_app[:5].upper() or "MEDIA"),
                                fill="#ffffff", font=("Segoe UI", sf(6, k), "bold"))
        else:
            draw_rounded_rect(self.cv, w - 48 * k, 44 * k, w - 14 * k, 65 * k, 2 * k,
                              fill="#24191e", outline="#8c3333", width=1)
            self.cv.create_text(w - 31 * k, 49.5 * k, text="Bus", fill="#e57c73", font=("Segoe UI", sf(5, k)))
            self.cv.create_text(w - 31 * k, 59 * k, text=rec_bus_code, fill="#f87171", font=("Segoe UI", sf(7, k), "bold"))

        draw_rounded_rect(self.cv, 7 * k, 75 * k, w - 7 * k, h - 5 * k, 3 * k, fill="#222f3c", outline="#374a5d", width=1)
        bar_w = int((w - 22 * k) * max(0.0, min(1.0, progress)))
        self.cv.create_rectangle(11 * k, 79 * k, w - 11 * k, 83 * k, fill="#111922", outline="")
        if bar_w > 0:
            fill_c = VM_CORAL if recording else (VM_CYAN if self._showing_media else VM_MINT)
            self.cv.create_rectangle(11 * k, 79 * k, 11 * k + bar_w, 83 * k, fill=fill_c, outline="")

        if self._showing_media:
            left_foot = f"MEDIA · {media_app or 'System'}"
            right_foot = media_dur_str if media_dur_str else "Click badge: Tape"
        else:
            left_foot = "48000 Hz"
            right_foot = "2 Ch  WAV"
        self.cv.create_text(14 * k, h - 12 * k, text=left_foot, anchor="w", fill="#cbd8e6", font=("Consolas", sf(7, k)))
        self.cv.create_text(w - 14 * k, h - 12 * k, text=right_foot, anchor="e", fill="#cbd8e6", font=("Consolas", sf(7, k)))

        play_btn = self.transport_btns["▶"]
        if self._showing_media:
            play_btn.set_state(active=media_playing, text="❚❚" if media_playing else "▶")
        else:
            play_btn.set_state(active=playing, text="▶")
        self.transport_btns["●"].set_state(active=recording)


class SystemMonitorWidget(tk.Canvas):
    """
    Compact Xubuntu-panel-style mini system monitor pill for the Top Bar:
    CPU (blue) | RAM (green) | DISK all-combined (amber) | GPU (purple) | NET (cyan).
    """
    METRICS_SPEC = (
        ("cpu_pct",  "CPU",  "#2589f5"),
        ("ram_pct",  "RAM",  "#2bd67b"),
        ("disk_pct", "DISK", "#f59e0b"),
        ("gpu_pct",  "GPU",  "#a855f7"),
        ("net_pct",  "NET",  "#22d3ee"),
    )

    def __init__(self, parent, width: int, height: int, bg: str = VM_BG_TOPBAR,
                 scale: float = 1.0, on_right_click: Optional[Callable] = None):
        super().__init__(parent, width=width, height=height, bg=bg, highlightthickness=0, bd=0)
        self.w = width
        self.h = height
        self.k = scale
        self.on_right_click = on_right_click

        self._last_sig = None
        self._last_metrics = None
        self._tooltip_win: Optional[tk.Toplevel] = None
        self._tooltip_lbl: Optional[tk.Label] = None
        self._hover = False

        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_press_hide)
        self.bind("<Destroy>", self._on_destroy)
        if self.on_right_click is not None:
            self.bind("<Button-3>", self.on_right_click)

        self._draw(0.0, 0.0, 0.0, 0.0, 0.0)

    def update_metrics(self, m):
        self._last_metrics = m
        vals = tuple(max(0.0, min(100.0, float(getattr(m, key, 0.0)))) for key, _, _ in self.METRICS_SPEC)
        sig = tuple(int(round(v)) for v in vals)
        if sig != self._last_sig:
            self._last_sig = sig
            self._draw(*vals)
        if self._hover and self._tooltip_lbl is not None:
            self._refresh_tooltip_text()

    def _draw(self, *vals: float):
        self.delete("all")
        k = self.k
        w, h = self.w, self.h

        # Sleek dark pill enclosure blending seamlessly with VM_BG_TOPBAR
        draw_rounded_rect(self, 1, 1, w - 2, h - 2, sc(5, k), fill="#1d2834", outline="#34485c", width=1)

        pad_x = sc(8, k)
        inner_w = max(1, w - 2 * pad_x)
        n = len(self.METRICS_SPEC)
        cell_w = inner_w / n

        bar_w = max(sc(9, k), int(round(sc(11, k))))
        bar_top = sc(5, k)
        bar_bot = h - sc(5, k)
        bar_h = max(sc(14, k), bar_bot - bar_top)
        bar_r = max(2, sc(3, k))

        for idx, ((_, label, color), pct) in enumerate(zip(self.METRICS_SPEC, vals)):
            cell_l = pad_x + idx * cell_w
            cell_r = cell_l + cell_w
            if idx > 0:
                sep_x = int(round(cell_l))
                self.create_line(sep_x, sc(7, k), sep_x, h - sc(7, k), fill="#293949")

            # Layout inside cell: crisp uppercase label on the left, rounded vertical bar on the right
            bar_x2 = cell_r - sc(5, k)
            bar_x1 = bar_x2 - bar_w
            lbl_x = bar_x1 - sc(5, k)

            self.create_text(
                lbl_x, h / 2.0, text=label, anchor="e",
                fill="#d2e1ef", font=("Segoe UI", sf(8, k), "bold")
            )

            # Recessed well
            draw_rounded_rect(
                self, bar_x1, bar_top, bar_x2, bar_bot,
                bar_r, fill="#0e151d", outline="#364a5e", width=1
            )

            # Vertical fill bar (bottom-to-top)
            p = max(0.0, min(100.0, pct)) / 100.0
            fill_h = (bar_h - 2) * p
            if pct >= 1.0:
                fill_h = max(2.0, fill_h)
            if fill_h >= 1.0:
                fy2 = bar_bot - 1
                fy1 = max(bar_top + 1, fy2 - fill_h)
                fx1 = bar_x1 + 1
                fx2 = bar_x2 - 1
                if (fy2 - fy1) >= max(4.0, bar_r * 1.4):
                    draw_rounded_rect(self, fx1, fy1, fx2, fy2, max(1.5, bar_r - 1), fill=color, outline="")
                else:
                    self.create_rectangle(fx1, fy1, fx2, fy2, fill=color, outline="")

    def _format_tooltip(self) -> str:
        m = self._last_metrics
        if m is None:
            return "System Monitor (mintavétel…)"
        if m.net_down_kbs >= 1024:
            dn = f"{m.net_down_kbs / 1024.0:.1f} MB/s"
        else:
            dn = f"{m.net_down_kbs:.0f} KB/s"
        if m.net_up_kbs >= 1024:
            up = f"{m.net_up_kbs / 1024.0:.1f} MB/s"
        else:
            up = f"{m.net_up_kbs:.0f} KB/s"
        gpu_txt = f"{m.gpu_pct:.0f}%" if m.gpu_available else "N/A"
        return (
            f"CPU {m.cpu_pct:.0f}%  ·  "
            f"RAM {m.ram_pct:.0f}% ({m.ram_used_gb:.1f}/{m.ram_total_gb:.0f} GB)  ·  "
            f"DISK {m.disk_mb_s:.1f} MB/s  ·  "
            f"GPU {gpu_txt}  ·  "
            f"NET ↓{dn} ↑{up}"
        )

    def _refresh_tooltip_text(self):
        if self._tooltip_lbl is not None and self._tooltip_lbl.winfo_exists():
            try:
                self._tooltip_lbl.config(text=self._format_tooltip())
            except Exception:
                pass

    def _on_enter(self, _event=None):
        self._hover = True
        self._hide_tooltip()
        try:
            tw = tk.Toplevel(self)
            tw.wm_overrideredirect(True)
            tw.attributes("-topmost", True)
            tw.configure(bg="#364a5e")
            lbl = tk.Label(
                tw, text=self._format_tooltip(),
                font=("Segoe UI", max(8, sf(8, self.k))),
                fg="#dce8f4", bg="#141e28", padx=sc(8, self.k), pady=sc(4, self.k),
            )
            lbl.pack(padx=1, pady=1)
            tx = int(self.winfo_rootx())
            ty = int(self.winfo_rooty() + self.winfo_height() + 4)
            tw.geometry(f"+{tx}+{ty}")
            self._tooltip_win = tw
            self._tooltip_lbl = lbl
        except Exception:
            self._hide_tooltip()

    def _on_press_hide(self, _event=None):
        self._hide_tooltip()

    def _on_leave(self, _event=None):
        self._hover = False
        self._hide_tooltip()

    def _on_destroy(self, _event=None):
        self._hover = False
        self._hide_tooltip()

    def _hide_tooltip(self):
        if self._tooltip_win is not None:
            try:
                self._tooltip_win.destroy()
            except Exception:
                pass
        self._tooltip_win = None
        self._tooltip_lbl = None
