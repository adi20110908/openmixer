"""
OpenMixer Potato - Full Real-Time Multi-Device Audio Engine
Includes:
- WASAPI + WASAPI Loopback capture via PyAudioWPatch
- Automatic sample-rate adaptation (44.1kHz <-> 48kHz)
- Per-strip IntelliPan (Color/Position/Mod), Comp, Gate, Denoiser, 6-Band/3-Band EQ, Karaoke
- Global Stereo Reverb, Stereo Ping-Pong Delay, and External FX 1 & 2 Send/Return buses
- Integrated Cassette Deck WAV Player & Live Bus WAV Recorder
- Per-Bus Channel Modes, Mono, 6-Band Master EQ, Limiter, and Broadcast PPM Metering
- Real VBAN UDP Network Audio Streamer (28-byte VBAN PCM16 protocol)
"""

import ctypes
from ctypes import wintypes
import math
import os
import struct
import socket
import time
import wave
import datetime
import threading
import numpy as np
import pyaudiowpatch as pa
from typing import Dict, List, Optional, Tuple, Any
from state_manager import StateManager, TOTAL_STRIPS, TOTAL_BUSES, EQ_FREQS
from audio_bridge import OpenMixerAudioBridge
from virtual_ports import OPENMIXER_VIRTUAL_CABLES, get_virtual_port_meta


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_GetCurrentProcess = _k32.GetCurrentProcess
_GetCurrentProcess.argtypes = []
_GetCurrentProcess.restype = wintypes.HANDLE
_SetPriorityClass = _k32.SetPriorityClass
_SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_SetPriorityClass.restype = wintypes.BOOL
_GetCurrentThread = _k32.GetCurrentThread
_GetCurrentThread.argtypes = []
_GetCurrentThread.restype = wintypes.HANDLE
_SetThreadPriority = _k32.SetThreadPriority
_SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
_SetThreadPriority.restype = wintypes.BOOL

try:
    _avrt = ctypes.WinDLL("avrt", use_last_error=True)
    _AvSetMmThreadCharacteristicsW = _avrt.AvSetMmThreadCharacteristicsW
    _AvSetMmThreadCharacteristicsW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    _AvSetMmThreadCharacteristicsW.restype = wintypes.HANDLE
    _AvSetMmThreadPriority = _avrt.AvSetMmThreadPriority
    _AvSetMmThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
    _AvSetMmThreadPriority.restype = wintypes.BOOL
    _AvRevertMmThreadCharacteristics = _avrt.AvRevertMmThreadCharacteristics
    _AvRevertMmThreadCharacteristics.argtypes = [wintypes.HANDLE]
    _AvRevertMmThreadCharacteristics.restype = wintypes.BOOL
except Exception:
    _AvSetMmThreadCharacteristicsW = None
    _AvSetMmThreadPriority = None
    _AvRevertMmThreadCharacteristics = None


def _set_process_high_priority():
    try:
        # HIGH_PRIORITY_CLASS (0x80) keeps audio responsive even under 100% CPU load
        _SetPriorityClass(_GetCurrentProcess(), 0x00000080)
    except Exception:
        pass


def _enter_pro_audio_thread():
    avrt_handle = None
    try:
        if not _SetThreadPriority(_GetCurrentThread(), 15):  # THREAD_PRIORITY_TIME_CRITICAL
            _SetThreadPriority(_GetCurrentThread(), 2)      # THREAD_PRIORITY_HIGHEST
    except Exception:
        pass
    try:
        if _AvSetMmThreadCharacteristicsW is not None:
            task_idx = wintypes.DWORD(0)
            h = _AvSetMmThreadCharacteristicsW("Pro Audio", ctypes.byref(task_idx))
            if h:
                avrt_handle = h
                if _AvSetMmThreadPriority is not None:
                    _AvSetMmThreadPriority(h, 2)  # AVRT_PRIORITY_CRITICAL
    except Exception:
        avrt_handle = None
    return avrt_handle


def _leave_pro_audio_thread(avrt_handle):
    if avrt_handle and _AvRevertMmThreadCharacteristics is not None:
        try:
            _AvRevertMmThreadCharacteristics(avrt_handle)
        except Exception:
            pass


def resample_stereo(data: np.ndarray, target_frames: int) -> np.ndarray:
    src_frames = len(data)
    if src_frames == target_frames or src_frames == 0:
        return data
    x_old = np.linspace(0.0, 1.0, src_frames, endpoint=False)
    x_new = np.linspace(0.0, 1.0, target_frames, endpoint=False)
    out = np.empty((target_frames, 2), dtype=np.float32)
    out[:, 0] = np.interp(x_new, x_old, data[:, 0])
    out[:, 1] = np.interp(x_new, x_old, data[:, 1])
    return out


