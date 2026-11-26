"""
OpenMixer Potato - Own Dedicated Unidirectional Virtual Audio Ports Manager (v0.6)
Manages OpenMixer's independent Windows Playback & Recording endpoints
via native OpenMixerAudioService (UAC 2.0 over WHQL-signed usbip-win2):
  Virtual Inputs (Windows Playback ONLY -> UDP Bridge -> Strips 6..8):
    1. OpenMixer Input       (GAMES / Main PC Audio)    [VID_FFFF&PID_D001, Speaker-only]
    2. OpenMixer Aux Input   (AUX / Browser & Music)    [VID_FFFF&PID_D002, Speaker-only]
    3. OpenMixer VAIO3 Input (Stream / Chat)            [VID_FFFF&PID_D003, Speaker-only]
  Virtual Outputs (Buses B1..B3 -> UDP Bridge -> Windows Recording ONLY):
    4. OpenMixer B1                                     [VID_FFFF&PID_D004, Mic-only]
    5. OpenMixer B2                                     [VID_FFFF&PID_D005, Mic-only]
    6. OpenMixer B3                                     [VID_FFFF&PID_D006, Mic-only]
Includes strict driver health verification (usbip2_ude + usbip2_filter),
ROOT\\USB\\0001 Code-43 recovery, and paced 1-by-1 PnP attach.
"""

import os
import re
import sys
import time
import shutil
import socket
import subprocess
from typing import Callable, Dict, List, Optional, Tuple

OPENMIXER_VIRTUAL_CABLES = [
    {"id": 1, "pid": "D001", "serial": "OMIX-SPK1", "name": "OpenMixer Input",       "role": "strip", "direction": "render",  "index": 5},
    {"id": 2, "pid": "D002", "serial": "OMIX-SPK2", "name": "OpenMixer Aux Input",   "role": "strip", "direction": "render",  "index": 6},
    {"id": 3, "pid": "D003", "serial": "OMIX-SPK3", "name": "OpenMixer VAIO3 Input", "role": "strip", "direction": "render",  "index": 7},
    {"id": 4, "pid": "D004", "serial": "OMIX-MIC1", "name": "OpenMixer B1",          "role": "bus",   "direction": "capture", "index": 5},
    {"id": 5, "pid": "D005", "serial": "OMIX-MIC2", "name": "OpenMixer B2",          "role": "bus",   "direction": "capture", "index": 6},
    {"id": 6, "pid": "D006", "serial": "OMIX-MIC3", "name": "OpenMixer B3",          "role": "bus",   "direction": "capture", "index": 7},
]

VIRTUAL_STRIP_PORT_NAMES = {
    5: "OpenMixer Input",
    6: "OpenMixer Aux Input",
    7: "OpenMixer VAIO3 Input",
}

VIRTUAL_BUS_PORT_NAMES = {
    5: "OpenMixer B1",
    6: "OpenMixer B2",
    7: "OpenMixer B3",
}

USBIP_EXE = r"C:\Program Files\USBip\usbip.exe"
USBIP_UNINSTALLER = r"C:\Program Files\USBip\unins000.exe"


def _hidden_startupinfo():
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return si


