"""
OpenMixer Potato - Zero-Subprocess Live System Monitor Backend
Collects CPU %, RAM %, combined all-disk I/O activity %, NVIDIA GPU % (via ctypes nvml.dll),
and combined network throughput % at ~1 Hz in a lightweight background daemon thread.
"""

import ctypes
import os
import threading
import time
from dataclasses import dataclass
from typing import List, Optional

import psutil


@dataclass
class SystemMetrics:
    cpu_pct: float = 0.0
    ram_pct: float = 0.0
    ram_used_gb: float = 0.0
    ram_total_gb: float = 0.0
    disk_pct: float = 0.0
    disk_mb_s: float = 0.0
    gpu_pct: float = 0.0
    gpu_available: bool = False
    net_pct: float = 0.0
    net_down_kbs: float = 0.0
    net_up_kbs: float = 0.0


class _NvmlUtilization(ctypes.Structure):
    _fields_ = [
        ("gpu", ctypes.c_uint),
        ("memory", ctypes.c_uint),
    ]


class _NvmlGpuReader:
    """Persistent zero-subprocess NVIDIA GPU utilization reader via nvml.dll."""

    def __init__(self):
        self._lib = None
        self._handles: List[ctypes.c_void_p] = []
        self._initialized = False
        self._init_nvml()

    def _init_nvml(self):
        dll_candidates = [
            "nvml.dll",
            os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvml.dll"),
            os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "NVIDIA Corporation", "NVSMI", "nvml.dll"),
        ]
        lib = None
        for cand in dll_candidates:
            try:
                lib = ctypes.CDLL(cand)
                break
            except Exception:
                continue
        if lib is None:
            return

        try:
            init_fn = getattr(lib, "nvmlInit_v2", None) or getattr(lib, "nvmlInit", None)
            count_fn = getattr(lib, "nvmlDeviceGetCount_v2", None) or getattr(lib, "nvmlDeviceGetCount", None)
            handle_fn = getattr(lib, "nvmlDeviceGetHandleByIndex_v2", None) or getattr(lib, "nvmlDeviceGetHandleByIndex", None)
            util_fn = getattr(lib, "nvmlDeviceGetUtilizationRates", None)
            if not (init_fn and count_fn and handle_fn and util_fn):
                return

            init_fn.restype = ctypes.c_int
            count_fn.argtypes = [ctypes.POINTER(ctypes.c_uint)]
            count_fn.restype = ctypes.c_int
            handle_fn.argtypes = [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)]
            handle_fn.restype = ctypes.c_int
            util_fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(_NvmlUtilization)]
            util_fn.restype = ctypes.c_int

            if init_fn() != 0:
                return
            self._initialized = True
            self._lib = lib
            self._util_fn = util_fn

            cnt = ctypes.c_uint(0)
            if count_fn(ctypes.byref(cnt)) != 0 or cnt.value == 0:
                return

            handles: List[ctypes.c_void_p] = []
            for idx in range(cnt.value):
                h = ctypes.c_void_p()
                if handle_fn(idx, ctypes.byref(h)) == 0 and h.value:
                    handles.append(h)
            self._handles = handles
        except Exception:
            self.close()

    @property
    def available(self) -> bool:
        return self._initialized and bool(self._handles)

    def read_pct(self) -> float:
        if not self.available:
            return 0.0
        best = 0.0
        util = _NvmlUtilization()
        for h in self._handles:
            try:
                if self._util_fn(h, ctypes.byref(util)) == 0:
                    val = float(util.gpu)
                    if val > best:
                        best = val
            except Exception:
                continue
        return max(0.0, min(100.0, best))

    def close(self):
        if self._initialized and self._lib is not None:
            try:
                shut = getattr(self._lib, "nvmlShutdown", None)
                if shut is not None:
                    shut()
            except Exception:
                pass
        self._initialized = False
        self._handles = []
        self._lib = None


