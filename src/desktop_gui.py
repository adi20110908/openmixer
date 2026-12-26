"""
OpenMixer Potato - Ultra-Clean VB Voicemeeter Potato Native Desktop Console (v0.2)
Features:
- Dedicated OpenMixer Virtual Audio Ports (OpenMixer Input / Aux / VAIO3 + OpenMixer B1 / B2 / B3)
- Independent per-bus output routing (A1-A5 physical, B1-B3 virtual) — zero Voicemeeter dependency
- Live Windows Media Controller (Spotify / YouTube / Opera / Edge / VLC) inside the Cassette Deck
- Live Windows Per-App Volume Mixer under GAMES / AUX / Stream
- Frameless dark-slate chassis, rounded PillButtons, full real-time DSP & 8x8 Matrix Routing
"""

import ctypes
from ctypes import wintypes
import math
import os
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog
from typing import List, Dict, Optional, Tuple

from version import APP_NAME, APP_VERSION, APP_VERSION_TAG
from state_manager import (
    StateManager, TOTAL_STRIPS, TOTAL_BUSES, BUS_CODES, CHANNEL_MODES
)
from audio_engine import AudioEngine
from app_sessions import WindowsAppSessionManager
from media_controller import SystemMediaController
from sys_monitor import SystemMonitor
from virtual_ports import (
    VIRTUAL_STRIP_PORT_NAMES,
    VIRTUAL_BUS_PORT_NAMES,
    check_pnp_6_ports,
    detect_openmixer_ports,
    get_usbip_driver_health,
)
from widgets import (
    VM_BG_CHASSIS, VM_BG_TOPBAR, VM_BG_PANEL, VM_BG_WELL, VM_BG_DARK,
    VM_HAIRLINE, VM_HILITE, VM_TEXT_LIGHT, VM_TEXT_SOFT, VM_TEXT_DIM,
    VM_MINT, VM_MINT_BG, VM_CORAL, VM_CYAN, VM_AMBER, VM_BTN_IDLE_BG,
    PillButton, RotaryKnob, IntelliPanPad, SurroundPanPad, MiniWidthSlider,
    MiniAppRow, VoicemeeterFader, SegmentedLedMeter, CassetteDeckWidget,
    SystemMonitorWidget,
    sc as w_scale, sf as w_font,
)


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def get_all_monitor_work_areas(root: tk.Tk) -> List[Tuple[int, int, int, int, bool]]:
    """
    Returns list of (left, top, right, bottom, is_primary) work areas across all
    connected Windows displays (including negative-coordinate secondary monitors).
    """
    monitors: List[Tuple[int, int, int, int, bool]] = []
    try:
        user32 = ctypes.windll.user32
        MONITORENUMPROC = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
        )

        def _cb(hmon, _hdc, _lprect, _lparam):
            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(_MONITORINFO)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                w = mi.rcWork
                monitors.append((int(w.left), int(w.top), int(w.right), int(w.bottom), bool(mi.dwFlags & 1)))
            return True

        cb_fn = MONITORENUMPROC(_cb)
        user32.EnumDisplayMonitors(None, None, cb_fn, 0)
    except Exception:
        monitors = []

    if not monitors:
        monitors = [(0, 0, max(800, root.winfo_screenwidth()), max(600, root.winfo_screenheight()), True)]
    return monitors

BASE_WIN_W = 1288
BASE_WIN_H = 668

UI_SCALE_PRESETS = [
    ("Compact   (1288 × 668 — 100%)", 1.00),
    ("Standard  (1480 × 768 — 115%)", 1.15),
    ("Large     (1610 × 835 — 125%)", 1.25),
    ("XL / 1440p (1804 × 935 — 140%)", 1.40),
]


def short_name(name: Optional[str], max_len: int = 16) -> str:
    if not name:
        return "Select Input Device"
    s = name
    for core in (
        "OpenMixer VAIO3 Input",
        "OpenMixer Aux Input",
        "OpenMixer Input",
        "OpenMixer B1",
        "OpenMixer B2",
        "OpenMixer B3",
    ):
        if core.lower() in s.lower():
            s = core
            break
    s = s.replace("(VB-Audio VoiceMeeter ", "(")
    s = s.replace(" [Loopback]", "")
    s = s.replace("Realtek(R) Audio", "Realtek")
    return (s[: max_len - 1] + "…") if len(s) > max_len else s


def find_icon_path(app_dir: str) -> Optional[str]:
    candidates = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(sys._MEIPASS, "assets", "openmixer.ico"))
        candidates.append(os.path.join(sys._MEIPASS, "openmixer.ico"))
    candidates.append(os.path.join(app_dir, "assets", "openmixer.ico"))
    candidates.append(os.path.join(app_dir, "openmixer.ico"))
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


