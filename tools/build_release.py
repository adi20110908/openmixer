"""
OpenMixer Potato - Unified Versioned Build Script (OpenMixer.exe + OpenMixer_Setup_vX.Y.exe)
Compiles OpenMixerAudioService.exe (x64 C#), bundles OpenMixer.exe (PyInstaller + WinRT SMTC),
and packages the elevated OpenMixer_Setup_vX.Y.exe installer/updater.
"""

import glob
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from version import APP_VERSION_TAG, SETUP_EXE_NAME, AUDIO_SERVICE_VERSION

CSC_EXE = r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
SVC_CS = os.path.join(ROOT, "driver_src", "OpenMixerAudioService.cs")
SVC_EXE = os.path.join(ROOT, "drivers", "openmixer_audio", "OpenMixerAudioService.exe")
USBIP_EXE = os.path.join(ROOT, "drivers", "usbip", "USBip-0.9.8.1-x64.exe")
ICON_PATH = os.path.join(ROOT, "assets", "openmixer.ico")


def run(cmd: list[str], cwd: str = ROOT):
    print(">>", " ".join(cmd))
    subprocess.run(cmd, cwd=cwd, check=True)


def get_winrt_hook_dir() -> str:
    import winrt
    for p in winrt.__path__:
        hk = os.path.join(p, "__pyinstaller")
        if os.path.isdir(hk):
            return hk
    raise RuntimeError("winrt __pyinstaller hooks directory not found!")


def clean_temp_build():
    for folder in ("build", "dist"):
        p = os.path.join(ROOT, folder)
        if os.path.isdir(p):
            shutil.rmtree(p, ignore_errors=True)
    for spec in glob.glob(os.path.join(ROOT, "*.spec")):
        try:
            os.remove(spec)
        except Exception:
            pass


def main() -> int:
    if not os.path.isfile(CSC_EXE):
        raise FileNotFoundError(f"Missing .NET C# compiler: {CSC_EXE}")
    if not os.path.isfile(USBIP_EXE):
        raise FileNotFoundError(f"Missing WHQL USBip installer: {USBIP_EXE}")

    os.makedirs(os.path.dirname(SVC_EXE), exist_ok=True)
    force_drv = ("--force-driver" in sys.argv)
    need_compile = force_drv or (not os.path.isfile(SVC_EXE)) or (os.path.getmtime(SVC_CS) > os.path.getmtime(SVC_EXE))
    if need_compile:
        run([
            CSC_EXE, "/nologo", "/optimize+", "/platform:x64", "/target:exe",
            f"/out:{SVC_EXE}",
            "/r:System.ServiceProcess.dll", "/r:System.dll",
            SVC_CS,
        ])
    else:
        print(f"Skipping OpenMixerAudioService.exe recompile (unchanged since {AUDIO_SERVICE_VERSION if 'AUDIO_SERVICE_VERSION' in globals() else 'v0.6'} — preserves SHA-256).")
    run([SVC_EXE, "--self-test"])

    clean_temp_build()

    # 1. Build standalone OpenMixer.exe
    winrt_hook = get_winrt_hook_dir()
    app_cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile", "--windowed",
        "--name", "OpenMixer",
        "--icon", ICON_PATH,
        "--paths", os.path.join(ROOT, "src"),
        "--add-data", f"{ICON_PATH};assets",
        "--additional-hooks-dir", winrt_hook,
        "--collect-all", "winrt",
        "--collect-all", "winrt.runtime",
        "--collect-all", "winrt.system",
        "--collect-all", "winrt.windows.foundation",
        "--collect-all", "winrt.windows.foundation.collections",
        "--collect-all", "winrt.windows.media.control",
        "--collect-all", "winrt.windows.storage.streams",
        "--collect-all", "pycaw",
        "--collect-all", "pyaudiowpatch",
        "--hidden-import", "audio_bridge",
        "--hidden-import", "virtual_ports",
        "--hidden-import", "port_verifier",
        "--hidden-import", "media_controller",
        "--hidden-import", "sys_monitor",
        "--hidden-import", "psutil",
        "--hidden-import", "app_sessions",
        "--hidden-import", "desktop_gui",
        "--hidden-import", "widgets",
        "--hidden-import", "state_manager",
        "--hidden-import", "audio_engine",
        "--hidden-import", "version",
        os.path.join(ROOT, "main.py"),
    ]
    run(app_cmd)

    built_app = os.path.join(ROOT, "dist", "OpenMixer.exe")
    if not os.path.isfile(built_app):
        raise FileNotFoundError("dist/OpenMixer.exe was not built!")
    target_app = os.path.join(ROOT, "OpenMixer.exe")
    shutil.copy2(built_app, target_app)

    clean_temp_build()

    # 2. Build elevated OpenMixer_Setup_vX.Y.exe
    setup_name_no_ext = os.path.splitext(SETUP_EXE_NAME)[0]
    setup_cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile", "--windowed", "--uac-admin",
        "--name", setup_name_no_ext,
        "--icon", ICON_PATH,
        "--paths", os.path.join(ROOT, "src"),
        "--add-data", f"{target_app};.",
        "--add-data", f"{ICON_PATH};assets",
        "--add-data", f"{SVC_EXE};driver",
        "--add-data", f"{USBIP_EXE};driver",
        "--hidden-import", "version",
        "--hidden-import", "virtual_ports",
        os.path.join(ROOT, "installer", "setup_app.py"),
    ]
    run(setup_cmd)

    built_setup = os.path.join(ROOT, "dist", SETUP_EXE_NAME)
    if not os.path.isfile(built_setup):
        raise FileNotFoundError(f"dist/{SETUP_EXE_NAME} was not built!")
    target_setup = os.path.join(ROOT, SETUP_EXE_NAME)
    shutil.copy2(built_setup, target_setup)

    # Remove superseded older OpenMixer_Setup_v*.exe versions
    for old_setup in glob.glob(os.path.join(ROOT, "OpenMixer_Setup_v*.exe")):
        if os.path.abspath(old_setup).lower() != os.path.abspath(target_setup).lower():
            try:
                os.remove(old_setup)
                print(f"Removed older setup: {os.path.basename(old_setup)}")
            except Exception as e:
                print(f"Warning: could not remove {old_setup}: {e}")

    clean_temp_build()
    print(f"\nBUILD COMPLETE ({APP_VERSION_TAG}):")
    print(f"  - {target_app} ({os.path.getsize(target_app):,} bytes)")
    print(f"  - {target_setup} ({os.path.getsize(target_setup):,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
