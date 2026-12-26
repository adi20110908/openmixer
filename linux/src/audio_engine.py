"""
OpenMixer Potato (Linux) - Real-Time Multi-Device PipeWire / PulseAudio Engine
Includes:
- Native libpulse-simple.so.0 + pw-cat audio I/O (zero ALSA/PortAudio EBUSY issues)
- Automatic 6-port virtual audio cable routing (OpenMixer Input/Aux/VAIO3 + B1/B2/B3)
- Adaptive clock-drift FastRingBuffer + 7.4x faster vectorized LTI BiquadFilterPy
- Per-strip IntelliPan, Comp, Gate, Denoiser, 6-Band/3-Band EQ, Width, Karaoke
- Global Stereo Reverb, Ping-Pong Delay, External FX, Cassette WAV Player/Recorder, VBAN UDP
"""

import ctypes
import math
import os
import shutil
import socket
import struct
import subprocess
import threading
import time
import wave
import datetime
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from state_manager import TOTAL_BUSES, TOTAL_STRIPS, EQ_FREQS, StateManager
from virtual_ports import (
    OPENMIXER_VIRTUAL_CABLES,
    detect_audio_server,
    get_virtual_port_meta,
    list_pulse_sinks,
    list_pulse_sources,
)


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
    """Continuous drift-free jitter buffer with prefill cushion and mini-ASRC."""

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
    """Direct Form II Transposed stereo biquad with vectorized LTI block convolution."""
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
    def __init__(self, sample_rate: int = 48000):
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
        out = np.empty_like(block)
        out[:, 0] = (wet_l * 0.22 + wet_r * 0.08)
        out[:, 1] = (wet_r * 0.22 + wet_l * 0.08)
        return out


class StereoDelayEngine:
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

        self.buf_l[w_idx] = block[:, 0] + del_r * fb
        self.buf_r[w_idx] = block[:, 1] + del_l * fb
        self.pos = (self.pos + m) % self.cap

        out = np.empty_like(block)
        out[:, 0] = del_l
        out[:, 1] = del_r
        return out


class CassetteTapeDeck:
    """Integrated WAV Audio Player & Live Bus WAV Recorder."""
    def __init__(self, sample_rate: int = 48000):
        self.sr = sample_rate
        self.lock = threading.Lock()
        self.file_path: Optional[str] = None
        self.file_name: str = ""
        self.audio_data: Optional[np.ndarray] = None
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
                b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
                padded = np.zeros((len(b), 4), dtype=np.uint8)
                padded[:, 1:] = b
                arr = (padded.view(np.int32).reshape(-1).astype(np.float32) / 2147483648.0)
            else:
                return False, f"Unsupported WAV bit depth ({sw * 8}-bit)"

            arr = arr.reshape(-1, n_ch)
            stereo = np.column_stack((arr[:, 0], arr[:, 0])) if n_ch == 1 else arr[:, :2].copy()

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
            music_dir = os.path.join(os.path.expanduser("~"), "Music", "OpenMixer Recordings")
            try:
                os.makedirs(music_dir, exist_ok=True)
                rec_dir = music_dir
            except Exception:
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
            sec = int((self.rec_frames if self.recording else self.play_pos) / self.sr)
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
            sr_byte = 3
            nb_channel = 1
            data_format = 1
            name_bytes = stream_name.encode("ascii", errors="ignore")[:16].ljust(16, b"\x00")
            off = 0
            while off < total:
                chunk = block[off: off + 240]
                n_samples = len(chunk)
                pcm = np.clip(chunk * 32767.0, -32768.0, 32767.0).astype("<i2")
                header = struct.pack(
                    "<4sBBBB16sI",
                    b"VBAN", sr_byte, n_samples - 1, nb_channel,
                    data_format, name_bytes, self.frame_counter & 0xFFFFFFFF,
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


# =========================================================================
# Native libpulse-simple & pw-cat Linux Audio I/O Backend
# =========================================================================

class _PaSampleSpec(ctypes.Structure):
    _fields_ = [
        ("format", ctypes.c_int),
        ("rate", ctypes.c_uint32),
        ("channels", ctypes.c_uint8),
    ]


class _PaBufferAttr(ctypes.Structure):
    _fields_ = [
        ("maxlength", ctypes.c_uint32),
        ("tlength", ctypes.c_uint32),
        ("prebuf", ctypes.c_uint32),
        ("minreq", ctypes.c_uint32),
        ("fragsize", ctypes.c_uint32),
    ]


_PA_STREAM_PLAYBACK = 1
_PA_STREAM_RECORD = 2
_PA_SAMPLE_FLOAT32LE = 5

_lib_pulse_simple = None


def _load_pulse_simple():
    global _lib_pulse_simple
    if _lib_pulse_simple is not None:
        return _lib_pulse_simple
    for cand in ("libpulse-simple.so.0", "libpulse-simple.so"):
        try:
            lib = ctypes.CDLL(cand)
            lib.pa_simple_new.argtypes = [
                ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p,
                ctypes.c_char_p, ctypes.POINTER(_PaSampleSpec), ctypes.c_void_p,
                ctypes.POINTER(_PaBufferAttr), ctypes.POINTER(ctypes.c_int),
            ]
            lib.pa_simple_new.restype = ctypes.c_void_p
            lib.pa_simple_read.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_int)]
            lib.pa_simple_read.restype = ctypes.c_int
            lib.pa_simple_write.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_int)]
            lib.pa_simple_write.restype = ctypes.c_int
            lib.pa_simple_free.argtypes = [ctypes.c_void_p]
            lib.pa_simple_free.restype = None
            _lib_pulse_simple = lib
            return lib
        except Exception:
            continue
    return None


