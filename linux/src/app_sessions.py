"""
OpenMixer Potato (Linux) - PipeWire / PulseAudio Per-App Stream Controller
Lists and controls individual running Linux applications (Spotify, Firefox, Discord, CS2, etc.)
playing audio into each Virtual Input sink (OpenMixer Input, Aux Input, VAIO3 Input).
"""

import json
import os
import re
import subprocess
import threading
from typing import Dict, List, Optional


_PRETTY_APP_MAP = {
    "opera": "Opera Browser",
    "firefox": "Firefox",
    "chromium": "Chromium",
    "chrome": "Google Chrome",
    "google-chrome": "Google Chrome",
    "brave": "Brave",
    "discord": "Discord",
    "vesktop": "Vesktop",
    "spotify": "Spotify",
    "vlc": "VLC",
    "steam": "Steam",
    "cs2": "Counter-Strike 2",
    "obs": "OBS Studio",
    "mpv": "mpv",
}


def _clean_sink_target(device_name: Optional[str], pulse_node: Optional[str] = None) -> str:
    if pulse_node:
        s = pulse_node.strip()
        if s.endswith(".monitor"):
            s = s[:-8]
        return s.lower()
    if not device_name:
        return ""
    low = device_name.lower()
    if "openmixer vaio3 input" in low:
        return "openmixer_vaio3_input"
    if "openmixer aux input" in low:
        return "openmixer_aux_input"
    if "openmixer input" in low:
        return "openmixer_input"
    return device_name.strip().lower()


def _pretty_app_name(raw: str) -> str:
    s = (raw or "").strip()
    low = s.lower()
    for key, val in _PRETTY_APP_MAP.items():
        if key in low:
            return val
    return s or "Audio App"


def parse_sink_inputs(raw: str) -> List[Dict]:
    """Parses `pactl -f json list sink-inputs` or fallback text output."""
    text = (raw or "").strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            arr = json.loads(text)
            out = []
            for item in arr:
                props = item.get("properties") or {}
                vol_dict = item.get("volume") or {}
                pcts = []
                for ch_v in vol_dict.values():
                    if isinstance(ch_v, dict) and "value_percent" in ch_v:
                        m = re.search(r"(\d+)%", str(ch_v["value_percent"]))
                        if m:
                            pcts.append(int(m.group(1)))
                vol = (sum(pcts) / float(len(pcts)) / 100.0) if pcts else 1.0
                out.append({
                    "index": int(item.get("index", 0)),
                    "sink_id": str(item.get("sink", "")),
                    "app_name": str(props.get("application.name") or props.get("node.name") or f"Stream {item.get('index', 0)}"),
                    "proc_bin": str(props.get("application.process.binary") or props.get("application.name") or ""),
                    "volume": max(0.0, min(1.0, vol)),
                    "mute": bool(item.get("mute", False)),
                })
            return out
        except Exception:
            pass

    blocks = re.split(r"(?m)^Sink Input #(\d+)\s*$", text)
    out = []
    for i in range(1, len(blocks) - 1, 2):
        idx = int(blocks[i])
        body = blocks[i + 1]
        sink_id = ""
        vol = 1.0
        mute = False
        props: Dict[str, str] = {}
        for line in body.splitlines():
            st = line.strip()
            if st.startswith("Sink:"):
                sink_id = st.split(":", 1)[1].strip()
            elif st.startswith("Mute:"):
                mute = ("yes" in st.lower())
            elif st.startswith("Volume:"):
                m = re.search(r"(\d+)%", st)
                if m:
                    vol = max(0.0, min(1.0, int(m.group(1)) / 100.0))
            else:
                mp = re.match(r'^([a-zA-Z0-9._-]+)\s*=\s*"(.*)"$', st)
                if mp:
                    props[mp.group(1)] = mp.group(2)
        out.append({
            "index": idx,
            "sink_id": sink_id,
            "app_name": props.get("application.name") or props.get("node.name") or f"Stream {idx}",
            "proc_bin": props.get("application.process.binary") or props.get("application.name") or "",
            "volume": vol,
            "mute": mute,
        })
    return out