class SystemMonitor:
    """Thread-safe 1 Hz system telemetry sampler (CPU, RAM, all-disk I/O, GPU, NET)."""

    def __init__(self, interval_sec: float = 1.0):
        self._interval = max(0.4, float(interval_sec))
        self._lock = threading.Lock()
        self._metrics = SystemMetrics()
        self._running = False
        self._thread: Optional[threading.Thread] = None

    def start(self):
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._poll_loop, name="OpenMixer-SysMon", daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None

    def get_metrics(self) -> SystemMetrics:
        with self._lock:
            m = self._metrics
            return SystemMetrics(
                cpu_pct=m.cpu_pct,
                ram_pct=m.ram_pct,
                ram_used_gb=m.ram_used_gb,
                ram_total_gb=m.ram_total_gb,
                disk_pct=m.disk_pct,
                disk_mb_s=m.disk_mb_s,
                gpu_pct=m.gpu_pct,
                gpu_available=m.gpu_available,
                net_pct=m.net_pct,
                net_down_kbs=m.net_down_kbs,
                net_up_kbs=m.net_up_kbs,
            )

    def _poll_loop(self):
        gpu_reader = _NvmlGpuReader()
        try:
            # Prime delta counters
            try:
                psutil.cpu_percent(interval=None)
            except Exception:
                pass
            prev_disk = self._safe_disk_io()
            prev_net = self._safe_net_io()
            prev_ts = time.monotonic()

            # Take an immediate RAM + GPU baseline so UI doesn't wait 1s to show values
            self._sample_once(gpu_reader, prev_disk, prev_net, prev_ts, initial=True)

            while self._running:
                time.sleep(self._interval)
                if not self._running:
                    break
                prev_disk, prev_net, prev_ts = self._sample_once(
                    gpu_reader, prev_disk, prev_net, prev_ts, initial=False
                )
        finally:
            gpu_reader.close()

    @staticmethod
    def _safe_disk_io():
        try:
            return psutil.disk_io_counters(perdisk=False)
        except Exception:
            return None

    @staticmethod
    def _safe_net_io():
        try:
            return psutil.net_io_counters(pernic=False)
        except Exception:
            return None

    def _sample_once(self, gpu_reader: _NvmlGpuReader, prev_disk, prev_net, prev_ts: float, initial: bool):
        now = time.monotonic()
        dt = max(0.1, now - prev_ts)

        cpu_pct = 0.0
        if not initial:
            try:
                cpu_pct = max(0.0, min(100.0, float(psutil.cpu_percent(interval=None))))
            except Exception:
                cpu_pct = 0.0

        ram_pct = 0.0
        ram_used_gb = 0.0
        ram_total_gb = 0.0
        try:
            vm = psutil.virtual_memory()
            ram_pct = max(0.0, min(100.0, float(vm.percent)))
            ram_used_gb = float(vm.used) / (1024.0 ** 3)
            ram_total_gb = float(vm.total) / (1024.0 ** 3)
        except Exception:
            pass

        cur_disk = self._safe_disk_io()
        disk_pct = 0.0
        disk_mb_s = 0.0
        if not initial and cur_disk is not None and prev_disk is not None:
            d_bytes = max(
                0,
                (int(cur_disk.read_bytes) - int(prev_disk.read_bytes))
                + (int(cur_disk.write_bytes) - int(prev_disk.write_bytes)),
            )
            disk_mb_s = (d_bytes / dt) / (1024.0 * 1024.0)
            d_time_ms = max(
                0,
                (int(getattr(cur_disk, "read_time", 0)) - int(getattr(prev_disk, "read_time", 0)))
                + (int(getattr(cur_disk, "write_time", 0)) - int(getattr(prev_disk, "write_time", 0))),
            )
            busy_pct = min(100.0, d_time_ms / (dt * 10.0))
            throughput_pct = 0.0 if disk_mb_s < 0.02 else min(100.0, ((disk_mb_s / 250.0) ** 0.42) * 100.0)
            disk_pct = max(busy_pct, throughput_pct)

        cur_net = self._safe_net_io()
        net_pct = 0.0
        down_kbs = 0.0
        up_kbs = 0.0
        if not initial and cur_net is not None and prev_net is not None:
            down_kbs = max(0, int(cur_net.bytes_recv) - int(prev_net.bytes_recv)) / dt / 1024.0
            up_kbs = max(0, int(cur_net.bytes_sent) - int(prev_net.bytes_sent)) / dt / 1024.0
            tot_kbs = down_kbs + up_kbs
            if tot_kbs >= 2.0:
                tot_mbs = tot_kbs / 1024.0
                net_pct = min(100.0, ((tot_mbs / 50.0) ** 0.38) * 100.0)

        gpu_avail = gpu_reader.available
        gpu_pct = gpu_reader.read_pct() if gpu_avail else 0.0

        with self._lock:
            self._metrics = SystemMetrics(
                cpu_pct=cpu_pct,
                ram_pct=ram_pct,
                ram_used_gb=ram_used_gb,
                ram_total_gb=ram_total_gb,
                disk_pct=disk_pct,
                disk_mb_s=disk_mb_s,
                gpu_pct=gpu_pct,
                gpu_available=gpu_avail,
                net_pct=net_pct,
                net_down_kbs=down_kbs,
                net_up_kbs=up_kbs,
            )

        return cur_disk, cur_net, now
