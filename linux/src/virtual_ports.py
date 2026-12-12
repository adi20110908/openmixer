"""
OpenMixer Potato (Linux) - PipeWire / PulseAudio Unidirectional Virtual Audio Ports
Manages 6 dedicated virtual cables matching Windows Potato's strict separation:
  Playback / Speakers ONLY (Appear ONLY in Sound Output / Feeds Strips 6..8):
    1. OpenMixer Input        (sink: openmixer_input, monitor -> Strip 6 GAMES)
    2. OpenMixer Aux Input    (sink: openmixer_aux_input, monitor -> Strip 7 AUX)
    3. OpenMixer VAIO3 Input  (sink: openmixer_vaio3_input, monitor -> Strip 8 Stream)
  Recording / Microphones ONLY (Appear ONLY in Sound Input / Fed by Buses B1..B3):
    4. OpenMixer B1           (source: openmixer_b1)
    5. OpenMixer B2           (source: openmixer_b2)
    6. OpenMixer B3           (source: openmixer_b3)
"""

import json
import os
import re
import shutil
import subprocess
from typing import Dict, List, Optional, Tuple


OPENMIXER_VIRTUAL_CABLES = [
    {"id": 1, "role": "strip", "strip_idx": 5, "node": "openmixer_input",       "name": "OpenMixer Input"},
    {"id": 2, "role": "strip", "strip_idx": 6, "node": "openmixer_aux_input",   "name": "OpenMixer Aux Input"},
    {"id": 3, "role": "strip", "strip_idx": 7, "node": "openmixer_vaio3_input", "name": "OpenMixer VAIO3 Input"},
    {"id": 4, "role": "bus",   "bus_idx": 5,   "node": "openmixer_b1",          "name": "OpenMixer B1"},
    {"id": 5, "role": "bus",   "bus_idx": 6,   "node": "openmixer_b2",          "name": "OpenMixer B2"},
    {"id": 6, "role": "bus",   "bus_idx": 7,   "node": "openmixer_b3",          "name": "OpenMixer B3"},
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


def get_virtual_port_meta(dev_name: Optional[str]) -> Optional[dict]:
    if not dev_name:
        return None
    low = dev_name.lower()
    if "openmixer" not in low and "monitor of" not in low:
        return None
    for c in OPENMIXER_VIRTUAL_CABLES:
        cname = c["name"].lower()
        nname = c["node"].lower()
        if (
            low == cname
            or low == f"monitor of {cname}"
            or low == nname
            or low == f"{nname}.monitor"
            or re.search(rf"(?<![a-z0-9]){re.escape(cname)}(?![a-z0-9])", low)
        ):
            return c
    return None


def _run_cmd(args: List[str], timeout_sec: int = 5) -> Tuple[int, str]:
    try:
        res = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
        )
        out = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
        return int(res.returncode), out
    except Exception as exc:
        return -1, str(exc)


def detect_audio_server() -> Dict[str, object]:
    """Detects live Linux audio daemon (PipeWire vs PulseAudio) and CLI tools."""
    has_pactl = shutil.which("pactl") is not None
    has_pw_cat = shutil.which("pw-cat") is not None
    backend = "none"
    server_name = ""

    if has_pactl:
        rc, out = _run_cmd(["pactl", "info"], timeout_sec=3)
        if rc == 0:
            for line in out.splitlines():
                if line.lower().startswith("server name:"):
                    server_name = line.split(":", 1)[1].strip()
                    break
            low = (server_name + "\n" + out).lower()
            if "pipewire" in low:
                backend = "pipewire"
            else:
                backend = "pulseaudio"
    return {
        "backend": backend,
        "pactl": has_pactl,
        "pw_cat": has_pw_cat,
        "server_name": server_name or ("PipeWire" if backend == "pipewire" else ("PulseAudio" if backend == "pulseaudio" else "Unavailable")),
    }


