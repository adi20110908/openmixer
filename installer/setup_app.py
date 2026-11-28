"""
OpenMixer Potato — Versioned Elevated Windows Installer & Updater (OpenMixer_Setup_v0.3.exe)
- Supports BOTH clean installation (any custom path!) AND in-place updates (e.g. v0.2 -> v0.3)
- 100% preserves existing openmixer_config.json (creates safety .bak backup & never overwrites!)
  and preserves all Recordings/
- Bundles OpenMixer.exe, openmixer.ico, VirtualCables.exe, AND Microsoft WHQL-signed USBip-0.9.8.1-x64.exe
- Automatically installs the WHQL virtual audio driver & configures all 6 OpenMixer virtual ports
  (latency_ms = 40) as a persistent Windows service inside Setup (zero in-app driver wizard needed!)
- Safely guards against Windows Sound Settings hangs by detecting USB 3.0 Root Hub DN_NEED_RESTART /
  usbip2_filter status and offering a clean 1-click reboot button before activating virtual cables.
"""

import ctypes
import hashlib
import json
import os
import sys
import tempfile
import time
import queue
import shutil
import subprocess
import threading
import winreg
from typing import Optional
from xml.sax.saxutils import escape as xml_escape
import tkinter as tk
from tkinter import filedialog, messagebox

# Allow importing shared modules from src/ during dev or frozen bundle
_here = os.path.dirname(os.path.abspath(__file__))
_src = os.path.join(os.path.dirname(_here), "src")
if os.path.isdir(_src) and _src not in sys.path:
    sys.path.insert(0, _src)

from version import (
    APP_NAME,
    APP_VERSION,
    APP_VERSION_TAG,
    AUDIO_SERVICE_VERSION,
    UI_APP_VERSION,
    USBIP_DRIVER_VERSION,
)
from virtual_ports import (
    USBIP_UNINSTALLER,
    check_pnp_6_ports,
    get_usbip_driver_health,
    paced_attach_all_6_ports,
    reset_usbip_root_hub_if_broken,
    stop_all_virtual_audio_services,
)

BG_MAIN     = "#243240"
BG_HEADER   = "#1c2733"
BG_WELL     = "#151f28"
BORDER_COL  = "#3f5366"
TEXT_MAIN   = "#e4eef7"
TEXT_DIM    = "#8ea5bb"
MINT        = "#62dfa7"
MINT_BG     = "#1f473a"
CYAN        = "#4dd4ec"
CYAN_BG     = "#193947"
AMBER       = "#f0b44c"
CORAL       = "#ef5e52"
ORANGE      = "#d9532f"

UNINSTALL_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\OpenMixerPotato"
RUN_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_REG_VALUE = "OpenMixerPotato"
AUTOSTART_TASK_NAME = "OpenMixerAutoStart"


def _hidden_run(cmd: list[str], timeout_sec: int = 10) -> int:
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    res = subprocess.run(
        cmd, capture_output=True, timeout=timeout_sec,
        startupinfo=si, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return res.returncode


def build_autostart_task_xml(exe_path: str, user_id: Optional[str] = None) -> str:
    """Builds a UTF-16 Windows Task Scheduler 1.2 XML for zero-delay interactive logon startup."""
    if not user_id:
        dom = os.environ.get("USERDOMAIN", "").strip()
        usr = os.environ.get("USERNAME", "").strip()
        user_id = f"{dom}\\{usr}" if (dom and usr) else (usr or os.path.basename(os.path.expanduser("~")))
    work_dir = os.path.dirname(os.path.abspath(exe_path))
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        '  <RegistrationInfo>\n'
        '    <Description>OpenMixer Potato immediate interactive logon startup</Description>\n'
        '  </RegistrationInfo>\n'
        '  <Triggers>\n'
        '    <LogonTrigger>\n'
        '      <Enabled>true</Enabled>\n'
        f'      <UserId>{xml_escape(user_id)}</UserId>\n'
        '      <Delay>PT0S</Delay>\n'
        '    </LogonTrigger>\n'
        '  </Triggers>\n'
        '  <Principals>\n'
        '    <Principal id="Author">\n'
        f'      <UserId>{xml_escape(user_id)}</UserId>\n'
        '      <LogonType>InteractiveToken</LogonType>\n'
        '      <RunLevel>LeastPrivilege</RunLevel>\n'
        '    </Principal>\n'
        '  </Principals>\n'
        '  <Settings>\n'
        '    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n'
        '    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n'
        '    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n'
        '    <AllowHardTerminate>true</AllowHardTerminate>\n'
        '    <StartWhenAvailable>true</StartWhenAvailable>\n'
        '    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>\n'
        '    <IdleSettings>\n'
        '      <StopOnIdleEnd>false</StopOnIdleEnd>\n'
        '      <RestartOnIdle>false</RestartOnIdle>\n'
        '    </IdleSettings>\n'
        '    <AllowStartOnDemand>true</AllowStartOnDemand>\n'
        '    <Enabled>true</Enabled>\n'
        '    <Hidden>false</Hidden>\n'
        '    <RunOnlyIfIdle>false</RunOnlyIfIdle>\n'
        '    <WakeToRun>false</WakeToRun>\n'
        '    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>\n'
        '    <Priority>4</Priority>\n'
        '  </Settings>\n'
        '  <Actions Context="Author">\n'
        '    <Exec>\n'
        f'      <Command>{xml_escape(exe_path)}</Command>\n'
        '      <Arguments>--autostart</Arguments>\n'
        f'      <WorkingDirectory>{xml_escape(work_dir)}</WorkingDirectory>\n'
        '    </Exec>\n'
        '  </Actions>\n'
        '</Task>\n'
    )


