"""
OpenMixer Potato (Linux) - Full State Manager & XDG JSON Persistence
Stores all 5 Hardware Inputs, 3 Virtual Inputs, 8 Master Buses,
Special FX (Reverb/Delay), External FX Sends/Returns, Recorder, and VBAN settings.
"""

import json
import os
import threading
from dataclasses import dataclass, field, asdict
from typing import List, Dict, Any, Optional
from version import APP_VERSION

TOTAL_STRIPS = 8  # 0..4 Hardware Inputs, 5..7 Virtual Inputs (OpenMixer Input / Aux / VAIO3)
TOTAL_BUSES  = 8  # 0..4 Physical Buses (A1..A5), 5..7 Virtual Buses (B1..B3)
DEFAULT_UI_SCALE = 1.15  # Default 1480x768 spacious layout (presets: 1.00, 1.15, 1.25, 1.40)

DEFAULT_STRIP_NAMES = [
    "MIC",
    "CAM",
    "AUX MIC",
    "HARDWARE INPUT 4",
    "HARDWARE INPUT 5",
    "GAMES",
    "AUX",
    "Stream",
]

DEFAULT_BUS_LABELS = [
    "A1 Out",
    "A2 Out",
    "A3 Out",
    "A4 Out",
    "A5 Out",
    "B1",
    "B2",
    "B3",
]

BUS_CODES = ["A1", "A2", "A3", "A4", "A5", "B1", "B2", "B3"]
CHANNEL_MODES = ["Normal\nmode", "Stereo\nRepeat", "Mix\ndown A", "Mix\ndown B", "L / R\nSwap"]
EQ_FREQS = [100.0, 250.0, 600.0, 1500.0, 4000.0, 10000.0]


def get_default_config_dir() -> str:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = xdg if xdg else os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "openmixer")


def get_default_config_path() -> str:
    return os.path.join(get_default_config_dir(), "openmixer_config.json")


@dataclass
class StripState:
    id: int
    name: str
    device_id: Optional[int] = None
    device_name: Optional[str] = None

    # Fader & Core Controls
    gain_db: float = 0.0
    mono: bool = False       # HW: mono; Virtual: M.C / Karaoke K
    karaoke: bool = False    # Virtual strip vocal removal mode
    solo: bool = False
    mute: bool = False
    routing: List[bool] = field(default_factory=lambda: [False] * TOTAL_BUSES)

    # Hardware Input Controls (Strips 0..4)
    intellipan_x: float = 0.0
    intellipan_y: float = 0.0
    intellipan_mode: str = "color"     # "color", "position", "mod"
    comp_knob: float = 0.0             # 0.0 .. 10.0
    gate_knob: float = 0.0             # 0.0 .. 10.0
    denoiser_knob: float = 0.0         # 0.0 .. 10.0
    reverb_send: float = 0.0           # 0.0 .. 10.0
    delay_send: float = 0.0            # 0.0 .. 10.0
    fx_post: bool = True
    ext_fx1_send: float = 0.0          # 0.0 .. 10.0
    ext_fx2_send: float = 0.0          # 0.0 .. 10.0
    ext_fx_post: bool = True

    # Strip EQ (6-band for HW strips; 3-band Treble/Mid/Bass for Virtual strips)
    eq_enabled: bool = False
    eq_bands: List[float] = field(default_factory=lambda: [0.0] * 6)
    eq_high_db: float = 0.0   # Treble (8 kHz)
    eq_mid_db: float = 0.0    # Mid (1 kHz)
    eq_low_db: float = 0.0    # Bass (100 Hz)

    # Virtual Strip Surround / Stereo Panner (Strips 5..7)
    pan_x: float = 0.0        # -1.0 (L) .. +1.0 (R)
    pan_y: float = 0.0        # -1.0 (Rear) .. +1.0 (Front)
    fx_width: float = 0.5     # 0.0 (narrow) .. 1.0 (wide)


@dataclass
class BusState:
    id: int
    code: str                 # A1..A5, B1..B3
    label: str
    device_id: Optional[int] = None
    device_name: Optional[str] = None
    gain_db: float = 0.0
    selected: bool = False
    channel_mode_idx: int = 0
    reverb_ret: float = 0.0   # 0.0 .. 10.0
    delay_ret: float = 0.0    # 0.0 .. 10.0
    ext_ret1: float = 0.0     # 0.0 .. 10.0
    ext_ret2: float = 0.0     # 0.0 .. 10.0
    mono: bool = False
    eq_enabled: bool = False
    eq_bands: List[float] = field(default_factory=lambda: [0.0] * 6)
    mute: bool = False
    limiter_enabled: bool = True
    limiter_ceiling_db: float = -0.1