def _run_silent(args: List[str], timeout_sec: int = 8) -> Tuple[int, str]:
    try:
        res = subprocess.run(
            args,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout_sec,
            startupinfo=_hidden_startupinfo(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return res.returncode, ((res.stdout or "") + "\n" + (res.stderr or ""))
    except Exception as e:
        return -1, str(e)


def get_virtual_port_meta(device_name: Optional[str]) -> Optional[Dict]:
    if not device_name:
        return None
    low = device_name.strip().lower()
    if "openmixer" not in low:
        return None
    for c in OPENMIXER_VIRTUAL_CABLES:
        if _matches_cable_name(low, c["name"].lower()):
            return c
    return None


def find_audio_service_exe(app_dir: str) -> Optional[str]:
    candidates = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(sys._MEIPASS, "driver", "OpenMixerAudioService.exe"))
        candidates.append(os.path.join(sys._MEIPASS, "OpenMixerAudioService.exe"))
    candidates.append(os.path.join(app_dir, "driver", "OpenMixerAudioService.exe"))
    candidates.append(os.path.join(app_dir, "OpenMixerAudioService.exe"))
    candidates.append(os.path.join(app_dir, "drivers", "openmixer_audio", "OpenMixerAudioService.exe"))
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def check_usbip_reboot_needed() -> Tuple[bool, str]:
    """
    Detects whether Windows requires a reboot before usbip-win2 virtual USB Audio 2.0
    cables can attach and stream cleanly:
      1) Any USB Root Hub (USB\\ROOT_HUB30) has DN_NEED_RESTART (bit 0x100).
      2) usbip2_filter kernel service exists, is STOPPED, and has WIN32_EXIT_CODE 31 (0x1f).
    """
    ps_cmd = (
        "$hubs = Get-PnpDevice -ErrorAction SilentlyContinue | "
        "Where-Object { $_.InstanceId -match 'ROOT_HUB30' }; "
        "foreach ($h in $hubs) { "
        "$p = Get-PnpDeviceProperty -InstanceId $h.InstanceId -KeyName DEVPKEY_Device_DevNodeStatus -ErrorAction SilentlyContinue; "
        "if ($p -and (($p.Data -band 0x100) -ne 0)) { Write-Output 'NEED_RESTART'; exit 0 } "
        "}"
    )
    _, out_ps = _run_silent(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd], timeout_sec=7)
    if "NEED_RESTART" in out_ps:
        return True, "USB 3.0 Root Hub újraindításra vár (usbip2_filter)"

    rc_sc, out_sc = _run_silent(["sc.exe", "query", "usbip2_filter"], timeout_sec=4)
    if rc_sc == 0 and "STOPPED" in out_sc.upper():
        if "0x1f" in out_sc.lower() or ": 31 " in out_sc or ": 31\r" in out_sc or ": 31\n" in out_sc:
            return True, "usbip2_filter kernel driver újraindításra vár"

    return False, ""


def get_usbip_driver_health() -> Dict[str, object]:
    """
    Strictly verifies EVERY component of usbip-win2 needed for real UAC2 audio:
      - exe_ok: C:\\Program Files\\USBip\\usbip.exe exists
      - ude_ok: usbip2_ude kernel driver service is registered
      - filter_ok: usbip2_filter kernel driver service is registered AND usbip2_filter.inf is in DriverStore
      - filter_running: usbip2_filter is currently RUNNING
      - need_reboot: Root Hub DN_NEED_RESTART or filter pending reboot
      - healthy: exe_ok and ude_ok and filter_ok
    """
    exe_ok = os.path.isfile(USBIP_EXE)

    rc_ude, out_ude = _run_silent(["sc.exe", "query", "usbip2_ude"], timeout_sec=4)
    ude_ok = (rc_ude == 0 and "usbip2_ude" in out_ude.lower())

    rc_flt, out_flt = _run_silent(["sc.exe", "query", "usbip2_filter"], timeout_sec=4)
    flt_svc_ok = (rc_flt == 0 and "usbip2_filter" in out_flt.lower())
    filter_running = (rc_flt == 0 and "RUNNING" in out_flt.upper())

    rc_pnp, out_pnp = _run_silent(["pnputil.exe", "/enum-drivers"], timeout_sec=6)
    flt_inf_ok = ("usbip2_filter.inf" in out_pnp.lower()) if rc_pnp == 0 else flt_svc_ok

    filter_ok = flt_svc_ok and flt_inf_ok
    need_rb, rb_reason = check_usbip_reboot_needed()

    return {
        "exe_ok": exe_ok,
        "ude_ok": ude_ok,
        "filter_ok": filter_ok,
        "filter_running": filter_running,
        "need_reboot": need_rb,
        "reboot_reason": rb_reason,
        "healthy": bool(exe_ok and ude_ok and filter_ok),
    }


def is_usbip_installed() -> bool:
    return bool(get_usbip_driver_health()["healthy"])


def is_openmixer_audio_service_running() -> bool:
    rc, out = _run_silent(["sc.exe", "query", "OpenMixerAudio"], timeout_sec=4)
    return rc == 0 and "RUNNING" in out.upper()


def stop_all_virtual_audio_services():
    """Stops both OpenMixerAudio and legacy VirtualCables services and detaches all USB/IP ports."""
    for svc in ("OpenMixerAudio", "VirtualCables"):
        _run_silent(["sc.exe", "stop", svc], timeout_sec=8)
    for img in ("OpenMixerAudioService.exe", "VirtualCables.exe"):
        _run_silent(["taskkill", "/F", "/IM", img], timeout_sec=5)
    if os.path.isfile(USBIP_EXE):
        _run_silent([USBIP_EXE, "detach", "-a"], timeout_sec=6)