def parse_pactl_json_or_text(raw: str, is_source: bool = False) -> List[Dict[str, object]]:
    """
    Parses `pactl -f json list sinks|sources` output, with fallback parser
    for older `pactl list sinks|sources` text output (Ubuntu 20.04/Debian 11).
    """
    text = (raw or "").strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            arr = json.loads(text)
            out: List[Dict[str, object]] = []
            for item in arr:
                props = item.get("properties") or {}
                name = str(item.get("name") or "")
                desc = str(item.get("description") or props.get("device.description") or name)
                spec = str(item.get("sample_spec") or "")
                sr = 48000
                m_sr = re.search(r"(\d+)\s*Hz", spec)
                if m_sr:
                    sr = int(m_sr.group(1))
                ch = 2
                cmap = item.get("channel_map") or ""
                if isinstance(cmap, str) and cmap.strip():
                    ch = len([x for x in cmap.split(",") if x.strip()])
                mon = str(item.get("monitor_source") or "")
                is_mon = bool(is_source and (name.endswith(".monitor") or item.get("monitor_of_sink") not in (None, "n/a", 4294967295)))
                out.append({
                    "index": int(item.get("index", 0)),
                    "name": name,
                    "description": desc,
                    "sample_rate": sr,
                    "channels": max(1, ch),
                    "owner_module": item.get("owner_module"),
                    "monitor_source": mon,
                    "is_monitor": is_mon,
                    "properties": props,
                })
            return out
        except Exception:
            pass

    # Fallback text parser
    kind_hdr = "Source #" if is_source else "Sink #"
    blocks = re.split(rf"(?m)^{re.escape(kind_hdr)}(\d+)\s*$", text)
    out = []
    for idx in range(1, len(blocks) - 1, 2):
        dev_idx = int(blocks[idx])
        body = blocks[idx + 1]
        name = ""
        desc = ""
        sr = 48000
        ch = 2
        owner_mod = None
        mon_src = ""
        mon_of = ""
        props: Dict[str, str] = {}
        in_props = False
        for line in body.splitlines():
            st = line.strip()
            if st.startswith("Properties:"):
                in_props = True
                continue
            if in_props:
                m_p = re.match(r'^([a-zA-Z0-9._-]+)\s*=\s*"(.*)"$', st)
                if m_p:
                    props[m_p.group(1)] = m_p.group(2)
                    continue
                elif not st.startswith("Ports:") and "=" in st:
                    continue
                else:
                    in_props = False
            if st.startswith("Name:"):
                name = st.split(":", 1)[1].strip()
            elif st.startswith("Description:"):
                desc = st.split(":", 1)[1].strip()
            elif st.startswith("Owner Module:"):
                try:
                    owner_mod = int(st.split(":", 1)[1].strip())
                except Exception:
                    pass
            elif st.startswith("Monitor Source:"):
                mon_src = st.split(":", 1)[1].strip()
            elif st.startswith("Monitor of Sink:"):
                mon_of = st.split(":", 1)[1].strip()
            elif st.startswith("Sample Specification:"):
                m_sr = re.search(r"(\d+)\s*Hz", st)
                m_ch = re.search(r"(\d+)\s*ch", st)
                if m_sr:
                    sr = int(m_sr.group(1))
                if m_ch:
                    ch = int(m_ch.group(1))
        desc = desc or props.get("device.description") or name
        is_mon = bool(is_source and (name.endswith(".monitor") or (mon_of and mon_of.lower() != "n/a")))
        out.append({
            "index": dev_idx,
            "name": name,
            "description": desc,
            "sample_rate": sr,
            "channels": max(1, ch),
            "owner_module": owner_mod,
            "monitor_source": mon_src,
            "is_monitor": is_mon,
            "properties": props,
        })
    return out


def list_pulse_sinks() -> List[Dict[str, object]]:
    rc, out = _run_cmd(["pactl", "-f", "json", "list", "sinks"], timeout_sec=4)
    if rc != 0 or not out.strip().startswith("["):
        rc, out = _run_cmd(["pactl", "list", "sinks"], timeout_sec=4)
    return parse_pactl_json_or_text(out, is_source=False) if rc == 0 else []


def list_pulse_sources() -> List[Dict[str, object]]:
    rc, out = _run_cmd(["pactl", "-f", "json", "list", "sources"], timeout_sec=4)
    if rc != 0 or not out.strip().startswith("["):
        rc, out = _run_cmd(["pactl", "list", "sources"], timeout_sec=4)
    return parse_pactl_json_or_text(out, is_source=True) if rc == 0 else []