class PulseSimpleStream:
    """Thread-safe non-blocking capture or playback worker backed by libpulse-simple."""

    def __init__(self, device_node: str, is_input: bool, ring_buf: FastRingBuffer,
                 sample_rate: int = 48000, block_size: int = 480, stream_name: str = "OpenMixer"):
        self.lib = _load_pulse_simple()
        if self.lib is None:
            raise RuntimeError("libpulse-simple.so.0 not found")
        self.device_node = device_node
        self.is_input = is_input
        self.ring_buf = ring_buf
        self.sr = sample_rate
        self.block_size = block_size
        self.stream_name = stream_name
        self._running = False
        self._handle: Optional[ctypes.c_void_p] = None
        self._thread: Optional[threading.Thread] = None

        spec = _PaSampleSpec(format=_PA_SAMPLE_FLOAT32LE, rate=sample_rate, channels=2)
        byte_blk = block_size * 2 * 4  # stereo float32
        attr = _PaBufferAttr(
            maxlength=byte_blk * 8,
            tlength=byte_blk * 3 if not is_input else 0xFFFFFFFF,
            prebuf=byte_blk if not is_input else 0xFFFFFFFF,
            minreq=byte_blk if not is_input else 0xFFFFFFFF,
            fragsize=byte_blk if is_input else 0xFFFFFFFF,
        )
        err = ctypes.c_int(0)
        handle = self.lib.pa_simple_new(
            None,
            b"OpenMixer Potato",
            _PA_STREAM_RECORD if is_input else _PA_STREAM_PLAYBACK,
            device_node.encode("utf-8"),
            stream_name.encode("utf-8"),
            ctypes.byref(spec),
            None,
            ctypes.byref(attr),
            ctypes.byref(err),
        )
        if not handle:
            raise RuntimeError(f"pa_simple_new failed ({err.value}) on {device_node}")
        self._handle = ctypes.c_void_p(handle)

    def start(self):
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"OMX-PA-{'IN' if self.is_input else 'OUT'}-{self.stream_name}",
            daemon=True,
        )
        self._thread.start()

    def _run_loop(self):
        nbytes = self.block_size * 2 * 4
        err = ctypes.c_int(0)
        if self.is_input:
            raw_buf = (ctypes.c_uint8 * nbytes)()
            while self._running and self._handle:
                rc = self.lib.pa_simple_read(self._handle, ctypes.byref(raw_buf), nbytes, ctypes.byref(err))
                if rc < 0:
                    break
                arr = np.frombuffer(raw_buf, dtype=np.float32).reshape(self.block_size, 2).copy()
                self.ring_buf.write(arr)
        else:
            while self._running and self._handle:
                arr = np.ascontiguousarray(self.ring_buf.read(self.block_size), dtype=np.float32)
                rc = self.lib.pa_simple_write(self._handle, arr.ctypes.data, nbytes, ctypes.byref(err))
                if rc < 0:
                    break

    def stop(self):
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=0.8)
            self._thread = None
        if self._handle:
            try:
                self.lib.pa_simple_free(self._handle)
            except Exception:
                pass
            self._handle = None


