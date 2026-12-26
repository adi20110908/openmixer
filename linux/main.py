"""
OpenMixer Potato (Linux x86_64) - Native Standalone Desktop Console
PipeWire + PulseAudio Virtual Audio Mixer for Ubuntu, Fedora & AppImage.
"""

import json
import os

# Keep OpenBLAS/OMP from spawning 8+ worker threads that compete with the real-time audio loop
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("NUMEXPR_NUM_THREADS", "1")

import signal
import sys
import traceback


def get_app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


_script_dir = os.path.dirname(os.path.abspath(__file__))
_src_dir = os.path.join(_script_dir, "src")
if os.path.isdir(_src_dir) and _src_dir not in sys.path:
    sys.path.insert(0, _src_dir)

from version import APP_NAME, APP_VERSION, APP_VERSION_TAG  # noqa: E402
from state_manager import StateManager, get_default_config_dir, get_default_config_path  # noqa: E402
from virtual_ports import (  # noqa: E402
    detect_audio_server,
    detect_openmixer_ports,
    ensure_virtual_ports,
    unload_virtual_ports,
)


def _run_self_test() -> int:
    import numpy as np
    from audio_engine import AudioEngine, BiquadFilterPy, FastRingBuffer, VbanSender
    from app_sessions import LinuxAppSessionManager, parse_sink_inputs
    from media_controller import SystemMediaController, parse_gdbus_mpris_props
    from sys_monitor import SystemMonitor
    from virtual_ports import build_pipewire_dropin_text, parse_pactl_json_or_text

    # 1. DSP + RingBuffer + VBAN
    rb = FastRingBuffer(4096, 2, target_fill=480)
    tone = np.sin(2.0 * np.pi * 440.0 * np.arange(4800, dtype=np.float32) / 48000.0)
    blk = np.column_stack((tone, tone)).astype(np.float32)
    rb.write(blk)
    got = rb.read(480)
    assert got.shape == (480, 2) and float(np.max(np.abs(got))) > 0.5, "FastRingBuffer read failed"

    flt = BiquadFilterPy("peaking", 1000.0, 1.0)
    flt.update(48000.0, 6.0)
    out = flt.process(got)
    assert out.shape == (480, 2), "BiquadFilterPy failed"

    # 2. Parsers
    sinks = parse_pactl_json_or_text(
        '[{"index": 41, "name": "openmixer_input", "description": "OpenMixer Input", "sample_spec": "float32le 2ch 48000Hz", "channel_map": "front-left,front-right"}]',
        is_source=False,
    )
    assert len(sinks) == 1 and sinks[0]["name"] == "openmixer_input"

    si = parse_sink_inputs(
        '[{"index": 77, "sink": 41, "mute": false, "volume": {"front-left": {"value_percent": "80%"}}, "properties": {"application.name": "Spotify", "application.process.binary": "spotify"}}]'
    )
    assert len(si) == 1 and abs(si[0]["volume"] - 0.80) < 0.01

    mp = parse_gdbus_mpris_props(
        "({'PlaybackStatus': <'Playing'>, 'Metadata': <{'xesam:title': <'Test Song'>, 'xesam:artist': <['Band']>, 'mpris:length': <uint64 120000000>}>, 'Position': <int64 15000000>, 'Rate': <1.0>},)",
        "org.mpris.MediaPlayer2.spotify",
    )
    assert mp is not None and mp["playing"] and mp["title"] == "Test Song"

    pw_conf = build_pipewire_dropin_text()
    assert "openmixer_input" in pw_conf and "openmixer_b3" in pw_conf

    # 3. Clean headless AudioEngine / StateManager instantiation
    sm = StateManager(config_file=os.path.join(get_default_config_dir(), "__self_test_tmp.json"))
    eng = AudioEngine(state_mgr=sm, sample_rate=48000, block_size=480)
    _ = LinuxAppSessionManager()
    _ = SystemMediaController()
    _ = SystemMonitor()
    eng.vban.close()
    _ = VbanSender(48000)

    print(f"LINUX_SELF_TEST_OK: {APP_NAME} {APP_VERSION_TAG} DSP, PipeWire/PulseAudio, MPRIS2 & AppSession verified.")
    return 0


