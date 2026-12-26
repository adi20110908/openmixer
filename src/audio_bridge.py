"""
OpenMixer Potato v0.14 - Zero-Socket Shared Memory Audio Bridge
Connects OpenMixer.exe directly with OpenMixerAudioService.exe via Windows Shared Memory
(Global\\OpenMixerAudioShm_v1, fallback Local\\OpenMixerAudioShm_v1):
  - Zero UDP sockets, zero loopback network traffic, zero kernel socket overhead.
  - Receives 48 kHz stereo float32 audio captured from Windows Playback inputs:
      Slot 0 (Port 1) -> Strip 5 (OpenMixer Input)
      Slot 1 (Port 2) -> Strip 6 (OpenMixer Aux Input)
      Slot 2 (Port 3) -> Strip 7 (OpenMixer VAIO3 Input)
  - Sends 48 kHz stereo float32 audio mixed for Virtual Bus Recording Mics:
      Slot 3 (Port 4) -> Bus B1 (OpenMixer B1)
      Slot 4 (Port 5) -> Bus B2 (OpenMixer B2)
      Slot 5 (Port 6) -> Bus B3 (OpenMixer B3)
"""

import ctypes
from ctypes import wintypes
import threading
import time
from typing import Callable, Optional

import numpy as np

SHM_MAGIC = 0x31584D4F  # "OMX1"
SHM_VERSION = 1
RING_CAP_FRAMES = 32768
CHANNELS = 2
SLOT_COUNT = 6
SLOT_HDR_BYTES = 32
SLOT_HDRS_OFFSET = 64
RINGS_OFFSET = 256
RING_BYTES = RING_CAP_FRAMES * CHANNELS * 4  # 262144 bytes
TOTAL_BYTES = RINGS_OFFSET + SLOT_COUNT * RING_BYTES  # 1573120 bytes

GLOBAL_NAME = "Global\\OpenMixerAudioShm_v1"
LOCAL_NAME = "Local\\OpenMixerAudioShm_v1"

FILE_MAP_ALL_ACCESS = 0x000F001F
PAGE_READWRITE = 0x04
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)

_OpenFileMappingW = _k32.OpenFileMappingW
_OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
_OpenFileMappingW.restype = wintypes.HANDLE

_CreateFileMappingW = _k32.CreateFileMappingW
_CreateFileMappingW.argtypes = [
    wintypes.HANDLE,
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPCWSTR,
]
_CreateFileMappingW.restype = wintypes.HANDLE

_MapViewOfFile = _k32.MapViewOfFile
_MapViewOfFile.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_size_t,
]
_MapViewOfFile.restype = ctypes.c_void_p

_UnmapViewOfFile = _k32.UnmapViewOfFile
_UnmapViewOfFile.argtypes = [ctypes.c_void_p]
_UnmapViewOfFile.restype = wintypes.BOOL

_CloseHandle = _k32.CloseHandle
_CloseHandle.argtypes = [wintypes.HANDLE]
_CloseHandle.restype = wintypes.BOOL


def _now_ms() -> int:
    return int(time.time() * 1000.0)


def _map_shm(custom_name: Optional[str] = None, create_if_missing: bool = False):
    """Opens (and optionally creates for tests) the OpenMixer SHM region."""
    names = (custom_name,) if custom_name else (GLOBAL_NAME, LOCAL_NAME)
    h_map = None
    for name in names:
        h = _OpenFileMappingW(FILE_MAP_ALL_ACCESS, False, name)
        if h:
            h_map = h
            break
    if not h_map and create_if_missing:
        target = custom_name or LOCAL_NAME
        h = _CreateFileMappingW(INVALID_HANDLE_VALUE, None, PAGE_READWRITE, 0, TOTAL_BYTES, target)
        if h:
            h_map = h
    if not h_map:
        return None, None
    p_view = _MapViewOfFile(h_map, FILE_MAP_ALL_ACCESS, 0, 0, TOTAL_BYTES)
    if not p_view:
        _CloseHandle(h_map)
        return None, None
    return h_map, p_view


def _unmap_shm(h_map, p_view):
    if p_view:
        try:
            _UnmapViewOfFile(p_view)
        except Exception:
            pass
    if h_map:
        try:
            _CloseHandle(h_map)
        except Exception:
            pass


