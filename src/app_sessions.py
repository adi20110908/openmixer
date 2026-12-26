"""
OpenMixer Potato v0.14 - Cached Low-CPU Per-Endpoint App Session Controller
Lists and controls real running Windows applications (Steam, Discord, Opera, Edge, Viber, etc.)
playing audio into each Virtual Input endpoint via cached Core Audio COM interfaces
and lightweight Win32 process-name lookup (560 ms -> < 1 ms per poll!).
"""

import ctypes
from ctypes import wintypes
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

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
    HAS_PYCAW = True
except Exception:
    HAS_PYCAW = False

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_OpenProcess = _k32.OpenProcess
_OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_OpenProcess.restype = wintypes.HANDLE
_QueryFullProcessImageNameW = _k32.QueryFullProcessImageNameW
_QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
_QueryFullProcessImageNameW.restype = wintypes.BOOL
_CloseHandle = _k32.CloseHandle
_CloseHandle.argtypes = [wintypes.HANDLE]
_CloseHandle.restype = wintypes.BOOL


def _fast_process_name(pid: int) -> str:
    h = _OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return ""
    try:
        buf_len = wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(512)
        if _QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(buf_len)):
            return os.path.basename(buf.value)
        return ""
    finally:
        _CloseHandle(h)


def _clean_endpoint_name(dev_name: Optional[str]) -> str:
    if not dev_name:
        return ""
    s = dev_name.replace(" [Loopback]", "").strip()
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
    """Thread-safe cached Windows Core Audio per-endpoint session controller."""

    def __init__(self):
        self._lock = threading.Lock()
        self._mgr_cache: Dict[str, Any] = {}       # clean_lower_name -> IAudioSessionManager2
        self._pid_cache: Dict[int, Tuple[float, str]] = {}  # pid -> (ts, exe_name)
        self._last_full_scan: float = 0.0
        self._my_pid = os.getpid()

    def invalidate_cache(self):
        with self._lock:
            self._mgr_cache.clear()
            self._last_full_scan = 0.0

    def _get_proc_name_cached(self, pid: int, now_m: float) -> str:
        entry = self._pid_cache.get(pid)
        if entry is not None and (now_m - entry[0]) < 15.0:
            return entry[1]
        name = _fast_process_name(pid) or f"PID {pid}"
        self._pid_cache[pid] = (now_m, name)
        if len(self._pid_cache) > 256:
            cutoff = now_m - 30.0
            self._pid_cache = {k: v for k, v in self._pid_cache.items() if v[0] >= cutoff}
        return name

    def _ensure_mgrs_unlocked(self, clean_names: List[str]):
        missing = [c for c in clean_names if c and c not in self._mgr_cache]
        now_m = time.monotonic()
        if not missing:
            return
        # Throttle full device re-enumeration if an endpoint simply isn't plugged in
        if self._last_full_scan > 0.0 and (now_m - self._last_full_scan) < 8.0:
            return
        self._last_full_scan = now_m
        devices = AudioUtilities.GetAllDevices(
            data_flow=EDataFlow.eRender.value,
            device_state=DEVICE_STATE.ACTIVE.value,
        )
        enumerator = AudioUtilities.GetDeviceEnumerator()
        for clean in missing:
            pat = re.compile(rf"(?<![a-z0-9]){re.escape(clean)}(?![a-z0-9])")
            for dev in devices:
                fname = (dev.FriendlyName or "").strip().lower()
                if fname == clean or pat.search(fname):
                    try:
                        imm = enumerator.GetDevice(dev.id)
                        mgr = imm.Activate(IAudioSessionManager2._iid_, CLSCTX_ALL, None).QueryInterface(IAudioSessionManager2)
                        self._mgr_cache[clean] = mgr
                    except Exception:
                        pass
                    break

    def _read_sessions_from_mgr(self, mgr, max_items: int, now_m: float) -> List[Dict]:
        enum = mgr.GetSessionEnumerator()
        count = enum.GetCount()
        seen_names: Dict[str, Dict] = {}
        for i in range(count):
            try:
                ctl = enum.GetSession(i)
                ctl2 = ctl.QueryInterface(IAudioSessionControl2)
                pid = int(ctl2.GetProcessId())
                if pid <= 0 or pid == self._my_pid:
                    continue
                raw_name = self._get_proc_name_cached(pid, now_m)
                low = raw_name.lower()
                if "openmixer" in low or "voicemeeter" in low:
                    continue
                pretty = _pretty_process_name(raw_name)
                if pretty not in seen_names:
                    vol_ctl = ctl.QueryInterface(ISimpleAudioVolume)
                    seen_names[pretty] = {
                        "pid": pid,
                        "proc_name": raw_name,
                        "name": pretty,
                        "volume": float(vol_ctl.GetMasterVolume()),
                        "mute": bool(vol_ctl.GetMute()),
                    }
                    if len(seen_names) >= max_items:
                        break
            except Exception:
                continue
        return list(seen_names.values())

    def get_apps_for_endpoints(self, endpoint_map: Dict[int, Optional[str]], max_items: int = 4) -> Dict[int, List[Dict]]:
        """Batched cached Core Audio query for multiple strip endpoints in ONE CoInitialize call."""
        result: Dict[int, List[Dict]] = {k: [] for k in endpoint_map}
        if not HAS_PYCAW or not endpoint_map:
            return result
        with self._lock:
            com_init = False
            try:
                comtypes.CoInitialize()
                com_init = True
                clean_map = {k: _clean_endpoint_name(v).lower() for k, v in endpoint_map.items()}
                self._ensure_mgrs_unlocked([c for c in clean_map.values() if c])
                now_m = time.monotonic()
                for k, clean in clean_map.items():
                    if not clean:
                        continue
                    mgr = self._mgr_cache.get(clean)
                    if mgr is None:
                        continue
                    try:
                        result[k] = self._read_sessions_from_mgr(mgr, max_items, now_m)
                    except Exception:
                        # Endpoint likely invalidated/unplugged; drop cache entry so next cycle re-binds
                        self._mgr_cache.pop(clean, None)
                        self._last_full_scan = 0.0
                        result[k] = []
                return result
            except Exception:
                return result
            finally:
                if com_init:
                    try:
                        comtypes.CoUninitialize()
                    except Exception:
                        pass

    def get_apps_for_endpoint(self, device_name: Optional[str], max_items: int = 4) -> List[Dict]:
        """Single-endpoint convenience wrapper backed by the cached COM pool."""
        return self.get_apps_for_endpoints({0: device_name}, max_items=max_items).get(0, [])

    def set_app_volume(self, device_name: Optional[str], proc_name: str, volume: float) -> bool:
        if not HAS_PYCAW or not device_name:
            return False
        volume = max(0.0, min(1.0, float(volume)))
        clean = _clean_endpoint_name(device_name).lower()
        with self._lock:
            com_init = False
            try:
                comtypes.CoInitialize()
                com_init = True
                self._ensure_mgrs_unlocked([clean])
                mgr = self._mgr_cache.get(clean)
                if mgr is None:
                    return False
                enum = mgr.GetSessionEnumerator()
                updated = False
                now_m = time.monotonic()
                for i in range(enum.GetCount()):
                    try:
                        ctl = enum.GetSession(i)
                        ctl2 = ctl.QueryInterface(IAudioSessionControl2)
                        pid = int(ctl2.GetProcessId())
                        if pid > 0 and self._get_proc_name_cached(pid, now_m).lower() == proc_name.lower():
                            ctl.QueryInterface(ISimpleAudioVolume).SetMasterVolume(volume, None)
                            updated = True
                    except Exception:
                        continue
                return updated
            except Exception:
                self._mgr_cache.pop(clean, None)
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
        clean = _clean_endpoint_name(device_name).lower()
        with self._lock:
            com_init = False
            try:
                comtypes.CoInitialize()
                com_init = True
                self._ensure_mgrs_unlocked([clean])
                mgr = self._mgr_cache.get(clean)
                if mgr is None:
                    return False
                enum = mgr.GetSessionEnumerator()
                updated = False
                now_m = time.monotonic()
                for i in range(enum.GetCount()):
                    try:
                        ctl = enum.GetSession(i)
                        ctl2 = ctl.QueryInterface(IAudioSessionControl2)
                        pid = int(ctl2.GetProcessId())
                        if pid > 0 and self._get_proc_name_cached(pid, now_m).lower() == proc_name.lower():
                            ctl.QueryInterface(ISimpleAudioVolume).SetMute(1 if muted else 0, None)
                            updated = True
                    except Exception:
                        continue
                return updated
            except Exception:
                self._mgr_cache.pop(clean, None)
                return False
            finally:
                if com_init:
                    try:
                        comtypes.CoUninitialize()
                    except Exception:
                        pass
