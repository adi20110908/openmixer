"""
OpenMixer Potato (Linux) - Cross-Platform + Headless Linux Unit & Integration Suite
Verifies DSP math, FastRingBuffer, PipeWire/PulseAudio parsers, MPRIS2 parsers,
AppSession parsers, XDG persistence, and (when DISPLAY is set) full Tk GUI smoke test.
"""

import os
import sys
import tempfile
import unittest
import numpy as np

LINUX_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(LINUX_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from state_manager import StateManager
from audio_engine import AudioEngine, BiquadFilterPy, FastRingBuffer, VbanSender
from app_sessions import parse_sink_inputs, _pretty_app_name, _clean_sink_target
from media_controller import parse_gdbus_mpris_props, compute_live_position
from virtual_ports import (
    OPENMIXER_VIRTUAL_CABLES,
    build_pipewire_dropin_text,
    detect_openmixer_ports,
    get_virtual_port_meta,
    parse_pactl_json_or_text,
)
from sys_monitor import SystemMonitor


class TestLinuxOpenMixer(unittest.TestCase):
    def test_ringbuffer_and_vectorized_biquad(self):
        rb = FastRingBuffer(8192, 2, target_fill=480)
        t = np.arange(4800, dtype=np.float32) / 48000.0
        tone = np.sin(2.0 * np.pi * 440.0 * t)
        stereo = np.column_stack((tone, tone)).astype(np.float32)
        rb.write(stereo)
        blk = rb.read(480)
        self.assertEqual(blk.shape, (480, 2))
        self.assertGreater(float(np.max(np.abs(blk))), 0.8)

        eq = BiquadFilterPy("peaking", 1000.0, 1.0)
        eq.update(48000.0, 6.0)
        out = eq.process(blk)
        self.assertEqual(out.shape, (480, 2))
        self.assertGreater(float(np.max(np.abs(out))), 0.9)

    def test_pactl_json_and_text_parsers(self):
        js = '''[
          {"index": 41, "name": "openmixer_input", "description": "OpenMixer Input", "sample_spec": "float32le 2ch 48000Hz", "channel_map": "front-left,front-right"},
          {"index": 42, "name": "alsa_output.pci.analog-stereo", "description": "Built-in Audio", "sample_spec": "s16le 2ch 48000Hz", "channel_map": "front-left,front-right"}
        ]'''
        sinks = parse_pactl_json_or_text(js, is_source=False)
        self.assertEqual(len(sinks), 2)
        self.assertEqual(sinks[0]["name"], "openmixer_input")
        self.assertEqual(sinks[0]["sample_rate"], 48000)

        txt = """Sink #52
\tState: RUNNING
\tName: openmixer_aux_input
\tDescription: OpenMixer Aux Input
\tSample Specification: float32le 2ch 48000Hz
\tOwner Module: 99
\tProperties:
\t\tdevice.description = "OpenMixer Aux Input"
"""
        sinks_txt = parse_pactl_json_or_text(txt, is_source=False)
        self.assertEqual(len(sinks_txt), 1)
        self.assertEqual(sinks_txt[0]["name"], "openmixer_aux_input")
        self.assertEqual(sinks_txt[0]["owner_module"], 99)

        src_txt = """Source #12
\tName: openmixer_input.monitor
\tDescription: Monitor of OpenMixer Input
\tMonitor of Sink: openmixer_input
\tSample Specification: float32le 2ch 48000Hz
"""
        srcs = parse_pactl_json_or_text(src_txt, is_source=True)
        self.assertEqual(len(srcs), 1)
        self.assertTrue(srcs[0]["is_monitor"])

    def test_virtual_port_role_separation(self):
        self.assertEqual(len(OPENMIXER_VIRTUAL_CABLES), 6)
        m1 = get_virtual_port_meta("Monitor of OpenMixer Input")
        self.assertIsNotNone(m1)
        self.assertEqual(m1["role"], "strip")
        m4 = get_virtual_port_meta("OpenMixer B1")
        self.assertIsNotNone(m4)
        self.assertEqual(m4["role"], "bus")

        pw_conf = build_pipewire_dropin_text()
        self.assertIn('node.name        = "openmixer_input"', pw_conf)
        self.assertIn('media.class      = "Audio/Source/Virtual"', pw_conf)

        mock_devs = [
            {"index": 0, "name": "OpenMixer Input", "pulse_node": "openmixer_input.monitor", "maxInputChannels": 2, "maxOutputChannels": 0},
            {"index": 1, "name": "OpenMixer Aux Input", "pulse_node": "openmixer_aux_input.monitor", "maxInputChannels": 2, "maxOutputChannels": 0},
            {"index": 2, "name": "OpenMixer VAIO3 Input", "pulse_node": "openmixer_vaio3_input.monitor", "maxInputChannels": 2, "maxOutputChannels": 0},
            {"index": 3, "name": "OpenMixer B1", "pulse_node": "openmixer_b1", "maxInputChannels": 0, "maxOutputChannels": 2},
            {"index": 4, "name": "OpenMixer B2", "pulse_node": "openmixer_b2", "maxInputChannels": 0, "maxOutputChannels": 2},
            {"index": 5, "name": "OpenMixer B3", "pulse_node": "openmixer_b3", "maxInputChannels": 0, "maxOutputChannels": 2},
        ]
        found = detect_openmixer_ports(mock_devs)
        self.assertEqual(sum(1 for v in found.values() if v is not None), 6)

    def test_app_session_sink_inputs_parser(self):
        js = '''[
          {"index": 101, "sink": 41, "mute": false, "volume": {"front-left": {"value_percent": "65%"}}, "properties": {"application.name": "Counter-Strike 2", "application.process.binary": "cs2"}},
          {"index": 102, "sink": 42, "mute": true, "volume": {"front-left": {"value_percent": "100%"}}, "properties": {"application.name": "Firefox", "application.process.binary": "firefox"}}
        ]'''
        items = parse_sink_inputs(js)
        self.assertEqual(len(items), 2)
        self.assertAlmostEqual(items[0]["volume"], 0.65, places=2)
        self.assertTrue(items[1]["mute"])
        self.assertEqual(_pretty_app_name("cs2"), "Counter-Strike 2")
        self.assertEqual(_clean_sink_target("OpenMixer Input"), "openmixer_input")

    def test_mpris2_parser_and_timer(self):
        raw = "({'PlaybackStatus': <'Playing'>, 'Metadata': <{'xesam:title': <'Around The World'>, 'xesam:artist': <['Daft Punk']>, 'xesam:album': <'Homework'>, 'mpris:length': <uint64 240000000>}>, 'Position': <int64 42000000>, 'Rate': <1.0>},)"
        parsed = parse_gdbus_mpris_props(raw, "org.mpris.MediaPlayer2.spotify")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["source_app"], "Spotify")
        self.assertTrue(parsed["playing"])
        self.assertAlmostEqual(parsed["position_sec"], 42.0, places=2)
        self.assertAlmostEqual(parsed["duration_sec"], 240.0, places=2)

        pos, mono = compute_live_position(42.0, 240.0, True, None, 1.0, 1000.0, 500.0, None, ("Spotify", "Around The World", "Daft Punk", 240.0))
        self.assertAlmostEqual(pos, 42.0, places=2)
        self.assertEqual(mono, 500.0)

    def test_state_and_headless_engine(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = os.path.join(td, "openmixer_config.json")
            sm = StateManager(config_file=cfg)
            sm.strips[5].gain_db = -8.0
            sm.save_to_disk()
            sm2 = StateManager(config_file=cfg)
            self.assertAlmostEqual(sm2.strips[5].gain_db, -8.0, places=2)

            eng = AudioEngine(sm2, sample_rate=48000, block_size=480)
            mon = SystemMonitor()
            self.assertEqual(len(eng.strip_peaks), 8)
            eng.vban.close()
            _ = VbanSender(48000)
            _ = mon.get_metrics()

    def test_gui_smoke_on_linux_display(self):
        if not sys.platform.startswith("linux") or not os.environ.get("DISPLAY"):
            return
        import tkinter as tk
        from desktop_gui import DesktopMixerApp
        with tempfile.TemporaryDirectory() as td:
            sm = StateManager(config_file=os.path.join(td, "cfg.json"))
            eng = AudioEngine(sm, sample_rate=48000, block_size=480)
            eng.start()
            root = tk.Tk(className="OpenMixer Potato")
            app = DesktopMixerApp(root, sm, eng, LINUX_DIR)
            root.update_idletasks()
            app.on_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