def ping_audio_service(timeout_sec: float = 0.45, shm_name: Optional[str] = None) -> Optional[int]:
    """Reads SHM header directly (0 sockets); returns attached 6-bit mask if service heartbeat is fresh, else None."""
    _ = timeout_sec
    h_map, p_view = _map_shm(custom_name=shm_name, create_if_missing=False)
    if not h_map or not p_view:
        return None
    try:
        magic = ctypes.c_uint32.from_address(p_view).value
        if magic != SHM_MAGIC:
            return None
        svc_hb = ctypes.c_int64.from_address(p_view + 24).value
        if svc_hb <= 0 or abs(_now_ms() - svc_hb) > 5000:
            return None
        return int(ctypes.c_uint32.from_address(p_view + 16).value) & 0x3F
    except Exception:
        return None
    finally:
        _unmap_shm(h_map, p_view)


class OpenMixerAudioBridge:
    """
    Thread-safe zero-socket Windows Shared Memory bridge to OpenMixerAudioService.
    - When `on_input_audio` is None (default in AudioEngine), NO background thread is spawned:
      AudioEngine._mix_loop pulls slots 1..3 directly via `drain_input_audio()`.
    - When `on_input_audio` is set (e.g. by port_verifier.py), a lightweight 10ms callback thread
      is started and stopped cleanly when cleared.
    """

    def __init__(
        self,
        on_input_audio: Optional[Callable[[int, np.ndarray], None]] = None,
        shm_name: Optional[str] = None,
        create_if_missing: bool = False,
    ):
        self._on_input_audio = on_input_audio
        self._shm_name = shm_name
        self._create_if_missing = create_if_missing
        self._cb_lock = threading.Lock()
        self._shm_lock = threading.Lock()
        self._slot_locks = [threading.Lock() for _ in range(SLOT_COUNT)]

        self._h_map = None
        self._p_view = None
        self._buf_view: Optional[np.ndarray] = None
        self._rings: list[np.ndarray] = []

        self._running = False
        self._poll_thread: Optional[threading.Thread] = None
        self._last_reconnect_try = 0.0
        self._last_svc_hb_ms = 0
        self._last_alive_mono = 0.0
        self.attached_mask = 0

    def _connect_unlocked(self) -> bool:
        if self._p_view is not None:
            return True
        now_m = time.monotonic()
        if (now_m - self._last_reconnect_try) < 1.0:
            return False
        self._last_reconnect_try = now_m

        h_map, p_view = _map_shm(custom_name=self._shm_name, create_if_missing=self._create_if_missing)
        if not h_map or not p_view:
            return False

        if self._create_if_missing:
            # Initialize header if freshly created in standalone test mode
            if ctypes.c_uint32.from_address(p_view).value != SHM_MAGIC:
                ctypes.memset(p_view, 0, RINGS_OFFSET)
                ctypes.c_uint32.from_address(p_view).value = SHM_MAGIC
                ctypes.c_uint32.from_address(p_view + 4).value = SHM_VERSION
                ctypes.c_uint32.from_address(p_view + 8).value = RING_CAP_FRAMES
                ctypes.c_uint32.from_address(p_view + 12).value = CHANNELS
                ctypes.c_int64.from_address(p_view + 24).value = _now_ms()

        raw_buf = (ctypes.c_ubyte * TOTAL_BYTES).from_address(p_view)
        arr_u8 = np.frombuffer(raw_buf, dtype=np.uint8)
        rings = []
        for s in range(SLOT_COUNT):
            off = RINGS_OFFSET + s * RING_BYTES
            rings.append(np.frombuffer(arr_u8, dtype=np.float32, count=RING_CAP_FRAMES * CHANNELS, offset=off).reshape(RING_CAP_FRAMES, CHANNELS))

        self._h_map = h_map
        self._p_view = p_view
        self._buf_view = arr_u8
        self._rings = rings
        self._refresh_status_unlocked()
        return True

    def _disconnect_unlocked(self):
        self._rings = []
        self._buf_view = None
        h_map, p_view = self._h_map, self._p_view
        self._h_map = None
        self._p_view = None
        _unmap_shm(h_map, p_view)

    def _refresh_status_unlocked(self):
        p = self._p_view
        if p is None:
            return
        magic = ctypes.c_uint32.from_address(p).value
        if magic != SHM_MAGIC:
            self._disconnect_unlocked()
            return
        now = _now_ms()
        ctypes.c_int64.from_address(p + 32).value = now  # client heartbeat
        svc_hb = ctypes.c_int64.from_address(p + 24).value
        self._last_svc_hb_ms = svc_hb
        self.attached_mask = int(ctypes.c_uint32.from_address(p + 16).value) & 0x3F
        if svc_hb > 0 and abs(now - svc_hb) < 5000:
            self._last_alive_mono = time.monotonic()

    def refresh_status(self):
        """Lightweight zero-syscall status & heartbeat refresh (call ~2 Hz from mix loop)."""
        with self._shm_lock:
            if self._p_view is None:
                self._connect_unlocked()
            else:
                self._refresh_status_unlocked()

    def set_input_callback(self, cb: Optional[Callable[[int, np.ndarray], None]]):
        with self._cb_lock:
            self._on_input_audio = cb
        if cb is not None and self._running:
            self._ensure_poll_thread()

    def _ensure_poll_thread(self):
        if self._poll_thread is not None and self._poll_thread.is_alive():
            return
        self._poll_thread = threading.Thread(target=self._cb_poll_loop, name="OMX-SHM-CB", daemon=True)
        self._poll_thread.start()

    def is_service_alive(self) -> bool:
        return (time.monotonic() - self._last_alive_mono) < 5.0

    def start(self):
        if self._running:
            return
        self._running = True
        with self._shm_lock:
            self._last_reconnect_try = 0.0
            self._connect_unlocked()
        with self._cb_lock:
            has_cb = self._on_input_audio is not None
        if has_cb:
            self._ensure_poll_thread()

    def stop(self):
        self._running = False
        if self._poll_thread is not None:
            self._poll_thread.join(timeout=0.5)
            self._poll_thread = None
        with self._shm_lock:
            if self._p_view is not None:
                try:
                    ctypes.c_int64.from_address(self._p_view + 32).value = 0
                except Exception:
                    pass
            self._disconnect_unlocked()

    def _cb_poll_loop(self):
        while self._running:
            with self._cb_lock:
                cb = self._on_input_audio
            if cb is None:
                return
            for pid in (1, 2, 3):
                chunk = self.drain_input_audio(pid)
                if chunk is not None and len(chunk) > 0:
                    try:
                        cb(pid, chunk)
                    except Exception:
                        pass
            time.sleep(0.01)

    def drain_input_audio(self, port_id: int, max_frames: int = 4096) -> Optional[np.ndarray]:
        """Reads queued float32 stereo frames for input port_id (1=Input, 2=Aux, 3=VAIO3) directly from SHM."""
        if not self._running or port_id not in (1, 2, 3):
            return None
        p = self._p_view
        if p is None:
            return None
        slot = port_id - 1
        hdr_off = SLOT_HDRS_OFFSET + slot * SLOT_HDR_BYTES
        ring = self._rings[slot] if slot < len(self._rings) else None
        if ring is None:
            return None

        with self._slot_locks[slot]:
            if self._p_view is not p:
                return None
            w = ctypes.c_int64.from_address(p + hdr_off).value
            r = ctypes.c_int64.from_address(p + hdr_off + 8).value
            avail = w - r
            if avail <= 0:
                return None
            if avail > 6144:
                # Snap forward so latency never builds up after sleep/stall
                r = w - 1440
                avail = 1440
            take = min(avail, max_frames)
            idx = r & (RING_CAP_FRAMES - 1)
            end = idx + take
            if end <= RING_CAP_FRAMES:
                out = ring[idx:end].copy()
            else:
                first = RING_CAP_FRAMES - idx
                out = np.empty((take, CHANNELS), dtype=np.float32)
                out[:first] = ring[idx:]
                out[first:] = ring[: take - first]
            ctypes.c_int64.from_address(p + hdr_off + 8).value = r + take
            return out

    def send_bus_audio(self, bus_port_id: int, stereo_float32: np.ndarray):
        """Writes float32 stereo frames for bus_port_id (4=B1, 5=B2, 6=B3) directly into SHM ring."""
        if not self._running or bus_port_id not in (4, 5, 6):
            return
        p = self._p_view
        if p is None:
            return
        frames = len(stereo_float32)
        if frames <= 0:
            return
        if stereo_float32.dtype != np.float32:
            stereo_float32 = stereo_float32.astype(np.float32, copy=False)

        slot = bus_port_id - 1
        hdr_off = SLOT_HDRS_OFFSET + slot * SLOT_HDR_BYTES
        ring = self._rings[slot] if slot < len(self._rings) else None
        if ring is None:
            return

        with self._slot_locks[slot]:
            if self._p_view is not p:
                return
            w = ctypes.c_int64.from_address(p + hdr_off).value
            if frames >= RING_CAP_FRAMES - 16:
                stereo_float32 = stereo_float32[-1920:]
                frames = len(stereo_float32)
            idx = w & (RING_CAP_FRAMES - 1)
            end = idx + frames
            if end <= RING_CAP_FRAMES:
                ring[idx:end] = stereo_float32
            else:
                first = RING_CAP_FRAMES - idx
                ring[idx:] = stereo_float32[:first]
                ring[: frames - first] = stereo_float32[first:]
            ctypes.c_int64.from_address(p + hdr_off).value = w + frames
            ctypes.c_uint32.from_address(p + hdr_off + 16).value = 1