class PwCatPlaybackStream:
    """Feeds audio into a PipeWire Audio/Source/Virtual mic node (OpenMixer B1/B2/B3)."""

    def __init__(self, target_node: str, ring_buf: FastRingBuffer,
                 sample_rate: int = 48000, block_size: int = 480):
        self.pw_cat = shutil.which("pw-cat")
        if not self.pw_cat:
            raise RuntimeError("pw-cat unavailable")
        self.target_node = target_node
        self.ring_buf = ring_buf
        self.sr = sample_rate
        self.block_size = block_size
        self._running = False
        self._proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None

        self._proc = subprocess.Popen(
            [
                self.pw_cat, "--playback", "--raw",
                "--format", "f32",
                "--rate", str(sample_rate),
                "--channels", "2",
                "--target", target_node,
                "--latency", "10ms",
                "-",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )

    def start(self):
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(
            target=self._run_loop, name=f"OMX-PW-{self.target_node}", daemon=True
        )
        self._thread.start()

    def _run_loop(self):
        blk_sec = float(self.block_size) / self.sr
        nxt = time.perf_counter()
        while self._running and self._proc and self._proc.poll() is None:
            arr = np.ascontiguousarray(self.ring_buf.read(self.block_size), dtype=np.float32)
            try:
                assert self._proc.stdin is not None
                self._proc.stdin.write(arr.tobytes())
            except Exception:
                break
            nxt += blk_sec
            rem = nxt - time.perf_counter()
            if rem < -0.06:
                nxt = time.perf_counter()
            elif rem > 0.001:
                time.sleep(rem * 0.85)

    def stop(self):
        self._running = False
        if self._proc is not None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.close()
            except Exception:
                pass
            try:
                self._proc.terminate()
                self._proc.wait(timeout=0.5)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None
        if self._thread is not None:
            self._thread.join(timeout=0.5)
            self._thread = None


class AudioEngine:
    def __init__(self, state_mgr: StateManager, sample_rate: int = 48000, block_size: int = 480):
        self.state_mgr = state_mgr
        self.sample_rate = sample_rate
        self.block_size = block_size
        self.running = False
        self.stream_lock = threading.Lock()

        self.audio_server = detect_audio_server()
        self.devices_cache: List[Dict[str, Any]] = []
        self.in_streams: Dict[int, Any] = {}
        self.out_streams: Dict[int, Any] = {}
        self.strip_status: List[Tuple[str, str]] = [("disconnected", "")] * TOTAL_STRIPS
        self.bus_status: List[Tuple[str, str]] = [("disconnected", "")] * TOTAL_BUSES
        self._zero_block = np.zeros((self.block_size, 2), dtype=np.float32)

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

        # Per-strip IntelliPan + 6-band EQ + Virt 3-band + Bus 6-band
        self.strip_ip_low  = [BiquadFilterPy("low_shelf", 160.0, 0.707) for _ in range(TOTAL_STRIPS)]
        self.strip_ip_mid  = [BiquadFilterPy("peaking", 1400.0, 0.9) for _ in range(TOTAL_STRIPS)]
        self.strip_ip_high = [BiquadFilterPy("high_shelf", 5500.0, 0.707) for _ in range(TOTAL_STRIPS)]
        self.strip_eq6 = [
            [BiquadFilterPy("low_shelf" if i == 0 else ("high_shelf" if i == 5 else "peaking"), f, 1.0)
             for i, f in enumerate(EQ_FREQS)]
            for _ in range(TOTAL_STRIPS)
        ]

        self.virt_eq_low  = [BiquadFilterPy("low_shelf", 100.0, 0.707) for _ in range(TOTAL_STRIPS)]
        self.virt_eq_mid  = [BiquadFilterPy("peaking", 1000.0, 1.0) for _ in range(TOTAL_STRIPS)]
        self.virt_eq_high = [BiquadFilterPy("high_shelf", 8000.0, 0.707) for _ in range(TOTAL_STRIPS)]

        self.bus_eq6 = [
            [BiquadFilterPy("low_shelf" if i == 0 else ("high_shelf" if i == 5 else "peaking"), f, 1.0)
             for i, f in enumerate(EQ_FREQS)]
            for _ in range(TOTAL_BUSES)
        ]

        self.reverb = StereoReverbEngine(sample_rate)
        self.delay = StereoDelayEngine(sample_rate)
        self.ext_fx1_delay = StereoDelayEngine(sample_rate, max_sec=0.2)
        self.tape = CassetteTapeDeck(sample_rate)
        self.vban = VbanSender(sample_rate)
        self._lfo_phase = 0.0
        self.mix_thread: Optional[threading.Thread] = None

        with self.stream_lock:
            self.refresh_devices_unlocked()

    def refresh_devices_unlocked(self):
        self.audio_server = detect_audio_server()
        self.devices_cache = []
        if self.audio_server["backend"] == "none":
            return

        sinks = list_pulse_sinks()
        sources = list_pulse_sources()
        idx = 0

        # Hardware / Virtual output sinks (Speakers)
        for sk in sinks:
            sname = str(sk["name"])
            desc = str(sk["description"] or sname)
            # Hide OpenMixer B1..B3 internal/virtual sinks from speaker list
            meta = get_virtual_port_meta(desc) or get_virtual_port_meta(sname)
            if meta and meta["role"] == "bus":
                continue
            if sname.endswith("_bus") and "openmixer_" in sname.lower():
                continue
            self.devices_cache.append({
                "index": idx,
                "name": desc,
                "pulse_node": sname,
                "pulse_index": str(sk["index"]),
                "hostApiName": self.audio_server["server_name"],
                "maxInputChannels": 0,
                "maxOutputChannels": int(sk.get("channels", 2)),
                "defaultSampleRate": int(sk.get("sample_rate", 48000)),
                "isLoopbackDevice": False,
                "is_virtual_bus_target": False,
            })
            idx += 1

        # Sources (Physical Mics + Monitor loopbacks + OpenMixer Virtual Strip monitors)
        for sr in sources:
            src_name = str(sr["name"])
            desc = str(sr["description"] or src_name)
            meta = get_virtual_port_meta(desc) or get_virtual_port_meta(src_name)

            # Virtual Input sink monitor -> feeds Strip 6..8 (OpenMixer Input/Aux/VAIO3)
            if meta and meta["role"] == "strip":
                clean_name = meta["name"]
                self.devices_cache.append({
                    "index": idx,
                    "name": clean_name,
                    "pulse_node": src_name,
                    "pulse_sink_node": src_name[:-8] if src_name.endswith(".monitor") else meta["node"],
                    "hostApiName": self.audio_server["server_name"],
                    "maxInputChannels": int(sr.get("channels", 2)),
                    "maxOutputChannels": 0,
                    "defaultSampleRate": int(sr.get("sample_rate", 48000)),
                    "isLoopbackDevice": True,
                    "is_virtual_bus_target": False,
                })
                idx += 1
                continue

            # OpenMixer B1..B3 Virtual Mic -> exposed as a Virtual Bus Output target for Buses B1..B3!
            if meta and meta["role"] == "bus":
                self.devices_cache.append({
                    "index": idx,
                    "name": meta["name"],
                    "pulse_node": meta["node"],
                    "hostApiName": self.audio_server["server_name"],
                    "maxInputChannels": 0,
                    "maxOutputChannels": int(sr.get("channels", 2)),
                    "defaultSampleRate": int(sr.get("sample_rate", 48000)),
                    "isLoopbackDevice": False,
                    "is_virtual_bus_target": True,
                })
                idx += 1
                continue

            # Normal hardware mic or sink monitor
            self.devices_cache.append({
                "index": idx,
                "name": desc,
                "pulse_node": src_name,
                "hostApiName": self.audio_server["server_name"],
                "maxInputChannels": int(sr.get("channels", 2)),
                "maxOutputChannels": 0,
                "defaultSampleRate": int(sr.get("sample_rate", 48000)),
                "isLoopbackDevice": bool(sr.get("is_monitor", False)),
                "is_virtual_bus_target": False,
            })
            idx += 1

    def get_sink_index_lookup(self) -> Dict[str, str]:
        mp: Dict[str, str] = {}
        for d in self.devices_cache:
            if d.get("pulse_index") and d.get("pulse_node"):
                mp[str(d["pulse_node"]).lower()] = str(d["pulse_index"])
                mp[str(d["name"]).lower()] = str(d["pulse_index"])
        return mp

    def get_categorized_inputs(self) -> Dict[str, List[Dict[str, Any]]]:
        mics, loopbacks = [], []
        for d in self.devices_cache:
            if d["maxInputChannels"] <= 0:
                continue
            if d.get("isLoopbackDevice", False):
                loopbacks.append(d)
            else:
                mics.append(d)
        return {"mics": mics, "loopbacks": loopbacks, "others": []}

    def get_categorized_outputs(self) -> Dict[str, List[Dict[str, Any]]]:
        outs = [d for d in self.devices_cache if d["maxOutputChannels"] > 0]
        return {"pipewire": outs, "others": []}

    def get_openmixer_virtual_inputs(self) -> List[Dict[str, Any]]:
        out = []
        for d in self.devices_cache:
            if d["maxInputChannels"] <= 0:
                continue
            meta = get_virtual_port_meta(d.get("name")) or get_virtual_port_meta(d.get("pulse_node"))
            if meta and meta["role"] == "strip":
                out.append(d)
        return out

    def get_openmixer_virtual_outputs(self) -> List[Dict[str, Any]]:
        out = []
        for d in self.devices_cache:
            if d["maxOutputChannels"] <= 0:
                continue
            meta = get_virtual_port_meta(d.get("name")) or get_virtual_port_meta(d.get("pulse_node"))
            if meta and meta["role"] == "bus":
                out.append(d)
        return out

    def resolve_device_id(self, dev_id: Optional[int], dev_name: Optional[str], is_input: bool) -> Optional[int]:
        om_meta = get_virtual_port_meta(dev_name)
        if dev_name:
            for d in self.devices_cache:
                if om_meta is not None:
                    d_meta = get_virtual_port_meta(d.get("name")) or get_virtual_port_meta(d.get("pulse_node"))
                    if d_meta == om_meta:
                        if is_input and om_meta["role"] == "strip" and d["maxInputChannels"] > 0:
                            return int(d["index"])
                        if (not is_input) and om_meta["role"] == "bus" and d["maxOutputChannels"] > 0:
                            return int(d["index"])
                    continue
                ch = d["maxInputChannels"] if is_input else d["maxOutputChannels"]
                if ch > 0 and (d["name"] == dev_name or d.get("pulse_node") == dev_name):
                    return int(d["index"])
        if dev_id is not None and 0 <= dev_id < len(self.devices_cache):
            d = self.devices_cache[dev_id]
            ch = d["maxInputChannels"] if is_input else d["maxOutputChannels"]
            if ch > 0:
                return int(d["index"])
        return None

    def get_device_display_name(self, dev_id: Optional[int], fallback: Optional[str] = None) -> str:
        if dev_id is not None and 0 <= dev_id < len(self.devices_cache):
            return str(self.devices_cache[dev_id]["name"])
        return fallback or ""

    def get_device_pulse_node(self, dev_id: Optional[int]) -> str:
        if dev_id is not None and 0 <= dev_id < len(self.devices_cache):
            return str(self.devices_cache[dev_id].get("pulse_node") or "")
        return ""

    def start(self):
        if self.running:
            return
        self.running = True
        self._sync_all_devices()
        self.mix_thread = threading.Thread(target=self._mix_loop, name="OpenMixer-Engine", daemon=True)
        self.mix_thread.start()

    def stop(self):
        self.running = False
        if self.mix_thread:
            self.mix_thread.join(timeout=1.0)
            self.mix_thread = None
        self.tape.stop()
        self.vban.close()
        self._close_all_streams()

    def restart(self):
        self.stop()
        with self.stream_lock:
            self.refresh_devices_unlocked()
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

    def _open_input_stream_unlocked(self, strip_id: int, dev_id: int):
        if dev_id < 0 or dev_id >= len(self.devices_cache):
            self.strip_status[strip_id] = ("error", "Invalid device")
            return
        d = self.devices_cache[dev_id]
        node = str(d.get("pulse_node") or "")
        self.strip_ring_buffers[strip_id].clear()
        try:
            st = PulseSimpleStream(
                device_node=node,
                is_input=True,
                ring_buf=self.strip_ring_buffers[strip_id],
                sample_rate=self.sample_rate,
                block_size=self.block_size,
                stream_name=f"Strip-{strip_id + 1}",
            )
            st.start()
            self.in_streams[strip_id] = st
            self.strip_status[strip_id] = ("connected", "48kHz PW")
        except Exception as exc:
            self.strip_status[strip_id] = ("error", str(exc)[:48])

    def _open_output_stream_unlocked(self, bus_id: int, dev_id: int):
        if dev_id < 0 or dev_id >= len(self.devices_cache):
            self.bus_status[bus_id] = ("error", "Invalid device")
            return
        d = self.devices_cache[dev_id]
        node = str(d.get("pulse_node") or "")
        self.bus_ring_buffers[bus_id].clear()
        try:
            if d.get("is_virtual_bus_target", False):
                if self.audio_server.get("backend") == "pipewire" and self.audio_server.get("pw_cat"):
                    st = PwCatPlaybackStream(
                        target_node=node,
                        ring_buf=self.bus_ring_buffers[bus_id],
                        sample_rate=self.sample_rate,
                        block_size=self.block_size,
                    )
                else:
                    st = PulseSimpleStream(
                        device_node=f"{node}_bus",
                        is_input=False,
                        ring_buf=self.bus_ring_buffers[bus_id],
                        sample_rate=self.sample_rate,
                        block_size=self.block_size,
                        stream_name=f"Bus-{bus_id + 1}",
                    )
            else:
                st = PulseSimpleStream(
                    device_node=node,
                    is_input=False,
                    ring_buf=self.bus_ring_buffers[bus_id],
                    sample_rate=self.sample_rate,
                    block_size=self.block_size,
                    stream_name=f"Bus-{bus_id + 1}",
                )
            st.start()
            self.out_streams[bus_id] = st
            self.bus_status[bus_id] = ("connected", "48kHz PW")
        except Exception as exc:
            self.bus_status[bus_id] = ("error", str(exc)[:48])

    def update_strip_device(self, strip_id: int, dev_id: Optional[int]):
        with self.stream_lock:
            if strip_id in self.in_streams:
                try:
                    self.in_streams[strip_id].stop()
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
            if bus_id in self.out_streams:
                try:
                    self.out_streams[bus_id].stop()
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
            for st in list(self.in_streams.values()):
                try:
                    st.stop()
                except Exception:
                    pass
            self.in_streams.clear()
            for st in list(self.out_streams.values()):
                try:
                    st.stop()
                except Exception:
                    pass
            self.out_streams.clear()

    def _boost_rt_priority(self):
        try:
            os.nice(-10)
        except Exception:
            pass
        try:
            # Best-effort POSIX SCHED_RR (2) priority 10 for Linux audio thread
            libpthread = ctypes.CDLL("libpthread.so.0")
            class _SchedParam(ctypes.Structure):
                _fields_ = [("sched_priority", ctypes.c_int)]
            param = _SchedParam(10)
            libpthread.pthread_self.restype = ctypes.c_ulong
            tid = libpthread.pthread_self()
            libpthread.pthread_setschedparam(ctypes.c_ulong(tid), 2, ctypes.byref(param))
        except Exception:
            pass

    def _mix_loop(self):
        self._boost_rt_priority()
        block_sec = float(self.block_size) / self.sample_rate
        bus_accum = [np.zeros((self.block_size, 2), dtype=np.float32) for _ in range(TOTAL_BUSES)]
        bus_has_audio = [False] * TOTAL_BUSES
        reverb_send_sum = np.zeros((self.block_size, 2), dtype=np.float32)
        delay_send_sum = np.zeros((self.block_size, 2), dtype=np.float32)
        ext1_send_sum = np.zeros((self.block_size, 2), dtype=np.float32)
        ext2_send_sum = np.zeros((self.block_size, 2), dtype=np.float32)

        next_time = time.perf_counter()

        while self.running:
            fx = self.state_mgr.fx
            any_solo = any(s.solo for s in self.state_mgr.strips)

            # Close VBAN UDP socket immediately when disabled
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

            for s in self.state_mgr.strips:
                sid = s.id
                if sid not in self.in_streams:
                    self.strip_peaks[sid][0] *= self.decay_factor
                    self.strip_peaks[sid][1] *= self.decay_factor
                    continue

                raw = self.strip_ring_buffers[sid].read(self.block_size)
                raw_peak = float(np.max(np.abs(raw)))
                if raw_peak < 1e-6 and self.gate_gains[sid] in (0.0, 1.0) and self.denoise_gains[sid] == 1.0 and self.comp_envs[sid] < -80.0:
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

                for b_id, routed in enumerate(s.routing):
                    if routed:
                        bus_accum[b_id] += post_fader
                        bus_has_audio[b_id] = True

            tape_chunk = self.tape.read_play_block(self.block_size)
            if tape_chunk is not None:
                for b_id, routed in enumerate(fx.recorder_routing):
                    if routed:
                        bus_accum[b_id] += tape_chunk
                        bus_has_audio[b_id] = True

            reverb_wet = self.reverb.process(reverb_send_sum, fx.reverb_room, fx.reverb_damp) if (fx.reverb_on and has_rev_send) else None
            delay_wet = self.delay.process(delay_send_sum, fx.delay_ms, fx.delay_feedback) if (fx.delay_on and has_del_send) else None
            ext1_wet = self.ext_fx1_delay.process(ext1_send_sum, 18.0, 0.25) if has_ext1_send else None
            ext2_wet = (np.tanh(ext2_send_sum * 2.4) * 0.55) if has_ext2_send else None

            for b in self.state_mgr.buses:
                bid = b.id
                bus_data = bus_accum[bid]
                active = bus_has_audio[bid]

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
                    continue

                mode = b.channel_mode_idx
                if mode == 1:
                    m = (bus_data[:, 0] + bus_data[:, 1]) * 0.5
                    bus_data[:, 0] = bus_data[:, 0] * 0.7 + m * 0.3
                    bus_data[:, 1] = bus_data[:, 1] * 0.7 + m * 0.3
                elif mode in (2, 3):
                    m = (bus_data[:, 0] + bus_data[:, 1]) * 0.5
                    bus_data[:, 0] = m
                    bus_data[:, 1] = m
                elif mode == 4:
                    bus_data = bus_data[:, ::-1].copy()

                if b.mono:
                    m = (bus_data[:, 0] + bus_data[:, 1]) * 0.5
                    bus_data[:, 0] = m
                    bus_data[:, 1] = m

                if b.eq_enabled:
                    for band_i in range(6):
                        flt = self.bus_eq6[bid][band_i]
                        flt.update(self.sample_rate, b.eq_bands[band_i])
                        if flt.active:
                            bus_data = flt.process(bus_data)

                lin = 10.0 ** (b.gain_db / 20.0) if b.gain_db > -59.5 else 0.0
                prev_lin = self._prev_bus_gains[bid]
                if abs(lin - prev_lin) > 1e-4:
                    ramp = np.linspace(prev_lin, lin, len(bus_data), dtype=np.float32)[:, np.newaxis]
                    bus_data *= ramp
                elif abs(lin - 1.0) > 1e-5:
                    bus_data *= lin
                self._prev_bus_gains[bid] = lin

                if b.limiter_enabled:
                    ceil = 10.0 ** (b.limiter_ceiling_db / 20.0)
                    bus_data = np.clip(bus_data, -ceil, ceil)

                self._update_meter(
                    bus_data,
                    self.bus_peaks[bid],
                    self.bus_rms[bid],
                    self.bus_clips[bid],
                    self.bus_clip_timers[bid],
                )

                if self.tape.recording and bid == fx.recorder_source_bus:
                    self.tape.write_record_block(bus_data)

                if fx.vban_enabled and bid == fx.vban_source_bus:
                    self.vban.send_block(bus_data, fx.vban_ip, fx.vban_port, fx.vban_stream_name)

                if bid in self.out_streams:
                    self.bus_ring_buffers[bid].write(bus_data)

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
            if s.denoiser_knob > 0.05:
                self.denoise_hpf[sid].update(self.sample_rate, 0.0)
                block = self.denoise_hpf[sid].process(block)
                rms = float(np.sqrt(np.mean(block * block)))
                rms_db = 20.0 * np.log10(max(rms, 1e-5))
                thresh = -72.0 + s.denoiser_knob * 4.2
                att = max(0.08, 10.0 ** ((rms_db - thresh) * 0.08)) if rms_db < thresh else 1.0
                prev_d = self.denoise_gains[sid]
                new_d = att + 0.75 * (prev_d - att)
                self.denoise_gains[sid] = new_d
                block = block * new_d
            else:
                self.denoise_gains[sid] = 1.0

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

            pan_val = 0.0
            if s.intellipan_mode == "color":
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

            if s.eq_enabled:
                for bi in range(6):
                    flt = self.strip_eq6[sid][bi]
                    flt.update(self.sample_rate, s.eq_bands[bi])
                    if flt.active:
                        block = flt.process(block)

            if s.comp_knob > 0.05:
                thresh = -4.0 - s.comp_knob * 3.4
                ratio = 1.5 + s.comp_knob * 0.45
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

            if s.mono:
                m = (block[:, 0] + block[:, 1]) * 0.5
                block = np.column_stack((m, m))
        else:
            self.virt_eq_low[sid].update(self.sample_rate, s.eq_low_db)
            self.virt_eq_mid[sid].update(self.sample_rate, s.eq_mid_db)
            self.virt_eq_high[sid].update(self.sample_rate, s.eq_high_db)
            if self.virt_eq_low[sid].active:
                block = self.virt_eq_low[sid].process(block)
            if self.virt_eq_mid[sid].active:
                block = self.virt_eq_mid[sid].process(block)
            if self.virt_eq_high[sid].active:
                block = self.virt_eq_high[sid].process(block)

            if abs(s.fx_width - 0.5) > 0.03:
                mid = (block[:, 0] + block[:, 1]) * 0.5
                side = (block[:, 0] - block[:, 1]) * 0.5 * (s.fx_width * 2.0)
                block = np.column_stack((mid + side, mid - side))

            if s.mono:
                if s.karaoke:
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

        # Unused RMS np.sqrt(np.mean(x**2)) removed to cut CPU overhead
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