def list_openmixer_module_ids() -> List[int]:
    """Returns loaded Pulse/PipeWire module IDs belonging to OpenMixer virtual nodes."""
    rc, out = _run_cmd(["pactl", "list", "short", "modules"], timeout_sec=4)
    if rc != 0:
        return []
    mids: List[int] = []
    for line in out.splitlines():
        low = line.lower()
        if "openmixer_" in low or "openmixer " in low:
            parts = line.split()
            if parts:
                try:
                    mids.append(int(parts[0]))
                except Exception:
                    pass
    return mids


def unload_virtual_ports() -> int:
    mids = list_openmixer_module_ids()
    for mid in mids:
        _run_cmd(["pactl", "unload-module", str(mid)], timeout_sec=4)
    return len(mids)


def ensure_virtual_ports() -> Tuple[int, str]:
    """
    Idempotently creates all 6 OpenMixer unidirectional virtual cables in PipeWire/PulseAudio:
      - 3 Playback Sinks (openmixer_input, openmixer_aux_input, openmixer_vaio3_input)
      - 3 Virtual Mics   (openmixer_b1, openmixer_b2, openmixer_b3)
    """
    info = detect_audio_server()
    if not info["pactl"] or info["backend"] == "none":
        return 0, "PulseAudio/PipeWire daemon not detected"

    use_pw_virtual = (info["backend"] == "pipewire" and bool(info["pw_cat"]))
    sinks = list_pulse_sinks()
    sources = list_pulse_sources()
    sink_names = {str(s["name"]).lower(): s for s in sinks}
    src_names = {str(s["name"]).lower(): s for s in sources}

    for cable in OPENMIXER_VIRTUAL_CABLES:
        node = cable["node"]
        desc = cable["name"]
        if cable["role"] == "strip":
            if node.lower() not in sink_names:
                _run_cmd([
                    "pactl", "load-module", "module-null-sink",
                    "media.class=Audio/Sink",
                    f"sink_name={node}",
                    "rate=48000", "channels=2",
                    "channel_map=front-left,front-right",
                    f'sink_properties=device.description="{desc}"',
                ], timeout_sec=4)
        else:
            if node.lower() not in src_names:
                if use_pw_virtual:
                    _run_cmd([
                        "pactl", "load-module", "module-null-sink",
                        "media.class=Audio/Source/Virtual",
                        f"sink_name={node}",
                        "rate=48000", "channels=2",
                        "channel_map=front-left,front-right",
                        f'sink_properties=device.description="{desc}"',
                    ], timeout_sec=4)
                else:
                    bus_sink = f"{node}_bus"
                    if bus_sink.lower() not in sink_names:
                        _run_cmd([
                            "pactl", "load-module", "module-null-sink",
                            f"sink_name={bus_sink}",
                            "rate=48000", "channels=2",
                            "channel_map=front-left,front-right",
                            f'sink_properties=device.description="OpenMixer Internal {desc}"',
                        ], timeout_sec=4)
                    _run_cmd([
                        "pactl", "load-module", "module-remap-source",
                        f"source_name={node}",
                        f"master={bus_sink}.monitor",
                        "rate=48000", "channels=2",
                        f'source_properties=device.description="{desc}"',
                    ], timeout_sec=4)

    # Re-scan after creation
    sinks2 = {str(s["name"]).lower() for s in list_pulse_sinks()}
    sources2 = {str(s["name"]).lower() for s in list_pulse_sources()}
    ok = 0
    for c in OPENMIXER_VIRTUAL_CABLES:
        nl = c["node"].lower()
        if c["role"] == "strip" and nl in sinks2:
            ok += 1
        elif c["role"] == "bus" and nl in sources2:
            ok += 1
    return ok, f"{ok}/6 {info['server_name']} ports ready"


def recreate_virtual_ports() -> Tuple[int, str]:
    unload_virtual_ports()
    return ensure_virtual_ports()