class DesktopMixerApp:
    def __init__(self, root: tk.Tk, state_mgr: StateManager, engine: AudioEngine, app_dir: str):
        self.root = root
        self.state_mgr = state_mgr
        self.engine = engine
        self.app_dir = app_dir
        self.app_sessions = WindowsAppSessionManager()
        self.media = SystemMediaController()
        self.sys_mon = SystemMonitor()
        self._force_tape_mode = False
        self._dragging = False
        self._has_user_dragged = False
        self._tick_after_id: Optional[str] = None
        self._last_sys_mon_draw = 0.0
        self._last_bus_pk_txt = [""] * TOTAL_BUSES
        self._is_minimized = False
        self.sys_monitor_widget: Optional[SystemMonitorWidget] = None

        monitors = get_all_monitor_work_areas(self.root)
        req_scale = float(getattr(self.state_mgr, "ui_scale", 1.15))
        saved_x = getattr(self.state_mgr, "window_x", None)
        saved_y = getattr(self.state_mgr, "window_y", None)

        target_mon = self._primary_monitor(monitors)
        if saved_x is not None and saved_y is not None:
            est_w = w_scale(BASE_WIN_W, req_scale)
            est_h = w_scale(BASE_WIN_H, req_scale)
            found_mon = self._find_monitor_for_rect(saved_x, saved_y, est_w, est_h, monitors)
            if found_mon is not None:
                target_mon = found_mon

        self.ui_scale = self._clamp_scale_to_monitor(req_scale, target_mon)
        self.win_w = self._s(BASE_WIN_W)
        self.win_h = self._s(BASE_WIN_H)
        self.root.title(f"{APP_NAME} {APP_VERSION_TAG}")
        self.root.configure(bg=VM_HAIRLINE)
        self.root.resizable(False, False)
        self.root.overrideredirect(True)

        m_l, m_t, m_r, m_b, _ = target_mon
        if saved_x is not None and saved_y is not None and self._find_monitor_for_rect(saved_x, saved_y, self.win_w, self.win_h, monitors) is not None:
            max_x = max(m_l, m_r - self.win_w)
            max_y = max(m_t, m_b - self.win_h)
            px = max(m_l, min(int(saved_x), max_x))
            py = max(m_t, min(int(saved_y), max_y))
        else:
            mw = max(800, m_r - m_l)
            mh = max(600, m_b - m_t)
            px = m_l + max(0, (mw - self.win_w) // 2)
            py = m_t + max(0, (mh - self.win_h) // 2 - self._s(8))
        self._init_pos = (px, py)
        self.root.geometry(self._format_geom(self.win_w, self.win_h, px, py))

        ico = find_icon_path(app_dir)
        if ico:
            try:
                self.root.iconbitmap(ico)
            except Exception:
                pass

        self._drag_off_x = 0
        self._drag_off_y = 0
        self._cached_need_reboot = False
        self._cached_driver_healthy = True

        self._auto_bind_openmixer_ports()
        self._refresh_reboot_flag()

        self._last_app_snapshots: Dict[int, list] = {5: None, 6: None, 7: None}
        self._app_lock = threading.Lock()
        self._pending_app_updates: Dict[int, tuple] = {}
        self.shell = None

        self._build_ui_shell()
        self._refresh_all_labels()

        self.root.after(10, self._register_taskbar_style)

        self.running = True
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        if getattr(self.state_mgr, "enable_media_deck", True):
            self.media.start()
        if getattr(self.state_mgr, "show_sys_monitor", True):
            self.sys_mon.start()
        self._app_poll_thread = threading.Thread(target=self._poll_windows_apps_loop, name="OpenMixer-AppPoll", daemon=True)
        self._app_poll_thread.start()
        self._tick_after_id = self.root.after(50, self._ui_tick_loop)
        self._om_active_count = sum(1 for v in detect_openmixer_ports(self.engine.devices_cache).values() if v is not None)
        self._port_rescan_pending = False
        self._port_watch_thread = threading.Thread(target=self._port_watchdog_loop, name="OpenMixer-PortWatch", daemon=True)
        self._port_watch_thread.start()

    def _s(self, val: float) -> int:
        return w_scale(val, self.ui_scale)

    def _f(self, pt: float) -> int:
        return w_font(pt, self.ui_scale)

    @staticmethod
    def _format_geom(w: int, h: int, x: int, y: int) -> str:
        # Must always keep '+{x}+{y}' so Tcl treats negative coordinates as offsets
        # from the virtual-screen left origin (e.g. '+-1700+110') rather than right edge.
        return f"{int(w)}x{int(h)}+{int(x)}+{int(y)}"

    @staticmethod
    def _primary_monitor(monitors: List[Tuple[int, int, int, int, bool]]) -> Tuple[int, int, int, int, bool]:
        for m in monitors:
            if m[4]:
                return m
        return monitors[0]

    @staticmethod
    def _find_monitor_for_rect(x: int, y: int, w: int, h: int, monitors: List[Tuple[int, int, int, int, bool]]) -> Optional[Tuple[int, int, int, int, bool]]:
        best_mon = None
        best_area = 0
        req_w = min(80, max(1, w))
        req_h = min(40, max(1, h))
        for m in monitors:
            ml, mt, mr, mb, _ = m
            ow = min(x + w, mr) - max(x, ml)
            oh = min(y + h, mb) - max(y, mt)
            if ow >= req_w and oh >= req_h:
                area = ow * oh
                if area > best_area:
                    best_area = area
                    best_mon = m
        return best_mon

    def _find_monitor_for_point(self, cx: int, cy: int, monitors: List[Tuple[int, int, int, int, bool]]) -> Tuple[int, int, int, int, bool]:
        for m in monitors:
            if m[0] <= cx < m[2] and m[1] <= cy < m[3]:
                return m
        return self._primary_monitor(monitors)

    @staticmethod
    def _clamp_scale_to_monitor(scale: float, mon: Tuple[int, int, int, int, bool]) -> float:
        sw = max(800, mon[2] - mon[0])
        sh = max(600, mon[3] - mon[1])
        max_w_scale = (sw * 0.96) / BASE_WIN_W
        max_h_scale = (sh * 0.92) / BASE_WIN_H
        max_fit = max(0.85, min(1.50, max_w_scale, max_h_scale))
        return round(max(0.85, min(scale, max_fit)), 2)

    def _clamp_scale_to_screen(self, scale: float) -> float:
        monitors = get_all_monitor_work_areas(self.root)
        cx = self.root.winfo_x() + max(1, self.win_w // 2) if hasattr(self, "win_w") else 0
        cy = self.root.winfo_y() + max(1, self.win_h // 2) if hasattr(self, "win_h") else 0
        mon = self._find_monitor_for_point(cx, cy, monitors) if hasattr(self, "win_w") else self._primary_monitor(monitors)
        return self._clamp_scale_to_monitor(scale, mon)

    def _build_ui_shell(self):
        if self.shell is not None:
            try:
                self.shell.destroy()
            except Exception:
                pass

        self.shell = tk.Frame(self.root, bg=VM_BG_CHASSIS, width=self.win_w - 2, height=self.win_h - 2)
        self.shell.place(x=1, y=1)
        self.shell.pack_propagate(False)

        self.hw_out_btns: List[PillButton] = []
        self.hw_out_labels: List[tk.Label] = []
        self.strip_refs: List[Dict] = []
        self.bus_refs: List[Dict] = []
        self.tape_route_btns: List[PillButton] = []
        self.ext_ret_knobs: Dict[tuple, RotaryKnob] = {}
        self.virt_app_containers: Dict[int, tk.Frame] = {}

        self._build_top_bar()
        self._build_main_console()
        self._build_status_bar()

    def _set_ui_scale(self, new_scale: float):
        monitors = get_all_monitor_work_areas(self.root)
        cx = self.root.winfo_x() + self.win_w // 2
        cy = self.root.winfo_y() + self.win_h // 2
        mon = self._find_monitor_for_point(cx, cy, monitors)

        clamped = self._clamp_scale_to_monitor(float(new_scale), mon)
        self.ui_scale = clamped
        self.state_mgr.ui_scale = clamped

        self.win_w = self._s(BASE_WIN_W)
        self.win_h = self._s(BASE_WIN_H)
        m_l, m_t, m_r, m_b, _ = mon
        mw = max(800, m_r - m_l)
        mh = max(600, m_b - m_t)
        px = m_l + max(0, (mw - self.win_w) // 2)
        py = m_t + max(0, (mh - self.win_h) // 2 - self._s(8))
        self.root.geometry(self._format_geom(self.win_w, self.win_h, px, py))
        self.state_mgr.window_x = int(px)
        self.state_mgr.window_y = int(py)
        self.state_mgr.save_to_disk()

        self._build_ui_shell()
        self._last_app_snapshots = {5: None, 6: None, 7: None}
        self._last_sys_mon_draw = 0.0
        self._refresh_all_labels()

    def _auto_fit_ui_scale(self):
        monitors = get_all_monitor_work_areas(self.root)
        cx = self.root.winfo_x() + self.win_w // 2
        cy = self.root.winfo_y() + self.win_h // 2
        mon = self._find_monitor_for_point(cx, cy, monitors)
        sw = max(800, mon[2] - mon[0])
        sh = max(600, mon[3] - mon[1])
        best = min((sw * 0.94) / BASE_WIN_W, (sh * 0.90) / BASE_WIN_H, 1.40)
        self._set_ui_scale(max(1.0, round(best, 2)))

    def _register_taskbar_style(self):
        try:
            GWL_EXSTYLE = -20
            WS_EX_APPWINDOW = 0x00040000
            WS_EX_TOOLWINDOW = 0x00000080
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            style = (style & ~WS_EX_TOOLWINDOW) | WS_EX_APPWINDOW
            ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
            self.root.withdraw()
            self.root.after(10, self._finish_deiconify)
        except Exception:
            pass

    def _finish_deiconify(self):
        try:
            self.root.deiconify()
            if not self._has_user_dragged and hasattr(self, "_init_pos"):
                px, py = self._init_pos
                self.root.geometry(self._format_geom(self.win_w, self.win_h, px, py))
        except Exception:
            pass

    def _minimize_window(self):
        try:
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            ctypes.windll.user32.ShowWindow(hwnd, 6)
        except Exception:
            self.root.iconify()

    def _start_drag(self, event):
        self._dragging = True
        self._has_user_dragged = True
        self._drag_off_x = event.x_root - self.root.winfo_x()
        self._drag_off_y = event.y_root - self.root.winfo_y()

    def _do_drag(self, event):
        if not self._dragging:
            return
        nx = int(event.x_root - self._drag_off_x)
        ny = int(event.y_root - self._drag_off_y)
        self.root.geometry(f"+{nx}+{ny}")

    def _end_drag(self, _event=None):
        if self._dragging:
            self._dragging = False
            self._save_window_position(save_disk=True)

    def _save_window_position(self, save_disk: bool = True):
        try:
            wx = int(self.root.winfo_x())
            wy = int(self.root.winfo_y())
            if wx <= -30000 or wy <= -30000:
                return
            self.state_mgr.window_x = wx
            self.state_mgr.window_y = wy
            if save_disk:
                self.state_mgr.save_to_disk()
        except Exception:
            pass

    def _refresh_reboot_flag(self):
        try:
            health = get_usbip_driver_health()
            filter_run = bool(health.get("filter_running", False))
            self._cached_driver_healthy = bool(health.get("healthy", False)) and filter_run
            self._cached_need_reboot = False if filter_run else bool(health.get("need_reboot", False))
        except Exception:
            self._cached_driver_healthy = True
            self._cached_need_reboot = False

    def _is_non_wasapi_openmixer(self, dev_id: Optional[int], dev_name: Optional[str], is_input: bool = True) -> bool:
        if dev_name and "openmixer" in dev_name.lower():
            resolved = self.engine.resolve_device_id(dev_id, dev_name, is_input=is_input)
            if resolved is None:
                return True
        if dev_id is not None and 0 <= dev_id < len(self.engine.devices_cache):
            d = self.engine.devices_cache[dev_id]
            d_low = (d.get("name") or "").lower()
            if "openmixer" in d_low:
                if "WASAPI" not in d.get("hostApiName", ""):
                    return True
                if self.engine.resolve_device_id(dev_id, d.get("name"), is_input=is_input) is None:
                    return True
        return False

    def _auto_bind_openmixer_ports(self, force_virtual_rebind: bool = False):
        """
        Binds OpenMixer's OWN dedicated unidirectional WASAPI virtual audio ports:
          - Strips 5..7 (GAMES / AUX / Stream) -> Playback-only OpenMixer Input / Aux / VAIO3
          - Buses 5..7 (B1 / B2 / B3)         -> Mic-only OpenMixer B1 / B2 / B3
        Never binds legacy VoiceMeeter or wrong-direction endpoints.
        """
        om_ports = detect_openmixer_ports(self.engine.devices_cache)
        in_cats = self.engine.get_categorized_inputs()
        out_cats = self.engine.get_categorized_outputs()

        # 1. Bind Virtual Inputs (Strips 5, 6, 7) to WASAPI OpenMixer Input / Aux Input / VAIO3 Input
        for s_idx, port_name in VIRTUAL_STRIP_PORT_NAMES.items():
            s = self.state_mgr.strips[s_idx]
            port_idx = om_ports.get(port_name)
            cur_name = (s.device_name or "").lower()
            is_legacy_vm = "voicemeeter" in cur_name
            is_bad_om = self._is_non_wasapi_openmixer(s.device_id, s.device_name, is_input=True)
            if port_idx is not None and (force_virtual_rebind or s.device_id is None or is_legacy_vm or is_bad_om or s.device_id != port_idx):
                self.engine.update_strip_device(s_idx, port_idx)
            elif (is_legacy_vm or is_bad_om) and port_idx is None:
                self.engine.update_strip_device(s_idx, None)

        # 2. Bind Virtual Output Buses (B1, B2, B3 -> buses 5, 6, 7) to WASAPI OpenMixer B1 / B2 / B3
        for b_idx, port_name in VIRTUAL_BUS_PORT_NAMES.items():
            b = self.state_mgr.buses[b_idx]
            port_idx = om_ports.get(port_name)
            cur_name = (b.device_name or "").lower()
            is_legacy_vm = "voicemeeter" in cur_name
            is_bad_om = self._is_non_wasapi_openmixer(b.device_id, b.device_name, is_input=False)
            if port_idx is not None and (force_virtual_rebind or b.device_id is None or is_legacy_vm or is_bad_om or b.device_id != port_idx):
                self.engine.update_bus_device(b_idx, port_idx)
            elif (is_legacy_vm or is_bad_om) and port_idx is None:
                self.engine.update_bus_device(b_idx, None)

        # 3. On brand-new setup only, auto-bind physical microphones (HW 1-3) & physical speakers (A1-A2)
        any_hw_set = any(self.state_mgr.strips[i].device_id is not None for i in range(5)) or \
                     any(self.state_mgr.buses[i].device_id is not None for i in range(5))
        if not any_hw_set:
            hw_mics = [
                d for d in in_cats["mics"]
                if not any(skip in d["name"].lower() for skip in ("voicemeeter", "openmixer", "steam"))
            ]
            for i, d in enumerate(hw_mics[:3]):
                self.engine.update_strip_device(i, int(d["index"]))

            phys_outs = [
                d for d in out_cats["wasapi"]
                if not any(skip in d["name"].lower() for skip in ("voicemeeter", "openmixer", "steam", "digital"))
            ]
            if len(phys_outs) >= 1:
                self.engine.update_bus_device(0, int(phys_outs[0]["index"]))
            if len(phys_outs) >= 2:
                self.engine.update_bus_device(1, int(phys_outs[1]["index"]))

    # =====================================================================
    # TOP BAR (Logo + v0.2 + Virtual Ports Pill + VBAN + A1..A5 + Menu/?/_/X)
    # =====================================================================
    def _build_top_bar(self):
        k = self.ui_scale
        top_h = self._s(54)
        top = tk.Frame(self.shell, bg=VM_BG_TOPBAR, width=self.win_w - 2, height=top_h)
        top.place(x=0, y=0)
        top.pack_propagate(False)
        top.bind("<Button-1>", self._start_drag)
        top.bind("<B1-Motion>", self._do_drag)
        top.bind("<ButtonRelease-1>", self._end_drag)

        logo = tk.Frame(top, bg=VM_BG_TOPBAR)
        logo.place(x=self._s(10), y=self._s(7))
        logo.bind("<Button-1>", self._start_drag)
        logo.bind("<B1-Motion>", self._do_drag)
        logo.bind("<ButtonRelease-1>", self._end_drag)
        for w_item in (
            tk.Label(logo, text="OPEN", font=("Segoe UI", self._f(10), "bold"), bg="#d9532f", fg="#ffffff", padx=self._s(5), pady=self._s(1)),
            tk.Label(logo, text="MIXER", font=("Segoe UI", self._f(10), "bold"), bg=VM_BG_TOPBAR, fg="#e4eef7", padx=self._s(3)),
            tk.Label(logo, text="x64", font=("Segoe UI", self._f(7)), bg=VM_BG_TOPBAR, fg=VM_TEXT_DIM),
            tk.Label(logo, text=" Potato", font=("Georgia", self._f(14), "bold italic"), bg=VM_BG_TOPBAR, fg="#eadbc0"),
            tk.Label(logo, text=f"  {APP_VERSION_TAG}", font=("Segoe UI", self._f(8), "bold"), bg=VM_BG_TOPBAR, fg=VM_MINT),
        ):
            w_item.pack(side=tk.LEFT)
            w_item.bind("<Button-1>", self._start_drag)
            w_item.bind("<B1-Motion>", self._do_drag)
            w_item.bind("<ButtonRelease-1>", self._end_drag)

        sub = tk.Label(top, text="OPEN-SOURCE EDITION  ·  OWN VIRTUAL AUDIO PORTS & LIVE MEDIA CONTROL",
                       font=("Segoe UI", self._f(7)), fg="#7691ab", bg=VM_BG_TOPBAR)
        sub.place(x=self._s(12), y=self._s(35))
        sub.bind("<Button-1>", self._start_drag)
        sub.bind("<B1-Motion>", self._do_drag)
        sub.bind("<ButtonRelease-1>", self._end_drag)

        # Inline Xubuntu-style Mini System Monitor (CPU | RAM | DISK | GPU | NET)
        self.sys_monitor_widget = SystemMonitorWidget(
            top,
            width=self._s(380),
            height=self._s(36),
            bg=VM_BG_TOPBAR,
            scale=k,
            on_right_click=self._popup_sys_monitor_menu,
        )
        self.sys_monitor_widget.bind("<Button-1>", self._start_drag, add="+")
        self.sys_monitor_widget.bind("<B1-Motion>", self._do_drag, add="+")
        self.sys_monitor_widget.bind("<ButtonRelease-1>", self._end_drag, add="+")
        if getattr(self.state_mgr, "show_sys_monitor", True):
            self.sys_monitor_widget.place(x=self._s(398), y=self._s(9))
            self.sys_monitor_widget.update_metrics(self.sys_mon.get_metrics())

        tk.Frame(top, bg=VM_HAIRLINE, width=1, height=top_h).place(x=self._s(858), y=0)

        # VBAN Pill
        self.btn_vban = PillButton(
            top, width=self._s(54), height=self._s(22), text="VBAN",
            command=self._toggle_vban, on_right_click=self._open_vban_dialog,
            active=self.state_mgr.fx.vban_enabled, style="mint",
            font_size=self._f(8), radius=self._s(4), bg=VM_BG_TOPBAR, scale=k
        )
        self.btn_vban.place(x=self._s(796), y=self._s(15))

        # Hardware Out A1..A5 Pills
        coords = [(0, 866, 5), (1, 894, 5), (2, 922, 5), (3, 866, 29), (4, 894, 29)]
        for b_idx, bx, by in coords:
            pb = PillButton(
                top, width=self._s(25), height=self._s(21), text=f"A{b_idx+1}",
                style="mint", font_size=self._f(7), radius=self._s(4), bg=VM_BG_TOPBAR, idle_fg=VM_TEXT_SOFT, scale=k
            )
            pb.command = lambda idx=b_idx, w=pb: self._popup_output_menu(idx, w)
            pb.place(x=self._s(bx), y=self._s(by))
            self.hw_out_btns.append(pb)

        hw_info = tk.Frame(top, bg=VM_BG_TOPBAR, width=self._s(200), height=self._s(50))
        hw_info.place(x=self._s(954), y=self._s(2))
        hw_info.pack_propagate(False)
        hw_info.bind("<Button-1>", self._start_drag)
        hw_info.bind("<B1-Motion>", self._do_drag)
        hw_info.bind("<ButtonRelease-1>", self._end_drag)

        lbl_hw_hdr = tk.Label(hw_info, text="HARDWARE OUT   48kHz | 480", font=("Segoe UI", self._f(7), "bold"),
                              fg="#9cb4cc", bg=VM_BG_TOPBAR, anchor="w")
        lbl_hw_hdr.place(x=self._s(2), y=1)
        lbl_hw_hdr.bind("<Button-1>", self._start_drag)
        lbl_hw_hdr.bind("<B1-Motion>", self._do_drag)
        lbl_hw_hdr.bind("<ButtonRelease-1>", self._end_drag)
        for b_idx in range(3):
            lbl = tk.Label(hw_info, text=f"A{b_idx+1}: ---", font=("Segoe UI", self._f(6)),
                           fg=VM_TEXT_DIM, bg=VM_BG_TOPBAR, anchor="w", cursor="hand2")
            lbl.place(x=self._s(2), y=self._s(15 + b_idx * 11))
            lbl.bind("<Button-1>", lambda e, idx=b_idx, w=lbl: self._popup_output_menu(idx, w))
            self.hw_out_labels.append(lbl)

        self.btn_menu = PillButton(
            top, width=self._s(54), height=self._s(22), text="Menu", command=self._popup_main_menu,
            style="light", font_size=self._f(8), radius=self._s(4), bg=VM_BG_TOPBAR, idle_fg=VM_TEXT_LIGHT, scale=k
        )
        self.btn_menu.place(x=self.win_w - self._s(130), y=self._s(14))

        PillButton(
            top, width=self._s(21), height=self._s(22), text="?", command=self._show_help,
            style="light", font_size=self._f(8), radius=self._s(3), bg=VM_BG_TOPBAR, idle_fg=VM_TEXT_LIGHT, scale=k
        ).place(x=self.win_w - self._s(72), y=self._s(14))

        PillButton(
            top, width=self._s(21), height=self._s(22), text="—", command=self._minimize_window,
            style="light", font_size=self._f(8), radius=self._s(3), bg=VM_BG_TOPBAR, idle_fg=VM_TEXT_LIGHT, scale=k
        ).place(x=self.win_w - self._s(49), y=self._s(14))

        PillButton(
            top, width=self._s(21), height=self._s(22), text="✕", command=self.on_close,
            style="red", font_size=self._f(8), radius=self._s(3), bg=VM_BG_TOPBAR, idle_fg=VM_TEXT_LIGHT, scale=k
        ).place(x=self.win_w - self._s(26), y=self._s(14))

        tk.Frame(self.shell, bg=VM_HAIRLINE, width=self.win_w - 2, height=1).place(x=0, y=top_h)

    # =====================================================================
    # MAIN CONSOLE
    # =====================================================================
    def _build_main_console(self):
        main_y = self._s(55)
        main_h = self._s(592)
        main = tk.Frame(self.shell, bg=VM_BG_CHASSIS, width=self.win_w - 2, height=main_h)
        main.place(x=0, y=main_y)
        main.pack_propagate(False)

        x_off = self._s(2)
        hw_step = self._s(112)
        hw_w = hw_step - 1
        for s_idx in range(5):
            x_pos = x_off + s_idx * hw_step
            self._build_hw_strip(main, s_idx, x_pos, y=0, w=hw_w, h=main_h)
            tk.Frame(main, bg=VM_HAIRLINE, width=1, height=main_h - 2).place(x=x_pos + hw_w, y=1)

        vx_start = x_off + 5 * hw_step
        v_step = self._s(97)
        v_w = v_step - 1
        for v_i, s_idx in enumerate((5, 6, 7)):
            x_pos = vx_start + v_i * v_step
            self._build_virtual_strip(main, s_idx, x_pos, y=0, w=v_w, h=main_h)
            tk.Frame(main, bg=VM_HAIRLINE, width=1, height=main_h - 2).place(x=x_pos + v_w, y=1)

        div_x = vx_start + 3 * v_step
        div_w = max(2, self._s(2))
        tk.Frame(main, bg="#16202a", width=div_w, height=main_h).place(x=div_x, y=0)

        rx = div_x + div_w + 1
        rw = (self.win_w - 2) - rx
        ur_h = self._s(168)
        self._build_upper_right_panel(main, x=rx, y=0, w=rw, h=ur_h)
        tk.Frame(main, bg=VM_HAIRLINE, width=rw, height=1).place(x=rx, y=ur_h)
        ms_y = ur_h + 2
        self._build_master_section(main, x=rx, y=ms_y, w=rw, h=main_h - ms_y)

    def _build_hw_strip(self, parent, s_idx: int, x: int, y: int, w: int, h: int):
        k = self.ui_scale
        s = self.state_mgr.strips[s_idx]
        frame = tk.Frame(parent, bg=VM_BG_PANEL, width=w, height=h)
        frame.place(x=x, y=y)
        frame.pack_propagate(False)

        hdr = tk.Frame(frame, bg=VM_BG_PANEL, height=self._s(17))
        hdr.pack(fill=tk.X, padx=self._s(2), pady=(self._s(2), 0))
        hdr.pack_propagate(False)
        lbl_dot = tk.Label(hdr, text="●", font=("Segoe UI", self._f(5)), fg="#5c7288", bg=VM_BG_PANEL, padx=0)
        lbl_dot.pack(side=tk.LEFT)
        lbl_name = tk.Label(hdr, text=s.name, font=("Segoe UI", self._f(7), "bold"),
                            fg="#b2cae0", bg=VM_BG_PANEL, anchor="w", cursor="hand2", padx=0)
        lbl_name.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(self._s(1), 0))
        lbl_name.bind("<Button-3>", lambda e, idx=s_idx: self._rename_strip(idx))

        lbl_dev = tk.Label(frame, text="Select Input Device", font=("Segoe UI", self._f(6)),
                           fg="#7d95ad", bg=VM_BG_PANEL, anchor="w", cursor="hand2")
        lbl_dev.pack(fill=tk.X, padx=self._s(5), pady=(0, self._s(3)))
        lbl_dev.bind("<Button-1>", lambda e, idx=s_idx, wd=lbl_dev: self._popup_input_menu(idx, wd))

        ip_bar = tk.Frame(frame, bg=VM_BG_PANEL, height=self._s(18))
        ip_bar.pack(fill=tk.X, padx=self._s(4))
        ip_bar.pack_propagate(False)
        tk.Label(ip_bar, text="INTELLIPAN", font=("Segoe UI", self._f(6), "bold"),
                 fg="#88a2bc", bg=VM_BG_PANEL).pack(side=tk.LEFT, padx=(self._s(12), 0))
        btn_eq = PillButton(
            ip_bar, width=self._s(22), height=self._s(15), text="EQ",
            command=lambda idx=s_idx: self._toggle_strip_eq(idx),
            on_right_click=lambda idx=s_idx: self._open_eq6_dialog(False, idx),
            active=s.eq_enabled, style="cyan", font_size=self._f(6), radius=self._s(3), bg=VM_BG_PANEL, scale=k
        )
        btn_eq.pack(side=tk.RIGHT, pady=1)

        ip_pad = IntelliPanPad(
            frame, width=w - self._s(10), height=self._s(78),
            x_val=s.intellipan_x, y_val=s.intellipan_y, mode=s.intellipan_mode,
            on_change=lambda px, py, md, idx=s_idx: self._on_intellipan(idx, px, py, md),
            scale=k,
        )
        ip_pad.pack(padx=self._s(4), pady=(1, self._s(3)))

        dyn_lbl = tk.Frame(frame, bg=VM_BG_PANEL)
        dyn_lbl.pack(fill=tk.X, padx=self._s(3))
        for txt in ("Comp.", "Gate", "Denoiser"):
            tk.Label(dyn_lbl, text=txt, font=("Segoe UI", self._f(6)), fg=VM_TEXT_DIM, bg=VM_BG_PANEL).pack(side=tk.LEFT, expand=True)

        dyn_row = tk.Frame(frame, bg=VM_BG_PANEL)
        dyn_row.pack(fill=tk.X, padx=self._s(3), pady=(0, self._s(3)))
        knob_30 = self._s(30)
        k_comp = RotaryKnob(dyn_row, knob_30, 0.0, 10.0, s.comp_knob,
                            lambda v, idx=s_idx: self._set_strip_attr(idx, "comp_knob", v), scale=k)
        k_gate = RotaryKnob(dyn_row, knob_30, 0.0, 10.0, s.gate_knob,
                            lambda v, idx=s_idx: self._set_strip_attr(idx, "gate_knob", v), scale=k)
        k_den  = RotaryKnob(dyn_row, knob_30, 0.0, 10.0, s.denoiser_knob,
                            lambda v, idx=s_idx: self._set_strip_attr(idx, "denoiser_knob", v), scale=k)
        k_comp.pack(side=tk.LEFT, expand=True)
        k_gate.pack(side=tk.LEFT, expand=True)
        k_den.pack(side=tk.LEFT, expand=True)

        sfx_hdr = tk.Frame(frame, bg=VM_BG_PANEL)
        sfx_hdr.pack(fill=tk.X, padx=self._s(4))
        tk.Label(sfx_hdr, text="Reverb", font=("Segoe UI", self._f(6)), fg="#768fa8", bg=VM_BG_PANEL).pack(side=tk.LEFT)
        tk.Label(sfx_hdr, text="SPECIAL FX", font=("Segoe UI", self._f(6), "bold"), fg="#97afc7", bg=VM_BG_PANEL).pack(side=tk.LEFT, expand=True)
        tk.Label(sfx_hdr, text="Delay", font=("Segoe UI", self._f(6)), fg="#768fa8", bg=VM_BG_PANEL).pack(side=tk.RIGHT)

        knob_28 = self._s(28)
        sfx_row = tk.Frame(frame, bg=VM_BG_PANEL)
        sfx_row.pack(fill=tk.X, padx=self._s(4), pady=(0, self._s(3)))
        k_rev = RotaryKnob(sfx_row, knob_28, 0.0, 10.0, s.reverb_send,
                           lambda v, idx=s_idx: self._set_strip_attr(idx, "reverb_send", v), scale=k)
        k_rev.pack(side=tk.LEFT, padx=(self._s(3), self._s(2)))
        btn_fx_post = PillButton(
            sfx_row, width=self._s(26), height=self._s(15), text="Post" if s.fx_post else "Pre",
            command=lambda idx=s_idx: self._toggle_fx_post(idx, "fx_post"),
            active=s.fx_post, style="cyan", font_size=self._f(6), bold=False, radius=self._s(3), bg=VM_BG_PANEL, scale=k
        )
        btn_fx_post.pack(side=tk.LEFT, expand=True)
        k_del = RotaryKnob(sfx_row, knob_28, 0.0, 10.0, s.delay_send,
                           lambda v, idx=s_idx: self._set_strip_attr(idx, "delay_send", v), scale=k)
        k_del.pack(side=tk.RIGHT, padx=(self._s(2), self._s(3)))

        efx_hdr = tk.Frame(frame, bg=VM_BG_PANEL)
        efx_hdr.pack(fill=tk.X, padx=self._s(4))
        tk.Label(efx_hdr, text="Send 1", font=("Segoe UI", self._f(6)), fg="#768fa8", bg=VM_BG_PANEL).pack(side=tk.LEFT)
        tk.Label(efx_hdr, text="External FX", font=("Segoe UI", self._f(6), "bold"), fg="#97afc7", bg=VM_BG_PANEL).pack(side=tk.LEFT, expand=True)
        tk.Label(efx_hdr, text="Send 2", font=("Segoe UI", self._f(6)), fg="#768fa8", bg=VM_BG_PANEL).pack(side=tk.RIGHT)

        efx_row = tk.Frame(frame, bg=VM_BG_PANEL)
        efx_row.pack(fill=tk.X, padx=self._s(4), pady=(0, self._s(4)))
        k_e1 = RotaryKnob(efx_row, knob_28, 0.0, 10.0, s.ext_fx1_send,
                          lambda v, idx=s_idx: self._set_strip_attr(idx, "ext_fx1_send", v), scale=k)
        k_e1.pack(side=tk.LEFT, padx=(self._s(3), self._s(2)))
        btn_efx_post = PillButton(
            efx_row, width=self._s(26), height=self._s(15), text="Post" if s.ext_fx_post else "Pre",
            command=lambda idx=s_idx: self._toggle_fx_post(idx, "ext_fx_post"),
            active=s.ext_fx_post, style="cyan", font_size=self._f(6), bold=False, radius=self._s(3), bg=VM_BG_PANEL, scale=k
        )
        btn_efx_post.pack(side=tk.LEFT, expand=True)
        k_e2 = RotaryKnob(efx_row, knob_28, 0.0, 10.0, s.ext_fx2_send,
                          lambda v, idx=s_idx: self._set_strip_attr(idx, "ext_fx2_send", v), scale=k)
        k_e2.pack(side=tk.RIGHT, padx=(self._s(2), self._s(3)))

        bot = tk.Frame(frame, bg=VM_BG_PANEL)
        bot.pack(fill=tk.BOTH, expand=True, padx=self._s(3), pady=(self._s(2), self._s(4)))

        meter = SegmentedLedMeter(bot, width=self._s(13), height=self._s(270), segments=28)
        meter.pack(side=tk.LEFT, padx=(self._s(2), self._s(2)), pady=self._s(2))

        fader_lbl = "Fader Gain" if s.name.startswith("HARDWARE INPUT") else s.name
        fader = VoicemeeterFader(
            bot, width=self._s(42), height=self._s(274), initial_db=s.gain_db, label=fader_lbl,
            on_change=lambda db, idx=s_idx: self._set_strip_attr(idx, "gain_db", db),
            on_rename=lambda idx=s_idx: self._rename_strip(idx),
            bg=VM_BG_PANEL, scale=k,
        )
        fader.pack(side=tk.LEFT, padx=1)

        rcol = tk.Frame(bot, bg=VM_BG_PANEL, width=self._s(42))
        rcol.pack(side=tk.RIGHT, fill=tk.Y, padx=1, pady=self._s(2))
        rcol.pack_propagate(False)

        route_btns = []
        pb_w = self._s(40)
        pb_h = self._s(20)
        for b_i, code in enumerate(BUS_CODES):
            pb = PillButton(
                rcol, width=pb_w, height=pb_h, text=f"▸ {code}",
                command=lambda si=s_idx, bi=b_i: self._toggle_route(si, bi),
                active=s.routing[b_i], style="mint", font_size=self._f(7), radius=self._s(5), bg=VM_BG_PANEL, scale=k
            )
            pb.pack(pady=(0 if b_i == 0 else (self._s(4) if b_i == 5 else self._s(2)), 0))
            route_btns.append(pb)

        ctl_h = self._s(21)
        btn_mono = PillButton(
            rcol, width=pb_w, height=ctl_h, text="mono",
            command=lambda idx=s_idx: self._toggle_strip_mono(idx),
            active=s.mono, style="cyan", font_size=self._f(7), radius=self._s(5), bg=VM_BG_PANEL, scale=k
        )
        btn_mono.pack(pady=(self._s(6), self._s(2)))

        btn_solo = PillButton(
            rcol, width=pb_w, height=ctl_h, text="solo",
            command=lambda idx=s_idx: self._toggle_strip_solo(idx),
            active=s.solo, style="amber", font_size=self._f(7), radius=self._s(5), bg=VM_BG_PANEL, scale=k
        )
        btn_solo.pack(pady=self._s(2))

        btn_mute = PillButton(
            rcol, width=pb_w, height=ctl_h, text="Mute",
            command=lambda idx=s_idx: self._toggle_strip_mute(idx),
            active=s.mute, style="red", font_size=self._f(7), radius=self._s(5), bg=VM_BG_PANEL, scale=k
        )
        btn_mute.pack(pady=self._s(2))

        self.strip_refs.append({
            "lbl_dot": lbl_dot, "lbl_name": lbl_name, "lbl_dev": lbl_dev,
            "btn_eq": btn_eq, "ip_pad": ip_pad,
            "k_comp": k_comp, "k_gate": k_gate, "k_den": k_den,
            "k_rev": k_rev, "k_del": k_del, "btn_fx_post": btn_fx_post,
            "k_e1": k_e1, "k_e2": k_e2, "btn_efx_post": btn_efx_post,
            "meter": meter, "fader": fader, "route_btns": route_btns,
            "btn_mono": btn_mono, "btn_solo": btn_solo, "btn_mute": btn_mute,
        })

    def _build_virtual_strip(self, parent, s_idx: int, x: int, y: int, w: int, h: int):
        k = self.ui_scale
        s = self.state_mgr.strips[s_idx]
        bg_v = VM_BG_PANEL
        frame = tk.Frame(parent, bg=bg_v, width=w, height=h)
        frame.place(x=x, y=y)
        frame.pack_propagate(False)

        hdr = tk.Frame(frame, bg=bg_v, height=self._s(17))
        hdr.pack(fill=tk.X, padx=self._s(4), pady=(self._s(2), 0))
        hdr.pack_propagate(False)
        lbl_dot = tk.Label(hdr, text="●", font=("Segoe UI", self._f(5)), fg="#5c7288", bg=bg_v)
        lbl_dot.pack(side=tk.LEFT)
        lbl_name = tk.Label(hdr, text=s.name, font=("Segoe UI", self._f(8), "bold"),
                            fg="#b8d2ea", bg=bg_v, anchor="w", cursor="hand2")
        lbl_name.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=self._s(2))
        lbl_name.bind("<Button-3>", lambda e, idx=s_idx: self._rename_strip(idx))

        default_port_hint = VIRTUAL_STRIP_PORT_NAMES.get(s_idx, "OpenMixer Input")
        lbl_dev = tk.Label(frame, text=default_port_hint, font=("Segoe UI", self._f(6)),
                           fg="#7d95ad", bg=bg_v, anchor="w", cursor="hand2")
        lbl_dev.pack(fill=tk.X, padx=self._s(2), pady=(0, self._s(2)))
        lbl_dev.bind("<Button-1>", lambda e, idx=s_idx, wd=lbl_dev: self._popup_input_menu(idx, wd))

        tk.Label(frame, text="EQUALIZER", font=("Segoe UI", self._f(6), "bold"),
                 fg="#8ca6bf", bg=bg_v).pack(pady=(1, 0))

        eq_box = tk.Frame(frame, bg=bg_v, width=w - self._s(4), height=self._s(96))
        eq_box.pack()
        eq_box.pack_propagate(False)

        knob_29 = self._s(29)
        k_hi = RotaryKnob(eq_box, knob_29, -12.0, 12.0, s.eq_high_db,
                          lambda v, idx=s_idx: self._on_virt_eq(idx, "eq_high_db", v),
                          bipolar=True, bg=bg_v, show_value=False, scale=k)
        k_hi.place(x=self._s(8), y=1)
        tk.Label(eq_box, text="Treble", font=("Segoe UI", self._f(6)), fg=VM_TEXT_DIM, bg=bg_v).place(x=self._s(44), y=0)
        def _eq_col(val: float) -> str:
            return VM_CORAL if val > 0.1 else (VM_CYAN if val < -0.1 else "#a4bad0")

        lbl_hi_val = tk.Label(eq_box, text=f"{s.eq_high_db:.1f}", font=("Segoe UI", self._f(7), "bold"),
                              fg=_eq_col(s.eq_high_db), bg=bg_v)
        lbl_hi_val.place(x=self._s(44), y=self._s(11))

        lbl_mid_val = tk.Label(eq_box, text=f"{s.eq_mid_db:.1f}", font=("Segoe UI", self._f(7), "bold"),
                               fg=_eq_col(s.eq_mid_db), bg=bg_v)
        lbl_mid_val.place(x=self._s(12), y=self._s(39))
        k_mid = RotaryKnob(eq_box, knob_29, -12.0, 12.0, s.eq_mid_db,
                           lambda v, idx=s_idx: self._on_virt_eq(idx, "eq_mid_db", v),
                           bipolar=True, bg=bg_v, show_value=False, scale=k)
        k_mid.place(x=self._s(46), y=self._s(32))

        k_lo = RotaryKnob(eq_box, knob_29, -12.0, 12.0, s.eq_low_db,
                          lambda v, idx=s_idx: self._on_virt_eq(idx, "eq_low_db", v),
                          bipolar=True, bg=bg_v, show_value=False, scale=k)
        k_lo.place(x=self._s(8), y=self._s(64))
        lbl_lo_val = tk.Label(eq_box, text=f"{s.eq_low_db:.1f}", font=("Segoe UI", self._f(7), "bold"),
                              fg=_eq_col(s.eq_low_db), bg=bg_v)
        lbl_lo_val.place(x=self._s(44), y=self._s(64))
        tk.Label(eq_box, text="Bass", font=("Segoe UI", self._f(6)), fg=VM_TEXT_DIM, bg=bg_v).place(x=self._s(44), y=self._s(78))

        pan_row = tk.Frame(frame, bg=bg_v, height=self._s(54))
        pan_row.pack(fill=tk.X, padx=self._s(4), pady=(self._s(2), self._s(2)))
        pan_row.pack_propagate(False)

        pan_pad = SurroundPanPad(
            pan_row, width=self._s(68), height=self._s(52), px=s.pan_x, py=s.pan_y,
            on_change=lambda px, py, idx=s_idx: self._on_virt_pan(idx, px, py), scale=k
        )
        pan_pad.pack(side=tk.LEFT, padx=(self._s(2), self._s(3)))

        w_slider = MiniWidthSlider(
            pan_row, width=self._s(12), height=self._s(52), initial=s.fx_width,
            on_change=lambda v, idx=s_idx: self._set_strip_attr(idx, "fx_width", v), scale=k
        )
        w_slider.pack(side=tk.RIGHT, padx=(0, 1))

        apps_box = tk.Frame(frame, bg=bg_v, height=self._s(106))
        apps_box.pack(fill=tk.X, padx=self._s(3), pady=(self._s(2), self._s(2)))
        apps_box.pack_propagate(False)
        self.virt_app_containers[s_idx] = apps_box
        tk.Label(apps_box, text="No active apps", font=("Segoe UI", self._f(6)),
                 fg="#586f85", bg=bg_v).pack(expand=True)

        bot = tk.Frame(frame, bg=bg_v)
        bot.pack(fill=tk.BOTH, expand=True, padx=self._s(2), pady=(self._s(2), self._s(4)))

        meter = SegmentedLedMeter(bot, width=self._s(10), height=self._s(264), segments=26)
        meter.pack(side=tk.LEFT, padx=(self._s(2), 1), pady=self._s(2))

        fader = VoicemeeterFader(
            bot, width=self._s(38), height=self._s(268), initial_db=s.gain_db, label=s.name,
            on_change=lambda db, idx=s_idx: self._set_strip_attr(idx, "gain_db", db),
            on_rename=lambda idx=s_idx: self._rename_strip(idx),
            bg=bg_v, scale=k,
        )
        fader.pack(side=tk.LEFT, padx=1)

        rcol = tk.Frame(bot, bg=bg_v, width=self._s(38))
        rcol.pack(side=tk.RIGHT, fill=tk.Y, pady=self._s(2))
        rcol.pack_propagate(False)

        vpb_w = self._s(36)
        vpb_h = self._s(19)
        route_btns = []
        for b_i, code in enumerate(BUS_CODES):
            pb = PillButton(
                rcol, width=vpb_w, height=vpb_h, text=f"▸{code}",
                command=lambda si=s_idx, bi=b_i: self._toggle_route(si, bi),
                active=s.routing[b_i], style="mint", font_size=self._f(6), radius=self._s(5), bg=bg_v, scale=k
            )
            pb.pack(pady=(0 if b_i == 0 else (self._s(4) if b_i == 5 else self._s(2)), 0))
            route_btns.append(pb)

        mc_text = "K" if s.karaoke else "M.C"
        vctl_h = self._s(20)
        btn_mono = PillButton(
            rcol, width=vpb_w, height=vctl_h, text=mc_text,
            command=lambda idx=s_idx: self._toggle_strip_mono(idx),
            active=s.mono, style="cyan", font_size=self._f(6), radius=self._s(5), bg=bg_v, scale=k
        )
        btn_mono.pack(pady=(self._s(5), self._s(2)))

        btn_solo = PillButton(
            rcol, width=vpb_w, height=vctl_h, text="solo",
            command=lambda idx=s_idx: self._toggle_strip_solo(idx),
            active=s.solo, style="amber", font_size=self._f(6), radius=self._s(5), bg=bg_v, scale=k
        )
        btn_solo.pack(pady=self._s(2))

        btn_mute = PillButton(
            rcol, width=vpb_w, height=vctl_h, text="Mute",
            command=lambda idx=s_idx: self._toggle_strip_mute(idx),
            active=s.mute, style="red", font_size=self._f(6), radius=self._s(5), bg=bg_v, scale=k
        )
        btn_mute.pack(pady=self._s(2))

        self.strip_refs.append({
            "lbl_dot": lbl_dot, "lbl_name": lbl_name, "lbl_dev": lbl_dev,
            "k_hi": k_hi, "k_mid": k_mid, "k_lo": k_lo,
            "lbl_hi_val": lbl_hi_val, "lbl_mid_val": lbl_mid_val, "lbl_lo_val": lbl_lo_val,
            "pan_pad": pan_pad, "w_slider": w_slider,
            "meter": meter, "fader": fader, "route_btns": route_btns,
            "btn_mono": btn_mono, "btn_solo": btn_solo, "btn_mute": btn_mute,
        })

    # =====================================================================
    # UPPER RIGHT: LIVE MEDIA + CASSETTE DECK + SPECIAL FX + EXT FX RETURN
    # =====================================================================
    def _is_media_mode_active(self) -> bool:
        tape = self.engine.tape
        if tape.recording or tape.playing or self._force_tape_mode:
            return False
        return self.media.get_info().active

    def _on_deck_prev(self):
        if self._is_media_mode_active():
            self.media.send_command("prev")
        else:
            self.engine.tape.seek_delta(-5.0)

    def _on_deck_next(self):
        if self._is_media_mode_active():
            self.media.send_command("next")
        else:
            self.engine.tape.seek_delta(+5.0)

    def _on_deck_play_pause(self):
        if self._is_media_mode_active():
            self.media.send_command("play_pause")
        else:
            self.engine.tape.play_toggle()

    def _on_deck_stop(self):
        if self._is_media_mode_active():
            self.media.send_command("stop")
        else:
            self.engine.tape.stop()

    def _on_deck_toggle_mode(self):
        self._force_tape_mode = not self._force_tape_mode

    def _build_upper_right_panel(self, parent, x: int, y: int, w: int, h: int):
        k = self.ui_scale
        panel = tk.Frame(parent, bg=VM_BG_PANEL, width=w, height=h)
        panel.place(x=x, y=y)
        panel.pack_propagate(False)

        self.cassette = CassetteDeckWidget(
            panel, width=self._s(218), height=self._s(156),
            on_select_file=self._on_tape_select_file,
            on_rewind=self._on_deck_prev,
            on_ff=self._on_deck_next,
            on_play=self._on_deck_play_pause,
            on_stop=self._on_deck_stop,
            on_record=self._on_tape_record,
            on_cycle_rec_bus=self._on_cycle_rec_bus,
            on_toggle_mode=self._on_deck_toggle_mode,
            scale=k,
        )
        self.cassette.place(x=self._s(6), y=self._s(6))

        t_col = tk.Frame(panel, bg=VM_BG_PANEL, width=self._s(36), height=self._s(158))
        t_col.place(x=self._s(228), y=self._s(5))
        t_col.pack_propagate(False)
        for b_i, code in enumerate(BUS_CODES):
            pb = PillButton(
                t_col, width=self._s(34), height=self._s(17), text=f"▸{code}",
                command=lambda bi=b_i: self._toggle_tape_route(bi),
                active=self.state_mgr.fx.recorder_routing[b_i],
                style="mint", font_size=self._f(6), radius=self._s(4), bg=VM_BG_PANEL, scale=k
            )
            pb.pack(pady=(0 if b_i == 0 else (self._s(5) if b_i == 5 else max(1, self._s(1))), 0))
            self.tape_route_btns.append(pb)

        fx_x = self._s(268)
        fx_w = max(self._s(154), w - fx_x - self._s(4))
        fx_box = tk.Frame(panel, bg=VM_BG_PANEL, width=fx_w, height=h - self._s(4))
        fx_box.place(x=fx_x, y=self._s(2))
        fx_box.pack_propagate(False)

        tk.Label(fx_box, text="─── SPECIAL FX ───", font=("Segoe UI", self._f(6), "bold"),
                 fg="#9cb4cc", bg=VM_BG_PANEL, pady=0).pack(fill=tk.X)

        sfx_row = tk.Frame(fx_box, bg=VM_BG_PANEL, height=self._s(38))
        sfx_row.pack(fill=tk.X, pady=(self._s(2), self._s(3)))
        sfx_row.pack_propagate(False)

        fx = self.state_mgr.fx
        sfx_bw = max(self._s(68), (fx_w - self._s(12)) // 2)
        sfx_bh = self._s(36)
        self.btn_reverb = PillButton(
            sfx_row, width=sfx_bw, height=sfx_bh,
            text="Reverb\nON" if fx.reverb_on else "Reverb\nOFF",
            command=self._toggle_reverb, on_right_click=self._open_special_fx_dialog,
            active=fx.reverb_on, style="mint", font_size=self._f(7), radius=self._s(5),
            bg=VM_BG_PANEL, idle_fg=VM_TEXT_SOFT, scale=k
        )
        self.btn_reverb.pack(side=tk.LEFT, padx=(self._s(2), self._s(3)))

        self.btn_delay = PillButton(
            sfx_row, width=sfx_bw, height=sfx_bh,
            text="Delay\nON" if fx.delay_on else "Delay\nOFF",
            command=self._toggle_delay, on_right_click=self._open_special_fx_dialog,
            active=fx.delay_on, style="mint", font_size=self._f(7), radius=self._s(5),
            bg=VM_BG_PANEL, idle_fg=VM_TEXT_SOFT, scale=k
        )
        self.btn_delay.pack(side=tk.RIGHT, padx=(self._s(3), self._s(2)))

        tk.Label(fx_box, text="── External FX Return ──", font=("Segoe UI", self._f(6), "bold"),
                 fg="#9cb4cc", bg=VM_BG_PANEL, pady=0).pack(fill=tk.X, pady=(1, 1))

        knob_16 = self._s(16)
        for ret_idx, label, attr in [(1, "Return 1", "ext_ret1"), (2, "Return 2", "ext_ret2")]:
            tk.Label(fx_box, text=label, font=("Segoe UI", self._f(6)), fg=VM_TEXT_DIM,
                     bg=VM_BG_PANEL, anchor="w", pady=0).pack(fill=tk.X, padx=self._s(2))
            row = tk.Frame(fx_box, bg=VM_BG_PANEL)
            row.pack(fill=tk.X, padx=1)
            for b_i in range(TOTAL_BUSES):
                mk = RotaryKnob(
                    row, size=knob_16, min_val=0.0, max_val=10.0,
                    initial=getattr(self.state_mgr.buses[b_i], attr),
                    on_change=lambda v, bi=b_i, a=attr: self._set_bus_attr(bi, a, v),
                    show_value=False, bg=VM_BG_PANEL, scale=k
                )
                mk.pack(side=tk.LEFT, expand=True)
                self.ext_ret_knobs[(ret_idx, b_i)] = mk

        lrow = tk.Frame(fx_box, bg=VM_BG_PANEL)
        lrow.pack(fill=tk.X, padx=1, pady=(1, 0))
        for code in BUS_CODES:
            tk.Label(lrow, text=code, font=("Segoe UI", self._f(6), "bold"),
                     fg=VM_TEXT_DIM, bg=VM_BG_PANEL, pady=0).pack(side=tk.LEFT, expand=True)

    # =====================================================================
    # LOWER RIGHT: MASTER SECTION (A1-A5 PHYSICAL + B1-B3 OWN VIRTUAL PORTS)
    # =====================================================================
    def _build_master_section(self, parent, x: int, y: int, w: int, h: int):
        k = self.ui_scale
        panel = tk.Frame(parent, bg=VM_BG_PANEL, width=w, height=h)
        panel.place(x=x, y=y)
        panel.pack_propagate(False)

        tk.Label(panel, text="─────────────── MASTER SECTION ───────────────",
                 font=("Segoe UI", self._f(7), "bold"), fg="#9cb4cc", bg=VM_BG_PANEL).pack(fill=tk.X, pady=(self._s(3), self._s(2)))

        cols = tk.Frame(panel, bg=VM_BG_PANEL, width=w - self._s(4), height=h - self._s(36))
        cols.pack(fill=tk.BOTH, expand=True, padx=self._s(2))

        col_w = max(self._s(50), (w - self._s(18)) // TOTAL_BUSES)
        col_h = self._s(384)
        mb_w = max(self._s(44), col_w - self._s(6))
        knob_22 = self._s(22)

        for b_idx in range(TOTAL_BUSES):
            b = self.state_mgr.buses[b_idx]
            if b_idx == 5:
                tk.Frame(cols, bg=VM_HAIRLINE, width=max(2, self._s(2))).pack(side=tk.LEFT, fill=tk.Y, padx=1)

            col = tk.Frame(cols, bg=VM_BG_PANEL, width=col_w, height=col_h)
            col.pack(side=tk.LEFT, fill=tk.Y, padx=(1, 0))
            col.pack_propagate(False)

            btn_sel = PillButton(
                col, width=mb_w, height=self._s(18), text="SEL",
                command=lambda idx=b_idx: self._toggle_bus_sel(idx),
                active=b.selected, style="cyan", font_size=self._f(6), radius=self._s(4), bg=VM_BG_PANEL, scale=k
            )
            btn_sel.pack(pady=(self._s(2), self._s(2)))

            btn_mode = PillButton(
                col, width=mb_w, height=self._s(28), text=CHANNEL_MODES[b.channel_mode_idx],
                command=lambda idx=b_idx: self._cycle_bus_mode(idx),
                active=(b.channel_mode_idx != 0), style="cyan",
                font_size=self._f(6), bold=False, radius=self._s(4), bg=VM_BG_PANEL, idle_fg="#92abc4", scale=k
            )
            btn_mode.pack(pady=(0, self._s(2)))

            tk.Label(col, text="FX RET.", font=("Segoe UI", self._f(5), "bold"),
                     fg="#748ca3", bg=VM_BG_PANEL).pack()

            r_row = tk.Frame(col, bg=VM_BG_PANEL)
            r_row.pack(fill=tk.X, padx=self._s(2))
            k_rr = RotaryKnob(r_row, knob_22, 0.0, 10.0, b.reverb_ret,
                              lambda v, idx=b_idx: self._set_bus_attr(idx, "reverb_ret", v),
                              show_value=True, bg=VM_BG_PANEL, scale=k)
            k_rr.pack(side=tk.LEFT, padx=(self._s(5), self._s(2)))
            tk.Label(r_row, text="R", font=("Segoe UI", self._f(6)), fg=VM_TEXT_DIM, bg=VM_BG_PANEL).pack(side=tk.LEFT)

            d_row = tk.Frame(col, bg=VM_BG_PANEL)
            d_row.pack(fill=tk.X, padx=self._s(2), pady=(1, self._s(3)))
            k_dr = RotaryKnob(d_row, knob_22, 0.0, 10.0, b.delay_ret,
                              lambda v, idx=b_idx: self._set_bus_attr(idx, "delay_ret", v),
                              show_value=True, bg=VM_BG_PANEL, scale=k)
            k_dr.pack(side=tk.LEFT, padx=(self._s(5), self._s(2)))
            tk.Label(d_row, text="D", font=("Segoe UI", self._f(6)), fg=VM_TEXT_DIM, bg=VM_BG_PANEL).pack(side=tk.LEFT)

            btn_mono = PillButton(
                col, width=mb_w, height=self._s(18), text="mono",
                command=lambda idx=b_idx: self._toggle_bus_mono(idx),
                active=b.mono, style="cyan", font_size=self._f(6), radius=self._s(4), bg=VM_BG_PANEL, scale=k
            )
            btn_mono.pack(pady=1)

            btn_eq = PillButton(
                col, width=mb_w, height=self._s(18), text="EQ",
                command=lambda idx=b_idx: self._toggle_bus_eq(idx),
                on_right_click=lambda idx=b_idx: self._open_eq6_dialog(True, idx),
                active=b.eq_enabled, style="cyan", font_size=self._f(6), radius=self._s(4), bg=VM_BG_PANEL, scale=k
            )
            btn_eq.pack(pady=1)

            btn_mute = PillButton(
                col, width=mb_w, height=self._s(18), text="Mute",
                command=lambda idx=b_idx: self._toggle_bus_mute(idx),
                active=b.mute, style="red", font_size=self._f(6), radius=self._s(4), bg=VM_BG_PANEL, scale=k
            )
            btn_mute.pack(pady=(1, self._s(2)))

            code_bar = tk.Frame(col, bg=VM_BG_PANEL, height=self._s(14))
            code_bar.pack(fill=tk.X, padx=self._s(2))
            code_bar.pack_propagate(False)
            lbl_dot = tk.Label(code_bar, text="●", font=("Segoe UI", self._f(5)), fg="#5c7288", bg=VM_BG_PANEL)
            lbl_dot.pack(side=tk.LEFT)
            lbl_code = tk.Label(code_bar, text=b.code, font=("Segoe UI", self._f(7), "bold"),
                                fg="#b2cae0", bg=VM_BG_PANEL, cursor="hand2")
            lbl_code.pack(side=tk.LEFT, padx=(1, 0))
            lbl_code.bind("<Button-1>", lambda e, idx=b_idx, w=lbl_code: self._popup_output_menu(idx, w))

            lbl_pk = tk.Label(code_bar, text="-∞", font=("Segoe UI", self._f(6)),
                              fg="#6f879e", bg=VM_BG_PANEL)
            lbl_pk.pack(side=tk.RIGHT, padx=(0, 1))

            mf = tk.Frame(col, bg=VM_BG_PANEL)
            mf.pack(fill=tk.BOTH, expand=True, padx=1, pady=(1, self._s(2)))

            meter = SegmentedLedMeter(mf, width=self._s(8), height=self._s(184), segments=22)
            meter.pack(side=tk.LEFT, padx=(1, 0), pady=self._s(2))

            fader = VoicemeeterFader(
                mf, width=max(self._s(37), col_w - self._s(13)), height=self._s(188), initial_db=b.gain_db, label=b.label,
                on_change=lambda db, idx=b_idx: self._set_bus_attr(idx, "gain_db", db),
                on_rename=lambda idx=b_idx: self._rename_bus(idx),
                bg=VM_BG_PANEL, scale=k,
            )
            fader.pack(side=tk.LEFT)

            self.bus_refs.append({
                "btn_sel": btn_sel, "btn_mode": btn_mode,
                "k_rr": k_rr, "k_dr": k_dr,
                "btn_mono": btn_mono, "btn_eq": btn_eq, "btn_mute": btn_mute,
                "lbl_dot": lbl_dot, "lbl_code": lbl_code, "lbl_pk": lbl_pk,
                "meter": meter, "fader": fader,
            })

        foot = tk.Frame(panel, bg=VM_BG_PANEL, height=self._s(15))
        foot.pack(fill=tk.X, side=tk.BOTTOM)
        foot.pack_propagate(False)
        tk.Label(foot, text="──────────── PHYSICAL ────────────", font=("Segoe UI", self._f(6), "bold"),
                 fg="#7c96b0", bg=VM_BG_PANEL).place(x=self._s(12), y=0)
        tk.Label(foot, text="──── VIRTUAL ────", font=("Segoe UI", self._f(6), "bold"),
                 fg="#7c96b0", bg=VM_BG_PANEL).place(x=5 * col_w + self._s(14), y=0)

    def _build_status_bar(self):
        bar_y = self._s(647)
        tk.Frame(self.shell, bg=VM_HAIRLINE, width=self.win_w - 2, height=1).place(x=0, y=bar_y)
        bar = tk.Frame(self.shell, bg="#1d2732", width=self.win_w - 2, height=max(self._s(18), (self.win_h - 2) - (bar_y + 1)))
        bar.place(x=0, y=bar_y + 1)
        bar.pack_propagate(False)

        self.lbl_status_l = tk.Label(
            bar, text=f"  ● OpenMixer {APP_VERSION_TAG} Active  |  48000 Hz · 10 ms",
            font=("Segoe UI", self._f(7)), fg=VM_MINT, bg="#1d2732"
        )
        self.lbl_status_l.pack(side=tk.LEFT)

        self.lbl_status_r = tk.Label(
            bar, text="Spotify / YouTube / Opera Live Media Deck  ·  6 OpenMixer Virtual Ports  ",
            font=("Segoe UI", self._f(7)), fg=VM_TEXT_DIM, bg="#1d2732"
        )
        self.lbl_status_r.pack(side=tk.RIGHT)
        self.lbl_status_r.bind("<Button-1>", self._on_status_click)

    # =====================================================================
    # LIVE WINDOWS PER-APP MIXER
    # =====================================================================
    def _poll_windows_apps_loop(self):
        while self.running:
            if getattr(self.state_mgr, "enable_app_sessions", True) and not self._is_window_minimized():
                ep_map = {}
                dev_names = {}
                for s_idx in (5, 6, 7):
                    s = self.state_mgr.strips[s_idx]
                    dn = self.engine.get_device_display_name(s.device_id, s.device_name)
                    ep_map[s_idx] = dn
                    dev_names[s_idx] = dn
                batched = self.app_sessions.get_apps_for_endpoints(ep_map, max_items=4)
                for s_idx in (5, 6, 7):
                    if not self.running:
                        break
                    apps = batched.get(s_idx, [])
                    sig = [(a["proc_name"], round(a["volume"], 2), a["mute"]) for a in apps]
                    if sig != self._last_app_snapshots.get(s_idx):
                        self._last_app_snapshots[s_idx] = sig
                        with self._app_lock:
                            self._pending_app_updates[s_idx] = (apps, dev_names[s_idx])
            for _ in range(12):  # 3.0s interruptible sleep
                if not self.running:
                    return
                time.sleep(0.25)

    def _is_window_minimized(self) -> bool:
        try:
            st = self.root.state()
            return st in ("iconic", "withdrawn")
        except Exception:
            return False

    def _render_virt_apps(self, strip_idx: int, apps: list, dev_name: str):
        box = self.virt_app_containers.get(strip_idx)
        if not box or not box.winfo_exists():
            return
        for child in box.winfo_children():
            child.destroy()
        if not apps:
            tk.Label(box, text="No active apps", font=("Segoe UI", self._f(6)),
                     fg="#586f85", bg=VM_BG_PANEL).pack(expand=True)
            return
        for app in apps:
            pname = app["proc_name"]
            row = MiniAppRow(
                box, width=self._s(88), height=self._s(25),
                app_name=app["name"], proc_name=pname,
                volume=app["volume"], muted=app["mute"],
                on_volume=lambda v, dn=dev_name, pn=pname: threading.Thread(
                    target=self.app_sessions.set_app_volume, args=(dn, pn, v), daemon=True
                ).start(),
                on_mute=lambda m, dn=dev_name, pn=pname: threading.Thread(
                    target=self.app_sessions.set_app_mute, args=(dn, pn, m), daemon=True
                ).start(),
                scale=self.ui_scale,
            )
            row.pack(pady=0)

    # =====================================================================
    # NON-SCROLLING POPUP MENUS (OpenMixer Own Ports Prioritized at Top!)
    # =====================================================================
    def _popup_input_menu(self, strip_idx: int, widget: tk.Widget):
        cats = self.engine.get_categorized_inputs()
        menu = tk.Menu(self.root, tearoff=0, bg="#1f2b37", fg=VM_TEXT_LIGHT,
                       activebackground="#2f5678", activeforeground="#ffffff", font=("Segoe UI", 8))
        cur_id = self.state_mgr.strips[strip_idx].device_id
        menu.add_command(label="✕  Disconnect", command=lambda: self._assign_strip(strip_idx, None))
        menu.add_separator()

        om_in = self.engine.get_openmixer_virtual_inputs()
        phys_mics = [d for d in cats["mics"] if "openmixer" not in d["name"].lower() and "voicemeeter" not in d["name"].lower()]
        legacy_vm = [d for d in cats["mics"] if "voicemeeter" in d["name"].lower()]
        lb_list = [d for d in cats["loopbacks"] if "openmixer" not in d["name"].lower()]

        if om_in:
            menu.add_command(label="— OpenMixer Virtual Inputs (Playback-Only) —", state=tk.DISABLED)
            for d in om_in:
                idx = int(d["index"])
                mark = "✓ " if idx == cur_id else "   "
                menu.add_command(label=f"{mark}{short_name(d['name'], 28)}", command=lambda di=idx: self._assign_strip(strip_idx, di))
            menu.add_separator()

        menu.add_command(label="— Physical Microphones (WASAPI) —", state=tk.DISABLED)
        for d in phys_mics:
            idx = int(d["index"])
            mark = "✓ " if idx == cur_id else "   "
            sr = int(d["defaultSampleRate"]) // 1000
            menu.add_command(label=f"{mark}{d['name']}  ({sr}kHz)", command=lambda di=idx: self._assign_strip(strip_idx, di))

        if lb_list:
            menu.add_separator()
            sub_lb = tk.Menu(menu, tearoff=0, bg="#1f2b37", fg="#cbd5e1",
                             activebackground="#2f5678", activeforeground="#ffffff", font=("Segoe UI", 8))
            for d in lb_list:
                idx = int(d["index"])
                mark = "✓ " if idx == cur_id else "   "
                sub_lb.add_command(label=f"{mark}{d['name']}", command=lambda di=idx: self._assign_strip(strip_idx, di))
            menu.add_cascade(label="WASAPI Loopback Capture", menu=sub_lb)

        if legacy_vm or cats["others"]:
            sub = tk.Menu(menu, tearoff=0, bg="#1f2b37", fg="#cbd5e1",
                          activebackground="#2f5678", activeforeground="#ffffff", font=("Segoe UI", 8))
            for d in legacy_vm + cats["others"]:
                idx = int(d["index"])
                mark = "✓ " if idx == cur_id else "   "
                sub.add_command(label=f"{mark}[{d['hostApiName']}] {d['name']}",
                                command=lambda di=idx: self._assign_strip(strip_idx, di))
            menu.add_cascade(label="Other / Legacy Drivers", menu=sub)

        menu.tk_popup(widget.winfo_rootx(), widget.winfo_rooty() + widget.winfo_height())

    def _popup_output_menu(self, bus_idx: int, widget: tk.Widget):
        cats = self.engine.get_categorized_outputs()
        menu = tk.Menu(self.root, tearoff=0, bg="#1f2b37", fg=VM_TEXT_LIGHT,
                       activebackground="#2f5678", activeforeground="#ffffff", font=("Segoe UI", 8))
        cur_id = self.state_mgr.buses[bus_idx].device_id
        menu.add_command(label="✕  Disconnect", command=lambda: self._assign_bus(bus_idx, None))
        menu.add_separator()

        om_outs = self.engine.get_openmixer_virtual_outputs()
        phys_outs = [d for d in cats["wasapi"] if "openmixer" not in d["name"].lower() and "voicemeeter" not in d["name"].lower()]
        legacy_vm = [d for d in cats["wasapi"] if "voicemeeter" in d["name"].lower()]

        if bus_idx >= 5:
            if om_outs:
                menu.add_command(label="— OpenMixer Virtual Buses (Mic-Only B1–B3) —", state=tk.DISABLED)
                for d in om_outs:
                    idx = int(d["index"])
                    mark = "✓ " if idx == cur_id else "   "
                    menu.add_command(label=f"{mark}{short_name(d['name'], 28)}", command=lambda di=idx: self._assign_bus(bus_idx, di))
                menu.add_separator()

        menu.add_command(label="— Physical Speakers / Headphones (WASAPI) —", state=tk.DISABLED)
        for d in phys_outs:
            idx = int(d["index"])
            mark = "✓ " if idx == cur_id else "   "
            sr = int(d["defaultSampleRate"]) // 1000
            menu.add_command(label=f"{mark}{d['name']}  ({sr}kHz)", command=lambda di=idx: self._assign_bus(bus_idx, di))

        if bus_idx < 5 and om_outs:
            menu.add_separator()
            sub_om = tk.Menu(menu, tearoff=0, bg="#1f2b37", fg="#cbd5e1",
                             activebackground="#2f5678", activeforeground="#ffffff", font=("Segoe UI", 8))
            for d in om_outs:
                idx = int(d["index"])
                mark = "✓ " if idx == cur_id else "   "
                sub_om.add_command(label=f"{mark}{short_name(d['name'], 28)}", command=lambda di=idx: self._assign_bus(bus_idx, di))
            menu.add_cascade(label="OpenMixer Virtual Buses", menu=sub_om)

        if legacy_vm or cats["others"]:
            menu.add_separator()
            sub = tk.Menu(menu, tearoff=0, bg="#1f2b37", fg="#cbd5e1",
                          activebackground="#2f5678", activeforeground="#ffffff", font=("Segoe UI", 8))
            for d in legacy_vm + cats["others"]:
                idx = int(d["index"])
                mark = "✓ " if idx == cur_id else "   "
                sub.add_command(label=f"{mark}[{d['hostApiName']}] {d['name']}",
                                command=lambda di=idx: self._assign_bus(bus_idx, di))
            menu.add_cascade(label="Other / Legacy Drivers", menu=sub)

        menu.tk_popup(widget.winfo_rootx(), widget.winfo_rooty() + widget.winfo_height())

    def _popup_main_menu(self):
        menu_font = ("Segoe UI", max(8, self._f(8)))
        menu = tk.Menu(self.root, tearoff=0, bg="#1f2b37", fg=VM_TEXT_LIGHT,
                       activebackground="#2f5678", activeforeground="#ffffff", font=menu_font)
        menu.add_command(label="Restart Audio Engine & Scan Ports", command=self._restart_engine)
        menu.add_separator()

        res_menu = tk.Menu(menu, tearoff=0, bg="#1f2b37", fg=VM_TEXT_LIGHT,
                           activebackground="#2f5678", activeforeground="#ffffff", font=menu_font)
        for label, sc_val in UI_SCALE_PRESETS:
            mark = "✓ " if abs(self.ui_scale - sc_val) < 0.03 else "   "
            res_menu.add_command(label=f"{mark}{label}", command=lambda v=sc_val: self._set_ui_scale(v))
        res_menu.add_separator()
        res_menu.add_command(label="   Auto-Fit to Screen", command=self._auto_fit_ui_scale)
        menu.add_cascade(label=f"Window Size / Resolution  ({int(round(self.ui_scale * 100))}%)", menu=res_menu)

        sm_mark = "✓ " if getattr(self.state_mgr, "show_sys_monitor", True) else "   "
        menu.add_command(
            label=f"{sm_mark}Show System Monitor  (CPU · RAM · DISK · GPU · NET)",
            command=self._toggle_sys_monitor,
        )
        md_mark = "✓ " if getattr(self.state_mgr, "enable_media_deck", True) else "   "
        menu.add_command(
            label=f"{md_mark}Live Media Deck  (Spotify / YouTube / SMTC)",
            command=self._toggle_media_deck,
        )
        ap_mark = "✓ " if getattr(self.state_mgr, "enable_app_sessions", True) else "   "
        menu.add_command(
            label=f"{ap_mark}Per-App Volume Sliders",
            command=self._toggle_app_sessions,
        )

        menu.add_separator()
        menu.add_command(label="Special FX Settings (Reverb / Delay)…", command=self._open_special_fx_dialog)
        menu.add_command(label="VBAN Network Stream Settings…", command=self._open_vban_dialog)
        menu.add_separator()
        menu.add_command(label="Save Configuration Now", command=self.state_mgr.save_to_disk)
        menu.add_command(label="Reset All Faders & Effects", command=self._on_reset)
        menu.add_separator()
        menu.add_command(label=f"About {APP_NAME} {APP_VERSION_TAG}", command=self._show_help)
        menu.add_command(label="Exit OpenMixer", command=self.on_close)
        menu.tk_popup(self.btn_menu.winfo_rootx(), self.btn_menu.winfo_rooty() + self.btn_menu.winfo_height())

    # =====================================================================
    # STATE & DSP CALLBACK HANDLERS
    # =====================================================================
    def _assign_strip(self, strip_idx: int, dev_id: Optional[int]):
        self.engine.update_strip_device(strip_idx, dev_id)
        if strip_idx >= 5:
            self._last_app_snapshots[strip_idx] = None
        self._refresh_all_labels()

    def _assign_bus(self, bus_idx: int, dev_id: Optional[int]):
        self.engine.update_bus_device(bus_idx, dev_id)
        self._refresh_all_labels()

    def _set_strip_attr(self, strip_idx: int, attr: str, val):
        setattr(self.state_mgr.strips[strip_idx], attr, val)
        self.state_mgr.save_to_disk()

    def _set_bus_attr(self, bus_idx: int, attr: str, val):
        setattr(self.state_mgr.buses[bus_idx], attr, val)
        self.state_mgr.save_to_disk()

    def _on_intellipan(self, strip_idx: int, px: float, py: float, mode: str):
        s = self.state_mgr.strips[strip_idx]
        s.intellipan_x, s.intellipan_y, s.intellipan_mode = px, py, mode
        self.state_mgr.save_to_disk()

    def _on_virt_eq(self, strip_idx: int, attr: str, val: float):
        setattr(self.state_mgr.strips[strip_idx], attr, val)
        lbl_map = {"eq_high_db": "lbl_hi_val", "eq_mid_db": "lbl_mid_val", "eq_low_db": "lbl_lo_val"}
        self.strip_refs[strip_idx][lbl_map[attr]].config(
            text=f"{val:.1f}",
            fg=VM_CORAL if val > 0.1 else (VM_CYAN if val < -0.1 else "#a4bad0")
        )
        self.state_mgr.save_to_disk()

    def _on_virt_pan(self, strip_idx: int, px: float, py: float):
        s = self.state_mgr.strips[strip_idx]
        s.pan_x, s.pan_y = px, py
        self.state_mgr.save_to_disk()

    def _toggle_strip_eq(self, strip_idx: int):
        s = self.state_mgr.strips[strip_idx]
        s.eq_enabled = not s.eq_enabled
        self.strip_refs[strip_idx]["btn_eq"].set_state(active=s.eq_enabled)
        self.state_mgr.save_to_disk()

    def _toggle_fx_post(self, strip_idx: int, attr: str):
        s = self.state_mgr.strips[strip_idx]
        nv = not getattr(s, attr)
        setattr(s, attr, nv)
        key = "btn_fx_post" if attr == "fx_post" else "btn_efx_post"
        self.strip_refs[strip_idx][key].set_state(active=nv, text="Post" if nv else "Pre")
        self.state_mgr.save_to_disk()

    def _toggle_route(self, strip_idx: int, bus_idx: int):
        s = self.state_mgr.strips[strip_idx]
        s.routing[bus_idx] = not s.routing[bus_idx]
        self.strip_refs[strip_idx]["route_btns"][bus_idx].set_state(active=s.routing[bus_idx])
        self.state_mgr.save_to_disk()

    def _toggle_strip_mono(self, strip_idx: int):
        s = self.state_mgr.strips[strip_idx]
        s.mono = not s.mono
        self.strip_refs[strip_idx]["btn_mono"].set_state(active=s.mono)
        self.state_mgr.save_to_disk()

    def _toggle_strip_solo(self, strip_idx: int):
        s = self.state_mgr.strips[strip_idx]
        s.solo = not s.solo
        self.strip_refs[strip_idx]["btn_solo"].set_state(active=s.solo)
        self.state_mgr.save_to_disk()

    def _toggle_strip_mute(self, strip_idx: int):
        s = self.state_mgr.strips[strip_idx]
        s.mute = not s.mute
        self.strip_refs[strip_idx]["btn_mute"].set_state(active=s.mute)
        self.state_mgr.save_to_disk()

    def _toggle_bus_sel(self, bus_idx: int):
        for i, b in enumerate(self.state_mgr.buses):
            b.selected = (i == bus_idx) and not b.selected
            self.bus_refs[i]["btn_sel"].set_state(active=b.selected)
        self.state_mgr.save_to_disk()

    def _cycle_bus_mode(self, bus_idx: int):
        b = self.state_mgr.buses[bus_idx]
        b.channel_mode_idx = (b.channel_mode_idx + 1) % len(CHANNEL_MODES)
        self.bus_refs[bus_idx]["btn_mode"].set_state(
            active=(b.channel_mode_idx != 0),
            text=CHANNEL_MODES[b.channel_mode_idx]
        )
        self.state_mgr.save_to_disk()

    def _toggle_bus_mono(self, bus_idx: int):
        b = self.state_mgr.buses[bus_idx]
        b.mono = not b.mono
        self.bus_refs[bus_idx]["btn_mono"].set_state(active=b.mono)
        self.state_mgr.save_to_disk()

    def _toggle_bus_eq(self, bus_idx: int):
        b = self.state_mgr.buses[bus_idx]
        b.eq_enabled = not b.eq_enabled
        self.bus_refs[bus_idx]["btn_eq"].set_state(active=b.eq_enabled)
        self.state_mgr.save_to_disk()

    def _toggle_bus_mute(self, bus_idx: int):
        b = self.state_mgr.buses[bus_idx]
        b.mute = not b.mute
        self.bus_refs[bus_idx]["btn_mute"].set_state(active=b.mute)
        self.state_mgr.save_to_disk()

    def _toggle_tape_route(self, bus_idx: int):
        fx = self.state_mgr.fx
        fx.recorder_routing[bus_idx] = not fx.recorder_routing[bus_idx]
        self.tape_route_btns[bus_idx].set_state(active=fx.recorder_routing[bus_idx])
        self.state_mgr.save_to_disk()

    def _toggle_reverb(self):
        fx = self.state_mgr.fx
        fx.reverb_on = not fx.reverb_on
        self.btn_reverb.set_state(active=fx.reverb_on, text="Reverb\nON" if fx.reverb_on else "Reverb\nOFF")
        self.state_mgr.save_to_disk()

    def _toggle_delay(self):
        fx = self.state_mgr.fx
        fx.delay_on = not fx.delay_on
        self.btn_delay.set_state(active=fx.delay_on, text="Delay\nON" if fx.delay_on else "Delay\nOFF")
        self.state_mgr.save_to_disk()

    def _toggle_vban(self):
        fx = self.state_mgr.fx
        fx.vban_enabled = not fx.vban_enabled
        if not fx.vban_enabled:
            self.engine.vban.close()
        self.btn_vban.set_state(active=fx.vban_enabled)
        self.state_mgr.save_to_disk()

    def _on_tape_select_file(self):
        path = filedialog.askopenfilename(
            title="Select WAV Audio File for Playback",
            filetypes=[("WAV Audio Files", "*.wav"), ("All Files", "*.*")]
        )
        if not path:
            return
        ok, msg = self.engine.tape.load_wav(path)
        if not ok:
            messagebox.showerror("Cassette Player", f"Could not load WAV file:\n{msg}")
        else:
            self._force_tape_mode = True

    def _on_tape_record(self):
        is_rec, msg = self.engine.tape.toggle_record(self.app_dir)
        self.lbl_status_r.config(
            text=f"{'● Recording: ' if is_rec else '✓ '}{msg}  ",
            fg=VM_CORAL if is_rec else VM_MINT
        )

    def _on_cycle_rec_bus(self):
        fx = self.state_mgr.fx
        fx.recorder_source_bus = (fx.recorder_source_bus + 1) % TOTAL_BUSES
        self.state_mgr.save_to_disk()

    def _rename_strip(self, strip_idx: int):
        s = self.state_mgr.strips[strip_idx]
        new_name = simpledialog.askstring("Rename Strip", f"New label for {s.name}:", initialvalue=s.name, parent=self.root)
        if new_name and new_name.strip():
            s.name = new_name.strip()[:16]
            self.strip_refs[strip_idx]["lbl_name"].config(text=s.name)
            self.strip_refs[strip_idx]["fader"].set_label(s.name)
            self.state_mgr.save_to_disk()

    def _rename_bus(self, bus_idx: int):
        b = self.state_mgr.buses[bus_idx]
        new_lbl = simpledialog.askstring("Rename Bus", f"New fader label for {b.code}:", initialvalue=b.label, parent=self.root)
        if new_lbl and new_lbl.strip():
            b.label = new_lbl.strip()[:12]
            self.bus_refs[bus_idx]["fader"].set_label(b.label)
            self.state_mgr.save_to_disk()

    # =====================================================================
    # POPUP SETTINGS DIALOGS
    # =====================================================================
    def _center_dialog_over_root(self, dlg: tk.Toplevel, w: int, h: int):
        monitors = get_all_monitor_work_areas(self.root)
        cx = self.root.winfo_x() + self.win_w // 2
        cy = self.root.winfo_y() + self.win_h // 2
        mon = self._find_monitor_for_point(cx, cy, monitors)
        ml, mt, mr, mb, _ = mon
        dx = max(ml, min(cx - w // 2, mr - w))
        dy = max(mt, min(cy - h // 2, mb - h))
        dlg.geometry(self._format_geom(w, h, dx, dy))

    def _open_eq6_dialog(self, is_bus: bool, idx: int):
        target = self.state_mgr.buses[idx] if is_bus else self.state_mgr.strips[idx]
        title = f"Bus {target.code} ({target.label}) — 6-Band EQ" if is_bus else f"{target.name} — 6-Band EQ"

        dlg = tk.Toplevel(self.root)
        dlg.title(title)
        self._center_dialog_over_root(dlg, self._s(410), self._s(290))
        dlg.resizable(False, False)
        dlg.configure(bg=VM_BG_PANEL)
        dlg.transient(self.root)

        tk.Label(dlg, text=title, font=("Segoe UI", self._f(9), "bold"), fg=VM_CYAN, bg=VM_BG_PANEL).pack(pady=(self._s(8), self._s(4)))
        en_var = tk.BooleanVar(value=target.eq_enabled)

        def on_en():
            if is_bus and target.eq_enabled != en_var.get():
                self._toggle_bus_eq(idx)
            elif not is_bus and target.eq_enabled != en_var.get():
                self._toggle_strip_eq(idx)

        tk.Checkbutton(dlg, text="Enable 6-Band Parametric EQ", variable=en_var,
                       font=("Segoe UI", self._f(8)),
                       bg=VM_BG_PANEL, fg=VM_TEXT_LIGHT, selectcolor=VM_BG_DARK,
                       activebackground=VM_BG_PANEL, activeforeground=VM_TEXT_LIGHT,
                       command=on_en).pack()

        grid = tk.Frame(dlg, bg=VM_BG_PANEL)
        grid.pack(fill=tk.BOTH, expand=True, padx=self._s(14), pady=self._s(8))
        scales = []
        for bi, flbl in enumerate(["100Hz", "250Hz", "600Hz", "1.5kHz", "4kHz", "10kHz"]):
            col = tk.Frame(grid, bg=VM_BG_PANEL)
            col.pack(side=tk.LEFT, fill=tk.Y, expand=True)
            lv = tk.Label(col, text=f"{target.eq_bands[bi]:+.1f}", font=("Consolas", self._f(7)), fg=VM_MINT, bg=VM_BG_PANEL)
            lv.pack()
            sc = tk.Scale(
                col, from_=12.0, to=-12.0, resolution=0.5, orient=tk.VERTICAL, showvalue=0,
                bg="#334557", troughcolor=VM_BG_DARK, highlightthickness=0, bd=0, length=self._s(135), width=self._s(14),
                command=lambda v, b_i=bi, l=lv: (
                    target.eq_bands.__setitem__(b_i, float(v)),
                    l.config(text=f"{float(v):+.1f}"),
                    self.state_mgr.save_to_disk(),
                )
            )
            sc.set(target.eq_bands[bi])
            sc.pack(pady=self._s(2))
            tk.Label(col, text=flbl, font=("Segoe UI", self._f(7)), fg=VM_TEXT_DIM, bg=VM_BG_PANEL).pack()
            scales.append((sc, lv))

        def flat_all():
            for bi, (sc, lv) in enumerate(scales):
                sc.set(0.0)
                target.eq_bands[bi] = 0.0
                lv.config(text="+0.0")
            self.state_mgr.save_to_disk()

        brow = tk.Frame(dlg, bg=VM_BG_PANEL)
        brow.pack(pady=(0, self._s(8)))
        PillButton(brow, self._s(82), self._s(24), "Flat (0 dB)", command=flat_all, style="light",
                   font_size=self._f(7), radius=self._s(4), bg=VM_BG_PANEL, idle_fg=VM_TEXT_LIGHT, scale=self.ui_scale).pack(side=tk.LEFT, padx=self._s(6))
        PillButton(brow, self._s(82), self._s(24), "Close", command=dlg.destroy, active=True, style="mint",
                   font_size=self._f(7), radius=self._s(4), bg=VM_BG_PANEL, scale=self.ui_scale).pack(side=tk.LEFT, padx=self._s(6))

    def _open_special_fx_dialog(self):
        fx = self.state_mgr.fx
        dlg = tk.Toplevel(self.root)
        dlg.title("Special FX — Reverb & Delay Settings")
        self._center_dialog_over_root(dlg, self._s(330), self._s(270))
        dlg.resizable(False, False)
        dlg.configure(bg=VM_BG_PANEL)
        dlg.transient(self.root)

        tk.Label(dlg, text="REVERB ENGINE", font=("Segoe UI", self._f(8), "bold"), fg=VM_MINT, bg=VM_BG_PANEL).pack(anchor="w", padx=self._s(14), pady=(self._s(10), 2))
        s1 = tk.Scale(dlg, label="Room Size", from_=0.1, to=1.0, resolution=0.02, orient=tk.HORIZONTAL,
                      font=("Segoe UI", self._f(8)),
                      bg=VM_BG_PANEL, fg=VM_TEXT_LIGHT, troughcolor=VM_BG_DARK, highlightthickness=0,
                      command=lambda v: (setattr(fx, "reverb_room", float(v)), self.state_mgr.save_to_disk()))
        s1.set(fx.reverb_room)
        s1.pack(fill=tk.X, padx=self._s(14))

        s2 = tk.Scale(dlg, label="Damping", from_=0.0, to=0.9, resolution=0.02, orient=tk.HORIZONTAL,
                      font=("Segoe UI", self._f(8)),
                      bg=VM_BG_PANEL, fg=VM_TEXT_LIGHT, troughcolor=VM_BG_DARK, highlightthickness=0,
                      command=lambda v: (setattr(fx, "reverb_damp", float(v)), self.state_mgr.save_to_disk()))
        s2.set(fx.reverb_damp)
        s2.pack(fill=tk.X, padx=self._s(14))

        tk.Label(dlg, text="STEREO DELAY ENGINE", font=("Segoe UI", self._f(8), "bold"), fg=VM_CYAN, bg=VM_BG_PANEL).pack(anchor="w", padx=self._s(14), pady=(self._s(8), 2))
        s3 = tk.Scale(dlg, label="Delay Time (ms)", from_=40, to=900, resolution=10, orient=tk.HORIZONTAL,
                      font=("Segoe UI", self._f(8)),
                      bg=VM_BG_PANEL, fg=VM_TEXT_LIGHT, troughcolor=VM_BG_DARK, highlightthickness=0,
                      command=lambda v: (setattr(fx, "delay_ms", float(v)), self.state_mgr.save_to_disk()))
        s3.set(fx.delay_ms)
        s3.pack(fill=tk.X, padx=self._s(14))

        s4 = tk.Scale(dlg, label="Feedback", from_=0.0, to=0.80, resolution=0.02, orient=tk.HORIZONTAL,
                      font=("Segoe UI", self._f(8)),
                      bg=VM_BG_PANEL, fg=VM_TEXT_LIGHT, troughcolor=VM_BG_DARK, highlightthickness=0,
                      command=lambda v: (setattr(fx, "delay_feedback", float(v)), self.state_mgr.save_to_disk()))
        s4.set(fx.delay_feedback)
        s4.pack(fill=tk.X, padx=self._s(14))

    def _open_vban_dialog(self):
        fx = self.state_mgr.fx
        dlg = tk.Toplevel(self.root)
        dlg.title("VBAN UDP Audio Streamer")
        self._center_dialog_over_root(dlg, self._s(320), self._s(230))
        dlg.resizable(False, False)
        dlg.configure(bg=VM_BG_PANEL)
        dlg.transient(self.root)

        tk.Label(dlg, text="VBAN Network Audio Output (PCM16 48kHz)",
                 font=("Segoe UI", self._f(8), "bold"), fg=VM_MINT, bg=VM_BG_PANEL).pack(pady=(self._s(10), self._s(6)))
        f = tk.Frame(dlg, bg=VM_BG_PANEL)
        f.pack(fill=tk.X, padx=self._s(16))

        entries = {}
        for r, (lbl, val) in enumerate([("Target IP:", fx.vban_ip), ("UDP Port:", str(fx.vban_port)), ("Stream Name:", fx.vban_stream_name)]):
            tk.Label(f, text=lbl, font=("Segoe UI", self._f(8)), fg=VM_TEXT_LIGHT, bg=VM_BG_PANEL).grid(row=r, column=0, sticky="w", pady=self._s(4))
            e = tk.Entry(f, font=("Segoe UI", self._f(8)), bg=VM_BG_DARK, fg=VM_TEXT_LIGHT, insertbackground="#ffffff", relief=tk.FLAT)
            e.insert(0, val)
            e.grid(row=r, column=1, sticky="ew", padx=(self._s(8), 0), pady=self._s(4))
            entries[lbl] = e
        f.columnconfigure(1, weight=1)

        bus_var = tk.StringVar(value=BUS_CODES[fx.vban_source_bus])
        tk.Label(f, text="Source Bus:", font=("Segoe UI", self._f(8)), fg=VM_TEXT_LIGHT, bg=VM_BG_PANEL).grid(row=3, column=0, sticky="w", pady=self._s(4))
        om = tk.OptionMenu(f, bus_var, *BUS_CODES)
        om.config(font=("Segoe UI", self._f(8)), bg=VM_BTN_IDLE_BG, fg=VM_TEXT_LIGHT, highlightthickness=0, relief=tk.FLAT)
        om.grid(row=3, column=1, sticky="ew", padx=(self._s(8), 0), pady=self._s(4))

        def save_vban():
            fx.vban_ip = entries["Target IP:"].get().strip() or "127.0.0.1"
            try:
                fx.vban_port = int(entries["UDP Port:"].get().strip())
            except Exception:
                fx.vban_port = 6980
            fx.vban_stream_name = entries["Stream Name:"].get().strip()[:16] or "Stream1"
            fx.vban_source_bus = BUS_CODES.index(bus_var.get())
            self.state_mgr.save_to_disk()
            dlg.destroy()

        PillButton(dlg, self._s(136), self._s(26), "Save VBAN Settings", command=save_vban, active=True,
                   style="mint", font_size=self._f(8), radius=self._s(4), bg=VM_BG_PANEL, scale=self.ui_scale).pack(pady=self._s(12))

    def _show_help(self):
        messagebox.showinfo(
            f"{APP_NAME} {APP_VERSION_TAG} — Útmutató",
            f"{APP_NAME} {APP_VERSION_TAG} (Ingyenes, nyílt forráskódú virtuális keverő)\n\n"
            f"• Saját OpenMixer Portok: Az OpenMixer Input / Aux / VAIO3 és OpenMixer B1–B3 virtuális hangportokat az OpenMixer_Setup_{APP_VERSION_TAG}.exe telepíti automatikusan.\n"
            "• Élő Médiavezérlés (Spotify / YouTube / Opera / Edge): Ha zene szól a gépen, a kazettás deck automatikusan mutatja a szám címét és előadóját — közvetlenül léptetheted (◀◀ ▶▶) és megállíthatod (▶/❚❚ ■)!\n"
            "• Kattints a kazetta jobb oldali jelvényére (LIVE / Bus B1) a Média és WAV mód közti váltáshoz.\n"
            "• Jobb klikk a csatornaneveken: átnevezés | Jobb klikk az EQ / Reverb / Delay / VBAN gombokon: részletes beállítások.\n"
            "• Dupla klikk bármelyik féderen, tekerőn vagy IntelliPan padon: alaphelyzetbe állítás."
        )

    # =====================================================================
    # STATUS REFRESH & LIVE TICK LOOP (METERS + MEDIA CASSETTE + PER-APP)
    # =====================================================================
    def _refresh_all_labels(self):
        st_col = {"connected": VM_MINT, "error": VM_CORAL, "disconnected": "#586e85"}
        first_err = ""

        om_ports = detect_openmixer_ports(self.engine.devices_cache)
        om_active = sum(1 for v in om_ports.values() if v is not None)

        for s_idx in range(TOTAL_STRIPS):
            s = self.state_mgr.strips[s_idx]
            ref = self.strip_refs[s_idx]
            st, msg = self.engine.strip_status[s_idx]
            full = self.engine.get_device_display_name(s.device_id, s.device_name)
            fallback_lbl = VIRTUAL_STRIP_PORT_NAMES.get(s_idx, "Select Input Device") if s_idx >= 5 else "Select Input Device"
            ref["lbl_dot"].config(fg=st_col.get(st, "#586e85"))
            ref["lbl_dev"].config(
                text=short_name(full, 17 if s_idx < 5 else 21) if full else fallback_lbl,
                fg=VM_CORAL if st == "error" else ("#b8cfe6" if st == "connected" else "#6c8399")
            )
            if st == "error" and not first_err:
                first_err = f"{s.name}: {msg}"

        for b_idx in range(TOTAL_BUSES):
            b = self.state_mgr.buses[b_idx]
            ref = self.bus_refs[b_idx]
            st, msg = self.engine.bus_status[b_idx]
            full = self.engine.get_device_display_name(b.device_id, b.device_name)
            ref["lbl_dot"].config(fg=st_col.get(st, "#586e85"))
            if b_idx < 5:
                self.hw_out_btns[b_idx].set_state(
                    active=(st == "connected" or st == "error"),
                    style="red" if st == "error" else "mint"
                )
            if b_idx < 3:
                self.hw_out_labels[b_idx].config(
                    text=f"A{b_idx+1}: {short_name(full, 32) if full else '---'}",
                    fg=VM_CORAL if st == "error" else ("#c5d8ea" if st == "connected" else "#5c7288")
                )
            if st == "error" and not first_err:
                first_err = f"Bus {b.code}: {msg}"

        in_ok, out_ok, errs = self.engine.get_active_counts()
        self._om_active_count = om_active
        self.lbl_status_l.config(
            text=f"  ● OpenMixer {APP_VERSION_TAG}  |  Inputs: {in_ok}/8  |  Outputs: {out_ok}/8  |  OpenMixer Ports: {om_active}/6  |  48 kHz"
        )
        if errs > 0:
            self.lbl_status_r.config(text=f"⚠ {first_err}  ", fg=VM_AMBER, cursor="hand2")
        elif om_active < 6:
            if not self._cached_driver_healthy:
                self.lbl_status_r.config(
                    text=f"⚠ Hiányzó/inaktív hangillesztő (usbip2_filter) · Futtasd az OpenMixer_Setup_{APP_VERSION_TAG}.exe-t  ",
                    fg=VM_CORAL, cursor="hand2",
                )
            elif self._cached_need_reboot:
                self.lbl_status_r.config(text="⟳ Indítsd újra a gépet a 6 OpenMixer hangport aktiválásához  ", fg=VM_AMBER, cursor="hand2")
            else:
                self.lbl_status_r.config(
                    text=f"OpenMixer portok: {om_active}/6 · Újraszkenneléshez kattints ide  ",
                    fg=VM_CYAN, cursor="hand2",
                )
        else:
            self.lbl_status_r.config(
                text="✓ Mind a 6 OpenMixer hangport aktív (48 kHz WASAPI)  ·  Live Media Deck kész  ",
                fg=VM_MINT, cursor="",
            )

    def _ui_tick_loop(self):
        if not self.running:
            return
        minimized = self._is_window_minimized()
        self._is_minimized = minimized
        if minimized:
            self._tick_after_id = self.root.after(500, self._ui_tick_loop)
            return
        try:
            pending = None
            with self._app_lock:
                if self._pending_app_updates:
                    pending = dict(self._pending_app_updates)
                    self._pending_app_updates.clear()
            if pending:
                for s_idx, (apps, dev_name) in pending.items():
                    self._render_virt_apps(s_idx, apps, dev_name)

            for s_idx in range(TOTAL_STRIPS):
                self.strip_refs[s_idx]["meter"].set_levels(
                    self.engine.strip_peaks[s_idx][0],
                    self.engine.strip_peaks[s_idx][1],
                    self.engine.strip_clips[s_idx][0],
                    self.engine.strip_clips[s_idx][1],
                )
            for b_idx in range(TOTAL_BUSES):
                pl = self.engine.bus_peaks[b_idx][0]
                pr = self.engine.bus_peaks[b_idx][1]
                self.bus_refs[b_idx]["meter"].set_levels(
                    pl, pr,
                    self.engine.bus_clips[b_idx][0],
                    self.engine.bus_clips[b_idx][1],
                )
                pk = max(pl, pr)
                pk_txt = "-∞" if pk <= 1e-4 else f"{int(round(20.0 * math.log10(pk)))}"
                if pk_txt != self._last_bus_pk_txt[b_idx]:
                    self._last_bus_pk_txt[b_idx] = pk_txt
                    self.bus_refs[b_idx]["lbl_pk"].config(text=pk_txt)

            # System Monitor update (~2 Hz UI refresh synced to 1 Hz background poller)
            now_m = time.monotonic()
            if getattr(self.state_mgr, "show_sys_monitor", True) and (now_m - self._last_sys_mon_draw >= 0.45):
                self._last_sys_mon_draw = now_m
                if self.sys_monitor_widget is not None and self.sys_monitor_widget.winfo_exists():
                    self.sys_monitor_widget.update_metrics(self.sys_mon.get_metrics())

            # Cassette Deck: Auto Live Media (Spotify / YouTube / Opera / Edge) OR Local WAV Tape!
            tape = self.engine.tape
            media_on = bool(getattr(self.state_mgr, "enable_media_deck", True))
            m_info = self.media.get_info() if media_on else None
            show_media = bool(m_info is not None and m_info.active and not tape.recording and not tape.playing and not self._force_tape_mode)
            if show_media:
                dur_s = int(m_info.duration_sec)
                dur_txt = f"{dur_s // 60:02d}:{dur_s % 60:02d}" if dur_s > 0 else "LIVE"
                self.cassette.update_display(
                    filename="",
                    time_str=m_info.time_str(),
                    playing=False,
                    recording=False,
                    rec_bus_code=BUS_CODES[self.state_mgr.fx.recorder_source_bus],
                    progress=m_info.progress(),
                    media_mode=True,
                    media_title=m_info.title,
                    media_artist=m_info.artist,
                    media_app=m_info.source_app,
                    media_playing=m_info.playing,
                    media_dur_str=dur_txt,
                )
            else:
                self.cassette.update_display(
                    filename=os.path.basename(tape.rec_file_path) if tape.recording else tape.file_name,
                    time_str=tape.get_time_str(),
                    playing=tape.playing,
                    recording=tape.recording,
                    rec_bus_code=BUS_CODES[self.state_mgr.fx.recorder_source_bus],
                    progress=tape.get_progress(),
                    media_mode=False,
                )
        except Exception:
            pass
        if self.running:
            self._tick_after_id = self.root.after(50, self._ui_tick_loop)

    def _toggle_media_deck(self):
        new_val = not bool(getattr(self.state_mgr, "enable_media_deck", True))
        self.state_mgr.enable_media_deck = new_val
        self.state_mgr.save_to_disk()
        if new_val:
            self.media.start()
        else:
            self.media.stop()

    def _toggle_app_sessions(self):
        new_val = not bool(getattr(self.state_mgr, "enable_app_sessions", True))
        self.state_mgr.enable_app_sessions = new_val
        self.state_mgr.save_to_disk()
        for s_idx in (5, 6, 7):
            self._last_app_snapshots[s_idx] = None
            if not new_val:
                self._render_virt_apps(s_idx, [], "")

    def _toggle_sys_monitor(self):
        new_val = not bool(getattr(self.state_mgr, "show_sys_monitor", True))
        self.state_mgr.show_sys_monitor = new_val
        self.state_mgr.save_to_disk()
        if new_val:
            self.sys_mon.start()
            if self.sys_monitor_widget is not None and self.sys_monitor_widget.winfo_exists():
                self.sys_monitor_widget.place(x=self._s(398), y=self._s(9))
                self.sys_monitor_widget.update_metrics(self.sys_mon.get_metrics())
        else:
            if self.sys_monitor_widget is not None and self.sys_monitor_widget.winfo_exists():
                self.sys_monitor_widget._hide_tooltip()
                self.sys_monitor_widget.place_forget()
            self.sys_mon.stop()

    def _popup_sys_monitor_menu(self, event):
        menu = tk.Menu(self.root, tearoff=0, bg="#1f2b37", fg=VM_TEXT_LIGHT,
                       activebackground="#2f5678", activeforeground="#ffffff",
                       font=("Segoe UI", max(8, self._f(8))))
        menu.add_command(label="Hide System Monitor  (Re-enable in Menu)", command=self._toggle_sys_monitor)
        menu.tk_popup(event.x_root, event.y_root)

    def _on_status_click(self, _event=None):
        _, _, errs = self.engine.get_active_counts()
        if self._om_active_count < 6 or errs > 0:
            self._restart_engine()

    def _port_watchdog_loop(self):
        """Continuously watches PnP & SharedMemory bridge ports so late cold-boot recovers 6/6 with minimal polling."""
        while self.running:
            bridge_n = bin(int(self.engine.bridge.attached_mask) & 0x3F).count("1")
            healthy = (self._om_active_count == 6 and bridge_n == 6)
            sleep_sec = 45.0 if healthy else (3.0 if self._om_active_count < 6 else 12.0)
            for _ in range(int(sleep_sec * 2)):
                if not self.running:
                    return
                time.sleep(0.5)
            if not self.running:
                return
            try:
                bridge_n = bin(int(self.engine.bridge.attached_mask) & 0x3F).count("1")
                cur_n = self._om_active_count
                if cur_n == 6 and bridge_n == 6:
                    continue
                ok_n, _, _ = check_pnp_6_ports()
                should_rescan = (ok_n != cur_n) or (cur_n < 6 and bridge_n > cur_n)
                if should_rescan and not self._port_rescan_pending and self.running:
                    self._port_rescan_pending = True
                    self.root.after(0, self._on_watchdog_rescan)
                elif cur_n < 6 and self._cached_need_reboot and self.running:
                    self._refresh_reboot_flag()
                    if not self._cached_need_reboot and self.running:
                        self.root.after(0, self._refresh_all_labels)
            except Exception:
                pass

    def _on_watchdog_rescan(self):
        self._port_rescan_pending = False
        if not self.running:
            return
        self._restart_engine()

    def _restart_engine(self):
        self.app_sessions.invalidate_cache()
        self.engine.restart()
        self._auto_bind_openmixer_ports(force_virtual_rebind=False)
        self._refresh_reboot_flag()
        self._refresh_all_labels()

    def _on_reset(self):
        if not messagebox.askyesno("Reset Mixer", "Reset all faders, knobs, EQ, IntelliPan, and FX to defaults?"):
            return
        for i, s in enumerate(self.state_mgr.strips):
            s.gain_db = 0.0
            s.mono = s.solo = s.mute = False
            s.intellipan_x = s.intellipan_y = 0.0
            s.comp_knob = s.gate_knob = s.denoiser_knob = 0.0
            s.reverb_send = s.delay_send = s.ext_fx1_send = s.ext_fx2_send = 0.0
            s.eq_enabled = False
            s.eq_bands = [0.0] * 6
            s.eq_high_db = s.eq_mid_db = s.eq_low_db = 0.0
            s.pan_x = s.pan_y = 0.0
            s.fx_width = 0.5

            ref = self.strip_refs[i]
            ref["fader"].set_value(0.0)
            ref["btn_mono"].set_state(active=False)
            ref["btn_solo"].set_state(active=False)
            ref["btn_mute"].set_state(active=False)
            if i < 5:
                ref["ip_pad"].set_state(0.0, 0.0, "color")
                ref["btn_eq"].set_state(active=False)
                for k in ("k_comp", "k_gate", "k_den", "k_rev", "k_del", "k_e1", "k_e2"):
                    ref[k].set_value(0.0)
            else:
                for k in ("k_hi", "k_mid", "k_lo"):
                    ref[k].set_value(0.0)
                for l in ("lbl_hi_val", "lbl_mid_val", "lbl_lo_val"):
                    ref[l].config(text="0.0", fg="#a4bad0")
                ref["pan_pad"].set_state(0.0, 0.0)
                ref["w_slider"].set_value(0.5)

        for bi, b in enumerate(self.state_mgr.buses):
            b.gain_db = 0.0
            b.selected = b.mono = b.eq_enabled = b.mute = False
            b.channel_mode_idx = 0
            b.reverb_ret = b.delay_ret = b.ext_ret1 = b.ext_ret2 = 0.0
            b.eq_bands = [0.0] * 6
            ref = self.bus_refs[bi]
            ref["fader"].set_value(0.0)
            ref["btn_sel"].set_state(active=False)
            ref["btn_mode"].set_state(active=False, text=CHANNEL_MODES[0])
            ref["k_rr"].set_value(0.0)
            ref["k_dr"].set_value(0.0)
            ref["btn_mono"].set_state(active=False)
            ref["btn_eq"].set_state(active=False)
            ref["btn_mute"].set_state(active=False)
            self.ext_ret_knobs[(1, bi)].set_value(0.0)
            self.ext_ret_knobs[(2, bi)].set_value(0.0)

        self.state_mgr.save_to_disk()

    def on_close(self):
        self.running = False
        if self._tick_after_id is not None:
            try:
                self.root.after_cancel(self._tick_after_id)
            except Exception:
                pass
            self._tick_after_id = None
        self._save_window_position(save_disk=False)
        try:
            self.sys_mon.stop()
        except Exception:
            pass
        try:
            self.media.stop()
        except Exception:
            pass
        try:
            self.engine.stop()
        except Exception:
            pass
        self.state_mgr.save_to_disk()
        self.root.destroy()