class LinuxAppSessionManager:
    """Thread-safe PulseAudio/PipeWire per-sink application stream controller."""

    def __init__(self, sink_index_lookup=None):
        self._lock = threading.Lock()
        self._sink_index_lookup = sink_index_lookup  # Optional callable returning {sink_name: sink_index}

    def _run_pactl(self, args: List[str]) -> Optional[str]:
        try:
            res = subprocess.run(
                ["pactl"] + args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
            )
            if res.returncode == 0:
                return res.stdout
        except Exception:
            pass
        return None

    def _get_sink_index_map(self) -> Dict[str, str]:
        if callable(self._sink_index_lookup):
            try:
                return self._sink_index_lookup()
            except Exception:
                pass
        from virtual_ports import list_pulse_sinks
        mp: Dict[str, str] = {}
        for s in list_pulse_sinks():
            mp[str(s["name"]).lower()] = str(s["index"])
            mp[str(s["description"]).lower()] = str(s["index"])
        return mp

    def _fetch_all_inputs(self) -> List[Dict]:
        raw = self._run_pactl(["-f", "json", "list", "sink-inputs"])
        if raw is None or not raw.strip().startswith("["):
            raw = self._run_pactl(["list", "sink-inputs"])
        return parse_sink_inputs(raw or "")

    def get_apps_for_endpoint(self, device_name: Optional[str], max_items: int = 4,
                              pulse_node: Optional[str] = None) -> List[Dict]:
        if not device_name and not pulse_node:
            return []
        target = _clean_sink_target(device_name, pulse_node)
        with self._lock:
            sink_map = self._get_sink_index_map()
            target_idx = sink_map.get(target)
            inputs = self._fetch_all_inputs()
            seen = {}
            for item in inputs:
                if target_idx is not None and str(item["sink_id"]) != str(target_idx):
                    continue
                low_app = (item["app_name"] + " " + item["proc_bin"]).lower()
                if "openmixer" in low_app or "voicemeeter" in low_app:
                    continue
                key = (item["proc_bin"] or item["app_name"]).lower()
                if key not in seen:
                    seen[key] = {
                        "pid": item["index"],
                        "stream_ids": [item["index"]],
                        "proc_name": key,
                        "name": _pretty_app_name(item["app_name"] or item["proc_bin"]),
                        "volume": float(item["volume"]),
                        "mute": bool(item["mute"]),
                    }
                else:
                    seen[key]["stream_ids"].append(item["index"])
            return list(seen.values())[:max_items]

    def set_app_volume(self, device_name: Optional[str], proc_name: str, volume: float,
                       pulse_node: Optional[str] = None) -> bool:
        vol_pct = int(round(max(0.0, min(1.0, float(volume))) * 100.0))
        target = _clean_sink_target(device_name, pulse_node)
        with self._lock:
            sink_map = self._get_sink_index_map()
            target_idx = sink_map.get(target)
            updated = False
            for item in self._fetch_all_inputs():
                if target_idx is not None and str(item["sink_id"]) != str(target_idx):
                    continue
                key = (item["proc_bin"] or item["app_name"]).lower()
                if key == proc_name.lower():
                    if self._run_pactl(["set-sink-input-volume", str(item["index"]), f"{vol_pct}%"]) is not None:
                        updated = True
            return updated

    def set_app_mute(self, device_name: Optional[str], proc_name: str, muted: bool,
                     pulse_node: Optional[str] = None) -> bool:
        target = _clean_sink_target(device_name, pulse_node)
        flag = "1" if muted else "0"
        with self._lock:
            sink_map = self._get_sink_index_map()
            target_idx = sink_map.get(target)
            updated = False
            for item in self._fetch_all_inputs():
                if target_idx is not None and str(item["sink_id"]) != str(target_idx):
                    continue
                key = (item["proc_bin"] or item["app_name"]).lower()
                if key == proc_name.lower():
                    if self._run_pactl(["set-sink-input-mute", str(item["index"]), flag]) is not None:
                        updated = True
            return updated