# Backward-compatible alias
stop_vcables_and_detach = stop_all_virtual_audio_services


def check_pnp_6_ports() -> Tuple[int, List[str], bool]:
    """
    Inspects Windows PnP tree for:
      - Valid MEDIA devices VID_FFFF&PID_D001..D006 with Status == 'OK' and ProblemCode == 0
      - Broken USB\\VID_0000&PID_0000 or ProblemCode != 0 children under ROOT\\USB\\0001
    Returns (ok_count, ok_pids_list, has_code43).
    """
    ps_cmd = (
        "$okPids = @(); $code43 = $false; "
        "$devs = Get-PnpDevice -Class MEDIA -PresentOnly -ErrorAction SilentlyContinue | "
        "Where-Object { $_.InstanceId -match 'VID_FFFF&PID_D00([1-6])' }; "
        "foreach ($d in $devs) { "
        "$pr = (Get-PnpDeviceProperty -InstanceId $d.InstanceId -KeyName DEVPKEY_Device_ProblemCode -ErrorAction SilentlyContinue).Data; "
        "if ($d.Status -eq 'OK' -and ($pr -eq $null -or $pr -eq 0)) { "
        "if ($d.InstanceId -match 'PID_(D00[1-6])') { $okPids += $matches[1] } "
        "} else { $code43 = $true } "
        "}; "
        "$hub = (Get-PnpDeviceProperty -InstanceId 'ROOT\\USB\\0001' -KeyName DEVPKEY_Device_Children -ErrorAction SilentlyContinue).Data; "
        "foreach ($rh in $hub) { "
        "$kids = (Get-PnpDeviceProperty -InstanceId $rh -KeyName DEVPKEY_Device_Children -ErrorAction SilentlyContinue).Data; "
        "foreach ($k in $kids) { "
        "$kd = Get-PnpDevice -InstanceId $k -ErrorAction SilentlyContinue; "
        "$kp = (Get-PnpDeviceProperty -InstanceId $k -KeyName DEVPKEY_Device_ProblemCode -ErrorAction SilentlyContinue).Data; "
        "if ($k -match 'VID_0000' -or ($kp -ne $null -and $kp -ne 0) -or ($kd -and $kd.Status -ne 'OK')) { $code43 = $true } "
        "} "
        "}; "
        "$uniq = @($okPids | Select-Object -Unique | Sort-Object); "
        "Write-Output ('OK=' + ($uniq -join ',')); "
        "Write-Output ('C43=' + $code43)"
    )
    _, out = _run_silent(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd], timeout_sec=8)
    ok_pids: List[str] = []
    has_c43 = False
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("OK="):
            raw = line[3:].strip()
            ok_pids = [x for x in raw.split(",") if x]
        elif line.startswith("C43="):
            has_c43 = (line[4:].strip().lower() == "true")
    return len(ok_pids), ok_pids, has_c43


def reset_usbip_root_hub_if_broken() -> bool:
    """Restarts ROOT\\USB\\0001 if wedged USB\\VID_0000&PID_0000 children exist (requires Admin)."""
    _, _, has_c43 = check_pnp_6_ports()
    if not has_c43:
        return True
    if os.path.isfile(USBIP_EXE):
        _run_silent([USBIP_EXE, "detach", "-a"], timeout_sec=6)
        time.sleep(0.5)
    rc, _ = _run_silent(["pnputil.exe", "/restart-device", r"ROOT\USB\0001"], timeout_sec=15)
    time.sleep(3.0)
    return rc == 0


def _find_attached_usbip_port(bus_id: str) -> Optional[str]:
    if not os.path.isfile(USBIP_EXE):
        return None
    _, out = _run_silent([USBIP_EXE, "port"], timeout_sec=5)
    cur_port = None
    for line in out.splitlines():
        s = line.strip()
        m = re.match(r"^Port\s+(\d+)\s*:", s, re.IGNORECASE)
        if m:
            cur_port = m.group(1)
        elif f"127.0.0.1:3240/{bus_id}" in s and cur_port is not None:
            return cur_port
    return None