def detect_autostart_enabled() -> bool:
    """Checks whether OpenMixerAutoStart scheduled task or legacy HKCU Run startup is active."""
    try:
        if _hidden_run(["schtasks.exe", "/Query", "/TN", AUTOSTART_TASK_NAME], timeout_sec=8) == 0:
            return True
    except Exception:
        pass
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_KEY) as key:
            val, _ = winreg.QueryValueEx(key, RUN_REG_VALUE)
            return bool(str(val).strip())
    except FileNotFoundError:
        return False
    except Exception:
        return False


def _remove_legacy_run_entry():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_KEY, 0, winreg.KEY_SET_VALUE) as key:
            try:
                winreg.DeleteValue(key, RUN_REG_VALUE)
            except FileNotFoundError:
                pass
    except FileNotFoundError:
        pass
    except Exception:
        pass


def set_windows_autostart(enabled: bool, exe_path: str):
    """Configures zero-delay Logon Scheduled Task (PT0S, Priority 4) or cleans up autostart."""
    _remove_legacy_run_entry()
    if enabled and exe_path:
        xml_txt = build_autostart_task_xml(exe_path)
        fd, xml_path = tempfile.mkstemp(prefix="openmixer_task_", suffix=".xml")
        try:
            with os.fdopen(fd, "w", encoding="utf-16") as tf:
                tf.write(xml_txt)
            rc = _hidden_run(["schtasks.exe", "/Create", "/TN", AUTOSTART_TASK_NAME, "/XML", xml_path, "/F"], timeout_sec=12)
            if rc == 0:
                return
        except Exception:
            pass
        finally:
            try:
                os.remove(xml_path)
            except Exception:
                pass
        # Graceful fallback if Task Scheduler refused in an unprivileged test sandbox
        try:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_REG_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, RUN_REG_VALUE, 0, winreg.REG_SZ, f'"{exe_path}" --autostart')
        except Exception:
            pass
    else:
        try:
            _hidden_run(["schtasks.exe", "/Delete", "/TN", AUTOSTART_TASK_NAME, "/F"], timeout_sec=10)
        except Exception:
            pass


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def get_bundled_resource(filename: str) -> str:
    bases = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        bases.append(sys._MEIPASS)
        bases.append(os.path.join(sys._MEIPASS, "driver"))
        bases.append(os.path.join(sys._MEIPASS, "assets"))
    root_dir = os.path.dirname(_here)
    bases.extend([
        _here,
        root_dir,
        os.path.join(root_dir, "assets"),
        os.path.join(root_dir, "drivers", "usbip"),
        os.path.join(root_dir, "drivers", "openmixer_audio"),
    ])
    for b in bases:
        p = os.path.join(b, filename)
        if os.path.isfile(p):
            return p
    return ""