def _cleanup_duplicate_instances():
    """Replaces any previous running OpenMixer Linux instance using PID file."""
    cfg_dir = get_default_config_dir()
    pid_path = os.path.join(cfg_dir, "openmixer.pid")
    my_pid = os.getpid()
    try:
        os.makedirs(cfg_dir, exist_ok=True)
        if os.path.isfile(pid_path):
            try:
                old_pid = int(open(pid_path, "r", encoding="utf-8").read().strip())
                if old_pid > 1 and old_pid != my_pid:
                    os.kill(old_pid, signal.SIGTERM)
            except Exception:
                pass
        with open(pid_path, "w", encoding="utf-8") as f:
            f.write(str(my_pid))
    except Exception:
        pass


def main() -> int:
    if "--version" in sys.argv:
        print(f"{APP_NAME} {APP_VERSION_TAG} (Linux)")
        return 0
    if "--self-test" in sys.argv:
        return _run_self_test()
    if "--setup-ports" in sys.argv:
        ok, msg = ensure_virtual_ports()
        print(msg)
        return 0 if ok > 0 else 1
    if "--remove-ports" in sys.argv:
        n = unload_virtual_ports()
        print(f"Unloaded {n} OpenMixer virtual port module(s).")
        return 0
    if "--verify-ports" in sys.argv:
        idx = sys.argv.index("--verify-ports")
        out_path = sys.argv[idx + 1] if (idx + 1) < len(sys.argv) else os.path.join(get_default_config_dir(), "port_verify.json")
        ok, msg = ensure_virtual_ports()
        sm = StateManager()
        from audio_engine import AudioEngine
        eng = AudioEngine(sm)
        ports = detect_openmixer_ports(eng.devices_cache)
        rep = {
            "server": detect_audio_server(),
            "ready_cables": sum(1 for v in ports.values() if v is not None),
            "ports": {k: (v is not None) for k, v in ports.items()},
            "message": msg,
        }
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=2)
        print(json.dumps(rep, indent=2))
        return 0

    import tkinter as tk
    from tkinter import messagebox
    from audio_engine import AudioEngine
    from desktop_gui import DesktopMixerApp

    _cleanup_duplicate_instances()
    app_dir = get_app_dir()
    config_file = get_default_config_path()

    # Auto-provision 6 unidirectional virtual cables in PipeWire/PulseAudio before opening AudioEngine
    try:
        ensure_virtual_ports()
    except Exception:
        pass

    engine = None
    state_mgr = None
    try:
        state_mgr = StateManager(config_file=config_file)
        engine = AudioEngine(state_mgr=state_mgr, sample_rate=48000, block_size=480)
        engine.start()

        root = tk.Tk(className="OpenMixer Potato")
        DesktopMixerApp(root, state_mgr, engine, app_dir)
        root.mainloop()
    except Exception as exc:
        err_text = traceback.format_exc()
        try:
            err_dir = get_default_config_dir()
            os.makedirs(err_dir, exist_ok=True)
            with open(os.path.join(err_dir, "openmixer_error.log"), "w", encoding="utf-8") as f:
                f.write(err_text)
        except Exception:
            pass
        try:
            r = tk.Tk()
            r.withdraw()
            messagebox.showerror("OpenMixer Startup Error", f"Failed to start OpenMixer:\n\n{exc}")
            r.destroy()
        except Exception:
            print(err_text, file=sys.stderr)
        return 1
    finally:
        if engine is not None:
            try:
                engine.stop()
            except Exception:
                pass
        if state_mgr is not None:
            try:
                state_mgr.save_to_disk()
            except Exception:
                pass
        try:
            pid_p = os.path.join(get_default_config_dir(), "openmixer.pid")
            if os.path.isfile(pid_p):
                os.remove(pid_p)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