def detect_openmixer_ports(devices_cache: List[dict]) -> Dict[str, Optional[int]]:
    """Maps OpenMixer logical port names to active device index in AudioEngine.devices_cache."""
    found: Dict[str, Optional[int]] = {c["name"]: None for c in OPENMIXER_VIRTUAL_CABLES}
    for d in devices_cache:
        meta = get_virtual_port_meta(d.get("name")) or get_virtual_port_meta(d.get("pulse_node"))
        if not meta:
            continue
        idx = int(d["index"])
        if meta["role"] == "strip" and d.get("maxInputChannels", 0) > 0:
            # Prefer monitor capture stream feeding Strip 6..8
            found[meta["name"]] = idx
        elif meta["role"] == "bus" and d.get("maxOutputChannels", 0) > 0:
            # Prefer playback sink/virtual-source endpoint fed by Bus B1..B3
            found[meta["name"]] = idx
    return found


def get_pipewire_conf_path() -> str:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = xdg if xdg else os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "pipewire", "pipewire.conf.d", "99-openmixer-potato.conf")


def build_pipewire_dropin_text() -> str:
    return """# OpenMixer Potato - Persistent PipeWire Virtual Audio Ports (6 Unidirectional Cables)
context.modules = [
  { name = libpipewire-module-adapter
    args = {
      factory.name     = support.null-audio-sink
      node.name        = "openmixer_input"
      node.description = "OpenMixer Input"
      media.class      = "Audio/Sink"
      audio.position   = [ FL FR ]
      audio.rate       = 48000
      monitor.channel-volumes = true
    }
  }
  { name = libpipewire-module-adapter
    args = {
      factory.name     = support.null-audio-sink
      node.name        = "openmixer_aux_input"
      node.description = "OpenMixer Aux Input"
      media.class      = "Audio/Sink"
      audio.position   = [ FL FR ]
      audio.rate       = 48000
      monitor.channel-volumes = true
    }
  }
  { name = libpipewire-module-adapter
    args = {
      factory.name     = support.null-audio-sink
      node.name        = "openmixer_vaio3_input"
      node.description = "OpenMixer VAIO3 Input"
      media.class      = "Audio/Sink"
      audio.position   = [ FL FR ]
      audio.rate       = 48000
      monitor.channel-volumes = true
    }
  }
  { name = libpipewire-module-adapter
    args = {
      factory.name     = support.null-audio-sink
      node.name        = "openmixer_b1"
      node.description = "OpenMixer B1"
      media.class      = "Audio/Source/Virtual"
      audio.position   = [ FL FR ]
      audio.rate       = 48000
    }
  }
  { name = libpipewire-module-adapter
    args = {
      factory.name     = support.null-audio-sink
      node.name        = "openmixer_b2"
      node.description = "OpenMixer B2"
      media.class      = "Audio/Source/Virtual"
      audio.position   = [ FL FR ]
      audio.rate       = 48000
    }
  }
  { name = libpipewire-module-adapter
    args = {
      factory.name     = support.null-audio-sink
      node.name        = "openmixer_b3"
      node.description = "OpenMixer B3"
      media.class      = "Audio/Source/Virtual"
      audio.position   = [ FL FR ]
      audio.rate       = 48000
    }
  }
]
"""


def is_persistent_pipewire_installed() -> bool:
    return os.path.isfile(get_pipewire_conf_path())


def install_persistent_pipewire_config() -> str:
    p = get_pipewire_conf_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(build_pipewire_dropin_text())
    return p


def remove_persistent_pipewire_config():
    p = get_pipewire_conf_path()
    if os.path.isfile(p):
        os.remove(p)


def get_autostart_desktop_path() -> str:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = xdg if xdg else os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "autostart", "openmixer-potato.desktop")


def is_linux_autostart_enabled() -> bool:
    return os.path.isfile(get_autostart_desktop_path())


def set_linux_autostart(enabled: bool, exec_cmd: str):
    p = get_autostart_desktop_path()
    if enabled:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        txt = (
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=OpenMixer Potato\n"
            "Comment=Open-Source Virtual Audio Mixer Console\n"
            f"Exec={exec_cmd}\n"
            "Icon=openmixer-potato\n"
            "Terminal=false\n"
            "Categories=AudioVideo;Audio;Mixer;\n"
            "X-GNOME-Autostart-enabled=true\n"
        )
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(txt)
    else:
        if os.path.isfile(p):
            os.remove(p)