def paced_attach_all_6_ports(
    progress_cb: Optional[Callable[[int, str], None]] = None
) -> Tuple[int, str]:
    """
    Waits for OpenMixerAudio TCP 127.0.0.1:3240, clears any wedged VID_0000 hub state,
    and verifies/attaches all 6 unidirectional OpenMixer UAC 2.0 cables ONE BY ONE.
    """
    if not os.path.isfile(USBIP_EXE):
        return 0, "usbip.exe nem található"

    tcp_ready = False
    t_end = time.monotonic() + 14.0
    while time.monotonic() < t_end:
        try:
            with socket.create_connection(("127.0.0.1", 3240), timeout=0.6):
                tcp_ready = True
                break
        except OSError:
            pass
        time.sleep(0.4)

    if not tcp_ready:
        return 0, "Az OpenMixerAudio háttérszolgáltatás (127.0.0.1:3240) nem válaszol"

    # Give OpenMixerAudio service's own paced attach watchdog up to 38s to attach all 6 ports
    prev_ok = -1
    last_advance = time.monotonic()
    for _ in range(38):
        ok_n, _, has_c43 = check_pnp_6_ports()
        if ok_n == 6 and not has_c43:
            return 6, "Mind a 6/6 OpenMixer egyirányú port PnP állapota OK"
        if ok_n != prev_ok:
            prev_ok = ok_n
            last_advance = time.monotonic()
            if progress_cb:
                progress_cb(max(1, ok_n), f"Automatikus csatlakoztatás ({ok_n}/6)")
        elif has_c43 and (time.monotonic() - last_advance) >= 12.0:
            break
        time.sleep(1.0)

    reset_usbip_root_hub_if_broken()
    _run_silent([USBIP_EXE, "detach", "-a"], timeout_sec=6)
    time.sleep(1.5)

    for cable in OPENMIXER_VIRTUAL_CABLES:
        cid = cable["id"]
        pid = cable["pid"]
        bus_id = f"1-{cid}"
        if progress_cb:
            progress_cb(cid, cable["name"])

        attached_ok = False
        for _attempt in range(3):
            _run_silent(
                [USBIP_EXE, "--tcp-port", "3240", "attach", "-r", "127.0.0.1", "-b", bus_id, "--receive-mode", "zero-copy"],
                timeout_sec=10,
            )
            poll_end = time.monotonic() + 5.5
            while time.monotonic() < poll_end:
                _, pids_now, _ = check_pnp_6_ports()
                if pid in pids_now:
                    attached_ok = True
                    break
                time.sleep(0.45)

            if attached_ok:
                break

            pnum = _find_attached_usbip_port(bus_id)
            if pnum is not None:
                _run_silent([USBIP_EXE, "detach", "-p", pnum], timeout_sec=5)
            time.sleep(1.2)

        time.sleep(0.5)

    time.sleep(2.2)
    ok_n, _, has_c43 = check_pnp_6_ports()
    return ok_n, f"PnP aktív portok: {ok_n}/6 (Code43={'Igen' if has_c43 else 'Nem'})"


def _matches_cable_name(device_name_lower: str, cable_name_lower: str) -> bool:
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(cable_name_lower)}(?![a-z0-9])", device_name_lower))


def detect_openmixer_ports(devices_cache: List[Dict]) -> Dict[str, Optional[int]]:
    """
    Scans PyAudioWPatch WASAPI devices ONLY for OpenMixer's unidirectional endpoints:
      - OpenMixer Input / Aux Input / VAIO3 Input -> Windows Playback (maxOutputChannels > 0)
      - OpenMixer B1 / B2 / B3                    -> Windows Recording (maxInputChannels > 0, non-loopback)
    Excludes corrupt 0Hz ghost devices and never falls back to MME or DirectSound.
    """
    found: Dict[str, Optional[int]] = {}
    for c in OPENMIXER_VIRTUAL_CABLES:
        name_low = c["name"].lower()
        need_render = (c["direction"] == "render")
        best_idx = None
        for d in devices_cache:
            if "WASAPI" not in (d.get("hostApiName") or ""):
                continue
            d_name = (d.get("name") or "").strip().lower()
            if not d_name or int(d.get("defaultSampleRate") or 0) <= 0:
                continue
            is_lb = d.get("isLoopbackDevice", False)
            if not _matches_cable_name(d_name, name_low):
                continue
            if need_render:
                if d.get("maxOutputChannels", 0) > 0:
                    best_idx = int(d["index"])
                    break
            else:
                if d.get("maxInputChannels", 0) > 0 and not is_lb:
                    best_idx = int(d["index"])
                    break
        found[c["name"]] = best_idx
    return found
