"""
OpenMixer Potato - Real Windows Core Audio Per-Endpoint App Session Controller
Lists and controls real running Windows applications (Steam, Discord, Opera, Edge, Viber, etc.)
playing audio into each Virtual Input endpoint (VAIO, AUX, VAIO 3) via Windows Core Audio COM.
"""

import os
import re
from typing import List, Dict, Optional
import threading

try:
    import comtypes
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import (
        AudioUtilities,
        IAudioSessionManager2,
        IAudioSessionControl2,
        ISimpleAudioVolume,
    )
    from pycaw.constants import EDataFlow, DEVICE_STATE
    import psutil
    HAS_PYCAW = True
except Exception:
    HAS_PYCAW = False


def _clean_endpoint_name(dev_name: Optional[str]) -> str:
    if not dev_name:
        return ""
    s = dev_name.replace(" [Loopback]", "").strip()
    # Extract OpenMixer cable core name if wrapped in e.g. 'Microphone (OpenMixer Input)'
    low = s.lower()
    for core in ("openmixer vaio3 input", "openmixer aux input", "openmixer input"):
        if core in low:
            return core
    return s


def _pretty_process_name(raw_name: str) -> str:
    name = raw_name
    if name.lower().endswith(".exe"):
        name = name[:-4]
    mapping = {
        "msedge": "Microsoft Edge",
        "opera": "Opera Browser",
        "chrome": "Google Chrome",
        "firefox": "Firefox",
        "steam": "Steam",
        "discord": "Discord",
        "viber": "Viber",
        "spotify": "Spotify",
        "windowsterminal": "Terminal",
    }
    return mapping.get(name.lower(), name)


class WindowsAppSessionManager:
    """Thread-safe Windows Core Audio per-endpoint session controller."""

    def __init__(self):
        self._lock = threading.Lock()

    def _find_imm_device(self, target_name: str):
        if not HAS_PYCAW or not target_name:
            return None
        clean = _clean_endpoint_name(target_name).lower()
        devices = AudioUtilities.GetAllDevices(
            data_flow=EDataFlow.eRender.value,
            device_state=DEVICE_STATE.ACTIVE.value,
        )
        enumerator = AudioUtilities.GetDeviceEnumerator()
        for dev in devices:
            fname = (dev.FriendlyName or "").strip().lower()
            if fname == clean or re.search(rf"(?<![a-z0-9]){re.escape(clean)}(?![a-z0-9])", fname):
                return enumerator.GetDevice(dev.id)
        return None

    def get_apps_for_endpoint(self, device_name: Optional[str], max_items: int = 4) -> List[Dict]:
        """Returns up to `max_items` active Windows apps playing into `device_name`."""
        if not HAS_PYCAW or not device_name:
            return []
        with self._lock:
            com_init = False
            try:
                comtypes.CoInitialize()
                com_init = True
                imm = self._find_imm_device(device_name)
                if imm is None:
                    return []
                mgr = imm.Activate(IAudioSessionManager2._iid_, CLSCTX_ALL, None).QueryInterface(IAudioSessionManager2)
                enum = mgr.GetSessionEnumerator()
                count = enum.GetCount()

                seen_names = {}
                for i in range(count):
                    try:
                        ctl = enum.GetSession(i)
                        ctl2 = ctl.QueryInterface(IAudioSessionControl2)
                        pid = int(ctl2.GetProcessId())
                        if pid <= 0 or pid == os.getpid():
                            continue
                        try:
                            raw_name = psutil.Process(pid).name()
                        except Exception:
                            raw_name = f"PID {pid}"
                        # Skip our own mixer / voicemeeter engine itself
                        low = raw_name.lower()
                        if "openmixer" in low or "voicemeeter" in low:
                            continue
                        pretty = _pretty_process_name(raw_name)
                        vol_ctl = ctl.QueryInterface(ISimpleAudioVolume)
                        vol = float(vol_ctl.GetMasterVolume())
                        muted = bool(vol_ctl.GetMute())
                        if pretty not in seen_names:
                            seen_names[pretty] = {
                                "pid": pid,
                                "proc_name": raw_name,
                                "name": pretty,
                                "volume": vol,
                                "mute": muted,
                            }
                    except Exception:
                        continue
                return list(seen_names.values())[:max_items]
            except Exception:
                return []
            finally:
                if com_init:
                    try:
                        comtypes.CoUninitialize()
                    except Exception:
                        pass

    def set_app_volume(self, device_name: Optional[str], proc_name: str, volume: float) -> bool:
        if not HAS_PYCAW or not device_name:
            return False
        volume = max(0.0, min(1.0, float(volume)))
        with self._lock:
            com_init = False
            try:
                comtypes.CoInitialize()
                com_init = True
                imm = self._find_imm_device(device_name)
                if imm is None:
                    return False
                mgr = imm.Activate(IAudioSessionManager2._iid_, CLSCTX_ALL, None).QueryInterface(IAudioSessionManager2)
                enum = mgr.GetSessionEnumerator()
                updated = False
                for i in range(enum.GetCount()):
                    try:
                        ctl = enum.GetSession(i)
                        ctl2 = ctl.QueryInterface(IAudioSessionControl2)
                        pid = int(ctl2.GetProcessId())
                        if pid > 0 and psutil.Process(pid).name().lower() == proc_name.lower():
                            ctl.QueryInterface(ISimpleAudioVolume).SetMasterVolume(volume, None)
                            updated = True
                    except Exception:
                        continue
                return updated
            except Exception:
                return False
            finally:
                if com_init:
                    try:
                        comtypes.CoUninitialize()
                    except Exception:
                        pass

    def set_app_mute(self, device_name: Optional[str], proc_name: str, muted: bool) -> bool:
        if not HAS_PYCAW or not device_name:
            return False
        with self._lock:
            com_init = False
            try:
                comtypes.CoInitialize()
                com_init = True
                imm = self._find_imm_device(device_name)
                if imm is None:
                    return False
                mgr = imm.Activate(IAudioSessionManager2._iid_, CLSCTX_ALL, None).QueryInterface(IAudioSessionManager2)
                enum = mgr.GetSessionEnumerator()
                updated = False
                for i in range(enum.GetCount()):
                    try:
                        ctl = enum.GetSession(i)
                        ctl2 = ctl.QueryInterface(IAudioSessionControl2)
                        pid = int(ctl2.GetProcessId())
                        if pid > 0 and psutil.Process(pid).name().lower() == proc_name.lower():
                            ctl.QueryInterface(ISimpleAudioVolume).SetMute(1 if muted else 0, None)
                            updated = True
                    except Exception:
                        continue
                return updated
            except Exception:
                return False
            finally:
                if com_init:
                    try:
                        comtypes.CoUninitialize()
                    except Exception:
                        pass