def detect_existing_install() -> tuple[str, str]:
    """Reads existing InstallLocation & DisplayVersion from Windows Registry if installed."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_KEY) as key:
            loc, _ = winreg.QueryValueEx(key, "InstallLocation")
            try:
                ver, _ = winreg.QueryValueEx(key, "DisplayVersion")
            except Exception:
                ver = "0.1"
            ver_str = str(ver).strip()
            if ver_str in ("", "1.0.0", "1.0"):
                ver_str = "0.1"
            if loc and os.path.isdir(loc):
                return str(loc), ver_str
    except Exception:
        pass
    return "", ""


def create_windows_shortcut(lnk_path: str, target_exe: str, work_dir: str, icon_path: str, desc: str):
    os.makedirs(os.path.dirname(lnk_path), exist_ok=True)
    esc = lambda s: s.replace("'", "''")
    ps = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut('{esc(lnk_path)}'); "
        f"$sc.TargetPath = '{esc(target_exe)}'; "
        f"$sc.WorkingDirectory = '{esc(work_dir)}'; "
        f"$sc.IconLocation = '{esc(icon_path)}'; "
        f"$sc.Description = '{esc(desc)}'; "
        "$sc.Save()"
    )
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
        check=True, startupinfo=si, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
    )


def register_uninstaller(install_dir: str, exe_path: str, icon_path: str, uninstall_bat: str):
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_KEY) as key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, f"{APP_NAME} x64")
            winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, APP_VERSION)
            winreg.SetValueEx(key, "Publisher", 0, winreg.REG_SZ, "OpenMixer Open-Source Project")
            winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, install_dir)
            winreg.SetValueEx(key, "DisplayIcon", 0, winreg.REG_SZ, icon_path if os.path.isfile(icon_path) else exe_path)
            winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ, f'"{uninstall_bat}"')
            winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)
    except Exception:
        pass


def sha256_file(path: str) -> str:
    if not path or not os.path.isfile(path):
        return ""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def read_install_manifest(target_dir: str) -> dict:
    p = os.path.join(target_dir, "install_manifest.json")
    if not os.path.isfile(p):
        return {}
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_install_manifest(target_dir: str, dst_exe: str, drv_exe: str):
    manifest = {
        "app_version": APP_VERSION,
        "ui_app_version": UI_APP_VERSION,
        "audio_service_version": AUDIO_SERVICE_VERSION,
        "usbip_driver_version": USBIP_DRIVER_VERSION,
        "app_sha256": sha256_file(dst_exe),
        "audio_service_sha256": sha256_file(drv_exe),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    try:
        with open(os.path.join(target_dir, "install_manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)
    except Exception:
        pass


def probe_system_audio_drivers() -> dict:
    """Queries live WHQL usbip-win2 + OpenMixerAudio service + PnP Code-43 health once."""
    health = get_usbip_driver_health()
    _, _, has_c43 = check_pnp_6_ports()
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    rc_svc = subprocess.run(
        ["sc.exe", "query", "OpenMixerAudio"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=5, startupinfo=si, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).returncode
    return {"health": health, "has_c43": has_c43, "svc_exists": (rc_svc == 0)}


def analyze_update_diff(
    target_dir: str,
    reg_version: str = "",
    live_probe: bool = True,
    cached_probe: dict | None = None,
) -> dict:
    """
    Compares bundled v0.7 components against the existing target_dir + live system state
    so untouched drivers/ports are cleanly skipped during app/UI-only updates.
    """
    inst_exe = os.path.join(target_dir, "OpenMixer.exe") if target_dir else ""
    inst_drv = os.path.join(target_dir, "driver", "OpenMixerAudioService.exe") if target_dir else ""
    manifest = read_install_manifest(target_dir) if target_dir else {}

    src_exe = get_bundled_resource("OpenMixer.exe")
    src_drv = get_bundled_resource("OpenMixerAudioService.exe")

    has_exe = bool(inst_exe and os.path.isfile(inst_exe))
    has_drv = bool(inst_drv and os.path.isfile(inst_drv))
    is_upgrade = has_exe or bool(manifest)

    app_sha_same = bool(has_exe and src_exe and sha256_file(inst_exe) == sha256_file(src_exe))
    app_needs_update = (not has_exe) or (manifest.get("app_version") != APP_VERSION) or (not app_sha_same)

    if cached_probe is not None:
        health = cached_probe["health"]
        has_c43 = cached_probe["has_c43"]
        svc_exists = cached_probe["svc_exists"]
    elif live_probe:
        pr = probe_system_audio_drivers()
        health = pr["health"]
        has_c43 = pr["has_c43"]
        svc_exists = pr["svc_exists"]
    else:
        health = {"healthy": True, "filter_running": True, "need_reboot": False}
        has_c43 = False
        svc_exists = True

    manifest_usbip = manifest.get("usbip_driver_version", "")
    usbip_ver_ok = (manifest_usbip == USBIP_DRIVER_VERSION) or (not manifest and is_upgrade)
    usbip_needs_update = not (
        bool(health.get("healthy")) and bool(health.get("filter_running"))
        and not bool(health.get("need_reboot")) and usbip_ver_ok
    )

    drv_sha_same = bool(has_drv and src_drv and sha256_file(inst_drv) == sha256_file(src_drv))
    manifest_svc = manifest.get("audio_service_version", "")
    svc_ver_ok = (manifest_svc == AUDIO_SERVICE_VERSION) or drv_sha_same
    ports_needs_update = not (
        has_drv and svc_ver_ok and svc_exists and (not has_c43) and (not usbip_needs_update)
    )

    any_drv = usbip_needs_update or ports_needs_update
    prev_lbl = f"v{manifest.get('app_version') or reg_version or 'korábbi'}" if is_upgrade else "nincs"
    lines = [
        f"• Alkalmazás (UI / OpenMixer.exe):  {'Frissítés (' + prev_lbl + ' → ' + APP_VERSION_TAG + ')' if app_needs_update else 'Naprakész (' + APP_VERSION_TAG + ')'}",
        f"• WHQL Driver (usbip-win2):         {'Telepítés / Javítás (' + USBIP_DRIVER_VERSION + ')' if usbip_needs_update else 'Változatlan (' + USBIP_DRIVER_VERSION + ' aktív) — kihagyva'}",
        f"• 6 Hangport (OpenMixerAudio):      {'Telepítés / Frissítés (v' + AUDIO_SERVICE_VERSION + ')' if ports_needs_update else 'Változatlan (v' + AUDIO_SERVICE_VERSION + ' aktív) — kihagyva'}",
    ]
    return {
        "is_upgrade": is_upgrade,
        "app_needs_update": app_needs_update,
        "usbip_needs_update": usbip_needs_update,
        "ports_needs_update": ports_needs_update,
        "any_driver_or_port_change": any_drv,
        "summary_lines": lines,
    }


def stop_running_openmixer():
    """Cleanly terminates any running OpenMixer.exe so the binary can be updated safely."""
    try:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        subprocess.run(
            ["taskkill", "/F", "/IM", "OpenMixer.exe"],
            capture_output=True, timeout=5,
            startupinfo=si, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        time.sleep(0.5)
    except Exception:
        pass


class OpenMixerInstallerApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.w = 604
        self.h = 612
        self.root.title(f"{APP_NAME} {APP_VERSION_TAG} — Telepítő & Frissítő")
        self.root.configure(bg=BG_MAIN)
        self.root.resizable(False, False)

        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.root.geometry(f"{self.w}x{self.h}+{(sw - self.w) // 2}+{(sh - self.h) // 2 - 20}")

        ico = get_bundled_resource("openmixer.ico")
        if ico:
            try:
                self.root.iconbitmap(ico)
            except Exception:
                pass

        self.reg_install_dir, self.reg_version = detect_existing_install()
        default_dir = self.reg_install_dir or os.path.join(
            os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
            "Programs",
            "OpenMixer",
        )

        def _ver_tuple(v: str):
            try:
                return tuple(int(x) for x in v.split(".") if x.isdigit())
            except Exception:
                return (0, 0)

        autostart_default = detect_autostart_enabled() if (self.reg_install_dir and _ver_tuple(self.reg_version) >= (0, 4)) else True

        self.install_dir_var = tk.StringVar(value=default_dir)
        self.setup_ports_var = tk.BooleanVar(value=True)
        self.autostart_var = tk.BooleanVar(value=autostart_default)
        self.desktop_lnk_var = tk.BooleanVar(value=True)
        self.startmenu_lnk_var = tk.BooleanVar(value=True)
        self.register_app_var = tk.BooleanVar(value=True)
        self.launch_after_var = tk.BooleanVar(value=True)

        self.installing = False
        self.is_update_mode = False
        self.needs_reboot = False
        self.port_verify_summary = ""
        self.installed_exe_path = ""
        self.last_diff: dict = {}
        self.live_diff_probe = True
        self._cached_sys_probe: dict | None = probe_system_audio_drivers()
        self._ui_queue: "queue.Queue[tuple]" = queue.Queue()

        self._build_ui()
        self.install_dir_var.trace_add("write", lambda *_: self._refresh_install_mode())
        self._refresh_install_mode()
        self.root.after(40, self._drain_ui_queue)

    def _build_ui(self):
        hdr = tk.Frame(self.root, bg=BG_HEADER, height=70)
        hdr.pack(fill=tk.X)
        hdr.pack_propagate(False)

        brand = tk.Frame(hdr, bg=BG_HEADER)
        brand.place(x=18, y=10)
        tk.Label(brand, text="OPEN", font=("Segoe UI", 12, "bold"), bg=ORANGE, fg="#ffffff", padx=6, pady=1).pack(side=tk.LEFT)
        tk.Label(brand, text="MIXER", font=("Segoe UI", 12, "bold"), bg=BG_HEADER, fg="#e4eef7", padx=3).pack(side=tk.LEFT)
        tk.Label(brand, text=" Potato", font=("Georgia", 15, "bold italic"), bg=BG_HEADER, fg="#eadbc0").pack(side=tk.LEFT, padx=(4, 8))
        self.lbl_mode_badge = tk.Label(brand, text=f"TELEPÍTŐ {APP_VERSION_TAG}",
                                       font=("Segoe UI", 8, "bold"), bg=MINT_BG, fg=MINT, padx=8, pady=2)
        self.lbl_mode_badge.pack(side=tk.LEFT, pady=2)

        tk.Label(hdr, text="Automatikus driver + 6 OpenMixer hangport telepítés · Konfiguráció megőrzése",
                 font=("Segoe UI", 8), fg=TEXT_DIM, bg=BG_HEADER).place(x=18, y=45)

        tk.Frame(self.root, bg=BORDER_COL, height=1).pack(fill=tk.X)

        body = tk.Frame(self.root, bg=BG_MAIN)
        body.pack(fill=tk.BOTH, expand=True, padx=22, pady=12)

        self.mode_banner = tk.Label(
            body, text="", font=("Segoe UI", 8, "bold"),
            bg=CYAN_BG, fg=CYAN, anchor="w", justify="left", wraplength=540, padx=10, pady=6
        )
        self.mode_banner.pack(fill=tk.X, pady=(0, 8))

        diff_box = tk.Frame(body, bg=BG_WELL, bd=1, relief=tk.SOLID, padx=10, pady=6)
        diff_box.pack(fill=tk.X, pady=(0, 10))
        tk.Label(diff_box, text="VERZIÓ-KÜLÖNBSÉG (SMART DIFF) ELEMZÉS:", font=("Segoe UI", 7, "bold"),
                 fg=TEXT_DIM, bg=BG_WELL, anchor="w").pack(fill=tk.X)
        self.lbl_diff = tk.Label(
            diff_box, text="", font=("Consolas", 8),
            fg=TEXT_MAIN, bg=BG_WELL, anchor="w", justify="left"
        )
        self.lbl_diff.pack(fill=tk.X, pady=(2, 0))

        tk.Label(body, text="Telepítési / Frissítési mappa:", font=("Segoe UI", 9, "bold"),
                 fg=TEXT_MAIN, bg=BG_MAIN, anchor="w").pack(fill=tk.X, pady=(0, 5))

        path_row = tk.Frame(body, bg=BG_MAIN)
        path_row.pack(fill=tk.X, pady=(0, 12))

        self.entry_dir = tk.Entry(
            path_row, textvariable=self.install_dir_var,
            font=("Segoe UI", 9), bg=BG_WELL, fg=TEXT_MAIN,
            insertbackground="#ffffff", relief=tk.FLAT, bd=6
        )
        self.entry_dir.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))

        self.btn_browse = tk.Button(
            path_row, text="Tallózás…", font=("Segoe UI", 9, "bold"),
            bg="#314457", fg=TEXT_MAIN, activebackground="#3f576f", activeforeground="#ffffff",
            relief=tk.FLAT, padx=14, pady=5, cursor="hand2", command=self._browse_dir
        )
        self.btn_browse.pack(side=tk.RIGHT)

        opts = tk.Frame(body, bg="#1e2a36", bd=1, relief=tk.SOLID, padx=12, pady=10)
        opts.pack(fill=tk.X, pady=(0, 12))

        cb_kw = dict(
            bg="#1e2a36", fg=TEXT_MAIN, selectcolor=BG_WELL,
            activebackground="#1e2a36", activeforeground=TEXT_MAIN,
            font=("Segoe UI", 9), anchor="w", cursor="hand2"
        )
        self.chk_ports = tk.Checkbutton(
            opts, text="OpenMixer saját virtuális hangportok automatikus telepítése (6 port)",
            variable=self.setup_ports_var, **cb_kw
        )
        self.chk_ports.pack(fill=tk.X, pady=2)

        self.chk_autostart = tk.Checkbutton(
            opts, text="Gyors automatikus indítás a Windows bekapcsolásakor (azonnali)",
            variable=self.autostart_var, **cb_kw
        )
        self.chk_autostart.pack(fill=tk.X, pady=2)

        self.chk_desk = tk.Checkbutton(opts, text="Asztali parancsikon létrehozása (OpenMixer Potato)",
                                       variable=self.desktop_lnk_var, **cb_kw)
        self.chk_desk.pack(fill=tk.X, pady=2)

        self.chk_start = tk.Checkbutton(opts, text="Start menü parancsikon létrehozása",
                                        variable=self.startmenu_lnk_var, **cb_kw)
        self.chk_start.pack(fill=tk.X, pady=2)

        self.chk_reg = tk.Checkbutton(opts, text="Regisztrálás a Windows Telepített alkalmazások közé (Uninstall)",
                                      variable=self.register_app_var, **cb_kw)
        self.chk_reg.pack(fill=tk.X, pady=2)

        self.chk_run = tk.Checkbutton(opts, text="OpenMixer.exe indítása befejezés után (ha nem kell újraindítás)",
                                      variable=self.launch_after_var, **cb_kw)
        self.chk_run.pack(fill=tk.X, pady=2)

        self.lbl_status = tk.Label(body, text="Készen áll.", font=("Segoe UI", 8),
                                   fg=MINT, bg=BG_MAIN, anchor="w", justify="left", wraplength=540)
        self.lbl_status.pack(fill=tk.X, pady=(2, 4))

        self.prog_cv = tk.Canvas(body, height=16, bg=BG_WELL, highlightthickness=1, highlightbackground=BORDER_COL)
        self.prog_cv.pack(fill=tk.X)
        self._set_progress(0.0)

        tk.Frame(self.root, bg=BORDER_COL, height=1).pack(fill=tk.X)
        foot = tk.Frame(self.root, bg=BG_HEADER, height=56)
        foot.pack(fill=tk.X, side=tk.BOTTOM)
        foot.pack_propagate(False)

        self.btn_cancel = tk.Button(
            foot, text="Mégse", font=("Segoe UI", 9),
            bg="#2b3a48", fg=TEXT_MAIN, activebackground="#3b4f62", activeforeground="#ffffff",
            relief=tk.FLAT, padx=18, pady=6, cursor="hand2", command=self.root.destroy
        )
        self.btn_cancel.pack(side=tk.RIGHT, padx=(6, 18), pady=11)

        self.btn_install = tk.Button(
            foot, text=f"Telepítés ({APP_VERSION_TAG})", font=("Segoe UI", 9, "bold"),
            bg="#1e6b4f", fg="#ffffff", activebackground="#278a66", activeforeground="#ffffff",
            relief=tk.FLAT, padx=24, pady=6, cursor="hand2", command=self._start_install
        )
        self.btn_install.pack(side=tk.RIGHT, padx=6, pady=11)

    def _refresh_install_mode(self):
        target = self.install_dir_var.get().strip()
        existing_exe = os.path.isfile(os.path.join(target, "OpenMixer.exe")) if target else False
        existing_cfg = os.path.isfile(os.path.join(target, "openmixer_config.json")) if target else False
        diff = analyze_update_diff(
            target, self.reg_version, live_probe=self.live_diff_probe,
            cached_probe=(self._cached_sys_probe if self.live_diff_probe else None),
        )
        self.last_diff = diff

        if existing_exe or (self.reg_install_dir and os.path.normcase(target) == os.path.normcase(self.reg_install_dir)):
            self.is_update_mode = True
            prev_v = f"v{self.reg_version}" if self.reg_version else "korábbi verzió"
            self.lbl_mode_badge.config(text=f"FRISSÍTÉS {prev_v} → {APP_VERSION_TAG}", bg=CYAN_BG, fg=CYAN)
            cfg_note = "openmixer_config.json 100%-ban megmarad (+ biztonsági mentés)" if existing_cfg else "meglévő beállítások és felvételek megőrzése"
            self.mode_banner.config(
                text=f"↻  Meglévő telepítés észlelve ({prev_v} → {APP_VERSION_TAG}) · {cfg_note}",
                bg=CYAN_BG, fg=CYAN
            )
            self.setup_ports_var.set(bool(diff["any_driver_or_port_change"]))
            if diff["any_driver_or_port_change"]:
                self.chk_ports.config(text="OpenMixer hangportok / driver frissítése és javítása (változás észlelve)")
            else:
                self.chk_ports.config(text="Hangportok / driverek újratelepítése (változatlan — kihagyva, gyors frissítés)")
            self.btn_install.config(text=f"Frissítés ({APP_VERSION_TAG})", bg="#1d5f7a", activebackground="#257a9c")
        else:
            self.is_update_mode = False
            self.lbl_mode_badge.config(text=f"TELEPÍTŐ {APP_VERSION_TAG}", bg=MINT_BG, fg=MINT)
            self.mode_banner.config(
                text=f"✦  Új telepítés ({APP_VERSION_TAG}) · A driverek és a 6 hangport automatikusan települnek.",
                bg=MINT_BG, fg=MINT
            )
            self.setup_ports_var.set(True)
            self.chk_ports.config(text="OpenMixer saját virtuális hangportok automatikus telepítése (6 port)")
            self.btn_install.config(text=f"Telepítés ({APP_VERSION_TAG})", bg="#1e6b4f", activebackground="#278a66")

        self.lbl_diff.config(text="\n".join(diff["summary_lines"]))

    def _set_progress(self, frac: float):
        self.prog_cv.delete("all")
        w = self.prog_cv.winfo_width() or 540
        fill_w = int(max(0.0, min(1.0, frac)) * (w - 2))
        if fill_w > 0:
            col = AMBER if self.needs_reboot else (CYAN if self.is_update_mode else MINT)
            self.prog_cv.create_rectangle(1, 1, 1 + fill_w, 15, fill=col, outline="")

    def _browse_dir(self):
        cur = self.install_dir_var.get().strip()
        init_d = cur if os.path.isdir(cur) else (os.path.dirname(cur) if os.path.isdir(os.path.dirname(cur)) else os.path.expanduser("~"))
        chosen = filedialog.askdirectory(title="Válaszd ki az OpenMixer telepítési / frissítési mappáját", initialdir=init_d)
        if chosen:
            chosen = os.path.normpath(chosen)
            if not os.path.isfile(os.path.join(chosen, "OpenMixer.exe")):
                base = os.path.basename(chosen).lower()
                if base != "openmixer" and os.path.isdir(chosen) and os.listdir(chosen):
                    chosen = os.path.join(chosen, "OpenMixer")
            self.install_dir_var.set(chosen)

    def _set_controls_enabled(self, enabled: bool):
        st = tk.NORMAL if enabled else tk.DISABLED
        for w in (self.entry_dir, self.btn_browse, self.chk_ports, self.chk_autostart, self.chk_desk, self.chk_start, self.chk_reg, self.chk_run, self.btn_install):
            w.config(state=st)

    def _start_install(self):
        if self.installing:
            return
        target_dir = self.install_dir_var.get().strip()
        if not target_dir:
            messagebox.showwarning("Hiányzó mappa", "Kérlek adj meg egy érvényes mappát!")
            return

        src_exe = get_bundled_resource("OpenMixer.exe")
        if not src_exe:
            messagebox.showerror("Hiányzó csomag", "A beágyazott OpenMixer.exe nem található a telepítőben!")
            return

        if self.setup_ports_var.get() and not is_admin():
            messagebox.showwarning(
                "Rendszergazdai jogosultság szükséges",
                "A virtuális hangport-driverek automatikus telepítéséhez futtasd a telepítőt Rendszergazdaként!"
            )
            return

        self.needs_reboot = False
        self.installing = True
        self._set_controls_enabled(False)
        threading.Thread(target=self._run_worker, args=(target_dir, src_exe), daemon=True).start()

    def _drain_ui_queue(self):
        try:
            while True:
                kind, payload = self._ui_queue.get_nowait()
                if kind == "progress":
                    frac, msg, color = payload
                    self._set_progress(frac)
                    self.lbl_status.config(text=msg, fg=color)
                elif kind == "complete":
                    self._on_complete()
                elif kind == "perm_err":
                    target_dir = payload
                    self._set_controls_enabled(True)
                    messagebox.showerror(
                        "Jogosultsági hiba",
                        f"Nincs jogosultság a mappába való íráshoz:\n{target_dir}\n\n"
                        "Válassz másik mappát, vagy futtasd a telepítőt Rendszergazdaként!"
                    )
                elif kind == "err":
                    self._set_controls_enabled(True)
                    messagebox.showerror("Telepítési hiba", f"Sikertelen művelet:\n\n{payload}")
        except queue.Empty:
            pass
        if self.root.winfo_exists():
            self.root.after(40, self._drain_ui_queue)

    def _ui_update(self, frac: float, msg: str, color: str = MINT):
        self._ui_queue.put(("progress", (frac, msg, color)))

    def _copy_with_retry(self, src: str, dst: str, retries: int = 6):
        last_err = None
        for _ in range(retries):
            try:
                shutil.copy2(src, dst)
                return
            except PermissionError as e:
                last_err = e
                time.sleep(0.35)
        if last_err:
            raise last_err

    def _run_hidden(self, args: list, timeout_sec: int = 60) -> tuple[int, str]:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        res = subprocess.run(
            args,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout_sec,
            startupinfo=si, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
        return res.returncode, out

    def _restart_audiosrv_cleanly(self):
        """Restarts Windows Audio (Audiosrv) so audiodg.exe drops any stale KS pin locks before OpenMixer ports attach."""
        try:
            rc, _ = self._run_hidden(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", "Restart-Service Audiosrv -Force"],
                timeout_sec=25,
            )
            if rc != 0:
                self._run_hidden(["sc.exe", "stop", "Audiosrv"], timeout_sec=12)
                time.sleep(1.5)
                self._run_hidden(["sc.exe", "start", "Audiosrv"], timeout_sec=12)
            time.sleep(1.5)
        except Exception:
            pass

    def _install_drivers_and_ports(self, target_dir: str, dst_exe: str):
        """
        Strict WHQL driver repair + native unidirectional OpenMixerAudioService +
        ROOT\\USB\\0001 Code-43 recovery + live 6/6 bidirectional audio verification.
        """
        health = get_usbip_driver_health()
        reboot_needed = bool(health.get("need_reboot", False))

        # Step A: If ANY required component (usbip.exe, usbip2_ude, OR usbip2_filter) is missing,
        # cleanly uninstall the damaged package and perform a fresh WHQL USBip install!
        if not health.get("healthy", False):
            if os.path.isfile(USBIP_UNINSTALLER):
                self._ui_update(0.44, "Sérült / hiányos hangillesztő tiszta eltávolítása…", AMBER)
                self._run_hidden([USBIP_UNINSTALLER, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], timeout_sec=120)
                time.sleep(3.5)

            usbip_setup = get_bundled_resource("USBip-0.9.8.1-x64.exe")
            if not usbip_setup:
                raise RuntimeError("A beágyazott USBip-0.9.8.1-x64.exe illesztő nem található!")

            self._ui_update(0.52, "WHQL hangillesztő (usbip2_ude + usbip2_filter) tiszta telepítése…", CYAN)
            rc, out = self._run_hidden(
                [
                    usbip_setup,
                    "/VERYSILENT",
                    "/SUPPRESSMSGBOXES",
                    "/NORESTART",
                    "/SP-",
                    "/COMPONENTS=main,client",
                ],
                timeout_sec=180,
            )
            if rc not in (0, 3010):
                raise RuntimeError(f"usbip-win2 telepítési hiba (kód: {rc}):\n{out}")

            time.sleep(2.5)
            post = get_usbip_driver_health()
            if not post.get("ude_ok") or not post.get("filter_ok"):
                missing = []
                if not post.get("ude_ok"):
                    missing.append("usbip2_ude")
                if not post.get("filter_ok"):
                    missing.append("usbip2_filter")
                raise RuntimeError(
                    "Az USB/IP hangillesztő telepítése hiányos maradt ("
                    + ", ".join(missing)
                    + "). Kérlek indítsd újra a gépet, majd futtasd újra a telepítőt!"
                )
            reboot_needed = True

        # Step B: Stage native OpenMixerAudioService.exe & register Windows Service (cleans up legacy VirtualCables)
        src_svc = get_bundled_resource("OpenMixerAudioService.exe")
        if src_svc:
            drv_dir = os.path.join(target_dir, "driver")
            os.makedirs(drv_dir, exist_ok=True)
            drv_exe_dst = os.path.join(drv_dir, "OpenMixerAudioService.exe")
            self._copy_with_retry(src_svc, drv_exe_dst)

            # Remove obsolete v0.5 VirtualCables artifacts cleanly
            for old_f in ("VirtualCables.exe", "openmixer_cables.toml", "OpenMixerPortSync.ps1"):
                old_p = os.path.join(drv_dir, old_f)
                if os.path.isfile(old_p):
                    try:
                        os.remove(old_p)
                    except Exception:
                        pass

            self._ui_update(0.62, "6 egyirányú OpenMixer hangport szolgáltatás telepítése…", CYAN)
            rc, out = self._run_hidden([drv_exe_dst, "--install-service"], timeout_sec=45)
            if rc != 0:
                raise RuntimeError(f"OpenMixerAudio szolgáltatás telepítési hiba (kód: {rc}):\n{out}")

        # Step C: Re-evaluate reboot vs live hub reset + paced verification
        h_now = get_usbip_driver_health()
        if h_now.get("need_reboot") or not h_now.get("filter_running"):
            reboot_needed = True

        if reboot_needed:
            self._ui_update(0.78, "usbip2_filter + OpenMixerAudio előkészítve — aktiválás újraindítás után…", AMBER)
            stop_all_virtual_audio_services()
            self.needs_reboot = True
            self.port_verify_summary = ""
            return

        # Filter driver IS running! Clear any wedged VID_0000 Code-43 hub state, refresh Audiosrv locks, start OpenMixerAudio, and verify!
        self._ui_update(0.66, "USB/IP hub és Windows hangszolgáltatás frissítése…", CYAN)
        reset_usbip_root_hub_if_broken()
        self._restart_audiosrv_cleanly()

        self._ui_update(0.70, "OpenMixerAudio indítása és a 6 egyirányú port csatlakoztatása…", MINT)
        self._run_hidden(["sc.exe", "start", "OpenMixerAudio"], timeout_sec=15)

        def on_cable_step(cid: int, cname: str):
            self._ui_update(0.70 + cid * 0.015, f"Port csatlakoztatása ({cid}/6): {cname}…", CYAN)

        ok_n, pnp_msg = paced_attach_all_6_ports(progress_cb=on_cable_step)

        self._ui_update(0.81, "6/6 egyirányú végpont és kétirányú hangátvitel ellenőrzése…", CYAN)
        fd, rep_path = tempfile.mkstemp(prefix="openmixer_verify_", suffix=".json")
        os.close(fd)
        try:
            self._run_hidden([dst_exe, "--verify-ports", rep_path], timeout_sec=30)
            if os.path.isfile(rep_path):
                with open(rep_path, "r", encoding="utf-8") as f:
                    rep = json.load(f)
                ready = int(rep.get("ready_cables", 0))
                uni_ok = bool(rep.get("unidirectional_ok", False))
                audio_ok = bool(rep.get("audio_passthrough_ok", False))
                in_pk = float(rep.get("input_max_peak", 0.0))
                out_pk = float(rep.get("output_max_peak", 0.0))
                if ready == 6 and uni_ok and audio_ok:
                    self.port_verify_summary = (
                        f"✓ 6/6 egyirányú port + kétirányú hang ellenőrizve (in={in_pk:.3f}, B1={out_pk:.3f})!"
                    )
                else:
                    self.port_verify_summary = (
                        f"⚠ Ellenőrzés: {ready}/6 aktív port, egyirányú={'OK' if uni_ok else 'HIBA'}, "
                        f"hang={'OK' if audio_ok else 'NÉMA'} ({pnp_msg})"
                    )
            else:
                self.port_verify_summary = f"PnP állapot: {ok_n}/6 ({pnp_msg})"
        finally:
            try:
                os.remove(rep_path)
            except Exception:
                pass
        self.needs_reboot = False

    def _run_worker(self, target_dir: str, src_exe: str):
        try:
            self._ui_update(0.08, "Futó OpenMixer és virtuális hangport szolgáltatások leállítása…")
            stop_running_openmixer()
            if self.setup_ports_var.get():
                stop_all_virtual_audio_services()

            self._ui_update(0.15, f"Mappa előkészítése: {target_dir}…")
            os.makedirs(target_dir, exist_ok=True)

            # GUARANTEE CONFIG PRESERVATION ON UPDATE!
            cfg_path = os.path.join(target_dir, "openmixer_config.json")
            if os.path.isfile(cfg_path):
                self._ui_update(0.22, "Meglévő openmixer_config.json biztonsági mentése és megőrzése…", CYAN)
                bak_name = f"openmixer_config.pre_{APP_VERSION_TAG}.bak"
                try:
                    shutil.copy2(cfg_path, os.path.join(target_dir, bak_name))
                except Exception:
                    pass

            dst_exe = os.path.join(target_dir, "OpenMixer.exe")
            self._ui_update(0.36, f"OpenMixer.exe ({APP_VERSION_TAG}) másolása…")
            self._copy_with_retry(src_exe, dst_exe)

            src_ico = get_bundled_resource("openmixer.ico")
            dst_ico = os.path.join(target_dir, "openmixer.ico")
            if src_ico:
                self._copy_with_retry(src_ico, dst_ico)

            if self.setup_ports_var.get():
                self._install_drivers_and_ports(target_dir, dst_exe)
            elif self.is_update_mode:
                self.port_verify_summary = "✓ Csak az alkalmazás/UI frissült — a meglévő 6 OpenMixer hangport és WHQL driver változatlan maradt!"

            drv_exe_installed = os.path.join(target_dir, "driver", "OpenMixerAudioService.exe")
            write_install_manifest(target_dir, dst_exe, drv_exe_installed)

            self._ui_update(0.84, "Eltávolító (Uninstall.bat) frissítése…")
            desktop_lnk = os.path.join(os.path.expanduser("~"), "Desktop", "OpenMixer Potato.lnk")
            start_dir = os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs", "OpenMixer")
            start_lnk = os.path.join(start_dir, "OpenMixer Potato.lnk")
            uninstall_bat = os.path.join(target_dir, "Uninstall.bat")

            with open(uninstall_bat, "w", encoding="utf-8") as uf:
                drv_svc_exe = os.path.join(target_dir, "driver", "OpenMixerAudioService.exe")
                uf.write(
                    "@echo off\n"
                    f"title {APP_NAME} {APP_VERSION_TAG} Eltavolito\n"
                    "echo OpenMixer Potato eltavolitasa...\n"
                    "taskkill /F /IM OpenMixer.exe >nul 2>&1\n"
                    'schtasks /Delete /TN "OpenMixerPortSync" /F >nul 2>&1\n'
                    f'schtasks /Delete /TN "{AUTOSTART_TASK_NAME}" /F >nul 2>&1\n'
                    f'if exist "{drv_svc_exe}" "{drv_svc_exe}" --uninstall-service >nul 2>&1\n'
                    "sc stop OpenMixerAudio >nul 2>&1\n"
                    "sc delete OpenMixerAudio >nul 2>&1\n"
                    "sc stop VirtualCables >nul 2>&1\n"
                    "sc delete VirtualCables >nul 2>&1\n"
                    "timeout /t 1 /nobreak >nul\n"
                    f'del /F /Q "{desktop_lnk}" >nul 2>&1\n'
                    f'rmdir /S /Q "{start_dir}" >nul 2>&1\n'
                    f'reg delete "HKCU\\{UNINSTALL_REG_KEY}" /f >nul 2>&1\n'
                    f'reg delete "HKCU\\{RUN_REG_KEY}" /v "{RUN_REG_VALUE}" /f >nul 2>&1\n'
                    f'del /F /Q "{dst_exe}" >nul 2>&1\n'
                    f'del /F /Q "{dst_ico}" >nul 2>&1\n'
                    f'rmdir /S /Q "{os.path.join(target_dir, "driver")}" >nul 2>&1\n'
                    "echo OpenMixer Potato sikeresen eltavolitva! (A config/Recordings biztonsagban maradt.)\n"
                    "pause\n"
                    '(goto) 2>nul & del "%~f0"\n'
                )

            if self.desktop_lnk_var.get():
                self._ui_update(0.89, "Asztali parancsikon létrehozása…")
                try:
                    create_windows_shortcut(desktop_lnk, dst_exe, target_dir,
                                            dst_ico if os.path.isfile(dst_ico) else dst_exe,
                                            f"{APP_NAME} {APP_VERSION_TAG}")
                except Exception:
                    pass

            if self.startmenu_lnk_var.get():
                self._ui_update(0.93, "Start menü parancsikon létrehozása…")
                try:
                    create_windows_shortcut(start_lnk, dst_exe, target_dir,
                                            dst_ico if os.path.isfile(dst_ico) else dst_exe,
                                            f"{APP_NAME} {APP_VERSION_TAG}")
                except Exception:
                    pass

            if self.register_app_var.get():
                self._ui_update(0.95, f"Verzió ({APP_VERSION_TAG}) regisztrálása a Windowsnál…")
                register_uninstaller(target_dir, dst_exe, dst_ico, uninstall_bat)

            autostart_on = self.autostart_var.get()
            self._ui_update(
                0.98,
                "Automatikus Windows indítás beállítása…" if autostart_on else "Automatikus Windows indítás kikapcsolása…"
            )
            set_windows_autostart(autostart_on, dst_exe)

            self.installed_exe_path = dst_exe
            verb = "Frissítés" if self.is_update_mode else "Telepítés"
            if self.needs_reboot:
                self._ui_update(
                    1.0,
                    f"✓ {verb} kész ({APP_VERSION_TAG})! Az usbip2_filter és a 6 OpenMixer hangport aktiválásához indítsd újra a gépet!",
                    AMBER,
                )
            elif self.port_verify_summary:
                ok_col = MINT if self.port_verify_summary.startswith("✓") else AMBER
                self._ui_update(1.0, f"{self.port_verify_summary} (Config megőrizve)", ok_col)
            else:
                self._ui_update(1.0, f"✓ {verb} sikeres ({APP_VERSION_TAG})! Config 100%-ban megőrizve.", MINT)
            self._ui_queue.put(("complete", None))

        except PermissionError:
            self.installing = False
            self._ui_update(0.0, "Nincs írási jogosultság ehhez a mappához!", CORAL)
            self._ui_queue.put(("perm_err", target_dir))
        except Exception as exc:
            self.installing = False
            self._ui_update(0.0, f"Hiba történt: {exc}", CORAL)
            self._ui_queue.put(("err", str(exc)))

    def _on_complete(self):
        self.installing = False
        if self.needs_reboot:
            self.btn_install.config(
                text="Újraindítás most", state=tk.NORMAL,
                bg="#b86e14", activebackground="#d4821c",
                command=self._reboot_now,
            )
            self.btn_cancel.config(text="Később (Bezárás)")
        else:
            self.btn_install.config(
                text=f"OpenMixer {APP_VERSION_TAG} indítása", state=tk.NORMAL,
                command=self._launch_and_exit
            )
            self.btn_cancel.config(text="Bezárás")
            if self.launch_after_var.get():
                self._launch_and_exit()

    def _reboot_now(self):
        if not messagebox.askyesno(
            "Számítógép újraindítása",
            "A 6 saját OpenMixer virtuális hangport aktiválásához egyszeri újraindítás szükséges.\n\n"
            "Minden nyitott munkádat mentetted? Újraindíthatjuk a Windows-t most?"
        ):
            return
        try:
            subprocess.Popen(
                ["shutdown", "/r", "/t", "0"],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as e:
            messagebox.showerror("Újraindítás sikertelen", f"Kézzel indítsd újra a Windows-t!\n\n{e}")
        self.root.destroy()

    def _launch_and_exit(self):
        if self.installed_exe_path and os.path.isfile(self.installed_exe_path):
            try:
                subprocess.Popen(
                    [self.installed_exe_path],
                    cwd=os.path.dirname(self.installed_exe_path),
                    creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
                )
            except Exception:
                pass
        self.root.destroy()


def main():
    root = tk.Tk()
    OpenMixerInstallerApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