class FastRingBuffer:
    """
    Continuous drift-free jitter buffer with prefill cushion, click-free fades,
    and proportional fractional-phase clock-drift tracking (mini-ASRC).
    """

    def __init__(self, capacity: int = 32768, channels: int = 2, target_fill: int = 1440):
        self.capacity = int(capacity)
        self.channels = int(channels)
        self.target_fill = int(target_fill)
        self.buffer = np.zeros((self.capacity, self.channels), dtype=np.float32)
        self.head: int = 0
        self.read_pos: float = 0.0
        self.primed: bool = False
        self.avg_fill: float = float(self.target_fill)
        self._last_sample = np.zeros(self.channels, dtype=np.float32)
        self.underruns: int = 0
        self.overflow_resets: int = 0
        self.lock = threading.Lock()

    def clear(self):
        with self.lock:
            self.head = 0
            self.read_pos = 0.0
            self.primed = False
            self.avg_fill = float(self.target_fill)
            self._last_sample.fill(0.0)
            self.buffer.fill(0.0)

    def write(self, data: np.ndarray) -> int:
        frames = len(data)
        if frames == 0:
            return 0
        if data.dtype != np.float32:
            data = data.astype(np.float32, copy=False)
        if frames >= self.capacity - 16:
            data = data[-(self.capacity // 4):]
            frames = len(data)
        with self.lock:
            avail = self.head - self.read_pos
            if avail + frames > self.capacity - 16:
                self.read_pos = float(self.head - self.target_fill)
                self.avg_fill = float(self.target_fill)
                self.overflow_resets += 1

            idx = self.head % self.capacity
            end = idx + frames
            if end <= self.capacity:
                self.buffer[idx:end] = data
            else:
                c1 = self.capacity - idx
                c2 = frames - c1
                self.buffer[idx:] = data[:c1]
                self.buffer[:c2] = data[c1:]
            self.head += frames
        return frames

    def read(self, frames: int) -> np.ndarray:
        if frames <= 0:
            return np.zeros((0, self.channels), dtype=np.float32)
        with self.lock:
            avail = float(self.head) - self.read_pos
            need_fade_in = False

            if not self.primed:
                if avail < float(self.target_fill):
                    return np.zeros((frames, self.channels), dtype=np.float32)
                if avail > float(self.target_fill * 3):
                    self.read_pos = float(self.head - self.target_fill)
                    avail = float(self.target_fill)
                self.primed = True
                self.avg_fill = avail
                need_fade_in = True

            if avail > 6144.0:
                self.read_pos = float(self.head - self.target_fill)
                avail = float(self.target_fill)
                self.avg_fill = avail
                self.overflow_resets += 1
                need_fade_in = True

            self.avg_fill = 0.99 * self.avg_fill + 0.01 * avail
            err = self.avg_fill - float(self.target_fill)
            deadband = 240.0
            if abs(err) <= deadband:
                rate = 1.0
            else:
                eff_err = err - math.copysign(deadband, err)
                adj = max(-0.005, min(0.005, eff_err / 100000.0))
                rate = 1.0 + adj

            # True starvation (stream paused / stopped): smooth micro fade-out to zero (zero click)
            if avail < (frames * rate + 2.0):
                out = np.zeros((frames, self.channels), dtype=np.float32)
                avail_int = max(0, int(math.floor(avail)))
                take = min(frames, avail_int)
                if take > 0:
                    start_i = int(math.floor(self.read_pos))
                    s0 = start_i % self.capacity
                    s1 = s0 + take
                    if s1 <= self.capacity:
                        out[:take] = self.buffer[s0:s1]
                    else:
                        c1 = self.capacity - s0
                        out[:c1] = self.buffer[s0:]
                        out[c1:take] = self.buffer[: take - c1]
                    fade_n = min(32, take)
                    ramp = np.linspace(1.0, 0.0, fade_n, dtype=np.float32)[:, np.newaxis]
                    out[take - fade_n: take] *= ramp
                elif float(np.max(np.abs(self._last_sample))) > 1e-6:
                    fade_n = min(32, frames)
                    ramp = np.linspace(1.0, 0.0, fade_n, dtype=np.float32)[:, np.newaxis]
                    out[:fade_n] = self._last_sample * ramp
                self.primed = False
                self.read_pos = float(self.head)
                self.avg_fill = float(self.target_fill)
                self._last_sample.fill(0.0)
                self.underruns += 1
                return out

            # Exact bit-transparent fast path when no clock drift correction is needed
            frac_err = abs(self.read_pos - round(self.read_pos))
            if rate == 1.0 and frac_err < 1e-6:
                r_int = int(round(self.read_pos))
                idx = r_int % self.capacity
                end = idx + frames
                if end <= self.capacity:
                    out = self.buffer[idx:end].copy()
                else:
                    out = np.empty((frames, self.channels), dtype=np.float32)
                    c1 = self.capacity - idx
                    out[:c1] = self.buffer[idx:]
                    out[c1:] = self.buffer[: frames - c1]
                self.read_pos = float(r_int + frames)
            else:
                # Continuous fractional-phase linear interpolation (no phase discontinuity)
                positions = self.read_pos + np.arange(frames, dtype=np.float64) * rate
                idx0 = np.floor(positions).astype(np.int64)
                frac = (positions - idx0).astype(np.float32)[:, np.newaxis]
                i0 = idx0 % self.capacity
                i1 = (idx0 + 1) % self.capacity
                out = self.buffer[i0] * (1.0 - frac) + self.buffer[i1] * frac
                self.read_pos += frames * rate

            if need_fade_in:
                fade_n = min(32, frames)
                ramp = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)[:, np.newaxis]
                out[:fade_n] *= ramp

            self._last_sample[:] = out[-1]
            return out


class BiquadFilterPy:
    """Direct Form II Transposed stereo biquad with vectorized LTI block convolution (GIL-free)."""
    def __init__(self, mode: str, freq: float, q: float = 0.707):
        self.mode = mode
        self.freq = freq
        self.q = q
        self.last_gain_db = -999.0 if mode == "high_pass" else 0.0
        self.active = False
        self.b0, self.b1, self.b2 = 1.0, 0.0, 0.0
        self.a1, self.a2 = 0.0, 0.0
        self.z1_l = self.z2_l = self.z1_r = self.z2_r = 0.0
        self._lti_n: int = 0
        self._lti_dirty: bool = True
        self._h: Optional[np.ndarray] = None
        self._hz1: Optional[np.ndarray] = None
        self._hz2: Optional[np.ndarray] = None

    def reset(self):
        self.z1_l = self.z2_l = self.z1_r = self.z2_r = 0.0

    def _rebuild_lti(self, n: int):
        b0, b1, b2, a1, a2 = self.b0, self.b1, self.b2, self.a1, self.a2
        h = np.empty(n, dtype=np.float64)
        z1 = z2 = 0.0
        for i in range(n):
            x = 1.0 if i == 0 else 0.0
            y = b0 * x + z1
            z1 = b1 * x - a1 * y + z2
            z2 = b2 * x - a2 * y
            h[i] = y

        hz1 = np.empty(n, dtype=np.float64)
        z1, z2 = 1.0, 0.0
        for i in range(n):
            y = z1
            z1 = -a1 * y + z2
            z2 = -a2 * y
            hz1[i] = y

        hz2 = np.empty(n, dtype=np.float64)
        z1, z2 = 0.0, 1.0
        for i in range(n):
            y = z1
            z1 = -a1 * y + z2
            z2 = -a2 * y
            hz2[i] = y

        self._h = h.astype(np.float32)
        self._hz1 = hz1.astype(np.float32)
        self._hz2 = hz2.astype(np.float32)
        self._lti_n = n
        self._lti_dirty = False

    def update(self, sr: float, gain_db: float):
        if self.mode != "high_pass" and abs(gain_db - self.last_gain_db) < 0.02:
            return
        if self.mode == "high_pass" and self.active:
            return
        self.last_gain_db = gain_db
        if self.mode != "high_pass" and abs(gain_db) < 0.05:
            self.active = False
            self.b0, self.b1, self.b2, self.a1, self.a2 = 1.0, 0.0, 0.0, 0.0, 0.0
            self._lti_dirty = True
            return

        omega = 2.0 * np.pi * (self.freq / sr)
        sn = np.sin(omega)
        cs = np.cos(omega)
        alpha = sn / (2.0 * self.q)
        A = 10.0 ** (gain_db / 40.0)
        two_sqrt = 2.0 * np.sqrt(max(A, 1e-6)) * alpha

        if self.mode == "high_pass":
            b0 = (1.0 + cs) * 0.5
            b1 = -(1.0 + cs)
            b2 = (1.0 + cs) * 0.5
            a0 = 1.0 + alpha
            a1 = -2.0 * cs
            a2 = 1.0 - alpha
        elif self.mode == "peaking":
            b0 = 1.0 + alpha * A
            b1 = -2.0 * cs
            b2 = 1.0 - alpha * A
            a0 = 1.0 + alpha / A
            a1 = -2.0 * cs
            a2 = 1.0 - alpha / A
        elif self.mode == "low_shelf":
            b0 = A * ((A + 1.0) - (A - 1.0) * cs + two_sqrt)
            b1 = 2.0 * A * ((A - 1.0) - (A + 1.0) * cs)
            b2 = A * ((A + 1.0) - (A - 1.0) * cs - two_sqrt)
            a0 = (A + 1.0) + (A - 1.0) * cs + two_sqrt
            a1 = -2.0 * ((A - 1.0) + (A + 1.0) * cs)
            a2 = (A + 1.0) + (A - 1.0) * cs - two_sqrt
        elif self.mode == "high_shelf":
            b0 = A * ((A + 1.0) + (A - 1.0) * cs + two_sqrt)
            b1 = -2.0 * A * ((A - 1.0) + (A + 1.0) * cs)
            b2 = A * ((A + 1.0) + (A - 1.0) * cs - two_sqrt)
            a0 = (A + 1.0) - (A - 1.0) * cs + two_sqrt
            a1 = 2.0 * ((A - 1.0) - (A + 1.0) * cs)
            a2 = (A + 1.0) - (A - 1.0) * cs - two_sqrt
        else:
            self.active = False
            return

        inv = 1.0 / a0
        self.b0, self.b1, self.b2 = b0 * inv, b1 * inv, b2 * inv
        self.a1, self.a2 = a1 * inv, a2 * inv
        self.active = True
        self._lti_dirty = True

    def process(self, block: np.ndarray) -> np.ndarray:
        if not self.active or len(block) == 0:
            return block
        n = len(block)
        if n < 2:
            out = np.empty_like(block)
            b0, b1, b2, a1, a2 = self.b0, self.b1, self.b2, self.a1, self.a2
            in_l = float(block[0, 0])
            ol = b0 * in_l + self.z1_l
            self.z1_l = b1 * in_l - a1 * ol + self.z2_l
            self.z2_l = b2 * in_l - a2 * ol
            in_r = float(block[0, 1])
            or_ = b0 * in_r + self.z1_r
            self.z1_r = b1 * in_r - a1 * or_ + self.z2_r
            self.z2_r = b2 * in_r - a2 * or_
            out[0, 0] = ol
            out[0, 1] = or_
            return out

        if self._lti_dirty or self._lti_n != n or self._h is None:
            self._rebuild_lti(n)

        xl = block[:, 0]
        xr = block[:, 1]
        yl = np.convolve(xl, self._h)[:n] + self.z1_l * self._hz1 + self.z2_l * self._hz2
        yr = np.convolve(xr, self._h)[:n] + self.z1_r * self._hz1 + self.z2_r * self._hz2

        b1, b2, a1, a2 = self.b1, self.b2, self.a1, self.a2
        xl_1, xl_2 = float(xl[-1]), float(xl[-2])
        yl_1, yl_2 = float(yl[-1]), float(yl[-2])
        xr_1, xr_2 = float(xr[-1]), float(xr[-2])
        yr_1, yr_2 = float(yr[-1]), float(yr[-2])

        z2_l = b2 * xl_1 - a2 * yl_1
        z1_l = b1 * xl_1 - a1 * yl_1 + (b2 * xl_2 - a2 * yl_2)
        z2_r = b2 * xr_1 - a2 * yr_1
        z1_r = b1 * xr_1 - a1 * yr_1 + (b2 * xr_2 - a2 * yr_2)

        self.z1_l = 0.0 if abs(z1_l) < 1e-15 else z1_l
        self.z2_l = 0.0 if abs(z2_l) < 1e-15 else z2_l
        self.z1_r = 0.0 if abs(z1_r) < 1e-15 else z1_r
        self.z2_r = 0.0 if abs(z2_r) < 1e-15 else z2_r

        out = np.empty((n, 2), dtype=np.float32)
        out[:, 0] = yl
        out[:, 1] = yr
        return out


class StereoReverbEngine:
    """Fast vectorized multi-tap stereo feedback comb reverb (zero per-sample Python loops)."""
    def __init__(self, sample_rate: int = 48000):
        # Prime-spaced stereo delay lengths in samples (~29ms, 37ms, 43ms, 53ms)
        self.taps_l = [1423, 1777, 2089, 2557]
        self.taps_r = [1493, 1847, 2153, 2633]
        self.buf_l = [np.zeros(n, dtype=np.float32) for n in self.taps_l]
        self.buf_r = [np.zeros(n, dtype=np.float32) for n in self.taps_r]
        self.idx_l = [0] * 4
        self.idx_r = [0] * 4

    def _read_write_tap(self, buf: np.ndarray, idx: int, inp: np.ndarray, fb: float) -> Tuple[np.ndarray, int]:
        n = len(buf)
        m = len(inp)
        end = idx + m
        if end <= n:
            delayed = buf[idx:end].copy()
            buf[idx:end] = inp + delayed * fb
        else:
            c1 = n - idx
            c2 = m - c1
            delayed = np.concatenate((buf[idx:], buf[:c2]))
            mixed = inp + delayed * fb
            buf[idx:] = mixed[:c1]
            buf[:c2] = mixed[c1:]
        return delayed, (idx + m) % n

    def process(self, block: np.ndarray, room: float = 0.62, damp: float = 0.40) -> np.ndarray:
        fb = float(np.clip(0.35 + room * 0.48, 0.2, 0.86)) * (1.0 - damp * 0.18)
        in_l = block[:, 0]
        in_r = block[:, 1]
        wet_l = np.zeros_like(in_l)
        wet_r = np.zeros_like(in_r)
        for k in range(4):
            dl, self.idx_l[k] = self._read_write_tap(self.buf_l[k], self.idx_l[k], in_l, fb)
            dr, self.idx_r[k] = self._read_write_tap(self.buf_r[k], self.idx_r[k], in_r, fb)
            wet_l += dl
            wet_r += dr
        # Cross-diffuse stereo image slightly
        out = np.empty_like(block)
        out[:, 0] = (wet_l * 0.22 + wet_r * 0.08)
        out[:, 1] = (wet_r * 0.22 + wet_l * 0.08)
        return out


class StereoDelayEngine:
    """Vectorized ping-pong stereo echo delay line."""
    def __init__(self, sample_rate: int = 48000, max_sec: float = 1.5):
        self.sr = sample_rate
        self.cap = int(sample_rate * max_sec)
        self.buf_l = np.zeros(self.cap, dtype=np.float32)
        self.buf_r = np.zeros(self.cap, dtype=np.float32)
        self.pos = 0

    def process(self, block: np.ndarray, delay_ms: float = 280.0, feedback: float = 0.36) -> np.ndarray:
        m = len(block)
        d_l = int(np.clip(self.sr * (delay_ms / 1000.0), m + 1, self.cap - m - 1))
        d_r = int(np.clip(self.sr * ((delay_ms * 1.15) / 1000.0), m + 1, self.cap - m - 1))
        fb = float(np.clip(feedback, 0.0, 0.82))

        r_idx_l = (np.arange(m) + self.pos - d_l) % self.cap
        r_idx_r = (np.arange(m) + self.pos - d_r) % self.cap
        w_idx = (np.arange(m) + self.pos) % self.cap

        del_l = self.buf_l[r_idx_l].copy()
        del_r = self.buf_r[r_idx_r].copy()

        # Ping-pong cross feedback
        self.buf_l[w_idx] = block[:, 0] + del_r * fb
        self.buf_r[w_idx] = block[:, 1] + del_l * fb
        self.pos = (self.pos + m) % self.cap

        out = np.empty_like(block)
        out[:, 0] = del_l
        out[:, 1] = del_r
        return out


class CassetteTapeDeck:
    """Integrated WAV Audio Player & Live Bus WAV Recorder (Voicemeeter Cassette Deck)."""
    def __init__(self, sample_rate: int = 48000):
        self.sr = sample_rate
        self.lock = threading.Lock()
        self.file_path: Optional[str] = None
        self.file_name: str = ""
        self.audio_data: Optional[np.ndarray] = None  # float32 (N, 2)
        self.play_pos: int = 0
        self.playing: bool = False

        self.recording: bool = False
        self.rec_wave: Optional[wave.Wave_write] = None
        self.rec_frames: int = 0
        self.rec_file_path: str = ""

    def load_wav(self, path: str) -> Tuple[bool, str]:
        try:
            with wave.open(path, "rb") as wf:
                n_ch = wf.getnchannels()
                sw = wf.getsampwidth()
                sr = wf.getframerate()
                n_frames = wf.getnframes()
                raw = wf.readframes(n_frames)

            if sw == 2:
                arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            elif sw == 1:
                arr = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
            elif sw == 4:
                arr = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
            elif sw == 3:
                # 24-bit PCM unpack
                b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
                padded = np.zeros((len(b), 4), dtype=np.uint8)
                padded[:, 1:] = b
                arr = (padded.view(np.int32).reshape(-1).astype(np.float32) / 2147483648.0)
            else:
                return False, f"Unsupported WAV bit depth ({sw * 8}-bit)"

            arr = arr.reshape(-1, n_ch)
            if n_ch == 1:
                stereo = np.column_stack((arr[:, 0], arr[:, 0]))
            else:
                stereo = arr[:, :2].copy()

            if sr != self.sr:
                target_len = max(1, int(round(len(stereo) * self.sr / sr)))
                stereo = resample_stereo(stereo, target_len)

            with self.lock:
                self.file_path = path
                self.file_name = os.path.basename(path)
                self.audio_data = stereo
                self.play_pos = 0
                self.playing = False
            return True, self.file_name
        except Exception as e:
            return False, str(e)

    def play_toggle(self):
        with self.lock:
            if self.audio_data is None:
                return
            if self.play_pos >= len(self.audio_data):
                self.play_pos = 0
            self.playing = not self.playing

    def stop(self):
        with self.lock:
            self.playing = False
            self.play_pos = 0
            if self.recording:
                self._stop_record_unlocked()

    def seek_delta(self, seconds: float):
        with self.lock:
            if self.audio_data is None:
                return
            delta = int(seconds * self.sr)
            self.play_pos = max(0, min(len(self.audio_data) - 1, self.play_pos + delta))

    def toggle_record(self, base_dir: str) -> Tuple[bool, str]:
        with self.lock:
            if self.recording:
                path = self.rec_file_path
                self._stop_record_unlocked()
                return False, f"Saved: {os.path.basename(path)}"
            rec_dir = os.path.join(base_dir, "Recordings")
            os.makedirs(rec_dir, exist_ok=True)
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            out_path = os.path.join(rec_dir, f"OpenMixer_{ts}.wav")
            wf = wave.open(out_path, "wb")
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(self.sr)
            self.rec_wave = wf
            self.rec_file_path = out_path
            self.rec_frames = 0
            self.recording = True
            return True, os.path.basename(out_path)

    def _stop_record_unlocked(self):
        self.recording = False
        if self.rec_wave is not None:
            try:
                self.rec_wave.close()
            except Exception:
                pass
            self.rec_wave = None

    def read_play_block(self, frames: int) -> Optional[np.ndarray]:
        with self.lock:
            if not self.playing or self.audio_data is None:
                return None
            rem = len(self.audio_data) - self.play_pos
            if rem <= 0:
                self.playing = False
                self.play_pos = 0
                return None
            take = min(frames, rem)
            chunk = self.audio_data[self.play_pos: self.play_pos + take]
            self.play_pos += take
            if take < frames:
                out = np.zeros((frames, 2), dtype=np.float32)
                out[:take] = chunk
                self.playing = False
                self.play_pos = 0
                return out
            return chunk

    def write_record_block(self, block: np.ndarray):
        with self.lock:
            if not self.recording or self.rec_wave is None:
                return
            try:
                pcm = np.clip(block * 32767.0, -32768.0, 32767.0).astype(np.int16)
                self.rec_wave.writeframes(pcm.tobytes())
                self.rec_frames += len(block)
            except Exception:
                self._stop_record_unlocked()

    def get_time_str(self) -> str:
        with self.lock:
            if self.recording:
                sec = int(self.rec_frames / self.sr)
            else:
                sec = int(self.play_pos / self.sr)
            return f"{sec // 60:02d}:{sec % 60:02d}"

    def get_progress(self) -> float:
        with self.lock:
            if self.recording:
                return 1.0
            if self.audio_data is None or len(self.audio_data) == 0:
                return 0.0
            return min(1.0, self.play_pos / float(len(self.audio_data)))


class VbanSender:
    """Real VBAN UDP Audio Protocol Sender (28-byte VBAN header + PCM16 stereo)."""
    def __init__(self, sample_rate: int = 48000):
        self.sr = sample_rate
        self.sock: Optional[socket.socket] = None
        self.frame_counter = 0

    def _ensure_socket(self):
        if self.sock is None:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def send_block(self, block: np.ndarray, ip: str, port: int, stream_name: str):
        try:
            self._ensure_socket()
            total = len(block)
            if total <= 0:
                return
            # VBAN max 256 samples per UDP packet (chunk cleanly for 480-frame blocks)
            sr_byte = 3  # SR index 3 = 48000 Hz in VBAN spec
            nb_channel = 1  # 2 channels (0-indexed)
            data_format = 1  # VBAN_DATATYPE_INT16
            name_bytes = stream_name.encode("ascii", errors="ignore")[:16].ljust(16, b"\x00")
            off = 0
            while off < total:
                chunk = block[off: off + 240]
                n_samples = len(chunk)
                pcm = np.clip(chunk * 32767.0, -32768.0, 32767.0).astype("<i2")
                header = struct.pack(
                    "<4sBBBB16sI",
                    b"VBAN",
                    sr_byte,
                    n_samples - 1,
                    nb_channel,
                    data_format,
                    name_bytes,
                    self.frame_counter & 0xFFFFFFFF,
                )
                self.frame_counter += 1
                self.sock.sendto(header + pcm.tobytes(), (ip, int(port)))
                off += n_samples
        except Exception:
            pass

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None


class AudioEngine:
    def __init__(self, state_mgr: StateManager, sample_rate: int = 48000, block_size: int = 480):
        self.state_mgr = state_mgr
        self.sample_rate = sample_rate
        self.block_size = block_size
        self.running = False
        self.stream_lock = threading.Lock()
        self._timer_enabled = False

        self.pa: Optional[pa.PyAudio] = None
        self.devices_cache: List[Dict[str, Any]] = []
        self.host_apis_cache: Dict[int, str] = {}
        self.wasapi_idx: Optional[int] = None

        self.in_streams: Dict[int, Any] = {}
        self.out_streams: Dict[int, Any] = {}
        self.bridge_in_strips: Dict[int, int] = {}   # strip_id -> bridge portId (1..3)
        self.bridge_out_buses: Dict[int, int] = {}   # bus_id -> bridge portId (4..6)
        # Zero-thread Shared Memory bridge: _mix_loop pulls slots 1..3 directly via drain_input_audio()
        self.bridge = OpenMixerAudioBridge(None)
        self._zero_block = np.zeros((self.block_size, 2), dtype=np.float32)
        self.strip_status: List[Tuple[str, str]] = [("disconnected", "")] * TOTAL_STRIPS
        self.bus_status: List[Tuple[str, str]] = [("disconnected", "")] * TOTAL_BUSES

        self.strip_ring_buffers = [FastRingBuffer(32768, 2, target_fill=1440) for _ in range(TOTAL_STRIPS)]
        self.bus_ring_buffers = [FastRingBuffer(32768, 2, target_fill=1440) for _ in range(TOTAL_BUSES)]
        self._prev_strip_gains = [
            (10.0 ** (s.gain_db / 20.0) if s.gain_db > -59.5 else 0.0) for s in self.state_mgr.strips
        ]
        self._prev_bus_gains = [
            (10.0 ** (b.gain_db / 20.0) if b.gain_db > -59.5 else 0.0) for b in self.state_mgr.buses
        ]

        # Telemetry
        self.strip_peaks = [[0.0, 0.0] for _ in range(TOTAL_STRIPS)]
        self.strip_rms   = [[0.0, 0.0] for _ in range(TOTAL_STRIPS)]
        self.strip_clips = [[False, False] for _ in range(TOTAL_STRIPS)]
        self.bus_peaks   = [[0.0, 0.0] for _ in range(TOTAL_BUSES)]
        self.bus_rms     = [[0.0, 0.0] for _ in range(TOTAL_BUSES)]
        self.bus_clips   = [[False, False] for _ in range(TOTAL_BUSES)]
        self.strip_clip_timers = [[0, 0] for _ in range(TOTAL_STRIPS)]
        self.bus_clip_timers   = [[0, 0] for _ in range(TOTAL_BUSES)]
        self.decay_factor = float(np.exp(-1.0 / (sample_rate * 0.280))) ** block_size

        # Per-strip dynamics states
        self.gate_gains = [1.0] * TOTAL_STRIPS
        self.gate_hold_blocks = [0] * TOTAL_STRIPS
        self.gate_attack_blk = float(np.exp(-block_size / (sample_rate * 0.004)))
        self.gate_release_blk = float(np.exp(-block_size / (sample_rate * 0.090)))

        self.denoise_gains = [1.0] * TOTAL_STRIPS
        self.denoise_hpf = [BiquadFilterPy("high_pass", 85.0, 0.707) for _ in range(TOTAL_STRIPS)]

        self.comp_envs = [-90.0] * TOTAL_STRIPS
        self.comp_attack_blk = float(np.exp(-block_size / (sample_rate * 0.010)))
        self.comp_release_blk = float(np.exp(-block_size / (sample_rate * 0.110)))

        # Per-strip IntelliPan Color EQ (Low, Mid, High) + 6-band Strip EQ
        self.strip_ip_low  = [BiquadFilterPy("low_shelf", 160.0, 0.707) for _ in range(TOTAL_STRIPS)]
        self.strip_ip_mid  = [BiquadFilterPy("peaking", 1400.0, 0.9) for _ in range(TOTAL_STRIPS)]
        self.strip_ip_high = [BiquadFilterPy("high_shelf", 5500.0, 0.707) for _ in range(TOTAL_STRIPS)]
        self.strip_eq6 = [
            [BiquadFilterPy("low_shelf" if i == 0 else ("high_shelf" if i == 5 else "peaking"), f, 1.0)
             for i, f in enumerate(EQ_FREQS)]
            for _ in range(TOTAL_STRIPS)
        ]

        # Virtual strip 3-band EQ
        self.virt_eq_low  = [BiquadFilterPy("low_shelf", 100.0, 0.707) for _ in range(TOTAL_STRIPS)]
        self.virt_eq_mid  = [BiquadFilterPy("peaking", 1000.0, 1.0) for _ in range(TOTAL_STRIPS)]
        self.virt_eq_high = [BiquadFilterPy("high_shelf", 8000.0, 0.707) for _ in range(TOTAL_STRIPS)]

        # Master bus 6-band EQ
        self.bus_eq6 = [
            [BiquadFilterPy("low_shelf" if i == 0 else ("high_shelf" if i == 5 else "peaking"), f, 1.0)
             for i, f in enumerate(EQ_FREQS)]
            for _ in range(TOTAL_BUSES)
        ]

        # Global Special FX & External FX & Tape Deck & VBAN
        self.reverb = StereoReverbEngine(sample_rate)
        self.delay = StereoDelayEngine(sample_rate)
        self.ext_fx1_delay = StereoDelayEngine(sample_rate, max_sec=0.2)
        self.tape = CassetteTapeDeck(sample_rate)
        self.vban = VbanSender(sample_rate)
        self._lfo_phase = 0.0

        self.mix_thread: Optional[threading.Thread] = None
        self._init_pyaudio()

    def _init_pyaudio(self):
        with self.stream_lock:
            if self.pa is not None:
                try:
                    self.pa.terminate()
                except Exception:
                    pass
            self.pa = pa.PyAudio()
            self.refresh_devices_unlocked()

    def refresh_devices_unlocked(self):
        self.devices_cache = []
        self.host_apis_cache = {}
        self.wasapi_idx = None
        if self.pa is None:
            return
        for h_idx in range(self.pa.get_host_api_count()):
            h_info = self.pa.get_host_api_info_by_index(h_idx)
            self.host_apis_cache[h_idx] = h_info["name"]
            if "WASAPI" in h_info["name"]:
                self.wasapi_idx = h_idx
        for d_idx in range(self.pa.get_device_count()):
            d = dict(self.pa.get_device_info_by_index(d_idx))
            d["hostApiName"] = self.host_apis_cache.get(d["hostApi"], "Unknown")
            self.devices_cache.append(d)

    def get_categorized_inputs(self) -> Dict[str, List[Dict[str, Any]]]:
        mics, loopbacks, others = [], [], []
        for d in self.devices_cache:
            if d["maxInputChannels"] <= 0:
                continue
            if not (d.get("name") or "").strip() or int(d.get("defaultSampleRate") or 0) <= 0:
                continue
            if d["hostApi"] == self.wasapi_idx:
                if d.get("isLoopbackDevice", False):
                    loopbacks.append(d)
                else:
                    mics.append(d)
            else:
                others.append(d)
        return {"mics": mics, "loopbacks": loopbacks, "others": others}

    def get_categorized_outputs(self) -> Dict[str, List[Dict[str, Any]]]:
        wasapi_outs, others = [], []
        for d in self.devices_cache:
            if d["maxOutputChannels"] <= 0:
                continue
            if not (d.get("name") or "").strip() or int(d.get("defaultSampleRate") or 0) <= 0:
                continue
            if d["hostApi"] == self.wasapi_idx:
                wasapi_outs.append(d)
            else:
                others.append(d)
        return {"wasapi": wasapi_outs, "others": others}

    def _on_bridge_input_audio(self, port_id: int, stereo: np.ndarray):
        for sid, p_id in list(self.bridge_in_strips.items()):
            if p_id == port_id:
                self.strip_ring_buffers[sid].write(stereo)

    def get_openmixer_virtual_inputs(self) -> List[Dict[str, Any]]:
        """Returns active WASAPI Playback (Speaker-only) OpenMixer Input endpoints for Strips 6..8."""
        out: List[Dict[str, Any]] = []
        for d in self.devices_cache:
            if d["hostApi"] != self.wasapi_idx or d["maxOutputChannels"] <= 0:
                continue
            if not (d.get("name") or "").strip() or int(d.get("defaultSampleRate") or 0) <= 0:
                continue
            meta = get_virtual_port_meta(d.get("name"))
            if meta and meta["role"] == "strip":
                out.append(d)
        return out

    def get_openmixer_virtual_outputs(self) -> List[Dict[str, Any]]:
        """Returns active WASAPI Recording (Mic-only) OpenMixer B1..B3 endpoints for Buses B1..B3."""
        out: List[Dict[str, Any]] = []
        for d in self.devices_cache:
            if d["hostApi"] != self.wasapi_idx or d["maxInputChannels"] <= 0 or d.get("isLoopbackDevice", False):
                continue
            if not (d.get("name") or "").strip() or int(d.get("defaultSampleRate") or 0) <= 0:
                continue
            meta = get_virtual_port_meta(d.get("name"))
            if meta and meta["role"] == "bus":
                out.append(d)
        return out

    def resolve_device_id(self, dev_id: Optional[int], dev_name: Optional[str], is_input: bool) -> Optional[int]:
        om_meta = get_virtual_port_meta(dev_name)
        is_om = bool(dev_name and "openmixer" in dev_name.lower())
        if dev_name:
            for d in self.devices_cache:
                if not (d.get("name") or "").strip() or int(d.get("defaultSampleRate") or 0) <= 0:
                    continue
                if d["hostApi"] != self.wasapi_idx:
                    continue
                if om_meta is not None:
                    # OpenMixer unidirectional mapping:
                    #   - Virtual Input strip -> Windows Playback (maxOutputChannels > 0)
                    #   - Virtual Bus output  -> Windows Recording (maxInputChannels > 0, non-loopback)
                    if is_input and om_meta["role"] == "strip":
                        if d["maxOutputChannels"] > 0 and get_virtual_port_meta(d["name"]) == om_meta:
                            return int(d["index"])
                    elif (not is_input) and om_meta["role"] == "bus":
                        if d["maxInputChannels"] > 0 and not d.get("isLoopbackDevice", False) and get_virtual_port_meta(d["name"]) == om_meta:
                            return int(d["index"])
                    continue
                ch = d["maxInputChannels"] if is_input else d["maxOutputChannels"]
                if ch > 0 and d["name"] == dev_name:
                    if is_input and "openmixer" in d["name"].lower() and d.get("isLoopbackDevice", False):
                        continue
                    return int(d["index"])
            # Never bind OpenMixer virtual ports to MME/DirectSound!
            if is_om:
                return None
            for d in self.devices_cache:
                if not (d.get("name") or "").strip() or int(d.get("defaultSampleRate") or 0) <= 0:
                    continue
                ch = d["maxInputChannels"] if is_input else d["maxOutputChannels"]
                if ch > 0 and d["name"] == dev_name:
                    return int(d["index"])
        if dev_id is not None and 0 <= dev_id < len(self.devices_cache):
            d = self.devices_cache[dev_id]
            if not (d.get("name") or "").strip() or int(d.get("defaultSampleRate") or 0) <= 0:
                return None
            if "openmixer" in (d.get("name") or "").lower():
                if d["hostApi"] != self.wasapi_idx:
                    return None
                meta_d = get_virtual_port_meta(d.get("name"))
                if meta_d:
                    if is_input and meta_d["role"] == "strip" and d["maxOutputChannels"] > 0:
                        return int(d["index"])
                    if (not is_input) and meta_d["role"] == "bus" and d["maxInputChannels"] > 0 and not d.get("isLoopbackDevice", False):
                        return int(d["index"])
                    return None
            ch = d["maxInputChannels"] if is_input else d["maxOutputChannels"]
            if ch > 0:
                return int(d["index"])
        return None

    def get_device_display_name(self, dev_id: Optional[int], fallback: Optional[str] = None) -> str:
        if dev_id is not None and 0 <= dev_id < len(self.devices_cache):
            return str(self.devices_cache[dev_id]["name"])
        return fallback or ""

    def start(self):
        if self.running:
            return
        self.running = True
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
            self._timer_enabled = True
        except Exception:
            self._timer_enabled = False
        _set_process_high_priority()
        self.bridge.start()
        self._sync_all_devices()
        self.mix_thread = threading.Thread(target=self._mix_loop, name="OpenMixer-Engine", daemon=True)
        self.mix_thread.start()

    def stop(self):
        self.running = False
        if self.mix_thread:
            self.mix_thread.join(timeout=1.0)
            self.mix_thread = None
        self.bridge.stop()
        self.tape.stop()
        self.vban.close()
        self._close_all_streams()
        if self._timer_enabled:
            self._timer_enabled = False
            try:
                ctypes.windll.winmm.timeEndPeriod(1)
            except Exception:
                pass

    def restart(self):
        self.stop()
        self._init_pyaudio()
        self.start()

    def _sync_all_devices(self):
        self._close_all_streams()
        with self.stream_lock:
            for s in self.state_mgr.strips:
                resolved = self.resolve_device_id(s.device_id, s.device_name, is_input=True)
                s.device_id = resolved
                if resolved is not None:
                    s.device_name = self.devices_cache[resolved]["name"]
                    self._open_input_stream_unlocked(s.id, resolved)
                else:
                    self.strip_status[s.id] = ("disconnected", "")
            for b in self.state_mgr.buses:
                resolved = self.resolve_device_id(b.device_id, b.device_name, is_input=False)
                b.device_id = resolved
                if resolved is not None:
                    b.device_name = self.devices_cache[resolved]["name"]
                    self._open_output_stream_unlocked(b.id, resolved)
                else:
                    self.bus_status[b.id] = ("disconnected", "")

    def _classify_stream_error(self, msg: str) -> str:
        if "-9985" in msg:
            return "Device busy / unavailable"
        if "-9997" in msg:
            return "Unsupported sample rate"
        if "-9996" in msg:
            return "Invalid / offline audio device"
        if "-9999" in msg:
            return "Audio host error (restart PC if driver just installed)"
        return msg[:64]

    def _build_format_candidates(self, dev_rate: int) -> List[Tuple[int, int]]:
        raw = [
            (pa.paFloat32, dev_rate),
            (pa.paFloat32, 48000),
            (pa.paInt32, 48000),
            (pa.paInt16, 48000),
            (pa.paInt16, dev_rate),
        ]
        seen = set()
        out = []
        for item in raw:
            if item[1] > 0 and item not in seen:
                seen.add(item)
                out.append(item)
        return out

    def _open_input_stream_unlocked(self, strip_id: int, dev_id: int):
        if self.pa is None or dev_id < 0 or dev_id >= len(self.devices_cache):
            self.strip_status[strip_id] = ("error", "Invalid device")
            return
        d = self.devices_cache[dev_id]
        om_meta = get_virtual_port_meta(d.get("name"))
        if om_meta and om_meta["role"] == "strip" and d["hostApi"] == self.wasapi_idx and d["maxOutputChannels"] > 0:
            self.strip_ring_buffers[strip_id].clear()
            self.bridge_in_strips[strip_id] = int(om_meta["id"])
            self.strip_status[strip_id] = ("connected", "48kHz Direct")
            return
        max_ch = int(d["maxInputChannels"])
        if max_ch <= 0:
            self.strip_status[strip_id] = ("error", "No input channels")
            return
        channels = min(2, max_ch)
        dev_rate = int(d["defaultSampleRate"]) or self.sample_rate
        self.strip_ring_buffers[strip_id].clear()
        last_err = ""
        for fmt, rate in self._build_format_candidates(dev_rate):
            try:
                stream = self.pa.open(
                    format=fmt,
                    channels=channels,
                    rate=rate,
                    input=True,
                    input_device_index=dev_id,
                    frames_per_buffer=self.block_size,
                    stream_callback=self._create_input_callback(strip_id, channels, rate, fmt),
                )
                stream.start_stream()
                self.in_streams[strip_id] = stream
                self.strip_status[strip_id] = ("connected", f"{rate}Hz")
                return
            except Exception as e:
                last_err = str(e)
        self.strip_status[strip_id] = ("error", self._classify_stream_error(last_err))

    def _open_output_stream_unlocked(self, bus_id: int, dev_id: int):
        if self.pa is None or dev_id < 0 or dev_id >= len(self.devices_cache):
            self.bus_status[bus_id] = ("error", "Invalid device")
            return
        d = self.devices_cache[dev_id]
        om_meta = get_virtual_port_meta(d.get("name"))
        if om_meta and om_meta["role"] == "bus" and d["hostApi"] == self.wasapi_idx and d["maxInputChannels"] > 0:
            self.bus_ring_buffers[bus_id].clear()
            self.bridge_out_buses[bus_id] = int(om_meta["id"])
            self.bus_status[bus_id] = ("connected", "48kHz Direct")
            return
        max_ch = int(d["maxOutputChannels"])
        if max_ch <= 0:
            self.bus_status[bus_id] = ("error", "No output channels")
            return
        channels = min(2, max_ch)
        dev_rate = int(d["defaultSampleRate"]) or self.sample_rate
        self.bus_ring_buffers[bus_id].clear()
        last_err = ""
        for fmt, rate in self._build_format_candidates(dev_rate):
            try:
                stream = self.pa.open(
                    format=fmt,
                    channels=channels,
                    rate=rate,
                    output=True,
                    output_device_index=dev_id,
                    frames_per_buffer=self.block_size,
                    stream_callback=self._create_output_callback(bus_id, channels, rate, fmt),
                )
                stream.start_stream()
                self.out_streams[bus_id] = stream
                self.bus_status[bus_id] = ("connected", f"{rate}Hz")
                return
            except Exception as e:
                last_err = str(e)
        self.bus_status[bus_id] = ("error", self._classify_stream_error(last_err))

    def update_strip_device(self, strip_id: int, dev_id: Optional[int]):
        with self.stream_lock:
            self.bridge_in_strips.pop(strip_id, None)
            if strip_id in self.in_streams:
                try:
                    self.in_streams[strip_id].stop_stream()
                    self.in_streams[strip_id].close()
                except Exception:
                    pass
                del self.in_streams[strip_id]
            s = self.state_mgr.strips[strip_id]
            s.device_id = dev_id
            s.device_name = (
                self.devices_cache[dev_id]["name"]
                if (dev_id is not None and 0 <= dev_id < len(self.devices_cache))
                else None
            )
            self.strip_ring_buffers[strip_id].clear()
            self.strip_peaks[strip_id] = [0.0, 0.0]
            if dev_id is None:
                self.strip_status[strip_id] = ("disconnected", "")
            elif self.running:
                self._open_input_stream_unlocked(strip_id, dev_id)
        self.state_mgr.save_to_disk()

    def update_bus_device(self, bus_id: int, dev_id: Optional[int]):
        with self.stream_lock:
            self.bridge_out_buses.pop(bus_id, None)
            if bus_id in self.out_streams:
                try:
                    self.out_streams[bus_id].stop_stream()
                    self.out_streams[bus_id].close()
                except Exception:
                    pass
                del self.out_streams[bus_id]
            b = self.state_mgr.buses[bus_id]
            b.device_id = dev_id
            b.device_name = (
                self.devices_cache[dev_id]["name"]
                if (dev_id is not None and 0 <= dev_id < len(self.devices_cache))
                else None
            )
            self.bus_ring_buffers[bus_id].clear()
            if dev_id is None:
                self.bus_status[bus_id] = ("disconnected", "")
            elif self.running:
                self._open_output_stream_unlocked(bus_id, dev_id)
        self.state_mgr.save_to_disk()

    def _close_all_streams(self):
        with self.stream_lock:
            self.bridge_in_strips.clear()
            self.bridge_out_buses.clear()
            for s in list(self.in_streams.values()):
                try:
                    s.stop_stream()
                    s.close()
                except Exception:
                    pass
            self.in_streams.clear()
            for s in list(self.out_streams.values()):
                try:
                    s.stop_stream()
                    s.close()
                except Exception:
                    pass
            self.out_streams.clear()

    def _create_input_callback(self, strip_id: int, channels: int, dev_rate: int, sample_fmt: int = pa.paFloat32):
        target_sr = self.sample_rate
        rb = self.strip_ring_buffers[strip_id]

        def callback(in_data, frame_count, time_info, status):
            if in_data:
                if sample_fmt == pa.paInt32:
                    raw_arr = np.frombuffer(in_data, dtype=np.int32).astype(np.float32) / 2147483648.0
                elif sample_fmt == pa.paInt16:
                    raw_arr = np.frombuffer(in_data, dtype=np.int16).astype(np.float32) / 32768.0
                else:
                    raw_arr = np.frombuffer(in_data, dtype=np.float32)
                arr = raw_arr.reshape(-1, channels)
                stereo = np.column_stack((arr[:, 0], arr[:, 0])) if channels == 1 else arr[:, :2]
                if dev_rate != target_sr:
                    out_frames = max(1, int(round(len(stereo) * target_sr / dev_rate)))
                    stereo = resample_stereo(stereo, out_frames)
                rb.write(stereo)
            return (None, pa.paContinue)
        return callback

    def _create_output_callback(self, bus_id: int, channels: int, dev_rate: int, sample_fmt: int = pa.paFloat32):
        src_sr = self.sample_rate
        rb = self.bus_ring_buffers[bus_id]

        def callback(in_data, frame_count, time_info, status):
            if dev_rate != src_sr:
                need = max(1, int(round(frame_count * src_sr / dev_rate)))
                stereo = resample_stereo(rb.read(need), frame_count)
            else:
                stereo = rb.read(frame_count)
            data = (stereo[:, 0] + stereo[:, 1]) * 0.5 if channels == 1 else stereo
            if sample_fmt == pa.paInt32:
                out_bytes = np.ascontiguousarray(np.clip(data, -1.0, 1.0) * 2147483647.0, dtype=np.int32).tobytes()
            elif sample_fmt == pa.paInt16:
                out_bytes = np.ascontiguousarray(np.clip(data, -1.0, 1.0) * 32767.0, dtype=np.int16).tobytes()
            else:
                out_bytes = np.ascontiguousarray(data, dtype=np.float32).tobytes()
            return (out_bytes, pa.paContinue)
        return callback

    def _mix_loop(self):
        avrt_handle = _enter_pro_audio_thread()
        try:
            self._mix_loop_inner()
        finally:
            _leave_pro_audio_thread(avrt_handle)

    def _mix_loop_inner(self):
        block_sec = float(self.block_size) / self.sample_rate
        bus_accum = [np.zeros((self.block_size, 2), dtype=np.float32) for _ in range(TOTAL_BUSES)]
        bus_has_audio = [False] * TOTAL_BUSES
        reverb_send_sum = np.zeros((self.block_size, 2), dtype=np.float32)
        delay_send_sum = np.zeros((self.block_size, 2), dtype=np.float32)
        ext1_send_sum = np.zeros((self.block_size, 2), dtype=np.float32)
        ext2_send_sum = np.zeros((self.block_size, 2), dtype=np.float32)

        next_time = time.perf_counter()
        hb_counter = 0

        while self.running:
            fx = self.state_mgr.fx
            any_solo = any(s.solo for s in self.state_mgr.strips)

            hb_counter += 1
            if hb_counter >= 50:
                hb_counter = 0
                self.bridge.refresh_status()

            # Close VBAN UDP socket immediately if VBAN is disabled
            if not fx.vban_enabled and self.vban.sock is not None:
                self.vban.close()

            for ba in bus_accum:
                ba.fill(0.0)
            for bi in range(TOTAL_BUSES):
                bus_has_audio[bi] = False
            has_rev_send = False
            has_del_send = False
            has_ext1_send = False
            has_ext2_send = False
            reverb_send_sum.fill(0.0)
            delay_send_sum.fill(0.0)
            ext1_send_sum.fill(0.0)
            ext2_send_sum.fill(0.0)

            # 1. Process all 8 Input Strips
            for s in self.state_mgr.strips:
                sid = s.id
                b_port = self.bridge_in_strips.get(sid)
                if b_port is not None:
                    chunk = self.bridge.drain_input_audio(b_port)
                    if chunk is not None:
                        self.strip_ring_buffers[sid].write(chunk)
                elif sid not in self.in_streams:
                    self.strip_peaks[sid][0] *= self.decay_factor
                    self.strip_peaks[sid][1] *= self.decay_factor
                    continue

                raw = self.strip_ring_buffers[sid].read(self.block_size)
                raw_peak = float(np.max(np.abs(raw)))
                if raw_peak < 1e-6 and self.gate_gains[sid] in (0.0, 1.0) and self.denoise_gains[sid] == 1.0 and self.comp_envs[sid] < -80.0:
                    # Fast silence-skip: bypass all biquads, dynamics, meters, and bus sums
                    self.strip_peaks[sid][0] *= self.decay_factor
                    self.strip_peaks[sid][1] *= self.decay_factor
                    self.strip_clip_timers[sid][0] = max(0, self.strip_clip_timers[sid][0] - 1)
                    self.strip_clip_timers[sid][1] = max(0, self.strip_clip_timers[sid][1] - 1)
                    self.strip_clips[sid][0] = self.strip_clip_timers[sid][0] > 0
                    self.strip_clips[sid][1] = self.strip_clip_timers[sid][1] > 0
                    continue

                pre_fader, post_fader = self._process_strip(raw, s)

                self._update_meter(
                    post_fader,
                    self.strip_peaks[sid],
                    self.strip_rms[sid],
                    self.strip_clips[sid],
                    self.strip_clip_timers[sid],
                )

                if s.mute or (any_solo and not s.solo):
                    continue

                # Accumulate Special FX & External FX sends (HW inputs)
                if sid < 5:
                    fx_src = post_fader if s.fx_post else pre_fader
                    if s.reverb_send > 0.05:
                        reverb_send_sum += fx_src * (s.reverb_send / 10.0)
                        has_rev_send = True
                    if s.delay_send > 0.05:
                        delay_send_sum += fx_src * (s.delay_send / 10.0)
                        has_del_send = True
                    ext_src = post_fader if s.ext_fx_post else pre_fader
                    if s.ext_fx1_send > 0.05:
                        ext1_send_sum += ext_src * (s.ext_fx1_send / 10.0)
                        has_ext1_send = True
                    if s.ext_fx2_send > 0.05:
                        ext2_send_sum += ext_src * (s.ext_fx2_send / 10.0)
                        has_ext2_send = True

                # Matrix route to output buses
                for b_id, routed in enumerate(s.routing):
                    if routed:
                        bus_accum[b_id] += post_fader
                        bus_has_audio[b_id] = True

            # 2. Integrated Cassette Deck Audio Playback -> Routed Buses
            tape_chunk = self.tape.read_play_block(self.block_size)
            if tape_chunk is not None:
                for b_id, routed in enumerate(fx.recorder_routing):
                    if routed:
                        bus_accum[b_id] += tape_chunk
                        bus_has_audio[b_id] = True

            # 3. Global Special FX & External FX Return Processing
            reverb_wet = self.reverb.process(reverb_send_sum, fx.reverb_room, fx.reverb_damp) if (fx.reverb_on and has_rev_send) else None
            delay_wet = self.delay.process(delay_send_sum, fx.delay_ms, fx.delay_feedback) if (fx.delay_on and has_del_send) else None

            # External FX 1: Subtle stereo chorus; External FX 2: Warm harmonic exciter
            ext1_wet = self.ext_fx1_delay.process(ext1_send_sum, 18.0, 0.25) if has_ext1_send else None
            ext2_wet = (np.tanh(ext2_send_sum * 2.4) * 0.55) if has_ext2_send else None

            # 4. Process all 8 Master Output Buses
            for b in self.state_mgr.buses:
                bid = b.id
                bus_data = bus_accum[bid]
                active = bus_has_audio[bid]

                # Add Special FX & External FX Returns
                if reverb_wet is not None and b.reverb_ret > 0.05:
                    bus_data += reverb_wet * (b.reverb_ret / 10.0)
                    active = True
                if delay_wet is not None and b.delay_ret > 0.05:
                    bus_data += delay_wet * (b.delay_ret / 10.0)
                    active = True
                if ext1_wet is not None and b.ext_ret1 > 0.05:
                    bus_data += ext1_wet * (b.ext_ret1 / 10.0)
                    active = True
                if ext2_wet is not None and b.ext_ret2 > 0.05:
                    bus_data += ext2_wet * (b.ext_ret2 / 10.0)
                    active = True

                if b.mute or not active:
                    self.bus_peaks[bid][0] *= self.decay_factor
                    self.bus_peaks[bid][1] *= self.decay_factor
                    self.bus_clip_timers[bid][0] = max(0, self.bus_clip_timers[bid][0] - 1)
                    self.bus_clip_timers[bid][1] = max(0, self.bus_clip_timers[bid][1] - 1)
                    self.bus_clips[bid][0] = self.bus_clip_timers[bid][0] > 0
                    self.bus_clips[bid][1] = self.bus_clip_timers[bid][1] > 0

                    if self.tape.recording and bid == fx.recorder_source_bus:
                        self.tape.write_record_block(self._zero_block)
                    if fx.vban_enabled and bid == fx.vban_source_bus:
                        self.vban.send_block(self._zero_block, fx.vban_ip, fx.vban_port, fx.vban_stream_name)
                    if bid in self.out_streams:
                        self.bus_ring_buffers[bid].write(self._zero_block)
                    elif bid in self.bridge_out_buses:
                        self.bridge.send_bus_audio(self.bridge_out_buses[bid], self._zero_block)
                    continue

                # Channel mode processing
                mode = b.channel_mode_idx
                if mode == 1:  # Stereo Repeat (reinforced stereo)
                    m = (bus_data[:, 0] + bus_data[:, 1]) * 0.5
                    bus_data[:, 0] = bus_data[:, 0] * 0.7 + m * 0.3
                    bus_data[:, 1] = bus_data[:, 1] * 0.7 + m * 0.3
                elif mode in (2, 3):  # Mix down A / B (mono sum)
                    m = (bus_data[:, 0] + bus_data[:, 1]) * 0.5
                    bus_data[:, 0] = m
                    bus_data[:, 1] = m
                elif mode == 4:  # L / R Swap
                    bus_data = bus_data[:, ::-1].copy()

                # Bus mono button
                if b.mono:
                    m = (bus_data[:, 0] + bus_data[:, 1]) * 0.5
                    bus_data[:, 0] = m
                    bus_data[:, 1] = m

                # Bus 6-Band Parametric EQ
                if b.eq_enabled:
                    for band_i in range(6):
                        flt = self.bus_eq6[bid][band_i]
                        flt.update(self.sample_rate, b.eq_bands[band_i])
                        if flt.active:
                            bus_data = flt.process(bus_data)

                # Bus Gain Fader (smoothly ramped to prevent zipper noise)
                lin = 10.0 ** (b.gain_db / 20.0) if b.gain_db > -59.5 else 0.0
                prev_lin = self._prev_bus_gains[bid]
                if abs(lin - prev_lin) > 1e-4:
                    ramp = np.linspace(prev_lin, lin, len(bus_data), dtype=np.float32)[:, np.newaxis]
                    bus_data *= ramp
                elif abs(lin - 1.0) > 1e-5:
                    bus_data *= lin
                self._prev_bus_gains[bid] = lin

                # Master Bus Brickwall Limiter
                if b.limiter_enabled:
                    ceil = 10.0 ** (b.limiter_ceiling_db / 20.0)
                    bus_data = np.clip(bus_data, -ceil, ceil)

                # Update Master Meters
                self._update_meter(
                    bus_data,
                    self.bus_peaks[bid],
                    self.bus_rms[bid],
                    self.bus_clips[bid],
                    self.bus_clip_timers[bid],
                )

                # Cassette Recorder live bus tap
                if self.tape.recording and bid == fx.recorder_source_bus:
                    self.tape.write_record_block(bus_data)

                # VBAN UDP Network Audio Streamer tap (only active if user explicitly turned VBAN ON)
                if fx.vban_enabled and bid == fx.vban_source_bus:
                    self.vban.send_block(bus_data, fx.vban_ip, fx.vban_port, fx.vban_stream_name)

                # Push to hardware WASAPI ring buffer or zero-socket Shared Memory virtual bus
                if bid in self.out_streams:
                    self.bus_ring_buffers[bid].write(bus_data)
                elif bid in self.bridge_out_buses:
                    self.bridge.send_bus_audio(self.bridge_out_buses[bid], bus_data)

            next_time += block_sec
            now = time.perf_counter()
            sleep_t = next_time - now
            if sleep_t < -0.060:
                next_time = now
            elif sleep_t > 0.0012:
                time.sleep(sleep_t - 0.0006)

    def _process_strip(self, block: np.ndarray, s) -> Tuple[np.ndarray, np.ndarray]:
        sid = s.id
        is_hw = sid < 5

        if is_hw:
            # 1. Denoiser (0..10): HPF 85Hz + soft adaptive downward expander
            if s.denoiser_knob > 0.05:
                self.denoise_hpf[sid].update(self.sample_rate, 0.0)
                block = self.denoise_hpf[sid].process(block)
                rms = float(np.sqrt(np.mean(block * block)))
                rms_db = 20.0 * np.log10(max(rms, 1e-5))
                thresh = -72.0 + s.denoiser_knob * 4.2  # -72 dB .. -30 dB
                if rms_db < thresh:
                    att = max(0.08, 10.0 ** ((rms_db - thresh) * 0.08))
                else:
                    att = 1.0
                prev_d = self.denoise_gains[sid]
                new_d = att + 0.75 * (prev_d - att)
                self.denoise_gains[sid] = new_d
                block = block * new_d
            else:
                self.denoise_gains[sid] = 1.0

            # 2. Noise Gate (0..10): 0 = bypass; 0.1..10 -> -75 dB .. -15 dB
            if s.gate_knob > 0.05:
                gate_thresh = -75.0 + s.gate_knob * 6.0
                peak = float(np.max(np.abs(block)))
                peak_db = 20.0 * np.log10(max(peak, 1e-5))
                if peak_db >= gate_thresh:
                    self.gate_hold_blocks[sid] = 8
                    tgt = 1.0
                elif self.gate_hold_blocks[sid] > 0:
                    self.gate_hold_blocks[sid] -= 1
                    tgt = 1.0
                else:
                    tgt = 0.0
                prev_g = self.gate_gains[sid]
                c = self.gate_attack_blk if tgt > prev_g else self.gate_release_blk
                new_g = tgt + c * (prev_g - tgt)
                self.gate_gains[sid] = new_g
                if abs(new_g - prev_g) > 1e-4:
                    block = block * np.linspace(prev_g, new_g, len(block), dtype=np.float32)[:, np.newaxis]
                elif new_g < 0.999:
                    block = block * new_g
            else:
                self.gate_gains[sid] = 1.0

            # 3. IntelliPan 2D Pad
            pan_val = 0.0
            if s.intellipan_mode == "color":
                # X: Lo (-1) -> Hi (+1) tilt EQ; Y: Warmth/Presence body
                low_db = -s.intellipan_x * 6.5 - s.intellipan_y * 3.0
                mid_db = s.intellipan_y * 5.0
                high_db = s.intellipan_x * 6.5 + s.intellipan_y * 2.5
                self.strip_ip_low[sid].update(self.sample_rate, low_db)
                self.strip_ip_mid[sid].update(self.sample_rate, mid_db)
                self.strip_ip_high[sid].update(self.sample_rate, high_db)
                if self.strip_ip_low[sid].active:
                    block = self.strip_ip_low[sid].process(block)
                if self.strip_ip_mid[sid].active:
                    block = self.strip_ip_mid[sid].process(block)
                if self.strip_ip_high[sid].active:
                    block = self.strip_ip_high[sid].process(block)
            elif s.intellipan_mode == "position":
                pan_val = s.intellipan_x
            elif s.intellipan_mode == "mod":
                depth = min(1.0, np.hypot(s.intellipan_x, s.intellipan_y))
                if depth > 0.05:
                    t = np.arange(len(block), dtype=np.float32) / self.sample_rate
                    rate = 2.0 + (s.intellipan_y + 1.0) * 4.0
                    lfo = 1.0 - depth * 0.35 * (0.5 + 0.5 * np.sin(2.0 * np.pi * rate * t + self._lfo_phase))
                    self._lfo_phase = (self._lfo_phase + 2.0 * np.pi * rate * len(block) / self.sample_rate) % (2.0 * np.pi)
                    block = block * lfo[:, np.newaxis]

            # 4. Strip 6-Band Parametric EQ
            if s.eq_enabled:
                for bi in range(6):
                    flt = self.strip_eq6[sid][bi]
                    flt.update(self.sample_rate, s.eq_bands[bi])
                    if flt.active:
                        block = flt.process(block)

            # 5. Compressor Knob (0..10) with Auto Makeup Gain
            if s.comp_knob > 0.05:
                thresh = -4.0 - s.comp_knob * 3.4   # -4 dB .. -38 dB
                ratio = 1.5 + s.comp_knob * 0.45    # 1.5:1 .. 6.0:1
                peak = float(np.max(np.abs(block)))
                peak_db = 20.0 * np.log10(max(peak, 1e-5))
                if peak_db > self.comp_envs[sid]:
                    self.comp_envs[sid] = peak_db + self.comp_attack_blk * (self.comp_envs[sid] - peak_db)
                else:
                    self.comp_envs[sid] = peak_db + self.comp_release_blk * (self.comp_envs[sid] - peak_db)
                over = self.comp_envs[sid] - thresh
                gr_db = -over * (1.0 - 1.0 / ratio) if over > 0.0 else 0.0
                makeup_db = s.comp_knob * 0.45
                block = block * float(10.0 ** ((gr_db + makeup_db) / 20.0))

            # 6. Mono downmix
            if s.mono:
                m = (block[:, 0] + block[:, 1]) * 0.5
                block = np.column_stack((m, m))

        else:
            # VIRTUAL STRIPS (VAIO, AUX, VAIO 3)
            # 1. 3-Band EQ (Bass / Mid / Treble)
            self.virt_eq_low[sid].update(self.sample_rate, s.eq_low_db)
            self.virt_eq_mid[sid].update(self.sample_rate, s.eq_mid_db)
            self.virt_eq_high[sid].update(self.sample_rate, s.eq_high_db)
            if self.virt_eq_low[sid].active:
                block = self.virt_eq_low[sid].process(block)
            if self.virt_eq_mid[sid].active:
                block = self.virt_eq_mid[sid].process(block)
            if self.virt_eq_high[sid].active:
                block = self.virt_eq_high[sid].process(block)

            # 2. Stereo Width slider (0=mono, 0.5=normal, 1.0=wide)
            if abs(s.fx_width - 0.5) > 0.03:
                mid = (block[:, 0] + block[:, 1]) * 0.5
                side = (block[:, 0] - block[:, 1]) * 0.5 * (s.fx_width * 2.0)
                block = np.column_stack((mid + side, mid - side))

            # 3. M.C (Mono Center) or K (Karaoke Vocal Cancellation)
            if s.mono:
                if s.karaoke:
                    # Center vocal cancellation (L - R)
                    diff = (block[:, 0] - block[:, 1]) * 0.707
                    block = np.column_stack((diff, diff))
                else:
                    m = (block[:, 0] + block[:, 1]) * 0.5
                    block = np.column_stack((m, m))

            pan_val = s.pan_x

        pre_fader = block
        lin_gain = 10.0 ** (s.gain_db / 20.0) if s.gain_db > -59.5 else 0.0
        prev_gain = self._prev_strip_gains[sid]
        self._prev_strip_gains[sid] = lin_gain

        if abs(pan_val) > 0.01:
            angle = (float(np.clip(pan_val, -1.0, 1.0)) + 1.0) * 0.25 * np.pi
            pan_l = float(np.cos(angle) * 1.41421356)
            pan_r = float(np.sin(angle) * 1.41421356)
        else:
            pan_l = 1.0
            pan_r = 1.0

        post_fader = np.empty_like(block)
        if abs(lin_gain - prev_gain) > 1e-4:
            ramp = np.linspace(prev_gain, lin_gain, len(block), dtype=np.float32)
            post_fader[:, 0] = block[:, 0] * (ramp * pan_l)
            post_fader[:, 1] = block[:, 1] * (ramp * pan_r)
        else:
            post_fader[:, 0] = block[:, 0] * (lin_gain * pan_l)
            post_fader[:, 1] = block[:, 1] * (lin_gain * pan_r)
        return pre_fader, post_fader

    def _update_meter(self, block: np.ndarray, peak_pair: List[float], rms_pair: List[float],
                      clip_pair: List[bool], clip_timer_pair: List[int]):
        if len(block) == 0:
            return
        max_l = float(np.max(np.abs(block[:, 0])))
        max_r = float(np.max(np.abs(block[:, 1])))

        peak_pair[0] = max_l if max_l >= peak_pair[0] else peak_pair[0] * self.decay_factor
        peak_pair[1] = max_r if max_r >= peak_pair[1] else peak_pair[1] * self.decay_factor

        # Unused RMS np.sqrt(np.mean(x**2)) removed to cut ~40% of mixer loop CPU overhead
        _ = rms_pair

        hold = int(1.5 * self.sample_rate / self.block_size)
        clip_timer_pair[0] = hold if max_l >= 0.985 else max(0, clip_timer_pair[0] - 1)
        clip_timer_pair[1] = hold if max_r >= 0.985 else max(0, clip_timer_pair[1] - 1)
        clip_pair[0] = clip_timer_pair[0] > 0
        clip_pair[1] = clip_timer_pair[1] > 0

    def get_active_counts(self) -> Tuple[int, int, int]:
        in_ok = sum(1 for st, _ in self.strip_status if st == "connected")
        out_ok = sum(1 for st, _ in self.bus_status if st == "connected")
        errs = sum(1 for st, _ in self.strip_status + self.bus_status if st == "error")
        return in_ok, out_ok, errs
