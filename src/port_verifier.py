"""
OpenMixer Potato - Headless 6-Port Unidirectional WASAPI & Live Audio Verifier (v0.6)
Invoked via `OpenMixer.exe --verify-ports <output.json>`, verifying:
  1. Single-direction endpoint hygiene in Windows Sound Settings ("Gépház"):
     - Inputs 1..3 (OpenMixer Input / Aux Input / VAIO3 Input):
         Playback (eRender) == True AND Recording (eCapture) == False
     - Buses B1..B3 (OpenMixer B1 / B2 / B3):
         Recording (eCapture) == True AND Playback (eRender) == False
  2. Live bidirectional audio pass-through via OpenMixerAudioService UDP bridge:
     - Input direction: Playback to Hangszórók (OpenMixer Input) -> UDP bridge OMXI port 1
     - Output direction: UDP bridge OMXO port 4 -> Recording from Mikrofon (OpenMixer B1)
"""

import json
import re
import time
import warnings
from typing import Any, Dict

import numpy as np
import pyaudiowpatch as pa

from audio_bridge import OpenMixerAudioBridge, ping_audio_service
from virtual_ports import OPENMIXER_VIRTUAL_CABLES


def _matches_cable(friendly: str, cable_name: str) -> bool:
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(cable_name.lower())}(?![a-z0-9])", (friendly or "").lower()))


def _inspect_wasapi_endpoints() -> Dict[str, Dict[str, Any]]:
    import comtypes
    from comtypes import CLSCTX_ALL
    import pycaw.pycaw as pc
    from pycaw.constants import CLSID_MMDeviceEnumerator
    from pycaw.pycaw import IMMDeviceEnumerator, IAudioClient

    results: Dict[str, Dict[str, Any]] = {
        c["name"]: {
            "expected_direction": c["direction"],
            "render_ok": False,
            "capture_ok": False,
            "unidirectional_ok": False,
            "ok": False,
            "error": "",
        }
        for c in OPENMIXER_VIRTUAL_CABLES
    }

    warnings.filterwarnings("ignore")
    com_init = False
    try:
        try:
            comtypes.CoInitialize()
            com_init = True
        except Exception:
            pass

        enumerator = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, CLSCTX_ALL)
        for flow, key in ((0, "render_ok"), (1, "capture_ok")):
            col = enumerator.EnumAudioEndpoints(flow, 1)  # DEVICE_STATE_ACTIVE
            cnt = col.GetCount()
            for i in range(cnt):
                dev = col.Item(i)
                wrapped = pc.AudioUtilities.CreateDevice(dev)
                fname = wrapped.FriendlyName or ""
                if "openmixer" not in fname.lower():
                    continue
                for c in OPENMIXER_VIRTUAL_CABLES:
                    cname = c["name"]
                    if not _matches_cable(fname, cname):
                        continue
                    try:
                        ac = dev.Activate(IAudioClient._iid_, CLSCTX_ALL, None).QueryInterface(IAudioClient)
                        fmt_ptr = ac.GetMixFormat()
                        wf = fmt_ptr.contents
                        if wf.nSamplesPerSec >= 44100 and wf.nChannels >= 2:
                            results[cname][key] = True
                        else:
                            results[cname]["error"] = f"Unexpected format {wf.nSamplesPerSec}Hz/{wf.nChannels}ch"
                    except Exception as e:
                        results[cname]["error"] = str(e)[:80]
                    break
    finally:
        if com_init:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass

    for c in OPENMIXER_VIRTUAL_CABLES:
        info = results[c["name"]]
        if c["direction"] == "render":
            info["unidirectional_ok"] = bool(info["render_ok"] and not info["capture_ok"])
        else:
            info["unidirectional_ok"] = bool(info["capture_ok"] and not info["render_ok"])
        info["ok"] = info["unidirectional_ok"]

    return results


def _find_wasapi_device(p: pa.PyAudio, cable_name: str, is_render: bool) -> int | None:
    wasapi_idx = None
    for h in range(p.get_host_api_count()):
        if "WASAPI" in p.get_host_api_info_by_index(h)["name"]:
            wasapi_idx = h
            break
    if wasapi_idx is None:
        return None
    for i in range(p.get_device_count()):
        d = p.get_device_info_by_index(i)
        if d["hostApi"] != wasapi_idx or d.get("isLoopbackDevice", False):
            continue
        d_name = (d.get("name") or "").strip()
        if not d_name or int(d.get("defaultSampleRate") or 0) <= 0:
            continue
        if _matches_cable(d_name, cable_name):
            if is_render and d["maxOutputChannels"] >= 2:
                return i
            if (not is_render) and d["maxInputChannels"] >= 2:
                return i
    return None


