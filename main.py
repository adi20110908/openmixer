"""
OpenMixer Potato - Native Standalone Desktop Application
Launches the real-time WASAPI/Loopback audio engine and fixed desktop mixer window.
"""

import sys
import os

# Keep OpenBLAS/OMP from spawning 8+ worker threads that compete with the real-time audio loop
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("NUMEXPR_NUM_THREADS", "1")

import traceback
import tkinter as tk
from tkinter import messagebox


def get_app_dir() -> str:
    """Returns the folder containing OpenMixer.exe (when frozen) or main.py."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


# Ensure bundled or local 'src' folder is importable
_script_dir = os.path.dirname(os.path.abspath(__file__))
_src_dir = os.path.join(_script_dir, "src")
if os.path.isdir(_src_dir) and _src_dir not in sys.path:
    sys.path.insert(0, _src_dir)

from state_manager import StateManager
from audio_engine import AudioEngine
from desktop_gui import DesktopMixerApp


def _cleanup_duplicate_instances():
    """Terminates any older stale/previous OpenMixer.exe instance on launch (preserving PyInstaller parent)."""
    try:
        import time
        import psutil
        my_pid = os.getpid()
        my_ppid = os.getppid()
        exe_base = os.path.basename(os.path.abspath(sys.executable)).lower() if getattr(sys, "frozen", False) else "openmixer.exe"
        victims = []
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                pid = int(proc.info["pid"])
                if pid in (my_pid, my_ppid):
                    continue
                pname = (proc.info.get("name") or "").lower()
                if pname == exe_base or pname == "openmixer.exe":
                    victims.append(proc)
            except Exception:
                continue
        for proc in victims:
            try:
                proc.terminate()
            except Exception:
                pass
        if victims:
            time.sleep(0.35)
    except Exception:
        pass


def main():
    if "--verify-ports" in sys.argv:
        from port_verifier import write_verify_report
        idx = sys.argv.index("--verify-ports")
        out_path = sys.argv[idx + 1] if (idx + 1) < len(sys.argv) else os.path.join(get_app_dir(), "port_verify.json")
        run_audio = ("--no-audio-test" not in sys.argv)
        code = write_verify_report(out_path, run_audio_test=run_audio)
        sys.exit(code)

    _cleanup_duplicate_instances()
    app_dir = get_app_dir()
    config_file = os.path.join(app_dir, "openmixer_config.json")

    engine = None
    state_mgr = None
    try:
        state_mgr = StateManager(config_file=config_file)
        engine = AudioEngine(state_mgr=state_mgr, sample_rate=48000, block_size=480)
        engine.start()

        root = tk.Tk()
        DesktopMixerApp(root, state_mgr, engine, app_dir)
        root.mainloop()
    except Exception as exc:
        err_text = traceback.format_exc()
        try:
            with open(os.path.join(app_dir, "openmixer_error.log"), "w", encoding="utf-8") as f:
                f.write(err_text)
        except Exception:
            pass
        try:
            r = tk.Tk()
            r.withdraw()
            messagebox.showerror("OpenMixer Startup Error", f"Failed to start OpenMixer:\n\n{exc}")
            r.destroy()
        except Exception:
            print(err_text)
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


if __name__ == "__main__":
    main()
