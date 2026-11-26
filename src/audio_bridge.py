"""
OpenMixer Potato v0.6 - Low-Latency Localhost UDP Audio Bridge
Connects OpenMixer.exe directly with OpenMixerAudioService.exe (127.0.0.1:32410):
  - Receives 48 kHz stereo float32 audio captured from Windows Playback inputs:
      Port 1 -> Strip 5 (OpenMixer Input)
      Port 2 -> Strip 6 (OpenMixer Aux Input)
      Port 3 -> Strip 7 (OpenMixer VAIO3 Input)
  - Sends 48 kHz stereo float32 audio mixed for Virtual Bus Recording Mics:
      Port 4 -> Bus B1 (OpenMixer B1)
      Port 5 -> Bus B2 (OpenMixer B2)
      Port 6 -> Bus B3 (OpenMixer B3)
Zero WASAPI loopback overhead and single-direction endpoints in Windows Sound Settings.
"""

import ctypes
import socket
import struct
import threading
import time
from typing import Callable, Optional

import numpy as np

BRIDGE_ADDR = ("127.0.0.1", 32410)
MAX_CHUNK_FRAMES = 240


def ping_audio_service(timeout_sec: float = 0.45) -> Optional[int]:
    """Queries OpenMixerAudioService via OMXP; returns attached 6-bit mask or None."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(timeout_sec)
        sock.sendto(b"OMXP", BRIDGE_ADDR)
        data, _ = sock.recvfrom(64)
        if len(data) >= 6 and data[:4] == b"OMXR":
            return int(data[4])
    except OSError:
        return None
    finally:
        try:
            sock.close()
        except Exception:
            pass
    return None


class OpenMixerAudioBridge:
    """Thread-safe localhost UDP audio bridge to OpenMixerAudioService."""

    def __init__(self, on_input_audio: Optional[Callable[[int, np.ndarray], None]] = None):
        self._on_input_audio = on_input_audio
        self._cb_lock = threading.Lock()
        self._sock: Optional[socket.socket] = None
        self._tx_lock = threading.Lock()
        self._running = False
        self._rx_thread: Optional[threading.Thread] = None
        self._ka_thread: Optional[threading.Thread] = None
        self._last_pong = 0.0
        self.attached_mask = 0

    def set_input_callback(self, cb: Optional[Callable[[int, np.ndarray], None]]):
        with self._cb_lock:
            self._on_input_audio = cb

    def is_service_alive(self) -> bool:
        return (time.monotonic() - self._last_pong) < 3.5

    def start(self):
        if self._running:
            return
        self._running = True
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 262144)
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 262144)
        except OSError:
            pass
        self._sock.bind(("127.0.0.1", 0))
        self._sock.settimeout(0.25)

        self._rx_thread = threading.Thread(target=self._rx_loop, name="OMX-Bridge-RX", daemon=True)
        self._ka_thread = threading.Thread(target=self._keepalive_loop, name="OMX-Bridge-KA", daemon=True)
        self._rx_thread.start()
        self._ka_thread.start()

    def stop(self):
        self._running = False
        s = self._sock
        self._sock = None
        if s is not None:
            try:
                s.close()
            except Exception:
                pass
        if self._rx_thread:
            self._rx_thread.join(timeout=0.6)
            self._rx_thread = None
        if self._ka_thread:
            self._ka_thread.join(timeout=0.6)
            self._ka_thread = None

    def _keepalive_loop(self):
        while self._running:
            s = self._sock
            if s is not None:
                try:
                    with self._tx_lock:
                        s.sendto(b"OMXS", BRIDGE_ADDR)
                        s.sendto(b"OMXP", BRIDGE_ADDR)
                except OSError:
                    pass
            for _ in range(9):
                if not self._running:
                    return
                time.sleep(0.1)

    def _rx_loop(self):
        try:
            k32 = ctypes.windll.kernel32
            k32.SetThreadPriority(k32.GetCurrentThread(), 1)  # THREAD_PRIORITY_ABOVE_NORMAL
        except Exception:
            pass
        while self._running:
            s = self._sock
            if s is None:
                break
            try:
                pkt, _ = s.recvfrom(8192)
            except socket.timeout:
                continue
            except OSError:
                break

            if len(pkt) < 6 or pkt[:3] != b"OMX":
                continue

            kind = pkt[3]
            if kind == ord("R"):
                self.attached_mask = int(pkt[4])
                self._last_pong = time.monotonic()
            elif kind == ord("I") and len(pkt) >= 7:
                port_id = int(pkt[4])
                frames = struct.unpack_from("<H", pkt, 5)[0]
                need = 7 + frames * 8
                if frames > 0 and len(pkt) >= need:
                    arr = np.frombuffer(pkt, dtype=np.float32, count=frames * 2, offset=7).reshape(frames, 2).copy()
                    with self._cb_lock:
                        cb = self._on_input_audio
                    if cb is not None:
                        try:
                            cb(port_id, arr)
                        except Exception:
                            pass

    def send_bus_audio(self, bus_port_id: int, stereo_float32: np.ndarray):
        """Sends float32 stereo frames for bus_port_id (4=B1, 5=B2, 6=B3)."""
        s = self._sock
        if not self._running or s is None or bus_port_id not in (4, 5, 6):
            return
        total = len(stereo_float32)
        if total <= 0:
            return
        if stereo_float32.dtype != np.float32:
            stereo_float32 = stereo_float32.astype(np.float32, copy=False)

        off = 0
        while off < total:
            chunk = stereo_float32[off: off + MAX_CHUNK_FRAMES]
            n = len(chunk)
            pkt = b"OMXO" + bytes([bus_port_id]) + struct.pack("<H", n) + np.ascontiguousarray(chunk, dtype=np.float32).tobytes()
            try:
                with self._tx_lock:
                    s.sendto(pkt, BRIDGE_ADDR)
            except OSError:
                break
            off += n