@dataclass
class GlobalFxState:
    reverb_on: bool = False
    reverb_room: float = 0.62
    reverb_damp: float = 0.40
    delay_on: bool = False
    delay_ms: float = 280.0
    delay_feedback: float = 0.36
    recorder_routing: List[bool] = field(default_factory=lambda: [True, False, False, False, False, False, False, False])
    recorder_source_bus: int = 5  # Default record Bus B1 (index 5)
    vban_enabled: bool = False
    vban_ip: str = "127.0.0.1"
    vban_port: int = 6980
    vban_stream_name: str = "Stream1"
    vban_source_bus: int = 0


class StateManager:
    def __init__(self, config_file: Optional[str] = None):
        self.config_file = config_file or get_default_config_path()
        self.lock = threading.Lock()
        self.ui_scale: float = DEFAULT_UI_SCALE
        self.window_x: Optional[int] = None
        self.window_y: Optional[int] = None
        self.show_sys_monitor: bool = True
        self.enable_media_deck: bool = True
        self.enable_app_sessions: bool = True
        self.strips: List[StripState] = []
        self.buses: List[BusState] = []
        self.fx = GlobalFxState()
        self._init_defaults()
        self.load_from_disk()

    def _init_defaults(self):
        self.strips = []
        for i in range(TOTAL_STRIPS):
            routing = [False] * TOTAL_BUSES
            if i < 5:
                routing[5] = True  # HW mics route to B1 by default (no speaker feedback)
            else:
                routing[0] = True  # Virtual inputs route to A1 (speakers/headphones)
            self.strips.append(StripState(
                id=i,
                name=DEFAULT_STRIP_NAMES[i],
                routing=routing,
                karaoke=(i == 6),
            ))

        self.buses = []
        for b in range(TOTAL_BUSES):
            self.buses.append(BusState(
                id=b,
                code=BUS_CODES[b],
                label=DEFAULT_BUS_LABELS[b],
            ))
        self.fx = GlobalFxState()

    def to_dict(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "version": 2,
                "platform": "linux",
                "app_version": APP_VERSION,
                "ui_scale": round(float(self.ui_scale), 2),
                "window_x": self.window_x,
                "window_y": self.window_y,
                "show_sys_monitor": bool(self.show_sys_monitor),
                "enable_media_deck": bool(self.enable_media_deck),
                "enable_app_sessions": bool(self.enable_app_sessions),
                "strips": [asdict(s) for s in self.strips],
                "buses": [asdict(b) for b in self.buses],
                "fx": asdict(self.fx),
            }

    def save_to_disk(self):
        data = self.to_dict()
        parent = os.path.dirname(os.path.abspath(self.config_file))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = f"{self.config_file}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp_path, self.config_file)
        except Exception as e:
            print(f"[StateManager] Save error: {e}")

    def load_from_disk(self):
        if not os.path.exists(self.config_file):
            return
        try:
            with open(self.config_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            with self.lock:
                if "ui_scale" in data:
                    try:
                        sc_v = float(data["ui_scale"])
                        self.ui_scale = max(0.85, min(1.5, sc_v))
                    except Exception:
                        self.ui_scale = DEFAULT_UI_SCALE
                if "window_x" in data and data["window_x"] is not None:
                    try:
                        self.window_x = int(data["window_x"])
                    except Exception:
                        self.window_x = None
                if "window_y" in data and data["window_y"] is not None:
                    try:
                        self.window_y = int(data["window_y"])
                    except Exception:
                        self.window_y = None
                if "show_sys_monitor" in data:
                    self.show_sys_monitor = bool(data["show_sys_monitor"])
                if "enable_media_deck" in data:
                    self.enable_media_deck = bool(data["enable_media_deck"])
                if "enable_app_sessions" in data:
                    self.enable_app_sessions = bool(data["enable_app_sessions"])
                for sd in data.get("strips", []):
                    idx = sd.get("id")
                    if idx is not None and 0 <= idx < TOTAL_STRIPS:
                        s = self.strips[idx]
                        if sd.get("name"):
                            s.name = str(sd["name"])
                        s.device_id = sd.get("device_id", s.device_id)
                        s.device_name = sd.get("device_name", s.device_name)
                        s.gain_db = float(sd.get("gain_db", s.gain_db))
                        s.mono = bool(sd.get("mono", s.mono))
                        s.solo = bool(sd.get("solo", s.solo))
                        s.mute = bool(sd.get("mute", s.mute))
                        rt = sd.get("routing")
                        if isinstance(rt, list) and len(rt) == TOTAL_BUSES:
                            s.routing = [bool(x) for x in rt]
                        s.intellipan_x = float(sd.get("intellipan_x", s.intellipan_x))
                        s.intellipan_y = float(sd.get("intellipan_y", s.intellipan_y))
                        s.intellipan_mode = str(sd.get("intellipan_mode", s.intellipan_mode))
                        s.comp_knob = float(sd.get("comp_knob", s.comp_knob))
                        s.gate_knob = float(sd.get("gate_knob", s.gate_knob))
                        s.denoiser_knob = float(sd.get("denoiser_knob", s.denoiser_knob))
                        s.reverb_send = float(sd.get("reverb_send", s.reverb_send))
                        s.delay_send = float(sd.get("delay_send", s.delay_send))
                        s.fx_post = bool(sd.get("fx_post", s.fx_post))
                        s.ext_fx1_send = float(sd.get("ext_fx1_send", s.ext_fx1_send))
                        s.ext_fx2_send = float(sd.get("ext_fx2_send", s.ext_fx2_send))
                        s.ext_fx_post = bool(sd.get("ext_fx_post", s.ext_fx_post))
                        s.eq_enabled = bool(sd.get("eq_enabled", s.eq_enabled))
                        eb = sd.get("eq_bands")
                        if isinstance(eb, list) and len(eb) == 6:
                            s.eq_bands = [float(x) for x in eb]
                        s.eq_high_db = float(sd.get("eq_high_db", sd.get("eq_high_gain_db", s.eq_high_db)))
                        s.eq_mid_db = float(sd.get("eq_mid_db", sd.get("eq_mid_gain_db", s.eq_mid_db)))
                        s.eq_low_db = float(sd.get("eq_low_db", sd.get("eq_low_gain_db", s.eq_low_db)))
                        s.pan_x = float(sd.get("pan_x", sd.get("pan", s.pan_x)))
                        s.pan_y = float(sd.get("pan_y", s.pan_y))
                        s.fx_width = float(sd.get("fx_width", s.fx_width))

                for bd in data.get("buses", []):
                    idx = bd.get("id")
                    if idx is not None and 0 <= idx < TOTAL_BUSES:
                        b = self.buses[idx]
                        if bd.get("label"):
                            b.label = str(bd["label"])
                        b.device_id = bd.get("device_id", b.device_id)
                        b.device_name = bd.get("device_name", b.device_name)
                        b.gain_db = float(bd.get("gain_db", b.gain_db))
                        b.selected = bool(bd.get("selected", b.selected))
                        b.channel_mode_idx = int(bd.get("channel_mode_idx", b.channel_mode_idx)) % len(CHANNEL_MODES)
                        b.reverb_ret = float(bd.get("reverb_ret", b.reverb_ret))
                        b.delay_ret = float(bd.get("delay_ret", b.delay_ret))
                        b.ext_ret1 = float(bd.get("ext_ret1", b.ext_ret1))
                        b.ext_ret2 = float(bd.get("ext_ret2", b.ext_ret2))
                        b.mono = bool(bd.get("mono", b.mono))
                        b.eq_enabled = bool(bd.get("eq_enabled", b.eq_enabled))
                        eb = bd.get("eq_bands")
                        if isinstance(eb, list) and len(eb) == 6:
                            b.eq_bands = [float(x) for x in eb]
                        b.mute = bool(bd.get("mute", b.mute))
                        b.limiter_enabled = bool(bd.get("limiter_enabled", b.limiter_enabled))
                        b.limiter_ceiling_db = float(bd.get("limiter_ceiling_db", b.limiter_ceiling_db))

                fx_d = data.get("fx", {})
                if isinstance(fx_d, dict):
                    self.fx.reverb_on = bool(fx_d.get("reverb_on", self.fx.reverb_on))
                    self.fx.reverb_room = float(fx_d.get("reverb_room", self.fx.reverb_room))
                    self.fx.reverb_damp = float(fx_d.get("reverb_damp", self.fx.reverb_damp))
                    self.fx.delay_on = bool(fx_d.get("delay_on", self.fx.delay_on))
                    self.fx.delay_ms = float(fx_d.get("delay_ms", self.fx.delay_ms))
                    self.fx.delay_feedback = float(fx_d.get("delay_feedback", self.fx.delay_feedback))
                    rr = fx_d.get("recorder_routing")
                    if isinstance(rr, list) and len(rr) == TOTAL_BUSES:
                        self.fx.recorder_routing = [bool(x) for x in rr]
                    self.fx.recorder_source_bus = int(fx_d.get("recorder_source_bus", self.fx.recorder_source_bus)) % TOTAL_BUSES
                    self.fx.vban_enabled = bool(fx_d.get("vban_enabled", self.fx.vban_enabled))
                    self.fx.vban_ip = str(fx_d.get("vban_ip", self.fx.vban_ip))
                    self.fx.vban_port = int(fx_d.get("vban_port", self.fx.vban_port))
                    self.fx.vban_stream_name = str(fx_d.get("vban_stream_name", self.fx.vban_stream_name))
                    self.fx.vban_source_bus = int(fx_d.get("vban_source_bus", self.fx.vban_source_bus)) % TOTAL_BUSES
        except Exception as e:
            print(f"[StateManager] Load error: {e}")