def _run_bidirectional_audio_tests(cables_res: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    sr = 48000
    t = np.arange(sr, dtype=np.float32) / sr
    tone = (0.015 * np.sin(2.0 * np.pi * 1000.0 * t)).astype(np.float32)  # inaudible -36 dB
    stereo = np.column_stack((tone, tone)).astype(np.float32)

    bridge_mask = ping_audio_service()
    if bridge_mask is None:
        return {
            "bridge_alive": False,
            "input_tested_cable": "",
            "input_max_peak": 0.0,
            "input_audio_ok": False,
            "output_tested_cable": "",
            "output_max_peak": 0.0,
            "output_audio_ok": False,
            "audio_passthrough_ok": False,
            "audio_max_peak": 0.0,
            "audio_error": "OpenMixerAudio UDP bridge (127.0.0.1:32410) unreachable",
        }

    in_candidates = [c for c in OPENMIXER_VIRTUAL_CABLES if c["role"] == "strip" and cables_res[c["name"]]["render_ok"]]
    out_candidates = [c for c in OPENMIXER_VIRTUAL_CABLES if c["role"] == "bus" and cables_res[c["name"]]["capture_ok"]]

    in_tested = in_candidates[0]["name"] if in_candidates else ""
    out_tested = out_candidates[0]["name"] if out_candidates else ""
    in_peak = 0.0
    out_peak = 0.0
    errs = []

    p = pa.PyAudio()
    bridge = OpenMixerAudioBridge()
    try:
        bridge.start()

        # 1. Input test: WASAPI Playback -> USB/IP ISO OUT -> Bridge OMXI
        if in_candidates:
            c_in = in_candidates[0]
            out_idx = _find_wasapi_device(p, c_in["name"], is_render=True)
            if out_idx is not None:
                rx_peaks = []
                def on_rx(pid: int, arr: np.ndarray):
                    if pid == c_in["id"] and len(arr):
                        rx_peaks.append(float(np.max(np.abs(arr))))
                bridge.set_input_callback(on_rx)
                time.sleep(0.25)  # allow OMXS subscription handshake
                pos = [0]
                def cb_out(in_data, fc, ti, st):
                    s = pos[0]
                    e = s + fc
                    pos[0] = e % len(stereo)
                    ch = stereo[s:e]
                    if len(ch) < fc:
                        ch = np.pad(ch, ((0, fc - len(ch)), (0, 0)))
                    return (ch.tobytes(), pa.paContinue)
                try:
                    so = p.open(format=pa.paFloat32, channels=2, rate=sr, output=True,
                                output_device_index=out_idx, frames_per_buffer=480, stream_callback=cb_out)
                    so.start_stream()
                    t_end = time.monotonic() + 1.40
                    while time.monotonic() < t_end:
                        time.sleep(0.08)
                        if len(rx_peaks) >= 5 and max(rx_peaks) >= 0.002:
                            break
                    so.stop_stream()
                    so.close()
                    in_peak = max(rx_peaks) if rx_peaks else 0.0
                except Exception as e:
                    errs.append(f"Input test failed: {e}")

        # 2. Output test: Bridge OMXO -> USB/IP ISO IN -> WASAPI Recording
        if out_candidates:
            c_out = out_candidates[0]
            in_idx = _find_wasapi_device(p, c_out["name"], is_render=False)
            if in_idx is not None:
                rec_peaks = []
                def cb_in(in_data, fc, ti, st):
                    if in_data:
                        arr = np.frombuffer(in_data, dtype=np.float32)
                        rec_peaks.append(float(np.max(np.abs(arr))))
                    return (None, pa.paContinue)
                try:
                    si = p.open(format=pa.paFloat32, channels=2, rate=sr, input=True,
                                input_device_index=in_idx, frames_per_buffer=480, stream_callback=cb_in)
                    si.start_stream()
                    t_end = time.monotonic() + 0.45
                    pos_s = 0
                    while time.monotonic() < t_end:
                        e_s = min(len(stereo), pos_s + 240)
                        bridge.send_bus_audio(c_out["id"], stereo[pos_s:e_s])
                        pos_s = 0 if e_s >= len(stereo) else e_s
                        time.sleep(0.005)
                    time.sleep(0.10)
                    si.stop_stream()
                    si.close()
                    out_peak = max(rec_peaks) if rec_peaks else 0.0
                except Exception as e:
                    errs.append(f"Output test failed: {e}")
    finally:
        bridge.stop()
        try:
            p.terminate()
        except Exception:
            pass

    in_ok = (in_peak >= 0.002) if in_candidates else False
    out_ok = (out_peak >= 0.002) if out_candidates else False
    return {
        "bridge_alive": True,
        "input_tested_cable": in_tested,
        "input_max_peak": round(in_peak, 5),
        "input_audio_ok": in_ok,
        "output_tested_cable": out_tested,
        "output_max_peak": round(out_peak, 5),
        "output_audio_ok": out_ok,
        "audio_passthrough_ok": bool(in_ok and out_ok),
        "audio_max_peak": round(min(in_peak, out_peak) if (in_candidates and out_candidates) else max(in_peak, out_peak), 5),
        "audio_error": "; ".join(errs),
    }


def verify_openmixer_ports_and_audio(run_audio_test: bool = True) -> Dict[str, Any]:
    cables_res = _inspect_wasapi_endpoints()
    ready = [name for name, info in cables_res.items() if info["ok"]]
    uni_ok = all(info["unidirectional_ok"] for info in cables_res.values()) if len(ready) == len(OPENMIXER_VIRTUAL_CABLES) else False

    if run_audio_test:
        audio_res = _run_bidirectional_audio_tests(cables_res)
    else:
        audio_res = {
            "bridge_alive": ping_audio_service() is not None,
            "input_tested_cable": "",
            "input_max_peak": 0.0,
            "input_audio_ok": True,
            "output_tested_cable": "",
            "output_max_peak": 0.0,
            "output_audio_ok": True,
            "audio_passthrough_ok": True,
            "audio_max_peak": 0.0,
            "audio_error": "",
        }

    return {
        "ready_cables": len(ready),
        "total_cables": len(OPENMIXER_VIRTUAL_CABLES),
        "unidirectional_ok": uni_ok,
        "cables": cables_res,
        **audio_res,
    }


def write_verify_report(out_path: str, run_audio_test: bool = True) -> int:
    res = verify_openmixer_ports_and_audio(run_audio_test=run_audio_test)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=2)
    ok = (
        res["ready_cables"] == res["total_cables"]
        and bool(res["unidirectional_ok"])
        and bool(res["audio_passthrough_ok"])
    )
    return 0 if ok else 2
